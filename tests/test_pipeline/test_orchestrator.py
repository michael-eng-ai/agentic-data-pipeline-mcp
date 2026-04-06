"""Tests for the pipeline orchestrator.

Validates the stage execution sequence, agent dispatch on failure,
and correct pipeline state transitions.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.pipeline.orchestrator import PipelineOrchestrator
from src.pipeline.stages import StageError, StageResult


@pytest.fixture
def orchestrator(mock_settings: object) -> PipelineOrchestrator:
    """Create an orchestrator with mocked settings."""
    return PipelineOrchestrator(settings=mock_settings)  # type: ignore[arg-type]


@pytest.fixture
def happy_path_config() -> dict:
    """Config that produces a successful pipeline run."""
    return {
        "source_name": "test_source",
        "source_schema": {"id": "int", "name": "varchar"},
        "expected_schema": {"id": "int", "name": "varchar"},
        "quality_checks": [],
        "transformations": ["normalize_names"],
        "target_system": "warehouse",
        "simulated_record_count": 500,
    }


@pytest.fixture
def schema_drift_config() -> dict:
    """Config that triggers schema drift detection."""
    return {
        "source_name": "test_source",
        "source_schema": {"id": "int", "name": "varchar", "email": "varchar"},
        "expected_schema": {"id": "int", "name": "varchar"},
        "quality_checks": [],
        "simulated_record_count": 500,
    }


class TestPipelineOrchestrator:
    """Test the end-to-end orchestration logic."""

    @pytest.mark.asyncio
    @patch("src.pipeline.orchestrator.get_session")
    async def test_successful_pipeline_completes_all_stages(
        self, mock_get_session: MagicMock, orchestrator: PipelineOrchestrator, happy_path_config: dict
    ) -> None:
        """A clean pipeline should run all four stages and complete."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None)))
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        run_id = uuid.uuid4()

        # Act
        result = await orchestrator.run_pipeline(run_id, happy_path_config)

        # Assert
        assert result.status == "completed"
        assert result.finished_at is not None

    @pytest.mark.asyncio
    @patch("src.pipeline.orchestrator.get_session")
    async def test_validation_failure_triggers_schema_drift_agent(
        self, mock_get_session: MagicMock, orchestrator: PipelineOrchestrator, schema_drift_config: dict
    ) -> None:
        """Schema drift during validation should dispatch the schema drift agent."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None)))
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        run_id = uuid.uuid4()

        with patch.object(orchestrator, "_dispatch_agent", new_callable=AsyncMock) as mock_dispatch:
            mock_dispatch.return_value = MagicMock(executed=False)

            # Act
            result = await orchestrator.run_pipeline(run_id, schema_drift_config)

        # Assert -- agent should have been dispatched
        mock_dispatch.assert_called_once()
        call_args = mock_dispatch.call_args
        stage_error = call_args[0][1]
        assert isinstance(stage_error, StageError)
        assert stage_error.stage_name == "validate"

    @pytest.mark.asyncio
    @patch("src.pipeline.orchestrator.get_session")
    async def test_load_failure_triggers_routing_agent(
        self, mock_get_session: MagicMock, orchestrator: PipelineOrchestrator
    ) -> None:
        """Load stage errors should dispatch the routing agent."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None)))
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        config = {
            "source_name": "test_source",
            "source_schema": {"id": "int"},
            "expected_schema": {"id": "int"},
            "quality_checks": [],
            "simulated_record_count": 100,
            "target_system": "warehouse",
            "simulate_load_error": {
                "error_message": "Connection timeout",
                "error_code": "TIMEOUT",
                "retry_count": 0,
            },
        }

        run_id = uuid.uuid4()

        with patch.object(orchestrator, "_dispatch_agent", new_callable=AsyncMock) as mock_dispatch:
            mock_dispatch.return_value = MagicMock(executed=True, action_type="retry", decision_id=uuid.uuid4())

            # Act
            result = await orchestrator.run_pipeline(run_id, config)

        # Assert
        mock_dispatch.assert_called_once()
        call_args = mock_dispatch.call_args
        stage_error = call_args[0][1]
        assert stage_error.details["error_type"] == "load_failure"

    @pytest.mark.asyncio
    @patch("src.pipeline.orchestrator.get_session")
    async def test_unexpected_error_fails_pipeline(
        self, mock_get_session: MagicMock, orchestrator: PipelineOrchestrator
    ) -> None:
        """Non-StageError exceptions should fail the pipeline without agent dispatch."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None)))
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        run_id = uuid.uuid4()

        with patch("src.pipeline.orchestrator.run_ingest_stage", side_effect=RuntimeError("Unexpected")):
            # Act
            result = await orchestrator.run_pipeline(run_id, {"source_name": "test"})

        # Assert
        assert result.status == "failed"
        assert "Unexpected" in (result.error_summary or "")
