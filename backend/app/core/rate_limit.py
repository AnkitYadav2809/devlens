import logging
import uuid
from functools import lru_cache

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings

logger = logging.getLogger("devlens")

WINDOW_MS = 60_000

# Sliding window in one atomic step, timed by the Redis clock so every worker agrees.
# Returns 1 if the hit is allowed, 0 if the limit is already reached.
# replicate_commands() lets Redis < 7 accept writes after TIME; Redis 7+ always behaves this way.
_SLIDING_WINDOW = """
if redis.replicate_commands then redis.replicate_commands() end
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local window = tonumber(ARGV[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, now - window)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then
    return 0
end
redis.call('ZADD', KEYS[1], now, ARGV[3])
redis.call('PEXPIRE', KEYS[1], window)
return 1
"""


@lru_cache(maxsize=1)
def get_redis() -> Redis:
    # RESP2 works on every Redis version; RESP3 (the client default) needs Redis 6+.
    return Redis.from_url(settings.REDIS_URL, protocol=2)


async def check_rate_limit(key: str, *, limit: int | None = None) -> None:
    limit = settings.RATE_LIMIT_PER_MINUTE if limit is None else limit
    try:
        allowed = await get_redis().eval(
            _SLIDING_WINDOW, 1, f"ratelimit:{key}", WINDOW_MS, limit, uuid.uuid4().hex
        )
    except RedisError as exc:
        # Fail closed: an unavailable limiter must not silently disable brute-force protection.
        logger.error("Rate limiter unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Service temporarily unavailable")
    if not allowed:
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
