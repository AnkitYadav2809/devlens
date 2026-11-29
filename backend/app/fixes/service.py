"""Fix pull requests: from an answer to a reviewed PR, its checks, an optional merge, the deploy.

    propose (Chat answer or Debug report) → worker drafts exact edits of the real files
      → a member reviews the diff and approves (optionally: merge when checks pass)
      → worker opens a PR on a new branch → watcher follows the PR's workflow runs
      → all green and auto-merge on: squash-merge (only the commit that passed)
      → watcher follows the runs on the merge commit (the deploy) → done, or failed with the error

Every stage is recorded on the action request (status, and result["stage"]) so the app can show
it, and failures come with the failed step's log, redacted. Nothing is written to GitHub before
a person approves, nothing is merged unless they asked and every check passed, and DevLens never
pushes to an existing branch.

Privacy: the model only sees redacted files. Edits are exact search/replace pairs checked against
the real file (app/fixes/edits.py), and the real files are re-fetched at the reviewed commit when
the PR is opened; they're never stored.
"""
import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from sqlalchemy import select, update

from app.ai.llm import model_for
from app.ai.usage import usage_scope
from app.connectors import ci, github, secrets
from app.connectors.base import ConnectorError
from app.core import jobs
from app.core.config import settings
from app.db.models import ActionRequest, AuditEvent, ChatMessage, Connector, DebugRun, Document
from app.db.session import SessionLocal
from app.fixes import edits, github_ops
from app.fixes.edits import EditRejected, FileState
from app.incidents import linking as incident_links
from app.learning import regressions
from app.notifications import service as notifications
from app.privacy.project import project_name_hashes
from app.privacy.service import sanitize

logger = logging.getLogger("devlens")

MAX_FILES = 3
MAX_FILE_CHARS = 60_000
ACTIVE_STAGES = ("checks", "checks_passed", "merged")
# Which fix stages people hear about, as (notification kind, title).
STAGE_NOTICES = {
    "checks_failed": ("fix_checks_failed", "Checks failed on PR #{pr}: {title}"),
    "no_checks": ("fix_needs_you", "PR #{pr} has no checks, so it wasn't merged: {title}"),
    "merge_blocked": ("fix_needs_you", "GitHub didn't merge PR #{pr}: {title}"),
    "checks_passed": ("fix_needs_you", "PR #{pr} passed its checks and is ready to merge: {title}"),
    "merged": ("fix_merged", "PR #{pr} merged: {title}"),
    "deployed": ("fix_deployed", "PR #{pr} deployed: {title}"),
    "deploy_failed": ("deploy_failed", "Deploy failed after merging PR #{pr}: {title}"),
}
# How long to wait for runs to appear, and for the whole thing before giving up watching.
NO_RUNS_AFTER = timedelta(minutes=10)
GIVE_UP_AFTER = timedelta(hours=3)
FOOTER = "_Proposed by DevLens from a redacted view of the code and reviewed by a person before it was opened._"
_PATH = re.compile(r"[\w.@-]+(?:/[\w.@-]+)*\.[A-Za-z0-9]{1,8}\b|(?:^|\s)(\.github/[\w./-]+)")
OK_CONCLUSIONS = ("success", "skipped", "neutral")

json_llm = model_for("analysis", json=True)
# A second attempt when the model misquoted the file: minutes more on a CPU, but often enough.
RETRIES = 1

RETRY_PROMPT = """That edit couldn't be used: {problem}

"search" must be copied character for character from the file shown above, including indentation,
and appear exactly once. Copy two to five whole lines around the change, exactly as they are. Answer
with the same JSON shape again."""


def retryable_problem(problem: str) -> bool:
    """Misquotes are worth a second try; refusals for safety (redacted text, secrets) aren't."""
    return any(k in problem for k in ("appears", "doesn't say", "not one of the files", "no replacement", "don't change",
                                     "no longer parses"))

FIX_PROMPT = """You turn a diagnosis of a software problem into the smallest correct code change.

Diagnosis (from DevLens; may be wrong or incomplete, so check it against the files):
{diagnosis}

Files from the repository (some values are redacted as placeholders like <PERSON_1>; never write
a placeholder and never edit a line that contains one):
{files}

Rules:
- Only change these files. Make the smallest change that fixes the problem. Keep comments,
  indentation and style exactly as they are.
- Each edit is an exact search/replace: "search" must be copied character for character from the
  file, appear exactly once, and be short (a few lines). "replace" is the new text.
- If the real fix is not a code change (a missing secret, variable, setting or server; something
  to do outside the repository), return no edits and say exactly what must be done instead.
- Never add secrets, tokens or passwords.

Answer with JSON only:
{{"title": "short PR title", "summary": "what's wrong and what the change does, 2-5 sentences",
  "edits": [{{"path": "file path", "search": "exact text", "replace": "new text"}}],
  "not_a_code_change": "empty, or what must be done outside the code instead"}}"""


