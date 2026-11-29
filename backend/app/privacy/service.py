"""Privacy Gateway: deterministic detection and redaction.

No LLM is involved here. Everything that reaches the graph, the database or
the client passes through these functions first.
"""
import asyncio
import hashlib
import hmac
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache

from app.core.config import settings
from app.privacy.policy import (
    CASE_SENSITIVE_ENTITIES,
    ENTROPY_CANDIDATE,
    ENTROPY_MIN_BITS,
    NAME_PART_MIN_LENGTH,
    NAME_STOPWORDS,
    PII_ENTITIES,
    PII_PATTERNS,
    PII_SCORE_THRESHOLD,
    SECRET_PATTERNS,
)


@dataclass
class Finding:
    """Safe metadata about a redaction. Never holds the original value."""

    entity_type: str
    start: int
    end: int


@dataclass
class SanitizationResult:
    text: str
    findings: list[Finding] = field(default_factory=list)


@lru_cache(maxsize=1)
def _analyzer():
    from presidio_analyzer import AnalyzerEngine

    return AnalyzerEngine()


def _detect_patterns(text: str, patterns) -> list[Finding]:
    findings = []
    for pattern in patterns:
        for m in pattern.regex.finditer(text):
            findings.append(Finding(pattern.name, m.start(), m.end()))
    return findings


_HEX = re.compile(r"[0-9a-fA-F]+")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _entropy(token: str) -> float:
    counts = {c: token.count(c) for c in set(token)}
    return -sum(n / len(token) * math.log2(n / len(token)) for n in counts.values())


def _detect_high_entropy(text: str) -> list[Finding]:
    """Long, random-looking tokens: letters and digits mixed, near-maximal entropy.

    Hex strings (commit SHAs, SHA-256 digests) and UUIDs are identifiers people need to see,
    and stay. So do words joined by separators (snake_case, kebab-case) and paths, whose parts
    read as words rather than noise.
    """
    found = []
    for m in ENTROPY_CANDIDATE.finditer(text):
        token = m.group().rstrip("=")
        if _HEX.fullmatch(token) or _UUID.fullmatch(token):
            continue
        if not (any(c.isdigit() for c in token) and any(c.isalpha() for c in token)):
            continue
        if not (any(c.islower() for c in token) and any(c.isupper() for c in token)) and len(token) < 32:
            continue  # one-case tokens need to be longer to be convincing
        # Words joined by separators: some_long_identifier_name, docs/Phase-0-Foundation,
        # api/v1/voice/callback, e47a2c8f91b3_workspace_brand_setups. Random tokens rarely
        # split into mostly alphabetic pieces of four letters or more.
        parts = [p for p in re.split(r"[_/-]", token) if p]
        if len(parts) >= 2 and sum(len(p) >= 4 and p.isalpha() for p in parts) * 2 >= len(parts):
            continue
        if _entropy(token) >= ENTROPY_MIN_BITS:
            found.append(Finding("POSSIBLE_SECRET", m.start(), m.end()))
    return found


def _detect_pii(text: str) -> list[Finding]:
    results = _analyzer().analyze(
        text=text,
        entities=PII_ENTITIES,
        language="en",
        score_threshold=PII_SCORE_THRESHOLD,
    )
    return [
        Finding(r.entity_type, r.start, r.end)
        for r in results
        if not (r.entity_type in CASE_SENSITIVE_ENTITIES and text[r.start:r.end].islower())
    ]


def _name_variants(name: str) -> list[str]:
    """The full name plus each meaningful part, so "Sooraj Ghosh" also matches "Sooraj"."""
    parts = [
        p for p in re.split(r"[\s._-]+", name)
        if len(p) >= NAME_PART_MIN_LENGTH and p.lower() not in NAME_STOPWORDS and not p.isdigit()
    ]
    return [name, *parts]


# Keyed so the stored hashes can't be matched against a public list of name hashes.
_WORD = re.compile(r"[\w'][\w'.-]*")
MAX_NAME_WORDS = 4


@lru_cache(maxsize=4)
def _name_keys(name_hash_key: str, jwt_secret: str) -> tuple[bytes, ...]:
    """The key new hashes are made with, then any older key still accepted when matching.

    NAME_HASH_KEY is its own secret, so rotating JWT_SECRET (signing tokens) no longer silently
    stops known names being redacted. Before it existed, the key came from JWT_SECRET; hashes
    stored then still match as long as JWT_SECRET is unchanged. They can't be re-made: only
    hashes are stored, never the names.
    """
    legacy = hmac.new(jwt_secret.encode(), b"devlens-name-hash", hashlib.sha256).digest()
    if not name_hash_key:
        return (legacy,)
    current = hmac.new(name_hash_key.encode(), b"devlens-name-hash", hashlib.sha256).digest()
    return (current, legacy)


def _keys() -> tuple[bytes, ...]:
    return _name_keys(settings.NAME_HASH_KEY, settings.JWT_SECRET)


