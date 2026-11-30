"""Ctrl+K: find anything in your projects by its name or title. Titles only (never message or
document text), all in projects you're a member of; someone else's direct messages never show."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import or_, select

from app.auth.dependencies import CurrentUser, get_current_user
from app.db.models import Conversation, Document, Incident, Project, ProjectMember, Task, TeamChannel
from app.db.session import SessionLocal

router = APIRouter(tags=["search"])
PER_KIND = 6


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@router.get("/search")
async def search(q: str = Query(min_length=1, max_length=100), user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    q = q.strip()
    if len(q) < 2:
        return []
    pattern = _like(q)
    async with SessionLocal() as session:
        projects = dict((await session.execute(
            select(Project.id, Project.name).join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.user_id == user.id))).all())
        ids = list(projects)
        if not ids:
            return []
        out: list[dict] = []

        def add(kind: str, id_: str, title: str, project_id: str, link: str) -> None:
            out.append({"kind": kind, "id": id_, "title": title, "project_id": project_id,
                        "project": projects.get(project_id, ""), "link": link})

        for pid, name in projects.items():
            if q.lower() in name.lower():
                add("project", pid, name, pid, f"/projects/{pid}/overview")
        for c in (await session.scalars(select(TeamChannel).where(
                TeamChannel.project_id.in_(ids), TeamChannel.kind == "channel", TeamChannel.name.ilike(pattern))
                .limit(PER_KIND))).all():
            add("channel", c.id, f"#{c.name}", c.project_id, f"/projects/{c.project_id}/team?channel={c.id}")
        admin_of = list((await session.scalars(select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id, ProjectMember.role == "admin"))).all())
        mine = or_(Task.project_id.in_(admin_of), Task.assignee_id == user.id, Task.created_by == user.id)
        for t in (await session.scalars(select(Task).where(Task.project_id.in_(ids), mine, Task.title.ilike(pattern))
                                        .order_by(Task.updated_at.desc()).limit(PER_KIND))).all():
            add("task", t.id, t.title, t.project_id, f"/projects/{t.project_id}/team?task={t.id}")
        for i in (await session.scalars(select(Incident).where(Incident.project_id.in_(ids), Incident.title.ilike(pattern))
                                        .order_by(Incident.updated_at.desc()).limit(PER_KIND))).all():
            add("incident", i.id, i.title, i.project_id, f"/projects/{i.project_id}/incidents/{i.id}")
        for d in (await session.scalars(select(Document).where(Document.project_id.in_(ids), Document.title.ilike(pattern))
                                        .order_by(Document.created_at.desc()).limit(PER_KIND))).all():
            add("document", d.id, d.title, d.project_id, f"/projects/{d.project_id}/knowledge")
        # Chats are private: only yours.
        for c in (await session.scalars(select(Conversation).where(
                Conversation.project_id.in_(ids), Conversation.user_id == user.id, Conversation.title.ilike(pattern))
                .order_by(Conversation.updated_at.desc()).limit(PER_KIND))).all():
            add("chat", c.id, c.title, c.project_id, f"/projects/{c.project_id}/chat/{c.id}")
    return out
