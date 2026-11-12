"""Refreshing OAuth access tokens. Connectors call these at the start of each sync."""
import time

from app.connectors.base import ConnectorError, Http
from app.core.config import settings

# Refresh an access token this long before it expires.
REFRESH_MARGIN_SECONDS = 120


async def _refresh(secret: dict, url: str, service: str, *, json_body: bool, client_id: str, client_secret: str) -> None:
    """Renew secret["access_token"] in place when it's about to expire. Rotated refresh tokens are kept."""
    if secret.get("access_token") and secret.get("expires_at", 0) > time.time() + REFRESH_MARGIN_SECONDS:
        return
    body = {
        "grant_type": "refresh_token", "refresh_token": secret.get("refresh_token", ""),
        "client_id": client_id, "client_secret": client_secret,
    }
    async with Http(service) as http:
        try:
            data = (await http.request("POST", url, **({"json": body} if json_body else {"data": body}))).json()
        except ConnectorError:
            raise ConnectorError(f"{service}: the sign-in was revoked or has expired. Reconnect this connector.")
    secret["access_token"] = data["access_token"]
    secret["expires_at"] = int(time.time()) + int(data.get("expires_in", 3600))
    # Atlassian rotates refresh tokens: the old one stops working once the new one is issued.
    if data.get("refresh_token"):
        secret["refresh_token"] = data["refresh_token"]


async def refresh_atlassian(secret: dict) -> None:
    await _refresh(secret, "https://auth.atlassian.com/oauth/token", "Jira", json_body=True,
                   client_id=settings.ATLASSIAN_CLIENT_ID, client_secret=settings.ATLASSIAN_CLIENT_SECRET)


async def refresh_google(secret: dict) -> None:
    await _refresh(secret, "https://oauth2.googleapis.com/token", "Google", json_body=False,
                   client_id=settings.GOOGLE_CLIENT_ID, client_secret=settings.GOOGLE_CLIENT_SECRET)


def expiring(data: dict) -> dict:
    return {
        "access_token": data["access_token"], "refresh_token": data.get("refresh_token", ""),
        "expires_at": int(time.time()) + int(data.get("expires_in", 3600)),
    }
