import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.v1.chat import _sse, _stream
from app.api.v1.feedback import my_ratings
from app.auth.dependencies import CurrentUser, get_current_user
from app.core import jobs
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent, DebugRun
from app.db.session import SessionLocal
from app.debugging import runner
from app.debugging.service import start_debug_run
from app.privacy.project import sanitize_project
from app.projects.service import require_project_access

logger = logging.getLogger("devlens")

router = APIRouter(prefix="/projects", tags=["debugging"])


class DebugRequest(BaseModel):
    question: str = Field(min_length=1, max_length=10_000)
    # quick: one search, then the analysis. investigate: the agent picks more tools first (slower).
    mode: Literal["quick", "investigate"] = "quick"
    # Investigate only: when done, propose filing the report as an issue, for a person to approve.
    propose_issue: bool = False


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
    # Failed or interrupted, with its checkpoint still saved: it can carry on from the failed step.
    resumable: bool = False


# In-process runs (DEBUG_RUNS_IN_WORKER=false), held so they aren't garbage-collected.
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


async def _launch(app, *, project_id: str, user_id: str, run_id: str, question: str, mode: str,
                  propose_issue: bool = False) -> None:
    """Start the run: in the worker (survives API restarts), or here when configured so."""
    # The stream exists from now on, so readers can attach before the worker picks the job up.
    await runner.publish(run_id, {"event": "queued"})
    propose_issue = propose_issue and mode == "investigate"
    if settings.DEBUG_RUNS_IN_WORKER:
        await jobs.enqueue("debug_run", run_id, project_id, user_id, question, mode, propose_issue,
                           job_id=f"debug:{run_id}")
        return
    _in_process(app, runner.execute(_graphs(app), app.state.checkpointer, run_id=run_id, project_id=project_id,
                                    user_id=user_id, question=question, mode=mode, propose_issue=propose_issue))


def _graphs(app) -> dict:
    return {"quick": app.state.debug_graph, "investigate": app.state.investigate_graph}


def _in_process(app, coro) -> None:
    task = asyncio.create_task(coro)
    _detached.add(task)
    task.add_done_callback(_detached.discard)


async def resume_run(app, *, run_id: str, project_id: str, user_id: str, mode: str) -> None:
    """Continue a run paused for approval, now that someone has decided."""
    if settings.DEBUG_RUNS_IN_WORKER:
        await jobs.enqueue("debug_resume", run_id, project_id, user_id, mode, job_id=f"resume:{run_id}")
        return
    _in_process(app, runner.execute(_graphs(app), app.state.checkpointer, run_id=run_id, project_id=project_id,
                                    user_id=user_id, question="", mode=mode, resume=True))


