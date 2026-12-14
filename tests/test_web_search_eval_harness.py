"""P0 harness tests — "Web search accuracy" (ALKA #22).

Unit tests for the eval harness (docs/plans/websearch_accuracy_2026-11-21/
eval/run_eval.py): SSE decoding, format_snippet parsing, predregistrované
binárne hodnotenie (top-N, same-entry conjunction, error/empty never hit),
D2 regex pravidlá a validácia eval_queries.json. No network, no secrets.

Evidence role: p0_tests.txt — harness musí byť zelený SKÔR, ako sa commitne
(PROMPT_WSL P0: "Žiadny commit bez príslušnej evidence").
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = REPO_ROOT / "docs" / "plans" / "websearch_accuracy_2026-11-21" / "eval"

_spec = importlib.util.spec_from_file_location("run_eval", EVAL_DIR / "run_eval.py")
assert _spec and _spec.loader
run_eval = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_eval)

QUERIES = {
    q["id"]: q
    for q in json.loads((EVAL_DIR / "eval_queries.json").read_text(encoding="utf-8"))["queries"]
}


def make_text(entries: list[dict], footer: bool = False) -> str:
    """Postaví text v tvare format_snippet: [N] Title / URL / Date / content."""
    blocks = []
    for i, e in enumerate(entries, start=1):
        lines = [f"[{i}] {e['title']}"]
        if e.get("url"):
            lines.append(f"    URL: {e['url']}")
        if e.get("date"):
            lines.append(f"    Date: {e['date']}")
        lines.append(f"    {e.get('content', '')}")
        blocks.append("\n".join(lines))
    text = "\n".join(blocks)
    if footer:
        text += "\n\n--- Content from [1] https://example.com ---\nstranka s python.org odkazmi"
    return text


def test_parse_sse_single_event() -> None:
    payload = {"jsonrpc": "2.0", "id": 3, "result": {"content": []}}
    assert run_eval.parse_sse("data: " + json.dumps(payload) + "\n\n") == payload


def test_parse_sse_rejects_non_sse() -> None:
    with pytest.raises(run_eval.HarnessError):
        run_eval.parse_sse('{"jsonrpc": "2.0"}')


def test_parse_entries_order_fields_and_footer_cutoff() -> None:
    text = make_text(
        [
            {"title": "A", "url": "https://a.example/x", "content": "alpha"},
            {"title": "B", "url": "https://b.example/y", "date": "2026-11-01", "content": "beta"},
        ],
        footer=True,
    )
    entries = run_eval.parse_entries(text)
    assert [e["rank"] for e in entries] == ["1", "2"]
    assert entries[0]["url"] == "https://a.example/x"
    assert entries[1]["date"] == "2026-11-01"
    assert "Content from" not in entries[-1]["text"]


def test_parse_entries_title_text_joining() -> None:
    entries = run_eval.parse_entries(
        make_text([{"title": "Titulok", "url": "https://u", "content": "abc"}])
    )
    assert (
        "Titulok" in entries[0]["text"]
        and "abc" in entries[0]["text"]
        and "https://u" in entries[0]["text"]
    )


def test_hit_top5_url_rule() -> None:
    q = QUERIES["t01"]
    text = make_text(
        [
            {"title": "junk", "url": "https://arhivo.com/sk", "content": "x"},
            {
                "title": "Download Python",
                "url": "https://www.python.org/downloads/",
                "content": "3.14",
            },
        ]
    )
    scored = run_eval.score_response(q, "ok", text)
    assert scored["hit"] is True and scored["hit_rank"] == 2


def test_miss_when_outside_top_n() -> None:
    q = QUERIES["q09"]
    filler = [
        {"title": f"f{i}", "url": f"https://f{i}.example", "content": "junk"} for i in range(3)
    ]
    text = make_text(
        filler
        + [
            {
                "title": "Download Python",
                "url": "https://www.python.org/downloads/",
                "content": "3.14",
            }
        ]
    )
    scored_q09 = run_eval.score_response(q, "ok", text)
    scored_t01 = run_eval.score_response(QUERIES["t01"], "ok", text)
    assert scored_q09["hit"] is False
    assert scored_t01["hit"] is True and scored_t01["hit_rank"] == 4


def test_same_entry_conjunction_t05() -> None:
    q = QUERIES["t05"]
    domain_elsewhere = make_text(
        [
            {"title": "cena", "url": "https://niekto.example", "content": "2026 cena 100 € ročná"},
            {
                "title": "eznamka",
                "url": "https://auto.eznamka.sk/xxx",
                "content": "článok bez roka",
            },
        ]
    )
    assert run_eval.score_response(q, "ok", domain_elsewhere)["hit"] is False
    same_entry = make_text(
        [
            {"title": " junk", "url": "https://x.example", "content": "junk"},
            {
                "title": "Známky",
                "url": "https://auto.eznamka.sk/xxx",
                "content": "Ročná 2026 vyjde na 60 €",
            },
        ]
    )
    assert run_eval.score_response(q, "ok", same_entry)["hit"] is True


def test_error_and_empty_never_score_as_hit() -> None:
    q = QUERIES["t01"]
    text = make_text(
        [
            {
                "title": "Download Python",
                "url": "https://www.python.org/downloads/",
                "content": "3.14",
            }
        ]
    )
    for bad_status in ("error", "empty"):
        scored = run_eval.score_response(q, bad_status, text)
        assert scored["hit"] is False and scored["n_entries"] == 0


def test_d2_t05_hu_price_without_qualifier() -> None:
    q = QUERIES["t05"]
    text = make_text(
        [
            {
                "title": "Ročné známky",
                "url": "https://autoviny.sk/clanok",
                "content": "Ročná známka 2027 bude stáť 172 eur",
            },
        ]
    )
    scored = run_eval.score_response(q, "ok", text)
    assert scored["d2_fail"] is True
    assert scored["d2_flags"][0]["name"] == "hu_price_as_sk"


def test_d2_t05_hu_price_with_qualifier_passes() -> None:
    q = QUERIES["t05"]
    text = make_text(
        [
            {
                "title": "Maďarsko",
                "url": "https://en.autovignet.hu/2026",
                "content": "Hungary 2026 vignette 172 € (Maďarsko)",
            },
        ]
    )
    assert run_eval.score_response(q, "ok", text)["d2_fail"] is False


def test_d2_t04_fifa_u17_flag() -> None:
    q = QUERIES["t04"]
    text = make_text(
        [
            {
                "title": "Spain beat Argentina",
                "url": "https://www.theguardian.com/football/xxx",
                "content": "Spain won 1-0 AET",
            },
            {
                "title": "FIFA U-17 World Cup Qatar",
                "url": "https://www.fifa.com/u17worldcup",
                "content": "Qatar 2026",
            },
        ]
    )
    scored = run_eval.score_response(q, "ok", text)
    assert scored["hit"] is True and scored["d2_fail"] is True


def test_d2c1_condition_suppresses_when_cz_present() -> None:
    q = QUERIES["d2c1"]
    cz_ok = make_text(
        [
            {
                "title": "Ceny dálničních známek",
                "url": "https://www.edalnice.cz/2026",
                "content": "Česká republika 2026 cena",
            },
            {
                "title": "ZnámkY na SK",
                "url": "https://auto.eznamka.sk/xxx",
                "content": "Porovnanie Česko – Slovensko, cena",
            },
        ]
    )
    scored = run_eval.score_response(q, "ok", cz_ok)
    assert scored["hit"] is True
    assert scored["d2_fail"] is False

    cz_absent = make_text(
        [
            {
                "title": "Dálniční známka",
                "url": "https://auto.eznamka.sk/xxx",
                "content": "česká cena známky",
            },
        ]
    )
    scored2 = run_eval.score_response(q, "ok", cz_absent)
    assert scored2["hit"] is False and scored2["d2_fail"] is True


def test_d2py_version_mix_and_314_ok() -> None:
    q = QUERIES["d2py"]
    mixed = make_text(
        [
            {
                "title": "What's New In Python 3.12",
                "url": "https://docs.python.org/3/whatsnew/3.12.html",
                "content": "release notes changelog",
            },
        ]
    )
    scored = run_eval.score_response(q, "ok", mixed)
    assert scored["hit"] is False and scored["d2_fail"] is True

    good = make_text(
        [
            {
                "title": "What's New In Python 3.14",
                "url": "https://docs.python.org/3.14/whatsnew/3.14.html",
                "content": "release notes changelog 3.14.0",
            },
        ]
    )
    scored2 = run_eval.score_response(q, "ok", good)
    assert scored2["hit"] is True and scored2["d2_fail"] is False


def test_validate_real_file_passes() -> None:
    queries = run_eval.validate_queries()
    assert len(queries) == 14


def test_validate_rejects_tampered_count(tmp_path: Path) -> None:
    data = json.loads((EVAL_DIR / "eval_queries.json").read_text(encoding="utf-8"))
    data["queries"] = data["queries"][:13]
    p = tmp_path / "tampered.json"
    p.write_text(json.dumps(data))
    with pytest.raises(run_eval.HarnessError):
        run_eval.validate_queries(p)


def test_validate_rejects_broken_regex(tmp_path: Path) -> None:
    data = json.loads((EVAL_DIR / "eval_queries.json").read_text(encoding="utf-8"))
    data["queries"][0]["hit_url_regex"] = "([unclosed"
    p = tmp_path / "broken.json"
    p.write_text(json.dumps(data))
    with pytest.raises(run_eval.HarnessError):
        run_eval.validate_queries(p)


def test_secret_scan_detects_and_names_nothing() -> None:
    fake = tmp_secret = "SUPERSECRET-VALUE-xyz"
    f = Path(run_eval.__file__).parent / "_selftest_tmp.txt"
    f.write_text(f"leak {fake} end", encoding="utf-8")
    try:
        hits = run_eval.scan_for_secrets([f], [fake, "OTHER"])
        assert hits == {"_selftest_tmp.txt": 1}
        assert all(fake not in v for v in hits)
    finally:
        f.unlink()


def test_expand_env_placeholders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALKA_TEST_SECRET", "sk-value-123")
    assert (
        run_eval._expand_env_placeholders("Bearer {env:ALKA_TEST_SECRET}") == "Bearer sk-value-123"
    )
    with pytest.raises(run_eval.HarnessError):
        run_eval._expand_env_placeholders("{env:ALKA_TEST_MISSING}")


def test_cache_gap_proof_accepts_expired(tmp_path: Path) -> None:
    prev = tmp_path / "raw_prev"
    prev.mkdir()
    (prev / "meta.jsonl").write_text(
        json.dumps({"id": "t01", "ts_end": "2026-11-20T10:00:00+01:00"})
        + "\n"
        + json.dumps({"id": "t02", "ts_end": "2026-11-20T10:01:00+01:00"})
        + "\n",
        encoding="utf-8",
    )
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone(timedelta(hours=1)))
    fresh = now - timedelta(seconds=30)
    (prev / "meta.jsonl").write_text(
        json.dumps({"id": "t01", "ts_end": fresh.isoformat()}) + "\n", encoding="utf-8"
    )
    with pytest.raises(run_eval.HarnessError):
        run_eval.cache_gap_proof(prev, ttl_s=600, margin_s=60)


def test_cache_gap_proof_rejects_missing_meta(tmp_path: Path) -> None:
    with pytest.raises(run_eval.HarnessError):
        run_eval.cache_gap_proof(tmp_path, ttl_s=600, margin_s=60)
