"""A postmortem written from what DevLens already verified, without a model call.

From a debug analysis: the summary, each verified cause with its quoted evidence, the suggested
fixes as action items, and the resolution when a fix pull request from it was merged (or an issue
was filed). From a fix pull request proposed in Chat: the question, the fix and its deploy.
Everything comes from stored, redacted text, so nothing new needs redacting, and it's instant.
People edit it, then publish it: published postmortems are searched by "Seen before", Debug and
Chat, so the next similar problem starts from this one.
"""
from pathlib import PurePosixPath

from sqlalchemy import select

from app.db.models import ActionRequest, AuditEvent, ChatMessage, DebugRun, Document, IssueLink, Postmortem
from app.db.session import SessionLocal
from app.learning import autotests

MAX_EVIDENCE = 3
MAX_TAGS = 6


class SourceError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _first_sentence(text: str, limit: int = 200) -> str:
    text = " ".join((text or "").split())
    cut = text.find(". ")
    return (text[: cut + 1] if 0 < cut < limit else text[:limit]).strip()


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in (text or "").strip().splitlines())


def _tags(titles: list[str]) -> list[str]:
    """Components from cited code paths ("app/billing/pool.py" → "billing", "pool")."""
    tags: list[str] = []
    for title in titles:
        if "/" not in title and "." not in title:
            continue
        path = PurePosixPath(title)
        for part in [*path.parent.parts[-2:], path.stem]:
            if len(part) > 2 and part.lower() not in ("app", "src", "lib", "tests", "__init__") and part not in tags:
                tags.append(part)
    return tags[:MAX_TAGS]


def _fix_resolution(fix: ActionRequest | None) -> str:
    if fix is None or fix.status != "done":
        return ""
    r = fix.result or {}
    title = fix.payload.get("title") or "the fix"
    lines = [f"Fixed by pull request #{r.get('pr_number')}: {title} ({r.get('pr_url')})."]
    if fix.payload.get("summary"):
        lines.append(fix.payload["summary"])
    lines.append({
        "deployed": "Merged, and the deploy runs on the merge commit passed.",
        "merged_no_runs": "Merged (no deploy workflow ran).",
        "merged": "Merged; the deploy was still running when this was written.",
        "deploy_failed": "Merged, but the deploy after it failed: see the runs before closing this.",
    }.get(r.get("stage"), "Not merged yet when this was written."))
    return "\n\n".join(lines)


async def _latest_fix(session, source_id: str) -> ActionRequest | None:
    return await session.scalar(
        select(ActionRequest).where(ActionRequest.kind == "open_pr", ActionRequest.payload["source_id"].astext == source_id)
        .order_by(ActionRequest.created_at.desc()).limit(1)
    )


async def existing_for(session, *, debug_run_id: str | None = None, fix_id: str | None = None) -> Postmortem | None:
    column = Postmortem.debug_run_id if debug_run_id else Postmortem.fix_id
    return await session.scalar(select(Postmortem).where(column == (debug_run_id or fix_id)))


