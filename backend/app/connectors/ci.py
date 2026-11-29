"""GitHub Actions and deployments: what ran, what's live where.

Read-only, and optional: it needs the GitHub App (or token) to have Actions and Deployments read
access. Without it, that part is reported as missing and nothing else is affected.

Three uses:
- `status` for the live CI/CD view (latest workflow runs, the current deployment per environment);
- `ci_items` for the sync: one knowledge document per day of runs and deploys, so Debug can
  connect "errors since 14:00" with "the 14:02 production deploy of abc1234";
- `failure_log_items` for the sync: for each recently failed run, the failed jobs' log around the
  error (the failed step's output, ending at GitHub's "##[error]" lines), with the workflow file,
  commit, branch and failed step, so "why is CI failing?" can cite the actual error. Each failed
  job attempt is read once (the cursor remembers it); the same Actions read access covers it.
"""
import re
from datetime import datetime, timedelta, timezone

from app.connectors.base import ConnectorError, Http, Item

RUNS_SHOWN = 20
MAX_ENVIRONMENTS = 8
# Deployments looked back through to find what's actually live when the latest one failed.
LOOKBACK_DEPLOYMENTS = 5
SYNC_DAYS = 30
MAX_SYNC_RUNS = 500
# Each deployment's state is a request of its own.
MAX_SYNC_DEPLOYMENTS = 50

# Failure logs: how many recently failed runs, jobs per run, and how much of each log to keep.
MAX_FAILED_RUNS = 10
MAX_FAILED_JOBS_PER_RUN = 3
LOG_TAIL_LINES = 150
LOG_TAIL_CHARS = 12_000
MAX_LOG_BYTES = 20_000_000
# Job attempts already read, remembered in the connector's cursor (newest last).
REMEMBERED_LOGS = 300

NEEDS = {
    "runs": "Actions: Read-only",
    "deployments": "Deployments: Read-only",
}


def _when(iso: str | None) -> datetime | None:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else None


def _seconds(start: str | None, end: str | None) -> int | None:
    a, b = _when(start), _when(end)
    return int((b - a).total_seconds()) if a and b and b >= a else None


def run_state(run: dict) -> str:
    """One word for a run: queued, running, success, failure, cancelled, skipped or waiting."""
    status, conclusion = run.get("status"), run.get("conclusion")
    if status == "completed":
        return {
            "success": "success", "failure": "failure", "timed_out": "failure", "startup_failure": "failure",
            "cancelled": "cancelled", "skipped": "skipped", "neutral": "success", "stale": "cancelled",
            "action_required": "waiting",
        }.get(conclusion or "", "failure")
    if status in ("in_progress",):
        return "running"
    if status in ("waiting", "action_required"):
        return "waiting"
    return "queued"


def _run(run: dict) -> dict:
    state = run_state(run)
    return {
        "id": run["id"],
        "workflow": run.get("name") or "workflow",
        "title": (run.get("display_title") or "")[:200],
        "state": state,
        "event": run.get("event"),
        "branch": run.get("head_branch"),
        "sha": (run.get("head_sha") or "")[:7],
        "actor": (run.get("actor") or {}).get("login"),
        "started_at": run.get("run_started_at") or run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "duration_seconds": _seconds(run.get("run_started_at"), run.get("updated_at")) if state not in ("queued", "running", "waiting") else None,
        "attempt": run.get("run_attempt") or 1,
        "url": run.get("html_url"),
    }


async def _deployment_state(gh: Http, repo: str, deployment_id: int) -> dict:
    statuses = await gh.json(f"/repos/{repo}/deployments/{deployment_id}/statuses", params={"per_page": 1})
    return statuses[0] if statuses else {}


