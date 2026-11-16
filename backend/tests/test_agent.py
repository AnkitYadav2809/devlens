import json

import pytest

from app.agent import graph as agent
from app.agent import tools
from app.ai import graph as debug_graph
from app.auth import api_tokens
from app.mcp_server import build_server, mcp_endpoint

PASSAGE = {"document_id": "d1", "chunk_id": "c1", "content": "QueuePool limit of size 10 overflow 0 reached",
           "title": "api.log", "source_type": "log"}
CODE = {"document_id": "d2", "chunk_id": "c2", "content": "return self._retry(order)  # conn is never closed",
        "title": "payment_client.py", "source_type": "code"}


@pytest.fixture(autouse=True)
def no_pii_scan(monkeypatch):
    plain = lambda t, **_: type("R", (), {"text": t})()  # noqa: E731
    monkeypatch.setattr(agent, "sanitize", plain)
    monkeypatch.setattr(debug_graph, "sanitize", plain)


@pytest.mark.parametrize("text, expected", [
    ('{"thought": "code", "tool": "search_code", "input": "PaymentClient"}', ("search_code", "PaymentClient")),
    ('Sure! {"tool": "Search Code", "input": "x"}', ("search_code", "x")),
    ('{"tool": "ci_status", "input": null}', ("ci_status", "")),
    ('{"tool": "finish"}', ("finish", "")),
])
def test_decisions_are_parsed(text, expected):
    d = agent.parse_decision(text)
    assert (d["tool"], d["input"]) == expected


@pytest.mark.parametrize("text", ['{"tool": "delete_everything"}', "no json here", "[1, 2]", '{"tool": ""}'])
def test_unusable_decisions_are_rejected(text):
    assert agent.parse_decision(text) is None


def test_every_step_gets_a_share_of_the_evidence():
    broad = [{**PASSAGE, "chunk_id": f"b{i}", "step": 1} for i in range(6)]
    targeted = [{**CODE, "step": 3}]
    chosen = agent.choose_evidence("q", broad + targeted)
    # The targeted step's find comes first, ahead of the broad search's long tail.
    assert chosen[0]["chunk_id"] == "c2"
    assert [e["chunk_id"] for e in chosen[1:3]] == ["b0", "b1"]
    assert all("step" not in e for e in chosen)


async def test_read_document_accepts_the_short_label(monkeypatch):
    asked = []

    async def fake_read(project_id, document_id, **_):
        asked.append(document_id)
        return {"document_id": document_id, "title": "payment_client.py", "source_type": "code", "content": "x" * 50}
    monkeypatch.setattr(tools, "read_document", fake_read)
    state = {"project_id": "p", "question": "q", "found": [{**PASSAGE, "step": 1}, {**CODE, "step": 1}]}
    found, summary = await agent._run_tool(state, "read_document", "D2", 2)
    assert asked == ["d2"] and found[0]["chunk_id"] == "read:d2"


def _fake_world(monkeypatch, decisions):
    async def fake_search(project_id, query, *, source_types=None, limit=6):
        return [CODE] if source_types == ["code"] else [PASSAGE]

    async def fake_postmortems(project_id, problem, **_):
        return []

    async def fake_ci(project_id):
        return [{"repo": "acme/api", "environments": [{"environment": "production", "state": "success", "sha": "9f3c2ab",
                                                       "created_at": "2026-11-13T14:02:00Z", "live": None}],
                 "runs": [], "errors": {}}]
    monkeypatch.setattr(tools, "search", fake_search)
    monkeypatch.setattr(tools, "similar_postmortems", fake_postmortems)
    monkeypatch.setattr(tools, "ci_status", fake_ci)

    replies = iter(decisions)

    async def fake_plan(messages):
        return type("M", (), {"content": next(replies, '{"tool": "finish"}')})()
    monkeypatch.setattr(agent, "json_llm", type("L", (), {"ainvoke": staticmethod(fake_plan)})())

    async def fake_report(question, evidence):
        return debug_graph.DebuggingReport(
            summary="Pool exhausted after the 14:02 deploy.",
            likely_causes=[{"cause": "Deploy 9f3c2ab", "confidence": 0.7, "explanation": "e", "evidence": [
                {"document_id": "tool:ci_status", "chunk_id": "step-4", "excerpt": "deployment production: success 9f3c2ab"},
            ]}],
            suggested_fixes=[], verification_steps=[], limitations=[],
        )
    monkeypatch.setattr(debug_graph, "_write_report", fake_report)

    async def fake_judge(_inputs):
        return debug_graph.ClaimJudgment(supported=True, reason="ok")
    monkeypatch.setattr(debug_graph, "claim_check_chain", type("C", (), {"ainvoke": staticmethod(fake_judge)})())

    saved = {}

    async def fake_finish(**kwargs):
        saved.update(kwargs)
    monkeypatch.setattr(agent, "finish_debug_run", fake_finish)
    return saved


