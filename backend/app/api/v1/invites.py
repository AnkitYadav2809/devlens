from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, EmailStr
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.auth.dependencies import CurrentUser, get_current_user
from app.auth.security import hash_link_token, new_link_token
from app.core.config import settings
from app.core.email import queue_email
from app.core.rate_limit import check_rate_limit
from app.db.models import AuditEvent, Project, ProjectInvite, ProjectMember, User
from app.db.session import SessionLocal
from app.notifications.service import notify
from app.projects.service import Role, require_project_access

router = APIRouter(tags=["invites"])


class InviteCreate(BaseModel):
    email: EmailStr
    role: Role = "member"


class InviteResponse(BaseModel):
    id: str
    email: str
    role: Role
    expires_at: datetime


class InvitePreview(BaseModel):
    project_name: str
    email: str
    role: Role
    invited_by: str | None
    account_exists: bool


class AcceptResponse(BaseModel):
    project_id: str


def _open_invites():
    return select(ProjectInvite).where(
        ProjectInvite.accepted_at.is_(None),
        ProjectInvite.expires_at > datetime.now(timezone.utc),
    )


@router.get("/projects/{project_id}/invites", response_model=list[InviteResponse])
async def list_invites(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[InviteResponse]:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        invites = await session.scalars(
            _open_invites().where(ProjectInvite.project_id == project_id).order_by(ProjectInvite.created_at.desc())
        )
        return [InviteResponse(id=i.id, email=i.email, role=i.role, expires_at=i.expires_at) for i in invites]


@router.post("/projects/{project_id}/invites", response_model=InviteResponse, status_code=201)
async def create_invite(
    project_id: str,
    body: InviteCreate,
    background: BackgroundTasks,
    user: CurrentUser = Depends(get_current_user),
) -> InviteResponse:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    await check_rate_limit(f"invite:{user.id}")
    email = body.email.lower()
    token, token_hash = new_link_token()
    async with SessionLocal() as session:
        already_member = await session.scalar(
            select(ProjectMember.user_id)
            .join(User, User.id == ProjectMember.user_id)
            .where(ProjectMember.project_id == project_id, User.email == email)
        )
        if already_member:
            raise HTTPException(status_code=409, detail="This person is already a member")
        # A new invite replaces any open one for the same email, so only the latest link works.
        await session.execute(
            delete(ProjectInvite).where(
                ProjectInvite.project_id == project_id,
                ProjectInvite.email == email,
                ProjectInvite.accepted_at.is_(None),
            )
        )
        invite = ProjectInvite(
            project_id=project_id,
            email=email,
            role=body.role,
            token_hash=token_hash,
            invited_by=user.id,
            expires_at=datetime.now(timezone.utc) + timedelta(days=settings.INVITE_TTL_DAYS),
        )
        session.add(invite)
        await session.flush()
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="member_invited",
            details={"invite_id": invite.id, "role": body.role},
        ))
        project_name = await session.scalar(select(Project.name).where(Project.id == project_id))
        invitee_id = await session.scalar(select(User.id).where(User.email == email))
        inviter_name = await session.scalar(select(User.display_name).where(User.id == user.id))
        await session.commit()

    if invitee_id:
        # They aren't a member yet, so this one isn't tied to the project (notify would drop them).
        await notify(
            [invitee_id], kind="project_invite",
            title=f"{inviter_name or user.email} invited you to {project_name}",
            body=f"Join as a {body.role}. The invite is valid for {settings.INVITE_TTL_DAYS} days.",
            link=f"/invite/{token}",
        )

    background.add_task(
        queue_email,
        email,
        f"You're invited to {project_name} on DevLens",
        f"{user.email} invited you to the DevLens project \"{project_name}\" as a {body.role}.\n\n"
        f"Accept here (valid for {settings.INVITE_TTL_DAYS} days):\n"
        f"{settings.FRONTEND_URL}/invite/{token}\n\n"
        f"You'll need to sign in, or create an account, with {email}.",
    )
    return InviteResponse(id=invite.id, email=email, role=body.role, expires_at=invite.expires_at)


@router.delete("/projects/{project_id}/invites/{invite_id}", status_code=204)
async def revoke_invite(project_id: str, invite_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        result = await session.execute(
            delete(ProjectInvite).where(
                ProjectInvite.id == invite_id,
                ProjectInvite.project_id == project_id,
                ProjectInvite.accepted_at.is_(None),
            )
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Invite not found")
        session.add(AuditEvent(
            project_id=project_id, user_id=user.id, action="invite_revoked", details={"invite_id": invite_id},
        ))
        await session.commit()
    return Response(status_code=204)


@router.get("/invites/{token}", response_model=InvitePreview)
async def preview_invite(token: str) -> InvitePreview:
    """Public: lets the invite page show what is being accepted before sign-in."""
    await check_rate_limit("invite-preview", limit=60)
    async with SessionLocal() as session:
        invite = await session.scalar(_open_invites().where(ProjectInvite.token_hash == hash_link_token(token)))
        if invite is None:
            raise HTTPException(status_code=404, detail="This invite is invalid, expired or already used")
        project_name = await session.scalar(select(Project.name).where(Project.id == invite.project_id))
        inviter = await session.scalar(select(User.email).where(User.id == invite.invited_by))
        account_exists = await session.scalar(select(User.id).where(User.email == invite.email)) is not None
        return InvitePreview(
            project_name=project_name, email=invite.email, role=invite.role,
            invited_by=inviter, account_exists=account_exists,
        )


@router.post("/invites/{token}/accept", response_model=AcceptResponse)
async def accept_invite(token: str, user: CurrentUser = Depends(get_current_user)) -> AcceptResponse:
    async with SessionLocal() as session:
        invite = await session.scalar(
            _open_invites().where(ProjectInvite.token_hash == hash_link_token(token)).with_for_update()
        )
        if invite is None:
            raise HTTPException(status_code=404, detail="This invite is invalid, expired or already used")
        # Bound to the invited address, so a forwarded or leaked link can't be used by someone else.
        if invite.email != user.email:
            raise HTTPException(status_code=403, detail=f"This invite is for {invite.email}. Sign in with that account.")
        await session.execute(
            insert(ProjectMember)
            .values(project_id=invite.project_id, user_id=user.id, role=invite.role)
            .on_conflict_do_nothing()
        )
        invite.accepted_at = datetime.now(timezone.utc)
        session.add(AuditEvent(
            project_id=invite.project_id, user_id=user.id, action="invite_accepted",
            details={"invite_id": invite.id, "role": invite.role},
        ))
        project_name = await session.scalar(select(Project.name).where(Project.id == invite.project_id))
        joiner_name = await session.scalar(select(User.display_name).where(User.id == user.id))
        project_id, inviter_id, role = invite.project_id, invite.invited_by, invite.role
        await session.commit()
    await notify(
        [inviter_id], kind="member_joined", project_id=project_id, link=f"/projects/{project_id}",
        title=f"{joiner_name or user.email} joined {project_name}",
        body=f"They accepted your invite as a {role}.",
    )
    return AcceptResponse(project_id=project_id)
