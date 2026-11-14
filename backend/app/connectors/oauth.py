""""Connect with…" sign-in for connectors, as an alternative to pasting a token.

The flow:
1. An admin clicks "Connect with Slack". The API stores a one-time state (who, which project)
   in Redis and returns the provider's sign-in URL.
2. The provider sends the browser back to /api/v1/oauth/<provider>/callback with a code. The
   state proves which DevLens user started it; the code is exchanged for tokens server-side.
3. The tokens become a short-lived, encrypted "grant" in Redis, and the browser returns to the
   Connectors tab, where the admin picks channels, a repository, a site or a folder.
4. Creating the connector consumes the grant; its tokens are stored encrypted with the connector.

Every provider's app is registered once per DevLens install (see README → Connect buttons).
"""
import json
import secrets as random
from dataclasses import dataclass
from typing import Awaitable, Callable
from urllib.parse import urlencode

from app.connectors import gdrive, github, slack
from app.connectors.base import ConnectorError, Http
from app.connectors.secrets import decrypt, encrypt
from app.connectors.tokens import expiring, refresh_atlassian
from app.core.config import settings
from app.core.rate_limit import get_redis

STATE_TTL_SECONDS = 600
GRANT_TTL_SECONDS = 1800


def redirect_uri(provider: str) -> str:
    # Slack alone insists on https, so it can go through a tunnel while the rest stay on localhost.
    slack = settings.SLACK_REDIRECT_BASE if provider == "slack" else ""
    base = (slack or settings.OAUTH_REDIRECT_BASE or settings.FRONTEND_URL).rstrip("/")
    return f"{base}/api/v1/oauth/{provider}/callback"


# --- Providers ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Provider:
    configured: Callable[[], bool]
    authorize_url: Callable[[str], str]
    # Callback query parameters → (secret to store, account name to show).
    exchange: Callable[[dict], Awaitable[tuple[dict, str]]]
    # What the admin picks next: {"field", "multiple", "options": [{"value", "label", "config"?}]}.
    options: Callable[[dict], Awaitable[dict]]


# GitHub: a GitHub App. Signing in tells us which installations (accounts the app is installed
# on) this person can see; the connector then uses short-lived installation tokens.

def _github_configured() -> bool:
    return all((settings.GITHUB_APP_SLUG, settings.GITHUB_APP_ID, settings.GITHUB_APP_CLIENT_ID,
                settings.GITHUB_APP_CLIENT_SECRET, settings.GITHUB_APP_PRIVATE_KEY_PATH))


def github_install_url() -> str:
    return f"https://github.com/apps/{settings.GITHUB_APP_SLUG}/installations/new"


def _github_authorize(state: str) -> str:
    return "https://github.com/login/oauth/authorize?" + urlencode({
        "client_id": settings.GITHUB_APP_CLIENT_ID, "redirect_uri": redirect_uri("github"), "state": state,
    })


async def _github_exchange(params: dict) -> tuple[dict, str]:
    async with Http("GitHub", headers={"Accept": "application/json"}) as http:
        data = (await http.request("POST", "https://github.com/login/oauth/access_token", data={
            "client_id": settings.GITHUB_APP_CLIENT_ID, "client_secret": settings.GITHUB_APP_CLIENT_SECRET,
            "code": params.get("code", ""), "redirect_uri": redirect_uri("github"),
        })).json()
    if "access_token" not in data:
        raise ConnectorError("GitHub didn't accept the sign-in. Try again.")
    async with Http("GitHub", base_url=github.API, headers={
        "Authorization": f"Bearer {data['access_token']}", "Accept": "application/vnd.github+json",
    }) as gh:
        login = (await gh.json("/user"))["login"]
        # Only installations this person can access: a forged installation id gets nothing.
        installations = (await gh.json("/user/installations", params={"per_page": 100})).get("installations", [])
    return {"installation_ids": [i["id"] for i in installations]}, login


async def github_repositories(installation_ids: list[int]) -> dict[str, int]:
    """Every repository the installations can read, mapped to its installation."""
    repos: dict[str, int] = {}
    for installation_id in installation_ids:
        async with await github.client({"installation_id": installation_id}) as gh:
            async for page in github.pages_of(gh, "/installation/repositories", "repositories", 1000):
                repos[page["full_name"]] = installation_id
    return repos


async def _github_options(secret: dict) -> dict:
    repos = await github_repositories(secret.get("installation_ids", []))
    return {
        "field": "repo", "multiple": False,
        "options": [{"value": r, "label": r} for r in sorted(repos)],
        # No repositories yet: the app must be installed on the account first.
        "install_url": github_install_url(),
    }


# Slack: "Add to Slack" installs the app in the workspace and returns a bot token.

# channels:join lets the app add itself to the public channels an admin picks.
SLACK_SCOPES = "channels:history,channels:read,channels:join,groups:history,groups:read,users:read"


