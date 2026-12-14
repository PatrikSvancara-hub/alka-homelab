"""Read-only token-usage report from OpenCode's local SQLite DB.

Portable across machines: stdlib-only, no repo deps, no live model calls.
Source: ~/.local/share/opencode/opencode.db (message.data JSON per assistant turn).
See docs/plans/plan_ollama_num_parallel_scaling.md §9.7-9.8 for the methodology.

Usage:
    python3 scripts/opencode_token_stats.py
    python3 scripts/opencode_token_stats.py --near-cap-pct 85 --since-days 14
    python3 scripts/opencode_token_stats.py --json > report.json
"""

import argparse
import json
import os
import re
import socket
import sqlite3
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path


def default_db_path() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "opencode" / "opencode.db"


def strip_jsonc_comments(text: str) -> str:
    out = []
    in_string = False
    in_line_comment = False
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if in_line_comment:
            if c == "\n":
                in_line_comment = False
                out.append(c)
            i += 1
            continue
        if in_string:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            in_line_comment = True
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def load_model_caps(config_path: Path) -> dict:
    """Returns {model_name: {"base": max_tokens_or_None, "variants": {name: max_tokens}}}."""
    if not config_path.is_file():
        return {}
    raw = config_path.read_text()
    cleaned = strip_jsonc_comments(raw)
    cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
    cfg = json.loads(cleaned)
    caps = {}
    for provider in cfg.get("provider", {}).values():
        for name, model in provider.get("models", {}).items():
            base = model.get("options", {}).get("max_tokens")
            variants = {
                vname: vopts.get("max_tokens")
                for vname, vopts in model.get("variants", {}).items()
                if "max_tokens" in vopts
            }
            caps[name] = {"base": base, "variants": variants}
    return caps


def find_repo_root(script_path: Path) -> Path:
    for candidate in [script_path.parent, *script_path.parents]:
        if (candidate / "opencode" / "opencode.jsonc").is_file():
            return candidate
    return script_path.parent.parent


