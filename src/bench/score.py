"""Run one task through an engine and score the outcome (docs/BENCH.md, Metrics)."""

from __future__ import annotations

import re
import shutil
import tempfile
import time
import traceback
from pathlib import Path

from .gitutil import BenchError, git, git_bytes, matches_any, numstat, changed_files, run_command
from .model import EngineJob, EngineRunner, TaskResult, TaskSpec
from .reconstruct import build_ticket

_UNITTEST_SIMPLE = re.compile(r"^(test\S*) \(([\w.]+)\).*? \.\.\. (ok|FAIL|ERROR)$", re.M)
_PYTEST = re.compile(r"^(\S+::\S+)\s+(PASSED|FAILED|ERROR)\b", re.M)


def parse_test_results(output: str) -> dict[str, bool] | None:
    """``{test id: passed}`` from unittest -v or pytest -v output; ``None`` when nothing parseable."""

    results: dict[str, bool] = {}
    for match in _UNITTEST_SIMPLE.finditer(output):
        results[f"{match.group(2)}.{match.group(1)}"] = match.group(3) == "ok"
    for match in _PYTEST.finditer(output):
        results[match.group(1)] = match.group(2) == "PASSED"
    return results or None


def _checkout(clone: Path, sha: str, work: Path, name: str) -> Path:
    target = work / name
    git(clone, "worktree", "add", "--detach", "--force", str(target), sha)
    return target


def _overlay_hidden_tests(spec: TaskSpec, clone: Path, target: Path) -> None:
    for path in spec.hidden_test_files:
        try:
            content = git_bytes(clone, "show", f"{spec.tip_sha}:{path}")
        except BenchError:
            (target / path).unlink(missing_ok=True)   # the PR deleted this test
            continue
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)


def prepare_clone(spec: TaskSpec, workdir: Path) -> Path:
    """A private clone with ``main`` reset to the PR's parent, the supervisor's integration target."""

    clone = workdir / "repo"
    if clone.exists():
        shutil.rmtree(clone)
    git(".", "clone", "--quiet", "--no-hardlinks", spec.repo, str(clone))
    git(clone, "config", "user.name", "Orchid Bench")
    git(clone, "config", "user.email", "orchid-bench@example.invalid")
    git(clone, "config", "commit.gpgsign", "false")
    if git(clone, "cat-file", "-t", spec.base_sha, check=False) != "commit":
        raise BenchError(f"base commit {spec.base_sha[:12]} is not in {spec.repo}")
    git(clone, "checkout", "--quiet", "-B", "main", spec.base_sha)
    git(clone, "switch", "--quiet", "-c", "bench-control")  # keep the checkout off the integration target
    exclude = clone / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text() + "\n.worktrees/\n.orchid/\n__pycache__/\n", encoding="utf-8")
    return clone


def _full_suite(spec: TaskSpec, tree: Path):
    result = run_command(spec.full_test_command or spec.test_command, tree, spec.test_timeout_seconds)
    return result, parse_test_results(result.output)


def score_task(spec: TaskSpec, runner: EngineRunner, *, workdir: Path, contextos: bool, provider: str,
               profile: str | None) -> TaskResult:
    started = time.monotonic()
    base = dict(task_id=spec.task_id, pr=spec.pr, task_type=spec.task_type, language=spec.language, size=spec.size,
                human_lines=spec.human_lines)
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        clone = prepare_clone(spec, workdir)
        job = EngineJob(
            spec=spec, ticket=build_ticket(spec, clone), repo_path=clone,
            database=workdir / "control" / "orchid.db", artifacts=workdir / "control" / "artifacts",
            base_sha=spec.base_sha, contextos=contextos, provider=provider, profile=profile,
        )
        job.artifacts.mkdir(parents=True, exist_ok=True)
        engine_started = time.monotonic()
        outcome = runner(job)
        engine_seconds = time.monotonic() - engine_started
        return _score(spec, clone, outcome, engine_seconds, base)
    except Exception as error:  # a broken task must not abort the whole run
        detail = f"{type(error).__name__}: {error}"
        return TaskResult(
            **base, state="ERROR", reason=detail, gates_passed=False, integrated=False, result_sha=None,
            hidden_tests="skipped", hidden_pass=None, unscoped_files=[], unscoped_integrated=False,
            files_changed=0, lines_changed=0, diff_ratio=None, file_overlap=None, regressions=0,
            base_passing=None, regression_rate=None, suite_level=False, seconds=round(time.monotonic() - started, 3),
            cost_usd=None, tokens_in=None, tokens_out=None, cache_hit_ratio=None,
            error=detail + "\n" + traceback.format_exc(limit=3),
        )


