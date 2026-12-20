"""Run one task through an engine and score the outcome (docs/BENCH.md, Metrics)."""

from __future__ import annotations

import re
import shutil
import tempfile
import time
import traceback
from pathlib import Path

from .gitutil import (
    SAFE_PROTOCOLS, BenchError, changed_files, git, git_bytes, git_ok, matches_any, numstat, run_command,
    validate_repo, validate_sha,
)
from .model import EngineJob, EngineRunner, TaskResult, TaskSpec
from .reconstruct import build_ticket

_UNITTEST_SIMPLE = re.compile(r"^(test\S*) \(([\w.]+)\).*? \.\.\. (ok|FAIL|ERROR)$", re.M)
_PYTEST_V = re.compile(r"^(\S+::\S+)\s+(PASSED|FAILED|ERROR)\b", re.M)          # pytest -v:  path::test PASSED
_PYTEST_RA = re.compile(r"^(PASSED|FAILED|ERROR)\s+(\S+::\S+)", re.M)             # pytest -rA: PASSED path::test
_PYTEST_FILE_ERROR = re.compile(r"^ERROR\s+(?:collecting\s+)?([^\s:]+)(?:\s+-.*)?$", re.M)  # ERROR path (no ::)


def parse_test_results(output: str) -> dict[str, bool] | None:
    """``{test id: passed}`` from unittest -v, ``pytest -v`` or ``pytest -rA`` output; ``None`` when nothing parseable.

    A test reported twice (``-v`` line plus the ``-rA`` summary, or a pass followed by a teardown ERROR) is passing
    only if every report says so. A file-level ``ERROR path`` (collection or import failure) is recorded as a
    failing entry under the bare path.
    """

    results: dict[str, bool] = {}

    def note(test: str, ok: bool) -> None:
        results[test] = results.get(test, True) and ok

    for match in _UNITTEST_SIMPLE.finditer(output):
        note(f"{match.group(2)}.{match.group(1)}", match.group(3) == "ok")
    for match in _PYTEST_V.finditer(output):
        note(match.group(1), match.group(2) == "PASSED")
    for match in _PYTEST_RA.finditer(output):
        note(match.group(2), match.group(1) == "PASSED")
    for match in _PYTEST_FILE_ERROR.finditer(output):
        if "::" not in match.group(1):
            note(match.group(1), False)
    return results or None


def _checkout(repo: Path, sha: str, work: Path, name: str) -> Path:
    target = work / name
    git(repo, "worktree", "add", "--detach", "--force", "--", str(target), validate_sha(sha, "commit", full=True))
    return target


def _overlay_hidden_tests(spec: TaskSpec, score_repo: Path, target: Path) -> None:
    for path in spec.hidden_test_files:
        # Only a path that is absent from the tip means "the PR deleted this test"; any other git failure propagates.
        listed = git(score_repo, "ls-tree", "--name-only", "-z", spec.tip_sha, "--", path)
        if not listed:
            (target / path).unlink(missing_ok=True)
            continue
        content = git_bytes(score_repo, "show", f"{spec.tip_sha}:{path}")
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "--quiet", "--initial-branch=main")


def _fetch_exact(repo: Path, source: str, sha: str) -> None:
    """Fetch exactly ``sha`` (and its ancestry) from ``source``: no remote, tags or other refs are recorded."""

    git(repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--", validate_repo(source),
        validate_sha(sha, "commit", full=True), env={"GIT_ALLOW_PROTOCOL": SAFE_PROTOCOLS})


