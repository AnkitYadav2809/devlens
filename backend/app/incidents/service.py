"""Incident timelines: extract "when, who, what" from a project's chats and logs.

Each chunk of the chosen documents is read once. An extracted event is kept only if its
excerpt is a verbatim quote from that chunk, so the model can't invent events; actors must
also appear in the chunk. Everything stored passes the Privacy Gateway.
"""
import asyncio
import logging
import re
from datetime import datetime, timezone

from langchain_core.output_parsers import PydanticOutputParser
from sqlalchemy import delete, select, update

from app.ai.llm import model_for
from app.ai.prompts import INCIDENT_SUMMARY_PROMPT, timeline_prompt
from app.ai.schemas import TimelineExtraction
from app.ai.usage import usage_scope
from app.core import jobs
from app.core.config import settings
from app.db.models import Chunk, Document, Incident, IncidentEvent
from app.db.session import SessionLocal
from app.privacy.service import sanitize_strings

logger = logging.getLogger("devlens")

# Background extraction (OLLAMA_MODEL_EXTRACT).
llm = model_for("extract")

EVENT_TYPES = {"report", "investigation", "change", "deploy", "fix", "decision", "resolution", "communication", "other"}
MAX_CHUNKS = 120

_parser = PydanticOutputParser(pydantic_object=TimelineExtraction)
_extract_chain = timeline_prompt.partial(format_instructions=_parser.get_format_instructions()) | llm | _parser
_summary_chain = INCIDENT_SUMMARY_PROMPT | llm

def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


# "<PERSON_2> : text" or "[3:39 pm, 5/10/2026] <PERSON_2>: text": the speaker of a chat line.
_SPEAKER = re.compile(r"^(?:\[[^\]]{1,40}\]\s*)?(<[A-Z][A-Z0-9_]*>|[^:\n\[\]]{1,40}?)\s*:\s")
_BARE_PLACEHOLDER = re.compile(r"^[A-Z][A-Z]+_\d+$")


def _actor(model_actor: str | None, excerpt: str, content: str) -> str | None:
    """The model's actor if it's really in the chunk, else the speaker of the quoted chat line."""
    actor = (model_actor or "").strip()
    if _BARE_PLACEHOLDER.match(actor):
        actor = f"<{actor}>"  # models often drop the angle brackets
    if actor and _normalize(actor) in content:
        return actor[:100]
    m = _SPEAKER.match(excerpt.strip())
    return m.group(1).strip()[:100] if m else None


def _parse_time(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        parsed = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Local times without a zone are stored as-is (UTC) rather than guessed.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def verify_events(events, chunk_content: str) -> list[dict]:
    """Keep events whose excerpt is quoted verbatim from the chunk; clean the rest of the fields."""
    content = _normalize(chunk_content)
    kept = []
    for e in events:
        excerpt = (e.excerpt or "").strip()
        if len(excerpt) < 4 or _normalize(excerpt) not in content:
            continue
        actor = _actor(e.actor, excerpt, content)
        kept.append({
            "time_text": (e.time or "").strip()[:64] or None,
            "occurred_at": _parse_time(e.iso_time),
            "actor": actor,
            "event_type": e.type if e.type in EVENT_TYPES else "other",
            "description": e.description.strip()[:500],
            "excerpt": excerpt[:600],
        })
    return kept


async def start(incident_id: str) -> None:
    await jobs.enqueue("incident_timeline", incident_id, job_id=f"incident:{incident_id}")


async def generate(incident_id: str) -> None:
    async with SessionLocal() as session:
        incident = await session.get(Incident, incident_id)
        title, project_id, user_id = incident.title, incident.project_id, incident.created_by
        order = {doc_id: i for i, doc_id in enumerate(incident.document_ids)}
        chunks = (await session.execute(
            select(Chunk.id, Chunk.document_id, Chunk.content)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.document_id.in_(incident.document_ids or [""]), Document.project_id == project_id)
            .order_by(Chunk.position)
        )).all()
    # Chats and logs are chronological, so document order then chunk order is the timeline order.
    chunks = sorted(chunks, key=lambda c: order.get(c.document_id, 0))[:MAX_CHUNKS]

    status = "error"
    try:
        events: list[dict] = []
        seen: set[str] = set()
        with usage_scope(project_id=project_id, user_id=user_id, feature="timeline", ref_id=incident_id):
            for i, chunk in enumerate(chunks):
                try:
                    result = await asyncio.wait_for(
                        _extract_chain.ainvoke({"title": title, "excerpt": chunk.content}),
                        timeout=settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS,
                    )
                    found = verify_events(result.events, chunk.content)
                except Exception as exc:
                    # A chunk the model can't handle is skipped; the rest of the timeline still builds.
                    logger.warning("Timeline chunk skipped: %s", type(exc).__name__)
                    found = []
                for e in found:
                    # Chunks overlap, so the same quote can be extracted twice.
                    key = _normalize(e["excerpt"])
                    if key not in seen:
                        seen.add(key)
                        events.append({**e, "document_id": chunk.document_id, "chunk_id": chunk.id})
                async with SessionLocal() as session:
                    await session.execute(update(Incident).where(Incident.id == incident_id).values(progress=i + 1))
                    await session.commit()

            events = await asyncio.to_thread(sanitize_strings, events)
            summary = None
            if events:
                listing = "\n".join(
                    f"- {e['time_text'] or '?'} {e['actor'] or ''} [{e['event_type']}] {e['description']}" for e in events
                )
                try:
                    reply = await asyncio.wait_for(
                        _summary_chain.ainvoke({"title": title, "events": listing}),
                        timeout=settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS,
                    )
                    summary = (await asyncio.to_thread(sanitize_strings, reply.content.strip()))[:2000]
                except Exception as exc:
                    logger.warning("Incident summary failed: %s", type(exc).__name__)

        async with SessionLocal() as session:
            # Regenerating replaces model events but keeps anything people added by hand.
            await session.execute(
                delete(IncidentEvent).where(IncidentEvent.incident_id == incident_id, IncidentEvent.source == "model")
            )
            manual = (await session.scalars(
                select(IncidentEvent).where(IncidentEvent.incident_id == incident_id).order_by(IncidentEvent.position)
            )).all()
            for pos, e in enumerate(events):
                session.add(IncidentEvent(incident_id=incident_id, position=pos, source="model", **e))
            for offset, m in enumerate(manual):
                m.position = len(events) + offset
            await session.execute(
                update(Incident).where(Incident.id == incident_id)
                .values(summary=summary, updated_at=datetime.now(timezone.utc))
            )
            await session.commit()
        status = "done"
    except Exception as exc:
        logger.error("Timeline generation failed: %s", type(exc).__name__)
    finally:
        async with SessionLocal() as session:
            await session.execute(update(Incident).where(Incident.id == incident_id).values(generation_status=status))
            await session.commit()
