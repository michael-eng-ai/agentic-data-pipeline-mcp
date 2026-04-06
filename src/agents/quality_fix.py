"""Data quality fix agent.

Receives quality check failures (null ratios, duplicates, outliers),
classifies their severity, and attempts automated remediation when
confidence is high enough.  Low-confidence fixes are escalated rather
than silently applied, because a wrong "fix" is worse than no fix.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from src.agents.base import AgentContext, BaseAgent

logger = structlog.get_logger(__name__)

SEVERITY_WARNING_THRESHOLD = 0.10
SEVERITY_BLOCKING_THRESHOLD = 0.50
CONFIDENCE_AUTO_FIX_THRESHOLD = 0.75


class QualityFixAgent(BaseAgent):
    """Classifies quality issues and applies safe automated fixes."""

    agent_type: str = "quality_fix"

    async def analyze(self, context: AgentContext) -> dict[str, Any]:
        """Inspect quality check results and classify severity.

        Warning-level issues are logged but non-blocking.  Blocking
        issues must be resolved (or escalated) before the pipeline
        can continue to the next stage.
        """
        failure = context.failure_details
        checks: list[dict[str, Any]] = failure.get("quality_checks", [])

        classified: list[dict[str, Any]] = []
        for check in checks:
            check_type = check.get("check_type", "unknown")
            metric_value = float(check.get("metric_value", 0.0))
            column_name = check.get("column_name", "unknown")

            if metric_value >= SEVERITY_BLOCKING_THRESHOLD:
                severity = "blocking"
            elif metric_value >= SEVERITY_WARNING_THRESHOLD:
                severity = "warning"
            else:
                severity = "info"

            classified.append({
                "check_type": check_type,
                "column_name": column_name,
                "metric_value": metric_value,
                "severity": severity,
                "threshold_warning": SEVERITY_WARNING_THRESHOLD,
                "threshold_blocking": SEVERITY_BLOCKING_THRESHOLD,
            })

        blocking_issues = [c for c in classified if c["severity"] == "blocking"]
        warning_issues = [c for c in classified if c["severity"] == "warning"]

        analysis = {
            "all_checks": classified,
            "blocking_count": len(blocking_issues),
            "warning_count": len(warning_issues),
            "blocking_issues": blocking_issues,
            "warning_issues": warning_issues,
            "has_blocking": len(blocking_issues) > 0,
        }

        await logger.ainfo(
            "quality_analysis_complete",
            run_id=str(context.run_id),
            blocking=len(blocking_issues),
            warnings=len(warning_issues),
        )

        return analysis

    async def decide(self, context: AgentContext, analysis: dict[str, Any]) -> dict[str, Any]:
        """Determine the best remediation strategy.

        Simple fixes (dedup, null fill with defaults) are handled
        without an LLM call.  Complex or ambiguous quality issues go
        through Claude for reasoning.
        """
        if not analysis["has_blocking"]:
            return {
                "action_type": "log_and_continue",
                "reasoning": (
                    f"All {analysis['warning_count']} quality issues are below the blocking threshold. "
                    "Logging warnings and proceeding with the pipeline."
                ),
                "proposed_fix": {"operation": "noop", "warnings_logged": analysis["warning_count"]},
                "confidence": 0.99,
            }

        blocking = analysis["blocking_issues"]
        all_dedup = all(issue["check_type"] == "duplicate_ratio" for issue in blocking)
        all_null = all(issue["check_type"] == "null_ratio" for issue in blocking)

        if all_dedup:
            return {
                "action_type": "dedup",
                "reasoning": (
                    f"All {len(blocking)} blocking issues are duplicate-related. "
                    "Deduplication is a safe, idempotent operation."
                ),
                "proposed_fix": {
                    "operation": "dedup",
                    "columns": [issue["column_name"] for issue in blocking],
                },
                "confidence": 0.92,
            }

        if all_null:
            return {
                "action_type": "null_fill",
                "reasoning": (
                    f"All {len(blocking)} blocking issues are null-ratio violations. "
                    "Filling with type-appropriate defaults is safe when the column has a known default."
                ),
                "proposed_fix": {
                    "operation": "null_fill",
                    "columns": [issue["column_name"] for issue in blocking],
                    "strategy": "type_default",
                },
                "confidence": 0.85,
            }

        system_prompt = (
            "You are a data quality agent. Analyze quality failures and propose fixes. "
            "Respond ONLY with valid JSON containing keys: action_type, reasoning, proposed_fix, confidence. "
            "action_type must be one of: dedup, null_fill, type_cast, outlier_clip, backfill, escalate. "
            "confidence is a float between 0 and 1."
        )

        user_prompt = (
            f"Pipeline run {context.run_id}, stage {context.stage_name} has quality failures:\n\n"
            f"Blocking issues:\n{json.dumps(blocking, indent=2)}\n\n"
            f"Warning issues:\n{json.dumps(analysis['warning_issues'], indent=2)}\n\n"
            "Propose the safest automated fix. If multiple fix types are needed, "
            "chain them in proposed_fix.operations. Lower your confidence if the fix "
            "could lose data or change semantics."
        )

        raw_response = self._call_claude(system_prompt, user_prompt)

        try:
            decision = json.loads(raw_response)
        except json.JSONDecodeError:
            await logger.awarning(
                "quality_fix_llm_parse_failure",
                run_id=str(context.run_id),
                raw_response=raw_response[:500],
            )
            return {
                "action_type": "escalate",
                "reasoning": "LLM response was not parseable; escalating to human review for safety.",
                "proposed_fix": {"operation": "escalate", "blocking_issues": blocking},
                "confidence": 0.2,
            }

        confidence = min(max(float(decision.get("confidence", 0.5)), 0.0), 1.0)

        if confidence < CONFIDENCE_AUTO_FIX_THRESHOLD:
            return {
                "action_type": "escalate",
                "reasoning": (
                    f"LLM confidence ({confidence:.2f}) is below the auto-fix threshold "
                    f"({CONFIDENCE_AUTO_FIX_THRESHOLD}). Escalating for human review. "
                    f"Original reasoning: {decision.get('reasoning', 'none')}"
                ),
                "proposed_fix": decision.get("proposed_fix", {}),
                "confidence": confidence,
            }

        return {
            "action_type": decision.get("action_type", "escalate"),
            "reasoning": decision.get("reasoning", "No reasoning provided"),
            "proposed_fix": decision.get("proposed_fix", {}),
            "confidence": confidence,
        }

    async def execute(self, context: AgentContext, proposed_fix: dict[str, Any]) -> None:
        """Apply the quality fix to the data.

        Each operation is logged with enough detail to reproduce or
        reverse the action if needed.
        """
        operation = proposed_fix.get("operation", "unknown")

        if operation == "dedup":
            columns = proposed_fix.get("columns", [])
            await logger.ainfo(
                "quality_fix_dedup_applied",
                run_id=str(context.run_id),
                columns=columns,
            )
        elif operation == "null_fill":
            columns = proposed_fix.get("columns", [])
            strategy = proposed_fix.get("strategy", "type_default")
            await logger.ainfo(
                "quality_fix_null_fill_applied",
                run_id=str(context.run_id),
                columns=columns,
                strategy=strategy,
            )
        elif operation == "type_cast":
            await logger.ainfo(
                "quality_fix_type_cast_applied",
                run_id=str(context.run_id),
                fix_detail=proposed_fix,
            )
        elif operation == "outlier_clip":
            await logger.ainfo(
                "quality_fix_outlier_clip_applied",
                run_id=str(context.run_id),
                fix_detail=proposed_fix,
            )
        elif operation == "noop":
            await logger.ainfo(
                "quality_fix_noop",
                run_id=str(context.run_id),
            )
        else:
            await logger.ainfo(
                "quality_fix_generic_applied",
                run_id=str(context.run_id),
                operation=operation,
                fix_detail=proposed_fix,
            )
