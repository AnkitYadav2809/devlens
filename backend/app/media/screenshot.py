"""Screenshot → redacted text, a masked preview and a short debug context.

    image → OCR (child process) → lines in reading order → Privacy Gateway
          → redacted spans mapped back onto the image and blacked out → stack trace parsed

The Privacy Gateway works on text, so the image is redacted through its text: every span the
gateway redacts is located in the OCR boxes it came from and painted over. When the mapping
can't be exact it errs wide: a padded rectangle, or the whole line when the text is rotated.
Text the OCR model couldn't read confidently is painted over too, since it can't be checked.

Nothing is stored: the upload, the OCR lines and the masked image live for one request.
"""
import asyncio
import io
import math
import re
from collections import Counter
from dataclasses import dataclass

from app.core.config import settings
from app.debugging import stacktrace
from app.media.ocr import OcrLine, open_image, read_image
from app.privacy.project import sanitize_project
from app.privacy.service import Finding, _merge, _redact

# Padding around a redacted span, in average character widths: proportional fonts make the
# estimate of where a span starts inexact, and a leaked first or last character can matter.
PAD_CHARS = 2
PAD_HEIGHT = 0.15
ROTATED_DEGREES = 5
PREVIEW_MAX_SIDE = 1600
# The context put into a debug question: long questions crowd out evidence on a local model.
CONTEXT_CHARS = 1500

Rect = tuple[float, float, float, float]

