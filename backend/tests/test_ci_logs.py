import httpx
import pytest

from app.connectors import ci, sync
from app.connectors.base import Http, Item

LOG = "\n".join([
    "﻿2026-11-29T10:00:00.1000000Z ##[group]Run actions/checkout@v4",
    "2026-11-29T10:00:01.0000000Z Syncing repository: acme/api",
    "2026-11-29T10:00:02.0000000Z ##[endgroup]",
    "2026-11-29T10:00:03.0000000Z ##[group]Run pytest -q",
    "2026-11-29T10:00:03.1000000Z \x1b[36;1mpytest -q\x1b[0m",
    "2026-11-29T10:00:09.0000000Z ==================================== ERRORS ====================================",
    "2026-11-29T10:00:09.1000000Z ___________________ ERROR collecting tests/test_health.py ___________________",
    '2026-11-29T10:00:09.2000000Z   File "/home/runner/work/api/api/backend/app/main.py", line 12, in <module>',
    "2026-11-29T10:00:09.3000000Z ModuleNotFoundError: No module named 'opentelemetry.sdk'",
    "2026-11-29T10:00:09.4000000Z !!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!",
    "2026-11-29T10:00:09.5000000Z ##[error]Process completed with exit code 2.",
    "2026-11-29T10:00:10.0000000Z Post job cleanup.",
])

RUN = {"id": 77, "name": "CI", "path": ".github/workflows/ci.yml", "display_title": "Add telemetry",
       "status": "completed", "conclusion": "failure", "event": "push", "head_branch": "main",
       "head_sha": "abc1234" + "0" * 33, "actor": {"login": "asha"}, "run_attempt": 1,
       "run_started_at": "2026-11-29T10:00:00Z", "updated_at": "2026-11-29T10:00:10Z", "html_url": "u"}
JOB = {"id": 501, "name": "backend", "conclusion": "failure", "html_url": "https://github.com/acme/api/actions/runs/77/job/501",
       "steps": [{"name": "Checkout", "conclusion": "success"}, {"name": "Unit tests", "conclusion": "failure"}]}


def _gh(*, logs_status=302, runs=(RUN,), calls=None):
    calls = calls if calls is not None else []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        path = request.url.path
        if request.url.host == "blob.example":  # where GitHub redirects log downloads
            assert "authorization" not in request.headers  # the token never goes to the blob host
            return httpx.Response(200, text=LOG)
        if path == "/repos/acme/api/actions/runs":
            wanted = request.url.params.get("status")
            return httpx.Response(200, json={"workflow_runs": [r for r in runs if r["conclusion"] == wanted]})
        if path == "/repos/acme/api/actions/runs/77/attempts/1/jobs":
            return httpx.Response(200, json={"jobs": [JOB, {**JOB, "id": 502, "conclusion": "success"}]})
        if path == "/repos/acme/api/actions/jobs/501/logs":
            if logs_status == 302:
                return httpx.Response(302, headers={"Location": "https://blob.example/logs/501.txt?sig=x"})
            return httpx.Response(logs_status, json={"message": "gone"})
        return httpx.Response(404, json={"message": "Not Found"})

    http = Http("GitHub", base_url="https://api.github.com", headers={"Authorization": "Bearer t"})
    http.client = httpx.AsyncClient(base_url="https://api.github.com", headers={"Authorization": "Bearer t"},
                                    transport=httpx.MockTransport(handle), follow_redirects=True)
    return http


def test_log_cleaning_and_the_tail_around_the_error():
    tail = ci.failure_tail(ci.clean_log(LOG))
    assert tail.startswith("$ pytest -q")  # the failed step, from its command
    assert "ModuleNotFoundError: No module named 'opentelemetry.sdk'" in tail
    assert tail.endswith("ERROR: Process completed with exit code 2.")
    assert "2026-11-29T" not in tail and "\x1b" not in tail and "Post job cleanup" not in tail
    assert "Syncing repository" not in tail  # earlier, successful steps are left out


def test_long_logs_keep_the_end():
    lines = [f"line {i}" for i in range(5000)] + ["##[error]boom"]
    tail = ci.failure_tail(lines, max_lines=50, max_chars=300)
    assert tail.endswith("ERROR: boom") and "line 4999" in tail and len(tail) < 320


async def test_failed_jobs_become_cited_evidence_once():
    calls = []
    async with _gh(calls=calls) as gh:
        items, seen = await ci.failure_log_items(gh, "acme/api", [])
    [item] = items
    assert item.external_id == "ci-log:77:1:501" and item.source_type == "ci" and not item.guess_names
    assert ".github/workflows/ci.yml" in item.text and 'failed step "Unit tests"' in item.text
    assert "abc1234" in item.text and "ModuleNotFoundError" in item.text and item.names == ["asha"]
    assert item.url.endswith("/job/501") and seen == ["77:1:501"]

    calls.clear()
    async with _gh(calls=calls) as gh:
        again, seen2 = await ci.failure_log_items(gh, "acme/api", seen)
    assert again == [] and seen2 == seen
    assert not any(c.endswith("/logs") for c in calls)  # not downloaded a second time


async def test_expired_logs_are_skipped_and_not_asked_for_again():
    async with _gh(logs_status=410) as gh:
        items, seen = await ci.failure_log_items(gh, "acme/api", [])
    assert items == [] and seen == ["77:1:501"]


async def test_without_actions_access_the_sync_goes_on():
    def refuse(request):
        return httpx.Response(403, json={"message": "Resource not accessible by integration"})

    http = Http("GitHub", base_url="https://api.github.com")
    http.client = httpx.AsyncClient(base_url="https://api.github.com", transport=httpx.MockTransport(refuse))
    async with http as gh:
        assert await ci.failure_log_items(gh, "acme/api", ["old"]) == ([], ["old"])


def test_logs_are_redacted_without_mistaking_identifiers_for_people(monkeypatch):
    from app.privacy import service

    def no_ner(text):
        raise AssertionError("the name-guessing model must not run on CI logs")

    monkeypatch.setattr(service, "_detect_pii", no_ner)
    item = Item(external_id="ci-log:1:1:1", title="CI failure: CI / backend @ abc1234", source_type="ci",
                text="PoolTimeout raised; token ghp_" + "a" * 36 + " by asha, mail asha@example.com",
                names=["asha"], guess_names=False)
    _, clean, _ = sync.prepare(item, set())
    assert "PoolTimeout" in clean and "<GITHUB_TOKEN>" in clean and "<EMAIL_ADDRESS>" in clean
    assert "asha" not in clean
