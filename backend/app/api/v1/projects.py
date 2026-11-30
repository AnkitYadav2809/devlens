from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.auth.dependencies import CurrentUser, get_current_user
from app.db.models import AuditEvent, Chunk, Document, Project, ProjectMember, User
from app.db.session import SessionLocal
from app.projects.service import Role, require_project_access

router = APIRouter(prefix="/projects", tags=["projects"])


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ProjectResponse(BaseModel):
    id: str
    name: str
    role: Role
    created_at: datetime
    # Whether members' AI tools may read this project over MCP.
    mcp_enabled: bool = False
    # Who's paged when an incident opens.
    oncall_user_id: str | None = None


class OncallIn(BaseModel):
    user_id: str | None = Field(default=None, max_length=36)


class MemberResponse(BaseModel):
    user_id: str
    email: str
    display_name: str | None = None
    role: Role


class RoleChange(BaseModel):
    role: Role


class DocumentResponse(BaseModel):
    id: str
    title: str
    source_type: str
    chunk_count: int
    created_by: str | None
    created_at: datetime
    # Set for documents synced from a connector.
    connector_id: str | None = None
    url: str | None = None


class AuditEventResponse(BaseModel):
    action: str
    user_id: str
    user_email: str | None
    details: dict[str, Any]
    created_at: datetime


def _audit(session, project_id: str, user_id: str, action: str, **details) -> None:
    session.add(AuditEvent(project_id=project_id, user_id=user_id, action=action, details=details))


async def _ensure_another_admin(session, project_id: str, user_id: str) -> None:
    """Refuse changes that would leave a project with no admin."""
    others = await session.scalar(
        select(func.count()).where(
            ProjectMember.project_id == project_id,
            ProjectMember.role == "admin",
            ProjectMember.user_id != user_id,
        )
    )
    if not others:
        raise HTTPException(status_code=409, detail="A project needs at least one admin. Promote someone else first.")


@router.get("", response_model=list[ProjectResponse])
async def list_projects(user: CurrentUser = Depends(get_current_user)) -> list[ProjectResponse]:
    async with SessionLocal() as session:
        rows = await session.execute(
            select(Project, ProjectMember.role)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.user_id == user.id)
            .order_by(Project.created_at.desc())
        )
        return [
            ProjectResponse(id=p.id, name=p.name, role=role, created_at=p.created_at, mcp_enabled=p.mcp_enabled,
                            oncall_user_id=p.oncall_user_id)
            for p, role in rows
        ]


@router.post("", response_model=ProjectResponse, status_code=201)
async def create_project(body: ProjectCreate, user: CurrentUser = Depends(get_current_user)) -> ProjectResponse:
    async with SessionLocal() as session:
        project = Project(name=body.name)
        session.add(project)
        await session.flush()
        session.add(ProjectMember(project_id=project.id, user_id=user.id, role="admin"))
        _audit(session, project.id, user.id, "project_created")
        await session.commit()
        await session.refresh(project)
        return ProjectResponse(id=project.id, name=project.name, role="admin", created_at=project.created_at)


@router.patch("/{project_id}", response_model=ProjectResponse)
async def rename_project(
    project_id: str, body: ProjectCreate, user: CurrentUser = Depends(get_current_user)
) -> ProjectResponse:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        project = await session.get(Project, project_id)
        project.name = body.name
        _audit(session, project_id, user.id, "project_renamed")
        await session.commit()
        return ProjectResponse(id=project.id, name=project.name, role="admin", created_at=project.created_at,
                               mcp_enabled=project.mcp_enabled, oncall_user_id=project.oncall_user_id)


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        # Everything project-scoped cascades. The audit trail goes too: it would only
        # describe data that no longer exists.
        await session.execute(delete(AuditEvent).where(AuditEvent.project_id == project_id))
        await session.execute(delete(Project).where(Project.id == project_id))
        await session.commit()
    return Response(status_code=204)


