"""PostgreSQL checkpointer for the debug graph, and its retention policy.

Checkpoints hold the sanitized question, retrieved evidence and model output, so
they are kept no longer than needed:
- a run's checkpoints are deleted as soon as the run finishes;
- deleting a run deletes its checkpoints;
- an hourly sweep deletes whatever is left after CHECKPOINT_RETENTION_HOURS
  (runs that crashed mid-graph) and marks those runs abandoned.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text, update

from app.core.config import settings
from app.db.models import DebugRun
from app.db.session import SessionLocal


def _conninfo() -> str:
    # psycopg wants a plain libpq URL, without SQLAlchemy's "+driver" suffix.
    return settings.DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)


@asynccontextmanager
async def open_checkpointer():
    async with AsyncConnectionPool(
        _conninfo(),
        max_size=10,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    ) as pool:
        saver = AsyncPostgresSaver(pool)
        # LangGraph manages its own checkpoint tables; these are not in Alembic.
        await saver.setup()
        yield saver


async def sweep_checkpoints(saver: AsyncPostgresSaver) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.CHECKPOINT_RETENTION_HOURS)
    # Approvals nobody decided in time expire first, so their paused runs stop waiting.
    from app.actions.service import expire_stale

    await expire_stale()
    async with SessionLocal() as session:
        await session.execute(
            update(DebugRun)
            .where(DebugRun.status == "running", DebugRun.created_at < cutoff)
            .values(status="abandoned")
        )
        # Orphans (no run row) are included in case a run was deleted mid-sweep.
        thread_ids = (await session.scalars(
            text(
                "SELECT DISTINCT c.thread_id FROM checkpoints c "
                "LEFT JOIN debug_runs r ON r.id = c.thread_id "
                "WHERE r.id IS NULL OR r.created_at < :cutoff"
            ),
            {"cutoff": cutoff},
        )).all()
        await session.commit()
    for thread_id in thread_ids:
        await saver.adelete_thread(thread_id)
    return len(thread_ids)
