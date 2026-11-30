"""Your day, by email each morning: tasks due or overdue, reviews waiting, open incidents. Only
for people with notification emails and the daily digest on, only when there's something to
say, and once a day however many workers run."""
import logging
from datetime import date

from redis.exceptions import RedisError
from sqlalchemy import func, or_, select

from app.core.config import settings
from app.core.email import queue_email
from app.core.rate_limit import get_redis
from app.db.models import Incident, Project, ProjectMember, Task, User
from app.db.session import SessionLocal

logger = logging.getLogger("devlens")


def compose(name: str, due: list[tuple[str, str, date | None]], review: list[tuple[str, str]],
            incidents: list[tuple[str, int]], today: date) -> str | None:
    """The email's text, or None when there's nothing worth sending."""
    if not (due or review or incidents):
        return None
    lines = [f"Good morning{', ' + name if name else ''}. Here's your day in DevLens.", ""]
    if due:
        lines.append("Due or overdue:")
        for title, project, when in due:
            late = (today - when).days if when else 0
            lines.append(f"  - {title} ({project}) " + ("due today" if late == 0 else f"overdue by {late} day{'s' if late != 1 else ''}"))
        lines.append("")
    if review:
        lines.append("Waiting for your review:")
        lines += [f"  - {title} ({project})" for title, project in review]
        lines.append("")
    if incidents:
        lines.append("Open incidents:")
        lines += [f"  - {project}: {count}" for project, count in incidents]
        lines.append("")
    lines += [f"Open DevLens: {settings.FRONTEND_URL}", "", "Turn this off in Profile → Notifications."]
    return "\n".join(lines)


async def send_daily() -> int:
    today = date.today()
    sent = 0
    async with SessionLocal() as session:
        users = (await session.execute(select(User.id, User.email, User.display_name).where(
            User.email_notifications.is_(True), User.daily_digest.is_(True)))).all()
    for uid, email, display in users:
        try:
            if not await get_redis().set(f"devlens:daily:{uid}:{today}", "1", nx=True, ex=60 * 60 * 36):
                continue
        except RedisError:
            continue  # without the once-a-day guard, don't risk sending twice
        async with SessionLocal() as session:
            projects = dict((await session.execute(
                select(Project.id, Project.name).join(ProjectMember, ProjectMember.project_id == Project.id)
                .where(ProjectMember.user_id == uid))).all())
            if not projects:
                continue
            admin_of = list((await session.scalars(select(ProjectMember.project_id).where(
                ProjectMember.user_id == uid, ProjectMember.role == "admin"))).all())
            due = [(t.title, projects[t.project_id], t.due_date) for t in (await session.scalars(select(Task).where(
                Task.project_id.in_(projects), Task.assignee_id == uid, Task.status.in_(("open", "in_progress")),
                Task.due_date.is_not(None), Task.due_date <= today).order_by(Task.due_date).limit(10))).all()]
            review_scope = or_(Task.created_by == uid, Task.project_id.in_(admin_of)) if admin_of else Task.created_by == uid
            review = [(t.title, projects[t.project_id]) for t in (await session.scalars(select(Task).where(
                Task.project_id.in_(projects), review_scope, Task.status == "in_review",
                or_(Task.assignee_id.is_(None), Task.assignee_id != uid)).limit(10))).all()]
            incidents = [(projects[pid], n) for pid, n in (await session.execute(
                select(Incident.project_id, func.count()).where(Incident.project_id.in_(projects), Incident.status == "open")
                .group_by(Incident.project_id))).all()]
        body = compose((display or "").split(" ")[0], due, review, incidents, today)
        if body:
            await queue_email(email, f"DevLens: your day ({len(due)} due, {len(review)} to review)", body)
            sent += 1
    logger.info("Daily digest: %d emails", sent)
    return sent
