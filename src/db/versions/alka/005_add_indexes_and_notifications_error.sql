-- Migration 005
-- Composite indexes for task queue queries + escalation lookups.
-- Adds error column to notifications for webhook failure logging.

-- ── Task queue covering index ─────────────────────────────────────────────────
-- Used by run_project_tasks() every iteration:
--   WHERE project_id=$1 AND status IN ('pending','in_progress') ORDER BY seq ASC
CREATE INDEX IF NOT EXISTS ix_tasks_project_status_seq
    ON tasks (project_id, status, seq);

-- Used by _finalize_project() and the GET /projects/{id}/tasks endpoint.
CREATE INDEX IF NOT EXISTS ix_tasks_project_id
    ON tasks (project_id);

-- Used by escalation lookups in the projects endpoint.
CREATE INDEX IF NOT EXISTS ix_escalations_project_id
    ON escalations (project_id);

-- ── Notification error logging ────────────────────────────────────────────────
-- Stores webhook failure reason when sent=false.
ALTER TABLE notifications
    ADD COLUMN IF NOT EXISTS error TEXT;
