"""Tests for the routing agent.

Validates transient vs permanent error classification, exponential
backoff calculation, dead-letter routing, and max-retry exhaustion.
"""

from __future__ import annotations

import json
import uuid
from unittest.mock import MagicMock, patch

import pytest

from src.agents.base import AgentContext
from src.agents.routing import RoutingAgent


@pytest.fixture
def routing_agent(mock_settings: object, mock_anthropic_client: MagicMock) -> RoutingAgent:
    """Create a RoutingAgent with mocked dependencies."""
    with patch("src.agents.base.anthropic.Anthropic", return_value=mock_anthropic_client):
        agent = RoutingAgent(settings=mock_settings)  # type: ignore[arg-type]
    agent._client = mock_anthropic_client
    return agent


@pytest.fixture
def transient_error_context(sample_run_id: uuid.UUID) -> AgentContext:
    """Context simulating a transient timeout error."""
    return AgentContext(
        run_id=sample_run_id,
        stage_name="load",
        failure_details={
            "error_message": "Connection timeout after 30s",
            "error_code": "TIMEOUT",
            "retry_count": 0,
            "target_system": "warehouse",
            "error_type": "load_failure",
        },
    )


@pytest.fixture
def permanent_error_context(sample_run_id: uuid.UUID) -> AgentContext:
    """Context simulating a permanent authentication error."""
    return AgentContext(
        run_id=sample_run_id,
        stage_name="load",
        failure_details={
            "error_message": "Authentication failed: invalid credentials",
            "error_code": "401",
            "retry_count": 0,
            "target_system": "warehouse",
            "error_type": "load_failure",
        },
    )


class TestRoutingAnalyze:
    """Test error classification logic."""

    @pytest.mark.asyncio
    async def test_transient_error_classified(
        self, routing_agent: RoutingAgent, transient_error_context: AgentContext
    ) -> None:
        """Timeout errors should be classified as transient."""
        # Arrange -- fixture provides timeout error

        # Act
        analysis = await routing_agent.analyze(transient_error_context)

        # Assert
        assert analysis["classification"] == "transient"
        assert "timeout" in analysis["matched_transient_patterns"]

    @pytest.mark.asyncio
    async def test_permanent_error_classified(
        self, routing_agent: RoutingAgent, permanent_error_context: AgentContext
    ) -> None:
        """Auth failures should be classified as permanent."""
        # Arrange -- fixture provides auth error

        # Act
        analysis = await routing_agent.analyze(permanent_error_context)

        # Assert
        assert analysis["classification"] == "permanent"
        assert "authentication" in analysis["matched_permanent_patterns"]

    @pytest.mark.asyncio
    async def test_unknown_error_classified_when_no_patterns_match(
        self, routing_agent: RoutingAgent, sample_run_id: uuid.UUID
    ) -> None:
        """Errors matching no known patterns should be classified as unknown."""
        # Arrange
        context = AgentContext(
            run_id=sample_run_id,
            stage_name="load",
            failure_details={
                "error_message": "Unexpected internal state corruption",
                "error_code": "INTERNAL",
                "retry_count": 0,
                "target_system": "warehouse",
                "error_type": "load_failure",
            },
        )

        # Act
        analysis = await routing_agent.analyze(context)

        # Assert
        assert analysis["classification"] == "unknown"


class TestRoutingDecide:
    """Test routing decision logic."""

    @pytest.mark.asyncio
    async def test_transient_error_retries_with_backoff(
        self, routing_agent: RoutingAgent, transient_error_context: AgentContext
    ) -> None:
        """First transient error should trigger retry with calculated delay."""
        # Arrange
        analysis = await routing_agent.analyze(transient_error_context)

        # Act
        decision = await routing_agent.decide(transient_error_context, analysis)

        # Assert
        assert decision["action_type"] == "retry"
        assert decision["proposed_fix"]["operation"] == "retry"
        assert decision["proposed_fix"]["delay_seconds"] == 1  # 1 * 2^0 = 1
        assert decision["proposed_fix"]["retry_number"] == 1
        routing_agent._client.messages.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_transient_error_exhausted_retries_goes_to_dead_letter(
        self, routing_agent: RoutingAgent, sample_run_id: uuid.UUID
    ) -> None:
        """Transient errors that exceeded max retries should go to dead-letter."""
        # Arrange
        context = AgentContext(
            run_id=sample_run_id,
            stage_name="load",
            failure_details={
                "error_message": "Connection timeout after 30s",
                "error_code": "TIMEOUT",
                "retry_count": 3,  # Equal to max_retries
                "target_system": "warehouse",
                "error_type": "load_failure",
            },
        )
        analysis = await routing_agent.analyze(context)

        # Act
        decision = await routing_agent.decide(context, analysis)

        # Assert
        assert decision["action_type"] == "dead_letter"
        assert decision["proposed_fix"]["operation"] == "dead_letter"

    @pytest.mark.asyncio
    async def test_permanent_error_goes_directly_to_dead_letter(
        self, routing_agent: RoutingAgent, permanent_error_context: AgentContext
    ) -> None:
        """Permanent errors should route to dead-letter immediately."""
        # Arrange
        analysis = await routing_agent.analyze(permanent_error_context)

        # Act
        decision = await routing_agent.decide(permanent_error_context, analysis)

        # Assert
        assert decision["action_type"] == "dead_letter"
        assert decision["confidence"] == 0.95
        assert decision["proposed_fix"]["requires_manual_intervention"] is True
        routing_agent._client.messages.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_error_calls_claude(
        self, routing_agent: RoutingAgent, sample_run_id: uuid.UUID
    ) -> None:
        """Unknown errors should be sent to Claude for classification."""
        # Arrange
        context = AgentContext(
            run_id=sample_run_id,
            stage_name="load",
            failure_details={
                "error_message": "Unexpected internal state corruption",
                "error_code": "INTERNAL",
                "retry_count": 0,
                "target_system": "warehouse",
                "error_type": "load_failure",
            },
        )

        mock_content = MagicMock()
        mock_content.text = json.dumps({
            "action_type": "dead_letter",
            "reasoning": "Unknown error, routing to DLQ",
            "proposed_fix": {"operation": "dead_letter"},
            "confidence": 0.7,
        })
        mock_response = MagicMock()
        mock_response.content = [mock_content]
        routing_agent._client.messages.create.return_value = mock_response

        analysis = await routing_agent.analyze(context)

        # Act
        decision = await routing_agent.decide(context, analysis)

        # Assert
        routing_agent._client.messages.create.assert_called_once()
        assert decision["action_type"] == "dead_letter"
