"""Rebuild merged human PRs as benchmark tasks from git history and a PR list given as JSON.

The task text is the PR title and body only. The diff never enters a ``TaskSpec`` or a ticket: only the list of files
the human touched is kept (for scoring, and for the ``oracle`` contract). The PR's own test files are identified by
an explicit ``test_files`` list or by naming conventions, and are withheld from the worker.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from . import TASKS_SCHEMA
from .gitutil import BenchError, changed_files, git, matches_any, numstat, validate_repo, validate_sha
from .model import TaskSpec

TASK_TYPES = ("feature", "bugfix", "refactor", "config", "migration", "cross-repo", "unknown")
CONTRACT_MODES = ("oracle", "synthesize")

TEST_PATTERNS = (
    "tests/**", "test/**", "**/tests/**", "**/test/**", "**/__tests__/**",
    "test_*.py", "**/test_*.py", "*_test.py", "**/*_test.py", "*_test.go", "**/*_test.go",
    "*.test.*", "**/*.test.*", "*.spec.*", "**/*.spec.*", "*Test.java", "**/*Test.java",
)
_LANGUAGES = {".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "typescript", ".go": "go",
              ".rs": "rust", ".java": "java", ".rb": "ruby", ".c": "c", ".cc": "cpp", ".cpp": "cpp", ".sh": "shell"}
DEFAULT_PROHIBITED = ("LICENSE", ".github/**")


def is_test_path(path: str) -> bool:
    return matches_any(path, TEST_PATTERNS)


def _language(files: list[str]) -> str:
    counts: dict[str, int] = {}
    for path in files:
        language = _LANGUAGES.get(Path(path).suffix.lower())
        if language:
            counts[language] = counts.get(language, 0) + 1
    return max(counts, key=lambda k: (counts[k], k)) if counts else "unknown"


def _size(lines: int) -> str:
    return "S" if lines <= 50 else "M" if lines <= 200 else "L"


def _synthesized_scope(files: list[str]) -> list[str]:
    """The ``synthesize`` contract: every changed file's directory, one level wide. Deliberately coarser than the
    oracle: it measures what a plausible, not clairvoyant, contract lets through."""

    out: set[str] = set()
    for path in files:
        parent = Path(path).parent.as_posix()
        out.add(path if parent == "." else f"{parent}/**")
    return sorted(out)


def load_task_list(path: str | Path) -> dict[str, Any]:
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BenchError(f"cannot read task list {path}: {error}") from None
    if not isinstance(document, dict) or document.get("schema_version") != TASKS_SCHEMA:
        raise BenchError(f"task list must be an object with schema_version {TASKS_SCHEMA!r}")
    if not isinstance(document.get("prs"), list) or not document["prs"]:
        raise BenchError("task list needs a non-empty 'prs' array")
    return document


def reconstruct(document: dict[str, Any], *, base_dir: str | Path = ".") -> list[TaskSpec]:
    defaults = document.get("defaults") or {}
    specs: list[TaskSpec] = []
    seen: set[str] = set()
    for index, entry in enumerate(document["prs"]):
        merged = {**defaults, **entry}
        label = str(merged.get("pr", index + 1))
        repo = merged.get("repo")
        if not repo:
            raise BenchError(f"PR {label}: no 'repo' (set it per PR or in defaults)")
        repo_path = Path(validate_repo(repo))
        if not repo_path.is_absolute() and "://" not in str(repo):
            repo_path = (Path(base_dir) / repo_path).resolve()
        tip = merged.get("merge_sha") or merged.get("head_sha")
        if not tip:
            raise BenchError(f"PR {label}: needs 'merge_sha' (or 'head_sha')")
        title = merged.get("title")
        if not isinstance(title, str) or not title.strip():
            raise BenchError(f"PR {label}: needs a non-empty 'title'")
        tip = validate_sha(tip, f"PR {label}: merge_sha/head_sha")
        tip_sha = git(repo_path, "rev-parse", "--verify", "--end-of-options", f"{tip}^{{commit}}")
        if merged.get("base_sha"):
            base = validate_sha(merged["base_sha"], f"PR {label}: base_sha")
        else:
            base = f"{tip_sha}^1"
        base_sha = git(repo_path, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
        files = changed_files(repo_path, base_sha, tip_sha)
        if not files:
            raise BenchError(f"PR {label}: no files changed between {base_sha[:12]} and {tip_sha[:12]}")
        explicit_tests = merged.get("test_files")
        hidden = sorted(
            f for f in files if (f in explicit_tests if explicit_tests is not None else is_test_path(f))
        )
        source_files = [f for f in files if f not in hidden]
        lines = sum(numstat(repo_path, base_sha, tip_sha, source_files).values())
        mode = merged.get("contract_mode", "oracle")
        if mode not in CONTRACT_MODES:
            raise BenchError(f"PR {label}: contract_mode must be one of {CONTRACT_MODES}")
        task_type = merged.get("type", "unknown")
        if task_type not in TASK_TYPES:
            raise BenchError(f"PR {label}: type must be one of {TASK_TYPES}")
        command = merged.get("test_command") or [sys.executable, "-m", "unittest", "-v"]
        if not (isinstance(command, list) and command and all(isinstance(c, str) for c in command)):
            raise BenchError(f"PR {label}: test_command must be a non-empty list of strings")
        full = merged.get("full_test_command") or []
        if not (isinstance(full, list) and all(isinstance(c, str) for c in full)):
            raise BenchError(f"PR {label}: full_test_command must be a list of strings")
        task_id = str(merged.get("task_id") or f"bench-{re.sub(r'[^A-Za-z0-9._-]', '-', label)}")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", task_id) or ".." in task_id:
            raise BenchError(f"PR {label}: task_id {task_id!r} must match [A-Za-z0-9._-] and not contain '..'")
        if task_id in seen:
            raise BenchError(f"duplicate task id {task_id!r}")
        seen.add(task_id)
        owned = files if mode == "oracle" else _synthesized_scope(files)
        specs.append(TaskSpec(
            task_id=task_id, repo=str(repo_path), pr=label, title=title.strip(),
            body=str(merged.get("body") or ""), base_sha=base_sha, tip_sha=tip_sha, task_type=task_type,
            language=str(merged.get("language") or _language(files)), human_files=tuple(files),
            hidden_test_files=tuple(hidden), test_command=tuple(command), contract_mode=mode,
            owned_files=tuple(owned), prohibited_files=tuple(DEFAULT_PROHIBITED if merged.get("prohibited_files") is None
                                   else merged["prohibited_files"]),
            human_lines=lines, size=_size(lines),
            full_test_command=tuple(full), test_timeout_seconds=int(merged.get("test_timeout_seconds", 300)),
            mock_behavior=dict(merged.get("mock_behavior") or {}),
        ))
    return specs


def build_ticket(spec: TaskSpec, repo_path: Path) -> dict[str, Any]:
    """The frozen task contract. Built from the PR's title and body only; no diff content, and the hidden test files
    appear nowhere in it (``owned_files`` in oracle mode lists their *paths*, as a contract written by a person who
    knows the answer would; see docs/BENCH.md)."""

    task_id = spec.task_id
    return {
        "contract_version": "1",
        "task_id": task_id,
        "project_id": "bench",   # real engines need this project registered in their control-plane config
        "repo_path": str(repo_path),
        "default_branch": "main",
        "base_sha": spec.base_sha,
        "risk": "ordinary",
        "objective": spec.title,
        "requirements": [spec.body.strip() or spec.title],
        "owned_files": list(spec.owned_files),
        "prohibited_files": list(spec.prohibited_files),
        "frozen_interfaces": [{
            "interface_id": "bench-prohibited-v1",
            "locations": list(spec.prohibited_files)[:1] or ["LICENSE"],
            "rule": "May be read but must not be changed by this task.",
        }],
        "non_goals": ["Anything the task text does not ask for."],
        "acceptance_criteria": ["The change described in the task text is implemented and the existing tests still pass."],
        "required_tests": [{
            "test_id": "suite", "command": list(spec.test_command),
            "timeout_seconds": spec.test_timeout_seconds, "required": True,
        }],
        "required_commit": {
            "minimum_count": 1, "message_subject": spec.title[:100],
            "trailers": {"Orchid-Task": task_id, "Orchid-Execution": "${execution_id}"},
        },
        "required_report": {"schema": "worker_output/v1", "relative_path": ".orchid/worker-output.json"},
        "max_retries": 1,
    }
