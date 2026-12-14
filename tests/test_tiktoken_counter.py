"""tiktoken_counter — exact token counting with char-estimate fallback."""

from __future__ import annotations

import pytest

from src.core.config import settings
from src.utils import tiktoken_counter as tc
from src.utils import token_counter as legacy


@pytest.fixture(autouse=True)
def _reset_singleton(monkeypatch):
    """Each test starts from a clean lazy-load state with tiktoken ENABLED.

    conftest disables tiktoken suite-wide for deterministic char counts; this
    module is the one that exercises the real tiktoken path, so re-enable it.
    """
    monkeypatch.setattr(settings, "tiktoken_enabled", True)
    tc._encoding = None
    tc._load_failed = False
    yield
    tc._encoding = None
    tc._load_failed = False


def test_empty_inputs():
    assert tc.count_text_tokens("") == 0
    assert tc.count_messages_tokens([]) == 0


def test_text_matches_direct_tiktoken():
    enc = tc._get_encoding()
    if enc is None:
        pytest.skip("tiktoken vocab unavailable (offline) — fallback path covered separately")
    text = "def add(a, b):\n    return a + b  # sčítanie"
    assert tc.count_text_tokens(text) == len(enc.encode_ordinary(text))


def test_messages_count_includes_tool_calls():
    enc = tc._get_encoding()
    if enc is None:
        pytest.skip("tiktoken vocab unavailable")
    without = [{"role": "assistant", "content": "ok"}]
    with_tc = [
        {
            "role": "assistant",
            "content": "ok",
            "tool_calls": [
                {"function": {"name": "edit", "arguments": {"file": "a.py", "new": "x=2"}}}
            ],
        }
    ]
    assert tc.count_messages_tokens(with_tc) > tc.count_messages_tokens(without)


def test_images_add_flat_cost():
    enc = tc._get_encoding()
    if enc is None:
        pytest.skip("tiktoken vocab unavailable")
    text_only = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    with_image = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "hi"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        }
    ]
    delta = tc.count_messages_tokens(with_image) - tc.count_messages_tokens(text_only)
    assert delta == settings.tiktoken_image_tokens


def test_native_inline_images_counted():
    enc = tc._get_encoding()
    if enc is None:
        pytest.skip("tiktoken vocab unavailable")
    plain = [{"role": "user", "content": "look"}]
    with_imgs = [{"role": "user", "content": "look", "images": ["b64a", "b64b"]}]
    delta = tc.count_messages_tokens(with_imgs) - tc.count_messages_tokens(plain)
    assert delta == 2 * settings.tiktoken_image_tokens


def test_special_token_markers_do_not_raise():
    assert tc.count_text_tokens("<|im_start|>system<|im_end|>") > 0


def test_token_counter_public_api_delegates_to_tiktoken():
    """token_counter.estimate_* must route through the exact tiktoken path
    when enabled (global integration), not the char primitive."""
    enc = tc._get_encoding()
    if enc is None:
        pytest.skip("tiktoken vocab unavailable")
    msgs = [{"role": "user", "content": "def f(x): return x  # test " * 40}]
    assert legacy.estimate_messages_tokens(msgs) == tc.count_messages_tokens(msgs)
    assert legacy.estimate_messages_tokens(msgs) != legacy._char_estimate_messages_tokens(msgs)


def test_disabled_matches_legacy(monkeypatch):
    monkeypatch.setattr(settings, "tiktoken_enabled", False)
    tc._encoding = None
    tc._load_failed = False
    msgs = [
        {"role": "system", "content": "You are a coder."},
        {"role": "user", "content": "Oprav bug."},
        {
            "role": "assistant",
            "content": "ok",
            "tool_calls": [{"function": {"name": "edit", "arguments": {"f": "a.py"}}}],
        },
    ]
    assert not tc.available()
    assert tc.count_messages_tokens(msgs) == legacy.estimate_messages_tokens(msgs)
    assert tc.count_text_tokens("ahoj svet") == legacy.estimate_tokens("ahoj svet")


def test_load_failure_latches_and_falls_back(monkeypatch):
    """A failed encoding load must not be retried per-call; fall back cleanly."""
    monkeypatch.setattr(settings, "tiktoken_enabled", True)
    tc._encoding = None
    tc._load_failed = False

    calls = {"n": 0}

    def _boom(name):
        calls["n"] += 1
        raise RuntimeError("offline: cannot fetch vocab")

    import tiktoken

    monkeypatch.setattr(tiktoken, "get_encoding", _boom)

    assert tc.count_text_tokens("hello") == legacy.estimate_tokens("hello")
    assert tc.count_text_tokens("world") == legacy.estimate_tokens("world")
    assert calls["n"] == 1
