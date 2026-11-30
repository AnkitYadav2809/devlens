"""Incidents from debug runs, chat answers, fix pull requests and CI runs, kept up to date.

An incident is something that really broke, so it's opened on purpose ("Open incident" on a
Debug report, a Chat answer, a failed CI run, a fix), or added to one already open ("Add to
incident"). The one automatic case: a deploy that fails right after a fix was merged.

Each linked thing seeds the timeline from what DevLens already stored, without a model call
(when it was reported, what the analysis found, which CI step failed with its error), and keeps
it current afterwards: a linked fix adds events as it's opened, fails its checks, merges, deploys
or fails to deploy; its error coming back reopens the incident. These events are marked "system"
and survive rebuilding the timeline. Everything comes from stored, redacted text.
"""
import logging
from datetime import datetime, timezone

from sqlalchemy import func, or_, select

from app.db.models import (
    ActionRequest, AuditEvent, ChatMessage, DebugRun, Document, Incident, IncidentEvent, IncidentLink,
)
from app.db.session import SessionLocal
from app.notifications.service import members, notify

logger = logging.getLogger("devlens")

KINDS = ("debug_run", "chat_message", "fix", "ci_run")
MAX_DOCUMENTS = 20


class LinkError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _line(text: str, limit: int = 300) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _event(kind: str, description: str, when: datetime | None = None, *, excerpt: str | None = None,
           document_id: str | None = None, actor: str | None = None) -> dict:
    return {"event_type": kind, "description": _line(description, 500), "occurred_at": when, "excerpt": excerpt,
            "document_id": document_id, "actor": actor,
            "time_text": when.strftime("%Y-%m-%d %H:%M UTC") if when else None}


async def _seed(session, project_id: str, kind: str, ref_id: str, details: dict | None) -> tuple[str, list[dict], list[str]]:
    """A title, the first events, and the documents behind them, for one linked thing."""
    if kind == "debug_run":
        run = await session.scalar(select(DebugRun).where(DebugRun.id == ref_id, DebugRun.project_id == project_id))
        if run is None:
            raise LinkError(404, "Debug run not found")
        report = run.report or {}
        events = [_event("report", f"Reported: {run.sanitized_question}", run.created_at)]
        causes = report.get("likely_causes") or []
        if causes:
            top = causes[0]
            quote = (top.get("evidence") or [{}])[0]
            events.append(_event("investigation", f"DevLens analysis: {top.get('cause')}", run.created_at,
                                 excerpt=quote.get("excerpt"), document_id=quote.get("document_id")))
        elif run.status == "insufficient_evidence":
            events.append(_event("investigation", "DevLens analysis: not enough evidence in the project yet.", run.created_at))
        docs = [e["document_id"] for c in causes for e in c.get("evidence") or []]
        title = report.get("summary") or run.sanitized_question
        return _line(title, 200), events, docs
    if kind == "chat_message":
        msg = await session.get(ChatMessage, ref_id)
        if msg is None or msg.role != "assistant":
            raise LinkError(404, "Answer not found")
        question = await session.scalar(
            select(ChatMessage).where(ChatMessage.conversation_id == msg.conversation_id, ChatMessage.role == "user",
                                      ChatMessage.created_at < msg.created_at)
            .order_by(ChatMessage.created_at.desc()).limit(1))
        events = []
        if question is not None:
            events.append(_event("report", f"Asked in Chat: {question.content}", question.created_at))
        events.append(_event("investigation", f"DevLens answer: {msg.content}", msg.created_at))
        docs = [c["document_id"] for c in msg.citations or []]
        return _line(question.content if question else msg.content, 200), events, docs
    if kind == "fix":
        fix = await session.scalar(select(ActionRequest).where(ActionRequest.id == ref_id, ActionRequest.project_id == project_id,
                                                               ActionRequest.kind == "open_pr"))
        if fix is None:
            raise LinkError(404, "Fix not found")
        events = [_event("change", e, w) for e, w in fix_history(fix)]
        return _line(fix.payload.get("title") or "Fix", 200), events, []
    if kind == "ci_run":
        d = details or {}
        log = await session.scalar(
            select(Document).where(Document.project_id == project_id, Document.external_id.like(f"ci-log:{ref_id}:%"))
            .order_by(Document.created_at.desc()).limit(1))
        when = _parse(d.get("started_at"))
        what = f"CI failed: workflow \"{d.get('workflow') or 'workflow'}\" on {d.get('branch') or 'a branch'}" + \
               (f" at {d.get('sha')}" if d.get("sha") else "")
        excerpt = _error_lines(log.sanitized_content) if log else None
        events = [_event("report", what, when, excerpt=excerpt, document_id=log.id if log else None,
                         actor=d.get("actor"))]
        return _line(what, 200), events, [log.id] if log else []
    raise LinkError(422, "Unknown kind")


