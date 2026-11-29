"""Questions DevLens couldn't answer → what to connect or import next.

Debug questions that ended "not enough evidence" are read for what they mention: file paths
and identifiers that aren't indexed, CI and deploys without GitHub connected, Jira keys without
Jira, chat history without Slack, errors without any logs. Each suggestion counts how many
unanswered questions it would help and shows a few. Deterministic: no model calls.
"""
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db.models import Connector, DebugRun, Document
from app.db.session import SessionLocal
from app.debugging import stacktrace
from app.knowledge.retrieval import identifiers

WINDOW_DAYS = 30
EXAMPLES = 3
_CI = re.compile(r"(?i)\b(ci|cd|pipeline|workflow|github actions|actions|deploy(?:ment|ed|ing)?|build (?:fail|broke)|release)\b")
_JIRA = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b")
_CHAT = re.compile(r"(?i)\b(slack|channel|thread|discuss(?:ed|ion)?|someone said|told|meeting|standup)\b")
_ERRORS = re.compile(r"(?i)\b(traceback|exception|error|stack ?trace|5\d\d|timeout|crash(?:ed|es)?|logs?)\b")

SUGGESTIONS = {
    "index_code": ("Index the code these questions name", "connectors",
                   "They mention files or identifiers that aren't in this project's knowledge."),
    "connect_github": ("Connect GitHub for CI/CD and failure logs", "connectors",
                       "They're about builds, pipelines or deploys, and no GitHub repository is connected."),
    "connect_jira": ("Connect Jira", "connectors", "They mention Jira issue keys, and Jira isn't connected."),
    "connect_slack": ("Connect Slack", "connectors", "They refer to team discussions, and Slack isn't connected."),
    "import_logs": ("Import logs from around these errors", "import",
                    "They're about errors, and the project has no logs to search."),
    "import_docs": ("Import notes or docs about these topics", "import",
                    "Nothing in the project covered them."),
}


def mentioned_paths(question: str) -> list[str]:
    names = [n for n in identifiers(question) if "/" in n or "." in n]
    names += [f.path for f in stacktrace.frame_targets(question, limit=5)]
    return list(dict.fromkeys(names))


async def suggest(project_id: str) -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)
    async with SessionLocal() as session:
        questions = (await session.scalars(
            select(DebugRun.sanitized_question).where(DebugRun.project_id == project_id,
                                                      DebugRun.status == "insufficient_evidence",
                                                      DebugRun.created_at >= since)
            .order_by(DebugRun.created_at.desc()).limit(200)
        )).all()
        kinds = set((await session.scalars(
            select(Connector.kind).where(Connector.project_id == project_id))).all())
        counts = dict((await session.execute(
            select(Document.source_type, func.count()).where(Document.project_id == project_id)
            .group_by(Document.source_type))).all())
        code_titles = set((await session.scalars(
            select(Document.title).where(Document.project_id == project_id, Document.source_type == "code"))).all())

    hits: dict[str, list[str]] = defaultdict(list)
    for q in questions:
        keys = []
        missing = [p for p in mentioned_paths(q)
                   if not any(t == p.lstrip("/") or t.endswith("/" + p.rsplit("/", 1)[-1]) for t in code_titles)]
        if missing:
            keys.append("index_code")
        if _CI.search(q) and "github" not in kinds:
            keys.append("connect_github")
        if _JIRA.search(q) and "jira" not in kinds:
            keys.append("connect_jira")
        if _CHAT.search(q) and "slack" not in kinds:
            keys.append("connect_slack")
        if _ERRORS.search(q) and not counts.get("log") and not counts.get("ci"):
            keys.append("import_logs")
        for key in keys or ["import_docs"]:
            hits[key].append(q)
    out = []
    for key, qs in sorted(hits.items(), key=lambda kv: -len(kv[1])):
        title, action, why = SUGGESTIONS[key]
        out.append({"key": key, "title": title, "why": why, "action": action, "questions": len(qs),
                    "examples": [" ".join(q.split())[:200] for q in qs[:EXAMPLES]]})
    return out
