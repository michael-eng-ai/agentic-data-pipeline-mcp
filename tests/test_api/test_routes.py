"""Tests for FastAPI API routes.

Validates health checks, pipeline trigger/status endpoints, and
audit query endpoints with mocked database sessions.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient

from src.models.audit import AgentDecision
from src.models.pipeline import PipelineRun, PipelineStage


class TestHealthEndpoint:
    """Test the health check endpoint."""

    @pytest.mark.asyncio
    async def test_health_returns_ok(self, test_client: AsyncClient) -> None:
        """Health endpoint should return 200 with status ok."""
        # Arrange -- no setup needed

        # Act
        response = await test_client.get("/health")

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["version"] == "0.1.0"


class TestPipelineTrigger:
    """Test the pipeline trigger endpoint."""

    @pytest.mark.asyncio
    async def test_trigger_returns_202_accepted(self, test_client: AsyncClient) -> None:
        """Triggering a pipeline should return 202 with run details."""
        # Arrange
        payload = {"source_name": "test_crm", "config": {"key": "value"}}

        # Act
        response = await test_client.post("/pipeline/trigger", json=payload)

        # Assert
        assert response.status_code == 202
        data = response.json()
        assert data["source_name"] == "test_crm"
        assert data["status"] == "pending"
        assert "id" in data

    @pytest.mark.asyncio
    async def test_trigger_rejects_empty_source_name(self, test_client: AsyncClient) -> None:
        """Empty source_name should fail validation."""
        # Arrange
        payload = {"source_name": "", "config": {}}

        # Act
        response = await test_client.post("/pipeline/trigger", json=payload)

        # Assert
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_trigger_with_default_config(self, test_client: AsyncClient) -> None:
        """Trigger without config should use empty dict default."""
        # Arrange
        payload = {"source_name": "minimal_source"}

        # Act
        response = await test_client.post("/pipeline/trigger", json=payload)

        # Assert
        assert response.status_code == 202
        data = response.json()
        assert data["source_name"] == "minimal_source"


class TestPipelineStatus:
    """Test the pipeline status endpoint."""

    @pytest.mark.asyncio
    async def test_status_returns_404_for_unknown_run(self, test_client: AsyncClient) -> None:
        """Querying a non-existent run ID should return 404."""
        # Arrange
        fake_id = str(uuid.uuid4())

        # Act
        response = await test_client.get(f"/pipeline/{fake_id}/status")

        # Assert
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_status_returns_400_for_invalid_uuid(self, test_client: AsyncClient) -> None:
        """Invalid UUID format should return 422."""
        # Arrange -- "not-a-uuid" is not a valid UUID

        # Act
        response = await test_client.get("/pipeline/not-a-uuid/status")

        # Assert
        assert response.status_code == 422


class TestAuditEndpoints:
    """Test audit log query endpoints."""

    @pytest.mark.asyncio
    async def test_list_decisions_returns_empty_list(self, test_client: AsyncClient) -> None:
        """Empty database should return an empty decision list."""
        # Arrange -- mock session returns empty result

        # Act
        response = await test_client.get("/audit/decisions")

        # Assert
        assert response.status_code == 200
        assert response.json() == []

    @pytest.mark.asyncio
    async def test_list_decisions_with_filters(self, test_client: AsyncClient) -> None:
        """Filter parameters should be accepted without error."""
        # Arrange
        run_id = str(uuid.uuid4())

        # Act
        response = await test_client.get(
            "/audit/decisions",
            params={"agent_type": "schema_drift", "status": "pending", "limit": 10},
        )

        # Assert
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_decision_detail_returns_404(self, test_client: AsyncClient) -> None:
        """Non-existent decision ID should return 404."""
        # Arrange
        fake_id = str(uuid.uuid4())

        # Act
        response = await test_client.get(f"/audit/decisions/{fake_id}")

        # Assert
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_list_audit_logs_returns_empty(self, test_client: AsyncClient) -> None:
        """Empty audit log should return empty list."""
        # Arrange -- no setup

        # Act
        response = await test_client.get("/audit/logs")

        # Assert
        assert response.status_code == 200
        assert response.json() == []
