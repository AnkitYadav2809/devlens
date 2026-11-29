"""GitHub: issues and pull requests with their comments, recent commits, and the code itself.

Needs a fine-grained personal access token limited to the repository, with read-only
access to Contents, Issues, Pull requests and Metadata.
"""
import io
import re
import tarfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt

from app.connectors import ci
from app.connectors.base import ConnectorError, Http, Item, SyncResult
from app.connectors.code import COMMIT_DAYS, commit_items, decode_source, wanted
from app.core.config import settings

API = "https://api.github.com"
MAX_ISSUES_PER_SYNC = 500
MAX_COMMENTS = 50
MAX_COMMITS = 500
MAX_TARBALL_BYTES = 200_000_000
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')
_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")


HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def app_jwt() -> str:
    """Signs requests as the DevLens GitHub App itself (valid 10 minutes)."""
    path = settings.GITHUB_APP_PRIVATE_KEY_PATH.strip()
    if not path:
        # Usually a process started before the setting was added: .env is only read at startup.
        raise ConnectorError(
            "GitHub App: GITHUB_APP_PRIVATE_KEY_PATH isn't set in this process. If it's in .env, "
            "restart the backend and the worker (they read .env only when they start)."
        )
    try:
        key = Path(path).expanduser().read_text()
    except OSError as exc:
        raise ConnectorError(
            f"GitHub App: the private key file can't be read ({type(exc).__name__}: {path}). "
            "Check GITHUB_APP_PRIVATE_KEY_PATH, and that the user running DevLens can read the file."
        )
    now = int(time.time())
    return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": settings.GITHUB_APP_ID}, key, algorithm="RS256")


async def client(secret: dict) -> Http:
    """A GitHub client from a pasted token, or from a GitHub App installation (a fresh 1-hour token)."""
    headers = dict(HEADERS)
    if secret.get("installation_id"):
        async with Http("GitHub", base_url=API, headers={**HEADERS, "Authorization": f"Bearer {app_jwt()}"}) as app:
            try:
                token = (await app.request("POST", f"/app/installations/{secret['installation_id']}/access_tokens")).json()["token"]
            except ConnectorError:
                raise ConnectorError("GitHub: the DevLens app was uninstalled or lost access. Reconnect this connector.")
        headers["Authorization"] = f"Bearer {token}"
    elif secret.get("token"):
        headers["Authorization"] = f"Bearer {secret['token']}"
    return Http("GitHub", base_url=API, headers=headers)


async def pages_of(gh: Http, url: str, key: str, limit: int):
    """Like _pages, for endpoints that wrap their list in an object ({"repositories": [...]})."""
    seen, page = 0, 1
    while True:
        rows = (await gh.json(url, params={"per_page": 100, "page": page})).get(key, [])
        for row in rows:
            yield row
            seen += 1
            if seen >= limit:
                return
        if len(rows) < 100:
            return
        page += 1


def _repo(config: dict) -> str:
    repo = (config.get("repo") or "").strip().removeprefix("https://github.com/").strip("/")
    if not _REPO.match(repo):
        raise ConnectorError("Enter the repository as owner/name.")
    return repo


async def _pages(gh: Http, url: str, limit: int, **params):
    seen = 0
    params = {"per_page": 100, **params}
    while url:
        response = await gh.get(url, params=params)
        for row in response.json():
            yield row
            seen += 1
            if seen >= limit:
                return
        m = _NEXT.search(response.headers.get("Link", ""))
        url, params = (m.group(1), None) if m else (None, None)


async def _issues(gh: Http, repo: str, since: str | None) -> tuple[list[Item], str | None]:
    items, latest = [], since
    try:
        async for issue in _issue_pages(gh, repo, since):
            items.append(issue[0])
            latest = issue[1]
    except ConnectorError as exc:
        if exc.status != 410:
            raise
        # Issues are turned off for this repository: nothing to read.
    return items, latest


async def _issue_pages(gh: Http, repo: str, since: str | None):
    params = {"state": "all", "sort": "updated", "direction": "asc", **({"since": since} if since else {})}
    async for issue in _pages(gh, f"/repos/{repo}/issues", MAX_ISSUES_PER_SYNC, **params):
        kind = "Pull request" if "pull_request" in issue else "Issue"
        people = {issue["user"]["login"]} | {a["login"] for a in issue.get("assignees") or []}
        labels = ", ".join(label["name"] for label in issue.get("labels") or [])
        parts = [
            f"{kind} #{issue['number']}: {issue['title']}",
            f"State: {issue['state']}" + (f" ({issue['state_reason']})" if issue.get("state_reason") else "")
            + f". Opened by {issue['user']['login']} on {issue['created_at'][:10]}."
            + (f" Labels: {labels}." if labels else ""),
            issue.get("body") or "",
        ]
        if issue.get("comments"):
            async for c in _pages(gh, issue["comments_url"], MAX_COMMENTS):
                people.add(c["user"]["login"])
                parts.append(f"--- {c['user']['login']} on {c['created_at'][:10]}:\n{c.get('body') or ''}")
        yield Item(
            external_id=f"issue:{issue['number']}",
            title=f"#{issue['number']} {issue['title']}"[:300],
            source_type="issue",
            text="\n\n".join(p for p in parts if p),
            url=issue["html_url"],
            names=sorted(people),
        ), issue["updated_at"]


