import asyncio

import fakeredis
import pytest

from app.ai import gateway, llm


@pytest.fixture
def redis(monkeypatch):
    fake = fakeredis.FakeAsyncRedis()
    monkeypatch.setattr(gateway, "get_redis", lambda: fake)
    monkeypatch.setattr(gateway.settings, "MODEL_CONCURRENCY", 1)
    monkeypatch.setattr(gateway, "POLL_SECONDS", 0.01)
    return fake


async def test_one_call_at_a_time_across_callers(redis):
    order = []

    async def call(name):
        async with gateway.model_slot():
            order.append(f"{name}+")
            await asyncio.sleep(0.05)
            order.append(f"{name}-")

    await asyncio.gather(call("a"), call("b"))
    assert order in (["a+", "a-", "b+", "b-"], ["b+", "b-", "a+", "a-"])
    assert await redis.zcard(gateway.SLOTS_KEY) == 0


async def test_background_work_waits_for_interactive_requests(redis):
    order = []
    hold = asyncio.Event()

    async def first():
        async with gateway.model_slot():
            await hold.wait()

    async def interactive():
        async with gateway.model_slot():
            order.append("interactive")

    async def background():
        with gateway.background():
            async with gateway.model_slot():
                order.append("background")

    holder = asyncio.create_task(first())
    await asyncio.sleep(0.02)
    bg = asyncio.create_task(background())
    await asyncio.sleep(0.02)
    it = asyncio.create_task(interactive())
    await asyncio.sleep(0.05)
    hold.set()
    await asyncio.gather(holder, bg, it)
    assert order == ["interactive", "background"]


async def test_waiting_is_announced_once_and_bounded(redis, monkeypatch):
    monkeypatch.setattr(gateway.settings, "MODEL_QUEUE_TIMEOUT_SECONDS", 0.1)
    notices = []
    async with gateway.model_slot():
        with gateway.on_wait(lambda: notices.append(1)):
            with pytest.raises(gateway.ModelBusy):
                async with gateway.model_slot():
                    pass
    assert notices == [1]


async def test_without_redis_calls_go_ahead(monkeypatch):
    class Down:
        async def eval(self, *a):
            raise ConnectionError("down")

    monkeypatch.setattr(gateway, "get_redis", lambda: Down())
    monkeypatch.setattr(gateway.settings, "MODEL_CONCURRENCY", 1)
    async with gateway.model_slot():
        pass


def test_what_counts_as_worth_retrying():
    class ResponseError(Exception):
        def __init__(self, status_code):
            self.status_code = status_code

    assert gateway.retryable(ConnectionError())
    assert gateway.retryable(ResponseError(503))
    assert not gateway.retryable(ResponseError(400))
    assert not gateway.retryable(ValueError())


async def test_failures_before_any_output_are_retried(redis, monkeypatch):
    attempts = []

    async def flaky(self, *a, **k):
        attempts.append(1)
        if len(attempts) < 3:
            raise ConnectionError("Ollama restarting")
        return "ok"

    async def no_wait(attempt):
        return None

    monkeypatch.setattr(llm.ChatOllama, "_agenerate", flaky)
    monkeypatch.setattr(llm, "backoff", no_wait)
    monkeypatch.setattr(llm.settings, "MODEL_RETRIES", 2)
    model = llm.GatedChatOllama(model="m")
    assert await model._agenerate([]) == "ok" and len(attempts) == 3


async def test_a_half_streamed_answer_is_never_restarted(redis, monkeypatch):
    async def breaks_midway(self, *a, **k):
        yield "first"
        raise ConnectionError("dropped")

    monkeypatch.setattr(llm.ChatOllama, "_astream", breaks_midway)
    got = []
    with pytest.raises(ConnectionError):
        async for chunk in llm.GatedChatOllama(model="m")._astream([]):
            got.append(chunk)
    assert got == ["first"]


def test_each_kind_of_call_can_use_its_own_model(monkeypatch):
    monkeypatch.setattr(llm.settings, "OLLAMA_MODEL", "qwen2.5:3b")
    monkeypatch.setattr(llm.settings, "OLLAMA_MODEL_PLAN", "qwen2.5:1.5b")
    assert llm.model_name("plan") == "qwen2.5:1.5b"
    assert llm.model_name("analysis") == "qwen2.5:3b"
