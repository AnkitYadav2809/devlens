"""Against a real PostgreSQL + pgvector: migrations, and project-scoped retrieval in SQL.

Run with a database just for tests (created and emptied here):
    TEST_DATABASE_URL=postgresql+psycopg://devlens:devlens@localhost:5432/devlens_test pytest tests/integration
"""
import os
import uuid

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")

from app.core.config import settings  # noqa: E402
from app.db.models import Chunk, Document, Project  # noqa: E402
from app.db.session import SessionLocal, engine, run_migrations  # noqa: E402
from app.knowledge import retrieval  # noqa: E402


def _vector(seed: float) -> list[float]:
    """A deterministic unit-ish vector; similar seeds give similar vectors."""
    return [seed] + [0.01] * (settings.EMBEDDING_DIM - 1)


@pytest.fixture(scope="module", autouse=True)
async def fresh_schema():
    assert "test" in settings.DATABASE_URL, "Refusing to reset a database whose name doesn't mention 'test'"
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    await run_migrations()  # every migration, from empty
    yield
    await engine.dispose()


@pytest.fixture
def query_vector(monkeypatch):
    async def fake_embed(question: str) -> list[float]:
        return _vector(0.9)

    monkeypatch.setattr(retrieval.embeddings, "aembed_query", fake_embed)


async def _project_with(chunks: list[tuple[str, str, float]], source_type: str = "code") -> str:
    """A project with one document per (title, content, seed)."""
    async with SessionLocal() as session:
        project = Project(name=f"p-{uuid.uuid4().hex[:6]}")
        session.add(project)
        await session.flush()
        for title, content, seed in chunks:
            doc = Document(project_id=project.id, source_type=source_type, title=title, sanitized_content=content)
            session.add(doc)
            await session.flush()
            session.add(Chunk(document_id=doc.id, project_id=project.id, position=0, content=content,
                              embedding=_vector(seed)))
        await session.commit()
        return project.id


async def test_migrations_created_the_schema_and_pgvector():
    async with SessionLocal() as session:
        version = await session.scalar(text("SELECT version_num FROM alembic_version"))
        has_vector = await session.scalar(text("SELECT count(*) FROM pg_extension WHERE extname = 'vector'"))
    assert version and has_vector == 1


async def test_retrieval_never_crosses_projects(query_vector):
    mine = await _project_with([("a.py", "File: a.py (lines 1-3)\npool size is 5", 0.1)])
    theirs = await _project_with([("b.py", "File: b.py (lines 1-3)\nthe closest match, but someone else's", 0.9)])
    found = await retrieval.retrieve_project_evidence(project_id=mine, question="pool size", limit=10)
    assert found and all(e["content"].startswith("File: a.py") for e in found)
    assert theirs  # the nearer chunk exists, in the other project


async def test_identifiers_and_stack_frames_find_exact_chunks(query_vector):
    project = await _project_with([
        ("app/db/pool.py", "File: app/db/pool.py (lines 1-40)\ndef get_pool_size():\n    return 5", 0.1),
        ("app/db/pool.py#2", "File: app/db/pool.py (lines 41-80)\ndef acquire(timeout):\n    raise PoolTimeout()", 0.2),
        ("app/other.py", "File: app/other.py (lines 1-10)\nunrelated but nearest by vector", 0.9),
    ])
    by_name = await retrieval.retrieve_project_evidence(project_id=project, question="what does `get_pool_size` return?", limit=1)
    assert "get_pool_size" in by_name[0]["content"]
    trace = 'Traceback (most recent call last):\n  File "/srv/app/db/pool.py", line 57, in acquire\nPoolTimeout'
    by_frame = await retrieval.retrieve_project_evidence(project_id=project, question=trace, limit=1)
    assert by_frame[0]["content"].startswith("File: app/db/pool.py (lines 41-80)")


async def test_an_approval_is_recorded_once_even_when_two_arrive_together():
    import asyncio
    from datetime import datetime, timedelta, timezone

    from app.actions import service as actions
    from app.db.models import ActionRequest, DebugRun

    project_id = await _project_with([])
    async with SessionLocal() as session:
        run = DebugRun(project_id=project_id, user_id="u1", sanitized_question="q", status="awaiting_approval",
                       mode="investigate")
        session.add(run)
        await session.flush()
        req = ActionRequest(id=actions.request_id(run.id, "create_issue"), project_id=project_id, run_id=run.id,
                            kind="create_issue", status="pending", payload={"title": "t", "body": "b"},
                            requested_by="u1", expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        session.add(req)
        await session.commit()
        action_id = req.id

    results = await asyncio.gather(
        actions.decide(project_id=project_id, action_id=action_id, user_id="a", approve=True,
                       edits={"title": "edited title"}),
        actions.decide(project_id=project_id, action_id=action_id, user_id="b", approve=False),
        return_exceptions=True,
    )
    wins = [r for r in results if not isinstance(r, Exception)]
    losses = [r for r in results if isinstance(r, actions.ActionError)]
    assert len(wins) == 1 and len(losses) == 1 and losses[0].status == 409
    async with SessionLocal() as session:
        stored = await session.get(ActionRequest, action_id)
    assert stored.status in ("approved", "rejected") and stored.decided_by in ("a", "b")
