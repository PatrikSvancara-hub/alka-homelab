-- Migration 006
-- Add user_id to projects table for session isolation.
-- Without user_id, projects were filtered only by session_id which could
-- collide across different users, causing cross-user context leakage.

ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT '';

-- Composite index for the primary lookup in _ensure_project()
CREATE INDEX IF NOT EXISTS idx_projects_user_session_status
    ON projects (user_id, session_id, status);

-- Also add user_id to conversation_summaries for complete isolation
ALTER TABLE conversation_summaries
    ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_convsummaries_user_convid
    ON conversation_summaries (user_id, conversation_id);
