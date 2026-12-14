"""replace users.is_superuser with users.role

Switches the User entity's coarse-grained authorisation field from a
single boolean (``is_superuser``) to a string enum (``role``) so the
surface scales beyond two states without another migration.

Backfill rule:
  * ``is_superuser = TRUE``  → ``role = 'admin'``
  * ``is_superuser = FALSE`` → ``role = 'user'``

Idempotent — uses ``IF NOT EXISTS`` / ``IF EXISTS`` for every step so
the first deploy on an existing production DB (where the table came
from the legacy ``create_all`` path or the previous Alembic head) is
a safe no-op for whichever steps already ran.

Revision ID: r0s1t2u3v4w5
Revises:     q9r0s1t2u3v4
"""

from alembic import op

revision = "r0s1t2u3v4w5"
down_revision = "q9r0s1t2u3v4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``role`` column, backfill from ``is_superuser``, drop the old column."""
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS role VARCHAR(32)")

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM information_schema.columns
                WHERE table_name = 'users'
                  AND column_name = 'is_superuser'
            ) THEN
                UPDATE users
                SET role = CASE
                    WHEN is_superuser = TRUE THEN 'admin'
                    ELSE 'user'
                END
                WHERE role IS NULL;
            ELSE
                UPDATE users SET role = 'user' WHERE role IS NULL;
            END IF;
        END
        $$;
        """
    )

    op.execute("ALTER TABLE users ALTER COLUMN role SET DEFAULT 'user'")
    op.execute("ALTER TABLE users ALTER COLUMN role SET NOT NULL")
    op.execute(
        """
        ALTER TABLE users
        DROP CONSTRAINT IF EXISTS ck_users_role_vocab
        """
    )
    op.execute(
        """
        ALTER TABLE users
        ADD CONSTRAINT ck_users_role_vocab
        CHECK (role IN ('admin', 'user'))
        """
    )

    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS is_superuser")


def downgrade() -> None:
    """Reverse: re-create ``is_superuser`` from ``role`` and drop ``role``."""
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_superuser BOOLEAN")
    op.execute(
        """
        UPDATE users
        SET is_superuser = (role = 'admin')
        WHERE is_superuser IS NULL
        """
    )
    op.execute("ALTER TABLE users ALTER COLUMN is_superuser SET DEFAULT FALSE")
    op.execute("ALTER TABLE users ALTER COLUMN is_superuser SET NOT NULL")
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_role_vocab")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS role")
