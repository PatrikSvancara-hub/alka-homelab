# Qwen4 35B A3B chat template

See the [MLX gateway guide](../../README.md#model-chat-templates) for the other model templates.

`chat_template.jinja` is the installed candidate based on the upstream Qwen4
template at Hugging Face revision `c52b29abfbdc0d25185529f6d19aa3808c6ea69e`.
It was installed with the gateway stopped; runtime activation remains unverified.
The upstream template
itself is unchanged between this revision and `cdead808a14f970f8b4ad0d884ad4a3e92af322d`.

The candidate retains the native message, media and tool format, and inserts
the approved Flash Next **Reasoning and accuracy** and **Task integrity and
judgment** texts. Task integrity remains present when thinking is off.

For `low`, `high`, and `xhigh`, the model-facing system line is fixed to
`Reasoning effort is set to high.` so the rendered prefix can match between
these variants. This is a deliberate change from the native effort instruction:
the model does not see the requested level. Reasoning-budget enforcement is
separate and must be verified on the actual engine and client. Thinking off
retains a separate prefix and its native closed thinking marker. Any template
change invalidates reuse of the old prefix; matching offline renders do not
prove live cache reuse.

The upstream template explicitly says it cannot provide the tokenizer's
`allow_special=false` security boundary by itself. Do not equate task-integrity
instructions or offline Jinja rendering with protection against protocol-token
injection. Validate the running engine's own tokenization separately.

## Offline validation

From the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv-qwen4-oracle/bin/python mlx/model-templates/qwen4-35b-a3b/render_test.py
```

The test checks the upstream template checksum after reconstructing the original
system line, approved instructions, identical renders across thinking efforts,
thinking-off behavior, tools and image messages. It does not validate engine
rendering, token IDs, model quality, MTP, budgets, or cache reuse.

## Upstream update and deployment

Revision `c52b29abfbdc0d25185529f6d19aa3808c6ea69e` adds
`model-mtp.safetensors` and updates the index and README; the twelve main
weight shards are unchanged. The Mac's `~/.mlx-serve/model-settings.json`
explicitly enables `mtp` for the registered Qwen4 model path. Runtime loading
and speculative decoding have not been verified.
The registered symlink now points to the separate installation at
`~/models/hf/qwen4-35b-a3b-8bit-c52b29ab/`. The prior `cdead808` checkpoint
was removed at the user's request; reverting to it requires downloading and
verifying it again, restoring any intended local template customization, and
rebuilding its manifest. Do not overwrite the registered checkpoint or its install manifest while
requests or model loads can occur. Use a verified staged installation, preserve
the existing checkpoint and registry target for rollback, and verify both the
gateway manifest and active engine before considering deployment complete.
Do not restart the gateway without a separate maintenance decision.
