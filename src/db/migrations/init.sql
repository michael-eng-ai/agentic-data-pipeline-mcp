-- Agentic Data Pipeline -- initial schema
-- All tables use UUID primary keys and timestamptz for timezone safety.

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ============================================================
-- Pipeline runs: one row per orchestrated execution
-- ============================================================
CREATE TABLE IF NOT EXISTS pipeline_runs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_name     VARCHAR(255) NOT NULL,
    status          VARCHAR(50)  NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','running','completed','failed','cancelled')),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    config_snapshot JSONB        NOT NULL DEFAULT '{}',
    error_summary   TEXT,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX idx_pipeline_runs_status     ON pipeline_runs (status);
CREATE INDEX idx_pipeline_runs_created_at ON pipeline_runs (created_at);

-- ============================================================
-- Pipeline stages: granular status per stage within a run
-- ============================================================
CREATE TABLE IF NOT EXISTS pipeline_stages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id          UUID         NOT NULL REFERENCES pipeline_runs (id) ON DELETE CASCADE,
    stage_name      VARCHAR(100) NOT NULL
                        CHECK (stage_name IN ('ingest','validate','transform','load')),
    status          VARCHAR(50)  NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','running','completed','failed','skipped')),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    metrics         JSONB        NOT NULL DEFAULT '{}',
    error_detail    TEXT,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX idx_pipeline_stages_run_id ON pipeline_stages (run_id);

-- ============================================================
-- Agent decisions: every autonomous choice an agent made
-- ============================================================
CREATE TABLE IF NOT EXISTS agent_decisions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id          UUID         NOT NULL REFERENCES pipeline_runs (id) ON DELETE CASCADE,
    stage_name      VARCHAR(100) NOT NULL,
    agent_type      VARCHAR(100) NOT NULL
                        CHECK (agent_type IN ('schema_drift','quality_fix','routing')),
    action_type     VARCHAR(100) NOT NULL,
    guardrail_tier  INTEGER      NOT NULL CHECK (guardrail_tier BETWEEN 1 AND 3),
    status          VARCHAR(50)  NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','approved','executed','rejected','escalated')),
    analysis        JSONB        NOT NULL DEFAULT '{}',
    reasoning       TEXT         NOT NULL DEFAULT '',
    proposed_fix    JSONB        NOT NULL DEFAULT '{}',
    confidence      NUMERIC(5,4) CHECK (confidence BETWEEN 0 AND 1),
    approved_by     VARCHAR(255),
    executed_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX idx_agent_decisions_run_id    ON agent_decisions (run_id);
CREATE INDEX idx_agent_decisions_status    ON agent_decisions (status);
CREATE INDEX idx_agent_decisions_agent     ON agent_decisions (agent_type);

-- ============================================================
-- Audit logs: immutable event stream for compliance
-- ============================================================
CREATE TABLE IF NOT EXISTS audit_logs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    decision_id     UUID         REFERENCES agent_decisions (id) ON DELETE SET NULL,
    run_id          UUID         REFERENCES pipeline_runs (id) ON DELETE SET NULL,
    event_type      VARCHAR(100) NOT NULL,
    actor           VARCHAR(255) NOT NULL DEFAULT 'system',
    payload         JSONB        NOT NULL DEFAULT '{}',
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX idx_audit_logs_run_id      ON audit_logs (run_id);
CREATE INDEX idx_audit_logs_decision_id ON audit_logs (decision_id);
CREATE INDEX idx_audit_logs_event_type  ON audit_logs (event_type);
CREATE INDEX idx_audit_logs_created_at  ON audit_logs (created_at);
