"""Tasks: someone asks, someone does it, and whoever asked signs it off.

    open ──start──► in_progress ──submit──► in_review ──approve──► done
      │                  ▲                      │
      │                  └──request_changes─────┘
      └── (any time, by whoever set it) complete · cancel · edit; reopen once done or cancelled

Who can do what (`allowed`):
- The assignee starts it, sends it for review with a note, asks for more time (a new date and
  why), and posts updates. They can't close it themselves unless they also set it.
- Whoever set it, and any admin, approve or send it back, decide on more time, edit, reassign,
  mark it done themselves, cancel or reopen it.
- Members can't assign work to admins, and viewers can't be given tasks.
- Who can see a task at all: its assignee, whoever set it, and admins. Everyone else gets 404,
  and live updates only reach those people.

Every step is kept as a TaskEvent (the task's history) and tells the people on the other side.
"""
import asyncio
from datetime import date, datetime, timezone

from sqlalchemy import func, or_, select

from app.db.models import Task, TaskEvent
from app.db.session import SessionLocal
from app.notifications.service import notify
from app.team.service import TeamError, people, publish, redact

ACTIVE = ("open", "in_progress", "in_review")
CLOSED = ("done", "cancelled")
PRIORITIES = ("low", "normal", "high")
# Actions on a task (POST …/tasks/{id}/actions) and whether each needs a note.
ACTIONS = {
    "start": False, "submit": False, "approve": False, "request_changes": True, "complete": False,
    "cancel": False, "reopen": False, "request_extension": True, "approve_extension": False,
    "decline_extension": False, "comment": True,
}


def can_assign(actor_role: str, assignee_role: str | None) -> str | None:
    """Why this person can't be given the task by this one, or None if they can."""
    if assignee_role is None:
        return "Assign it to someone in this project."
    if assignee_role == "viewer":
        return "Viewers can't be given tasks. Make them a member first."
    if assignee_role == "admin" and actor_role != "admin":
        return "Members can't assign tasks to an admin. Post an update on your own task, or ask in chat."
    return None


def can_view(task, user_id: str, role: str) -> bool:
    """A task is for the people on it: its assignee, whoever set it, and admins."""
    return role == "admin" or user_id in (task.assignee_id, task.created_by)


def visible(user_id: str, role: str):
    """The SQL side of can_view, for lists and search."""
    return None if role == "admin" else or_(Task.assignee_id == user_id, Task.created_by == user_id)


def allowed(task, user_id: str, role: str) -> list[str]:
    """What this person can do to this task right now. The UI shows exactly these."""
    if role not in ("member", "admin") or not can_view(task, user_id, role):
        return []
    manager = role == "admin" or task.created_by == user_id
    assignee = task.assignee_id == user_id
    can = ["comment"]
    if task.status in ACTIVE:
        if assignee and task.status == "open":
            can.append("start")
        if assignee and task.status in ("open", "in_progress") and not manager:
            can.append("submit")
            if not task.extension_due:
                can.append("request_extension")
        if manager:
            can += ["edit", "cancel"]
            can.append("approve" if task.status == "in_review" else "complete")
            if task.status == "in_review":
                can.append("request_changes")
            if task.extension_due:
                can += ["approve_extension", "decline_extension"]
    elif manager:
        can.append("reopen")
    return can


def task_out(t: Task, who: dict[str, dict], *, user_id: str | None = None, role: str | None = None) -> dict:
    def name(uid: str | None) -> str | None:
        return None if uid is None else who.get(uid, {}).get("name", "Former member")

    out = {
        "id": t.id, "title": t.title, "description": t.description, "priority": t.priority, "status": t.status,
        "assignee_id": t.assignee_id, "assignee": name(t.assignee_id),
        "created_by": t.created_by, "creator": name(t.created_by),
        "due_date": t.due_date.isoformat() if t.due_date else None,
        "extension": {"due_date": t.extension_due.isoformat(), "reason": t.extension_reason} if t.extension_due else None,
        "source_kind": t.source_kind, "source_id": t.source_id,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
        "done_at": t.done_at.isoformat() if t.done_at else None,
        "overdue": bool(t.due_date and t.status in ACTIVE and t.due_date < date.today()),
    }
    if user_id is not None and role is not None:
        out["can"] = allowed(t, user_id, role)
    return out


