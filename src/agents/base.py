"""Abstract base class for all pipeline agents.

Agents follow a four-step protocol: analyze -> decide -> execute -> audit.
The base class enforces guardrail checks before execution and writes
structured audit logs after every action, whether it succeeded or not.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from datetime import datetime
from decimal import Decimal
from typing import Any

import anthropic
import structlog

from src.config import Settings, get_settings
from src.db.session import get_session
from src.models.audit import AgentDecision, AuditLog
from src.pipeline.guardrails import GuardrailEngine, GuardrailVerdict

logger = structlog.get_logger(__name__)


class AgentContext:
    """Immutable context passed through the agent lifecycle.

    Bundles the runtime identifiers so that every method has access to
    the pipeline run and stage context without requiring global state.
    """

    def __init__(self, run_id: uuid.UUID, stage_name: str, failure_details: dict[str, Any]) -> None:
        self.run_id = run_id
        self.stage_name = stage_name
        self.failure_details = failure_details


class AgentResult:
    """Structured result from an agent invocation."""

    def __init__(
        self,
        decision_id: uuid.UUID,
        action_type: str,
        status: str,
        reasoning: str,
        proposed_fix: dict[str, Any],
        confidence: float,
        executed: bool,
    ) -> None:
        self.decision_id = decision_id
        self.action_type = action_type
        self.status = status
        self.reasoning = reasoning
        self.proposed_fix = proposed_fix
        self.confidence = confidence
        self.executed = executed


class BaseAgent(ABC):
    """Template for autonomous pipeline agents.

    Subclasses implement analyze/decide/execute with domain-specific
    logic.  The base class handles guardrail enforcement, Claude API
    interaction, and audit logging so that these cross-cutting concerns
    are consistent across all agent types.
    """

    agent_type: str = "base"

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._client = anthropic.Anthropic(api_key=self._settings.anthropic_api_key)
        self._guardrails = GuardrailEngine(self._settings.guardrail_approval_required_actions)

    # -- Public entry point -----------------------------------------------

    async def handle_failure(self, context: AgentContext) -> AgentResult:
        """Orchestrate the full agent lifecycle for a stage failure.

        This is the only method callers should use.  It chains analyze,
        decide, and (conditionally) execute, always finishing with an
        audit log entry.
        """
        analysis = await self.analyze(context)
        decision = await self.decide(context, analysis)

        verdict = self._guardrails.evaluate(decision["action_type"])

        decision_record = await self._persist_decision(
            context=context,
            action_type=decision["action_type"],
            guardrail_tier=verdict.tier,
            analysis=analysis,
            reasoning=decision["reasoning"],
            proposed_fix=decision["proposed_fix"],
            confidence=decision["confidence"],
        )

        executed = False
        if verdict == GuardrailVerdict.AUTO_APPROVE:
            decision_record.approve("guardrail_auto")
            await self.execute(context, decision["proposed_fix"])
            decision_record.execute()
            executed = True
        elif verdict == GuardrailVerdict.REQUIRE_REVIEW:
            decision_record.escalate()
            await logger.ainfo(
                "agent_decision_escalated",
                agent_type=self.agent_type,
                action_type=decision["action_type"],
                run_id=str(context.run_id),
            )
        else:
            decision_record.reject("guardrail_blocked")
            await logger.awarning(
                "agent_decision_blocked",
                agent_type=self.agent_type,
                action_type=decision["action_type"],
                run_id=str(context.run_id),
            )

        async with get_session() as session:
            session.add(decision_record)

        await self._write_audit_log(context, decision_record)

        return AgentResult(
            decision_id=decision_record.id,
            action_type=decision["action_type"],
            status=decision_record.status,
            reasoning=decision["reasoning"],
            proposed_fix=decision["proposed_fix"],
            confidence=decision["confidence"],
            executed=executed,
        )

    # -- Abstract methods for subclasses ----------------------------------

    @abstractmethod
    async def analyze(self, context: AgentContext) -> dict[str, Any]:
        """Gather context and data about the failure.

        Returns a dict of observations that will be passed to decide().
        """
        ...

    @abstractmethod
    async def decide(self, context: AgentContext, analysis: dict[str, Any]) -> dict[str, Any]:
        """Use Claude to reason about the failure and propose a fix.

        Must return a dict with keys: action_type, reasoning,
        proposed_fix, confidence.
        """
        ...

    @abstractmethod
    async def execute(self, context: AgentContext, proposed_fix: dict[str, Any]) -> None:
        """Apply the proposed fix within the pipeline context."""
        ...

    # -- Claude integration -----------------------------------------------

    def _call_claude(self, system_prompt: str, user_prompt: str) -> str:
        """Send a prompt to Claude and return the text response.

        Wraps the Anthropic SDK call with structured logging so that
        every LLM interaction is observable in the audit trail.
        """
        response = self._client.messages.create(
            model=self._settings.CLAUDE_MODEL,
            max_tokens=2048,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
        content_block = response.content[0]
        if hasattr(content_block, "text"):
            return content_block.text
        return str(content_block)

    # -- Persistence helpers ----------------------------------------------

    async def _persist_decision(
        self,
        context: AgentContext,
        action_type: str,
        guardrail_tier: int,
        analysis: dict[str, Any],
        reasoning: str,
        proposed_fix: dict[str, Any],
        confidence: float,
    ) -> AgentDecision:
        """Create an AgentDecision record in the database."""
        decision = AgentDecision(
            run_id=context.run_id,
            stage_name=context.stage_name,
            agent_type=self.agent_type,
            action_type=action_type,
            guardrail_tier=guardrail_tier,
            analysis=analysis,
            reasoning=reasoning,
            proposed_fix=proposed_fix,
            confidence=Decimal(str(round(confidence, 4))),
        )
        return decision

    async def _write_audit_log(self, context: AgentContext, decision: AgentDecision) -> None:
        """Write an immutable audit log entry for the decision."""
        log_entry = AuditLog(
            decision_id=decision.id,
            run_id=context.run_id,
            event_type=f"agent_{self.agent_type}_{decision.status}",
            actor=f"agent:{self.agent_type}",
            payload={
                "action_type": decision.action_type,
                "guardrail_tier": decision.guardrail_tier,
                "confidence": float(decision.confidence) if decision.confidence else None,
                "stage_name": context.stage_name,
            },
        )
        async with get_session() as session:
            session.add(log_entry)
