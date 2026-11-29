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


async def test_incident_from_a_debug_run_follows_its_fix():
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import select

    from app.db.models import ActionRequest, DebugRun, Incident, IncidentEvent
    from app.incidents import linking

    project_id = await _project_with([("ci.yml", "File: ci.yml (lines 1-3)\nrun: pytest", 0.1)])
    async with SessionLocal() as session:
        doc_id = (await session.scalars(select(Document.id).where(Document.project_id == project_id))).first()
        run = DebugRun(project_id=project_id, user_id="u1", sanitized_question="Why is CI failing?", status="supported",
                       mode="quick", report={"summary": "pytest can't import opentelemetry", "likely_causes": [
                           {"cause": "SDK not installed in CI", "evidence": [{"document_id": doc_id, "excerpt": "run: pytest"}]}]})
        session.add(run)
        await session.flush()
        fix = ActionRequest(project_id=project_id, run_id=run.id, kind="open_pr", status="done", requested_by="u1",
                            decided_by="u1", payload={"source_kind": "debug_run", "source_id": run.id, "title": "Install SDK"},
                            result={"stage": "checks", "pr_number": 7, "pr_url": "u", "opened_at": datetime.now(timezone.utc).isoformat()},
                            expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        session.add(fix)
        await session.commit()
        run_id, fix_id = run.id, fix.id

    incident, new = await linking.attach(project_id=project_id, user_id="u1", kind="debug_run", ref_id=run_id)
    assert new and incident.title == "pytest can't import opentelemetry" and incident.document_ids == [doc_id]
    again, new_again = await linking.attach(project_id=project_id, user_id="u1", kind="debug_run", ref_id=run_id,
                                            incident_id=incident.id)
    assert not new_again  # linking twice adds nothing

    async with SessionLocal() as session:
        fix = await session.get(ActionRequest, fix_id)
    fix.result = {**fix.result, "stage": "deployed"}
    await linking.on_fix_stage(fix, "deployed")  # found through the debug run it came from
    async with SessionLocal() as session:
        await session.execute(Incident.__table__.update().where(Incident.id == incident.id).values(status="resolved"))
        await session.commit()
    await linking.on_regression(fix, {"title": "CI failure: CI / tests", "signature": "modulenotfounderror", "document_id": None})

    async with SessionLocal() as session:
        events = (await session.scalars(select(IncidentEvent.description).where(IncidentEvent.incident_id == incident.id)
                                        .order_by(IncidentEvent.position))).all()
        reopened = await session.get(Incident, incident.id)
    assert events[0] == "Reported: Why is CI failing?" and "DevLens analysis: SDK not installed in CI" in events
    assert "Fix pull request #7 deployed: the runs on the merge commit passed" in events
    assert events[-1].startswith("The error came back in CI") and reopened.status == "open"
    assert len(events) == len(set(events))


async def test_notifications_reach_members_only_and_count_unread():
    from sqlalchemy import func, select

    from app.db.models import Notification, ProjectMember, User
    from app.notifications import service as notifications

    project_id = await _project_with([])
    async with SessionLocal() as session:
        admin = User(email=f"a-{uuid.uuid4().hex[:6]}@example.com", password_hash="x")
        member = User(email=f"m-{uuid.uuid4().hex[:6]}@example.com", password_hash="x")
        outsider = User(email=f"o-{uuid.uuid4().hex[:6]}@example.com", password_hash="x")
        session.add_all([admin, member, outsider])
        await session.flush()
        session.add_all([ProjectMember(project_id=project_id, user_id=admin.id, role="admin"),
                         ProjectMember(project_id=project_id, user_id=member.id, role="member")])
        await session.commit()
        ids = (admin.id, member.id, outsider.id)

    assert await notifications.members(project_id, min_role="admin") == [ids[0]]
    assert sorted(await notifications.members(project_id, exclude=[ids[0]])) == [ids[1]]
    sent = await notifications.notify([ids[0], ids[1], ids[2], ids[1]], kind="incident_opened", project_id=project_id,
                                      title="Incident opened: checkout 500s", link=f"/projects/{project_id}/incidents/x")
    assert sent == 2  # the outsider isn't a member; duplicates collapse
    async with SessionLocal() as session:
        unread = await session.scalar(select(func.count()).select_from(Notification).where(
            Notification.user_id == ids[1], Notification.read_at.is_(None)))
    assert unread == 1


async def test_team_agent_never_sends_names_and_actions_run_once(monkeypatch):
    import asyncio

    from sqlalchemy import select

    from app.db.models import ProjectMember, Task, User
    from app.team import agent, service as team

    project_id = await _project_with([])
    async with SessionLocal() as session:
        asha = User(email=f"asha-{uuid.uuid4().hex[:5]}@example.com", password_hash="x", display_name="Asha Verma")
        ravi = User(email=f"ravi-{uuid.uuid4().hex[:5]}@example.com", password_hash="x", display_name="Ravi Kumar")
        session.add_all([asha, ravi])
        await session.flush()
        session.add_all([ProjectMember(project_id=project_id, user_id=asha.id, role="admin"),
                         ProjectMember(project_id=project_id, user_id=ravi.id, role="member")])
        await session.commit()
        asha_id, ravi_id = asha.id, ravi.id

    queued = []

    async def no_queue(*a, **k):
        queued.append(a)

    monkeypatch.setattr(team.jobs, "enqueue", no_queue)
    general = (await team.channels(project_id, asha_id))[0]["id"]
    await team.post(project_id, general, ravi_id, "Checkout is down again, Asha Verma knows the pool settings")
    ask = await team.post(project_id, general, asha_id, "@devlens summarize and ask Ravi Kumar to raise the pool size",
                          mentions=["devlens", ravi_id])
    assert queued and queued[0][0] == "team_agent"

    sent = {}

    class FakeModel:
        async def ainvoke(self, messages):
            sent["prompt"] = messages[0][1]
            handle = agent._handles({asha_id: "Asha Verma", ravi_id: "Ravi Kumar"})[ravi_id]
            return SimpleNamespace(content='{"reply": "Checkout is down; ' + handle + ' can raise the pool.", '
                                           '"action": {"type": "assign_task", "assignee": "' + handle + '", '
                                           '"title": "Raise the pool size", "due": null}}')

    async def no_knowledge(**k):
        return []

    from types import SimpleNamespace
    monkeypatch.setattr(agent, "llm", FakeModel())
    monkeypatch.setattr(agent, "retrieve_project_evidence", no_knowledge)
    await agent.respond(ask["id"])
    assert "Asha" not in sent["prompt"] and "Ravi" not in sent["prompt"] and "Verma" not in sent["prompt"]

    reply = (await team.messages(project_id, general, asha_id))[-1]
    assert reply["user_id"] is None and reply["body"] == "Checkout is down; Ravi Kumar can raise the pool."
    assert reply["action"]["status"] == "pending" and reply["action"]["summary"] == 'Assign Ravi Kumar: "Raise the pool size"'

    results = await asyncio.gather(agent.carry_out(project_id, reply["id"], asha_id, True),
                                   agent.carry_out(project_id, reply["id"], ravi_id, True), return_exceptions=True)
    assert sum(1 for r in results if not isinstance(r, Exception)) == 1
    async with SessionLocal() as session:
        made = (await session.scalars(select(Task).where(Task.project_id == project_id))).all()
    assert len(made) == 1 and made[0].assignee_id == ravi_id
