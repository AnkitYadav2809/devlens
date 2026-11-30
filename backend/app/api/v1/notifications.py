"""Your notifications: list, mark read, and a live stream for the bell."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select, update

from app.auth.dependencies import CurrentUser, get_current_user
from app.core import live
from app.db.models import Notification
from app.db.session import SessionLocal
from app.notifications import service
from app.projects.service import require_project_access
from app.team import service as team

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("")
async def list_notifications(unread: bool = False, limit: int = Query(default=30, ge=1, le=100),
                             user: CurrentUser = Depends(get_current_user)) -> dict:
    async with SessionLocal() as session:
        query = select(Notification).where(Notification.user_id == user.id)
        if unread:
            query = query.where(Notification.read_at.is_(None))
        rows = (await session.scalars(query.order_by(Notification.created_at.desc()).limit(limit))).all()
        count = await session.scalar(select(func.count()).select_from(Notification).where(
            Notification.user_id == user.id, Notification.read_at.is_(None)))
    return {"unread": count, "items": [service.public(n) for n in rows]}


@router.post("/{notification_id}/read", status_code=204)
async def mark_read(notification_id: str, user: CurrentUser = Depends(get_current_user)) -> None:
    async with SessionLocal() as session:
        await session.execute(update(Notification).where(Notification.id == notification_id, Notification.user_id == user.id,
                                                         Notification.read_at.is_(None))
                              .values(read_at=datetime.now(timezone.utc)))
        await session.commit()


@router.post("/read-all", status_code=204)
async def mark_all_read(user: CurrentUser = Depends(get_current_user)) -> None:
    async with SessionLocal() as session:
        await session.execute(update(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None))
                              .values(read_at=datetime.now(timezone.utc)))
        await session.commit()


@router.get("/stream")
async def stream(project_id: str | None = Query(default=None, max_length=36),
                 user: CurrentUser = Depends(get_current_user)) -> StreamingResponse:
    """Server-sent events: "ready" on connect, a "notification" per new notification, and, with
    project_id, that project's team chat and task events (message, message_updated, channel, task)."""
    channels = {service.channel(user.id): lambda item: ("notification", item)}
    tick = None
    if project_id:
        await require_project_access(user_id=user.id, project_id=project_id)
        team_event = lambda item: (item["event"], item["data"])  # noqa: E731
        channels[team.live_channel(project_id)] = team_event
        # Direct messages, and typing in them, reach only their two people.
        channels[team.user_channel(project_id, user.id)] = team_event

        async def present() -> None:
            await team.touch_presence(project_id, user.id)
        tick = present
    return live.stream_response(live.follow(channels, on_tick=tick))