def _link(project_id: str, task_id: str) -> str:
    return f"/projects/{project_id}/team?task={task_id}"


async def _clean(text: str | None, limit: int) -> str | None:
    text = (text or "").strip()
    return (await asyncio.to_thread(redact, text))[:limit] if text else None


def _reviewers(t: Task, who: dict[str, dict], actor: str) -> list[str]:
    """Who signs it off: whoever set it (if they're still here and not the one doing it), else the admins."""
    if t.created_by and t.created_by in who and t.created_by != t.assignee_id:
        return [t.created_by] if t.created_by != actor else []
    return [uid for uid, p in who.items() if p["role"] == "admin" and uid != actor]


def audience(t: Task, who: dict[str, dict]) -> list[str]:
    """Who may see this task: the people on it and the project's admins."""
    return list(dict.fromkeys([u for u in (t.assignee_id, t.created_by) if u and u in who]
                              + [uid for uid, p in who.items() if p["role"] == "admin"]))


async def _broadcast(t: Task, who: dict[str, dict], also: str | None = None) -> None:
    """Live update only to the people who may see it (and, after a reassignment, the one taken off)."""
    people_ = audience(t, who)
    if also and also not in people_:
        people_.append(also)
    await publish(t.project_id, "task", task_out(t, who), people_)


async def create_task(project_id: str, created_by: str, *, title: str, assignee_id: str | None, due: date | None = None,
                      description: str | None = None, priority: str = "normal",
                      source_kind: str | None = None, source_id: str | None = None) -> dict:
    who = await people(project_id)
    actor_role = who.get(created_by, {}).get("role", "viewer")
    if actor_role not in ("member", "admin"):
        raise TeamError(403, "Only members and admins can create tasks.")
    assignee_id = assignee_id or created_by
    if why := can_assign(actor_role, who.get(assignee_id, {}).get("role")):
        raise TeamError(403 if "admin" in why else 422, why)
    title = (await _clean(title, 300)) or ""
    if len(title) < 3:
        raise TeamError(422, "Say what needs doing.")
    if due and due < date.today():
        raise TeamError(422, "The due date is in the past.")
    if priority not in PRIORITIES:
        priority = "normal"
    async with SessionLocal() as session:
        t = Task(project_id=project_id, title=title, description=await _clean(description, 4000), priority=priority,
                 assignee_id=assignee_id, created_by=created_by, due_date=due, source_kind=source_kind, source_id=source_id)
        session.add(t)
        await session.flush()
        session.add(TaskEvent(task_id=t.id, user_id=created_by, kind="created",
                              data={"assignee_id": assignee_id, "due_date": due.isoformat() if due else None}))
        await session.commit()
        await session.refresh(t)
    await _broadcast(t, who)
    if assignee_id != created_by:
        await notify([assignee_id], kind="task_assigned", project_id=project_id, link=_link(project_id, t.id),
                     title=f"{who[created_by]['name']} assigned you a task: {title}",
                     body=" · ".join(x for x in [f"Due {due.isoformat()}" if due else "", "High priority" if priority == "high" else "",
                                                 t.description or ""] if x) or None)
    return task_out(t, who, user_id=created_by, role=actor_role)


