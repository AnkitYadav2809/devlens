"""Turning MCP access on for a project, and the personal tokens AI tools connect with."""
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.auth.api_tokens import new_token
from app.auth.dependencies import CurrentUser, get_current_user
from app.core.rate_limit import check_rate_limit
from app.db.models import ApiToken, AuditEvent, Project
from app.db.session import SessionLocal
from app.projects.service import require_project_access

router = APIRouter(tags=["mcp"])

MAX_ACTIVE_TOKENS = 10


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    expires_in_days: Literal[30, 90, 365] | None = 90


class TokenOut(BaseModel):
    id: str
    name: str
    prefix: str
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None


class TokenCreated(TokenOut):
    # Shown once; only its hash is kept.
    token: str


class McpToggle(BaseModel):
    enabled: bool


def _out(t: ApiToken) -> TokenOut:
    return TokenOut(id=t.id, name=t.name, prefix=t.prefix, created_at=t.created_at, expires_at=t.expires_at,
                    last_used_at=t.last_used_at)


def _active():
    now = datetime.now(timezone.utc)
    return (ApiToken.revoked_at.is_(None), (ApiToken.expires_at.is_(None)) | (ApiToken.expires_at > now))


@router.get("/auth/tokens", response_model=list[TokenOut])
async def list_tokens(user: CurrentUser = Depends(get_current_user)) -> list[TokenOut]:
    async with SessionLocal() as session:
        rows = (await session.scalars(
            select(ApiToken).where(ApiToken.user_id == user.id, *_active()).order_by(ApiToken.created_at.desc())
        )).all()
    return [_out(t) for t in rows]


@router.post("/auth/tokens", response_model=TokenCreated, status_code=201)
async def create_token(body: TokenIn, user: CurrentUser = Depends(get_current_user)) -> TokenCreated:
    await check_rate_limit(f"token:{user.id}", limit=10)
    token, token_hash, prefix = new_token()
    async with SessionLocal() as session:
        active = await session.scalar(select(func.count()).where(ApiToken.user_id == user.id, *_active()))
        if active >= MAX_ACTIVE_TOKENS:
            raise HTTPException(status_code=409, detail=f"You have {MAX_ACTIVE_TOKENS} tokens. Revoke one you don't use first.")
        row = ApiToken(
            user_id=user.id, name=body.name.strip(), prefix=prefix, token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return TokenCreated(**_out(row).model_dump(), token=token)


@router.delete("/auth/tokens/{token_id}", status_code=204)
async def revoke_token(token_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    async with SessionLocal() as session:
        row = await session.scalar(select(ApiToken).where(ApiToken.id == token_id, ApiToken.user_id == user.id))
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")
        row.revoked_at = row.revoked_at or datetime.now(timezone.utc)
        await session.commit()
    return Response(status_code=204)


@router.put("/projects/{project_id}/mcp", response_model=McpToggle)
async def set_mcp(project_id: str, body: McpToggle, user: CurrentUser = Depends(get_current_user)) -> McpToggle:
    """Let members' AI tools read this project over MCP (redacted, read-only), or stop them."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="admin")
    async with SessionLocal() as session:
        project = await session.get(Project, project_id)
        if project.mcp_enabled != body.enabled:
            project.mcp_enabled = body.enabled
            session.add(AuditEvent(project_id=project_id, user_id=user.id,
                                   action="mcp_enabled" if body.enabled else "mcp_disabled", details={}))
            await session.commit()
    return McpToggle(enabled=body.enabled)
