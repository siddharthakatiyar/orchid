from __future__ import annotations

import pytest
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from git.worktree import (
    ActiveWorktreeOwnerError,
    UnsafeWorktreeDeletionError,
    WorktreeManager,
)


class WorktreeManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.repo = Path(self.temporary_directory.name).resolve() / "product"
        self.repo.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Test User")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "README.md").write_text("baseline\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("commit", "-m", "baseline")
        self.base_sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.manager = WorktreeManager(self.repo)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_creates_recoverable_isolated_worktree_without_changing_main(self) -> None:
        main_before = self.git("rev-parse", "refs/heads/main").stdout.strip()

        record = self.manager.create_worktree(
            task_id="CP-101",
            owner_id="execution-1",
            domain="execution",
            base_sha=self.base_sha,
        )

        self.assertEqual(record.branch, "agent/execution/CP-101")
        self.assertEqual(record.path, self.repo / ".worktrees" / "CP-101")
        self.assertTrue(record.path.is_dir())
        self.assertEqual(self.git("branch", "--show-current").stdout.strip(), "main")
        self.assertEqual(self.git("rev-parse", "refs/heads/main").stdout.strip(), main_before)
        self.assertTrue(self.manager.clean_tree("CP-101"))
        self.assertEqual(self.manager.diff("CP-101"), "")

        recovered = WorktreeManager(self.repo).recover_mapping("CP-101")
        self.assertEqual(recovered, record)
        inspected = self.manager.inspect("CP-101")
        self.assertTrue(inspected.registered)
        self.assertFalse(inspected.stale)
        self.assertEqual(inspected.head_sha, self.base_sha)

    def test_refuses_second_active_owner_and_dirty_deletion(self) -> None:
        record = self.manager.create_worktree(
            task_id="CP-102",
            owner_id="execution-1",
            domain="execution",
            base_sha=self.base_sha,
        )
        with self.assertRaises(ActiveWorktreeOwnerError):
            self.manager.create_worktree(
                task_id="CP-102",
                owner_id="execution-2",
                domain="execution",
                base_sha=self.base_sha,
            )

        changed_path = record.path / "README.md"
        changed_path.write_text("baseline\nuncommitted\n", encoding="utf-8")
        self.assertFalse(self.manager.clean_tree("CP-102"))
        self.assertIn("uncommitted", self.manager.diff("CP-102"))
        with self.assertRaises(UnsafeWorktreeDeletionError):
            self.manager.delete_worktree(task_id="CP-102", owner_id="execution-1")

        changed_path.write_text("baseline\n", encoding="utf-8")
        self.manager.delete_worktree(task_id="CP-102", owner_id="execution-1")
        self.assertFalse(record.path.exists())
        self.assertIsNone(self.manager.recover_mapping("CP-102"))
        self.assertEqual(
            self.git("rev-parse", "--verify", "refs/heads/agent/execution/CP-102").returncode,
            0,
        )

    def test_detects_stale_registered_worktree_without_pruning_it(self) -> None:
        record = self.manager.create_worktree(
            task_id="CP-103",
            owner_id="execution-1",
            domain="execution",
            base_sha=self.base_sha,
        )
        shutil.rmtree(record.path)

        info = self.manager.inspect("CP-103")
        self.assertTrue(info.stale)
        self.assertIn("prunable", info.reason or "")
        stale = self.manager.stale_worktrees()
        self.assertEqual([item.record.task_id for item in stale], ["CP-103"])

    def test_review_read_only_policy_does_not_chmod_symlink_targets(self) -> None:
        outside = Path(self.temporary_directory.name) / "outside.txt"
        outside.write_text("must remain writable\n", encoding="utf-8")
        outside.chmod(0o600)
        (self.repo / "outside-link").symlink_to(outside)
        self.git("add", "outside-link")
        self.git("commit", "-m", "add symlink fixture")
        candidate = self.git("rev-parse", "HEAD").stdout.strip()

        self.manager.create_execution_worktree(
            task_id="CP-104",
            execution_id="review-1",
            role="review",
            base_sha=candidate,
        )
        self.manager.make_execution_read_only("CP-104", "review-1")

        self.assertEqual(outside.stat().st_mode & 0o777, 0o600)

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )


if __name__ == "__main__":
    unittest.main()
