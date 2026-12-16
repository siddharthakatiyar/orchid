"""Validation for the complete frozen task contract used by the truth slice."""

from __future__ import annotations

import copy
import fnmatch
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from .worker import CONTRACT_VERSION, ContractValidationError, WORKER_OUTPUT_SCHEMA


_FULL_SHA = re.compile(r"^[0-9a-f]{40,64}$")
_SAFE_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_REQUIRED_FIELDS = {
    "contract_version",
    "task_id",
    "project_id",
    "repo_path",
    "default_branch",
    "base_sha",
    "risk",
    "objective",
    "requirements",
    "owned_files",
    "prohibited_files",
    "frozen_interfaces",
    "non_goals",
    "acceptance_criteria",
    "required_tests",
    "required_commit",
    "required_report",
}


def _non_empty_string(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError(f"task {name} must be a non-empty string")
    return value


def _non_empty_strings(name: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ContractValidationError(f"task {name} must be a non-empty list")
    return [_non_empty_string(f"{name} item", item) for item in value]


def _safe_relative_pattern(name: str, value: Any) -> str:
    pattern = _non_empty_string(name, value)
    path = PurePosixPath(pattern)
    if path.is_absolute() or ".." in path.parts or pattern.startswith("!") or "\\" in pattern:
        raise ContractValidationError(f"task {name} must be a safe repository-relative path or glob")
    if path.parts and path.parts[0] == ".git":
        raise ContractValidationError(f"task {name} cannot grant access to .git")
    return pattern


def path_matches(path: str, patterns: list[str] | tuple[str, ...]) -> bool:
    """Match a normalized repository path against the ticket's simple glob allowlists."""

    normalized = PurePosixPath(path).as_posix()
    return any(fnmatch.fnmatchcase(normalized, pattern) for pattern in patterns)


def validate_task_contract(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return a detached JSON-compatible task after validating all frozen fields."""

    if not isinstance(payload, Mapping):
        raise ContractValidationError("task contract must be a JSON object")
    missing = _REQUIRED_FIELDS - set(payload)
    if missing:
        raise ContractValidationError(f"task contract missing fields: {', '.join(sorted(missing))}")
    task = copy.deepcopy(dict(payload))
    if task["contract_version"] != CONTRACT_VERSION:
        raise ContractValidationError("unsupported task contract version")
    for name in ("task_id", "project_id", "default_branch", "objective"):
        _non_empty_string(name, task[name])
    if not _SAFE_TASK_ID.fullmatch(task["task_id"]) or ".." in task["task_id"]:
        raise ContractValidationError(
            "task task_id must be safe for the required branch and worktree names"
        )
    repo_path = Path(_non_empty_string("repo_path", task["repo_path"]))
    if not repo_path.is_absolute():
        raise ContractValidationError("task repo_path must be absolute")
    if not isinstance(task["base_sha"], str) or not _FULL_SHA.fullmatch(task["base_sha"]):
        raise ContractValidationError("task base_sha must be a full hexadecimal git object id")
    if task["risk"] not in {"ordinary", "high_risk"}:
        raise ContractValidationError("task risk must be ordinary or high_risk")
    for name in ("requirements", "non_goals", "acceptance_criteria"):
        _non_empty_strings(name, task[name])

    owned = [_safe_relative_pattern("owned_files item", item) for item in _non_empty_strings("owned_files", task["owned_files"])]
    prohibited = [
        _safe_relative_pattern("prohibited_files item", item)
        for item in _non_empty_strings("prohibited_files", task["prohibited_files"])
    ]
    if set(owned) & set(prohibited):
        raise ContractValidationError("owned_files and prohibited_files contain the same rule")
    for concrete in [item for item in (*owned, *prohibited) if not any(char in item for char in "*?[")]:
        if concrete in owned and path_matches(concrete, prohibited):
            raise ContractValidationError(f"owned path {concrete!r} is also prohibited")

    interfaces = task["frozen_interfaces"]
    if not isinstance(interfaces, list) or not interfaces:
        raise ContractValidationError("task frozen_interfaces must be a non-empty list")
    for interface in interfaces:
        if not isinstance(interface, Mapping):
            raise ContractValidationError("each frozen interface must be an object")
        _non_empty_string("frozen interface id", interface.get("interface_id"))
        _non_empty_string("frozen interface rule", interface.get("rule"))
        locations = _non_empty_strings("frozen interface locations", interface.get("locations"))
        for location in locations:
            _safe_relative_pattern("frozen interface location", location)

    tests = task["required_tests"]
    if not isinstance(tests, list) or not tests:
        raise ContractValidationError("task required_tests must be a non-empty list")
    test_ids: set[str] = set()
    for test in tests:
        if not isinstance(test, Mapping):
            raise ContractValidationError("each required test must be an object")
        test_id = _non_empty_string("required test id", test.get("test_id"))
        if test_id in test_ids:
            raise ContractValidationError(f"duplicate required test id {test_id!r}")
        test_ids.add(test_id)
        command = test.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(arg, str) and arg for arg in command):
            raise ContractValidationError("required test command must be a non-empty argv list")
        timeout = test.get("timeout_seconds")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ContractValidationError("required test timeout_seconds must be positive")
        if test.get("required") is not True:
            raise ContractValidationError("the truth slice accepts only required test entries")

    commit = task["required_commit"]
    if not isinstance(commit, Mapping):
        raise ContractValidationError("task required_commit must be an object")
    if not isinstance(commit.get("minimum_count"), int) or commit["minimum_count"] < 1:
        raise ContractValidationError("required_commit.minimum_count must be at least one")
    _non_empty_string("required commit message_subject", commit.get("message_subject"))
    trailers = commit.get("trailers")
    if not isinstance(trailers, Mapping) or not trailers:
        raise ContractValidationError("required_commit.trailers must be a non-empty object")
    for key, value in trailers.items():
        _non_empty_string("required commit trailer key", key)
        _non_empty_string("required commit trailer value", value)

    report = task["required_report"]
    if not isinstance(report, Mapping):
        raise ContractValidationError("task required_report must be an object")
    if report.get("schema") != WORKER_OUTPUT_SCHEMA:
        raise ContractValidationError("task required_report has an unsupported schema")
    _safe_relative_pattern("required report relative_path", report.get("relative_path"))
    return task


def submission_branch(repo: Mapping[str, Any]) -> str:
    """The branch a submitted task integrates into (and its pull request targets), from the ``repo`` block of an
    execution-api.v1 ``task_submission`` or a plan.v1 ``plan_submission``: ``default_branch``, else ``base_ref``.

    It belongs to the submission, not to the project: two checkouts of one remote share a project (its mirror, its
    policy) while each task keeps the branch it was submitted for. Submit and plan create refuse a ``default_branch``
    that differs from ``base_ref`` (``orchidctl.service._branch_errors``); a task stored before that rule keeps its
    ``default_branch``."""

    branch = repo.get("default_branch") or repo.get("base_ref")
    if not isinstance(branch, str) or not branch:
        raise ContractValidationError("submission repo names no base_ref or default_branch")
    return branch


def stored_task_branch(contract: Mapping[str, Any]) -> str | None:
    """The integration branch a stored task contract names: its submission's (``execution_api``), or a full ticket's
    own ``default_branch``. ``None`` when it names none (callers fall back to the project's ``default_branch``); a
    malformed stored contract is "no branch" here, never an exception."""

    submission = contract.get("execution_api")
    if isinstance(submission, Mapping) and isinstance(submission.get("repo"), Mapping):
        try:
            return submission_branch(submission["repo"])
        except ContractValidationError:
            return None
    branch = contract.get("default_branch")
    return branch if isinstance(branch, str) and branch else None


def validate_task_repository(task: Mapping[str, Any]) -> None:
    """Validate the pinned base and frozen locations against repository reality."""

    repo = Path(str(task["repo_path"])).resolve()
    if not repo.is_dir():
        raise ContractValidationError(f"task repository does not exist: {repo}")

    def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if check and result.returncode != 0:
            raise ContractValidationError(
                f"git {' '.join(args)} failed: {result.stderr.strip()}"
            )
        return result

    if git("rev-parse", "--is-bare-repository", check=False).stdout.strip() == "true":
        # A bare repository (a remote's mirror, which API and plan tasks work in) has no top level: it must be the
        # repository itself, not a directory inside one.
        if Path(git("rev-parse", "--absolute-git-dir").stdout.strip()).resolve() != repo:
            raise ContractValidationError("task repo_path must name the repository itself")
    else:
        top = git("rev-parse", "--show-toplevel").stdout.strip()
        if Path(top).resolve() != repo:
            raise ContractValidationError("task repo_path must name the repository top level")
    base_sha = str(task["base_sha"])
    default_ref = f"refs/heads/{task['default_branch']}"
    git("rev-parse", "--verify", f"{base_sha}^{{commit}}")
    git("rev-parse", "--verify", default_ref)
    if git("merge-base", "--is-ancestor", base_sha, default_ref, check=False).returncode != 0:
        raise ContractValidationError("task base_sha is not reachable from the default branch")
    for interface in task["frozen_interfaces"]:
        for location in interface["locations"]:
            if git("cat-file", "-e", f"{base_sha}:{location}", check=False).returncode != 0:
                raise ContractValidationError(
                    f"frozen interface location is not readable at base_sha: {location}"
                )
