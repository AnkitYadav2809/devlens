import pytest

from app.ai import graph


EVIDENCE = [{"document_id": "d1", "chunk_id": "c1", "content": "Pool exhausted: max 10 connections reached"}]


def _report(refs):
    return {
        "summary": "s",
        "likely_causes": [{"cause": "pool", "confidence": 0.8, "explanation": "e", "evidence": refs}],
        "suggested_fixes": [],
        "verification_steps": [],
        "limitations": [],
    }


@pytest.fixture(autouse=True)
def no_pii_scan(monkeypatch):
    # Keep unit tests independent of the spaCy model.
    monkeypatch.setattr(graph, "sanitize", lambda t: type("R", (), {"text": t})())


async def test_verify_repoints_a_real_quote_cited_to_the_wrong_passage():
    evidence = EVIDENCE + [{"document_id": "d2", "chunk_id": "c2", "content": "# Keyed by account, not by IP."}]
    refs = [{"document_id": "d1", "chunk_id": "c1", "excerpt": '"Keyed by account, not by IP."'}]
    out = await graph.verify_findings({"evidence": evidence, "report": _report(refs)})
    [cause] = out["report"]["likely_causes"]
    assert (cause["evidence"][0]["document_id"], cause["evidence"][0]["chunk_id"]) == ("d2", "c2")


async def test_verify_keeps_supported_cause():
    refs = [{"document_id": "d1", "chunk_id": "c1", "excerpt": "max 10 connections"}]
    out = await graph.verify_findings({"evidence": EVIDENCE, "report": _report(refs)})
    assert len(out["report"]["likely_causes"]) == 1


@pytest.mark.parametrize("refs", [
    [],
    [{"document_id": "d2", "chunk_id": "c9", "excerpt": "a quote from nowhere"}],
    [{"document_id": "d1", "chunk_id": "c1", "excerpt": "fabricated quote"}],
    [{"document_id": "d1", "chunk_id": "c1", "excerpt": "Pool"}],  # too short to prove anything
    # One good citation doesn't excuse a bad one.
    [{"document_id": "d1", "chunk_id": "c1", "excerpt": "max 10 connections"},
     {"document_id": "d1", "chunk_id": "c1", "excerpt": "fabricated quote"}],
])
async def test_verify_drops_unsupported_cause(refs):
    out = await graph.verify_findings({"evidence": EVIDENCE, "report": _report(refs)})
    assert out["report"]["likely_causes"] == []


def test_route_retries_then_gives_up():
    empty = {"report": None, "error": None}
    assert graph.route_result({**empty, "retrieval_attempts": 1}) == "retrieve_evidence"
    assert graph.route_result({**empty, "retrieval_attempts": 2}) == "insufficient_evidence"


def test_route_model_error_does_not_retry_retrieval():
    state = {"report": None, "error": "model_error", "retrieval_attempts": 1}
    assert graph.route_result(state) == "model_failure"


async def test_sanitize_input_rejects_raw_secret():
    with pytest.raises(ValueError):
        await graph.sanitize_input({"question": "why does AKIAABCDEFGHIJKLMNOP fail"})


def _judge(monkeypatch, outcome):
    async def fake(inputs):
        assert inputs["question"] == "q"
        if isinstance(outcome, Exception):
            raise outcome
        return graph.ClaimJudgment(supported=outcome, reason="r")
    monkeypatch.setattr(graph, "claim_check_chain", type("C", (), {"ainvoke": staticmethod(fake)})())


SUPPORTED_REFS = [{"document_id": "d1", "chunk_id": "c1", "excerpt": "max 10 connections"}]


async def test_verify_claims_keeps_supported_cause(monkeypatch):
    _judge(monkeypatch, True)
    out = await graph.verify_claims({"question": "q", "evidence": EVIDENCE, "report": _report(SUPPORTED_REFS)})
    assert [c["claim_check"] for c in out["report"]["likely_causes"]] == ["supported"]
    assert out["report"]["limitations"] == []


async def test_verify_claims_drops_unsupported_cause(monkeypatch):
    _judge(monkeypatch, False)
    out = await graph.verify_claims({"question": "q", "evidence": EVIDENCE, "report": _report(SUPPORTED_REFS)})
    assert out["report"]["likely_causes"] == []
    assert "removed" in out["report"]["limitations"][0]


async def test_verify_claims_flags_cause_when_judge_fails(monkeypatch):
    _judge(monkeypatch, RuntimeError("model down"))
    out = await graph.verify_claims({"question": "q", "evidence": EVIDENCE, "report": _report(SUPPORTED_REFS)})
    assert [c["claim_check"] for c in out["report"]["likely_causes"]] == ["unchecked"]
    assert "could not be checked" in out["report"]["limitations"][0]


