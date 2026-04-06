"""Tests for the data quality fix agent.

Validates severity classification, auto-fix for simple cases (dedup,
null fill), and escalation when confidence is below threshold.
"""

from __future__ import annotations

import json
import uuid
from unittest.mock import MagicMock, patch

import pytest

from src.agents.base import AgentContext
from src.agents.quality_fix import QualityFixAgent


@pytest.fixture
def quality_agent(mock_settings: object, mock_anthropic_client: MagicMock) -> QualityFixAgent:
    """Create a QualityFixAgent with mocked dependencies."""
    with patch("src.agents.base.anthropic.Anthropic", return_value=mock_anthropic_client):
        agent = QualityFixAgent(settings=mock_settings)  # type: ignore[arg-type]
    agent._client = mock_anthropic_client
    return agent


@pytest.fixture
def blocking_null_context(sample_run_id: uuid.UUID) -> AgentContext:
    """Context with blocking null ratio violations."""
    return AgentContext(
        run_id=sample_run_id,
        stage_name="validate",
        failure_details={
            "quality_checks": [
                {"check_type": "null_ratio", "column_name": "email", "metric_value": 0.65},
                {"check_type": "null_ratio", "column_name": "phone", "metric_value": 0.55},
            ],
            "error_type": "quality_failure",
        },
    )


@pytest.fixture
def warning_only_context(sample_run_id: uuid.UUID) -> AgentContext:
    """Context with only warning-level quality issues (non-blocking)."""
    return AgentContext(
        run_id=sample_run_id,
        stage_name="validate",
        failure_details={
            "quality_checks": [
                {"check_type": "null_ratio", "column_name": "middle_name", "metric_value": 0.15},
                {"check_type": "duplicate_ratio", "column_name": "id", "metric_value": 0.02},
            ],
            "error_type": "quality_failure",
        },
    )


class TestQualityFixAnalyze:
    """Test quality check classification."""

    @pytest.mark.asyncio
    async def test_blocking_issues_classified_correctly(
        self, quality_agent: QualityFixAgent, blocking_null_context: AgentContext
    ) -> None:
        """Metrics above 0.50 should be classified as blocking."""
        # Arrange -- fixture provides blocking nulls

        # Act
        analysis = await quality_agent.analyze(blocking_null_context)

        # Assert
        assert analysis["has_blocking"] is True
        assert analysis["blocking_count"] == 2
        assert all(issue["severity"] == "blocking" for issue in analysis["blocking_issues"])

    @pytest.mark.asyncio
    async def test_warning_issues_non_blocking(
        self, quality_agent: QualityFixAgent, warning_only_context: AgentContext
    ) -> None:
        """Metrics between 0.10 and 0.50 should be warnings, not blocking."""
        # Arrange -- fixture provides warning-level issues

        # Act
        analysis = await quality_agent.analyze(warning_only_context)

        # Assert
        assert analysis["has_blocking"] is False
        assert analysis["warning_count"] == 1  # Only 0.15 is in warning range
        assert analysis["blocking_count"] == 0

    @pytest.mark.asyncio
    async def test_mixed_severity_classification(
        self, quality_agent: QualityFixAgent, sample_run_id: uuid.UUID
    ) -> None:
        """Mixed check results should be classified independently."""
        # Arrange
        context = AgentContext(
            run_id=sample_run_id,
            stage_name="validate",
            failure_details={
                "quality_checks": [
                    {"check_type": "null_ratio", "column_name": "critical_col", "metric_value": 0.80},
                    {"check_type": "duplicate_ratio", "column_name": "id", "metric_value": 0.05},
                ],
                "error_type": "quality_failure",
            },
        )

        # Act
        analysis = await quality_agent.analyze(context)

        # Assert
        assert analysis["blocking_count"] == 1
        assert analysis["blocking_issues"][0]["column_name"] == "critical_col"


class TestQualityFixDecide:
    """Test quality fix decision logic."""

    @pytest.mark.asyncio
    async def test_warning_only_logs_and_continues(
        self, quality_agent: QualityFixAgent, warning_only_context: AgentContext
    ) -> None:
        """Non-blocking issues should result in log_and_continue."""
        # Arrange
        analysis = await quality_agent.analyze(warning_only_context)

        # Act
        decision = await quality_agent.decide(warning_only_context, analysis)

        # Assert
        assert decision["action_type"] == "log_and_continue"
        assert decision["confidence"] == 0.99
        quality_agent._client.messages.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_all_null_blocking_auto_fills(
        self, quality_agent: QualityFixAgent, blocking_null_context: AgentContext
    ) -> None:
        """All-null blocking issues should propose null_fill without LLM."""
        # Arrange
        analysis = await quality_agent.analyze(blocking_null_context)

        # Act
        decision = await quality_agent.decide(blocking_null_context, analysis)

        # Assert
        assert decision["action_type"] == "null_fill"
        assert decision["confidence"] == 0.85
        assert decision["proposed_fix"]["operation"] == "null_fill"
        quality_agent._client.messages.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_all_dedup_blocking_auto_dedup(
        self, quality_agent: QualityFixAgent, sample_run_id: uuid.UUID
    ) -> None:
        """All-duplicate blocking issues should propose dedup without LLM."""
        # Arrange
        context = AgentContext(
            run_id=sample_run_id,
            stage_name="validate",
            failure_details={
                "quality_checks": [
                    {"check_type": "duplicate_ratio", "column_name": "id", "metric_value": 0.60},
                ],
                "error_type": "quality_failure",
            },
        )
        analysis = await quality_agent.analyze(context)

        # Act
        decision = await quality_agent.decide(context, analysis)

        # Assert
        assert decision["action_type"] == "dedup"
        assert decision["confidence"] == 0.92

    @pytest.mark.asyncio
    async def test_low_confidence_llm_response_escalates(
        self, quality_agent: QualityFixAgent, sample_run_id: uuid.UUID
    ) -> None:
        """LLM responses with confidence below threshold should escalate."""
        # Arrange
        context = AgentContext(
            run_id=sample_run_id,
            stage_name="validate",
            failure_details={
                "quality_checks": [
                    {"check_type": "null_ratio", "column_name": "col_a", "metric_value": 0.70},
                    {"check_type": "outlier_ratio", "column_name": "col_b", "metric_value": 0.55},
                ],
                "error_type": "quality_failure",
            },
        )

        mock_content = MagicMock()
        mock_content.text = json.dumps({
            "action_type": "type_cast",
            "reasoning": "Uncertain fix",
            "proposed_fix": {"operation": "type_cast"},
            "confidence": 0.4,
        })
        mock_response = MagicMock()
        mock_response.content = [mock_content]
        quality_agent._client.messages.create.return_value = mock_response

        analysis = await quality_agent.analyze(context)

        # Act
        decision = await quality_agent.decide(context, analysis)

        # Assert
        assert decision["action_type"] == "escalate"
        assert decision["confidence"] == 0.4
