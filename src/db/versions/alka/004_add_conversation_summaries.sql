-- Migration 004: add conversation_summaries table
-- Run with: psql "$DATABASE_URL" -f src/db/versions/alka/004_add_conversation_summaries.sql

CREATE TABLE IF NOT EXISTS conversation_summaries (
    conversation_id VARCHAR(128) PRIMARY KEY,
    summary         TEXT NOT NULL,
    message_count   INTEGER NOT NULL DEFAULT 0,
    model           VARCHAR(64) NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE conversation_summaries IS
    'Rolling summaries for long project sessions. '
    'One row per project/conversation. Upserted every 20 assistant messages.';
