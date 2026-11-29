"""Running a debug analysis or investigation, and following its progress from anywhere.

Runs execute in the worker (DEBUG_RUNS_IN_WORKER, the default), not in the API process:

    API: authorize, redact, record the run → queue job "debug_run" → read the run's event stream
    worker: run the LangGraph graph → publish each progress event to a Redis Stream

- An API restart or deploy doesn't stop a run, and anyone allowed to see it can re-attach to
  its events (GET .../debug-runs/{id}/events) from the start, at any time while it runs.
- If the worker stops mid-run, arq runs the job again and LangGraph resumes from its last
  checkpoint rather than starting over.
- Events are the same as before: status, agent_step, draft (all already redacted), then done
  or error. The stream is kept for an hour after the run ends, then expires; the result itself
  is in debug_runs.
"""
import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable

from redis.exceptions import RedisError
from sqlalchemy import select, update

from app.ai.usage import usage_scope
from app.core.rate_limit import get_redis
from app.db.models import DebugRun
from app.db.session import SessionLocal
from app.notifications.service import notify

logger = logging.getLogger("devlens")

STREAM_MAXLEN = 2000
STREAM_TTL_SECONDS = 3600
READ_BLOCK_MS = 15_000
FINAL_EVENTS = ("done", "error")


def events_key(run_id: str) -> str:
    return f"devlens:run:{run_id}:events"


async def publish(run_id: str, event: dict) -> None:
    redis = get_redis()
    key = events_key(run_id)
    await redis.xadd(key, {"e": json.dumps(event)}, maxlen=STREAM_MAXLEN, approximate=True)
    if event.get("event") in FINAL_EVENTS:
        await redis.expire(key, STREAM_TTL_SECONDS)


async def read_events(run_id: str, *, start: str = "0-0") -> AsyncIterator[dict | None]:
    """The run's events from the beginning, then live ones, until done or error.

    Yields None after each quiet READ_BLOCK_MS, so a caller can send a keep-alive. A run whose
    stream has expired (it finished over an hour ago) yields its stored result as "done".
    """
    redis = get_redis()
    key = events_key(run_id)
    last = start
    while True:
        response = await redis.xread({key: last}, block=READ_BLOCK_MS, count=100)
        if not response:
            if not await redis.exists(key):
                final = await _stored_result(run_id)
                if final is not None:
                    yield final
                    return
            yield None
            continue
        for _, entries in response:
            for entry_id, fields in entries:
                last = entry_id
                event = json.loads(fields[b"e"] if b"e" in fields else fields["e"])
                yield event
                if event.get("event") in FINAL_EVENTS:
                    return


async def _stored_result(run_id: str) -> dict | None:
    async with SessionLocal() as session:
        run = await session.get(DebugRun, run_id)
    if run is None or run.status in ("running", "awaiting_approval"):
        return None
    if run.status == "error":
        return {"event": "error", "detail": "Something went wrong during the analysis. Try again."}
    return {"event": "done", "run_id": run.id, "status": run.status, "report": run.report, "mode": run.mode,
            "steps": run.steps if run.mode == "investigate" else None}


async def run_graph(
    graph, checkpointer, *, project_id: str, user_id: str, run_id: str, question: str, mode: str = "quick",
    on_event: Callable[[dict], Awaitable[None]] | None = None, propose_issue: bool = False, resume=None,
) -> dict:
    """Run the graph to the end, resuming from its checkpoint if a previous attempt was cut off.

    `resume` continues a graph paused for approval. A graph that pauses returns with
    status "awaiting_approval" and keeps its checkpoint.
    """
    config = {"configurable": {"thread_id": run_id}}
    snapshot = await graph.aget_state(config)
    if resume is not None:
        from langgraph.types import Command

        start = Command(resume=resume)
    elif snapshot.next:
        # A previous attempt stopped partway (the worker restarted): carry on from there.
        logger.info("Resuming run %s at %s", run_id, ", ".join(snapshot.next))
        start = None
    else:
        start = {"project_id": project_id, "user_id": user_id, "run_id": run_id, "question": question, "evidence": []}
        start |= ({"found": [], "steps": [], "decisions": 0, "propose_issue": propose_issue} if mode == "investigate"
                  else {"retrieval_attempts": 0})
    final: dict = dict(snapshot.values or {})
    try:
        with usage_scope(project_id=project_id, user_id=user_id, ref_id=run_id):
            async for stream_mode, chunk in graph.astream(start, config=config, stream_mode=["custom", "values"]):
                if stream_mode == "values":
                    final = chunk
                elif on_event:
                    await on_event(chunk)
    except Exception:
        # Checkpoints are kept until the retention sweep, for diagnosing the failure.
        async with SessionLocal() as session:
            await session.execute(update(DebugRun).where(DebugRun.id == run_id).values(status="error"))
            await session.commit()
        raise
    if (await graph.aget_state(config)).next:
        # Paused for a person's decision: the checkpoint is what it resumes from.
        return {**final, "status": "awaiting_approval"}
    # The result is persisted in debug_runs; the intermediate state isn't needed any more.
    await checkpointer.adelete_thread(run_id)
    return final


def done_event(run_id: str, mode: str, result: dict) -> dict:
    return {
        "event": "done", "run_id": run_id, "status": result["status"], "report": result.get("report"),
        "mode": mode, "steps": result.get("steps") if mode == "investigate" else None,
    }


async def execute(graphs: dict, checkpointer, *, run_id: str, project_id: str, user_id: str, question: str,
                  mode: str, propose_issue: bool = False, resume=None) -> None:
    """The worker's job: run it, publishing every event, and always finish with done or error."""
    async with SessionLocal() as session:
        status = await session.scalar(select(DebugRun.status).where(DebugRun.id == run_id))
    if status is None:
        return  # deleted while queued
    if resume is None and status != "running":
        await publish(run_id, (await _stored_result(run_id)) or {"event": "error", "detail": "The run has ended."})
        return

    async def forward(event: dict) -> None:
        try:
            await publish(run_id, event)
        except RedisError as exc:
            logger.warning("Run event not published: %s", type(exc).__name__)

    try:
        result = await run_graph(graphs[mode], checkpointer, project_id=project_id, user_id=user_id, run_id=run_id,
                                 question=question, mode=mode, on_event=forward, propose_issue=propose_issue,
                                 resume=resume)
        if result.get("status") == "awaiting_approval":
            return  # the stream stays open; the resumed run publishes the rest
        await forward(done_event(run_id, mode, result))
        status = result.get("status")
        await notify([user_id], kind="analysis_done", project_id=project_id, link=f"/projects/{project_id}/debug?run={run_id}",
                     title={"supported": "Analysis finished: verified causes found",
                            "insufficient_evidence": "Analysis finished: not enough evidence"}.get(status, "Analysis finished"),
                     body=question[:300] if question else None)
    except asyncio.CancelledError:
        # The worker is stopping: arq runs the job again, and the graph resumes from its checkpoint.
        raise
    except Exception as exc:
        logger.warning("Debug run failed: %s", type(exc).__name__)
        await forward({"event": "error", "detail": "Something went wrong during the analysis. Try again."})
        await notify([user_id], kind="analysis_failed", project_id=project_id,
                     link=f"/projects/{project_id}/debug?run={run_id}", title="An analysis failed",
                     body="Something went wrong during the analysis. Try again.")
