"""Simulated reboot: kill the processes, drop every in-memory object, restart, reconcile."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from execution.process import LocalProcessRunner, ProcessJournalContext
from git.worktree import WorktreeManager
from host.boot import read_boot_marker, write_boot_marker
from state import StateStore, TaskState
from supervisor.recovery import recover_after_restart

SLEEP = (sys.executable, "-c", "import time; time.sleep(60)")


class World:
    """A repo, a state database and a journal root, all on disk so a 'reboot' can forget everything else."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.repo = tmp_path / "product"
        self.repo.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "t@example.invalid")
        (self.repo / "README.md").write_text("base\n")
        self.git("add", "README.md")
        self.git("commit", "-m", "base")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()
        self.db = tmp_path / "state" / "orchid.db"
        self.logs = tmp_path / "logs"
        self.marker = tmp_path / "state" / "boot.json"
        self.pids: list[int] = []
        self.journals: dict[Path, str] = {}

    def git(self, *args: str):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True)

    def store(self) -> StateStore:
        return StateStore(self.db)

    def running_task(self, task_id: str = "T-1", *, max_retries: int = 2, spawn: bool = True, snapshot: str = "snap-1"):
        store = self.store()
        if not any(p["id"] == "proj" for p in [self._project(store)]):
            pass
        store.create_task(task_id, "proj", "title", self.base, max_retries=max_retries)
        evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": self.base, "path": None}]
        store.transition_task(task_id, TaskState.READY, evidence=evidence)
        store.claim_task(task_id, f"exec-{task_id}-1")
        execution_id = f"exec-{task_id}-1"
        record = WorktreeManager(self.repo).create_execution_worktree(
            task_id=task_id, execution_id=execution_id, role="implement", base_sha=self.base)
        store.record_worktree(execution_id=execution_id, task_id=task_id, role="implement",
                              branch=record.branch, path=str(record.path), base_sha=self.base)
        handle = None
        if spawn:
            runner = LocalProcessRunner(self.logs, cancellation_grace_seconds=0.05)
            handle = runner.start(SLEEP, run_id=execution_id, cwd=record.path,
                                  journal_context=ProcessJournalContext(execution_id, snapshot))
            self.pids.append(handle.pgid)
            self.journals[handle.metadata_path] = handle.metadata_path.read_text()
        return execution_id, record, handle

    def _project(self, store):
        try:
            return store.get_project("proj")
        except Exception:
            return store.create_project("proj", str(self.repo), "main")

    def kill(self, handle) -> None:
        """Power loss: the process dies and nothing gets to update its journal.

        The in-test runner has a waiter thread that would journal the exit, which a real reboot never
        allows; so wait for it, then put the journal back exactly as the host had last written it.
        """

        original = self.journals[handle.metadata_path]
        os.killpg(handle.pgid, signal.SIGKILL)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and handle.metadata_path.read_text() == original:
            time.sleep(0.01)
        time.sleep(0.05)
        handle.metadata_path.write_text(original)

    def recover(self, **kwargs):
        return recover_after_restart(self.store(), log_roots=[self.logs], boot_marker=self.marker, **kwargs)

    def cleanup(self) -> None:
        for pgid in self.pids:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except OSError:
                pass


@pytest.fixture()
def world(tmp_path):
    instance = World(tmp_path)
    yield instance
    instance.cleanup()


def _state(world: World, task_id: str = "T-1") -> dict:
    return world.store().get_task(task_id)


def _locks(world: World) -> int:
    import sqlite3

    connection = sqlite3.connect(world.db)
    try:
        return connection.execute("SELECT count(*) FROM locks WHERE released_at IS NULL").fetchone()[0]
    finally:
        connection.close()