def _slack_authorize(state: str) -> str:
    return "https://slack.com/oauth/v2/authorize?" + urlencode({
        "client_id": settings.SLACK_CLIENT_ID, "scope": SLACK_SCOPES,
        "redirect_uri": redirect_uri("slack"), "state": state,
    })


async def _slack_exchange(params: dict) -> tuple[dict, str]:
    async with Http("Slack") as http:
        data = (await http.request("POST", "https://slack.com/api/oauth.v2.access", data={
            "client_id": settings.SLACK_CLIENT_ID, "client_secret": settings.SLACK_CLIENT_SECRET,
            "code": params.get("code", ""), "redirect_uri": redirect_uri("slack"),
        })).json()
    if not data.get("ok"):
        raise ConnectorError(f"Slack didn't accept the sign-in ({data.get('error', 'unknown error')}).")
    return {"token": data["access_token"]}, (data.get("team") or {}).get("name", "Slack")


async def _slack_options(secret: dict) -> dict:
    options = []
    async with slack.Slack(secret["token"]) as s:
        async for c in s.pages("conversations.list", "channels", 2000,
                               types="public_channel,private_channel", exclude_archived="true"):
            note = " (private)" if c.get("is_private") else ""
            if not c.get("is_member") and c.get("is_private"):
                # Public channels are joined automatically; private ones need an /invite.
                note += " · invite the app first"
            options.append({"value": f"#{c['name']}", "label": f"#{c['name']}{note}"})
    return {"field": "channels", "multiple": True, "options": sorted(options, key=lambda o: o["value"])}


# Jira Cloud: Atlassian OAuth 2.0 (3LO). Tokens expire hourly and refresh tokens rotate.

# write:jira-work is only used when someone files an issue from DevLens (and confirms it).
ATLASSIAN_SCOPES = "read:jira-work write:jira-work read:jira-user offline_access"


def _jira_authorize(state: str) -> str:
    return "https://auth.atlassian.com/authorize?" + urlencode({
        "audience": "api.atlassian.com", "client_id": settings.ATLASSIAN_CLIENT_ID, "scope": ATLASSIAN_SCOPES,
        "redirect_uri": redirect_uri("jira"), "state": state, "response_type": "code", "prompt": "consent",
    })


async def _atlassian_sites(secret: dict) -> list[dict]:
    await refresh_atlassian(secret)
    async with Http("Jira", headers={"Authorization": f"Bearer {secret['access_token']}"}) as http:
        return await http.json("https://api.atlassian.com/oauth/token/accessible-resources")


async def _jira_exchange(params: dict) -> tuple[dict, str]:
    async with Http("Jira") as http:
        data = (await http.request("POST", "https://auth.atlassian.com/oauth/token", json={
            "grant_type": "authorization_code", "client_id": settings.ATLASSIAN_CLIENT_ID,
            "client_secret": settings.ATLASSIAN_CLIENT_SECRET, "code": params.get("code", ""),
            "redirect_uri": redirect_uri("jira"),
        })).json()
    secret = expiring(data)
    sites = await _atlassian_sites(secret)
    return secret, ", ".join(s["name"] for s in sites) or "Atlassian"


async def _jira_options(secret: dict) -> dict:
    return {"field": "cloud_id", "multiple": False, "options": [
        {"value": s["id"], "label": s["url"], "config": {"cloud_id": s["id"], "site": s["url"]}}
        for s in await _atlassian_sites(secret)
    ]}


# Google Drive: read-only access to the person's Drive; they then pick one folder.

GOOGLE_SCOPES = "openid email https://www.googleapis.com/auth/drive.readonly"


def _google_authorize(state: str) -> str:
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": settings.GOOGLE_CLIENT_ID, "redirect_uri": redirect_uri("gdrive"), "response_type": "code",
        "scope": GOOGLE_SCOPES, "access_type": "offline", "prompt": "consent", "state": state,
    })


async def _google_exchange(params: dict) -> tuple[dict, str]:
    async with Http("Google") as http:
        data = (await http.request("POST", "https://oauth2.googleapis.com/token", data={
            "grant_type": "authorization_code", "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET, "code": params.get("code", ""),
            "redirect_uri": redirect_uri("gdrive"),
        })).json()
        if "drive.readonly" not in data.get("scope", ""):
            # Google lets people untick individual permissions on its consent screen.
            raise ConnectorError("DevLens wasn't given access to Google Drive. Connect again and tick "
                                 "\"See and download all your Google Drive files\".")
        if not data.get("refresh_token"):
            raise ConnectorError("Google didn't return offline access. Remove DevLens from your Google account's "
                                 "third-party access and connect again.")
        email = (await http.json("https://openidconnect.googleapis.com/v1/userinfo",
                                 headers={"Authorization": f"Bearer {data['access_token']}"})).get("email", "Google")
    return expiring(data), email


async def _google_options(secret: dict) -> dict:
    folders = []
    async with await gdrive.client(secret) as drive:
        data = await drive.json("/files", params={
            "q": f"mimeType = '{gdrive.FOLDER}' and trashed = false", "orderBy": "modifiedTime desc",
            "fields": "files(id, name)", "pageSize": 200,
            "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
        })
        folders = [{"value": f["id"], "label": f["name"]} for f in data.get("files", [])]
    return {"field": "folder", "multiple": False, "options": folders}


