"""Team chat: channels, messages, mentions, tasks.

Privacy: team chat is for teammates talking to each other, so their names stay readable, but
secrets, tokens, emails and phone numbers are redacted before a message is stored (the pattern
detectors, without the name-guessing model). Whenever the DevLens agent reads the chat it gets
a fully redacted copy with people as M1, M2…, so names never reach a model (app/team/agent.py).

Live: every change is published on the project's Redis channel; open Team tabs follow it (SSE).
"""
import asyncio
import json
import logging
import re
from datetime import date, datetime, timezone

from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.core import jobs
from app.core.rate_limit import get_redis
from app.db.models import ProjectMember, Task, TeamChannel, TeamMessage, TeamRead, User
from app.db.session import SessionLocal
from app.notifications.service import notify
from app.privacy.service import sanitize

logger = logging.getLogger("devlens")

AGENT = "devlens"
MAX_BODY = 8000
_CHANNEL_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")


class TeamError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def redact(text: str) -> str:
    """Secrets, tokens, emails, phone numbers; teammates' names stay readable."""
    return sanitize(text, detect_names=False).text


def live_channel(project_id: str) -> str:
    return f"devlens:team:{project_id}"


async def publish(project_id: str, event: str, data: dict) -> None:
    try:
        await get_redis().publish(live_channel(project_id), json.dumps({"event": event, "data": data}, default=str))
    except RedisError:
        pass  # people see it on their next load


def message_out(m: TeamMessage, names: dict[str, str] | None = None) -> dict:
    return {
        "id": m.id, "channel_id": m.channel_id, "user_id": m.user_id,
        "author": "DevLens" if m.user_id is None else (names or {}).get(m.user_id, "Someone"),
        "body": m.body, "mentions": m.mentions or [], "action": m.action, "reply_to": m.reply_to,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "edited_at": m.edited_at.isoformat() if m.edited_at else None,
    }


def task_out(t: Task, names: dict[str, str] | None = None) -> dict:
    return {
        "id": t.id, "title": t.title, "assignee_id": t.assignee_id,
        "assignee": (names or {}).get(t.assignee_id or "", None), "created_by": t.created_by,
        "due_date": t.due_date.isoformat() if t.due_date else None, "status": t.status,
        "source_kind": t.source_kind, "source_id": t.source_id,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "overdue": bool(t.due_date and t.status == "open" and t.due_date < date.today()),
    }


async def member_names(project_id: str) -> dict[str, str]:
    """user_id → how teammates see them (display name, else the part of the email before @)."""
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(User.id, User.display_name, User.email).join(ProjectMember, ProjectMember.user_id == User.id)
            .where(ProjectMember.project_id == project_id))).all()
    return {uid: (name or email.split("@")[0]) for uid, name, email in rows}


async def ensure_general(project_id: str) -> None:
    async with SessionLocal() as session:
        if not await session.scalar(select(TeamChannel.id).where(TeamChannel.project_id == project_id)):
            session.add(TeamChannel(project_id=project_id, name="general", topic="Everything about this project"))
            try:
                await session.commit()
            except Exception:
                await session.rollback()  # created by someone else at the same moment


async def channels(project_id: str, user_id: str) -> list[dict]:
    await ensure_general(project_id)
    async with SessionLocal() as session:
        rows = (await session.scalars(select(TeamChannel).where(TeamChannel.project_id == project_id)
                                      .order_by(TeamChannel.created_at))).all()
        reads = dict((await session.execute(select(TeamRead.channel_id, TeamRead.last_read_at)
                                            .where(TeamRead.user_id == user_id))).all())
        out = []
        for c in rows:
            since = reads.get(c.id)
            unread = await session.scalar(select(func.count()).select_from(TeamMessage).where(
                TeamMessage.channel_id == c.id,
                (TeamMessage.user_id.is_(None)) | (TeamMessage.user_id != user_id),
                *( [TeamMessage.created_at > since] if since else [])))
            out.append({"id": c.id, "name": c.name, "topic": c.topic, "unread": unread or 0})
    return out


