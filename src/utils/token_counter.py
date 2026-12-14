from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from src.core.config import settings

logger = logging.getLogger(__name__)

_MESSAGE_OVERHEAD_TOKENS: int = 4


def _char_estimate_tokens(text: str) -> int:
    """Char-length token estimate (chars / settings ratio, minimum 1)."""
    ratio = settings.token_estimate_chars_per_token
    return max(1, int(len(text) / ratio))


def _content_text(content: Any) -> str:
    """Flatten a message ``content`` field to plain text for estimation.

    Handles the three shapes that reach the estimator:
      - plain string (the common case),
      - OpenAI multi-part list (``[{"type": "text", "text": ...}, ...]``) —
        text parts are joined, image parts contribute their URL length,
      - anything else — stringified defensively.
    """
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts: list[str] = []

        for part in content:
            if not isinstance(part, dict):
                parts.append(str(part))
                continue

            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
                continue

            image_url = part.get("image_url")
            if isinstance(image_url, dict):
                parts.append(str(image_url.get("url") or ""))

        return " ".join(parts)

    if content is None:
        return ""

    return str(content)


def _char_estimate_tool_calls_tokens(tool_calls: Any) -> int:
    """Char estimate of tokens carried by an assistant ``tool_calls`` list.

    Counts the function name plus the serialized arguments of every call —
    Write/Edit tool calls routinely carry whole files in ``arguments``, so
    skipping them underestimates agent-loop prompts by thousands of tokens.
    """
    if not isinstance(tool_calls, list):
        return 0

    total = 0

    for call in tool_calls:
        if not isinstance(call, dict):
            total += _char_estimate_tokens(str(call))
            continue

        function = call.get("function") or {}
        name = str(function.get("name") or "")
        arguments = function.get("arguments")

        if arguments is None:
            serialized = ""
        elif isinstance(arguments, str):
            serialized = arguments
        else:
            try:
                serialized = json.dumps(arguments, ensure_ascii=False)
            except (TypeError, ValueError):
                serialized = str(arguments)

        payload = name + serialized
        if payload:
            total += _char_estimate_tokens(payload)

    return total


def _char_estimate_messages_tokens(messages: list[dict]) -> int:
    """Char estimate of total tokens for a message list.

    Accounts for content (string or multi-part list), assistant ``tool_calls``
    payloads, and ~4 tokens of envelope overhead per message.
    """
    total = 0

    for message in messages:
        text = _content_text(message.get("content", ""))
        total += _char_estimate_tokens(text) if text else 0
        total += _char_estimate_tool_calls_tokens(message.get("tool_calls"))
        total += _MESSAGE_OVERHEAD_TOKENS

    return total


def estimate_tokens(text: str) -> int:
    """Token count for a string.

    Exact via tiktoken (``o200k_base``) when the encoding is available;
    otherwise the char-based estimate. Fallback is automatic and never raises.
    """
    from src.utils import tiktoken_counter

    return tiktoken_counter.count_text_tokens(text)


def estimate_messages_tokens(messages: list[dict]) -> int:
    """Total token count for a chat message list.

    Exact via tiktoken (batched) when available; char-based estimate otherwise.
    Accounts for content, assistant ``tool_calls``, per-message envelope
    overhead, and inline images. Fallback is automatic and never raises.
    """
    from src.utils import tiktoken_counter

    return tiktoken_counter.count_messages_tokens(messages)


def get_conversation_id(
    messages: list[dict],
    session_id: str = "",
    user_id: str = "",
) -> str:
    """Generate stable conversation ID scoped to user + session.

    Includes user_id and session_id in the hash to prevent collisions
    between different users/sessions that share similar opening messages.

    Args:
        messages:   Full message history from the client.
        session_id: Session identifier (chat/conversation scope).
        user_id:    User identifier.

    Returns:
        16-character hex string identifying the conversation.
    """
    anchor = f"{user_id}:{session_id}:{str(messages[:5])}"
    return hashlib.sha256(anchor.encode()).hexdigest()[:16]