class FixError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _github_target(session, project_id: str) -> Connector | None:
    return await session.scalar(
        select(Connector).where(Connector.project_id == project_id, Connector.kind == "github",
                                Connector.secret.is_not(None)).order_by(Connector.created_at)
    )


def in_progress(req: ActionRequest) -> bool:
    return req.status in ("drafting", "pending", "approved") or (
        req.status == "done" and (req.result or {}).get("stage") in ACTIVE_STAGES)


async def start(*, project_id: str, user_id: str, source_kind: str, source_id: str) -> tuple[ActionRequest, bool]:
    """Record the proposal and queue the draft (a model call: minutes on a CPU).

    One fix at a time per answer: if one is still in progress, that one is returned instead
    (the bool says whether it's new), whoever asks and however often.
    """
    async with SessionLocal() as session:
        earlier = (await session.scalars(
            select(ActionRequest).where(ActionRequest.project_id == project_id, ActionRequest.kind == "open_pr",
                                        ActionRequest.payload["source_id"].astext == source_id)
            .order_by(ActionRequest.created_at.desc())
        )).all()
        current = next((r for r in earlier if in_progress(r)), None)
        if current is not None:
            return current, False
        target = await _github_target(session, project_id)
        if target is None:
            raise FixError(409, "Connect a GitHub repository first (Connectors).")
        if source_kind == "debug_run":
            ok = await session.scalar(select(DebugRun.id).where(DebugRun.id == source_id, DebugRun.project_id == project_id,
                                                                DebugRun.report.is_not(None)))
        else:
            ok = await session.scalar(select(ChatMessage.id).where(ChatMessage.id == source_id,
                                                                   ChatMessage.role == "assistant"))
        if not ok:
            raise FixError(404, "That answer isn't available.")
        req = ActionRequest(
            id=str(uuid.uuid4()), project_id=project_id, run_id=source_id if source_kind == "debug_run" else None,
            kind="open_pr", status="drafting", requested_by=user_id,
            payload={"source_kind": source_kind, "source_id": source_id, "connector_id": target.id,
                     "target": {"kind": "github", "name": target.name, "where": target.config.get("repo") or ""}},
            expires_at=_now() + timedelta(hours=settings.CHECKPOINT_RETENTION_HOURS),
        )
        session.add(req)
        session.add(AuditEvent(project_id=project_id, user_id=user_id, action="fix_requested",
                               details={"action_id": req.id, "source_kind": source_kind}))
        await session.commit()
    await jobs.enqueue("fix_draft", req.id, job_id=f"fix-draft:{req.id}")
    return req, True


async def _diagnosis(session, req: ActionRequest) -> tuple[str, set[str]]:
    """The redacted text of the answer to fix from, and the documents it cites."""
    p = req.payload
    if p["source_kind"] == "debug_run":
        run = await session.get(DebugRun, p["source_id"])
        report = run.report or {}
        parts = [f"Problem: {run.sanitized_question}", f"Summary: {report.get('summary', '')}"]
        cited = set()
        for c in report.get("likely_causes") or []:
            parts.append(f"Cause: {c.get('cause')} — {c.get('explanation', '')}")
            cited |= {e["document_id"] for e in c.get("evidence") or []}
        parts += [f"Suggested fix: {f}" for f in report.get("suggested_fixes") or []]
        return "\n".join(parts), cited
    msg = await session.get(ChatMessage, p["source_id"])
    question = await session.scalar(
        select(ChatMessage.content).where(ChatMessage.conversation_id == msg.conversation_id,
                                          ChatMessage.role == "user", ChatMessage.created_at < msg.created_at)
        .order_by(ChatMessage.created_at.desc()).limit(1)
    )
    cited = {c["document_id"] for c in msg.citations or []}
    return f"Question: {question or ''}\nAnswer: {msg.content}", cited


async def _candidate_paths(session, req: ActionRequest, diagnosis: str, cited: set[str]) -> list[str]:
    """Code files of the connected repository that the answer cites or names."""
    rows = (await session.execute(
        select(Document.id, Document.title).where(Document.connector_id == req.payload["connector_id"],
                                                  Document.source_type == "code")
    )).all()
    by_id = {doc_id: title for doc_id, title in rows}
    titles = set(by_id.values())
    paths = [by_id[d] for d in cited if d in by_id]
    for m in _PATH.finditer(diagnosis):
        named = (m.group(1) or m.group(0)).strip()
        hit = named if named in titles else next((t for t in titles if t.endswith("/" + named)), None)
        if hit:
            paths.append(hit)
    return list(dict.fromkeys(paths))[:MAX_FILES]


