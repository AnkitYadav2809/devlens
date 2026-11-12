"""Project-aware redaction for text people type.

Chat imports know their participants exactly; text typed later (a question, an incident
note, a comment) doesn't. Each project keeps keyed hashes of its participants' names, so a
lowercase "bob" typed in a note is still caught.
"""
import asyncio

from sqlalchemy import select

from app.db.models import ProjectNameHash
from app.db.session import SessionLocal
from app.privacy.service import SanitizationResult, sanitize


async def project_name_hashes(project_id: str) -> set[str]:
    async with SessionLocal() as session:
        return set((await session.scalars(
            select(ProjectNameHash.name_hash).where(ProjectNameHash.project_id == project_id)
        )).all())


async def sanitize_project(project_id: str, text: str) -> SanitizationResult:
    hashes = await project_name_hashes(project_id)
    return await asyncio.to_thread(lambda: sanitize(text, known_name_hashes=hashes))


async def sanitize_project_text(project_id: str, text: str) -> str:
    return (await sanitize_project(project_id, text)).text
