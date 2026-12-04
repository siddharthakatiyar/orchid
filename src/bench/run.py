"""Run a task list and write ``results.json`` (schema ``orchid.bench.results/v1``)."""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import RESULTS_SCHEMA
from .engines import resolve_engine
from .model import TaskSpec
from .score import score_task


@dataclass(frozen=True)
class RunConfig:
    label: str
    engine: str = "mock"
    provider: str = "mock"
    profile: str | None = None
    contextos: bool = False


def run_benchmark(specs: list[TaskSpec], config: RunConfig, *, workdir: str | Path | None = None,
                  keep: bool = False) -> dict:
    runner = resolve_engine(config.engine)
    started = datetime.now(UTC)
    holder = None if workdir else tempfile.TemporaryDirectory(prefix="orchid-bench-")
    root = Path(workdir or holder.name).resolve()  # type: ignore[union-attr]
    try:
        results = [
            score_task(spec, runner, workdir=root / spec.task_id, contextos=config.contextos,
                       provider=config.provider, profile=config.profile)
            for spec in specs
        ]
    finally:
        if holder is not None:
            holder.cleanup()
    return {
        "schema_version": RESULTS_SCHEMA,
        "run": {
            "label": config.label, "engine": config.engine, "provider": config.provider, "profile": config.profile,
            "contextos": config.contextos, "started_at": started.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
        },
        "tasks": [s.to_dict() | {"hidden_test_files": list(s.hidden_test_files)} for s in specs],
        "results": [r.to_dict() for r in results],
    }


def write_results(document: dict, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target
