# DevLens architecture

This document explains how DevLens is put together: the processes that run, how data moves
through them, where privacy is enforced, and where to look in the code. For what each feature
does from a user's point of view, see [FEATURES.md](../FEATURES.md); for running it on a
server, see [DEPLOY.md](../DEPLOY.md).

## 1. Design rules

Everything below follows from four rules. When a change seems to need breaking one, stop and
rethink the change.

1. **The Privacy Gateway runs before anything reaches a model, the database or the browser.**
   It is deterministic code (patterns, entropy, Presidio NER, name hashes), never an LLM.
2. **LangGraph orchestrates; it never enforces or bypasses privacy.** FastAPI authorizes and
   redacts *before* a graph runs, so only redacted data ever enters graph state or checkpoints.
3. **Every claim must quote its evidence.** Reports, timelines, digests and postmortem drafts
   keep a statement only if its quote is found verbatim in a retrieved source; a second model
   pass then judges whether the quote supports the claim.
4. **Nothing leaves without a person.** Issues, fix pull requests and agent actions are drafts
   until a project member approves them, and approved text is redacted again on the way out.

All model inference is local (Ollama, faster-whisper, Piper, RapidOCR). There are no calls to
hosted AI APIs.

## 2. System context

```mermaid
flowchart LR
    user[Browser<br/>React + Vite] -->|HTTPS, JWT| web[Caddy / Vite dev proxy]
    aitool[AI tools<br/>Claude Code, Cursor] -->|MCP, personal token| api
    web --> api[API<br/>FastAPI]
    api <--> pg[(PostgreSQL 16<br/>+ pgvector)]
    api <--> redis[(Redis<br/>queue, rate limits,<br/>model slots, streams)]
    worker[Worker<br/>arq] <--> pg
    worker <--> redis
    api --> ollama[Ollama<br/>chat + embeddings]
    worker --> ollama
    worker -->|sync, read| ext[Slack · GitHub · Jira<br/>Google Drive · code folders]
    worker -->|approved issues, fix PRs| gh[GitHub / Jira]
    api -. OTLP .-> lgtm[Grafana LGTM<br/>optional]
    worker -. OTLP .-> lgtm
```

## 3. Runtime components

| Component | What it is | Notes |
|---|---|---|
| **web** | Caddy serving the built frontend and proxying `/api` | In development, the Vite dev server on `:5173` proxies `/api` instead. |
| **api** | FastAPI app ([backend/app/main.py](../backend/app/main.py)) | Applies migrations and sets up the LangGraph checkpointer on startup. Serves `/api/v1/*`, `/health` and the MCP endpoint at `/mcp`. |
| **worker** | arq worker ([backend/app/worker.py](../backend/app/worker.py)) | Runs debug runs, syncs, timelines, digests, evals, fix PRs and email, plus cron jobs. Its health is a Redis key the API reports at `GET /system/status`. |
| **postgres** | `pgvector/pgvector:pg16` | All application data, 768-dimension chunk embeddings, LangGraph checkpoints. |
| **redis** | Redis 7, append-only | Job queue, sliding-window rate limiter, shared model slots, debug-run event streams, OAuth state and grants. |
| **ollama** | Local LLM server | Chat/analysis model (default `qwen2.5:7b`, `qwen2.5:3b` on small CPUs) and `nomic-embed-text`. Compose profile `ollama`. |
| **lgtm** | `grafana/otel-lgtm` | Traces, metrics and logs over OTLP. Compose profile `monitoring`. |

In-process, CPU-only engines (no extra containers):

| Engine | Used for | Isolation |
|---|---|---|
| RapidOCR (ONNX Runtime) | Text in screenshots | Child process with time and memory limits ([media/ocr.py](../backend/app/media/ocr.py)) |
| PyAV / FFmpeg | Decoding recorded speech | Child process ([media/audio.py](../backend/app/media/audio.py)) |
| faster-whisper | Speech to text | Main process, model kept loaded, one transcription at a time ([media/stt.py](../backend/app/media/stt.py)) |
| Piper | Text to speech | Main process ([media/tts.py](../backend/app/media/tts.py)) |
| pdf/docx/xlsx/pptx parsers | Document text | Child process, 60 s, 1 GB, zip-bomb check ([knowledge/extract.py](../backend/app/knowledge/extract.py)) |

