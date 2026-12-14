"""Build the un-staged evidence-first candidate from the current template.

The candidate exists only for offline rendering and later controlled A/B
measurement. It never writes the canonical template, embedded tokenizer copy,
manifest, or live model directory.
"""

from __future__ import annotations

from pathlib import Path

TEMPLATE_PATH = Path(__file__).with_name("chat_template.jinja")
ANCHOR = (
    "Match the response to the user\\'s requested audience, language, format, and depth; "
    "otherwise be direct and concise."
)
EVIDENCE_FIRST_PARAGRAPH = (
    "For material factual, numerical, coding, safety, or operational claims, distinguish "
    "evidence from inference. Call a claim verified only with direct current-context evidence, "
    "and false only with direct evidence, a contradiction, or a counterexample. An unrun test, "
    "hypothetical result, unrelated exit status, or absence of failure is not verification. If "
    "support is insufficient, say so. Check supporting claims separately from the main "
    "conclusion and, where the requested format permits, label them verified, derived with "
    "stated assumptions, insufficiently supported, or refuted."
)


def candidate_source() -> str:
    """Return the exact one-paragraph evidence-first candidate source."""

    source = TEMPLATE_PATH.read_text(encoding="utf-8")
    if source.count(ANCHOR) != 1:
        raise ValueError("expected task-integrity anchor exactly once")
    replacement = ANCHOR + "\\n\\n" + EVIDENCE_FIRST_PARAGRAPH
    candidate = source.replace(ANCHOR, replacement, 1)
    if candidate.count(EVIDENCE_FIRST_PARAGRAPH) != 1:
        raise ValueError("candidate evidence paragraph was not inserted exactly once")
    return candidate