async def _commits(gh: Http, repo: str) -> list[Item]:
    since = (datetime.now(timezone.utc) - timedelta(days=COMMIT_DAYS)).isoformat()
    lines = []
    async for c in _pages(gh, f"/repos/{repo}/commits", MAX_COMMITS, since=since):
        author = (c.get("author") or {}).get("login") or c["commit"]["author"]["name"]
        subject = c["commit"]["message"].splitlines()[0]
        lines.append("\x1f".join((c["sha"], c["commit"]["author"]["date"], author, subject)))
    return commit_items(
        "\n".join(lines), "", lambda day: f"https://github.com/{repo}/commits?since={day}T00:00:00Z&until={day}T23:59:59Z",
    )


async def _code(gh: Http, repo: str, sha: str) -> list[Item]:
    response = await gh.get(f"/repos/{repo}/tarball/{sha}")
    if len(response.content) > MAX_TARBALL_BYTES:
        raise ConnectorError("The repository is too large to index (over 200 MB).")
    items = []
    with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            # Tarball paths start with a "owner-repo-sha/" folder.
            path = member.name.split("/", 1)[-1]
            if not wanted(path, member.size):
                continue
            text = decode_source(tar.extractfile(member).read())
            if text is not None:
                items.append(Item(
                    external_id=f"code:{path}", title=path, source_type="code", text=text,
                    url=f"https://github.com/{repo}/blob/{sha}/{path}",
                ))
            if len(items) >= settings.CODE_MAX_FILES:
                break
    return items


async def sync(config: dict, secret: dict, cursor: dict) -> SyncResult:
    repo = _repo(config)
    async with await client(secret) as gh:
        info = await gh.json(f"/repos/{repo}")
        branch = config.get("branch") or info["default_branch"]
        new_cursor = dict(cursor)
        items, new_cursor["issues_since"] = await _issues(gh, repo, cursor.get("issues_since"))
        complete: tuple[str, ...] = ()
        if await _is_empty(gh, repo):
            # No commits yet: issues only.
            return SyncResult(items=items, cursor=new_cursor)
        items += await _commits(gh, repo)
        # Workflow runs and deploys, when the token can read them.
        items += await ci.ci_items(gh, repo)
        # The log around the error of each recently failed job, read once.
        logs, new_cursor["ci_logs"] = await ci.failure_log_items(gh, repo, cursor.get("ci_logs") or [])
        items += logs
        if config.get("index_code", True):
            head = (await gh.json(f"/repos/{repo}/commits/{branch}"))["sha"]
            # Unchanged since the last sync: nothing to read.
            if head != cursor.get("code_sha"):
                items += await _code(gh, repo, head)
                new_cursor["code_sha"] = head
                complete = ("code:",)
    return SyncResult(items=items, cursor=new_cursor, complete=complete)


async def _is_empty(gh: Http, repo: str) -> bool:
    try:
        await gh.get(f"/repos/{repo}/commits", params={"per_page": 1})
    except ConnectorError as exc:
        if exc.status == 409:  # GitHub's answer for a repository with no commits
            return True
        raise
    return False


# What a sync reads, and the permission each needs. Seeing the repository itself proves little:
# any token can see a public one, and GitHub App tokens don't report "permissions" on it.
_READS = (("Issues", "issues", (410,)), ("Contents", "commits", (409,)))


async def test(config: dict, secret: dict) -> str:
    repo = _repo(config)
    app = bool(secret.get("installation_id"))
    async with await client(secret) as gh:
        try:
            info = await gh.json(f"/repos/{repo}")
        except ConnectorError as exc:
            if exc.status in (403, 404):
                raise ConnectorError(
                    f"GitHub: {repo} isn't visible to DevLens. "
                    + ("Give the DevLens app access to it (Edit → Give the app access to more repositories)."
                       if app else "Check the name, and that the token's repository access includes it."),
                    status=exc.status,
                )
            raise
        missing = []
        for permission, path, fine in _READS:
            try:
                await gh.get(f"/repos/{repo}/{path}", params={"per_page": 1})
            except ConnectorError as exc:
                if exc.status in fine:
                    continue  # issues turned off, or no commits yet
                if exc.status in (401, 403, 404):
                    missing.append(permission)
                    continue
                raise
    if missing:
        names = " and ".join(missing)
        raise ConnectorError(
            f"GitHub: DevLens can see {repo} but can't read its {names.lower()}. "
            + (f"In the DevLens GitHub App's settings, set Repository permissions → {names}: Read-only. "
               "If you changed them after installing, the installation's owner must accept the new "
               "permissions (GitHub → Settings → Applications → Installed GitHub Apps → Configure)."
               if app else f"Edit the token and give it read-only {names} access for this repository.")
        )
    return f"Connected to {info['full_name']} ({'private' if info.get('private') else 'public'}, default branch {info['default_branch']})."
