"""Speech to text with faster-whisper (Whisper on CTranslate2), locally on the CPU.

The model loads on first use and stays loaded. It runs on samples already decoded in a
sandboxed child process (media/audio.py), one transcription at a time: the local LLM shares
the same cores. The result is redacted by the caller like anything typed.
"""
import asyncio
import importlib.util
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath

from sqlalchemy import select

from app.core.config import settings
from app.db.models import Document
from app.db.session import SessionLocal

# Whisper writes what it expects to hear. Without help, "Postgres" comes out as "poster's",
# "Redis" as "readies" and "pool.py" as "pull.py"; naming the words in the prompt fixes that
# at no cost in speed (measured: same time, all three right).
INITIAL_PROMPT = (
    "A software developer asking about code, logs, errors, stack traces, deploys, CI, APIs and databases."
)
TECH_TERMS = (
    "Postgres, PostgreSQL, pgvector, Redis, MySQL, MongoDB, SQLite, Kafka, RabbitMQ, Kubernetes, kubectl, "
    "Docker, nginx, Terraform, AWS, GCP, Azure, GitHub, GitLab, Jira, Slack, FastAPI, Django, Flask, "
    "React, TypeScript, JavaScript, Node.js, Vite, Python, Go, Rust, Java, Kotlin, GraphQL, gRPC, REST, "
    "OAuth, JWT, CI/CD, Ollama, LangGraph, LangChain, Celery, arq, Alembic, SQLAlchemy, pytest, npm, YAML, JSON"
)
# The prompt shares Whisper's 448-token window with the transcript; keep it well under half.
MAX_PROJECT_TERMS = 40
MAX_PROMPT_CHARS = 900
VOCABULARY_TTL_SECONDS = 300
_vocabulary_cache: dict[str, tuple[float, list[str]]] = {}
# Folder names Whisper already spells right; naming them only crowds out the project's own words.
GENERIC_FOLDERS = {
    "src", "lib", "app", "apps", "modules", "module", "tests", "test", "docs", "scripts", "utils", "util",
    "common", "core", "api", "migrations", "versions", "static", "public", "components", "pages", "packages",
    "internal", "cmd", "pkg", "config", "assets", "build", "dist", "vendor", "examples", "services",
}

# How Whisper mishears developer words, especially from compressed browser audio, even with
# them in the prompt (measured: "Postgres" → "poster is", "nginx" → "engine x"). Only phrases
# that almost never mean anything else in a question about software; the person reviews the
# transcript before it's sent, so a wrong fix is visible and editable.
CORRECTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.I), fix) for p, fix in [
        (r"\bpost[- ]?gres(?:s|ql)?\b|\bposter(?:'s| is)? (?=(?:migration|database|db|table|query|server|connection|instance)s?\b)", "Postgres "),
        (r"\bpost[- ]?gre ?sql\b|\bpostgre sequel\b", "PostgreSQL"),
        (r"\bengine[- ]?x\b", "nginx"),
        (r"\b(?:reddis|readies|redness) (?=(?:cache|connection|queue|server|instance|limit|key|cluster)s?\b)", "Redis "),
        (r"\bpg[- ]vector\b", "pgvector"),
        (r"\bcube[- ]?(?:control|cuddle|ctl)\b", "kubectl"),
        (r"\bkuber ?net(?:t)?(?:ies|ease|is)\b", "Kubernetes"),
        (r"\bfast[- ]api\b", "FastAPI"),
        (r"\bget[- ]hub\b", "GitHub"),
        (r"\bget[- ]lab\b", "GitLab"),
        (r"\bpie[- ]?test\b|\bpi test\b", "pytest"),
        (r"\btype[- ]script\b", "TypeScript"),
        (r"\bnode[- ]?js\b|\bnode dot js\b", "Node.js"),
        (r"\blang[- ]graph\b", "LangGraph"),
        (r"\blang[- ]chain\b", "LangChain"),
        (r"\b(?:o|oh)[- ]llama\b", "Ollama"),
        (r"\bsequel alchemy\b", "SQLAlchemy"),
        (r"\bgraph ?q ?l\b", "GraphQL"),
        (r"\bci ?/ ?cd\b|\bc i c d\b", "CI/CD"),
    ]
]


