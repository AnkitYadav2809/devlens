from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth.dependencies import CurrentUser, get_current_user
from app.connectors.base import ConnectorError
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent, Connector, IssueLink
from app.db.session import SessionLocal
from app.issues import service
from app.privacy.project import sanitize_project_text
from app.projects.service import require_project_access

router = APIRouter(prefix="/projects", tags=["issues"])

SourceKind = Literal["debug_run", "chat_message", "postmortem"]


class DraftIn(BaseModel):
    source_kind: SourceKind
    source_id: str = Field(max_length=36)
    item: int = Field(default=-1, ge=-1, le=50)


class IssueIn(DraftIn):
    connector_id: str = Field(max_length=36)
    title: str = Field(min_length=3, max_length=service.MAX_TITLE)
    body: str = Field(min_length=1, max_length=30000)
    labels: list[str] = Field(default_factory=list, max_length=10)
    jira_project: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{0,19}$")
    jira_issue_type: str | None = Field(default=None, max_length=60)
    # Filing the same thing to the same place twice needs an explicit yes.
    allow_duplicate: bool = False


class LinkOut(BaseModel):
    id: str
    connector_id: str | None
    source_kind: str
    source_id: str
    item: int
    provider: str
    key: str
    url: str
    title: str
    created_at: datetime


class Target(BaseModel):
    connector_id: str
    kind: str
    name: str
    where: str


def _out(link: IssueLink) -> LinkOut:
    return LinkOut(**{f: getattr(link, f) for f in LinkOut.model_fields})


async def _links(session, project_id: str, source_kind: str, source_id: str) -> list[IssueLink]:
    return (await session.scalars(
        select(IssueLink).where(IssueLink.project_id == project_id, IssueLink.source_kind == source_kind,
                                IssueLink.source_id == source_id).order_by(IssueLink.created_at)
    )).all()


async def _target(session, project_id: str, connector_id: str) -> Connector:
    c = await session.scalar(select(Connector).where(Connector.id == connector_id, Connector.project_id == project_id))
    if c is None or c.kind not in ("github", "jira") or not c.secret:
        raise HTTPException(status_code=404, detail="Pick a connected GitHub repository or Jira site.")
    return c


@router.get("/{project_id}/issue-targets", response_model=list[Target])
async def issue_targets(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[Target]:
    """Where issues can be filed: the project's connected GitHub repositories and Jira sites."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        rows = (await session.scalars(
            select(Connector).where(Connector.project_id == project_id, Connector.kind.in_(("github", "jira")),
                                    Connector.secret.is_not(None)).order_by(Connector.kind, Connector.created_at)
        )).all()
    return [Target(connector_id=c.id, kind=c.kind, name=c.name,
                   where=str(c.config.get("repo") or c.config.get("site") or "")) for c in rows]


@router.get("/{project_id}/issue-targets/{connector_id}/jira-projects")
async def jira_projects(project_id: str, connector_id: str, user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        c = await _target(session, project_id, connector_id)
    if c.kind != "jira":
        raise HTTPException(status_code=422, detail="That's not a Jira connector.")
    try:
        return await service.jira_projects(c)
    except (ConnectorError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/{project_id}/issues/draft")
async def draft_issue(project_id: str, body: DraftIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    """A suggested title and Markdown body, plus issues already filed from the same answer."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        try:
            draft = await service.draft(session, project_id=project_id, user_id=user.id, source_kind=body.source_kind,
                                        source_id=body.source_id, item=body.item)
        except service.DraftError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        existing = [_out(link) for link in await _links(session, project_id, body.source_kind, body.source_id)]
    return {**draft, "existing": existing}


@router.get("/{project_id}/issues", response_model=list[LinkOut])
async def list_links(
    project_id: str, source_kind: SourceKind, source_id: str, user: CurrentUser = Depends(get_current_user)
) -> list[LinkOut]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        return [_out(link) for link in await _links(session, project_id, source_kind, source_id)]


@router.post("/{project_id}/issues", response_model=LinkOut, status_code=201)
async def create_issue(project_id: str, body: IssueIn, user: CurrentUser = Depends(get_current_user)) -> LinkOut:
    """Files a reviewed draft in GitHub or Jira. The text is redacted again before it leaves."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"issue:{user.id}", limit=10)
    async with SessionLocal() as session:
        connector = await _target(session, project_id, body.connector_id)
        # The source must exist and be the person's to file from (private chats).
        try:
            await service.draft(session, project_id=project_id, user_id=user.id, source_kind=body.source_kind,
                                source_id=body.source_id, item=body.item)
        except service.DraftError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        if not body.allow_duplicate:
            twin = next((link for link in await _links(session, project_id, body.source_kind, body.source_id)
                         if link.item == body.item and link.connector_id == connector.id), None)
            if twin:
                raise HTTPException(status_code=409, detail=f"Already filed as {twin.key}: {twin.url}")
    title = (await sanitize_project_text(project_id, body.title.strip()))[: service.MAX_TITLE]
    text = await sanitize_project_text(project_id, body.body.strip())
    labels = [label for label in [(await sanitize_project_text(project_id, x.strip()))[:50] for x in body.labels] if label]
    try:
        made = await service.create(connector, title=title, body=text, labels=labels,
                                    jira_project=body.jira_project, jira_issue_type=body.jira_issue_type)
    except (ConnectorError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    async with SessionLocal() as session:
        link = IssueLink(
            project_id=project_id, connector_id=connector.id, source_kind=body.source_kind, source_id=body.source_id,
            item=body.item, provider=connector.kind, key=made["key"], url=made["url"], title=title[:300],
            created_by=user.id,
        )
        session.add(link)
        session.add(AuditEvent(project_id=project_id, user_id=user.id, action="issue_created",
                               details={"provider": connector.kind, "key": made["key"], "source_kind": body.source_kind}))
        await session.commit()
        await session.refresh(link)
    return _out(link)
