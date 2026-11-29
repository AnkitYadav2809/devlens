"""The investigation agent: a LangGraph loop that chooses its own tools, then reports.

    sanitize → kickoff → plan ⇄ act → analyze → verify quotes → verify claims → finish → save

kickoff always runs a broad search and a postmortem lookup (no model call needed). Then
the model picks up to AGENT_MAX_STEPS more tools, one at a time, from a fixed read-only
menu (app/agent/tools.py), seeing short summaries of what each found. Whatever it found
becomes the evidence for the same analysis and verification the quick debug graph uses,
so its answer is held to the same standard: quotes must be verbatim, claims must be backed.

Privacy is unchanged: the question is redacted at the API, knowledge at import, live data in
the tools, and model output before it enters state. The tools can't write anything.
"""
import asyncio
import json
import logging
import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.actions import service as actions
from app.agent import tools
from app.ai.graph import (
    analyze_issue,
    emit,
    sanitize_input,
    status,
    verify_claims,
    verify_findings,
)
from app.ai.llm import model_for
from app.ai.prompts import agent_prompt
from app.ai.usage import usage_scope
from app.core.config import settings
from app.core.telemetry import traced_node
from app.debugging.service import finish_debug_run
from app.knowledge.retrieval import Evidence, fit_to_context
from app.privacy.service import sanitize

logger = logging.getLogger("devlens")

# Choosing the next tool is a short JSON answer: a small, fast model does (OLLAMA_MODEL_PLAN).
json_llm = model_for("plan", json=True)

TOOLS = ("search", "search_code", "search_history", "read_document", "ci_status", "incidents", "past_postmortems")
LABELS = {
    "search": "Searched everything",
    "search_code": "Searched the code",
    "search_history": "Searched commits and deploys",
    "read_document": "Read a document",
    "ci_status": "Checked CI/CD",
    "incidents": "Checked recent incidents",
    "past_postmortems": "Checked past postmortems",
}
KICKOFF_SEARCH = 5
STEP_SEARCH = 4
# What the planner sees of each document found: enough to judge it, short enough for a CPU.
PREVIEW_CHARS = 160
MAX_FOUND_SHOWN = 14
READ_EVIDENCE_CHARS = 2500
# Of each step's evidence, this much is kept first, so one broad search can't crowd out the rest.
PER_STEP_FIRST = 2


class InvestigateState(TypedDict, total=False):
    project_id: str
    user_id: str
    run_id: str
    question: str
    # Everything found, tagged with the step that found it.
    found: list[dict]
    evidence: list[Evidence]
    steps: list[dict]
    decisions: int
    next: dict | None
    retrieval_attempts: int
    report: dict[str, Any] | None
    error: str | None
    status: str
    # The person asked for the finished report to be proposed as an issue, for their approval.
    propose_issue: bool


