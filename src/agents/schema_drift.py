"""Schema drift detection and resolution agent.

Compares the current schema of incoming data against the expected
schema stored in the metadata layer.  Additive changes (new columns)
are safe to auto-map; breaking changes (removed columns, type changes)
require human review because downstream consumers may depend on them.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from src.agents.base import AgentContext, BaseAgent

logger = structlog.get_logger(__name__)


class SchemaDriftAgent(BaseAgent):
    """Detects and resolves schema differences between source and target."""

    agent_type: str = "schema_drift"

    async def analyze(self, context: AgentContext) -> dict[str, Any]:
        """Compare current schema against the expected metadata schema.

        Categorises differences into added, removed, and changed columns
        so that the decision step can assign appropriate risk levels.
        """
        failure = context.failure_details
        current_columns: dict[str, str] = failure.get("current_schema", {})
        expected_columns: dict[str, str] = failure.get("expected_schema", {})

        added = {col: dtype for col, dtype in current_columns.items() if col not in expected_columns}
        removed = {col: dtype for col, dtype in expected_columns.items() if col not in current_columns}
        changed = {
            col: {"from": expected_columns[col], "to": current_columns[col]}
            for col in current_columns
            if col in expected_columns and current_columns[col] != expected_columns[col]
        }

        analysis = {
            "added_columns": added,
            "removed_columns": removed,
            "changed_columns": changed,
            "total_current": len(current_columns),
            "total_expected": len(expected_columns),
            "is_additive_only": len(removed) == 0 and len(changed) == 0,
        }

        await logger.ainfo(
            "schema_drift_analysis",
            run_id=str(context.run_id),
            added=len(added),
            removed=len(removed),
            changed=len(changed),
        )

        return analysis

    async def decide(self, context: AgentContext, analysis: dict[str, Any]) -> dict[str, Any]:
        """Use Claude to reason about drift impact and propose resolution.

        For purely additive schemas the agent auto-maps without LLM
        calls to save latency and cost.  Breaking changes always go
        through Claude for risk assessment.
        """
        if analysis["is_additive_only"] and analysis["added_columns"]:
            return {
                "action_type": "schema_mapping",
                "reasoning": (
                    f"Schema drift is purely additive: {len(analysis['added_columns'])} new column(s) detected. "
                    "No existing columns were removed or changed, so downstream consumers are unaffected. "
                    "Auto-mapping new columns to preserve data completeness."
                ),
                "proposed_fix": {
                    "operation": "add_columns",
                    "columns": analysis["added_columns"],
                },
                "confidence": 0.95,
            }

        system_prompt = (
            "You are a data engineering agent that assesses schema drift impact. "
            "Respond ONLY with valid JSON containing keys: action_type, reasoning, proposed_fix, confidence. "
            "action_type must be one of: schema_mapping, column_drop, type_change, backfill. "
            "confidence is a float between 0 and 1. "
            "proposed_fix must describe the exact operation to apply."
        )

        user_prompt = (
            f"Analyze this schema drift for pipeline run {context.run_id}, stage {context.stage_name}:\n\n"
            f"Added columns: {json.dumps(analysis['added_columns'])}\n"
            f"Removed columns: {json.dumps(analysis['removed_columns'])}\n"
            f"Changed columns: {json.dumps(analysis['changed_columns'])}\n"
            f"Total current columns: {analysis['total_current']}\n"
            f"Total expected columns: {analysis['total_expected']}\n\n"
            "Assess the impact and propose the safest resolution. "
            "If columns were removed, consider whether they can be filled with defaults. "
            "If types changed, assess whether the cast is safe (e.g., int -> bigint is safe, string -> int is not)."
        )

        raw_response = self._call_claude(system_prompt, user_prompt)

        try:
            decision = json.loads(raw_response)
        except json.JSONDecodeError:
            await logger.awarning(
                "schema_drift_llm_parse_failure",
                run_id=str(context.run_id),
                raw_response=raw_response[:500],
            )
            return {
                "action_type": "schema_mapping",
                "reasoning": "LLM response was not valid JSON; defaulting to conservative schema mapping with escalation.",
                "proposed_fix": {
                    "operation": "escalate",
                    "added": analysis["added_columns"],
                    "removed": analysis["removed_columns"],
                    "changed": analysis["changed_columns"],
                },
                "confidence": 0.3,
            }

        return {
            "action_type": decision.get("action_type", "schema_mapping"),
            "reasoning": decision.get("reasoning", "No reasoning provided"),
            "proposed_fix": decision.get("proposed_fix", {}),
            "confidence": min(max(float(decision.get("confidence", 0.5)), 0.0), 1.0),
        }

    async def execute(self, context: AgentContext, proposed_fix: dict[str, Any]) -> None:
        """Apply the schema resolution.

        In production this would ALTER TABLE or update the metadata store.
        Here we log the action for the audit trail and simulate the fix.
        """
        operation = proposed_fix.get("operation", "unknown")

        if operation == "add_columns":
            columns = proposed_fix.get("columns", {})
            await logger.ainfo(
                "schema_drift_fix_applied",
                run_id=str(context.run_id),
                operation=operation,
                columns_added=list(columns.keys()),
            )
        elif operation == "escalate":
            await logger.ainfo(
                "schema_drift_escalated",
                run_id=str(context.run_id),
                operation=operation,
            )
        else:
            await logger.ainfo(
                "schema_drift_fix_applied",
                run_id=str(context.run_id),
                operation=operation,
                fix_detail=proposed_fix,
            )
