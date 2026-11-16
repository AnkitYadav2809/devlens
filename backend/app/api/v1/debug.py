import asyncio
import logging
import time
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.ai.usage import usage_scope
from app.api.v1.chat import _sse, _stream
from app.api.v1.feedback import my_ratings
from app.auth.dependencies import CurrentUser, get_current_user
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent, DebugRun
from app.db.session import SessionLocal
from app.debugging.service import start_debug_run
from app.privacy.project import sanitize_project
from app.projects.service import require_project_access

logger = logging.getLogger("devlens")

router = APIRouter(prefix="/projects", tags=["debugging"])


class DebugRequest(BaseModel):
    question: str = Field(min_length=1, max_length=10_000)
    # quick: one search, then the analysis. investigate: the agent picks more tools first (slower).
    mode: Literal["quick", "investigate"] = "quick"


class DebugResponse(BaseModel):
    run_id: str
    status: str
    report: dict[str, Any] | None
    mode: str = "quick"
    steps: list[dict] | None = None


class DebugRunResponse(DebugResponse):
    question: str
    user_id: str
    feedback: dict | None = None
    created_at: datetime


# Analyses whose client went away still run to the end, so their result lands in history.
_detached: set[asyncio.Task] = set()


async def _prepare(project_id: str, body: DebugRequest, user: CurrentUser) -> tuple[str, int, str]:
    """Authorize, sanitize and record the run. Returns the sanitized question, redactions and run id."""
    await check_rate_limit(f"debug:{user.id}")
    if body.mode == "investigate":
        # Each investigation is several model calls.
        await check_rate_limit(f"investigate:{user.id}", limit=5)
    # Must enforce project membership, not merely validate that the project ID exists.
    await require_project_access(user_id=user.id, project_id=project_id)
    # Only sanitized text may enter the graph.
    result = await sanitize_project(project_id, body.question)
    run_id = await start_debug_run(project_id=project_id, user_id=user.id, sanitized_question=result.text, mode=body.mode)
    return result.text, len(result.findings), run_id


async def _run_graph(
    app, *, project_id: str, user_id: str, run_id: str, question: str, mode: str = "quick", on_event=None
) -> dict:
    """Run the debug graph (or the investigation agent) to the end, passing progress events to on_event."""
    final: dict = {}
    graph = app.state.investigate_graph if mode == "investigate" else app.state.debug_graph
    start = {"project_id": project_id, "user_id": user_id, "run_id": run_id, "question": question, "evidence": []}
    start |= {"found": [], "steps": [], "decisions": 0} if mode == "investigate" else {"retrieval_attempts": 0}
    try:
        with usage_scope(project_id=project_id, user_id=user_id, ref_id=run_id):
            async for stream_mode, chunk in graph.astream(
                start,
                config={"configurable": {"thread_id": run_id}},
                stream_mode=["custom", "values"],
            ):
                if stream_mode == "values":
                    final = chunk
                elif on_event:
                    on_event(chunk)
    except Exception:
        # Checkpoints are kept until the retention sweep, for diagnosing the failure.
        async with SessionLocal() as session:
            await session.execute(update(DebugRun).where(DebugRun.id == run_id).values(status="error"))
            await session.commit()
        raise
    # The result is persisted in debug_runs; the intermediate state isn't needed any more.
    await app.state.checkpointer.adelete_thread(run_id)
    return final


@router.post("/{project_id}/debug", response_model=DebugResponse)
async def debug_project(
    project_id: str,
    body: DebugRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> DebugResponse:
    """The whole analysis in one response. The app uses /debug/stream instead."""
    question, _, run_id = await _prepare(project_id, body, user)
    result = await _run_graph(request.app, project_id=project_id, user_id=user.id, run_id=run_id, question=question,
                              mode=body.mode)
    # Return only the public fields, never internal graph state.
    return DebugResponse(run_id=run_id, status=result["status"], report=result.get("report"), mode=body.mode,
                         steps=result.get("steps") if body.mode == "investigate" else None)


@router.post("/{project_id}/debug/stream")
async def debug_project_stream(
    project_id: str,
    body: DebugRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> StreamingResponse:
    """Server-sent events for one analysis.

    Events: run {run_id, question, redactions, mode}; status {step, state, detail} for the steps
    search, analyze, quotes and claims (and plan, for investigate); agent_step {n, tool, label,
    input, thought, state, summary, sources} as the agent uses each tool; draft {summary, likely_causes} while the model
    writes (redacted, unverified); then done {run_id, status, report, elapsed_ms} or
    error {detail}.
    """
    started = time.monotonic()
    question, redactions, run_id = await _prepare(project_id, body, user)
    queue: asyncio.Queue = asyncio.Queue()

    async def run() -> None:
        try:
            result = await _run_graph(
                request.app, project_id=project_id, user_id=user.id, run_id=run_id, question=question,
                mode=body.mode, on_event=queue.put_nowait,
            )
            queue.put_nowait({
                "event": "done", "run_id": run_id, "status": result["status"], "report": result.get("report"),
                "mode": body.mode, "steps": result.get("steps") if body.mode == "investigate" else None,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            })
        except Exception as exc:
            logger.warning("Debug run failed: %s", type(exc).__name__)
            queue.put_nowait({"event": "error", "detail": "Something went wrong during the analysis. Try again."})

    task = asyncio.create_task(run())
    _detached.add(task)
    task.add_done_callback(_detached.discard)

    async def events():
        yield _sse("run", {"run_id": run_id, "question": question, "redactions": redactions, "mode": body.mode})
        while True:
            item = await queue.get()
            name = item.pop("event")
            yield _sse(name, item)
            if name in ("done", "error"):
                return

    return _stream(events())


@router.get("/{project_id}/debug-runs", response_model=list[DebugRunResponse])
async def list_debug_runs(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[DebugRunResponse]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        runs = list(await session.scalars(
            select(DebugRun)
            .where(DebugRun.project_id == project_id)
            .order_by(DebugRun.created_at.desc())
            .limit(100)
        ))
        ratings = await my_ratings(session, user.id, "debug_run", [r.id for r in runs])
        return [
            DebugRunResponse(
                run_id=r.id,
                status=r.status,
                report=r.report,
                mode=r.mode,
                steps=r.steps,
                question=r.sanitized_question,
                user_id=r.user_id,
                feedback=ratings.get(r.id),
                created_at=r.created_at,
            )
            for r in runs
        ]


@router.delete("/{project_id}/debug-runs/{run_id}", status_code=204)
async def delete_debug_run(
    project_id: str, run_id: str, request: Request, user: CurrentUser = Depends(get_current_user)
) -> Response:
    role = await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        run = await session.scalar(
            select(DebugRun).where(DebugRun.id == run_id, DebugRun.project_id == project_id)
        )
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if run.user_id != user.id and role != "admin":
            raise HTTPException(status_code=403, detail="Only the run's author or a project admin can delete it")
        await session.delete(run)
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="debug_run_deleted", details={"run_id": run_id},
        ))
        await session.commit()
    await request.app.state.checkpointer.adelete_thread(run_id)
    return Response(status_code=204)
