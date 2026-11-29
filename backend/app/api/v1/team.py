"""Team chat and tasks for a project. Viewers can read and write messages; members and admins
can confirm the agent's actions and manage tasks."""
import asyncio
import json
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.auth.dependencies import CurrentUser, get_current_user
from app.core.rate_limit import check_rate_limit, get_redis
from app.projects.service import require_project_access
from app.team import agent, service as team

router = APIRouter(prefix="/projects", tags=["team"])
KEEPALIVE_SECONDS = 20


def _err(exc: team.TeamError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


class ChannelIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    topic: str | None = Field(default=None, max_length=300)


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=team.MAX_BODY)
    # User ids, and "devlens" to ask the agent.
    mentions: list[str] = Field(default_factory=list, max_length=20)
    reply_to: str | None = Field(default=None, max_length=36)


class ActionIn(BaseModel):
    confirm: bool


class TaskIn(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    assignee_id: str | None = Field(default=None, max_length=36)
    due_date: date | None = None
    source_kind: str | None = Field(default=None, pattern="^(team_message|incident|fix|debug_run)$")
    source_id: str | None = Field(default=None, max_length=36)


class TaskPatch(BaseModel):
    status: str | None = Field(default=None, pattern="^(open|done)$")
    assignee_id: str | None = Field(default=None, max_length=36)
    due_date: date | None = None
    clear_due: bool = False


@router.get("/{project_id}/team/members")
async def team_members(project_id: str, user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    """For the @mention picker: teammates, plus DevLens."""
    await require_project_access(user_id=user.id, project_id=project_id)
    names = await team.member_names(project_id)
    people = [{"id": uid, "name": name} for uid, name in sorted(names.items(), key=lambda kv: kv[1].lower())]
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
                        user: CurrentUser = Depends(get_current_user)) -> list[dict]:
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
        return await team.post(project_id, channel_id, user.id, body.body, mentions=body.mentions, reply_to=body.reply_to)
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
async def list_tasks(project_id: str, mine: bool = False, done: bool = False,
                     user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    await require_project_access(user_id=user.id, project_id=project_id)
    return await team.tasks(project_id, assignee_id=user.id if mine else None, include_done=done)


@router.post("/{project_id}/tasks", status_code=201)
async def create_task(project_id: str, body: TaskIn, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    try:
        return await team.create_task(project_id, user.id, title=body.title, assignee_id=body.assignee_id,
                                      due=body.due_date, source_kind=body.source_kind, source_id=body.source_id)
    except team.TeamError as exc:
        raise _err(exc)


@router.patch("/{project_id}/tasks/{task_id}")
async def update_task(project_id: str, task_id: str, body: TaskPatch, user: CurrentUser = Depends(get_current_user)) -> dict:
    await require_project_access(user_id=user.id, project_id=project_id, min_role="member")
    try:
        return await team.set_task(project_id, task_id, user.id, status=body.status, assignee_id=body.assignee_id,
                                   due=body.due_date, clear_due=body.clear_due)
    except team.TeamError as exc:
        raise _err(exc)


@router.get("/{project_id}/team/stream")
async def team_stream(project_id: str, user: CurrentUser = Depends(get_current_user)) -> StreamingResponse:
    """Live team chat: message, message_updated, channel and task events."""
    await require_project_access(user_id=user.id, project_id=project_id)

    async def events():
        pubsub = get_redis().pubsub()
        await pubsub.subscribe(team.live_channel(project_id))
        try:
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=KEEPALIVE_SECONDS)
                if message is None:
                    yield ": keep-alive\n\n"
                    continue
                raw = message["data"].decode() if isinstance(message["data"], bytes) else message["data"]
                item = json.loads(raw)
                yield f"event: {item['event']}\ndata: {json.dumps(item['data'])}\n\n"
                await asyncio.sleep(0)
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
