"""Dynamic guardrails updater for the orchestra pipeline.

Analyzes review gate feedback for repeated issue patterns and
auto-appends emphatic warnings to guardrails.md.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from pathlib import Path

logger = logging.getLogger(__name__)

_ISSUE_THRESHOLD = 3  # Append guardrail after N occurrences


def update_guardrails(
    review_scores_path: Path,
    guardrails_path: Path,
    history_path: Path | None = None,
) -> None:
    """Analyze review scores and update guardrails if patterns emerge.

    Args:
        review_scores_path: Path to review_scores.json from latest run.
        guardrails_path: Path to guardrails.md to append to.
        history_path: Path to issue history JSONL file.
    """
    if not review_scores_path.exists():
        return

    try:
        review_data = json.loads(review_scores_path.read_text())
    except (json.JSONDecodeError, OSError):
        return

    # Extract issues from review scores
    issues: list[str] = []
    scores = review_data.get("scores", {})
    for dimension, score_data in scores.items():
        if isinstance(score_data, dict):
            score = score_data.get("score", 10)
            note = score_data.get("note", "")
        elif isinstance(score_data, (int, float)):
            score = score_data
            note = ""
        else:
            continue

        if score < 7 and note:
            issues.append(f"{dimension}: {note}")

    if not issues:
        return

    # Track issue history
    if history_path is None:
        history_path = guardrails_path.parent / ".guardrails_history.jsonl"

    # Load existing history
    history: list[str] = []
    if history_path.exists():
        for line in history_path.read_text().splitlines():
            line = line.strip()
            if line:
                try:
                    entry = json.loads(line)
                    history.append(entry.get("issue", ""))
                except json.JSONDecodeError:
                    pass

    # Append new issues to history
    with history_path.open("a") as f:
        for issue in issues:
            f.write(json.dumps({"issue": issue}) + "\n")
            history.append(issue)

    # Count issue patterns (by dimension prefix)
    dimension_counts = Counter()
    for issue in history:
        dim = issue.split(":")[0].strip() if ":" in issue else issue
        dimension_counts[dim] += 1

    # Check if any dimension exceeds threshold
    guardrails_content = guardrails_path.read_text() if guardrails_path.exists() else ""

    new_guardrails: list[str] = []
    for dim, count in dimension_counts.items():
        if count >= _ISSUE_THRESHOLD:
            marker = f"<!-- auto-guardrail: {dim} -->"
            if marker not in guardrails_content:
                # Get the most recent issue note for this dimension
                recent_notes = [
                    i.split(":", 1)[1].strip()
                    for i in reversed(history)
                    if i.startswith(f"{dim}:")
                ][:3]

                new_guardrails.append(
                    f"\n{marker}\n"
                    f"### ⚠️ REPEATED ISSUE: {dim}\n"
                    f"This issue has appeared {count} times. "
                    f"Pay extra attention.\n"
                    f"Recent examples:\n"
                    + "\n".join(f"- {n}" for n in recent_notes)
                    + "\n"
                )

    if new_guardrails:
        with guardrails_path.open("a") as f:
            for g in new_guardrails:
                f.write(g)
        logger.info("Added %d new auto-guardrails", len(new_guardrails))
