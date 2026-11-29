"""Evaluation runs: re-ask a project's saved questions and score the answers.

Scoring is deterministic so runs are comparable across models and prompt versions:
an answer must cite at least one source, contain every expected keyword, and (when set)
cite the expected document. The score is the share of checks passed.
"""
import asyncio
import hashlib
import logging
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, update

from app.ai.prompts import CHAT_SYSTEM_PROMPT
from app.ai.usage import usage_scope
from app.chat.service import FOLLOW_UP_REMINDER, AnswerStream, build_messages, extract_citations, gather_sources
from app.core import jobs
from app.core.config import settings
from app.db.models import Document, EvalQuestion, EvalResult, EvalRun, ModelUsage, Project
from app.db.session import SessionLocal

logger = logging.getLogger("devlens")

# Running tasks, keyed by project. Held here so they aren't garbage-collected mid-run.


def prompt_version() -> str:
    return hashlib.sha256((CHAT_SYSTEM_PROMPT + FOLLOW_UP_REMINDER).encode()).hexdigest()[:8]


def score(answer: str, citations: list[dict], keywords: list[str], expected_document_id: str | None) -> dict:
    lowered = answer.lower()
    checks = {
        "cited": bool(citations),
        "keywords": {k: k.lower() in lowered for k in keywords},
        "expected_document": (
            any(c["document_id"] == expected_document_id for c in citations) if expected_document_id else None
        ),
    }
    results = [checks["cited"], *checks["keywords"].values()]
    if checks["expected_document"] is not None:
        results.append(checks["expected_document"])
    return {"checks": checks, "score": sum(results) / len(results), "passed": all(results)}


async def start(run_id: str, project_id: str) -> None:
    await jobs.enqueue("eval_run", run_id, project_id, job_id=f"eval:{run_id}")


async def _answer(project_id: str, project_name: str, titles: dict[str, str], question: str, model: str):
    sources = await gather_sources(project_id, question, [])
    messages = build_messages(
        project_name=project_name, document_titles=list(titles.values()), sources=sources, history=[], question=question,
    )
    stream = AnswerStream(messages, model=model)
    answer = ""
    async with asyncio.timeout(settings.MODEL_TIMEOUT_SECONDS + settings.MODEL_QUEUE_TIMEOUT_SECONDS):
        async for piece in stream:
            answer += piece
    answer = answer.strip()
    return answer, extract_citations(answer, sources, titles)


async def run(run_id: str, project_id: str) -> None:
    async with SessionLocal() as session:
        run = await session.get(EvalRun, run_id)
        project_name = await session.scalar(select(Project.name).where(Project.id == project_id))
        questions = (await session.scalars(
            select(EvalQuestion).where(EvalQuestion.project_id == project_id).order_by(EvalQuestion.created_at)
        )).all()
        titles = dict((await session.execute(
            select(Document.id, Document.title).where(Document.project_id == project_id)
        )).all())
        model, started_by = run.model, run.started_by
        # A retried job (the worker restarted mid-run) starts the run over.
        await session.execute(delete(EvalResult).where(EvalResult.run_id == run_id))
        await session.execute(update(EvalRun).where(EvalRun.id == run_id).values(
            status="running", completed=0, passed=0, total_tokens=0,
        ))
        await session.commit()

    try:
        for q in questions:
            result_id = str(uuid.uuid4())
            began = time.monotonic()
            with usage_scope(project_id=project_id, user_id=started_by, feature="eval", ref_id=result_id):
                try:
                    answer, citations = await _answer(project_id, project_name, titles, q.question, model)
                except Exception as exc:
                    # One failed question (usually a timeout) scores zero; the run continues.
                    logger.warning("Eval question failed: %s", type(exc).__name__)
                    answer, citations = "", []
            latency = round((time.monotonic() - began) * 1000)
            graded = score(answer, citations, q.expected_keywords, q.expected_document_id)

            async with SessionLocal() as session:
                tokens = await session.scalar(
                    select(func.coalesce(func.sum(ModelUsage.prompt_tokens + ModelUsage.completion_tokens), 0))
                    .where(ModelUsage.ref_id == result_id)
                )
                session.add(EvalResult(
                    id=result_id, run_id=run_id, question_id=q.id, question=q.question, answer=answer,
                    citations=citations, checks=graded["checks"], score=graded["score"], passed=graded["passed"],
                    latency_ms=latency, tokens=int(tokens),
                ))
                await session.execute(
                    update(EvalRun).where(EvalRun.id == run_id).values(
                        completed=EvalRun.completed + 1,
                        passed=EvalRun.passed + int(graded["passed"]),
                        total_tokens=EvalRun.total_tokens + int(tokens),
                    )
                )
                await session.commit()
        status = "done"
    except asyncio.CancelledError:
        status = "error"
        raise
    except Exception as exc:
        logger.error("Eval run failed: %s", type(exc).__name__)
        status = "error"
    finally:
        async with SessionLocal() as session:
            avg_score, avg_latency = (await session.execute(
                select(func.avg(EvalResult.score), func.avg(EvalResult.latency_ms)).where(EvalResult.run_id == run_id)
            )).one()
            await session.execute(
                update(EvalRun).where(EvalRun.id == run_id).values(
                    status=status, avg_score=avg_score,
                    avg_latency_ms=round(avg_latency) if avg_latency is not None else None,
                    finished_at=datetime.now(timezone.utc),
                )
            )
            await session.commit()
