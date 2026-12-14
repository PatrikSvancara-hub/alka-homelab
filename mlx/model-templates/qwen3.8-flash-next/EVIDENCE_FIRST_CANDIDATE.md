# Evidence-first template candidate

**Status:** offline candidate only; not canonical, not staged in the live model
directory, not embedded into `tokenizer_config.json`, and not active in MLX.
**Purpose:** test one minimal, stable-prefix refinement of the existing
task-integrity instruction before any live template change.

## Exact delta

`evidence_first_candidate.py` starts from the current canonical
`chat_template.jinja` and appends exactly one paragraph to the always-rendered
`# Task integrity and judgment` block:

> For material factual, numerical, coding, safety, or operational claims,
> distinguish evidence from inference. Call a claim verified only with direct
> current-context evidence, and false only with direct evidence, a
> contradiction, or a counterexample. An unrun test, hypothetical result,
> unrelated exit status, or absence of failure is not verification. If support
> is insufficient, say so. Check supporting claims separately from the main
> conclusion and, where the requested format permits, label them verified,
> derived with stated assumptions, insufficiently supported, or refuted.

The wording is intentionally one universal paragraph. It is not a mandatory
output section: strict user-requested formats remain authoritative, and simple
answers do not have to become verbose. The existing reasoning block retains
its adaptive depth guidance; the evidence paragraph is in task integrity so it
also applies to `reasoning_effort: "none"` and `enable_thinking: false`.

## Offline checks

Run only in an isolated environment containing Jinja2:

```sh
uv run --isolated --offline --with 'jinja2==3.1.6' \
  python mlx/model-templates/qwen3.8-flash-next/test_evidence_first_candidate.py
```

The test proves only render invariants:

- the candidate differs by exactly one paragraph;
- the paragraph appears once in tool/no-tool and system/no-system branches;
- the render remains byte-identical across low, medium, xHigh, and default;
- the evidence rule remains active in no-thinking modes;
- the existing closed-empty-think contract remains unchanged.

It does not prove model quality, active-template loading, tokenizer behavior, or
cache reuse at runtime.

## Promotion gate

Do not copy this delta into `chat_template.jinja`, the embedded live template,
or a model manifest until all of the following are true:

1. `benchmarks/flash-next-evidence` has passed deterministic verifier tests.
2. A controlled baseline/candidate measurement uses the same model, sampling,
   tasks, seed policy, and request correlation.
3. Claim-integrity results improve with no regression in existing tool, coding,
   or response-format tests.
4. The operator explicitly approves staging and separately approves the MLX
   restart needed to make a live template active.

The candidate must never be promoted together with an unreviewed sampling,
gateway, model-weight, tokenizer, or server change.
