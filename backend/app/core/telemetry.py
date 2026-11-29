"""Logs, request ids, traces and metrics. Never content: no questions, answers, documents or tokens.

- Logs: plain text for development, one JSON object per line (LOG_FORMAT=json) for production,
  each with the request id, and the trace id when tracing is on.
- Request ids: every response carries X-Request-ID (taken from the proxy if it sent a safe one),
  and every log line written while handling it includes the same id.
- Traces and metrics: OpenTelemetry over OTLP/HTTP, on only when OTEL_EXPORTER_OTLP_ENDPOINT is
  set and the packages in requirements-observability.txt are installed. HTTP requests, SQL
  statements (text with placeholders, never parameters), outgoing HTTP calls, Redis, each
  LangGraph step, and every model call (duration, tokens, status) are recorded.
"""
import json
import logging
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from app.core.config import settings

logger = logging.getLogger("devlens")

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

_tracer = None
_model_duration = None
_model_tokens = None


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get() or "-"
        if not hasattr(record, "otelTraceID"):
            record.otelTraceID = "0"
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if getattr(record, "request_id", "-") != "-":
            entry["request_id"] = record.request_id
        if getattr(record, "otelTraceID", "0") != "0":
            entry["trace_id"] = record.otelTraceID
        for key in ("method", "path", "status", "duration_ms"):
            if hasattr(record, key):
                entry[key] = getattr(record, key)
        if record.exc_info:
            # The exception type only: messages and tracebacks can quote user content.
            entry["exception"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(entry, ensure_ascii=False)


def setup_logging() -> None:
    handler = logging.StreamHandler()
    if settings.LOG_FORMAT == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s"))
    handler.addFilter(_ContextFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(settings.LOG_LEVEL.upper())
    # Uvicorn's own access log would repeat the request line without the request id.
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("uvicorn", "uvicorn.error", "arq"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True


class RequestContextMiddleware:
    """Pure ASGI (unlike BaseHTTPMiddleware it doesn't buffer streamed answers)."""

    QUIET_PATHS = ("/health", "/ready")

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        incoming = dict(scope.get("headers") or []).get(b"x-request-id", b"").decode("latin-1")
        rid = incoming if _SAFE_ID.match(incoming) else uuid.uuid4().hex
        token = request_id.set(rid)
        began = time.monotonic()
        status = {"code": 500}

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                message.setdefault("headers", []).append((b"x-request-id", rid.encode()))
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            path = scope.get("path", "")
            if path not in self.QUIET_PATHS:
                # The path only: query strings can carry tokens (invite and reset links).
                logger.info(
                    "%s %s %s", scope.get("method"), path, status["code"],
                    extra={"method": scope.get("method"), "path": path, "status": status["code"],
                           "duration_ms": round((time.monotonic() - began) * 1000)},
                )
            request_id.reset(token)


def setup_tracing(service_name: str, *, app=None, engine=None) -> bool:
    """Turn on OpenTelemetry when it's configured and installed. Returns whether it's on."""
    global _tracer, _model_duration, _model_tokens
    if not settings.OTEL_EXPORTER_OTLP_ENDPOINT:
        return False
    try:
        from opentelemetry import metrics, trace
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.logging import LoggingInstrumentor
        from opentelemetry.instrumentation.redis import RedisInstrumentor
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        logger.warning("OTEL_EXPORTER_OTLP_ENDPOINT is set but OpenTelemetry isn't installed "
                       "(pip install -r requirements-observability.txt); tracing stays off")
        return False

    base = settings.OTEL_EXPORTER_OTLP_ENDPOINT.rstrip("/")
    resource = Resource.create({"service.name": service_name, "service.namespace": "devlens"})
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces")))
    trace.set_tracer_provider(provider)
    metrics.set_meter_provider(MeterProvider(
        resource=resource,
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=f"{base}/v1/metrics"),
                                                      export_interval_millis=15_000)],
    ))
    _tracer = trace.get_tracer("devlens")
    meter = metrics.get_meter("devlens")
    _model_duration = meter.create_histogram(
        "devlens.model.duration", unit="ms", description="Model call latency, by feature, model and status")
    _model_tokens = meter.create_counter(
        "devlens.model.tokens", unit="{token}", description="Model tokens, by feature, model and kind")

    LoggingInstrumentor().instrument(set_logging_format=False)
    HTTPXClientInstrumentor().instrument()
    RedisInstrumentor().instrument()
    if engine is not None:
        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)
    if app is not None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls="health,ready")
    logger.info("OpenTelemetry on: exporting to %s as %s", base, service_name)
    return True


@contextmanager
def span(name: str, **attributes):
    """A span when tracing is on; nothing otherwise. Attributes must never hold content."""
    if _tracer is None:
        yield None
        return
    with _tracer.start_as_current_span(name, attributes=attributes) as s:
        yield s


def traced_node(name: str, fn):
    """Wrap a LangGraph node so each step shows up as its own span."""
    async def node(state):
        with span(f"graph.{name}"):
            return await fn(state)

    node.__name__ = getattr(fn, "__name__", name)
    return node


def record_model_call(*, feature: str, model: str, status: str, latency_ms: int,
                      prompt_tokens: int, completion_tokens: int) -> None:
    if _model_duration is None:
        return
    labels = {"feature": feature, "model": model, "status": status}
    _model_duration.record(latency_ms, labels)
    _model_tokens.add(prompt_tokens, {**labels, "kind": "prompt"})
    _model_tokens.add(completion_tokens, {**labels, "kind": "completion"})