async def _set(action_id: str, **values) -> None:
    async with SessionLocal() as session:
        await session.execute(update(ActionRequest).where(ActionRequest.id == action_id).values(**values))
        await session.commit()


async def _fail(action_id: str, detail: str, reason: str = "error") -> None:
    await _set(action_id, status="failed", result={"reason": reason, "detail": detail[:2000]})
    async with SessionLocal() as session:
        req = await session.get(ActionRequest, action_id)
    if req is not None:
        await notifications.notify(
            [req.requested_by], kind="fix_failed", project_id=req.project_id, link=f"/projects/{req.project_id}/history",
            title="This isn't a code change" if reason == "not_code" else "No fix pull request was proposed",
            body=detail[:500])


def _redact(text: str, hashes: set[str]) -> str:
    # Code and logs: secrets, emails, phones and known names; not the name-guessing model.
    return sanitize(text, detect_names=False, known_name_hashes=hashes).text


async def draft(action_id: str) -> None:
    """The worker's job: draft exact edits, check them, and leave the proposal for review."""
    async with SessionLocal() as session:
        req = await session.get(ActionRequest, action_id)
        if req is None or req.status != "drafting":
            return
        connector = await session.get(Connector, req.payload["connector_id"])
        diagnosis, cited = await _diagnosis(session, req)
        paths = await _candidate_paths(session, req, diagnosis, cited)
    if connector is None or not connector.secret:
        return await _fail(action_id, "The GitHub connector was removed.")
    if not paths:
        return await _fail(action_id, "The answer doesn't point at a file in the connected repository, so there's "
                                      "nothing to edit. Ask about the specific file, or make the change by hand.",
                           reason="no_files")
    hashes = await project_name_hashes(req.project_id)
    secret = secrets.decrypt(connector.secret)
    repo = github._repo(connector.config)
    try:
        async with await github.client(secret) as gh:
            branch = connector.config.get("branch") or (await gh.json(f"/repos/{repo}"))["default_branch"]
            base = await github_ops.head_sha(gh, repo, branch)
            files: dict[str, FileState] = {}
            blobs: dict[str, str] = {}
            for path in paths:
                real, blob = await github_ops.file_at(gh, repo, path, base)
                if len(real) > MAX_FILE_CHARS:
                    continue
                files[path] = FileState(path=path, real=real, redacted=await asyncio.to_thread(_redact, real, hashes))
                blobs[path] = blob
    except ConnectorError as exc:
        return await _fail(action_id, str(exc))
    if not files:
        return await _fail(action_id, "The files involved are too large to edit from DevLens.", reason="no_files")

    shown = "\n\n".join(f"=== {path} ===\n{f.redacted}" for path, f in files.items())
    messages = [("human", FIX_PROMPT.format(diagnosis=diagnosis, files=shown))]
    first_problem = None
    for attempt in range(1 + RETRIES):
        try:
            with usage_scope(project_id=req.project_id, user_id=req.requested_by, feature="fix_draft", ref_id=action_id):
                reply = await asyncio.wait_for(json_llm.ainvoke(messages),
                                               timeout=settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS)
            proposal = json.loads(reply.content[reply.content.find("{"): reply.content.rfind("}") + 1])
        except Exception as exc:
            logger.warning("Fix draft failed: %s", type(exc).__name__)
            return await _fail(action_id, "The model couldn't draft a change. Try again, or make it by hand.")

        outside = (proposal.get("not_a_code_change") or "").strip()
        raw_edits = proposal.get("edits") if isinstance(proposal.get("edits"), list) else []
        if outside and not raw_edits:
            return await _fail(action_id, _redact(outside, hashes), reason="not_code")
        for f in files.values():
            f.edits = []  # a retry starts from the files as they are
        try:
            done, patch = edits.build(files, [e for e in raw_edits if isinstance(e, dict)])
            break
        except EditRejected as exc:
            first_problem = first_problem or str(exc)
            if attempt < RETRIES and retryable_problem(str(exc)):
                # Tell the model exactly what was wrong and let it try once more.
                messages += [("ai", reply.content), ("human", RETRY_PROMPT.format(problem=str(exc)))]
                continue
            detail = (f"The model couldn't quote the file exactly, even after a second try ({exc}). Small local models "
                      "often can't; a larger one (OLLAMA_MODEL_ANALYSIS) does better, or make the change by hand."
                      if attempt else str(exc))
            if outside:
                detail += f"\n\nThe model also said: {_redact(outside, hashes)}"
            return await _fail(action_id, detail, reason="rejected")
    title = _redact((proposal.get("title") or "Fix from DevLens").strip(), hashes)[:200]
    summary = _redact((proposal.get("summary") or "").strip(), hashes)
    payload = {
        **req.payload, "repo": repo, "base_branch": branch, "base_sha": base,
        "title": title, "body": f"{summary}\n\n{FOOTER}", "summary": summary, "diff": patch,
        "files": [{"path": f.path, "blob_sha": blobs[f.path], "edits": f.edits} for f in done],
        "note": _redact(outside, hashes) if outside else None,
        "auto_merge": False,
    }
    await _set(action_id, status="pending", payload=payload,
               expires_at=_now() + timedelta(hours=settings.CHECKPOINT_RETENTION_HOURS))
    await notifications.notify([req.requested_by], kind="fix_ready", project_id=req.project_id,
                               title=f"Fix ready to review: {title}", body=summary,
                               link=f"/projects/{req.project_id}/history")


