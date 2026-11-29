"""Recorded speech → 16 kHz mono samples, decoded in a sandboxed child process.

Browsers record WebM/Opus (Chrome, Firefox) or MP4/AAC (Safari). Decoding them means FFmpeg's
parsers (through PyAV) running on bytes from outside, so like images (media/ocr.py) it happens
in a separate process with time and memory limits. Only plain samples come back; the speech
model then runs on those in the main process, where it stays loaded between requests.

Nothing is written to disk. Run as a module, it is the child process.
"""
import asyncio
import io
import logging
import os
import resource
import sys

from app.core.config import settings

SAMPLE_RATE = 16_000
DECODE_TIMEOUT_SECONDS = 30
DECODE_MEMORY_BYTES = 1_000_000_000

logger = logging.getLogger("devlens")


class AudioError(ValueError):
    """Audio that can't be used. The message is safe to show people."""


class AudioUnavailable(AudioError):
    """The audio decoder isn't installed on this server."""


def _decode(data: bytes, max_seconds: float) -> bytes:
    """Little-endian 16-bit mono samples at 16 kHz."""
    try:
        import av
    except ImportError:
        raise AudioUnavailable("Voice input isn't set up on this server (faster-whisper is missing).")
    # Exported at the top level in recent PyAV, only under av.error in older releases.
    FFmpegError = getattr(av, "FFmpegError", None) or av.error.FFmpegError
    try:
        container = av.open(io.BytesIO(data), mode="r")
    except (FFmpegError, ValueError, OSError):
        raise AudioError("That recording couldn't be read.")
    out, limit, total = io.BytesIO(), int(max_seconds * SAMPLE_RATE), 0
    try:
        if not container.streams.audio:
            raise AudioError("That file has no audio in it.")
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for chunk in resampler.resample(frame):
                samples = chunk.to_ndarray().tobytes()
                total += len(samples) // 2
                if total > limit:
                    raise AudioError(f"The recording is longer than {int(max_seconds)} seconds.")
                out.write(samples)
        for chunk in resampler.resample(None):
            out.write(chunk.to_ndarray().tobytes())
    except FFmpegError:
        raise AudioError("That recording is damaged and couldn't be read.")
    finally:
        container.close()
    return out.getvalue()


def _limit_child() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (DECODE_MEMORY_BYTES, DECODE_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (DECODE_TIMEOUT_SECONDS, DECODE_TIMEOUT_SECONDS + 5))


async def decode_audio(data: bytes):
    """The recording as float32 samples in [-1, 1] at 16 kHz, decoded in a limited child process."""
    import numpy as np

    if len(data) > settings.AUDIO_MAX_BYTES:
        raise AudioError(f"The recording is larger than {settings.AUDIO_MAX_BYTES:,} bytes.")
    if len(data) < 100:
        raise AudioError("The recording is empty.")
    backend = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "app.media.audio", str(settings.AUDIO_MAX_SECONDS),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=backend, preexec_fn=_limit_child, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout=DECODE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise AudioError("Reading the recording took too long.")
    message = (err.decode("utf-8", "replace").strip().splitlines() or [""])[-1][:300]
    if proc.returncode == 3:
        raise AudioUnavailable(message)
    if proc.returncode == 2:
        raise AudioError(message or "That recording couldn't be read.")
    if proc.returncode != 0:
        logger.warning("Audio decoder failed (exit %s): %s", proc.returncode, message)
        raise AudioError("That recording couldn't be read (the decoder ran out of time or memory).")
    if not out:
        raise AudioError("The recording is silent or empty.")
    return np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0


def _main() -> None:
    max_seconds = float(sys.argv[1])
    data = sys.stdin.buffer.read()
    try:
        pcm = _decode(data, max_seconds)
    except AudioUnavailable as exc:
        sys.stderr.write(str(exc))
        sys.exit(3)
    except AudioError as exc:
        sys.stderr.write(str(exc))
        sys.exit(2)
    except Exception as exc:  # a malformed file the decoder chokes on
        sys.stderr.write(f"That recording couldn't be read ({type(exc).__name__}).")
        sys.exit(2)
    sys.stdout.buffer.write(pcm)


if __name__ == "__main__":
    _main()