async def test_analyze_issue_sanitizes_model_output_before_state(monkeypatch):
    calls = []
    monkeypatch.setattr(graph, "sanitize", lambda t: calls.append(t) or type("R", (), {"text": "<X>"})())

    async def fake(_question, _evidence):
        return graph.DebuggingReport(**_report(SUPPORTED_REFS))
    monkeypatch.setattr(graph, "_write_report", fake)

    out = await graph.analyze_issue({"question": "q", "evidence": EVIDENCE})
    assert out["report"]["summary"] == "<X>"
    assert "max 10 connections" in calls


def test_evidence_is_trimmed_to_fit_context(monkeypatch):
    from app.knowledge import retrieval

    monkeypatch.setattr(retrieval.settings, "OLLAMA_NUM_CTX", 4096)
    monkeypatch.setattr(retrieval.settings, "EVIDENCE_TOKEN_BUDGET", 100_000)
    budget = (4096 - retrieval.PROMPT_RESERVE_TOKENS) * retrieval.CHARS_PER_TOKEN
    chunk = {"document_id": "d", "chunk_id": "c", "content": "x" * 1200}
    kept = retrieval.fit_to_context("q" * 100, [chunk] * 20)
    assert 0 < len(kept) < 20
    assert sum(len(e["content"]) + retrieval.EVIDENCE_HEADER_CHARS for e in kept) + 100 <= budget
    assert retrieval.fit_to_context("q" * budget, [chunk]) == []


CHAT_EVIDENCE = [
    {"document_id": "d", "chunk_id": "c", "content": "<PERSON_1>: Checkout API returns 500 since the deploy at 14:00. "
     "Logs show: Pool exhausted: max 10 connections reached. my AWS key <AWS_ACCESS_KEY> was in that config too. "
     "No way to remove an active member from the workspace"},
]


@pytest.mark.parametrize("question, covered", [
    ("Why does checkout return 500 errors after the deploy?", True),
    ("What caused the database pool exhaustion?", True),
    ("who leaked the aws key", True),
    ("Why can't we remove an active member from the workspace?", True),
    ("what is this project doing", True),          # too broad to judge: let the model try
    ("Why is the Kubernetes ingress returning 404 for the billing service?", False),
    ("What is our holiday leave policy?", False),
    ("Why does the iOS app crash on launch?", False),
])
def test_evidence_must_cover_specific_questions(question, covered):
    assert graph.evidence_covers_question(question, CHAT_EVIDENCE) is covered


async def test_uncovered_question_skips_the_model(monkeypatch):
    async def boom(_question, _evidence):
        raise AssertionError("model should not be called")
    monkeypatch.setattr(graph, "_write_report", boom)
    out = await graph.analyze_issue({"question": "Why is the Kubernetes ingress 404ing for billing?", "evidence": CHAT_EVIDENCE})
    assert out == {"report": None}


def test_draft_of_reads_half_written_reports():
    assert graph.draft_of("") is None
    assert graph.draft_of('```json\n{"summary": "Pool exh') == {"summary": "Pool exh", "likely_causes": []}
    draft = graph.draft_of('{"summary": "s", "likely_causes": [{"cause": "Pool size", "explanation": "Only 1')
    assert draft["likely_causes"] == [{"cause": "Pool size", "explanation": "Only 1"}]


def test_evidence_budget_caps_prompts_even_with_a_large_window(monkeypatch):
    from app.knowledge import retrieval

    monkeypatch.setattr(retrieval.settings, "OLLAMA_NUM_CTX", 32768)
    monkeypatch.setattr(retrieval.settings, "EVIDENCE_TOKEN_BUDGET", 1000)
    chunk = {"document_id": "d", "chunk_id": "c", "content": "x" * 1200}
    assert len(retrieval.fit_to_context("q", [chunk] * 20)) == 2


async def test_retry_reads_only_passages_not_tried_yet(monkeypatch):
    chunks = [{"document_id": "d", "chunk_id": f"c{i}", "content": "x"} for i in range(16)]

    async def fake(**kwargs):
        return chunks[: kwargs["limit"]]
    monkeypatch.setattr(graph, "retrieve_project_evidence", fake)
    first = await graph.retrieve_evidence({"project_id": "p", "question": "q", "retrieval_attempts": 0})
    assert [e["chunk_id"] for e in first["evidence"]] == [f"c{i}" for i in range(8)]
    second = await graph.retrieve_evidence({"project_id": "p", "question": "q", **first})
    assert [e["chunk_id"] for e in second["evidence"]] == [f"c{i}" for i in range(8, 16)]
