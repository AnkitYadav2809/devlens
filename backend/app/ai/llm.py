import time
from functools import lru_cache

from langchain_ollama import ChatOllama, OllamaEmbeddings

from app.ai.usage import UsageCallback, record_embedding
from app.core.config import settings

_usage = UsageCallback()


@lru_cache(maxsize=8)
def chat_model(model: str) -> ChatOllama:
    """A chat model by name; evaluations compare several, everything else uses the default."""
    return ChatOllama(
        model=model,
        base_url=settings.OLLAMA_BASE_URL,
        temperature=0,
        num_ctx=settings.OLLAMA_NUM_CTX,
        callbacks=[_usage],
    )


llm = chat_model(settings.OLLAMA_MODEL)


@lru_cache(maxsize=4)
def json_chat_model(model: str) -> ChatOllama:
    """The same model constrained to valid JSON. Small models otherwise tend to echo a JSON
    schema back instead of filling it in."""
    return ChatOllama(
        model=model,
        base_url=settings.OLLAMA_BASE_URL,
        temperature=0,
        num_ctx=settings.OLLAMA_NUM_CTX,
        format="json",
        callbacks=[_usage],
    )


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
