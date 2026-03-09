"""Base agent runner for the multi-agent orchestra system.

Each agent is a CLI invocation (codex or claude) with a rendered prompt
piped to stdin. The runner handles prompt templating, execution, logging,
and artifact checking.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import signal
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class AgentResult:
    """Result of an agent CLI execution."""

    agent: str
    exit_code: int
    stdout: str
    stderr: str
    log_file: str
    success: bool


class AgentRunner:
    """Core execution engine for orchestra agents.

    Loads prompt templates from .agents/orchestra/prompts/{agent_name}.md,
    substitutes context variables, executes via CLI, and checks artifacts.
    """

    def __init__(self, repo_root: str, state_dir: str) -> None:
        self.repo_root = Path(repo_root)
        self.state_dir = Path(state_dir)
        self.prompts_dir = self.repo_root / ".agents/orchestra/prompts"

        # Ensure state dir exists
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def render_prompt(self, agent_name: str, context: dict) -> Path:
        """Load prompt template, substitute variables, write to temp file.

        Template variables use {{key}} syntax. All values in context are
        converted to strings before substitution.

        Returns the path to the rendered prompt file.
        """
        template_path = self.prompts_dir / f"{agent_name}.md"
        if not template_path.exists():
            raise FileNotFoundError(
                f"Prompt template not found: {template_path}"
            )

        template = template_path.read_text()
        for key, value in context.items():
            template = template.replace(f"{{{{{key}}}}}", str(value))

        # Warn about unresolved template variables
        unresolved = re.findall(r'\{\{(\w+)\}\}', template)
        if unresolved:
            logger.warning(
                "Unresolved template variables in %s: %s",
                agent_name, ", ".join(unresolved),
            )

        rendered_path = self.state_dir / f"prompt-{agent_name}.md"
        rendered_path.write_text(template)
        return rendered_path

    def run(
        self,
        agent_name: str,
        cli_cmd: str,
        context: dict,
        timeout: int = 300,
        env: Optional[dict] = None,
    ) -> AgentResult:
        """Execute an agent via CLI and return the result.

        The agent runs as: cat {prompt_file} | {cli_cmd} 2>&1 | tee {log_file}

        This lets the agent write files to disk freely while capturing all
        output to a log file. stdout/stderr are merged and tee'd so they
        flow to the terminal in real time and are also persisted.

        Args:
            agent_name: Name matching the prompt template file.
            cli_cmd: Full CLI command (e.g. codex exec or claude -p).
            context: Dict of template variables to substitute.
            timeout: Max execution time in seconds (default 300).
            env: Optional environment variables to merge with current env.

        Returns:
            AgentResult with execution details.
        """
        prompt_file = self.render_prompt(agent_name, context)
        log_file = self.state_dir / f"log-{agent_name}.txt"

        # Quote paths to handle spaces safely
        prompt_q = shlex.quote(str(prompt_file))
        log_q = shlex.quote(str(log_file))

        # Build CLI command. Pipe prompt via stdin for ALL agents.
        # CRITICAL: Do NOT pass prompt as positional arg ("$(cat file)") — that
        # embeds the full prompt in argv, which makes pkill -f patterns in the
        # prompt (e.g. 'ssh.*loriknigge@Loris-iMac') match the agent's own
        # process and kill it (exit 143 = SIGTERM).
        # Use pipefail so the exit code reflects the agent's exit, not tee's.
        cmd = f"set -o pipefail; cat {prompt_q} | {cli_cmd} 2>&1 | tee {log_q}"

        # Build environment — always start from current env to strip CLAUDECODE
        # (prevents "cannot launch inside another Claude Code session" errors)
        run_env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
        if env:
            run_env.update(env)

        proc = None
        try:
            # Use Popen with process group so we can kill the entire tree
            # (shell + claude/codex + SSH + tee) on timeout.
            proc = subprocess.Popen(
                cmd,
                shell=True,
                executable="/bin/bash",
                cwd=str(self.repo_root),
                env=run_env,
                preexec_fn=os.setsid,
            )
            proc.wait(timeout=timeout)

            # Read back the log file for the result object
            log_content = ""
            if log_file.exists():
                log_content = log_file.read_text()

            return AgentResult(
                agent=agent_name,
                exit_code=proc.returncode,
                stdout=log_content,
                stderr="",
                log_file=str(log_file),
                success=proc.returncode == 0,
            )

        except subprocess.TimeoutExpired:
            # Kill entire process group — shell, claude/codex, SSH, tee
            self._kill_process_tree(proc)
            log_file.write_text(f"TIMEOUT after {timeout}s")
            return AgentResult(
                agent=agent_name,
                exit_code=-1,
                stdout="",
                stderr=f"Timeout after {timeout}s",
                log_file=str(log_file),
                success=False,
            )

        except Exception as exc:
            if proc is not None:
                self._kill_process_tree(proc)
            error_msg = f"Execution error: {exc}"
            log_file.write_text(error_msg)
            return AgentResult(
                agent=agent_name,
                exit_code=-2,
                stdout="",
                stderr=error_msg,
                log_file=str(log_file),
                success=False,
            )

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen) -> None:
        """Kill entire process group and clean up orphaned SSH connections."""
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(pgid, signal.SIGKILL)
                proc.wait(timeout=5)
        except (ProcessLookupError, OSError):
            pass  # Already dead



    def check_artifact(self, filename: str) -> bool:
        """Check if an expected output file exists in the state directory.

        Agents write their outputs (diffs, test results, review notes) to
        the state directory during execution. This method verifies that an
        expected artifact was produced.

        Args:
            filename: Name of the artifact file to check (relative to state_dir).

        Returns:
            True if the file exists and is non-empty.
        """
        artifact = self.state_dir / filename
        return artifact.exists() and artifact.stat().st_size > 0

    def read_artifact(self, filename: str) -> Optional[str]:
        """Read an artifact file from the state directory.

        Args:
            filename: Name of the artifact file (relative to state_dir).

        Returns:
            File contents as string, or None if file doesn't exist.
        """
        artifact = self.state_dir / filename
        if not artifact.exists():
            return None
        return artifact.read_text()

    def list_artifacts(self) -> list[str]:
        """List all files in the state directory.

        Returns:
            List of filenames (not full paths) in the state directory.
        """
        if not self.state_dir.exists():
            return []
        return [f.name for f in self.state_dir.iterdir() if f.is_file()]
