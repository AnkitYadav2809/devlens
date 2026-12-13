# DevLens: Product and Feature Reference

> Self-contained reference for an LLM or a new reader. Describes what the code does as of this
> writing. Where something is partial or missing, it says so. Numbers are code defaults; many are
> configurable (see Configuration reference).

---

## 1. What DevLens is

DevLens is a self-hosted, privacy-first debugging assistant for software teams. A team imports
its chat exports (Slack, WhatsApp, Telegram, Discord JSON or WhatsApp text), logs and documents
into a project; DevLens redacts secrets and personal data with a deterministic **Privacy
Gateway** before anything is stored or shown to a model, then indexes the sanitized text for
retrieval. Team members can then **chat** with the project's knowledge (streamed, cited
answers), run **debug analyses** that return root causes where every claim must quote its
evidence verbatim and be judged to support the question, build **incident timelines** and
postmortem drafts, receive **weekly digests**, and track **usage, cost and answer quality**.

- **Target users:** engineering teams (developers, on-call/SRE, tech leads) who debug from
  scattered chat threads and logs and cannot send that content to a hosted AI service.
- **Core promises:**
  1. **Data stays local.** All models run in a local Ollama server; the database stores only
     sanitized text. The raw upload is never written anywhere.
  2. **Answers only from verified evidence.** Debug reports drop any root cause whose quotes
     are not verbatim from retrieved chunks or that a second model check says the evidence
     does not support. If evidence does not cover the question, DevLens says so instead of
     guessing. (Chat answers are cited but not claim-verified; see Chat.)

Stack: FastAPI (Python 3.12) backend, React + TypeScript (Vite) frontend, PostgreSQL 16 +
pgvector, Redis (rate limiting only), Ollama (local LLM + embeddings), LangChain for model
calls, LangGraph for the debug workflow, Microsoft Presidio + spaCy for PII detection.

---

## 2. Core concepts / glossary

| Term | Meaning |
|---|---|
| **User / account** | Email + password (argon2-hashed). Optional display name shown to project members, never sent to a model. |
| **Project** | Workspace that owns knowledge, chats, debug runs, incidents, digests, budgets, prices, eval questions. All data is project-scoped; deleting a project cascades everything (including its audit log). |
| **Member / role** | A user's membership in a project with role `admin`, `member` or `viewer` (ranked; each includes the rights of the ones below). |
| **Invite** | Emailed, single-use link to join a project with a given role; bound to the invited email address. |
| **Import preview** (`PendingImport`) | Result of uploading a file: the sanitized text plus redaction counts, visible only to the uploader, stored until confirmed, discarded or expired (24 h). |
| **Sanitized text** | Text after the Privacy Gateway: secrets and PII replaced by placeholders. The only form of user content that is stored or sent to a model. |
| **Placeholder** | Redaction token in angle brackets: `<PERSON_1>`, `<PERSON_2>` (stable per known chat participant within one import), `<PERSON>` (generic/unknown or ambiguous person), `<EMAIL_ADDRESS>`, `<PHONE_NUMBER>`, `<AWS_ACCESS_KEY>`, `<CONNECTION_STRING>`, etc. The UI highlights them as "Redacted by the Privacy Gateway". Models are told to keep them as written and never guess real values. |
| **Document** | A confirmed import: title, source type (`chat`, `log`, `code`, `doc`), sanitized content, creator. |
| **Chunk** | A ~1,200-character piece of a document (150-char overlap) with a 768-dim embedding, stored in pgvector. The unit of retrieval and citation. |
| **Name hash** | Keyed HMAC-SHA256 of a chat participant's name and its parts, stored per project after a confirmed import, so later typed text (e.g. lowercase "bob") is redacted too. |
| **Evidence** | Chunks retrieved for a question by vector similarity, always restricted to the project in SQL. |
| **Debug run** | One debug analysis: sanitized question, status (`running`, `supported`, `insufficient_evidence`, `error`, `abandoned`), and a structured report. Shared with the whole project. |
| **Claim check** | Second model call per root cause: does the cited evidence support this claim *as an answer to the question asked*? Result `supported` or `unchecked` (kept, flagged); unsupported causes are dropped. |
| **Knowledge gap** | A debug run that ended `insufficient_evidence`: a question the project's knowledge couldn't answer; surfaced as "what to import next". |
| **Conversation** | A chat thread in a project, private to the user who started it; holds messages with citations and follow-up suggestions. |
| **Citation** | `[n]` marker in a chat answer mapped to source n (document, chunk, title, excerpt ≤ 400 chars). |
| **Incident** | A titled problem record (status open/resolved, optional severity low/medium/high/critical, summary) with a timeline of events extracted from chosen documents or added by hand. |
| **Incident event** | Timeline entry: time as written, optional ISO time, actor, type (report, investigation, change, deploy, fix, decision, resolution, communication, other), one-line description, verbatim excerpt, source document/chunk, origin `model` or `manual`. |
| **Digest** | Weekly (or admin-requested preview) summary of a project: counts plus model-extracted issues, decisions and open questions, each with a verbatim quote. Emailed to subscribed members. |
| **Evaluation** | Saved test questions with expected keywords and optional expected document; an evaluation run re-asks them against a chosen Ollama model and scores answers deterministically. |
| **Model usage** | Per-call metadata (feature, model, tokens, latency, status, user, project); never content. Basis of usage/cost dashboards and budgets. |
| **Audit event** | Metadata-only record of who did what and when (no content). |

---

## 3. Features

### 3.1 Accounts, sessions and profile

**What it does:** sign up, sign in, stay signed in for 30 days of use, manage profile and
security, delete the account.

**How it works**
- **Register / sign in** (`/` login page): email + password. Registration is open (anyone who
  can reach the server can create an account). Password 12–256 chars at registration/change.
  Emails are lower-cased. Login is constant-time with respect to whether the email exists
  (a dummy argon2 hash is verified for unknown emails).
- **Tokens:** sign-in returns a JWT access token (HS256, 15 min, claims `sub`, `iat`, `exp`,
  `type=access`) and sets a refresh token in cookie `devlens_refresh` (HttpOnly,
  SameSite=Strict, path `/api/v1/auth`, 30 days, `Secure` if `COOKIE_SECURE`).
- **Refresh rotation:** each `POST /auth/refresh` revokes the presented token and issues a new
  one in the same "family" (sliding 30-day expiry). Presenting an already-rotated token
  revokes the whole family (theft detection), except within a 30-second grace window when the
  family still has a live successor (two tabs refreshing at once).
- **Frontend session handling:** access token kept in `sessionStorage` (not localStorage);
  a localStorage flag only hints a refresh cookie may exist. On any 401 the client performs
  one shared refresh and retries; new tabs restore the session via refresh.
- **Every request** re-loads the user: deleted accounts lose access immediately; tokens issued
  before `password_changed_at` or `sessions_revoked_at` are rejected.
- **Password reset:** "Forgot password?" emails a single-use link valid 30 min. The response is
  identical whether or not the account exists and the email is sent after the response.
  Resetting invalidates all outstanding reset links, revokes every session, and starts a new
  one.
- **Profile page** (`/profile`): display name (≤ 100 chars); change email (requires password;
  confirmation link to the new address valid 24 h; the old address is notified); change
  password (requires current password; signs out every other session, this one continues);
  "Sign out everywhere" (revokes all refresh tokens and all live access tokens, including the
  current one); per-project weekly-digest opt-in/out; account deletion.
- **Account deletion** (requires password and an "I understand" checkbox): deletes projects
  where the user is the only member; refused (409) while the user is the last admin of a
  project with other members ("Make someone else an admin first: …").
- Only SHA-256 hashes of emailed link tokens (reset, invite, email change, refresh) are stored.
- Without `SMTP_HOST`, emails are written to the backend log instead of sent.

**Limits:** login/register/forgot-password: 5 per minute per email; email change: 5/min per
user; reset-password: 50/min globally; refresh: 600/min globally. No SSO/OAuth sign-in (planned).

