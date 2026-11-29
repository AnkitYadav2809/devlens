"""Images (and later audio) turned into redacted text that Chat and Debug can use.

Nothing here stores the upload: it's read, redacted and answered within one request. The
person reviews the redacted text before it goes into a question, which is then redacted
again by the usual path like anything typed.
"""
import base64
import logging

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.auth.dependencies import CurrentUser, get_current_user
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent
from app.db.session import SessionLocal
from app.media import ocr
from app.media.screenshot import process_screenshot
from app.projects.service import require_project_access

logger = logging.getLogger("devlens")

router = APIRouter(prefix="/projects", tags=["media"])


class OcrResponse(BaseModel):
    # Redacted text in reading order.
    text: str
    # Redaction counts by type; never the values.
    findings: dict[str, int]
    # A short version for a question: the stack trace in brief, or the end of the text.
    context: str
    trace: dict | None
    # The image with every redacted span and every unreadable line painted over (WebP data URL).
    masked_image: str
    width: int
    height: int
    lines: int
    unreadable: int


@router.post("/{project_id}/media/ocr", response_model=OcrResponse)
async def read_screenshot(
    project_id: str,
    file: UploadFile = File(...),
    user: CurrentUser = Depends(get_current_user),
) -> OcrResponse:
    # Anyone who can ask a question can attach a screenshot to it.
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"ocr:{user.id}")
    # Read one byte past the limit so oversized files are refused without loading them whole.
    data = await file.read(settings.IMAGE_MAX_BYTES + 1)
    try:
        result = await process_screenshot(project_id, data)
    except ocr.OcrUnavailable as exc:
        logger.warning("OCR unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="Reading text from images isn't set up on this server.")
    except ocr.OcrError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    finally:
        del data
    async with SessionLocal() as session:
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="screenshot_read",
            details={"findings": result.findings, "lines": result.lines, "unreadable": result.unreadable},
        ))
        await session.commit()
    return OcrResponse(
        text=result.text,
        findings=result.findings,
        context=result.context,
        trace=result.trace,
        masked_image="data:image/webp;base64," + base64.b64encode(result.masked_image).decode(),
        width=result.width,
        height=result.height,
        lines=result.lines,
        unreadable=result.unreadable,
    )

