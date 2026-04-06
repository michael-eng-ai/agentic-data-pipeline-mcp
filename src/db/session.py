"""SQLAlchemy async session management.

Provides a single async engine and session factory used across the
application.  The contextmanager pattern ensures sessions are always
properly closed, even on error paths.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def init_engine(database_url: str) -> AsyncEngine:
    """Create the global async engine once.

    Kept separate from get_session so that startup code can call it
    eagerly and fail fast if the database is unreachable.
    """
    global _engine, _session_factory  # noqa: PLW0603
    _engine = create_async_engine(
        database_url,
        pool_size=10,
        max_overflow=5,
        pool_pre_ping=True,
        echo=False,
    )
    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    return _engine


def get_engine() -> AsyncEngine:
    """Return the initialised engine or raise if init_engine was not called."""
    if _engine is None:
        raise RuntimeError("Database engine not initialised -- call init_engine() first")
    return _engine


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield a transactional async session.

    Commits on clean exit, rolls back on exception, and always closes
    the session to return the connection to the pool.
    """
    if _session_factory is None:
        raise RuntimeError("Session factory not initialised -- call init_engine() first")

    session = _session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def close_engine() -> None:
    """Dispose of the engine connection pool during shutdown."""
    global _engine, _session_factory  # noqa: PLW0603
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
