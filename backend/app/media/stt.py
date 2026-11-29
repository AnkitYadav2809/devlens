"""Speech to text with faster-whisper (Whisper on CTranslate2), locally on the CPU.

The model loads on first use and stays loaded. It runs on samples already decoded in a
sandboxed child process (media/audio.py), one transcription at a time: the local LLM shares
the same cores. The result is redacted by the caller like anything typed.
"""
import asyncio
import importlib.util
from dataclasses import dataclass
from functools import lru_cache

from app.core.config import settings

# Nudges recognition toward developer vocabulary ("Postgres", "stack trace", "deploy").
INITIAL_PROMPT = (
    "A software developer asking about code, logs, errors, stack traces, deploys, CI, APIs and databases."
)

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


def _transcribe(samples) -> Transcript:
    segments, info = _model().transcribe(
        samples,
        language=settings.STT_LANGUAGE or None,
        beam_size=settings.STT_BEAM_SIZE,
        # Silero VAD (bundled) skips silence, which Whisper otherwise fills with invented text.
        vad_filter=True,
        initial_prompt=INITIAL_PROMPT,
        condition_on_previous_text=False,
    )
    # Segments are produced lazily: this is where the model actually runs.
    text = " ".join(s.text.strip() for s in segments).strip()
    return Transcript(text=text, language=getattr(info, "language", None), duration=float(getattr(info, "duration", 0.0)))


async def transcribe(samples) -> Transcript:
    async with _one_at_a_time:
        return await asyncio.to_thread(_transcribe, samples)
