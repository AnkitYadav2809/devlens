from dataclasses import dataclass

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.security import decode_access_token
from app.db.models import User
from app.db.session import SessionLocal

_bearer = HTTPBearer(auto_error=False)


@dataclass
class CurrentUser:
    id: str
    email: str


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> CurrentUser:
    decoded = decode_access_token(credentials.credentials) if credentials else None
    if decoded is None:
        raise HTTPException(status_code=401, detail="Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    user_id, issued_at = decoded
    # Look the user up on every request so deleted accounts lose access immediately.
    async with SessionLocal() as session:
        user = await session.get(User, user_id)
    # A password change or "sign out everywhere" ends every session that started before it.
    cutoffs = [t for t in (user.password_changed_at, user.sessions_revoked_at) if t] if user else []
    revoked = any(issued_at < int(t.timestamp()) for t in cutoffs)
    if user is None or revoked:
        raise HTTPException(status_code=401, detail="Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    return CurrentUser(id=user.id, email=user.email)
