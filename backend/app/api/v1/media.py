"""Screenshots and speech turned into redacted text, and redacted answers turned into speech.

Nothing here stores the upload: it's read, redacted and answered within one request. The
person reviews the redacted text (the screenshot card, or the transcript in the text box)
before it goes into a question, which is then redacted again by the usual path like anything
typed. Speech is only ever made from redacted text.
"""
import base64
import logging
import re
from collections import Counter

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field

from app.auth.dependencies import CurrentUser, get_current_user
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent
from app.db.session import SessionLocal
from app.media import audio, ocr, stt, tts
from app.media.screenshot import process_screenshot
from app.privacy.project import sanitize_project, sanitize_project_text
from app.projects.service import require_project_access

logger = logging.getLogger("devlens")

# Spoken answers arrive one sentence per request.
SPEECH_PER_MINUTE = 120
# Live transcripts: the app re-sends the recording so far every few seconds while someone talks.
PARTIAL_PER_MINUTE = 90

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


class TranscriptResponse(BaseModel):
    # Redacted transcript, for the person to check and edit before sending.
    text: str
    findings: dict[str, int]
    language: str | None
    duration_seconds: float


@router.post("/{project_id}/media/transcribe", response_model=TranscriptResponse)
async def transcribe_speech(
    project_id: str,
    file: UploadFile = File(...),
    # A live preview of a recording still in progress: no audit event, and silence isn't an error.
    partial: bool = Query(default=False),
    user: CurrentUser = Depends(get_current_user),
) -> TranscriptResponse:
    await require_project_access(user_id=user.id, project_id=project_id)
    if partial:
        await check_rate_limit(f"transcribe-partial:{user.id}", limit=PARTIAL_PER_MINUTE)
    else:
        await check_rate_limit(f"transcribe:{user.id}")
    if not stt.available():
        raise HTTPException(status_code=503, detail="Voice input isn't set up on this server.")
    data = await file.read(settings.AUDIO_MAX_BYTES + 1)
    try:
        samples = await audio.decode_audio(data)
    except audio.AudioUnavailable as exc:
        logger.warning("Audio decoding unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="Voice input isn't set up on this server.")
    except audio.AudioError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    finally:
        del data
    try:
        transcript = await stt.transcribe(samples, await stt.project_vocabulary(project_id), partial=partial)
    except Exception as exc:
        # Model load or inference failures; the type only, never content.
        logger.warning("Transcription failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="The speech couldn't be transcribed. Try again.")
    finally:
        del samples
    if not transcript.text and partial:
        return TranscriptResponse(text="", findings={}, language=transcript.language,
                                  duration_seconds=round(transcript.duration, 1))
    if not transcript.text:
        raise HTTPException(status_code=422, detail="No speech was heard. Try again a little closer to the microphone.")
    redacted = await sanitize_project(project_id, transcript.text)
    findings = dict(Counter(re.sub(r"_\d+$", "", f.entity_type) for f in redacted.findings))
    if partial:
        return TranscriptResponse(text=redacted.text, findings=findings, language=transcript.language,
                                  duration_seconds=round(transcript.duration, 1))
    async with SessionLocal() as session:
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="speech_transcribed",
            details={"findings": findings, "seconds": round(transcript.duration, 1)},
        ))
        await session.commit()
    return TranscriptResponse(
        text=redacted.text, findings=findings, language=transcript.language,
        duration_seconds=round(transcript.duration, 1),
    )


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=5000)


@router.post("/{project_id}/speech", response_class=Response)
async def speak(project_id: str, body: SpeechRequest, user: CurrentUser = Depends(get_current_user)) -> Response:
    """WAV audio of a piece of an answer. The text is redacted again before it's spoken."""
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"speech:{user.id}", limit=SPEECH_PER_MINUTE)
    if not tts.available():
        raise HTTPException(status_code=503, detail="Spoken answers aren't set up on this server.")
    text = tts.speakable(await sanitize_project_text(project_id, body.text))
    if not text:
        return Response(status_code=204)
    try:
        wav = await tts.synthesize(text)
    except Exception as exc:
        logger.warning("Speech synthesis failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="The answer couldn't be spoken.")
    return Response(content=wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})
