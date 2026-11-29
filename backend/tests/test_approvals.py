"""Pausing for approval with real LangGraph interrupts (in-memory checkpointer)."""
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.agent import graph as agent
from app.agent.graph import InvestigateState
from app.debugging import runner


class FakeActions:
    """Stands in for the database: one request per run; the decision is set from outside."""

    def __init__(self):
        self.request = None
        self.filed = 0
        self.run_status = []

    async def ensure_issue_request(self, *, project_id, run_id, user_id):
        if self.request is None:
            self.request = SimpleNamespace(id=f"req-{run_id}", status="pending")
        return self.request

    def public(self, req):
        return {"action_id": req.id, "status": req.status}

    async def set_run_status(self, run_id, status):
        self.run_status.append(status)

    async def carry_out(self, action_id):
        if self.request.status == "approved":
            self.filed += 1
            self.request.status = "done"
        return {"action_id": action_id, "status": self.request.status}


@pytest.fixture
def fake(monkeypatch):
    f = FakeActions()
    monkeypatch.setattr(agent, "actions", f)
    return f


def _graph(saver):
    g = StateGraph(InvestigateState)

    async def finish(state):
        return {"status": "supported", "report": {"summary": "s", "likely_causes": [{"cause": "c"}]}}

    g.add_node("finish", finish)
    g.add_node("propose_issue", agent.propose_issue)
    g.add_edge(START, "finish")
    g.add_edge("finish", "propose_issue")
    g.add_edge("propose_issue", END)
    return g.compile(checkpointer=saver)


class Saver(InMemorySaver):
    deleted: list = []

    async def adelete_thread(self, thread_id):
        self.deleted.append(thread_id)
        await super().adelete_thread(thread_id)


async def _run(graph, saver, events, **kw):
    async def collect(e):
        events.append(e)

    return await runner.run_graph(graph, saver, project_id="p", user_id="u", run_id="r1", question="why?",
                                  mode="investigate", on_event=collect, **kw)


async def test_the_run_pauses_and_nothing_is_filed_until_approved(fake):
    saver = Saver()
    saver.deleted = []
    graph = _graph(saver)
    events = []
    paused = await _run(graph, saver, events, propose_issue=True)
    assert paused["status"] == "awaiting_approval"
    assert [e["event"] for e in events] == ["approval"]
    assert fake.filed == 0 and saver.deleted == []  # checkpoint kept to resume from
    assert (await graph.aget_state({"configurable": {"thread_id": "r1"}})).next == ("propose_issue",)

    fake.request.status = "approved"  # a member approved
    done = await _run(graph, saver, events, resume=True)
    assert done["status"] == "supported" and fake.filed == 1
    assert events[-1] == {"event": "action", "action_id": "req-r1", "status": "done"}
    assert saver.deleted == ["r1"] and fake.run_status == ["awaiting_approval", "supported"]

    # A second resume (a retried job) can't file again.
    await fake.carry_out("req-r1")
    assert fake.filed == 1


async def test_a_rejected_proposal_is_never_filed(fake):
    saver = Saver()
    graph = _graph(saver)
    events = []
    await _run(graph, saver, events, propose_issue=True)
    fake.request.status = "rejected"
    done = await _run(graph, saver, events, resume=True)
    assert done["status"] == "supported" and fake.filed == 0
    assert events[-1]["status"] == "rejected"


async def test_no_proposal_unless_asked(fake):
    saver = Saver()
    events = []
    done = await _run(_graph(saver), saver, events, propose_issue=False)
    assert done["status"] == "supported" and fake.request is None and events == []