async def create_channel(project_id: str, user_id: str, name: str, topic: str | None) -> dict:
    name = name.strip().lower().lstrip("#").replace(" ", "-")
    if not _CHANNEL_NAME.match(name):
        raise TeamError(422, "Channel names are 2–41 lowercase letters, digits, - or _.")
    async with SessionLocal() as session:
        if await session.scalar(select(TeamChannel.id).where(TeamChannel.project_id == project_id, TeamChannel.name == name)):
            raise TeamError(409, f"#{name} already exists.")
        c = TeamChannel(project_id=project_id, name=name, topic=redact(topic)[:300] if topic else None, created_by=user_id)
        session.add(c)
        await session.commit()
        await session.refresh(c)
    data = {"id": c.id, "name": c.name, "topic": c.topic, "unread": 0}
    await publish(project_id, "channel", data)
    return data


async def _channel(session, project_id: str, channel_id: str) -> TeamChannel:
    c = await session.scalar(select(TeamChannel).where(TeamChannel.id == channel_id, TeamChannel.project_id == project_id))
    if c is None:
        raise TeamError(404, "Channel not found")
    return c


async def messages(project_id: str, channel_id: str, user_id: str, *, before: str | None = None, limit: int = 60) -> list[dict]:
    async with SessionLocal() as session:
        await _channel(session, project_id, channel_id)
        query = select(TeamMessage).where(TeamMessage.channel_id == channel_id)
        if before:
            pivot = await session.scalar(select(TeamMessage.created_at).where(TeamMessage.id == before))
            if pivot:
                query = query.where(TeamMessage.created_at < pivot)
        rows = list((await session.scalars(query.order_by(TeamMessage.created_at.desc()).limit(limit))).all())
        await _mark_read(session, user_id, channel_id)
        await session.commit()
    names = await member_names(project_id)
    return [message_out(m, names) for m in reversed(rows)]


async def _mark_read(session, user_id: str, channel_id: str) -> None:
    from sqlalchemy.dialects.postgresql import insert

    now = datetime.now(timezone.utc)
    await session.execute(insert(TeamRead).values(user_id=user_id, channel_id=channel_id, last_read_at=now)
                          .on_conflict_do_update(index_elements=["user_id", "channel_id"], set_={"last_read_at": now}))


async def mark_read(project_id: str, channel_id: str, user_id: str) -> None:
    async with SessionLocal() as session:
        await _channel(session, project_id, channel_id)
        await _mark_read(session, user_id, channel_id)
        await session.commit()


async def post(project_id: str, channel_id: str, user_id: str | None, body: str, *, mentions: list[str] | None = None,
               reply_to: str | None = None, action: dict | None = None) -> dict:
    """Store and broadcast a message; notify the people mentioned; call the agent if it's mentioned."""
    body = (body or "").strip()
    if not body and not action:
        raise TeamError(422, "Write something first.")
    if len(body) > MAX_BODY:
        raise TeamError(422, f"Messages are at most {MAX_BODY:,} characters.")
    names = await member_names(project_id)
    mentioned = [m for m in dict.fromkeys(mentions or []) if m == AGENT or m in names]
    async with SessionLocal() as session:
        channel = await _channel(session, project_id, channel_id)
        msg = TeamMessage(channel_id=channel_id, project_id=project_id, user_id=user_id,
                          body=await asyncio.to_thread(redact, body), mentions=mentioned, reply_to=reply_to, action=action)
        session.add(msg)
        if user_id:
            await _mark_read(session, user_id, channel_id)
        await session.commit()
        await session.refresh(msg)
    data = message_out(msg, names)
    await publish(project_id, "message", data)
    people = [m for m in mentioned if m != AGENT and m != user_id]
    if people and user_id:
        await notify(people, kind="mention", project_id=project_id, link=f"/projects/{project_id}/team?channel={channel_id}",
                     title=f"{names.get(user_id, 'Someone')} mentioned you in #{channel.name}", body=msg.body[:300])
    if AGENT in mentioned and user_id:
        await jobs.enqueue("team_agent", msg.id, job_id=f"team-agent:{msg.id}")
    return data


async def claim_action(message_id: str, user_id: str) -> bool:
    """Atomically move a pending action to running for this person. False if it wasn't pending."""
    from sqlalchemy import update

    async with SessionLocal() as session:
        msg = await session.get(TeamMessage, message_id)
        if msg is None or not msg.action:
            return False
        claimed = {**msg.action, "status": "running", "by": user_id}
        result = await session.execute(
            update(TeamMessage).where(TeamMessage.id == message_id, TeamMessage.action["status"].astext == "pending")
            .values(action=claimed))
        await session.commit()
        return result.rowcount == 1


