from collections.abc import AsyncIterator

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"

engine = create_async_engine(settings.DATABASE_URL, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def run_migrations() -> None:
    config = Config(str(ALEMBIC_INI))
    config.attributes["configure_logger"] = False
    # alembic/env.py calls asyncio.run(), so it needs a thread without a running event loop.
    await asyncio.to_thread(command.upgrade, config, "head")


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
