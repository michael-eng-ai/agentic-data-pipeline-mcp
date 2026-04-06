# Agentic Data Pipeline with MCP

Autonomous data pipeline orchestration where Claude-powered agents detect schema drift, fix data quality failures, and route decisions through structured audit logs -- all exposed via Model Context Protocol (MCP) tools.

## Architecture

```
Airflow DAG (schedule)
       |
       v
  FastAPI (trigger)
       |
       v
  Orchestrator
       |
  +---------+---------+---------+
  | Ingest  | Validate| Transform| Load
  +---------+---------+---------+
       |         |         |        |
       v         v         v        v
  On failure -> Agent decides -> Guardrail check -> Execute or Escalate
       |
       v
  Audit Log (Postgres) + MCP Tools (inspect, approve, override)
```

### Agent Types

- **Schema Drift Agent**: detects added/removed/changed columns, auto-maps additive changes, escalates breaking changes
- **Quality Fix Agent**: classifies severity, attempts automated fixes (dedup, null fill, type cast), escalates when confidence is low
- **Routing Agent**: distinguishes transient vs permanent load failures, applies exponential backoff or dead-letter routing

### Guardrail Tiers

| Tier | Actions | Approval |
|------|---------|----------|
| 1 - Auto | retry, schema mapping, null filling | Automatic |
| 2 - Review | column drops, type changes, backfills | Human review required |
| 3 - Blocked | table drops, production overwrites | Always blocked |

## Quick Start

```bash
cp .env.example .env
# Edit .env with your ANTHROPIC_API_KEY

docker compose up -d
```

- FastAPI: http://localhost:8000/docs
- Airflow: http://localhost:8080 (admin/admin)

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check src/ tests/
mypy src/
```

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | /pipeline/trigger | Start a pipeline run |
| GET | /pipeline/{run_id}/status | Check run status |
| GET | /audit/decisions | Query agent decisions |
| GET | /audit/decisions/{id} | Decision detail with full context |
| GET | /health | Health check |

## MCP Tools

The MCP server exposes tools for Claude Desktop or any MCP client:

- `list_pipeline_runs` - list recent pipeline runs
- `get_pipeline_status` - get status of a specific run
- `list_agent_decisions` - query agent decisions with filters
- `approve_pending_action` - approve a tier-2 action
- `reject_pending_action` - reject a pending action
- `trigger_pipeline_run` - start a new pipeline run