def percentile(sorted_vals, pct):
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (pct / 100)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return sorted_vals[f]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def main():
    script_path = Path(__file__).resolve()
    repo_root = find_repo_root(script_path)

    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--db", default=str(default_db_path()), help="Path to opencode.db")
    p.add_argument(
        "--config",
        default=str(repo_root / "opencode" / "opencode.jsonc"),
        help="opencode.jsonc path (for model max_tokens caps)",
    )
    p.add_argument(
        "--cwd-filter",
        default=str(repo_root),
        help="Substring match against message path.cwd (default: this repo's root)",
    )
    p.add_argument(
        "--models",
        default=None,
        help="Comma-separated model list override (default: all models found in config)",
    )
    p.add_argument(
        "--since-days", type=float, default=None, help="Only include messages from the last N days"
    )
    p.add_argument(
        "--near-cap-pct",
        type=float,
        default=90.0,
        help="Threshold %% of cap counted as 'near-cap' (default 90)",
    )
    p.add_argument("--json", action="store_true", help="Print JSON instead of Markdown to stdout")
    p.add_argument(
        "--out-dir",
        default=str(repo_root / "docs" / "plans" / "token_reports"),
        help="Directory to also write a timestamped report file (set to '' to skip)",
    )
    args = p.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"ERROR: opencode.db not found at {db_path}", file=sys.stderr)
        sys.exit(1)

    caps = load_model_caps(Path(args.config))
    model_filter = (
        set(m.strip() for m in args.models.split(",")) if args.models else set(caps.keys())
    )

    since_epoch_ms = None
    if args.since_days is not None:
        since_epoch_ms = int(
            (datetime.now(timezone.utc).timestamp() - args.since_days * 86400) * 1000
        )

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        'SELECT data, time_created FROM message WHERE data LIKE \'%"role":"assistant"%\''
    ).fetchall()
    conn.close()

    buckets = {}
    total_seen = 0
    finish_length_total = 0

    for row in rows:
        try:
            d = json.loads(row["data"])
        except json.JSONDecodeError:
            continue
        if d.get("role") != "assistant":
            continue
        cwd = d.get("path", {}).get("cwd", "")
        if args.cwd_filter and args.cwd_filter not in cwd:
            continue
        model = d.get("modelID")
        if model_filter and model not in model_filter:
            continue
        if since_epoch_ms is not None and row["time_created"] < since_epoch_ms:
            continue
        total_seen += 1
        variant = d.get("variant") or "base"
        tokens = d.get("tokens", {})
        finish = d.get("finish")
        if finish == "length":
            finish_length_total += 1
        key = (model, variant)
        buckets.setdefault(key, []).append(
            {
                "output": tokens.get("output", 0),
                "input": tokens.get("input", 0),
                "reasoning": tokens.get("reasoning", 0),
                "finish": finish,
            }
        )

    report_rows = []
    for (model, variant), items in sorted(buckets.items()):
        outs = sorted(i["output"] for i in items if i["output"] > 0)
        finish_length = sum(1 for i in items if i["finish"] == "length")
        cap = None
        if model in caps:
            cap = caps[model]["variants"].get(variant) if variant != "base" else caps[model]["base"]
        near_cap = None
        near_cap_n = None
        if cap and outs:
            near_cap_n = sum(1 for o in outs if o >= cap * (args.near_cap_pct / 100))
            near_cap = round(100 * near_cap_n / len(outs), 1)
        report_rows.append(
            {
                "model": model,
                "variant": variant,
                "n": len(items),
                "n_nonzero": len(outs),
                "min": outs[0] if outs else None,
                "max": outs[-1] if outs else None,
                "mean": round(statistics.mean(outs), 1) if outs else None,
                "median": statistics.median(outs) if outs else None,
                "p90": round(percentile(outs, 90), 1) if outs else None,
                "p95": round(percentile(outs, 95), 1) if outs else None,
                "p99": round(percentile(outs, 99), 1) if outs else None,
                "cap_max_tokens": cap,
                "near_cap_pct_threshold": args.near_cap_pct,
                "near_cap_count": near_cap_n,
                "near_cap_share_pct": near_cap,
                "finish_length_count": finish_length,
            }
        )

    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "hostname": socket.gethostname(),
        "db_path": str(db_path),
        "cwd_filter": args.cwd_filter,
        "since_days": args.since_days,
        "messages_matched": total_seen,
        "messages_finish_length_total": finish_length_total,
    }

    if args.json:
        print(json.dumps({"meta": meta, "rows": report_rows}, indent=2))
    else:
        lines = []
        lines.append(f"# OpenCode token usage report")
        lines.append("")
        lines.append(f"- generated: {meta['generated_at']}")
        lines.append(f"- host: {meta['hostname']}")
        lines.append(f"- db: {meta['db_path']}")
        lines.append(f"- cwd filter: {meta['cwd_filter']}")
        lines.append(
            f'- messages matched: {meta["messages_matched"]} (finish="length" i.e. truncated: {meta["messages_finish_length_total"]})'
        )
        lines.append("")
        lines.append(
            "| model | variant | n | n_nonzero | min | max | mean | median | p90 | p95 | p99 | cap | near-cap n (>=%.0f%%) | near-cap %% | finish=length |"
            % args.near_cap_pct
        )
        lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for r in report_rows:
            lines.append(
                f"| {r['model']} | {r['variant']} | {r['n']} | {r['n_nonzero']} | {r['min']} | {r['max']} | "
                f"{r['mean']} | {r['median']} | {r['p90']} | {r['p95']} | {r['p99']} | {r['cap_max_tokens']} | "
                f"{r['near_cap_count']} | {r['near_cap_share_pct']} | {r['finish_length_count']} |"
            )
        text = "\n".join(lines) + "\n"
        print(text)

    if args.out_dir:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        fname = f"token_report_{meta['hostname']}_{ts}.{'json' if args.json else 'md'}"
        out_path = out_dir / fname
        if args.json:
            out_path.write_text(json.dumps({"meta": meta, "rows": report_rows}, indent=2))
        else:
            out_path.write_text(text)
        print(f"\nSaved: {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
