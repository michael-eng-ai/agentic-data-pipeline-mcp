"""Airflow DAG for scheduled agentic pipeline execution.

Triggers pipeline runs via the FastAPI endpoint so that all execution
logic stays in the application layer.  Airflow handles scheduling,
retries, and alerting while the app handles orchestration and agents.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator
from airflow.utils.dates import days_ago

PIPELINE_API_URL = os.environ.get("PIPELINE_API_URL", "http://app:8000")

DEFAULT_SOURCES = [
    "crm_dynamics_365",
    "erp_oracle",
    "billing_system",
]

default_args = {
    "owner": "data-engineering",
    "depends_on_past": False,
    "email_on_failure": False,
    "email_on_retry": False,
    "retries": 1,
    "retry_delay": timedelta(minutes=5),
}


def trigger_pipeline_run(source_name: str, **kwargs: object) -> dict:
    """Call the pipeline trigger endpoint and return the run_id.

    Uses httpx instead of requests because it is already a project
    dependency and supports both sync and async usage.
    """
    import httpx

    response = httpx.post(
        f"{PIPELINE_API_URL}/pipeline/trigger",
        json={"source_name": source_name, "config": {}},
        timeout=30.0,
    )
    response.raise_for_status()
    result = response.json()

    run_id = result.get("id")
    kwargs.get("ti", None)  # type: ignore[union-attr]

    return {"run_id": str(run_id), "source_name": source_name, "status": result.get("status")}


def check_pipeline_status(source_name: str, **kwargs: object) -> dict:
    """Poll the pipeline status endpoint until completion or timeout.

    Airflow retries handle transient failures, so this function only
    needs to check the final state and raise on failure.
    """
    import time

    import httpx

    ti = kwargs.get("ti")
    trigger_result = ti.xcom_pull(task_ids=f"trigger_{source_name}")  # type: ignore[union-attr]

    if not trigger_result:
        raise ValueError(f"No trigger result found for source {source_name}")

    run_id = trigger_result["run_id"]
    max_wait_seconds = 300
    poll_interval = 10
    elapsed = 0

    while elapsed < max_wait_seconds:
        response = httpx.get(
            f"{PIPELINE_API_URL}/pipeline/{run_id}/status",
            timeout=15.0,
        )
        response.raise_for_status()
        status_data = response.json()

        pipeline_status = status_data.get("status")
        if pipeline_status == "completed":
            return {"run_id": run_id, "status": "completed", "source_name": source_name}
        if pipeline_status == "failed":
            error = status_data.get("error_summary", "Unknown error")
            raise RuntimeError(f"Pipeline run {run_id} failed for {source_name}: {error}")
        if pipeline_status == "cancelled":
            raise RuntimeError(f"Pipeline run {run_id} was cancelled for {source_name}")

        time.sleep(poll_interval)
        elapsed += poll_interval

    raise TimeoutError(f"Pipeline run {run_id} for {source_name} did not complete within {max_wait_seconds}s")


with DAG(
    dag_id="agentic_data_pipeline",
    default_args=default_args,
    description="Scheduled agentic data pipeline with Claude-powered agents",
    schedule_interval="0 6 * * *",
    start_date=days_ago(1),
    catchup=False,
    tags=["data-pipeline", "agentic", "mcp"],
    max_active_runs=1,
) as dag:
    for source in DEFAULT_SOURCES:
        trigger_task = PythonOperator(
            task_id=f"trigger_{source}",
            python_callable=trigger_pipeline_run,
            op_kwargs={"source_name": source},
        )

        check_task = PythonOperator(
            task_id=f"check_{source}",
            python_callable=check_pipeline_status,
            op_kwargs={"source_name": source},
        )

        trigger_task >> check_task
