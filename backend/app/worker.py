"""The background worker: runs queued jobs and the scheduled maintenance.

Start it next to the API:  arq app.worker.WorkerSettings  (add --watch app while developing)
"""
from contextlib import AsyncExitStack

from arq import cron, func

from app.ai.checkpointing import open_checkpointer
from app.agent.graph import build_investigate_graph
from app.ai.gateway import background
from app.ai.graph import build_debug_graph
from app.connectors import sync as connector_sync
from app.core import jobs
from app.core.config import settings
from app.core.email import send_email
from app.core.maintenance import run_retention
from app.core.telemetry import setup_logging, setup_tracing
from app.debugging import runner
from app.db.session import engine
from app.digests import service as digests
from app.fixes import service as fixes
from app.learning import regressions
from app.team import agent as team_agent_service, tasks as team_tasks
from app.evals import service as evals
from app.incidents import service as incidents
from app.postmortems import service as postmortems

setup_logging()

HOUR = 3600


async def startup(ctx: dict) -> None:
    setup_tracing("devlens-worker", engine=engine)
    ctx["stack"] = stack = AsyncExitStack()
    ctx["checkpointer"] = await stack.enter_async_context(open_checkpointer())
    ctx["graphs"] = {
        "quick": build_debug_graph(ctx["checkpointer"]),
        "investigate": build_investigate_graph(ctx["checkpointer"]),
    }


async def debug_run(ctx: dict, run_id: str, project_id: str, user_id: str, question: str, mode: str,
                    propose_issue: bool = False) -> None:
    # Someone is waiting for this one: interactive priority at the model (no background()).
    await runner.execute(ctx["graphs"], ctx["checkpointer"], run_id=run_id, project_id=project_id,
                         user_id=user_id, question=question, mode=mode, propose_issue=propose_issue)


async def debug_resume(ctx: dict, run_id: str, project_id: str, user_id: str, mode: str) -> None:
    """Continue a run that paused for approval, after the decision."""
    await runner.execute(ctx["graphs"], ctx["checkpointer"], run_id=run_id, project_id=project_id,
                         user_id=user_id, question="", mode=mode, resume=True)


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


async def fix_draft(ctx: dict, action_id: str) -> None:
    # Someone is waiting for the draft: interactive priority at the model.
    await fixes.draft(action_id)


async def fix_open_pr(ctx: dict, action_id: str) -> None:
    await fixes.open_pr(action_id)


async def fix_watch(ctx: dict) -> None:
    await fixes.watch()


async def team_agent(ctx: dict, message_id: str) -> None:
    # Someone is waiting in the chat: interactive priority at the model.
    await team_agent_service.respond(message_id)


async def daily_digest(ctx: dict) -> None:
    from app.notifications.daily import send_daily

    await send_daily()


async def task_reminders(ctx: dict) -> None:
    await team_tasks.remind_due()


async def regression_check(ctx: dict) -> None:
    await regressions.check()


async def retention(ctx: dict) -> None:
    await run_retention(ctx["checkpointer"])


async def sync_due_connectors(ctx: dict) -> None:
    await connector_sync.queue_due()


class WorkerSettings:
    redis_settings = jobs.redis_settings()
    functions = [
        # Retried if the worker stops mid-run; the graph resumes from its checkpoint.
        func(debug_run, timeout=HOUR, max_tries=3),
        func(debug_resume, timeout=HOUR, max_tries=3),
        func(fix_draft, timeout=HOUR, max_tries=2),
        func(fix_open_pr, timeout=600, max_tries=1),
        func(team_agent, timeout=900, max_tries=1),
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
        # Fix pull requests: checks, merge, deploy.
        cron(fix_watch, minute=set(range(60)), run_at_startup=True, timeout=300),
        # Deployed fixes whose error shows up again in CI.
        cron(regression_check, minute=set(range(5, 60, 10)), timeout=300),
        # Tasks due today or overdue: a reminder each morning (UTC).
        cron(task_reminders, hour=8, minute=0, timeout=300),
        cron(daily_digest, hour=8, minute=10, timeout=900),
    ]
    on_startup = startup
    on_shutdown = shutdown
    # One local model serves every job; more at once only makes each slower.
    max_jobs = settings.WORKER_MAX_JOBS
    # Results aren't read back, and keeping them would block re-running a job with the same id.
    keep_result = 0
    # The API reports the worker as down once this key expires.
    health_check_interval = 10
