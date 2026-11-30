from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.auth.dependencies import CurrentUser, get_current_user
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent, Chunk, Document, Incident, IncidentEvent, IncidentLink
from app.db.session import SessionLocal
from app.incidents import linking, service
from app.privacy.project import sanitize_project_text
from app.projects.service import require_project_access
from app.team import service as team

router = APIRouter(prefix="/projects", tags=["incidents"])

Severity = Literal["low", "medium", "high", "critical"]
EventType = Literal["report", "investigation", "change", "deploy", "fix", "decision", "resolution", "communication", "other"]


class IncidentCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    document_ids: list[str] = Field(default_factory=list, max_length=20)
    severity: Severity | None = None


class IncidentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    status: Literal["open", "resolved"] | None = None
    severity: Severity | None = None
    summary: str | None = Field(default=None, max_length=2000)


class RegenerateIn(BaseModel):
    document_ids: list[str] | None = Field(default=None, max_length=20)


class EventIn(BaseModel):
    time_text: str | None = Field(default=None, max_length=64)
    actor: str | None = Field(default=None, max_length=100)
    event_type: EventType = "other"
    description: str = Field(min_length=1, max_length=500)


class ReorderIn(BaseModel):
    event_ids: list[str] = Field(max_length=1000)


class EventOut(BaseModel):
    id: str
    position: int
    time_text: str | None
    occurred_at: datetime | None
    actor: str | None
    event_type: str
    description: str
    document_id: str | None
    excerpt: str | None
    source: str


class IncidentOut(BaseModel):
    id: str
    title: str
    status: str
    severity: str | None
    summary: str | None
    document_ids: list[str]
    generation_status: str
    progress: int
    total: int
    created_by: str
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    event_count: int = 0


class IncidentDetail(IncidentOut):
    events: list[EventOut]
    # What it's about: [{kind: debug_run | chat_message | fix | ci_run, ref_id}]
    links: list[dict] = []
    # Set when a linked fix has deployed and the incident is still open.
    resolve_hint: str | None = None


def _out(i: Incident, event_count: int = 0) -> IncidentOut:
    return IncidentOut(**{f: getattr(i, f) for f in IncidentOut.model_fields if f != "event_count"}, event_count=event_count)


async def _get(session, project_id: str, incident_id: str) -> Incident:
    incident = await session.scalar(
        select(Incident).where(Incident.id == incident_id, Incident.project_id == project_id)
    )
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return incident


async def _valid_documents(session, project_id: str, ids: list[str]) -> list[str]:
    found = set((await session.scalars(
        select(Document.id).where(Document.id.in_(ids or [""]), Document.project_id == project_id)
    )).all())
    if len(found) != len(set(ids)):
        raise HTTPException(status_code=422, detail="Some documents aren't in this project")
    return list(dict.fromkeys(ids))


async def _chunk_total(session, ids: list[str]) -> int:
    return min(service.MAX_CHUNKS, await session.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.document_id.in_(ids or [""]))
    ) or 0)


def _touch(incident: Incident) -> None:
    incident.updated_at = datetime.now(timezone.utc)


@router.get("/{project_id}/incidents", response_model=list[IncidentOut])
async def list_incidents(
    project_id: str,
    status: Literal["open", "resolved"] | None = None,
    user: CurrentUser = Depends(get_current_user),
) -> list[IncidentOut]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        counts = (
            select(IncidentEvent.incident_id, func.count().label("n"))
            .group_by(IncidentEvent.incident_id).subquery()
        )
        stmt = (
            select(Incident, func.coalesce(counts.c.n, 0))
            .outerjoin(counts, counts.c.incident_id == Incident.id)
            .where(Incident.project_id == project_id)
            .order_by(Incident.status, Incident.updated_at.desc())
        )
        if status:
            stmt = stmt.where(Incident.status == status)
        return [_out(i, n) for i, n in (await session.execute(stmt)).all()]


@router.post("/{project_id}/incidents", response_model=IncidentOut, status_code=201)
async def create_incident(
    project_id: str, body: IncidentCreate, user: CurrentUser = Depends(get_current_user)
) -> IncidentOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"incident:{user.id}", limit=10)
    async with SessionLocal() as session:
        doc_ids = await _valid_documents(session, project_id, body.document_ids)
        incident = Incident(
            project_id=project_id,
            title=(await sanitize_project_text(project_id, body.title.strip()))[:200],
            severity=body.severity,
            document_ids=doc_ids,
            generation_status="running" if doc_ids else "idle",
            total=await _chunk_total(session, doc_ids),
            created_by=user.id,
        )
        session.add(incident)
        await session.flush()
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="incident_created", details={"incident_id": incident.id},
        ))
        await session.commit()
        await session.refresh(incident)
    if doc_ids:
        await service.start(incident.id)
    await team.incident_room(project_id, incident.id, incident.title, incident.severity, user.id)
    return _out(incident)


