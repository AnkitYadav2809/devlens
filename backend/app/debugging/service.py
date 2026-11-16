from sqlalchemy import update

from app.db.models import AuditEvent, DebugRun
from app.db.session import SessionLocal


async def start_debug_run(*, project_id: str, user_id: str, sanitized_question: str, mode: str = "quick") -> str:
    """Record the run before the graph starts, so its id can key the graph's checkpoints."""
    async with SessionLocal() as session:
        run = DebugRun(
            project_id=project_id,
            user_id=user_id,
            sanitized_question=sanitized_question,
            status="running",
            mode=mode,
        )
        session.add(run)
        await session.commit()
        return run.id


async def finish_debug_run(
    *,
    run_id: str,
    project_id: str,
    user_id: str,
    status: str,
    report: dict | None,
    steps: list[dict] | None = None,
) -> None:
    """Persist a sanitized result plus a metadata-only audit event."""
    async with SessionLocal() as session:
        await session.execute(
            update(DebugRun).where(DebugRun.id == run_id).values(status=status, report=report, **({"steps": steps} if steps is not None else {}))
        )
        session.add(AuditEvent(
            project_id=project_id,
            user_id=user_id,
            action="debug_run",
            details={"run_id": run_id, "status": status, **({"mode": "investigate"} if steps is not None else {})},
        ))
        await session.commit()
