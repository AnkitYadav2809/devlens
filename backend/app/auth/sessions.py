"""Refresh-token sessions.

The refresh token lives in an HttpOnly cookie scoped to /api/v1/auth, so page scripts can't
read it and it isn't sent with ordinary API calls. Each use rotates it; presenting a token
that was already rotated (outside a short grace window) means it was copied, so every
token in that sign-in's family is revoked.
"""
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Response
from sqlalchemy import select, update

from app.auth.security import hash_link_token, new_link_token
from app.core.config import settings
from app.db.models import RefreshToken

COOKIE_NAME = "devlens_refresh"
COOKIE_PATH = "/api/v1/auth"


def set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=settings.REFRESH_TOKEN_TTL_DAYS * 86400,
        path=COOKIE_PATH,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="strict",
    )


def clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path=COOKIE_PATH, httponly=True, secure=settings.COOKIE_SECURE, samesite="strict")


async def issue(session, user_id: str, family_id: str | None = None) -> str:
    token, token_hash = new_link_token()
    session.add(RefreshToken(
        user_id=user_id,
        family_id=family_id or str(uuid.uuid4()),
        token_hash=token_hash,
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_TTL_DAYS),
    ))
    return token


async def rotate(session, token: str) -> tuple[str, str | None]:
    """Return (user_id, new token). The new token is None inside the reuse grace window."""
    now = datetime.now(timezone.utc)
    current = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_link_token(token)).with_for_update()
    )
    if current is None or current.expires_at <= now:
        raise HTTPException(status_code=401, detail="Session expired")
    if current.revoked_at is not None:
        # Grace only for a normal rotation: the session must still have a live successor.
        # After a logout or a detected theft nothing in the family is live, so no grace.
        live_successor = await session.scalar(
            select(RefreshToken.id).where(
                RefreshToken.family_id == current.family_id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > now,
            )
        )
        if live_successor and now - current.revoked_at <= timedelta(seconds=settings.REFRESH_REUSE_GRACE_SECONDS):
            # A concurrent refresh already rotated it; the browser has the new cookie.
            return current.user_id, None
        await revoke_family(session, current.family_id)
        await session.commit()
        raise HTTPException(status_code=401, detail="Session expired")
    current.revoked_at = now
    return current.user_id, await issue(session, current.user_id, current.family_id)


async def revoke_family(session, family_id: str) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )


async def revoke_token(session, token: str) -> None:
    current = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_link_token(token)))
    if current is not None:
        await revoke_family(session, current.family_id)


async def revoke_user(session, user_id: str) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
