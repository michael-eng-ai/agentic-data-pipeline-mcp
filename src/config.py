"""Application configuration via pydantic-settings.

Centralizes all environment-driven configuration so that no module
needs to read os.environ directly.  Secrets never have defaults --
the app refuses to start if they are missing.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import ClassVar

import structlog
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Root settings loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # -- Database --------------------------------------------------------
    database_url: str = Field(
        ...,
        description="Async database URL (postgresql+asyncpg://...)",
    )
    database_url_sync: str = Field(
        default="",
        description="Sync database URL for Airflow/migrations (postgresql+psycopg2://...)",
    )

    # -- Anthropic -------------------------------------------------------
    anthropic_api_key: str = Field(
        ...,
        description="Anthropic API key -- never logged or serialised",
    )

    # -- Application -----------------------------------------------------
    log_level: str = Field(default="INFO")
    pipeline_max_retries: int = Field(default=3, ge=1, le=20)
    pipeline_retry_delay_seconds: int = Field(default=5, ge=1)

    # -- Guardrails ------------------------------------------------------
    guardrail_approval_required_actions: list[str] = Field(
        default_factory=lambda: [
            "column_drop",
            "type_change",
            "backfill",
            "table_drop",
            "production_overwrite",
        ],
    )

    # -- MCP Server ------------------------------------------------------
    mcp_server_host: str = Field(default="0.0.0.0")
    mcp_server_port: int = Field(default=8001)

    # -- FastAPI ---------------------------------------------------------
    api_host: str = Field(default="0.0.0.0")
    api_port: int = Field(default=8000)

    # -- Airflow ---------------------------------------------------------
    airflow_api_url: str = Field(default="http://localhost:8080")

    # -- Constants (not from env) ----------------------------------------
    CLAUDE_MODEL: ClassVar[str] = "claude-sonnet-4-20250514"

    @field_validator("guardrail_approval_required_actions", mode="before")
    @classmethod
    def split_comma_separated(cls, value: str | list[str]) -> list[str]:
        """Accept both comma-separated strings and actual lists."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached singleton of the application settings."""
    return Settings()  # type: ignore[call-arg]


def configure_logging(level: str = "INFO") -> None:
    """Set up structlog with JSON output for production observability.

    Uses structlog processors that produce machine-readable JSON so that
    log aggregators (Datadog, ELK, CloudWatch) can index fields directly.
    """
    log_level = getattr(logging, level.upper(), logging.INFO)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.StackInfoRenderer(),
            structlog.dev.set_exc_info,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
