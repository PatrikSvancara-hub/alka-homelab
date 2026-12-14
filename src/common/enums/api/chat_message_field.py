"""Standard dict-key strings used on chat message records.

Chat messages travel as plain dicts (after Pydantic ``model_dump`` or
hand-built):

  * **OpenAI input shape** — what OWU / OpenCode CLI POST to
    ``/v1/chat/completions``
  * **Internal handling** — `list[dict[str, Any]]` propagated through
    the message pipeline
  * **Downstream output shape** — what we send to the gateway

OpenAI-compatible clients and the gateway share the same chat-message
contract for system / user / assistant / tool messages. Codifying the keys
as a :class:`StrEnum` keeps typos out, gives IDEs a target for autocomplete,
and lets a grep on "ChatMessageField"
surface every dict-mutation / dict-read site in one shot.

StrEnum semantics — every member is a ``str`` subclass with identical
hash + equality to its value, so::

    msg[ChatMessageField.CONTENT]           # dict lookup works
    msg.get(ChatMessageField.ROLE)          # .get() works
    {ChatMessageField.ROLE: "user", ...}    # dict literal works
    if msg.get(ChatMessageField.ROLE) == "user": ...   # compares to str

…all behave exactly as if the raw string was written, with zero
runtime overhead.

See :class:`src.common.enums.api.tool_call_field.ToolCallField` for the
keys used on entries *inside* the ``tool_calls`` array.
"""

from __future__ import annotations

from enum import StrEnum


class ChatMessageField(StrEnum):
    """Keys on a chat message dict (OpenAI-compatible)."""

    def __repr__(self) -> str:
        """Repr as a plain string so ``str(dict_with_enum_keys)`` is
        byte-identical to ``str(dict_with_str_keys)``.

        Required because :func:`src.utils.token_counter.get_conversation_id`
        hashes ``str(messages[:5])`` to derive a stable conversation ID;
        without this override, dicts built with ``{ChatMessageField.ROLE: ...}``
        repr-print as ``<ChatMessageField.ROLE: 'role'>`` and the hash
        drifts vs. a dict built with raw string keys — silently breaking
        conversation continuity. With the override the two forms are
        indistinguishable to any serialiser or hasher.
        """
        return repr(self.value)

    ROLE = "role"
    """``system | user | assistant | tool`` — the speaker."""

    CONTENT = "content"
    """Text body. May be ``str`` (default), a list of OpenAI multi-part
    content items (vision flow), or ``None`` on assistant turns that
    carry only ``tool_calls``."""

    IMAGES = "images"
    """Native field: list of base64-encoded image payloads for
    vision-capable models (Gemma3/4, …)."""

    TOOL_CALLS = "tool_calls"
    """Assistant function-call payload — list of dicts whose entries
    are keyed by :class:`ToolCallField`."""

    TOOL_CALL_ID = "tool_call_id"
    """On ``role="tool"`` messages: the id of the tool_call this
    message responds to."""

    NAME = "name"
    """Optional speaker name on user / assistant messages (rare;
    distinct from the function name inside ``tool_calls``)."""
