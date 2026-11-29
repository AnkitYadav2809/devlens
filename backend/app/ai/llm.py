import asyncio
import time
from functools import lru_cache
from typing import Literal

from langchain_ollama import ChatOllama, OllamaEmbeddings

from app.ai.gateway import backoff, model_slot, retryable
from app.ai.usage import UsageCallback, record_embedding
from app.core.config import settings

_usage = UsageCallback()

# What each model call is for. Each can use its own model (OLLAMA_MODEL_<TASK>); all default
# to OLLAMA_MODEL. E.g. a small fast model to plan the agent's next step, a larger one to write
# the analysis, a code model for chat.
Task = Literal["chat", "analysis", "claim", "plan", "extract"]


class GatedChatOllama(ChatOllama):
    """ChatOllama that takes a turn at the shared model first, retries failures that happen
    before any output, and bounds the generation (not the wait) by MODEL_TIMEOUT_SECONDS."""

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        async with model_slot():
            async with asyncio.timeout(settings.MODEL_TIMEOUT_SECONDS):
                for attempt in range(settings.MODEL_RETRIES + 1):
                    try:
                        return await super(GatedChatOllama, self)._agenerate(
                            messages, stop=stop, run_manager=run_manager, **kwargs)
                    except Exception as exc:
                        if attempt >= settings.MODEL_RETRIES or not retryable(exc):
                            raise
                        await backoff(attempt)

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        async with model_slot():
            async with asyncio.timeout(settings.MODEL_TIMEOUT_SECONDS):
                for attempt in range(settings.MODEL_RETRIES + 1):
                    started = False
                    try:
                        async for chunk in super(GatedChatOllama, self)._astream(
                                messages, stop=stop, run_manager=run_manager, **kwargs):
                            started = True
                            yield chunk
                        return
                    except Exception as exc:
                        # Never restart an answer that's already being shown.
                        if started or attempt >= settings.MODEL_RETRIES or not retryable(exc):
                            raise
                        await backoff(attempt)


def model_name(task: Task) -> str:
    return getattr(settings, f"OLLAMA_MODEL_{task.upper()}", "") or settings.OLLAMA_MODEL


@lru_cache(maxsize=16)
def chat_model(model: str, json: bool = False) -> ChatOllama:
    """A chat model by name. `json` constrains it to valid JSON: small models otherwise tend to
    echo a JSON schema back instead of filling it in."""
    return GatedChatOllama(
        model=model,
        base_url=settings.OLLAMA_BASE_URL,
        temperature=0,
        num_ctx=settings.OLLAMA_NUM_CTX,
        callbacks=[_usage],
        **({"format": "json"} if json else {}),
    )


def json_chat_model(model: str) -> ChatOllama:
    return chat_model(model, json=True)


def model_for(task: Task, *, json: bool = False) -> ChatOllama:
    return chat_model(model_name(task), json)


llm = chat_model(settings.OLLAMA_MODEL)
json_llm = json_chat_model(settings.OLLAMA_MODEL)

_embeddings = OllamaEmbeddings(
    model=settings.OLLAMA_EMBED_MODEL,
    base_url=settings.OLLAMA_BASE_URL,
)


class _MeasuredEmbeddings:
    """OllamaEmbeddings with usage recording; it takes no callbacks of its own."""

    async def _measure(self, texts: list[str], call):
        began = time.monotonic()
        ok = False
        try:
            result = await call
            ok = True
            return result
        finally:
            await record_embedding(
                model=settings.OLLAMA_EMBED_MODEL,
                texts=texts,
                latency_ms=round((time.monotonic() - began) * 1000),
                ok=ok,
            )

    async def aembed_query(self, text: str) -> list[float]:
        return await self._measure([text], _embeddings.aembed_query(text))

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._measure(texts, _embeddings.aembed_documents(texts))


embeddings = _MeasuredEmbeddings()
