"""SQLAlchemy ORM models for agent decisions and audit logs.

Agent decisions capture the full reasoning chain: what the agent
observed, how it reasoned, what it proposed, and whether the action
was approved.  Audit logs provide an immutable event stream for
compliance and post-incident review.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.pipeline import Base


class AgentDecision(Base):
    """Records every autonomous decision made by an agent."""

    __tablename__ = "agent_decisions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("pipeline_runs.id"), nullable=False)
    stage_name: Mapped[str] = mapped_column(String(100), nullable=False)
    agent_type: Mapped[str] = mapped_column(String(100), nullable=False)
    action_type: Mapped[str] = mapped_column(String(100), nullable=False)
    guardrail_tier: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="pending")
    analysis: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # type: ignore[assignment]
    reasoning: Mapped[str] = mapped_column(Text, nullable=False, default="")
    proposed_fix: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # type: ignore[assignment]
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    approved_by: Mapped[str | None] = mapped_column(String(255))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def approve(self, approver: str = "system") -> None:
        """Mark the decision as approved, recording who approved it."""
        self.status = "approved"
        self.approved_by = approver

    def execute(self) -> None:
        """Mark the decision as executed after successful action."""
        self.status = "executed"
        self.executed_at = datetime.now().astimezone()

    def reject(self, approver: str = "system") -> None:
        """Mark the decision as rejected."""
        self.status = "rejected"
        self.approved_by = approver

    def escalate(self) -> None:
        """Mark the decision as escalated for human review."""
        self.status = "escalated"


class AuditLog(Base):
    """Immutable event for the compliance audit trail."""

    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    decision_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_decisions.id"), nullable=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline_runs.id"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    actor: Mapped[str] = mapped_column(String(255), nullable=False, default="system")
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # type: ignore[assignment]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
