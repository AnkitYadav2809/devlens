"""Weekly project digests: the week's numbers plus issues, decisions and open questions.

Highlights come from the model reading the week's new imports; each must quote its source
verbatim or it's dropped. Everything in a digest is already-sanitized data, so it's safe
to email.
"""
import asyncio
import html
import logging
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from langchain_core.output_parsers import PydanticOutputParser
from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.ai.llm import model_for
from app.ai.prompts import digest_prompt
from app.ai.schemas import DigestExtraction
from app.ai.usage import usage_scope
from app.core import jobs
from app.core.config import settings
from app.core.email import send_email
from app.db.models import (
    AnswerFeedback,
    ChatMessage,
    Chunk,
    Conversation,
    DebugRun,
    Digest,
    DigestSubscription,
    Document,
    Incident,
    ModelPrice,
    ModelUsage,
    Project,
    ProjectMember,
    User,
)
from app.db.session import SessionLocal
from app.knowledge.retrieval import fit_to_context
from app.privacy.service import sanitize_strings

logger = logging.getLogger("devlens")

# Background extraction (OLLAMA_MODEL_EXTRACT).
llm = model_for("extract")

SECTIONS = ("issues", "decisions", "open_questions")
MAX_SOURCES = 20

_parser = PydanticOutputParser(pydantic_object=DigestExtraction)
_chain = digest_prompt.partial(format_instructions=_parser.get_format_instructions()) | llm | _parser


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def last_full_week(now: datetime) -> tuple[date, date]:
    """Monday to Sunday of the week before `now`'s week."""
    monday = now.date() - timedelta(days=now.weekday())
    return monday - timedelta(days=7), monday - timedelta(days=1)


