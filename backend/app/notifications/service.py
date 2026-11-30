"""Notifications: in the app (a bell with a live count), and by email for what can't wait.

`notify` saves one per person, pushes it to their open tabs through Redis (the bell updates at
once), and emails the kinds in EMAIL_KINDS. It never raises: a notification failing must not
break the thing it's about.

Privacy: a notification goes to a teammate, so teammates' names and emails stay readable in it
(and in its email). Anything quoted from stored text is redacted already; secrets are redacted
again here to be sure. Notifications are never given to a model.
"""
import asyncio
import json
import logging
from collections.abc import Iterable

from redis.exceptions import RedisError
from sqlalchemy import select

from app.core.config import settings
from app.core.email import queue_email
from app.core.rate_limit import get_redis
from app.db.models import Notification, Project, ProjectMember, User
from app.db.session import SessionLocal
from app.privacy.service import sanitize

logger = logging.getLogger("devlens")

# Worth an email, not just the bell: someone has to act, or production is affected.
EMAIL_KINDS = {"approval_needed", "fix_ready", "deploy_failed", "regression", "incident_critical", "task_assigned",
               "task_review", "task_extension", "task_changes"}
ROLE_RANK = {"viewer": 0, "member": 1, "admin": 2}


async def secrets_only(text: str) -> str:
    """Tokens, keys and passwords out; teammates' names and emails stay."""
    return (await asyncio.to_thread(sanitize, text, detect_pii=False)).text


def channel(user_id: str) -> str:
    return f"devlens:notifications:{user_id}"


def public(n: Notification) -> dict:
    return {"id": n.id, "project_id": n.project_id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
            "read": n.read_at is not None, "created_at": n.created_at.isoformat() if n.created_at else None}


async def members(project_id: str, *, min_role: str = "member", exclude: Iterable[str | None] = ()) -> list[str]:
    """Project members at or above a role, minus some (usually whoever caused it)."""
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(ProjectMember.user_id, ProjectMember.role).where(ProjectMember.project_id == project_id))).all()
    skip = set(exclude)
    return [uid for uid, role in rows if ROLE_RANK.get(role, 0) >= ROLE_RANK[min_role] and uid not in skip]


async def notify(user_ids: Iterable[str | None], *, kind: str, title: str, body: str | None = None,
                 link: str | None = None, project_id: str | None = None) -> int:
    """Notify each person once. Returns how many were notified."""
    people = [u for u in dict.fromkeys(user_ids) if u]
    if not people:
        return 0
    try:
        title = (await secrets_only(title))[:200]
        body = (await secrets_only(body))[:1000] if body else None
        async with SessionLocal() as session:
            # Only people still in the project.
            if project_id:
                allowed = set((await session.scalars(select(ProjectMember.user_id).where(
                    ProjectMember.project_id == project_id, ProjectMember.user_id.in_(people)))).all())
                people = [u for u in people if u in allowed]
            rows = [Notification(user_id=u, project_id=project_id, kind=kind, title=title, body=body, link=link)
                    for u in people]
            session.add_all(rows)
            await session.commit()
            for row in rows:
                await session.refresh(row)
            emails = []
            if kind in EMAIL_KINDS and people:
                emails = (await session.execute(select(User.email).where(
                    User.id.in_(people), User.email_notifications.is_(True)))).scalars().all()
                project = await session.get(Project, project_id) if project_id else None
        try:
            for row in rows:
                await get_redis().publish(channel(row.user_id), json.dumps(public(row)))
        except RedisError:
            pass  # the bell reloads its list whenever it reconnects
        for email in emails:
            where = f" in {project.name}" if project else ""
            url = f"{settings.FRONTEND_URL.rstrip('/')}{link}" if link else settings.FRONTEND_URL
            await queue_email(email, f"DevLens: {title}", f"{title}{where}\n\n{body or ''}\n\nOpen: {url}\n")
        return len(rows)
    except Exception as exc:  # never break what it's about
        logger.warning("Notification %s not sent: %s", kind, type(exc).__name__)
        return 0
