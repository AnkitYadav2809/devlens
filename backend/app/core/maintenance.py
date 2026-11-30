import logging
from datetime import datetime, timezone

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from datetime import timedelta

from sqlalchemy import delete, func, select, update

from app.ai.checkpointing import sweep_checkpoints
from app.core.config import settings
from app.core.email import send_email
from app.digests.service import queue_weekly
from app.db.models import (
    AuditEvent,
    Digest,
    EvalRun,
    Incident,
    ModelPrice,
    ModelUsage,
    PasswordResetToken,
    PendingImport,
    Project,
    ProjectInvite,
    ProjectMember,
    RefreshToken,
    User,
)
from app.db.session import SessionLocal

logger = logging.getLogger("devlens")

# Revoked refresh tokens are kept a while so reuse of a stolen one is still detected.
REVOKED_TOKEN_RETENTION = timedelta(days=30)
# An evaluation still "running" this long after starting died with the server.
STALE_EVAL = timedelta(hours=6)
# Digests and timelines take minutes; one still "in progress" after this died with the server.
STALE_JOB = timedelta(minutes=45)
BUDGET_LEVELS = (100, 80)


async def purge_expired_imports() -> int:
    async with SessionLocal() as session:
        result = await session.execute(
            delete(PendingImport).where(PendingImport.expires_at <= datetime.now(timezone.utc))
        )
        await session.commit()
        return result.rowcount


async def purge_expired_links() -> int:
    """Expired or used reset tokens and expired invites are useless; accepted invites are kept as history."""
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        resets = await session.execute(
            delete(PasswordResetToken).where(
                (PasswordResetToken.expires_at <= now) | PasswordResetToken.used_at.is_not(None)
            )
        )
        invites = await session.execute(
            delete(ProjectInvite).where(ProjectInvite.expires_at <= now, ProjectInvite.accepted_at.is_(None))
        )
        await session.commit()
        return resets.rowcount + invites.rowcount


async def purge_sessions_and_stale_evals() -> None:
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        await session.execute(delete(RefreshToken).where(
            (RefreshToken.expires_at <= now) | (RefreshToken.revoked_at <= now - REVOKED_TOKEN_RETENTION)
        ))
        await session.execute(
            update(EvalRun).where(EvalRun.status == "running", EvalRun.created_at <= now - STALE_EVAL)
            .values(status="error", finished_at=now)
        )
        # Background jobs die with the server; don't leave them showing "in progress" forever.
        await session.execute(
            update(Incident).where(Incident.generation_status == "running", Incident.updated_at <= now - STALE_JOB)
            .values(generation_status="error")
        )
        await session.execute(
            update(Digest).where(Digest.status == "generating", Digest.created_at <= now - STALE_JOB)
            .values(status="error")
        )
        await session.commit()


async def send_budget_alerts() -> int:
    """Email a project's admins once when month-to-date usage passes 80%, and again at 100%."""
    now = datetime.now(timezone.utc)
    month = now.strftime("%Y-%m")
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    sent = 0
    async with SessionLocal() as session:
        projects = (await session.scalars(select(Project).where(
            (Project.monthly_budget_usd.is_not(None)) | (Project.monthly_token_budget.is_not(None))
        ))).all()
        for project in projects:
            tokens, cost = (await session.execute(
                select(
                    func.coalesce(func.sum(ModelUsage.prompt_tokens + ModelUsage.completion_tokens), 0),
                    func.coalesce(func.sum(
                        (ModelUsage.prompt_tokens * func.coalesce(ModelPrice.input_per_1k, 0)
                         + ModelUsage.completion_tokens * func.coalesce(ModelPrice.output_per_1k, 0)) / 1000
                    ), 0),
                )
                .select_from(ModelUsage)
                .outerjoin(ModelPrice, (ModelPrice.project_id == ModelUsage.project_id)
                           & (ModelPrice.model == ModelUsage.model))
                .where(ModelUsage.project_id == project.id, ModelUsage.created_at >= month_start)
            )).one()
            shares = []
            if project.monthly_budget_usd:
                shares.append(float(cost) / float(project.monthly_budget_usd))
            if project.monthly_token_budget:
                shares.append(int(tokens) / project.monthly_token_budget)
            used = max(shares, default=0)
            level = next((lv for lv in BUDGET_LEVELS if used * 100 >= lv), None)
            # Alerts reset each month; within a month, only a higher level sends again.
            sent_month, _, sent_level = (project.budget_alert_sent or "").partition(":")
            already = int(sent_level) if sent_month == month and sent_level.isdigit() else 0
            if level is None or already >= level:
                continue
            admins = (await session.scalars(
                select(User.email).join(ProjectMember, ProjectMember.user_id == User.id)
                .where(ProjectMember.project_id == project.id, ProjectMember.role == "admin")
            )).all()
            body = (
                f"DevLens project \"{project.name}\" has used {used:.0%} of its monthly budget.\n\n"
                f"This month: ${float(cost):,.2f} and {int(tokens):,} tokens.\n"
                f"Budget: {'$' + format(float(project.monthly_budget_usd), ',.2f') if project.monthly_budget_usd else 'none'}"
                f" / {format(project.monthly_token_budget, ',') + ' tokens' if project.monthly_token_budget else 'no token limit'}.\n\n"
                f"Review usage: {settings.FRONTEND_URL}/insights/usage?project={project.id}"
            )
            for email in admins:
                await send_email(email, f"DevLens: {project.name} at {level}% of budget", body)
            project.budget_alert_sent = f"{month}:{level}"
            session.add(AuditEvent(
                project_id=project.id, user_id="system", action="budget_alert", details={"level": level},
            ))
            sent += 1
        await session.commit()
    return sent


NOTIFICATION_RETENTION_DAYS = 90


async def purge_old_notifications() -> None:
    from app.db.models import Notification

    cutoff = datetime.now(timezone.utc) - timedelta(days=NOTIFICATION_RETENTION_DAYS)
    async with SessionLocal() as session:
        await session.execute(delete(Notification).where(Notification.created_at < cutoff))
        await session.commit()


async def run_retention(saver: AsyncPostgresSaver) -> None:
    """Delete data past its retention window. Safe to run from several workers at once."""
    imports = await purge_expired_imports()
    links = await purge_expired_links()
    await purge_sessions_and_stale_evals()
    await send_budget_alerts()
    await queue_weekly()
    await purge_old_notifications()
    from app.team.service import purge_unattached

    await purge_unattached()
    threads = await sweep_checkpoints(saver)
    logger.info(
        "Retention: removed %d expired imports, %d expired links, %d checkpoint threads", imports, links, threads
    )
