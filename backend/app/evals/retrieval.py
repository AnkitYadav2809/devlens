"""Retrieval check: does search find the document a question is about? No model needed.

For every saved test question with an expected document, run the same project search Chat and
Debug use and note where that document first ranks. Reports recall@k (share of questions
whose document is in the top k) and MRR (mean of 1/rank). It takes one embedding per question,
so it runs in seconds: measure it before and after changing anything about retrieval.

From a shell:  python -m app.evals.retrieval <project_id>
"""
import asyncio
import sys

from sqlalchemy import select

from app.db.models import EvalQuestion
from app.db.session import SessionLocal
from app.knowledge.retrieval import retrieve_project_evidence

K_VALUES = (1, 3, 5, 10)
SEARCH_DEPTH = 20


def first_rank(document_id: str, ranked_document_ids: list[str]) -> int | None:
    """1-based rank of the document's best passage among distinct documents, or None."""
    distinct = list(dict.fromkeys(ranked_document_ids))
    return distinct.index(document_id) + 1 if document_id in distinct else None


def summarize(ranks: list[int | None]) -> dict:
    n = len(ranks)
    if not n:
        return {"questions": 0, "recall": {f"@{k}": None for k in K_VALUES}, "mrr": None}
    return {
        "questions": n,
        "recall": {f"@{k}": round(sum(1 for r in ranks if r and r <= k) / n, 3) for k in K_VALUES},
        "mrr": round(sum(1 / r for r in ranks if r) / n, 3),
    }


async def evaluate(project_id: str) -> dict:
    async with SessionLocal() as session:
        questions = (await session.scalars(
            select(EvalQuestion).where(
                EvalQuestion.project_id == project_id, EvalQuestion.expected_document_id.is_not(None),
            ).order_by(EvalQuestion.created_at)
        )).all()
    results = []
    for q in questions:
        found = await retrieve_project_evidence(project_id=project_id, question=q.question, limit=SEARCH_DEPTH)
        rank = first_rank(q.expected_document_id, [e["document_id"] for e in found])
        results.append({"question_id": q.id, "question": q.question, "expected_document_id": q.expected_document_id,
                        "rank": rank})
    return {**summarize([r["rank"] for r in results]), "depth": SEARCH_DEPTH, "results": results}


def _main() -> None:
    report = asyncio.run(evaluate(sys.argv[1]))
    print(f"{report['questions']} questions with an expected document")
    for k, v in report["recall"].items():
        print(f"  recall{k}: {v}")
    print(f"  MRR: {report['mrr']}")
    for r in report["results"]:
        print(f"  {'miss' if r['rank'] is None else '#' + str(r['rank']):>5}  {r['question'][:90]}")


if __name__ == "__main__":
    _main()
