"""Team chat and tasks for a project. Everyone in the project can read and write messages and
share files; members and admins confirm the agent's actions and work on tasks."""
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field

from app.auth.dependencies import CurrentUser, get_current_user
from app.core.rate_limit import check_rate_limit
from app.projects.service import require_project_access
from app.team import agent, service as team, tasks

router = APIRouter(prefix="/projects", tags=["team"])


def _err(exc: team.TeamError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


class ChannelIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    topic: str | None = Field(default=None, max_length=300)


class MessageIn(BaseModel):
    body: str = Field(default="", max_length=team.MAX_BODY)
    # User ids, and "devlens" to ask the agent.
    mentions: list[str] = Field(default_factory=list, max_length=20)
    reply_to: str | None = Field(default=None, max_length=36)
    attachment_ids: list[str] = Field(default_factory=list, max_length=team.MAX_FILES)
    # Reply in this message's thread.
    thread_id: str | None = Field(default=None, max_length=36)


class DmIn(BaseModel):
    user_id: str = Field(max_length=36)


class TypingIn(BaseModel):
    thread_id: str | None = Field(default=None, max_length=36)


class MessageEdit(BaseModel):
    body: str = Field(max_length=team.MAX_BODY)


class ReactionIn(BaseModel):
    emoji: str = Field(min_length=1, max_length=8)


class ActionIn(BaseModel):
    confirm: bool


class TaskIn(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    description: str | None = Field(default=None, max_length=4000)
    # Empty: it's for you.
    assignee_id: str | None = Field(default=None, max_length=36)
    due_date: date | None = None
    priority: str = Field(default="normal", pattern="^(low|normal|high)$")
    source_kind: str | None = Field(default=None, pattern="^(team_message|incident|fix|debug_run)$")
    source_id: str | None = Field(default=None, max_length=36)


class TaskPatch(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=4000)
    priority: str | None = Field(default=None, pattern="^(low|normal|high)$")
    assignee_id: str | None = Field(default=None, max_length=36)
    due_date: date | None = None
    clear_due: bool = False


class TaskActionIn(BaseModel):
    action: str = Field(pattern="^(" + "|".join(tasks.ACTIONS) + ")$")
    note: str | None = Field(default=None, max_length=2000)
    # For request_extension: the date asked for.
    due_date: date | None = None


@router.get("/{project_id}/team/members")
async def team_members(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    """Teammates (with their email and role, for the people in this project only), plus DevLens."""
    await require_project_access(user_id=user.id, project_id=project_id)
    who = await team.people(project_id)
    people = [{"id": uid, **p} for uid, p in sorted(who.items(), key=lambda kv: kv[1]["name"].lower())]
    return [{"id": team.AGENT, "name": "devlens", "agent": True}, *people]


@router.get("/{project_id}/team/channels")
async def list_channels(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    await require_project_access(user_id=user.id, project_id=project_id)
    return await team.channels(project_id, user.id)


@router.post("/{project_id}/team/channels", status_code=201)
async def create_channel(project_id: str, body: ChannelIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    try:
        return await team.create_channel(project_id, user.id, body.name, body.topic)
    except team.TeamError as exc:
        raise _err(exc)


@router.get("/{project_id}/team/channels/{channel_id}/messages")
async def list_messages(project_id: str, channel_id: str, before: str | None = Query(default=None, max_length=36),
                        user: CurrentUser = Depends(get_current_user)) -> dict:
    """{items: oldest first, more: whether there are older ones (pass before=<oldest id>)}."""
    await require_project_access(user_id=user.id, project_id=project_id)
    try:
        return await team.messages(project_id, channel_id, user.id, before=before)
    except team.TeamError as exc:
        raise _err(exc)


@router.post("/{project_id}/team/channels/{channel_id}/messages", status_code=201)
async def post_message(project_id: str, channel_id: str, body: MessageIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"team:{user.id}", limit=60)
    if team.AGENT in body.mentions:
        await check_rate_limit(f"team-agent:{user.id}", limit=10)
    try:
        return await team.post(project_id, channel_id, user.id, body.body, mentions=body.mentions,
                               reply_to=body.reply_to, attachment_ids=body.attachment_ids, thread_id=body.thread_id)
    except team.TeamError as exc:
        raise _err(exc)


@router.post("/{project_id}/team/channels/{channel_id}/attachments", status_code=201)
async def upload_attachment(project_id: str, channel_id: str, file: UploadFile = File(...),
                            user: CurrentUser = Depends(get_current_user)) -> dict:
    """Upload a file to send with your next message (up to 10 MB). Text files lose their secrets."""
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"team-file:{user.id}", limit=30)
    # One byte past the limit, so an oversized file is refused without reading it all.
    data = await file.read(team.MAX_FILE_BYTES + 1)
    try:
        return await team.upload(project_id, channel_id, user.id, file.filename, data)
    except team.TeamError as exc:
        raise _err(exc)


@router.get("/{project_id}/team/attachments/{attachment_id}")
async def download_attachment(project_id: str, attachment_id: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    await require_project_access(user_id=user.id, project_id=project_id)
    try:
        a = await team.download(project_id, attachment_id, user.id)
    except team.TeamError as exc:
        raise _err(exc)
    inline = a.content_type.startswith("image/")
    return Response(content=a.data, media_type=a.content_type, headers={
        "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(a.filename)}",
        "X-Content-Type-Options": "nosniff",
        # Even if it were opened directly, it can't run anything.
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox",
        "Cache-Control": "private, max-age=3600",
    })


@router.patch("/{project_id}/team/messages/{message_id}")
async def edit_message(project_id: str, message_id: str, body: MessageEdit, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id)
    try:
        return await team.edit_message(project_id, message_id, user.id, body.body)
    except team.TeamError as exc:
        raise _err(exc)


@router.delete("/{project_id}/team/messages/{message_id}")
async def delete_message(project_id: str, message_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    role = await require_project_access(user_id=user.id, project_id=project_id)
    try:
        return await team.delete_message(project_id, message_id, user.id, admin=role == "admin")
    except team.TeamError as exc:
        raise _err(exc)


@router.post("/{project_id}/team/messages/{message_id}/reactions")
async def react(project_id: str, message_id: str, body: ReactionIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Toggle your reaction."""
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"team-react:{user.id}", limit=120)
    try:
        return await team.react(project_id, message_id, user.id, body.emoji)
    except team.TeamError as exc:
        raise _err(exc)


@router.post("/{project_id}/team/channels/{channel_id}/read", status_code=204)
async def read_channel(project_id: str, channel_id: str, user: CurrentUser = Depends(get_current_user)) -> None:
    await require_project_access(user_id=user.id, project_id=project_id)
    try:
        await team.mark_read(project_id, channel_id, user.id)
    except team.TeamError as exc:
        raise _err(exc)


@router.post("/{project_id}/team/messages/{message_id}/action")
async def decide_action(project_id: str, message_id: str, body: ActionIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Confirm or cancel what the agent proposed. Nothing changes until a member confirms."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    try:
        return await agent.carry_out(project_id, message_id, user.id, body.confirm)
    except team.TeamError as exc:
        raise _err(exc)


@router.get("/{project_id}/tasks")
async def list_tasks(project_id: str, scope: str = Query(default="mine", pattern="^(mine|review|created|all)$"),
                     closed: bool = False, user: CurrentUser = Depends(get_current_user)) -> dict:
    """{items (each with `can`: what you may do to it), counts: {mine, review}}."""
    role = await require_project_access(user_id=user.id, project_id=project_id)
    return await tasks.list_tasks(project_id, user.id, role, scope=scope, closed=closed)


@router.post("/{project_id}/tasks", status_code=201)
async def create_task(project_id: str, body: TaskIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    try:
        return await tasks.create_task(project_id, user.id, title=body.title, description=body.description,
                                       assignee_id=body.assignee_id, due=body.due_date, priority=body.priority,
                                       source_kind=body.source_kind, source_id=body.source_id)
    except team.TeamError as exc:
        raise _err(exc)


@router.get("/{project_id}/tasks/{task_id}")
async def get_task(project_id: str, task_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    """The task, what you may do to it, and its history."""
    role = await require_project_access(user_id=user.id, project_id=project_id)
    try:
        return await tasks.get_task(project_id, task_id, user.id, role)
    except team.TeamError as exc:
        raise _err(exc)


@router.patch("/{project_id}/tasks/{task_id}")
async def update_task(project_id: str, task_id: str, body: TaskPatch, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Whoever set the task, or an admin: change it. Status changes go through /actions."""
    role = await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    try:
        return await tasks.edit_task(project_id, task_id, user.id, role, title=body.title, description=body.description,
                                     priority=body.priority, assignee_id=body.assignee_id, due=body.due_date,
                                     clear_due=body.clear_due)
    except team.TeamError as exc:
        raise _err(exc)


@router.post("/{project_id}/tasks/{task_id}/actions")
async def task_action(project_id: str, task_id: str, body: TaskActionIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    """Start, send for review, approve, send back, ask for more time, post an update…"""
    role = await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    await check_rate_limit(f"task:{user.id}", limit=60)
    try:
        return await tasks.act(project_id, task_id, user.id, role, body.action, note=body.note, due=body.due_date)
    except team.TeamError as exc:
        raise _err(exc)


@router.get("/{project_id}/team/messages/{message_id}/thread")
async def get_thread(project_id: str, message_id: str, user: CurrentUser = Depends(get_current_user)) -> dict:
    """{root, items}: the message that started the thread and its replies."""
    await require_project_access(user_id=user.id, project_id=project_id)
    try:
        return await team.thread(project_id, message_id, user.id)
    except team.TeamError as exc:
        raise _err(exc)


@router.post("/{project_id}/team/dm")
async def open_dm(project_id: str, body: DmIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    """The direct message with a teammate (started if new). Only the two of you can see it."""
    await require_project_access(user_id=user.id, project_id=project_id)
    try:
        return await team.open_dm(project_id, user.id, body.user_id)
    except team.TeamError as exc:
        raise _err(exc)


@router.post("/{project_id}/team/channels/{channel_id}/typing", status_code=204)
async def typing(project_id: str, channel_id: str, body: TypingIn, user: CurrentUser = Depends(get_current_user)) -> None:
    await require_project_access(user_id=user.id, project_id=project_id)
    await check_rate_limit(f"typing:{user.id}", limit=40)
    try:
        await team.typing(project_id, channel_id, user.id, body.thread_id)
    except team.TeamError as exc:
        raise _err(exc)


@router.get("/{project_id}/team/presence")
async def presence(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[str]:
    """Who has DevLens open on this project right now."""
    await require_project_access(user_id=user.id, project_id=project_id)
    return await team.online(project_id)


@router.get("/{project_id}/tasks-load")
async def task_load(project_id: str, user: CurrentUser = Depends(get_current_user)) -> dict[str, int]:
    """Open tasks per person, as numbers only (no titles): for spreading work fairly."""
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    return await tasks.workload(project_id)
