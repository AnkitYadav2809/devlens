"""The admin console: who did what, across every project you administer."""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from app.auth.dependencies import CurrentUser, get_current_user
from app.db.models import AuditEvent, Project, ProjectMember, User
from app.db.session import SessionLocal

router = APIRouter(tags=["activity"])


@router.get("/activity")
async def activity(project_id: str | None = Query(default=None, max_length=36),
                   action: str | None = Query(default=None, max_length=64),
                   before: datetime | None = None, limit: int = Query(default=50, ge=1, le=200),
                   user: CurrentUser = Depends(get_current_user)) -> dict:
    """{items, actions, projects}: newest first; pass the last item's created_at as `before` for more."""
    async with SessionLocal() as session:
        projects = dict((await session.execute(
            select(Project.id, Project.name).join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.user_id == user.id, ProjectMember.role == "admin"))).all())
        if project_id and project_id not in projects:
            raise HTTPException(status_code=404, detail="Project not found")
        if not projects:
            return {"items": [], "actions": [], "projects": []}
        scope = [project_id] if project_id else list(projects)
        query = select(AuditEvent).where(AuditEvent.project_id.in_(scope))
        if action:
            query = query.where(AuditEvent.action == action)
        if before:
            query = query.where(AuditEvent.created_at < before)
        rows = (await session.scalars(query.order_by(AuditEvent.created_at.desc()).limit(limit + 1))).all()
        more = len(rows) > limit
        rows = rows[:limit]
        who = {r.user_id for r in rows}
        people = {uid: name or email for uid, name, email in (await session.execute(
            select(User.id, User.display_name, User.email).where(User.id.in_(who)))).all()} if who else {}
        actions = sorted(set((await session.scalars(
            select(AuditEvent.action).where(AuditEvent.project_id.in_(list(projects))).distinct())).all()))
    return {
        "items": [{"id": r.id, "project_id": r.project_id, "project": projects.get(r.project_id, ""),
                   "user_id": r.user_id, "who": people.get(r.user_id, "Someone"), "action": r.action,
                   "details": r.details or {}, "created_at": r.created_at.isoformat()} for r in rows],
        "more": more,
        "actions": actions,
        "projects": [{"id": pid, "name": name} for pid, name in sorted(projects.items(), key=lambda kv: kv[1].lower())],
    }
