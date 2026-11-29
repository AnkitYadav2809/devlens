"""The same problem debugged again: worth writing down once.

Debug questions from the last WINDOW_DAYS are embedded (once each, stored on the run) and grouped
when they're near-duplicates. A group of two or more is a recurring problem. Each comes with what
to do: open the published postmortem that already covers it, or write one from its best analysis
(after which "Seen before" answers it in a second).
"""
import json
from datetime import datetime, timedelta, timezone

import numpy as np
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.orm import undefer

from app.ai.llm import embeddings
from app.core.rate_limit import get_redis
from app.db.models import DebugRun
from app.db.session import SessionLocal
from app.postmortems import service as postmortems

WINDOW_DAYS = 60
MAX_RUNS = 300
# Questions this close are the same problem asked again. Measured with nomic-embed-text on real
# debug questions: the same problem reworded 0.85, an exact repeat 1.00; different problems at
# most 0.74 (two different errors from one service), median 0.52.
SAME_PROBLEM = 0.8
MIN_TIMES = 2
CACHE_SECONDS = 600
EXAMPLES = 3


def group(vectors: list[np.ndarray], threshold: float = SAME_PROBLEM) -> list[list[int]]:
    """Greedy clustering by cosine similarity to each group's first (newest) member."""
    unit = [v / (np.linalg.norm(v) or 1.0) for v in vectors]
    groups: list[list[int]] = []
    for i, v in enumerate(unit):
        for g in groups:
            if float(np.dot(unit[g[0]], v)) >= threshold:
                g.append(i)
                break
        else:
            groups.append([i])
    return groups


async def _embed_missing(runs: list[DebugRun]) -> None:
    missing = [r for r in runs if r.question_embedding is None and r.sanitized_question.strip()]
    if not missing:
        return
    vectors = await embeddings.aembed_documents([r.sanitized_question[:2000] for r in missing])
    async with SessionLocal() as session:
        for run, vector in zip(missing, vectors):
            run.question_embedding = vector
            await session.execute(update(DebugRun).where(DebugRun.id == run.id).values(question_embedding=vector))
        await session.commit()


async def find(project_id: str) -> list[dict]:
    key = f"devlens:learning:recurring:{project_id}"
    try:
        if cached := await get_redis().get(key):
            return json.loads(cached)
    except RedisError:
        pass
    since = datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)
    async with SessionLocal() as session:
        runs = list((await session.scalars(
            select(DebugRun).options(undefer(DebugRun.question_embedding))
            .where(DebugRun.project_id == project_id, DebugRun.created_at >= since)
            .order_by(DebugRun.created_at.desc()).limit(MAX_RUNS)
        )).all())
    await _embed_missing(runs)
    runs = [r for r in runs if r.question_embedding is not None]
    out = []
    for g in group([np.asarray(r.question_embedding, dtype=float) for r in runs]):
        if len(g) < MIN_TIMES:
            continue
        members = [runs[i] for i in g]
        best = next((r for r in members if r.status == "supported"), None)
        covered = await postmortems.similar(project_id, members[0].sanitized_question, limit=1)
        strong = next((m for m in covered if m["confidence"] == "strong"), None)
        out.append({
            "times": len(members),
            "latest_at": members[0].created_at.isoformat(),
            "first_at": members[-1].created_at.isoformat(),
            "examples": list(dict.fromkeys(r.sanitized_question[:240] for r in members))[:EXAMPLES],
            "run_ids": [r.id for r in members],
            "unanswered": sum(1 for r in members if r.status != "supported"),
            "best_run_id": best.id if best else None,
            "postmortem": {"id": strong["postmortem"].id, "title": strong["postmortem"].title} if strong else None,
        })
    out.sort(key=lambda c: (-c["times"], c["latest_at"]), reverse=False)
    try:
        await get_redis().set(key, json.dumps(out), ex=CACHE_SECONDS)
    except RedisError:
        pass
    return out
