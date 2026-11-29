"""Agent actions that need a person's approval before they happen.

The investigation agent may propose an action (today: file the finished report as a GitHub or
Jira issue, when the person asked for that). The run's graph then pauses at a LangGraph
interrupt with its checkpoint kept, and nothing leaves DevLens until a project member approves:

    propose → action_requests row (pending) → graph pauses (run: awaiting_approval)
            → a member approves (optionally editing) or rejects → the worker resumes the graph
            → approved: filed through the same path as the Create issue button; rejected: recorded

The row, not the resume value, is the source of truth for the decision, so a resume that's
retried or arrives twice can't change it. Filing twice is prevented by the issue service's
duplicate check. Requests not decided within CHECKPOINT_RETENTION_HOURS expire.
"""
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from app.core.config import settings
from app.db.models import ActionRequest, AuditEvent, DebugRun
from app.db.session import SessionLocal
from app.issues import service as issues

ISSUE_LABELS = ["devlens"]


class ActionError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def request_id(run_id: str, kind: str) -> str:
    """One request per run and kind: re-running the node after a resume finds the same one."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"devlens:{run_id}:{kind}"))


def public(req: ActionRequest) -> dict:
    return {
        "action_id": req.id, "run_id": req.run_id, "kind": req.kind, "status": req.status, "payload": req.payload,
        "requested_by": req.requested_by, "decided_by": req.decided_by,
        "result": req.result, "expires_at": req.expires_at.isoformat() if req.expires_at else None,
        "created_at": req.created_at.isoformat() if req.created_at else None,
    }


async def ensure_issue_request(*, project_id: str, run_id: str, user_id: str) -> ActionRequest | None:
    """The run's issue proposal, drafted from its stored report. None when there's nowhere to file."""
    rid = request_id(run_id, "create_issue")
    async with SessionLocal() as session:
        existing = await session.get(ActionRequest, rid)
        if existing:
            return existing
        targets = await issues.issue_targets(session, project_id)
        if not targets:
            return None
        draft = await issues.draft(session, project_id=project_id, user_id=user_id, source_kind="debug_run",
                                   source_id=run_id, item=-1)
        target = targets[0]
        req = ActionRequest(
            id=rid, project_id=project_id, run_id=run_id, kind="create_issue", status="pending",
            payload={
                "title": draft["title"], "body": draft["body"], "labels": ISSUE_LABELS,
                "connector_id": target.id,
                "target": {"kind": target.kind, "name": target.name,
                           "where": str(target.config.get("repo") or target.config.get("site") or "")},
                "jira_project": target.config.get("project") if target.kind == "jira" else None,
                "jira_issue_type": "Task" if target.kind == "jira" else None,
            },
            requested_by=user_id,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=settings.CHECKPOINT_RETENTION_HOURS),
        )
        session.add(req)
        session.add(AuditEvent(project_id=project_id, user_id=user_id, action="action_requested",
                               details={"action_id": rid, "kind": "create_issue", "run_id": run_id}))
        await session.commit()
    from app.notifications.service import notify

    await notify([user_id], kind="approval_needed", project_id=project_id, link=f"/projects/{project_id}/debug?run={run_id}",
                 title=f"Approval needed: file \"{draft['title']}\" in {target.name}?",
                 body="The investigation finished and is paused until a member approves or rejects the issue.")
    return req


async def set_run_status(run_id: str, status: str) -> None:
    async with SessionLocal() as session:
        await session.execute(update(DebugRun).where(DebugRun.id == run_id).values(status=status))
        await session.commit()


async def decide(*, project_id: str, action_id: str, user_id: str, approve: bool, edits: dict | None = None) -> ActionRequest:
    """Record a member's decision, once: a second click, or a second person, gets 409."""
    async with SessionLocal() as session:
        req = await session.scalar(select(ActionRequest).where(ActionRequest.id == action_id,
                                                               ActionRequest.project_id == project_id))
        if req is None:
            raise ActionError(404, "Request not found")
        if req.status != "pending":
            raise ActionError(409, f"This request was already {req.status}.")
        if req.expires_at <= datetime.now(timezone.utc):
            raise ActionError(409, "This request has expired.")
        payload = dict(req.payload)
        if approve and edits:
            payload.update({k: v for k, v in edits.items() if v is not None})
        # Only a still-pending row changes: two approvals at once can't both win.
        changed = await session.execute(
            update(ActionRequest).where(ActionRequest.id == action_id, ActionRequest.status == "pending")
            .values(status="approved" if approve else "rejected", decided_by=user_id,
                    decided_at=datetime.now(timezone.utc), payload=payload)
        )
        if changed.rowcount != 1:
            raise ActionError(409, "This request was just decided by someone else.")
        session.add(AuditEvent(project_id=project_id, user_id=user_id,
                               action="action_approved" if approve else "action_rejected",
                               details={"action_id": action_id, "kind": req.kind}))
        await session.commit()
        await session.refresh(req)
        return req


async def carry_out(action_id: str) -> dict:
    """Do what was approved (once), and say how it went. Safe to call again."""
    async with SessionLocal() as session:
        req = await session.get(ActionRequest, action_id)
    if req is None:
        return {"kind": "create_issue", "status": "failed", "detail": "The request no longer exists."}
    if req.status in ("done", "failed", "rejected", "expired"):
        return _outcome(req)
    if req.status != "approved":
        return _outcome(req)
    p = req.payload
    try:
        link = await issues.file_reviewed(
            project_id=req.project_id, user_id=req.decided_by, connector_id=p["connector_id"], title=p["title"],
            body=p["body"], labels=p.get("labels") or [], source_kind="debug_run", source_id=req.run_id, item=-1,
            jira_project=p.get("jira_project"), jira_issue_type=p.get("jira_issue_type"),
        )
        status, result = "done", {"key": link.key, "url": link.url, "provider": link.provider}
    except issues.FilingError as exc:
        # Already filed (a retry after filing but before this was recorded) counts as done.
        status = "done" if exc.status == 409 else "failed"
        result = {"detail": str(exc)}
    async with SessionLocal() as session:
        await session.execute(update(ActionRequest).where(ActionRequest.id == action_id)
                              .values(status=status, result=result))
        await session.commit()
        req = await session.get(ActionRequest, action_id)
    return _outcome(req)


def _outcome(req: ActionRequest) -> dict:
    return {"action_id": req.id, "kind": req.kind, "status": req.status, "result": req.result}


async def expire_stale() -> int:
    """Pending requests past their time expire, and their runs stop waiting (the hourly sweep)."""
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        stale = (await session.scalars(
            select(ActionRequest).where(ActionRequest.status == "pending", ActionRequest.expires_at <= now)
        )).all()
        for req in stale:
            req.status = "expired"
            await session.execute(update(DebugRun).where(DebugRun.id == req.run_id,
                                                         DebugRun.status == "awaiting_approval")
                                  .values(status="supported"))
        await session.commit()
    return len(stale)
