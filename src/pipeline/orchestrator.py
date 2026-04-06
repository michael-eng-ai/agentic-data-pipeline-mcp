"""Pipeline orchestrator that chains stages and invokes agents on failure.

The orchestrator runs four stages sequentially (ingest, validate,
transform, load).  When a stage fails, it dispatches to the
appropriate agent based on the error type.  The full execution is
tracked in the database so that every state transition is observable.
"""

from __future__ import annotations

import uuid
from typing import Any

import structlog

from src.agents.base import AgentContext, AgentResult
from src.agents.quality_fix import QualityFixAgent
from src.agents.routing import RoutingAgent
from src.agents.schema_drift import SchemaDriftAgent
from src.config import Settings, get_settings
from src.db.session import get_session
from src.models.audit import AuditLog
from src.models.pipeline import PipelineRun, PipelineStage
from src.pipeline.stages import (
    StageError,
    StageResult,
    run_ingest_stage,
    run_load_stage,
    run_transform_stage,
    run_validate_stage,
)

logger = structlog.get_logger(__name__)

AGENT_DISPATCH: dict[str, type] = {
    "schema_drift": SchemaDriftAgent,
    "quality_failure": QualityFixAgent,
    "load_failure": RoutingAgent,
}


class PipelineOrchestrator:
    """Coordinates the full pipeline lifecycle with agent-based recovery.

    Each stage runs within a try/except boundary.  On failure the
    orchestrator identifies the error type, instantiates the correct
    agent, and lets it attempt remediation.  The pipeline only
    continues if the agent resolves the issue at tier-1 confidence.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    async def run_pipeline(self, run_id: uuid.UUID, config: dict[str, Any]) -> PipelineRun:
        """Execute the full pipeline with agent recovery on failure.

        Returns the PipelineRun record with final status so callers
        can inspect the outcome without a separate database query.
        """
        pipeline_run = await self._load_or_create_run(run_id, config)
        pipeline_run.mark_running()

        async with get_session() as session:
            session.add(pipeline_run)

        await self._emit_audit_event(run_id, "pipeline_started", {"config": config})

        try:
            ingest_result = await self._execute_stage(
                run_id, "ingest", lambda: run_ingest_stage(run_id, config)
            )

            validate_result = await self._execute_stage(
                run_id, "validate", lambda: run_validate_stage(run_id, config, ingest_result)
            )

            transform_result = await self._execute_stage(
                run_id, "transform", lambda: run_transform_stage(run_id, config, validate_result)
            )

            await self._execute_stage(
                run_id, "load", lambda: run_load_stage(run_id, config, transform_result)
            )

            pipeline_run.mark_completed()
            await self._emit_audit_event(run_id, "pipeline_completed", {})

        except StageError as exc:
            agent_result = await self._dispatch_agent(run_id, exc)

            if agent_result and agent_result.executed:
                pipeline_run.mark_completed()
                await self._emit_audit_event(
                    run_id,
                    "pipeline_completed_with_agent_fix",
                    {"agent_type": agent_result.action_type, "decision_id": str(agent_result.decision_id)},
                )
            else:
                pipeline_run.mark_failed(str(exc))
                await self._emit_audit_event(
                    run_id,
                    "pipeline_failed",
                    {"error": str(exc), "stage": exc.stage_name},
                )

        except Exception as exc:
            pipeline_run.mark_failed(str(exc))
            await self._emit_audit_event(
                run_id,
                "pipeline_failed_unexpected",
                {"error": str(exc), "error_type": type(exc).__name__},
            )
            await logger.aerror(
                "pipeline_unexpected_failure",
                run_id=str(run_id),
                error=str(exc),
                exc_info=True,
            )

        async with get_session() as session:
            session.add(pipeline_run)

        return pipeline_run

    async def _execute_stage(
        self,
        run_id: uuid.UUID,
        stage_name: str,
        stage_fn: Any,
    ) -> StageResult:
        """Run a single stage with database tracking and structured logging."""
        stage_record = PipelineStage(run_id=run_id, stage_name=stage_name)
        stage_record.mark_running()

        async with get_session() as session:
            session.add(stage_record)

        try:
            result: StageResult = await stage_fn()
            stage_record.mark_completed(result.metrics)
            async with get_session() as session:
                session.add(stage_record)

            await logger.ainfo(
                "stage_completed",
                run_id=str(run_id),
                stage=stage_name,
                record_count=result.record_count,
            )
            return result

        except StageError:
            stage_record.mark_failed(str(stage_name))
            async with get_session() as session:
                session.add(stage_record)
            raise

    async def _dispatch_agent(self, run_id: uuid.UUID, error: StageError) -> AgentResult | None:
        """Select and invoke the appropriate agent for a stage failure.

        The error_type field in the StageError details determines which
        agent handles the failure.  If no matching agent exists, the
        error is logged and the pipeline fails without agent intervention.
        """
        error_type = error.details.get("error_type", "unknown")
        agent_class = AGENT_DISPATCH.get(error_type)

        if agent_class is None:
            await logger.awarning(
                "no_agent_for_error_type",
                run_id=str(run_id),
                error_type=error_type,
                stage=error.stage_name,
            )
            return None

        agent = agent_class(self._settings)
        context = AgentContext(
            run_id=run_id,
            stage_name=error.stage_name,
            failure_details=error.details,
        )

        await logger.ainfo(
            "agent_dispatched",
            run_id=str(run_id),
            agent_type=agent.agent_type,
            stage=error.stage_name,
        )

        return await agent.handle_failure(context)

    async def _load_or_create_run(self, run_id: uuid.UUID, config: dict[str, Any]) -> PipelineRun:
        """Load an existing run by ID or create a new one."""
        from sqlalchemy import select

        async with get_session() as session:
            result = await session.execute(select(PipelineRun).where(PipelineRun.id == run_id))
            existing = result.scalar_one_or_none()

        if existing:
            return existing

        run = PipelineRun(
            id=run_id,
            source_name=config.get("source_name", "unknown"),
            config_snapshot=config,
        )
        async with get_session() as session:
            session.add(run)

        return run

    async def _emit_audit_event(
        self,
        run_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        """Write an audit log entry for pipeline lifecycle events."""
        entry = AuditLog(
            run_id=run_id,
            event_type=event_type,
            actor="orchestrator",
            payload=payload,
        )
        async with get_session() as session:
            session.add(entry)