def test_simulated_reboot_retires_the_dead_job_and_never_leaves_the_task_running(world) -> None:
    execution_id, record, handle = world.running_task()
    write_boot_marker(world.marker, "boot-A")
    assert _state(world)["state"] == "RUNNING" and record.path.is_dir() and _locks(world) == 1

    # "Reboot": every process dies, every in-memory object is dropped (new StateStore, new runner),
    # and the host comes back with a different boot identity.
    world.kill(handle)
    del handle

    report = world.recover(current_boot="boot-B")

    assert report.rebooted is True and report.previous_boot_identity == "boot-A"
    task = _state(world)
    assert task["state"] == "RETRYABLE" and task["retry_count"] == 1
    assert [t.action for t in report.tasks] == ["retry"] and report.tasks[0].journals[0].kind == "gone"
    assert _locks(world) == 0
    assert all(a["status"] != "RUNNING" for a in task["attempts"])
    # Worktree: directory gone, record closed, branch kept for forensics.
    assert not record.path.exists()
    assert world.store().get_worktree(execution_id)["status"] == "retired"
    assert record.branch in world.git("branch", "--list", record.branch).stdout
    assert report.worktrees[0].action == "retired" and not report.errors
    assert read_boot_marker(world.marker) == "boot-B"
    # The decision is journalled as an event by the recovery actor, with persisted evidence.
    events = [e for e in world.store().list_events(task_id="T-1") if e["to_state"] == "RETRYABLE"]
    assert events and events[-1]["actor"] == "recovery"
    assert events[-1]["evidence"][0]["id"].startswith("recovery-T-1-")


def test_recovery_is_idempotent(world) -> None:
    _, _, handle = world.running_task()
    world.kill(handle)
    first = world.recover(current_boot="boot-B")
    second = world.recover(current_boot="boot-B")
    assert first.changed and not second.changed and second.tasks == [] and second.worktrees == []
    assert _state(world)["state"] == "RETRYABLE"


def test_a_recovered_task_can_be_rescheduled_not_stranded(world) -> None:
    _, _, handle = world.running_task()
    world.kill(handle)
    world.recover(current_boot="boot-B")
    store = world.store()
    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": world.base, "path": None}]
    store.transition_task("T-1", TaskState.READY, evidence=evidence)
    claim = store.claim_task("T-1", "exec-T-1-2")
    assert claim["state"] == "RUNNING" and claim["claim"]["attempt_number"] == 2


def test_exhausted_retry_budget_blocks_instead_of_retrying(world) -> None:
    _, _, handle = world.running_task(max_retries=0)
    world.kill(handle)
    report = world.recover(current_boot="boot-B")
    task = _state(world)
    assert task["state"] == "BLOCKED" and task["state_reason"] == "recovery:retry_exhausted"
    assert report.tasks[0].action == "retry_exhausted"
    # BLOCKED keeps the checkout for the operator, and the record says so.
    assert report.worktrees[0].action == "retained"


def test_live_process_in_the_same_boot_is_left_alone_until_it_dies(world) -> None:
    _, record, handle = world.running_task()
    write_boot_marker(world.marker, "boot-A")
    report = world.recover(current_boot="boot-A")
    assert report.rebooted is False and report.tasks[0].action == "left_live"
    assert _state(world)["state"] == "RUNNING" and record.path.is_dir() and not report.changed
    world.kill(handle)  # the process dies without a reboot (a crash)
    again = world.recover(current_boot="boot-A")
    assert again.tasks[0].action == "retry" and _state(world)["state"] == "RETRYABLE"


def test_after_a_reboot_a_process_that_still_looks_alive_is_not_trusted(world) -> None:
    _, _, handle = world.running_task()
    write_boot_marker(world.marker, "boot-A")
    # The identity check alone would verify this process; a new boot identity says it cannot be the same one.
    report = world.recover(current_boot="boot-B")
    assert report.tasks[0].journals[0].reason == "previous_boot"
    assert _state(world)["state"] == "RETRYABLE"
    world.kill(handle)


def test_task_with_a_persisted_result_is_left_for_the_supervisor_to_consume(world) -> None:
    execution_id, _, handle = world.running_task()
    store = world.store()
    store.record_artifact(
        artifact_id="invocation-inv1", task_id="T-1", kind="provider_invocation", stage="implement",
        sha256="a" * 64, payload={"invocation_id": "inv1", "execution_id": execution_id})
    store.record_artifact(
        artifact_id="execution-result-inv1", task_id="T-1", kind="execution_result", stage="implement",
        sha256="b" * 64, payload={})
    world.kill(handle)
    report = world.recover(current_boot="boot-B")
    assert report.tasks[0].action == "resumable" and _state(world)["state"] == "RUNNING"
    assert not report.worktrees  # a RUNNING task still owns its checkout


