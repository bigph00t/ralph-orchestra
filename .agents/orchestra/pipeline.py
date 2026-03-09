"""Pipeline executor for the multi-agent orchestra system (v2).

v2 architecture: A single Opus conductor manages the entire story lifecycle —
planning, sub-agent delegation, build, verification, and retry. The Python
pipeline just launches the conductor and checks for completion.
"""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .config import AGENTS, PIPELINES, MAX_RETRIES, StoryType
from .agents.base import AgentRunner, AgentResult

logger = logging.getLogger(__name__)


@dataclass
class PipelineStep:
    agent_name: str
    can_parallel_with: list[str] = field(default_factory=list)
    is_gate: bool = False
    retry_target: str | None = None


# ---------------------------------------------------------------------------
# Pipeline step definitions by story type
# v2: Single conductor step for all types. The conductor handles sub-agents.
# ---------------------------------------------------------------------------
_PIPELINE_STEPS: dict[StoryType, list[PipelineStep]] = {
    StoryType.MOBILE_UI: [PipelineStep("conductor")],
    StoryType.WEBSITE: [PipelineStep("conductor")],
    StoryType.CONTENT: [PipelineStep("conductor")],
    StoryType.BACKEND: [PipelineStep("conductor")],
    StoryType.CROSS_CUTTING: [PipelineStep("conductor")],
}


class Pipeline:
    """Executes the conductor agent for a given story type."""

    def __init__(
        self,
        story_type: StoryType,
        runner: AgentRunner,
        story_context: dict,
        max_retries: int = MAX_RETRIES,
    ) -> None:
        self.story_type = story_type
        self.steps = self._build_steps(story_type)
        self.runner = runner
        self.context = dict(story_context)
        self.max_retries = max_retries
        self.retries = 0
        self.failure_reason: str | None = None
        self._base_commit: str | None = None

    @staticmethod
    def _build_steps(story_type: StoryType) -> list[PipelineStep]:
        if story_type in _PIPELINE_STEPS:
            return list(_PIPELINE_STEPS[story_type])
        return [PipelineStep("conductor")]

    def describe(self) -> list[dict]:
        """Return a human-readable description of the pipeline (for --dry-run)."""
        return [{"step": 1, "agent": "conductor", "note": "Opus manages full lifecycle"}]

    def execute(self) -> bool:
        """Execute the conductor. Returns True if the story completed."""
        repo_root = str(self.runner.repo_root)

        # 1. Clean up stale SSH connections from previous runs
        self._cleanup_stale_processes()

        # 2. Guard: stash any dirty state from prior failed runs
        self._guard_clean_git(repo_root)

        # 3. Capture base commit so conductor can reset on REJECT
        self._base_commit = self._get_head_commit(repo_root)
        self.context["BASE_COMMIT"] = self._base_commit or ""

        # 4. Pass story type and available agent info to conductor
        self.context["AVAILABLE_AGENTS"] = json.dumps(
            {name: {"model": cfg.model, "timeout": cfg.timeout}
             for name, cfg in AGENTS.items() if name != "conductor"},
            indent=2,
        )

        # 5. Run the conductor
        agent_config = AGENTS["conductor"]
        logger.info(
            "Launching conductor (%s) for %s story",
            agent_config.model, self.story_type.value,
        )

        result = self._run_conductor(agent_config)

        # 6. Check result
        if result.success:
            # Verify COMPLETE signal in output
            if "<promise>COMPLETE</promise>" in result.stdout:
                logger.info("Conductor completed story successfully")
                self._collect_all_artifacts()
                return True
            else:
                logger.warning("Conductor exited 0 but no COMPLETE signal found")
                self.failure_reason = "Conductor exited without COMPLETE signal"
                return False
        else:
            self.failure_reason = (
                f"Conductor failed (exit {result.exit_code}): "
                f"{result.stderr or 'see log'}"
            )
            logger.error("Conductor failed: %s", self.failure_reason)
            return False

    def _run_conductor(self, agent_config) -> AgentResult:
        """Run the conductor agent."""
        return self.runner.run(
            "conductor",
            agent_config.cli_cmd,
            self.context,
            agent_config.timeout,
        )

    @staticmethod
    def _cleanup_stale_processes() -> None:
        """Kill orphaned SSH and claude processes from previous runs.

        CRITICAL: Uses /proc/PID/comm to match only actual ssh/claude binaries,
        NOT claude processes that mention SSH in their prompt argv.
        """
        # Override _cleanup_stale_processes() to kill project-specific orphaned processes
        pass
        )
        # Kill orphaned claude -p sub-agents from previous runs
        subprocess.run(
            """for pid in $(pgrep -f 'claude.*--no-session-persistence' 2>/dev/null); do
              comm=$(cat /proc/$pid/comm 2>/dev/null)
              [ "$comm" = "claude" ] || [ "$comm" = "node" ] && kill "$pid" 2>/dev/null
            done""",
            shell=True, executable="/bin/bash", capture_output=True,
        )

    @staticmethod
    def _guard_clean_git(repo_root: str) -> None:
        """Stash uncommitted changes to start from a clean state.

        Ignores ralph runtime files (.ralph/, .agents/tasks/) that the loop
        legitimately modifies between iterations — stashing those causes
        data loss and stash pile-up.
        """
        # Files the ralph loop modifies at runtime — never stash these
        _RUNTIME_PATHS = {".ralph/", ".agents/tasks/", ".agents/orchestra/state/",
                          ".agents/orchestra/metrics/", ".agents/orchestra/memory/"}

        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_root, capture_output=True, text=True,
        )
        if not status.stdout.strip():
            return

        # Filter out runtime files — only stash unexpected source changes
        dirty_lines = [
            line for line in status.stdout.strip().splitlines()
            if not any(line.lstrip(" MADRCU?!").startswith(p) for p in _RUNTIME_PATHS)
        ]
        if not dirty_lines:
            return  # Only runtime files changed — safe to proceed

        logger.warning("Dirty git state detected (%d files), stashing changes", len(dirty_lines))
        result = subprocess.run(
            ["git", "stash", "--include-untracked", "-m", "orchestra-auto-stash"],
            cwd=repo_root, capture_output=True, text=True,
        )
        if result.returncode != 0:
            logger.error("git stash failed (exit %d): %s", result.returncode, result.stderr.strip())

    @staticmethod
    def _get_head_commit(repo_root: str) -> str | None:
        """Capture current HEAD commit hash."""
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root, capture_output=True, text=True,
        )
        return result.stdout.strip() if result.returncode == 0 else None

    def _collect_all_artifacts(self) -> None:
        """Read all artifacts from state dir for metrics/memory."""
        for f in self.runner.state_dir.iterdir():
            if (f.is_file()
                    and f.suffix in ('.json', '.md')
                    and not f.name.startswith('prompt-')
                    and not f.name.startswith('log-')):
                key = f"ARTIFACT_{f.stem.upper().replace('-', '_')}"
                self.context[key] = f.read_text()
