"""add user_id to generated_images (A1-F4)

Closes the per-user gap for image storage. Before A1-F4:

  * ``generated_images.filename`` lived directly under
    ``IMAGE_GEN_STORAGE`` as a flat UUID basename; the owner could
    only be derived by JOIN-ing through ``projects.user_id``.
  * ``/generated/*`` was served by FastAPI ``StaticFiles`` with no
    auth — anyone who guessed (or saw in a leaked log) a UUID-named
    PNG could download it.

A1-F4 hardens both:

  * Each PNG lands under ``IMAGE_GEN_STORAGE/{user_id}/{uuid}.png``.
    The ``filename`` column now stores the relative path
    ``{user_id}/{uuid}.png`` so cleanup + lookup work without an
    extra JOIN.
  * The new ``user_id`` column is the indexed primary filter for any
    per-user query (image gallery, retention, audit).
  * The static mount is replaced by a router endpoint that verifies
    an HMAC-signed query token before streaming the file. Image URLs
    embedded in chat markdown stay clickable from OWU; the signature
     proves the URL was issued by the image service and has not expired.

Backfill (executed out of band by the operator on the running stack):

  1. ``UPDATE generated_images gi SET user_id = p.user_id
        FROM projects p WHERE gi.project_id = p.id;``
  2. Move the on-disk file from ``{storage}/{filename}`` to
     ``{storage}/{user_id}/{filename}`` and rewrite ``filename`` to
     the new relative path. Files whose owner ``user_id`` is empty
     (legacy rows from before A1-F1) stay at the flat path; the
     cleanup loop drains them via TTL.

Revision ID: x6y7z8a9b0c1
Revises:     w5x6y7z8a9b0
"""

import sqlalchemy as sa
from alembic import context, op

revision = "x6y7z8a9b0c1"
down_revision = "w5x6y7z8a9b0"
branch_labels = None
depends_on = None


def _legacy_table_exists() -> bool:
    """Keep this historical image-surface revision a no-op on fresh DBs.

    Offline SQL generation cannot inspect its eventual target, so it retains
    the original DDL for operators who generate a script for a known legacy
    schema. Online migration runs inspect the actual public schema instead.
    """
    if context.is_offline_mode():
        return True
    return sa.inspect(op.get_bind()).has_table("generated_images", schema="public")


def upgrade() -> None:
    if not _legacy_table_exists():
        return
    op.add_column(
        "generated_images",
        sa.Column("user_id", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index(
        "ix_generated_images_user_id",
        "generated_images",
        ["user_id"],
    )


def downgrade() -> None:
    if not _legacy_table_exists():
        return
    op.drop_index(
        "ix_generated_images_user_id",
        table_name="generated_images",
    )
    op.drop_column("generated_images", "user_id")
