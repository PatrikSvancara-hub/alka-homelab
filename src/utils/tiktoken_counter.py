from __future__ import annotations

import json
import logging
import threading
from typing import Any

from src.core.config import settings
from src.utils import token_counter

logger = logging.getLogger(__name__)

_encoding: Any | None = None
_load_failed: bool = False
_lock = threading.Lock()


def _get_encoding() -> Any | None:
    """Return the cached tiktoken encoding, or ``None`` to signal fallback.

    Thread-safe, resolved once. ``None`` when tiktoken is disabled by config,
    the library is missing, or the vocab cannot be loaded (offline cold cache).
    """
    global _encoding, _load_failed

    if not settings.tiktoken_enabled:
        return None
    if _encoding is not None:
        return _encoding
    if _load_failed:
        return None

    with _lock:
        if _encoding is not None:
            return _encoding
        if _load_failed:
            return None
        try:
            import tiktoken

            _encoding = tiktoken.get_encoding(settings.tiktoken_encoding)
            logger.info("tiktoken_counter: loaded encoding %r", settings.tiktoken_encoding)
        except Exception as exc:
            _load_failed = True
            logger.warning(
                "tiktoken_counter: encoding %r unavailable (%s) — falling back "
                "to char estimate for this process. Bake TIKTOKEN_CACHE_DIR into "
                "the image for offline use.",
                settings.tiktoken_encoding,
                exc,
            )
            return None
    return _encoding


def available() -> bool:
    """True when the exact tiktoken path is active (False → char fallback)."""
    return _get_encoding() is not None


def count_text_tokens(text: str) -> int:
    """Exact token count for a single string (fallback: char estimate).

    Uses ``encode_ordinary`` — it skips special-token parsing, so content
    containing literal ``<|im_start|>``-style markers is counted as plain
    text instead of raising, and it is faster than ``encode``.
    """
    if not text:
        return 0
    enc = _get_encoding()
    if enc is None:
        return token_counter._char_estimate_tokens(text)
    try:
        return len(enc.encode_ordinary(text))
    except Exception as exc:
        logger.debug("tiktoken_counter: encode failed (%s) — char fallback", exc)
        return token_counter._char_estimate_tokens(text)


def _flatten_content(content: Any) -> tuple[str, int]:
    """Return ``(text, image_count)`` for a message ``content`` field.

    Handles: plain string, OpenAI multi-part list (text + ``image_url`` parts),
    ``None``. Image parts are counted (not encoded) — their base64/URL blob
    would massively skew a token count, so each is billed a flat constant.
    """
    if isinstance(content, str):
        return content, 0
    if content is None:
        return "", 0
    if isinstance(content, list):
        parts: list[str] = []
        images = 0
        for part in content:
            if not isinstance(part, dict):
                parts.append(str(part))
                continue
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
            elif part.get("image_url") is not None or part.get("type") == "image_url":
                images += 1
        return " ".join(parts), images
    return str(content), 0


def _serialize_tool_calls(tool_calls: Any) -> str:
    """Flatten an assistant ``tool_calls`` list to one text blob for counting.

    Write/Edit/webfetch calls carry whole files / URLs in ``arguments`` —
    skipping them underestimates agent-loop prompts by thousands of tokens.
    """
    if not isinstance(tool_calls, list):
        return ""
    chunks: list[str] = []
    for call in tool_calls:
        if not isinstance(call, dict):
            chunks.append(str(call))
            continue
        fn = call.get("function") or {}
        name = str(fn.get("name") or "")
        args = fn.get("arguments")
        if args is None:
            serialized = ""
        elif isinstance(args, str):
            serialized = args
        else:
            try:
                serialized = json.dumps(args, ensure_ascii=False)
            except (TypeError, ValueError):
                serialized = str(args)
        blob = name + serialized
        if blob:
            chunks.append(blob)
    return "\n".join(chunks)


def count_messages_tokens(messages: list[dict]) -> int:
    """Exact token count for a chat message list (fallback: char estimate).

    Optimized path: every text piece (flattened content + serialized
    tool_calls) across ALL messages is gathered into one list and encoded in
    a single ``encode_ordinary_batch`` call (parallel Rust threads), then
    summed with per-message ChatML envelope overhead and a flat per-image
    cost. One batched call for the whole prompt — no per-message Python loop
    into the tokenizer.
    """
    if not messages:
        return 0

    enc = _get_encoding()
    if enc is None:
        return token_counter._char_estimate_messages_tokens(messages)

    pieces: list[str] = []
    images_total = 0
    for message in messages:
        text, images = _flatten_content(message.get("content", ""))
        images_total += images
        if text:
            pieces.append(text)
        tool_blob = _serialize_tool_calls(message.get("tool_calls"))
        if tool_blob:
            pieces.append(tool_blob)
        native_images = message.get("images")
        if isinstance(native_images, list):
            images_total += len(native_images)

    try:
        if pieces:
            encoded = enc.encode_ordinary_batch(
                pieces, num_threads=max(1, settings.tiktoken_num_threads)
            )
            content_tokens = sum(len(e) for e in encoded)
        else:
            content_tokens = 0
    except Exception as exc:
        logger.debug("tiktoken_counter: batch encode failed (%s) — char fallback", exc)
        return token_counter._char_estimate_messages_tokens(messages)

    overhead = len(messages) * settings.tiktoken_message_overhead
    image_tokens = images_total * settings.tiktoken_image_tokens
    return content_tokens + overhead + image_tokens