def _one_line(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _labels(found: list[dict]) -> dict[str, str]:
    """D1, D2… for each document, in the order first found: short ids a small model copies reliably."""
    out: dict[str, str] = {}
    for f in found:
        if not f["document_id"].startswith("tool:") and f["document_id"] not in out:
            out[f["document_id"]] = f"D{len(out) + 1}"
    return out


def _step_event(step: dict, state: str) -> None:
    emit({"event": "agent_step", "state": state, **step})


async def _run_tool(state: InvestigateState, tool: str, arg: str, n: int) -> tuple[list[dict], str]:
    """Run one tool. Returns what it found (as evidence, tagged with the step) and a summary line."""
    project_id = state["project_id"]

    def tag(items: list[Evidence]) -> list[dict]:
        return [{**e, "step": n} for e in items]

    if tool in ("search", "search_code", "search_history"):
        kinds = {"search_code": ["code"], "search_history": ["commit", "ci"]}.get(tool)
        query = arg or state["question"]
        found = await tools.search(project_id, query, source_types=kinds, limit=KICKOFF_SEARCH if n == 1 else STEP_SEARCH)
        docs = len({e["document_id"] for e in found})
        return tag(found), f"{len(found)} passage{'s' * (len(found) != 1)} from {docs} source{'s' * (docs != 1)}"
    if tool == "read_document":
        by_label = {v: k for k, v in _labels(state.get("found") or []).items()}
        document_id = by_label.get(arg.strip().upper().strip("[]"), arg.strip())
        doc = await tools.read_document(project_id, document_id)
        if doc is None:
            return [], "No such document"
        # The part after what search already showed is what's new; start at the top otherwise.
        content = doc["content"][:READ_EVIDENCE_CHARS]
        return tag([Evidence(document_id=doc["document_id"], chunk_id=f"read:{doc['document_id']}", content=content,
                             title=doc["title"], source_type=doc["source_type"])]), f"{doc['title']} ({len(content):,} characters)"
    if tool == "ci_status":
        repos = await tools.ci_status(project_id)
        if not repos:
            return [], "No GitHub repository connected"
        lines = []
        for r in repos:
            lines.append(f"Repository {r.get('repo')}:")
            for e in r.get("environments") or []:
                live = f" (live: {e['live']['sha']})" if e.get("live") else ""
                lines.append(f"- deployment {e['environment']}: {e['state']} {e.get('sha')} at {e.get('created_at')}{live}")
            for run in (r.get("runs") or [])[:8]:
                lines.append(f"- run {run['workflow']}: {run['state']} on {run.get('branch')} {run.get('sha')} at "
                             f"{run.get('started_at')}: {run.get('title')}")
            for part, why in (r.get("errors") or {}).items():
                lines.append(f"- {part} unavailable: {why}")
        text = "\n".join(lines)
        return tag([Evidence(document_id="tool:ci_status", chunk_id=f"step-{n}", content=text,
                             title="CI/CD status (live)", source_type="ci")]), f"{len(repos)} repositor{'ies' if len(repos) != 1 else 'y'}"
    if tool == "incidents":
        items = await tools.incidents(project_id, limit=8)
        if not items:
            return [], "No incidents"
        text = "\n".join(f"- [{i['status']}, {i['severity'] or 'no severity'}] {i['title']} (opened {i['created_at']})"
                         + (f": {i['summary']}" if i["summary"] else "") for i in items)
        return tag([Evidence(document_id="tool:incidents", chunk_id=f"step-{n}", content=text,
                             title="Recent incidents", source_type="incident")]), f"{len(items)} incident{'s' * (len(items) != 1)}"
    if tool == "past_postmortems":
        items = await tools.similar_postmortems(project_id, arg or state["question"])
        if not items:
            return [], "None similar"
        text = "\n\n".join(f"Postmortem: {p['title']} ({p['confidence']} match)\nRoot cause: {p['root_cause'] or '-'}\n"
                           f"Resolution: {p['resolution'] or '-'}" for p in items)
        return tag([Evidence(document_id="tool:postmortems", chunk_id=f"step-{n}", content=text,
                             title="Similar past postmortems", source_type="postmortem")]), f"{len(items)} similar"
    raise ValueError(f"Unknown tool {tool}")


async def _do(state: InvestigateState, tool: str, arg: str, thought: str | None) -> InvestigateState:
    steps = list(state.get("steps") or [])
    n = len(steps) + 1
    step = {"n": n, "tool": tool, "label": LABELS[tool], "input": arg, "thought": thought}
    _step_event(step, "active")
    try:
        found, summary = await _run_tool(state, tool, arg, n)
    except Exception as exc:
        logger.warning("Agent tool %s failed: %s", tool, type(exc).__name__)
        found, summary = [], "Failed"
    known = {f["chunk_id"] for f in state.get("found") or []}
    new = [f for f in found if f["chunk_id"] not in known]
    if found and not new:
        summary = f"Nothing new ({summary}, all seen already)"
    elif len(new) < len(found):
        summary = f"{summary}, {len(found) - len(new)} seen already"
    step = {**step, "summary": summary,
            "sources": list(dict.fromkeys(f.get("title") or "" for f in new))[:6]}
    _step_event(step, "done")
    return {"steps": [*steps, step], "found": [*(state.get("found") or []), *new]}


async def kickoff(state: InvestigateState) -> InvestigateState:
    """Two lookups that are always worth doing, without spending a model call on choosing them."""
    state = {**state, **await _do(state, "search", state["question"], None)}
    return {**await _do(state, "past_postmortems", state["question"], None), "decisions": 0}


def _done_lines(steps: list[dict]) -> str:
    return "\n".join(
        f"{s['n']}. {s['tool']}({json.dumps(s['input'] or '')}) → {s['summary']}" for s in steps
    ) or "nothing yet"


def _found_lines(found: list[dict]) -> str:
    labels = _labels(found)
    lines, seen = [], set()
    for f in found:
        key = labels.get(f["document_id"], f["document_id"])
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"[{key}] {f.get('title', '')} ({f.get('source_type', 'doc')}): {_one_line(f['content'], PREVIEW_CHARS)}")
    return "\n".join(lines[:MAX_FOUND_SHOWN]) or "nothing yet"


