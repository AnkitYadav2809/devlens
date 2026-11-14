import json
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.auth.dependencies import CurrentUser, get_current_user
from app.connectors import ci, github, oauth, secrets
from app.connectors.base import ConnectorError
from app.connectors.code import allowed_roots, list_folders
from app.connectors.sync import SOURCES, save_secret_if_changed, start
from app.core.config import settings
from app.core.rate_limit import check_rate_limit, get_redis
from app.db.models import AuditEvent, Connector, Document
from app.db.session import SessionLocal
from app.projects.service import require_project_access

router = APIRouter(prefix="/projects", tags=["connectors"])

Kind = Literal["slack", "github", "jira", "gdrive", "code"]
# Settings that are lists in the source, typed as comma-separated text in the UI.
LIST_FIELDS = ("channels", "projects")


class ConnectorIn(BaseModel):
    kind: Kind
    name: str = Field(min_length=1, max_length=200)
    config: dict = Field(default_factory=dict)
    secret: dict[str, str] = Field(default_factory=dict)
    auto_sync: bool = True
    # From "Connect with…": a sign-in to use instead of a pasted token.
    grant_id: str | None = None


class ConnectorPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    config: dict | None = None
    # Only the fields entered; the rest of the saved secret is kept.
    secret: dict[str, str] | None = None
    auto_sync: bool | None = None
    # Reconnect with a new sign-in.
    grant_id: str | None = None


class ConnectorOut(BaseModel):
    id: str
    kind: str
    name: str
    config: dict
    auto_sync: bool
    status: str
    progress: str | None
    last_error: str | None
    last_synced_at: datetime | None
    documents: int
    secret_fields: list[str]
    # How it's connected: "oauth" (signed in with the provider), "token" (pasted) or "none".
    auth: str
    created_at: datetime


def _clean_config(config: dict) -> dict:
    out = {}
    for key, value in config.items():
        if key in LIST_FIELDS and isinstance(value, str):
            value = [v.strip() for v in value.split(",") if v.strip()]
        out[key] = value
    return out


def _auth(c: Connector) -> str:
    if not c.secret:
        return "none"
    try:
        secret = secrets.decrypt(c.secret)
    except ValueError:
        return "token"
    return "oauth" if secret.get("oauth") else "token"


def _out(c: Connector, documents: int) -> ConnectorOut:
    return ConnectorOut(
        id=c.id, kind=c.kind, name=c.name, config=c.config, auto_sync=c.auto_sync, status=c.status,
        progress=c.progress, last_error=c.last_error, last_synced_at=c.last_synced_at, documents=documents,
        secret_fields=list(SOURCES[c.kind].secret_fields), auth=_auth(c), created_at=c.created_at,
    )


async def _test(kind: str, config: dict, secret: dict) -> str:
    try:
        return await SOURCES[kind].test(config, secret)
    except ConnectorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


async def _from_grant(grant_id: str, *, user_id: str, project_id: str, kind: str, config: dict) -> dict:
    try:
        grant = await oauth.load_grant(grant_id, user_id=user_id, project_id=project_id, provider=kind)
        return await oauth.finish_secret(kind, grant["secret"], config)
    except ConnectorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _disconnected(c: Connector) -> bool:
    return bool(SOURCES[c.kind].secret_fields) and not c.secret


DISCONNECTED = "Disconnected. Reconnect it (Edit) before syncing."


async def _get(session, project_id: str, connector_id: str) -> Connector:
    c = await session.scalar(select(Connector).where(Connector.id == connector_id, Connector.project_id == project_id))
    if c is None:
        raise HTTPException(status_code=404, detail="Connector not found")
    return c


@router.get("/{project_id}/connector-kinds")
async def connector_kinds(project_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id)
    return {
        "kinds": {k: {"label": s.label, "secret_fields": list(s.secret_fields)} for k, s in SOURCES.items()},
        "code_roots": [str(r) for r in allowed_roots()],
        # Sources with a "Connect with…" button on this server.
        "oauth": oauth.configured(),
        "sync_minutes": settings.CONNECTOR_SYNC_MINUTES,
    }


