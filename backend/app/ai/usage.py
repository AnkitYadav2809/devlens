"""Records tokens and timing for every model call, never content.

Callers declare what a call is for with `usage_scope(project_id=..., user_id=..., feature=...)`;
the scope is a context variable, so it follows the request through LangGraph nodes and
threads without being passed around. Calls outside any scope (tests, scripts) aren't recorded.
"""
import asyncio
import logging
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import LLMResult

from app.core.telemetry import record_model_call
from app.db.models import ModelUsage
from app.db.session import SessionLocal

logger = logging.getLogger("devlens")

_scope: ContextVar[dict[str, Any] | None] = ContextVar("usage_scope", default=None)

# Ollama doesn't report embedding token counts; ~4 characters per token is the usual estimate.
CHARS_PER_TOKEN_ESTIMATE = 4


def model_key(name: str | None) -> str:
    """Ollama treats "llama3" and "llama3:latest" as one model; record one spelling so prices match."""
    if not name:
        return "unknown"
    return name if ":" in name else f"{name}:latest"


@contextmanager
def usage_scope(**fields):
    token = _scope.set({**(_scope.get() or {}), **fields})
    try:
        yield
    finally:
        _scope.reset(token)


async def _record(scope: dict[str, Any], **row) -> None:
    record_model_call(
        feature=scope.get("feature", "unknown"), model=row["model"], status=row["status"],
        latency_ms=row["latency_ms"], prompt_tokens=row["prompt_tokens"], completion_tokens=row["completion_tokens"],
    )
    if not scope.get("project_id"):
        return
    try:
        async with SessionLocal() as session:
            session.add(ModelUsage(
                project_id=scope["project_id"],
                user_id=scope.get("user_id"),
                feature=scope.get("feature", "unknown"),
                ref_id=scope.get("ref_id"),
                **row,
            ))
            await session.commit()
    except Exception as exc:
        # Usage tracking must never break the request it describes.
        logger.warning("Usage not recorded: %s", type(exc).__name__)


def _usage_of(response: LLMResult) -> tuple[int, int]:
    for generations in response.generations:
        for g in generations:
            meta = getattr(getattr(g, "message", None), "usage_metadata", None)
            if meta:
                return meta.get("input_tokens", 0), meta.get("output_tokens", 0)
    return 0, 0


class UsageCallback(AsyncCallbackHandler):
    """Attached to the chat model, so every call is measured wherever it's made."""

    def __init__(self) -> None:
        self._started: dict[UUID, tuple[float, str, dict[str, Any]]] = {}

    async def on_chat_model_start(self, serialized, messages, *, run_id: UUID, **kwargs) -> None:
        model = model_key(
            (kwargs.get("metadata") or {}).get("ls_model_name") or (kwargs.get("invocation_params") or {}).get("model")
        )
        # Capture the scope now: it's the caller's context, which on_llm_end may not run in.
        self._started[run_id] = (time.monotonic(), model, dict(_scope.get() or {}))

    async def _finish(self, run_id: UUID, status: str, tokens: tuple[int, int]) -> None:
        started = self._started.pop(run_id, None)
        if started is None:
            return
        began, model, scope = started
        await _record(
            scope,
            model=model,
            prompt_tokens=tokens[0],
            completion_tokens=tokens[1],
            latency_ms=round((time.monotonic() - began) * 1000),
            status=status,
            estimated=False,
        )

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs) -> None:
        await self._finish(run_id, "ok", _usage_of(response))

    async def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs) -> None:
        timed_out = isinstance(error, (TimeoutError, asyncio.CancelledError))
        await self._finish(run_id, "timeout" if timed_out else "error", (0, 0))


async def record_embedding(*, model: str, texts: list[str], latency_ms: int, ok: bool) -> None:
    chars = sum(len(t) for t in texts)
    await _record(
        dict(_scope.get() or {}, feature="embedding"),
        model=model_key(model),
        prompt_tokens=math.ceil(chars / CHARS_PER_TOKEN_ESTIMATE),
        completion_tokens=0,
        latency_ms=latency_ms,
        status="ok" if ok else "error",
        estimated=True,
    )
