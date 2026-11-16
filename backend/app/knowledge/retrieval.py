import re
from typing import NotRequired, TypedDict

from sqlalchemy import or_, select

from app.ai.llm import embeddings
from app.core.config import settings
from app.db.models import Chunk, Document
from app.db.session import SessionLocal


# Prompt budgeting, in characters since Ollama exposes no tokenizer. Logs and code run
# about 3 characters per token. The reserve covers the system prompt, format instructions
# and the model's answer.
CHARS_PER_TOKEN = 3
PROMPT_RESERVE_TOKENS = 2500
EVIDENCE_HEADER_CHARS = 200


# Exact-match search finds what embeddings blur: identifiers, file names, error codes.
EXACT_MATCH_LIMIT = 3
_IDENTIFIER = re.compile(
    r"`([^`]{3,80})`"                                   # anything in backticks
    r"|\b([\w.-]+/[\w./-]+|[\w-]+\.(?:py|js|ts|tsx|jsx|go|java|rb|php|rs|cs|kt|sql|ya?ml|json|toml))\b"  # paths
    r"|\b([a-z]+_[a-z0-9_]+|[a-z]+[A-Z]\w+|[A-Z][a-z]+[A-Z]\w+|[A-Z][A-Z0-9]{1,9}-\d+)\b"  # snake_case, camelCase, JIRA-12
)


class Evidence(TypedDict):
    document_id: str
    chunk_id: str
    content: str
    # Where the chunk came from: a file path for code, a title otherwise.
    title: NotRequired[str]
    source_type: NotRequired[str]


def identifiers(question: str) -> list[str]:
    found = [next(g for g in m.groups() if g) for m in _IDENTIFIER.finditer(question)]
    # Placeholders like <PERSON_1> aren't identifiers.
    return [f for f in dict.fromkeys(found) if not re.fullmatch(r"[A-Z]+_\d+", f)][:5]


def _evidence(chunk: Chunk, title: str, source_type: str) -> Evidence:
    return Evidence(document_id=chunk.document_id, chunk_id=chunk.id, content=chunk.content,
                    title=title, source_type=source_type)


async def retrieve_project_evidence(
    *, project_id: str, question: str, limit: int = 8, source_types: list[str] | None = None
) -> list[Evidence]:
    """Vector search scoped to one project, plus exact matches for identifiers in the question.

    The project filter is part of the SQL query itself, so authorization does
    not depend on post-filtering. Chunks are sanitized at import time.
    """
    query_vector = await embeddings.aembed_query(question)
    names = identifiers(question)
    scope = [Chunk.project_id == project_id]
    if source_types:
        scope.append(Document.source_type.in_(source_types))
    async with SessionLocal() as session:
        exact = []
        if names:
            exact = (await session.execute(
                select(Chunk, Document.title, Document.source_type)
                .join(Document, Document.id == Chunk.document_id)
                .where(*scope, or_(*(Chunk.content.icontains(n, autoescape=True) for n in names)))
                .order_by(Chunk.embedding.cosine_distance(query_vector))
                .limit(EXACT_MATCH_LIMIT)
            )).all()
        nearest = (await session.execute(
            select(Chunk, Document.title, Document.source_type)
            .join(Document, Document.id == Chunk.document_id)
            .where(*scope)
            .order_by(Chunk.embedding.cosine_distance(query_vector))
            .limit(limit)
        )).all()
    seen, found = set(), []
    for chunk, title, source_type in [*exact, *nearest]:
        if chunk.id not in seen:
            seen.add(chunk.id)
            found.append(_evidence(chunk, title, source_type))
    return found[:limit + len(exact)]


def fit_to_context(prompt_text: str, evidence: list[Evidence]) -> list[Evidence]:
    """Keep the best-ranked evidence that fits the model's context window alongside prompt_text."""
    budget = min(
        (settings.OLLAMA_NUM_CTX - PROMPT_RESERVE_TOKENS) * CHARS_PER_TOKEN - len(prompt_text),
        settings.EVIDENCE_TOKEN_BUDGET * CHARS_PER_TOKEN,
    )
    kept = []
    for e in evidence:
        budget -= len(e["content"]) + EVIDENCE_HEADER_CHARS
        if budget < 0:
            break
        kept.append(e)
    return kept