def parse_decision(text: str) -> dict | None:
    """The model's {"tool", "input", "thought"}, or None when it isn't usable."""
    try:
        data = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    tool = str(data.get("tool") or "").strip().lower().replace(" ", "_")
    if tool not in (*TOOLS, "finish"):
        return None
    arg = data.get("input")
    return {
        "tool": tool,
        "input": _one_line(arg if isinstance(arg, str) else "", 200),
        "thought": _one_line(str(data.get("thought") or ""), 200) or None,
    }


async def plan(state: InvestigateState) -> InvestigateState:
    decisions = state.get("decisions", 0)
    if decisions >= settings.AGENT_MAX_STEPS:
        return {"next": None}
    status("plan", "active", None)
    messages = agent_prompt.format_messages(
        question=state["question"], done=_done_lines(state.get("steps") or []),
        found=_found_lines(state.get("found") or []), left=settings.AGENT_MAX_STEPS - decisions,
    )
    try:
        with usage_scope(feature="agent_plan"):
            reply = await asyncio.wait_for(json_llm.ainvoke(messages), timeout=settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS)
        decision = parse_decision(reply.content)
    except Exception as exc:
        logger.warning("Agent planning failed: %s", "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__)
        decision = None
    done_before = {(s["tool"], (s["input"] or "").lower()) for s in state.get("steps") or []}
    if decision and decision["tool"] != "finish" and (decision["tool"], decision["input"].lower()) in done_before:
        decision = None  # repeating itself: it has nothing new to try
    if decision and decision["thought"]:
        # Model output, shown to people: redacted like everything else.
        decision["thought"] = (await asyncio.to_thread(sanitize, decision["thought"])).text
    if not decision or decision["tool"] == "finish":
        status("plan", "done", "Enough evidence gathered" if decision else "Nothing more worth looking at")
        return {"next": None, "decisions": decisions + 1}
    decision["input"] = (await asyncio.to_thread(sanitize, decision["input"])).text
    status("plan", "done", None)
    return {"next": decision, "decisions": decisions + 1}


def route_plan(state: InvestigateState) -> str:
    return "act" if state.get("next") else "gather"


async def act(state: InvestigateState) -> InvestigateState:
    decision = state["next"]
    return {**await _do(state, decision["tool"], decision["input"], decision["thought"]), "next": None}


def choose_evidence(question: str, found: list[dict]) -> list[Evidence]:
    """What the analysis reads: the first few from every step, then the rest in order, as fits."""
    first, rest, per_step = [], [], {}
    for f in found:
        per_step[f["step"]] = per_step.get(f["step"], 0) + 1
        (first if per_step[f["step"]] <= PER_STEP_FIRST else rest).append(f)
    ordered = sorted(first, key=lambda f: -f["step"]) + rest
    return [{k: v for k, v in e.items() if k != "step"} for e in fit_to_context(question, ordered)]


async def gather(state: InvestigateState) -> InvestigateState:
    evidence = choose_evidence(state["question"], state.get("found") or [])
    docs = len({e["document_id"] for e in evidence})
    status("search", "done", f"Analyzing {len(evidence)} passage{'s' * (len(evidence) != 1)} from {docs} source{'s' * (docs != 1)}")
    # analyze_issue and the checks read these keys, as in the quick graph.
    return {"evidence": evidence, "retrieval_attempts": 1, "error": None}


async def finish(state: InvestigateState) -> InvestigateState:
    report = state.get("report")
    if report and report["likely_causes"]:
        titles = {e["document_id"]: e.get("title") for e in state["evidence"]}
        # Live tool results have no document to link to: carry their title on the citation.
        causes = [{**c, "evidence": [{**r, "title": titles.get(r["document_id"])} for r in c["evidence"]]}
                  for c in report["likely_causes"]]
        return {"status": "supported", "report": {**report, "likely_causes": causes}}
    if state.get("error") == "model_error":
        return {"status": "error", "report": None}
    return {"status": "insufficient_evidence", "report": None}


async def persist(state: InvestigateState) -> InvestigateState:
    await finish_debug_run(
        run_id=state["run_id"], project_id=state["project_id"], user_id=state["user_id"],
        status=state["status"], report=state.get("report"), steps=state.get("steps") or [],
    )
    return {}


async def propose_issue(state: InvestigateState) -> InvestigateState:
    """Propose filing the report as an issue, and wait for a person to approve or reject it.

    The graph pauses at interrupt() with its checkpoint kept; the worker resumes it after the
    decision. On resume LangGraph runs this node again from the top, so everything before the
    interrupt is idempotent (one request per run), and the decision is read from the request.
    """
    if not state.get("propose_issue") or state.get("status") != "supported":
        return {}
    request = await actions.ensure_issue_request(project_id=state["project_id"], run_id=state["run_id"],
                                                 user_id=state["user_id"])
    if request is None:
        emit({"event": "action", "kind": "create_issue", "status": "skipped",
              "result": {"detail": "No GitHub repository or Jira site is connected, so no issue was drafted."}})
        return {}
    if request.status == "pending":
        await actions.set_run_status(state["run_id"], "awaiting_approval")
        emit({"event": "approval", **actions.public(request)})
        interrupt({"action_id": request.id})  # nothing below runs until a person decides
    outcome = await actions.carry_out(request.id)
    await actions.set_run_status(state["run_id"], state["status"])
    emit({"event": "action", **outcome})
    return {}


def build_investigate_graph(checkpointer=None):
    graph = StateGraph(InvestigateState)
    graph.add_node("sanitize_input", traced_node("sanitize_input", sanitize_input))
    graph.add_node("kickoff", traced_node("kickoff", kickoff))
    graph.add_node("plan", traced_node("plan", plan))
    graph.add_node("act", traced_node("act", act))
    graph.add_node("gather", traced_node("gather", gather))
    graph.add_node("analyze_issue", traced_node("analyze_issue", analyze_issue))
    graph.add_node("verify_findings", traced_node("verify_findings", verify_findings))
    graph.add_node("verify_claims", traced_node("verify_claims", verify_claims))
    graph.add_node("finish", traced_node("finish", finish))
    graph.add_node("persist", traced_node("persist", persist))
    graph.add_node("propose_issue", traced_node("propose_issue", propose_issue))

    graph.add_edge(START, "sanitize_input")
    graph.add_edge("sanitize_input", "kickoff")
    graph.add_edge("kickoff", "plan")
    graph.add_conditional_edges("plan", route_plan, {"act": "act", "gather": "gather"})
    graph.add_edge("act", "plan")
    graph.add_edge("gather", "analyze_issue")
    graph.add_edge("analyze_issue", "verify_findings")
    graph.add_edge("verify_findings", "verify_claims")
    graph.add_edge("verify_claims", "finish")
    graph.add_edge("finish", "persist")
    graph.add_edge("persist", "propose_issue")
    graph.add_edge("propose_issue", END)
    return graph.compile(checkpointer=checkpointer)