async def _environments(gh: Http, repo: str) -> list[dict]:
    deployments = await gh.json(f"/repos/{repo}/deployments", params={"per_page": 100})
    by_env: dict[str, list[dict]] = {}
    for d in deployments:  # newest first
        env = d.get("environment") or "default"
        if env in by_env or len(by_env) < MAX_ENVIRONMENTS:
            by_env.setdefault(env, []).append(d)
    out = []
    for env, items in by_env.items():
        latest, status = items[0], await _deployment_state(gh, repo, items[0]["id"])
        state = status.get("state") or "pending"
        live = None
        if state != "success":
            # The latest deploy didn't (yet) succeed: what's live is the last one that did.
            for d in items[1:LOOKBACK_DEPLOYMENTS + 1]:
                if (await _deployment_state(gh, repo, d["id"])).get("state") in ("success", "inactive"):
                    live = {"sha": (d.get("sha") or "")[:7], "ref": d.get("ref"), "created_at": d.get("created_at")}
                    break
        out.append({
            "environment": env,
            "state": state,  # success, failure, error, in_progress, queued, pending, inactive
            "ref": latest.get("ref"),
            "sha": (latest.get("sha") or "")[:7],
            "creator": (latest.get("creator") or {}).get("login"),
            "created_at": latest.get("created_at"),
            "updated_at": status.get("updated_at") or latest.get("updated_at"),
            "description": (status.get("description") or latest.get("description") or "")[:200] or None,
            "url": status.get("environment_url") or status.get("log_url") or status.get("target_url"),
            "live": live,
        })
    # Production first, then by most recent.
    out.sort(key=lambda e: (not e["environment"].lower().startswith("prod"), -(_when(e["created_at"]) or datetime.min.replace(tzinfo=timezone.utc)).timestamp()))
    return out


def _missing(exc: ConnectorError, part: str) -> str:
    if exc.status in (401, 403, 404):
        return f"DevLens can't read {part} yet. Give the GitHub App (or token) {NEEDS[part]}."
    return str(exc)


async def status(gh: Http, repo: str) -> dict:
    """Latest workflow runs and the deployment state per environment, each part independent."""
    result: dict = {"runs": [], "environments": [], "errors": {}}
    try:
        # A missing repository would otherwise look like missing permissions below.
        await gh.json(f"/repos/{repo}")
    except ConnectorError as exc:
        result["errors"]["connection"] = (
            f"{repo} isn't visible to DevLens. Check the repository name, and that the GitHub App or token can access it."
            if exc.status in (401, 403, 404) else str(exc)
        )
        return result
    try:
        data = await gh.json(f"/repos/{repo}/actions/runs", params={"per_page": RUNS_SHOWN})
        result["runs"] = [_run(r) for r in data.get("workflow_runs", [])]
        result["has_workflows"] = bool(data.get("total_count"))
    except ConnectorError as exc:
        result["errors"]["runs"] = _missing(exc, "runs")
    try:
        result["environments"] = await _environments(gh, repo)
    except ConnectorError as exc:
        result["errors"]["deployments"] = _missing(exc, "deployments")
    return result


def _clock(iso: str | None) -> str:
    return iso[11:16] if iso else "??:??"


def _duration(seconds: int | None) -> str:
    if seconds is None:
        return ""
    return f" ({seconds // 60}m {seconds % 60}s)" if seconds >= 60 else f" ({seconds}s)"


