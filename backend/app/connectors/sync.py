"""Running a connector: fetch what changed, redact it, and index it like an import.

Synced content has no review step: an admin adding the connector consents for the
project, and everything still passes the Privacy Gateway before it's stored or embedded.
Each item is stored as it's done, so an interrupted sync keeps its progress, and items
whose text hasn't changed are skipped without redacting or embedding them again.
"""
import asyncio
import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert

from app.ai.usage import usage_scope
from app.connectors import code, gdrive, github, jira, secrets, slack
from app.connectors.base import ConnectorError, Item, SyncResult
from app.core import jobs
from app.core.config import settings
from app.db.models import AuditEvent, Chunk, Connector, Document, ProjectNameHash
from app.db.session import SessionLocal
from app.notifications.service import members, notify
from app.knowledge.importer import chunk_text, embed_chunks
from app.privacy.project import project_name_hashes
from app.privacy.service import name_hashes, sanitize

logger = logging.getLogger("devlens")


@dataclass(frozen=True)
class Source:
    label: str
    sync: Callable[[dict, dict, dict], Awaitable[SyncResult]]
    test: Callable[[dict, dict], Awaitable[str]]
    # The secret fields it needs, as entered in the UI.
    secret_fields: tuple[str, ...]


SOURCES = {
    "slack": Source("Slack", slack.sync, slack.test, ("token",)),
    "github": Source("GitHub", github.sync, github.test, ("token",)),
    "jira": Source("Jira", jira.sync, jira.test, ("email", "token")),
    "gdrive": Source("Google Drive", gdrive.sync, gdrive.test, ("service_account_json",)),
    "code": Source("Code folder", code.sync_folder, code.test_folder, ()),
}
PROGRESS_EVERY = 10


def content_hash(item: Item) -> str:
    return hashlib.sha256(f"{item.title}\n{item.text}".encode()).hexdigest()


def prepare(item: Item, known_hashes: set[str]) -> tuple[str, str, list[str]]:
    """Redact an item and cut it into chunks. CPU-bound; call it off the event loop."""
    text = item.text[: settings.IMPORT_MAX_BYTES]
    if code.is_code_document(item.source_type):
        # Paths aren't personal data, and NER on code mostly flags identifiers.
        clean = sanitize(text, detect_names=False).text
        return item.title, clean, code.chunk_code(item.title, clean)
    title = sanitize(item.title, known_names=item.names, known_name_hashes=known_hashes,
                     detect_names=item.guess_names).text[:300]
    clean = sanitize(text, known_names=item.names, known_name_hashes=known_hashes, detect_names=item.guess_names).text
    chunks = chunk_text(clean)
    # Later chunks of a long issue or chat say what they belong to, which helps search.
    return title, clean, [c if i == 0 else f"{title} (continued)\n{c}" for i, c in enumerate(chunks)]


async def _progress(connector_id: str, text: str) -> None:
    async with SessionLocal() as session:
        await session.execute(update(Connector).where(Connector.id == connector_id).values(progress=text[:200]))
        await session.commit()


async def store(connector: Connector, result: SyncResult) -> dict[str, int]:
    async with SessionLocal() as session:
        existing = {
            ext: (doc_id, h) for doc_id, ext, h in (await session.execute(
                select(Document.id, Document.external_id, Document.content_hash)
                .where(Document.connector_id == connector.id)
            )).all()
        }
    known = await project_name_hashes(connector.project_id)
    stats = {"added": 0, "updated": 0, "unchanged": 0, "removed": 0}
    total = len(result.items)
    for i, item in enumerate(result.items):
        if i % PROGRESS_EVERY == 0:
            await _progress(connector.id, f"Indexing {i:,} of {total:,}")
        h = content_hash(item)
        doc_id, old_hash = existing.get(item.external_id, (None, None))
        if old_hash == h:
            stats["unchanged"] += 1
            continue
        title, clean, chunks = await asyncio.to_thread(prepare, item, known)
        if not chunks:
            continue
        vectors = await embed_chunks(chunks)
        now = datetime.now(timezone.utc)
        async with SessionLocal() as session:
            if doc_id:
                await session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
                await session.execute(update(Document).where(Document.id == doc_id).values(
                    title=title, source_type=item.source_type, sanitized_content=clean,
                    url=item.url, content_hash=h, updated_at=now,
                ))
            else:
                document = Document(
                    project_id=connector.project_id, connector_id=connector.id, external_id=item.external_id,
                    source_type=item.source_type, title=title, sanitized_content=clean, url=item.url,
                    content_hash=h, created_by=connector.created_by, updated_at=now,
                )
                session.add(document)
                await session.flush()
                doc_id = document.id
            session.add_all(
                Chunk(document_id=doc_id, project_id=connector.project_id, position=n, content=c, embedding=v)
                for n, (c, v) in enumerate(zip(chunks, vectors))
            )
            if item.names:
                await session.execute(
                    insert(ProjectNameHash)
                    .values([{"project_id": connector.project_id, "name_hash": nh} for nh in name_hashes(item.names)])
                    .on_conflict_do_nothing()
                )
            await session.commit()
        existing[item.external_id] = (doc_id, h)
        stats["updated" if old_hash else "added"] += 1

    if result.complete:
        present = {item.external_id for item in result.items} | result.keep
        gone = [
            doc_id for ext, (doc_id, _) in existing.items()
            if ext.startswith(result.complete) and ext not in present
        ]
        if gone:
            async with SessionLocal() as session:
                await session.execute(delete(Document).where(Document.id.in_(gone)))
                await session.commit()
        stats["removed"] = len(gone)
    return stats