### 3.2 Projects, roles and invites

**What it does:** projects are team workspaces; roles control what each member can do.

**How it works**
- Any signed-in user can create a project and becomes its admin. Projects list (`/`) shows the
  user's projects and roles.
- **Permissions** (enforced in the API by `require_project_access(min_role)`; non-members get
  404 so project existence isn't leaked; insufficient role gets 403; the UI hides what the API
  would refuse):

| Capability | Admin | Member | Viewer |
|---|:-:|:-:|:-:|
| View overview, knowledge list, debug history, incidents, members, digests, model prices | ✓ | ✓ | ✓ |
| Chat (own private conversations), run debug analyses | ✓ | ✓ | ✓ |
| Rate answers (feedback), manage own digest subscription, leave project | ✓ | ✓ | ✓ |
| Delete own debug runs | ✓ | ✓ | ✓ |
| Import documents (upload, confirm, discard) | ✓ | ✓ | |
| Delete documents they imported | ✓ | ✓ | |
| Create/edit incidents, add/edit/reorder/delete events, rebuild timelines, resolve/reopen | ✓ | ✓ | |
| Delete incidents they created | ✓ | ✓ | |
| Add/delete evaluation questions, start evaluation runs | ✓ | ✓ | |
| Delete anyone's documents, debug runs, incidents | ✓ | | |
| Invite, revoke invites, remove members, change roles | ✓ | | |
| Rename/delete project, view audit log, see recent-activity feed on Overview | ✓ | | |
| Request a digest preview, set budgets and model prices | ✓ | | |
| See other people's names in per-person usage breakdowns | ✓ (own projects) | | |

- **Admin invariants:** a project always keeps at least one admin; demoting or removing the
  last admin is refused (409). Anyone may leave.
- **Invites** (Members page, admin): enter email and role (admin/member/viewer). An emailed link
  `/invite/{token}` is valid 7 days. A new invite to the same email replaces the previous open
  one. Inviting an existing member is refused. The public invite page shows project name, role,
  inviter and whether an account exists, then asks the person to sign in or register **with
  the invited email**; acceptance by any other account is refused (403). Pending invites are
  listed and revocable. Invite creation is rate-limited (10/min per admin); invite preview
  60/min globally.

**UI:** project sidebar with "Workspace" (Overview, Chat, Debug, Import, Incidents, Knowledge,
Debug history) and "Manage" (Members, Settings). Settings (admin): rename, recent audit
activity, delete project.

### 3.3 Imports and the Privacy Gateway (Workflow A)

**What it does:** turns uploaded chats, logs and documents into searchable, sanitized project
knowledge, with a human review step before anything is indexed.

**Flow**
1. **Upload** (Import tab, member+): drag/drop or browse a `.txt`, `.md`, `.log` or `.json`
   file (≤ 1,000,000 bytes, UTF-8, BOM tolerated); optional title (defaults to file name) and
   source type (Chat, Log, Code, Document, or "Detect type from file"). Button: "Scan and preview".
