"""The GitHub calls a fix needs: read files, branch, commit, open a pull request, follow its
checks and runs, merge. Writing needs Contents and Pull requests: Read and write (and Actions:
Read to follow runs). DevLens never pushes to an existing branch: each fix gets its own.
"""
import base64

from app.connectors.base import ConnectorError, Http

MAX_FILE_BYTES = 300_000
NEEDS = "Contents: Read and write, Pull requests: Read and write, and Actions: Read"


def refused(exc: ConnectorError, app: bool, doing: str) -> ConnectorError:
    if exc.status in (401, 403, 404):
        how = (f"give the DevLens GitHub App {NEEDS} (the installation's owner then accepts it)" if app
               else f"give the token {NEEDS}")
        return ConnectorError(f"GitHub refused to {doing}: {how}.", status=exc.status)
    return exc


async def head_sha(gh: Http, repo: str, branch: str) -> str:
    return (await gh.json(f"/repos/{repo}/commits/{branch}"))["sha"]


async def file_at(gh: Http, repo: str, path: str, ref: str) -> tuple[str, str]:
    """A file's text and blob sha at a commit or branch."""
    data = await gh.json(f"/repos/{repo}/contents/{path}", params={"ref": ref})
    if not isinstance(data, dict) or data.get("type") != "file":
        raise ConnectorError(f"{path} isn't a file in the repository.")
    if (data.get("size") or 0) > MAX_FILE_BYTES or data.get("encoding") != "base64":
        raise ConnectorError(f"{path} is too large to edit from DevLens.")
    try:
        text = base64.b64decode(data["content"]).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise ConnectorError(f"{path} isn't a UTF-8 text file.")
    return text, data["sha"]


async def open_pull_request(gh: Http, repo: str, *, base_branch: str, base_sha: str, branch: str,
                            files: list[tuple[str, str, str]], title: str, body: str) -> dict:
    """Create `branch` at base_sha, commit each (path, new text, old blob sha), open the PR."""
    await gh.request("POST", f"/repos/{repo}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": base_sha})
    head = base_sha
    for path, text, blob_sha in files:
        put = (await gh.request("PUT", f"/repos/{repo}/contents/{path}", json={
            "message": f"DevLens fix: {title}"[:200],
            "content": base64.b64encode(text.encode("utf-8")).decode(),
            "sha": blob_sha,
            "branch": branch,
        })).json()
        head = put["commit"]["sha"]
    pr = (await gh.request("POST", f"/repos/{repo}/pulls", json={
        "title": title, "head": branch, "base": base_branch, "body": body, "maintainer_can_modify": True,
    })).json()
    return {"number": pr["number"], "url": pr["html_url"], "head_sha": head}


async def runs_for(gh: Http, repo: str, sha: str) -> list[dict]:
    """Workflow runs for a commit (a PR's head, or the merge commit on the base branch)."""
    return (await gh.json(f"/repos/{repo}/actions/runs", params={"head_sha": sha, "per_page": 50})).get("workflow_runs", [])


async def pull_request(gh: Http, repo: str, number: int) -> dict:
    return await gh.json(f"/repos/{repo}/pulls/{number}")


async def merge(gh: Http, repo: str, number: int, sha: str) -> str:
    """Squash-merge, only if the head is still the commit whose checks passed. Returns the merge sha."""
    result = (await gh.request("PUT", f"/repos/{repo}/pulls/{number}/merge", json={
        "merge_method": "squash", "sha": sha,
    })).json()
    return result["sha"]
