from urllib.parse import parse_qs, urlparse

import fakeredis
import httpx
import pytest
from fastapi import FastAPI

from app.api.v1 import oauth as oauth_api
from app.connectors import oauth, tokens
from app.connectors.base import ConnectorError


@pytest.fixture(autouse=True)
def redis(monkeypatch):
    client = fakeredis.FakeAsyncRedis()
    monkeypatch.setattr(oauth, "get_redis", lambda: client)
    return client


@pytest.fixture
def configured(monkeypatch):
    s = oauth.settings
    for name, value in {
        "FRONTEND_URL": "http://localhost:5173", "OAUTH_REDIRECT_BASE": "", "SLACK_REDIRECT_BASE": "",
        "SLACK_CLIENT_ID": "sc", "SLACK_CLIENT_SECRET": "ss",
        "ATLASSIAN_CLIENT_ID": "ac", "ATLASSIAN_CLIENT_SECRET": "as",
        "GOOGLE_CLIENT_ID": "gc", "GOOGLE_CLIENT_SECRET": "gs",
    }.items():
        monkeypatch.setattr(s, name, value)


def _query(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


async def test_sign_in_urls_carry_state_and_callback(configured):
    for provider, host in [("slack", "slack.com"), ("jira", "auth.atlassian.com"), ("gdrive", "accounts.google.com")]:
        url = await oauth.begin(provider, user_id="u", project_id="p")
        q = _query(url)
        assert urlparse(url).hostname == host
        assert q["redirect_uri"] == f"http://localhost:5173/api/v1/oauth/{provider}/callback"
        assert len(q["state"]) > 30
    assert "offline_access" in _query(await oauth.begin("jira", user_id="u", project_id="p"))["scope"]
    assert _query(await oauth.begin("gdrive", user_id="u", project_id="p"))["access_type"] == "offline"


async def test_redirect_base_overrides_frontend_url(configured, monkeypatch):
    monkeypatch.setattr(oauth.settings, "OAUTH_REDIRECT_BASE", "https://devlens.example.com/")
    assert oauth.redirect_uri("slack") == "https://devlens.example.com/api/v1/oauth/slack/callback"


async def test_slack_base_applies_to_slack_only(configured, monkeypatch):
    monkeypatch.setattr(oauth.settings, "SLACK_REDIRECT_BASE", "https://tunnel.example.com")
    assert oauth.redirect_uri("slack") == "https://tunnel.example.com/api/v1/oauth/slack/callback"
    for provider in ("gdrive", "jira", "github"):
        assert oauth.redirect_uri(provider) == f"http://localhost:5173/api/v1/oauth/{provider}/callback"


async def test_state_works_once(configured):
    state = _query(await oauth.begin("slack", user_id="u", project_id="p"))["state"]
    assert await oauth.take_state(state) == {"provider": "slack", "user_id": "u", "project_id": "p"}
    assert await oauth.take_state(state) is None
    assert await oauth.take_state("") is None


async def test_grants_belong_to_one_person_project_and_provider(configured):
    grant = await oauth.save_grant(provider="slack", user_id="u", project_id="p", secret={"token": "xoxb-1"}, account="Acme")
    assert (await oauth.load_grant(grant, user_id="u", project_id="p", provider="slack"))["secret"] == {"token": "xoxb-1"}
    for kwargs in [{"user_id": "other", "project_id": "p"}, {"user_id": "u", "project_id": "other"},
                   {"user_id": "u", "project_id": "p", "provider": "jira"}]:
        with pytest.raises(ConnectorError, match="expired"):
            await oauth.load_grant(grant, **kwargs)
    await oauth.drop_grant(grant)
    with pytest.raises(ConnectorError):
        await oauth.load_grant(grant, user_id="u", project_id="p")


async def test_grants_are_encrypted_at_rest(configured, redis):
    grant = await oauth.save_grant(provider="slack", user_id="u", project_id="p", secret={"token": "xoxb-secret"}, account="A")
    assert b"xoxb-secret" not in await redis.get(f"oauth:grant:{grant}")


def _app() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(oauth_api.router, prefix="/api/v1")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_callback_turns_a_code_into_a_grant(configured, monkeypatch):
    async def exchange(params):
        assert params["code"] == "abc"
        return {"token": "xoxb-9"}, "Acme"
    monkeypatch.setitem(oauth.PROVIDERS, "slack", oauth.PROVIDERS["slack"].__class__(
        oauth.PROVIDERS["slack"].configured, oauth.PROVIDERS["slack"].authorize_url, exchange, oauth.PROVIDERS["slack"].options,
    ))
    state = _query(await oauth.begin("slack", user_id="u", project_id="p"))["state"]
    async with _app() as client:
        res = await client.get(f"/api/v1/oauth/slack/callback?code=abc&state={state}")
        assert res.status_code == 303
        target = _query(res.headers["location"])
        assert res.headers["location"].startswith("http://localhost:5173/oauth/return?")
        grant = await oauth.load_grant(target["grant"], user_id="u", project_id="p", provider="slack")
        assert grant["secret"] == {"token": "xoxb-9"} and grant["account"] == "Acme"

        # The same link can't be replayed.
        again = _query((await client.get(f"/api/v1/oauth/slack/callback?code=abc&state={state}")).headers["location"])
        assert "already used" in again["error"] and "grant" not in again


async def test_callback_reports_refusals_and_bad_states(configured):
    async with _app() as client:
        denied = _query((await client.get("/api/v1/oauth/slack/callback?error=access_denied")).headers["location"])
        assert denied == {"provider": "slack", "error": "access_denied"}
        forged = _query((await client.get("/api/v1/oauth/slack/callback?code=x&state=forged")).headers["location"])
        assert "expired" in forged["error"]
        # A state from one provider can't complete another's sign-in.
        state = _query(await oauth.begin("jira", user_id="u", project_id="p"))["state"]
        crossed = _query((await client.get(f"/api/v1/oauth/slack/callback?code=x&state={state}")).headers["location"])
        assert "error" in crossed


async def test_github_install_return_asks_the_app_to_sign_in_again():
    async with _app() as client:
        res = await client.get("/api/v1/oauth/github/callback?installation_id=42&setup_action=install")
        assert _query(res.headers["location"]) == {"provider": "github", "installed": "1"}


async def test_github_grant_keeps_only_the_chosen_repositorys_installation(monkeypatch):
    async def repos(ids):
        assert ids == [1, 2]
        return {"acme/api": 1, "acme/web": 2}
    monkeypatch.setattr(oauth, "github_repositories", repos)
    assert await oauth.finish_secret("github", {"installation_ids": [1, 2]}, {"repo": "acme/web"}) == \
        {"installation_id": 2, "oauth": True}
    with pytest.raises(ConnectorError, match="isn't installed"):
        await oauth.finish_secret("github", {"installation_ids": [1, 2]}, {"repo": "someone/else"})
    assert await oauth.finish_secret("slack", {"token": "t"}, {}) == {"token": "t", "oauth": True}


class _FakeResponse:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


async def test_refresh_rotates_tokens_in_place(monkeypatch):
    calls = []

    async def request(self, method, url, **kwargs):
        calls.append(kwargs["json"])
        return _FakeResponse({"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600})
    monkeypatch.setattr(tokens.Http, "request", request)

    secret = {"access_token": "old", "refresh_token": "old-refresh", "expires_at": 0}
    await tokens.refresh_atlassian(secret)
    assert secret["access_token"] == "new-access" and secret["refresh_token"] == "new-refresh"
    assert calls[0]["refresh_token"] == "old-refresh"
    # Still valid: no second call.
    await tokens.refresh_atlassian(secret)
    assert len(calls) == 1


async def test_revoked_refresh_tells_the_admin_to_reconnect(monkeypatch):
    async def request(self, method, url, **kwargs):
        raise ConnectorError("Google rejected the token (401).")
    monkeypatch.setattr(tokens.Http, "request", request)
    with pytest.raises(ConnectorError, match="Reconnect"):
        await tokens.refresh_google({"refresh_token": "r", "expires_at": 0})


async def test_disconnect_revokes_only_tokens_devlens_signed_in_for(monkeypatch):
    from app.connectors import base
    calls = []

    async def request(self, method, url, **kwargs):
        calls.append(url)
        return _FakeResponse({"ok": True})
    monkeypatch.setattr(base.Http, "request", request)

    assert await oauth.revoke("slack", {"token": "xoxb-1", "oauth": True}) is True
    assert await oauth.revoke("gdrive", {"refresh_token": "r", "oauth": True}) is True
    assert calls == ["https://slack.com/api/auth.revoke", "https://oauth2.googleapis.com/revoke"]
    # A pasted token belongs to whoever made it.
    assert await oauth.revoke("slack", {"token": "xoxb-pasted"}) is False
    # GitHub and Atlassian access is removed on their own pages.
    assert await oauth.revoke("jira", {"refresh_token": "r", "oauth": True}) is False
    assert len(calls) == 2


async def test_disconnect_survives_a_failed_revoke(monkeypatch):
    from app.connectors import base

    async def request(self, method, url, **kwargs):
        raise ConnectorError("Couldn't reach Google.")
    monkeypatch.setattr(base.Http, "request", request)
    assert await oauth.revoke("gdrive", {"refresh_token": "r", "oauth": True}) is False