async def update_action(message_id: str, action: dict) -> dict:
    async with SessionLocal() as session:
        msg = await session.get(TeamMessage, message_id)
        msg.action = action
        msg.edited_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(msg)
    data = message_out(msg, await member_names(msg.project_id))
    await publish(msg.project_id, "message_updated", data)
    return data


# --- Tasks ---------------------------------------------------------------------------------

async def create_task(project_id: str, created_by: str, *, title: str, assignee_id: str | None, due: date | None = None,
                      source_kind: str | None = None, source_id: str | None = None) -> dict:
    names = await member_names(project_id)
    if assignee_id and assignee_id not in names:
        raise TeamError(422, "Assign it to someone in this project.")
    title = redact(title.strip())[:300]
    if len(title) < 3:
        raise TeamError(422, "Say what needs doing.")
    async with SessionLocal() as session:
        t = Task(project_id=project_id, title=title, assignee_id=assignee_id, created_by=created_by, due_date=due,
                 source_kind=source_kind, source_id=source_id)
        session.add(t)
        await session.commit()
        await session.refresh(t)
    data = task_out(t, names)
    await publish(project_id, "task", data)
    if assignee_id and assignee_id != created_by:
        await notify([assignee_id], kind="task_assigned", project_id=project_id, link=f"/projects/{project_id}/team",
                     title=f"{names.get(created_by, 'DevLens')} assigned you: {title}",
                     body=f"Due {due.isoformat()}" if due else None)
    return data


async def tasks(project_id: str, *, assignee_id: str | None = None, include_done: bool = False) -> list[dict]:
    async with SessionLocal() as session:
        query = select(Task).where(Task.project_id == project_id)
        if assignee_id:
            query = query.where(Task.assignee_id == assignee_id)
        if not include_done:
            query = query.where(Task.status == "open")
        rows = (await session.scalars(query.order_by(Task.due_date.asc().nulls_last(), Task.created_at.desc()).limit(200))).all()
    names = await member_names(project_id)
    return [task_out(t, names) for t in rows]


async def set_task(project_id: str, task_id: str, user_id: str, *, status: str | None = None,
                   assignee_id: str | None = None, due: date | None = None, clear_due: bool = False) -> dict:
    names = await member_names(project_id)
    async with SessionLocal() as session:
        t = await session.scalar(select(Task).where(Task.id == task_id, Task.project_id == project_id))
        if t is None:
            raise TeamError(404, "Task not found")
        reassigned = assignee_id and assignee_id != t.assignee_id
        if assignee_id:
            if assignee_id not in names:
                raise TeamError(422, "Assign it to someone in this project.")
            t.assignee_id = assignee_id
        if status in ("open", "done"):
            t.status, t.done_at = status, datetime.now(timezone.utc) if status == "done" else None
        if due or clear_due:
            t.due_date = due
        await session.commit()
        await session.refresh(t)
    data = task_out(t, names)
    await publish(project_id, "task", data)
    if reassigned and assignee_id != user_id:
        await notify([assignee_id], kind="task_assigned", project_id=project_id, link=f"/projects/{project_id}/team",
                     title=f"{names.get(user_id, 'Someone')} assigned you: {t.title}")
    if status == "done" and t.created_by and t.created_by != user_id:
        await notify([t.created_by], kind="task_done", project_id=project_id, link=f"/projects/{project_id}/team",
                     title=f"{names.get(user_id, 'Someone')} finished: {t.title}")
    return data


async def remind_due() -> int:
    """Once a day: remind assignees of tasks due today or overdue."""
    today = date.today()
    async with SessionLocal() as session:
        due = (await session.scalars(select(Task).where(
            Task.status == "open", Task.assignee_id.is_not(None), Task.due_date.is_not(None), Task.due_date <= today,
            (Task.reminded_on.is_(None)) | (Task.reminded_on < today)))).all()
        for t in due:
            t.reminded_on = today
        await session.commit()
    for t in due:
        late = (today - t.due_date).days
        await notify([t.assignee_id], kind="task_due", project_id=t.project_id, link=f"/projects/{t.project_id}/team",
                     title=("Due today: " if late == 0 else f"Overdue by {late} day{'s' if late != 1 else ''}: ") + t.title)
    return len(due)
