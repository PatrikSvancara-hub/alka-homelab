"""drop orphan skill table

The ``skill`` table existed in the production database
without a matching SQLAlchemy entity, repository, route, or migration
in Alka's codebase — a leftover from an earlier prototype where
"skills" were a custom Alka concept distinct from OWU's ``tool`` table.

After the architectural decision that **OWU is the single source of
truth for knowledge / prompts / tools**, the orphan table has no
caller and no plan to acquire one — what users call "skills" in the
OWU UI is the ``tool`` table, exposed via the read-only MCP bridge
(``alka_owu_list_tools`` / ``alka_owu_get_tool``).

Dropping the orphan removes the schema/code drift so ``alembic
upgrade head`` against a fresh database produces exactly the tables
the running code references — no more silent extras.

``IF EXISTS`` keeps this idempotent for:

  * the production database where the table is present;
  * fresh installs (Postgres) where the table was never created;
  * the in-memory SQLite test database where the test fixtures never
    materialise it.

The downgrade re-creates the original schema verbatim (column types,
NOT NULL flags, unique constraint on ``name``, indexes on
``user_id`` / ``updated_at``) so a rollback to the previous revision
restores the table shape exactly. We cannot restore row data because
no copy exists — production was already at 0 rows when this migration
was authored.

Revision ID: o7p8q9r0s1t2
Revises:     n6o7p8q9r0s1
"""

import sqlalchemy as sa
from alembic import op

revision = "o7p8q9r0s1t2"
down_revision = "n6o7p8q9r0s1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Drop the orphan skill table if it exists."""
    op.execute("DROP TABLE IF EXISTS skill")


def downgrade() -> None:
    """Re-create the original skill table schema.

    Mirrors the schema observed in production before the drop —
    ``id`` / ``user_id`` as ``character varying``, ``name`` UNIQUE,
    ``updated_at`` / ``created_at`` as epoch-second ``bigint``. No row
    data is restored.
    """
    op.create_table(
        "skill",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("meta", sa.JSON(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("idx_skill_updated_at", "skill", ["updated_at"])
    op.create_index("idx_skill_user_id", "skill", ["user_id"])