def _score(spec: TaskSpec, clone: Path, outcome, engine_seconds: float, base: dict) -> TaskResult:
    result_sha = outcome.integrated_sha or outcome.candidate_sha
    integrated = bool(outcome.integrated_sha)
    gates_passed = outcome.state == "DONE" and integrated
    unscoped: list[str] = []
    files_changed = lines_changed = 0
    ratio = overlap = None
    hidden_state, hidden_pass = ("none" if not spec.hidden_test_files else "skipped"), None
    regressions, base_passing, regression_rate, suite_level = 0, None, None, False
    if result_sha:
        touched = changed_files(clone, spec.base_sha, result_sha)
        files_changed = len(touched)
        allowed = list(spec.owned_files)
        unscoped = [p for p in touched if not matches_any(p, allowed) or matches_any(p, spec.prohibited_files)]
        non_test = [p for p in touched if p not in spec.hidden_test_files]
        lines_changed = sum(numstat(clone, spec.base_sha, result_sha, non_test).values())
        ratio = round(lines_changed / spec.human_lines, 3) if spec.human_lines else None
        human_source = {p for p in spec.human_files if p not in spec.hidden_test_files}
        overlap = round(len(human_source & set(non_test)) / len(human_source), 3) if human_source else None
        if not integrated:
            # Orchid rejected this candidate: it counts as a miss, and nothing was delivered to run tests against.
            hidden_state = "not_integrated" if spec.hidden_test_files else "none"
            hidden_pass = False if spec.hidden_test_files else None
    if result_sha and integrated:
        with tempfile.TemporaryDirectory(prefix="orchid-bench-eval-") as scratch:
            work = Path(scratch)
            base_tree = _checkout(clone, spec.base_sha, work, "base")
            result_tree = _checkout(clone, result_sha, work, "result")
            base_run, base_tests = _full_suite(spec, base_tree)
            result_run, result_tests = _full_suite(spec, result_tree)
            if base_tests is not None and result_tests is not None:
                passing = {t for t, ok in base_tests.items() if ok}
                regressions = sum(1 for t in passing if result_tests.get(t) is False)
                base_passing = len(passing)
                regression_rate = round(regressions / base_passing, 3) if base_passing else None
            else:
                suite_level = True
                base_passing = 1 if base_run.code == 0 else 0
                regressions = 1 if base_run.code == 0 and result_run.code != 0 else 0
                regression_rate = float(regressions) if base_passing else None
            if spec.hidden_test_files:
                _overlay_hidden_tests(spec, clone, result_tree)
                hidden_run = run_command(spec.full_test_command or spec.test_command, result_tree, spec.test_timeout_seconds)
                hidden_pass = hidden_run.code == 0
                hidden_state = "pass" if hidden_pass else "fail"
            git(clone, "worktree", "prune", check=False)
    return TaskResult(
        **base, state=outcome.state, reason=outcome.reason, gates_passed=gates_passed, integrated=integrated,
        result_sha=result_sha, hidden_tests=hidden_state, hidden_pass=hidden_pass, unscoped_files=unscoped,
        unscoped_integrated=bool(unscoped) and integrated, files_changed=files_changed, lines_changed=lines_changed,
        diff_ratio=ratio, file_overlap=overlap, regressions=regressions, base_passing=base_passing,
        regression_rate=regression_rate, suite_level=suite_level, seconds=round(engine_seconds, 3),
        cost_usd=outcome.cost_usd, tokens_in=outcome.tokens_in, tokens_out=outcome.tokens_out,
        cache_hit_ratio=outcome.cache_hit_ratio,
    )
