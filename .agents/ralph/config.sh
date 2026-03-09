# Ralph config — customize for your project
# NOTE: Use parameter expansion so command/env overrides still work.

# Path to your PRD JSON file
: "${PRD_PATH:=.agents/tasks/prd.json}"

# Agent instructions file (build/test commands for your project)
: "${AGENTS_PATH:=AGENTS.md}"

# Max iterations before stopping
: "${MAX_ITERATIONS:=25}"

# Reopen in_progress stories after this many seconds (0 = disabled)
: "${STALE_SECONDS:=0}"

# Progress log path
: "${PROGRESS_PATH:=.ralph/progress.md}"

# Don't commit changes (useful for dry runs)
# : "${NO_COMMIT:=false}"

# Agent mode: "orchestra" (multi-agent conductor) or "single" (legacy single-agent)
: "${AGENT_MODE:=orchestra}"
