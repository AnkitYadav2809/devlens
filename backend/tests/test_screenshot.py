import io

import pytest
from PIL import Image

from app.media import ocr, screenshot
from app.media.ocr import OcrLine, OcrResult
from app.privacy.service import SanitizationResult, sanitize


def _line(text, x, y, w=None, h=20, score=0.95):
    w = w if w is not None else 10 * len(text)
    return OcrLine(text=text, box=[(x, y), (x + w, y), (x + w, y + h), (x, y + h)], score=score)


def _png(w=400, h=200, color=(255, 255, 255)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), color).save(out, format="PNG")
    return out.getvalue()


def test_layout_reads_rows_top_to_bottom_and_boxes_left_to_right():
    lines = [
        _line("world", 100, 10),
        _line("second row", 0, 50),
        _line("hello", 0, 12),          # same row as "world", slightly lower
        _line("smudge", 0, 90, score=0.2),
    ]
    text, placed, unreadable = screenshot.layout(lines, min_score=0.5)
    assert text == "hello world\nsecond row"
    assert [(p.line.text, p.start, p.end) for p in placed] == [("hello", 0, 5), ("world", 6, 11), ("second row", 12, 22)]
    assert [l.text for l in unreadable] == ["smudge"]


def test_redacted_span_is_masked_within_its_line_with_padding():
    line = _line("token ghp_" + "a" * 36, 0, 0)  # 46 chars, 10 px each
    text, placed, _ = screenshot.layout([line], 0.5)
    findings = sanitize(text, detect_pii=False).findings
    assert findings and findings[0].entity_type == "GITHUB_TOKEN"
    [(x0, y0, x1, y1)] = screenshot.mask_rects(placed, findings, [])
    # The token starts at char 6 (60 px); two characters of padding on the left, clamped on the right.
    assert x0 == pytest.approx(40) and x1 == pytest.approx(460)
    assert y0 < 0 < 20 < y1


def test_span_across_two_lines_masks_both_parts_and_unreadable_lines_entirely():
    a, b = _line("aaaa", 0, 0), _line("bbbb", 0, 40)
    text, placed, _ = screenshot.layout([a, b], 0.5)
    from app.privacy.service import Finding

    smudge = _line("??", 200, 100, score=0.1)
    rects = screenshot.mask_rects(placed, [Finding("SECRET", 2, 7)], [smudge])
    assert len(rects) == 3
    assert rects[2][0] == 200 and rects[2][2] == 220


def test_rotated_line_is_masked_whole():
    tilted = OcrLine(text="password=hunter22", box=[(0, 0), (100, 30), (95, 50), (-5, 20)], score=0.9)
    text, placed, _ = screenshot.layout([tilted], 0.5)
    findings = sanitize(text, detect_pii=False).findings
    [(x0, _, x1, _)] = screenshot.mask_rects(placed, findings, [])
    assert (x0, x1) == (-5, 100)


def test_masked_preview_paints_regions_and_drops_metadata():
    img = screenshot.render_masked(_png(), [(10, 10, 110, 60)])
    out = Image.open(io.BytesIO(img))
    assert out.format == "WEBP"
    assert out.getpixel((50, 30))[0] < 40       # painted
    assert out.getpixel((300, 150))[0] > 200    # untouched
    assert not out.info.get("exif")


def test_context_is_the_trace_in_brief_or_the_end_of_the_text():
    text = 'Traceback (most recent call last):\n  File "/srv/app/db.py", line 4, in get\nKeyError: \'id\''
    ctx = screenshot.build_context(text, screenshot.stacktrace.parse(text))
    assert ctx.startswith("From a screenshot") and "KeyError: 'id'" in ctx and "/srv/app/db.py:4" in ctx
    long = "\n".join(f"line {i}" for i in range(1000))
    ctx = screenshot.build_context(long, None)
    assert "line 999" in ctx and "line 0\n" not in ctx and len(ctx) < screenshot.CONTEXT_CHARS + 100


def test_open_image_refuses_non_images_and_huge_dimensions():
    with pytest.raises(ocr.OcrError):
        ocr.open_image(b"not an image")
    gif = io.BytesIO()
    Image.new("RGB", (20, 20)).save(gif, format="GIF")
    with pytest.raises(ocr.OcrError, match="PNG, JPEG or WebP"):
        ocr.open_image(gif.getvalue())
    with pytest.raises(ocr.OcrError, match="pixels"):
        ocr.open_image(_png(ocr.MAX_SIDE + 1, 10))


async def test_read_image_refuses_oversized_uploads(monkeypatch):
    monkeypatch.setattr(ocr.settings, "IMAGE_MAX_BYTES", 10)
    with pytest.raises(ocr.OcrError, match="larger"):
        await ocr.read_image(b"x" * 11)


async def test_screenshot_pipeline_redacts_text_masks_image_and_finds_the_trace(monkeypatch):
    lines = [
        _line("Traceback (most recent call last):", 0, 0),
        _line('File "/srv/app/pay.py", line 12, in charge', 0, 30),
        _line("ValueError: key sk_live_" + "x" * 24 + " rejected", 0, 60),
    ]

    async def fake_read(data):
        return OcrResult(width=400, height=200, lines=lines)

    async def fake_sanitize(project_id, text):
        result = sanitize(text, detect_pii=False)
        return SanitizationResult(text=result.text, findings=result.findings)

    monkeypatch.setattr(screenshot, "read_image", fake_read)
    monkeypatch.setattr(screenshot, "sanitize_project", fake_sanitize)
    result = await screenshot.process_screenshot("p1", _png())
    assert "sk_live_" not in result.text and "<STRIPE_KEY>" in result.text
    assert result.findings == {"STRIPE_KEY": 1}
    assert result.trace["exception"] == "ValueError" and result.trace["frames"][0]["path"] == "/srv/app/pay.py"
    assert "/srv/app/pay.py:12" in result.context and "sk_live_" not in result.context
    assert result.lines == 3 and result.unreadable == 0
    img = Image.open(io.BytesIO(result.masked_image))
    assert img.getpixel((300, 70))[0] < 40  # the key's region on the third line is painted over


def test_long_opaque_tokens_count_as_secrets_but_shas_uuids_and_paths_stay():
    text = (
        "token eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeedyb\n"
        "commit 3f2ddbf5a1c4e8b7d9a0123456789abcdef01234\n"
        "request 123e4567-e89b-12d3-a456-426614174000\n"
        "at /srv/app/really_long_module_name_for_testing_paths.py:12"
    )
    found = [text[f.start:f.end] for f in screenshot.opaque_tokens(text)]
    assert found == ["eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeedyb"]


async def test_misread_secret_is_still_redacted_and_masked(monkeypatch):
    lines = [_line("PoolTimeout: token " + "e" * 36 + "dyb", 0, 0)]

    async def fake_read(data):
        return OcrResult(width=600, height=40, lines=lines)

    async def fake_sanitize(project_id, text):
        r = sanitize(text, detect_pii=False)
        return SanitizationResult(text=r.text, findings=r.findings)

    monkeypatch.setattr(screenshot, "read_image", fake_read)
    monkeypatch.setattr(screenshot, "sanitize_project", fake_sanitize)
    result = await screenshot.process_screenshot("p1", _png(600, 40))
    assert result.text == "PoolTimeout: token <POSSIBLE_SECRET>"
    assert result.findings == {"POSSIBLE_SECRET": 1}
    assert result.masked_regions == 1