def _hash_with(key: bytes, phrase: str) -> str:
    return hmac.new(key, " ".join(phrase.lower().split()).encode(), hashlib.sha256).hexdigest()


def name_hash(phrase: str) -> str:
    """The hash stored for a name: made with the current key."""
    return _hash_with(_keys()[0], phrase)


def _matches(phrase: str, hashes: set[str]) -> bool:
    return any(_hash_with(key, phrase) in hashes for key in _keys())


def name_hashes(names: Iterable[str]) -> list[str]:
    """Hashes of each name and its meaningful parts, for matching in later text."""
    return sorted({name_hash(v) for n in names if n and n.strip() for v in _name_variants(n.strip().lower())})


def _detect_hashed_names(text: str, hashes: set[str]) -> list[Finding]:
    """Find names known only by hash: try every run of 1 to 4 words against the set."""
    words = list(_WORD.finditer(text))
    findings = []
    for i in range(len(words)):
        for j in range(i, min(i + MAX_NAME_WORDS, len(words))):
            start, end = words[i].start(), words[j].end()
            if _matches(text[start:end], hashes):
                findings.append(Finding("PERSON", start, end))
    return findings


def _detect_known_names(text: str, known_names: Iterable[str]) -> list[Finding]:
    """Redact known people (e.g. chat participants) wherever they appear, case-insensitively.

    Each person gets a stable label (PERSON_1, PERSON_2, ...) so a redacted conversation
    still shows who said what. A name part shared by two people gets the generic PERSON.
    """
    labels: dict[str, str] = {}
    # Case-insensitive de-duplication, keeping first-appearance order for numbering.
    people = dict.fromkeys(n.strip().lower() for n in known_names if n and n.strip())
    for i, name in enumerate(people, start=1):
        own = f"PERSON_{i}"
        for variant in _name_variants(name):
            labels[variant] = own if labels.get(variant, own) == own else "PERSON"

    findings = []
    for key, label in labels.items():
        for m in re.finditer(rf"(?<!\w){re.escape(key)}(?!\w)", text, re.I):
            findings.append(Finding(label, m.start(), m.end()))
    return findings


def _merge(findings: list[Finding]) -> list[Finding]:
    """Merge overlapping spans; the earliest-starting, longest span wins the label."""
    merged: list[Finding] = []
    for f in sorted(findings, key=lambda f: (f.start, -f.end)):
        if merged and f.start < merged[-1].end:
            merged[-1].end = max(merged[-1].end, f.end)
        else:
            merged.append(Finding(f.entity_type, f.start, f.end))
    return merged


def _redact(text: str, findings: list[Finding]) -> str:
    out, cursor = [], 0
    for f in findings:
        out.append(text[cursor:f.start])
        out.append(f"<{f.entity_type}>")
        cursor = f.end
    out.append(text[cursor:])
    return "".join(out)


def sanitize(
    text: str,
    *,
    detect_pii: bool = True,
    detect_names: bool = True,
    known_names: Iterable[str] = (),
    known_name_hashes: set[str] | None = None,
) -> SanitizationResult:
    """Find and redact secrets and personal data.

    detect_names=False skips the NER model (names, places) but keeps the pattern detectors:
    for source code, where NER mostly flags identifiers and is slow on large files.
    """
    # Order matters for overlaps: on equal spans the earlier detector's label wins.
    findings = _detect_patterns(text, SECRET_PATTERNS)
    findings += _detect_high_entropy(text)
    names = _detect_known_names(text, known_names)
    if known_name_hashes:
        names += _detect_hashed_names(text, known_name_hashes)
    findings += names
    if detect_pii:
        findings += _detect_patterns(text, PII_PATTERNS)
        # Known names are exact; a model's name or place guess overlapping one tends to run
        # on into the following words ("Vikash Kumar free ho koi"), so the known name wins.
        # Other entities always stay: in "alice.smith@example.com" the email must cover it all.
        findings += [
            f for f in (_detect_pii(text) if detect_names else [])
            if f.entity_type not in CASE_SENSITIVE_ENTITIES
            or not any(f.start < n.end and n.start < f.end for n in names)
        ]
    merged = _merge(findings)
    return SanitizationResult(text=_redact(text, merged), findings=merged)


def contains_sensitive_data(text: str, *, detect_pii: bool = True) -> bool:
    return bool(sanitize(text, detect_pii=detect_pii).findings)


async def sanitize_text(text: str) -> str:
    """Return sanitized text only. Runs off the event loop since Presidio is CPU-bound."""
    result = await asyncio.to_thread(sanitize, text)
    return result.text


def sanitize_strings(value):
    """Sanitize every string inside nested lists and dicts (model output before it's stored)."""
    if isinstance(value, str):
        return sanitize(value).text
    if isinstance(value, list):
        return [sanitize_strings(v) for v in value]
    if isinstance(value, dict):
        return {k: sanitize_strings(v) for k, v in value.items()}
    return value
