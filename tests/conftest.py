"""Shared test fixtures.

Provides mock settings, database session overrides, and a test
FastAPI client so that tests run without external dependencies
(no real database, no real Claude API).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.config import Settings
from src.models.audit import AgentDecision, AuditLog
from src.models.pipeline import PipelineRun, PipelineStage


@pytest.fixture
def mock_settings() -> Settings:
    """Create a Settings instance with test values.

    Uses fake credentials so tests never accidentally hit real services.
    """
    return Settings(
        database_url="postgresql+asyncpg://test:test@localhost:5432/test_db",
        database_url_sync="postgresql+psycopg2://test:test@localhost:5432/test_db",
        anthropic_api_key="sk-ant-test-fake-key-for-testing-only",
        log_level="DEBUG",
        pipeline_max_retries=3,
        pipeline_retry_delay_seconds=1,
        guardrail_approval_required_actions=["column_drop", "type_change", "backfill"],
    )


@pytest.fixture
def sample_run_id() -> uuid.UUID:
    """Deterministic run ID for test reproducibility."""
    return uuid.UUID("12345678-1234-5678-1234-567812345678")


@pytest.fixture
def sample_pipeline_run(sample_run_id: uuid.UUID) -> PipelineRun:
    """Create a sample pipeline run for testing."""
    run = PipelineRun(
        id=sample_run_id,
        source_name="test_source",
        status="pending",
        config_snapshot={"source_name": "test_source"},
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    return run


@pytest.fixture
def sample_agent_decision(sample_run_id: uuid.UUID) -> AgentDecision:
    """Create a sample agent decision for testing."""
    return AgentDecision(
        id=uuid.uuid4(),
        run_id=sample_run_id,
        stage_name="validate",
        agent_type="schema_drift",
        action_type="schema_mapping",
        guardrail_tier=1,
        status="pending",
        analysis={"added_columns": {"new_col": "varchar"}},
        reasoning="Test reasoning",
        proposed_fix={"operation": "add_columns", "columns": {"new_col": "varchar"}},
        confidence=0.95,
        created_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def mock_db_session() -> AsyncMock:
    """Create a mock async database session.

    The mock supports add(), flush(), commit(), and basic query patterns
    used across the application.
    """
    session = AsyncMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.close = AsyncMock()
    session.execute = AsyncMock()
    session.refresh = AsyncMock()
    return session


@pytest.fixture
def mock_anthropic_client() -> MagicMock:
    """Create a mock Anthropic client that returns structured JSON.

    Returns a realistic-looking response so that agent decision logic
    can be tested without hitting the real API.
    """
    client = MagicMock()
    mock_content = MagicMock()
    mock_content.text = '{"action_type": "schema_mapping", "reasoning": "Test reasoning", "proposed_fix": {"operation": "add_columns"}, "confidence": 0.9}'
    mock_response = MagicMock()
    mock_response.content = [mock_content]
    client.messages.create.return_value = mock_response
    return client


@pytest.fixture
async def test_app() -> FastAPI:
    """Create a FastAPI test application with mocked dependencies.

    Overrides the database session dependency so that no real
    database connection is needed during tests.
    """
    from src.api.app import create_app
    from src.api.dependencies import get_db_session

    app = create_app()

    mock_session = AsyncMock()
    mock_session.execute = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.flush = AsyncMock()
    mock_session.commit = AsyncMock()
    mock_session.rollback = AsyncMock()
    mock_session.close = AsyncMock()

    async def override_get_db() -> AsyncGenerator[AsyncMock, None]:
        yield mock_session

    app.dependency_overrides[get_db_session] = override_get_db
    return app


@pytest.fixture
async def test_client(test_app: FastAPI) -> AsyncGenerator[AsyncClient, None]:
    """Create an async test client for the FastAPI application."""
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
