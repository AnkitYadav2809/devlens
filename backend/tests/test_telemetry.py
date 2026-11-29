import json
import logging

import httpx
from fastapi import FastAPI

from app.core import telemetry


def _app():
    app = FastAPI()
    app.add_middleware(telemetry.RequestContextMiddleware)

    @app.get("/ping")
    async def ping():
        return {"id": telemetry.request_id.get()}

    return app


async def test_every_response_has_a_request_id_that_logs_share():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t") as c:
        res = await c.get("/ping")
    rid = res.headers["x-request-id"]
    assert len(rid) == 32 and res.json()["id"] == rid


async def test_a_safe_incoming_id_is_kept_and_an_unsafe_one_replaced():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t") as c:
        kept = await c.get("/ping", headers={"X-Request-ID": "proxy-abc-12345"})
        replaced = await c.get("/ping", headers={"X-Request-ID": "bad id\nInjected: yes"})
    assert kept.headers["x-request-id"] == "proxy-abc-12345"
    assert replaced.headers["x-request-id"] != "bad id\nInjected: yes" and "\n" not in replaced.headers["x-request-id"]


def test_json_logs_carry_request_id_and_never_exception_messages():
    record = logging.LogRecord("devlens", logging.ERROR, __file__, 1, "Analysis failed: %s", ("timeout",), None)
    try:
        raise ValueError("secret user text")
    except ValueError:
        import sys

        record.exc_info = sys.exc_info()
    token = telemetry.request_id.set("req-12345678")
    try:
        telemetry._ContextFilter().filter(record)
    finally:
        telemetry.request_id.reset(token)
    entry = json.loads(telemetry.JsonFormatter().format(record))
    assert entry["message"] == "Analysis failed: timeout" and entry["request_id"] == "req-12345678"
    assert entry["exception"] == "ValueError" and "secret user text" not in json.dumps(entry)


async def test_nodes_run_unchanged_when_tracing_is_off():
    async def node(state):
        return {"seen": state["x"]}

    assert await telemetry.traced_node("n", node)({"x": 1}) == {"seen": 1}
    telemetry.record_model_call(feature="f", model="m", status="ok", latency_ms=1, prompt_tokens=1, completion_tokens=1)
