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


class _ClaimSession:
    """Stands in for the database: the first conditional update claims the run, later ones don't."""

    claimed = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, statement):
        type(self).claimed += 1

        class Result:
            rowcount = 1 if type(self).claimed == 1 else 0

        return Result()

    async def commit(self):
        pass


async def test_a_failed_run_resumes_once_and_its_old_error_stream_is_cleared(redis, monkeypatch):
    _ClaimSession.claimed = 0
    monkeypatch.setattr(runner, "SessionLocal", _ClaimSession)
    await runner.publish("r4", {"event": "error", "detail": "The model took too long."})

    graph = _Graph(pending=("analyze",))
    assert await runner.reopen(graph, "r4") is None
    assert not await redis.exists(runner.events_key("r4"))  # readers won't stop at the old error
    # A second Resume (another tab, a double click) doesn't start it twice.
    assert "Only a failed" in await runner.reopen(graph, "r4")


async def test_a_run_without_a_checkpoint_cannot_be_resumed(redis, monkeypatch):
    _ClaimSession.claimed = 0
    monkeypatch.setattr(runner, "SessionLocal", _ClaimSession)
    await runner.publish("r5", {"event": "error", "detail": "x"})
    assert "Ask the question again" in await runner.reopen(_Graph(), "r5")
    assert _ClaimSession.claimed == 0  # the run's status is left alone
    assert await redis.exists(runner.events_key("r5"))


async def test_resumable_ids_skips_the_query_when_there_is_nothing_to_ask():
    assert await runner.resumable_ids([]) == set()


class _Saved:
    def __init__(self, next_, values, checkpoint_id):
        self.next, self.values = next_, values
        self.config = {"configurable": {"thread_id": "r", "checkpoint_id": checkpoint_id}}


class _FailedModelGraph(_Graph):
    """Ended because the analysis timed out: finished, status error, history newest first."""

    async def aget_state(self, config):
        return _Snapshot((), {"status": "error", "error": "model_error"})

    async def aget_state_history(self, config):
        for saved in (
            _Saved((), {"status": "error", "error": "model_error"}, "c5"),
            _Saved(("model_failure",), {"error": "model_error"}, "c4"),
            _Saved(("verify_findings",), {"error": "model_error"}, "c3"),
            _Saved(("analyze_issue",), {"evidence": ["e"]}, "c2"),  # just before the failed call
            _Saved(("retrieve_evidence",), {}, "c1"),
        ):
            yield saved


async def test_a_run_whose_model_call_failed_resumes_just_before_that_step():
    config, saved = await runner.resume_point(_FailedModelGraph(), "r")
    assert config["configurable"]["checkpoint_id"] == "c2" and saved.next == ("analyze_issue",)


async def test_a_model_failure_keeps_its_checkpoints_and_the_rerun_starts_from_there():
    class Rerun(_FailedModelGraph):
        async def astream(self, start, config, stream_mode):
            self.started_with, self.config = start, config
            yield "values", {"status": "error", "report": None}

    graph, saver = Rerun(), _Saver()
    result = await runner.run_graph(graph, saver, project_id="p", user_id="u", run_id="r", question="q")
    assert graph.started_with is None and graph.config["configurable"]["checkpoint_id"] == "c2"
    assert result["status"] == "error" and saver.deleted is None  # still resumable


async def test_a_finished_run_has_no_resume_point():
    class Finished(_Graph):
        async def aget_state(self, config):
            return _Snapshot((), {"status": "supported"})

    assert await runner.resume_point(Finished(), "r") is None