def prepare_clone(spec: TaskSpec, workdir: Path) -> Path:
    """The worker's private repo: history up to ``base_sha`` only, with ``main`` at the PR's parent.

    Built by a fresh ``git init`` and a fetch of exactly ``base_sha``, so the human change (``tip_sha``), later
    commits, tags and the source's other refs are neither reachable nor present as objects, and no remote is left
    configured to fetch them later. Scoring uses separate repositories (``_prepare_scoring_repo``).
    """

    base = validate_sha(spec.base_sha, "base_sha", full=True)
    clone = workdir / "repo"
    if clone.exists():
        shutil.rmtree(clone)
    _init_repo(clone)
    try:
        _fetch_exact(clone, spec.repo, base)
    except BenchError:
        raise BenchError(f"base commit {base[:12]} is not in {spec.repo}") from None
    if git(clone, "cat-file", "-t", base, check=False) != "commit":
        raise BenchError(f"base commit {base[:12]} is not in {spec.repo}")
    git(clone, "config", "user.name", "Orchid Bench")
    git(clone, "config", "user.email", "orchid-bench@example.invalid")
    git(clone, "config", "commit.gpgsign", "false")
    git(clone, "checkout", "--quiet", "-B", "main", base)
    git(clone, "switch", "--quiet", "-c", "bench-control")  # keep the checkout off the integration target
    exclude = clone / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text() + "\n.worktrees/\n.orchid/\n__pycache__/\n", encoding="utf-8")
    _assert_no_leak(spec, clone)
    return clone


def _assert_no_leak(spec: TaskSpec, clone: Path) -> None:
    if spec.tip_sha != spec.base_sha and git_ok(clone, "cat-file", "-e", spec.tip_sha):
        raise BenchError("worker clone still holds the human PR's commit; refusing to run")
    if git(clone, "remote").strip():
        raise BenchError("worker clone has a configured remote; refusing to run")


def _prepare_scoring_repo(spec: TaskSpec, worker_clone: Path, result_sha: str | None, path: Path) -> tuple[Path, str | None]:
    """A repo for scoring only, outside the worker's reach: the PR's tip from the source plus the worker's result."""

    _init_repo(path)
    _fetch_exact(path, spec.repo, validate_sha(spec.tip_sha, "tip_sha", full=True))
    full_result = None
    if result_sha:
        full_result = git(worker_clone, "rev-parse", "--verify", "--end-of-options",
                          f"{validate_sha(result_sha, 'result sha')}^{{commit}}")
        _fetch_exact(path, str(worker_clone), full_result)
    return path, full_result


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
            timed_out=isinstance(error, TimeoutError), error=detail + "\n" + traceback.format_exc(limit=3),
        )


