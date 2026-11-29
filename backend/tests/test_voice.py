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