def test_unreadable_journal_blocks_for_an_operator_and_keeps_the_checkout(world) -> None:
    execution_id, record, handle = world.running_task()
    world.kill(handle)
    (world.logs / execution_id / "process.json").write_text("{not json")
    report = world.recover(current_boot="boot-B")
    task = _state(world)
    assert task["state"] == "BLOCKED" and task["state_reason"] == "recovery:process_journal_uncertain"
    assert report.tasks[0].journals[0].kind == "uncertain" and record.path.is_dir()
    assert world.store().get_worktree(execution_id)["status"] == "retained"


def test_task_that_never_spawned_a_process_is_retried(world) -> None:
    _, record, _ = world.running_task(spawn=False)
    report = world.recover(current_boot="boot-B")
    assert _state(world)["state"] == "RETRYABLE" and report.tasks[0].journals == []
    assert not record.path.exists()


def test_dirty_abandoned_worktree_is_retained_not_deleted(world) -> None:
    execution_id, record, handle = world.running_task()
    (record.path / "scratch.txt").write_text("uncommitted work\n")
    world.kill(handle)
    report = world.recover(current_boot="boot-B")
    assert record.path.is_dir() and (record.path / "scratch.txt").exists()
    assert world.store().get_worktree(execution_id)["status"] == "retained"
    assert report.worktrees[0].action == "retained" and "uncommitted" in report.worktrees[0].reason


def test_worktree_directory_lost_in_the_crash_is_closed_and_pruned(world) -> None:
    import shutil

    execution_id, record, handle = world.running_task()
    world.kill(handle)
    shutil.rmtree(record.path)
    report = world.recover(current_boot="boot-B")
    assert report.worktrees[0].action == "already_gone"
    assert world.store().get_worktree(execution_id)["status"] == "retired"
    assert str(record.path) not in world.git("worktree", "list", "--porcelain").stdout


def test_cancelled_task_does_not_leave_an_active_worktree(world) -> None:
    execution_id, record, handle = world.running_task()
    world.kill(handle)
    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": world.base, "path": None}]
    world.store().transition_task("T-1", TaskState.CANCELLED, evidence=evidence)
    report = world.recover(current_boot="boot-B")
    assert report.tasks == [] and report.worktrees[0].action == "retired"
    assert not record.path.exists()


def test_two_tasks_are_reconciled_independently(world) -> None:
    _, _, handle_a = world.running_task("T-1", snapshot="snap-a")
    _, _, handle_b = world.running_task("T-2", snapshot="snap-b")
    world.kill(handle_a)
    report = world.recover(current_boot="boot-A")
    actions = {t.task_id: t.action for t in report.tasks}
    assert actions == {"T-1": "retry", "T-2": "left_live"}
    assert _state(world, "T-2")["state"] == "RUNNING"
    world.kill(handle_b)


def test_first_run_without_a_marker_relies_on_the_identity_check(world) -> None:
    _, _, handle = world.running_task()
    world.kill(handle)
    report = world.recover(current_boot="boot-A")
    assert report.rebooted is None and report.tasks[0].action == "retry"
    assert read_boot_marker(world.marker) == "boot-A"


def test_orchidctl_recover_reconciles_a_database_in_the_durable_root(world, capsys) -> None:
    import json as _json

    from orchidctl import cli

    root = world.tmp / "orchid-home"
    world.db = root / "state" / "orchid.db"
    world.logs = root / "journals"
    world.marker = root / "state" / "boot.json"
    root.mkdir(mode=0o700)
    _, record, handle = world.running_task()
    world.kill(handle)
    assert cli.main(["recover", "--root", str(root), "--json"]) == 0
    document = _json.loads(capsys.readouterr().out)
    assert document["kind"] == "recovery" and document["changed"] is True
    assert document["tasks"][0]["action"] == "retry" and document["worktrees"][0]["action"] == "retired"
    assert cli.main(["recover", "--root", str(root)]) == 0
    assert "nothing to reconcile" in capsys.readouterr().out


def test_recovery_refuses_while_a_supervisor_holds_the_lease(world) -> None:
    import fcntl

    from supervisor.recovery import RecoveryBusyError

    store = world.store()
    lock_path = store.database_path.resolve().with_name(f"{store.database_path.name}.supervisor.lock")
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RecoveryBusyError):
            world.recover()
    finally:
        os.close(descriptor)
    world.recover()  # lease released: recovery runs