async def ci_items(gh: Http, repo: str) -> list[Item]:
    """One document per day of workflow runs and deployments. Missing permissions: nothing."""
    since = datetime.now(timezone.utc) - timedelta(days=SYNC_DAYS)
    days: dict[str, list[str]] = {}
    names: dict[str, set[str]] = {}

    def add(when: str | None, line: str, who: str | None) -> None:
        if not when or _when(when) < since:
            return
        day = when[:10]
        days.setdefault(day, []).append(f"{_clock(when)} {line}")
        if who:
            names.setdefault(day, set()).add(who)

    try:
        page, seen = 1, 0
        while seen < MAX_SYNC_RUNS:
            data = await gh.json(f"/repos/{repo}/actions/runs", params={
                "per_page": 100, "page": page, "created": f">={since.date().isoformat()}",
            })
            runs = data.get("workflow_runs", [])
            for raw in runs:
                r = _run(raw)
                add(r["started_at"], f"Workflow \"{r['workflow']}\" ({r['event']}) on {r['branch']} @ {r['sha']}"
                    f" by {r['actor'] or 'unknown'}: {r['state']}{_duration(r['duration_seconds'])}"
                    + (f", attempt {r['attempt']}" if r["attempt"] > 1 else "")
                    + (f" — {r['title']}" if r["title"] else ""), r["actor"])
            seen += len(runs)
            if len(runs) < 100:
                break
            page += 1
    except ConnectorError:
        pass  # no Actions access: the rest of the sync goes on
    try:
        recent = [d for d in await gh.json(f"/repos/{repo}/deployments", params={"per_page": 100})
                  if _when(d.get("created_at")) and _when(d["created_at"]) >= since]
        for d in recent[:MAX_SYNC_DEPLOYMENTS]:
            state = (await _deployment_state(gh, repo, d["id"])).get("state", "pending")
            who = (d.get("creator") or {}).get("login")
            add(d.get("created_at"), f"Deploy to {d.get('environment') or 'default'} of {d.get('ref')} @ "
                f"{(d.get('sha') or '')[:7]} by {who or 'unknown'}: {state}", who)
    except ConnectorError:
        pass
    return [
        Item(
            external_id=f"ci:{day}", title=f"CI/CD on {day}", source_type="ci",
            text=f"CI/CD activity for {repo} on {day} (times UTC)\n" + "\n".join(sorted(lines)),
            url=f"https://github.com/{repo}/actions", names=sorted(names.get(day, set())),
        )
        for day, lines in days.items()
    ]


# --- Failure logs ---------------------------------------------------------------------------

_TIMESTAMP = re.compile(r"^\ufeff?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z ?")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
FAILED = ("failure", "timed_out")


def clean_log(raw: str) -> list[str]:
    """GitHub's job log as plain lines: no timestamps, colours or group-end markers."""
    lines = []
    for line in raw.splitlines():
        line = _ANSI.sub("", _TIMESTAMP.sub("", line)).rstrip()
        if line.startswith("##[endgroup]"):
            continue
        lines.append(line)
    return lines


def failure_tail(lines: list[str], *, max_lines: int = LOG_TAIL_LINES, max_chars: int = LOG_TAIL_CHARS) -> str:
    """The part of the log that explains the failure.

    A failed step ends with "##[error]..." lines (e.g. "Process completed with exit code 2"). Keep
    that step's output from its "##[group]Run <command>" line when it fits, else the last
    max_lines before the final error. Markers are rewritten for reading: "$ <command>", "ERROR: ".
    """
    errors = [i for i, line in enumerate(lines) if "##[error]" in line]
    end = errors[-1] + 1 if errors else len(lines)
    starts = [i for i, line in enumerate(lines[:end]) if line.startswith("##[group]Run ")]
    start = starts[-1] if starts and end - starts[-1] <= max_lines else max(0, end - max_lines)
    out = []
    for line in lines[start:end]:
        if line.startswith("##[group]Run "):
            line = "$ " + line[len("##[group]Run "):]
        elif line.startswith("##[group]"):
            line = line[len("##[group]"):]
        out.append(line.replace("##[error]", "ERROR: ").replace("##[warning]", "WARNING: "))
    text = "\n".join(out).strip()
    if len(text) > max_chars:
        text = "…\n" + text[-max_chars:].split("\n", 1)[-1]
    return text


def _failed_step(job: dict) -> str | None:
    return next((s.get("name") for s in job.get("steps") or [] if s.get("conclusion") in FAILED), None)


