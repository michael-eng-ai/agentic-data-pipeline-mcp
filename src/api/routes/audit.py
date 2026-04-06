"""Audit log query endpoints.

Provides read-only access to agent decisions and the immutable audit
trail.  Supports filtering by run, agent type, and status so that
operators can quickly find pending approvals or investigate past
decisions.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import get_db_session
from src.models.audit import AgentDecision, AuditLog
from src.models.schemas import (
    AgentDecisionResponse,
    AuditLogResponse,
    DecisionApprovalRequest,
)

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("/decisions", response_model=list[AgentDecisionResponse])
async def list_decisions(
    run_id: uuid.UUID | None = Query(default=None, description="Filter by pipeline run"),
    agent_type: str | None = Query(default=None, description="Filter by agent type"),
    status: str | None = Query(default=None, description="Filter by decision status"),
    limit: int = Query(default=50, ge=1, le=500),
    session: AsyncSession = Depends(get_db_session),
) -> list[AgentDecisionResponse]:
    """Query agent decisions with flexible filtering.

    Returns decisions ordered by creation time (newest first) so that
    the most recent actions are immediately visible.
    """
    query = select(AgentDecision).order_by(AgentDecision.created_at.desc()).limit(limit)

    if run_id is not None:
        query = query.where(AgentDecision.run_id == run_id)
    if agent_type is not None:
        query = query.where(AgentDecision.agent_type == agent_type)
    if status is not None:
        query = query.where(AgentDecision.status == status)

    result = await session.execute(query)
    decisions = result.scalars().all()

    return [AgentDecisionResponse.model_validate(dec) for dec in decisions]


@router.get("/decisions/{decision_id}", response_model=AgentDecisionResponse)
async def get_decision_detail(
    decision_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> AgentDecisionResponse:
    """Get full detail of a specific agent decision.

    Includes the complete analysis, reasoning chain, proposed fix,
    and approval status -- everything needed for a post-mortem review.
    """
    result = await session.execute(
        select(AgentDecision).where(AgentDecision.id == decision_id)
    )
    decision = result.scalar_one_or_none()

    if decision is None:
        raise HTTPException(status_code=404, detail=f"Decision {decision_id} not found")

    return AgentDecisionResponse.model_validate(decision)


@router.post("/decisions/{decision_id}/approve", response_model=AgentDecisionResponse)
async def approve_decision(
    decision_id: uuid.UUID,
    request: DecisionApprovalRequest,
    session: AsyncSession = Depends(get_db_session),
) -> AgentDecisionResponse:
    """Approve a pending or escalated agent decision.

    Only decisions in 'pending' or 'escalated' status can be approved.
    The approval is recorded with the approver identity for the audit trail.
    """
    result = await session.execute(
        select(AgentDecision).where(AgentDecision.id == decision_id)
    )
    decision = result.scalar_one_or_none()

    if decision is None:
        raise HTTPException(status_code=404, detail=f"Decision {decision_id} not found")

    if decision.status not in ("pending", "escalated"):
        raise HTTPException(
            status_code=422,
            detail=f"Decision is in '{decision.status}' state and cannot be approved",
        )

    decision.approve(request.approved_by)
    decision.execute()

    audit_entry = AuditLog(
        decision_id=decision.id,
        run_id=decision.run_id,
        event_type="manual_approval",
        actor=request.approved_by,
        payload={"action_type": decision.action_type, "guardrail_tier": decision.guardrail_tier},
    )
    session.add(audit_entry)
    await session.flush()

    return AgentDecisionResponse.model_validate(decision)


@router.post("/decisions/{decision_id}/reject", response_model=AgentDecisionResponse)
async def reject_decision(
    decision_id: uuid.UUID,
    request: DecisionApprovalRequest,
    session: AsyncSession = Depends(get_db_session),
) -> AgentDecisionResponse:
    """Reject a pending or escalated agent decision.

    Rejected decisions are permanently closed and the rejection is
    recorded in the audit trail.
    """
    result = await session.execute(
        select(AgentDecision).where(AgentDecision.id == decision_id)
    )
    decision = result.scalar_one_or_none()

    if decision is None:
        raise HTTPException(status_code=404, detail=f"Decision {decision_id} not found")

    if decision.status not in ("pending", "escalated"):
        raise HTTPException(
            status_code=422,
            detail=f"Decision is in '{decision.status}' state and cannot be rejected",
        )

    decision.reject(request.approved_by)

    audit_entry = AuditLog(
        decision_id=decision.id,
        run_id=decision.run_id,
        event_type="manual_rejection",
        actor=request.approved_by,
        payload={"action_type": decision.action_type, "guardrail_tier": decision.guardrail_tier},
    )
    session.add(audit_entry)
    await session.flush()

    return AgentDecisionResponse.model_validate(decision)


@router.get("/logs", response_model=list[AuditLogResponse])
async def list_audit_logs(
    run_id: uuid.UUID | None = Query(default=None),
    event_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    session: AsyncSession = Depends(get_db_session),
) -> list[AuditLogResponse]:
    """Query the immutable audit log with optional filters.

    The audit log is append-only and records every significant event
    in the pipeline lifecycle including agent decisions, approvals,
    rejections, and pipeline state transitions.
    """
    query = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)

    if run_id is not None:
        query = query.where(AuditLog.run_id == run_id)
    if event_type is not None:
        query = query.where(AuditLog.event_type == event_type)

    result = await session.execute(query)
    logs = result.scalars().all()

    return [AuditLogResponse.model_validate(log_entry) for log_entry in logs]