async def list_tasks(project_id: str, user_id: str, role: str, *, scope: str = "mine", closed: bool = False) -> dict:
    """Tasks for one view, plus how many are waiting on you (to do, and to review)."""
    review_filter = [or_(Task.status == "in_review", Task.extension_due.is_not(None)), Task.status.in_(ACTIVE)]
    if role != "admin":
        review_filter.append(Task.created_by == user_id)
    async with SessionLocal() as session:
        query = select(Task).where(Task.project_id == project_id)
        if (only := visible(user_id, role)) is not None:
            query = query.where(only)
        if scope == "mine":
            query = query.where(Task.assignee_id == user_id)
        elif scope == "review":
            query = query.where(*review_filter)
        elif scope == "created":
            query = query.where(Task.created_by == user_id)
        if scope != "review":
            query = query.where(Task.status.in_(CLOSED if closed else ACTIVE))
        order = Task.done_at.desc().nulls_last() if closed else Task.due_date.asc().nulls_last()
        rows = (await session.scalars(query.order_by(order, Task.created_at.desc()).limit(200))).all()
        mine = await session.scalar(select(func.count()).select_from(Task).where(
            Task.project_id == project_id, Task.assignee_id == user_id, Task.status.in_(("open", "in_progress"))))
        review = await session.scalar(select(func.count()).select_from(Task).where(
            Task.project_id == project_id, *review_filter))
    who = await people(project_id)
    rank = {"high": 0, "normal": 1, "low": 2}
    items = [task_out(t, who, user_id=user_id, role=role) for t in rows]
    if not closed:
        items.sort(key=lambda t: (t["status"] != "in_review" if scope == "review" else False, not t["overdue"],
                                  t["due_date"] or "9999", rank.get(t["priority"], 1)))
    return {"items": items, "counts": {"mine": mine or 0, "review": review or 0}}


async def get_task(project_id: str, task_id: str, user_id: str, role: str) -> dict:
    async with SessionLocal() as session:
        t = await session.scalar(select(Task).where(Task.id == task_id, Task.project_id == project_id))
        if t is None or not can_view(t, user_id, role):
            raise TeamError(404, "Task not found")
        events = (await session.scalars(select(TaskEvent).where(TaskEvent.task_id == t.id)
                                        .order_by(TaskEvent.created_at))).all()
    who = await people(project_id)
    out = task_out(t, who, user_id=user_id, role=role)
    out["events"] = [{"id": e.id, "user_id": e.user_id, "who": who.get(e.user_id or "", {}).get("name", "Former member")
                      if e.user_id else "DevLens", "kind": e.kind, "note": e.note, "data": e.data,
                      "created_at": e.created_at.isoformat() if e.created_at else None} for e in events]
    return out


async def _locked(session, project_id: str, task_id: str, user_id: str, role: str) -> Task:
    t = await session.scalar(select(Task).where(Task.id == task_id, Task.project_id == project_id).with_for_update())
    if t is None or not can_view(t, user_id, role):
        raise TeamError(404, "Task not found")
    return t


async def workload(project_id: str) -> dict[str, int]:
    """Open tasks per person: just the numbers, so anyone assigning work can spread it fairly."""
    async with SessionLocal() as session:
        rows = (await session.execute(select(Task.assignee_id, func.count()).where(
            Task.project_id == project_id, Task.assignee_id.is_not(None), Task.status.in_(ACTIVE))
            .group_by(Task.assignee_id))).all()
    return dict(rows)


