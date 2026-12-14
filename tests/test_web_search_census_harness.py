"""P1 census harness tests — "Web search accuracy" (ALKA #22).

Unit tests pre run_census.py: klasifikácia SearXNG odpovedí (regresia NameError
bugu z prého behu census — unresponsive_engines [[engine, reason], ...]),
scrubbenie tajomstiev z /config a uzamknutie LIMITOV z TASK.md P1 ako kontrakt.
Bez siete.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = REPO_ROOT / "docs" / "plans" / "websearch_accuracy_2026-11-21" / "eval"

_spec = importlib.util.spec_from_file_location("run_census", EVAL_DIR / "run_census.py")
assert _spec and _spec.loader
rc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rc)


def test_classify_captcha_pair_shape() -> None:
    """Regresia: unresponsive_engines má SearXNG tvar [[engine, reason], ...]."""
    data = {"results": [], "unresponsive_engines": [["duckduckgo", "captcha"]]}
    cls, urls, n, ur = rc.classify(data, "duckduckgo")
    assert cls == "CAPTCHA"
    assert ur == ["duckduckgo:captcha"]
    assert urls == [] and n == 0


def test_classify_ratelimit_counts_as_block() -> None:
    data = {
        "results": [{"url": "https://x.sk/1"}],
        "unresponsive_engines": [["seznam", "rate limit"]],
    }
    cls, urls, n, ur = rc.classify(data, "seznam")
    assert cls == "CAPTCHA"
    assert "seznam:rate limit" in ur
    assert urls == ["https://x.sk/1"] and n == 1


def test_classify_ok_with_unrelated_suspension() -> None:
    data = {
        "results": [{"url": "https://a.example"}],
        "unresponsive_engines": [["other", "timeout"]],
    }
    cls, urls, n, ur = rc.classify(data, "mojeek")
    assert cls == "OK" and urls == ["https://a.example"] and n == 1
    assert ur == ["other:timeout"]


def test_classify_empty_suspended_and_empty0() -> None:
    assert (
        rc.classify({"results": [], "unresponsive_engines": [["e", "timeout"]]}, "e")[0]
        == "EMPTY_SUSPENDED"
    )
    assert rc.classify({"results": [], "unresponsive_engines": []}, "e")[0] == "EMPTY0"


def test_classify_non_dict_is_error() -> None:
    assert rc.classify("<html>boom</html>", "brave")[0] == "ERROR"


def test_classify_plain_string_unresponsive() -> None:
    data = {"results": [], "unresponsive_engines": ["blocked-engine"]}
    cls, urls, n, ur = rc.classify(data, "blocked-engine")
    assert cls in ("EMPTY_SUSPENDED", "CAPTCHA")
    assert ur == ["blocked-engine"]


def test_scrub_masks_secrets_in_config() -> None:
    cfg = {
        "engines": [{"name": "marginalia", "api_key": "public", "categories": ["general"]}],
        "secret": "s3cr3t",
    }
    s = rc.scrub(cfg)
    assert s["engines"][0]["api_key"] == "<SCRUBBED>"
    assert s["secret"] == "<SCRUBBED>"
    assert s["engines"][0]["categories"] == ["general"]


def test_census_limits_locked_to_task_contract() -> None:
    """TASK.md P1: >=3 s vsadek, DDG >=6 s a <=12 volani, <=220 celkom, 3captcha=>BLOCKED."""
    assert rc.MIN_GAP_S >= 3.0
    assert rc.DDG_GAP_S >= 6.0
    assert rc.DDG_MAX_CALLS <= 12
    assert rc.TOTAL_MAX_CALLS <= 220
    assert rc.CAPTCHA_STREAK_MAX == 3
    assert "duckduckgo" in rc.ENGINES and {"yandex", "swisscows", "luxxle"} <= set(rc.ENGINES)
    assert rc.REPEATS >= 2
    qtexts = {q["q"] for q in rc.QUERIES.values()}
    assert {"python.org latest", "ziglang download", "ollama releases"} <= qtexts


def test_next_wait_global_gap_enforced_on_ddg_round_boundary() -> None:
    """Regrese z měření: DDG na hranici round MUSI
    dodrzet globalni >=3s od posledneho (luxxle) volani, ne jen DDG-vs-DDG 6s."""
    now = 10_000.0
    w = rc.next_wait_s(now, last_call=now - 0.5, last_ddg=now - 30.0, engine="duckduckgo")
    assert w >= 2.5, f"globalni gap ignorovan => back-to-back volani (bug 2026-11-20): wait={w}"
    w2 = rc.next_wait_s(now, last_call=now - 9.0, last_ddg=now - 4.0, engine="duckduckgo")
    assert w2 >= 2.0, w2
    assert (
        abs(rc.next_wait_s(now, last_call=now - 4.0, last_ddg=now - 20.0, engine="mojeek")) < 0.01
    )
