import json

import httpx
import pytest

from app.connectors import github, jira, secrets
from app.connectors.base import ConnectorError, Http
from app.db.models import Connector
from app.issues import service


def test_markdown_becomes_jira_rich_text():
    doc = service.to_adf(
        "## What's happening\nCheckout **fails** with `PoolTimeout`.\nSince 14:00.\n\n"
        "- [ ] add an alert\n- raise the pool\n\n> pool exhausted\n> at 14:02\n\n---\n"
        "From DevLens: https://devlens.example/projects/p/history\n\n```\ntraceback here\n```"
    )
    kinds = [b["type"] for b in doc["content"]]
    assert kinds == ["heading", "paragraph", "bulletList", "blockquote", "rule", "paragraph", "codeBlock"]
    heading, para, bullets = doc["content"][:3]
    assert heading["attrs"]["level"] == 3 and heading["content"][0]["text"] == "What's happening"
    assert {"type": "text", "text": "fails", "marks": [{"type": "strong"}]} in para["content"]
    assert {"type": "text", "text": "PoolTimeout", "marks": [{"type": "code"}]} in para["content"]
    assert {"type": "hardBreak"} in para["content"]  # the line break inside a paragraph is kept
    assert [i["content"][0]["content"][0]["text"] for i in bullets["content"]] == ["add an alert", "raise the pool"]
    link = doc["content"][5]["content"][1]
    assert link["marks"][0] == {"type": "link", "attrs": {"href": "https://devlens.example/projects/p/history"}}
    assert doc["content"][6]["content"][0]["text"] == "traceback here"


def test_titles_are_the_first_sentence():
    assert service._title("Pool exhausted by a retry loop. It leaks on timeout.") == "Pool exhausted by a retry loop"
    assert service._title("  ") == "Follow-up from DevLens"


def _mock(monkeypatch, module, attr, handle):
    calls = []

    def recorder(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, json.loads(request.content or b"null")))
        return handle(request)

    async def client(*args):
        http = Http("X", base_url="https://api.example")
        http.client = httpx.AsyncClient(base_url="https://api.example", transport=httpx.MockTransport(recorder))
        return http
    monkeypatch.setattr(module, attr, client)
    return calls


async def test_github_issue_is_filed_with_labels(monkeypatch):
    calls = _mock(monkeypatch, github, "client",
                  lambda r: httpx.Response(201, json={"number": 42, "html_url": "https://github.com/acme/api/issues/42"}))
    c = Connector(kind="github", config={"repo": "acme/api"}, secret=secrets.encrypt({"token": "t"}))
    out = await service.create(c, title="Pool leak", body="body", labels=["bug"], jira_project=None, jira_issue_type=None)
    assert out == {"key": "#42", "url": "https://github.com/acme/api/issues/42"}
    assert calls == [("POST", "/repos/acme/api/issues", {"title": "Pool leak", "body": "body", "labels": ["bug"]})]


async def test_missing_write_permission_says_what_to_grant(monkeypatch):
    _mock(monkeypatch, github, "client", lambda r: httpx.Response(403, json={"message": "Resource not accessible by integration"}))
    app = Connector(kind="github", config={"repo": "acme/api"}, secret=secrets.encrypt({"installation_id": 1, "oauth": True}))
    with pytest.raises(ConnectorError, match="GitHub App Issues: Read and write"):
        await service.create(app, title="t", body="b", labels=[], jira_project=None, jira_issue_type=None)


async def test_jira_issue_is_filed_with_rich_text(monkeypatch):
    calls = _mock(monkeypatch, jira, "_client", lambda r: httpx.Response(201, json={"key": "OPS-12"}))
    c = Connector(id="c1", kind="jira", config={"site": "https://acme.atlassian.net"}, secret=secrets.encrypt({"email": "e", "token": "t"}))
    out = await service.create(c, title="Pool leak", body="## Cause\nleak", labels=["needs triage"],
                               jira_project="OPS", jira_issue_type="Bug")
    assert out == {"key": "OPS-12", "url": "https://acme.atlassian.net/browse/OPS-12"}
    fields = calls[0][2]["fields"]
    assert fields["project"] == {"key": "OPS"} and fields["issuetype"] == {"name": "Bug"}
    assert fields["labels"] == ["needs-triage"] and fields["description"]["type"] == "doc"
    with pytest.raises(ConnectorError, match="Pick the Jira project"):
        await service.create(c, title="t", body="b", labels=[], jira_project=None, jira_issue_type=None)