def _parse(iso: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else None
    except ValueError:
        return None


def _error_lines(log_text: str) -> str | None:
    tail = log_text.split("Log around the error:", 1)[-1].strip().splitlines()
    return "\n".join(tail[-6:]) or None


def fix_history(fix: ActionRequest) -> list[tuple[str, datetime | None]]:
    """What has happened to a fix so far, as timeline lines."""
    r, p = fix.result or {}, fix.payload
    out: list[tuple[str, datetime | None]] = []
    if fix.status == "done" and r.get("pr_number"):
        out.append((f"Fix pull request #{r['pr_number']} opened: {p.get('title')} ({r.get('pr_url')})",
                    _parse(r.get("opened_at"))))
    stage_line = stage_event(fix, r.get("stage"))
    if stage_line and r.get("stage") != "checks":
        out.append((stage_line, _parse(r.get("merged_at")) or _parse(r.get("deployed_at"))))
    return out


def stage_event(fix: ActionRequest, stage: str | None) -> str | None:
    r = fix.result or {}
    pr = f"pull request #{r.get('pr_number')}"
    return {
        "checks": f"Fix {pr} opened: {fix.payload.get('title')} ({r.get('pr_url')})",
        "checks_failed": f"Checks failed on fix {pr}; it was not merged",
        "checks_passed": f"Checks passed on fix {pr}; waiting to be merged",
        "merged": f"Fix {pr} merged" + (" automatically after its checks passed" if r.get("merged_by") == "devlens" else ""),
        "deployed": f"Fix {pr} deployed: the runs on the merge commit passed",
        "deploy_failed": f"Deploy failed after merging fix {pr}",
        "merged_no_runs": f"Fix {pr} merged; no deploy workflow ran",
        "closed": f"Fix {pr} was closed without merging",
    }.get(stage or "")


async def _add_events(session, incident: Incident, events: list[dict]) -> int:
    """Append events not already on the timeline (same description), after the existing ones."""
    existing = set((await session.scalars(
        select(IncidentEvent.description).where(IncidentEvent.incident_id == incident.id))).all())
    position = (await session.scalar(
        select(func.coalesce(func.max(IncidentEvent.position), -1)).where(IncidentEvent.incident_id == incident.id))) + 1
    added = 0
    for e in events:
        if e["description"] in existing:
            continue
        session.add(IncidentEvent(incident_id=incident.id, position=position, source="system", **e))
        existing.add(e["description"])
        position += 1
        added += 1
    if added:
        incident.updated_at = datetime.now(timezone.utc)
    return added


async def _link(session, incident: Incident, kind: str, ref_id: str) -> bool:
    exists = await session.scalar(select(IncidentLink.id).where(IncidentLink.incident_id == incident.id,
                                                                IncidentLink.kind == kind, IncidentLink.ref_id == ref_id))
    if exists:
        return False
    session.add(IncidentLink(incident_id=incident.id, project_id=incident.project_id, kind=kind, ref_id=ref_id))
    return True


async def attach(*, project_id: str, user_id: str, kind: str, ref_id: str, incident_id: str | None = None,
                 title: str | None = None, severity: str | None = None, details: dict | None = None) -> tuple[Incident, bool]:
    """Open an incident from something, or add it to an open one. The bool says whether it's new."""
    if kind not in KINDS:
        raise LinkError(422, "Unknown kind")
    async with SessionLocal() as session:
        seed_title, events, docs = await _seed(session, project_id, kind, ref_id, details)
        if incident_id:
            incident = await session.scalar(select(Incident).where(Incident.id == incident_id, Incident.project_id == project_id))
            if incident is None:
                raise LinkError(404, "Incident not found")
            new = False
        else:
            incident = Incident(project_id=project_id, title=(title or seed_title)[:200], severity=severity,
                                status="open", document_ids=[], created_by=user_id, generation_status="idle")
            session.add(incident)
            await session.flush()
            new = True
        # The documents behind it, so "Rebuild timeline" reads them too.
        known = [d for d in docs if d and not d.startswith(("tool:", "read:"))]
        if known:
            real = set((await session.scalars(select(Document.id).where(Document.id.in_(known),
                                                                           Document.project_id == project_id))).all())
            incident.document_ids = list(dict.fromkeys([*(incident.document_ids or []), *[d for d in known if d in real]]))[:MAX_DOCUMENTS]
        await _link(session, incident, kind, ref_id)
        await _add_events(session, incident, events)
        session.add(AuditEvent(project_id=project_id, user_id=user_id,
                               action="incident_opened" if new else "incident_linked",
                               details={"incident_id": incident.id, "kind": kind}))
        await session.commit()
        await session.refresh(incident)
    if new:
        critical = incident.severity in ("high", "critical")
        await notify(await members(project_id, exclude=[user_id]), project_id=project_id,
                     kind="incident_critical" if critical else "incident_opened",
                     title=f"Incident opened{' (' + incident.severity + ')' if incident.severity else ''}: {incident.title}",
                     link=f"/projects/{project_id}/incidents/{incident.id}")
        from app.team.service import incident_room

        await incident_room(project_id, incident.id, incident.title, incident.severity, user_id)
    return incident, new


async def _incidents_for_fix(session, fix: ActionRequest) -> list[Incident]:
    """Incidents linked to the fix itself or to the answer it was proposed from."""
    refs = [("fix", fix.id)]
    if fix.payload.get("source_id"):
        refs.append((fix.payload.get("source_kind"), fix.payload["source_id"]))
    ids = (await session.scalars(select(IncidentLink.incident_id).where(
        IncidentLink.project_id == fix.project_id,
        or_(*[(IncidentLink.kind == k) & (IncidentLink.ref_id == r) for k, r in refs])))).all()
    if not ids:
        return []
    return list((await session.scalars(select(Incident).where(Incident.id.in_(set(ids))))).all())


async def on_fix_stage(fix: ActionRequest, stage: str) -> None:
    """A fix moved along: note it on its incidents. A failed deploy with none opens one."""
    line = stage_event(fix, stage)
    if not line:
        return
    try:
        async with SessionLocal() as session:
            incidents = await _incidents_for_fix(session, fix)
            if not incidents and stage == "deploy_failed":
                fresh, _ = await attach(project_id=fix.project_id, user_id=fix.decided_by or fix.requested_by, kind="fix",
                                        ref_id=fix.id, severity="high",
                                        title=f"Deploy failed after merging: {fix.payload.get('title') or 'a fix'}")
                incidents = [await session.get(Incident, fresh.id)]
            for incident in incidents:
                await _link(session, incident, "fix", fix.id)
                await _add_events(session, incident, [_event("deploy" if "deploy" in stage else "fix", line,
                                                             datetime.now(timezone.utc))])
            await session.commit()
    except Exception as exc:  # keeping incidents current must never stop following the fix
        logger.warning("Incident not updated for fix %s: %s", fix.id, type(exc).__name__)


async def on_regression(fix: ActionRequest, regression: dict) -> None:
    """A deployed fix's error is back: reopen its incidents and say so."""
    try:
        async with SessionLocal() as session:
            reopened = []
            for incident in await _incidents_for_fix(session, fix):
                reopened.append(incident.id)
                if incident.status == "resolved":
                    incident.status, incident.resolved_at = "open", None
                await _add_events(session, incident, [_event(
                    "report", f"The error came back in CI after the fix was deployed: {regression.get('title')}",
                    datetime.now(timezone.utc), excerpt=regression.get("signature"),
                    document_id=regression.get("document_id"))])
            await session.commit()
        await notify(await members(fix.project_id), kind="regression", project_id=fix.project_id,
                     title=f"Error back after a fix deployed: {fix.payload.get('title') or 'a fix'}",
                     body=regression.get("signature"),
                     link=f"/projects/{fix.project_id}/incidents/{reopened[0]}" if reopened else f"/projects/{fix.project_id}/overview")
    except Exception as exc:
        logger.warning("Incident not updated for regression of %s: %s", fix.id, type(exc).__name__)


async def links_map(project_id: str) -> dict[str, dict[str, dict]]:
    """Which debug runs, answers, fixes and CI runs belong to an incident (newest incident wins)."""
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(IncidentLink.kind, IncidentLink.ref_id, Incident.id, Incident.title, Incident.status)
            .join(Incident, Incident.id == IncidentLink.incident_id)
            .where(IncidentLink.project_id == project_id).order_by(Incident.created_at))).all()
    out: dict[str, dict[str, dict]] = {k: {} for k in KINDS}
    for kind, ref, iid, title, status in rows:
        out.setdefault(kind, {})[ref] = {"id": iid, "title": title, "status": status}
    return out


async def resolve_hint(session, incident: Incident) -> str | None:
    """When a linked fix has deployed and the incident is still open: say it may be resolved."""
    if incident.status != "open":
        return None
    fix_ids = (await session.scalars(select(IncidentLink.ref_id).where(IncidentLink.incident_id == incident.id,
                                                                       IncidentLink.kind == "fix"))).all()
    if not fix_ids:
        return None
    fixes = (await session.scalars(select(ActionRequest).where(ActionRequest.id.in_(fix_ids)))).all()
    done = next((f for f in fixes if (f.result or {}).get("stage") == "deployed" and not (f.result or {}).get("regression")), None)
    return f"Fix pull request #{done.result.get('pr_number')} has deployed. Resolve the incident if it's over." if done else None
