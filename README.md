# DevLens

A privacy-first debugging assistant. LangGraph orchestrates the debugging workflow,
LangChain handles model interaction, FastAPI enforces API security, PostgreSQL + pgvector
store only sanitized knowledge, and a deterministic Privacy Gateway runs before any content
reaches an LLM.

**Design rule:** LangGraph orchestrates the workflow but never controls or bypasses privacy enforcement.

What a team gets:

- **Import** chats (Slack, WhatsApp, JSON exports), logs and docs — redacted, reviewed, then indexed.
- **Chat** with the project's knowledge: streamed answers, live progress steps, cited sources, follow-ups.
- **Connectors**: Slack, GitHub, Jira, Google Drive and local code folders stay in sync by themselves.
- **Code awareness**: answers cite files and line numbers, and link errors to the code they point at.
- **Debug**: root-cause reports where every claim must quote its evidence and be judged to support it,
  streamed live: progress steps, then a draft as the model writes, then the verified report.
- **Incidents**: "who did what, when" timelines built from chats and logs; editable; Markdown postmortem.
- **Overview** per project, **weekly digest** emails, and **Insights** dashboards for usage, cost and quality.
- **Teams**: invites, admin/member/viewer roles, audit log, profiles, 30-day sessions.

## Deploying

Everything runs in Docker Compose on one machine, including the local model: see
[DEPLOY.md](DEPLOY.md) for a free setup (Oracle Cloud's Always Free ARM VM), HTTPS, backups,
and monitoring with Grafana (traces, metrics and logs over OpenTelemetry). For development,
`docker compose up -d` still starts only PostgreSQL and Redis.

## Layout

```
backend/app/
├── main.py                 FastAPI app: migrations and checkpointer on startup
├── worker.py               background worker (arq on Redis): jobs, hourly maintenance, connector syncs
├── api/v1/
│   ├── auth.py             sign-in, sessions, password reset, profile, email change, account deletion
│   ├── projects.py         projects, members and roles, documents, audit log
│   ├── invites.py          emailed invites: create, revoke, preview, accept
│   ├── imports.py          Workflow A: upload → preview → confirm / discard
│   ├── chat.py             project chatbot: conversations, streamed answers (SSE), regenerate
│   ├── feedback.py         thumbs up/down on chat answers and debug reports
│   ├── insights.py         usage & cost and quality dashboards, prices, budgets, CSV export
│   ├── evals.py            saved test questions and evaluation runs
│   ├── incidents.py        incident timelines: create, rebuild, edit/reorder events, Markdown export
│   ├── overview.py         project overview, weekly digests, digest subscriptions
│   ├── connectors.py       connect, test, sync and remove sources
│   ├── oauth.py            "Connect with…" sign-in: start, provider callback, grant details
│   ├── system.py           worker and model status for the UI banner
│   └── debug.py            streamed debug runs (SSE), run history, run deletion
├── auth/                   argon2 passwords, JWT access tokens, rotating refresh-token sessions
├── projects/service.py     require_project_access (membership + owner checks)
├── privacy/                Privacy Gateway: secrets, Presidio PII, chat participants, name hashes
├── ai/
│   ├── llm.py              ChatOllama + OllamaEmbeddings
│   ├── prompts.py          analysis and claim-check prompts
│   ├── schemas.py          DebuggingReport, ClaimJudgment (structured output)
│   ├── graph.py            LangGraph workflow
│   ├── usage.py            per-call token/latency recording (callback + usage_scope)
│   └── checkpointing.py    Postgres checkpointer + retention sweep
├── knowledge/
│   ├── importer.py         parse chat exports, sanitize, chunk, embed
│   └── retrieval.py        pgvector search plus exact matches for identifiers, project-scoped in SQL
├── chat/service.py         retrieval, prompt, sentence-by-sentence sanitized streaming
├── evals/service.py        runs test questions against a chosen model and scores them
├── incidents/service.py    extracts verified timeline events chunk by chunk
├── digests/service.py      weekly digest content, email rendering and scheduling
├── debugging/service.py    persist sanitized run + audit event
├── connectors/             slack, github, jira, gdrive, code (folders); sync engine; encrypted
│                           tokens; oauth.py (provider sign-in) and tokens.py (refreshing them)
├── core/                   config, Redis rate limiter, job queue, email, maintenance, safe errors
└── db/                     SQLAlchemy models and async session
backend/alembic/            schema migrations, applied automatically on startup
frontend/src/               React + TypeScript UI (Vite)
```

## Roles

| | Admin | Member | Viewer |
|---|:-:|:-:|:-:|
| Chat, debug, read knowledge and history | ✓ | ✓ | ✓ |
| Import documents | ✓ | ✓ | |
| Delete own documents and runs | ✓ | ✓ | runs |
| Create and edit incidents, run evaluations | ✓ | ✓ | |
| Delete anyone's documents, runs and incidents | ✓ | | |
| Invite, remove members, change roles | ✓ | | |
| Rename or delete project, audit log, digest preview | ✓ | | |

Enforced in the API (`require_project_access(min_role=...)`); the UI only hides what the API
would refuse. A project always keeps at least one admin. Anyone can leave a project.

Invites are emailed links bound to the invited address, valid for `INVITE_TTL_DAYS`. Password
reset links are single-use and valid for `PASSWORD_RESET_TTL_MINUTES`; a reset signs out every
existing session. Only SHA-256 hashes of link tokens are stored. Without `SMTP_HOST`, emails
are printed to the backend log so you can test locally.

## Accounts

Profile page (`/profile`): display name (shown to project members, never sent to a model),
email change (a link to the new address confirms it; the old address is told), password change
(signs out every other session), "sign out everywhere", weekly-digest opt-outs per project, and
account deletion. Deletion removes projects where you're the only member and is refused while
you're the last admin of a project others still use.

## Project overview

Each project lands on an Overview: chat questions and debug analyses per day, helpful-answer
rate, open incidents, spend against budget, **knowledge gaps** (debug questions DevLens couldn't
answer: what to import next), knowledge by type, the latest digest, and (admins) recent activity.

## Incidents

Pick the chats and logs that cover an incident; DevLens reads them chunk by chunk and extracts
events (time as written, actor, type, one-line description, verbatim quote). An event is kept
only if its quote is found in its chunk; the actor must appear there too, else the quoted line's
speaker is used. Overlapping chunks are de-duplicated by quote, everything passes the Privacy
Gateway, and a short summary is written last. People can add, edit, delete and reorder events
(an edited event is never overwritten by a rebuild), resolve or reopen the incident, and copy
or download a Markdown postmortem. Generation runs in the background with progress.

## PDF and Office files

Uploads (Import) and Google Drive connectors read PDFs and Word, Excel and PowerPoint files
(`.docx`, `.xlsx`, `.pptx`; up to `DOCUMENT_MAX_BYTES`, 25 MB). Their text becomes Markdown-ish:
`## Page n`, `## Sheet: name` with comma-separated rows, `## Slide n` with speaker notes, Word
headings, lists and tables. It then goes through the Privacy Gateway like any other import.

These files come from outside, so they're parsed in a separate process limited to 60 seconds
and 1 GB of memory; Office files (zip archives) that would unpack to over 200 MB aren't opened.
Scanned PDFs (no text layer; there's no OCR), password-protected PDFs and old `.doc/.xls/.ppt`
files are refused with a reason. On Drive, such files are listed as skipped on the connector
card and aren't downloaded again until they change.

## Issues from answers

**Create issue** appears on each cause of a Debug report (and for the whole report), on Chat
answers, and on each postmortem action item (members and admins). It opens a draft built from
what DevLens stored (the question, the cause with its confidence and verified evidence quotes,
suggested fixes, and a link back) for the person to edit, then files it in a connected GitHub
repository (with labels) or Jira project (issue type, description in Jira's rich text). Nothing
is filed until they press Create, the edited text is redacted again before it leaves, and
DevLens remembers what was filed from what: the issue key shows next to the answer, and filing
the same thing to the same place twice needs an explicit "file it again".

Writing needs **Issues: Read and write** on the GitHub App (or token), and Jira's
`write:jira-work` scope: signing in with Atlassian now asks for it, so reconnect existing Jira
connectors (Edit → Sign in again). Without them, filing says exactly which to add.

## Agent actions need approval

In **Investigate** mode, tick *When done, draft a GitHub or Jira issue from the report for my
approval*. When the investigation finishes with a verified report, the agent drafts the issue
(the same draft **Create issue** builds) and the run **pauses inside LangGraph** (an interrupt,
with its checkpoint kept) until a project member decides. The draft shows in Debug, editable, with
**Approve and file** or **Reject**; runs waiting show **Review** in Debug history. Approving resumes
the run in the worker, which files it through the same path as Create issue (redacted again,
duplicates refused, audited); rejecting resumes it without filing. The decision is recorded once
(two people clicking at once can't both win), and requests not decided within
`CHECKPOINT_RETENTION_HOURS` (24) expire. Enforced by the graph and the API, not by the UI.

## From an answer to an issue, a fix, or a postmortem

A verified Debug report offers the next steps side by side: **Create issue** (track it),
**Propose fix (PR)** (change the code; see below) and **Write postmortem** (record it once it's
solved). A postmortem from a report is written instantly from what DevLens verified, with no model
call: the summary, each verified cause with its quoted evidence, the suggested fixes and
verification steps as action items, and the resolution from a merged fix PR or a filed issue.
A fix PR that deploys offers *Write postmortem* too. Each analysis and each fix gets one
postmortem; afterwards the button opens it. Edit it and **publish** it: published postmortems
are what **Seen before**, Debug and Chat find the next time something similar happens.

## Team chat and tasks

The **Team** tab is a chat for the project's people: channels (`#general` to start), live
messages, and **@mentions** that notify. Teammates' names stay readable; secrets, tokens, emails
and phone numbers are redacted before a message is stored.

**@devlens** in a message asks the agent (in the worker). It reads the recent conversation, the
open incidents, fixes in progress and open tasks, and the most relevant project knowledge, then
replies: a summary, an answer, a status update. When asked to *do* something it proposes one
action as a card (open an incident, update an incident's status, severity or add a note, or
assign someone a task with a due date) and nothing changes until a member clicks **Confirm**
(once: two people confirming at the same moment can't both run it). The model never sees names:
teammates become M1, M2…, incidents I1, I2…, and the text is fully redacted before it's sent;
handles in its reply are turned back into names only for the team.

**Tasks**: assign from any message (**Assign**), from the Tasks column, or through @devlens. The
assignee is notified (and emailed); **Mine** / **All**; overdue tasks are marked, and assignees
get a reminder each morning (08:00 UTC) for tasks due or overdue.

## Notifications

The bell in the top bar shows what needs you and what happened, live (server-sent events through
Redis), with an unread count; clicking one opens it. You're notified when a fix is ready to review
or couldn't be drafted, when your fix's checks fail, it merges, deploys or its deploy fails, when an
agent proposal needs approval, when your analysis finishes (they take minutes), when an incident is
opened (members) or a fixed error comes back (members), and when a connector sync fails (admins).
What needs action or affects production is also emailed: approvals, fixes ready to review, failed
deploys, regressions and high or critical incidents. Notifications are redacted like everything
else and kept 90 days.

## Incidents from answers, fixes and CI runs

**Open incident** on a Debug report, a Chat answer, a failed CI run (CI/CD view) or a fix pull
request opens one, or adds it to an incident that's already open. The timeline starts from what
DevLens stored, with no model call: when it was reported, what the analysis found (with its quote),
which CI workflow failed with the end of its log. It then keeps itself up to date: a linked fix
(or one proposed from a linked answer) adds events as it's opened, fails its checks, merges,
deploys or fails to deploy; a successful deploy shows *Resolve* on the incident; the error coming
back reopens it. These events are marked *from DevLens* and survive rebuilding the timeline.
The one automatic incident: a deploy that fails right after a fix was merged.

## Getting smarter with use

Without extra model calls, DevLens learns from how the project is used, shown on **Overview**:

- **Recurring problems**: debug questions from the last 60 days are embedded once and grouped
  when they're the same problem asked again (cosine ≥ 0.8; measured on real questions: the same
  problem reworded scored 0.85, different problems at most 0.74). Each shows how often, and
  either the published postmortem that covers it or **Write postmortem** from its best analysis.
- **Answers people confirm become test questions**: rating a debug report helpful, or writing a
  postmortem from it, saves its question with the source its top cause quoted as the expected
  document, so the search-quality check grows from real use (marked *from a confirmed answer*).
- **Regressions**: when a fix PR deploys, DevLens keeps its error's signature (the distinctive
  error lines and clauses, with timestamps, hashes and numbers ignored). Every 10 minutes it checks
  CI failure logs synced since the deploy; a match flags the fix (*PR #7 · error back*) and shows
  under **Possible regressions** with the failing run.
- **What to add next**: unanswered debug questions are read for what they mention (files that
  aren't indexed, CI without GitHub, Jira keys without Jira, discussions without Slack, errors
  without logs) and turned into suggestions with how many questions each would help.

## Fixes as pull requests

**Propose fix (PR)** on a Chat answer or a verified Debug report (members) drafts the smallest code
change for the files the answer cites or names, in the connected GitHub repository, and follows it
all the way:

1. **Draft** (worker, a few minutes on a local model). The model sees only redacted files. Its
   change must be exact search/replace edits: each must match the real file exactly once, can't
   touch anything that was redacted, can't write a placeholder or anything secret-shaped, and the
   file must still parse (Python, JSON, YAML, TOML). If the real fix isn't a code change (a missing
   secret, variable or server), it says so instead of proposing one.
2. **Review**: the diff, an editable title, and *Merge automatically when every check passes*
   (off by default). Nothing is written to GitHub before **Approve and open pull request**.
3. **Pull request** on a new branch `devlens/fix-…` (never a push to an existing branch).
4. **Checks**: DevLens follows the workflow runs on the PR. Failed: not merged, with the failed
   step's log. All passed: with auto-merge on, it squash-merges *only the commit that passed*;
   otherwise it waits for someone to merge on GitHub. No checks ran: it never auto-merges.
5. **Deploy**: after the merge it follows the runs on the merge commit and reports success, or
   the failure with its log. Failed logs also become knowledge for the next question.

**Getting back to a fix**: closing the dialog doesn't stop anything. The answer's button then shows
where its fix has got to (*Fix ready to review*, *PR #7 · checks running*, *PR #7 · deployed*…)
and reopens it; **Debug history** lists every fix in the project, from Chat and Debug, each with
**Open**. A finished fix offers **Propose another fix** from the same answer.

Needs the GitHub App (or token) to have **Contents: Read and write**, **Pull requests: Read and
write** and **Actions: Read**. Branch protection and required reviews on GitHub still apply:
if they block the merge, DevLens says so.

## CI/CD status

For each connected GitHub repository, **Overview** shows a *Deployments & CI* card and the
connector's **CI/CD** chip opens the full view: the latest deployment per environment
(production first; if the latest deploy failed, which commit is still live) and the latest run
of each GitHub Actions workflow, with all recent runs on request. It's read-only, refreshed
every 30 seconds while something is running, and cached for 60 seconds. Without the Actions or
Deployments permission, that part says which permission to add; nothing else breaks.

Syncs also store one `ci` knowledge document per day of runs and deploys (last 30 days), so
Debug and Chat can connect "errors since 14:00" with "the 14:02 production deploy of abc1234".

**Failure logs**: for each recently failed workflow run (up to 10), syncs also read the failed
jobs' logs and keep the part that explains the failure: the failed step's output, from its
command to GitHub's `##[error]` lines (up to 150 lines). Each becomes a `ci` knowledge document
with the workflow file (e.g. `.github/workflows/ci.yml`), job, failed step, branch, commit and
author, linked to the job on GitHub. So "why is CI failing?" cites the actual error, and the
stack-trace lookup finds the code it points at. Each failed job attempt is downloaded once.
Logs are redacted like code (secrets, emails, phone numbers and the run's author), without the
name-guessing model that mistakes identifiers for people. Same permission: Actions read.

## Postmortems and "Find a fix"

A postmortem records what broke, its impact, the root cause, the fix, lessons and action items,
plus the services involved. Write one from scratch, or choose **Write postmortem** on an
incident: the worker drafts the empty sections from its timeline (about 30 seconds on a 3B
model on CPU). A draft only fills empty sections, never what someone wrote.

**Publishing** (it needs a root cause and a resolution) turns the postmortem into a knowledge
document, so Chat and Debug cite it like any other source. **Find a fix** (on the Postmortems
page) and **Seen before** (on Debug, shown in about a second while the analysis runs) match a
described problem against published postmortems by vector search, with no model call, and
show each match's cause and fix. A match is labelled *strong* above a similarity of 0.68;
below that, only the single best one is shown, as *possibly related* (0.58 and up). These
thresholds came from a small calibration set (`STRONG_SIMILARITY`, `POSSIBLE_SIMILARITY` in
`app/postmortems/service.py`). Editing a published postmortem re-indexes it; unpublishing
removes it from search.

## Screenshots

Paste, drop or attach a screenshot (PNG, JPEG or WebP, up to `IMAGE_MAX_BYTES`, 10 MB) in
**Debug** or **Chat**. DevLens reads its text with a local OCR model, redacts it with the
Privacy Gateway, and shows you what it read before anything is used: the screenshot with every
redacted span and every unreadable line painted black, the redaction counts, and a short
version to add to your question (a stack trace in brief, or the end of the text). You edit it,
press **Add to question**, and the question is redacted again when you send it, like anything
typed. Nothing about the image is stored; an audit event records only the counts.

- **Stack traces** (Python, JavaScript/TypeScript, Java/Kotlin, Go) are recognized in screenshots
  and in typed or pasted questions alike. Each frame in the project's own code is looked up by
  file and line, so the code chunk holding the failing line becomes evidence even when vector
  search would miss it.
- **The image is redacted through its text**: each redacted span is located in the OCR boxes and
  painted over with padding; rotated text is covered whole; text read with confidence below
  `OCR_MIN_SCORE` is left out and painted over, since it couldn't be checked.
- **Isolation**: images are decoded and read in a separate process limited by
  `OCR_TIMEOUT_SECONDS`, `OCR_MEMORY_BYTES` and `OCR_THREADS` (the local LLM shares the CPU).
  Images over 10,000 px a side or 40 megapixels are refused before decoding.
- **Engine**: RapidOCR (PaddleOCR's models on ONNX Runtime; models ship in the package, CPU only,
  works offline): `pip install rapidocr_onnxruntime`. Without it the attach button is hidden and
  the endpoint answers 503.

## Voice

**Ask by voice** (Debug and Chat): click the microphone and talk. A live waveform shows it's
hearing you, and a live transcript appears as you speak (the recording so far is re-read every
few seconds, redacted like everything else). Click **Done** (or press Enter; Esc cancels) and the
full transcript comes back in a **Here's what I heard** card: edit it, then **Send** (Debug:
**Analyze**), **Edit in box**, **Record again** or **Discard**; Ctrl+Enter sends. Nothing is sent
without that click, and the recording is never stored (an audit event records only the
redaction counts and length). **Spoken answers** (the speaker button in Chat, remembered per
browser): each redacted sentence of the answer is spoken as soon as it's written, with the next
one prepared while the current one plays. **Listen** on any answer reads it from the start.
Stop, sending a new question, or starting to talk interrupts it at once.

- **Speech to text**: faster-whisper (`STT_MODEL`, default `small`, int8 on the CPU), with voice
  activity detection so silence isn't turned into invented words. `STT_LANGUAGE=en` keeps
  transcripts in the language the Privacy Gateway's name detector reads. Whisper is told the
  words to expect (common developer terms, plus the project's own folder and file names from its
  code), and a short list of well-known mishearings is corrected ("engine x" → nginx, "poster
  is migration" → Postgres migration). The model downloads
  once on first use (about 500 MB for `small`; `base` is faster and less accurate).
- **Decoding** (WebM/Opus from Chrome and Firefox, MP4 from Safari) runs in a separate process
  limited in time and memory; recordings over `AUDIO_MAX_SECONDS` (120) are refused.
- **Text to speech**: Piper. Only redacted text is spoken, and the speech endpoint redacts it
  once more; placeholders are read as "a redacted name", "a redacted value"; code blocks,
  links and citation markers aren't read out.
- **Setup**: `pip install faster-whisper piper-tts`, then download a Piper voice and point
  `PIPER_VOICE` at it, e.g.

  ```bash
  mkdir -p backend/models/piper && cd backend/models/piper
  curl -LO https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx
  curl -LO https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json
  # .env: PIPER_VOICE=models/piper/en_US-lessac-medium.onnx
  ```

  Each button appears only once its part is set up. Browsers allow the microphone only on
  `https://` or `localhost`.

## Weekly digests

Every `DIGEST_WEEKDAY` from `DIGEST_HOUR` in `DIGEST_TIMEZONE`, each project gets a digest for
the previous Monday–Sunday: new documents, questions, ratings, incidents opened and resolved,
knowledge gaps, and **issues, decisions and open questions** the model finds in that week's
imports (each must quote its source verbatim or it's dropped). Members receive it unless they
opt out; quiet weeks are recorded but not emailed. A unique key per project and week means two
workers can't send the same digest. Admins can email themselves a preview of the week so far.

## Background worker

Long jobs run in a separate worker process, queued in Redis with [arq](https://arq-docs.helpmanual.io/):
debug analyses and investigations (an API restart doesn't stop them; their progress streams through
Redis, so reloading the page or opening **Watch progress** in Debug history picks a run up again,
and a run cut off by a worker restart resumes from its last LangGraph checkpoint), incident timelines, digests, evaluations, connector syncs and emails, plus the hourly maintenance
and the connector auto-sync schedule. Jobs survive API restarts and deploys, and a job that was
running when the worker stopped is picked up again when it restarts. Start it next to the API:

```bash
cd backend && arq app.worker.WorkerSettings          # add --watch app while developing
```

**After editing `.env`, restart both the API and the worker.** `--reload` and `--watch` only
react to code changes; `.env` is read once, when each process starts. Connector syncs run in the
worker, so a worker started before you added a provider's keys fails with "isn't set" errors.

If the worker isn't running, the app shows a banner and jobs wait in the queue. With SMTP unset,
emails (reset and invite links) are printed in the **worker's** terminal. `WORKER_MAX_JOBS` (4)
sets how many jobs run at once; model calls still take turns (`MODEL_CONCURRENCY`), people before
background jobs. For development without a worker, `DEBUG_RUNS_IN_WORKER=false` runs analyses in the API.

## Connectors

Project admins connect sources on the **Connectors** tab; DevLens then syncs them every
`CONNECTOR_SYNC_MINUTES` (60), or on "Sync now". Each sync fetches only what changed, sends it
through the Privacy Gateway, and indexes it like an import (there's no review step: adding the
connector is the admin's consent). Items whose text hasn't changed aren't redacted or embedded
again; items deleted at the source are removed. Tokens are encrypted with `CONNECTOR_SECRET_KEY`
(derived from `JWT_SECRET` when empty) and never returned by the API. People named in synced
items (Slack speakers, issue assignees) are redacted and added to the project's name hashes.

None of them needs a paid plan:

| Source | What's synced | What you need (free) |
|---|---|---|
| Slack | Channel messages and threads, one document per channel per day (first sync: last `SLACK_BACKFILL_DAYS`) | A Slack app with a bot token (`xoxb-`), scopes `channels:history channels:read channels:join groups:history groups:read users:read`. It joins the public channels you pick by itself; private channels need `/invite @your-app`. The free plan only keeps 90 days of history. |
| GitHub | Issues, PRs and comments; commits, workflow runs and deployments of the last 30 days; the code at the branch head | A fine-grained personal access token, read-only Contents, Issues, Pull requests, Metadata, plus Actions and Deployments for CI/CD |
| Jira Cloud | Issues matching a JQL query, with description and comments | Site URL, account email, API token (free plan: up to 10 users) |
| Google Drive | Docs, Sheets, Slides, PDFs, Word/Excel/PowerPoint (.docx/.xlsx/.pptx) and text files in a shared folder | A Google Cloud service account (no billing), Drive API enabled, folder shared with its email |
| Code folder | Code files in a folder on the DevLens server, plus its git log | The folder must be under `CODE_ROOTS` (empty turns this connector off). Admins pick it by browsing the server's folders in the form, or type a path. |

Step-by-step setup for each is shown in the app when you add one.

### Connect buttons (sign in instead of pasting tokens)

GitHub, Slack, Jira and Google Drive can also be connected with a **Connect with…** button:
the provider's sign-in page opens in a popup window, the admin approves read-only access, and
the form (still open in DevLens) fills in so they can pick channels, a repository, a Jira site
or a folder. DevLens never sees their password. Pasting a token still works ("Use a token
instead"). If the browser blocks the popup, the whole page goes to the provider and comes back.

**Disconnect** (the unplug icon on a connector) deletes the saved sign-in or token and stops
syncing, but keeps what was already synced searchable; **Reconnect** signs in again and catches
up. Sign-ins DevLens made are also revoked at Slack and Google; for GitHub and Jira, the message
says where to remove the app on their side. **Remove** (the bin icon) deletes the connector and
everything it synced.

Each button appears once its provider's app is registered and its keys are in `.env`. That's
done **once per DevLens install**; after that every admin just clicks. All four are free.
Every provider returns to `<base>/api/v1/oauth/<provider>/callback`, where `<base>` is
`OAUTH_REDIRECT_BASE`, or `FRONTEND_URL` when that's empty. Below, `<base>` is
`http://localhost:5173` for local development.

**GitHub** (a GitHub App: access limited to the repositories chosen at install, tokens that
expire after an hour):
1. github.com → Settings → Developer settings → GitHub Apps → **New GitHub App** (or an
   organization's settings, to own it there).
2. Callback URL **and** Setup URL: `<base>/api/v1/oauth/github/callback`; tick "Redirect on update".
   Leave "Request user authorization (OAuth) during installation" off. Webhook: untick Active.
3. Repository permissions: **Read-only** Contents, Pull requests, Metadata, Actions, Deployments;
   **Read and write** Issues (only used when someone files an issue from DevLens). (Actions and Deployments are only for the CI/CD view. Adding permissions to an
   installed app needs the installation's owner to accept them: GitHub → Settings → Applications →
   Installed GitHub Apps → Configure.)
4. Create it, then: generate a client secret, and generate a private key (a `.pem` file; keep it
   outside the repository).
5. `.env`: `GITHUB_APP_SLUG` (the name in the app's URL, github.com/apps/<slug>), `GITHUB_APP_ID`,
   `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `GITHUB_APP_PRIVATE_KEY_PATH=/path/to/key.pem`.
   For other accounts' repositories, set "Where can this GitHub App be installed?" to Any account.

**Slack:**
1. api.slack.com/apps → Create New App → From scratch.
2. OAuth & Permissions → Redirect URLs: `<base>/api/v1/oauth/slack/callback`. Slack only accepts
   **https** here: for local testing, run a tunnel (e.g. `cloudflared tunnel --url http://localhost:5173`)
   and set `SLACK_REDIRECT_BASE` to its https address (Slack only; the other providers keep using
   `http://localhost`). People still use DevLens at `FRONTEND_URL`.
3. Bot Token Scopes: `channels:history channels:read channels:join groups:history groups:read users:read`
   (`channels:join` lets the app join the public channels you pick; private ones need an `/invite`).
4. Basic Information → App Credentials → `.env`: `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`. To let
   other workspaces connect, turn on Manage Distribution → public distribution.

**Jira Cloud** (Atlassian OAuth 2.0; tokens refresh automatically):
1. developer.atlassian.com/console/myapps → Create → OAuth 2.0 integration.
2. Permissions → Jira API → Add, then Configure: scopes `read:jira-work` and `read:jira-user`.
3. Authorization → OAuth 2.0 (3LO) → Callback URL: `<base>/api/v1/oauth/jira/callback`.
4. Settings → `.env`: `ATLASSIAN_CLIENT_ID`, `ATLASSIAN_CLIENT_SECRET`. For other organizations'
   sites, enable sharing under Distribution.

**Google Drive:**
1. console.cloud.google.com → create a project → APIs & Services → enable the **Google Drive API**.
2. OAuth consent screen: Internal (a Google Workspace organization: no review) or External; add
   the scope `.../auth/drive.readonly`. External apps left in "Testing" only work for listed test
   users and their sign-ins expire after 7 days, so **publish** the app (unreviewed apps show a
   warning screen and allow up to 100 users; more needs Google's review of this restricted scope).
3. Credentials → Create OAuth client ID → Web application → Authorized redirect URI:
   `<base>/api/v1/oauth/gdrive/callback`.
4. `.env`: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`.

Restart the backend and worker after editing `.env`. The flow, for reference: the API stores a
one-time state (who, which project) in Redis and sends the browser to the provider; the
provider returns a code to the callback, which exchanges it server-side; the tokens wait,
encrypted, as a 30-minute "grant" only that admin can use in that project, while they pick
what to sync; creating the connector stores them encrypted with it. Expiring tokens (GitHub,
Jira, Google) are renewed at each sync, and Jira's rotating refresh tokens are saved even when
a sync fails.

## Code awareness

Code from GitHub or a code folder is indexed file by file: generated, vendored, binary and
credentials files are skipped (`.gitignore` is respected for folders), at most `CODE_MAX_FILES`
files of up to `CODE_MAX_FILE_BYTES` each. Code is redacted with the pattern detectors (secrets,
emails, phone numbers) but not the NER model, which mostly flags identifiers. Chunks are cut on
whole lines, preferably before top-level definitions, and start with `File: path (lines a-b)`,
so answers cite files and lines, and GitHub citations link to the exact commit.
Search adds exact matches for identifiers in the question (`get_pool_size`, `app/db.py`,
`OPS-123`, anything in backticks) to the vector search, so names that embeddings blur still hit.

## Models and speed

On a CPU, how long the model takes to **read** the prompt dominates the wait. Measured on this
project's development laptop (i5-1245U, no GPU):

| Model | Reads | Writes | A debug run |
|---|---|---|---|
| `qwen2.5:3b` | ~23 tokens/s | ~7 tokens/s | 2–4 minutes |
| `qwen2.5:7b` | ~10 tokens/s | ~3.4 tokens/s | 5–9 minutes (times out at 300 s) |

So a larger context window makes answers slower here, not better. `EVIDENCE_TOKEN_BUDGET` (3000)
caps the evidence in one prompt whatever `OLLAMA_NUM_CTX` allows; the Debug screen shows how
many tokens the model is reading and streams a draft as soon as it starts writing. Options:

- **CPU only:** `OLLAMA_MODEL=qwen2.5:3b`; plug the laptop in and use the Performance power mode.
- **For code:** `qwen2.5-coder:3b` / `qwen2.5-coder:7b` know code better at the same speed.
- **A GPU** (any 8 GB+ card) runs a 7B model 10–30x faster; then raise `OLLAMA_NUM_CTX` to
  16384–32768 (Qwen 2.5 supports 32K) and `EVIDENCE_TOKEN_BUDGET` to match.
- **Ollama cloud models** (`ollama signin`, then e.g. `OLLAMA_MODEL=gpt-oss:120b-cloud`) are far
  faster and have large windows, but redacted questions and evidence leave the machine; the app
  shows a banner while one is in use.

## Project chat

Conversational Q&A over the project's knowledge, private to each user. Each answer retrieves
evidence (using the previous question too, so follow-ups work), cites it as `[1]`, `[2]`, and
streams back over server-sent events:

| Event | Data |
|---|---|
| `status` | `{step, state, detail}`: steps `privacy`, `search`, `read`, `write`, `cite`, each `active` then `done` |
| `user_message` | the stored, redacted question and how many items were redacted |
| `token` | the next sanitized piece of the answer |
| `done` | message id, citations, follow-up `suggestions`, `elapsed_ms` |
| `error` | a safe message; details go to the server log only |

The answer is released sentence by sentence after each sentence passes the Privacy Gateway,
so unsanitized model output never reaches the client or the database; the UI animates the
text as it arrives. The model ends each answer with a `FOLLOW_UPS:` line, which the server
strips from the answer and returns as `suggestions` (with fallbacks if the model skips it).
`POST …/conversations/{id}/regenerate` replaces the last answer; the UI also offers Copy,
Explain simpler, Next steps, and Stop. Unlike Debug reports, chat answers are not claim-verified: use Debug when you
need evidence-checked root causes.

## Sessions

Sign-in returns a 15-minute access token and sets a 30-day refresh token in an HttpOnly,
SameSite=Strict cookie scoped to `/api/v1/auth`. The frontend renews access tokens through
`POST /auth/refresh` when a request gets 401, and new tabs restore the session the same way.
Refresh tokens rotate on every use; presenting an already-rotated token (outside a 30-second
grace window for concurrent tabs) revokes the whole sign-in. `POST /auth/logout` revokes it,
and a password reset revokes every session. Set `COOKIE_SECURE=true` behind HTTPS.

## Insights

Top-level dashboards (`/insights`) with one filter row: date range, projects, feature, model
and person. Filters live in the URL.

- **Usage & cost**: requests, tokens, cost, response time (avg and p95) and failure rate with
  deltas against the previous period; daily usage by feature (click a day for its calls);
  breakdowns by feature, model, project and person (click to filter); monthly budgets; the
  individual calls (metadata only); CSV export.
- **Quality**: helpful-answer rate over time, reasons for thumbs-down, recent thumbs-down
  with links back to the answer, and evaluation runs.

Every model call is recorded in `model_usage` (tokens, latency, status, feature, model, user,
project; never content) by a LangChain callback on the chat model; `usage_scope()` tags calls
with their project, user and feature. Embedding tokens are estimated (Ollama doesn't report them).
Cost = tokens × each project's admin-set price per 1K tokens, at current prices; local models
default to $0, so setting a hosted model's price shows what the same usage would cost there.
Budgets (cost and/or tokens per month) email the project's admins once at 80% and once at 100%.

Visibility: members see project totals; names in per-person breakdowns appear only for projects
the viewer administers, otherwise they collapse into "Other members". Chat text in the
thumbs-down list is shown only to its author; feedback comments are visible to project admins.

**Evaluations**: members save test questions with what a good answer must contain (keywords,
optionally a document it must cite). A run re-asks every question against a chosen Ollama model
and scores each answer deterministically: cited a source, contains every keyword, cites the
expected document. Runs record the prompt version (a hash of the chat prompt) so results from
different prompts aren't compared blindly.

## Chat import (Workflow A)

```
upload (.txt .md .log, or JSON chat export, ≤ 1 MB; or .pdf .docx .xlsx .pptx, ≤ 25 MB)
  → parse (documents: text extracted in a limited child process) → Privacy Gateway (secrets + PII) → stored sanitized preview + redaction counts
  → user reviews → confirm: chunk + embed into documents/chunks
                 → discard: deleted
```

The raw upload is never written anywhere. Unconfirmed previews are visible only to the
uploader and are deleted after `IMPORT_PREVIEW_TTL_HOURS`.

Participant names are also kept as keyed hashes (HMAC of each name and its parts, never the
names) in `project_name_hashes` once an import is confirmed, so text typed later in that project
— chat and debug questions, incident titles and events, feedback comments, test questions — is
checked against them too: a lowercase "bob" in an incident note becomes `<PERSON>`. Short names
can be recovered from a hash by trying a list of names, so this is a redaction safeguard, not a
secret store.

Chat participants are redacted by name, not left to the NER model, which misses many
non-English names and mislabels romanized Hindi words. Senders are read from WhatsApp text
exports (iOS and Android formats) and JSON exports, plus `@Mentions`; each person becomes a
stable `<PERSON_1>`, `<PERSON_2>`, … everywhere their full name, first name or surname appears.
Lowercase PERSON/LOCATION guesses from the NER model are ignored.

## Debug workflow (Workflow B)

```
FastAPI auth → project access → rate limit → Privacy Gateway
  → sanitize_input (invariant check)
  → retrieve_evidence → analyze_issue (LLM) → verify_findings → verify_claims (LLM)
  → route_result:
       supported              → persist_result → response
       insufficient, retry ok → retrieve_evidence (the next-best passages not read yet)
       retry exhausted        → insufficient_evidence → persist_result
       model error            → model_failure → persist_result
```

Vector search always returns the nearest passages, even for a question the project knows
nothing about. So before calling the model, `analyze_issue` checks that the evidence covers the
question: if a question names at least two specific terms and fewer than a third appear in the
evidence, it ends as `insufficient_evidence` without a model call (seconds instead of minutes,
and no confident answer about the wrong problem).

The app calls `POST /projects/{id}/debug/stream`, which streams server-sent events: `run`, a
`status` event as each step starts and ends, `draft` events (the summary and causes so far,
redacted, marked unverified) while the model writes, then `done` with the verified report.
The run continues on the server if the browser disconnects, and lands in Debug history.
`POST /projects/{id}/debug` still returns the whole report in one response.

Model output is run through the Privacy Gateway inside `analyze_issue`, before it enters graph
state. `verify_findings` drops any root cause whose excerpts aren't verbatim quotes (ignoring
case, whitespace and surrounding quote marks; at least 8 characters) of the retrieved evidence.
A quote that is verbatim but cited to the wrong passage, which small models do often, is
pointed at the passage that contains it. `verify_claims` then asks the model whether the cited
evidence supports each claim as an answer to the question asked: unsupported causes are dropped, and causes it couldn't
check are kept but flagged `claim_check: "unchecked"`.

### Investigate mode (the agent)

Debug has a second mode, **Investigate**, picked with the switch above the Analyze button. It
runs a LangGraph agent (`app/agent/graph.py`) that decides what to look at before the analysis:

```
sanitize → kickoff (search + past postmortems, no model call)
  → plan (model picks a tool, JSON mode) ⇄ act (runs it)   up to AGENT_MAX_STEPS times
  → gather (evidence from every step) → analyze_issue → verify_findings → verify_claims
  → finish → save
```

Its tools are read-only and project-scoped (`app/agent/tools.py`): search everything, search
code, search commits and CI/deploy history, read more of a document, live CI/CD status, recent
incidents, similar postmortems. The planner sees short summaries of what each step found, with
documents labelled D1, D2… so a small model can refer to them. It stops when it chooses
`finish`, repeats itself, or hits the step limit (default 3; each step is a model call of about
15–30 s on a CPU). What it found then goes through the same analysis and verification as Quick
analysis, so citations must still be verbatim and claims still backed. Live tool results (CI/CD,
incidents) become citable evidence too, and their citations carry a title.

The steps stream to the page as `agent_step` events and are saved on the run (`mode`, `steps`),
so Debug history shows how it got there. Expect several minutes on a local CPU model, against
one or two for Quick analysis. Investigations have their own rate limit (5 a minute).

## MCP server (use DevLens from Claude Code, Cursor…)

DevLens is also an MCP server, at `/mcp` (streamable HTTP, stateless). An AI tool connected to
it can search a project's knowledge, read documents, find similar postmortems, list incidents
and check CI/CD. That tool's own model does the reasoning, so it's quick even though DevLens's
local model isn't.

- **Tokens:** each person creates personal access tokens in **Profile → MCP access** (shown once,
  stored as a hash, 30/90/365 days or no expiry, revocable). A token acts as its owner: it sees
  only their projects.
- **Per project, off by default:** an admin turns it on in **Settings → MCP access**, because
  what the tools return goes to a model outside DevLens. It's the same redacted text DevLens's
  own model sees; live CI/CD text is redacted too.
- **Read-only and audited:** six tools (`list_projects`, `search_knowledge`, `read_document`,
  `find_similar_postmortems`, `list_incidents`, `ci_status`), all marked read-only. Every call is
  in the project's activity log, and each token is limited to 60 calls a minute.

Connect Claude Code (Profile shows this with your token filled in):

```bash
claude mcp add --transport http devlens http://localhost:5173/mcp --header "Authorization: Bearer dlp_…"
```

Other clients take the same URL and header in their JSON config. The Vite dev server proxies
`/mcp` like `/api`; the API also serves it directly on port 8000.

### Checkpoints and retention

Each run's id is its LangGraph thread id. Checkpoints hold the sanitized question, evidence and
model output. They are encrypted at rest (AES-256-GCM, `CHECKPOINT_SECRET_KEY` or a key derived from `JWT_SECRET`), including the plain text values LangGraph would otherwise store as readable JSON, and:

- a run's checkpoints are deleted as soon as it finishes;
- deleting a run (`DELETE /projects/{id}/debug-runs/{run_id}`) deletes its checkpoints;
- if the graph crashes or its model call fails, the run is marked `error` and its checkpoints
  are kept until an hourly sweep removes them after `CHECKPOINT_RETENTION_HOURS`. The same sweep
  marks runs stuck in `running` as `abandoned` and deletes expired import previews.

While its checkpoints are kept, a failed run can be **resumed** instead of asked again:
- A run that fails keeps its checkpoints, and its author or an admin can **resume** it
  (`POST /projects/{id}/debug-runs/{run_id}/resume`, or **Resume** in Debug and Debug history).
  A run cut off partway carries on from where it stopped; a run whose model call failed (a
  timeout or unusable output) carries on from the state saved just before that call. Either
  way the evidence and earlier steps are kept and only the failed step runs again.
- With `DEBUG_RUNS_IN_WORKER=false` (runs in the API process), runs a restart cut off are
  started again when the API comes back.

## Setup

Needs Python 3.12, PostgreSQL 16+ with pgvector, Redis, Ollama and Node 18+.

```bash
# One-time database setup (needs superuser for the extension)
sudo -u postgres psql -c "CREATE USER devlens WITH PASSWORD 'devlens';" \
  -c "CREATE DATABASE devlens OWNER devlens;"
sudo -u postgres psql -d devlens -c "CREATE EXTENSION vector;"
# or: docker compose up -d   (Postgres 16 + pgvector)

sudo apt install redis-server     # rate limiting and the job queue; requests get 503 while Redis is down

ollama pull qwen2.5:3b            # or qwen2.5:7b with a GPU; see "Models and speed"
ollama pull nomic-embed-text

cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m spacy download en_core_web_lg     # Presidio's default NLP model
cp .env.example .env                        # then set JWT_SECRET (command is in the file)

pytest
uvicorn app.main:app --reload --no-access-log --timeout-graceful-shutdown 3   # applies migrations on startup; open live streams don't hold up a reload
arq app.worker.WorkerSettings --watch app       # in a second terminal: background jobs

cd ../frontend
npm install
npm run dev                                 # http://localhost:5173, proxies /api to :8000
```

Set `DEVLENS_API_URL` to point the frontend dev server at a backend on another address.
On CPU-only machines a debug run can take several minutes: raise `MODEL_TIMEOUT_SECONDS`
if runs end with status `error`, or use a smaller model (`OLLAMA_MODEL=qwen2.5:3b`).
`OLLAMA_NUM_CTX` sets the model's context window; retrieved evidence is trimmed to fit it.
Weekly digests go out on `DIGEST_WEEKDAY` (0 = Monday) at `DIGEST_HOUR` in `DIGEST_TIMEZONE`.
To send real invite, reset and digest emails, set `SMTP_HOST`, `SMTP_USERNAME`, `SMTP_PASSWORD` and
`SMTP_FROM` in `.env` (for Gmail, use an app password); `FRONTEND_URL` must be the address
people open DevLens at.
Keep `watchfiles` installed: without it `--reload` polls every file in `.venv` and pins a CPU core.

### Schema changes

Edit `app/db/models.py`, then from `backend/` run
`alembic revision --autogenerate -m "describe change"`, review the generated file, and restart.
LangGraph's checkpoint tables are created by the checkpointer itself, not by Alembic.

## Implementation order

1. ~~Privacy service, tested independently~~ (secret detection tested; add PII fixtures)
2. ~~PostgreSQL models, sanitized retrieval, Alembic migrations~~
3. ~~LangChain + Ollama~~
4. ~~LangGraph nodes and conditional edges~~
5. ~~FastAPI endpoint, real authentication~~
6. ~~React upload / review / debug UI~~
7. ~~Postgres checkpointer, distributed rate limiting, claim-level verification~~
8. ~~Phase 1: usage & cost and quality dashboards, feedback, evaluations, refresh tokens~~
9. ~~Phase 2: incident timelines, project overview, weekly digests; profiles~~
10. ~~Phase 3a: Redis job queue, streamed debug runs, connectors, code awareness~~
11. Security tests and broader evaluation sets

## Still to build

- **Phase 3b:** Google/Microsoft sign-in to DevLens itself; Jira Server/Data Center; OCR for scanned PDFs.
- **PII fixtures and evaluation metrics:** names of people who are neither senders nor
  @mentioned still depend on the NER model, which is why the import preview asks the user to
  review before confirming. Pseudonyms are per import. Name hashes exist only for chats
  imported since they were added; older imports would need re-importing to contribute them.
- **Small-model quality:** on a 3B model, timeline events are sometimes mislabelled (a genuine
  quote under the wrong event type); people can fix them in place.
- **Workflow A as a LangGraph graph**, only if it needs retries, large-file processing, or
  durable approval pauses.
- **Agent quality on small models:** a 3B model picks sensible tools but stops early; with a
  bigger model, raise `AGENT_MAX_STEPS`. MCP is read-only for now (no write tools), and has no
  OAuth sign-in: clients use personal tokens.
