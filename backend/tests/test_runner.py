import fakeredis
import pytest

from app.debugging import runner


@pytest.fixture
def redis(monkeypatch):
    fake = fakeredis.FakeAsyncRedis()
    monkeypatch.setattr(runner, "get_redis", lambda: fake)
    monkeypatch.setattr(runner, "READ_BLOCK_MS", 20)
    return fake


async def test_readers_get_every_event_from_the_start_until_done(redis):
    for e in ({"event": "queued"}, {"event": "status", "step": "search", "state": "active", "detail": None},
              {"event": "done", "run_id": "r1", "status": "supported", "report": {}, "mode": "quick", "steps": None}):
        await runner.publish("r1", e)
    first = [e async for e in runner.read_events("r1")]
    second = [e async for e in runner.read_events("r1")]  # a second reader, re-attaching later
    assert [e["event"] for e in first] == ["queued", "status", "done"] == [e["event"] for e in second]
    assert 0 < await redis.ttl(runner.events_key("r1")) <= runner.STREAM_TTL_SECONDS


async def test_quiet_streams_yield_keepalives(redis):
    await runner.publish("r2", {"event": "queued"})
    seen = []
    async for e in runner.read_events("r2"):
        seen.append(e)
        if len(seen) == 3:
            break
    assert seen[0] == {"event": "queued"} and seen[1] is None


async def test_an_expired_stream_falls_back_to_the_stored_result(redis, monkeypatch):
    async def stored(run_id):
        return {"event": "done", "run_id": run_id, "status": "insufficient_evidence", "report": None}

    monkeypatch.setattr(runner, "_stored_result", stored)
    events = [e async for e in runner.read_events("gone")]
    assert events == [{"event": "done", "run_id": "gone", "status": "insufficient_evidence", "report": None}]


class _Snapshot:
    def __init__(self, next_, values):
        self.next, self.values = next_, values


class _Graph:
    def __init__(self, pending=()):
        self.pending, self.started_with = pending, "unset"

    async def aget_state(self, config):
        return _Snapshot(self.pending, {"question": "q"} if self.pending else {})

    async def astream(self, start, config, stream_mode):
        self.started_with = start
        yield "custom", {"event": "status", "step": "analyze", "state": "done", "detail": None}
        yield "values", {"status": "supported", "report": {"summary": "s"}}


class _Saver:
    deleted = None

    async def adelete_thread(self, thread_id):
        self.deleted = thread_id


async def test_a_fresh_run_starts_from_the_question_and_a_cut_off_one_resumes():
    events = []

    async def collect(e):
        events.append(e)

    fresh, saver = _Graph(), _Saver()
    result = await runner.run_graph(fresh, saver, project_id="p", user_id="u", run_id="r", question="why?",
                                    on_event=collect)
    assert fresh.started_with["question"] == "why?" and result["status"] == "supported"
    assert events[0]["step"] == "analyze" and saver.deleted == "r"

    resumed = _Graph(pending=("verify_claims",))
    await runner.run_graph(resumed, _Saver(), project_id="p", user_id="u", run_id="r", question="why?")
    assert resumed.started_with is None  # carry on from the checkpoint, don't start over


async def test_the_worker_job_always_ends_with_done_or_error(redis, monkeypatch):
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def scalar(self, *a):
            return "running"

    monkeypatch.setattr(runner, "SessionLocal", Session)

    class Broken(_Graph):
        async def astream(self, start, config, stream_mode):
            raise RuntimeError("model exploded")
            yield  # pragma: no cover

    async def no_mark(*a, **k):
        raise RuntimeError("model exploded")

    monkeypatch.setattr(runner, "run_graph", no_mark)
    await runner.execute({"quick": Broken()}, _Saver(), run_id="r3", project_id="p", user_id="u", question="q", mode="quick")
    events = [e async for e in runner.read_events("r3")]
    assert events[-1]["event"] == "error" and "exploded" not in events[-1]["detail"]
