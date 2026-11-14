"""Text from PDF and Office files (Word .docx, Excel .xlsx, PowerPoint .pptx).

These files come from outside (uploads, a shared Drive folder), so a broken or hostile one must
not hang or exhaust the API or worker. `extract_document` therefore parses in a separate
process with a time limit and a memory cap, and Office files (zip archives) are checked for
"zip bombs" before they're opened. Pages, rows and output length are capped too.

Run as a module, it reads a file from stdin and writes its text to stdout: that's the child
process.
"""
import asyncio
import io
import os
import resource
import sys
import zipfile
from pathlib import PurePath

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
KINDS = {".pdf": PDF, ".docx": DOCX, ".xlsx": XLSX, ".pptx": PPTX}
LEGACY = {".doc": ".docx", ".xls": ".xlsx", ".ppt": ".pptx"}

MAX_PAGES = 300
MAX_SLIDES = 300
MAX_SHEETS = 20
MAX_ROWS_PER_SHEET = 2000
MAX_UNZIPPED_BYTES = 200_000_000
# Same as text uploads (IMPORT_MAX_BYTES); redaction's language model refuses more than 1M characters.
MAX_OUTPUT_CHARS = 1_000_000
EXTRACT_TIMEOUT_SECONDS = 60
EXTRACT_MEMORY_BYTES = 1_000_000_000


class ExtractError(ValueError):
    """A file that can't be read. The message is safe to show people."""


def kind_of(filename: str, mime: str | None = None) -> str | None:
    if mime in (PDF, DOCX, XLSX, PPTX):
        return mime
    return KINDS.get(PurePath(filename).suffix.lower())


def legacy_hint(filename: str) -> str | None:
    """For old binary Office formats: what to save them as instead."""
    new = LEGACY.get(PurePath(filename).suffix.lower())
    return f"Old {PurePath(filename).suffix} files can't be read: save it as {new} and try again." if new else None


# --- Parsers (run in the child process) ------------------------------------------------------

def _check_zip(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED_BYTES:
                raise ExtractError("The file unpacks to far more data than it should, so it wasn't opened.")
    except zipfile.BadZipFile:
        raise ExtractError("The file is damaged or isn't really an Office document.")


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            # Many PDFs are "encrypted" with an empty password just to set permissions.
            try:
                if not reader.decrypt(""):
                    raise ExtractError("The PDF is password-protected.")
            except NotImplementedError:
                raise ExtractError("The PDF uses encryption that can't be opened.")
        pages = []
        for n, page in enumerate(reader.pages[:MAX_PAGES], start=1):
            text = (page.extract_text() or "").strip()
            if text:
                # "## Page n" like slides and sheets; "--- Page n ---" made the name detector redact the next word.
                pages.append(f"## Page {n}\n{text}")
    except PdfReadError:
        raise ExtractError("The PDF is damaged and can't be read.")
    if not pages:
        raise ExtractError("The PDF has no text to read (it may be scanned images; OCR isn't supported).")
    return "\n\n".join(pages)


def _docx(data: bytes) -> str:
    from docx import Document

    _check_zip(data)
    doc = Document(io.BytesIO(data))
    lines = []
    for p in doc.paragraphs:
        text = p.text.strip()
        if not text:
            continue
        style = (p.style.name or "").lower() if p.style is not None else ""
        if style.startswith("heading"):
            level = "".join(ch for ch in style if ch.isdigit()) or "1"
            lines.append(f"{'#' * min(int(level), 6)} {text}")
        elif style.startswith("list"):
            lines.append(f"- {text}")
        else:
            lines.append(text)
    for table in doc.tables:
        lines.append("")
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _xlsx(data: bytes) -> str:
    from openpyxl import load_workbook

    _check_zip(data)
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    try:
        for ws in wb.worksheets[:MAX_SHEETS]:
            rows = []
            for row in ws.iter_rows(values_only=True, max_row=MAX_ROWS_PER_SHEET):
                cells = ["" if v is None else str(v).replace("\n", " ") for v in row]
                while cells and not cells[-1]:
                    cells.pop()
                if cells:
                    rows.append(", ".join(cells))
            if rows:
                out.append(f"## Sheet: {ws.title}\n" + "\n".join(rows))
    finally:
        wb.close()
    return "\n\n".join(out)


def _pptx(data: bytes) -> str:
    from pptx import Presentation

    _check_zip(data)
    deck = Presentation(io.BytesIO(data))
    out = []
    for n, slide in enumerate(list(deck.slides)[:MAX_SLIDES], start=1):
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                t = shape.text_frame.text.strip()
                if t:
                    texts.append(t)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    if any(cells):
                        texts.append(" | ".join(cells))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip() if slide.notes_slide.notes_text_frame else ""
            if notes:
                texts.append(f"Notes: {notes}")
        if texts:
            out.append(f"## Slide {n}\n" + "\n".join(texts))
    return "\n\n".join(out)


PARSERS = {PDF: _pdf, DOCX: _docx, XLSX: _xlsx, PPTX: _pptx}


def extract_in_process(kind: str, data: bytes) -> str:
    """Parse in this process. Only for the child process and tests: no time or memory limit."""
    try:
        text = PARSERS[kind](data)
    except ExtractError:
        raise
    except Exception as exc:  # any parser failure on a malformed file
        raise ExtractError(f"The file couldn't be read ({type(exc).__name__}).") from exc
    text = text.strip()
    if not text:
        raise ExtractError("The file has no text in it.")
    return text[:MAX_OUTPUT_CHARS]


# --- Isolation -------------------------------------------------------------------------------

def _limit_child() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (EXTRACT_MEMORY_BYTES, EXTRACT_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (EXTRACT_TIMEOUT_SECONDS, EXTRACT_TIMEOUT_SECONDS + 5))


async def extract_document(kind: str, data: bytes) -> str:
    """Text of a PDF or Office file, parsed in a child process with time and memory limits."""
    backend = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "app.knowledge.extract", kind,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=backend, preexec_fn=_limit_child, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout=EXTRACT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise ExtractError("Reading the file took too long, so it was skipped.")
    if proc.returncode == 0:
        return out.decode("utf-8", "replace")
    if proc.returncode == 2:  # an ExtractError, message on stderr
        raise ExtractError(err.decode("utf-8", "replace").strip()[:300] or "The file couldn't be read.")
    raise ExtractError("The file couldn't be read (the reader ran out of time or memory).")


def _main() -> None:
    kind = sys.argv[1]
    data = sys.stdin.buffer.read()
    try:
        text = extract_in_process(kind, data)
    except ExtractError as exc:
        sys.stderr.write(str(exc))
        sys.exit(2)
    sys.stdout.write(text)


if __name__ == "__main__":
    _main()