@router.get("/{project_id}/incidents/{incident_id}", response_model=IncidentDetail)
async def get_incident(project_id: str, incident_id: str, user: CurrentUser = Depends(get_current_user)) -> IncidentDetail:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        incident = await _get(session, project_id, incident_id)
        events = (await session.scalars(
            select(IncidentEvent).where(IncidentEvent.incident_id == incident_id).order_by(IncidentEvent.position)
        )).all()
        links = (await session.scalars(select(IncidentLink).where(IncidentLink.incident_id == incident_id)
                                       .order_by(IncidentLink.created_at))).all()
        return IncidentDetail(
            **_out(incident, len(events)).model_dump(),
            events=[EventOut(**{f: getattr(e, f) for f in EventOut.model_fields}) for e in events],
            links=[{"kind": link.kind, "ref_id": link.ref_id} for link in links],
            resolve_hint=await linking.resolve_hint(session, incident),
        )


@router.patch("/{project_id}/incidents/{incident_id}", response_model=IncidentOut)
async def update_incident(
    project_id: str, incident_id: str, body: IncidentUpdate, user: CurrentUser = Depends(get_current_user)
) -> IncidentOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        incident = await _get(session, project_id, incident_id)
        if body.title is not None:
            incident.title = (await sanitize_project_text(project_id, body.title.strip()))[:200]
        if body.summary is not None:
            incident.summary = (await sanitize_project_text(project_id, body.summary.strip())) or None
        if "severity" in body.model_fields_set:
            incident.severity = body.severity
        if body.status and body.status != incident.status:
            incident.status = body.status
            incident.resolved_at = datetime.now(timezone.utc) if body.status == "resolved" else None
            session.add(AuditEvent(
                project_id=project_id, user_id=user.id,
                action="incident_resolved" if body.status == "resolved" else "incident_reopened",
                details={"incident_id": incident_id},
            ))
        _touch(incident)
        resolved = body.status == "resolved" and "status" in body.model_fields_set
        await session.commit()
        await session.refresh(incident)
    if resolved:
        await team.incident_resolved(project_id, incident_id)
    return _out(incident)


@router.delete("/{project_id}/incidents/{incident_id}", status_code=204)
async def delete_incident(project_id: str, incident_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    role = await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        incident = await _get(session, project_id, incident_id)
        if role != "admin" and incident.created_by != user.id:
            raise HTTPException(status_code=403, detail="Only admins can delete incidents someone else created")
        await session.delete(incident)
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="incident_deleted", details={"incident_id": incident_id},
        ))
        await session.commit()
    return Response(status_code=204)


