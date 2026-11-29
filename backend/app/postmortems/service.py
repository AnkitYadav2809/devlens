"""Postmortems: drafting them from incidents, publishing them as knowledge, and matching new
problems against them ("Find a fix").

A published postmortem becomes a knowledge document (source_type "postmortem"), so Chat and
Debug can cite it like any other source. Matching is plain vector search over those documents:
no model call, so it answers quickly even on a CPU.
"""
import asyncio
import logging
from datetime import datetime, timezone

from langchain_core.output_parsers import PydanticOutputParser
from sqlalchemy import delete, func, select, update

from app.ai.llm import embeddings, model_for
from app.ai.prompts import postmortem_prompt
from app.ai.schemas import PostmortemDraft
from app.ai.usage import usage_scope
from app.core import jobs
from app.core.config import settings
from app.db.models import Chunk, Document, Incident, IncidentEvent, Postmortem
from app.db.session import SessionLocal
from app.knowledge.importer import chunk_text, embed_chunks
from app.privacy.service import sanitize_strings

logger = logging.getLogger("devlens")

# Background extraction (OLLAMA_MODEL_EXTRACT).
json_llm = model_for("extract", json=True)

TEXT_FIELDS = ("summary", "impact", "root_cause", "resolution", "lessons")
MAX_ACTION_ITEMS = 10
MAX_TAGS = 8
# Timelines longer than this are cut for the prompt; the earliest and latest events matter most.
MAX_PROMPT_EVENTS = 60
# Cosine similarity (nomic-embed-text), calibrated on a small set of related and unrelated
# problems: right matches scored 0.60-0.77, unrelated questions up to 0.59, and wrong runner-ups
# up to 0.61. So one threshold can't separate them; two tiers do:
STRONG_SIMILARITY = 0.68  # shown as a match
POSSIBLE_SIMILARITY = 0.58  # shown as "possibly related", and only when it's the best one

_parser = PydanticOutputParser(pydantic_object=PostmortemDraft)
# JSON mode plus an example shape in the prompt: a JSON schema gets echoed back by small models.
_draft_chain = postmortem_prompt | json_llm | _parser


# --- Drafting --------------------------------------------------------------------------------

async def start_draft(postmortem_id: str) -> None:
    await jobs.enqueue("postmortem_draft", postmortem_id, job_id=f"postmortem:{postmortem_id}")


def _event_lines(events: list[IncidentEvent]) -> str:
    if len(events) > MAX_PROMPT_EVENTS:
        half = MAX_PROMPT_EVENTS // 2
        events = [*events[:half], *events[-half:]]
    return "\n".join(
        f"- {e.time_text or '?'} {e.actor or ''} [{e.event_type}] {e.description}".replace("  ", " ")
        for e in events
    )


def merge_draft(postmortem: Postmortem, draft: PostmortemDraft) -> None:
    """Fill only what's still empty: a draft never overwrites what someone wrote."""
    for field in TEXT_FIELDS:
        value = (getattr(draft, field) or "").strip()
        if value and not (getattr(postmortem, field) or "").strip():
            setattr(postmortem, field, value[:4000])
    if not postmortem.action_items:
        postmortem.action_items = [
            {"text": t.strip()[:500], "done": False} for t in draft.action_items if t.strip()
        ][:MAX_ACTION_ITEMS]
    if not postmortem.tags:
        postmortem.tags = clean_tags(draft.tags)


def clean_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    for t in tags:
        t = t.strip().lower().lstrip("#")[:40]
        if t and t not in out:
            out.append(t)
    return out[:MAX_TAGS]


async def draft(postmortem_id: str) -> None:
    """Background job: draft the empty sections from the linked incident's timeline."""
    status = "error"
    try:
        async with SessionLocal() as session:
            pm = await session.get(Postmortem, postmortem_id)
            if pm is None:
                return
            incident = await session.get(Incident, pm.incident_id) if pm.incident_id else None
            if incident is None:
                logger.info("Postmortem %s has no incident to draft from", postmortem_id)
                return
            events = (await session.scalars(
                select(IncidentEvent).where(IncidentEvent.incident_id == incident.id).order_by(IncidentEvent.position)
            )).all()
            title, summary, project_id, user_id = pm.title, incident.summary or "", pm.project_id, pm.created_by
            lines = _event_lines(list(events))
        if not lines and not summary:
            logger.info("Postmortem %s: the incident has no timeline yet", postmortem_id)
            return

        result = None
        with usage_scope(project_id=project_id, user_id=user_id, feature="postmortem", ref_id=postmortem_id):
            # Small models sometimes return malformed JSON; one more try usually fixes it.
            for attempt in range(2):
                try:
                    result = await asyncio.wait_for(
                        _draft_chain.ainvoke({"title": title, "summary": summary or "(none)", "events": lines or "(none)"}),
                        timeout=settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS,
                    )
                    break
                except Exception as exc:
                    logger.warning("Postmortem draft attempt %d failed: %s", attempt + 1, type(exc).__name__)
        if result is None:
            return
        result = PostmortemDraft(**await asyncio.to_thread(sanitize_strings, result.model_dump()))

        async with SessionLocal() as session:
            pm = await session.get(Postmortem, postmortem_id)
            if pm is None:
                return
            merge_draft(pm, result)
            pm.updated_at = datetime.now(timezone.utc)
            if pm.status == "published":
                await publish(session, pm)
            await session.commit()
        status = "done"
    finally:
        async with SessionLocal() as session:
            await session.execute(
                update(Postmortem).where(Postmortem.id == postmortem_id).values(generation_status=status)
            )
            await session.commit()