def _bounds(start: date, end: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    return (
        datetime.combine(start, time.min, tz).astimezone(timezone.utc),
        datetime.combine(end + timedelta(days=1), time.min, tz).astimezone(timezone.utc),
    )


def verify_highlights(extraction: DigestExtraction, sources: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for section in SECTIONS:
        kept = []
        for item in getattr(extraction, section)[:5]:
            if not 1 <= item.source <= len(sources):
                continue
            source = sources[item.source - 1]
            if len(item.excerpt.strip()) < 4 or _normalize(item.excerpt) not in _normalize(source["content"]):
                continue
            kept.append({
                "text": item.text.strip()[:300],
                "excerpt": item.excerpt.strip()[:400],
                "document_id": source["document_id"],
                "title": source["title"],
            })
        out[section] = kept
    return out


async def build_content(project_id: str, start: date, end: date, tz: ZoneInfo, user_id: str | None) -> dict:
    lo, hi = _bounds(start, end, tz)
    async with SessionLocal() as session:
        project_name = await session.scalar(select(Project.name).where(Project.id == project_id))
        docs = (await session.execute(
            select(Document.id, Document.title, Document.source_type)
            .where(Document.project_id == project_id, Document.created_at >= lo, Document.created_at < hi)
            .order_by(Document.created_at)
        )).all()
        questions = await session.scalar(
            select(func.count()).select_from(ChatMessage)
            .join(Conversation, Conversation.id == ChatMessage.conversation_id)
            .where(Conversation.project_id == project_id, ChatMessage.role == "user",
                   ChatMessage.created_at >= lo, ChatMessage.created_at < hi)
        )
        runs = (await session.execute(
            select(DebugRun.status, func.count()).where(
                DebugRun.project_id == project_id, DebugRun.created_at >= lo, DebugRun.created_at < hi
            ).group_by(DebugRun.status)
        )).all()
        gaps = (await session.scalars(
            select(DebugRun.sanitized_question).where(
                DebugRun.project_id == project_id, DebugRun.status == "insufficient_evidence",
                DebugRun.created_at >= lo, DebugRun.created_at < hi,
            ).order_by(DebugRun.created_at.desc()).limit(5)
        )).all()
        up, down = (await session.execute(
            select(func.count().filter(AnswerFeedback.rating == 1), func.count().filter(AnswerFeedback.rating == -1))
            .where(AnswerFeedback.project_id == project_id,
                   AnswerFeedback.created_at >= lo, AnswerFeedback.created_at < hi)
        )).one()
        opened = (await session.scalars(
            select(Incident.title).where(Incident.project_id == project_id,
                                         Incident.created_at >= lo, Incident.created_at < hi)
        )).all()
        resolved = (await session.scalars(
            select(Incident.title).where(Incident.project_id == project_id,
                                         Incident.resolved_at >= lo, Incident.resolved_at < hi)
        )).all()
        still_open = await session.scalar(
            select(func.count()).select_from(Incident).where(Incident.project_id == project_id, Incident.status == "open")
        )
        tokens, cost = (await session.execute(
            select(
                func.coalesce(func.sum(ModelUsage.prompt_tokens + ModelUsage.completion_tokens), 0),
                func.coalesce(func.sum(
                    (ModelUsage.prompt_tokens * func.coalesce(ModelPrice.input_per_1k, 0)
                     + ModelUsage.completion_tokens * func.coalesce(ModelPrice.output_per_1k, 0)) / 1000), 0),
            ).select_from(ModelUsage).outerjoin(
                ModelPrice, and_(ModelPrice.project_id == ModelUsage.project_id, ModelPrice.model == ModelUsage.model)
            ).where(ModelUsage.project_id == project_id, ModelUsage.created_at >= lo, ModelUsage.created_at < hi)
        )).one()
        chunk_rows = (await session.execute(
            select(Chunk.document_id, Chunk.content, Document.title)
            .join(Document, Document.id == Chunk.document_id)
            .where(Document.id.in_([d.id for d in docs] or [""]))
            .order_by(Document.created_at, Chunk.position)
            .limit(MAX_SOURCES * 4)
        )).all()

    sources = fit_to_context("", [
        {"document_id": d, "chunk_id": "", "content": c, "title": t} for d, c, t in chunk_rows
    ])[:MAX_SOURCES]
    highlights = {s: [] for s in SECTIONS}
    if sources:
        numbered = "\n\n".join(f"[{i}] ({s['title']}) {s['content']}" for i, s in enumerate(sources, 1))
        try:
            with usage_scope(project_id=project_id, user_id=user_id, feature="digest"):
                extraction = await asyncio.wait_for(
                    _chain.ainvoke({"project_name": project_name, "sources": numbered}),
                    timeout=settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS,
                )
            highlights = await asyncio.to_thread(sanitize_strings, verify_highlights(extraction, sources))
        except Exception as exc:
            # The numbers still go out; only the highlights are missing.
            logger.warning("Digest highlights failed: %s", type(exc).__name__)

    run_counts = dict(runs)
    content = {
        "project_name": project_name,
        "new_documents": [{"id": d.id, "title": d.title, "source_type": d.source_type} for d in docs],
        "questions": questions,
        "debug_runs": sum(run_counts.values()),
        "unanswered": run_counts.get("insufficient_evidence", 0),
        "knowledge_gaps": list(gaps),
        "feedback": {"up": up, "down": down},
        "incidents": {"opened": list(opened), "resolved": list(resolved), "open": still_open},
        "usage": {"tokens": int(tokens), "cost": float(cost)},
        **highlights,
    }
    content["quiet"] = not (docs or questions or content["debug_runs"] or opened or resolved)
    return content


def render(content: dict, start: date, end: date, link: str) -> tuple[str, str]:
    """Plain text and HTML versions of the digest email."""
    period = f"{start:%b %d} – {end:%b %d, %Y}"
    e = html.escape
    labels = {"issues": "Issues raised", "decisions": "Decisions", "open_questions": "Still open"}
    fb = content["feedback"]
    stats = [
        f"{len(content['new_documents'])} new documents",
        f"{content['questions']} chat questions",
        f"{content['debug_runs']} debug analyses",
        f"{fb['up']} helpful / {fb['down']} not helpful ratings",
        f"{content['incidents']['open']} open incidents",
    ]

    text = [f"DevLens weekly digest: {content['project_name']}", period, "", " · ".join(stats), ""]
    body = [
        f"<h2 style='margin:0 0 4px'>{e(content['project_name'])}</h2>",
        f"<p style='color:#667085;margin:0 0 16px'>Weekly digest · {e(period)}</p>",
        f"<p style='margin:0 0 16px'>{' · '.join(e(s) for s in stats)}</p>",
    ]
    for section, label in labels.items():
        items = content.get(section) or []
        if not items:
            continue
        text.append(label.upper())
        body.append(f"<h3 style='margin:20px 0 8px'>{e(label)}</h3><ul style='padding-left:20px;margin:0'>")
        for item in items:
            text += [f"- {item['text']}", f'  "{item["excerpt"]}" ({item["title"]})']
            body.append(
                f"<li style='margin-bottom:8px'>{e(item['text'])}<br>"
                f"<span style='color:#667085;font-size:13px'>“{e(item['excerpt'])}” — {e(item['title'])}</span></li>"
            )
        text.append("")
        body.append("</ul>")
    inc = content["incidents"]
    if inc["opened"] or inc["resolved"]:
        text.append("INCIDENTS")
        text += [f"- Opened: {t}" for t in inc["opened"]] + [f"- Resolved: {t}" for t in inc["resolved"]]
        text.append("")
        body.append("<h3 style='margin:20px 0 8px'>Incidents</h3><ul style='padding-left:20px;margin:0'>")
        body += [f"<li>Opened: {e(t)}</li>" for t in inc["opened"]] + [f"<li>Resolved: {e(t)}</li>" for t in inc["resolved"]]
        body.append("</ul>")
    if content["knowledge_gaps"]:
        text.append("QUESTIONS DEVLENS COULDN'T ANSWER (consider importing more)")
        text += [f"- {q}" for q in content["knowledge_gaps"]]
        text.append("")
        body.append("<h3 style='margin:20px 0 8px'>Questions DevLens couldn't answer</h3>"
                    "<p style='color:#667085;margin:0 0 8px'>Importing related chats or logs would help.</p>"
                    "<ul style='padding-left:20px;margin:0'>")
        body += [f"<li>{e(q)}</li>" for q in content["knowledge_gaps"]]
        body.append("</ul>")
    text += [f"Open the project: {link}", "", "Names and secrets are redacted. Manage digest emails on the project's Overview page."]
    body.append(
        f"<p style='margin:24px 0 8px'><a href='{e(link)}' style='color:#4f46e5'>Open the project in DevLens</a></p>"
        "<p style='color:#98a2b3;font-size:12px'>Names and secrets are redacted. "
        "Manage digest emails on the project's Overview page.</p>"
    )
    page = ("<div style='font-family:Inter,Segoe UI,Arial,sans-serif;font-size:14px;color:#101828;"
            "max-width:600px;margin:0 auto;padding:16px'>" + "".join(body) + "</div>")
    return "\n".join(text), page


async def recipients(project_id: str, only_user: str | None = None) -> list[str]:
    async with SessionLocal() as session:
        stmt = (
            select(User.email)
            .join(ProjectMember, ProjectMember.user_id == User.id)
            .outerjoin(DigestSubscription, and_(
                DigestSubscription.user_id == User.id, DigestSubscription.project_id == project_id
            ))
            .where(ProjectMember.project_id == project_id, func.coalesce(DigestSubscription.enabled, True))
        )
        if only_user:
            stmt = select(User.email).where(User.id == only_user)
        return list((await session.scalars(stmt)).all())


async def generate(digest_id: str) -> None:
    async with SessionLocal() as session:
        digest = await session.get(Digest, digest_id)
        project_id, kind, start, end, requester = (
            digest.project_id, digest.kind, digest.period_start, digest.period_end, digest.requested_by,
        )
    tz = ZoneInfo(settings.DIGEST_TIMEZONE)
    status, sent, content = "error", 0, {}
    try:
        content = await build_content(project_id, start, end, tz, requester)
        status = "ready"
        if not content["quiet"] or kind == "preview":
            text, page = render(content, start, end, f"{settings.FRONTEND_URL}/projects/{project_id}/overview")
            subject = f"DevLens weekly digest: {content['project_name']}" + (" (preview)" if kind == "preview" else "")
            for email in await recipients(project_id, only_user=requester if kind == "preview" else None):
                await send_email(email, subject, text, page)
                sent += 1
    except Exception as exc:
        logger.error("Digest failed: %s", type(exc).__name__)
    async with SessionLocal() as session:
        await session.execute(
            update(Digest).where(Digest.id == digest_id).values(status=status, content=content, sent_count=sent)
        )
        await session.commit()


async def start(digest_id: str) -> None:
    await jobs.enqueue("digest", digest_id, job_id=f"digest:{digest_id}")


def due_period(now: datetime, weekday: int, hour: int) -> tuple[date, date] | None:
    """Last week's period once this week's send time has passed, else None.

    `now` is in the digest time zone. Digests always cover Monday to Sunday of the
    previous week, whichever weekday they're sent on.
    """
    send_day = now.date() - timedelta(days=(now.weekday() - weekday) % 7)
    send_at = datetime.combine(send_day, time(hour), now.tzinfo)
    if now < send_at:
        return None
    # Relative to the scheduled send, not to now: a Friday digest checked on Wednesday is
    # still the one for the week before that Friday.
    return last_full_week(send_at)


async def queue_weekly(now: datetime | None = None) -> list[str]:
    """Create (and send) last week's digest for every project once its send time has passed."""
    tz = ZoneInfo(settings.DIGEST_TIMEZONE)
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    period = due_period(now, settings.DIGEST_WEEKDAY, settings.DIGEST_HOUR)
    if period is None:
        return []
    start_day, end_day = period
    created = []
    async with SessionLocal() as session:
        project_ids = (await session.scalars(select(Project.id))).all()
        for pid in project_ids:
            # The unique key makes this a claim: if another worker inserted it first, nothing happens.
            digest_id = await session.scalar(
                insert(Digest)
                .values(project_id=pid, kind="weekly", period_start=start_day, period_end=end_day, status="generating",
                        content={})
                .on_conflict_do_nothing(index_elements=["project_id", "period_start", "kind"])
                .returning(Digest.id)
            )
            if digest_id:
                created.append(digest_id)
        await session.commit()
    for digest_id in created:
        await start(digest_id)
    return created
