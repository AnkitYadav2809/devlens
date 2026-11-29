"""One door to the local model, shared by the API and the worker.

On a CPU the model does one thing at a time well; two at once means both crawl and both time
out. So every chat-model call takes a slot first (MODEL_CONCURRENCY of them, matching Ollama's
OLLAMA_NUM_PARALLEL), counted in Redis so the API and the worker see the same slots:

- Interactive calls (someone waiting: chat, debug, investigate) go first. While one is waiting,
  background calls (digests, timelines, postmortem drafts, evaluations) don't take a free slot.
- Waiting for a slot doesn't count against MODEL_TIMEOUT_SECONDS: that bounds the generation
  only. MODEL_QUEUE_TIMEOUT_SECONDS bounds the wait.
- Slots are leases that expire, so a crashed process can't hold one forever.
- Connection failures and Ollama server errors are retried (with jitter) when nothing has been
  generated yet; a half-streamed answer is never restarted.
- If Redis is unreachable the call goes ahead without a slot: the model working slowly beats
  not working.

Embeddings don't take slots: they're short, and Ollama runs them on a separate model.
"""
import asyncio
import logging
import random
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.rate_limit import get_redis

logger = logging.getLogger("devlens")

SLOTS_KEY = "devlens:model:slots"
WAITING_KEY = "devlens:model:waiting"
# An interactive waiter's mark lapses this long after its process stops refreshing it.
WAITING_TTL_SECONDS = 60
POLL_SECONDS = 0.25

_priority: ContextVar[str] = ContextVar("model_priority", default="interactive")
_on_wait: ContextVar[Callable[[], None] | None] = ContextVar("model_on_wait", default=None)

# Expired leases go; background callers yield to waiting interactive ones; then a slot if free.
# Redis's clock, so every process agrees on when a lease expires.
_ACQUIRE = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, now)
if ARGV[3] == 'background' and tonumber(redis.call('GET', KEYS[2]) or '0') > 0 then
    return 0
end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
    return 0
end
redis.call('ZADD', KEYS[1], now + tonumber(ARGV[2]), ARGV[4])
return 1
"""


class ModelBusy(TimeoutError):
    """Waited MODEL_QUEUE_TIMEOUT_SECONDS without getting a turn."""


@contextmanager
def background():
    """Calls made inside wait for interactive ones (used by the worker's jobs)."""
    token = _priority.set("background")
    try:
        yield
    finally:
        _priority.reset(token)


@contextmanager
def on_wait(callback: Callable[[], None]):
    """Call `callback` once if a model call inside has to queue (to tell the person why)."""
    token = _on_wait.set(callback)
    try:
        yield
    finally:
        _on_wait.reset(token)


@asynccontextmanager
async def model_slot():
    if settings.MODEL_CONCURRENCY <= 0:
        yield
        return
    redis = get_redis()
    holder = uuid.uuid4().hex
    priority = _priority.get()
    lease_ms = int((settings.MODEL_TIMEOUT_SECONDS + 60) * 1000)
    deadline = time.monotonic() + settings.MODEL_QUEUE_TIMEOUT_SECONDS
    waiting = notified = False
    acquired = False
    try:
        while True:
            try:
                acquired = bool(await redis.eval(
                    _ACQUIRE, 2, SLOTS_KEY, WAITING_KEY, settings.MODEL_CONCURRENCY, lease_ms, priority, holder,
                ))
            except (RedisError, OSError) as exc:
                logger.warning("Model queue unavailable (%s); calling the model without a slot", type(exc).__name__)
                break
            if acquired:
                break
            if priority == "interactive":
                try:
                    if not waiting:
                        await redis.incr(WAITING_KEY)
                        waiting = True
                    await redis.expire(WAITING_KEY, WAITING_TTL_SECONDS)
                except (RedisError, OSError):
                    pass
            if not notified and (callback := _on_wait.get()):
                notified = True
                callback()
            if time.monotonic() > deadline:
                raise ModelBusy("Waited too long for the model")
            await asyncio.sleep(POLL_SECONDS + random.random() * POLL_SECONDS)
    finally:
        if waiting:
            try:
                await redis.decr(WAITING_KEY)
            except (RedisError, OSError):
                pass
    try:
        yield
    finally:
        if acquired:
            try:
                await redis.zrem(SLOTS_KEY, holder)
            except (RedisError, OSError):
                pass  # the lease expires by itself


def retryable(exc: BaseException) -> bool:
    """Failures worth another try: Ollama unreachable, restarting, or loading the model."""
    if isinstance(exc, ConnectionError):
        return True
    try:
        import httpx

        if isinstance(exc, httpx.TransportError):
            return True
    except ImportError:
        pass
    status = getattr(exc, "status_code", None)
    return type(exc).__name__ == "ResponseError" and isinstance(status, int) and status >= 500


async def backoff(attempt: int) -> None:
    await asyncio.sleep(min(8.0, 2 ** attempt) * (0.5 + random.random()))
