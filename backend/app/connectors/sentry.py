"""Sentry: recent unresolved issues with the stack trace of their latest event.

Needs an auth token (Settings → Auth Tokens, or an internal integration) with the
project:read and event:read scopes, the organization slug and the project slugs.
"""
import re

from app.connectors.base import ConnectorError, Http, Item, SyncResult

MAX_ISSUES_PER_PROJECT = 100
PERIOD = "14d"
MAX_FRAMES = 25
_SLUG = re.compile(r"^[\w.-]+$")


def _client(config: dict, secret: dict) -> Http:
    base = (config.get("base_url") or "https://sentry.io").strip().rstrip("/")
    return Http("Sentry", base_url=base, headers={"Authorization": f"Bearer {secret.get('token', '')}"})


def _slugs(config: dict) -> tuple[str, list[str]]:
    org = (config.get("org") or "").strip()
    projects = [p.strip() for p in config.get("projects", []) if p.strip()]
    if not _SLUG.match(org) or not projects or not all(_SLUG.match(p) for p in projects):
        raise ConnectorError("Enter the organization slug and at least one project slug.")
    return org, projects


def stack_text(event: dict) -> str:
    """The exception and its frames, most recent call last, like a Python traceback."""
    out = []
    for entry in event.get("entries", []):
        if entry.get("type") != "exception":
            continue
        for exc in (entry.get("data") or {}).get("values") or []:
            out.append(f"{exc.get('type', 'Error')}: {exc.get('value', '')}")
            frames = ((exc.get("stacktrace") or {}).get("frames") or [])[-MAX_FRAMES:]
            for f in frames:
                where = f.get("filename") or f.get("absPath") or f.get("module") or "?"
                out.append(f"  at {where}:{f.get('lineNo') or '?'} in {f.get('function') or '?'}"
                           + ("" if f.get("inApp") else " (library)"))
                context = [line for no, line in f.get("context") or [] if no == f.get("lineNo")]
                if context:
                    out.append(f"      > {context[0].strip()}")
    if not out and event.get("message"):
        out.append(event["message"])
    return "\n".join(out)


async def _latest_event(sentry: Http, org: str, issue_id: str) -> dict:
    try:
        return await sentry.json(f"/api/0/organizations/{org}/issues/{issue_id}/events/latest/")
    except ConnectorError:
        # Older self-hosted Sentry only has the unscoped route.
        return await sentry.json(f"/api/0/issues/{issue_id}/events/latest/")


async def sync(config: dict, secret: dict, cursor: dict) -> SyncResult:
    org, projects = _slugs(config)
    seen = dict(cursor.get("last_seen") or {})
    items, listed = [], set()
    async with _client(config, secret) as sentry:
        for project in projects:
            issues = await sentry.json(
                f"/api/0/projects/{org}/{project}/issues/",
                params={"query": "is:unresolved", "statsPeriod": PERIOD, "limit": MAX_ISSUES_PER_PROJECT},
            )
            for issue in issues[:MAX_ISSUES_PER_PROJECT]:
                listed.add(issue["id"])
                # Unchanged since the last sync: keep the stored document.
                if seen.get(issue["id"]) == issue.get("lastSeen"):
                    continue
                event = await _latest_event(sentry, org, issue["id"])
                tags = {t["key"]: t["value"] for t in event.get("tags") or [] if t.get("key") in ("release", "environment", "transaction", "url")}
                text = "\n".join(filter(None, [
                    f"Sentry issue {issue.get('shortId', issue['id'])} in {project}: {issue.get('title', '')}",
                    f"Level {issue.get('level', '?')}, status {issue.get('status', '?')}. Culprit: {issue.get('culprit') or '?'}.",
                    f"{issue.get('count', '?')} events affecting {issue.get('userCount', '?')} users; "
                    f"first seen {issue.get('firstSeen', '')[:16]}, last seen {issue.get('lastSeen', '')[:16]}.",
                    ", ".join(f"{k}: {v}" for k, v in tags.items()),
                    stack_text(event),
                ]))
                items.append(Item(
                    external_id=f"sentry:{issue['id']}",
                    title=f"{issue.get('shortId', '')} {issue.get('title', '')}".strip()[:300],
                    source_type="error", text=text, url=issue.get("permalink"),
                ))
                seen[issue["id"]] = issue.get("lastSeen")
    # Issues that were resolved, or have gone quiet for the whole period, are removed.
    return SyncResult(
        items=items, cursor={**cursor, "last_seen": {k: v for k, v in seen.items() if k in listed}},
        complete=("sentry:",), keep={f"sentry:{i}" for i in listed},
    )


async def test(config: dict, secret: dict) -> str:
    org, projects = _slugs(config)
    async with _client(config, secret) as sentry:
        for project in projects:
            await sentry.json(f"/api/0/projects/{org}/{project}/")
    return f"Connected to {org}: {len(projects)} project(s) readable."
