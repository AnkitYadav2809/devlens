"""The background worker: runs queued jobs and the scheduled maintenance.

Start it next to the API:  arq app.worker.WorkerSettings  (add --watch app while developing)
"""
import logging
from contextlib import AsyncExitStack

from arq import cron, func

from app.ai.checkpointing import open_checkpointer
from app.connectors import sync as connector_sync
from app.core import jobs
from app.core.config import settings
from app.core.email import send_email
from app.core.maintenance import run_retention
from app.digests import service as digests
from app.evals import service as evals
from app.incidents import service as incidents
from app.postmortems import service as postmortems

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# arq logs its own job lines; don't print them twice.
logging.getLogger("arq").propagate = False

HOUR = 3600


async def startup(ctx: dict) -> None:
    ctx["stack"] = stack = AsyncExitStack()
    ctx["checkpointer"] = await stack.enter_async_context(open_checkpointer())


async def shutdown(ctx: dict) -> None:
    await ctx["stack"].aclose()


async def incident_timeline(ctx: dict, incident_id: str) -> None:
    await incidents.generate(incident_id)


async def postmortem_draft(ctx: dict, postmortem_id: str) -> None:
    await postmortems.draft(postmortem_id)


async def digest(ctx: dict, digest_id: str) -> None:
    await digests.generate(digest_id)


async def eval_run(ctx: dict, run_id: str, project_id: str) -> None:
    await evals.run(run_id, project_id)


async def sync_connector(ctx: dict, connector_id: str) -> None:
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
