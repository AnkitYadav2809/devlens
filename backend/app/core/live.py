"""The live stream each browser tab keeps open: your notifications, plus the team chat of the
project you're looking at, over one connection (browsers allow only six per server on HTTP/1.1,
so a stream per feature per tab soon leaves none for ordinary requests).

Each stream starts with a `ready` event, so the browser knows it's connected and reloads what it
may have missed while it wasn't. Each also ends by itself after STREAM_MAX_SECONDS and the browser
reconnects at once: access is checked again (someone removed from a project stops getting its
chat), and a server reload or deploy never waits on streams that would otherwise stay open.
"""
import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi.responses import StreamingResponse

from app.core.rate_limit import get_redis

KEEPALIVE_SECONDS = 20
STREAM_MAX_SECONDS = 120


def sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def follow(channels: dict[str, Callable[[dict], tuple[str, object]]],
                 *, max_seconds: float = STREAM_MAX_SECONDS,
                 on_tick: Callable[[], Awaitable[None]] | None = None) -> AsyncIterator[str]:
    """Redis channel → how its messages become (event, data). on_tick runs on connect and at each keep-alive."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_seconds
    # The Redis client is shared by the whole process: close only this stream's pubsub, never the client.
    pubsub = get_redis().pubsub()
    await pubsub.subscribe(*channels)
    try:
        if on_tick:
            await on_tick()
        yield sse("ready", {})
        while (left := deadline - loop.time()) > 0:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=min(KEEPALIVE_SECONDS, left))
            if message is None:
                if on_tick:
                    await on_tick()
                yield ": keep-alive\n\n"
                continue
            raw = message["data"].decode() if isinstance(message["data"], bytes) else message["data"]
            name = message["channel"].decode() if isinstance(message["channel"], bytes) else message["channel"]
            event, data = channels[name](json.loads(raw))
            yield sse(event, data)
    finally:
        await pubsub.unsubscribe()
        await pubsub.aclose()


def stream_response(events: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(events, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