@router.post("/{project_id}/debug", response_model=DebugResponse)
async def debug_project(
    project_id: str,
    body: DebugRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> DebugResponse:
    """The whole analysis in one response. The app uses /debug/stream instead."""
    question, _, run_id = await _prepare(project_id, body, user)
    await _launch(request.app, project_id=project_id, user_id=user.id, run_id=run_id, question=question, mode=body.mode,
                  propose_issue=body.propose_issue)
    async for event in runner.read_events(run_id):
        if event and event["event"] == "done":
            # Only the public fields, never internal graph state.
            return DebugResponse(run_id=run_id, status=event["status"], report=event.get("report"), mode=body.mode,
                                 steps=event.get("steps"))
        if event and event["event"] == "error":
            raise HTTPException(status_code=502, detail=event["detail"])
    raise HTTPException(status_code=502, detail="The analysis ended without a result.")


def _event_stream(run_id: str, started: float, first: dict | None = None) -> StreamingResponse:
    async def events():
        if first:
            yield _sse("run", first)
        async for event in runner.read_events(run_id):
            if event is None:
                yield ": keep-alive\n\n"  # an SSE comment, so proxies don't close a quiet stream
                continue
            name = event.pop("event")
            if name == "done":
                event["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            yield _sse(name, event)

    return _stream(events())


@router.post("/{project_id}/debug/stream")
async def debug_project_stream(
    project_id: str,
    body: DebugRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> StreamingResponse:
    """Server-sent events for one analysis.

    Events: run {run_id, question, redactions, mode}; queued {} until a worker starts it; status
    {step, state, detail} for the steps search, analyze, quotes and claims (and plan, for
    investigate); agent_step {n, tool, label, input, thought, state, summary, sources} as the
    agent uses each tool; draft {summary, likely_causes} while the model writes (redacted,
    unverified); then done {run_id, status, report, elapsed_ms} or error {detail}. Leaving
    doesn't stop the run: GET .../debug-runs/{run_id}/events picks it up again.
    """
    started = time.monotonic()
    question, redactions, run_id = await _prepare(project_id, body, user)
    await _launch(request.app, project_id=project_id, user_id=user.id, run_id=run_id, question=question, mode=body.mode,
                  propose_issue=body.propose_issue)
    return _event_stream(run_id, started, {"run_id": run_id, "question": question, "redactions": redactions,
                                           "mode": body.mode})


@router.get("/{project_id}/debug-runs/{run_id}/events")
async def debug_run_events(project_id: str, run_id: str, user: CurrentUser = Depends(get_current_user)) -> StreamingResponse:
    """Re-attach to a run (after a reload, from another tab, after an API restart): every event
    from the start, then live ones, until it ends. A finished run sends just its result."""
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        run = await session.scalar(select(DebugRun).where(DebugRun.id == run_id, DebugRun.project_id == project_id))
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _event_stream(run_id, time.monotonic(), {"run_id": run.id, "question": run.sanitized_question,
                                                    "redactions": 0, "mode": run.mode})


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
        resumable = await runner.resumable_ids([r.id for r in runs if r.status in runner.RESUMABLE_STATUSES])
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
                resumable=r.id in resumable,
            )
            for r in runs
        ]


@router.post("/{project_id}/debug-runs/{run_id}/resume", response_model=DebugResponse, status_code=202)
async def resume_failed_run(
    project_id: str, run_id: str, request: Request, user: CurrentUser = Depends(get_current_user)
) -> DebugResponse:
    """Carry on a failed or interrupted run from its last checkpoint, instead of starting over.

    The evidence already found and the steps already done are kept; the failed step runs again.
    Follow it with GET .../debug-runs/{run_id}/events.
    """
    role = await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"debug:{user.id}")
    async with SessionLocal() as session:
        run = await session.scalar(select(DebugRun).where(DebugRun.id == run_id, DebugRun.project_id == project_id))
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.user_id != user.id and role != "admin":
        raise HTTPException(status_code=403, detail="Only the run's author or a project admin can resume it")
    problem = await runner.reopen(_graphs(request.app)[run.mode], run_id)
    if problem:
        raise HTTPException(status_code=409, detail=problem)
    async with SessionLocal() as session:
        session.add(AuditEvent(project_id=project_id, user_id=user.id, action="debug_run_resumed",
                               details={"run_id": run_id}))
        await session.commit()
    # Notifications and usage stay with the run's author.
    await _launch(request.app, project_id=project_id, user_id=run.user_id, run_id=run_id,
                  question=run.sanitized_question, mode=run.mode)
    return DebugResponse(run_id=run_id, status="running", report=None, mode=run.mode)


async def recover_in_process(app) -> int:
    """Start again the runs a restart cut off, when runs execute in the API process.

    Each carries on from its checkpoint (or starts from its question if it had none yet). Meant
    for the single-process development setup; with several API processes, use the worker.
    """
    if settings.DEBUG_RUNS_IN_WORKER:
        return 0  # the job queue retries interrupted runs itself
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.CHECKPOINT_RETENTION_HOURS)
    async with SessionLocal() as session:
        runs = list(await session.scalars(
            select(DebugRun).where(DebugRun.status == "running", DebugRun.created_at >= cutoff)
        ))
    for run in runs:
        logger.info("Restarting run %s cut off by a restart", run.id)
        await runner.get_redis().delete(runner.events_key(run.id))
        await _launch(app, project_id=run.project_id, user_id=run.user_id, run_id=run.id,
                      question=run.sanitized_question, mode=run.mode)
    return len(runs)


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
