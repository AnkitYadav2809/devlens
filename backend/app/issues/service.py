"""Creating GitHub and Jira issues from DevLens answers.

A draft (title and Markdown body) is built here from what DevLens stored, which is already
redacted; the person edits it and confirms. Nothing is ever filed automatically. Before it
leaves, the edited text passes the Privacy Gateway again.
"""
import re

from sqlalchemy import select

from app.connectors import github, jira, secrets
from app.connectors.base import ConnectorError
from app.core.config import settings
from app.db.models import AuditEvent, ChatMessage, Connector, Conversation, DebugRun, Document, IssueLink, Postmortem
from app.db.session import SessionLocal
from app.privacy.project import sanitize_project_text

FOOTER = "_Created with DevLens. Names and secrets are redacted._"
MAX_EVIDENCE = 4
MAX_TITLE = 200


class DraftError(ValueError):
    """The thing to draft from doesn't exist or can't be used. Safe to show."""


class FilingError(ValueError):
    """Filing was refused. `status` is the HTTP status to answer with; the message is safe to show."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


async def issue_targets(session, project_id: str) -> list[Connector]:
    """The project's connected GitHub repositories and Jira sites, where issues can be filed."""
    return list((await session.scalars(
        select(Connector).where(Connector.project_id == project_id, Connector.kind.in_(("github", "jira")),
                                Connector.secret.is_not(None)).order_by(Connector.kind, Connector.created_at)
    )).all())


async def links_for(session, project_id: str, source_kind: str, source_id: str) -> list[IssueLink]:
    return list((await session.scalars(
        select(IssueLink).where(IssueLink.project_id == project_id, IssueLink.source_kind == source_kind,
                                IssueLink.source_id == source_id).order_by(IssueLink.created_at)
    )).all())


async def target(session, project_id: str, connector_id: str) -> Connector:
    c = await session.scalar(select(Connector).where(Connector.id == connector_id, Connector.project_id == project_id))
    if c is None or c.kind not in ("github", "jira") or not c.secret:
        raise FilingError(404, "Pick a connected GitHub repository or Jira site.")
    return c


async def file_reviewed(
    *, project_id: str, user_id: str, connector_id: str, title: str, body: str, labels: list[str],
    source_kind: str, source_id: str, item: int = -1, jira_project: str | None = None,
    jira_issue_type: str | None = None, allow_duplicate: bool = False,
) -> IssueLink:
    """File a draft a person reviewed (the Create issue button, or an approved agent action).

    The source must exist and be theirs to file from, filing the same thing to the same place
    twice needs allow_duplicate, the text is redacted again before it leaves, and the result is
    remembered and audited.
    """
    async with SessionLocal() as session:
        connector = await target(session, project_id, connector_id)
        try:
            await draft(session, project_id=project_id, user_id=user_id, source_kind=source_kind,
                        source_id=source_id, item=item)
        except DraftError as exc:
            raise FilingError(404, str(exc))
        if not allow_duplicate:
            twin = next((link for link in await links_for(session, project_id, source_kind, source_id)
                         if link.item == item and link.connector_id == connector.id), None)
            if twin:
                raise FilingError(409, f"Already filed as {twin.key}: {twin.url}")
    title = (await sanitize_project_text(project_id, title.strip()))[:MAX_TITLE]
    text = await sanitize_project_text(project_id, body.strip())
    labels = [label for label in [(await sanitize_project_text(project_id, x.strip()))[:50] for x in labels] if label]
    try:
        made = await create(connector, title=title, body=text, labels=labels,
                            jira_project=jira_project, jira_issue_type=jira_issue_type)
    except (ConnectorError, ValueError) as exc:
        raise FilingError(422, str(exc))
    async with SessionLocal() as session:
        link = IssueLink(
            project_id=project_id, connector_id=connector.id, source_kind=source_kind, source_id=source_id,
            item=item, provider=connector.kind, key=made["key"], url=made["url"], title=title[:300], created_by=user_id,
        )
        session.add(link)
        session.add(AuditEvent(project_id=project_id, user_id=user_id, action="issue_created",
                               details={"provider": connector.kind, "key": made["key"], "source_kind": source_kind}))
        await session.commit()
        await session.refresh(link)
    return link


