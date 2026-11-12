from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import and_, delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.api.v1.insights import local_day, resolve_tz
from app.auth.dependencies import CurrentUser, get_current_user
from app.core.config import settings
from app.db.models import (
    AnswerFeedback,
    AuditEvent,
    ChatMessage,
    Chunk,
    Conversation,
    DebugRun,
    Digest,
    DigestSubscription,
    Document,
    Incident,
    IncidentEvent,
    ModelPrice,
    ModelUsage,
    Project,
    User,
)
from app.db.session import SessionLocal
from app.digests import service as digests
from app.projects.service import require_project_access

router = APIRouter(prefix="/projects", tags=["overview"])

GAPS_SHOWN = 8


class SubscriptionIn(BaseModel):
    enabled: bool


@router.get("/{project_id}/overview")
async def project_overview(
    project_id: str,
    start: date | None = None,
    end: date | None = None,
    tz: str = "UTC",
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    """Everything the project landing page shows, for one date range."""
    role = await require_project_access(user_id=user.id, project_id=project_id)
    tz = await resolve_tz(tz)
    zone = ZoneInfo(tz)
    today = datetime.now(zone).date()
    end = end or today
    start = start or end - timedelta(days=29)
    if start > end or (end - start).days > 366:
        raise HTTPException(status_code=422, detail="Date range must be 1 to 366 days")
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - (end - start)

    msg_day = local_day(ChatMessage.created_at, tz)
    run_day = local_day(DebugRun.created_at, tz)
    fb_day = local_day(AnswerFeedback.created_at, tz)

    async def activity(session, lo: date, hi: date) -> dict:
        questions = await session.scalar(
            select(func.count()).select_from(ChatMessage)
            .join(Conversation, Conversation.id == ChatMessage.conversation_id)
            .where(Conversation.project_id == project_id, ChatMessage.role == "user", msg_day >= lo, msg_day <= hi)
        )
        runs = await session.scalar(
            select(func.count()).select_from(DebugRun)
            .where(DebugRun.project_id == project_id, run_day >= lo, run_day <= hi)
        )
        up, down = (await session.execute(
            select(func.count().filter(AnswerFeedback.rating == 1), func.count().filter(AnswerFeedback.rating == -1))
            .where(AnswerFeedback.project_id == project_id, fb_day >= lo, fb_day <= hi)
        )).one()
        return {"questions": questions, "debug_runs": runs, "up": up, "down": down,
                "helpful_rate": up / (up + down) if up + down else None}

    async with SessionLocal() as session:
        project = await session.get(Project, project_id)
        current = await activity(session, start, end)
        previous = await activity(session, prev_start, prev_end)

        daily_chat = dict((await session.execute(
            select(msg_day, func.count()).select_from(ChatMessage)
            .join(Conversation, Conversation.id == ChatMessage.conversation_id)
            .where(Conversation.project_id == project_id, ChatMessage.role == "user", msg_day >= start, msg_day <= end)
            .group_by(msg_day)
        )).all())
        daily_debug = dict((await session.execute(
            select(run_day, func.count()).where(DebugRun.project_id == project_id, run_day >= start, run_day <= end)
            .group_by(run_day)
        )).all())

        docs, chunks, last_import = (await session.execute(
            select(func.count(func.distinct(Document.id)), func.count(Chunk.id), func.max(Document.created_at))
            .select_from(Document).outerjoin(Chunk, Chunk.document_id == Document.id)
            .where(Document.project_id == project_id)
        )).one()
        by_type = (await session.execute(
            select(Document.source_type, func.count()).where(Document.project_id == project_id)
            .group_by(Document.source_type).order_by(func.count().desc())
        )).all()

        event_counts = (
            select(IncidentEvent.incident_id, func.count().label("n")).group_by(IncidentEvent.incident_id).subquery()
        )
        open_incidents = (await session.execute(
            select(Incident, func.coalesce(event_counts.c.n, 0))
            .outerjoin(event_counts, event_counts.c.incident_id == Incident.id)
            .where(Incident.project_id == project_id, Incident.status == "open")
            .order_by(Incident.updated_at.desc()).limit(6)
        )).all()
        open_count = await session.scalar(
            select(func.count()).select_from(Incident).where(Incident.project_id == project_id, Incident.status == "open")
        )

        # Questions DevLens couldn't answer: the clearest signal of what to import next.
        gaps = (await session.scalars(
            select(DebugRun).where(
                DebugRun.project_id == project_id, DebugRun.status == "insufficient_evidence",
                run_day >= start, run_day <= end,
            ).order_by(DebugRun.created_at.desc()).limit(GAPS_SHOWN)
        )).all()
        gap_count = await session.scalar(
            select(func.count()).select_from(DebugRun).where(
                DebugRun.project_id == project_id, DebugRun.status == "insufficient_evidence",
                run_day >= start, run_day <= end,
            )
        )
        uncited = await session.scalar(
            select(func.count()).select_from(ChatMessage)
            .join(Conversation, Conversation.id == ChatMessage.conversation_id)
            .where(Conversation.project_id == project_id, ChatMessage.role == "assistant",
                   func.jsonb_array_length(ChatMessage.citations) == 0, msg_day >= start, msg_day <= end)
        )

        month_start = today.replace(day=1)
        usage_day = local_day(ModelUsage.created_at, tz)
        month_tokens, month_cost = (await session.execute(
            select(
                func.coalesce(func.sum(ModelUsage.prompt_tokens + ModelUsage.completion_tokens), 0),
                func.coalesce(func.sum(
                    (ModelUsage.prompt_tokens * func.coalesce(ModelPrice.input_per_1k, 0)
                     + ModelUsage.completion_tokens * func.coalesce(ModelPrice.output_per_1k, 0)) / 1000), 0),
            ).select_from(ModelUsage).outerjoin(
                ModelPrice, and_(ModelPrice.project_id == ModelUsage.project_id, ModelPrice.model == ModelUsage.model)
            ).where(ModelUsage.project_id == project_id, usage_day >= month_start)
        )).one()

        activity_feed = []
        if role == "admin":
            rows = (await session.execute(
                select(AuditEvent, User.email).outerjoin(User, User.id == AuditEvent.user_id)
                .where(AuditEvent.project_id == project_id)
                .order_by(AuditEvent.created_at.desc()).limit(8)
            )).all()
            activity_feed = [
                {"action": e.action, "user": "DevLens" if e.user_id == "system" else email or "Deleted user",
                 "created_at": e.created_at}
                for e, email in rows
            ]

        latest_digest = await session.scalar(
            select(Digest).where(Digest.project_id == project_id)
            .order_by(Digest.created_at.desc()).limit(1)
        )
        subscribed = await session.scalar(
            select(DigestSubscription.enabled).where(
                DigestSubscription.user_id == user.id, DigestSubscription.project_id == project_id
            )
        )

    return {
        "range": {"start": start, "end": end},
        "role": role,
        "current": current,
        "previous": previous,
        "daily": [
            {"date": d, "chat": daily_chat.get(d, 0), "debug": daily_debug.get(d, 0)}
            for d in (start + timedelta(days=i) for i in range((end - start).days + 1))
        ],
        "knowledge": {
            "documents": docs, "chunks": chunks, "last_import": last_import,
            "by_type": [{"source_type": t, "count": n} for t, n in by_type],
        },
        "incidents": {
            "open": open_count,
            "items": [
                {"id": i.id, "title": i.title, "severity": i.severity, "events": n,
                 "generation_status": i.generation_status, "updated_at": i.updated_at}
                for i, n in open_incidents
            ],
        },
        "gaps": {
            "count": gap_count,
            "uncited_chat_answers": uncited,
            "items": [{"run_id": r.id, "question": r.sanitized_question[:300], "created_at": r.created_at} for r in gaps],
        },
        "budget": {
            "month_tokens": int(month_tokens), "month_cost": float(month_cost),
            "budget_usd": float(project.monthly_budget_usd) if project.monthly_budget_usd is not None else None,
            "token_budget": project.monthly_token_budget,
        },
        "activity": activity_feed,
        "digest": {
            "subscribed": True if subscribed is None else subscribed,
            "schedule": {"weekday": settings.DIGEST_WEEKDAY, "hour": settings.DIGEST_HOUR,
                         "timezone": settings.DIGEST_TIMEZONE},
            "latest": _digest_out(latest_digest) if latest_digest else None,
        },
    }


def _digest_out(d: Digest) -> dict:
    return {
        "id": d.id, "kind": d.kind, "period_start": d.period_start, "period_end": d.period_end,
        "status": d.status, "content": d.content, "sent_count": d.sent_count, "created_at": d.created_at,
    }


@router.get("/{project_id}/digests")
async def list_digests(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = await session.scalars(
            select(Digest).where(Digest.project_id == project_id).order_by(Digest.created_at.desc()).limit(12)
        )
        return [_digest_out(d) for d in rows]


@router.get("/{project_id}/digests/{digest_id}")
async def get_digest(project_id: str, digest_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        d = await session.scalar(select(Digest).where(Digest.id == digest_id, Digest.project_id == project_id))
        if d is None:
            raise HTTPException(status_code=404, detail="Digest not found")
        return _digest_out(d)


@router.post("/{project_id}/digests/preview", status_code=201)
async def preview_digest(project_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    """This week so far, emailed only to the admin who asked."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    now = datetime.now(ZoneInfo(settings.DIGEST_TIMEZONE)).date()
    monday = now - timedelta(days=now.weekday())
    async with SessionLocal() as session:
        if await session.scalar(select(Digest.id).where(
            Digest.project_id == project_id, Digest.status == "generating"
        )):
            raise HTTPException(status_code=409, detail="A digest is already being prepared")
        # One preview per week: a new one replaces the last.
        await session.execute(delete(Digest).where(
            Digest.project_id == project_id, Digest.kind == "preview", Digest.period_start == monday
        ))
        digest = Digest(project_id=project_id, kind="preview", period_start=monday, period_end=now,
                        status="generating", content={}, requested_by=user.id)
        session.add(digest)
        await session.commit()
        await session.refresh(digest)
    await digests.start(digest.id)
    return _digest_out(digest)


@router.put("/{project_id}/digest-subscription")
async def set_subscription(
    project_id: str, body: SubscriptionIn, user: CurrentUser = Depends(get_current_user)
) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        await session.execute(
            insert(DigestSubscription)
            .values(user_id=user.id, project_id=project_id, enabled=body.enabled)
            .on_conflict_do_update(index_elements=["user_id", "project_id"], set_={"enabled": body.enabled})
        )
        await session.commit()
    return {"subscribed": body.enabled}
