"""Background jobs, queued in Redis and run by the worker process (app/worker.py).

Jobs outlive the API: a restart or deploy doesn't lose them, and a job that was running
when the worker stopped is picked up again when it restarts.
"""
from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.constants import default_queue_name, health_check_key_suffix

from app.core.config import settings

HEALTH_KEY = default_queue_name + health_check_key_suffix
_pool: ArqRedis | None = None


def redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(settings.REDIS_URL)


async def _get_pool() -> ArqRedis:
    global _pool
    if _pool is None:
        _pool = await create_pool(redis_settings())
    return _pool


async def enqueue(function: str, *args, job_id: str | None = None, **kwargs) -> bool:
    """Queue a job. With job_id, False means that job is already queued or running."""
    job = await (await _get_pool()).enqueue_job(function, *args, _job_id=job_id, **kwargs)
    return job is not None


async def worker_alive() -> bool:
    """The worker refreshes its health key every few seconds; it expires soon after the worker stops."""
    return bool(await (await _get_pool()).exists(HEALTH_KEY))


async def close() -> None:
    global _pool
    if _pool is not None:
        await _pool.aclose()
        _pool = None
