import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import settings

ALGORITHM = "HS256"
TOKEN_TYPE = "access"

_hasher = PasswordHasher()
# Verified against when the email is unknown, so login takes the same time either way.
_DUMMY_HASH = _hasher.hash("devlens-dummy-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def create_access_token(user_id: str) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": user_id,
            "type": TOKEN_TYPE,
            "iat": now,
            "exp": now + timedelta(minutes=settings.ACCESS_TOKEN_TTL_MINUTES),
        },
        settings.JWT_SECRET,
        algorithm=ALGORITHM,
    )


def new_link_token() -> tuple[str, str]:
    """A single-use token for an emailed link, and the hash to store instead of it."""
    token = secrets.token_urlsafe(32)
    return token, hash_link_token(token)


def hash_link_token(token: str) -> str:
    # Plain SHA-256 is enough: the token has 256 bits of entropy, so it can't be guessed.
    return hashlib.sha256(token.encode()).hexdigest()


def decode_access_token(token: str) -> tuple[str, int] | None:
    """Return (user id, issued-at), or None for any invalid, expired or wrong-type token."""
    try:
        claims = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[ALGORITHM],
            options={"require": ["sub", "exp", "iat", "type"]},
        )
    except jwt.InvalidTokenError:
        return None
    if claims["type"] != TOKEN_TYPE:
        return None
    return claims["sub"], claims["iat"]
