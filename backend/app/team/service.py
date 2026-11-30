"""Team chat: channels, messages (replies, edits, deletes, reactions, files) and mentions.

Privacy: team chat is teammates talking to each other, so their names, emails and phone numbers
stay readable. Secrets (tokens, keys, passwords, connection strings) are still redacted before a
message or text file is stored. Whenever the DevLens agent reads the chat it gets a fully redacted
copy with people as M1, M2… (app/team/agent.py), so names and contact details never reach a
model, and it never reads attached files.

Live: every change is published on the project's Redis channel; open Team tabs follow it (SSE).
Tasks live in app/team/tasks.py.
"""
import asyncio
import json
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from redis.exceptions import RedisError
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.core import jobs
from app.core.rate_limit import get_redis
from app.db.models import ProjectMember, TeamAttachment, TeamChannel, TeamMessage, TeamRead, User
from app.db.session import SessionLocal
from app.notifications.service import notify
from app.privacy.service import sanitize

logger = logging.getLogger("devlens")

AGENT = "devlens"
MAX_BODY = 8000
MAX_FILES = 5
MAX_FILE_BYTES = 10 * 1024 * 1024
UNATTACHED_TTL = timedelta(days=1)
REACTIONS = ("👍", "✅", "👀", "🎉", "❤️", "😄")
_CHANNEL_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")
_TEXT_EXTENSIONS = {
    "txt", "log", "md", "csv", "tsv", "json", "jsonl", "yaml", "yml", "toml", "ini", "cfg", "conf", "xml", "html",
    "css", "py", "js", "jsx", "ts", "tsx", "java", "kt", "go", "rb", "rs", "php", "c", "h", "cpp", "cs", "swift",
    "sql", "sh", "bash", "ps1", "dockerfile", "tf", "gradle", "properties", "diff", "patch", "trace",
}
# Shown inline; everything else downloads. SVG isn't here: it can carry scripts.
_IMAGES = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF87a": "image/gif", b"GIF89a": "image/gif"}


class TeamError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def redact(text: str) -> str:
    """Secrets out; teammates' names, emails and phone numbers stay (only teammates see them)."""
    return sanitize(text, detect_pii=False).text


def live_channel(project_id: str) -> str:
    return f"devlens:team:{project_id}"


async def publish(project_id: str, event: str, data: dict) -> None:
    try:
        await get_redis().publish(live_channel(project_id), json.dumps({"event": event, "data": data}, default=str))
    except RedisError:
        pass  # open tabs reload when their stream reconnects


async def people(project_id: str) -> dict[str, dict]:
    """user_id → {name, email, role} for everyone in the project. For teammates' eyes only."""
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(User.id, User.display_name, User.email, ProjectMember.role)
            .join(ProjectMember, ProjectMember.user_id == User.id).where(ProjectMember.project_id == project_id))).all()
    return {uid: {"name": name or email.split("@")[0], "email": email, "role": role} for uid, name, email, role in rows}


async def member_names(project_id: str) -> dict[str, str]:
    """user_id → how teammates see them (display name, else the part of the email before @)."""
    return {uid: p["name"] for uid, p in (await people(project_id)).items()}


