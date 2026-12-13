"""Running a debug analysis or investigation, and following its progress from anywhere.

Runs execute in the worker (DEBUG_RUNS_IN_WORKER, the default), not in the API process:

    API: authorize, redact, record the run → queue job "debug_run" → read the run's event stream
    worker: run the LangGraph graph → publish each progress event to a Redis Stream

- An API restart or deploy doesn't stop a run, and anyone allowed to see it can re-attach to
  its events (GET .../debug-runs/{id}/events) from the start, at any time while it runs.
- If the worker stops mid-run, arq runs the job again and LangGraph resumes from its last
  checkpoint rather than starting over.
- A run that failed (a model timeout, say) keeps its checkpoint, so its author or an admin can
  resume it from the step that failed (POST .../debug-runs/{id}/resume) instead of asking again.
- Runs in the API process (DEBUG_RUNS_IN_WORKER=false) that a restart cut off are started again
  when the API comes back (see recover_in_process in app/api/v1/debug.py).
- Events are the same as before: status, agent_step, draft (all already redacted), then done
  or error. The stream is kept for an hour after the run ends, then expires; the result itself
  is in debug_runs.
"""
import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable

from redis.exceptions import RedisError
from sqlalchemy import select, text, update

from app.ai.checkpointing import CheckpointUnreadable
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


# A run in one of these states can be resumed, if its checkpoint is still there.
RESUMABLE_STATUSES = ("error", "abandoned")


async def resumable_ids(run_ids: list[str]) -> set[str]:
    """Which of these runs still have a checkpoint. Finished runs delete theirs, and the
    retention sweep removes the rest after CHECKPOINT_RETENTION_HOURS."""
    if not run_ids:
        return set()
    async with SessionLocal() as session:
        rows = await session.scalars(
            text("SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id = ANY(:ids)"), {"ids": run_ids}
        )
        return set(rows.all())


async def reopen(graph, run_id: str) -> str | None:
    """Make a failed run resumable: mark it running again and clear its old event stream.

    Returns why it can't be resumed, or None when it's ready to launch. The status change is
    conditional, so two people pressing Resume at once start it only once.
    """
    if await resume_point(graph, run_id) is None:
        return "Nothing was saved to resume this run from. Ask the question again."
    async with SessionLocal() as session:
        claimed = await session.execute(
            update(DebugRun)
            .where(DebugRun.id == run_id, DebugRun.status.in_(RESUMABLE_STATUSES))
            .values(status="running")
        )
        await session.commit()
    if not claimed.rowcount:
        return "Only a failed or interrupted run can be resumed."
    # The old stream ends in "error"; readers re-attaching must not stop there.
    await get_redis().delete(events_key(run_id))
    return None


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


async def resume_point(graph, run_id: str):
    """Where a run can carry on from, as (config, saved state), or None if it can't.

    - Cut off partway (a crash, a stopped worker): from where it stopped.
    - Ended because a model call failed (a timeout, unusable output): from the saved state just
      before that step, so the evidence and earlier steps are kept and only the model call
      runs again. Both graphs mark that failure with error == "model_error"; LangGraph keeps
      every intermediate state, newest first in the history.
    """
    config = {"configurable": {"thread_id": run_id}}
    try:
        snapshot = await graph.aget_state(config)
        if snapshot.next:
            return config, snapshot
        if (snapshot.values or {}).get("status") != "error":
            return None
        async for earlier in graph.aget_state_history(config):
            if earlier.next and (earlier.values or {}).get("error") != "model_error":
                return earlier.config, earlier
    except CheckpointUnreadable:
        # Saved with a key that has since changed: nothing usable to resume from.
        logger.warning("Run %s has checkpoints from an earlier key; it can't be resumed", run_id)
    return None


async def run_graph(
    graph, checkpointer, *, project_id: str, user_id: str, run_id: str, question: str, mode: str = "quick",
    on_event: Callable[[dict], Awaitable[None]] | None = None, propose_issue: bool = False, resume=None,
) -> dict:
    """Run the graph to the end, resuming from its checkpoint if a previous attempt was cut off.

    `resume` continues a graph paused for approval. A graph that pauses returns with
    status "awaiting_approval" and keeps its checkpoint.
    """
    config = thread = {"configurable": {"thread_id": run_id}}
    point = None if resume is not None else await resume_point(graph, run_id)
    try:
        snapshot = await graph.aget_state(thread)
    except CheckpointUnreadable:
        # Leftovers saved with an earlier key: unreadable, so start clean without them.
        await checkpointer.adelete_thread(run_id)
        snapshot = None
    if resume is not None:
        from langgraph.types import Command

        start = Command(resume=resume)
    elif point:
        # A previous attempt stopped partway, or its model call failed: carry on from there.
        config, snapshot = point
        logger.info("Resuming run %s at %s", run_id, ", ".join(snapshot.next))
        start = None
    else:
        start = {"project_id": project_id, "user_id": user_id, "run_id": run_id, "question": question, "evidence": []}
        start |= ({"found": [], "steps": [], "decisions": 0, "propose_issue": propose_issue} if mode == "investigate"
                  else {"retrieval_attempts": 0})
    final: dict = dict(snapshot.values or {}) if snapshot else {}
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
    if (await graph.aget_state(thread)).next:
        # Paused for a person's decision: the checkpoint is what it resumes from.
        return {**final, "status": "awaiting_approval"}
    if final.get("status") == "error":
        # The model call failed: keep the checkpoints so the run can be resumed from that step
        # (the retention sweep removes them after CHECKPOINT_RETENTION_HOURS).
        return final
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
