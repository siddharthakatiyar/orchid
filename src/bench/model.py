"""Plain data types shared by the bench modules: task specs, engine jobs and results, scored task results."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class TaskSpec:
    """One reconstructed task. ``diff`` is deliberately absent: only the *list* of human-touched files is kept,
    for scoring and for the oracle contract, never the content shown to a real worker."""

    task_id: str
    repo: str                       # path or URL the benchmark clones from
    pr: str                         # human PR reference (number or label)
    title: str
    body: str
    base_sha: str                   # the PR's parent commit
    tip_sha: str                    # the PR's merge (or head) commit: scoring only
    task_type: str                  # feature | bugfix | refactor | config | migration | cross-repo | unknown
    language: str
    human_files: tuple[str, ...]    # every file the human PR changed
    hidden_test_files: tuple[str, ...]  # the PR's own test files (withheld from the worker)
    test_command: tuple[str, ...]
    contract_mode: str              # oracle | synthesize
    owned_files: tuple[str, ...]
    prohibited_files: tuple[str, ...]
    human_lines: int                # added+deleted lines in the non-test files of the human PR
    size: str                       # S | M | L
    test_timeout_seconds: int = 300
    full_test_command: tuple[str, ...] = ()   # scoring suite; empty means test_command
    mock_behavior: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EngineJob:
    spec: TaskSpec
    ticket: dict[str, Any]
    repo_path: Path
    database: Path
    artifacts: Path
    base_sha: str
    contextos: bool
    provider: str
    profile: str | None


@dataclass
class EngineResult:
    state: str
    candidate_sha: str | None = None
    integrated_sha: str | None = None
    reason: str | None = None
    events: int = 0
    cost_usd: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cache_hit_ratio: float | None = None
    # The task's recorded scope amendments (StateStore.list_scope_amendments), when the engine used Orchid's store.
    scope_amendments: list[dict[str, Any]] = field(default_factory=list)


EngineRunner = Callable[[EngineJob], EngineResult]


@dataclass
class TaskResult:
    task_id: str
    pr: str
    task_type: str
    language: str
    size: str
    state: str
    reason: str | None
    gates_passed: bool
    integrated: bool
    result_sha: str | None
    hidden_tests: str               # pass | fail | none (no identifiable tests) | not_integrated | skipped (no result commit)
    hidden_pass: bool | None
    unscoped_files: list[str]
    unscoped_integrated: bool
    files_changed: int
    lines_changed: int
    human_lines: int
    diff_ratio: float | None
    file_overlap: float | None
    regressions: int
    base_passing: int | None
    regression_rate: float | None
    suite_level: bool               # regressions are suite-level (0/1) because test ids were not parseable
    seconds: float
    cost_usd: float | None
    tokens_in: int | None
    tokens_out: int | None
    cache_hit_ratio: float | None
    error: str | None = None
    # Scope amendments (docs/SCOPE_AMENDMENTS.md): files integrated under an *approved* amendment (outside the original
    # contract, so not "unscoped"), and how many amendments were requested, approved and denied.
    amended_files: list[str] = field(default_factory=list)
    amendments_requested: int = 0
    amendments_approved: int = 0
    amendments_denied: int = 0
    timed_out: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
