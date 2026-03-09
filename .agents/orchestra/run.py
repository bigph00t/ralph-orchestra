#!/usr/bin/env python3
"""Main entry point for the multi-agent orchestra pipeline.

Called from the bash loop to execute a single story through its pipeline.

Usage:
    python3 .agents/orchestra/run.py \\
        --story-meta /path/to/story-meta.json \\
        --story-block /path/to/story-block.md \\
        --repo-root /path/to/repo \\
        --run-id run-tag-iter \\
        --guardrails /path/to/guardrails.md \\
        --errors-log /path/to/errors.log \\
        --progress /path/to/progress.md \\
        --no-commit false
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

# ---------------------------------------------------------------------------
# Bootstrap: ensure the orchestra package directory is on sys.path so that
# sibling modules can be imported regardless of how this script is invoked
# (``python3 .agents/orchestra/run.py`` from the repo root, or via
# ``python3 -m ...``).
# ---------------------------------------------------------------------------
_SCRIPT_DIR = Path(__file__).resolve().parent  # .agents/orchestra
if str(_SCRIPT_DIR.parent) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR.parent))  # .agents/

# Use absolute imports rooted at the .agents/ directory so this works
# both as a standalone script and when imported as a module.
from orchestra.classifier import classify_story  # noqa: E402
from orchestra.config import AGENTS, StoryType  # noqa: E402
from orchestra.pipeline import Pipeline  # noqa: E402
from orchestra.agents.base import AgentRunner  # noqa: E402
from orchestra.metrics import MetricsCollector, PipelineMetric  # noqa: E402
from orchestra.guardrails_updater import update_guardrails  # noqa: E402

logger = logging.getLogger("orchestra")

# ---------------------------------------------------------------------------
# Signal the bash loop greps for
# ---------------------------------------------------------------------------
_COMPLETE_SIGNAL = "<promise>COMPLETE</promise>"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="orchestra pipeline runner",
    )
    parser.add_argument(
        "--story-meta", required=True,
        help="Path to the story metadata JSON file",
    )
    parser.add_argument(
        "--story-block", required=True,
        help="Path to the story block markdown file",
    )
    parser.add_argument(
        "--repo-root", required=True,
        help="Absolute path to the repository root",
    )
    parser.add_argument(
        "--run-id", required=True,
        help="Unique run identifier (e.g. PR-002-iter-42)",
    )
    parser.add_argument(
        "--guardrails", required=True,
        help="Path to the guardrails markdown file",
    )
    parser.add_argument(
        "--errors-log", required=True,
        help="Path to the errors log file",
    )
    parser.add_argument(
        "--progress", required=True,
        help="Path to the progress markdown file",
    )
    parser.add_argument(
        "--no-commit", default="false",
        help="If 'true', skip git commit after completion",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print pipeline steps without executing",
    )
    parser.add_argument(
        "--cleanup-state", action="store_true",
        help="Remove state directories older than 7 days, then exit",
    )
    return parser.parse_args(argv)


def _load_story_meta(path: str) -> dict:
    """Load and return story metadata from a JSON file."""
    meta_path = Path(path)
    if not meta_path.exists():
        raise FileNotFoundError(f"Story metadata not found: {path}")
    return json.loads(meta_path.read_text())


def _load_story_block(path: str) -> str:
    """Load and return the story block markdown content."""
    block_path = Path(path)
    if not block_path.exists():
        raise FileNotFoundError(f"Story block not found: {path}")
    return block_path.read_text()


def _build_context(args: argparse.Namespace, story: dict, story_block: str,
                   story_type: StoryType, state_dir: Path) -> dict:
    """Build the context dict passed to all agents via prompt substitution."""
    acceptance = story.get("acceptanceCriteria", [])
    if isinstance(acceptance, str):
        acceptance = [acceptance]

    context = {
        "STORY_ID": story.get("id", "unknown"),
        "STORY_TITLE": story.get("title", ""),
        "STORY_BLOCK": story_block,
        "STORY_TYPE": story_type.value,
        "REPO_ROOT": args.repo_root,
        "STATE_DIR": str(state_dir),
        "GUARDRAILS_PATH": args.guardrails,
        "ERRORS_LOG_PATH": args.errors_log,
        "PROGRESS_PATH": args.progress,
        "NO_COMMIT": args.no_commit,
        "RUN_ID": args.run_id,
        "CREATIVE_BRIEF": json.dumps(
            story.get("creative_brief", {}), indent=2,
        ),
        "ACCEPTANCE_CRITERIA": "\n".join(
            f"- {c}" for c in acceptance
        ),
        "GOAL": story.get("goal", ""),
        "RETRY_FEEDBACK": "",
        "PRD_PATH": args.story_meta,
    }

    # Check for prior failure feedback (retry context)
    state_root = Path(args.repo_root) / ".agents/orchestra/state"
    if state_root.exists():
        s_id = story.get("id", "unknown")
        for d in sorted(state_root.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if not d.is_dir() or d == state_dir:
                continue
            failure_file = d / "conductor_failure.json"
            if failure_file.exists():
                try:
                    content = failure_file.read_text()
                    if s_id in content or s_id in d.name:
                        context["RETRY_FEEDBACK"] = content
                        break
                except Exception:
                    pass

    # Load cross-story memory
    memory_dir = Path(args.repo_root) / ".agents/orchestra/memory"
    if memory_dir.exists():
        for mem_file in memory_dir.glob("*.md"):
            key = f"MEMORY_{mem_file.stem.upper()}"
            content = mem_file.read_text()
            # Limit to 100 lines to keep context manageable
            lines = content.splitlines()[:100]
            context[key] = "\n".join(lines)

    return context


def _cleanup_old_state(repo_root: Path, max_age_days: int = 7) -> None:
    """Remove state directories older than max_age_days."""
    state_root = repo_root / ".agents/orchestra/state"
    if not state_root.exists():
        logger.info("No state directory to clean")
        return

    cutoff = time.time() - (max_age_days * 86400)
    removed = 0
    for d in state_root.iterdir():
        if d.is_dir() and d.stat().st_mtime < cutoff:
            shutil.rmtree(d)
            removed += 1
    logger.info("Cleaned up %d state directories older than %d days", removed, max_age_days)


def _extract_and_save_memory(state_dir: Path, repo_root: Path) -> None:
    """Extract learnings from a completed story and append to memory files.

    Looks for specific patterns in agent outputs and appends them to
    the appropriate memory file.
    """
    memory_dir = repo_root / ".agents/orchestra/memory"
    memory_dir.mkdir(parents=True, exist_ok=True)

    # Map artifact files to memory categories
    memory_map = {
        "design_spec.md": "design_patterns.md",
        "whimsy_spec.md": "animation_patterns.md",
        "perf_report.json": "perf_patterns.md",
        "a11y_report.json": "a11y_debt.md",
    }

    for artifact_name, memory_name in memory_map.items():
        artifact_path = state_dir / artifact_name
        if not artifact_path.exists():
            continue

        content = artifact_path.read_text().strip()
        if not content:
            continue

        memory_path = memory_dir / memory_name
        existing = memory_path.read_text() if memory_path.exists() else ""

        # Extract a brief summary line (first non-empty, non-header line)
        summary_lines = []
        for line in content.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and not line.startswith("<!--"):
                summary_lines.append(line)
                if len(summary_lines) >= 3:
                    break

        if not summary_lines:
            continue

        # Get story ID from state dir name
        story_id = state_dir.name.split("-")[0] if state_dir.name else "unknown"

        # Append to memory, keeping under 100 lines
        entry = f"\n## {story_id}\n" + "\n".join(f"- {l}" for l in summary_lines) + "\n"

        existing_lines = existing.splitlines()
        if len(existing_lines) >= 95:
            # Trim oldest entries (keep header + recent)
            existing = "\n".join(existing_lines[:3] + existing_lines[-80:])

        memory_path.write_text(existing + entry)
        logger.info("Updated memory: %s (from %s)", memory_name, artifact_name)


def main(argv: list[str] | None = None) -> int:
    """Run the orchestra pipeline for a single story.

    Returns 0 on success, 1 on pipeline failure, 2 on unexpected error.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    args = _parse_args(argv)

    # 0. State cleanup mode
    if args.cleanup_state:
        _cleanup_old_state(Path(args.repo_root))
        return 0

    # 1. Load inputs
    story = _load_story_meta(args.story_meta)
    story_block = _load_story_block(args.story_block)

    # Auto-cleanup old state directories (keep last 3 days)
    try:
        _cleanup_old_state(Path(args.repo_root), max_age_days=3)
    except Exception as exc:
        logger.warning("State cleanup failed: %s", exc)

    story_id = story.get("id", "unknown")
    story_title = story.get("title", "")
    story_type_field = story.get("type", None)

    logger.info("Story: %s — %s", story_id, story_title)

    # 2. Classify
    story_type = classify_story(
        story_id,
        story_type=story_type_field,
        story_title=story_title,
    )
    logger.info("Classified as: %s", story_type.value)

    # 3. State directory
    state_dir = Path(args.repo_root) / ".agents/orchestra/state" / args.run_id
    state_dir.mkdir(parents=True, exist_ok=True)

    # 4. Build context
    context = _build_context(args, story, story_block, story_type, state_dir)

    # 5. Create runner and pipeline
    runner = AgentRunner(repo_root=args.repo_root, state_dir=str(state_dir))
    pipeline = Pipeline(
        story_type=story_type,
        runner=runner,
        story_context=context,
    )

    # 6. Dry run: describe and exit
    if args.dry_run:
        desc = pipeline.describe()
        print(json.dumps(desc, indent=2))
        logger.info("Dry run complete — %d steps", len(desc))
        return 0

    # 7. Capture base commit for review_gate diff range
    base_commit_result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=args.repo_root, capture_output=True, text=True,
    )
    if base_commit_result.returncode == 0:
        context["BASE_COMMIT"] = base_commit_result.stdout.strip()

    # 8. Metrics collector
    metrics = MetricsCollector(
        Path(args.repo_root) / ".agents/orchestra/metrics"
    )
    metrics.start_pipeline()

    # 9. Execute
    logger.info("Executing %s pipeline (%d steps)", story_type.value, len(pipeline.steps))
    success = pipeline.execute()

    # 10. Record pipeline metrics
    review_score = None
    review_decision = None
    review_content = runner.read_artifact("review_scores.json")
    if review_content:
        try:
            rd = json.loads(review_content)
            review_score = rd.get("overall_score")
            review_decision = rd.get("decision")
        except (json.JSONDecodeError, AttributeError):
            pass

    metrics.finish_pipeline(PipelineMetric(
        story_id=story_id,
        story_type=story_type.value,
        total_wall_time_s=0,  # filled by finish_pipeline
        agents_run=0,
        agents_failed=0,
        retries=pipeline.retries,
        review_score=review_score,
        decision=review_decision,
        failure_reason=pipeline.failure_reason,
    ))

    # 11. Extract learnings to memory (even on failure, partial learnings are useful)
    try:
        _extract_and_save_memory(state_dir, Path(args.repo_root))
    except Exception as exc:
        logger.warning("Memory extraction failed: %s", exc)

    # 12. Update dynamic guardrails
    try:
        update_guardrails(
            review_scores_path=state_dir / "review_scores.json",
            guardrails_path=Path(args.guardrails),
        )
    except Exception as exc:
        logger.warning("Guardrails update failed: %s", exc)

    if success:
        print(_COMPLETE_SIGNAL)
        logger.info("Pipeline completed successfully")
        return 0
    else:
        reason = pipeline.failure_reason or "Unknown failure"
        logger.error("Pipeline failed: %s", reason)
        print(f"PIPELINE FAILED: {reason}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
