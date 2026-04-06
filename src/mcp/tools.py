"""MCP tool definitions for pipeline management.

Each tool is a self-contained function that queries the database and
returns structured results.  Tools are registered on the MCP server
so that Claude Desktop (or any MCP client) can inspect and manage
pipeline runs without needing direct database access.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

import structlog
from sqlalchemy import select, update

from src.db.session import get_session
from src.models.audit import AgentDecision, AuditLog
from src.models.pipeline import PipelineRun

logger = structlog.get_logger(__name__)


async def list_pipeline_runs(limit: int = 20, status_filter: str | None = None) -> list[dict[str, Any]]:
    """List recent pipeline runs with optional status filtering.

    Provides an overview of pipeline health by showing the most recent
    runs, their status, and timing information.
    """
    async with get_session() as session:
        query = select(PipelineRun).order_by(PipelineRun.created_at.desc()).limit(limit)
        if status_filter:
            query = query.where(PipelineRun.status == status_filter)
        result = await session.execute(query)
        runs = result.scalars().all()

    return [
        {
            "id": str(run.id),
            "source_name": run.source_name,
            "status": run.status,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "error_summary": run.error_summary,
            "created_at": run.created_at.isoformat(),
        }
        for run in runs
    ]


async def get_pipeline_status(run_id: str) -> dict[str, Any]:
    """Get detailed status of a specific pipeline run including stages.

    Returns the full state tree so an operator can see exactly where
    a run is or where it failed.
    """
    run_uuid = uuid.UUID(run_id)
    async with get_session() as session:
        result = await session.execute(select(PipelineRun).where(PipelineRun.id == run_uuid))
        run = result.scalar_one_or_none()

        if run is None:
            return {"error": f"Pipeline run {run_id} not found"}

        await session.refresh(run, ["stages"])

        return {
            "id": str(run.id),
            "source_name": run.source_name,
            "status": run.status,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "error_summary": run.error_summary,
            "config_snapshot": run.config_snapshot,
            "stages": [
                {
                    "id": str(stage.id),
                    "stage_name": stage.stage_name,
                    "status": stage.status,
                    "started_at": stage.started_at.isoformat() if stage.started_at else None,
                    "finished_at": stage.finished_at.isoformat() if stage.finished_at else None,
                    "metrics": stage.metrics,
                    "error_detail": stage.error_detail,
                }
                for stage in run.stages
            ],
        }


async def list_agent_decisions(
    run_id: str | None = None,
    agent_type: str | None = None,
    status_filter: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Query agent decisions with flexible filtering.

    Supports filtering by run, agent type, and decision status so that
    operators can focus on pending approvals or review past decisions.
    """
    async with get_session() as session:
        query = select(AgentDecision).order_by(AgentDecision.created_at.desc()).limit(limit)

        if run_id:
            query = query.where(AgentDecision.run_id == uuid.UUID(run_id))
        if agent_type:
            query = query.where(AgentDecision.agent_type == agent_type)
        if status_filter:
            query = query.where(AgentDecision.status == status_filter)

        result = await session.execute(query)
        decisions = result.scalars().all()

    return [
        {
            "id": str(dec.id),
            "run_id": str(dec.run_id),
            "stage_name": dec.stage_name,
            "agent_type": dec.agent_type,
            "action_type": dec.action_type,
            "guardrail_tier": dec.guardrail_tier,
            "status": dec.status,
            "reasoning": dec.reasoning,
            "confidence": float(dec.confidence) if dec.confidence else None,
            "created_at": dec.created_at.isoformat(),
        }
        for dec in decisions
    ]


async def approve_pending_action(decision_id: str, approved_by: str = "mcp_operator") -> dict[str, Any]:
    """Approve a tier-2 escalated decision so it can be executed.

    Only decisions in 'escalated' or 'pending' status can be approved.
    The approval is recorded in the audit log for traceability.
    """
    decision_uuid = uuid.UUID(decision_id)
    async with get_session() as session:
        result = await session.execute(select(AgentDecision).where(AgentDecision.id == decision_uuid))
        decision = result.scalar_one_or_none()

        if decision is None:
            return {"error": f"Decision {decision_id} not found"}
        if decision.status not in ("escalated", "pending"):
            return {"error": f"Decision is in '{decision.status}' state and cannot be approved"}

        decision.approve(approved_by)
        decision.execute()

        audit_entry = AuditLog(
            decision_id=decision.id,
            run_id=decision.run_id,
            event_type="manual_approval",
            actor=approved_by,
            payload={"action_type": decision.action_type, "guardrail_tier": decision.guardrail_tier},
        )
        session.add(audit_entry)

    await logger.ainfo(
        "decision_manually_approved",
        decision_id=decision_id,
        approved_by=approved_by,
    )

    return {"status": "approved", "decision_id": decision_id, "approved_by": approved_by}


async def reject_pending_action(decision_id: str, rejected_by: str = "mcp_operator") -> dict[str, Any]:
    """Reject a pending or escalated decision.

    Rejected decisions are permanently closed.  The rejection is
    recorded in the audit log.
    """
    decision_uuid = uuid.UUID(decision_id)
    async with get_session() as session:
        result = await session.execute(select(AgentDecision).where(AgentDecision.id == decision_uuid))
        decision = result.scalar_one_or_none()

        if decision is None:
            return {"error": f"Decision {decision_id} not found"}
        if decision.status not in ("escalated", "pending"):
            return {"error": f"Decision is in '{decision.status}' state and cannot be rejected"}

        decision.reject(rejected_by)

        audit_entry = AuditLog(
            decision_id=decision.id,
            run_id=decision.run_id,
            event_type="manual_rejection",
            actor=rejected_by,
            payload={"action_type": decision.action_type, "guardrail_tier": decision.guardrail_tier},
        )
        session.add(audit_entry)

    await logger.ainfo(
        "decision_manually_rejected",
        decision_id=decision_id,
        rejected_by=rejected_by,
    )

    return {"status": "rejected", "decision_id": decision_id, "rejected_by": rejected_by}


async def trigger_pipeline_run(source_name: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Create a new pipeline run record and return its ID.

    The actual execution is handled by the orchestrator; this tool
    only creates the run record so that status tracking begins
    immediately.
    """
    run = PipelineRun(
        source_name=source_name,
        status="pending",
        config_snapshot=config or {},
    )
    async with get_session() as session:
        session.add(run)

    await logger.ainfo(
        "pipeline_run_triggered_via_mcp",
        run_id=str(run.id),
        source_name=source_name,
    )

    return {
        "run_id": str(run.id),
        "source_name": source_name,
        "status": "pending",
    }
