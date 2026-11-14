"""Slack: channel messages, one document per channel per day, thread replies included.

Needs a bot token (xoxb-) from a Slack app installed in the workspace, with the scopes
channels:history, channels:read, groups:history, groups:read and users:read. The bot
must be invited to each channel (/invite @YourApp).
"""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.connectors.base import ConnectorError, Http, Item, SyncResult
from app.core.config import settings

API = "https://slack.com/api/"
# Recent days are read again each sync, so late thread replies are picked up.
REREAD_DAYS = 2
MAX_MESSAGES_PER_CHANNEL = 5000
SKIP_SUBTYPES = {"channel_join", "channel_leave", "channel_topic", "channel_purpose", "bot_add", "bot_remove"}

_USER = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")
_CHANNEL = re.compile(r"<#[A-Z0-9]+\|([^>]*)>")
_LINK = re.compile(r"<(https?://[^|>]+)(?:\|([^>]*))?>")


class SlackRefused(ConnectorError):
    def __init__(self, error: str) -> None:
        super().__init__(f"Slack: {error}.")
        self.error = error


class Slack:
    def __init__(self, token: str) -> None:
        self.http = Http("Slack", base_url=API, headers={"Authorization": f"Bearer {token}"})

    async def __aenter__(self) -> "Slack":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.http.__aexit__(*exc)

    async def call(self, method: str, *, post: bool = False, **params) -> dict:
        response = await (self.http.request("POST", method, data=params) if post else self.http.get(method, params=params))
        data = response.json()
        if not data.get("ok"):
            error = data.get("error", "unknown_error")
            if post:
                # Callers of write methods decide what a refusal means.
                raise SlackRefused(error)
            hints = {
                "invalid_auth": "the token is invalid",
                "not_in_channel": "the app isn't in that channel: /invite it there",
                "missing_scope": f"the app needs the {data.get('needed', '')} scope",
                "channel_not_found": "channel not found",
            }
            raise ConnectorError(f"Slack: {hints.get(error, error)}.")
        return data

    async def pages(self, method: str, key: str, limit: int, **params):
        cursor, seen = None, 0
        while True:
            data = await self.call(method, limit=200, **params, **({"cursor": cursor} if cursor else {}))
            for row in data.get(key, []):
                yield row
                seen += 1
                if seen >= limit:
                    return
            cursor = (data.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                return


def clean(text: str, users: dict[str, str]) -> str:
    text = _USER.sub(lambda m: "@" + users.get(m.group(1), "someone"), text)
    text = _CHANNEL.sub(lambda m: "#" + m.group(1), text)
    text = _LINK.sub(lambda m: m.group(2) or m.group(1), text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


async def _users(slack: Slack) -> dict[str, str]:
    users = {}
    async for u in slack.pages("users.list", "members", 20_000):
        profile = u.get("profile") or {}
        users[u["id"]] = profile.get("display_name") or profile.get("real_name") or u.get("name") or u["id"]
    return users


async def _channels(slack: Slack, wanted: list[str]) -> list[dict]:
    """Resolve channel names ("#incidents", "incidents") or ids to channels."""
    keys = {w.strip().lstrip("#").lower() for w in wanted if w.strip()}
    if not keys:
        raise ConnectorError("List at least one channel.")
    found = []
    async for c in slack.pages("conversations.list", "channels", 20_000,
                               types="public_channel,private_channel", exclude_archived="true"):
        if c["id"].lower() in keys or c["name"].lower() in keys:
            found.append(c)
    missing = keys - {c["name"].lower() for c in found} - {c["id"].lower() for c in found}
    if missing:
        raise ConnectorError(
            "Slack: can't see " + ", ".join(sorted(f"#{m}" for m in missing))
            + ". For private channels, invite the app first."
        )
    return found


async def _join(slack: Slack, channels: list[dict]) -> None:
    """Joins the chosen public channels the app isn't in yet; private ones need an /invite.

    Needs the channels:join scope. Without it (connected before DevLens asked for it), the admin
    is told to invite the app or reconnect.
    """
    outside = [c for c in channels if not c.get("is_member")]
    blocked: list[str] = []
    no_scope = False
    for c in outside:
        if c.get("is_private"):
            blocked.append(c["name"])
            continue
        try:
            await slack.call("conversations.join", post=True, channel=c["id"])
            c["is_member"] = True
        except SlackRefused as exc:
            no_scope = no_scope or exc.error == "missing_scope"
            blocked.append(c["name"])
    if blocked:
        names = ", ".join(f"#{n}" for n in blocked)
        hint = (" (or reconnect Slack: Edit → Sign in again, so DevLens can join public channels itself)"
                if no_scope else "")
        raise ConnectorError(f"Slack: invite the app to {names} first: type /invite @your-app in each{hint}.")


def _line(message: dict, users: dict[str, str], tz) -> str:
    when = datetime.fromtimestamp(float(message["ts"]), tz).strftime("%H:%M")
    who = users.get(message.get("user", ""), message.get("username") or (message.get("bot_profile") or {}).get("name") or "bot")
    return f"[{when}] {who}: {clean(message.get('text', ''), users)}"


async def sync(config: dict, secret: dict, cursor: dict) -> SyncResult:
    tz = ZoneInfo(settings.DIGEST_TIMEZONE)
    now = datetime.now(tz)
    items = []
    async with Slack(secret.get("token", "")) as slack:
        users = await _users(slack)
        new_cursor = dict(cursor)
        channels = await _channels(slack, config.get("channels", []))
        await _join(slack, channels)
        for channel in channels:
            last = cursor.get(channel["id"])
            start = (
                datetime.fromtimestamp(float(last), tz) - timedelta(days=REREAD_DAYS)
                if last else now - timedelta(days=settings.SLACK_BACKFILL_DAYS)
            )
            # Whole days, so each day's document is rebuilt complete.
            start = start.replace(hour=0, minute=0, second=0, microsecond=0)
            days: dict[str, list[tuple[float, str]]] = {}
            speakers: dict[str, set[str]] = {}
            latest = last
            async for m in slack.pages("conversations.history", "messages", MAX_MESSAGES_PER_CHANNEL,
                                       channel=channel["id"], oldest=str(start.timestamp())):
                if m.get("subtype") in SKIP_SUBTYPES or not (m.get("text") or "").strip():
                    continue
                day = datetime.fromtimestamp(float(m["ts"]), tz).date().isoformat()
                lines = [(float(m["ts"]), _line(m, users, tz))]
                if m.get("reply_count"):
                    async for r in slack.pages("conversations.replies", "messages", 500,
                                               channel=channel["id"], ts=m["ts"]):
                        if r["ts"] != m["ts"] and (r.get("text") or "").strip():
                            lines.append((float(m["ts"]) + 1e-6 * len(lines), "    ↳ " + _line(r, users, tz)))
                days.setdefault(day, []).extend(lines)
                if m.get("user") in users:
                    speakers.setdefault(day, set()).add(users[m["user"]])
                if latest is None or float(m["ts"]) > float(latest):
                    latest = m["ts"]
            for day, lines in days.items():
                body = "\n".join(text for _, text in sorted(lines))
                names = sorted(speakers.get(day, set()) | set(re.findall(r"\] (.+?): ", body)))
                items.append(Item(
                    external_id=f"{channel['id']}:{day}",
                    title=f"#{channel['name']} — {day}",
                    source_type="chat",
                    text=f"Slack #{channel['name']}, {day}\n{body}",
                    names=[n for n in names if n != "bot"],
                ))
            if latest:
                new_cursor[channel["id"]] = latest
    return SyncResult(items=items, cursor=new_cursor)


async def test(config: dict, secret: dict) -> str:
    async with Slack(secret.get("token", "")) as slack:
        team = (await slack.call("auth.test")).get("team", "the workspace")
        channels = await _channels(slack, config.get("channels", []))
        await _join(slack, channels)
    return f"Connected to {team}: {len(channels)} channel(s) ready."
