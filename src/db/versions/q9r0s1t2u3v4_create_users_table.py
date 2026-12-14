"""create users table

Brings the ``users`` ORM entity under Alembic management. Until now
the table was created at startup by ``Base.metadata.create_all`` in
``src/scripts/db_migrate.sh`` and ``src/core/lifespan.py`` — both
have been removed in favour of this migration so the schema lives
in exactly one place.

For existing databases the table will already be present from the
previous ``create_all`` path; this migration uses
``CREATE TABLE IF NOT EXISTS`` (via raw SQL) so the first deploy
after this change is a no-op on production and a real
table-create on freshly seeded databases.

Columns mirror :class:`src.common.db.entity.user.User`:

  - ``id``               UUID primary key. Generated app-side via
                         ``uuid.uuid4`` — no server default so the
                         column matches what the ORM has been
                         creating.
  - ``email``            unique, indexed.
  - ``hashed_password``  passlib bcrypt digest.
  - ``api_key``          unique, nullable, indexed — permanent API
                         key for ``/v1/*`` routes.
  - ``is_active`` /
    ``is_superuser``     booleans, ORM-side default (``True`` /
                         ``False``), no server default — matches
                         the ORM definition.
  - ``created_at``       ``TIMESTAMP WITH TIME ZONE DEFAULT NOW()``.

Revision ID: q9r0s1t2u3v4
Revises:     p8q9r0s1t2u3
"""

from alembic import op

revision = "q9r0s1t2u3v4"
down_revision = "p8q9r0s1t2u3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create ``users`` table + supporting indexes idempotently.

    Raw SQL with ``IF NOT EXISTS`` so the first deploy on a
    production database — where the table already exists from the
    legacy ``create_all`` path — is a safe no-op. New databases
    get the same shape that ``Base.metadata.create_all`` used to
    produce.
    """
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id              UUID         NOT NULL PRIMARY KEY,
            email           VARCHAR(255) NOT NULL UNIQUE,
            hashed_password VARCHAR(255) NOT NULL,
            api_key         VARCHAR(64)  UNIQUE,
            is_active       BOOLEAN      NOT NULL,
            is_superuser    BOOLEAN      NOT NULL,
            created_at      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_users_email ON users (email)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_users_api_key ON users (api_key)")


def downgrade() -> None:
    """Drop ``users`` table + its indexes."""
    op.execute("DROP INDEX IF EXISTS ix_users_api_key")
    op.execute("DROP INDEX IF EXISTS ix_users_email")
    op.execute("DROP TABLE IF EXISTS users")