def _snippet(text: str, limit: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def message_out(m: TeamMessage, names: dict[str, str] | None = None, files: list[dict] | None = None,
                reply: TeamMessage | None = None) -> dict:
    names = names or {}
    deleted = m.deleted_at is not None
    author = "DevLens" if m.user_id is None else names.get(m.user_id, "Former member")
    return {
        "id": m.id, "channel_id": m.channel_id, "user_id": m.user_id, "author": author,
        "body": "" if deleted else m.body, "mentions": m.mentions or [], "action": None if deleted else m.action,
        "reply_to": m.reply_to,
        "reply": None if reply is None else {
            "id": reply.id, "author": "DevLens" if reply.user_id is None else names.get(reply.user_id, "Former member"),
            "body": "Message deleted" if reply.deleted_at else _snippet(reply.body) or "Shared a file"},
        "attachments": [] if deleted else (files or []),
        "reactions": {} if deleted else {k: v for k, v in (m.reactions or {}).items() if v},
        "deleted": deleted,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "edited_at": m.edited_at.isoformat() if m.edited_at and not deleted else None,
    }


async def _render(session, project_id: str, rows: list[TeamMessage]) -> list[dict]:
    """Messages with their files and the messages they reply to, ready to send."""
    if not rows:
        return []
    ids = [m.id for m in rows]
    files: dict[str, list[dict]] = {}
    for a in (await session.execute(
            select(TeamAttachment.id, TeamAttachment.message_id, TeamAttachment.filename, TeamAttachment.content_type,
                   TeamAttachment.size).where(TeamAttachment.message_id.in_(ids))
            .order_by(TeamAttachment.created_at))).all():
        files.setdefault(a.message_id, []).append(
            {"id": a.id, "filename": a.filename, "content_type": a.content_type, "size": a.size})
    reply_ids = {m.reply_to for m in rows if m.reply_to}
    replies = {r.id: r for r in (await session.scalars(
        select(TeamMessage).where(TeamMessage.id.in_(reply_ids)))).all()} if reply_ids else {}
    names = await member_names(project_id)
    return [message_out(m, names, files.get(m.id), replies.get(m.reply_to or "")) for m in rows]


async def ensure_general(project_id: str) -> None:
    async with SessionLocal() as session:
        if not await session.scalar(select(TeamChannel.id).where(TeamChannel.project_id == project_id)):
            session.add(TeamChannel(project_id=project_id, name="general", topic="Everything about this project"))
            try:
                await session.commit()
            except Exception:
                await session.rollback()  # created by someone else at the same moment


async def channels(project_id: str, user_id: str) -> list[dict]:
    await ensure_general(project_id)
    async with SessionLocal() as session:
        rows = (await session.scalars(select(TeamChannel).where(TeamChannel.project_id == project_id)
                                      .order_by(TeamChannel.created_at))).all()
        reads = dict((await session.execute(select(TeamRead.channel_id, TeamRead.last_read_at)
                                            .where(TeamRead.user_id == user_id))).all())
        out = []
        for c in rows:
            since = reads.get(c.id)
            unread = await session.scalar(select(func.count()).select_from(TeamMessage).where(
                TeamMessage.channel_id == c.id, TeamMessage.deleted_at.is_(None),
                (TeamMessage.user_id.is_(None)) | (TeamMessage.user_id != user_id),
                *([TeamMessage.created_at > since] if since else [])))
            out.append({"id": c.id, "name": c.name, "topic": c.topic, "unread": unread or 0,
                        "last_read_at": since.isoformat() if since else None})
    return out


async def create_channel(project_id: str, user_id: str, name: str, topic: str | None) -> dict:
    name = name.strip().lower().lstrip("#").replace(" ", "-")
    if not _CHANNEL_NAME.match(name):
        raise TeamError(422, "Channel names are 2–41 lowercase letters, digits, - or _.")
    async with SessionLocal() as session:
        if await session.scalar(select(TeamChannel.id).where(TeamChannel.project_id == project_id, TeamChannel.name == name)):
            raise TeamError(409, f"#{name} already exists.")
        c = TeamChannel(project_id=project_id, name=name, topic=redact(topic)[:300] if topic else None, created_by=user_id)
        session.add(c)
        await session.commit()
        await session.refresh(c)
    data = {"id": c.id, "name": c.name, "topic": c.topic, "unread": 0, "last_read_at": None}
    await publish(project_id, "channel", data)
    return data


async def _channel(session, project_id: str, channel_id: str) -> TeamChannel:
    c = await session.scalar(select(TeamChannel).where(TeamChannel.id == channel_id, TeamChannel.project_id == project_id))
    if c is None:
        raise TeamError(404, "Channel not found")
    return c


async def _message(session, project_id: str, message_id: str, *, lock: bool = False) -> TeamMessage:
    query = select(TeamMessage).where(TeamMessage.id == message_id, TeamMessage.project_id == project_id)
    m = await session.scalar(query.with_for_update() if lock else query)
    if m is None:
        raise TeamError(404, "Message not found")
    return m


async def messages(project_id: str, channel_id: str, user_id: str, *, before: str | None = None, limit: int = 50) -> dict:
    """A page of messages, oldest first, and whether there are older ones."""
    async with SessionLocal() as session:
        await _channel(session, project_id, channel_id)
        query = select(TeamMessage).where(TeamMessage.channel_id == channel_id)
        if before:
            pivot = await session.scalar(select(TeamMessage.created_at).where(TeamMessage.id == before))
            if pivot:
                query = query.where(TeamMessage.created_at < pivot)
        rows = list((await session.scalars(query.order_by(TeamMessage.created_at.desc()).limit(limit + 1))).all())
        more = len(rows) > limit
        rows = rows[:limit][::-1]
        if not before:
            await _mark_read(session, user_id, channel_id)
            await session.commit()
        return {"items": await _render(session, project_id, rows), "more": more}


async def _mark_read(session, user_id: str, channel_id: str) -> None:
    now = datetime.now(timezone.utc)
    await session.execute(insert(TeamRead).values(user_id=user_id, channel_id=channel_id, last_read_at=now)
                          .on_conflict_do_update(index_elements=["user_id", "channel_id"], set_={"last_read_at": now}))


async def mark_read(project_id: str, channel_id: str, user_id: str) -> None:
    async with SessionLocal() as session:
        await _channel(session, project_id, channel_id)
        await _mark_read(session, user_id, channel_id)
        await session.commit()


async def post(project_id: str, channel_id: str, user_id: str | None, body: str, *, mentions: list[str] | None = None,
               reply_to: str | None = None, action: dict | None = None, attachment_ids: list[str] | None = None) -> dict:
    """Store and broadcast a message; notify the people mentioned; call the agent if it's mentioned."""
    body = (body or "").strip()
    attachment_ids = list(dict.fromkeys(attachment_ids or []))
    if not body and not action and not attachment_ids:
        raise TeamError(422, "Write something or attach a file first.")
    if len(body) > MAX_BODY:
        raise TeamError(422, f"Messages are at most {MAX_BODY:,} characters.")
    if len(attachment_ids) > MAX_FILES:
        raise TeamError(422, f"Attach at most {MAX_FILES} files to a message.")
    names = await member_names(project_id)
    mentioned = [m for m in dict.fromkeys(mentions or []) if m == AGENT or m in names]
    async with SessionLocal() as session:
        channel = await _channel(session, project_id, channel_id)
        if reply_to and not await session.scalar(select(TeamMessage.id).where(
                TeamMessage.id == reply_to, TeamMessage.channel_id == channel_id)):
            reply_to = None
        msg = TeamMessage(channel_id=channel_id, project_id=project_id, user_id=user_id,
                          body=await asyncio.to_thread(redact, body) if body else "", mentions=mentioned,
                          reply_to=reply_to, action=action)
        session.add(msg)
        await session.flush()
        if attachment_ids:
            # Only your own uploads, to this channel, not already sent with another message.
            claimed = await session.execute(
                update(TeamAttachment).where(
                    TeamAttachment.id.in_(attachment_ids), TeamAttachment.channel_id == channel_id,
                    TeamAttachment.user_id == user_id, TeamAttachment.message_id.is_(None))
                .values(message_id=msg.id))
            if claimed.rowcount != len(attachment_ids):
                await session.rollback()
                raise TeamError(422, "A file is no longer available. Attach it again.")
        if user_id:
            await _mark_read(session, user_id, channel_id)
        await session.commit()
        await session.refresh(msg)
        [data] = await _render(session, project_id, [msg])
    await publish(project_id, "message", data)
    audience = [m for m in mentioned if m != AGENT and m != user_id]
    if audience and user_id:
        await notify(audience, kind="mention", project_id=project_id, link=f"/projects/{project_id}/team?channel={channel_id}",
                     title=f"{names.get(user_id, 'Someone')} mentioned you in #{channel.name}",
                     body=_snippet(msg.body, 300) or "Shared a file")
    if AGENT in mentioned and user_id:
        await jobs.enqueue("team_agent", msg.id, job_id=f"team-agent:{msg.id}")
    return data


async def edit_message(project_id: str, message_id: str, user_id: str, body: str) -> dict:
    body = (body or "").strip()
    if len(body) > MAX_BODY:
        raise TeamError(422, f"Messages are at most {MAX_BODY:,} characters.")
    async with SessionLocal() as session:
        msg = await _message(session, project_id, message_id, lock=True)
        if msg.user_id != user_id:
            raise TeamError(403, "You can only edit your own messages.")
        if msg.deleted_at:
            raise TeamError(409, "This message was deleted.")
        has_files = await session.scalar(select(TeamAttachment.id).where(TeamAttachment.message_id == msg.id).limit(1))
        if not body and not has_files:
            raise TeamError(422, "A message can't be empty. Delete it instead.")
        msg.body = await asyncio.to_thread(redact, body) if body else ""
        msg.edited_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(msg)
        [data] = await _render(session, project_id, [msg])
    await publish(project_id, "message_updated", data)
    return data


async def delete_message(project_id: str, message_id: str, user_id: str, *, admin: bool) -> dict:
    """Your own messages, or anyone's if you're an admin. Its text and files are removed."""
    async with SessionLocal() as session:
        msg = await _message(session, project_id, message_id, lock=True)
        if msg.user_id != user_id and not admin:
            raise TeamError(403, "You can only delete your own messages.")
        if msg.action and msg.action.get("status") in ("pending", "running"):
            raise TeamError(409, "Confirm or cancel the proposed action first.")
        if not msg.deleted_at:
            msg.deleted_at = datetime.now(timezone.utc)
            msg.body, msg.reactions = "", {}
            await session.execute(delete(TeamAttachment).where(TeamAttachment.message_id == msg.id))
            await session.commit()
            await session.refresh(msg)
        [data] = await _render(session, project_id, [msg])
    await publish(project_id, "message_updated", data)
    return data


async def react(project_id: str, message_id: str, user_id: str, emoji: str) -> dict:
    """Add your reaction, or take it back if it's there."""
    if emoji not in REACTIONS:
        raise TeamError(422, "Pick one of the reactions offered.")
    async with SessionLocal() as session:
        msg = await _message(session, project_id, message_id, lock=True)
        if msg.deleted_at:
            raise TeamError(409, "This message was deleted.")
        reactions = {k: list(v) for k, v in (msg.reactions or {}).items()}
        who = reactions.setdefault(emoji, [])
        if user_id in who:
            who.remove(user_id)
        else:
            who.append(user_id)
        msg.reactions = {k: v for k, v in reactions.items() if v}
        await session.commit()
        await session.refresh(msg)
        [data] = await _render(session, project_id, [msg])
    await publish(project_id, "message_updated", data)
    return data


# --- Files ---------------------------------------------------------------------------------

def clean_filename(name: str | None) -> str:
    name = (name or "file").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in unicodedata.normalize("NFC", name) if unicodedata.category(ch)[0] != "C").strip(" .")
    return (name or "file")[-200:]


