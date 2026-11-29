import re
from typing import NotRequired, TypedDict

from sqlalchemy import or_, select

from app.ai.llm import embeddings
from app.core.config import settings
from app.db.models import Chunk, Document
from app.debugging import stacktrace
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


# Stack-trace frames in the question are looked up by file and line: the chunk that holds the
# failing line is better evidence than anything similarity can find.
FRAME_MATCH_LIMIT = 3
FRAME_CANDIDATES = 200
_CODE_HEADER = re.compile(r"^File: (?P<path>.+?) \(lines (?P<a>\d+)-(?P<b>\d+)\)")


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


def _suffix_match(a: str, b: str) -> int:
    """How many trailing path components two paths share ("x/app/db.py" and "app/db.py": 2)."""
    pa, pb = a.lower().strip("/").split("/"), b.lower().strip("/").split("/")
    n = 0
    while n < min(len(pa), len(pb)) and pa[-1 - n] == pb[-1 - n]:
        n += 1
    return n


def best_frame_chunk(frame: stacktrace.Frame, candidates: list[tuple[str, str]]) -> str | None:
    """Of (chunk_id, content) code chunks, the one holding the frame's line in the best-matching file.

    A trace shows the path on the machine that ran the code (/srv/app/services/pay.py); the
    index has the path in the repository (app/services/pay.py). The longest shared tail wins.
    """
    best, best_score = None, 0
    for chunk_id, content in candidates:
        m = _CODE_HEADER.match(content)
        if not m or not int(m["a"]) <= (frame.line or 0) <= int(m["b"]):
            continue
        score = _suffix_match(frame.path, m["path"])
        if score > best_score:
            best, best_score = chunk_id, score
    return best


async def _frame_chunks(session, scope: list, question: str) -> list:
    rows = []
    for frame in stacktrace.frame_targets(question, limit=FRAME_MATCH_LIMIT):
        name = frame.path.rsplit("/", 1)[-1]
        if len(name) < 3:
            continue
        candidates = (await session.execute(
            select(Chunk, Document.title, Document.source_type)
            .join(Document, Document.id == Chunk.document_id)
            .where(*scope, Chunk.content.ilike(f"File: %{_escape_like(name)} (lines %", escape="\\"))
            .limit(FRAME_CANDIDATES)
        )).all()
        chosen = best_frame_chunk(frame, [(c.id, c.content) for c, _, _ in candidates])
        rows += [r for r in candidates if r[0].id == chosen]
    return rows


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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
        framed = await _frame_chunks(session, scope, question)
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
    for chunk, title, source_type in [*framed, *exact, *nearest]:
        if chunk.id not in seen:
            seen.add(chunk.id)
            found.append(_evidence(chunk, title, source_type))
    return found[:limit + len(exact) + len(framed)]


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
