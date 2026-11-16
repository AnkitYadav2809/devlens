"""Personal access tokens for the MCP server.

A token is "dlp_" plus 256 random bits; only its SHA-256 is stored, and it's shown once.
It acts as its owner, and stops working when it's revoked, expires, or the account goes.
"""
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from app.auth.security import hash_link_token
from app.db.models import ApiToken, User
from app.db.session import SessionLocal

PREFIX = "dlp_"
# Updating last_used_at on every call would write to the database on every tool call.
TOUCH_INTERVAL = timedelta(minutes=5)


@dataclass
class TokenUser:
    user_id: str
    email: str
    token_id: str


def new_token() -> tuple[str, str, str]:
    """(token to show once, its hash to store, the prefix shown in lists)."""
    token = PREFIX + secrets.token_urlsafe(32)
    return token, hash_link_token(token), token[: len(PREFIX) + 6]


async def verify(token: str) -> TokenUser | None:
    if not token.startswith(PREFIX):
        return None
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        row = (await session.execute(
            select(ApiToken, User).join(User, User.id == ApiToken.user_id)
            .where(ApiToken.token_hash == hash_link_token(token))
        )).first()
        if row is None:
            return None
        api_token, user = row
        if api_token.revoked_at or (api_token.expires_at and api_token.expires_at <= now):
            return None
        if not api_token.last_used_at or now - api_token.last_used_at > TOUCH_INTERVAL:
            await session.execute(update(ApiToken).where(ApiToken.id == api_token.id).values(last_used_at=now))
            await session.commit()
        return TokenUser(user_id=user.id, email=user.email, token_id=api_token.id)
