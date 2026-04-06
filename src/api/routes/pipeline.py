"""Pipeline trigger and status endpoints.

POST /pipeline/trigger creates a new run and kicks off the orchestrator
in the background.  GET /pipeline/{run_id}/status returns the current
state including all stages.
"""

from __future__ import annotations

import asyncio
import uuid

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.dependencies import get_app_settings, get_db_session
from src.config import Settings
from src.models.pipeline import PipelineRun
from src.models.schemas import (
    PipelineRunDetailResponse,
    PipelineRunResponse,
    PipelineStageResponse,
    PipelineTriggerRequest,
)
from src.pipeline.orchestrator import PipelineOrchestrator

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/pipeline", tags=["pipeline"])


async def _run_pipeline_background(run_id: uuid.UUID, config: dict) -> None:
    """Execute pipeline in the background so the trigger endpoint returns immediately.

    Errors are captured inside the orchestrator and persisted to the
    database, so they do not need to propagate here.
    """
    orchestrator = PipelineOrchestrator()
    try:
        await orchestrator.run_pipeline(run_id, config)
    except Exception as exc:
        await logger.aerror(
            "background_pipeline_failure",
            run_id=str(run_id),
            error=str(exc),
        )


@router.post("/trigger", response_model=PipelineRunResponse, status_code=202)
async def trigger_pipeline(
    request: PipelineTriggerRequest,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> PipelineRunResponse:
    """Start a new pipeline run.

    Returns 202 Accepted immediately.  The actual execution happens
    in a background task so the caller is not blocked.
    """
    run = PipelineRun(
        source_name=request.source_name,
        status="pending",
        config_snapshot={"source_name": request.source_name, **request.config},
    )
    session.add(run)
    await session.flush()

    await logger.ainfo(
        "pipeline_triggered",
        run_id=str(run.id),
        source_name=request.source_name,
    )

    config = {"source_name": request.source_name, **request.config}
    background_tasks.add_task(_run_pipeline_background, run.id, config)

    return PipelineRunResponse.model_validate(run)


@router.get("/{run_id}/status", response_model=PipelineRunDetailResponse)
async def get_pipeline_status(
    run_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> PipelineRunDetailResponse:
    """Get the current status of a pipeline run including all stages.

    Returns 404 if the run_id does not exist.
    """
    result = await session.execute(
        select(PipelineRun)
        .options(selectinload(PipelineRun.stages))
        .where(PipelineRun.id == run_id)
    )
    run = result.scalar_one_or_none()

    if run is None:
        raise HTTPException(status_code=404, detail=f"Pipeline run {run_id} not found")

    return PipelineRunDetailResponse(
        id=run.id,
        source_name=run.source_name,
        status=run.status,  # type: ignore[arg-type]
        started_at=run.started_at,
        finished_at=run.finished_at,
        config_snapshot=run.config_snapshot,
        error_summary=run.error_summary,
        created_at=run.created_at,
        stages=[PipelineStageResponse.model_validate(stage) for stage in run.stages],
    )
