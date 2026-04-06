"""FastAPI application factory.

Uses a factory pattern so that test fixtures can create isolated
application instances with different configurations.  The lifespan
context manager handles database engine startup and shutdown.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.api.routes import audit, health, pipeline
from src.config import configure_logging, get_settings
from src.db.session import close_engine, init_engine


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage application lifecycle: database engine up on start, down on stop."""
    settings = get_settings()
    configure_logging(settings.log_level)
    init_engine(settings.database_url)
    yield
    await close_engine()


def create_app() -> FastAPI:
    """Build the FastAPI application with all routes and middleware.

    Separated into a factory so that:
    - Tests can create apps with overridden settings
    - Uvicorn can use --factory mode for zero-downtime reloads
    """
    app = FastAPI(
        title="Agentic Data Pipeline",
        description="Autonomous pipeline orchestration with Claude-powered agents",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.include_router(health.router)
    app.include_router(pipeline.router)
    app.include_router(audit.router)

    return app
