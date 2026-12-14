"""Application-wide Python logging configuration.

Pulled out as a dedicated module so the entry point + tests can call
``setup_logging()`` in isolation, and so the (potentially noisy) handler
wiring stays out of :mod:`src.core.lifespan` (which runs *after*
uvicorn has already attached its own handlers).

Why this exists at all:
  :data:`settings.log_level` is parsed from ``.env`` but nothing in the
  codebase historically applied it to Python's ``logging`` module. The
  default level on the root logger is :data:`logging.WARNING`, which
  silently filtered every ``logger.info(...)`` diagnostic in
  :mod:`src.utils.context_builder` (summary attempt traces, assembled-
  token counts, …). Operators never saw them in container logs and
  diagnostics drifted out of the operator's mental model.

Apply once, at the top of :func:`src.core.app_factory.create_app`,
before any router is mounted and before lifespan runs. Idempotent —
``dictConfig`` clears + reapplies, so calling it twice does no harm.

Why not :func:`logging.basicConfig`:
  ``basicConfig`` is a no-op when the root logger already has handlers
  (uvicorn attaches its own at boot). ``dictConfig`` with
  ``disable_existing_loggers=False`` lets us own the levels while
  preserving uvicorn's structured access-log handler.
"""

from __future__ import annotations

import logging
import logging.config
from typing import Final

from src.core.config import settings

_VALID_LEVELS: Final[frozenset[str]] = frozenset(
    {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"}
)


def _resolve_level(raw: str | None) -> str:
    """Normalise a level string to one Python's logging accepts.

    Falls back to ``INFO`` (not ``WARNING``) when the configured value
    is missing or unparseable — the whole point of wiring this up is to
    surface diagnostics; defaulting to a quieter level would defeat it.
    """
    if not raw:
        return "INFO"
    normalised = raw.strip().upper()
    if normalised not in _VALID_LEVELS:
        return "INFO"
    return normalised


def build_logging_config(level: str) -> dict:
    """Return the dictConfig payload for the given level.

    Public so tests can introspect the level wiring without invoking
    ``logging.config.dictConfig`` (which mutates global state).
    """
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "format": "%(asctime)s %(levelname)s %(name)s: %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "level": level,
                "formatter": "default",
            },
        },
        "root": {
            "level": level,
            "handlers": ["console"],
        },
        "loggers": {
            "src": {"level": level, "handlers": [], "propagate": True},
            "uvicorn": {"level": level, "handlers": [], "propagate": True},
            "uvicorn.error": {"level": level, "handlers": [], "propagate": True},
            "uvicorn.access": {
                "level": "INFO",
                "handlers": [],
                "propagate": True,
            },
        },
    }


def setup_logging(level: str | None = None) -> str:
    """Configure Python logging from ``settings.log_level``.

    Args:
        level: optional explicit override; defaults to
            :data:`settings.log_level`. Useful in tests that want to
            assert behaviour at a non-production level.

    Returns:
        The resolved level string actually applied. Caller can log it
        once to confirm wiring took effect.
    """
    effective = _resolve_level(level if level is not None else settings.log_level)
    logging.config.dictConfig(build_logging_config(effective))
    return effective
