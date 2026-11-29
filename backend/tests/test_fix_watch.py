from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.connectors.base import Http
from app.fixes import service as fixes

REPO = "acme/api"


def _run(name, conclusion, status="completed", event="pull_request"):
    return {"id": hash(name) % 1000, "name": name, "status": status, "conclusion": conclusion, "event": event,
            "run_attempt": 1, "html_url": f"https://github.com/{REPO}/actions/runs/1", "path": ".github/workflows/ci.yml"}


class FakeGitHub:
    def __init__(self, runs_by_sha, merged=False):
        self.runs_by_sha, self.merged, self.merge_calls = runs_by_sha, merged, []

    def client(self):
        def handle(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == f"/repos/{REPO}/actions/runs":
                return httpx.Response(200, json={"workflow_runs": self.runs_by_sha.get(request.url.params["head_sha"], [])})
            if path.endswith("/merge") and request.method == "PUT":
                import json
                self.merge_calls.append(json.loads(request.content))
                return httpx.Response(200, json={"sha": "m" * 40, "merged": True})
            if path == f"/repos/{REPO}/pulls/7":
                return httpx.Response(200, json={"merged": self.merged, "state": "closed" if self.merged else "open",
                                                 "merge_commit_sha": "m" * 40})
            if "/jobs" in path and "/attempts/" in path:
                return httpx.Response(200, json={"jobs": [{"id": 9, "name": "deploy", "conclusion": "failure",
                                                           "steps": [{"name": "Validate deployment configuration", "conclusion": "failure"}]}]})
            if path.endswith("/actions/jobs/9/logs"):
                return httpx.Response(200, text="2026-11-29T10:00:00Z ##[group]Run test -n \"$STAGING_HOST\"\n"
                                                "2026-11-29T10:00:01Z Missing STAGING_HOST\n"
                                                "2026-11-29T10:00:01Z ##[error]Process completed with exit code 1.")
            return httpx.Response(404, json={"message": "Not Found"})
        http = Http("GitHub", base_url="https://api.github.com")
        http.client = httpx.AsyncClient(base_url="https://api.github.com", transport=httpx.MockTransport(handle))
        return http


@pytest.fixture
def gh(monkeypatch):
    holder = {}

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, model, id_):
            return SimpleNamespace(id=id_, secret="enc", config={"repo": REPO})

    async def client(secret):
        return holder["gh"].client()

    async def no_hashes(project_id):
        return set()

    monkeypatch.setattr(fixes, "SessionLocal", Session)
    monkeypatch.setattr(fixes.secrets, "decrypt", lambda s: {})
    monkeypatch.setattr(fixes.github, "client", client)
    monkeypatch.setattr(fixes, "project_name_hashes", no_hashes)

    def use(fake):
        holder["gh"] = fake
        return fake
    return use


def _req(stage="checks", auto_merge=True, minutes_ago=2, **extra):
    opened = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
    return SimpleNamespace(id="a1", project_id="p", decided_by="u", payload={"connector_id": "c", "repo": REPO},
                           result={"stage": stage, "pr_number": 7, "head_sha": "h" * 40, "auto_merge": auto_merge,
                                   "opened_at": opened, "runs": [], **extra})


def test_run_verdicts():
    assert fixes.evaluate_runs([]) == "waiting"
    assert fixes.evaluate_runs([_run("CI", None, status="in_progress")]) == "waiting"
    assert fixes.evaluate_runs([_run("CI", "success"), _run("Lint", "skipped")]) == "passed"
    assert fixes.evaluate_runs([_run("CI", "success"), _run("Lint", "failure")]) == "failed"


async def test_all_green_with_auto_merge_merges_exactly_the_tested_commit(gh):
    fake = gh(FakeGitHub({"h" * 40: [_run("CI", "success")]}))
    new = await fixes.advance(_req())
    assert new["stage"] == "merged" and new["merge_sha"] == "m" * 40
    assert fake.merge_calls == [{"merge_method": "squash", "sha": "h" * 40}]


async def test_without_auto_merge_it_waits_for_a_person(gh):
    fake = gh(FakeGitHub({"h" * 40: [_run("CI", "success")]}))
    new = await fixes.advance(_req(auto_merge=False))
    assert new["stage"] == "checks_passed" and fake.merge_calls == []


async def test_failed_checks_never_merge_and_bring_the_error(gh):
    fake = gh(FakeGitHub({"h" * 40: [_run("CI", "failure")]}))
    new = await fixes.advance(_req())
    assert new["stage"] == "checks_failed" and fake.merge_calls == []
    assert "Missing STAGING_HOST" in new["failures"][0]["tail"]
    assert new["failures"][0]["step"] == "Validate deployment configuration"


async def test_no_checks_means_no_auto_merge(gh):
    fake = gh(FakeGitHub({}))
    assert await fixes.advance(_req(minutes_ago=2)) is None  # still early: wait
    new = await fixes.advance(_req(minutes_ago=15))
    assert new["stage"] == "no_checks" and fake.merge_calls == []


async def test_after_the_merge_the_deploy_is_followed(gh):
    gh(FakeGitHub({"m" * 40: [_run("Deploy staging", "failure", event="push")]}))
    merged_at = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
    new = await fixes.advance(_req(stage="merged", merge_sha="m" * 40, merged_at=merged_at))
    assert new["stage"] == "deploy_failed" and "Missing STAGING_HOST" in new["failures"][0]["tail"]

    gh(FakeGitHub({"m" * 40: [_run("Deploy staging", "success", event="push")]}))
    new = await fixes.advance(_req(stage="merged", merge_sha="m" * 40, merged_at=merged_at))
    assert new["stage"] == "deployed"


async def test_a_person_merging_on_github_is_noticed(gh):
    gh(FakeGitHub({}, merged=True))
    new = await fixes.advance(_req(stage="checks_passed"))
    assert new["stage"] == "merged" and new["merge_sha"] == "m" * 40


def test_only_misquotes_get_a_second_try():
    assert fixes.retryable_problem("x.yml: the text to replace appears 0 times in the file, not exactly once")
    assert fixes.retryable_problem("x.yml: after the edit the file no longer parses (ScannerError).")
    assert not fixes.retryable_problem("x.yml: the text to replace includes something that was redacted")
    assert not fixes.retryable_problem("x.yml: the new text contains something that looks like a secret.")


def test_which_fixes_count_as_in_progress():
    def req(status, stage=None):
        return SimpleNamespace(status=status, result={"stage": stage} if stage else None)

    assert all(fixes.in_progress(req(s)) for s in ("drafting", "pending", "approved"))
    assert fixes.in_progress(req("done", "checks")) and fixes.in_progress(req("done", "merged"))
    assert not any(fixes.in_progress(r) for r in (req("failed"), req("rejected"), req("done", "deployed"),
                                                   req("done", "checks_failed"), req("expired")))
