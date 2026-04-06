"""FastAPI dependency injection providers.

Centralises shared dependencies (database sessions, settings) so that
route handlers declare what they need in their signatures and FastAPI
resolves the dependency graph automatically.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession

from src.config import Settings, get_settings
from src.db.session import get_session as _get_session


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield a database session scoped to the current request.

    The session commits on success and rolls back on error, then
    closes to return the connection to the pool.
    """
    async with _get_session() as session:
        yield session


def get_app_settings() -> Settings:
    """Return the cached application settings singleton."""
    return get_settings()