async def edit_task(project_id: str, task_id: str, user_id: str, role: str, *, title: str | None = None,
                    description: str | None = None, priority: str | None = None, assignee_id: str | None = None,
                    due: date | None = None, clear_due: bool = False) -> dict:
    """Whoever set it, or an admin: change what, who, when, how urgent."""
    who = await people(project_id)
    notes: list[tuple[str, dict]] = []
    async with SessionLocal() as session:
        t = await _locked(session, project_id, task_id, user_id, role)
        if "edit" not in allowed(t, user_id, role):
            raise TeamError(403, "Only whoever set this task, or an admin, can change it.")
        previous_assignee = t.assignee_id
        if title is not None:
            title = await _clean(title, 300)
            if not title or len(title) < 3:
                raise TeamError(422, "Say what needs doing.")
            t.title = title
        if description is not None:
            t.description = await _clean(description, 4000)
        if priority in PRIORITIES:
            t.priority = priority
        if assignee_id and assignee_id != t.assignee_id:
            if why := can_assign(role, who.get(assignee_id, {}).get("role")):
                raise TeamError(403 if "admin" in why else 422, why)
            t.assignee_id = assignee_id
            t.status = "open" if t.status == "in_review" else t.status
            t.extension_due, t.extension_reason = None, None
            notes.append(("reassigned", {"from": previous_assignee, "to": assignee_id}))
        if due or clear_due:
            if due and due < date.today() and due != t.due_date:
                raise TeamError(422, "The due date is in the past.")
            if due != t.due_date:
                notes.append(("due_changed", {"from": t.due_date.isoformat() if t.due_date else None,
                                              "to": due.isoformat() if due else None}))
                t.due_date, t.reminded_on = due, None
        for kind, data in notes:
            session.add(TaskEvent(task_id=t.id, user_id=user_id, kind=kind, data=data))
        if not notes:
            session.add(TaskEvent(task_id=t.id, user_id=user_id, kind="edited"))
        t.updated_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(t)
    await _broadcast(t, who, also=previous_assignee)
    actor = who.get(user_id, {}).get("name", "Someone")
    for kind, data in notes:
        if kind == "reassigned" and data["to"] != user_id:
            await notify([data["to"]], kind="task_assigned", project_id=project_id, link=_link(project_id, t.id),
                         title=f"{actor} assigned you a task: {t.title}",
                         body=f"Due {t.due_date.isoformat()}" if t.due_date else None)
        if kind == "due_changed" and t.assignee_id and t.assignee_id != user_id:
            await notify([t.assignee_id], kind="task_update", project_id=project_id, link=_link(project_id, t.id),
                         title=f"{actor} changed the due date of: {t.title}",
                         body=f"Now due {data['to']}" if data["to"] else "No due date now")
    return task_out(t, who, user_id=user_id, role=role)


async def act(project_id: str, task_id: str, user_id: str, role: str, action: str, *,
              note: str | None = None, due: date | None = None) -> dict:
    """One step on a task, if this person may take it now (see `allowed`)."""
    if action not in ACTIONS:
        raise TeamError(422, "Unknown action")
    note = await _clean(note, 2000)
    if ACTIONS[action] and not note:
        raise TeamError(422, {"request_changes": "Say what needs changing.", "request_extension": "Say why you need more time.",
                              "comment": "Write an update first."}[action])
    who = await people(project_id)
    actor = who.get(user_id, {}).get("name", "Someone")
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        t = await _locked(session, project_id, task_id, user_id, role)
        if action not in allowed(t, user_id, role):
            raise TeamError(403 if t.status in ACTIVE else 409, _why_not(t, user_id, role, action))
        data = None
        if action == "start":
            t.status = "in_progress"
        elif action == "submit":
            t.status = "in_review"
        elif action in ("approve", "complete"):
            t.status, t.done_at = "done", now
            t.extension_due, t.extension_reason = None, None
        elif action == "request_changes":
            t.status = "in_progress"
        elif action == "cancel":
            t.status, t.done_at = "cancelled", now
            t.extension_due, t.extension_reason = None, None
        elif action == "reopen":
            t.status, t.done_at, t.reminded_on = "open", None, None
        elif action == "request_extension":
            if not due:
                raise TeamError(422, "Pick the date you need.")
            if due <= date.today() or (t.due_date and due <= t.due_date):
                raise TeamError(422, "Pick a date later than the current due date.")
            t.extension_due, t.extension_reason = due, note[:500]
            data = {"from": t.due_date.isoformat() if t.due_date else None, "to": due.isoformat()}
        elif action == "approve_extension":
            data = {"from": t.due_date.isoformat() if t.due_date else None, "to": t.extension_due.isoformat()}
            t.due_date, t.reminded_on = t.extension_due, None
            t.extension_due, t.extension_reason = None, None
        elif action == "decline_extension":
            data = {"asked": t.extension_due.isoformat()}
            t.extension_due, t.extension_reason = None, None
        session.add(TaskEvent(task_id=t.id, user_id=user_id, kind=action, note=note, data=data))
        t.updated_at = now
        await session.commit()
        await session.refresh(t)
    await _broadcast(t, who)
    await _tell(t, who, user_id, actor, action, note, data)
    return task_out(t, who, user_id=user_id, role=role)


