import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import PurePath
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import select

from app.ai.usage import usage_scope
from app.auth.dependencies import CurrentUser, get_current_user
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from sqlalchemy.dialects.postgresql import insert

from app.db.models import AuditEvent, Chunk, Document, PendingImport, ProjectNameHash
from app.db.session import SessionLocal
from app.knowledge import extract
from app.knowledge.importer import ImportRejected, build_preview, chunk_text, embed_chunks
from app.privacy.project import sanitize_project_text
from app.projects.service import require_project_access

logger = logging.getLogger("devlens")

router = APIRouter(prefix="/projects", tags=["imports"])


class ImportPreviewResponse(BaseModel):
    id: str
    title: str
    source_type: str
    sanitized_content: str
    findings: dict[str, int]
    expires_at: datetime


class ImportConfirmResponse(BaseModel):
    document_id: str
    chunk_count: int


def _preview_response(p: PendingImport) -> ImportPreviewResponse:
    return ImportPreviewResponse(
        id=p.id,
        title=p.title,
        source_type=p.source_type,
        sanitized_content=p.sanitized_content,
        findings=p.findings,
        expires_at=p.expires_at,
    )


async def _get_pending(session, *, project_id: str, import_id: str, user_id: str) -> PendingImport:
    # Previews are visible only to the uploader until confirmed.
    pending = await session.scalar(
        select(PendingImport).where(
            PendingImport.id == import_id,
            PendingImport.project_id == project_id,
            PendingImport.user_id == user_id,
            PendingImport.expires_at > datetime.now(timezone.utc),
        )
    )
    if pending is None:
        raise HTTPException(status_code=404, detail="Import not found or expired")
    return pending


@router.post("/{project_id}/imports", response_model=ImportPreviewResponse, status_code=201)
async def upload_import(
    project_id: str,
    file: UploadFile = File(...),
    title: str | None = Form(default=None, max_length=300),
    source_type: Literal["chat", "log", "code", "doc"] | None = Form(default=None),
    user: CurrentUser = Depends(get_current_user),
) -> ImportPreviewResponse:
    await check_rate_limit(f"import:{user.id}")
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")

    filename = file.filename or "upload.txt"
    kind = extract.kind_of(filename)
    if hint := extract.legacy_hint(filename):
        raise HTTPException(status_code=422, detail=hint)
    limit = settings.DOCUMENT_MAX_BYTES if kind else settings.IMPORT_MAX_BYTES
    # Read one byte past the limit so oversized files are rejected without loading them whole.
    data = await file.read(limit + 1)
    try:
        if len(data) > limit:
            raise ImportRejected(f"File is larger than {limit:,} bytes.")
        # PDF and Office files: text is extracted in a separate, time- and memory-limited process.
        text = await extract.extract_document(kind, data) if kind else None
        preview = await asyncio.to_thread(build_preview, filename, data, source_type, text=text)
    except (ImportRejected, extract.ExtractError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    finally:
        del data

    # Titles default to the file name, which can itself carry names or ticket ids.
    safe_title = await sanitize_project_text(project_id, title or PurePath(filename).name)

    async with SessionLocal() as session:
        pending = PendingImport(
            project_id=project_id,
            user_id=user.id,
            source_type=preview.source_type,
            title=safe_title[:300],
            sanitized_content=preview.sanitized_content,
            findings=preview.findings,
            name_hashes=preview.name_hashes,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=settings.IMPORT_PREVIEW_TTL_HOURS),
        )
        session.add(pending)
        await session.flush()
        session.add(AuditEvent(
            project_id=project_id,
            user_id=user.id,
            action="import_previewed",
            details={"import_id": pending.id, "findings": preview.findings},
        ))
        await session.commit()
        return _preview_response(pending)


@router.get("/{project_id}/imports", response_model=list[ImportPreviewResponse])
async def list_pending_imports(
    project_id: str, user: CurrentUser = Depends(get_current_user)
) -> list[ImportPreviewResponse]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = await session.scalars(
            select(PendingImport)
            .where(
                PendingImport.project_id == project_id,
                PendingImport.user_id == user.id,
                PendingImport.expires_at > datetime.now(timezone.utc),
            )
            .order_by(PendingImport.created_at.desc())
        )
        return [_preview_response(p) for p in rows]


@router.post("/{project_id}/imports/{import_id}/confirm", response_model=ImportConfirmResponse)
async def confirm_import(
    project_id: str, import_id: str, user: CurrentUser = Depends(get_current_user)
) -> ImportConfirmResponse:
    await check_rate_limit(f"import:{user.id}")
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")

    async with SessionLocal() as session:
        pending = await _get_pending(session, project_id=project_id, import_id=import_id, user_id=user.id)
        chunks = chunk_text(pending.sanitized_content)
        try:
            with usage_scope(project_id=project_id, user_id=user.id, ref_id=import_id):
                vectors = await embed_chunks(chunks)
        except ValueError:
            # Invariant or dimension failures are bugs, not outages: let them surface as 500s.
            raise
        except Exception as exc:
            # Keep the preview so the user can retry once the model is back.
            logger.error("Embedding failed for import %s: %s", import_id, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Embedding model unavailable; try again")

        document = Document(
            project_id=project_id,
            source_type=pending.source_type,
            created_by=user.id,
            title=pending.title,
            sanitized_content=pending.sanitized_content,
        )
        session.add(document)
        await session.flush()
        session.add_all(
            Chunk(document_id=document.id, project_id=project_id, position=i, content=c, embedding=v)
            for i, (c, v) in enumerate(zip(chunks, vectors))
        )
        if pending.name_hashes:
            # Only confirmed imports teach the project its participants' names.
            await session.execute(
                insert(ProjectNameHash)
                .values([{"project_id": project_id, "name_hash": h} for h in pending.name_hashes])
                .on_conflict_do_nothing()
            )
        await session.delete(pending)
        session.add(AuditEvent(
            project_id=project_id,
            user_id=user.id,
            action="import_confirmed",
            details={"import_id": import_id, "document_id": document.id, "chunk_count": len(chunks)},
        ))
        await session.commit()
        return ImportConfirmResponse(document_id=document.id, chunk_count=len(chunks))


@router.delete("/{project_id}/imports/{import_id}", status_code=204)
async def discard_import(
    project_id: str, import_id: str, user: CurrentUser = Depends(get_current_user)
) -> Response:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        pending = await _get_pending(session, project_id=project_id, import_id=import_id, user_id=user.id)
        await session.delete(pending)
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="import_discarded", details={"import_id": import_id},
        ))
        await session.commit()
    return Response(status_code=204)

