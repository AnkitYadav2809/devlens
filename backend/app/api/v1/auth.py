import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, HTTPException, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from app.auth import sessions
from app.auth.dependencies import CurrentUser, get_current_user
from app.auth.security import (
    create_access_token,
    hash_link_token,
    hash_password,
    new_link_token,
    verify_password,
)
from app.core.config import settings
from app.core.email import queue_email
from app.core.rate_limit import check_rate_limit
from app.db.models import (
    AuditEvent,
    DigestSubscription,
    EmailChangeToken,
    PasswordResetToken,
    Project,
    ProjectInvite,
    ProjectMember,
    User,
)
from app.db.session import SessionLocal

router = APIRouter(prefix="/auth", tags=["auth"])


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(BaseModel):
    email: EmailStr
    # No minimum here: length rules apply at registration, not to login attempts.
    password: str = Field(min_length=1, max_length=256)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=12, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    id: str
    email: str
    display_name: str | None = None
    email_notifications: bool = True
    daily_digest: bool = True
    created_at: datetime | None = None


class ProfileUpdate(BaseModel):
    """Only the fields sent are changed."""
    display_name: str | None = Field(default=None, max_length=100)
    email_notifications: bool | None = None
    daily_digest: bool | None = None


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class EmailChange(BaseModel):
    new_email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class PasswordConfirm(BaseModel):
    password: str = Field(min_length=1, max_length=256)


def _token_response(user_id: str) -> TokenResponse:
    return TokenResponse(
        access_token=create_access_token(user_id),
        expires_in=settings.ACCESS_TOKEN_TTL_MINUTES * 60,
    )


async def _has_open_invite(email: str) -> bool:
    """Whether someone has invited this address to a project and the invite is still usable."""
    async with SessionLocal() as session:
        return bool(await session.scalar(
            select(func.count()).select_from(ProjectInvite).where(
                ProjectInvite.email == email,
                ProjectInvite.accepted_at.is_(None),
                ProjectInvite.expires_at > datetime.now(timezone.utc),
            )
        ))


@router.get("/config")
async def auth_config() -> dict:
    """What the sign-in page should offer. Public."""
    return {"registration_open": settings.ALLOW_REGISTRATION}


@router.post("/register", response_model=TokenResponse, status_code=201)
async def register(body: Credentials, response: Response) -> TokenResponse:
    email = body.email.lower()
    await check_rate_limit(f"register:{email}", limit=settings.LOGIN_RATE_LIMIT_PER_MINUTE)
    if not settings.ALLOW_REGISTRATION and not await _has_open_invite(email):
        raise HTTPException(status_code=403, detail="Sign-up is by invitation only on this server. Ask a project admin to invite you.")
    password_hash = await asyncio.to_thread(hash_password, body.password)
    async with SessionLocal() as session:
        user = User(email=email, password_hash=password_hash)
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            raise HTTPException(status_code=409, detail="An account with this email already exists")
        sessions.set_refresh_cookie(response, await sessions.issue(session, user.id))
        await session.commit()
        return _token_response(user.id)


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, response: Response) -> TokenResponse:
    email = body.email.lower()
    # Keyed by account, so guessing one user's password is throttled however many IPs are used.
    await check_rate_limit(f"login:{email}", limit=settings.LOGIN_RATE_LIMIT_PER_MINUTE)
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == email))
    if not await asyncio.to_thread(verify_password, body.password, user.password_hash if user else None):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    async with SessionLocal() as session:
        sessions.set_refresh_cookie(response, await sessions.issue(session, user.id))
        await session.commit()
    return _token_response(user.id)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    response: Response,
    devlens_refresh: str | None = Cookie(default=None),
) -> TokenResponse:
    """Exchange the refresh cookie for a new access token, rotating the cookie."""
    if not devlens_refresh:
        raise HTTPException(status_code=401, detail="Not signed in")
    await check_rate_limit("refresh", limit=600)
    async with SessionLocal() as session:
        user_id, new_token = await sessions.rotate(session, devlens_refresh)
        if await session.get(User, user_id) is None:
            raise HTTPException(status_code=401, detail="Session expired")
        await session.commit()
    if new_token:
        sessions.set_refresh_cookie(response, new_token)
    return _token_response(user_id)


@router.post("/logout", status_code=204)
async def logout(response: Response, devlens_refresh: str | None = Cookie(default=None)) -> Response:
    if devlens_refresh:
        async with SessionLocal() as session:
            await sessions.revoke_token(session, devlens_refresh)
            await session.commit()
    sessions.clear_refresh_cookie(response)
    response.status_code = 204
    return response


def _profile(u: User) -> UserResponse:
    return UserResponse(id=u.id, email=u.email, display_name=u.display_name,
                        email_notifications=u.email_notifications, daily_digest=u.daily_digest,
                        created_at=u.created_at)