Anything that parses bytes from outside runs in a sandboxed child process. Only plain text or
samples come back.

## 4. Backend module map

```
backend/app/
├── api/v1/          HTTP layer: auth, validation, authorization, redaction of input, SSE
├── privacy/         Privacy Gateway (service.py), secret patterns (policy.py),
│                    project-aware name redaction (project.py)
├── knowledge/       import parsing, document extraction, chunking, embedding, retrieval
├── ai/              Ollama clients (llm.py), model slot gateway (gateway.py), prompts,
│                    structured schemas, quick debug graph (graph.py), checkpointing, usage
├── agent/           investigation agent graph and its read-only tools (shared with MCP)
├── debugging/       running graphs in the worker (runner.py), stack-trace parsing
├── chat/            retrieval-augmented, sentence-by-sentence redacted streaming answers
├── media/           screenshots (OCR + masking), voice in (STT) and out (TTS)
├── connectors/      Slack, GitHub, Jira, Drive, code folders, CI/CD; sync engine;
│                    OAuth sign-in and token refresh; encrypted secrets
├── actions/         agent actions that wait for human approval (LangGraph interrupts)
├── fixes/           fix pull requests: safe edits, GitHub branch/commit/PR/merge, watcher
├── issues/          GitHub and Jira issues drafted from answers
├── postmortems/     drafts, publishing as knowledge, "Find a fix" / "Seen before"
├── incidents/       verified "who did what, when" timelines
├── learning/        recurring problems, auto test questions, regressions, knowledge gaps
├── evals/           saved questions and deterministic scoring
├── digests/         weekly digest content and email
├── projects/        membership and role checks (require_project_access)
├── auth/            argon2 passwords, JWT access tokens, rotating refresh sessions
├── core/            config, jobs, rate limiting, email, telemetry, maintenance, safe errors
├── db/              SQLAlchemy models and async session (migrations in backend/alembic/)
├── mcp_server.py    DevLens as a read-only MCP server
└── worker.py        arq job functions and cron schedule
```

The layering rule: `api/` authorizes and redacts, services do the work, and services never
trust that a caller authorized them for a *different* project. Every query is scoped by
`project_id` in SQL.

## 5. The Privacy Gateway

[privacy/service.py](../backend/app/privacy/service.py) is the single trust boundary. Calling
`sanitize(text, …)` returns redacted text plus findings. It combines:

- **Secret patterns** ([privacy/policy.py](../backend/app/privacy/policy.py)): API keys,
  tokens, private keys, connection strings, Stripe keys and webhook secrets, and more.
- **High-entropy strings** that look like credentials without a known prefix.
- **PII through Presidio** with spaCy `en_core_web_lg`: names, emails, phones, places. Code is
  sanitized with `detect_names=False`, because NER mostly flags identifiers there.
- **Known participants**: chat imports know their senders and @mentions exactly. Each project
  keeps *keyed hashes* of those names ([privacy/project.py](../backend/app/privacy/project.py)),
  so a lowercase "bob" typed in a later question is still caught without storing names in clear.

Redacted spans become placeholders such as `<PERSON_1>` or `<GITHUB_TOKEN>`.

**Where it runs.** On every import and connector item before storage; on every question,
comment, title and note at the API; on model output before it enters graph state or reaches
the browser (chat is redacted sentence by sentence while streaming); on OCR text and speech
transcripts; on CI logs and live tool results; and again on anything a person approves to send
out (issues, PRs).

**Defense in depth.** Invariant checks refuse to embed text or run a graph if a secret pattern
survives. Prompts label documents as "untrusted data, not instructions". Citations must match
retrieved chunks. Non-members get 404, not 403.

## 6. The model layer