async def from_debug_run(*, project_id: str, run_id: str, user_id: str) -> tuple[Postmortem, bool]:
    """The analysis's postmortem: the existing one, or a new draft (the bool says whether it's new)."""
    async with SessionLocal() as session:
        run = await session.scalar(select(DebugRun).where(DebugRun.id == run_id, DebugRun.project_id == project_id))
        if run is None:
            raise SourceError(404, "Debug run not found")
        if existing := await existing_for(session, debug_run_id=run_id):
            return existing, False
        report = run.report or {}
        causes = [c for c in report.get("likely_causes") or [] if c.get("claim_check") != "unchecked"] \
            or report.get("likely_causes") or []
        if not causes:
            raise SourceError(409, "This analysis found no verified cause to write a postmortem from.")
        doc_ids = {e["document_id"] for c in causes for e in c.get("evidence") or []}
        titles = dict((await session.execute(
            select(Document.id, Document.title).where(Document.id.in_(doc_ids))
        )).all()) if doc_ids else {}
        blocks = []
        for c in causes:
            checked = ", checked against its evidence" if c.get("claim_check") == "supported" else ""
            block = [f"**{c.get('cause', '').strip()}** ({round(100 * float(c.get('confidence') or 0))}% confidence{checked})"]
            if c.get("explanation"):
                block.append(c["explanation"].strip())
            for e in (c.get("evidence") or [])[:MAX_EVIDENCE]:
                block.append(f"{_quote(e['excerpt'])}\n— _{titles.get(e['document_id']) or e.get('title') or 'source'}_")
            blocks.append("\n\n".join(block))
        fix = await _latest_fix(session, run_id)
        issues = (await session.scalars(
            select(IssueLink).where(IssueLink.source_kind == "debug_run", IssueLink.source_id == run_id)
        )).all()
        resolution = _fix_resolution(fix)
        if issues:
            resolution = "\n\n".join(filter(None, [resolution, "Tracked as " + ", ".join(
                f"{i.key} ({i.url})" for i in issues) + "."]))
        items = [{"text": f, "done": False} for f in report.get("suggested_fixes") or []]
        items += [{"text": f"Verify: {v}", "done": False} for v in report.get("verification_steps") or []]
        pm = Postmortem(
            project_id=project_id, debug_run_id=run_id, fix_id=fix.id if fix and fix.status == "done" else None,
            title=_first_sentence(report.get("summary") or run.sanitized_question) or "Postmortem",
            summary=f"{report.get('summary', '').strip()}\n\nReported as: {run.sanitized_question.strip()}".strip(),
            root_cause="\n\n".join(blocks), resolution=resolution or None,
            lessons="\n".join(f"- {line}" for line in report.get("limitations") or []) or None,
            action_items=items, tags=_tags(list(titles.values())), created_by=user_id,
        )
        saved = await _save(session, pm, user_id, {"debug_run_id": run_id})
    await autotests.from_debug_run(project_id=project_id, run_id=run_id, user_id=user_id, origin="auto:postmortem")
    return saved


async def from_fix(*, project_id: str, fix_id: str, user_id: str) -> tuple[Postmortem, bool]:
    """A fix pull request's postmortem. A fix from a debug analysis uses the analysis's one."""
    async with SessionLocal() as session:
        fix = await session.scalar(select(ActionRequest).where(ActionRequest.id == fix_id, ActionRequest.project_id == project_id,
                                                               ActionRequest.kind == "open_pr"))
        if fix is None:
            raise SourceError(404, "Fix not found")
        if fix.payload.get("source_kind") == "debug_run":
            run_id = fix.payload["source_id"]
    if fix.payload.get("source_kind") == "debug_run":
        return await from_debug_run(project_id=project_id, run_id=run_id, user_id=user_id)
    async with SessionLocal() as session:
        if existing := await existing_for(session, fix_id=fix_id):
            return existing, False
        if fix.status != "done":
            raise SourceError(409, "Open the pull request first: a postmortem records how it was fixed.")
        msg = await session.get(ChatMessage, fix.payload.get("source_id"))
        question = None
        if msg is not None:
            question = await session.scalar(
                select(ChatMessage.content).where(ChatMessage.conversation_id == msg.conversation_id,
                                                  ChatMessage.role == "user", ChatMessage.created_at < msg.created_at)
                .order_by(ChatMessage.created_at.desc()).limit(1)
            )
        files = [f["path"] for f in fix.payload.get("files") or []]
        pm = Postmortem(
            project_id=project_id, fix_id=fix_id,
            title=(fix.payload.get("title") or "Postmortem")[:200],
            summary=(f"Asked in Chat: {question.strip()}\n\n" if question else "") + (fix.payload.get("summary") or ""),
            root_cause=msg.content if msg is not None else None,
            resolution=_fix_resolution(fix) or None,
            action_items=[], tags=_tags(files), created_by=user_id,
        )
        return await _save(session, pm, user_id, {"fix_id": fix_id})


async def _save(session, pm: Postmortem, user_id: str, details: dict) -> tuple[Postmortem, bool]:
    session.add(pm)
    await session.flush()
    session.add(AuditEvent(project_id=pm.project_id, user_id=user_id, action="postmortem_created",
                           details={"postmortem_id": pm.id, **details}))
    await session.commit()
    await session.refresh(pm)
    return pm, True
