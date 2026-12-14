-- Migration 007
-- Per-session character lock + reproducible regeneration for image_gen.
--   seed                  — Forge seed (reuse to regenerate identical image)
--   model_name, sampler,
--   cfg_scale             — exact generation parameters (audit + replay)
--   character_descriptor  — extracted subject description, reused across
--                           subsequent generations in the same session

-- generated_images is a legacy table (see src/db/versions/README.md): it
-- exists only on long-lived prod DBs. Guard its absence the same way as
-- alembic revision x6y7z8a9b0c1 so fresh/restored DBs stay idempotent.
DO $$
BEGIN
    IF to_regclass('public.generated_images') IS NOT NULL THEN
        ALTER TABLE generated_images
            ADD COLUMN IF NOT EXISTS seed BIGINT,
            ADD COLUMN IF NOT EXISTS model_name TEXT,
            ADD COLUMN IF NOT EXISTS sampler TEXT,
            ADD COLUMN IF NOT EXISTS cfg_scale REAL,
            ADD COLUMN IF NOT EXISTS character_descriptor TEXT;

        -- Fast lookup of the most recent image in a session for character lock.
        CREATE INDEX IF NOT EXISTS idx_generated_images_project_created
            ON generated_images (project_id, created_at DESC);
    END IF;
END
$$;
