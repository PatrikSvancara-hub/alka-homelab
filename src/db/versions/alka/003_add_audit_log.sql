-- Migration 003: add integration_audit_log table
-- Run with: psql "$DATABASE_URL" -f src/db/versions/alka/003_add_audit_log.sql

CREATE TABLE IF NOT EXISTS integration_audit_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id TEXT NOT NULL,
    session_id TEXT,
    source VARCHAR(32) NOT NULL,
    use_case VARCHAR(32),
    needs_web BOOLEAN,
    attachment_count INTEGER,
    pipeline_status VARCHAR(32),
    duration_ms INTEGER,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_source ON integration_audit_log (source);
CREATE INDEX IF NOT EXISTS idx_audit_created_at ON integration_audit_log (created_at);
