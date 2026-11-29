"""LangGraph debugging workflow.

The graph orchestrates; it does not enforce privacy. FastAPI authorizes and
sanitizes before invoking it, and only sanitized data enters graph state.
"""
import asyncio
import logging
import re
import time
from typing import Any, Literal, TypedDict

from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.utils.json import parse_partial_json
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app.ai.gateway import on_wait
from app.ai.llm import model_for
from app.ai.prompts import claim_check_prompt, debug_prompt
from app.ai.schemas import ClaimJudgment, DebuggingReport
from app.ai.usage import usage_scope
from app.core.config import settings
from app.core.telemetry import traced_node
from app.debugging.service import finish_debug_run
from app.knowledge.retrieval import CHARS_PER_TOKEN, Evidence, fit_to_context, retrieve_project_evidence
from app.privacy.policy import SECRET_PATTERNS
from app.privacy.service import sanitize

logger = logging.getLogger("devlens")

MAX_RETRIEVAL_ATTEMPTS = 2
# Shorter quotes ("the pool") would match almost anything.
MIN_QUOTE_CHARS = 8
BASE_RETRIEVAL_LIMIT = 8

# The analysis and the claim checks can use different models (OLLAMA_MODEL_ANALYSIS, _CLAIM).
llm = model_for("analysis")
claim_llm = model_for("claim")

parser = PydanticOutputParser(pydantic_object=DebuggingReport)
analysis_prompt = debug_prompt.partial(format_instructions=parser.get_format_instructions())
# Streamed drafts are re-parsed and redacted at most this often; both cost CPU.
DRAFT_INTERVAL_SECONDS = 1.5

claim_parser = PydanticOutputParser(pydantic_object=ClaimJudgment)
claim_check_chain = (
    claim_check_prompt.partial(format_instructions=claim_parser.get_format_instructions())
    | claim_llm
    | claim_parser
)


class DebugState(TypedDict, total=False):
    project_id: str
    user_id: str
    question: str
    evidence: list[Evidence]
    retrieval_attempts: int
    report: dict[str, Any] | None
    error: str | None
    status: str
    run_id: str


def emit(event: dict) -> None:
    """Send a progress event to a streaming client. A no-op when nobody is streaming."""
    try:
        get_stream_writer()(event)
    except RuntimeError:
        pass  # called outside a graph run (tests)


def status(step: str, state: str, detail: str | None = None) -> None:
    emit({"event": "status", "step": step, "state": state, "detail": detail})


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def draft_of(text: str) -> dict | None:
    """The summary and causes so far, from a half-written JSON report."""
    start = text.find("{")
    if start < 0:
        return None
    partial = parse_partial_json(text[start:].replace("```", ""))
    if not isinstance(partial, dict):
        return None
    causes = [
        {"cause": c.get("cause", ""), "explanation": c.get("explanation", "")}
        for c in partial.get("likely_causes") or [] if isinstance(c, dict) and c.get("cause")
    ]
    summary = partial.get("summary") if isinstance(partial.get("summary"), str) else ""
    return {"summary": summary, "likely_causes": causes} if summary or causes else None


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


# Words that say nothing about WHAT is being asked, so they don't count as question terms.
_STOPWORDS = set("""
why what when where which who whom whose how does doing done did have has had there their this that these those
after before with from into about over under then than them they will would could should can cant cannot dont
the and for are was were been being not but any all our your you its it's also just only still even very much
many some more most other such same each every again here able like get gets got make made keep kept want need
project issue issues problem problems thing things happen happened happening going went wrong right
""".split())
_TERM = re.compile(r"[a-z0-9][a-z0-9_-]+")
MIN_TERMS_TO_JUDGE = 2
MIN_COVERAGE = 1 / 3


def question_terms(question: str) -> list[str]:
    # Redaction placeholders (<PERSON_1>) are not terms the evidence could contain.
    text = re.sub(r"<[A-Z][A-Z0-9_]*>", " ", question).lower()
    terms = [t for t in _TERM.findall(text) if t not in _STOPWORDS and (len(t) >= 3 or t.isdigit())]
    return list(dict.fromkeys(terms))


