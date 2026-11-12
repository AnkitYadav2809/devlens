import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from redis.exceptions import RedisError

from app.auth.dependencies import CurrentUser, get_current_user
from app.connectors import oauth
from app.connectors.base import ConnectorError
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.projects.service import require_project_access

logger = logging.getLogger("devlens")

router = APIRouter(tags=["connectors"])


def _back(**params: str) -> RedirectResponse:
    """Back to the app, which knows (from the browser session) which project and form to reopen."""
    return RedirectResponse(f"{settings.FRONTEND_URL.rstrip('/')}/oauth/return?{urlencode(params)}", status_code=303)


def _provider(name: str) -> oauth.Provider:
    provider = oauth.PROVIDERS.get(name)
    if provider is None or not provider.configured():
        raise HTTPException(status_code=404, detail="Sign-in for this source isn't set up on this server")
    return provider


@router.post("/projects/{project_id}/oauth/{provider}/start")
async def start(project_id: str, provider: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    await check_rate_limit(f"oauth:{user.id}", limit=10)
    _provider(provider)
    return {"url": await oauth.begin(provider, user_id=user.id, project_id=project_id)}


@router.get("/oauth/{provider}/callback")
async def callback(provider: str, request: Request) -> RedirectResponse:
    """Where the provider sends the browser back. No session here: the one-time state says who it is."""
    params = dict(request.query_params)
    if provider not in oauth.PROVIDERS:
        return _back(error="Unknown sign-in provider.")
    # After installing the GitHub App, GitHub returns here without our state. The app then signs
    # in again, which now finds the new installation.
    if provider == "github" and "installation_id" in params and "state" not in params:
        return _back(provider="github", installed="1")
    if params.get("error"):
        # The person declined, or the provider refused (e.g. a redirect URL mismatch).
        return _back(provider=provider, error=params.get("error_description") or params["error"])
    try:
        started = await oauth.take_state(params.get("state", ""))
    except RedisError:
        return _back(provider=provider, error="DevLens couldn't check the sign-in. Try again.")
    if not started or started["provider"] != provider:
        return _back(provider=provider, error="That sign-in link has expired or was already used. Connect again.")
    try:
        secret, account = await oauth.PROVIDERS[provider].exchange(params)
    except ConnectorError as exc:
        return _back(provider=provider, error=str(exc))
    except Exception as exc:
        logger.warning("OAuth exchange failed for %s: %s", provider, type(exc).__name__)
        return _back(provider=provider, error="The sign-in couldn't be completed. Try again.")
    grant = await oauth.save_grant(
        provider=provider, user_id=started["user_id"], project_id=started["project_id"], secret=secret, account=account,
    )
    return _back(provider=provider, grant=grant)


@router.get("/projects/{project_id}/oauth/grants/{grant_id}")
async def grant_details(project_id: str, grant_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Who signed in, and what they can pick next (channels, repositories, sites or folders)."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    try:
        grant = await oauth.load_grant(grant_id, user_id=user.id, project_id=project_id)
        options = await oauth.PROVIDERS[grant["provider"]].options(grant["secret"])
    except ConnectorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"provider": grant["provider"], "account": grant["account"], **options}
