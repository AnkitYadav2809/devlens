"""Live CI/CD status per connected GitHub repository, cached briefly.

Shared by the CI/CD view, the investigation agent and the MCP server, so page refreshes
and tool calls don't spend GitHub API quota.
"""
import json
from datetime import datetime, timezone

from sqlalchemy import select

from app.connectors import ci, github, secrets
from app.connectors.base import ConnectorError
from app.connectors.sync import SOURCES
from app.core.rate_limit import get_redis
from app.db.models import Connector
from app.db.session import SessionLocal

CACHE_SECONDS = 60


def disconnected(c: Connector) -> bool:
    return bool(SOURCES[c.kind].secret_fields) and not c.secret


async def cached_status(c: Connector) -> dict:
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
            await redis.set(key, json.dumps(out), ex=CACHE_SECONDS)
        except Exception:
            pass
        return out
    finally:
        await redis.aclose()


async def project_status(project_id: str) -> list[dict]:
    """Every connected GitHub repository's status, oldest connector first."""
    async with SessionLocal() as session:
        repos = (await session.scalars(
            select(Connector).where(Connector.project_id == project_id, Connector.kind == "github")
            .order_by(Connector.created_at)
        )).all()
    return [await cached_status(c) for c in repos if not disconnected(c)]