async def open_pr(action_id: str) -> None:
    """After approval: re-apply the reviewed edits to the files at the reviewed commit, open the PR."""
    async with SessionLocal() as session:
        req = await session.get(ActionRequest, action_id)
        if req is None or req.status != "approved":
            return
        connector = await session.get(Connector, req.payload["connector_id"])
    if connector is None or not connector.secret:
        return await _fail(action_id, "The GitHub connector was removed.")
    p = req.payload
    hashes = await project_name_hashes(req.project_id)
    secret = secrets.decrypt(connector.secret)
    app_auth = bool(secret.get("installation_id"))
    branch = f"devlens/fix-{action_id[:8]}"
    try:
        async with await github.client(secret) as gh:
            out = []
            for f in p["files"]:
                real, blob = await github_ops.file_at(gh, p["repo"], f["path"], p["base_sha"])
                state = FileState(path=f["path"], real=real, redacted=_redact(real, hashes))
                edits.apply_edits(state, f["edits"])  # the same checks again, on the real file
                out.append((f["path"], state.new_real, blob))
            try:
                pr = await github_ops.open_pull_request(
                    gh, p["repo"], base_branch=p["base_branch"], base_sha=p["base_sha"], branch=branch,
                    files=out, title=p["title"], body=_redact(p["body"], hashes),
                )
            except ConnectorError as exc:
                raise github_ops.refused(exc, app_auth, "open the pull request")
    except (ConnectorError, EditRejected) as exc:
        return await _fail(action_id, str(exc))
    await _set(action_id, status="done", result={
        "stage": "checks", "pr_number": pr["number"], "pr_url": pr["url"], "branch": branch,
        "head_sha": pr["head_sha"], "auto_merge": bool(p.get("auto_merge")), "opened_at": _now().isoformat(),
        "runs": [],
    })
    async with SessionLocal() as session:
        session.add(AuditEvent(project_id=req.project_id, user_id=req.decided_by, action="fix_pr_opened",
                               details={"action_id": action_id, "pr": pr["number"]}))
        await session.commit()
        opened = await session.get(ActionRequest, action_id)
    await incident_links.on_fix_stage(opened, "checks")


def _summary(runs: list[dict]) -> list[dict]:
    return [{"workflow": r.get("name"), "state": ci.run_state(r), "url": r.get("html_url"), "event": r.get("event")}
            for r in runs]


def evaluate_runs(runs: list[dict]) -> str:
    """waiting (none yet, or some still running), passed, or failed."""
    if not runs or any(r.get("status") != "completed" for r in runs):
        return "waiting"
    return "passed" if all((r.get("conclusion") or "") in OK_CONCLUSIONS for r in runs) else "failed"


async def _excerpts(gh, repo: str, runs: list[dict], hashes: set[str]) -> list[dict]:
    found = await ci.failure_excerpts(gh, repo, runs)
    return [{**e, "tail": _redact(e.get("tail") or "", hashes)} for e in found]


