"""Engines the bench can drive.

``mock`` is the deterministic mock provider (no network, no spend). Its behaviour per task:

- ``oracle`` (default): replays the human's non-test change as the worker's edit;
- ``sprawl``: the oracle change plus one edit outside any sensible scope;
- ``writes``: exactly ``mock_behavior.writes`` (``{path: content}``), e.g. a plausible but wrong fix;
- ``noop``: no edit (the contract's required commit then fails).

Any other ``--engine`` value is ``package.module:callable``, called as ``callable(EngineJob) -> EngineResult``; that is
how a real provider run is plugged in (docs/BENCH.md). No real-provider engine is built in yet.
"""

from __future__ import annotations

import importlib
from pathlib import Path

from .gitutil import BenchError, git_bytes
from .model import EngineJob, EngineResult, EngineRunner, TaskSpec

MOCK_PROJECT_ID = "truth-slice-demo"
SPRAWL_PATH = "BENCH_UNSCOPED_EDIT.txt"


def _mock_plan(spec: TaskSpec, repo: Path) -> dict:
    behavior = spec.mock_behavior or {}
    mode = behavior.get("mode", "oracle")
    writes: dict[str, str] = {}
    removals: list[str] = []
    if mode in ("oracle", "sprawl"):
        for path in spec.human_files:
            if path in spec.hidden_test_files:
                continue
            try:
                content = git_bytes(repo, "show", f"{spec.tip_sha}:{path}")
            except BenchError:
                removals.append(path)       # deleted by the human PR
                continue
            try:
                writes[path] = content.decode("utf-8")
            except UnicodeDecodeError:
                raise BenchError(f"mock engine cannot replay binary file {path}") from None
        if mode == "sprawl":
            writes[SPRAWL_PATH] = "an edit the contract never allowed\n"
    elif mode == "writes":
        writes = dict(behavior.get("writes") or {})
    elif mode != "noop":
        raise BenchError(f"unknown mock mode {mode!r}")
    task_id = spec.task_id
    commands: list[dict] = [{"command": list(spec.test_command), "test_id": "suite"}]
    if writes or removals:
        commands.append({"command": ["git", "add", "-A", "--", *writes, *removals]})
        commands.append({"command": [
            "git", "commit", "-m", spec.title[:100], "-m",
            f"Orchid-Task: {task_id}\nOrchid-Execution: ${{execution_id}}",
        ]})
    for path in removals:
        commands.insert(0, {"command": ["git", "rm", "-f", "--", path]})
    return {"summary": f"Mock engine ({mode}) for {spec.pr}.", "writes": writes, "commands": commands,
            "acceptance_status": "not_verified"}


def mock_engine(job: EngineJob) -> EngineResult:
    return run_mock(job)


def run_mock(job: EngineJob, *, scope_amendment_policy=None) -> EngineResult:
    """The mock engine; ``scope_amendment_policy`` (policy.ScopeAmendmentPolicy) turns scope amendments on for it."""

    from supervisor.demo import DemoFixture

    plan = _mock_plan(job.spec, Path(job.spec.repo))  # the harness reads the source, not the worker clone
    # The shipped control plane allowlists the mock profile's project id; each bench task has its own database.
    ticket = {**job.ticket, "project_id": MOCK_PROJECT_ID}
    fixture = DemoFixture(
        root=job.database.parent.parent, repo=job.repo_path, database=job.database, artifacts=job.artifacts,
        base_sha=job.base_sha, ticket=ticket, worker_plan=plan,
        review_plan={"summary": "The exact tested diff has no blocking findings.", "findings": []},
    )
    supervisor = fixture.supervisor(profile=job.profile or "mock_a")
    supervisor.scope_amendment_policy = scope_amendment_policy
    outcome = supervisor.run(ticket)
    from state import StateStore

    return EngineResult(
        state=outcome.state, candidate_sha=outcome.candidate_sha, integrated_sha=outcome.integrated_sha,
        reason=outcome.reason, events=outcome.events, cost_usd=0.0, tokens_in=0, tokens_out=0,
        scope_amendments=StateStore(job.database).list_scope_amendments(outcome.task_id),
    )


def resolve_engine(name: str) -> EngineRunner:
    if name == "mock":
        return mock_engine
    module_name, sep, attribute = name.partition(":")
    if not sep or not module_name or not attribute:
        raise BenchError(f"unknown engine {name!r}: use 'mock' or 'package.module:callable'")
    try:
        runner = getattr(importlib.import_module(module_name), attribute)
    except (ImportError, AttributeError) as error:
        raise BenchError(f"cannot load engine {name!r}: {error}") from None
    if not callable(runner):
        raise BenchError(f"engine {name!r} is not callable")
    return runner
