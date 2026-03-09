"""Agent definitions, model routing, and timeouts for the orchestra pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class StoryType(Enum):
    MOBILE_UI = "mobile_ui"
    WEBSITE = "website"
    CONTENT = "content"
    BACKEND = "backend"
    CROSS_CUTTING = "cross_cutting"


@dataclass(frozen=True, slots=True)
class AgentConfig:
    name: str
    model: str
    cli_cmd: str
    timeout: int
    prompt_file: str


# ---------------------------------------------------------------------------
# CLI command templates
# ---------------------------------------------------------------------------
# MCP tools re-enabled — agents get full toolbox. Prompts guide correct usage
# (SSH for simulator work, etc.). Opus conductor provides intelligent oversight.
_CLAUDE_FLAGS = "--dangerously-skip-permissions --no-session-persistence --strict-mcp-config"
_CLAUDE_SONNET_CMD = f"claude -p --model claude-sonnet-4-6 {_CLAUDE_FLAGS}"
_CLAUDE_OPUS_CMD = f"claude -p --model claude-opus-4-6 {_CLAUDE_FLAGS}"
_CODEX_CMD = "codex exec --yolo --skip-git-repo-check -"

# ---------------------------------------------------------------------------
# Directory layout
# ---------------------------------------------------------------------------
STATE_DIR = ".agents/orchestra/state"
PROMPTS_DIR = ".agents/orchestra/prompts"

# ---------------------------------------------------------------------------
# Global limits
# ---------------------------------------------------------------------------
MAX_RETRIES = 2
TOTAL_TIMEOUT = 5400  # 90 min — conductor manages entire story lifecycle


# ---------------------------------------------------------------------------
# Timeouts by role
# ---------------------------------------------------------------------------
_CONDUCTOR_TIMEOUT = 5400 # conductor (Opus) manages full story: plan → build → verify → gate
_BUILDER_TIMEOUT = 1200   # frontend_builder, whimsy_injector (write code, may need 15-20 min)
_SIMULATOR_TIMEOUT = 1800 # visual_qa, ios_platform_specialist (SSH + navigate + screenshot)
_DEFAULT_TIMEOUT = 300    # most agents (code-only review)
_REVIEW_TIMEOUT = 900     # review_gate (reads all artifacts, may run simulator)


def _agent(
    name: str,
    *,
    model: str = "claude-sonnet-4-6",
    cmd: str = _CLAUDE_SONNET_CMD,
    timeout: int = _DEFAULT_TIMEOUT,
) -> AgentConfig:
    return AgentConfig(
        name=name,
        model=model,
        cli_cmd=cmd,
        timeout=timeout,
        prompt_file=f"{PROMPTS_DIR}/{name}.md",
    )


AGENTS: dict[str, AgentConfig] = {
    # --- Conductor (Opus) — persistent orchestrator for entire story lifecycle ---
    "conductor": _agent(
        "conductor",
        model="claude-opus-4-6",
        cmd=_CLAUDE_OPUS_CMD,
        timeout=_CONDUCTOR_TIMEOUT,
    ),

    # --- Legacy orchestrator (kept for reference/fallback) ---
    "orchestrator": _agent("orchestrator", model="claude-opus-4-6", cmd=_CLAUDE_OPUS_CMD),

    # --- Sub-agents (spawned BY the conductor, not by Python pipeline) ---
    "design_lead": _agent("design_lead"),
    "frontend_builder": _agent("frontend_builder", timeout=_BUILDER_TIMEOUT),
    "whimsy_injector": _agent("whimsy_injector", timeout=_BUILDER_TIMEOUT),
    "visual_qa": _agent("visual_qa", timeout=_SIMULATOR_TIMEOUT),
    "reality_checker": _agent("reality_checker"),
    "performance_tuner": _agent("performance_tuner"),
    "content_curator": _agent("content_curator"),
    "personalization": _agent("personalization"),
    "rag_architect": _agent("rag_architect"),
    "tone_guardian": _agent("tone_guardian", timeout=_REVIEW_TIMEOUT),
    "ios_platform_specialist": _agent("ios_platform_specialist", timeout=_SIMULATOR_TIMEOUT),

    # --- Content pipeline specialists (spawned by conductor for ND/CP stories) ---
    "wire_synthesizer": _agent("wire_synthesizer", timeout=_BUILDER_TIMEOUT),
    "context_generator": _agent("context_generator", timeout=_BUILDER_TIMEOUT),
    "cross_domain_analyst": _agent("cross_domain_analyst", timeout=_BUILDER_TIMEOUT),
    "narrative_tracker": _agent("narrative_tracker", timeout=_BUILDER_TIMEOUT),
    "regional_briefer": _agent("regional_briefer", timeout=_BUILDER_TIMEOUT),
    "source_assessor": _agent("source_assessor", timeout=_BUILDER_TIMEOUT),

    # --- Review gate: GPT-5.4 via Codex for cross-model review ---
    "review_gate": _agent(
        "review_gate",
        model="gpt-5.4",
        cmd=_CODEX_CMD,
        timeout=_REVIEW_TIMEOUT,
    ),
}

# ---------------------------------------------------------------------------
# Pipelines: story type -> ordered list of agent names
# ---------------------------------------------------------------------------
# v2: All story types use a single conductor (Opus) that manages sub-agents.
# The conductor handles planning, delegation, build, verification, and retry
# internally. The Python pipeline just launches it and waits.
PIPELINES: dict[StoryType, list[str]] = {
    StoryType.MOBILE_UI: ["conductor"],
    StoryType.WEBSITE: ["conductor"],
    StoryType.CONTENT: ["conductor"],
    StoryType.BACKEND: ["conductor"],
    StoryType.CROSS_CUTTING: ["conductor"],
}