@router.get("/{project_id}/members", response_model=list[MemberResponse])
async def list_members(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[MemberResponse]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = await session.execute(
            select(ProjectMember, User.email, User.display_name)
            .join(User, User.id == ProjectMember.user_id)
            .where(ProjectMember.project_id == project_id)
            .order_by(User.email)
        )
        return [
            MemberResponse(user_id=m.user_id, email=email, display_name=name, role=m.role) for m, email, name in rows
        ]


@router.patch("/{project_id}/members/{member_id}", response_model=MemberResponse)
async def change_role(
    project_id: str, member_id: str, body: RoleChange, user: CurrentUser = Depends(get_current_user)
) -> MemberResponse:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        member = await session.get(ProjectMember, (project_id, member_id))
        if member is None:
            raise HTTPException(status_code=404, detail="Member not found")
        if member.role == "admin" and body.role != "admin":
            await _ensure_another_admin(session, project_id, member_id)
        member.role = body.role
        _audit(session, project_id, user.id, "role_changed", member_id=member_id, role=body.role)
        await session.commit()
        email = await session.scalar(select(User.email).where(User.id == member_id))
        return MemberResponse(user_id=member_id, email=email, role=body.role)


@router.delete("/{project_id}/members/{member_id}", status_code=204)
async def remove_member(project_id: str, member_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    # Anyone may leave; removing someone else needs admin.
    await require_project_access(
        user_id=user.id, project_id=project_id, min_role="viewer" if member_id == user.id else "admin"
    )
    async with SessionLocal() as session:
        member = await session.get(ProjectMember, (project_id, member_id))
        if member is None:
            raise HTTPException(status_code=404, detail="Member not found")
        if member.role == "admin":
            await _ensure_another_admin(session, project_id, member_id)
        await session.delete(member)
        _audit(session, project_id, user.id, "member_left" if member_id == user.id else "member_removed",
               member_id=member_id)
        await session.commit()
    return Response(status_code=204)


@router.get("/{project_id}/documents", response_model=list[DocumentResponse])
async def list_documents(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[DocumentResponse]:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        rows = await session.execute(
            select(Document, func.count(Chunk.id))
            .outerjoin(Chunk, Chunk.document_id == Document.id)
            .where(Document.project_id == project_id)
            .group_by(Document.id)
            .order_by(Document.created_at.desc())
        )
        return [
            DocumentResponse(
                id=d.id,
                title=d.title,
                source_type=d.source_type,
                chunk_count=count,
                created_by=d.created_by,
                created_at=d.created_at,
                connector_id=d.connector_id,
                url=d.url,
            )
            for d, count in rows
        ]


@router.delete("/{project_id}/documents/{document_id}", status_code=204)
async def delete_document(
    project_id: str, document_id: str, user: CurrentUser = Depends(get_current_user)
) -> Response:
    role = await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    async with SessionLocal() as session:
        # Scoped by project so a document id from another project can't be deleted. Chunks cascade.
        document = await session.scalar(
            select(Document).where(Document.id == document_id, Document.project_id == project_id)
        )
        if document is None:
            raise HTTPException(status_code=404, detail="Document not found")
        if document.source_type == "postmortem":
            # Managed by its postmortem; deleting it here would leave the postmortem "published" but unsearchable.
            raise HTTPException(status_code=409, detail="This is a published postmortem. Unpublish or delete it in Postmortems.")
        if role != "admin" and document.created_by != user.id:
            raise HTTPException(status_code=403, detail="Only admins can delete documents someone else imported")
        await session.delete(document)
        _audit(session, project_id, user.id, "document_deleted", document_id=document_id)
        await session.commit()
    return Response(status_code=204)


@router.get("/{project_id}/audit", response_model=list[AuditEventResponse])
async def list_audit_events(
    project_id: str, user: CurrentUser = Depends(get_current_user)
) -> list[AuditEventResponse]:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        rows = await session.execute(
            select(AuditEvent, User.email)
            .outerjoin(User, User.id == AuditEvent.user_id)
            .where(AuditEvent.project_id == project_id)
            .order_by(AuditEvent.created_at.desc())
            .limit(200)
        )
        return [
            AuditEventResponse(
                action=e.action, user_id=e.user_id, user_email=email, details=e.details, created_at=e.created_at
            )
            for e, email in rows
        ]


@router.put("/{project_id}/oncall", response_model=OncallIn)
async def set_oncall(project_id: str, body: OncallIn, user: CurrentUser = Depends(get_current_user)) -> OncallIn:
    """Admins pick who's paged when an incident opens (or nobody)."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        if body.user_id and not await session.get(ProjectMember, (project_id, body.user_id)):
            raise HTTPException(status_code=422, detail="Pick someone in this project.")
        project = await session.get(Project, project_id)
        project.oncall_user_id = body.user_id
        _audit(session, project_id, user.id, "oncall_changed", oncall_user_id=body.user_id)
        await session.commit()
    return OncallIn(user_id=body.user_id)
