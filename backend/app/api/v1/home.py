"""The home page in one request: how each of your projects is doing, the work waiting on you
across all of them, and what's left to set up. Counts and titles only, all scoped to projects
you're a member of."""
from datetime import date, datetime

from fastapi import APIRouter, Depends
from sqlalchemy import and_, func, or_, select

from app.auth.dependencies import CurrentUser, get_current_user
from app.db.models import (
    Connector, Conversation, DebugRun, Document, Incident, Project, ProjectMember, Task, TeamChannel, TeamMessage,
    TeamRead,
)
from app.db.session import SessionLocal

router = APIRouter(tags=["home"])

ACTIVE = ("open", "in_progress", "in_review")


def _iso(value: datetime | date | None) -> str | None:
    return value.isoformat() if value else None


def _task(t: Task, project_name: str) -> dict:
    return {
        "id": t.id, "title": t.title, "status": t.status, "priority": t.priority, "project_id": t.project_id,
        "project": project_name, "due_date": _iso(t.due_date), "extension": t.extension_due is not None,
        "overdue": bool(t.due_date and t.due_date < date.today() and t.status in ACTIVE),
    }


async def _counts(session, model, ids: list[str], *where) -> dict[str, int]:
    rows = await session.execute(
        select(model.project_id, func.count()).where(model.project_id.in_(ids), *where).group_by(model.project_id))
    return dict(rows.all())


async def _latest(session, column, project_column, ids: list[str]) -> dict[str, datetime]:
    rows = await session.execute(select(project_column, func.max(column)).where(project_column.in_(ids)).group_by(project_column))
    return {pid: at for pid, at in rows.all() if at}


@router.get("/home")
async def home(user: CurrentUser = Depends(get_current_user)) -> dict:
    async with SessionLocal() as session:
        mine = (await session.execute(
            select(Project.id, Project.name, ProjectMember.role)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.user_id == user.id))).all()
        if not mine:
            return {"projects": [], "my_tasks": [], "to_review": [],
                    "setup": {"knowledge": False, "connector": False, "teammates": False, "asked": False}}
        ids = [pid for pid, _, _ in mine]
        names = {pid: name for pid, name, _ in mine}
        admin_of = [pid for pid, _, role in mine if role == "admin"]

        members = await _counts(session, ProjectMember, ids)
        documents = await _counts(session, Document, ids)
        connectors = await _counts(session, Connector, ids)
        incidents = await _counts(session, Incident, ids, Incident.status == "open")
        my_open = await _counts(session, Task, ids, Task.assignee_id == user.id, Task.status.in_(("open", "in_progress")))

        # Team messages since you last read each channel (not yours, not deleted).
        unread_rows = await session.execute(
            select(TeamMessage.project_id, func.count())
            .join(TeamChannel, TeamChannel.id == TeamMessage.channel_id)
            .outerjoin(TeamRead, and_(TeamRead.channel_id == TeamChannel.id, TeamRead.user_id == user.id))
            .where(TeamMessage.project_id.in_(ids), TeamMessage.deleted_at.is_(None), TeamMessage.thread_id.is_(None),
                   or_(TeamChannel.kind == "channel", TeamChannel.dm_key.contains(user.id)),
                   or_(TeamMessage.user_id.is_(None), TeamMessage.user_id != user.id),
                   or_(TeamRead.last_read_at.is_(None), TeamMessage.created_at > TeamRead.last_read_at))
            .group_by(TeamMessage.project_id))
        unread = dict(unread_rows.all())

        latest: dict[str, datetime] = {}
        for found in (await _latest(session, TeamMessage.created_at, TeamMessage.project_id, ids),
                      await _latest(session, Document.created_at, Document.project_id, ids),
                      await _latest(session, DebugRun.created_at, DebugRun.project_id, ids)):
            for pid, at in found.items():
                latest[pid] = max(latest.get(pid, at), at)

        my_tasks = (await session.scalars(
            select(Task).where(Task.project_id.in_(ids), Task.assignee_id == user.id, Task.status.in_(("open", "in_progress")))
            .order_by(Task.due_date.asc().nulls_last(), Task.created_at.desc()).limit(8))).all()
        review_scope = or_(Task.created_by == user.id, Task.project_id.in_(admin_of)) if admin_of else Task.created_by == user.id
        to_review = (await session.scalars(
            select(Task).where(Task.project_id.in_(ids), Task.status.in_(ACTIVE), review_scope,
                               or_(Task.status == "in_review", Task.extension_due.is_not(None)),
                               or_(Task.assignee_id.is_(None), Task.assignee_id != user.id))
            .order_by(Task.updated_at.desc()).limit(8))).all()

        asked = bool(await session.scalar(select(Conversation.id).where(
            Conversation.user_id == user.id, Conversation.project_id.in_(ids)).limit(1))) or bool(
            await session.scalar(select(DebugRun.id).where(DebugRun.user_id == user.id, DebugRun.project_id.in_(ids)).limit(1)))

    return {
        "projects": [{
            "id": pid, "members": members.get(pid, 0), "documents": documents.get(pid, 0),
            "connectors": connectors.get(pid, 0), "open_incidents": incidents.get(pid, 0),
            "my_open_tasks": my_open.get(pid, 0), "unread_team": unread.get(pid, 0),
            "last_activity_at": _iso(latest.get(pid)),
        } for pid in ids],
        "my_tasks": [_task(t, names[t.project_id]) for t in my_tasks],
        "to_review": [_task(t, names[t.project_id]) for t in to_review],
        "setup": {
            "knowledge": any(documents.values()),
            "connector": any(connectors.values()),
            "teammates": any(n > 1 for n in members.values()),
            "asked": asked,
        },
    }
