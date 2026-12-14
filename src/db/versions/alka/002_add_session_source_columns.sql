-- Migration 002: add session_id and source columns to projects table
-- Run with: psql "$DATABASE_URL" -f src/db/versions/alka/002_add_session_source_columns.sql

ALTER TABLE projects ADD COLUMN IF NOT EXISTS session_id TEXT DEFAULT '';
ALTER TABLE projects ADD COLUMN IF NOT EXISTS source VARCHAR(32) DEFAULT 'api';

CREATE INDEX IF NOT EXISTS idx_projects_session_id ON projects (session_id);
