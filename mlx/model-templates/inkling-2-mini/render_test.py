"""Offline comparison with the original Inkling template.

Run from the repository root with transformers installed:
    python mlx/model-templates/inkling-2-mini/render_test.py

This tests rendered strings, not the active engine or tokenization.
"""

import ast
import hashlib
import json
from pathlib import Path

from transformers.utils.chat_template_utils import render_jinja_template

TEMPLATE = Path("mlx/model-templates/inkling-2-mini/chat_template.jinja")
QWEN_TEST = Path("mlx/model-templates/qwen3.8-flash-next/render_test.py")
ORIGINAL_SHA256 = "53a9035f3255945704b5857657cfb00c1165090c0641c4f782a0cbf268cc16dc"


def approved_texts():
    tree = ast.parse(QWEN_TEST.read_text(encoding="utf-8"))
    texts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in (
                "TASK_INTEGRITY_APPROVED",
                "REASONING_APPROVED",
            ):
                texts[target.id] = ast.literal_eval(node.value)
    return texts["TASK_INTEGRITY_APPROVED"], texts["REASONING_APPROVED"]


def render(template, messages, tools, kwargs):
    result, _ = render_jinja_template([messages], tools=tools, chat_template=template, **kwargs)
    return result[0]


def main():
    integrity, reasoning = approved_texts()
    candidate = TEMPLATE.read_text(encoding="utf-8")
    new_section = (
        '    {{- "<|message_system|><|content_text|>" -}}\n'
        "    {{- " + json.dumps(integrity, ensure_ascii=True) + " -}}\n"
        "    {%- if num > 0.0 -%}\n"
        '        {{- "\\n\\n" ~ ' + json.dumps(reasoning, ensure_ascii=True) + " -}}\n"
        "    {%- endif -%}\n"
        '    {{- "\\n\\nThinking effort level: " -}}\n'
        "    {%- if num == 0.0 -%}0{%- else -%}0.99{%- endif -%}\n"
        '    {{- "\\n\\n" -}}\n'
    )
    old_section = (
        '    {{- "<|message_system|><|content_text|>Thinking effort level: " -}}\n'
        "    {%- if num == 0.0 -%}0{%- else -%}{{ num }}{%- endif -%}\n"
    )
    assert candidate.count(new_section) == 1, "Candidate must contain the exact approved text"
    original = candidate.replace(new_section, old_section, 1)
    assert hashlib.sha256(original.encode()).hexdigest() == ORIGINAL_SHA256, (
        "Other template changes require an explicitly updated baseline"
    )

    user = {"role": "user", "content": "User example"}
    call = {
        "role": "assistant",
        "content": None,
        "reasoning_content": "thinking example",
        "tool_calls": [
            {
                "id": "1",
                "type": "function",
                "function": {"name": "example", "arguments": {"z": 2, "a": 1}},
            }
        ],
    }
    cases = [
        [user],
        [{"role": "system", "content": "System example"}, user],
        [{"role": "system", "content": "System example"}],
        [user, call, {"role": "tool", "name": "example", "content": "result"}],
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "image"},
                    {"type": "image"},
                ],
            }
        ],
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "example",
                "description": "test",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    efforts = [
        ({}, True),
        ({"reasoning_effort": None}, True),
        ({"reasoning_effort": "none"}, False),
        ({"reasoning_effort": 0}, False),
        ({"reasoning_effort": 0.0}, False),
        *[
            ({"reasoning_effort": effort}, True)
            for effort in ("minimal", "low", "medium", "high", "xhigh", "max", 0.35, 0.99)
        ],
    ]
    count = 0
    for messages in cases:
        for tool_list in (None, tools):
            for kwargs, thinking in efforts:
                before = render(original, messages, tool_list, kwargs)
                after = render(candidate, messages, tool_list, kwargs)
                start = before.index("<|message_system|><|content_text|>Thinking effort level: ")
                pos = before.index("<|end_message|>", start)
                expected = (
                    "<|message_system|><|content_text|>"
                    + integrity
                    + (("\n\n" + reasoning) if thinking else "")
                    + "\n\nThinking effort level: "
                    + ("0.99" if thinking else "0")
                    + "\n\n"
                )
                assert after == before[:start] + expected + before[pos:]
                assert after.count(integrity) == 1
                assert after.count(reasoning) == int(thinking)
                count += 1
            positive = [
                render(candidate, messages, tool_list, kwargs)
                for kwargs, thinking in efforts
                if thinking
            ]
            assert all(value == positive[0] for value in positive), "Nonzero variants differ"

    for bad in ("bogus", "0.0", -0.1, 1.5):
        errors = []
        for template in (original, candidate):
            try:
                render(template, [user], None, {"reasoning_effort": bad})
            except Exception as exc:
                errors.append((type(exc), str(exc)))
            else:
                raise AssertionError(f"Expected exception for {bad!r}")
        assert errors[0] == errors[1], (bad, errors)

    print(f"PASS: {count} render comparisons and 4 error-parity checks")


if __name__ == "__main__":
    main()