async def advance(req: ActionRequest) -> dict | None:
    """One step of following a fix PR. Returns the new result when something changed."""
    r, p = dict(req.result or {}), req.payload
    async with SessionLocal() as session:
        connector = await session.get(Connector, p["connector_id"])
    if connector is None or not connector.secret:
        return {**r, "stage": "stopped", "detail": "The GitHub connector was removed."}
    opened = datetime.fromisoformat(r["opened_at"])
    if _now() - opened > GIVE_UP_AFTER:
        return {**r, "stage": "timed_out", "detail": "Stopped following it after 3 hours; check GitHub."}
    hashes = await project_name_hashes(req.project_id)
    secret = secrets.decrypt(connector.secret)
    async with await github.client(secret) as gh:
        repo = p["repo"]
        if r["stage"] == "checks":
            runs = await github_ops.runs_for(gh, repo, r["head_sha"])
            verdict = evaluate_runs(runs)
            if verdict == "waiting":
                if not runs and _now() - opened > NO_RUNS_AFTER:
                    return {**r, "stage": "no_checks",
                            "detail": "No workflow ran on the pull request, so DevLens won't merge it. Review and "
                                      "merge it on GitHub."}
                return {**r, "runs": _summary(runs)} if _summary(runs) != r.get("runs") else None
            if verdict == "failed":
                return {**r, "stage": "checks_failed", "runs": _summary(runs),
                        "failures": await _excerpts(gh, repo, runs, hashes)}
            if not r.get("auto_merge"):
                return {**r, "stage": "checks_passed", "runs": _summary(runs)}
            try:
                merge_sha = await github_ops.merge(gh, repo, r["pr_number"], r["head_sha"])
            except ConnectorError as exc:
                return {**r, "stage": "merge_blocked", "runs": _summary(runs),
                        "detail": f"Checks passed but GitHub didn't merge it: {exc}"}
            return {**r, "stage": "merged", "runs": _summary(runs), "merge_sha": merge_sha,
                    "merged_at": _now().isoformat(), "merged_by": "devlens"}
        if r["stage"] == "checks_passed":
            pr = await github_ops.pull_request(gh, repo, r["pr_number"])
            if pr.get("merged"):
                return {**r, "stage": "merged", "merge_sha": pr.get("merge_commit_sha"), "merged_at": _now().isoformat()}
            if pr.get("state") == "closed":
                return {**r, "stage": "closed"}
            return None
        if r["stage"] == "merged":
            runs = await github_ops.runs_for(gh, repo, r["merge_sha"])
            merged_at = datetime.fromisoformat(r["merged_at"])
            verdict = evaluate_runs(runs)
            if verdict == "waiting":
                if not runs and _now() - merged_at > NO_RUNS_AFTER:
                    return {**r, "stage": "merged_no_runs",
                            "detail": "Merged. No workflow ran on the merge commit, so there's no deploy to follow."}
                return {**r, "deploy_runs": _summary(runs)} if _summary(runs) != r.get("deploy_runs") else None
            if verdict == "failed":
                return {**r, "stage": "deploy_failed", "deploy_runs": _summary(runs),
                        "failures": await _excerpts(gh, repo, runs, hashes)}
            return {**r, "stage": "deployed", "deploy_runs": _summary(runs)}
    return None


async def watch() -> None:
    """Every minute in the worker: move each open fix PR along."""
    async with SessionLocal() as session:
        active = (await session.scalars(
            select(ActionRequest).where(ActionRequest.kind == "open_pr", ActionRequest.status == "done",
                                        ActionRequest.result["stage"].astext.in_(ACTIVE_STAGES))
        )).all()
    for req in active:
        try:
            new = await advance(req)
        except ConnectorError as exc:
            logger.warning("Following fix %s: %s", req.id, exc)
            continue
        if new is None:
            continue
        if new["stage"] == "deployed":
            new = {**new, **await regressions.remember(req)}
        await _set(req.id, result=new)
        if new["stage"] != (req.result or {}).get("stage"):
            req.result = new
            await incident_links.on_fix_stage(req, new["stage"])
            if said := STAGE_NOTICES.get(new["stage"]):
                kind, title = said
                await notifications.notify(
                    [req.requested_by, req.decided_by], kind=kind, project_id=req.project_id,
                    title=title.format(pr=new.get("pr_number"), title=req.payload.get("title") or "the fix"),
                    body=new.get("detail"), link=new.get("pr_url") and f"/projects/{req.project_id}/history")
        if new["stage"] in ("checks_failed", "deploy_failed", "deployed", "merged"):
            async with SessionLocal() as session:
                session.add(AuditEvent(project_id=req.project_id, user_id=req.decided_by, action=f"fix_{new['stage']}",
                                       details={"action_id": req.id, "pr": new.get("pr_number")}))
                await session.commit()
        if new["stage"] in ("checks_failed", "deploy_failed"):
            # The failed logs become knowledge too, for the next question.
            await jobs.enqueue("sync_connector", req.payload["connector_id"], job_id=f"sync:{req.payload['connector_id']}")