def _link(project_id: str, path: str) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/projects/{project_id}/{path}"


def _title(text: str) -> str:
    text = " ".join((text or "").split())
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return (first if len(first) >= 10 else text)[:MAX_TITLE].rstrip(" .") or "Follow-up from DevLens"


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.strip().splitlines() if line.strip())


async def _titles(session, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    return dict((await session.execute(select(Document.id, Document.title).where(Document.id.in_(ids)))).all())


async def draft(session, *, project_id: str, user_id: str, source_kind: str, source_id: str, item: int) -> dict:
    if source_kind == "debug_run":
        return await _draft_debug(session, project_id, source_id, item)
    if source_kind == "chat_message":
        return await _draft_chat(session, project_id, user_id, source_id)
    if source_kind == "postmortem":
        return await _draft_postmortem(session, project_id, source_id, item)
    raise DraftError("Unknown source.")


async def _draft_debug(session, project_id: str, run_id: str, item: int) -> dict:
    run = await session.scalar(select(DebugRun).where(DebugRun.id == run_id, DebugRun.project_id == project_id))
    if run is None or not run.report:
        raise DraftError("That debug analysis has no report to file.")
    report = run.report
    causes = report.get("likely_causes") or []
    if item >= len(causes):
        raise DraftError("That cause isn't in the report.")
    chosen = [causes[item]] if item >= 0 else causes
    titles = await _titles(session, [e["document_id"] for c in chosen for e in c.get("evidence", [])])

    parts = [f"## What's happening\n{run.sanitized_question.strip()}"]
    if item < 0 and report.get("summary"):
        parts.append(f"## Summary\n{report['summary'].strip()}")
    for c in chosen:
        checked = " and checked against its evidence" if c.get("claim_check") == "supported" else ""
        block = [f"## Likely cause ({round(100 * float(c.get('confidence') or 0))}% confidence{checked})",
                 c.get("cause", "").strip()]
        if c.get("explanation"):
            block.append(c["explanation"].strip())
        evidence = c.get("evidence", [])[:MAX_EVIDENCE]
        if evidence:
            block.append("**Evidence**\n" + "\n\n".join(
                f"{_quote(e['excerpt'])}\n— _{titles.get(e['document_id']) or e.get('title') or 'source'}_" for e in evidence
            ))
        parts.append("\n\n".join(block))
    for heading, key in (("Suggested fixes", "suggested_fixes"), ("How to verify", "verification_steps")):
        if report.get(key):
            parts.append(f"## {heading}\n" + "\n".join(f"- {x}" for x in report[key]))
    parts.append(f"---\nFrom a DevLens debug analysis on {run.created_at:%Y-%m-%d}: {_link(project_id, 'history')}\n{FOOTER}")
    title = chosen[0].get("cause", "") if item >= 0 else (report.get("summary") or run.sanitized_question)
    return {"title": _title(title), "body": "\n\n".join(parts)}


async def _draft_chat(session, project_id: str, user_id: str, message_id: str) -> dict:
    row = (await session.execute(
        select(ChatMessage, Conversation)
        .join(Conversation, Conversation.id == ChatMessage.conversation_id)
        .where(ChatMessage.id == message_id, Conversation.project_id == project_id)
    )).first()
    # Chats are private: only the person who had the conversation can file from it.
    if row is None or row[1].user_id != user_id or row[0].role != "assistant":
        raise DraftError("That chat answer isn't available.")
    message, conversation = row
    question = await session.scalar(
        select(ChatMessage.content)
        .where(ChatMessage.conversation_id == conversation.id, ChatMessage.role == "user",
               ChatMessage.created_at <= message.created_at)
        .order_by(ChatMessage.created_at.desc()).limit(1)
    )
    sources = list(dict.fromkeys(c.get("title") for c in message.citations or [] if c.get("title")))
    parts = []
    if question:
        parts.append(f"## Question\n{question.strip()}")
    parts.append(f"## What DevLens found\n{message.content.strip()}")
    if sources:
        parts.append("## Sources\n" + "\n".join(f"- {s}" for s in sources[:8]))
    parts.append(f"---\nFrom a DevLens chat: {_link(project_id, f'chat/{conversation.id}')}\n{FOOTER}")
    return {"title": _title(question or message.content), "body": "\n\n".join(parts)}


async def _draft_postmortem(session, project_id: str, postmortem_id: str, item: int) -> dict:
    pm = await session.scalar(select(Postmortem).where(Postmortem.id == postmortem_id, Postmortem.project_id == project_id))
    if pm is None:
        raise DraftError("That postmortem doesn't exist.")
    items = pm.action_items or []
    if item >= len(items):
        raise DraftError("That action item isn't in the postmortem.")
    parts = []
    if item >= 0:
        parts.append(f"Follow-up from the postmortem **{pm.title}**:\n\n{items[item]['text']}")
    for heading, value in (("Summary", pm.summary), ("Root cause", pm.root_cause), ("How it was fixed", pm.resolution)):
        if (value or "").strip():
            parts.append(f"## {heading}\n{value.strip()}")
    if item < 0 and items:
        parts.append("## Action items\n" + "\n".join(f"- [{'x' if a.get('done') else ' '}] {a['text']}" for a in items))
    parts.append(f"---\nPostmortem: {_link(project_id, f'postmortems/{pm.id}')}\n{FOOTER}")
    title = items[item]["text"] if item >= 0 else f"Postmortem: {pm.title}"
    return {"title": _title(title), "body": "\n\n".join(parts)}


# --- Jira's rich text (Atlassian Document Format) ----------------------------------------------

def _inline(text: str) -> list[dict]:
    """Plain text with **bold**, _italic_ and `code` marks, and bare links."""
    nodes = []
    for part in re.split(r"(\*\*[^*]+\*\*|`[^`]+`|_[^_]+_|https?://\S+)", text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            nodes.append({"type": "text", "text": part[2:-2], "marks": [{"type": "strong"}]})
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            nodes.append({"type": "text", "text": part[1:-1], "marks": [{"type": "code"}]})
        elif part.startswith("_") and part.endswith("_") and len(part) > 2:
            nodes.append({"type": "text", "text": part[1:-1], "marks": [{"type": "em"}]})
        elif part.startswith(("http://", "https://")):
            nodes.append({"type": "text", "text": part, "marks": [{"type": "link", "attrs": {"href": part}}]})
        else:
            nodes.append({"type": "text", "text": part})
    return nodes


def _paragraph(lines: list[str]) -> dict:
    content = []
    for i, line in enumerate(lines):
        if i:
            content.append({"type": "hardBreak"})
        content += _inline(line)
    return {"type": "paragraph", "content": content}


def to_adf(markdown: str) -> dict:
    """The Markdown subset drafts use: headings, paragraphs, bullet and task lists, quotes, rules, code blocks."""
    blocks: list[dict] = []
    lines = markdown.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif line.startswith("```"):
            code = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            blocks.append({"type": "codeBlock", "content": [{"type": "text", "text": "\n".join(code)}] if code else []})
        elif m := re.match(r"(#{1,6})\s+(.*)", line):
            blocks.append({"type": "heading", "attrs": {"level": min(len(m.group(1)) + 1, 6)}, "content": _inline(m.group(2))})
            i += 1
        elif line.strip() == "---":
            blocks.append({"type": "rule"})
            i += 1
        elif line.startswith("- "):
            items = []
            while i < len(lines) and lines[i].startswith("- "):
                text = re.sub(r"^- (\[[ x]\] )?", "", lines[i])  # the bullet, and a checkbox if any
                items.append({"type": "listItem", "content": [_paragraph([text])]})
                i += 1
            blocks.append({"type": "bulletList", "content": items})
        elif line.startswith(">"):
            quoted = []
            while i < len(lines) and lines[i].startswith(">"):
                quoted.append(lines[i][1:].lstrip())
                i += 1
            blocks.append({"type": "blockquote", "content": [_paragraph(quoted)]})
        else:
            para = []
            while i < len(lines) and lines[i].strip() and not re.match(r"(#{1,6}\s|- |>|```|---$)", lines[i]):
                para.append(lines[i])
                i += 1
            blocks.append(_paragraph(para))
    return {"type": "doc", "version": 1, "content": blocks}


# --- Filing ----------------------------------------------------------------------------------

def _write_refused(exc: ConnectorError, provider: str, oauth: bool) -> ConnectorError:
    if exc.status in (401, 403):
        if provider == "github":
            how = ("give the DevLens GitHub App Issues: Read and write (the installation's owner then accepts it)"
                   if oauth else "give the token Issues: Read and write")
        else:
            how = ("reconnect Jira (Edit → Sign in again) so DevLens can ask for permission to create issues"
                   if oauth else "use an account that can create issues in that project")
        return ConnectorError(f"{'GitHub' if provider == 'github' else 'Jira'} refused to create the issue: {how}.",
                              status=exc.status)
    return exc


async def create(connector: Connector, *, title: str, body: str, labels: list[str],
                 jira_project: str | None, jira_issue_type: str | None) -> dict:
    """Files the issue. Returns {"key", "url"}."""
    secret = secrets.decrypt(connector.secret)
    if connector.kind == "github":
        repo = github._repo(connector.config)
        try:
            async with await github.client(secret) as gh:
                payload = {"title": title, "body": body, **({"labels": labels} if labels else {})}
                issue = (await gh.request("POST", f"/repos/{repo}/issues", json=payload)).json()
        except ConnectorError as exc:
            raise _write_refused(exc, "github", bool(secret.get("installation_id")))
        return {"key": f"#{issue['number']}", "url": issue["html_url"]}
    if connector.kind == "jira":
        if not jira_project or not jira_issue_type:
            raise ConnectorError("Pick the Jira project and issue type.")
        fields = {"project": {"key": jira_project}, "summary": title, "issuetype": {"name": jira_issue_type},
                  "description": to_adf(body)}
        if labels:
            # Jira labels can't contain spaces.
            fields["labels"] = [re.sub(r"\s+", "-", label) for label in labels]
        try:
            async with await jira._client(connector.config, secret) as j:
                issue = (await j.request("POST", "/rest/api/3/issue", json={"fields": fields})).json()
        except ConnectorError as exc:
            raise _write_refused(exc, "jira", bool(secret.get("refresh_token")))
        finally:
            await _keep_rotated_tokens(connector, secret)
        site = (connector.config.get("site") or "").rstrip("/")
        return {"key": issue["key"], "url": f"{site}/browse/{issue['key']}"}
    raise ConnectorError("Issues can be created in GitHub or Jira only.")


async def _keep_rotated_tokens(connector: Connector, secret: dict) -> None:
    from app.connectors.sync import save_secret_if_changed

    try:
        before = secrets.decrypt(connector.secret)
    except ValueError:
        return
    await save_secret_if_changed(connector.id, before, secret)


async def jira_projects(connector: Connector) -> list[dict]:
    """Projects the account can create issues in, with their (non-subtask) issue types."""
    secret = secrets.decrypt(connector.secret)
    try:
        async with await jira._client(connector.config, secret) as j:
            data = await j.json("/rest/api/3/project/search", params={"maxResults": 100, "expand": "issueTypes"})
    finally:
        await _keep_rotated_tokens(connector, secret)
    return [
        {"key": p["key"], "name": p["name"],
         "issue_types": [t["name"] for t in p.get("issueTypes", []) if not t.get("subtask")]}
        for p in data.get("values", [])
    ]

