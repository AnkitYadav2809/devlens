from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select

from app.db.models import ProjectMember
from app.db.session import SessionLocal

Role = Literal["admin", "member", "viewer"]

# Each role can do everything the roles below it can.
ROLE_RANK: dict[str, int] = {"viewer": 0, "member": 1, "admin": 2}


async def require_project_access(*, user_id: str, project_id: str, min_role: Role = "viewer") -> str:
    """Enforce membership, not just existence, and return the member's role.

    404 avoids leaking which projects exist. Members below min_role get 403, since
    they already know the project exists.
    """
    async with SessionLocal() as session:
        member = await session.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
    if member is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if ROLE_RANK[member.role] < ROLE_RANK[min_role]:
        raise HTTPException(status_code=403, detail=f"This needs the {min_role} role or higher")
    return member.role
