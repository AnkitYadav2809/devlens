"""PostgreSQL checkpointer for the debug graph, and its retention policy.

Checkpoints hold the sanitized question, retrieved evidence and model output, so
they are kept no longer than needed:
- a run's checkpoints are deleted as soon as the run finishes;
- deleting a run deletes its checkpoints;
- an hourly sweep deletes whatever is left after CHECKPOINT_RETENTION_HOURS
  (runs that crashed mid-graph) and marks those runs abandoned.

They are also encrypted (AES-256-GCM, key from CHECKPOINT_SECRET_KEY, or derived from JWT_SECRET
when that's empty). The data in them is already redacted; this is defense in depth for database
dumps and backups. Two parts of LangGraph's storage are covered:
- everything it serializes (lists, dicts, pending writes) goes through EncryptedSerializer;
- plain values it would otherwise keep as readable JSON in the checkpoint row (strings such as
  the question) are wrapped first, so they're serialized and encrypted too.
Numbers, booleans and None stay inline: counters and flags, not content. Checkpoints written
before encryption was added are still read. If the key changes, older checkpoints can't be read:
those runs simply can't be resumed.
"""
import hashlib
import os
from typing import Any
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.base import CipherProtocol
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text, update

from app.core.config import settings
from app.db.models import DebugRun
from app.db.session import SessionLocal


def _conninfo() -> str:
    # psycopg wants a plain libpq URL, without SQLAlchemy's "+driver" suffix.
    return settings.DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)


class CheckpointUnreadable(Exception):
    """A checkpoint encrypted with a different key (CHECKPOINT_SECRET_KEY or JWT_SECRET changed)."""


def _key() -> bytes:
    material = settings.CHECKPOINT_SECRET_KEY or f"devlens-checkpoints:{settings.JWT_SECRET}"
    return hashlib.sha256(material.encode()).digest()


class _AesGcm(CipherProtocol):
    NAME = "aesgcm"

    def __init__(self, key: bytes):
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: bytes) -> tuple[str, bytes]:
        nonce = os.urandom(12)
        return self.NAME, nonce + self._aead.encrypt(nonce, plaintext, None)

    def decrypt(self, ciphername: str, ciphertext: bytes) -> bytes:
        if ciphername != self.NAME:
            raise CheckpointUnreadable(f"unknown cipher {ciphername}")
        try:
            return self._aead.decrypt(ciphertext[:12], ciphertext[12:], None)
        except InvalidTag:
            raise CheckpointUnreadable("checkpoint key changed") from None


class _Text:
    """A string channel value on its way to the encrypted serializer instead of plain JSON."""

    __slots__ = ("value",)

    def __init__(self, value: str):
        self.value = value


class _Serializer(EncryptedSerializer):
    def dumps_typed(self, obj: Any) -> tuple[str, bytes]:
        # Unwrapped here, so it reads back as the plain string the graph wrote.
        return super().dumps_typed(obj.value if isinstance(obj, _Text) else obj)


def checkpoint_serializer(key: bytes | None = None) -> EncryptedSerializer:
    return _Serializer(_AesGcm(key or _key()), JsonPlusSerializer())


class EncryptedPostgresSaver(AsyncPostgresSaver):
    async def aput(self, config, checkpoint, metadata, new_versions):
        values = checkpoint["channel_values"]
        texts = [k for k, v in values.items() if isinstance(v, str)]
        if texts:
            checkpoint = {**checkpoint, "channel_values": {
                k: _Text(v) if k in texts else v for k, v in values.items()
            }}
            # Write their blob even if unchanged since the last checkpoint: one written before
            # encryption kept them inline, so there may be no blob for this version yet. An
            # existing blob is left as it is (ON CONFLICT DO NOTHING).
            versions = checkpoint["channel_versions"]
            new_versions = {**{k: versions[k] for k in texts if k in versions}, **new_versions}
        return await super().aput(config, checkpoint, metadata, new_versions)


@asynccontextmanager
async def open_checkpointer():
    async with AsyncConnectionPool(
        _conninfo(),
        max_size=10,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    ) as pool:
        saver = EncryptedPostgresSaver(pool, serde=checkpoint_serializer())
        # LangGraph manages its own checkpoint tables; these are not in Alembic.
        await saver.setup()
        yield saver


async def sweep_checkpoints(saver: AsyncPostgresSaver) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.CHECKPOINT_RETENTION_HOURS)
    # Approvals nobody decided in time expire first, so their paused runs stop waiting.
    from app.actions.service import expire_stale

    await expire_stale()
    async with SessionLocal() as session:
        await session.execute(
            update(DebugRun)
            .where(DebugRun.status == "running", DebugRun.created_at < cutoff)
            .values(status="abandoned")
        )
        # Orphans (no run row) are included in case a run was deleted mid-sweep.
        thread_ids = (await session.scalars(
            text(
                "SELECT DISTINCT c.thread_id FROM checkpoints c "
                "LEFT JOIN debug_runs r ON r.id = c.thread_id "
                "WHERE r.id IS NULL OR r.created_at < :cutoff"
            ),
            {"cutoff": cutoff},
        )).all()
        await session.commit()
    for thread_id in thread_ids:
        await saver.adelete_thread(thread_id)
    return len(thread_ids)
