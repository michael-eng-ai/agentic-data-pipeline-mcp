"""Tests for the guardrail engine.

Validates that actions are correctly classified into tiers and that
the configurable review list merges properly with the hardcoded
blocked list.
"""

from __future__ import annotations

import pytest

from src.pipeline.guardrails import GuardrailEngine, GuardrailVerdict


class TestGuardrailVerdict:
    """Test the GuardrailVerdict enum properties."""

    def test_auto_approve_is_tier_1(self) -> None:
        assert GuardrailVerdict.AUTO_APPROVE.tier == 1

    def test_require_review_is_tier_2(self) -> None:
        assert GuardrailVerdict.REQUIRE_REVIEW.tier == 2

    def test_blocked_is_tier_3(self) -> None:
        assert GuardrailVerdict.BLOCKED.tier == 3


class TestGuardrailEngine:
    """Test action classification across all three tiers."""

    @pytest.fixture
    def engine(self) -> GuardrailEngine:
        """Engine with a typical review configuration."""
        return GuardrailEngine(approval_required_actions=["column_drop", "type_change", "backfill"])

    def test_retry_is_auto_approved(self, engine: GuardrailEngine) -> None:
        """Retry is a safe, idempotent operation -- always tier 1."""
        # Arrange -- engine from fixture

        # Act
        verdict = engine.evaluate("retry")

        # Assert
        assert verdict == GuardrailVerdict.AUTO_APPROVE
        assert engine.get_tier("retry") == 1

    def test_schema_mapping_is_auto_approved(self, engine: GuardrailEngine) -> None:
        """Schema mapping (additive) is safe -- tier 1."""
        assert engine.evaluate("schema_mapping") == GuardrailVerdict.AUTO_APPROVE

    def test_null_fill_is_auto_approved(self, engine: GuardrailEngine) -> None:
        """Null filling with defaults is safe -- tier 1."""
        assert engine.evaluate("null_fill") == GuardrailVerdict.AUTO_APPROVE

    def test_dedup_is_auto_approved(self, engine: GuardrailEngine) -> None:
        """Deduplication is idempotent -- tier 1."""
        assert engine.evaluate("dedup") == GuardrailVerdict.AUTO_APPROVE

    def test_dead_letter_is_auto_approved(self, engine: GuardrailEngine) -> None:
        """Dead-letter routing is non-destructive -- tier 1."""
        assert engine.evaluate("dead_letter") == GuardrailVerdict.AUTO_APPROVE

    def test_column_drop_requires_review(self, engine: GuardrailEngine) -> None:
        """Column drops are configured to require review -- tier 2."""
        # Arrange -- column_drop is in approval_required_actions

        # Act
        verdict = engine.evaluate("column_drop")

        # Assert
        assert verdict == GuardrailVerdict.REQUIRE_REVIEW
        assert engine.get_tier("column_drop") == 2

    def test_type_change_requires_review(self, engine: GuardrailEngine) -> None:
        """Type changes are configured to require review -- tier 2."""
        assert engine.evaluate("type_change") == GuardrailVerdict.REQUIRE_REVIEW

    def test_table_drop_is_always_blocked(self, engine: GuardrailEngine) -> None:
        """Table drops are hardcoded as blocked -- tier 3, regardless of config."""
        # Arrange -- table_drop is in TIER_3_ACTIONS

        # Act
        verdict = engine.evaluate("table_drop")

        # Assert
        assert verdict == GuardrailVerdict.BLOCKED
        assert engine.get_tier("table_drop") == 3

    def test_production_overwrite_is_always_blocked(self, engine: GuardrailEngine) -> None:
        """Production overwrites are always blocked -- tier 3."""
        assert engine.evaluate("production_overwrite") == GuardrailVerdict.BLOCKED

    def test_unknown_action_defaults_to_review(self, engine: GuardrailEngine) -> None:
        """Actions not in any tier default to review for safety."""
        # Arrange -- "custom_dangerous_action" is not in any list

        # Act
        verdict = engine.evaluate("custom_dangerous_action")

        # Assert
        assert verdict == GuardrailVerdict.REQUIRE_REVIEW

    def test_blocked_overrides_configured_review(self) -> None:
        """Tier 3 hardcoded list takes precedence over config review list."""
        # Arrange -- table_drop in both review config AND tier 3
        engine = GuardrailEngine(approval_required_actions=["table_drop"])

        # Act
        verdict = engine.evaluate("table_drop")

        # Assert -- tier 3 wins
        assert verdict == GuardrailVerdict.BLOCKED

    def test_empty_review_list_still_has_auto_and_blocked(self) -> None:
        """Engine with no configured review actions still respects tier 1 and 3."""
        # Arrange
        engine = GuardrailEngine(approval_required_actions=[])

        # Act & Assert
        assert engine.evaluate("retry") == GuardrailVerdict.AUTO_APPROVE
        assert engine.evaluate("table_drop") == GuardrailVerdict.BLOCKED
        assert engine.evaluate("something_unknown") == GuardrailVerdict.REQUIRE_REVIEW
