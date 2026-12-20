"""Serialized rebase, exact-SHA test, and fast-forward integration."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any, Mapping

from contracts import CancellationToken
from execution.process import LocalProcessRunner, ProcessState
from git.worktree import WorktreeManager, WorktreeRecord
from state import StateStore

from .verification import DeterministicVerifier


class DeterministicIntegrator:
    def __init__(
        self,
        store: StateStore,
        worktrees: WorktreeManager,
        runner: LocalProcessRunner,
        verifier: DeterministicVerifier,
        *,
        git_timeout_seconds: float = 60,
    ) -> None:
        self.store = store
        self.worktrees = worktrees
        self.runner = runner
        self.verifier = verifier
        self.git_timeout_seconds = git_timeout_seconds
        self.exact_candidate = False

    def integrate(
        self,
        task: Mapping[str, Any],
        *,
        candidate_sha: str,
        execution_id: str,
        expected_default_sha: str,
        cancellation: CancellationToken,
    ) -> dict[str, Any]:
        task_id = str(task["task_id"])
        prior = self.store.get_integration_result(task_id)
        if prior is not None and prior["candidate_sha"] == candidate_sha:
            return prior
        if self._cancelled(task_id, cancellation):
            return self._record(
                task,
                candidate_sha,
                expected_default_sha,
                None,
                "cancelled",
                False,
                False,
                False,
                {},
            )
        self.store.acquire_integration_lock(task_id, execution_id)
        try:
            record = self.prepare_worktree(task_id, execution_id, candidate_sha)
            current_default = self._git(
                self.worktrees.repo_path,
                "rev-parse",
                f"refs/heads/{task['default_branch']}",
            ).strip()
            integrated_sha = self._git(record.path, "rev-parse", "HEAD").strip()
            rebase_status = "exact_candidate" if self.exact_candidate else "recovered"
            if current_default == expected_default_sha and integrated_sha == candidate_sha and not self.exact_candidate:
                handle = self.runner.start(
                    ("git", "rebase", expected_default_sha),
                    cwd=record.path,
                    timeout_seconds=self.git_timeout_seconds,
                )
                while True:
                    rebase = self.runner.poll(handle)
                    if rebase is not None:
                        break
                    if cancellation.cancelled:
                        rebase = self.runner.cancel(handle)
                        break
                    time.sleep(0.01)
                if rebase.state is not ProcessState.SUCCEEDED:
                    return self._record(
                        task,
                        candidate_sha,
                        expected_default_sha,
                        None,
                        rebase.state.value,
                        False,
                        False,
                        False,
                        {"stderr_path": str(rebase.stderr_path)},
                    )
                rebase_status = "succeeded"
                integrated_sha = self._git(record.path, "rev-parse", "HEAD").strip()
            elif current_default != expected_default_sha and current_default != integrated_sha:
                return self._record(
                    task,
                    candidate_sha,
                    expected_default_sha,
                    None,
                    "default_moved",
                    False,
                    False,
                    False,
                    {"observed_default_sha": current_default},
                )

            if self.exact_candidate and integrated_sha != candidate_sha:
                return self._record(task, candidate_sha, expected_default_sha, None,
                    "candidate_changed", False, False, False, {})

            tests = self.verifier.run_required_tests(
                task,
                stage="integration",
                candidate_sha=integrated_sha,
                worktree=record.path,
                cancellation=cancellation,
            )
            tests_passed = bool(tests) and all(test["status"] == "succeeded" for test in tests)
            if not tests_passed:
                return self._record(
                    task,
                    candidate_sha,
                    expected_default_sha,
                    integrated_sha,
                    rebase_status,
                    False,
                    False,
                    False,
                    {"test_result_ids": [test["id"] for test in tests]},
                )
            if self._cancelled(task_id, cancellation):
                return self._record(
                    task,
                    candidate_sha,
                    expected_default_sha,
                    integrated_sha,
                    "cancelled",
                    True,
                    False,
                    False,
                    {"test_result_ids": [test["id"] for test in tests]},
                )

            current_default = self._git(
                self.worktrees.repo_path,
                "rev-parse",
                f"refs/heads/{task['default_branch']}",
            ).strip()
            fast_forwarded = current_default == integrated_sha
            if not fast_forwarded:
                if current_default != expected_default_sha:
                    return self._record(
                        task,
                        candidate_sha,
                        expected_default_sha,
                        integrated_sha,
                        "default_moved",
                        True,
                        False,
                        False,
                        {"observed_default_sha": current_default},
                    )
                if self._git_status(
                    self.worktrees.repo_path,
                    "merge-base",
                    "--is-ancestor",
                    current_default,
                    integrated_sha,
                ) != 0:
                    return self._record(
                        task,
                        candidate_sha,
                        expected_default_sha,
                        integrated_sha,
                        "not_fast_forward",
                        True,
                        False,
                        False,
                        {},
                    )
                # A bare repository (a remote's mirror, where API and plan tasks integrate) has no checkout to merge
                # into, although its HEAD may still name the branch (``init.defaultBranch``) and ``git status`` there
                # exits 128: it always takes the compare-and-swap ``update-ref`` path below.
                bare = self._git(
                    self.worktrees.repo_path, "rev-parse", "--is-bare-repository"
                ).strip() == "true"
                active_branch = "" if bare else self._git(
                    self.worktrees.repo_path, "branch", "--show-current"
                ).strip()
                if active_branch == task["default_branch"]:
                    tracked_status = self._git(
                        self.worktrees.repo_path,
                        "status",
                        "--porcelain=v1",
                        "--untracked-files=no",
                    )
                    if tracked_status.strip():
                        return self._record(
                            task,
                            candidate_sha,
                            expected_default_sha,
                            integrated_sha,
                            "default_worktree_dirty",
                            True,
                            False,
                            False,
                            {},
                        )
                    if self._cancelled(task_id, cancellation):
                        return self._record(
                            task, candidate_sha, expected_default_sha, integrated_sha, "cancelled",
                            True, False, False, {"test_result_ids": [test["id"] for test in tests]},
                        )
                    merge = self.runner.start(
                        ("git", "merge", "--ff-only", integrated_sha),
                        cwd=self.worktrees.repo_path,
                        timeout_seconds=self.git_timeout_seconds,
                    )
                    while True:
                        merge_result = self.runner.poll(merge)
                        if merge_result is not None:
                            break
                        if self._cancelled(task_id, cancellation):
                            merge_result = self.runner.cancel(merge)
                            break
                        time.sleep(0.01)
                    fast_forwarded = merge_result.state is ProcessState.SUCCEEDED
                else:
                    if self._cancelled(task_id, cancellation):
                        return self._record(
                            task,
                            candidate_sha,
                            expected_default_sha,
                            integrated_sha,
                            "cancelled",
                            True,
                            False,
                            False,
                            {"test_result_ids": [test["id"] for test in tests]},
                        )
                    update = subprocess.run(
                        [
                            "git",
                            "-C",
                            str(self.worktrees.repo_path),
                            "update-ref",
                            f"refs/heads/{task['default_branch']}",
                            integrated_sha,
                            expected_default_sha,
                        ],
                        check=False,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    fast_forwarded = update.returncode == 0
            final_default = self._git(
                self.worktrees.repo_path,
                "rev-parse",
                f"refs/heads/{task['default_branch']}",
            ).strip()
            verified = fast_forwarded and final_default == integrated_sha
            return self._record(
                task,
                candidate_sha,
                expected_default_sha,
                integrated_sha,
                rebase_status,
                True,
                fast_forwarded,
                verified,
                {"test_result_ids": [test["id"] for test in tests]},
            )
        finally:
            self.store.release_integration_lock(task_id, execution_id)

    def prepare_worktree(self, task_id: str, execution_id: str, candidate_sha: str) -> WorktreeRecord:
        record = self.worktrees.create_execution_worktree(
            task_id=task_id,
            execution_id=execution_id,
            role="integration",
            base_sha=candidate_sha,
        )
        self.store.record_worktree(
            execution_id=execution_id,
            task_id=task_id,
            role="integration",
            branch=record.branch,
            path=str(record.path),
            base_sha=record.base_sha,
        )
        return record

    def _record(
        self,
        task: Mapping[str, Any],
        candidate_sha: str,
        previous_default_sha: str,
        integrated_sha: str | None,
        rebase_status: str,
        tests_passed: bool,
        fast_forwarded: bool,
        default_head_verified: bool,
        details: Mapping[str, Any],
    ) -> dict[str, Any]:
        return self.store.record_integration_result(
            {
                "id": f"integration-{task['task_id']}-{candidate_sha[:12]}",
                "task_id": task["task_id"],
                "candidate_sha": candidate_sha,
                "previous_default_sha": previous_default_sha,
                "integrated_sha": integrated_sha,
                "rebase_status": rebase_status,
                "tests_passed": tests_passed,
                "fast_forwarded": fast_forwarded,
                "default_head_verified": default_head_verified,
                "details": dict(details),
            }
        )

    def _cancelled(self, task_id: str, cancellation: CancellationToken) -> bool:
        if cancellation.cancelled or self.store.cancel_pending(task_id) or self.store.is_task_paused(task_id):
            return True
        if self.store.get_control_mode()["mode"] != "RUNNING":
            return True
        return self.store.get_task(task_id)["state"] != "INTEGRATION"

    @staticmethod
    def _git(repo: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"git {' '.join(args)} failed ({result.returncode}): {result.stderr.strip()}"
            )
        return result.stdout

    @staticmethod
    def _git_status(repo: Path, *args: str) -> int:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
