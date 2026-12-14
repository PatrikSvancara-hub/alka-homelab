"""FastAPI lifespan — startup + shutdown sequence for the main app.

Pulled out of :mod:`src.main` so the entry point keeps no inline
logic.

Schema management is intentionally NOT done here. Every ORM table
has an Alembic migration, and ``src/scripts/db_migrate.sh`` is the
single entry point that runs them at deploy time — having the app
lifespan also call ``Base.metadata.create_all`` produced
``DuplicateTable`` crashes whenever a new Alembic migration tried
to recreate something the lifespan had already produced.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.core.api.http_api_client import close_all_http_clients
from src.db.session import engine
from src.services.api.auth import peer_trust_startup_warnings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Drain resources on shutdown.

    Startup: emit the header-trust posture warnings ONCE (config-level
    only, no DNS — see ``peer_trust_startup_warnings``).

    Shutdown (reverse order — close what depends on others first):
      * close every :class:`HttpApiClient` registered by integrations
      * dispose the async SQLAlchemy engine
    """
    for warning in peer_trust_startup_warnings():
        logger.warning("auth header-trust startup: %s", warning)

    yield

    await close_all_http_clients()
    await engine.dispose()
