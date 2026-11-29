"""Text in screenshots and other images, read by a local OCR model.

Images come from outside, so like PDFs (knowledge/extract.py) they're decoded and read in a
separate process with a time limit and a memory cap. Nothing is written to disk: the image
goes in on stdin, and the text lines with their positions come back on stdout as JSON.

The engine is RapidOCR: PaddleOCR's detection and recognition models on ONNX Runtime. Its
models ship inside the Python package, so it works offline and needs no GPU.

Run as a module, it is that child process.
"""
import asyncio
import io
import json
import os
import resource
import logging
import sys
import unicodedata
from dataclasses import dataclass

from app.core.config import settings

FORMATS = {"PNG", "JPEG", "WEBP"}
MAX_SIDE = 10_000
MAX_PIXELS = 40_000_000
MAX_LINES = 2_000

logger = logging.getLogger("devlens")


class OcrError(ValueError):
    """An image that can't be read. The message is safe to show people."""


class OcrUnavailable(OcrError):
    """The OCR engine isn't installed on this server."""


@dataclass
class OcrLine:
    text: str
    # Corners clockwise from top-left, in pixels of the (orientation-corrected) image.
    box: list[tuple[float, float]]
    score: float


@dataclass
class OcrResult:
    width: int
    height: int
    lines: list[OcrLine]


def available() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("rapidocr_onnxruntime") is not None
    except (ImportError, ValueError):
        return False


def open_image(data: bytes):
    """Decode an upload as an upright RGB image, refusing anything that isn't a sane screenshot.

    The header is checked before any pixels are decoded, so a tiny file that claims to be a
    gigapixel image is refused cheaply. EXIF orientation is applied, and all metadata (GPS,
    camera, editing software) is dropped with it.
    """
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        img = Image.open(io.BytesIO(data))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise OcrError("That isn't an image this server can read. Use PNG, JPEG or WebP.")
    if img.format not in FORMATS:
        raise OcrError("Use a PNG, JPEG or WebP image.")
    w, h = img.size
    if w < 8 or h < 8 or max(w, h) > MAX_SIDE or w * h > MAX_PIXELS:
        raise OcrError(f"The image is {w}×{h} pixels; it must be at most {MAX_SIDE:,} on a side and {MAX_PIXELS // 1_000_000} megapixels.")
    try:
        if getattr(img, "n_frames", 1) > 1:
            img.seek(0)  # animated images: the first frame
        return ImageOps.exif_transpose(img).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise OcrError("The image is damaged and can't be read.")


# --- The child process -----------------------------------------------------------------------

_engine = None


def _read(data: bytes) -> dict:
    global _engine
    import numpy as np

    img = open_image(data)
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        raise OcrUnavailable("Reading text from images isn't set up on this server (rapidocr_onnxruntime is missing).")
    if _engine is None:
        # Both OpenCV and ONNX Runtime start a thread per core by default, ignoring
        # OMP_NUM_THREADS; under the memory cap those threads can't even start.
        import cv2

        threads = int(os.environ.get("OCR_THREADS", "4"))
        cv2.setNumThreads(threads)
        _engine = RapidOCR(intra_op_num_threads=threads, inter_op_num_threads=1)
    # RapidOCR follows OpenCV's convention: arrays are BGR.
    result, _ = _engine(np.asarray(img)[:, :, ::-1].copy())
    lines = [
        {"text": unicodedata.normalize("NFKC", str(text)), "box": [[float(x), float(y)] for x, y in box], "score": float(score)}
        for box, text, score in (result or [])[:MAX_LINES]
        if str(text).strip()
    ]
    return {"width": img.width, "height": img.height, "lines": lines}


def _limit_child() -> None:
    limit = settings.OCR_MEMORY_BYTES
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    cpu = int(settings.OCR_TIMEOUT_SECONDS * settings.OCR_THREADS)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))


async def read_image(data: bytes) -> OcrResult:
    """The text lines in an image, read in a child process with time and memory limits."""
    if len(data) > settings.IMAGE_MAX_BYTES:
        raise OcrError(f"The image is larger than {settings.IMAGE_MAX_BYTES:,} bytes.")
    if not available():
        raise OcrUnavailable("Reading text from images isn't set up on this server (rapidocr_onnxruntime is missing).")
    backend = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    threads = str(settings.OCR_THREADS)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "app.media.ocr",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=backend, preexec_fn=_limit_child,
        # Bounded threads: the local LLM shares these cores.
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "OCR_THREADS": threads,
             "OMP_NUM_THREADS": threads, "OPENBLAS_NUM_THREADS": threads, "OPENCV_LOG_LEVEL": "ERROR"},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout=settings.OCR_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise OcrError("Reading the image took too long. Try a smaller or tighter crop.")
    if proc.returncode == 3:
        raise OcrUnavailable(err.decode("utf-8", "replace").strip()[:300])
    if proc.returncode == 2:
        # The message is the last line: libraries may print warnings on stderr before it.
        lines = err.decode("utf-8", "replace").strip().splitlines()
        raise OcrError((lines[-1][:300] if lines else "") or "The image couldn't be read.")
    if proc.returncode != 0 and err:
        logger.warning("OCR reader failed (exit %s): %s", proc.returncode, err.decode("utf-8", "replace")[-300:])
    if proc.returncode != 0:
        raise OcrError("The image couldn't be read (the reader ran out of time or memory).")
    data = json.loads(out)
    return OcrResult(
        width=data["width"],
        height=data["height"],
        lines=[OcrLine(text=l["text"], box=[tuple(p) for p in l["box"]], score=l["score"]) for l in data["lines"]],
    )


def _main() -> None:
    data = sys.stdin.buffer.read()
    try:
        result = _read(data)
    except OcrUnavailable as exc:
        sys.stderr.write(str(exc))
        sys.exit(3)
    except OcrError as exc:
        sys.stderr.write(str(exc))
        sys.exit(2)
    except Exception as exc:  # a malformed image the engine chokes on
        sys.stderr.write(f"The image couldn't be read ({type(exc).__name__}).")
        sys.exit(2)
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    _main()
