import json

from src.core.config import settings
from src.utils.token_counter import (
    estimate_messages_tokens,
    estimate_tokens,
    get_conversation_id,
)


def test_estimate_tokens_uses_configured_ratio():
    text = "x" * 700

    assert estimate_tokens(text) == int(700 / settings.token_estimate_chars_per_token)


def test_estimate_tokens_empty_and_minimum():
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1


def test_messages_plain_content():
    messages = [{"role": "user", "content": "x" * 350}]
    expected = int(350 / settings.token_estimate_chars_per_token) + 4

    assert estimate_messages_tokens(messages) == expected


def test_messages_empty_content_counts_overhead_only():
    assert estimate_messages_tokens([{"role": "user", "content": ""}]) == 4


def test_messages_tool_calls_arguments_are_counted():
    file_body = "line of code\n" * 400
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "write", "arguments": {"content": file_body}},
                }
            ],
        }
    ]

    payload_len = len("write" + json.dumps({"content": file_body}, ensure_ascii=False))
    expected_min = int(payload_len / settings.token_estimate_chars_per_token)

    assert estimate_messages_tokens(messages) >= expected_min


def test_messages_tool_calls_string_arguments():
    args = json.dumps({"command": "ls -la /tmp"})
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"function": {"name": "bash", "arguments": args}}],
        }
    ]

    expected = int(len("bash" + args) / settings.token_estimate_chars_per_token) + 4

    assert estimate_messages_tokens(messages) == expected


def test_messages_multipart_content_counts_text_parts():
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "x" * 200},
                {"type": "image_url", "image_url": {"url": "http://h/img.png"}},
            ],
        }
    ]

    plain = estimate_messages_tokens([{"role": "user", "content": "x" * 200}])

    assert estimate_messages_tokens(messages) > plain - 4


def test_messages_malformed_tool_calls_do_not_raise():
    messages = [
        {"role": "assistant", "content": "ok", "tool_calls": "not-a-list"},
        {"role": "assistant", "content": "ok", "tool_calls": ["bare-string"]},
        {"role": "assistant", "content": "ok", "tool_calls": [{"function": {}}]},
    ]

    assert estimate_messages_tokens(messages) > 0


def test_conversation_id_stable_and_scoped():
    messages = [{"role": "user", "content": "hello"}]

    a = get_conversation_id(messages, session_id="s1", user_id="u1")
    b = get_conversation_id(messages, session_id="s1", user_id="u1")
    c = get_conversation_id(messages, session_id="s2", user_id="u1")

    assert a == b
    assert a != c
    assert len(a) == 16
