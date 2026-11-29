"""A deployed fix whose error comes back.

When a fix pull request deploys, DevLens keeps the error's signature: the distinctive error lines
of the problem it fixed ("ModuleNotFoundError: No module named 'x'", "Missing STAGING_HOST").
Every few minutes it checks CI failure logs synced since the deploy; a log containing a
signature marks the fix as regressed, with the log to look at. Text matching only, no model.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db.models import ActionRequest, AuditEvent, ChatMessage, DebugRun, Document
from app.db.session import SessionLocal
from app.debugging import stacktrace

logger = logging.getLogger("devlens")

WATCH_DAYS = 30
MAX_SIGNATURES = 8
_ERRORISH = re.compile(r"(?i)\b(error|exception|failed|failure|missing|not found|refused|denied|timed? ?out|panic|fatal)\b")
_NOISE = re.compile(r"(?i)process completed with exit code|^error:?\s*$|##\[error\]\s*$")
_BARE_ERROR = re.compile(r"(?<![a-z])error:")
_VOLATILE = re.compile(r"\b\d{4}-\d{2}-\d{2}[t ][\d:.]+z?\b|\b[0-9a-f]{7,40}\b|\b\d{3,}\b|0x[0-9a-f]+", re.I)


def normalize(line: str) -> str:
    """Comparable form: lowercase, no timestamps, hashes, long numbers or extra spaces."""
    line = _VOLATILE.sub("#", line.lower())
    # A bare "ERROR:" prefix (from log lines), not the end of "ModuleNotFoundError:".
    line = _BARE_ERROR.sub(" ", line)
    return " ".join(line.split()).strip(" .:-#")


def signatures(text: str) -> list[str]:
    """The distinctive error lines in a problem description, comparable across logs."""
    found: list[str] = []
    trace = stacktrace.parse(text)
    if trace and trace.exception:
        found.append(normalize(f"{trace.exception}: {trace.message or ''}"))
    for line in text.splitlines():
        if not _ERRORISH.search(line) or _NOISE.search(line):
            continue
        # The error clause on its own too: "Deploy fails: Missing STAGING_HOST" is reported in
        # people's words, but only "Missing STAGING_HOST" will appear in a log.
        for part in re.split(r":\s+|\s+-\s+", line):
            if _ERRORISH.search(part):
                found.append(normalize(part))
        found.append(normalize(line))
    good = [s for s in dict.fromkeys(found) if 12 <= len(s) <= 160 and not s.startswith("<")]
    return good[:MAX_SIGNATURES]


def first_match(content: str, sigs: list[str]) -> str | None:
    normalized = "\n".join(normalize(line) for line in content.splitlines())
    return next((s for s in sigs if s in normalized), None)


async def problem_text(session, fix: ActionRequest) -> str:
    """What the fix was for: the debug question (and its report summary), or the chat question."""
    p = fix.payload
    if p.get("source_kind") == "debug_run":
        run = await session.get(DebugRun, p.get("source_id"))
        return run.sanitized_question if run else ""
    msg = await session.get(ChatMessage, p.get("source_id"))
    if msg is None:
        return ""
    question = await session.scalar(
        select(ChatMessage.content).where(ChatMessage.conversation_id == msg.conversation_id, ChatMessage.role == "user",
                                          ChatMessage.created_at < msg.created_at)
        .order_by(ChatMessage.created_at.desc()).limit(1))
    return question or ""


async def remember(fix: ActionRequest) -> dict:
    """Called when a fix deploys: what to watch for. Returns fields to add to its result."""
    async with SessionLocal() as session:
        text = await problem_text(session, fix)
    return {"signatures": signatures(text), "deployed_at": datetime.now(timezone.utc).isoformat()}


async def check() -> int:
    """Every few minutes in the worker: mark deployed fixes whose error is back. Returns how many."""
    since = datetime.now(timezone.utc) - timedelta(days=WATCH_DAYS)
    async with SessionLocal() as session:
        fixes = [f for f in (await session.scalars(
            select(ActionRequest).where(ActionRequest.kind == "open_pr", ActionRequest.status == "done",
                                        ActionRequest.result["stage"].astext == "deployed",
                                        ActionRequest.created_at >= since)
        )).all() if (f.result or {}).get("signatures") and not (f.result or {}).get("regression")]
        found = 0
        for fix in fixes:
            r = fix.result
            deployed = datetime.fromisoformat(r["deployed_at"])
            logs = (await session.scalars(
                select(Document).where(Document.project_id == fix.project_id, Document.source_type == "ci",
                                       Document.external_id.like("ci-log:%"),
                                       (Document.updated_at >= deployed) | (Document.created_at >= deployed))
                .order_by(Document.created_at.desc()).limit(50)
            )).all()
            for doc in logs:
                sig = first_match(doc.sanitized_content, r["signatures"])
                if sig:
                    fix.result = {**r, "regression": {"document_id": doc.id, "title": doc.title, "url": doc.url,
                                                      "signature": sig, "seen_at": datetime.now(timezone.utc).isoformat()}}
                    session.add(AuditEvent(project_id=fix.project_id, user_id=fix.decided_by, action="fix_regressed",
                                           details={"action_id": fix.id, "document_id": doc.id}))
                    found += 1
                    break
        await session.commit()
    for fix in fixes:
        if (fix.result or {}).get("regression"):
            # Reopen its incidents and say why (outside the session above, which has committed).
            from app.incidents.linking import on_regression

            await on_regression(fix, fix.result["regression"])
    return found


async def for_project(project_id: str) -> list[dict]:
    async with SessionLocal() as session:
        rows = (await session.scalars(
            select(ActionRequest).where(ActionRequest.project_id == project_id, ActionRequest.kind == "open_pr",
                                        ActionRequest.result["regression"].is_not(None))
            .order_by(ActionRequest.created_at.desc()).limit(20)
        )).all()
    return [{"action_id": f.id, "title": f.payload.get("title"), "pr_number": f.result.get("pr_number"),
             "pr_url": f.result.get("pr_url"), **f.result["regression"]} for f in rows]
