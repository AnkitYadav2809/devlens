"""Text to speech with Piper, locally on the CPU.

Only redacted text is spoken: answers are redacted sentence by sentence before they reach the
browser, and the speech endpoint redacts what it's given once more. Placeholders such as
<PERSON_1> are read as "a redacted name" rather than spelled out, and Markdown, citation
markers and links are tidied into something worth hearing.
"""
import asyncio
import importlib.util
import io
import os
import re
import wave
from functools import lru_cache

from app.core.config import settings

SPOKEN = {
    "PERSON": "a redacted name",
    "EMAIL_ADDRESS": "a redacted email address",
    "PHONE_NUMBER": "a redacted phone number",
    "LOCATION": "a redacted place",
    "IP_ADDRESS": "a redacted IP address",
}
_PLACEHOLDER = re.compile(r"<([A-Z][A-Z0-9]*(?:_[A-Z][A-Z0-9]*)*)(?:_\d+)?>")
_CODE_BLOCK = re.compile(r"```.*?(?:```|$)", re.S)
_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")
_URL = re.compile(r"https?://\S+")
_CITATION = re.compile(r"\s*\[\d{1,2}\](?:\[\d{1,2}\])*")
_MARKUP = re.compile(r"[*`#>|]+")
# Emphasis underscores go; those inside identifiers are read as spaces ("pool_size" → "pool size").
_EMPHASIS_UNDERSCORE = re.compile(r"(?<!\w)_+|_+(?!\w)")
_LIST_MARKER = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+")

_one_at_a_time = asyncio.Semaphore(1)


class TtsUnavailable(RuntimeError):
    pass


def available() -> bool:
    return bool(settings.PIPER_VOICE) and os.path.isfile(settings.PIPER_VOICE) and importlib.util.find_spec("piper") is not None


def speakable(text: str) -> str:
    """Redacted Markdown → plain sentences to read aloud."""
    text = _CODE_BLOCK.sub(" (code shown on screen) ", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = _CITATION.sub("", text)
    text = _PLACEHOLDER.sub(lambda m: SPOKEN.get(m.group(1), "a redacted value"), text)
    text = _LIST_MARKER.sub("", text)
    text = _MARKUP.sub("", text)
    text = _EMPHASIS_UNDERSCORE.sub("", text).replace("_", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text[: settings.TTS_MAX_CHARS]


@lru_cache(maxsize=1)
def _voice():
    from piper import PiperVoice

    return PiperVoice.load(settings.PIPER_VOICE)


def _synthesize(text: str) -> bytes:
    voice = _voice()
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        if hasattr(voice, "synthesize_wav"):  # piper-tts 1.3+
            voice.synthesize_wav(text, wav)
        else:  # earlier releases
            voice.synthesize(text, wav)
    return out.getvalue()


async def synthesize(text: str) -> bytes:
    """WAV audio of `text`, which must already be redacted (see speakable)."""
    if not available():
        raise TtsUnavailable("Spoken answers aren't set up on this server.")
    async with _one_at_a_time:
        return await asyncio.to_thread(_synthesize, text)
