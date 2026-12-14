# Inkling 2 Mini chat template

See the [MLX gateway guide](../../README.md#model-chat-templates) for the other model templates.

This template was deployed to the registered
`ddalcu/Inkling-2-Mini-MLX-8bit` (`Inkling_2_Mini`) model while the gateway
was stopped. The installed file and rebuilt manifest were verified. Runtime
activation and the source from which the engine loads its template have not
been directly verified.

## Behavior

The original `emit_thinking_effort()` renders a system message with
`Thinking effort level: …` before the first non-system message. The candidate
places the exact `# Task integrity and judgment` text used by
`qwen3.8-flash-next` first, then the exact `# Reasoning and accuracy` text,
then `Thinking effort level: 0.99` and a blank line, in the same system
message. For `reasoning_effort: "none"` or numeric zero, it omits the
reasoning block and writes `Thinking effort level: 0`. Existing effort values
are still validated, but every nonzero value now renders the same `0.99`.
This changes the original model-facing effort control. Whether the engine
separately acts on the request parameter and how quality changes are unverified.

This matches the approved Qwen **instruction texts**, not every aspect of its
template: the ordering and model protocols differ, and Inkling does not use
Qwen's `enable_thinking` conflict handling or delimiter neutralization.
Do not infer equivalent security or model behavior.

For identical input, offline rendering now matches across nonzero efforts.
`none` remains a different prefix, and other client or runtime changes may
still prevent reuse. The changed prompt also cannot reuse an identical prefix
past its first difference with the earlier template. Successful offline
rendering does not demonstrate token IDs, runtime cache reuse or activation.

## Offline validation

From the repository root, use an environment with `transformers` and `jinja2`;
the Hugging Face renderer is needed for the `{% generation %}` tag:

```sh
.venv-qwen4-oracle/bin/python mlx/model-templates/inkling-2-mini/render_test.py
```

The test obtains the approved strings from the Qwen test constants, reconstructs
the original template, verifies its SHA-256, and compares rendered outputs with
and without tools across messages, tool calls, images, efforts and invalid
values. It does not test token IDs, the running engine, generated responses or
actual model quality.

## Deployment and recovery

Do not use `qwen3.8-flash-next/deploy.py` as-is: it requires an embedded
template in `tokenizer_config.json`, which this Inkling installation did not
contain when inspected. Do not copy just the `.jinja` into the registered
model: its manifest tracks file sizes, and template and manifest updates are
not one transaction.

The staged deployment used a one-time procedure tested on an isolated fixture,
including recovery after each write and rejection of unexpected file changes.
The verified backup immediately before the current deployment is
`$HOME/models/hf/.inkling-deploy-backup-ba42361b8f3c/`;
an older backup from before the first deployment is
`$HOME/models/hf/.inkling-deploy-backup-53f6195efad1/`.
Each `state.json` records root, file modes, and before/after SHA-256 hashes.
The deployment tool was temporary, not a reusable script in this directory.

Before any future deployment, obtain approval for the specific operation, stop or
otherwise quiesce all requests and model loads, verify the model identity and
current manifest, and create and verify a fresh private backup of the template
and manifest including hashes and modes. Prepare and test a standalone-only,
hash-gated deployment and rollback procedure on an isolated fixture first.
Update the template and manifest together under the maintenance window, verify
both hashes and the rebuilt manifest, and refuse to overwrite unexpected
changes. The user controls any restart.

After restart, verify actual engine rendering, reasoning behavior and cache
reuse separately; a matching disk file or successful completion alone does not
prove which template the engine loaded. If verification fails, restore the
verified pair during a maintenance window and revalidate before restarting.
