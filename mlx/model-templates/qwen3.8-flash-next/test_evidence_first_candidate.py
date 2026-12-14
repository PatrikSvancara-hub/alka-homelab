"""Offline regression test for the un-staged evidence-first template candidate."""

from __future__ import annotations

import sys
from pathlib import Path

from jinja2 import Environment

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from evidence_first_candidate import (  # noqa: E402
    ANCHOR,
    EVIDENCE_FIRST_PARAGRAPH,
    TEMPLATE_PATH,
    candidate_source,
)

RENDERED_ANCHOR = ANCHOR.replace("\\'", "'")


def _raise_exception(message: str) -> None:
    raise ValueError(message)


def _check(name: str, condition: bool, failures: list[str]) -> None:
    print(("PASS" if condition else "FAIL"), name)
    if not condition:
        failures.append(name)


def _render(template, messages, effort=None, tools=None, **kwargs) -> str:
    context = {"messages": messages, "add_generation_prompt": True, **kwargs}
    if effort is not None:
        context["reasoning_effort"] = effort
    if tools is not None:
        context["tools"] = tools
    return template.render(**context)


def main() -> int:
    current_source = TEMPLATE_PATH.read_text(encoding="utf-8")
    candidate = candidate_source()
    failures: list[str] = []
    env = Environment(keep_trailing_newline=True)
    env.globals["raise_exception"] = _raise_exception
    template = env.from_string(candidate)

    _check("candidate differs from canonical source", candidate != current_source, failures)
    _check("canonical anchor is unique", current_source.count(ANCHOR) == 1, failures)
    _check(
        "candidate delta is only the evidence paragraph",
        candidate.replace("\\n\\n" + EVIDENCE_FIRST_PARAGRAPH, "", 1) == current_source,
        failures,
    )
    _check(
        "candidate instruction has no protocol markers",
        not any(marker in EVIDENCE_FIRST_PARAGRAPH for marker in ("<|", "<tool_call>", "<think>")),
        failures,
    )

    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {}}}]
    with_system = [
        {"role": "system", "content": "Client system context."},
        {"role": "user", "content": "Evaluate the claim."},
    ]
    without_system = [{"role": "user", "content": "Evaluate the claim."}]
    efforts = ("low", "medium", "xhigh")
    for label, messages, tools_ in (
        ("with-tools+system", with_system, tools),
        ("no-tools+system", with_system, None),
        ("with-tools+no-system", without_system, tools),
        ("no-tools+no-system", without_system, None),
    ):
        outputs = {effort: _render(template, messages, effort, tools_) for effort in efforts}
        outputs["default"] = _render(template, messages, None, tools_)
        _check(
            f"candidate byte-identical across thinking efforts [{label}]",
            outputs["low"] == outputs["medium"] == outputs["xhigh"] == outputs["default"],
            failures,
        )
        _check(
            f"evidence contract exactly once [{label}]",
            outputs["medium"].count(EVIDENCE_FIRST_PARAGRAPH) == 1,
            failures,
        )
        _check(
            f"evidence contract follows task integrity [{label}]",
            RENDERED_ANCHOR + "\n\n" + EVIDENCE_FIRST_PARAGRAPH in outputs["medium"],
            failures,
        )

    none_missing = _render(template, with_system, "none", tools)
    none_false = _render(template, with_system, "none", tools, enable_thinking=False)
    disabled = _render(template, with_system, "medium", tools, enable_thinking=False)
    _check("none remains byte-identical to explicit false", none_missing == none_false, failures)
    _check(
        "evidence contract remains active for none",
        none_missing.count(EVIDENCE_FIRST_PARAGRAPH) == 1,
        failures,
    )
    _check(
        "evidence contract remains active when thinking is disabled",
        disabled.count(EVIDENCE_FIRST_PARAGRAPH) == 1,
        failures,
    )
    _check(
        "candidate preserves closed none generation prompt",
        none_missing.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n"),
        failures,
    )

    print(f"\n{len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