def failure_item(repo: str, run: dict, job: dict, log_text: str) -> Item:
    r = _run(run)
    step = _failed_step(job)
    workflow_file = run.get("path") or "the workflow file"
    header = [
        f"CI failure in {repo}: workflow \"{r['workflow']}\" ({workflow_file}), job \"{job.get('name')}\""
        + (f", failed step \"{step}\"" if step else ""),
        f"Run {r['id']} (attempt {r['attempt']}) triggered by {r['event']} on branch {r['branch']} at commit "
        f"{run.get('head_sha') or r['sha']} by {r['actor'] or 'unknown'}, started {r['started_at']} UTC",
        f"Commit: {r['title']}" if r["title"] else "",
        "",
        "Log around the error:",
        failure_tail(clean_log(log_text)) or "(the log was empty)",
    ]
    return Item(
        external_id=f"ci-log:{r['id']}:{r['attempt']}:{job['id']}",
        title=f"CI failure: {r['workflow']} / {job.get('name')} @ {r['sha']}"[:300],
        source_type="ci",
        text="\n".join(line for line in header if line is not None),
        url=job.get("html_url") or r["url"],
        names=[r["actor"]] if r["actor"] else [],
        guess_names=False,
    )


async def failure_log_items(gh: Http, repo: str, seen: list[str]) -> tuple[list[Item], list[str]]:
    """Logs of recently failed jobs not read before, and the updated list of what's been read.

    Missing Actions access, or logs GitHub no longer keeps (410), just mean fewer items.
    """
    since = (datetime.now(timezone.utc) - timedelta(days=SYNC_DAYS)).date().isoformat()
    known, items, read = set(seen), [], list(seen)
    try:
        runs = []
        for conclusion in FAILED:
            data = await gh.json(f"/repos/{repo}/actions/runs", params={
                "status": conclusion, "per_page": MAX_FAILED_RUNS, "created": f">={since}",
            })
            runs += data.get("workflow_runs", [])
        runs.sort(key=lambda r: r.get("run_started_at") or r.get("created_at") or "", reverse=True)
        for run in runs[:MAX_FAILED_RUNS]:
            attempt = run.get("run_attempt") or 1
            jobs = (await gh.json(f"/repos/{repo}/actions/runs/{run['id']}/attempts/{attempt}/jobs",
                                  params={"per_page": 100})).get("jobs", [])
            for job in [j for j in jobs if j.get("conclusion") in FAILED][:MAX_FAILED_JOBS_PER_RUN]:
                key = f"{run['id']}:{attempt}:{job['id']}"
                if key in known:
                    continue
                try:
                    response = await gh.get(f"/repos/{repo}/actions/jobs/{job['id']}/logs")
                except ConnectorError as exc:
                    if exc.status in (404, 410):
                        known.add(key)
                        read.append(key)  # gone for good: don't ask again
                        continue
                    raise
                if len(response.content) > MAX_LOG_BYTES:
                    log_text = response.content[-MAX_LOG_BYTES:].decode("utf-8", "replace")
                else:
                    log_text = response.text
                items.append(failure_item(repo, run, job, log_text))
                known.add(key)
                read.append(key)
    except ConnectorError:
        pass  # no Actions access: the rest of the sync goes on
    return items, read[-REMEMBERED_LOGS:]


async def failure_excerpts(gh: Http, repo: str, runs: list[dict], *, max_lines: int = 40) -> list[dict]:
    """For failed runs: each failed job's error in brief (redacted later by the caller)."""
    out = []
    for run in [r for r in runs if run_state(r) == "failure"][:MAX_FAILED_RUNS]:
        attempt = run.get("run_attempt") or 1
        try:
            jobs = (await gh.json(f"/repos/{repo}/actions/runs/{run['id']}/attempts/{attempt}/jobs",
                                  params={"per_page": 100})).get("jobs", [])
            for job in [j for j in jobs if j.get("conclusion") in FAILED][:MAX_FAILED_JOBS_PER_RUN]:
                log = (await gh.get(f"/repos/{repo}/actions/jobs/{job['id']}/logs")).text
                out.append({
                    "workflow": run.get("name") or "workflow", "workflow_file": run.get("path"),
                    "job": job.get("name"), "step": _failed_step(job), "url": job.get("html_url") or run.get("html_url"),
                    "tail": failure_tail(clean_log(log), max_lines=max_lines, max_chars=4000),
                })
        except ConnectorError:
            out.append({"workflow": run.get("name") or "workflow", "url": run.get("html_url"),
                        "tail": "(the log couldn't be read)"})
    return out