# --- Publishing as knowledge -----------------------------------------------------------------

def to_markdown(pm: Postmortem) -> str:
    head = [f"# Postmortem: {pm.title}"]
    facts = []
    if pm.severity:
        facts.append(f"Severity: {pm.severity}.")
    if pm.tags:
        facts.append(f"Services: {', '.join(pm.tags)}.")
    if facts:
        head.append(" ".join(facts))
    sections = [
        ("Summary", pm.summary), ("Impact", pm.impact), ("Root cause", pm.root_cause),
        ("Resolution (the fix)", pm.resolution), ("Lessons", pm.lessons),
    ]
    body = [f"## {name}\n{text.strip()}" for name, text in sections if (text or "").strip()]
    if pm.action_items:
        body.append("## Action items\n" + "\n".join(
            f"- [{'x' if a.get('done') else ' '}] {a.get('text', '')}" for a in pm.action_items
        ))
    return "\n\n".join(["\n".join(head), *body])


async def publish(session, pm: Postmortem) -> None:
    """(Re)builds the knowledge document for a postmortem. Call inside a transaction."""
    text = to_markdown(pm)
    chunks = chunk_text(text)
    vectors = await embed_chunks(chunks)
    if pm.document_id:
        await session.execute(delete(Document).where(Document.id == pm.document_id))
    doc = Document(
        project_id=pm.project_id, source_type="postmortem", title=f"Postmortem: {pm.title}"[:300],
        sanitized_content=text, created_by=pm.created_by, external_id=f"postmortem:{pm.id}",
    )
    session.add(doc)
    await session.flush()
    for position, (content, vector) in enumerate(zip(chunks, vectors)):
        session.add(Chunk(document_id=doc.id, project_id=pm.project_id, position=position,
                          content=content, embedding=vector))
    pm.document_id = doc.id
    pm.status = "published"
    pm.published_at = pm.published_at or datetime.now(timezone.utc)


async def unpublish(session, pm: Postmortem) -> None:
    if pm.document_id:
        await session.execute(delete(Document).where(Document.id == pm.document_id))
    pm.document_id = None
    pm.status = "draft"


# --- Find a fix ------------------------------------------------------------------------------

async def similar(project_id: str, problem: str, *, limit: int = 3) -> list[dict]:
    """Published postmortems most like a described problem, best first, with how close each is."""
    vector = await asyncio.wait_for(embeddings.aembed_query(problem), timeout=settings.MODEL_TIMEOUT_SECONDS)
    distance = Chunk.embedding.cosine_distance(vector)
    async with SessionLocal() as session:
        best = (
            select(Chunk.document_id, func.min(distance).label("distance"))
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.project_id == project_id, Document.source_type == "postmortem")
            .group_by(Chunk.document_id)
            .subquery()
        )
        rows = (await session.execute(
            select(Postmortem, best.c.distance)
            .join(best, best.c.document_id == Postmortem.document_id)
            .where(Postmortem.project_id == project_id, Postmortem.status == "published")
            .order_by(best.c.distance)
            .limit(limit)
        )).all()
    return rank([(pm, 1 - float(d)) for pm, d in rows])


def rank(scored: list[tuple]) -> list[dict]:
    """Strong matches, plus the best one if it's only possibly related. Input is best first."""
    out = []
    for i, (pm, sim) in enumerate(scored):
        if sim >= STRONG_SIMILARITY:
            out.append({"postmortem": pm, "similarity": round(sim, 3), "confidence": "strong"})
        elif i == 0 and sim >= POSSIBLE_SIMILARITY:
            out.append({"postmortem": pm, "similarity": round(sim, 3), "confidence": "possible"})
    return out
