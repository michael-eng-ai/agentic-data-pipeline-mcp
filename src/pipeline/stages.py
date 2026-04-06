"""Pipeline stage implementations.

Each stage is a coroutine that processes data and returns a result dict.
Stages raise StageError on failure, which carries enough context for
the agent system to diagnose and potentially fix the issue.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


class StageError(Exception):
    """Raised when a pipeline stage fails with diagnostic context.

    The details dict is passed directly to the appropriate agent
    so it has all the context it needs to analyze the failure.
    """

    def __init__(self, stage_name: str, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.stage_name = stage_name
        self.details = details


@dataclass
class StageResult:
    """Outcome of a successful stage execution."""

    stage_name: str
    record_count: int = 0
    metrics: dict[str, Any] = field(default_factory=dict)


async def run_ingest_stage(run_id: uuid.UUID, config: dict[str, Any]) -> StageResult:
    """Extract data from the configured source.

    In production this would connect to databases, APIs, or file
    systems.  Here it simulates ingestion and validates that the
    source configuration is present.
    """
    source_name = config.get("source_name", "")
    if not source_name:
        raise StageError(
            stage_name="ingest",
            message="Missing source_name in pipeline config",
            details={"config": config, "error_type": "configuration_error"},
        )

    simulated_schema = config.get("source_schema")
    record_count = config.get("simulated_record_count", 1000)

    await logger.ainfo(
        "ingest_stage_complete",
        run_id=str(run_id),
        source_name=source_name,
        record_count=record_count,
    )

    return StageResult(
        stage_name="ingest",
        record_count=record_count,
        metrics={
            "source_name": source_name,
            "record_count": record_count,
            "schema_columns": list(simulated_schema.keys()) if simulated_schema else [],
        },
    )


async def run_validate_stage(
    run_id: uuid.UUID,
    config: dict[str, Any],
    ingest_result: StageResult,
) -> StageResult:
    """Validate data quality and schema conformance.

    Runs configurable quality checks and raises StageError if any
    blocking issues are found.  The error details contain the full
    check results so the quality agent can reason about fixes.
    """
    expected_schema: dict[str, str] = config.get("expected_schema", {})
    current_schema: dict[str, str] = config.get("source_schema", {})
    quality_checks: list[dict[str, Any]] = config.get("quality_checks", [])

    # Schema drift detection
    if expected_schema and current_schema and expected_schema != current_schema:
        raise StageError(
            stage_name="validate",
            message="Schema drift detected between source and expected schema",
            details={
                "current_schema": current_schema,
                "expected_schema": expected_schema,
                "error_type": "schema_drift",
            },
        )

    # Quality check evaluation
    blocking_failures = [
        check for check in quality_checks
        if float(check.get("metric_value", 0)) >= 0.50
    ]

    if blocking_failures:
        raise StageError(
            stage_name="validate",
            message=f"{len(blocking_failures)} blocking quality check(s) failed",
            details={
                "quality_checks": quality_checks,
                "blocking_count": len(blocking_failures),
                "error_type": "quality_failure",
            },
        )

    await logger.ainfo(
        "validate_stage_complete",
        run_id=str(run_id),
        checks_passed=len(quality_checks) - len(blocking_failures),
        total_checks=len(quality_checks),
    )

    return StageResult(
        stage_name="validate",
        record_count=ingest_result.record_count,
        metrics={
            "checks_total": len(quality_checks),
            "checks_passed": len(quality_checks),
            "schema_validated": bool(expected_schema),
        },
    )


async def run_transform_stage(
    run_id: uuid.UUID,
    config: dict[str, Any],
    validate_result: StageResult,
) -> StageResult:
    """Apply business transformations to validated data.

    Transformations are defined in config and applied sequentially.
    This stage is typically idempotent -- re-running produces the
    same output given the same input.
    """
    transformations = config.get("transformations", [])

    await logger.ainfo(
        "transform_stage_complete",
        run_id=str(run_id),
        transformations_applied=len(transformations),
        record_count=validate_result.record_count,
    )

    return StageResult(
        stage_name="transform",
        record_count=validate_result.record_count,
        metrics={
            "transformations_applied": len(transformations),
            "input_records": validate_result.record_count,
            "output_records": validate_result.record_count,
        },
    )


async def run_load_stage(
    run_id: uuid.UUID,
    config: dict[str, Any],
    transform_result: StageResult,
) -> StageResult:
    """Load transformed data into the target system.

    Simulates loading and can raise StageError to test the routing
    agent's handling of transient and permanent failures.
    """
    target_system = config.get("target_system", "warehouse")
    simulate_error = config.get("simulate_load_error")

    if simulate_error:
        raise StageError(
            stage_name="load",
            message=simulate_error.get("error_message", "Load failed"),
            details={
                "error_message": simulate_error.get("error_message", "Load failed"),
                "error_code": simulate_error.get("error_code", "UNKNOWN"),
                "target_system": target_system,
                "retry_count": simulate_error.get("retry_count", 0),
                "error_type": "load_failure",
            },
        )

    await logger.ainfo(
        "load_stage_complete",
        run_id=str(run_id),
        target_system=target_system,
        record_count=transform_result.record_count,
    )

    return StageResult(
        stage_name="load",
        record_count=transform_result.record_count,
        metrics={
            "target_system": target_system,
            "records_loaded": transform_result.record_count,
        },
    )
