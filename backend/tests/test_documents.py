import io
import zipfile

import httpx
import pytest

from app.knowledge import extract


def _text_pdf(lines: list[str], encrypt: str | None = None) -> bytes:
    """A real one-page PDF with text, built by hand (pypdf can't write text itself)."""
    from pypdf import PdfReader, PdfWriter

    content = "BT /F1 12 Tf 72 720 Td " + " ".join(f"({t}) Tj 0 -16 Td" for t in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    if encrypt:
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(out)))
        w.encrypt(encrypt)
        buf = io.BytesIO()
        w.write(buf)
        return buf.getvalue()
    return out


def _docx() -> bytes:
    from docx import Document

    d = Document()
    d.add_heading("Runbook: payments", level=1)
    d.add_paragraph("Restart the payment worker if the queue backs up.")
    d.add_paragraph("Check the pool size first", style="List Bullet")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Alert", "Action"
    t.cell(1, 0).text, t.cell(1, 1).text = "queue_depth > 1000", "scale workers"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _xlsx() -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Oncall"
    ws.append(["week", "primary", "service"])
    ws.append(["W45", "team-a", "checkout"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _pptx() -> bytes:
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Q3 incident review"
    slide.placeholders[1].text = "Most outages came from config changes"
    slide.notes_slide.notes_text_frame.text = "Mention the rollback checklist"
    buf = io.BytesIO()
    deck.save(buf)
    return buf.getvalue()


async def test_each_format_becomes_readable_text():
    pdf = await extract.extract_document(extract.PDF, _text_pdf(["Checkout incident", "Root cause: pool exhausted"]))
    assert "## Page 1" in pdf and "Root cause: pool exhausted" in pdf
    docx = await extract.extract_document(extract.DOCX, _docx())
    assert "# Runbook: payments" in docx and "- Check the pool size first" in docx
    assert "queue_depth > 1000 | scale workers" in docx
    xlsx = await extract.extract_document(extract.XLSX, _xlsx())
    assert "## Sheet: Oncall" in xlsx and "W45, team-a, checkout" in xlsx
    pptx = await extract.extract_document(extract.PPTX, _pptx())
    assert "## Slide 1" in pptx and "config changes" in pptx and "Notes: Mention the rollback checklist" in pptx


async def test_unreadable_files_say_why():
    with pytest.raises(extract.ExtractError, match="password-protected"):
        await extract.extract_document(extract.PDF, _text_pdf(["secret"], encrypt="hunter2"))
    from pypdf import PdfWriter
    blank = io.BytesIO()
    w = PdfWriter()
    w.add_blank_page(width=612, height=792)
    w.write(blank)
    with pytest.raises(extract.ExtractError, match="scanned"):
        await extract.extract_document(extract.PDF, blank.getvalue())
    with pytest.raises(extract.ExtractError, match="damaged"):
        await extract.extract_document(extract.PDF, b"%PDF-1.4 not really")
    with pytest.raises(extract.ExtractError, match="damaged or isn't really"):
        await extract.extract_document(extract.DOCX, b"PK not a zip")


def test_zip_bombs_are_not_opened(monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"0" * 5_000_000)  # compresses to a few KB
    monkeypatch.setattr(extract, "MAX_UNZIPPED_BYTES", 1_000_000)
    with pytest.raises(extract.ExtractError, match="unpacks to far more"):
        extract._check_zip(buf.getvalue())


def test_file_kinds():
    assert extract.kind_of("Report.PDF") == extract.PDF
    assert extract.kind_of("x", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet") == extract.XLSX
    assert extract.kind_of("notes.txt") is None
    assert "save it as .docx" in extract.legacy_hint("old.doc")


async def test_drive_reads_office_files_and_remembers_unreadable_ones(monkeypatch):
    from app.connectors import gdrive
    from app.connectors.base import Http
    from pypdf import PdfWriter

    blank = io.BytesIO()
    w = PdfWriter()
    w.add_blank_page(width=612, height=792)
    w.write(blank)
    files = {
        "f1": ("runbook.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", _docx()),
        "f2": ("scan.pdf", "application/pdf", blank.getvalue()),
        "f3": ("photo.png", "image/png", b"..."),
    }
    downloads = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/files"):
            return httpx.Response(200, json={"files": [
                {"id": i, "name": n, "mimeType": m, "modifiedTime": "2026-11-01T00:00:00Z", "size": str(len(b))}
                for i, (n, m, b) in files.items()
            ]})
        fid = path.rsplit("/", 1)[-1]
        downloads.append(fid)
        return httpx.Response(200, content=files[fid][2])

    async def client(secret):
        http = Http("Google Drive", base_url=gdrive.API)
        http.client = httpx.AsyncClient(base_url=gdrive.API, transport=httpx.MockTransport(handle))
        return http
    monkeypatch.setattr(gdrive, "client", client)

    first = await gdrive.sync({"folder": "abc"}, {}, {})
    assert [i.title for i in first.items] == ["runbook.docx"] and "Runbook: payments" in first.items[0].text
    assert len(first.skipped) == 1 and first.skipped[0].startswith("scan.pdf:") and "scanned" in first.skipped[0]
    assert downloads == ["f1", "f2"]  # the image isn't downloaded

    second = await gdrive.sync({"folder": "abc"}, {}, first.cursor)
    assert second.items == [] and downloads == ["f1", "f2"]  # nothing unchanged is downloaded again
    assert second.skipped == first.skipped  # and the unreadable file is still reported
