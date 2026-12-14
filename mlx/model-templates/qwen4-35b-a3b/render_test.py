"""Offline Qwen4 template checks; run with .venv-qwen4-oracle/bin/python."""

import ast
import hashlib
from pathlib import Path

from transformers.utils.chat_template_utils import render_jinja_template

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = Path(__file__).with_name("chat_template.jinja")
REFERENCE_TEST = ROOT / "mlx/model-templates/qwen3.8-flash-next/render_test.py"
ORIGINAL_SHA256_LF = "fa5c7fb06ab489f810663114f507c0473460162d89721c3b6b85081a1b65da4f"


def approved_texts():
    tree = ast.parse(REFERENCE_TEST.read_text(encoding="utf-8"))
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in (
                "REASONING_APPROVED",
                "TASK_INTEGRITY_APPROVED",
            ):
                values[target.id] = ast.literal_eval(node.value)
    return values["REASONING_APPROVED"], values["TASK_INTEGRITY_APPROVED"]


def render(template, messages, tools=None, **kwargs):
    results, _ = render_jinja_template(
        [messages], tools=tools, chat_template=template, add_generation_prompt=True, **kwargs
    )
    return results[0]


def main():
    reasoning, integrity = approved_texts()
    candidate = TEMPLATE.read_text(encoding="utf-8")
    start = candidate.index("{{- '<|im_start|>system\\n' + 'Reasoning effort is set to '")
    end = candidate.index("{%- if tools -%}", start)
    original_line = (
        "{{- '<|im_start|>system\\n' + 'Reasoning effort is set to ' + effort + '.' -}}\n"
    )
    original = candidate[:start] + original_line + candidate[end:]
    assert hashlib.sha256(original.encode()).hexdigest() == ORIGINAL_SHA256_LF

    tools = [
        {
            "type": "function",
            "function": {
                "name": "example",
                "description": "test",
                "parameters": {"type": "object", "properties": {"x": {"type": "integer"}}},
            },
        }
    ]
    cases = [
        [{"role": "user", "content": "Hello"}],
        [{"role": "system", "content": "System"}, {"role": "user", "content": "Hello"}],
        [{"role": "user", "content": [{"type": "text", "text": "Image"}, {"type": "image"}]}],
        [
            {"role": "user", "content": "Call"},
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "think",
                "tool_calls": [
                    {
                        "id": "1",
                        "type": "function",
                        "function": {"name": "example", "arguments": {"x": 1}},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "1", "content": "result"},
        ],
    ]
    for messages in cases:
        for tool_list in (None, tools):
            outputs = [
                render(candidate, messages, tool_list, reasoning_effort=effort)
                for effort in ("low", "high", "xhigh")
            ]
            assert outputs[0] == outputs[1] == outputs[2]
            assert outputs[0].count(reasoning) == outputs[0].count(integrity) == 1
            expected = render(original, messages, tool_list, reasoning_effort="high")
            expected = expected.replace(
                "Reasoning effort is set to high.",
                "Reasoning effort is set to high.\n\n" + reasoning + "\n\n" + integrity,
                1,
            )
            assert outputs[0] == expected
            off = render(candidate, messages, tool_list, reasoning_effort="off")
            assert reasoning not in off and off.count(integrity) == 1
            assert off.endswith("<|im_start|>assistant\n<think></think>")
    print("PASS: baseline, variants, approved instructions, thinking off, tools and media")


if __name__ == "__main__":
    main()
