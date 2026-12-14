-- Migration 008: add reset_recommended_at to the conversation summaries table
--
-- Layer 3 Tier 4 (cache pressure) sets this timestamp when the server has
-- compacted internal state and asks the client to start a fresh session.
-- NULL means no reset recommended.

ALTER TABLE conversation_summaries
    ADD COLUMN IF NOT EXISTS reset_recommended_at TIMESTAMPTZ NULL;

COMMENT ON COLUMN conversation_summaries.reset_recommended_at IS
    'Timestamp when Layer 3 Tier 4 hard-reset fired for this conversation. '
    'When non-null and recent, the response-emission path surfaces a '
    'client-facing notice asking the user to start a fresh session.';
