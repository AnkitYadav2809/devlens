"""Agent actions waiting for approval: list them, approve (optionally editing), or reject.

Approving or rejecting records the decision once and resumes the paused run in the worker;
the run's event stream then shows the outcome. Members and admins decide; viewers can see.
"""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.actions import service as actions
from app.auth.dependencies import CurrentUser, get_current_user
from app.core import jobs
from app.fixes import service as fixes
from app.core.rate_limit import check_rate_limit
from app.db.models import ActionRequest, DebugRun
from app.db.session import SessionLocal
from app.projects.service import require_project_access

router = APIRouter(prefix="/projects", tags=["actions"])


class Edits(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=30000)
    jira_project: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{0,19}$")
    # Fix pull requests: merge by itself once every check on it has passed.
    auto_merge: bool | None = None


class FixIn(BaseModel):
    source_kind: Literal["chat_message", "debug_run"]
    source_id: str = Field(max_length=36)


@router.post("/{project_id}/fixes", status_code=201)
async def propose_fix(project_id: str, body: FixIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Draft a code change from an answer, as a pull request for a member to review (in the worker)."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"fix:{user.id}", limit=5)
    try:
        req, new = await fixes.start(project_id=project_id, user_id=user.id, source_kind=body.source_kind,
                                     source_id=body.source_id)
    except fixes.FixError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    # existing: this answer's fix still in progress, returned instead of starting a second one.
    return {**actions.public(req), "existing": not new}


@router.get("/{project_id}/actions/{action_id}")
async def get_action(project_id: str, action_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id)
    async with SessionLocal() as session:
        req = await session.scalar(select(ActionRequest).where(ActionRequest.id == action_id,
                                                               ActionRequest.project_id == project_id))
    if req is None:
        raise HTTPException(status_code=404, detail="Request not found")
    return actions.public(req)


@router.get("/{project_id}/actions")
async def list_actions(
    project_id: str,
    status: str | None = Query(default=None, pattern="^(drafting|pending|approved|rejected|done|failed|expired)$"),
    kind: str | None = Query(default=None, pattern="^(create_issue|open_pr)$"),
    user: CurrentUser = Depends(get_current_user),
) -> list[dict]:
    """Newest first. kind=open_pr lists fix pull requests (each payload names its source answer)."""
    await require_project_access(user_id=user.id, project_id=project_id)
    query = select(ActionRequest).where(ActionRequest.project_id == project_id)
    if status:
        query = query.where(ActionRequest.status == status)
    if kind:
        query = query.where(ActionRequest.kind == kind)
    async with SessionLocal() as session:
        rows = (await session.scalars(query.order_by(ActionRequest.created_at.desc()).limit(100))).all()
    return [actions.public(r) for r in rows]


async def _decide(request: Request, project_id: str, action_id: str, user: CurrentUser, approve: bool,
                  edits: Edits | None) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"action:{user.id}", limit=20)
    try:
        req = await actions.decide(project_id=project_id, action_id=action_id, user_id=user.id, approve=approve,
                                   edits=edits.model_dump(exclude_none=True) if edits else None)
    except actions.ActionError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    if req.kind == "open_pr":
        if approve:
            await jobs.enqueue("fix_open_pr", req.id, job_id=f"fix-pr:{req.id}")
        return actions.public(req)
    async with SessionLocal() as session:
        run = await session.get(DebugRun, req.run_id)
    # Lazy import: debug.py imports this module's neighbours; avoid a cycle at startup.
    from app.api.v1.debug import resume_run

    await resume_run(request.app, run_id=run.id, project_id=project_id, user_id=run.user_id, mode=run.mode)
    return actions.public(req)


@router.post("/{project_id}/actions/{action_id}/approve")
async def approve_action(project_id: str, action_id: str, request: Request, edits: Edits | None = None,
                         user: CurrentUser = Depends(get_current_user)) -> dict:
    return await _decide(request, project_id, action_id, user, True, edits)


@router.post("/{project_id}/actions/{action_id}/reject")
async def reject_action(project_id: str, action_id: str, request: Request,
                        user: CurrentUser = Depends(get_current_user)) -> dict:
    return await _decide(request, project_id, action_id, user, False, None)
