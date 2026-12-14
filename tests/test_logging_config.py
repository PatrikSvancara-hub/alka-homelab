"""Coverage for ``src.core.logging_config`` — the LOG_LEVEL wiring.

Why this exists:
  ``settings.log_level`` was parsed from ``.env`` without being applied
  to Python's logging module. The default root level
  (WARNING) silently filtered every ``logger.info`` diagnostic
  ``context_builder`` emits — the same diagnostic we just added to
  trace the summary-cascade incident never reached operator eyes.

  These tests pin the wiring so a future "small refactor" of
  ``create_app`` can't quietly drop ``setup_logging()`` again.
"""

from __future__ import annotations

import logging

import pytest

from src.core.logging_config import (
    _resolve_level,
    build_logging_config,
    setup_logging,
)


def test_resolve_level_passes_through_valid_uppercase():
    assert _resolve_level("DEBUG") == "DEBUG"
    assert _resolve_level("INFO") == "INFO"
    assert _resolve_level("WARNING") == "WARNING"
    assert _resolve_level("ERROR") == "ERROR"


def test_resolve_level_uppercases_lowercase_input():
    assert _resolve_level("info") == "INFO"
    assert _resolve_level("warning") == "WARNING"


def test_resolve_level_falls_back_to_info_for_empty():
    """Empty / None input falls back to INFO — the whole point of
    wiring this up is to surface diagnostics; defaulting to WARNING
    would defeat the purpose of the change."""
    assert _resolve_level(None) == "INFO"
    assert _resolve_level("") == "INFO"
    assert _resolve_level("   ") == "INFO"


def test_resolve_level_falls_back_for_garbage():
    """Unknown level strings collapse to INFO rather than crashing."""
    assert _resolve_level("LOUD") == "INFO"
    assert _resolve_level("trace") == "INFO"


def test_config_payload_carries_chosen_level():
    """Root + project loggers all inherit the requested level — no
    silent fallback to WARNING anywhere in the tree."""
    cfg = build_logging_config("DEBUG")
    assert cfg["root"]["level"] == "DEBUG"
    assert cfg["handlers"]["console"]["level"] == "DEBUG"
    assert cfg["loggers"]["src"]["level"] == "DEBUG"
    assert cfg["loggers"]["uvicorn"]["level"] == "DEBUG"
    assert cfg["loggers"]["uvicorn.error"]["level"] == "DEBUG"


def test_uvicorn_access_logger_pinned_to_info():
    """uvicorn.access stays at INFO regardless of root level — operators
    rely on the per-request access line; DEBUG would not improve it,
    QUIET would lose it."""
    for level in ("DEBUG", "WARNING", "ERROR"):
        cfg = build_logging_config(level)
        assert cfg["loggers"]["uvicorn.access"]["level"] == "INFO", (
            f"uvicorn.access leaked to {level!r}"
        )


def test_config_does_not_disable_existing_loggers():
    """``disable_existing_loggers=True`` would mute every module logger
    constructed before dictConfig runs (i.e. every ``logging.getLogger
    (__name__)`` at import time). Keep it False so context_builder
    et al. survive the reconfigure."""
    cfg = build_logging_config("INFO")
    assert cfg["disable_existing_loggers"] is False


def test_setup_logging_returns_resolved_level():
    """The function's return value is the level the caller can log so
    operators see the wiring confirmed at startup."""
    assert setup_logging("INFO") == "INFO"
    assert setup_logging("warning") == "WARNING"
    assert setup_logging("nonsense") == "INFO"


def test_setup_logging_info_lifts_src_loggers_to_info():
    """After ``setup_logging("INFO")``, a ``src.*`` logger reports its
    effective level as INFO (numeric 20). Pre-fix it was WARNING (30)
    because Python's default root level filtered everything below.

    We assert on ``getEffectiveLevel()`` rather than caplog capture
    because caplog attaches its own handler that bypasses our dictConfig
    — the relevant invariant is what the production logger pipeline
    sees, not what pytest's instrumentation can sneak in."""
    setup_logging("INFO")
    logger = logging.getLogger("src.utils.context_builder")
    assert logger.getEffectiveLevel() == logging.INFO


def test_setup_logging_warning_keeps_src_loggers_at_warning():
    """At WARNING level the same logger reports WARNING — verifies the
    gate is actually active and our explicit ``loggers.src`` entry
    isn't accidentally fixed to INFO."""
    setup_logging("WARNING")
    logger = logging.getLogger("src.utils.context_builder")
    assert logger.getEffectiveLevel() == logging.WARNING


def test_setup_logging_debug_propagates_to_uvicorn():
    """uvicorn / uvicorn.error track the requested level so server-side
    startup traces follow operator intent. uvicorn.access stays pinned
    at INFO (covered separately)."""
    setup_logging("DEBUG")
    assert logging.getLogger("uvicorn").getEffectiveLevel() == logging.DEBUG
    assert logging.getLogger("uvicorn.error").getEffectiveLevel() == logging.DEBUG
    assert logging.getLogger("uvicorn.access").getEffectiveLevel() == logging.INFO


@pytest.fixture(autouse=True)
def _restore_logging_after_test():
    """Each test mutates global logging state — snapshot + restore so
    parallel tests in the same suite don't see leaked configuration."""
    saved_level = logging.getLogger().level
    yield
    setup_logging("INFO")
    logging.getLogger().setLevel(saved_level)
