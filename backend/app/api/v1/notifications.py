"""Your notifications: list, mark read, and a live stream for the bell."""
import asyncio
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select, update

from app.auth.dependencies import CurrentUser, get_current_user
from app.core.rate_limit import get_redis
from app.db.models import Notification
from app.db.session import SessionLocal
from app.notifications import service

router = APIRouter(prefix="/notifications", tags=["notifications"])
KEEPALIVE_SECONDS = 20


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
async def stream(user: CurrentUser = Depends(get_current_user)) -> StreamingResponse:
    """Server-sent events: one "notification" event per new notification, keep-alives between."""
    async def events():
        pubsub = get_redis().pubsub()
        await pubsub.subscribe(service.channel(user.id))
        try:
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=KEEPALIVE_SECONDS)
                if message is None:
                    yield ": keep-alive\n\n"
                    continue
                data = message["data"].decode() if isinstance(message["data"], bytes) else message["data"]
                yield f"event: notification\ndata: {json.dumps(json.loads(data))}\n\n"
                await asyncio.sleep(0)
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
