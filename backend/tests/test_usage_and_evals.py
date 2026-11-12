import asyncio
import uuid

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from app.ai import usage
from app.evals.service import score


@pytest.fixture
def recorded(monkeypatch):
    rows = []

    async def fake_record(scope, **row):
        if scope.get("project_id"):
            rows.append({**scope, **row})
    monkeypatch.setattr(usage, "_record", fake_record)
    return rows


def _result(inp, out):
    msg = AIMessage("x", usage_metadata={"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out})
    return LLMResult(generations=[[ChatGeneration(message=msg)]])


async def test_callback_records_tokens_with_scope_from_call_start(recorded):
    cb, run = usage.UsageCallback(), uuid.uuid4()
    with usage.usage_scope(project_id="p1", user_id="u1", feature="chat"):
        await cb.on_chat_model_start({}, [[]], run_id=run, metadata={"ls_model_name": "qwen2.5:3b"})
    # The end event may arrive outside the caller's context; the scope captured at start is used.
    await cb.on_llm_end(_result(120, 30), run_id=run)
    assert recorded == [{
        "project_id": "p1", "user_id": "u1", "feature": "chat", "model": "qwen2.5:3b",
        "prompt_tokens": 120, "completion_tokens": 30, "latency_ms": recorded[0]["latency_ms"],
        "status": "ok", "estimated": False,
    }]


async def test_callback_records_timeouts_and_skips_unscoped_calls(recorded):
    cb, run, unscoped = usage.UsageCallback(), uuid.uuid4(), uuid.uuid4()
    with usage.usage_scope(project_id="p1", feature="claim_check"):
        await cb.on_chat_model_start({}, [[]], run_id=run, invocation_params={"model": "m"})
    await cb.on_chat_model_start({}, [[]], run_id=unscoped, invocation_params={"model": "m"})
    await cb.on_llm_error(asyncio.CancelledError(), run_id=run)
    await cb.on_llm_end(_result(1, 1), run_id=unscoped)
    assert [(r["feature"], r["status"]) for r in recorded] == [("claim_check", "timeout")]


async def test_nested_scopes_override_and_restore(recorded):
    with usage.usage_scope(project_id="p1", feature="debug"):
        with usage.usage_scope(feature="claim_check"):
            assert usage._scope.get()["feature"] == "claim_check"
        assert usage._scope.get() == {"project_id": "p1", "feature": "debug"}
    assert usage._scope.get() is None


async def test_embeddings_are_estimated_from_length(recorded):
    with usage.usage_scope(project_id="p1", feature="chat"):
        await usage.record_embedding(model="nomic", texts=["a" * 40, "b" * 2], latency_ms=5, ok=True)
    assert recorded[0]["feature"] == "embedding"
    assert recorded[0]["prompt_tokens"] == 11 and recorded[0]["estimated"] is True


def test_eval_score_checks_citations_keywords_and_document():
    cites = [{"document_id": "d1"}]
    full = score("The pool is exhausted after the deploy", cites, ["pool", "Deploy"], "d1")
    assert full["passed"] and full["score"] == 1
    partial = score("The pool is exhausted", cites, ["pool", "deploy"], "d2")
    assert not partial["passed"]
    assert partial["checks"]["keywords"] == {"pool": True, "deploy": False}
    assert partial["score"] == pytest.approx(2 / 4)
    uncited = score("anything", [], [], None)
    assert uncited == {"checks": {"cited": False, "keywords": {}, "expected_document": None}, "score": 0, "passed": False}


def test_model_names_include_their_tag():
    assert usage.model_key("nomic-embed-text") == "nomic-embed-text:latest"
    assert usage.model_key("qwen2.5:3b") == "qwen2.5:3b"
    assert usage.model_key(None) == "unknown"
