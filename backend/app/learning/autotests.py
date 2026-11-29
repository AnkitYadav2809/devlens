"""Debug answers people confirmed become test questions, so the search check grows by itself.

When a debug report is rated helpful, or a postmortem is written from it, its question is saved
as a test question whose expected document is the source its top verified cause quoted. The
search-quality check (Insights → Quality) then measures whether search still finds that source
for that question, every time retrieval changes. One question per run; never model calls.
"""
import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.db.models import Document, DebugRun, EvalQuestion
from app.db.session import SessionLocal

logger = logging.getLogger("devlens")


def expected_document(report: dict | None) -> str | None:
    """The real document the top verified cause quotes first (not a live tool result)."""
    for cause in (report or {}).get("likely_causes") or []:
        for e in cause.get("evidence") or []:
            doc = e.get("document_id") or ""
            if doc and not doc.startswith(("tool:", "read:")):
                return doc
    return None


async def from_debug_run(*, project_id: str, run_id: str, user_id: str, origin: str) -> bool:
    """Save the run as a test question. False when it can't (no verified source) or already is."""
    try:
        async with SessionLocal() as session:
            run = await session.scalar(select(DebugRun).where(DebugRun.id == run_id, DebugRun.project_id == project_id))
            if run is None or run.status != "supported":
                return False
            doc = expected_document(run.report)
            if not doc or not await session.scalar(select(Document.id).where(Document.id == doc)):
                return False
            result = await session.execute(
                insert(EvalQuestion).values(
                    project_id=project_id, question=run.sanitized_question[:4000], expected_keywords=[],
                    expected_document_id=doc, created_by=user_id, origin=origin, source_id=run_id,
                ).on_conflict_do_nothing(index_elements=["project_id", "source_id"],
                                         index_where=EvalQuestion.source_id.is_not(None))
            )
            await session.commit()
            return bool(result.rowcount)
    except Exception as exc:  # learning must never break what triggered it
        logger.warning("Automatic test question not saved: %s", type(exc).__name__)
        return False
