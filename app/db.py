from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.models import Base


def build_engine(url: str | None = None):
    target = url or settings.database_url
    if not target:
        raise RuntimeError("no database URL: pass database_url or set OPS_DATABASE_URL")
    if target.startswith("postgresql"):
        # Pooling matters with PostgreSQL: each connect+preamble is a full round trip set.
        return create_async_engine(target, pool_size=5, max_overflow=10, pool_pre_ping=True, pool_recycle=1800, future=True)
    # SQLite (tests) keeps NullPool so every test gets a pristine file-backed connection.
    return create_async_engine(target, poolclass=NullPool, future=True)


def build_sessionmaker(engine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class Database:
    """Small container so the app factory can be re-used by tests with their own engine."""

    def __init__(self, url: str | None = None) -> None:
        # The engine is created lazily: importing the app must work without a database URL
        # (OpenAPI export, static checks), and a missing URL fails at the first real use.
        self._url = url
        self._engine = None
        self._sessionmaker = None

    @property
    def engine(self):
        if self._engine is None:
            self._engine = build_engine(self._url)
        return self._engine

    @property
    def sessionmaker(self):
        if self._sessionmaker is None:
            self._sessionmaker = build_sessionmaker(self.engine)
        return self._sessionmaker

    async def create_all(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.commit()

    async def dispose(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.sessionmaker() as session:
            yield session