@router.get("/{project_id}/code-folders")
async def code_folders(project_id: str, path: str | None = None, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Folders on this server a "Code folder" connector can read, for the folder picker."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    try:
        return list_folders(path)
    except ConnectorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


CI_CACHE_SECONDS = 60


async def _ci_status(c: Connector) -> dict:
    """One repository's CI/CD status, cached briefly so page refreshes don't spend API quota."""
    key = f"ci:{c.id}"
    redis = get_redis()
    try:
        try:
            if cached := await redis.get(key):
                return json.loads(cached)
        except Exception:
            pass  # without Redis it's just not cached
        out = {"connector_id": c.id, "name": c.name, "repo": c.config.get("repo"),
               "fetched_at": datetime.now(timezone.utc).isoformat()}
        try:
            async with await github.client(secrets.decrypt(c.secret)) as gh:
                out.update(await ci.status(gh, github._repo(c.config)))
        except (ConnectorError, ValueError) as exc:
            out.update({"runs": [], "environments": [], "errors": {"connection": str(exc)}})
        try:
            await redis.set(key, json.dumps(out), ex=CI_CACHE_SECONDS)
        except Exception:
            pass
        return out
    finally:
        await redis.aclose()


@router.get("/{project_id}/ci")
async def ci_status(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    """Latest workflow runs and what's deployed where, for each connected GitHub repository."""
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"ci:{user.id}", limit=30)
    async with SessionLocal() as session:
        repos = (await session.scalars(
            select(Connector).where(Connector.project_id == project_id, Connector.kind == "github")
            .order_by(Connector.created_at)
        )).all()
    return [await _ci_status(c) for c in repos if not _disconnected(c)]


@router.get("/{project_id}/connectors", response_model=list[ConnectorOut])
async def list_connectors(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[ConnectorOut]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = await session.execute(
            select(Connector, func.count(Document.id))
            .outerjoin(Document, Document.connector_id == Connector.id)
            .where(Connector.project_id == project_id)
            .group_by(Connector.id)
            .order_by(Connector.created_at)
        )
        return [_out(c, n) for c, n in rows]


@router.post("/{project_id}/connectors", response_model=ConnectorOut, status_code=201)
async def create_connector(project_id: str, body: ConnectorIn, user: CurrentUser = Depends(get_current_user)) -> ConnectorOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    await check_rate_limit(f"connector:{user.id}", limit=10)
    config = _clean_config(body.config)
    if body.grant_id:
        secret = await _from_grant(body.grant_id, user_id=user.id, project_id=project_id, kind=body.kind, config=config)
    else:
        secret = {k: v.strip() for k, v in body.secret.items() if k in SOURCES[body.kind].secret_fields and v.strip()}
        missing = [f for f in SOURCES[body.kind].secret_fields if f not in secret]
        if missing:
            raise HTTPException(status_code=422, detail=f"Enter the {', '.join(missing).replace('_', ' ')}.")
    # Fail now, with a clear message, rather than on the first sync.
    await _test(body.kind, config, secret)
    async with SessionLocal() as session:
        c = Connector(
            project_id=project_id, kind=body.kind, name=body.name.strip(), config=config,
            secret=secrets.encrypt(secret) if secret else None, cursor={}, auto_sync=body.auto_sync,
            status="idle", created_by=user.id,
        )
        session.add(c)
        await session.flush()
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="connector_added", details={"connector_id": c.id, "kind": c.kind},
        ))
        await session.commit()
        await session.refresh(c)
    if body.grant_id:
        await oauth.drop_grant(body.grant_id)
    await start(c.id)
    c.status = "queued"
    return _out(c, 0)