def correct_terms(text: str) -> str:
    for pattern, fix in CORRECTIONS:
        text = pattern.sub(fix, text)
    return re.sub(r" {2,}", " ", text).strip()


_one_at_a_time = asyncio.Semaphore(1)


@dataclass
class Transcript:
    text: str
    language: str | None
    duration: float


def available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


@lru_cache(maxsize=1)
def _model():
    from faster_whisper import WhisperModel

    return WhisperModel(
        settings.STT_MODEL,
        device="cpu",
        compute_type="int8",
        cpu_threads=settings.STT_THREADS,
        download_root=settings.STT_MODEL_DIR or None,
    )


def vocabulary_from_titles(titles: list[str]) -> list[str]:
    """The project's own names from its code paths: distinctive folders first, then file names.

    "app/billing/pool.py" gives "billing" and "pool.py"; generic folders ("src", "tests") are
    left out. Within each group, names that appear more often come first.
    """
    folders: dict[str, int] = {}
    files: dict[str, int] = {}
    for title in titles:
        if " " in title or "/" not in title and "." not in title:
            continue  # chat days, issue titles: not code paths
        path = PurePosixPath(title)
        for part in path.parent.parts:
            if part.lower() not in GENERIC_FOLDERS and re.fullmatch(r"[A-Za-z][\w.-]{2,39}", part):
                folders[part] = folders.get(part, 0) + 1
        # Not "__init__.py", nor generated names like migrations' "1214342a4279_initial_setup.py".
        if (re.fullmatch(r"[\w-][\w.-]{2,39}", path.name) and not path.name.startswith("__")
                and not re.search(r"[0-9a-f]{8,}", path.name)):
            files[path.name] = files.get(path.name, 0) + 1
    ranked = sorted(folders, key=lambda w: (-folders[w], w)) + sorted(files, key=lambda w: (-files[w], w))
    return list(dict.fromkeys(ranked))[:MAX_PROJECT_TERMS]


async def project_vocabulary(project_id: str) -> list[str]:
    """The project's own words (file and folder names from its code), cached for a few minutes."""
    cached = _vocabulary_cache.get(project_id)
    if cached and time.monotonic() - cached[0] < VOCABULARY_TTL_SECONDS:
        return cached[1]
    async with SessionLocal() as session:
        titles = list(await session.scalars(
            select(Document.title).where(Document.project_id == project_id, Document.source_type == "code").limit(3000)
        ))
    words = vocabulary_from_titles(titles)
    _vocabulary_cache[project_id] = (time.monotonic(), words)
    return words


def build_prompt(vocabulary: list[str]) -> str:
    """The prompt with as many project words as fit whole (never cut mid-word)."""
    terms = TECH_TERMS
    for word in vocabulary:
        if len(f"{INITIAL_PROMPT} Terms: {terms}, {word}.") > MAX_PROMPT_CHARS:
            break
        terms += f", {word}"
    return f"{INITIAL_PROMPT} Terms: {terms}."


def _transcribe(samples, prompt: str, beam_size: int) -> Transcript:
    segments, info = _model().transcribe(
        samples,
        language=settings.STT_LANGUAGE or None,
        beam_size=beam_size,
        # Silero VAD (bundled) skips silence, which Whisper otherwise fills with invented text.
        vad_filter=True,
        initial_prompt=prompt,
        condition_on_previous_text=False,
    )
    # Segments are produced lazily: this is where the model actually runs.
    text = correct_terms(" ".join(s.text.strip() for s in segments))
    return Transcript(text=text, language=getattr(info, "language", None), duration=float(getattr(info, "duration", 0.0)))


async def transcribe(samples, vocabulary: list[str] | None = None, *, partial: bool = False) -> Transcript:
    """`partial`: a live preview while someone is still talking; always greedy, for speed."""
    prompt = build_prompt(vocabulary or [])
    async with _one_at_a_time:
        return await asyncio.to_thread(_transcribe, samples, prompt, 1 if partial else settings.STT_BEAM_SIZE)