def summary(stats: dict[str, int], skipped: list[str] | None = None) -> str:
    parts = [f"{stats[k]:,} {k}" for k in ("added", "updated", "removed") if stats[k]]
    text = ", ".join(parts) + f" ({stats['unchanged']:,} unchanged)" if parts else "Up to date"
    if skipped:
        # Shown on the connector card; the first few say why.
        text += f". Skipped {len(skipped)}: " + "; ".join(skipped[:3]) + ("…" if len(skipped) > 3 else "")
    return text[:200]


async def run(connector_id: str) -> None:
    async with SessionLocal() as session:
        connector = await session.get(Connector, connector_id)
        if connector is None:
            return  # deleted while queued
        if SOURCES[connector.kind].secret_fields and not connector.secret:
            # Disconnected while queued: nothing to do. Only if it still is, though: a reconnect in
            # the meantime queued a sync that this job (holding the job id) must now carry out.
            done = await session.execute(
                update(Connector).where(Connector.id == connector_id, Connector.secret.is_(None))
                .values(status="idle", progress=None)
            )
            await session.commit()
            if done.rowcount:
                return
            await session.refresh(connector)
        connector.status, connector.progress, connector.last_error = "syncing", "Fetching…", None
        await session.commit()
        session.expunge(connector)

    status, error, progress, cursor = "error", None, None, connector.cursor
    secret: dict = {}
    before: dict = {}
    try:
        source = SOURCES[connector.kind]
        if source.secret_fields and not connector.secret:
            raise ConnectorError("Disconnected. Reconnect it (Edit) before syncing.")
        secret = secrets.decrypt(connector.secret)
        before = dict(secret)
        result = await source.sync(connector.config, secret, connector.cursor or {})
        with usage_scope(project_id=connector.project_id, user_id=connector.created_by, feature="sync", ref_id=connector_id):
            stats = await store(connector, result)
        status, cursor, progress = "ok", result.cursor, summary(stats, result.skipped)
        async with SessionLocal() as session:
            session.add(AuditEvent(
                project_id=connector.project_id, user_id="system", action="connector_synced",
                details={"connector_id": connector_id, "kind": connector.kind, **stats},
            ))
            await session.commit()
    except (ConnectorError, ValueError) as exc:
        error = str(exc)
    except Exception as exc:
        logger.exception("Connector sync failed")
        error = f"The sync failed unexpectedly ({type(exc).__name__}). It will be retried."
    finally:
        # Saved even when the sync failed: a rotated refresh token is the only one that still works.
        await save_secret_if_changed(connector_id, before, secret)
        async with SessionLocal() as session:
            values = {"status": status, "last_error": error and error[:500], "progress": progress, "cursor": cursor}
            if status == "ok":
                values["last_synced_at"] = datetime.now(timezone.utc)
            await session.execute(update(Connector).where(Connector.id == connector_id).values(**values))
            await session.commit()
            failed_connector = await session.get(Connector, connector_id) if status == "error" else None
        if failed_connector is not None:
            await notify(await members(failed_connector.project_id, min_role="admin"), kind="sync_failed",
                         project_id=failed_connector.project_id, title=f"Sync failed: {failed_connector.name}",
                         body=error, link=f"/projects/{failed_connector.project_id}/connectors")


async def save_secret_if_changed(connector_id: str, before: dict, after: dict) -> None:
    """Keep refreshed OAuth tokens. Atlassian's refresh tokens rotate: losing the new one disconnects Jira."""
    if after and after != before:
        async with SessionLocal() as session:
            await session.execute(
                # Not onto a connector that was disconnected meanwhile.
                update(Connector).where(Connector.id == connector_id, Connector.secret.is_not(None))
                .values(secret=secrets.encrypt(after))
            )
            await session.commit()


async def start(connector_id: str) -> None:
    async with SessionLocal() as session:
        await session.execute(
            update(Connector).where(Connector.id == connector_id, Connector.status != "syncing")
            .values(status="queued", progress=None)
        )
        await session.commit()
    await jobs.enqueue("sync_connector", connector_id, job_id=f"sync:{connector_id}")


async def queue_due() -> int:
    """Queue every auto-syncing connector whose last sync is older than the interval."""
    due_before = datetime.now(timezone.utc) - timedelta(minutes=settings.CONNECTOR_SYNC_MINUTES)
    async with SessionLocal() as session:
        ids = (await session.scalars(
            select(Connector.id).where(
                Connector.auto_sync.is_(True),
                Connector.status.in_(("idle", "ok", "error")),
                (Connector.last_synced_at.is_(None)) | (Connector.last_synced_at < due_before),
            )
        )).all()
    for connector_id in ids:
        await start(connector_id)
    return len(ids)
