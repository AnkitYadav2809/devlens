"""Jira Cloud: issues matching a JQL query, with descriptions and comments.

Connects either by signing in with Atlassian (OAuth, see connectors/oauth.py), or with the
site URL (https://your-team.atlassian.net), the account's email and an API token from
https://id.atlassian.com/manage-profile/security/api-tokens.
"""
import re

import httpx

from app.connectors.base import ConnectorError, Http, Item, SyncResult
from app.connectors.tokens import refresh_atlassian

MAX_ISSUES_PER_SYNC = 500
FIELDS = "summary,status,issuetype,priority,assignee,reporter,created,updated,description,comment,labels"
_ORDER_BY = re.compile(r"\s+order\s+by\s+.*$", re.I | re.S)


async def _client(config: dict, secret: dict) -> Http:
    if secret.get("refresh_token"):
        # Signed in with Atlassian: the API is reached through api.atlassian.com by site id.
        await refresh_atlassian(secret)
        if not re.match(r"^[\w-]+$", config.get("cloud_id") or ""):
            raise ConnectorError("Pick the Jira site to read.")
        return Http("Jira", base_url=f"https://api.atlassian.com/ex/jira/{config['cloud_id']}",
                    headers={"Authorization": f"Bearer {secret['access_token']}", "Accept": "application/json"})
    base = (config.get("site") or "").strip().rstrip("/")
    if not re.match(r"^https://[\w.-]+$", base):
        raise ConnectorError("Enter the Jira site as https://your-team.atlassian.net.")
    return Http("Jira", base_url=base, auth=httpx.BasicAuth(secret.get("email", ""), secret.get("token", "")),
                headers={"Accept": "application/json"})


def adf_text(node) -> str:
    """Plain text from Atlassian Document Format, the JSON Jira stores rich text in."""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    if kind in ("mention", "emoji"):
        return (node.get("attrs") or {}).get("text", "")
    inner = "".join(adf_text(c) for c in node.get("content") or [])
    if kind == "listItem":
        return "- " + inner.strip() + "\n"
    if kind in ("paragraph", "heading", "codeBlock", "blockquote", "rule", "tableRow"):
        return inner + "\n"
    return inner


def _name(user: dict | None) -> str | None:
    return (user or {}).get("displayName")


def _jql(config: dict, since: str | None) -> str:
    base = _ORDER_BY.sub("", (config.get("jql") or "").strip()) or "created >= -90d"
    if since:
        # JQL takes minutes, not seconds; re-reading one minute is harmless.
        base = f"({base}) AND updated >= \"{since[:16].replace('T', ' ')}\""
    return base + " ORDER BY updated ASC"


async def sync(config: dict, secret: dict, cursor: dict) -> SyncResult:
    site = (config.get("site") or "").strip().rstrip("/")
    items, latest, token = [], cursor.get("since"), None
    async with await _client(config, secret) as jira:
        while len(items) < MAX_ISSUES_PER_SYNC:
            params = {"jql": _jql(config, cursor.get("since")), "fields": FIELDS, "maxResults": 50}
            if token:
                params["nextPageToken"] = token
            page = await jira.json("/rest/api/3/search/jql", params=params)
            for issue in page.get("issues", []):
                f = issue["fields"]
                people = {n for n in (_name(f.get("assignee")), _name(f.get("reporter"))) if n}
                parts = [
                    f"{issue['key']}: {f.get('summary', '')}",
                    f"{(f.get('issuetype') or {}).get('name', 'Issue')}, status {(f.get('status') or {}).get('name', '?')}"
                    + (f", priority {(f.get('priority') or {}).get('name')}" if f.get("priority") else "")
                    + f". Reported by {_name(f.get('reporter')) or 'unknown'}, assigned to {_name(f.get('assignee')) or 'nobody'}."
                    + f" Created {f.get('created', '')[:10]}, updated {f.get('updated', '')[:10]}."
                    + (f" Labels: {', '.join(f['labels'])}." if f.get("labels") else ""),
                    adf_text(f.get("description")).strip(),
                ]
                for c in (f.get("comment") or {}).get("comments", []):
                    author = _name(c.get("author")) or "someone"
                    people.add(author)
                    parts.append(f"--- {author} on {c.get('created', '')[:10]}:\n{adf_text(c.get('body')).strip()}")
                items.append(Item(
                    external_id=f"jira:{issue['key']}", title=f"{issue['key']} {f.get('summary', '')}"[:300],
                    source_type="issue", text="\n\n".join(p for p in parts if p),
                    url=f"{site}/browse/{issue['key']}", names=sorted(people),
                ))
                latest = max(latest or "", f.get("updated", ""))
            token = page.get("nextPageToken")
            if not token or page.get("isLast"):
                break
    return SyncResult(items=items, cursor={**cursor, "since": latest} if latest else cursor)


async def test(config: dict, secret: dict) -> str:
    async with await _client(config, secret) as jira:
        me = await jira.json("/rest/api/3/myself")
        page = await jira.json("/rest/api/3/search/jql", params={"jql": _jql(config, None), "maxResults": 1, "fields": "summary"})
    found = "issues found" if page.get("issues") else "no issues match the query yet"
    return f"Connected as {me.get('displayName', 'you')}: {found}."
