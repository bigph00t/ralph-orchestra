"""Observability and metrics for the orchestra pipeline.

Tracks per-agent wall time, prompt size, review gate scores,
retry rates, and failure reasons.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class AgentMetric:
    agent: str
    story_id: str
    wall_time_s: float
    prompt_size_chars: int
    exit_code: int
    success: bool
    timestamp: str = ""

    def __post_init__(self) -> None:
        if not self.timestamp:
            self.timestamp = datetime.now(timezone.utc).isoformat()


@dataclass
class PipelineMetric:
    story_id: str
    story_type: str
    total_wall_time_s: float
    agents_run: int
    agents_failed: int
    retries: int
    review_score: float | None
    decision: str | None
    failure_reason: str | None
    timestamp: str = ""

    def __post_init__(self) -> None:
        if not self.timestamp:
            self.timestamp = datetime.now(timezone.utc).isoformat()


class MetricsCollector:
    """Collects and persists pipeline metrics."""

    def __init__(self, metrics_dir: str | Path) -> None:
        self.metrics_dir = Path(metrics_dir)
        self.metrics_dir.mkdir(parents=True, exist_ok=True)
        self._pipeline_file = self.metrics_dir / "pipeline.jsonl"
        self._agent_file = self.metrics_dir / "agents.jsonl"
        self._agent_metrics: list[AgentMetric] = []
        self._start_time: float = 0

    def start_pipeline(self) -> None:
        self._start_time = time.monotonic()
        self._agent_metrics = []

    def record_agent(self, metric: AgentMetric) -> None:
        self._agent_metrics.append(metric)
        self.metrics_dir.mkdir(parents=True, exist_ok=True)
        with self._agent_file.open("a") as f:
            f.write(json.dumps(asdict(metric)) + "\n")

    def finish_pipeline(self, metric: PipelineMetric) -> None:
        metric.total_wall_time_s = time.monotonic() - self._start_time
        metric.agents_run = len(self._agent_metrics)
        metric.agents_failed = sum(1 for m in self._agent_metrics if not m.success)

        self.metrics_dir.mkdir(parents=True, exist_ok=True)
        with self._pipeline_file.open("a") as f:
            f.write(json.dumps(asdict(metric)) + "\n")

        logger.info(
            "Pipeline metrics: %s — %.1fs, %d agents, %d failed, %d retries",
            metric.story_id, metric.total_wall_time_s,
            metric.agents_run, metric.agents_failed, metric.retries,
        )

    def summary(self) -> dict:
        """Read metrics files and compute summary statistics."""
        pipeline_entries = []
        if self._pipeline_file.exists():
            for line in self._pipeline_file.read_text().splitlines():
                try:
                    pipeline_entries.append(json.loads(line))
                except json.JSONDecodeError:
                    pass

        if not pipeline_entries:
            return {"total_stories": 0}

        total = len(pipeline_entries)
        successes = sum(1 for e in pipeline_entries if not e.get("failure_reason"))
        avg_time = sum(e.get("total_wall_time_s", 0) for e in pipeline_entries) / total
        avg_score = None
        scored = [e for e in pipeline_entries if e.get("review_score") is not None]
        if scored:
            avg_score = sum(e["review_score"] for e in scored) / len(scored)

        return {
            "total_stories": total,
            "success_rate": successes / total if total else 0,
            "avg_wall_time_s": round(avg_time, 1),
            "avg_review_score": round(avg_score, 1) if avg_score else None,
            "total_retries": sum(e.get("retries", 0) for e in pipeline_entries),
        }
