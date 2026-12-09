"""Deterministic reconciliation after a reboot or crash.

Orchid's durable state can say "this task is RUNNING and this process is alive" long after both
stopped being true. ``recover_after_restart`` reads that state back, asks the process-journal
reconciler (``reconcile_process_journal``; the ``ps``-based twin on macOS) what is really alive, and moves
every task and worktree to a state that is true. It never guesses and never redispatches:

* a RUNNING task with a **verified live** job is left alone (the supervisor may adopt it);
* with a job that is **gone** (dead pid, identity mismatch, finished, or recorded by a previous boot)
  and no persisted result it goes to RETRYABLE, or BLOCKED once its retry budget is spent;
* with a gone job **and a persisted result** it is left RUNNING on purpose: the supervisor's own restart
  path consumes that result without spending a retry (reported as ``resumable``);
* with a journal it cannot interpret (**uncertain**) it goes to BLOCKED for an operator; BLOCKED -> READY
  is legal, so nothing is stranded;
* an ``active`` worktree no running attempt owns is removed (clean) or retained and reported (dirty,
  unmanaged, or belonging to a BLOCKED/ESCALATED task), and its record is closed.

The boot marker (``host.boot``) tells the pass whether the host rebooted: after a reboot nothing a previous
boot journalled as running can be alive, even if a pid happens to match. Linux managed (systemd) jobs keep
their own boot-id identity check in ``execution.process.managed``; this module does not replace it.

Running it twice changes nothing the second time.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from execution.process import ProcessExecutionError, ProcessRecoveryState, reconcile_process_journal
from git.worktree import WorktreeError, WorktreeManager
from host.boot import boot_identity, read_boot_marker, write_boot_marker
from state import StateStore, StateStoreError, TaskState

from .remote_runs import RemoteRunProber, confirm_remote_runs_stopped, unresolved_remote_runs
from .scope_binding import candidate_problem

ACTOR = "recovery"
DEAD_REASON = "process_dead_or_identity_mismatch"
# Task states that own a live checkout: its worktree is not dangling.
_OWNING_STATES = frozenset({"RUNNING", "SELF_TEST", "REVIEW", "INTEGRATION"})
# Task states where a checkout is kept for an operator instead of being removed.
_RETAINING_STATES = frozenset({"BLOCKED", "ESCALATED"})

JournalKind = str  # "live" | "gone" | "finished" | "uncertain"


@dataclass
class JournalFinding:
    path: str
    kind: JournalKind
    reason: str


@dataclass
class TaskFinding:
    task_id: str
    action: str  # left_live | resumable | retry | blocked | retry_exhausted | scope_amendment_closed
    from_state: str
    to_state: str
    reason: str
    journals: list[JournalFinding] = field(default_factory=list)


@dataclass
class WorktreeFinding:
    execution_id: str
    task_id: str
    path: str
    action: str  # retired | retained | already_gone | kept
    reason: str


@dataclass
class RecoveryReport:
    boot_identity: str
    previous_boot_identity: str | None
    rebooted: bool | None
    tasks: list[TaskFinding] = field(default_factory=list)
    worktrees: list[WorktreeFinding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return any(
            item.to_state != item.from_state or item.action == "scope_amendment_closed" for item in self.tasks
        ) or any(
            item.action in {"retired", "retained", "already_gone"} for item in self.worktrees
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": "recovery",
            "boot_identity": self.boot_identity,
            "previous_boot_identity": self.previous_boot_identity,
            "rebooted": self.rebooted,
            "changed": self.changed,
            "tasks": [
                {**{k: v for k, v in vars(item).items() if k != "journals"},
                 "journals": [vars(journal) for journal in item.journals]}
                for item in self.tasks
            ],
            "worktrees": [vars(item) for item in self.worktrees],
            "errors": list(self.errors),
        }


def _execution_ids(store: StateStore, task_id: str) -> tuple[list[str], list[str]]:
    """(identifiers a process journal may be filed under, invocation ids) for one task."""

    ids: list[str] = []
    invocations: list[str] = []
    for row in store.list_worktrees(task_id):
        ids.append(row["execution_id"])
    for execution in store.list_executions(task_id):
        ids.append(execution["id"])
        if execution.get("external_id"):
            ids.append(execution["external_id"])
    for artifact in store.list_artifacts(task_id):
        if artifact["kind"] == "provider_invocation":
            payload = artifact["payload"]
            for key in ("invocation_id", "execution_id"):
                if isinstance(payload.get(key), str):
                    ids.append(payload[key])
            if isinstance(payload.get("invocation_id"), str):
                invocations.append(payload["invocation_id"])
    return list(dict.fromkeys(ids)), list(dict.fromkeys(invocations))


def _journal_paths(log_roots: Iterable[Path], ids: Iterable[str]) -> list[Path]:
    found: list[Path] = []
    for root in log_roots:
        for identifier in ids:
            candidate = Path(root) / identifier / "process.json"
            if candidate.is_file() and candidate not in found:
                found.append(candidate)
    return found


def _classify(path: Path, *, rebooted: bool, policy: str) -> JournalFinding:
    try:
        recovered = reconcile_process_journal(path, policy=policy)
    except ProcessExecutionError as error:
        return JournalFinding(str(path), "uncertain", f"process_journal_unreadable:{error}")
    state = recovered.state
    if state is ProcessRecoveryState.TERMINAL_RECORDED:
        return JournalFinding(str(path), "finished", recovered.reason_code)
    if state is ProcessRecoveryState.TERMINATED:
        return JournalFinding(str(path), "gone", recovered.reason_code)
    if state is ProcessRecoveryState.RUNNING_VERIFIED:
        if rebooted:  # a previous boot's job cannot be alive; a matching pid is a coincidence
            return JournalFinding(str(path), "gone", "previous_boot")
        return JournalFinding(str(path), "live", recovered.reason_code)
    if recovered.reason_code == DEAD_REASON:
        return JournalFinding(str(path), "gone", "previous_boot" if rebooted else recovered.reason_code)
    return JournalFinding(str(path), "uncertain", recovered.reason_code)


def _has_persisted_result(store: StateStore, task_id: str, invocations: Sequence[str]) -> bool:
    return any(store.get_artifact(f"execution-result-{invocation}") is not None for invocation in invocations)


def _evidence(store: StateStore, task_id: str, finding: TaskFinding, base_sha: str) -> dict[str, Any]:
    """Persist what recovery saw as an artifact and return it as transition evidence."""

    document = json.dumps(
        {"task_id": task_id, "action": finding.action, "reason": finding.reason,
         "journals": [vars(journal) for journal in finding.journals]},
        sort_keys=True,
    ).encode()
    digest = hashlib.sha256(document).hexdigest()
    artifact_id = f"recovery-{task_id}-{digest[:16]}"
    store.record_artifact(
        artifact_id=artifact_id, task_id=task_id, kind="recovery_report", stage="recovery",
        sha256=digest, payload=json.loads(document),
    )
    return {"kind": "execution_result", "id": artifact_id, "sha256": digest, "git_sha": None, "path": None}


def _reconcile_running_task(
    store: StateStore, task: dict[str, Any], log_roots: Sequence[Path], *, rebooted: bool, policy: str,
    remote_run_prober: RemoteRunProber | None = None,
) -> TaskFinding:
    task_id = task["id"] if "id" in task else task["task_id"]
    ids, invocations = _execution_ids(store, task_id)
    journals = [_classify(path, rebooted=rebooted, policy=policy) for path in _journal_paths(log_roots, ids)]
    kinds = {journal.kind for journal in journals}
    finding = TaskFinding(task_id, "left_live", "RUNNING", "RUNNING", "live_process_verified", journals)
    # A remote worker (a T3 thread) has no process journal and keeps running when Orchid stops: before the checkout can
    # be cleaned up or another attempt started, it must be confirmed stopped (interrupted if need be) by the engine.
    remote_stopped = confirm_remote_runs_stopped(store, task_id, remote_run_prober, stage="recovery")
    if not remote_stopped:
        finding.action, finding.to_state = "blocked", "BLOCKED"
        finding.reason = "recovery:remote_run_unconfirmed"
    elif "uncertain" in kinds:
        finding.action, finding.to_state = "blocked", "BLOCKED"
        finding.reason = "recovery:process_journal_uncertain"
    elif "live" in kinds:
        return finding
    elif _has_persisted_result(store, task_id, invocations):
        finding.action, finding.reason = "resumable", "persisted_result_awaits_supervisor"
        return finding
    elif task["retry_count"] < task["max_retries"]:
        finding.action, finding.to_state = "retry", "RETRYABLE"
        finding.reason = "recovery:previous_boot" if rebooted else "recovery:process_gone"
    else:
        finding.action, finding.to_state = "retry_exhausted", "BLOCKED"
        finding.reason = "recovery:retry_exhausted"
    base_sha = task["base_sha"]
    evidence = _evidence(store, task_id, finding, base_sha)
    store.transition_task(
        task_id, TaskState(finding.to_state), evidence=[evidence], reason=finding.reason,
        actor=ACTOR, unless_stopped=True,
    )
    return finding


def _reconcile_worktrees(
    store: StateStore,
    report: RecoveryReport,
    manager_for: Callable[[dict[str, Any]], WorktreeManager],
    remote_run_prober: RemoteRunProber | None = None,
) -> None:
    for task in store.list_tasks():
        state = task["state"]
        if state in _OWNING_STATES:
            continue
        rows = [row for row in store.list_worktrees(task["id"]) if row["status"] == "active"]
        if not rows:
            continue
        try:
            manager = manager_for(store.get_project(task["project_id"]))
        except Exception as error:  # noqa: BLE001 - recovery reports, it never aborts the pass
            report.errors.append(f"worktree manager for task {task['id']}: {error}")
            continue
        for row in rows:
            path, execution_id = row["path"], row["execution_id"]
            # A review step that fell over to another reviewer ran it as ``<review id>-r<n>`` in this same checkout.
            users = [execution_id] + [
                str(run["execution_id"]) for run in unresolved_remote_runs(store, task["id"])
                if str(run.get("execution_id", "")).startswith(f"{execution_id}-r") and run.get("worktree_path") == path
            ]
            if unresolved_remote_runs(store, task["id"], users) and not confirm_remote_runs_stopped(
                store, task["id"], remote_run_prober, stage="recovery", execution_ids=users
            ):
                # Whatever the task's state (CANCELLED, RETRYABLE, DONE ...): a remote worker that may still run in
                # this checkout keeps it.
                store.set_worktree_status(execution_id, "retained")
                report.worktrees.append(WorktreeFinding(
                    execution_id, task["id"], path, "retained",
                    "a remote worker (T3 thread) may still use this checkout; kept until it is confirmed stopped"))
                continue
            if state in _RETAINING_STATES and Path(path).is_dir():
                store.set_worktree_status(execution_id, "retained")
                report.worktrees.append(WorktreeFinding(
                    execution_id, task["id"], path, "retained", f"task is {state}; checkout kept for an operator"))
                continue
            try:
                outcome = manager.retire_execution(task["id"], execution_id, path)
            except (WorktreeError, OSError, StateStoreError) as error:
                report.errors.append(f"worktree {execution_id}: {error}")
                continue
            if outcome in {"dirty", "unmanaged"}:
                store.set_worktree_status(execution_id, "retained")
                why = ("uncommitted work kept for an operator" if outcome == "dirty"
                       else "not a registered worktree of this repository; left untouched")
                report.worktrees.append(WorktreeFinding(execution_id, task["id"], path, "retained", why))
            else:
                store.set_worktree_status(execution_id, "retired")
                report.worktrees.append(WorktreeFinding(
                    execution_id, task["id"], path,
                    "already_gone" if outcome == "absent" else "retired", f"task is {state}"))


_REMOTE_IN_FLIGHT_STATES = (TaskState.SELF_TEST, TaskState.REVIEW, TaskState.INTEGRATION)


def _reconcile_remote_in_flight(
    store: StateStore, task: dict[str, Any], task_id: str, state: TaskState, prober: RemoteRunProber | None
) -> TaskFinding | None:
    if not unresolved_remote_runs(store, task_id):
        return None
    if confirm_remote_runs_stopped(store, task_id, prober, stage="recovery"):
        return TaskFinding(task_id, "remote_run_stopped", state.value, state.value, "remote_run_confirmed_stopped", [])
    finding = TaskFinding(task_id, "blocked", state.value, "BLOCKED", "recovery:remote_run_unconfirmed", [])
    evidence = _evidence(store, task_id, finding, task.get("base_sha"))
    store.transition_task(
        task_id, TaskState.BLOCKED, evidence=[evidence], reason=finding.reason, actor=ACTOR, unless_stopped=True,
    )
    return finding


class RecoveryBusyError(RuntimeError):
    """A live supervisor holds the database's single-writer lease, so recovery must not run now."""