def _extension(filename: str) -> str:
    lower = filename.lower()
    if lower == "dockerfile":
        return "dockerfile"
    return lower.rsplit(".", 1)[-1] if "." in lower else ""


def classify(filename: str, data: bytes) -> tuple[str, bool]:
    """(content type to serve it as, whether it's text). Decided from the bytes, not the browser's say-so."""
    for magic, kind in _IMAGES.items():
        if data.startswith(magic):
            return kind, False
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", False
    if data.startswith(b"%PDF-"):
        return "application/pdf", False
    if _extension(filename) in _TEXT_EXTENSIONS and b"\x00" not in data[:8192]:
        try:
            data.decode("utf-8")
            return "text/plain; charset=utf-8", True
        except UnicodeDecodeError:
            pass
    return "application/octet-stream", False


async def upload(project_id: str, channel_id: str, user_id: str, filename: str | None, data: bytes) -> dict:
    if not data:
        raise TeamError(422, "That file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise TeamError(413, f"Files are at most {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    name = clean_filename(filename)
    content_type, is_text = classify(name, data)
    if is_text:
        # Logs and configs are where secrets hide: redact those before the file is kept.
        data = (await asyncio.to_thread(redact, data.decode("utf-8"))).encode("utf-8")
    async with SessionLocal() as session:
        await _channel(session, project_id, channel_id)
        a = TeamAttachment(project_id=project_id, channel_id=channel_id, user_id=user_id, filename=name,
                           content_type=content_type, size=len(data), data=data)
        session.add(a)
        await session.commit()
        return {"id": a.id, "filename": a.filename, "content_type": a.content_type, "size": a.size}


async def download(project_id: str, attachment_id: str, user_id: str) -> TeamAttachment:
    async with SessionLocal() as session:
        a = await session.scalar(
            select(TeamAttachment).where(TeamAttachment.id == attachment_id, TeamAttachment.project_id == project_id))
        # Not yet sent: only the uploader can see it.
        if a is None or (a.message_id is None and a.user_id != user_id):
            raise TeamError(404, "File not found")
        await session.refresh(a, ["data"])
        return a


async def purge_unattached() -> int:
    """Uploads never sent with a message."""
    async with SessionLocal() as session:
        result = await session.execute(delete(TeamAttachment).where(
            TeamAttachment.message_id.is_(None), TeamAttachment.created_at < datetime.now(timezone.utc) - UNATTACHED_TTL))
        await session.commit()
        return result.rowcount or 0


# --- The agent's action cards ---------------------------------------------------------------

async def claim_action(message_id: str, user_id: str) -> bool:
    """Atomically move a pending action to running for this person. False if it wasn't pending."""
    async with SessionLocal() as session:
        msg = await session.get(TeamMessage, message_id)
        if msg is None or not msg.action or msg.deleted_at:
            return False
        claimed = {**msg.action, "status": "running", "by": user_id}
        result = await session.execute(
            update(TeamMessage).where(TeamMessage.id == message_id, TeamMessage.action["status"].astext == "pending")
            .values(action=claimed))
        await session.commit()
        return result.rowcount == 1


async def update_action(message_id: str, action: dict) -> dict:
    async with SessionLocal() as session:
        msg = await session.get(TeamMessage, message_id)
        msg.action = action
        msg.edited_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(msg)
        [data] = await _render(session, msg.project_id, [msg])
    await publish(msg.project_id, "message_updated", data)
    return data
