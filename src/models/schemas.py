"""Pydantic schemas for the API layer.

Separated from SQLAlchemy models to keep HTTP serialisation concerns
out of the persistence layer.  Every schema uses `from_attributes=True`
so it can be constructed directly from an ORM instance.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


# -- Enums ---------------------------------------------------------------

class PipelineStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class AgentType(StrEnum):
    SCHEMA_DRIFT = "schema_drift"
    QUALITY_FIX = "quality_fix"
    ROUTING = "routing"


class DecisionStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    EXECUTED = "executed"
    REJECTED = "rejected"
    ESCALATED = "escalated"


class GuardrailTier(int):
    """Guardrail approval tier (1=auto, 2=review, 3=blocked)."""

    pass


# -- Request schemas -----------------------------------------------------

class PipelineTriggerRequest(BaseModel):
    """Payload for POST /pipeline/trigger."""

    source_name: str = Field(..., min_length=1, max_length=255, description="Logical name of the data source")
    config: dict = Field(default_factory=dict, description="Runtime configuration overrides")


class DecisionApprovalRequest(BaseModel):
    """Payload for approving or rejecting a pending agent decision."""

    approved_by: str = Field(..., min_length=1, max_length=255)


# -- Response schemas ----------------------------------------------------

class PipelineStageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    stage_name: str
    status: StageStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    metrics: dict = Field(default_factory=dict)
    error_detail: str | None = None


class PipelineRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_name: str
    status: PipelineStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    config_snapshot: dict = Field(default_factory=dict)
    error_summary: str | None = None
    created_at: datetime


class PipelineRunDetailResponse(PipelineRunResponse):
    stages: list[PipelineStageResponse] = Field(default_factory=list)


class AgentDecisionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    stage_name: str
    agent_type: AgentType
    action_type: str
    guardrail_tier: int
    status: DecisionStatus
    analysis: dict = Field(default_factory=dict)
    reasoning: str = ""
    proposed_fix: dict = Field(default_factory=dict)
    confidence: float | None = None
    approved_by: str | None = None
    executed_at: datetime | None = None
    created_at: datetime


class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    decision_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    event_type: str
    actor: str
    payload: dict = Field(default_factory=dict)
    created_at: datetime


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = "0.1.0"