async def _check_password(user_id: str, password: str) -> User:
    async with SessionLocal() as session:
        account = await session.get(User, user_id)
    if not await asyncio.to_thread(verify_password, password, account.password_hash):
        raise HTTPException(status_code=403, detail="Current password is incorrect")
    return account


@router.get("/me", response_model=UserResponse)
async def me(user: CurrentUser = Depends(get_current_user)) -> UserResponse:
    async with SessionLocal() as session:
        return _profile(await session.get(User, user.id))


@router.patch("/me", response_model=UserResponse)
async def update_profile(body: ProfileUpdate, user: CurrentUser = Depends(get_current_user)) -> UserResponse:
    async with SessionLocal() as session:
        account = await session.get(User, user.id)
        if "display_name" in body.model_fields_set:
            account.display_name = " ".join((body.display_name or "").split()) or None
        if body.email_notifications is not None:
            account.email_notifications = body.email_notifications
        if body.daily_digest is not None:
            account.daily_digest = body.daily_digest
        await session.commit()
        return _profile(account)


@router.post("/change-password", response_model=TokenResponse)
async def change_password(
    body: PasswordChange, response: Response, user: CurrentUser = Depends(get_current_user)
) -> TokenResponse:
    """Sets a new password and signs out every other session; this one continues."""
    await check_rate_limit(f"login:{user.email}", limit=settings.LOGIN_RATE_LIMIT_PER_MINUTE)
    await _check_password(user.id, body.current_password)
    password_hash = await asyncio.to_thread(hash_password, body.new_password)
    async with SessionLocal() as session:
        account = await session.get(User, user.id)
        account.password_hash = password_hash
        # Second precision matches JWT iat; the token issued below is not revoked by it.
        account.password_changed_at = datetime.now(timezone.utc).replace(microsecond=0)
        await sessions.revoke_user(session, user.id)
        sessions.set_refresh_cookie(response, await sessions.issue(session, user.id))
        await session.commit()
    return _token_response(user.id)


@router.post("/change-email", status_code=202)
async def change_email(
    body: EmailChange, background: BackgroundTasks, user: CurrentUser = Depends(get_current_user)
) -> Response:
    """Emails a confirmation link to the new address; the change happens only when it's opened."""
    await check_rate_limit(f"email-change:{user.id}", limit=5)
    await _check_password(user.id, body.password)
    new_email = body.new_email.lower()
    if new_email == user.email:
        raise HTTPException(status_code=422, detail="That's already your email")
    async with SessionLocal() as session:
        if await session.scalar(select(User.id).where(User.email == new_email)):
            raise HTTPException(status_code=409, detail="An account with this email already exists")
        token, token_hash = new_link_token()
        session.add(EmailChangeToken(
            user_id=user.id, new_email=new_email, token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        ))
        await session.commit()
    background.add_task(
        queue_email, new_email, "Confirm your new DevLens email",
        f"Confirm {new_email} as the email for your DevLens account (link valid 24 hours):\n"
        f"{settings.FRONTEND_URL}/confirm-email/{token}\n\nIf you didn't ask for this, ignore this email.",
    )
    # Tell the current address too, so an unexpected change is noticed.
    background.add_task(
        queue_email, user.email, "Your DevLens email is being changed",
        f"Someone signed in to your account asked to change its email to {new_email}.\n"
        "If this wasn't you, reset your password now.",
    )
    return Response(status_code=202)


@router.post("/confirm-email", response_model=UserResponse)
async def confirm_email(body: TokenIn) -> UserResponse:
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        change = await session.scalar(
            select(EmailChangeToken).where(
                EmailChangeToken.token_hash == hash_link_token(body.token),
                EmailChangeToken.used_at.is_(None),
                EmailChangeToken.expires_at > now,
            ).with_for_update()
        )
        if change is None:
            raise HTTPException(status_code=400, detail="This link is invalid or has expired")
        account = await session.get(User, change.user_id)
        account.email = change.new_email
        change.used_at = now
        try:
            await session.commit()
        except IntegrityError:
            raise HTTPException(status_code=409, detail="An account with this email already exists")
        return _profile(account)


@router.post("/logout-all", status_code=204)
async def logout_all(response: Response, user: CurrentUser = Depends(get_current_user)) -> Response:
    """Ends every session, this one included: refresh tokens and live access tokens alike."""
    async with SessionLocal() as session:
        account = await session.get(User, user.id)
        # Second precision matches JWT iat: tokens from earlier seconds die, a fresh sign-in works at once.
        account.sessions_revoked_at = datetime.now(timezone.utc).replace(microsecond=0)
        await sessions.revoke_user(session, user.id)
        await session.commit()
    sessions.clear_refresh_cookie(response)
    response.status_code = 204
    return response


