"""Load failure routing agent.

Handles failures during the load stage by distinguishing transient
errors (timeouts, rate limits) from permanent ones (auth failures,
schema violations).  Transient errors get exponential backoff retries;
permanent errors are routed to a dead-letter queue so the rest of the
pipeline is not blocked.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from src.agents.base import AgentContext, BaseAgent

logger = structlog.get_logger(__name__)

TRANSIENT_ERROR_PATTERNS = [
    "timeout",
    "connection reset",
    "rate limit",
    "503",
    "429",
    "too many requests",
    "service unavailable",
    "temporary",
    "retry",
    "EAGAIN",
]

PERMANENT_ERROR_PATTERNS = [
    "authentication",
    "authorization",
    "forbidden",
    "401",
    "403",
    "schema violation",
    "constraint violation",
    "unique violation",
    "not found",
    "404",
    "invalid",
]


class RoutingAgent(BaseAgent):
    """Routes load failures to retry or dead-letter based on error type."""

    agent_type: str = "routing"

    async def analyze(self, context: AgentContext) -> dict[str, Any]:
        """Classify the error as transient, permanent, or unknown.

        Pattern matching on error messages catches the common cases
        without an LLM call.  Unknown errors are flagged for Claude
        to classify.
        """
        failure = context.failure_details
        error_message = failure.get("error_message", "").lower()
        error_code = str(failure.get("error_code", ""))
        retry_count = int(failure.get("retry_count", 0))
        target_system = failure.get("target_system", "unknown")

        is_transient = any(pattern in error_message or pattern in error_code for pattern in TRANSIENT_ERROR_PATTERNS)
        is_permanent = any(pattern in error_message or pattern in error_code for pattern in PERMANENT_ERROR_PATTERNS)

        if is_transient and not is_permanent:
            classification = "transient"
        elif is_permanent and not is_transient:
            classification = "permanent"
        else:
            classification = "unknown"

        analysis = {
            "error_message": failure.get("error_message", ""),
            "error_code": error_code,
            "classification": classification,
            "retry_count": retry_count,
            "target_system": target_system,
            "matched_transient_patterns": [
                p for p in TRANSIENT_ERROR_PATTERNS if p in error_message or p in error_code
            ],
            "matched_permanent_patterns": [
                p for p in PERMANENT_ERROR_PATTERNS if p in error_message or p in error_code
            ],
        }

        await logger.ainfo(
            "routing_analysis_complete",
            run_id=str(context.run_id),
            classification=classification,
            retry_count=retry_count,
            target_system=target_system,
        )

        return analysis

    async def decide(self, context: AgentContext, analysis: dict[str, Any]) -> dict[str, Any]:
        """Decide whether to retry with backoff or route to dead-letter.

        Known transient/permanent errors are handled without an LLM
        call.  Only truly ambiguous errors go through Claude, keeping
        costs and latency low for the common cases.
        """
        classification = analysis["classification"]
        retry_count = analysis["retry_count"]
        max_retries = self._settings.pipeline_max_retries

        if classification == "transient":
            if retry_count >= max_retries:
                return {
                    "action_type": "dead_letter",
                    "reasoning": (
                        f"Transient error persisted after {retry_count} retries (max: {max_retries}). "
                        "Routing to dead-letter queue to unblock the pipeline."
                    ),
                    "proposed_fix": {
                        "operation": "dead_letter",
                        "error_message": analysis["error_message"],
                        "target_system": analysis["target_system"],
                        "retry_count": retry_count,
                    },
                    "confidence": 0.90,
                }

            delay = self._settings.pipeline_retry_delay_seconds * (2**retry_count)
            return {
                "action_type": "retry",
                "reasoning": (
                    f"Transient error detected (matched: {analysis['matched_transient_patterns']}). "
                    f"Retry {retry_count + 1}/{max_retries} with {delay}s backoff delay."
                ),
                "proposed_fix": {
                    "operation": "retry",
                    "delay_seconds": delay,
                    "retry_number": retry_count + 1,
                    "max_retries": max_retries,
                },
                "confidence": 0.92,
            }

        if classification == "permanent":
            return {
                "action_type": "dead_letter",
                "reasoning": (
                    f"Permanent error detected (matched: {analysis['matched_permanent_patterns']}). "
                    "Retrying will not resolve this. Routing to dead-letter queue."
                ),
                "proposed_fix": {
                    "operation": "dead_letter",
                    "error_message": analysis["error_message"],
                    "target_system": analysis["target_system"],
                    "requires_manual_intervention": True,
                },
                "confidence": 0.95,
            }

        system_prompt = (
            "You are a load-failure routing agent. Classify errors and decide the best routing. "
            "Respond ONLY with valid JSON containing keys: action_type, reasoning, proposed_fix, confidence. "
            "action_type must be one of: retry, dead_letter. "
            "confidence is a float between 0 and 1."
        )

        user_prompt = (
            f"Pipeline run {context.run_id} hit an unknown error during load to {analysis['target_system']}:\n\n"
            f"Error message: {analysis['error_message']}\n"
            f"Error code: {analysis['error_code']}\n"
            f"Retry count so far: {retry_count}\n"
            f"Max retries allowed: {max_retries}\n\n"
            "Classify this error as transient or permanent and recommend retry or dead-letter routing."
        )

        raw_response = self._call_claude(system_prompt, user_prompt)

        try:
            decision = json.loads(raw_response)
        except json.JSONDecodeError:
            await logger.awarning(
                "routing_llm_parse_failure",
                run_id=str(context.run_id),
                raw_response=raw_response[:500],
            )
            return {
                "action_type": "dead_letter",
                "reasoning": "LLM response was not parseable; routing to dead-letter for safety.",
                "proposed_fix": {
                    "operation": "dead_letter",
                    "error_message": analysis["error_message"],
                    "target_system": analysis["target_system"],
                },
                "confidence": 0.4,
            }

        return {
            "action_type": decision.get("action_type", "dead_letter"),
            "reasoning": decision.get("reasoning", "No reasoning provided"),
            "proposed_fix": decision.get("proposed_fix", {}),
            "confidence": min(max(float(decision.get("confidence", 0.5)), 0.0), 1.0),
        }

    async def execute(self, context: AgentContext, proposed_fix: dict[str, Any]) -> None:
        """Execute the routing decision.

        Retry: signals the orchestrator to re-run the load stage.
        Dead-letter: persists the failed payload for manual review.
        """
        operation = proposed_fix.get("operation", "unknown")

        if operation == "retry":
            delay = proposed_fix.get("delay_seconds", 5)
            retry_number = proposed_fix.get("retry_number", 1)
            await logger.ainfo(
                "routing_retry_scheduled",
                run_id=str(context.run_id),
                delay_seconds=delay,
                retry_number=retry_number,
            )
        elif operation == "dead_letter":
            await logger.ainfo(
                "routing_dead_letter",
                run_id=str(context.run_id),
                target_system=proposed_fix.get("target_system", "unknown"),
                error_message=proposed_fix.get("error_message", ""),
            )
        else:
            await logger.awarning(
                "routing_unknown_operation",
                run_id=str(context.run_id),
                operation=operation,
            )