@router.patch("/{project_id}/connectors/{connector_id}", response_model=ConnectorOut)
async def update_connector(
    project_id: str, connector_id: str, body: ConnectorPatch, user: CurrentUser = Depends(get_current_user)
) -> ConnectorOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        c = await _get(session, project_id, connector_id)
        was_disconnected = _disconnected(c)
        if body.config is not None or body.secret or body.grant_id:
            config = _clean_config(body.config) if body.config is not None else c.config
            if body.grant_id:
                secret = await _from_grant(body.grant_id, user_id=user.id, project_id=project_id, kind=c.kind, config=config)
            else:
                try:
                    secret = {**secrets.decrypt(c.secret), **{k: v.strip() for k, v in (body.secret or {}).items() if v.strip()}}
                except ValueError:
                    secret = {k: v.strip() for k, v in (body.secret or {}).items() if v.strip()}
            await _test(c.kind, config, secret)
            if config != c.config:
                # Different channels or a different repository: start the history over.
                c.cursor = {}
            c.config, c.secret = config, secrets.encrypt(secret) if secret else None
        if body.name is not None:
            c.name = body.name.strip()
        if body.auto_sync is not None:
            c.auto_sync = body.auto_sync
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="connector_updated", details={"connector_id": c.id},
        ))
        await session.commit()
        await session.refresh(c)
        documents = await session.scalar(select(func.count(Document.id)).where(Document.connector_id == c.id))
    if body.grant_id:
        await oauth.drop_grant(body.grant_id)
    if was_disconnected and not _disconnected(c):
        # Reconnected: catch up straight away.
        await start(c.id)
        c.status = "queued"
    return _out(c, documents)


@router.post("/{project_id}/connectors/{connector_id}/test")
async def test_connector(project_id: str, connector_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    await check_rate_limit(f"connector:{user.id}", limit=10)
    async with SessionLocal() as session:
        c = await _get(session, project_id, connector_id)
    if _disconnected(c):
        raise HTTPException(status_code=409, detail=DISCONNECTED)
    try:
        secret = secrets.decrypt(c.secret)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    before = dict(secret)
    try:
        return {"message": await _test(c.kind, c.config, secret)}
    finally:
        await save_secret_if_changed(c.id, before, secret)


@router.post("/{project_id}/connectors/{connector_id}/sync", response_model=ConnectorOut)
async def sync_connector(project_id: str, connector_id: str, user: CurrentUser = Depends(get_current_user)) -> ConnectorOut:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"connector:{user.id}", limit=10)
    async with SessionLocal() as session:
        c = await _get(session, project_id, connector_id)
        if c.status in ("queued", "syncing"):
            raise HTTPException(status_code=409, detail="This connector is already syncing")
        if _disconnected(c):
            raise HTTPException(status_code=409, detail=DISCONNECTED)
    await start(connector_id)
    async with SessionLocal() as session:
        c = await _get(session, project_id, connector_id)
        documents = await session.scalar(select(func.count(Document.id)).where(Document.connector_id == c.id))
        return _out(c, documents)


@router.post("/{project_id}/connectors/{connector_id}/disconnect")
async def disconnect_connector(project_id: str, connector_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Deletes the saved credentials and stops syncing, but keeps what was already synced."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    await check_rate_limit(f"connector:{user.id}", limit=10)
    async with SessionLocal() as session:
        c = await _get(session, project_id, connector_id)
        if not SOURCES[c.kind].secret_fields:
            raise HTTPException(status_code=422, detail="A code folder has no sign-in to disconnect. Remove it instead.")
        if c.status == "syncing":
            raise HTTPException(status_code=409, detail="Wait for the sync to finish, then disconnect.")
        try:
            secret = secrets.decrypt(c.secret)
        except ValueError:
            secret = {}
        c.secret, c.auto_sync, c.status, c.progress, c.last_error = None, False, "idle", None, None
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="connector_disconnected",
            details={"connector_id": c.id, "kind": c.kind},
        ))
        await session.commit()
        await session.refresh(c)
        documents = await session.scalar(select(func.count(Document.id)).where(Document.connector_id == c.id))
    revoked = await oauth.revoke(c.kind, secret)
    label = SOURCES[c.kind].label
    if revoked:
        message = f"Disconnected, and {label} cancelled DevLens's access."
    elif secret.get("oauth"):
        message = (f"Disconnected. To remove DevLens's access on {label}'s side too, "
                   f"open {oauth.ACCESS_PAGES.get(c.kind, label)}.")
    else:
        message = "Disconnected. The token was deleted from DevLens; revoke it where you created it if you no longer need it."
    return {"connector": _out(c, documents).model_dump(mode="json"), "message": message}


@router.delete("/{project_id}/connectors/{connector_id}", status_code=204)
async def delete_connector(project_id: str, connector_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    """Removes the connector and everything it synced."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        c = await _get(session, project_id, connector_id)
        await session.delete(c)
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="connector_removed", details={"connector_id": connector_id, "kind": c.kind},
        ))
        await session.commit()
    return Response(status_code=204)
