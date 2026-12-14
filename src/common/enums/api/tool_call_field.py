"""Dict-key strings for entries inside the ``tool_calls`` array.

A tool_call entry on an assistant message looks like::

    {
        "id": "call_abc",
        "type": "function",
        "function": {
            "name": "read",
            "arguments": "{\\"path\\":\\"/tmp/x\\"}",   # OpenAI = JSON string
        },
    }

OpenAI-compatible clients consume these dicts directly; the enum centralises the key
strings so no callsite drifts. Companion to
:class:`src.common.enums.api.chat_message_field.ChatMessageField`.
"""

from __future__ import annotations

from enum import StrEnum


class ToolCallField(StrEnum):
    """Keys on a single entry in the ``tool_calls`` array."""

    def __repr__(self) -> str:
        """Match plain-string repr — see
        :meth:`ChatMessageField.__repr__` for the full rationale.
        """
        return repr(self.value)

    ID = "id"
    """OpenAI: call id (``call_<24-hex>``), forwarded outbound for the
    client's bookkeeping."""

    TYPE = "type"
    """Currently always the literal ``"function"`` per OpenAI spec."""

    FUNCTION = "function"
    """Nested object: ``{name, arguments}``."""

    NAME = "name"
    """Function name (under ``function`` nested dict). Distinct from
    :attr:`ChatMessageField.NAME` which lives at the message level."""

    ARGUMENTS = "arguments"
    """JSON-encoded string per the OpenAI spec."""