@router.post("/{project_id}/incidents/{incident_id}/regenerate", response_model=IncidentOut)
async def regenerate(
    project_id: str, incident_id: str, body: RegenerateIn, user: CurrentUser = Depends(get_current_user)
) -> IncidentOut:
    """Rebuild the model-extracted events. Events added by hand are kept."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"incident:{user.id}", limit=10)
    async with SessionLocal() as session:
        incident = await _get(session, project_id, incident_id)
        if incident.generation_status == "running":
            raise HTTPException(status_code=409, detail="This timeline is already being generated")
        if body.document_ids is not None:
            incident.document_ids = await _valid_documents(session, project_id, body.document_ids)
        if not incident.document_ids:
            raise HTTPException(status_code=422, detail="Choose at least one document")
        incident.generation_status = "running"
        incident.progress = 0
        incident.total = await _chunk_total(session, incident.document_ids)
        _touch(incident)
        await session.commit()
        await session.refresh(incident)
    await service.start(incident_id)
    return _out(incident)


@router.post("/{project_id}/incidents/{incident_id}/events", response_model=EventOut, status_code=201)
async def add_event(
    project_id: str, incident_id: str, body: EventIn, user: CurrentUser = Depends(get_current_user)
) -> EventOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        incident = await _get(session, project_id, incident_id)
        last = await session.scalar(
            select(func.max(IncidentEvent.position)).where(IncidentEvent.incident_id == incident_id)
        )
        event = IncidentEvent(
            incident_id=incident_id,
            position=(last if last is not None else -1) + 1,
            time_text=await sanitize_project_text(project_id, body.time_text.strip()) if body.time_text else None,
            actor=await sanitize_project_text(project_id, body.actor.strip()) if body.actor else None,
            event_type=body.event_type,
            description=await sanitize_project_text(project_id, body.description.strip()),
            source="manual",
        )
        session.add(event)
        _touch(incident)
        await session.commit()
        await session.refresh(event)
        return EventOut(**{f: getattr(event, f) for f in EventOut.model_fields})


@router.patch("/{project_id}/incidents/{incident_id}/events/{event_id}", response_model=EventOut)
async def edit_event(
    project_id: str, incident_id: str, event_id: str, body: EventIn, user: CurrentUser = Depends(get_current_user)
) -> EventOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        incident = await _get(session, project_id, incident_id)
        event = await session.scalar(
            select(IncidentEvent).where(IncidentEvent.id == event_id, IncidentEvent.incident_id == incident_id)
        )
        if event is None:
            raise HTTPException(status_code=404, detail="Event not found")
        event.time_text = await sanitize_project_text(project_id, body.time_text.strip()) if body.time_text else None
        event.actor = await sanitize_project_text(project_id, body.actor.strip()) if body.actor else None
        event.event_type = body.event_type
        event.description = await sanitize_project_text(project_id, body.description.strip())
        # An edited event is the team's now: regenerating must not overwrite it.
        event.source = "manual"
        _touch(incident)
        await session.commit()
        return EventOut(**{f: getattr(event, f) for f in EventOut.model_fields})


@router.delete("/{project_id}/incidents/{incident_id}/events/{event_id}", status_code=204)
async def delete_event(
    project_id: str, incident_id: str, event_id: str, user: CurrentUser = Depends(get_current_user)
) -> Response:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        incident = await _get(session, project_id, incident_id)
        result = await session.execute(
            delete(IncidentEvent).where(IncidentEvent.id == event_id, IncidentEvent.incident_id == incident_id)
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Event not found")
        _touch(incident)
        await session.commit()
    return Response(status_code=204)


@router.post("/{project_id}/incidents/{incident_id}/events/reorder", status_code=204)
async def reorder_events(
    project_id: str, incident_id: str, body: ReorderIn, user: CurrentUser = Depends(get_current_user)
) -> Response:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        incident = await _get(session, project_id, incident_id)
        events = {e.id: e for e in await session.scalars(
            select(IncidentEvent).where(IncidentEvent.incident_id == incident_id)
        )}
        if set(body.event_ids) != set(events):
            raise HTTPException(status_code=422, detail="Reorder must list every event exactly once")
        for pos, event_id in enumerate(body.event_ids):
            events[event_id].position = pos
        _touch(incident)
        await session.commit()
    return Response(status_code=204)


@router.get("/{project_id}/incidents/{incident_id}/export.md", response_class=PlainTextResponse)
async def export_markdown(project_id: str, incident_id: str, user: CurrentUser = Depends(get_current_user)) -> str:
    """A postmortem draft. Content is already redacted, so it's safe to paste elsewhere."""
    detail = await get_incident(project_id, incident_id, user)
    async with SessionLocal() as session:
        titles = dict((await session.execute(
            select(Document.id, Document.title).where(Document.id.in_(detail.document_ids or [""]))
        )).all())
    lines = [
        f"# {detail.title}",
        "",
        f"**Status:** {detail.status}" + (f" · **Severity:** {detail.severity}" if detail.severity else ""),
        "",
    ]
    if detail.summary:
        lines += ["## Summary", "", detail.summary, ""]
    lines += ["## Timeline", ""]
    for e in detail.events:
        who = f" **{e.actor}**" if e.actor else ""
        when = f"`{e.time_text}` " if e.time_text else ""
        lines.append(f"- {when}*{e.event_type}*{who}: {e.description}")
        if e.excerpt:
            source = titles.get(e.document_id, "source")
            lines.append(f"  > {e.excerpt.replace(chr(10), ' ')} — _{source}_")
    lines += ["", "_Generated by DevLens. Names and secrets are redacted._", ""]
    return "\n".join(lines)


class AttachIn(BaseModel):
    kind: Literal["debug_run", "chat_message", "fix", "ci_run"]
    ref_id: str = Field(min_length=1, max_length=64)
    # Add to this open incident instead of opening a new one.
    incident_id: str | None = Field(default=None, max_length=36)
    title: str | None = Field(default=None, max_length=200)
    severity: Literal["low", "medium", "high", "critical"] | None = None
    # ci_run only: what the CI view shows about the run (redacted here before it's stored).
    details: dict | None = None


@router.post("/{project_id}/incidents/attach", response_model=IncidentOut)
async def attach_to_incident(project_id: str, body: AttachIn, user: CurrentUser = Depends(get_current_user)) -> IncidentOut:
    """Open an incident from a debug run, chat answer, fix or CI run, or add it to an open one.

    The timeline is seeded from what DevLens stored (no model call), and linked fixes keep it
    current afterwards."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"incident:{user.id}", limit=20)
    details = None
    if body.details:
        allowed = {"workflow", "branch", "sha", "actor", "started_at", "url"}
        details = {k: (await sanitize_project_text(project_id, str(v)))[:200]
                   for k, v in body.details.items() if k in allowed and v is not None}
    title = await sanitize_project_text(project_id, body.title.strip()) if body.title else None
    try:
        incident, _ = await linking.attach(project_id=project_id, user_id=user.id, kind=body.kind, ref_id=body.ref_id,
                                           incident_id=body.incident_id, title=title, severity=body.severity,
                                           details=details)
    except linking.LinkError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    return _out(incident)


@router.get("/{project_id}/incident-links")
async def incident_links(project_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    """{kind: {ref_id: {id, title, status}}}: which runs, answers, fixes and CI runs have an incident."""
    await require_project_access(user_id=user.id, project_id=project_id)
    return await linking.links_map(project_id)