@router.get("/me/projects")
async def my_projects(user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    """Memberships with roles and digest preferences, for the profile page."""
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(Project.id, Project.name, ProjectMember.role, DigestSubscription.enabled)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .outerjoin(DigestSubscription, (DigestSubscription.project_id == Project.id)
                       & (DigestSubscription.user_id == user.id))
            .where(ProjectMember.user_id == user.id)
            .order_by(Project.name)
        )).all()
    return [
        {"id": pid, "name": name, "role": role, "digest": True if enabled is None else enabled}
        for pid, name, role, enabled in rows
    ]


@router.delete("/me", status_code=204)
async def delete_account(
    body: PasswordConfirm, response: Response, user: CurrentUser = Depends(get_current_user)
) -> Response:
    """Deletes the account and the projects only this person belongs to.

    Refused while they are the last admin of a project others still use: someone must be
    promoted first, or the project would have nobody who can manage it.
    """
    await _check_password(user.id, body.password)
    async with SessionLocal() as session:
        mine = (await session.execute(
            select(ProjectMember.project_id, ProjectMember.role, Project.name)
            .join(Project, Project.id == ProjectMember.project_id)
            .where(ProjectMember.user_id == user.id)
        )).all()
        sole, blocking = [], []
        for pid, role, name in mine:
            members = await session.scalar(
                select(func.count()).select_from(ProjectMember).where(ProjectMember.project_id == pid)
            )
            admins = await session.scalar(
                select(func.count()).select_from(ProjectMember)
                .where(ProjectMember.project_id == pid, ProjectMember.role == "admin")
            )
            if members == 1:
                sole.append(pid)
            elif role == "admin" and admins == 1:
                blocking.append(name)
        if blocking:
            raise HTTPException(
                status_code=409,
                detail=f"Make someone else an admin first: {', '.join(sorted(blocking))}",
            )
        await session.execute(delete(AuditEvent).where(AuditEvent.project_id.in_(sole or [""])))
        await session.execute(delete(Project).where(Project.id.in_(sole or [""])))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
    sessions.clear_refresh_cookie(response)
    response.status_code = 204
    return response


@router.post("/forgot-password", status_code=202)
async def forgot_password(body: ForgotPasswordRequest, background: BackgroundTasks) -> Response:
    """Email a reset link. Responds the same whether or not the account exists."""
    email = body.email.lower()
    await check_rate_limit(f"forgot:{email}", limit=settings.LOGIN_RATE_LIMIT_PER_MINUTE)
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == email))
        if user is not None:
            token, token_hash = new_link_token()
            session.add(PasswordResetToken(
                user_id=user.id,
                token_hash=token_hash,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=settings.PASSWORD_RESET_TTL_MINUTES),
            ))
            await session.commit()
            # Sent after the response, so response time doesn't reveal whether the account exists.
            background.add_task(
                queue_email,
                email,
                "Reset your DevLens password",
                f"Someone asked to reset the password for this DevLens account.\n\n"
                f"Reset it here (the link works once, for {settings.PASSWORD_RESET_TTL_MINUTES} minutes):\n"
                f"{settings.FRONTEND_URL}/reset-password/{token}\n\n"
                f"If this wasn't you, ignore this email; your password hasn't changed.",
            )
    return Response(status_code=202)


@router.post("/reset-password", response_model=TokenResponse)
async def reset_password(body: ResetPasswordRequest, response: Response) -> TokenResponse:
    await check_rate_limit("reset-password", limit=settings.LOGIN_RATE_LIMIT_PER_MINUTE * 10)
    password_hash = await asyncio.to_thread(hash_password, body.password)
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        reset = await session.scalar(
            select(PasswordResetToken)
            .where(
                PasswordResetToken.token_hash == hash_link_token(body.token),
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.expires_at > now,
            )
            .with_for_update()
        )
        if reset is None:
            raise HTTPException(status_code=400, detail="This reset link is invalid or has expired")
        # Second precision matches JWT iat, so tokens issued before this second are revoked.
        changed_at = now.replace(microsecond=0)
        await session.execute(
            update(User).where(User.id == reset.user_id).values(password_hash=password_hash, password_changed_at=changed_at)
        )
        # Every outstanding link for this account stops working, not just this one.
        await session.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == reset.user_id, PasswordResetToken.used_at.is_(None))
            .values(used_at=now)
        )
        # Sign out every device, then start a fresh session here.
        await sessions.revoke_user(session, reset.user_id)
        sessions.set_refresh_cookie(response, await sessions.issue(session, reset.user_id))
        await session.commit()
        return _token_response(reset.user_id)
