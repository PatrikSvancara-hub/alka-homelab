"""P4 — single source of truth for the general/news engines list (plan P4, B3).

``settings.searxng_general_news_engines`` is sent as an explicit ``engines=``
param on every general/news search (CAPTCHA-routing workaround). It used to
rot silently: qwant+startpage stayed in the Python default long after
settings.yml dropped them — SearXNG 2026.7.17 ignores unknown
names quietly, so the drift only shows as dead engine slots.

Rule of ownership: the config default MUST equal the keep_only engines of
searxng/settings.yml that declare a ``general`` or ``news`` category. IT-only
engines (github/stackexchange/pypi) stay on the ``categories=`` path and MUST
NOT appear in the list. Categories below were read from the running SearXNG
2026.7.17 ``/config`` endpoint.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.core.config import settings

SETTINGS_YML = Path(__file__).resolve().parents[1] / "searxng" / "settings.yml"

ENGINE_CATEGORIES: dict[str, list[str]] = {
    "yandex": ["general"],
    "duckduckgo": ["general"],
    "yahoo": ["general"],
    "startpage": ["general"],
    "github": ["it"],
    "stackexchange": ["it"],
    "pypi": ["it"],
}


def _keep_only_engines() -> list[str]:
    doc = yaml.safe_load(SETTINGS_YML.read_text())
    keep = doc["use_default_settings"]["engines"]["keep_only"]
    return [str(e).strip() for e in keep]


def _general_news_subset(engines: list[str]) -> list[str]:
    missing = sorted(set(engines) - ENGINE_CATEGORIES.keys())
    if missing:
        pytest.fail(
            f"settings.yml keep_only contains engine(s) unknown to the test "
            f"category map: {missing}. Update ENGINE_CATEGORIES — this is "
            f"exactly the drift P4 pins against."
        )
    return [e for e in engines if set(ENGINE_CATEGORIES[e]) & {"general", "news"}]


def test_config_default_mirrors_settings_yml_general_news() -> None:
    mirrored = _general_news_subset(_keep_only_engines())

    configured = [e.strip() for e in settings.searxng_general_news_engines.split(",") if e.strip()]

    assert set(configured) == set(mirrored), (
        f"searxng_general_news_engines drift: config={sorted(configured)} "
        f"settings.yml general/news={sorted(mirrored)} — fix both together"
    )
    assert configured, "general/news engines list must not be empty"


def test_unknown_engine_in_settings_yml_fails_the_mirror_test() -> None:
    with pytest.raises(pytest.fail.Exception):
        _general_news_subset(["duckduckgo", "some-new-engine"])
