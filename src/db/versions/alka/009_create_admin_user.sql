-- 009_create_admin_user.sql
-- Seeds the default Open WebUI admin profile without changing an existing
-- user with the same ID or email. This does not create login credentials.

INSERT INTO public."user"
(id, "name", email, "role", profile_image_url, created_at, updated_at, last_active_at, settings, info, username, bio, gender, date_of_birth, profile_banner_image_url, timezone, presence_state, status_emoji, status_message, status_expires_at, oauth, scim)
VALUES (
  '00000000-0000-0000-0000-000000000000',
  'admin',
  'admin.example@homelab.com',
  'admin',
  NULL,
  0,
  0,
  0,
  '{"ui": {"version": "0.11.4", "models": ["Inkling_2_Mini"], "params": {}}}'::json,
  'null'::json,
  NULL,
  NULL,
  NULL,
  NULL,
  NULL,
  'UTC',
  NULL,
  NULL,
  NULL,
  NULL,
  'null'::json,
  'null'::json
)
ON CONFLICT DO NOTHING;
