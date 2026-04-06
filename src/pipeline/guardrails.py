"""Guardrail engine for agent action approval tiers.

Actions are classified into three tiers based on their blast radius:
- Tier 1 (auto-approve): safe, idempotent operations like retries
- Tier 2 (require review): operations that change schema or backfill data
- Tier 3 (blocked): destructive operations that should never run autonomously

The tier mapping is configurable via environment variables so that
teams can adjust their risk tolerance without code changes.
"""

from __future__ import annotations

from enum import StrEnum


class GuardrailVerdict(StrEnum):
    """Outcome of evaluating an action against the guardrail tiers."""

    AUTO_APPROVE = "auto_approve"
    REQUIRE_REVIEW = "require_review"
    BLOCKED = "blocked"

    @property
    def tier(self) -> int:
        """Numeric tier for persistence in the agent_decisions table."""
        tier_map = {
            GuardrailVerdict.AUTO_APPROVE: 1,
            GuardrailVerdict.REQUIRE_REVIEW: 2,
            GuardrailVerdict.BLOCKED: 3,
        }
        return tier_map[self]


# Default tier assignments -- actions not listed here default to tier 2
# so that unknown actions are conservatively escalated for review.
TIER_1_ACTIONS = frozenset({
    "retry",
    "schema_mapping",
    "null_fill",
    "dedup",
    "log_and_continue",
    "dead_letter",
})

TIER_3_ACTIONS = frozenset({
    "table_drop",
    "production_overwrite",
    "truncate_table",
})


class GuardrailEngine:
    """Evaluates proposed actions against the approval tier system.

    The engine accepts a list of actions that require human approval
    (from config) and merges them with the hardcoded tier-3 blocked
    list.  This allows runtime configuration of the review tier
    without compromising the safety of the blocked tier.
    """

    def __init__(self, approval_required_actions: list[str] | None = None) -> None:
        self._review_actions: frozenset[str] = frozenset(approval_required_actions or [])

    def evaluate(self, action_type: str) -> GuardrailVerdict:
        """Classify an action into the appropriate guardrail tier.

        Priority: tier 3 (blocked) > configured review actions > tier 1 (auto) > default tier 2.
        """
        if action_type in TIER_3_ACTIONS:
            return GuardrailVerdict.BLOCKED

        if action_type in self._review_actions:
            return GuardrailVerdict.REQUIRE_REVIEW

        if action_type in TIER_1_ACTIONS:
            return GuardrailVerdict.AUTO_APPROVE

        # Unknown actions default to tier 2 for conservative safety
        return GuardrailVerdict.REQUIRE_REVIEW

    def get_tier(self, action_type: str) -> int:
        """Return the numeric tier for an action type."""
        return self.evaluate(action_type).tier