- **One door to the model** ([ai/gateway.py](../backend/app/ai/gateway.py)). Every chat-model
  call takes a slot (`MODEL_CONCURRENCY`, matching Ollama's `OLLAMA_NUM_PARALLEL`). Slots are
  counted in Redis, so the API and the worker share them, and they're leases that expire if a
  process crashes. Interactive calls (chat, debug, investigate) go before background ones
  (digests, timelines, drafts, evals). Waiting for a slot is bounded separately from
  generation. Connection errors are retried only if nothing has streamed yet.
- **Per-task models** ([ai/llm.py](../backend/app/ai/llm.py)). `OLLAMA_MODEL` is the default.
  `OLLAMA_MODEL_CHAT`, `_ANALYSIS`, `_CLAIM`, `_PLAN` and `_EXTRACT` can override it per task.
  Temperature is 0, and `OLLAMA_NUM_CTX` is set explicitly (Ollama's default silently
  truncates long prompts).
- **Usage accounting** ([ai/usage.py](../backend/app/ai/usage.py)). Every call records tokens
  and timing, never content, under a `usage_scope(project, user, feature)` context variable.
  This feeds Insights, budgets and digests.
- **CPU-first choices.** Smaller retrieval for chat than for debug, follow-up suggestions in
  the same generation, a coverage gate that skips doomed model calls, and debug runs in the
  worker so a slow model never ties up an API request.

## 7. Retrieval

[knowledge/retrieval.py](../backend/app/knowledge/retrieval.py) combines three signals, all
filtered by project in SQL:

1. **Vector search**: cosine distance over pgvector embeddings.
2. **Exact matches** for identifiers that embeddings blur: backticked text, file paths,
   `snake_case` and `camelCase` names, Jira keys.
3. **Stack-trace frames**: [debugging/stacktrace.py](../backend/app/debugging/stacktrace.py)
   parses Python, JavaScript/TypeScript, Java/Kotlin/Scala and Go traces, including noisy OCR
   text. For each frame in the project's own code, the code chunk whose `File: path (lines a-b)`
   header covers the failing line is added as evidence, even when similarity would miss it.

Evidence is then trimmed to the model's context budget (`fit_to_context`). Ollama has no
tokenizer endpoint, so the budget is estimated at about 3 characters per token.

## 8. Main flows

### 8.1 Import (Workflow A)

```
upload → decode / extract (child process for PDF and Office) → parse (Slack, WhatsApp, JSON,
logs, docs) → Privacy Gateway → preview (24 h, uploader only) → confirm → chunk → embed
→ documents + chunks + name hashes
```

The raw upload lives in memory for one request. Only the redacted preview is stored.

### 8.2 Connector sync

```
cron every 15 min (or "Sync now") → queue sync_connector → refresh OAuth token if needed
→ fetch what changed since the cursor → per item: content hash unchanged? skip
  : Privacy Gateway → chunk → embed → store → advance cursor
```

- There's no review step: an admin adding a connector consents for the project.
- Each item is stored as soon as it's done, so an interrupted sync keeps its progress.
- Tokens are Fernet-encrypted at rest ([connectors/secrets.py](../backend/app/connectors/secrets.py)).
- **Code** connectors (local folders inside `CODE_ROOTS`, or GitHub repositories) chunk files
  with path and line headers, so answers cite `app/db.py lines 40-75`.
- **GitHub CI/CD** ([connectors/ci.py](../backend/app/connectors/ci.py)) stores one `ci`
  document per day of workflow runs and deployments. It also stores the **failed jobs' logs**:
  for up to 10 recently failed runs (3 jobs each), it keeps the failed step's output ending at
  GitHub's `##[error]` lines (last 150 lines or 12,000 characters), tagged with workflow file,
  commit, branch and step. These logs are redacted like any item, and the cursor remembers which
  job attempts were already read. This lets "why is CI failing?" cite the actual error, and it
  feeds the regression check. The live view
  ([connectors/ci_live.py](../backend/app/connectors/ci_live.py)) is cached for 60 s and shared
  by the UI, the agent and MCP.

### 8.3 Chat

```
question → gateway (+ project name hashes) → store → retrieve → stream from LLM
→ redact each sentence (StreamSanitizer) → SSE to browser → store answer, citations, follow-ups
```

### 8.4 Debug: the quick graph

[ai/graph.py](../backend/app/ai/graph.py):

```mermaid
flowchart LR
    S[sanitize_input] --> R[retrieve_evidence]
    R --> A[analyze_issue]
    A --> F[verify_findings<br/>quotes verbatim?]
    F --> C[verify_claims<br/>quote supports claim?]
    C -->|supported| M[mark_supported]
    C -->|weak: widen search| R
    C -->|no evidence| I[insufficient_evidence]
    C -->|model error| E[model_failure]
    M --> P[persist_result]
    I --> P
    E --> P
```

**How runs execute** ([debugging/runner.py](../backend/app/debugging/runner.py)). The API
authorizes, redacts and records the run, then queues `debug_run`. The worker runs the graph and
publishes each event (status, agent step, draft, done or error) to a **Redis Stream**. Any
member can attach to `GET …/debug-runs/{id}/events` from the start while it runs.

- An API restart or deploy doesn't stop a run.
- If the worker dies, arq retries the job and LangGraph resumes from its Postgres checkpoint.
- A failed run (a crash, or a model call that timed out) keeps its checkpoints and can be
  resumed (`POST …/debug-runs/{id}/resume`): from where it stopped, or from the state saved
  just before the failed model call, found in LangGraph's checkpoint history. Evidence and
  earlier steps are kept; only the failed step runs again.
- In-process runs (`DEBUG_RUNS_IN_WORKER=false`) that a restart cut off start again when the
  API comes back.
- Checkpoints are deleted when the run succeeds. An hourly sweep removes leftovers after
  `CHECKPOINT_RETENTION_HOURS`.

**"Seen before"** runs alongside: a vector match of the question against published
postmortems, with no model call, shown in about a second.

### 8.5 Investigate: the agent

[agent/graph.py](../backend/app/agent/graph.py):

```
sanitize → kickoff (broad search + postmortem lookup, no model call)
→ plan ⇄ act (up to AGENT_MAX_STEPS tool calls) → gather → analyze → verify quotes
→ verify claims → finish → persist → propose_issue
```

- **Tools** ([agent/tools.py](../backend/app/agent/tools.py)) are read-only and project-scoped:
  `search`, `read_document`, `similar_postmortems`, `incidents`, `ci_status`. Live CI data is
  redacted inside the tool.
- **Approvals** ([actions/service.py](../backend/app/actions/service.py)). If the person asked
  for an issue, `propose_issue` writes a pending `action_requests` row and the graph pauses at a
  LangGraph interrupt (run status `awaiting_approval`). A member approves (optionally editing)
  or rejects. The worker then resumes the graph (`debug_resume`). The database row, not the
  resume value, is the source of truth for the decision.

### 8.6 Screenshots

[media/screenshot.py](../backend/app/media/screenshot.py), `POST /projects/{id}/media/ocr`:

```
image → size checks → OCR in child process → lines in reading order → Privacy Gateway
→ redacted spans mapped back to OCR boxes and blacked out (padded; whole line if rotated;
  low-confidence text painted over) → stack trace parsed → short debug context
```

The person sees the masked image and edits the context before adding it to a question. That
question is then redacted again like any typed text. Nothing about the image is stored; an
audit event records only counts.

### 8.7 Voice

- **In**: `POST /media/transcribe`. Browser audio (WebM/Opus or MP4/AAC) is decoded in a
  child process to 16 kHz mono, transcribed by faster-whisper, and redacted. Project-specific
  vocabulary (from document titles) is passed as a prompt and used to correct terms.
- **Out**: `POST /speech`. Only redacted text is spoken. It's redacted once more, placeholders
  are read as "a redacted name", and Markdown and citations are tidied for speech.

### 8.8 Fix pull requests

[fixes/service.py](../backend/app/fixes/service.py):

```
propose (Chat answer or Debug report) → worker drafts edits (fix_draft)
→ member reviews diff, approves (optional: auto-merge when green)
→ worker opens PR on a new branch (fix_open_pr) → watcher follows its checks (fix_watch, every minute)
→ green + auto-merge: squash-merge → follow runs on the merge commit (the deploy) → done | failed
```

**Safety** ([fixes/edits.py](../backend/app/fixes/edits.py)). DevLens only stores redacted
code, so edits are exact search/replace pairs. Each search text must appear exactly once, and
identically, in both the redacted view and the real file, which proves it contains nothing that
was redacted. Replacements may not contain placeholders or anything secret-shaped. Edited
files must still parse (Python, JSON, YAML, TOML), and the change must be small.

DevLens never pushes to an existing branch. Failures come with the failed step's log,
redacted.

### 8.9 Issues, incidents, postmortems

- **Issues** ([issues/service.py](../backend/app/issues/service.py)): drafts built from stored,
  redacted answers, edited by a person, redacted again, then filed to GitHub or Jira (rich
  text as ADF). `issue_links` remembers what was filed from what.
- **Incidents** ([incidents/service.py](../backend/app/incidents/service.py)): chunk by chunk,
  the model extracts events. An event is kept only if its quote is verbatim in the chunk and
  its actor appears there. People's edits are never overwritten by a rebuild.
- **Postmortems**: drafted by the model from an incident
  ([postmortems/service.py](../backend/app/postmortems/service.py)), or instantly without a
  model from a debug run or fix PR
  ([postmortems/from_sources.py](../backend/app/postmortems/from_sources.py)). Publishing turns
  one into a knowledge document that Chat, Debug, "Find a fix" and "Seen before" all search.

### 8.10 The learning loop

[learning/](../backend/app/learning/). DevLens improves with use, without extra model calls:

| Module | Signal | Result |
|---|---|---|
| `recurring.py` | Near-duplicate debug questions (embedded once, grouped) | "Write this down once": open or create the postmortem |
| `autotests.py` | A debug report rated helpful, or turned into a postmortem | A test question whose expected document is the top cause's source |
| `regressions.py` | Error signatures of deployed fixes, checked against CI failure logs every 10 min | The fix is marked as regressed, with the log |
| `gaps.py` | Debug runs that ended "not enough evidence" | What to connect or import next |

### 8.11 MCP server

[mcp_server.py](../backend/app/mcp_server.py) exposes the agent's read-only tools at `/mcp`
over streamable HTTP. Each request needs a personal access token (Profile → MCP access) and acts
as its owner. It only works on projects whose admin turned on MCP access, which is off by
default, because results go to a model outside DevLens. Every call is audited.

## 9. Data model

Main tables in [db/models.py](../backend/app/db/models.py), grouped by purpose:

| Area | Tables |
|---|---|
| Identity and access | `users`, `refresh_tokens`, `password_reset_tokens`, `email_change_tokens`, `api_tokens`, `projects`, `project_members`, `project_invites`, `audit_events` |
| Knowledge | `documents`, `chunks` (embedding `vector(768)`), `pending_imports`, `project_name_hashes`, `connectors` |
| Assistant | `conversations`, `chat_messages`, `debug_runs`, `answer_feedback`, `action_requests` |
| Incidents and fixes | `incidents`, `incident_events`, `incident_links`, `postmortems`, `issue_links` |
| Quality and cost | `eval_questions`, `eval_runs`, `eval_results`, `model_usage`, `model_prices` |
| Digests | `digests`, `digest_subscriptions` |

Plus LangGraph's checkpoint tables. Migrations live in
[backend/alembic/versions/](../backend/alembic/versions/) and apply on API startup.

**What's stored is always redacted.** Raw uploads, unredacted questions, raw model output,
participant names in clear, plaintext tokens and passwords are never stored. Link and refresh
tokens are SHA-256 hashed, passwords are argon2. Usage and audit rows hold metadata, never
content.

## 10. Background jobs

Queued jobs ([core/jobs.py](../backend/app/core/jobs.py), arq on Redis) survive API restarts
and are retried if the worker stops mid-job.

| Job | Trigger |
|---|---|
| `debug_run`, `debug_resume` | A debug or investigate run; resuming after an approval |
| `sync_connector` | "Sync now", or `sync_due_connectors` |
| `incident_timeline`, `postmortem_draft`, `digest`, `eval_run` | Started from the UI or the digest schedule |
| `fix_draft`, `fix_open_pr` | Fix PR proposal and approval |
| `email` | Invites, resets, digests, budget alerts |

| Cron | Schedule |
|---|---|
| `retention` (expired imports, links, sessions, stale evals, checkpoints, budget alerts) | Hourly, and at startup |
| `sync_due_connectors` | Every 15 minutes |
| `fix_watch` | Every minute |
| `regression_check` | Every 10 minutes |

## 11. Security

- **Auth**: argon2 passwords; short-lived JWT access tokens; rotating refresh sessions
  (30 days). Each request looks the user up, so deleted accounts and "sign out everywhere"
  take effect immediately.
- **Authorization**: `require_project_access(min_role=…)` on every project route
  (admin / member / viewer). The UI only hides what the API would refuse.
- **Rate limiting**: Redis sliding window (Lua, Redis clock) that **fails closed**. If Redis
  is down, limited endpoints return 503.
- **Errors**: 422 responses list field names only. 500 responses return an `error_id`. Logs
  record exception types, never messages or content.
- **Outbound**: Ollama, SMTP, and the connected providers' APIs, using tokens the admin
  granted.
- **At rest**: connector tokens are Fernet-encrypted. Debug run checkpoints are
  encrypted at rest (AES-256-GCM, `CHECKPOINT_SECRET_KEY` or a key derived from `JWT_SECRET`), including the plain text values LangGraph would otherwise store as readable JSON
  ([ai/checkpointing.py](../backend/app/ai/checkpointing.py)). Both hold only what's needed:
  checkpoints are already redacted and short-lived, so this is defense in depth for dumps and
  backups.

## 12. Observability

[core/telemetry.py](../backend/app/core/telemetry.py). Telemetry never includes content.

- **Logs**: plain text in development, JSON (`LOG_FORMAT=json`) in production. Each line
  carries the `X-Request-ID` and the trace id.
- **Traces and metrics**: OpenTelemetry over OTLP/HTTP, enabled when
  `OTEL_EXPORTER_OTLP_ENDPOINT` is set. Covers HTTP requests, SQL (placeholders only), outgoing
  HTTP, Redis, every LangGraph node (`traced_node`) and every model call (duration, tokens,
  status).
- With `--profile monitoring`, the `lgtm` container provides Grafana, Tempo, Loki and
  Prometheus on `localhost:3000`.

## 13. Deployment

```
internet ──► web (Caddy :80/:443, automatic HTTPS) ──► api ──► postgres, redis, ollama
                                                        worker ──┘
             lgtm (Grafana :3000, localhost only) ◄── OTLP from api and worker
```

Everything runs from one `docker-compose.yml` on one machine, using profiles:

- No profile starts PostgreSQL and Redis, for development.
- `app` adds api, worker and web.
- `ollama` adds the model server and a one-off model pull.
- `monitoring` adds LGTM.

The recommended free host is Oracle Cloud's Always Free Ampere A1 (4 ARM cores, 24 GB). See
[DEPLOY.md](../DEPLOY.md).

## 14. Extending DevLens

- **New connector**: implement `sync(config, secret, cursor) -> SyncResult` and
  `test(config, secret)` in `connectors/<name>.py`, then register a `Source` in
  [connectors/sync.py](../backend/app/connectors/sync.py). The sync engine handles redaction,
  hashing, chunking, embedding and progress.
- **New graph step**: add a node wrapped in `traced_node`. Keep state redacted: redact any model
  output inside the node before returning it.
- **New agent or MCP tool**: add a read-only, project-scoped function to
  [agent/tools.py](../backend/app/agent/tools.py) that returns only redacted text.
- **Anything that sends data out**: route it through an `action_requests` approval or a
  person-confirmed draft, and redact again before sending.
- **Anything that parses outside bytes**: do it in a child process with time and memory limits,
  following `knowledge/extract.py` or `media/ocr.py`.

## 15. Known limitations

- **CPU-only inference is slow.** A 7B model reads at about 10 tokens/s and can time out on
  long debug runs; 3B is about twice as fast. Run the worker so slow runs don't block requests.
- **Name detection** depends on English NER, so non-English names can be missed. That's why
  imports have a review step. Name hashes are brute-forceable for short names.
- **Pseudonyms are per import**, so `<PERSON_1>` in two documents may be different people.
- **CI failure logs are tails, not whole logs.** Only the failed step's last 150 lines are kept,
  for the 10 most recent failed runs per sync. An error whose cause printed earlier in the job
  may be cut off, and logs GitHub has expired (410) are skipped.
