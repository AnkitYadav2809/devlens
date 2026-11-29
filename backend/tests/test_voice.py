import io
import wave

import numpy as np
import pytest

from app.media import audio, stt, tts


def test_speakable_reads_placeholders_as_words_and_drops_markup():
    text = (
        "**Cause:** <PERSON_1> changed `pool_size` [1][2]. Ask <EMAIL_ADDRESS> or see "
        "[the runbook](https://wiki/x). Key <GITHUB_TOKEN> leaked.\n```py\nx = 1\n```\n- Restart it"
    )
    out = tts.speakable(text)
    assert out == (
        "Cause: a redacted name changed pool size. Ask a redacted email address or see the runbook. "
        "Key a redacted value leaked. (code shown on screen) Restart it"
    )
    assert "<" not in out and "[1]" not in out and "https" not in out and "x = 1" not in out


def test_speakable_is_capped(monkeypatch):
    monkeypatch.setattr(tts.settings, "TTS_MAX_CHARS", 50)
    assert len(tts.speakable("word " * 100)) == 50


async def test_decode_refuses_empty_and_oversized(monkeypatch):
    with pytest.raises(audio.AudioError, match="empty"):
        await audio.decode_audio(b"")
    monkeypatch.setattr(audio.settings, "AUDIO_MAX_BYTES", 200)
    with pytest.raises(audio.AudioError, match="larger"):
        await audio.decode_audio(b"x" * 201)


async def test_decode_runs_in_child_and_reports_a_bad_or_unreadable_file():
    # With PyAV installed the garbage is refused as unreadable; without it, as unavailable.
    with pytest.raises(audio.AudioError):
        await audio.decode_audio(b"definitely not audio" * 20)


async def test_transcribe_joins_segments(monkeypatch):
    class Seg:
        def __init__(self, t):
            self.text = t

    class Info:
        language, duration = "en", 3.2

    calls = {}

    class Model:
        def transcribe(self, samples, **kw):
            calls.update(kw)
            return iter([Seg(" Why is checkout"), Seg(" failing? ")]), Info()

    monkeypatch.setattr(stt, "_model", lambda: Model())
    t = await stt.transcribe(np.zeros(16000, dtype=np.float32))
    assert (t.text, t.language, t.duration) == ("Why is checkout failing?", "en", 3.2)
    assert calls["vad_filter"] is True and calls["language"] == "en"


async def test_synthesize_writes_wav(monkeypatch):
    class Voice:
        def synthesize_wav(self, text, wav):
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(22050)
            wav.writeframes(b"\x00\x00" * 100)

    monkeypatch.setattr(tts, "available", lambda: True)
    monkeypatch.setattr(tts, "_voice", lambda: Voice())
    data = await tts.synthesize("Hello.")
    with wave.open(io.BytesIO(data)) as w:
        assert w.getframerate() == 22050 and w.getnframes() == 100


async def test_synthesize_refuses_when_not_set_up(monkeypatch):
    monkeypatch.setattr(tts.settings, "PIPER_VOICE", "")
    with pytest.raises(tts.TtsUnavailable):
        await tts.synthesize("Hello.")


def test_vocabulary_comes_from_code_paths_most_common_first():
    titles = ["app/billing/pool.py", "app/billing/session.py", "src/ledger/pool.py", "Commits on 2026-11-01",
              "#12 Fix login", "README.md", "app/db/__init__.py", "alembic/versions/1214342a4279_initial_setup.py"]
    words = stt.vocabulary_from_titles(titles)
    assert words[:3] == ["billing", "alembic", "ledger"]  # distinctive folders first, the commoner first
    assert words[3] == "pool.py"  # then files, the commoner first
    assert {"session.py", "README.md"} <= set(words)
    assert not {"app", "src", "db", "__init__.py", "versions"} & set(words)  # generic, too short, boilerplate
    assert not any("1214342a4279" in w for w in words)  # generated names
    assert not any(" " in w for w in words)


def test_prompt_names_tech_and_project_terms_within_budget():
    prompt = stt.build_prompt(["pool.py", "checkout"])
    assert "Postgres" in prompt and "Redis" in prompt and "pool.py, checkout." in prompt
    long = stt.build_prompt([f"word{i}" for i in range(500)])
    assert len(long) <= stt.MAX_PROMPT_CHARS and long.endswith(".") and ", word" in long


async def test_partial_transcripts_are_greedy(monkeypatch):
    seen = {}

    class Info:
        language, duration = "en", 1.0

    class Model:
        def transcribe(self, samples, **kw):
            seen.update(kw)
            return iter([]), Info()

    monkeypatch.setattr(stt, "_model", lambda: Model())
    monkeypatch.setattr(stt.settings, "STT_BEAM_SIZE", 5)
    await stt.transcribe(np.zeros(160, dtype=np.float32), ["pool.py"], partial=True)
    assert seen["beam_size"] == 1 and "pool.py" in seen["initial_prompt"]
    await stt.transcribe(np.zeros(160, dtype=np.float32), [])
    assert seen["beam_size"] == 5


@pytest.mark.parametrize("heard, meant", [
    ("a pool timeout after the poster is migration in pool.py?", "a pool timeout after the Postgres migration in pool.py?"),
    ("after the poster's migration", "after the Postgres migration"),
    ("a 404 for the engine x route", "a 404 for the nginx route"),
    ("check the readies connection limit", "check the Redis connection limit"),
    ("run pie test on the fast api app from get hub", "run pytest on the FastAPI app from GitHub"),
    ("is the cube control config right", "is the kubectl config right"),
])
def test_known_mishearings_are_corrected(heard, meant):
    assert stt.correct_terms(heard) == meant


@pytest.mark.parametrize("text", [
    "The poster on the wall is new.",          # "poster" not followed by a database word
    "Are we ready? The readies are in.",       # "readies" without a Redis context
    "The engine runs on X.",                   # "engine" not followed by x
])
def test_ordinary_words_are_left_alone(text):
    assert stt.correct_terms(text) == text
