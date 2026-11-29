"""The background worker: runs queued jobs and the scheduled maintenance.

Start it next to the API:  arq app.worker.WorkerSettings  (add --watch app while developing)
"""
from contextlib import AsyncExitStack

from arq import cron, func

from app.ai.checkpointing import open_checkpointer
from app.ai.gateway import background
from app.connectors import sync as connector_sync
from app.core import jobs
from app.core.config import settings
from app.core.email import send_email
from app.core.maintenance import run_retention
from app.core.telemetry import setup_logging, setup_tracing
from app.db.session import engine
from app.digests import service as digests
from app.evals import service as evals
from app.incidents import service as incidents
from app.postmortems import service as postmortems

setup_logging()

HOUR = 3600


async def startup(ctx: dict) -> None:
    setup_tracing("devlens-worker", engine=engine)
    ctx["stack"] = stack = AsyncExitStack()
    ctx["checkpointer"] = await stack.enter_async_context(open_checkpointer())


async def shutdown(ctx: dict) -> None:
    await ctx["stack"].aclose()


async def incident_timeline(ctx: dict, incident_id: str) -> None:
    # Background work: it waits whenever someone is waiting for an answer.
    with background():
        await incidents.generate(incident_id)


async def postmortem_draft(ctx: dict, postmortem_id: str) -> None:
    with background():
        await postmortems.draft(postmortem_id)


async def digest(ctx: dict, digest_id: str) -> None:
    with background():
        await digests.generate(digest_id)


async def eval_run(ctx: dict, run_id: str, project_id: str) -> None:
    with background():
        await evals.run(run_id, project_id)


async def sync_connector(ctx: dict, connector_id: str) -> None:
    with background():
        await connector_sync.run(connector_id)


async def email(ctx: dict, to: str, subject: str, body: str, html: str | None = None) -> None:
    await send_email(to, subject, body, html)


async def retention(ctx: dict) -> None:
    await run_retention(ctx["checkpointer"])


async def sync_due_connectors(ctx: dict) -> None:
    await connector_sync.queue_due()


class WorkerSettings:
    redis_settings = jobs.redis_settings()
    functions = [
        func(incident_timeline, timeout=2 * HOUR),
        func(postmortem_draft, timeout=HOUR),
        func(digest, timeout=HOUR),
        func(eval_run, timeout=3 * HOUR),
        # Indexing a large repository on CPU embeddings can take a while.
        func(sync_connector, timeout=3 * HOUR),
        func(email, timeout=120, max_tries=3),
    ]
    cron_jobs = [
        cron(retention, minute=0, run_at_startup=True),
        cron(sync_due_connectors, minute=set(range(0, 60, 15))),
    ]
    on_startup = startup
    on_shutdown = shutdown
    # One local model serves every job; more at once only makes each slower.
    max_jobs = settings.WORKER_MAX_JOBS
    # Results aren't read back, and keeping them would block re-running a job with the same id.
    keep_result = 0
    # The API reports the worker as down once this key expires.
    health_check_interval = 10