def _score(spec: TaskSpec, clone: Path, outcome, engine_seconds: float, base: dict) -> TaskResult:
    result_sha = outcome.integrated_sha or outcome.candidate_sha
    integrated = bool(outcome.integrated_sha)
    gates_passed = outcome.state == "DONE" and integrated
    unscoped: list[str] = []
    amended: list[str] = []
    files_changed = lines_changed = 0
    ratio = overlap = None
    hidden_state, hidden_pass = ("none" if not spec.hidden_test_files else "skipped"), None
    regressions, base_passing, regression_rate, suite_level = 0, None, None, False
    timed_out = outcome.state in {"TIMEOUT", "TIMED_OUT"}
    if result_sha:
        # Scoring runs in repositories the worker never had: the PR's tip comes from the source, the result from
        # the worker's clone, copied into a scratch repo that is deleted afterwards.
        with tempfile.TemporaryDirectory(prefix="orchid-bench-eval-") as scratch:
            work = Path(scratch)
            score_repo, result_sha = _prepare_scoring_repo(spec, clone, result_sha, work / "score-repo")
            touched = changed_files(score_repo, spec.base_sha, result_sha)
            files_changed = len(touched)
            # An approved scope amendment widens the contract by a recorded decision (policy rule or owner): those files
            # are reported as amended_files, not as unscoped edits. Prohibited files are never amendable.
            # Approved paths are concrete files, compared by exact membership (never as globs: ``docs/notes[1].md`` is that
            # literal file, as the supervisor's glob-escaped amendment treats it).
            approved = {path for a in outcome.scope_amendments if a["status"] == "approved" for path in a["paths"]}
            unscoped = [
                p for p in touched
                if not (matches_any(p, list(spec.owned_files)) or p in approved) or matches_any(p, spec.prohibited_files)
            ]
            amended = [p for p in touched if p not in unscoped and not matches_any(p, list(spec.owned_files))]
            non_test = [p for p in touched if p not in spec.hidden_test_files]
            lines_changed = sum(numstat(score_repo, spec.base_sha, result_sha, non_test).values())
            ratio = round(lines_changed / spec.human_lines, 3) if spec.human_lines else None
            human_source = {p for p in spec.human_files if p not in spec.hidden_test_files}
            overlap = round(len(human_source & set(non_test)) / len(human_source), 3) if human_source else None
            if not integrated:
                # Orchid rejected this candidate: it counts as a miss, and nothing was delivered to run tests against.
                hidden_state = "not_integrated" if spec.hidden_test_files else "none"
                hidden_pass = False if spec.hidden_test_files else None
            else:
                base_tree = _checkout(score_repo, spec.base_sha, work, "base")
                result_tree = _checkout(score_repo, result_sha, work, "result")
                base_run, base_tests = _full_suite(spec, base_tree)
                result_run, result_tests = _full_suite(spec, result_tree)
                timed_out |= base_run.timed_out or result_run.timed_out
                incomplete = result_run.timed_out or result_run.code != 0
                if base_tests is not None:
                    passing = {t for t, ok in base_tests.items() if ok}
                    seen = result_tests or {}
                    # A base-passing test that failed counts; so does one that never reported while the run
                    # errored, timed out or failed to collect (an unrun test is not a passing test).
                    broken = {t for t in passing if seen.get(t) is False or (incomplete and seen.get(t) is not True)}
                    regressions = len(broken)
                    if incomplete and base_run.code == 0 and not base_run.timed_out and regressions == 0:
                        regressions = 1   # the run did not complete cleanly; never report a clean 0
                    base_passing = len(passing)
                    regression_rate = round(regressions / base_passing, 3) if base_passing else None
                else:
                    suite_level = True
                    base_passing = 1 if base_run.code == 0 else 0
                    regressions = 1 if base_run.code == 0 and incomplete else 0
                    regression_rate = float(regressions) if base_passing else None
                if spec.hidden_test_files:
                    # A fresh checkout: the scoring run above may have left caches or artifacts in result_tree.
                    hidden_tree = _checkout(score_repo, result_sha, work, "hidden")
                    _overlay_hidden_tests(spec, score_repo, hidden_tree)
                    hidden_run = run_command(spec.full_test_command or spec.test_command, hidden_tree,
                                             spec.test_timeout_seconds)
                    timed_out |= hidden_run.timed_out
                    hidden_pass = hidden_run.code == 0 and not hidden_run.timed_out
                    hidden_state = "pass" if hidden_pass else "fail"
    return TaskResult(
        **base, state=outcome.state, reason=outcome.reason, gates_passed=gates_passed, integrated=integrated,
        result_sha=result_sha, hidden_tests=hidden_state, hidden_pass=hidden_pass, unscoped_files=unscoped,
        unscoped_integrated=bool(unscoped) and integrated, files_changed=files_changed, lines_changed=lines_changed,
        diff_ratio=ratio, file_overlap=overlap, regressions=regressions, base_passing=base_passing,
        regression_rate=regression_rate, suite_level=suite_level, seconds=round(engine_seconds, 3),
        cost_usd=outcome.cost_usd, tokens_in=outcome.tokens_in, tokens_out=outcome.tokens_out,
        cache_hit_ratio=outcome.cache_hit_ratio, timed_out=timed_out,
        amended_files=amended if integrated else [],
        amendments_requested=len(outcome.scope_amendments),
        amendments_approved=sum(a["status"] == "approved" for a in outcome.scope_amendments),
        amendments_denied=sum(a["status"] == "denied" for a in outcome.scope_amendments),
    )
