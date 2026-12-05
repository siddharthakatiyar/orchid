"""The reconcile loop behind ``orchidctl serve --loop`` (docs/SUPERVISOR_LOOP.md).

The API only writes intake (a ``READY`` task, a pending cancellation, a pending revision). This loop is the other half:
level-triggered, it reads durable state on every pass, builds the project's supervisor through
``service.build_supervisor`` (so its standing policy, ``context_provider`` included, applies) and drives each task
that has work. It keeps no queue of its own: a restart rebuilds the same picture from the store, and
``supervisor.recovery`` is run once at start-up. Single host, single process, one task at a time: the supervisor's
single-writer lease is one ``flock`` per database file.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from state import TaskState
from supervisor.supervisor import SupervisorAlreadyRunning

from . import service
from .service import Context

OptionsFor = Callable[[Context, str], Mapping[str, Any]]

# States a supervisor advances on its own. Everything else (terminal, RETRYABLE, PROVIDER_WAIT) needs intake to move.
DRIVEN_STATES = frozenset(
    {TaskState.DRAFT.value, TaskState.READY.value, TaskState.RUNNING.value, TaskState.SELF_TEST.value,
     TaskState.REVIEW.value, TaskState.INTEGRATION.value}
)
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_MAX_SECONDS = 300.0


@dataclass
class _Failure:
    count: int = 0
    retry_at: float = 0.0


@dataclass
class SupervisorLoop:
    """Drive submitted tasks. ``options_for(ctx, project_id)`` supplies the engine options for ``build_supervisor``
    (``configured_execution`` or legacy plans); it never supplies ``context_provider``, which comes from policy."""

    ctx: Context
    options_for: OptionsFor
    interval: float = 2.0
    log: Callable[[str], None] = lambda message: print(message, file=sys.stderr, flush=True)
    clock: Callable[[], float] = time.monotonic
    _stop: threading.Event = field(default_factory=threading.Event, init=False)
    _thread: threading.Thread | None = field(default=None, init=False)
    _failures: dict[str, _Failure] = field(default_factory=dict, init=False)

    # --- one level-triggered pass ---------------------------------------------------------------------------

    def pending(self) -> list[dict[str, Any]]:
        """Tasks with work, oldest first, from durable state only."""

        store, now = self.ctx.store, self.clock()
        work: list[dict[str, Any]] = []
        for task in store.list_tasks():
            task_id = task["id"]
            failure = self._failures.get(task_id)
            if failure is not None and failure.retry_at > now:
                continue
            paused = store.is_task_paused(task_id)
            has_cancel = any(r["status"] == "pending" for r in store.list_cancellations(task_id))
            has_revision = not paused and any(r["status"] == "pending" for r in store.list_revisions(task_id))
            driven = task["state"] in DRIVEN_STATES and not paused
            if driven or has_cancel or has_revision:
                work.append(task)
        return work

    def tick(self) -> int:
        """Drive every task that has work once, serially. Returns how many were driven. Never raises."""

        driven = 0
        for task in self.pending():
            if self._stop.is_set():
                break
            self._drive(task)
            driven += 1
        return driven

    def _drive(self, task: Mapping[str, Any]) -> None:
        task_id = task["id"]
        try:
            ticket = ticket_for(self.ctx, task)
            project = self.ctx.store.get_project(task["project_id"])
            if task["state"] in {TaskState.DRAFT.value, TaskState.READY.value}:
                prepare_integration_branch(project["repo_path"], ticket)
            supervisor = service.build_supervisor(
                self.ctx, task["project_id"], project["repo_path"], **dict(self.options_for(self.ctx, task["project_id"]))
            )
            outcome = supervisor.run(ticket)
        except SupervisorAlreadyRunning:
            self.log(f"orchid loop: another supervisor holds the lease; {task_id} waits for the next pass")
            self._back_off(task_id)
        except Exception as error:  # a failing task must not stop the loop or the API
            self.log(f"orchid loop: {task_id} failed: {type(error).__name__}: {error}")
            self._back_off(task_id)
        else:
            self._failures.pop(task_id, None)
            self.log(f"orchid loop: {task_id} -> {outcome.state} ({outcome.reason or 'ok'})")

    def _back_off(self, task_id: str) -> None:
        failure = self._failures.setdefault(task_id, _Failure())
        failure.count += 1
        failure.retry_at = self.clock() + min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (failure.count - 1))

    # --- lifecycle ------------------------------------------------------------------------------------------

    def start(self) -> None:
        """Recover once (level-triggered, idempotent), then reconcile on a background thread."""

        if self._thread is not None:
            raise RuntimeError("loop already started")
        service.recover(self.ctx)
        self._thread = threading.Thread(target=self._run, name="orchid-supervisor-loop", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                busy = self.tick()
            except Exception as error:  # reading the store failed; try again next pass
                self.log(f"orchid loop: pass failed: {type(error).__name__}: {error}")
                busy = 0
            if not busy:
                self._stop.wait(self.interval)

    def stop(self, grace_seconds: float = 30.0) -> bool:
        """Stop picking up work and wait up to ``grace_seconds`` for the task in flight. True if the loop exited.

        A task still running after the grace period is left as it is: its state is durable, nothing is cancelled, and
        the next start resumes it through recovery."""

        self._stop.set()
        if self._thread is None:
            return True
        self._thread.join(grace_seconds)
        return not self._thread.is_alive()


def ticket_for(ctx: Context, task: Mapping[str, Any]) -> dict[str, Any]:
    """The supervisor ticket of a stored task.

    A task submitted through the API stores the wire submission; its ticket is the submission's ``task`` plus the fields
    the wire form leaves to the server (id, project, mirror path, branch, base). A task that already stores a full
    ticket is used as it is."""

    contract = task["contract"]
    submission = contract.get("execution_api")
    if submission is None:
        return dict(contract)
    project = ctx.store.get_project(task["project_id"])
    return {
        **submission["task"],
        "task_id": task["id"],
        "project_id": task["project_id"],
        "repo_path": str(Path(project["repo_path"]).resolve()),
        "default_branch": project["default_branch"],
        "base_sha": task["base_sha"],
        "max_retries": task["max_retries"],
    }


def prepare_integration_branch(repo_path: str | Path, ticket: Mapping[str, Any]) -> None:
    """Make sure the mirror has a local default branch for the supervisor to fast-forward.

    A mirror keeps the remote's branches under ``refs/remotes/origin/*`` only, while the supervisor integrates into
    ``refs/heads/<default_branch>`` of the repository it works in. The branch is created at the task's ``base_sha`` when
    missing and moved forward to it only when that is a fast-forward (compare-and-swap), so work already integrated
    locally is never discarded; if the two have diverged the branch is left alone and integration reports it.
    """

    ref, base = f"refs/heads/{ticket['default_branch']}", str(ticket["base_sha"])

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(repo_path), *args], capture_output=True, text=True, check=False)

    current = git("rev-parse", "--verify", "--quiet", ref)
    if current.returncode != 0:
        git("update-ref", ref, base, "0" * len(base))  # create only; losing a race to another creator is fine
        return
    head = current.stdout.strip()
    if head != base and git("merge-base", "--is-ancestor", head, base).returncode == 0:
        git("update-ref", ref, base, head)