PROVIDERS: dict[str, Provider] = {
    "github": Provider(_github_configured, _github_authorize, _github_exchange, _github_options),
    "slack": Provider(lambda: bool(settings.SLACK_CLIENT_ID and settings.SLACK_CLIENT_SECRET),
                      _slack_authorize, _slack_exchange, _slack_options),
    "jira": Provider(lambda: bool(settings.ATLASSIAN_CLIENT_ID and settings.ATLASSIAN_CLIENT_SECRET),
                     _jira_authorize, _jira_exchange, _jira_options),
    "gdrive": Provider(lambda: bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET),
                       _google_authorize, _google_exchange, _google_options),
}


def configured() -> dict[str, bool]:
    return {name: p.configured() for name, p in PROVIDERS.items()}


# --- State and grants --------------------------------------------------------------------------

async def begin(provider: str, *, user_id: str, project_id: str) -> str:
    """Remember who's signing in, and return the provider's sign-in URL."""
    state = random.token_urlsafe(32)
    await get_redis().set(
        f"oauth:state:{state}",
        json.dumps({"provider": provider, "user_id": user_id, "project_id": project_id}),
        ex=STATE_TTL_SECONDS,
    )
    return PROVIDERS[provider].authorize_url(state)


async def take_state(state: str) -> dict | None:
    """The sign-in a state belongs to. Each state works once."""
    if not state:
        return None
    # GET and DEL in one transaction (GETDEL needs Redis 6.2), so two callbacks can't both use it.
    async with get_redis().pipeline(transaction=True) as pipe:
        raw, _ = await pipe.get(f"oauth:state:{state}").delete(f"oauth:state:{state}").execute()
    return json.loads(raw) if raw else None


async def save_grant(*, provider: str, user_id: str, project_id: str, secret: dict, account: str) -> str:
    grant_id = random.token_urlsafe(24)
    await get_redis().set(f"oauth:grant:{grant_id}", encrypt({
        "provider": provider, "user_id": user_id, "project_id": project_id, "secret": secret, "account": account,
    }), ex=GRANT_TTL_SECONDS)
    return grant_id


async def load_grant(grant_id: str, *, user_id: str, project_id: str, provider: str | None = None) -> dict:
    raw = await get_redis().get(f"oauth:grant:{grant_id}")
    grant = decrypt(raw.decode()) if raw else None
    # A grant only works for the person who signed in, in the project they started from.
    if not grant or grant["user_id"] != user_id or grant["project_id"] != project_id or (
        provider and grant["provider"] != provider
    ):
        raise ConnectorError("That sign-in has expired. Connect again.")
    return grant


async def drop_grant(grant_id: str) -> None:
    await get_redis().delete(f"oauth:grant:{grant_id}")


async def finish_secret(provider: str, secret: dict, config: dict) -> dict:
    """The secret a new connector keeps, marked as a sign-in.

    A GitHub grant becomes the installation of the chosen repository.
    """
    if provider == "github":
        repos = await github_repositories(secret.get("installation_ids", []))
        repo = (config.get("repo") or "").strip()
        if repo not in repos:
            raise ConnectorError("The DevLens GitHub App isn't installed on that repository.")
        secret = {"installation_id": repos[repo]}
    # Slack's bot tokens look like pasted ones, so record how this one was obtained.
    return {**secret, "oauth": True}


# --- Disconnecting -----------------------------------------------------------------------------

# Where people can see and remove DevLens's access themselves.
ACCESS_PAGES = {
    "github": "GitHub → Settings → Applications → Installed GitHub Apps",
    "jira": "id.atlassian.com → Connected apps",
    "gdrive": "myaccount.google.com/permissions",
    "slack": "Slack → Manage apps",
}


async def revoke(kind: str, secret: dict) -> bool:
    """Best effort: cancels tokens DevLens got by signing in. Returns whether the provider confirmed.

    Pasted tokens aren't revoked: they belong to whoever made them and may be used elsewhere.
    GitHub App installations and Atlassian consents can only be removed by the person, on the
    provider's own page.
    """
    if not secret.get("oauth"):
        return False
    try:
        async with Http(kind) as http:
            if kind == "slack" and secret.get("token"):
                data = (await http.request("POST", "https://slack.com/api/auth.revoke",
                                           headers={"Authorization": f"Bearer {secret['token']}"})).json()
                return bool(data.get("ok"))
            if kind == "gdrive" and (secret.get("refresh_token") or secret.get("access_token")):
                await http.request("POST", "https://oauth2.googleapis.com/revoke",
                                   data={"token": secret.get("refresh_token") or secret["access_token"]})
                return True
    except ConnectorError:
        pass  # Already revoked, or the provider is unreachable: the stored copy is deleted either way.
    return False