2. **Parse:**
   - `.json` is treated as a chat export: either a list of messages or an object with a
     `messages` list (fits Slack, Telegram, Discord exports). Text from keys `text`, `content`,
     `message`, `body` (Telegram's list-of-fragments text is flattened); author from
     `user_name`, `author`, `sender`, `from`, `user`, `name` (or a nested `display_name`/`name`/
     `username`); time from `timestamp`, `date`, `time`, `ts`. Output lines `"<time> <author>: <text>"`.
   - Other files are scanned for **WhatsApp text export** headers, iOS
     (`[3:38 pm, 5/10/2026] Name: text`) and Android (`5/10/26, 3:38 pm - Name: text`), not
     anchored to line starts (copied chats often lose line breaks). If senders are found the
     file is treated as a chat.
   - In chats, `@Mentions` of capitalized names (up to 3 words; not `@all`) are added as known
     people. Mentions are ignored in non-chat files (so `@Override` isn't a person).
3. **Privacy Gateway** (deterministic, no LLM) detects and redacts:
   - **Secrets (regex):** private key blocks, AWS access keys (`AKIA`/`ASIA`), GitHub tokens
     (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`), Slack tokens (`xox[abprs]-`), OpenAI-style keys
     (`sk-…`), JWTs, connection strings with credentials (`scheme://user:pass@host`), Bearer
     tokens, and assignments like `password=`, `secret:`, `api_key=`, `access_token=`,
     `auth_token=` with ≥ 6-char values.
   - **Known names:** every chat participant and mention is redacted case-insensitively
     wherever their full name or any meaningful part (≥ 3 chars, not a digit, not an
     honorific/stopword such as sir, ji, bhai, mr, dr, team, admin) appears. Each person gets a
     stable `<PERSON_n>` in first-appearance order; a name part shared by two people becomes
     `<PERSON>`.
   - **PII via Presidio (spaCy `en_core_web_lg`, score ≥ 0.5):** PERSON, EMAIL_ADDRESS,
     PHONE_NUMBER, CREDIT_CARD, IBAN_CODE, IP_ADDRESS, US_SSN, LOCATION. Lowercase PERSON/LOCATION
     hits are ignored (spaCy mislabels romanized Hindi and other non-English words); a model
     PERSON/LOCATION guess overlapping a known name yields to the known name.
   - **Extra phone regexes:** international `+CC …` formats and 10-digit Indian mobiles
     without country code (Presidio misses these).
   - Overlapping spans are merged; replaced by `<ENTITY_TYPE>` placeholders.
   - The title is also sanitized (file names can contain names or ticket ids), using the
     project's stored name hashes.
4. **Preview:** stored sanitized text + per-type redaction counts (people counted as PERSON
   overall) + pending name hashes; expires after 24 h. Shown only to the uploader with
   redactions highlighted ("Nothing redacted — check the text below" when counts are zero).
   An audit event `import_previewed` records only the counts.
5. **Review, then Confirm or Discard.** Confirm ("Confirm and import"): text is split into
   chunks (1,200 chars, 150 overlap), an invariant check refuses any chunk still matching a
   secret pattern, chunks are embedded (`nomic-embed-text`, 768 dims verified), and a
   Document + Chunks are stored. The import's name hashes are added to the project. If the
   embedding model is down, the preview is kept and the user gets a retryable 502. Discard
   deletes the preview.

**Name hashing:** HMAC-SHA256 with a key derived from `JWT_SECRET`, over the lower-cased,
whitespace-normalized full name and each meaningful part. Later text typed in the project
(chat and debug questions, incident titles/summaries/events, feedback comments, eval questions
and keywords, import titles) is scanned by hashing every run of 1–4 words and redacting
matches as `<PERSON>`. Documented as a redaction safeguard, not a secret store (short names
can be brute-forced from a name list).

**Knowledge tab:** lists documents (title, type, chunk count, import date) with delete
(own for members, any for admins; chunks cascade).

**Limits:** upload and confirm share a rate limit of 10/min per user. Text files up to 1 MB
(spaCy's 1M-character ceiling); PDF and Office files (`.pdf .docx .xlsx .pptx`) up to
`DOCUMENT_MAX_BYTES` (25 MB). No images, archives, scanned PDFs (no OCR) or old `.doc/.xls/.ppt`.

### 3.4 Debug analysis (Workflow B, LangGraph)

**What it does:** given a bug description, returns an evidence-backed root-cause report, or
explicitly says the project's knowledge isn't enough.

**UI:** Debug tab: a text box ("e.g. Checkout returns 500 errors since this afternoon's
deploy…") with the note that secrets and personal data are redacted first. While it runs, a
live step list (redacting → searching → analyzing, with "Reading about N tokens of evidence" →
checking quotes → checking claims) and then a dashed "Draft: nothing here is verified yet" box
that fills in as the model writes; then the verified report. Leaving the page doesn't stop the
run. Results render as a report;
Debug history tab lists the project's last 100 runs for the whole team, with delete.

**Pipeline**
1. API: authenticate → project membership (viewer+) → rate limit (10/min per user) →
   sanitize question with project name hashes (≤ 10,000 chars) → create `debug_runs` row
   (`running`); its id is the LangGraph thread id.
2. `sanitize_input`: invariant check; fails if any secret pattern survived.
3. `retrieve_evidence`: pgvector cosine search in the project, top 8 chunks (16 on the retry),
   then trimmed to fit the context window: budget = (`OLLAMA_NUM_CTX` − 2,500 reserve tokens)
   × 3 chars/token − question length, ~100 chars header per chunk.
4. `analyze_issue`:
   - **Term-coverage gate (no model call):** extract question terms (lowercased words ≥ 3
     chars or numbers, minus a stopword list and placeholders). If there are ≥ 2 terms and
     fewer than one third appear in the evidence (words ≥ 6 chars match on their first 5
     letters, so "exhaustion" matches "exhausted"), skip the model. Rationale: vector search
     always returns *something*, and a small model would confidently answer about the wrong
     problem.
   - Otherwise call the LLM with the evidence (marked as untrusted data) and structured-output
     instructions for a `DebuggingReport`: `summary`, `likely_causes[]` (each `cause`,
     `confidence` 0–1, `explanation`, `evidence[]` of `{document_id, chunk_id, excerpt}`),
     `suggested_fixes[]`, `verification_steps[]`, `limitations[]`. Timeout 120 s.
   - The report is run through the Privacy Gateway **before** entering graph state, so
     checkpoints never hold raw model output. Timeouts or malformed output → `model_error`.
5. `verify_findings` (**verbatim citation check**): a cause is kept only if it has ≥ 1
   citation and every citation points at a retrieved chunk and its excerpt appears verbatim
   (whitespace/case-normalized) in that chunk.
6. `verify_claims` (**claim check**, LLM, run in parallel per cause): asks whether the cited
   chunks directly back the claim *and* the claim answers the question asked (a
   well-evidenced claim about a different system fails; "when unsure, not supported").
   Supported → `claim_check: "supported"`; unsupported → dropped; check failed/timeout → kept
   with `claim_check: "unchecked"`. Limitations gain notes like "2 proposed cause(s) were
   removed…" / "could not be checked…".
7. `route_result`: causes remain → status `supported`; model error → status `error`;
   no causes and first attempt → retry retrieval with a wider search (16 chunks);
   after 2 attempts → `insufficient_evidence` (report = null).
8. `persist_result`: store status + sanitized report; audit event `debug_run`.
9. On success the run's checkpoints are deleted immediately. If the graph crashes or the model
   call fails, the run is marked `error` and its checkpoints are kept until the hourly sweep
   (> 24 h), so it can be resumed from the failed step (see "Resuming a failed run" below).
   Runs stuck `running` > 24 h become `abandoned`.

**Resuming a failed run:**
- A run that fails keeps its checkpoints, and its author or an admin can **resume** it
  (`POST /projects/{id}/debug-runs/{run_id}/resume`, or **Resume** in Debug and Debug history).
  A run cut off partway carries on from where it stopped; a run whose model call failed (a
  timeout or unusable output) carries on from the state saved just before that call. Either
  way the evidence and earlier steps are kept and only the failed step runs again.
- With `DEBUG_RUNS_IN_WORKER=false` (runs in the API process), runs a restart cut off are
  started again when the API comes back.

**Insufficient-evidence behaviour:** the UI shows "Not enough evidence in this project's
knowledge to answer." These runs feed "knowledge gaps" on Overview and in digests.
Other states: "The model failed or timed out. Try again, or use a smaller model." (with
**Resume from where it stopped** while its checkpoint is kept),
"This run was interrupted before it finished.", "Still running…".

**Report UI:** status line ("Evidence-backed findings" for `supported`); summary; "Likely
causes" each with a "Claim verified" or "Unchecked" badge, model-confidence bar (%),
explanation and quoted evidence with document title; suggested fixes; how to verify;
limitations; thumbs up/down. Placeholders are highlighted throughout.

**Roles:** any member incl. viewer can run and see all project runs; delete own (admins any).

### 3.4a Investigate mode (agent)

- A switch on the Debug page: **Quick analysis** (one search, then the analysis) or
  **Investigate**, where a LangGraph agent chooses tools before the analysis.
- Opening steps, always: search everything, check past postmortems. Then up to
  `AGENT_MAX_STEPS` (default 3) steps the model chooses: search code, search commits and
  CI/deploy history, read more of a document found earlier, live CI/CD status, recent
  incidents, past postmortems, or finish.
- Tools are read-only and project-scoped; the model's chosen inputs and reasons are redacted.
- Everything found goes through the same analysis, verbatim-quote check and claim check as Quick
  analysis. Live results (CI/CD, incidents) are citable, labelled by title.
- Each step streams live (tool, input, reason, what it found) and is saved with the run; Debug
  history marks agent runs and shows the steps under "How it investigated".
- Several minutes on a CPU model; 5 investigations a minute per person.

### 3.4b MCP server

- `/mcp` (streamable HTTP) lets MCP clients (Claude Code, Claude Desktop, Cursor) use DevLens.
- Tools, all read-only: `list_projects`, `search_knowledge` (optionally by source type),
  `read_document` (paged), `find_similar_postmortems`, `list_incidents`, `ci_status`.
- Auth: personal access tokens (Profile → MCP access): `dlp_` + 256 random bits, only the
  SHA-256 stored, shown once, optional expiry, revocable, at most 10 active per person.
- Each project's admin must turn MCP access on (Settings); off by default. Calls need project
  membership, are rate-limited (60/min per token) and audited (`mcp_tool`).

### 3.5 Chat assistant

**What it does:** conversational Q&A over the project's knowledge, streamed with live
progress, inline citations and suggested follow-up questions.

**How it works**
- Conversations are **private to their creator** (others get 404). Any role can chat. The
  first question becomes the title (first 80 chars). Message ≤ 4,000 chars.
- `POST …/messages` returns **Server-Sent Events**:

| Event | Data |
|---|---|
| `status` | `{step, state, detail}`; steps `privacy` → `search` → `read` → `write` → `cite`, each `active` then `done`. Details e.g. "3 items redacted"/"Nothing to redact", "5 passages from 2 documents", "2 sources cited". |
| `user_message` | `{id, content, redactions}`: the stored, redacted question. |
| `token` | `{text}`: next sanitized piece of the answer. |
| `done` | `{id, citations, suggestions, elapsed_ms}` |
| `error` | `{detail}`: safe message ("The model took too long…" or generic); details only in server log. |

- **Steps:** (1) sanitize question with project name hashes and store it; (2) retrieve top 5
  chunks using the previous user question + current question (so "why?" follow-ups retrieve
  well, without an extra model call), trimmed to the context budget (last 6 history messages,
  each clipped to 1,500 chars, count against it); (3) prompt lists the project name, up to 30
  document titles and numbered sources (untrusted data), instructs `[n]` citations, say
  plainly when sources lack the answer and suggest what to import, never guess placeholders;
  (4) stream.
- **Sanitized streaming:** model output is buffered and released at sentence/line boundaries
  (or at a space after 400 chars); each piece passes the Privacy Gateway before reaching the
  client or the database.
- **Follow-up suggestions:** the model ends with a `FOLLOW_UPS:` line (tolerant of variants
  like `**Follow-ups:**`); the server strips it from the answer, parses up to 3 questions
  (8–150 chars, de-duplicated, placeholders like "Question 1" rejected) and falls back to:
  "What evidence supports this?", "Are there related issues in this project?", "What is still
  unclear or unresolved?". Shown as "Suggested questions" under the last answer.
- **Citations:** `[n]` markers within range map to `{n, document_id, chunk_id, title,
  excerpt}`; out-of-range markers are ignored.
- **Regenerate:** `POST …/regenerate` deletes the last assistant answer and streams a new one
  to the same stored question (no privacy step). 409 if nothing to regenerate.
- **Empty project:** answers "This project has no imported knowledge yet…" without a model call.
- **UI:** conversation list ("Your chats are private to you."), empty-state starters
  ("Summarize this project", "What problems have been reported?", "What decisions were made,
  and why?", "Who is working on what?"), collapsible step list ("Show steps"), animated text,
  Copy, Regenerate, quick actions "Explain simpler" and "Next steps" (send canned
  follow-ups), Stop (client aborts the stream; shows "Stopped before answering."),
  redaction highlighting, thumbs up/down.
- **Not claim-verified:** chat answers are grounded by prompt and cited, but not checked like
  debug reports. Use Debug for evidence-checked root causes.

**Limits:** 10 messages/min per user (shared with regenerate); model timeout 120 s per answer.

### 3.6 Feedback

- Thumbs up/down on chat answers (only the asker can rate, since chats are private) and on
  debug runs (any project member). Rating 0 clears. One rating per user per target (upsert).
- Thumbs-down reasons: Wrong answer, Not backed by sources, Incomplete, Privacy concern, Other;
  optional comment ≤ 1,000 chars, sanitized ("Redacted like everything else"). UI notes
  feedback is visible to project admins.
- Feeds Quality dashboard, Overview helpful rate and digests.

### 3.7 Evaluations

**What it does:** regression-tests chat answer quality across models and prompt versions.

- **UI:** Insights → Quality → evaluation section: pick project, add test questions (question
  3–2,000 chars, up to 10 expected keywords, optional expected document), choose an installed
  Ollama chat model, "Run evaluation", view runs and per-question results.
- **Run:** one at a time per project (409 otherwise), 5 starts/min per user; refuses models not
  installed in Ollama (if Ollama is reachable). Runs in the background, re-asking each question
  through the same retrieval + chat prompt (no history). Each question has the 120 s timeout;
  a failed question scores 0 and the run continues.
- **Scoring (deterministic):** checks = cited ≥ 1 source; each keyword appears
  (case-insensitive); expected document is cited (if set). Score = share of checks passed;
  passed = all checks pass. Run records totals, passed, average score, average latency,
  tokens, and `prompt_version` (first 8 hex of SHA-256 of the chat prompt) so runs from
  different prompts aren't compared blindly.
- Questions and keywords are sanitized on save. Runs stuck `running` > 6 h are marked `error`.
- **Roles:** view (viewer+); add/delete questions and run (member+).

### 3.8 Insights: usage & cost, quality, budgets and alerts

**Location:** top-level `/insights` (Usage & cost, Quality), shared filter row: date range
(7/30/90 days or custom, ≤ 366 days), projects, feature, model, person; filters are in the URL.
Spans all projects the user belongs to. Project sidebar links to it pre-filtered.

**Usage recording:** a LangChain callback on the chat model records every LLM call
(feature, model, prompt/completion tokens, latency, status ok/error/timeout, user, project,
reference id). Features: `chat`, `debug_analysis`, `claim_check`, `timeline`, `digest`,
`eval`, `embedding`. Embedding tokens are estimated (≈ 4 chars/token; Ollama doesn't report
them) and marked as estimated. No prompts or answers are logged.

**Usage & cost dashboard:** requests, tokens (in/out), cost, average and p95 response time
(generation calls only), failure rate, each with deltas vs the previous equal period; daily
usage by feature (click a day to see its calls); breakdowns by feature, model, project, person
(click to filter); per-project monthly budget status; recent calls table (metadata only, up to
500); CSV export (up to 50,000 rows).

**Cost model:** cost = tokens × the project's admin-set price per 1K input/output tokens
**at current prices** (changing a price re-costs history). Local models default to $0;
entering a hosted model's prices shows what the same usage would cost there. Model names
normalized (`llama3` = `llama3:latest`).

**Budgets and alerts** (admin, BudgetModal): monthly USD budget (≥ $0.01) and/or monthly token
budget, plus the per-model price table. The hourly maintenance job emails the project's admins
once when month-to-date usage (the higher of cost-share and token-share) crosses 80% and once
at 100%; alerts reset each month and when the budget is changed; an audit event
`budget_alert` is logged by "system".

**Quality dashboard:** helpful-answer rate (thumbs-up share) with previous-period delta,
per-day trend, split chat vs debug, thumbs-down reasons, recent 25 thumbs-down with links back
to the answer, plus evaluations.

**Visibility rules:** everyone sees project totals. Per-person names appear only for projects
the viewer administers (and for themselves); otherwise grouped as "Other members". Filtering
by another person only works where you're admin. In thumbs-down lists, chat answer text shows
only to its author; comments show to the author and project admins; debug questions show to
any member.

### 3.9 Project overview

Landing page per project (viewer+), date range default last 30 days (≤ 366), in the browser's
time zone:
- Chat questions and debug analyses per day; helpful-answer rate; deltas vs previous period.
- Knowledge: document and chunk counts, last import, documents by type; empty-state prompts to
  import first.
- Open incidents (count + 6 most recent with event counts and build status).
- **Knowledge gaps:** count and 8 latest `insufficient_evidence` debug questions, plus count of
  chat answers with no citations.
- Spend this month vs budget (tokens and cost).
- Latest digest with highlights (Issues raised, Decisions, Still open), "Email me" subscription
  toggle, admin "Preview, week to date" button.
- Recent activity (last 8 audit events), admins only.

### 3.10 Incidents, timelines and postmortem export

**What it does:** builds a "who did what, when" timeline from an incident's chats and logs and
exports a Markdown postmortem draft.

**How it works**
- **Create** (member+, 10/min): title (3–200 chars, sanitized), optional severity, up to 20
  source documents. "Create and build timeline" or "Create without a timeline".
- **Generation (background, with progress n/total):** chunks of the chosen documents in
  document order then chunk order (max 120 chunks) are each sent to the LLM with the incident
  title, asking for relevant events (time as written, ISO time only if unambiguous, actor as
  written, type, one-sentence description, verbatim excerpt). Each event is **kept only if its
  excerpt (≥ 4 chars) appears verbatim in that chunk**; the actor must appear in the chunk,
  else the speaker of the quoted chat line is used (bare `PERSON_2` gets brackets restored).
  Duplicate quotes from overlapping chunks are removed. A failing chunk is skipped. All events
  pass the Privacy Gateway; then the LLM writes a 2–3 sentence summary (≤ 2,000 chars). UI:
  "Each passage takes a few seconds on a local model. You can leave this page."
- **Editing:** add, edit, delete and reorder (move up/down) events; edited events become
  `manual` ("added by hand"); edit title, summary, severity; Mark resolved / reopen (audited).
  All typed text is sanitized.
- **Rebuild** (optionally with a new document set): replaces model events, keeps manual ones
  (appended after). 409 if a build is already running.
- **Export:** `GET …/export.md` and UI copy/download: title, status, severity, summary, timeline
  bullets with time, type, actor, description and the quoted source with document title;
  footer "Names and secrets are redacted."
- Builds stuck > 45 min are marked `error` by maintenance.
- **Roles:** view (viewer+); create/edit (member+); delete own (member) or any (admin).

### 3.11 Weekly digests

- **Schedule:** every `DIGEST_WEEKDAY` (0 = Monday) from `DIGEST_HOUR` in `DIGEST_TIMEZONE`, the
  hourly maintenance job creates a digest for each project covering the **previous
  Monday–Sunday**. A unique key (project, period start, kind) means multiple workers can't
  create/send the same digest. Digests are generated sequentially (one local model).
- **Content:** new documents; chat question count; debug analyses and how many went unanswered;
  up to 5 knowledge-gap questions; thumbs up/down; incidents opened/resolved and currently open;
  tokens and cost; and up to 5 each of **issues, decisions, open questions** extracted by the
  LLM from up to 20 chunks of that week's new imports. Each highlight must cite a valid source
  number and quote it verbatim (≥ 4 chars) or it's dropped; highlights are sanitized. If the
  model fails, the numbers still go out.
- **Delivery:** plain-text + HTML email to every project member who hasn't opted out (default
  subscribed), linking to the project's Overview. **Quiet weeks** (no new docs, questions, runs,
  or incident changes) are recorded but not emailed.
- **Preview** (admin): generates "this week so far" and emails only the requester; one preview
  per week replaces the previous; 409 if a digest is already generating.
- Opt-out per project on Overview ("Email me") or Profile. Digest history: last 12 per project.
- Stuck digests (> 45 min `generating`) are marked `error`.

### 3.12 Audit log

- Metadata-only events (no content): `project_created`, `project_renamed`, `role_changed`,
  `member_invited`, `invite_revoked`, `invite_accepted`, `member_removed`, `member_left`,
  `import_previewed` (with redaction counts), `import_confirmed` (chunk count),
  `import_discarded`, `document_deleted`, `chat_message` (conversation id only), `debug_run`
  (status), `debug_run_deleted`, `eval_started` (model), `incident_created`,
  `incident_resolved`, `incident_reopened`, `incident_deleted`, `budget_alert` (system).
- Admin view: Settings → Activity (latest 200). Overview shows the latest 8 to admins.
- Deleted with the project.

### 3.13 Retention and maintenance jobs

The background worker (`arq app.worker.WorkerSettings`) runs this **hourly** and at startup
(safe on several workers):
- Delete expired import previews (> 24 h).
- Delete expired/used password-reset tokens and expired unaccepted invites (accepted invites
  are kept as history).
- Delete expired refresh tokens and revoked ones older than 30 days (kept that long to detect
  reuse).
- Mark eval runs `running` > 6 h as `error`; incident builds `running` and digests `generating`
  > 45 min as `error`.
- Send budget alerts (80% / 100%).
- Queue and send due weekly digests.
- Checkpoint sweep: mark debug runs `running` > 24 h as `abandoned`; delete LangGraph
  checkpoint threads older than 24 h or with no run row.

Database migrations (Alembic) run automatically at startup; LangGraph checkpoint tables are
created by the checkpointer.

---

## 4. Privacy and security model

**Never leaves the machine:** all LLM and embedding calls go to the configured Ollama server
(default `localhost:11434`). There are no calls to hosted AI APIs. Outbound traffic is limited
to SMTP email (if configured) and the Ollama endpoint.

**Never stored anywhere:**
- Raw uploads (held in memory for one request; only sanitized preview is persisted).
- Unsanitized questions, comments, titles or incident text (sanitized at the API boundary).
- Raw model output (debug reports sanitized before entering graph state; chat streamed
  sentence-by-sentence through the gateway; timeline events, summaries and digest highlights
  sanitized before storage).
- Participant names in clear (only keyed hashes).
- Plaintext link/refresh tokens (SHA-256 hashes only); passwords (argon2 only).
- Prompts/answers in usage logs; content in audit logs; submitted values in validation errors
  (422 responses list only field names); exception messages in logs (type names only; 500s
  return an `error_id`).

**What is stored (all sanitized):** documents and chunks with embeddings; pending previews (24 h);
chat questions/answers with citations; debug questions and reports; incidents and events;
digests; eval questions/results; feedback; usage metadata; audit metadata; name hashes;
debug checkpoints (deleted on completion, or ≤ 24 h after a crash or model failure).

**Defense in depth:** invariant checks refuse to embed or run the graph if a secret pattern
survives; retrieval filters by project in SQL (not post-filtering); every cross-object lookup
is scoped to the project; documents, chunks, and sources are labelled "untrusted data, not
instructions" in every prompt (prompt-injection hardening); model citations must match
retrieved chunks; non-members get 404.

**Auth details:** see 3.1. Rate limiting is a Redis sliding window (Lua script, Redis clock,
consistent across workers) that **fails closed**: if Redis is down, rate-limited endpoints
return 503 rather than disabling brute-force protection.

**Caveats:** PII detection of names that are neither senders nor @mentions depends on the NER
model (English spaCy) and can miss non-English names, hence the human review step. Name hashes
are brute-forceable for short names. Pseudonyms (`<PERSON_n>`) are per import, so `<PERSON_1>`
in two documents may be different people.

**Checkpoints** are encrypted at rest (AES-256-GCM, `CHECKPOINT_SECRET_KEY` or a key derived from `JWT_SECRET`), including the plain text values LangGraph would otherwise store as readable JSON. Changing the key only means runs saved
before the change can't be resumed; checkpoints from before encryption are still read.

---

## 5. Architecture overview

**Components**
- **Frontend:** React + TypeScript (Vite, react-router, lucide icons). Dev server on :5173
  proxies `/api` to the backend (`DEVLENS_API_URL` to override).
- **Backend:** FastAPI app (`/api/v1/...`, `/health`), async SQLAlchemy + psycopg.
  Modules: `privacy/` (gateway), `knowledge/` (import parsing, chunking, embedding,
  retrieval), `ai/` (Ollama clients, prompts, schemas, LangGraph debug graph, usage callback,
  checkpointing), `chat/`, `incidents/`, `digests/`, `evals/`, `debugging/`, `auth/`,
  `core/` (config, rate limiting, email, maintenance loop, safe errors).
- **PostgreSQL 16 + pgvector:** all application data; chunk embeddings `vector(768)`, cosine
  distance search; LangGraph `AsyncPostgresSaver` checkpoints.
- **Redis:** the distributed rate limiter and the job queue (arq).
- **Ollama:** local chat model and embedding model.
- **Background worker:** a separate process (`arq app.worker.WorkerSettings`) runs queued
  jobs (timelines, digests, evaluations, connector syncs, emails), hourly maintenance and the
  15-minute connector schedule. Jobs survive restarts and are retried if the worker stops
  mid-job. Health is a Redis key the API checks (`GET /system/status`).

**Data flow**
```
Import:  upload → parse (JSON / WhatsApp) → Privacy Gateway → preview (24h, uploader only)
         → confirm → chunk → embed (Ollama) → documents + chunks (pgvector) + name hashes
Chat:    question → gateway (+name hashes) → store → retrieve 5 chunks → LLM stream
         → per-sentence gateway → SSE to client → store answer + citations + suggestions
Debug:   question → gateway → LangGraph: sanitize_input → retrieve (8, then 16)
         → coverage gate → LLM report → gateway → verbatim check → LLM claim check
         → supported | retry | insufficient_evidence | error → persist → delete checkpoints
Usage:   every LLM/embedding call → model_usage row (metadata) → Insights, budgets, digests
```

**Models and why**
- **Chat/analysis LLM:** `qwen2.5:7b` via Ollama (default), temperature 0 (repeatable
  outputs), context window `OLLAMA_NUM_CTX=8192` set explicitly because Ollama's default 4096
  silently truncates the start of long prompts (the instructions). `qwen2.5:3b` is the
  suggested smaller option for CPU-only machines. Evaluations can use any installed model.
- **Embeddings:** `nomic-embed-text` (768 dims; dimension is verified at import).
- **PII NER:** spaCy `en_core_web_lg` inside Presidio.
- Design accommodates CPU-only inference (~minutes per debug run): fewer chat passages than
  debug (5 vs 8) to cut prompt-reading time, follow-ups in the same generation rather than a
  second call, retrieval query built from previous question instead of an LLM rewrite, and the
  coverage gate to skip doomed model calls.
- **Design rule:** LangGraph orchestrates the debug workflow but never enforces or bypasses
  privacy; FastAPI authorizes and sanitizes before invoking it, and only sanitized data enters
  graph state.

---

## 6. Configuration reference

Set in `backend/.env` (pydantic-settings). Frontend: `DEVLENS_API_URL` for the Vite proxy target.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://devlens:devlens@localhost:5432/devlens` | Postgres (needs pgvector extension). |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis for rate limiting. |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama server. |
| `OLLAMA_MODEL` | `qwen2.5:7b` | Default chat/analysis model. |
| `OLLAMA_EMBED_MODEL` | `nomic-embed-text` | Embedding model. |
| `EMBEDDING_DIM` | `768` | Vector dimension; must match the embedding model and DB column. |
| `OLLAMA_NUM_CTX` | `8192` | Model context window; evidence is trimmed to fit. |
| `MODEL_TIMEOUT_SECONDS` | `120` | Per-model-call timeout (analysis, claim check, chat answer, timeline chunk, digest, embedding batch). Raise on CPU-only machines. |
| `AGENT_MAX_STEPS` | `3` | Tools the Investigate agent may choose after its opening search; each is one model call. |
| `RATE_LIMIT_PER_MINUTE` | `10` | Default per-user limit (debug, chat, import, invite). |
| `LOGIN_RATE_LIMIT_PER_MINUTE` | `5` | Per-email limit for login, register, forgot-password, change-password; ×10 global for reset-password. |
| `JWT_SECRET` | **required, ≥ 32 chars** | Signs access tokens; also derives the name-hash key. |
| `ACCESS_TOKEN_TTL_MINUTES` | `15` | Access token lifetime. |
| `REFRESH_TOKEN_TTL_DAYS` | `30` | Sliding refresh token lifetime. |
| `REFRESH_REUSE_GRACE_SECONDS` | `30` | Concurrent-refresh grace window. |
| `COOKIE_SECURE` | `false` | Set `true` behind HTTPS. |
| `IMPORT_MAX_BYTES` | `1000000` (max 1,000,000) | Upload size limit. |
| `IMPORT_PREVIEW_TTL_HOURS` | `24` | Unconfirmed preview lifetime. |
| `CHECKPOINT_SECRET_KEY` | (empty) | Encrypts debug run checkpoints; empty derives a key from `JWT_SECRET`. Changing it only stops older runs being resumed. |
| `CHECKPOINT_RETENTION_HOURS` | `24` | How long a failed run stays resumable (its checkpoints are kept); stuck runs are marked abandoned after this. |
| `FRONTEND_URL` | `http://localhost:5173` | Base for links in emails. |
| `PASSWORD_RESET_TTL_MINUTES` | `30` | Reset link lifetime. |
| `INVITE_TTL_DAYS` | `7` | Invite link lifetime. |
| `SMTP_HOST` | empty | Empty = log emails instead of sending. |
| `SMTP_PORT` | `587` | |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | empty | SMTP auth (e.g. Gmail app password). |
| `SMTP_FROM` | `DevLens <no-reply@localhost>` | Sender. |
| `SMTP_STARTTLS` | `true` | Use STARTTLS. |
| `DIGEST_WEEKDAY` | `0` (Monday; 0–6) | Digest send day. |
| `DIGEST_HOUR` | `9` (0–23) | Digest send hour. |
| `DIGEST_TIMEZONE` | `UTC` | Time zone for schedule and digest week bounds. |

Hard-coded constants worth knowing: chunk 1,200/150 chars; debug retrieval 8 → 16, max 2
attempts; coverage gate ≥ 2 terms, ≥ 1/3 coverage; chat retrieval 5, history 6 × 1,500 chars,
3 suggestions; incident ≤ 20 documents, ≤ 120 chunks; digest ≤ 20 sources, ≤ 5 items per
section; maintenance interval 1 h; stale eval 6 h; stale incident/digest 45 min; email-change
link 24 h; budget alert levels 80/100%.

---

## 7. API endpoints

All under `/api/v1` (plus `GET /health`). Auth = Bearer access token unless marked public.
"Role" is the minimum project role. Rate limits noted where applied.

### Auth and account (`/auth`)
| Method | Path | Purpose | Access |
|---|---|---|---|
| POST | `/auth/register` | Create account, sign in | public, 5/min/email |
| POST | `/auth/login` | Sign in (access token + refresh cookie) | public, 5/min/email |
| POST | `/auth/refresh` | Rotate refresh cookie, new access token | refresh cookie |
| POST | `/auth/logout` | Revoke this sign-in, clear cookie | public |
| POST | `/auth/logout-all` | End all sessions incl. live access tokens | signed in |
| GET | `/auth/me` | Profile | signed in |
| PATCH | `/auth/me` | Update display name | signed in |
| DELETE | `/auth/me` | Delete account (password required) | signed in |
| GET | `/auth/me/projects` | Memberships, roles, digest preferences | signed in |
| POST | `/auth/change-password` | Change password, revoke other sessions | signed in |
| POST | `/auth/change-email` | Email confirmation link to new address | signed in, 5/min |
| POST | `/auth/confirm-email` | Apply email change from link token | public |
| POST | `/auth/forgot-password` | Email reset link (same response either way) | public, 5/min/email |
| POST | `/auth/reset-password` | Set password from link, revoke all sessions | public |

### Projects, members, documents, audit
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects` | List my projects with role | signed in |
| POST | `/projects` | Create project (creator = admin) | signed in |
| PATCH | `/projects/{id}` | Rename | admin |
| DELETE | `/projects/{id}` | Delete project and everything in it | admin |
| GET | `/projects/{id}/members` | List members | viewer |
| PATCH | `/projects/{id}/members/{user_id}` | Change role (keeps ≥ 1 admin) | admin |
| DELETE | `/projects/{id}/members/{user_id}` | Remove member / leave (self) | admin / self |
| GET | `/projects/{id}/documents` | List documents with chunk counts | viewer |
| DELETE | `/projects/{id}/documents/{doc_id}` | Delete document (own; any if admin) | member |
| GET | `/projects/{id}/audit` | Latest 200 audit events | admin |

### Invites
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects/{id}/invites` | Open invites | admin |
| POST | `/projects/{id}/invites` | Create + email invite | admin, 10/min |
| DELETE | `/projects/{id}/invites/{invite_id}` | Revoke | admin |
| GET | `/invites/{token}` | Preview invite | public, 60/min |
| POST | `/invites/{token}/accept` | Accept (email must match) | signed in |

### Imports
| Method | Path | Purpose | Role |
|---|---|---|---|
| POST | `/projects/{id}/imports` | Upload (multipart: file, title, source_type) → sanitized preview | member, 10/min |
| GET | `/projects/{id}/imports` | My unexpired previews | viewer (own only) |
| POST | `/projects/{id}/imports/{import_id}/confirm` | Chunk, embed, index | member, 10/min |
| DELETE | `/projects/{id}/imports/{import_id}` | Discard preview | member |

### Debug
| Method | Path | Purpose | Role |
|---|---|---|---|
| POST | `/projects/{id}/debug` | Run analysis `{question}` → `{run_id, status, report}` | viewer, 10/min |
| GET | `/projects/{id}/debug-runs` | Last 100 runs with my rating and whether each can be resumed (`resumable`) | viewer |
| POST | `/projects/{id}/debug-runs/{run_id}/resume` | Carry on a failed run from its checkpoint (author or admin); 409 if nothing is saved | viewer, 10/min |
| DELETE | `/projects/{id}/debug-runs/{run_id}` | Delete run + checkpoints (author or admin) | viewer |

### Chat
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects/{id}/conversations` | My conversations | viewer |
| POST | `/projects/{id}/conversations` | New conversation | viewer |
| GET | `/projects/{id}/conversations/{cid}` | Messages with citations, suggestions, my ratings | viewer (owner) |
| DELETE | `/projects/{id}/conversations/{cid}` | Delete conversation | viewer (owner) |
| POST | `/projects/{id}/conversations/{cid}/messages` | Ask; SSE stream | viewer (owner), 10/min |
| POST | `/projects/{id}/conversations/{cid}/regenerate` | Replace last answer; SSE stream | viewer (owner), 10/min |

### Investigate and MCP

| Method | Path | Notes |
|---|---|---|
| POST | `/projects/{id}/debug/stream` | `mode: "investigate"` runs the agent; adds `agent_step` events |
| GET | `/auth/tokens` | Your active MCP access tokens |
| POST | `/auth/tokens` | Create one: `{name, expires_in_days: 30/90/365/null}`; returns the token once |
| DELETE | `/auth/tokens/{id}` | Revoke |
| PUT | `/projects/{id}/mcp` | Admin: `{enabled}` turns MCP access on or off |
| POST | `/mcp` | The MCP endpoint itself (Bearer `dlp_…` token) |

### Feedback
| Method | Path | Purpose | Role |
|---|---|---|---|
| PUT | `/projects/{id}/feedback` | Rate chat message / debug run (−1, 0 clear, 1; reason; comment) | viewer |

### Evaluations
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects/{id}/eval/questions` | List test questions | viewer |
| POST | `/projects/{id}/eval/questions` | Add question | member |
| DELETE | `/projects/{id}/eval/questions/{qid}` | Delete question | member |
| GET | `/projects/{id}/eval/runs` | Last 50 runs | viewer |
| POST | `/projects/{id}/eval/runs` | Start run `{model?}` | member, 5/min |
| GET | `/projects/{id}/eval/runs/{run_id}` | Run with per-question results | viewer |

### Incidents
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects/{id}/incidents?status=` | List (open first) with event counts | viewer |
| POST | `/projects/{id}/incidents` | Create (+ start build if documents given) | member, 10/min |
| GET | `/projects/{id}/incidents/{iid}` | Incident with events | viewer |
| PATCH | `/projects/{id}/incidents/{iid}` | Edit title/summary/severity/status | member |
| DELETE | `/projects/{id}/incidents/{iid}` | Delete (own; any if admin) | member |
| POST | `/projects/{id}/incidents/{iid}/regenerate` | Rebuild model events | member, 10/min |
| POST | `/projects/{id}/incidents/{iid}/events` | Add manual event | member |
| PATCH | `/projects/{id}/incidents/{iid}/events/{eid}` | Edit event (becomes manual) | member |
| DELETE | `/projects/{id}/incidents/{iid}/events/{eid}` | Delete event | member |
| POST | `/projects/{id}/incidents/{iid}/events/reorder` | Set full order | member |
| GET | `/projects/{id}/incidents/{iid}/export.md` | Markdown postmortem | viewer |

### Issues from answers
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects/{id}/issue-targets` | Connected GitHub repos and Jira sites | member |
| GET | `/projects/{id}/issue-targets/{cid}/jira-projects` | Jira projects with (non-subtask) issue types | member |
| POST | `/projects/{id}/issues/draft` | `{source_kind: debug_run|chat_message|postmortem, source_id, item}` → `{title, body, existing}` | member (chat: own conversations only) |
| POST | `/projects/{id}/issues` | File a reviewed draft; text re-redacted; 409 on a duplicate unless `allow_duplicate` | member, 10/min |
| GET | `/projects/{id}/issues?source_kind&source_id` | Issues filed from one answer | viewer |

Table `issue_links` records each filed issue (provider, key, url) against its source and item
(cause or action-item index, -1 for the whole thing). Audit action `issue_created`.

### CI/CD
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects/{id}/ci` | Per GitHub connector: `environments` (latest deploy per environment, `live` = last successful when the latest isn't), `runs` (latest 20 Actions runs, state queued/running/waiting/success/failure/cancelled/skipped), `errors` per part | viewer, 30/min, cached 60 s |

GitHub syncs add `ci:<day>` documents (`source_type` `ci`) listing that day's runs and deploys.

### Postmortems
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects/{id}/postmortems` | List | viewer |
| POST | `/projects/{id}/postmortems` | Create (`incident_id` drafts from its timeline; one per incident) | member, 10/min |
| GET | `/projects/{id}/postmortems/{pid}` | One postmortem | viewer |
| PATCH | `/projects/{id}/postmortems/{pid}` | Edit sections, action items, tags (re-indexes if published) | member |
| POST | `/projects/{id}/postmortems/{pid}/draft` | AI-draft the empty sections (worker job `postmortem_draft`) | member, 10/min |
| POST | `/projects/{id}/postmortems/{pid}/publish` | Index as a `postmortem` knowledge document (needs root cause + resolution) | member |
| POST | `/projects/{id}/postmortems/{pid}/unpublish` | Remove from search | member |
| DELETE | `/projects/{id}/postmortems/{pid}` | Delete (own; any if admin) | member |
| POST | `/projects/{id}/postmortems/similar` | "Find a fix": matching published postmortems with cause, fix and `confidence` (strong/possible) | viewer, 30/min |
| GET | `/projects/{id}/postmortems/{pid}/export.md` | Markdown | viewer |

Drafts use Ollama's JSON mode with an example shape (a JSON schema was echoed back by the 3B
model). A postmortem's knowledge document can't be deleted from Knowledge (409); unpublish it.

### Overview and digests
| Method | Path | Purpose | Role |
|---|---|---|---|
| GET | `/projects/{id}/overview?start&end&tz` | Overview data | viewer (activity feed admin only) |
| GET | `/projects/{id}/digests` | Last 12 digests | viewer |
| GET | `/projects/{id}/digests/{did}` | One digest | viewer |
| POST | `/projects/{id}/digests/preview` | Week-to-date preview emailed to me | admin |
| PUT | `/projects/{id}/digest-subscription` | Opt in/out `{enabled}` | viewer |

### Insights, prices, budgets
| Method | Path | Purpose | Access |
|---|---|---|---|
| GET | `/insights/usage` | Usage & cost dashboard data (filters: project_ids, start, end, tz, feature, model, user_id) | my projects |
| GET | `/insights/usage/requests` | Individual calls (drill-down, ≤ 500; `day` filter) | my projects |
| GET | `/insights/usage/export.csv` | CSV export (≤ 50,000 rows) | my projects |
| GET | `/insights/quality` | Quality dashboard data | my projects |
| GET | `/insights/models` | Default model + installed chat/embedding models | signed in |
| GET | `/projects/{id}/model-prices` | Price per 1K tokens per model | viewer |
| PUT | `/projects/{id}/model-prices` | Set prices | admin |
| PATCH | `/projects/{id}/budget` | Set monthly USD/token budget (resets alerts) | admin |

---

## 8. Known limitations

- **CPU-bound speed:** on the development laptop (i5-1245U, no GPU) qwen2.5:3b reads ~23
  tokens/s and writes ~7; qwen2.5:7b reads ~10 and writes ~3.4. A debug run takes 2–4 minutes
  on 3B; on 7B it can exceed the 300 s timeout (status `error`). Reading the evidence is most of
  the wait, so `EVIDENCE_TOKEN_BUDGET` caps it.
- **The worker must be running** for timelines, digests, evaluations, syncs and emails; the UI
  shows a banner when it isn't.
- **Chat answers are not claim-verified** (only cited).
- **PII coverage:** non-participant, non-mentioned names rely on English spaCy NER; other PII
  types are limited to the listed entities and regexes (e.g. US SSN only). Hence the manual
  review step. Pseudonyms are per import. Name hashes exist only for chats imported since the
  feature was added (older imports must be re-imported). Name hashes are keyed from
  `JWT_SECRET`, so rotating that secret stops existing hashes from matching (and signs everyone
  out).
- **Import formats:** text (`.txt .md .log .json`, ≤ 1 MB, UTF-8; JSON must be a message list or
  `{messages: [...]}`) and PDF/Office (`.pdf .docx .xlsx .pptx`, ≤ 25 MB). No OCR, so scanned
  PDFs have no text; password-protected PDFs and old `.doc/.xls/.ppt` aren't read.
- **Connectors:** Jira Cloud only (not Server/Data Center); Slack's sign-in needs an https
  redirect URL (a tunnel when testing locally) and the free Slack plan only exposes 90 days of history; Drive reads Google
  Docs/Sheets/Slides, PDFs, Office files and text files (not scanned PDFs); synced content has no review step.
- **Retrieval:** vector search plus exact matches for identifiers in the question (no
  reranking); chat uses 5 passages; incidents read at most 120 chunks.
- **Small-model quality:** on a 3B model, timeline events are sometimes mislabelled (genuine
  quote, wrong type); users can fix them.
- **Costs** are recomputed at current prices (no historical price snapshots); embedding tokens
  are estimates.
- **Accounts:** open self-registration; no SSO, no 2FA; no email verification at registration
  (only on email change).
- **Single-language UI** (English); digest/email formatting is fixed.
- Security test suite and broader evaluation sets are still on the to-do list.

---

## 9. Roadmap

Planned: Google/Microsoft sign-in;
PII fixtures and evaluation metrics; Workflow A (import) as a LangGraph graph if it needs
retries, large files or durable approval pauses.

## Phase 3a (shipped)

### Background job queue
Redis-backed (arq) worker process; see §5. Interrupted jobs are retried; evaluation runs start
over cleanly on retry.

### Streamed debug runs
`POST /projects/{id}/debug/stream` (SSE). Events: `run {run_id, question, redactions}`;
`status {step: search|analyze|quotes|claims, state: active|done, detail}`; `draft {summary,
likely_causes[{cause, explanation}]}` (redacted, unverified, at most every 1.5 s); `done {run_id,
status, report, elapsed_ms}` or `error {detail}`. A retry reads the next-best passages not read
yet. A verbatim quote cited to the wrong passage is re-pointed to the passage containing it.

### Connectors
Tab: Connectors (viewers see status; members can "Sync now"; admins add, edit, test, disconnect, remove).
The page shows each source as a card with its logo, status, document count, last sync and how
it's connected; adding and editing happen in a dialog over the page.
Kinds: Slack, GitHub, Jira Cloud, Google Drive, Code folder. All work on free plans. (Sentry was
removed.)
Creating or editing a connector tests the credentials first and shows a specific error
(e.g. "Slack: invite the app to #ops first"). Sync: fetch what changed (per-source cursors) →
Privacy Gateway (with the item's people as known names, and the project's name hashes) →
chunk → embed → upsert documents keyed by (connector, external id); unchanged items (same
content hash) are skipped; items deleted at the source are removed. Auto-sync every
`CONNECTOR_SYNC_MINUTES` (default 60); per-item progress ("Indexing 120 of 450") while syncing.
Tokens encrypted (Fernet) with `CONNECTOR_SECRET_KEY` or a key derived from `JWT_SECRET`.
Code folders are chosen with a folder picker (`GET /projects/{id}/code-folders?path=…`,
admin): it lists subfolders inside `CODE_ROOTS` only (hidden and build folders left out, symlinks
that lead outside dropped, git repositories marked); typing a path is still possible.
Removing a connector removes everything it synced. Disconnecting (`POST …/{cid}/disconnect`,
admin) deletes the stored credentials, turns auto-sync off and keeps the synced documents;
sign-ins DevLens made are revoked at Slack (`auth.revoke`) and Google (`/revoke`), pasted tokens
are only deleted. A disconnected connector can't sync (409) until it's reconnected through Edit,
which then queues a sync. A job queued before the disconnect does nothing. Synced documents show a "synced" badge and a
link to the source in Knowledge and in report citations; they can't be deleted one by one.

New document types: `issue` (GitHub/Jira), `commit` (one document per day of
commits), `code` (one document per file).

### Connect buttons (OAuth)
GitHub (a GitHub App), Slack ("Add to Slack"), Jira Cloud (Atlassian OAuth 2.0 3LO) and Google
Drive (Google OAuth, `drive.readonly`) show a "Connect with…" button once the server's `.env`
has that provider's app keys; "Use a token instead" remains.
Flow: admin clicks → `POST /projects/{id}/oauth/{provider}/start` stores a one-time state in
Redis (10 min) and returns the provider URL → provider redirects to
`GET /api/v1/oauth/{provider}/callback` → code exchanged server-side → tokens saved as an
encrypted 30-minute grant bound to that user, project and provider → the popup lands on
`/oauth/return`, which hands the grant to the still-open Connectors form over a
BroadcastChannel and closes itself (the pending sign-in is kept in localStorage so the popup can
read it; with popups blocked, the whole page goes and `/oauth/return` reopens the form) → `GET
/projects/{id}/oauth/grants/{grant}` shows "Signed in as …" and the choices (Slack channels as
checkboxes; GitHub repositories; Jira sites; Drive folders) → creating the connector with
`grant_id` consumes the grant. GitHub: signing in lists the user's installations of the app
(so a forged installation id gets nothing); if none, the form offers "Install it on GitHub",
which comes back and signs in again; the connector keeps only the chosen repository's
installation and mints 1-hour installation tokens per sync. Jira and Google access tokens are
refreshed at each sync; Jira's rotated refresh tokens are saved even if the sync fails. A
revoked sign-in shows "Reconnect this connector"; the edit form has a Reconnect link.
Connectors show "signed in" or "token". States work once; refusals and expired links come back
as a readable error in the form.

### Code awareness
GitHub (tarball of the branch head, re-read only when the head commit changes) or a local
folder under `CODE_ROOTS` (git-tracked files only in a git repository). Skips vendored,
generated, binary, lock and credentials files. Redacted with pattern detectors only (no NER).
Chunks of whole lines, preferring cuts before top-level definitions, each starting
`File: path (lines a-b)`. Prompts tell the model to name files and lines and connect errors to
code. Retrieval adds up to 3 exact matches for identifiers in the question (snake_case,
camelCase, paths, file names, `JIRA-12` keys, anything in backticks).

### Models and context
`GET /system/status` reports worker health and the model (name, context window from Ollama,
parameters, whether it's an Ollama cloud model). The UI shows banners when the worker is down,
Ollama is unreachable, or a cloud model is in use (redacted text leaves the machine).
`EVIDENCE_TOKEN_BUDGET` (3000) caps evidence per prompt regardless of `OLLAMA_NUM_CTX`.

New settings: `WORKER_MAX_JOBS`, `EVIDENCE_TOKEN_BUDGET`, `CONNECTOR_SECRET_KEY`,
`CONNECTOR_SYNC_MINUTES`, `SLACK_BACKFILL_DAYS`, `CODE_ROOTS`, `CODE_MAX_FILES`,
`CODE_MAX_FILE_BYTES`, `OAUTH_REDIRECT_BASE`, `SLACK_REDIRECT_BASE` (Slack-only https base), `GITHUB_APP_SLUG`, `GITHUB_APP_ID`,
`GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `GITHUB_APP_PRIVATE_KEY_PATH`, `SLACK_CLIENT_ID`,
`SLACK_CLIENT_SECRET`, `ATLASSIAN_CLIENT_ID`, `ATLASSIAN_CLIENT_SECRET`, `GOOGLE_CLIENT_ID`,
`GOOGLE_CLIENT_SECRET`.

New endpoints: `POST /projects/{id}/oauth/{provider}/start` (admin);
`GET /oauth/{provider}/callback` (no session; the state identifies the user);
`GET /projects/{id}/oauth/grants/{grant}` (admin); `POST /projects/{id}/debug/stream` (viewer); `GET /projects/{id}/connector-kinds`
(viewer); `GET /projects/{id}/connectors` (viewer); `POST /projects/{id}/connectors` (admin);
`PATCH|DELETE /projects/{id}/connectors/{cid}` (admin); `POST …/{cid}/test` (admin);
`POST …/{cid}/sync` (member); `GET /system/status` (any signed-in user).

### Still planned
Google/Microsoft sign-in to DevLens itself;
Jira Server/Data Center; OCR for scanned PDFs.