async def test_the_agent_chooses_tools_then_reports_with_verified_citations(monkeypatch):
    saved = _fake_world(monkeypatch, [
        '{"thought": "the error names PaymentClient", "tool": "search_code", "input": "PaymentClient"}',
        '{"thought": "what was deployed", "tool": "ci_status", "input": ""}',
        '{"tool": "finish"}',
    ])
    out = await agent.build_investigate_graph().ainvoke(
        {"project_id": "p", "user_id": "u", "run_id": "r", "question": "Why is the QueuePool limit reached since the deploy?", "evidence": [],
         "found": [], "steps": [], "decisions": 0}
    )
    assert [s["tool"] for s in out["steps"]] == ["search", "past_postmortems", "search_code", "ci_status"]
    assert out["steps"][2]["thought"] == "the error names PaymentClient"
    assert out["status"] == "supported"
    [cause] = out["report"]["likely_causes"]
    # A live tool result has no document to link to, so its citation carries a title.
    assert cause["evidence"][0]["title"] == "CI/CD status (live)"
    assert cause["claim_check"] == "supported"
    assert saved["status"] == "supported" and len(saved["steps"]) == 4


async def test_the_agent_stops_at_the_step_limit_and_on_repeats(monkeypatch):
    monkeypatch.setattr(agent.settings, "AGENT_MAX_STEPS", 2)
    _fake_world(monkeypatch, [f'{{"tool": "search", "input": "try {i}"}}' for i in range(10)])
    out = await agent.build_investigate_graph().ainvoke(
        {"project_id": "p", "user_id": "u", "run_id": "r", "question": "q", "evidence": [], "found": [], "steps": [],
         "decisions": 0}
    )
    assert len(out["steps"]) == 2 + 2  # kickoff's two, then the limit

    _fake_world(monkeypatch, ['{"tool": "past_postmortems", "input": "q"}'] * 5)
    out = await agent.build_investigate_graph().ainvoke(
        {"project_id": "p", "user_id": "u", "run_id": "r", "question": "q", "evidence": [], "found": [], "steps": [],
         "decisions": 0}
    )
    assert len(out["steps"]) == 2  # repeating a step counts as having nothing new to try


def test_ci_data_has_its_free_text_redacted(monkeypatch):
    monkeypatch.setattr(tools, "sanitize", lambda t: type("R", (), {"text": "<R>"})())
    out = tools._redact_ci([{"repo": "acme/api", "runs": [{"title": "Fix bob's bug", "actor": "bob", "sha": "abc1234",
                                                             "url": "https://github.com/x"}]}])
    run = out[0]["runs"][0]
    assert (run["title"], run["actor"]) == ("<R>", "<R>")
    assert (run["sha"], run["url"], out[0]["repo"]) == ("abc1234", "https://github.com/x", "acme/api")


def test_tokens_are_random_and_only_their_hash_is_kept():
    token, token_hash, prefix = api_tokens.new_token()
    other, _, _ = api_tokens.new_token()
    assert token.startswith("dlp_") and len(token) > 40 and token != other
    assert token_hash != token and len(token_hash) == 64 and token.startswith(prefix)


async def test_mcp_tools_are_all_read_only():
    tools_listed = await build_server().list_tools()
    assert {t.name for t in tools_listed} == {
        "list_projects", "search_knowledge", "read_document", "find_similar_postmortems", "list_incidents", "ci_status",
    }
    assert all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in tools_listed)


async def _call(scope_headers):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)
    mcp_endpoint._app = object()  # past "starting up"; must not be reached
    try:
        await mcp_endpoint({"type": "http", "method": "POST", "path": "/mcp", "headers": scope_headers}, receive, send)
    finally:
        mcp_endpoint._app = None
    return sent[0]["status"], json.loads(sent[1]["body"])


@pytest.mark.parametrize("headers", [[], [(b"authorization", b"Bearer not-a-devlens-token")],
                                     [(b"authorization", b"Basic dlp_abc")]])
async def test_mcp_needs_a_devlens_token(headers):
    status, body = await _call(headers)
    assert status == 401 and "access token" in body["error"]
