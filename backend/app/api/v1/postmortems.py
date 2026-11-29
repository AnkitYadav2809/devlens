from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.auth.dependencies import CurrentUser, get_current_user
from app.connectors.base import ConnectorError
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent, Incident, IncidentEvent, Postmortem
from app.db.session import SessionLocal
from app.postmortems import from_sources, service
from app.privacy.project import sanitize_project_text
from app.projects.service import require_project_access

router = APIRouter(prefix="/projects", tags=["postmortems"])

Severity = Literal["low", "medium", "high", "critical"]


class ActionItem(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    done: bool = False


class PostmortemCreate(BaseModel):
    # From an incident (title and severity default to the incident's), or written from scratch.
    incident_id: str | None = None
    title: str | None = Field(default=None, min_length=3, max_length=200)
    severity: Severity | None = None


class PostmortemUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    severity: Severity | None = None
    summary: str | None = Field(default=None, max_length=4000)
    impact: str | None = Field(default=None, max_length=4000)
    root_cause: str | None = Field(default=None, max_length=4000)
    resolution: str | None = Field(default=None, max_length=4000)
    lessons: str | None = Field(default=None, max_length=4000)
    action_items: list[ActionItem] | None = Field(default=None, max_length=service.MAX_ACTION_ITEMS)
    tags: list[str] | None = Field(default=None, max_length=service.MAX_TAGS)


class SimilarIn(BaseModel):
    problem: str = Field(min_length=10, max_length=4000)


class PostmortemOut(BaseModel):
    id: str
    incident_id: str | None
    title: str
    severity: str | None
    status: str
    summary: str | None
    impact: str | None
    root_cause: str | None
    resolution: str | None
    lessons: str | None
    action_items: list[dict]
    tags: list[str]
    generation_status: str
    created_by: str
    created_at: datetime
    updated_at: datetime
    published_at: datetime | None


class Match(BaseModel):
    """A past postmortem like the problem described, and how it was fixed."""

    id: str
    title: str
    severity: str | None
    root_cause: str | None
    resolution: str | None
    action_items: list[dict]
    tags: list[str]
    published_at: datetime | None
    similarity: float
    confidence: Literal["strong", "possible"]


def _out(pm: Postmortem) -> PostmortemOut:
    return PostmortemOut(**{f: getattr(pm, f) for f in PostmortemOut.model_fields})


async def _get(session, project_id: str, postmortem_id: str) -> Postmortem:
    pm = await session.scalar(
        select(Postmortem).where(Postmortem.id == postmortem_id, Postmortem.project_id == project_id)
    )
    if pm is None:
        raise HTTPException(status_code=404, detail="Postmortem not found")
    return pm


async def _can_draft(session, incident_id: str | None) -> bool:
    """Whether the incident has anything to draft from: a summary or timeline events."""
    if not incident_id:
        return False
    incident = await session.get(Incident, incident_id)
    if incident is None:
        return False
    events = await session.scalar(select(func.count(IncidentEvent.id)).where(IncidentEvent.incident_id == incident_id))
    return bool(incident.summary or events)


async def _publish(session, pm: Postmortem) -> None:
    try:
        await service.publish(session, pm)
    except (ConnectorError, ValueError, TimeoutError) as exc:
        raise HTTPException(status_code=503, detail=f"Couldn't index the postmortem: {exc}") from exc


@router.get("/{project_id}/postmortems", response_model=list[PostmortemOut])
async def list_postmortems(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[PostmortemOut]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = (await session.scalars(
            select(Postmortem).where(Postmortem.project_id == project_id).order_by(Postmortem.updated_at.desc())
        )).all()
    return [_out(pm) for pm in rows]


@router.post("/{project_id}/postmortems", response_model=PostmortemOut, status_code=201)
async def create_postmortem(
    project_id: str, body: PostmortemCreate, user: CurrentUser = Depends(get_current_user)
) -> PostmortemOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"postmortem:{user.id}", limit=10)
    async with SessionLocal() as session:
        incident = None
        if body.incident_id:
            incident = await session.scalar(
                select(Incident).where(Incident.id == body.incident_id, Incident.project_id == project_id)
            )
            if incident is None:
                raise HTTPException(status_code=404, detail="Incident not found")
            existing = await session.scalar(select(Postmortem.id).where(Postmortem.incident_id == incident.id))
            if existing:
                raise HTTPException(status_code=409, detail=f"This incident already has a postmortem ({existing}).")
        title = body.title or (incident.title if incident else None)
        if not title:
            raise HTTPException(status_code=422, detail="Give the postmortem a title.")
        pm = Postmortem(
            project_id=project_id, incident_id=incident.id if incident else None,
            title=(await sanitize_project_text(project_id, title.strip()))[:200],
            severity=body.severity or (incident.severity if incident else None),
            # The incident's summary is a fair first line until a draft or a person writes one.
            summary=incident.summary if incident else None,
            action_items=[], tags=[], created_by=user.id,
        )
        drafting = await _can_draft(session, pm.incident_id)
        pm.generation_status = "running" if drafting else "idle"
        session.add(pm)
        await session.flush()
        session.add(AuditEvent(project_id=project_id, user_id=user.id, action="postmortem_created",
                               details={"postmortem_id": pm.id, "incident_id": pm.incident_id}))
        await session.commit()
        await session.refresh(pm)
    if drafting:
        await service.start_draft(pm.id)
    return _out(pm)


@router.get("/{project_id}/postmortems/{postmortem_id}", response_model=PostmortemOut)
async def get_postmortem(project_id: str, postmortem_id: str, user: CurrentUser = Depends(get_current_user)) -> PostmortemOut:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        return _out(await _get(session, project_id, postmortem_id))


@router.patch("/{project_id}/postmortems/{postmortem_id}", response_model=PostmortemOut)
async def update_postmortem(
    project_id: str, postmortem_id: str, body: PostmortemUpdate, user: CurrentUser = Depends(get_current_user)
) -> PostmortemOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        pm = await _get(session, project_id, postmortem_id)
        if body.title is not None:
            pm.title = (await sanitize_project_text(project_id, body.title.strip()))[:200]
        if "severity" in body.model_fields_set:
            pm.severity = body.severity
        for field in service.TEXT_FIELDS:
            value = getattr(body, field)
            if value is not None:
                setattr(pm, field, (await sanitize_project_text(project_id, value.strip())) or None)
        if body.action_items is not None:
            pm.action_items = [
                {"text": (await sanitize_project_text(project_id, a.text.strip()))[:500], "done": a.done}
                for a in body.action_items if a.text.strip()
            ]
        if body.tags is not None:
            pm.tags = service.clean_tags([await sanitize_project_text(project_id, t) for t in body.tags])
        pm.updated_at = datetime.now(timezone.utc)
        if pm.status == "published":
            # Keep what Chat, Debug and "Find a fix" see in step with the edit.
            await _publish(session, pm)
        await session.commit()
        await session.refresh(pm)
        return _out(pm)


@router.post("/{project_id}/postmortems/{postmortem_id}/draft", response_model=PostmortemOut)
async def draft_postmortem(project_id: str, postmortem_id: str, user: CurrentUser = Depends(get_current_user)) -> PostmortemOut:
    """Fills the empty sections from the linked incident's timeline, in the background."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"postmortem:{user.id}", limit=10)
    async with SessionLocal() as session:
        pm = await _get(session, project_id, postmortem_id)
        if pm.generation_status == "running":
            raise HTTPException(status_code=409, detail="A draft is already being written.")
        if not await _can_draft(session, pm.incident_id):
            raise HTTPException(
                status_code=422,
                detail="There's nothing to draft from: link an incident that has a timeline or summary.",
            )
        pm.generation_status = "running"
        await session.commit()
        await session.refresh(pm)
    await service.start_draft(pm.id)
    return _out(pm)


@router.post("/{project_id}/postmortems/{postmortem_id}/publish", response_model=PostmortemOut)
async def publish_postmortem(project_id: str, postmortem_id: str, user: CurrentUser = Depends(get_current_user)) -> PostmortemOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        pm = await _get(session, project_id, postmortem_id)
        if not ((pm.root_cause or "").strip() and (pm.resolution or "").strip()):
            raise HTTPException(
                status_code=422,
                detail="Fill in the root cause and the resolution first: they're what future matches show.",
            )
        await _publish(session, pm)
        session.add(AuditEvent(project_id=project_id, user_id=user.id, action="postmortem_published",
                               details={"postmortem_id": pm.id}))
        await session.commit()
        await session.refresh(pm)
        return _out(pm)


@router.post("/{project_id}/postmortems/{postmortem_id}/unpublish", response_model=PostmortemOut)
async def unpublish_postmortem(project_id: str, postmortem_id: str, user: CurrentUser = Depends(get_current_user)) -> PostmortemOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        pm = await _get(session, project_id, postmortem_id)
        await service.unpublish(session, pm)
        await session.commit()
        await session.refresh(pm)
        return _out(pm)


@router.delete("/{project_id}/postmortems/{postmortem_id}", status_code=204)
async def delete_postmortem(project_id: str, postmortem_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    role = await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        pm = await _get(session, project_id, postmortem_id)
        if role != "admin" and pm.created_by != user.id:
            raise HTTPException(status_code=403, detail="Only admins can delete postmortems someone else wrote")
        await service.unpublish(session, pm)
        await session.delete(pm)
        session.add(AuditEvent(project_id=project_id, user_id=user.id, action="postmortem_deleted",
                               details={"postmortem_id": postmortem_id}))
        await session.commit()
    return Response(status_code=204)


@router.post("/{project_id}/postmortems/similar", response_model=list[Match])
async def find_similar(project_id: str, body: SimilarIn, user: CurrentUser = Depends(get_current_user)) -> list[Match]:
    """"Find a fix": published postmortems most like the problem described."""
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"postmortem-search:{user.id}", limit=30)
    problem = await sanitize_project_text(project_id, body.problem.strip())
    try:
        found = await service.similar(project_id, problem)
    except TimeoutError:
        raise HTTPException(status_code=503, detail="The embedding model didn't answer in time. Try again.")
    return [
        Match(**{f: getattr(m["postmortem"], f) for f in Match.model_fields if f not in ("similarity", "confidence")},
              similarity=m["similarity"], confidence=m["confidence"])
        for m in found
    ]


@router.get("/{project_id}/postmortems/{postmortem_id}/export.md", response_class=PlainTextResponse)
async def export_postmortem(project_id: str, postmortem_id: str, user: CurrentUser = Depends(get_current_user)) -> str:
    """Already redacted, so safe to paste into a wiki or ticket."""
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        pm = await _get(session, project_id, postmortem_id)
    return service.to_markdown(pm) + "\n\n_Written with DevLens. Names and secrets are redacted._\n"


class SourcePostmortem(BaseModel):
    id: str
    title: str
    status: str
    new: bool = False


async def _from_source(project_id: str, user: CurrentUser, make) -> SourcePostmortem:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"postmortem:{user.id}", limit=10)
    try:
        pm, new = await make()
    except from_sources.SourceError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    return SourcePostmortem(id=pm.id, title=pm.title, status=pm.status, new=new)


@router.post("/{project_id}/debug-runs/{run_id}/postmortem", response_model=SourcePostmortem)
async def postmortem_from_debug_run(project_id: str, run_id: str, user: CurrentUser = Depends(get_current_user)):
    """Draft a postmortem from a verified analysis (no model call), or return the one it has."""
    return await _from_source(project_id, user, lambda: from_sources.from_debug_run(
        project_id=project_id, run_id=run_id, user_id=user.id))


@router.post("/{project_id}/fixes/{fix_id}/postmortem", response_model=SourcePostmortem)
async def postmortem_from_fix(project_id: str, fix_id: str, user: CurrentUser = Depends(get_current_user)):
    """Draft a postmortem from a fix pull request, or return the one it has."""
    return await _from_source(project_id, user, lambda: from_sources.from_fix(
        project_id=project_id, fix_id=fix_id, user_id=user.id))


@router.get("/{project_id}/postmortem-links")
async def postmortem_links(project_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Which analyses and fixes already have a postmortem: {"debug_runs": {id: pm}, "fixes": {id: pm}}."""
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = (await session.scalars(
            select(Postmortem).where(Postmortem.project_id == project_id,
                                     (Postmortem.debug_run_id.is_not(None)) | (Postmortem.fix_id.is_not(None)))
        )).all()
    link = lambda pm: {"id": pm.id, "title": pm.title, "status": pm.status}  # noqa: E731
    return {"debug_runs": {pm.debug_run_id: link(pm) for pm in rows if pm.debug_run_id},
            "fixes": {pm.fix_id: link(pm) for pm in rows if pm.fix_id}}
