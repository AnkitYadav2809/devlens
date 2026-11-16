"""Workflow A: chat import.

upload → parse → detect → redact → review preview → confirm → chunk + embed.
Only sanitized text is ever stored; the raw upload lives in memory for one request.
"""
import asyncio
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePath

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.ai.llm import embeddings
from app.core.config import settings
from app.privacy.policy import SECRET_PATTERNS
from app.privacy.service import name_hashes, sanitize

SOURCE_TYPES = ("chat", "log", "code", "doc")
TEXT_EXTENSIONS = {".txt", ".md", ".log", ".json"}

_TEXT_KEYS = ("text", "content", "message", "body")
_AUTHOR_KEYS = ("user_name", "author", "sender", "from", "user", "name")
_TIME_KEYS = ("timestamp", "date", "time", "ts")

# WhatsApp text exports: "[3:38 pm, 5/10/2026] Name: text" (iOS) or "5/10/26, 3:38 pm - Name: text"
# (Android). Not anchored to line starts: copied chats often lose their line breaks.
_DATE = r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}"
_TIME = r"\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?:\s?[apAP]\.?\s?[mM]\.?)?"
_WHATSAPP_HEADER = re.compile(
    rf"\[?(?:{_DATE},?\s+{_TIME}|{_TIME},?\s+{_DATE})\]?\s*(?:-\s*)?"
    # Names are letters, digits, spaces and a few symbols; anything with "." or ":" is a system line.
    r"(?P<name>[~\u200e\w+' -]{1,60}?)\s*:\s"
)
# "@Utkarsh EZ" style mentions: capitalized words after @. "@all" is not a person.
_MENTION = re.compile(r"@([A-Z][\w'-]*(?:[ \t]+[A-Z][\w'-]*){0,2})")
MAX_NAME_WORDS = 5
# "2026-11-13 14:07:42 ERROR checkout: ..." looks like a chat line, but it's a log line.
_LOG_LEVEL = re.compile(r"(?i)^(?:trace|debug|info|notice|warn|warning|error|err|fatal|critical|crit|severe)\b")

_splitter = RecursiveCharacterTextSplitter(chunk_size=1200, chunk_overlap=150)


class ImportRejected(ValueError):
    """An upload that can't be imported. The message is safe to show the user."""


@dataclass
class ImportPreview:
    source_type: str
    sanitized_content: str
    findings: dict[str, int]
    name_hashes: list[str]


def infer_source_type(filename: str) -> str:
    suffix = PurePath(filename).suffix.lower()
    return {".json": "chat", ".log": "log"}.get(suffix, "doc")


def decode_upload(filename: str, data: bytes) -> str:
    if PurePath(filename).suffix.lower() not in TEXT_EXTENSIONS:
        raise ImportRejected("Unsupported file type. Upload .txt, .md, .log, .json, .pdf, .docx, .xlsx or .pptx.")
    if len(data) > settings.IMPORT_MAX_BYTES:
        raise ImportRejected(f"File is larger than {settings.IMPORT_MAX_BYTES:,} bytes.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportRejected("File must be UTF-8 text.")


def _flatten_text(value) -> str:
    # Telegram exports split formatted text into a list of strings and {"text": ...} fragments.
    if isinstance(value, list):
        return "".join(v if isinstance(v, str) else str(v.get("text", "")) for v in value if isinstance(v, (str, dict)))
    return value if isinstance(value, str) else ""


def _first(message: dict, keys: tuple[str, ...]):
    for key in keys:
        if message.get(key) not in (None, ""):
            return message[key]
    return None


def _author(message: dict) -> str | None:
    author = _first(message, _AUTHOR_KEYS)
    if isinstance(author, dict):
        author = _first(author, ("display_name", "name", "username"))
    return str(author) if author is not None else None


def whatsapp_senders(text: str) -> list[str]:
    names = []
    for m in _WHATSAPP_HEADER.finditer(text):
        name = m.group("name").replace("\u200e", "").strip(" ~")
        if name and len(name.split()) <= MAX_NAME_WORDS and not _LOG_LEVEL.match(name):
            names.append(name)
    return names


def mentioned_names(text: str) -> list[str]:
    return [m.group(1) for m in _MENTION.finditer(text)]


def parse_chat_export(raw: str) -> tuple[str, list[str]]:
    """Turn a JSON chat export into "author: text" lines, plus the authors' names.

    Accepts a list of messages, or an object with a "messages" list (Slack,
    Telegram and Discord exports all fit one of these shapes).
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ImportRejected("File is not valid JSON.")
    messages = data.get("messages") if isinstance(data, dict) else data
    if not isinstance(messages, list):
        raise ImportRejected("Unrecognized chat export: expected a list of messages.")

    lines, authors = [], []
    for message in messages:
        if not isinstance(message, dict):
            continue
        text = _flatten_text(_first(message, _TEXT_KEYS)).strip()
        if not text:
            continue
        author = _author(message)
        if author:
            authors.append(author)
        prefix = " ".join(str(p) for p in (_first(message, _TIME_KEYS), author) if p is not None)
        lines.append(f"{prefix}: {text}" if prefix else text)
    if not lines:
        raise ImportRejected("No messages with text were found in this export.")
    return "\n".join(lines), authors


def build_preview(filename: str, data: bytes, source_type: str | None, *, text: str | None = None) -> ImportPreview:
    """Parse and sanitize an upload. CPU-bound; call it off the event loop.

    `text` is for PDF and Office files, whose text was extracted beforehand.
    """
    raw = text if text is not None else decode_upload(filename, data)
    if PurePath(filename).suffix.lower() == ".json":
        text, participants = parse_chat_export(raw)
        is_chat = True
    elif source_type in ("log", "code") or PurePath(filename).suffix.lower() == ".log":
        # Logs and code have no chat participants; their "name:" prefixes are loggers and labels.
        text, participants, is_chat = raw, [], False
    else:
        text, participants = raw, whatsapp_senders(raw)
        is_chat = bool(participants)
    if not text.strip():
        raise ImportRejected("File is empty.")

    # Chat participants are known exactly, so redact them by name rather than relying on
    # the NER model, which misses many non-English names. Mentions only count in chats:
    # in code, "@Override" is not a person.
    known_names = participants + mentioned_names(text) if is_chat else []
    result = sanitize(text, known_names=known_names)
    return ImportPreview(
        source_type=source_type or ("chat" if is_chat else infer_source_type(filename)),
        sanitized_content=result.text,
        # Count people as PERSON overall; per-person labels would just list participants.
        findings=dict(Counter(re.sub(r"_\d+$", "", f.entity_type) for f in result.findings)),
        name_hashes=name_hashes(known_names),
    )


def chunk_text(text: str) -> list[str]:
    return [c for c in _splitter.split_text(text) if c.strip()]


async def embed_chunks(chunks: list[str]) -> list[list[float]]:
    # Invariant check: previews are sanitized at upload, so nothing secret-shaped may remain.
    if any(p.regex.search(c) for c in chunks for p in SECRET_PATTERNS):
        raise ValueError("Unsanitized content reached the embedding step")
    vectors = await asyncio.wait_for(
        embeddings.aembed_documents(chunks), timeout=settings.MODEL_TIMEOUT_SECONDS
    )
    if any(len(v) != settings.EMBEDDING_DIM for v in vectors):
        raise ValueError("Embedding dimension does not match EMBEDDING_DIM")
    return vectors
