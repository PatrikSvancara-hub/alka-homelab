-- Migration 000: initial schema
-- Creates all base tables from scratch.
-- Run once on a fresh database before migrations 001-003.
--
-- Run with: psql "$DATABASE_URL" -f src/db/versions/alka/000_init_schema.sql

-- Required extensions
-- pgcrypto: not needed on Postgres 13+ (gen_random_uuid is built-in), kept for compatibility
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "vector";

-- ── projects ──────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS projects (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title           TEXT,
    user_input      TEXT NOT NULL,
    use_case        VARCHAR(32) NOT NULL,
    language        VARCHAR(8) DEFAULT 'sk',
    has_image       BOOLEAN DEFAULT FALSE,

    arch_plan       JSONB,
    build_plan      JSONB,

    status          VARCHAR(32) NOT NULL DEFAULT 'draft',

    total_tasks     INTEGER DEFAULT 0,
    completed_tasks INTEGER DEFAULT 0,

    session_id      TEXT DEFAULT '',
    source          VARCHAR(32) DEFAULT 'api',

    needs_web       BOOLEAN DEFAULT FALSE,
    web_context     TEXT,
    web_reason      TEXT,

    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_projects_status     ON projects (status);
CREATE INDEX IF NOT EXISTS idx_projects_session_id ON projects (session_id);

-- ── tasks ─────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS tasks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL,

    seq             INTEGER NOT NULL,
    title           TEXT NOT NULL,
    description     TEXT NOT NULL,
    acceptance      TEXT,

    assigned_agent  VARCHAR(32) NOT NULL,
    assigned_model  TEXT NOT NULL,

    context         TEXT,
    output          TEXT,
    review_output   TEXT,

    status          VARCHAR(32) NOT NULL DEFAULT 'pending',

    attempts        INTEGER DEFAULT 0,
    risk_level      VARCHAR(16) DEFAULT 'none',
    risk_notes      TEXT,

    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_tasks_project_id ON tasks (project_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status     ON tasks (status);

-- ── escalations ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS escalations (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id          UUID NOT NULL,
    project_id       UUID NOT NULL,

    reason           TEXT NOT NULL,
    stuck_output     TEXT,
    resolution       TEXT,
    resolution_type  VARCHAR(32),

    resolved_at      TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_escalations_project_id ON escalations (project_id);
CREATE INDEX IF NOT EXISTS idx_escalations_task_id    ON escalations (task_id);

-- ── notifications ─────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS notifications (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id  UUID,
    task_id     UUID,

    type        TEXT NOT NULL,
    payload     JSONB,

    sent        BOOLEAN DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_notifications_sent ON notifications (sent);

-- ── integration_audit_log ─────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS integration_audit_log (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id       TEXT NOT NULL,
    session_id       TEXT,
    source           VARCHAR(32) NOT NULL,
    use_case         VARCHAR(32),
    needs_web        BOOLEAN,
    attachment_count INTEGER,
    pipeline_status  VARCHAR(32),
    duration_ms      INTEGER,
    error            TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_source     ON integration_audit_log (source);
CREATE INDEX IF NOT EXISTS idx_audit_created_at ON integration_audit_log (created_at);
