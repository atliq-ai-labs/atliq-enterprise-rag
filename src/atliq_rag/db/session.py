"""Database access: a SQLAlchemy async engine for the service's own tables and a psycopg pool for the engine."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

__all__ = ["Database", "ensure_selector_event_loop"]


def ensure_selector_event_loop() -> None:
    """psycopg's async mode cannot run on the Windows proactor loop: use the selector loop there."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


class Database:
    """Holds the engine, the session factory and the pool shared by every collection's index."""

    def __init__(self, sqlalchemy_url: str, dsn: str, pool_size: int = 8) -> None:
        self.dsn = dsn
        self.engine: AsyncEngine = create_async_engine(
            sqlalchemy_url, pool_size=pool_size, max_overflow=4, pool_pre_ping=True
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self._pool_size = pool_size
        self._pool: Any = None

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """A session whose transaction is committed on success and rolled back on an error."""
        async with self.sessions() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def pool(self) -> Any:
        """The psycopg connection pool the engine's indexes share (opened on first use)."""
        if self._pool is None:
            from psycopg.rows import dict_row
            from psycopg_pool import AsyncConnectionPool

            pool = AsyncConnectionPool(
                self.dsn, min_size=1, max_size=self._pool_size, kwargs={"row_factory": dict_row}, open=False
            )
            await pool.open(wait=True, timeout=15)
            self._pool = pool
        return self._pool

    async def ping(self) -> bool:
        """Whether the database answers a trivial query."""
        from sqlalchemy import text

        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            return False
        return True

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
        await self.engine.dispose()
