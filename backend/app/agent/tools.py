"""Read-only project tools, shared by the investigation agent and the MCP server.

Every function is scoped to one project in its SQL (callers authorize first) and returns
only redacted text: knowledge is redacted when it's imported, and live data (CI/CD) is
redacted here before it's returned. Nothing here writes anything.
"""
import asyncio
from datetime import datetime

from sqlalchemy import select

from app.connectors import ci_live
from app.db.models import Document, Incident
from app.db.session import SessionLocal
from app.knowledge.retrieval import Evidence, retrieve_project_evidence
from app.postmortems import service as postmortems
from app.privacy.service import sanitize

SOURCE_TYPES = ("chat", "issue", "commit", "code", "doc", "ci", "postmortem", "log", "error")
READ_CHARS = 4000
MAX_READ_CHARS = 12000


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when else None


async def search(project_id: str, query: str, *, source_types: list[str] | None = None, limit: int = 6) -> list[Evidence]:
    """The passages most relevant to a query, optionally from some kinds of source only."""
    kinds = [k for k in (source_types or []) if k in SOURCE_TYPES] or None
    return await retrieve_project_evidence(project_id=project_id, question=query, limit=limit, source_types=kinds)


async def read_document(project_id: str, document_id: str, *, offset: int = 0, max_chars: int = READ_CHARS) -> dict | None:
    """Part of one document, for reading past the passage a search found."""
    async with SessionLocal() as session:
        doc = await session.scalar(select(Document).where(Document.id == document_id, Document.project_id == project_id))
    if doc is None:
        return None
    text = doc.sanitized_content
    offset = max(0, min(offset, len(text)))
    end = min(len(text), offset + max(200, min(max_chars, MAX_READ_CHARS)))
    return {
        "document_id": doc.id,
        "title": doc.title,
        "source_type": doc.source_type,
        "url": doc.url,
        "total_chars": len(text),
        "offset": offset,
        "next_offset": end if end < len(text) else None,
        "content": text[offset:end],
    }


async def similar_postmortems(project_id: str, problem: str, *, limit: int = 3) -> list[dict]:
    """Published postmortems about a problem like this one, with their root cause and fix."""
    matches = await postmortems.similar(project_id, problem, limit=limit)
    return [
        {
            "postmortem_id": m["postmortem"].id,
            "title": m["postmortem"].title,
            "confidence": m["confidence"],
            "similarity": m["similarity"],
            "severity": m["postmortem"].severity,
            "summary": m["postmortem"].summary,
            "root_cause": m["postmortem"].root_cause,
            "resolution": m["postmortem"].resolution,
            "action_items": [a.get("text", "") for a in m["postmortem"].action_items or []],
            "tags": m["postmortem"].tags or [],
            "published_at": _iso(m["postmortem"].published_at),
        }
        for m in matches
    ]


async def incidents(project_id: str, *, status: str | None = None, limit: int = 10) -> list[dict]:
    """Recent incidents, newest first."""
    query = select(Incident).where(Incident.project_id == project_id)
    if status in ("open", "resolved"):
        query = query.where(Incident.status == status)
    async with SessionLocal() as session:
        rows = (await session.scalars(query.order_by(Incident.created_at.desc()).limit(min(limit, 50)))).all()
    return [
        {"incident_id": i.id, "title": i.title, "status": i.status, "severity": i.severity, "summary": i.summary,
         "created_at": _iso(i.created_at), "resolved_at": _iso(i.resolved_at)}
        for i in rows
    ]


# Free text in CI data that can name people or carry secrets (commit titles, logins, branches).
_CI_TEXT = {"title", "actor", "creator", "description", "branch", "ref", "workflow"}


def _redact_ci(value, key: str | None = None):
    if isinstance(value, dict):
        return {k: _redact_ci(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_ci(v, key) for v in value]
    if isinstance(value, str) and key in _CI_TEXT:
        return sanitize(value).text
    return value


async def ci_status(project_id: str) -> list[dict]:
    """Latest GitHub Actions runs and what's deployed where, per connected repository."""
    repos = await ci_live.project_status(project_id)
    return await asyncio.to_thread(_redact_ci, repos)
