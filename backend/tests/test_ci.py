from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.connectors import ci
from app.connectors.base import Http


def _gh(routes: dict) -> Http:
    def handle(request: httpx.Request) -> httpx.Response:
        status, body = routes.get(request.url.path, (404, {"message": "Not Found"}))
        return httpx.Response(status, json=body)
    http = Http("GitHub", base_url="https://api.github.com")
    http.client = httpx.AsyncClient(base_url="https://api.github.com", transport=httpx.MockTransport(handle))
    return http


def _iso(minutes_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


RUNS = {"total_count": 3, "workflow_runs": [
    {"id": 3, "name": "Deploy", "display_title": "Release 2.4", "status": "in_progress", "conclusion": None,
     "event": "push", "head_branch": "main", "head_sha": "c" * 40, "actor": {"login": "asha"},
     "run_started_at": _iso(2), "updated_at": _iso(1), "html_url": "https://github.com/acme/api/actions/runs/3"},
    {"id": 2, "name": "CI", "display_title": "Fix pool leak", "status": "completed", "conclusion": "failure",
     "event": "pull_request", "head_branch": "fix", "head_sha": "b" * 40, "actor": {"login": "ravi"},
     "run_started_at": _iso(30), "updated_at": _iso(26), "run_attempt": 2, "html_url": "u"},
    {"id": 1, "name": "CI", "status": "completed", "conclusion": "timed_out", "event": "push",
     "head_branch": "main", "head_sha": "a" * 40, "actor": None, "run_started_at": _iso(90), "updated_at": _iso(89)},
]}
DEPLOYS = [
    {"id": 12, "environment": "production", "ref": "main", "sha": "c" * 40, "creator": {"login": "asha"}, "created_at": _iso(3)},
    {"id": 11, "environment": "production", "ref": "main", "sha": "a" * 40, "creator": {"login": "asha"}, "created_at": _iso(600)},
    {"id": 10, "environment": "staging", "ref": "fix", "sha": "b" * 40, "creator": {"login": "ravi"}, "created_at": _iso(40)},
]
STATUSES = {
    "/repos/acme/api/deployments/12/statuses": (200, [{"state": "failure", "description": "Health check failed"}]),
    "/repos/acme/api/deployments/11/statuses": (200, [{"state": "inactive"}]),
    "/repos/acme/api/deployments/10/statuses": (200, [{"state": "success", "environment_url": "https://staging.acme.dev"}]),
}


def test_run_states():
    assert [ci.run_state(r) for r in RUNS["workflow_runs"]] == ["running", "failure", "failure"]
    assert ci.run_state({"status": "completed", "conclusion": "cancelled"}) == "cancelled"
    assert ci.run_state({"status": "queued"}) == "queued"


async def test_status_shows_runs_and_whats_live_per_environment():
    gh = _gh({"/repos/acme/api": (200, {}), "/repos/acme/api/actions/runs": (200, RUNS), "/repos/acme/api/deployments": (200, DEPLOYS), **STATUSES})
    out = await ci.status(gh, "acme/api")
    assert out["errors"] == {}
    first, second = out["runs"][0], out["runs"][1]
    assert (first["workflow"], first["state"], first["sha"], first["duration_seconds"]) == ("Deploy", "running", "ccccccc", None)
    assert (second["state"], second["attempt"], second["duration_seconds"]) == ("failure", 2, 240)
    prod, staging = out["environments"]  # production first
    assert (prod["environment"], prod["state"], prod["description"]) == ("production", "failure", "Health check failed")
    # The latest production deploy failed, so what's live is the previous one.
    assert prod["live"]["sha"] == "aaaaaaa"
    assert (staging["state"], staging["url"], staging["live"]) == ("success", "https://staging.acme.dev", None)


async def test_missing_permissions_are_reported_per_part():
    gh = _gh({"/repos/acme/api": (200, {}), "/repos/acme/api/actions/runs": (403, {"message": "Resource not accessible by integration"}),
              "/repos/acme/api/deployments": (200, []), **STATUSES})
    out = await ci.status(gh, "acme/api")
    assert "Actions: Read-only" in out["errors"]["runs"] and "deployments" not in out["errors"]
    assert out["runs"] == [] and out["environments"] == []


async def test_sync_writes_one_document_per_day_and_skips_what_it_cant_read():
    gh = _gh({"/repos/acme/api/actions/runs": (200, RUNS), "/repos/acme/api/deployments": (200, DEPLOYS), **STATUSES})
    items = await ci.ci_items(gh, "acme/api")
    text = "\n".join(i.text for i in items)
    assert all(i.source_type == "ci" and i.external_id.startswith("ci:") for i in items)
    assert 'Workflow "CI" (pull_request) on fix @ bbbbbbb by ravi: failure (4m 0s), attempt 2 — Fix pool leak' in text
    assert "Deploy to production of main @ ccccccc by asha: failure" in text
    assert "asha" in {n for i in items for n in i.names}
    assert await ci.ci_items(_gh({}), "acme/api") == []  # no access: no documents, no error


async def test_a_repository_it_cant_see_isnt_blamed_on_permissions():
    out = await ci.status(_gh({}), "acme/nope")
    assert "isn't visible" in out["errors"]["connection"] and set(out["errors"]) == {"connection"}
