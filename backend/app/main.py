import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.routing import Route

from app.agent.graph import build_investigate_graph
from app.ai.checkpointing import open_checkpointer
from app.ai.graph import build_debug_graph
from app.api.v1.actions import router as actions_router
from app.api.v1.auth import router as auth_router
from app.api.v1.chat import router as chat_router
from app.api.v1.connectors import router as connectors_router
from app.api.v1.debug import recover_in_process, router as debug_router
from app.api.v1.evals import router as evals_router
from app.api.v1.feedback import router as feedback_router
from app.api.v1.imports import router as imports_router
from app.api.v1.incidents import router as incidents_router
from app.api.v1.postmortems import router as postmortems_router
from app.api.v1.issues import router as issues_router
from app.api.v1.learning import router as learning_router
from app.api.v1.mcp_access import router as mcp_access_router
from app.api.v1.activity import router as activity_router
from app.api.v1.home import router as home_router
from app.api.v1.search import router as search_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.media import router as media_router
from app.api.v1.insights import router as insights_router
from app.api.v1.overview import router as overview_router
from app.api.v1.invites import router as invites_router
from app.api.v1.oauth import router as oauth_router
from app.api.v1.projects import router as projects_router
from app.api.v1.system import router as system_router
from app.api.v1.team import router as team_router
from app.core import jobs
from app.core.config import settings
from app.core.errors import register_error_handlers
from app.core.rate_limit import get_redis
from app.core.telemetry import RequestContextMiddleware, setup_logging, setup_tracing
from app.db.session import SessionLocal, engine, run_migrations
from app.mcp_server import mcp_endpoint


def _warm_up() -> None:
    from app.media import tts
    from app.privacy.service import sanitize

    try:
        sanitize("Warm-up: Alice in Berlin.")  # loads the name model (seconds, once)
        if tts.available():
            tts._voice()
    except Exception as exc:  # warming up is only an optimisation
        logging.getLogger("devlens").warning("Warm-up skipped: %s", type(exc).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    for name in ("NAME_HASH_KEY", "CONNECTOR_SECRET_KEY", "CHECKPOINT_SECRET_KEY"):
        if not getattr(settings, name):
            # Derived from JWT_SECRET instead: rotating that would then silently break redaction
            # of known names, or every connector's stored token.
            logging.getLogger("devlens").warning("%s is not set; set it so rotating JWT_SECRET is safe", name)
    await run_migrations()
    # Load the voice and the redaction model in the background, so the first spoken answer (and the
    # first redaction) doesn't wait seconds for them. Startup doesn't wait for this.
    warmup = asyncio.create_task(asyncio.to_thread(_warm_up))
    async with open_checkpointer() as checkpointer:
        app.state.checkpointer = checkpointer
        app.state.debug_graph = build_debug_graph(checkpointer)
        app.state.investigate_graph = build_investigate_graph(checkpointer)
        try:
            await recover_in_process(app)
        except Exception as exc:  # a run left behind must not stop the API from starting
            logging.getLogger("devlens").warning("Interrupted runs not restarted: %s", type(exc).__name__)
        try:
            async with mcp_endpoint.running():
                yield
        finally:
            await jobs.close()
            await get_redis().aclose()


setup_logging()
app = FastAPI(title="DevLens", lifespan=lifespan)
register_error_handlers(app)
app.add_middleware(RequestContextMiddleware)
setup_tracing("devlens-api", app=app, engine=engine)
app.include_router(auth_router, prefix="/api/v1")
app.include_router(projects_router, prefix="/api/v1")
app.include_router(home_router, prefix="/api/v1")
app.include_router(search_router, prefix="/api/v1")
app.include_router(activity_router, prefix="/api/v1")
app.include_router(imports_router, prefix="/api/v1")
app.include_router(debug_router, prefix="/api/v1")
app.include_router(actions_router, prefix="/api/v1")
app.include_router(invites_router, prefix="/api/v1")
app.include_router(chat_router, prefix="/api/v1")
app.include_router(feedback_router, prefix="/api/v1")
app.include_router(insights_router, prefix="/api/v1")
app.include_router(evals_router, prefix="/api/v1")
app.include_router(incidents_router, prefix="/api/v1")
app.include_router(postmortems_router, prefix="/api/v1")
app.include_router(issues_router, prefix="/api/v1")
app.include_router(learning_router, prefix="/api/v1")
app.include_router(overview_router, prefix="/api/v1")
app.include_router(connectors_router, prefix="/api/v1")
app.include_router(system_router, prefix="/api/v1")
app.include_router(team_router, prefix="/api/v1")
app.include_router(oauth_router, prefix="/api/v1")
app.include_router(mcp_access_router, prefix="/api/v1")
app.include_router(notifications_router, prefix="/api/v1")
app.include_router(media_router, prefix="/api/v1")
# MCP for AI tools (Claude Code, Cursor...): personal-token auth, read-only, redacted.
for _path in ("/mcp", "/mcp/"):
    app.router.routes.append(Route(_path, endpoint=mcp_endpoint, methods=["GET", "POST", "DELETE"]))


@app.get("/health")
async def health():
    """Liveness: the process is up. Container health checks and uptime monitors use this."""
    return {"status": "ok"}


@app.get("/ready")
async def ready():
    """Readiness: the database and Redis answer. 503 while either is down."""
    checks = {}
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = type(exc).__name__
    try:
        await get_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = type(exc).__name__
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "unavailable", **checks}, status_code=200 if ok else 503)
