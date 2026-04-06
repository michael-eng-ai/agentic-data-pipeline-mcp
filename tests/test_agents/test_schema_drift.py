"""Tests for the schema drift detection agent.

Validates that additive-only changes are auto-resolved without
an LLM call, breaking changes trigger Claude reasoning, and
unparseable LLM responses fall back to safe defaults.
"""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.agents.base import AgentContext
from src.agents.schema_drift import SchemaDriftAgent


@pytest.fixture
def schema_drift_agent(mock_settings: object, mock_anthropic_client: MagicMock) -> SchemaDriftAgent:
    """Create a SchemaDriftAgent with mocked dependencies."""
    with patch("src.agents.base.anthropic.Anthropic", return_value=mock_anthropic_client):
        agent = SchemaDriftAgent(settings=mock_settings)  # type: ignore[arg-type]
    agent._client = mock_anthropic_client
    return agent


@pytest.fixture
def additive_drift_context(sample_run_id: uuid.UUID) -> AgentContext:
    """Context where only new columns were added (safe drift)."""
    return AgentContext(
        run_id=sample_run_id,
        stage_name="validate",
        failure_details={
            "current_schema": {"id": "int", "name": "varchar", "email": "varchar", "phone": "varchar"},
            "expected_schema": {"id": "int", "name": "varchar", "email": "varchar"},
            "error_type": "schema_drift",
        },
    )


@pytest.fixture
def breaking_drift_context(sample_run_id: uuid.UUID) -> AgentContext:
    """Context where columns were removed (breaking drift)."""
    return AgentContext(
        run_id=sample_run_id,
        stage_name="validate",
        failure_details={
            "current_schema": {"id": "int", "name": "varchar"},
            "expected_schema": {"id": "int", "name": "varchar", "email": "varchar"},
            "error_type": "schema_drift",
        },
    )


class TestSchemaDriftAnalyze:
    """Test the analysis phase of schema drift detection."""

    @pytest.mark.asyncio
    async def test_additive_drift_detected_correctly(
        self, schema_drift_agent: SchemaDriftAgent, additive_drift_context: AgentContext
    ) -> None:
        """Additive-only drift should flag is_additive_only as True."""
        # Arrange -- context already set up in fixture

        # Act
        analysis = await schema_drift_agent.analyze(additive_drift_context)

        # Assert
        assert analysis["is_additive_only"] is True
        assert "phone" in analysis["added_columns"]
        assert len(analysis["removed_columns"]) == 0
        assert len(analysis["changed_columns"]) == 0

    @pytest.mark.asyncio
    async def test_breaking_drift_detected_correctly(
        self, schema_drift_agent: SchemaDriftAgent, breaking_drift_context: AgentContext
    ) -> None:
        """Removed columns should flag is_additive_only as False."""
        # Arrange -- context set up in fixture

        # Act
        analysis = await schema_drift_agent.analyze(breaking_drift_context)

        # Assert
        assert analysis["is_additive_only"] is False
        assert "email" in analysis["removed_columns"]
        assert len(analysis["added_columns"]) == 0

    @pytest.mark.asyncio
    async def test_type_change_detected(
        self, schema_drift_agent: SchemaDriftAgent, sample_run_id: uuid.UUID
    ) -> None:
        """Column type changes should appear in changed_columns."""
        # Arrange
        context = AgentContext(
            run_id=sample_run_id,
            stage_name="validate",
            failure_details={
                "current_schema": {"id": "bigint", "name": "text"},
                "expected_schema": {"id": "int", "name": "varchar"},
                "error_type": "schema_drift",
            },
        )

        # Act
        analysis = await schema_drift_agent.analyze(context)

        # Assert
        assert len(analysis["changed_columns"]) == 2
        assert analysis["changed_columns"]["id"] == {"from": "int", "to": "bigint"}
        assert analysis["is_additive_only"] is False


class TestSchemaDriftDecide:
    """Test the decision phase of schema drift resolution."""

    @pytest.mark.asyncio
    async def test_additive_drift_auto_resolves_without_llm(
        self, schema_drift_agent: SchemaDriftAgent, additive_drift_context: AgentContext
    ) -> None:
        """Purely additive drift should produce a high-confidence schema_mapping without calling Claude."""
        # Arrange
        analysis = await schema_drift_agent.analyze(additive_drift_context)

        # Act
        decision = await schema_drift_agent.decide(additive_drift_context, analysis)

        # Assert
        assert decision["action_type"] == "schema_mapping"
        assert decision["confidence"] == 0.95
        assert decision["proposed_fix"]["operation"] == "add_columns"
        schema_drift_agent._client.messages.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_breaking_drift_calls_claude(
        self, schema_drift_agent: SchemaDriftAgent, breaking_drift_context: AgentContext
    ) -> None:
        """Breaking changes should invoke Claude for risk assessment."""
        # Arrange
        analysis = await schema_drift_agent.analyze(breaking_drift_context)

        # Act
        decision = await schema_drift_agent.decide(breaking_drift_context, analysis)

        # Assert
        schema_drift_agent._client.messages.create.assert_called_once()
        assert decision["action_type"] == "schema_mapping"

    @pytest.mark.asyncio
    async def test_unparseable_llm_response_falls_back_safely(
        self, schema_drift_agent: SchemaDriftAgent, breaking_drift_context: AgentContext
    ) -> None:
        """If Claude returns invalid JSON, the agent should default to a conservative response."""
        # Arrange
        mock_content = MagicMock()
        mock_content.text = "This is not valid JSON at all"
        mock_response = MagicMock()
        mock_response.content = [mock_content]
        schema_drift_agent._client.messages.create.return_value = mock_response

        analysis = await schema_drift_agent.analyze(breaking_drift_context)

        # Act
        decision = await schema_drift_agent.decide(breaking_drift_context, analysis)

        # Assert
        assert decision["confidence"] == 0.3
        assert decision["proposed_fix"]["operation"] == "escalate"