def evidence_covers_question(question: str, evidence: list[Evidence]) -> bool:
    """False when a specific question shares almost no terms with the evidence.

    Vector search always returns the nearest passages, even for a question the project
    knows nothing about, and a small model will happily build a confident answer from
    them. If a question names specific things (Kubernetes, ingress, 404, billing) and
    fewer than a third appear anywhere in the evidence, it can't be answered from it.
    Long words match on their first five letters, so "exhaustion" finds "exhausted".
    """
    terms = question_terms(question)
    if len(terms) < MIN_TERMS_TO_JUDGE:
        return True
    text = " ".join(e["content"] for e in evidence).lower()
    found = sum(
        1 for t in terms
        if (t[:5] in text if len(t) >= 6 else re.search(rf"(?<![a-z0-9]){re.escape(t)}", text))
    )
    return found / len(terms) >= MIN_COVERAGE


def _format_evidence(evidence: list[Evidence]) -> str:
    return "\n\n".join(
        f"[document_id={e['document_id']} chunk_id={e['chunk_id']} source={e.get('source_type', 'doc')}"
        f" title={e.get('title', '')!r}]\n{e['content']}"
        for e in evidence
    )


def _sanitize_strings(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize(value).text
    if isinstance(value, list):
        return [_sanitize_strings(v) for v in value]
    if isinstance(value, dict):
        return {k: _sanitize_strings(v) for k, v in value.items()}
    return value


async def sanitize_input(state: DebugState) -> DebugState:
    # Invariant check only: the API boundary already sanitized the question.
    if any(p.regex.search(state["question"]) for p in SECRET_PATTERNS):
        raise ValueError("Unsanitized input reached the debug graph")
    return {}


async def retrieve_evidence(state: DebugState) -> DebugState:
    attempt = state.get("retrieval_attempts", 0)
    status("search", "active", "Widening the search" if attempt else None)
    # A retry reads the next-best passages. Re-reading the same ones would cost minutes on a
    # CPU and give the same answer, since the evidence budget trims a wider search back to them.
    tried = {e["chunk_id"] for e in state.get("evidence") or []} if attempt else set()
    found = await retrieve_project_evidence(
        project_id=state["project_id"],
        question=state["question"],
        limit=BASE_RETRIEVAL_LIMIT * (attempt + 1),
    )
    found = [e for e in found if e["chunk_id"] not in tried]
    # Trim here rather than when prompting, so verification checks citations against
    # exactly the evidence the model saw.
    fitted = fit_to_context(state["question"], found)
    if len(fitted) < len(found):
        logger.info("Evidence trimmed to fit context: %d of %d chunks", len(fitted), len(found))
    docs = len({e["document_id"] for e in fitted})
    status("search", "done", f"{_plural(len(fitted), 'passage')} from {_plural(docs, 'source')}"
           + (" not read yet" if attempt else ""))
    return {"evidence": fitted, "retrieval_attempts": attempt + 1, "error": None}


async def _write_report(question: str, evidence: list[Evidence]) -> DebuggingReport:
    """Stream the model's report, sending redacted drafts to the client as it's written."""
    text, last_draft, last_sent = "", None, 0.0
    messages = analysis_prompt.format_messages(question=question, evidence=_format_evidence(evidence))
    async for chunk in llm.astream(messages):
        text += chunk.content
        if time.monotonic() - last_sent >= DRAFT_INTERVAL_SECONDS:
            last_sent = time.monotonic()
            draft = draft_of(text)
            if draft and draft != last_draft:
                last_draft = draft
                # Drafts are model output: redact them like everything else that leaves the server.
                emit({"event": "draft", **await asyncio.to_thread(_sanitize_strings, draft)})
    return parser.parse(text)


async def analyze_issue(state: DebugState) -> DebugState:
    # Unrelated evidence would only produce a confident wrong answer: skip the model.
    if not state["evidence"] or not evidence_covers_question(state["question"], state["evidence"]):
        status("analyze", "done", "Skipped: the evidence doesn't cover this question")
        return {"report": None}
    tokens = sum(len(e["content"]) for e in state["evidence"]) // CHARS_PER_TOKEN
    # On a CPU, reading the evidence is most of the wait, and nothing streams until it's done.
    status("analyze", "active", f"Reading about {tokens:,} tokens of evidence")
    queued = lambda: status("analyze", "active", "Waiting for the model: it's busy with another request")  # noqa: E731
    try:
        with usage_scope(feature="debug_analysis"), on_wait(queued):
            report = await asyncio.wait_for(
                _write_report(state["question"], state["evidence"]), timeout=settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS,
            )
    except Exception as exc:
        # Timeouts and malformed output are model failures, not missing evidence.
        # Log the type only: messages from output parsers can quote model output.
        reason = "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
        logger.warning("Analysis failed: %s", reason)
        status("analyze", "done", "The model timed out" if reason == "timeout" else "The model's answer was unusable")
        return {"report": None, "error": "model_error"}
    status("analyze", "done", _plural(len(report.likely_causes), "possible cause"))
    # Sanitize before the report enters graph state, so checkpoints never hold raw model output.
    return {"report": await asyncio.to_thread(_sanitize_strings, report.model_dump())}


async def verify_findings(state: DebugState) -> DebugState:
    report = state.get("report")
    if report is None:
        return {}

    chunks = {(e["document_id"], e["chunk_id"]): _normalize(e["content"]) for e in state["evidence"]}

    def locate(ref: dict) -> dict | None:
        """The citation, pointed at the passage that really contains its quote; None if none does.

        Small models often quote a passage word for word but cite its neighbour. The quote
        is still verified evidence the model was shown, so the citation is corrected rather
        than the cause dropped. Quotes found nowhere are still rejected.
        """
        quote = _normalize(ref["excerpt"]).strip(" \"'`.…")
        if len(quote) < MIN_QUOTE_CHARS:
            return None
        cited = (ref["document_id"], ref["chunk_id"])
        if quote in chunks.get(cited, ""):
            return ref
        for document_id, chunk_id in chunks:
            if quote in chunks[(document_id, chunk_id)]:
                return {**ref, "document_id": document_id, "chunk_id": chunk_id}
        return None

    kept = []
    for cause in report["likely_causes"]:
        # Every citation must quote retrieved, authorized evidence verbatim. This proves the
        # quote exists; verify_claims checks that it supports the claim.
        refs = [locate(ref) for ref in cause["evidence"]]
        if refs and all(refs):
            kept.append({**cause, "evidence": refs})
    status("quotes", "done", f"{len(kept)} of {_plural(len(report['likely_causes']), 'cause')} quote their evidence exactly")
    return {"report": {**report, "likely_causes": kept}}


async def _judge_claim(question: str, cause: dict, chunks: dict[tuple[str, str], str]) -> ClaimJudgment | None:
    """Ask the model whether the cited chunks back the claim. None means it couldn't decide."""
    cited = {(ref["document_id"], ref["chunk_id"]) for ref in cause["evidence"]}
    try:
        with usage_scope(feature="claim_check"):
            return await asyncio.wait_for(
                claim_check_chain.ainvoke({
                    # The question too: well-evidenced claims about a different problem must fail.
                    "question": question,
                    "claim": f"{cause['cause']}\n\n{cause['explanation']}",
                    "evidence": "\n\n".join(chunks[key] for key in sorted(cited)),
                }),
                timeout=settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS,
            )
    except Exception as exc:
        logger.warning("Claim check failed: %s", "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__)
        return None


async def verify_claims(state: DebugState) -> DebugState:
    """Drop causes whose cited evidence exists but doesn't support the claim."""
    report = state.get("report")
    if not report or not report["likely_causes"]:
        return {}

    chunks = {(e["document_id"], e["chunk_id"]): e["content"] for e in state["evidence"]}
    status("claims", "active", f"Checking {_plural(len(report['likely_causes']), 'claim')}")
    judgments = await asyncio.gather(
        *(_judge_claim(state["question"], c, chunks) for c in report["likely_causes"])
    )

    kept, unchecked, dropped = [], 0, 0
    for cause, judgment in zip(report["likely_causes"], judgments):
        if judgment is None:
            # The quotes are already verified, so keep the cause but flag it.
            unchecked += 1
            kept.append({**cause, "claim_check": "unchecked"})
        elif judgment.supported:
            kept.append({**cause, "claim_check": "supported"})
        else:
            dropped += 1

    status("claims", "done", f"{len(kept) - unchecked} verified" + (f", {dropped} removed" if dropped else ""))
    limitations = list(report["limitations"])
    if dropped:
        limitations.append(f"{dropped} proposed cause(s) were removed because their evidence did not support the claim.")
    if unchecked:
        limitations.append(f"{unchecked} cause(s) could not be checked against their evidence; treat them with extra caution.")
    return {"report": {**report, "likely_causes": kept, "limitations": limitations}}


def route_result(state: DebugState) -> Literal["persist_result", "retrieve_evidence", "insufficient_evidence", "model_failure"]:
    report = state.get("report")
    if report and report["likely_causes"]:
        return "persist_result"
    if state.get("error") == "model_error":
        return "model_failure"
    if state["retrieval_attempts"] < MAX_RETRIEVAL_ATTEMPTS:
        return "retrieve_evidence"
    return "insufficient_evidence"


async def mark_supported(state: DebugState) -> DebugState:
    return {"status": "supported"}


async def insufficient_evidence(state: DebugState) -> DebugState:
    return {"status": "insufficient_evidence", "report": None}


async def model_failure(state: DebugState) -> DebugState:
    return {"status": "error", "report": None}


async def persist_result(state: DebugState) -> DebugState:
    await finish_debug_run(
        run_id=state["run_id"],
        project_id=state["project_id"],
        user_id=state["user_id"],
        status=state["status"],
        report=state.get("report"),
    )
    return {}


def build_debug_graph(checkpointer=None):
    graph = StateGraph(DebugState)

    graph.add_node("sanitize_input", traced_node("sanitize_input", sanitize_input))
    graph.add_node("retrieve_evidence", traced_node("retrieve_evidence", retrieve_evidence))
    graph.add_node("analyze_issue", traced_node("analyze_issue", analyze_issue))
    graph.add_node("verify_findings", traced_node("verify_findings", verify_findings))
    graph.add_node("verify_claims", traced_node("verify_claims", verify_claims))
    graph.add_node("mark_supported", traced_node("mark_supported", mark_supported))
    graph.add_node("insufficient_evidence", traced_node("insufficient_evidence", insufficient_evidence))
    graph.add_node("model_failure", traced_node("model_failure", model_failure))
    graph.add_node("persist_result", traced_node("persist_result", persist_result))

    graph.add_edge(START, "sanitize_input")
    graph.add_edge("sanitize_input", "retrieve_evidence")
    graph.add_edge("retrieve_evidence", "analyze_issue")
    graph.add_edge("analyze_issue", "verify_findings")
    graph.add_edge("verify_findings", "verify_claims")
    graph.add_conditional_edges(
        "verify_claims",
        route_result,
        {
            "persist_result": "mark_supported",
            "retrieve_evidence": "retrieve_evidence",
            "insufficient_evidence": "insufficient_evidence",
            "model_failure": "model_failure",
        },
    )
    graph.add_edge("mark_supported", "persist_result")
    graph.add_edge("insufficient_evidence", "persist_result")
    graph.add_edge("model_failure", "persist_result")
    graph.add_edge("persist_result", END)

    # Only sanitized state may be checkpointed: the question is sanitized at the API,
    # evidence at import time, and model output in analyze_issue.
    return graph.compile(checkpointer=checkpointer)