# OCR misreads characters, and a misread secret no longer matches its pattern ("ghp_…" read as
# "eeee…"). So in screenshot text any long opaque token is treated as a secret. Commit SHAs,
# UUIDs and paths stay: they're what links a screenshot to commits, requests and code.
OPAQUE_MIN_CHARS = 32
_OPAQUE = re.compile(rf"(?<![\w/.-])[A-Za-z0-9_+=-]{{{OPAQUE_MIN_CHARS},}}(?![\w/.-])")
_KEEP = re.compile(r"[0-9a-f]{32,40}|[0-9A-F]{32,40}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def opaque_tokens(text: str) -> list[Finding]:
    return [Finding("POSSIBLE_SECRET", m.start(), m.end()) for m in _OPAQUE.finditer(text) if not _KEEP.fullmatch(m.group())]


@dataclass
class Placed:
    """An OCR line and where its text sits in the joined text."""

    line: OcrLine
    start: int
    end: int


@dataclass
class ScreenshotResult:
    text: str
    findings: dict[str, int]
    context: str
    trace: dict | None
    masked_image: bytes
    width: int
    height: int
    lines: int
    unreadable: int
    masked_regions: int = 0


def _bbox(line: OcrLine) -> Rect:
    xs, ys = [p[0] for p in line.box], [p[1] for p in line.box]
    return min(xs), min(ys), max(xs), max(ys)


def _rotated(line: OcrLine) -> bool:
    (x0, y0), (x1, y1) = line.box[0], line.box[1]
    return abs(math.degrees(math.atan2(y1 - y0, x1 - x0))) > ROTATED_DEGREES


def layout(lines: list[OcrLine], min_score: float) -> tuple[str, list[Placed], list[OcrLine]]:
    """Join confidently read lines in reading order: rows top to bottom, boxes left to right.

    Returns the text, where each line sits in it, and the lines too uncertain to use.
    """
    readable = [l for l in lines if l.score >= min_score]
    unreadable = [l for l in lines if l.score < min_score]
    rows: list[list[OcrLine]] = []
    for line in sorted(readable, key=lambda l: (_bbox(l)[1] + _bbox(l)[3]) / 2):
        x0, y0, x1, y1 = _bbox(line)
        center, height = (y0 + y1) / 2, y1 - y0
        if rows:
            r = [_bbox(l) for l in rows[-1]]
            r_center = sum((b[1] + b[3]) / 2 for b in r) / len(r)
            r_height = sum(b[3] - b[1] for b in r) / len(r)
            # Same row when the centres are within half the smaller line height.
            if abs(center - r_center) < 0.5 * min(height, r_height):
                rows[-1].append(line)
                continue
        rows.append([line])

    parts, placed, cursor = [], [], 0
    for i, row in enumerate(rows):
        if i:
            parts.append("\n")
            cursor += 1
        for j, line in enumerate(sorted(row, key=lambda l: _bbox(l)[0])):
            if j:
                parts.append(" ")
                cursor += 1
            parts.append(line.text)
            placed.append(Placed(line, cursor, cursor + len(line.text)))
            cursor += len(line.text)
    return "".join(parts), placed, unreadable


def mask_rects(placed: list[Placed], findings: list[Finding], unreadable: list[OcrLine]) -> list[Rect]:
    """Rectangles to paint over: each redacted span's part of each line it touches, padded."""
    rects: list[Rect] = []
    for f in findings:
        for p in placed:
            start, end = max(f.start, p.start), min(f.end, p.end)
            if start >= end:
                continue
            x0, y0, x1, y1 = _bbox(p.line)
            pad_y = (y1 - y0) * PAD_HEIGHT
            if _rotated(p.line):
                # Where the span sits along a slanted line is guesswork: cover the whole line.
                rects.append((x0, y0 - pad_y, x1, y1 + pad_y))
                continue
            char_w = (x1 - x0) / max(1, p.end - p.start)
            left = x0 + (start - p.start - PAD_CHARS) * char_w
            right = x0 + (end - p.start + PAD_CHARS) * char_w
            rects.append((max(x0, left), y0 - pad_y, min(x1, right), y1 + pad_y))
    for line in unreadable:
        x0, y0, x1, y1 = _bbox(line)
        pad_y = (y1 - y0) * PAD_HEIGHT
        rects.append((x0, y0 - pad_y, x1, y1 + pad_y))
    return rects


def render_masked(data: bytes, rects: list[Rect]) -> bytes:
    """The image with the rectangles painted solid, scaled down for preview, as WebP without metadata."""
    from PIL import ImageDraw

    img = open_image(data)
    draw = ImageDraw.Draw(img)
    for x0, y0, x1, y1 in rects:
        draw.rectangle(
            [max(0, x0), max(0, y0), min(img.width, x1), min(img.height, y1)], fill=(17, 17, 17)
        )
    img.thumbnail((PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE))
    out = io.BytesIO()
    img.save(out, format="WEBP", quality=80)
    return out.getvalue()


def trace_dict(trace: stacktrace.StackTrace | None) -> dict | None:
    if trace is None:
        return None
    return {
        "language": trace.language,
        "exception": trace.exception,
        "message": trace.message,
        "frames": [
            {"path": f.path, "line": f.line, "function": f.function, "app": f.app}
            for f in stacktrace.innermost_first(trace)
        ],
    }


def build_context(text: str, trace: stacktrace.StackTrace | None) -> str:
    """What to add to a question: the trace in brief if there is one, else the end of the text.

    Errors usually sit at the bottom of a terminal or log screenshot, so the end is kept.
    """
    if trace is not None:
        body = stacktrace.summarize(trace)
    else:
        body = text.strip()
        if len(body) > CONTEXT_CHARS:
            body = "…" + body[-CONTEXT_CHARS:].split("\n", 1)[-1]
    return f"From a screenshot (text read by OCR, redacted):\n{body}"


async def process_screenshot(project_id: str, data: bytes) -> ScreenshotResult:
    ocr = await read_image(data)
    text, placed, unreadable = layout(ocr.lines, settings.OCR_MIN_SCORE)
    redacted = await sanitize_project(project_id, text)
    findings = redacted.findings
    if extra := opaque_tokens(text):
        findings = _merge([*findings, *extra])
        redacted = type(redacted)(text=_redact(text, findings), findings=findings)
    rects = mask_rects(placed, findings, unreadable)
    # Decoded here only after the sandboxed reader decoded the same bytes within its limits.
    masked = await asyncio.to_thread(render_masked, data, rects)
    trace = stacktrace.parse(redacted.text)
    return ScreenshotResult(
        text=redacted.text,
        findings=dict(Counter(re.sub(r"_\d+$", "", f.entity_type) for f in findings)),
        context=build_context(redacted.text, trace) if redacted.text.strip() else "",
        trace=trace_dict(trace),
        masked_image=masked,
        width=ocr.width,
        height=ocr.height,
        lines=len(placed),
        unreadable=len(unreadable),
        masked_regions=len(rects),
    )