def _why_not(t: Task, user_id: str, role: str, action: str) -> str:
    if role not in ("member", "admin"):
        return "Viewers can't change tasks."
    if t.status in CLOSED:
        return f"This task is already {t.status}."
    if action in ("approve", "request_changes", "approve_extension", "decline_extension", "complete", "cancel", "edit"):
        if action in ("approve", "request_changes") and t.status != "in_review":
            return "This task hasn't been sent for review."
        if action in ("approve_extension", "decline_extension") and not t.extension_due:
            return "Nobody has asked for more time on this task."
        return "Only whoever set this task, or an admin, can do that."
    if action in ("start", "submit", "request_extension"):
        if t.assignee_id != user_id:
            return "Only the person it's assigned to can do that."
        if action == "request_extension" and t.extension_due:
            return "You've already asked for more time. Wait for an answer."
        if t.status == "in_review":
            return "It's waiting for review."
        return "Not at this stage."
    return "You can't do that."


async def _tell(t: Task, who: dict[str, dict], user_id: str, actor: str, action: str, note: str | None, data) -> None:
    link = _link(t.project_id, t.id)
    to_assignee = [t.assignee_id] if t.assignee_id and t.assignee_id != user_id else []
    reviewers = _reviewers(t, who, user_id)
    message = {
        "submit": (reviewers, "task_review", f"{actor} finished a task and asked you to review it: {t.title}"),
        "approve": (to_assignee, "task_approved", f"{actor} approved your task: {t.title}"),
        "request_changes": (to_assignee, "task_changes", f"{actor} sent your task back: {t.title}"),
        "complete": (to_assignee, "task_done", f"{actor} marked your task done: {t.title}"),
        "cancel": (to_assignee, "task_update", f"{actor} cancelled your task: {t.title}"),
        "reopen": (to_assignee, "task_assigned", f"{actor} reopened your task: {t.title}"),
        "request_extension": (reviewers, "task_extension",
                              f"{actor} asked for more time, until {data and data.get('to')}: {t.title}"),
        "approve_extension": (to_assignee, "task_update", f"{actor} gave you until {data and data.get('to')}: {t.title}"),
        "decline_extension": (to_assignee, "task_update", f"{actor} couldn't give more time on: {t.title}"),
        # Updates go to the other people on the task: whoever set it and whoever does it.
        "comment": ([u for u in dict.fromkeys([t.created_by, t.assignee_id]) if u and u != user_id and u in who],
                    "task_update", f"{actor} posted an update on: {t.title}"),
    }.get(action)
    if message and message[0]:
        audience, kind, title = message
        await notify(audience, kind=kind, project_id=t.project_id, link=link, title=title, body=note)


async def remind_due() -> int:
    """Once a day: remind assignees of tasks due today or overdue (not ones waiting for review)."""
    today = date.today()
    async with SessionLocal() as session:
        due = (await session.scalars(select(Task).where(
            Task.status.in_(("open", "in_progress")), Task.assignee_id.is_not(None), Task.due_date.is_not(None),
            Task.due_date <= today, (Task.reminded_on.is_(None)) | (Task.reminded_on < today)))).all()
        for t in due:
            t.reminded_on = today
        await session.commit()
    for t in due:
        late = (today - t.due_date).days
        await notify([t.assignee_id], kind="task_due", project_id=t.project_id, link=_link(t.project_id, t.id),
                     title=("Due today: " if late == 0 else f"Overdue by {late} day{'s' if late != 1 else ''}: ") + t.title,
                     body="Need more time? Ask for it on the task.")
    return len(due)
