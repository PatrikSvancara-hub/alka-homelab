"""Typed MCP tool descriptors and content blocks.

Shapes mirror the ``Tool`` and ``Content`` definitions in the MCP
specification. Field names use camelCase verbatim
(``inputSchema``, ``isError``, ``additionalProperties``) because the
MCP wire format requires that exact spelling and the platform's
``SerializerProvider.to_dict`` runs with ``by_alias=False`` — aliasing
the Python attribute names would silently emit snake_case to the
client. Pythonic readability for these few external-protocol fields is
secondary to wire-format correctness.

Modelling the catalogue as Pydantic types gives the service three
things:

1. Compile-time guarantee that every tool entry carries the
   spec-required fields (``name``, ``inputSchema``) and the
   recommended ``title``.
2. Validation of ``inputSchema`` shape (must be a JSON object with
   ``type``) at module import time — typos surface immediately
   instead of inside the model's tool-call attempts.
3. A single canonical content-block shape so handlers always return
   ``McpToolCallResult.from_text(...)`` / ``.error(...)`` instead of
   hand-rolling the ``{"content":[{"type":"text", "text":...}],
   "isError":...}`` dict at every site.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from src.utils.serialization.serializer_provider import AppBaseModel


class McpInputSchema(AppBaseModel):
    """JSON-Schema-shaped argument descriptor for a tool.

    Per MCP spec the schema MUST be a valid JSON Schema object with
    ``type`` at minimum. ``properties`` and ``required`` are
    technically optional but every real tool needs them, so this DTO
    keeps them as easy-to-set fields.
    """

    type: Literal["object"] = Field(
        default="object",
        description="Always ``object`` — tools accept named arguments.",
    )

    properties: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="Named argument schemas keyed by parameter name.",
    )

    required: list[str] = Field(
        default_factory=list,
        description="Names of arguments that callers MUST provide.",
    )

    additionalProperties: bool | None = Field(
        default=None,
        description=(
            "Set ``False`` on no-argument tools to satisfy the "
            "spec-recommended explicit-empty form."
        ),
    )


class McpToolDescriptor(AppBaseModel):
    """One entry of ``tools/list`` per MCP spec §/server/tools.

    ``name`` is required and unique; ``title`` is the human-readable
    label clients show in UI; ``description`` is what the model reads
    to decide whether to invoke; ``inputSchema`` is JSON Schema.

    **Token budget is not optional.** Every entry in ``_TOOLS``
    (``src/services/api/mcp/catalog.py``) is sent inline in the
    ``tools`` array on **every** tools-mode request the client makes —
    unlike a system prompt, there is no lazy-loading for this text; the
    model must see it before it can even decide whether to call the
    tool. Bloat here is a permanent per-request tax, not a one-time
    cost (confirmed live: 16 first-party tools measured via
    ``/api/v1/mcp`` ``tools/list`` cost 3 507 tokens verbose vs. 2 681
    tokens after trimming duplicate/obvious text — see
    ``documentations/example_cli_session.md``).

    Write for **function, not length** — a short description that
    still tells the model exactly *when* to call the tool and *what it
    returns* beats a long one padded with restated obviousness or
    behavioural rules that already live in the system prompt (e.g.
    ``OPENCODE_CLI.md``'s own "Web search before webfetch" section —
    don't repeat "never guess URLs" in the tool description too).

    Reasonable range, measured on this catalogue post-trim: **~80-250
    tokens** for most tools (0-2 simple params); up to **~350** is fine
    for a tool with several nuanced params (e.g. ``web_search`` at
    362, six params including an enum). Treat anything past ~350 as a
    prompt to look for restated system-prompt content or an example
    that isn't pulling its weight.

    Good-length example (150 tokens, states exactly when/why/effect,
    nothing restated)::

        description=(
            "Mark the project ``done`` even if some tasks are still "
            "open (they stay open in the database for the audit "
            "trail). Use this when the user explicitly cancels or "
            "completes a goal early."
        )
    """

    name: str = Field(
        ...,
        description=("Unique tool id matching ``[A-Za-z0-9_.-]{1,128}`` per spec. Case-sensitive."),
    )

    title: str = Field(
        ...,
        description="Human-readable label clients show in UI.",
    )

    description: str = Field(
        ...,
        description=(
            "What the model reads to decide whether to invoke this "
            "tool — and to decide NOT to, just as often. Precise and "
            "short wins over verbose: state when to call it, what it "
            "returns, and skip anything already covered by the system "
            "prompt or obvious from the name. See the class docstring "
            "for the measured token-budget guideline."
        ),
    )

    inputSchema: McpInputSchema = Field(
        ...,
        description="JSON Schema for the ``arguments`` object.",
    )


class McpTextContent(AppBaseModel):
    """``text`` content block for a tool result.

    The MCP spec accepts image / audio / resource blocks too; tools in
    this repository only emit text. Adding another block type means
    extending this module with another model and a discriminated
    union — not refactoring every handler.
    """

    type: Literal["text"] = Field(default="text")
    text: str = Field(..., description="UTF-8 plain text body.")


class McpToolCallResult(AppBaseModel):
    """Envelope returned from ``tools/call`` per MCP spec.

    ``isError=False`` is the success path; ``isError=True`` carries
    actionable feedback that the model can read and retry. Both shapes
    are HTTP 200 — protocol errors (unknown method, bad params) are
    JSON-RPC errors and use a different envelope.
    """

    content: list[McpTextContent] = Field(
        ...,
        description="One or more content blocks; usually a single text body.",
    )

    isError: bool = Field(
        default=False,
        description="True for application-level failures inside a tool.",
    )

    @classmethod
    def from_text(cls, text: str) -> McpToolCallResult:
        """Success envelope carrying a single text block."""
        return cls(content=[McpTextContent(text=text)], isError=False)

    @classmethod
    def error(cls, message: str) -> McpToolCallResult:
        """Application-level error envelope carrying a single text block."""
        return cls(content=[McpTextContent(text=message)], isError=True)