def recover_after_restart(
    store: StateStore,
    *,
    log_roots: Sequence[str | Path],
    boot_marker: str | Path | None = None,
    current_boot: str | None = None,
    worktree_manager: Callable[[dict[str, Any]], WorktreeManager] | None = None,
    process_policy: str = "inspect",
    remote_run_prober: RemoteRunProber | None = None,
) -> RecoveryReport:
    """Reconcile durable state with what is actually alive. Idempotent; safe to run at every start.

    Holds the same ``<db>.supervisor.lock`` lease as ``Supervisor.run`` for the whole pass, so it
    can never judge a task that a live supervisor has just moved to RUNNING but not yet journalled.
    Raises :class:`RecoveryBusyError` (without changing anything) while a supervisor is running.
    """

    lock_path = store.database_path.resolve().with_name(f"{store.database_path.name}.supervisor.lock")
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RecoveryBusyError(
                f"a supervisor is driving {store.database_path}; run recover when it has stopped"
            ) from exc
        return _recover_locked(
            store,
            log_roots=log_roots,
            boot_marker=boot_marker,
            current_boot=current_boot,
            worktree_manager=worktree_manager,
            process_policy=process_policy,
            remote_run_prober=remote_run_prober,
        )
    finally:
        os.close(descriptor)


def _recover_locked(
    store: StateStore,
    *,
    log_roots: Sequence[str | Path],
    boot_marker: str | Path | None,
    current_boot: str | None,
    worktree_manager: Callable[[dict[str, Any]], WorktreeManager] | None,
    process_policy: str,
    remote_run_prober: RemoteRunProber | None = None,
) -> RecoveryReport:

    current = current_boot or boot_identity()
    previous = read_boot_marker(boot_marker) if boot_marker is not None else None
    rebooted = None if previous is None else previous != current
    report = RecoveryReport(current, previous, rebooted)
    roots = [Path(item) for item in log_roots]

    for task in store.list_tasks(state=TaskState.RUNNING):
        normalized = {**task, "id": task.get("id", task.get("task_id"))}
        try:
            report.tasks.append(
                _reconcile_running_task(
                    store, normalized, roots, rebooted=bool(rebooted), policy=process_policy,
                    remote_run_prober=remote_run_prober,
                )
            )
        except (StateStoreError, OSError) as error:
            report.errors.append(f"task {normalized['id']}: {error}")

    # Other states a remote worker can be in flight in (a T3 reviewer during REVIEW): never left to resume beside a
    # thread that may still run. Confirmed stopped: the supervisor resumes the state as usual; otherwise BLOCKED.
    for state in _REMOTE_IN_FLIGHT_STATES:
        for task in store.list_tasks(state=state):
            task_id = task.get("id", task.get("task_id"))
            try:
                finding = _reconcile_remote_in_flight(store, task, str(task_id), state, remote_run_prober)
            except (StateStoreError, OSError) as error:
                report.errors.append(f"task {task_id}: {error}")
                continue
            if finding is not None:
                report.tasks.append(finding)

    # A task waiting in SELF_TEST for its owner's answer to a scope amendment is never driven by ``serve --loop`` until
    # the owner answers, so this is the one place a restart re-checks it: a gate whose candidate did not survive (the
    # checkout moved or is gone) is closed now, and the next pass blocks the task instead of leaving it waiting on an
    # answer that could never be applied. An answer already queued is never applied here: the supervisor does that.
    for task in store.list_tasks(state=TaskState.SELF_TEST):
        task_id = str(task.get("id", task.get("task_id")))
        try:
            closed = store.reconcile_scope_amendments(
                task_id, stale=lambda row: candidate_problem(store, row), actor=ACTOR, apply_answers=False
            )
        except (StateStoreError, OSError) as error:
            report.errors.append(f"task {task_id}: {error}")
            continue
        for item in closed:
            report.tasks.append(TaskFinding(
                task_id, "scope_amendment_closed", "SELF_TEST", "SELF_TEST",
                f"scope_amendment:{item['id']} {item['status']}: its candidate did not survive the restart"))

    _reconcile_worktrees(
        store, report, worktree_manager or (lambda project: WorktreeManager(project["repo_path"])),
        remote_run_prober
    )
    if boot_marker is not None and not report.errors:
        write_boot_marker(boot_marker, current)
    return report
