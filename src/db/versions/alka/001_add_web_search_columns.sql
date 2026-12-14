-- Migration 001: add web search columns to projects table
-- Run with: psql "$DATABASE_URL" -f src/db/versions/alka/001_add_web_search_columns.sql

ALTER TABLE projects ADD COLUMN IF NOT EXISTS needs_web BOOLEAN DEFAULT FALSE;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS web_context TEXT;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS web_reason TEXT;
