"""The reconcile loop behind ``orchidctl serve --loop`` (docs/SUPERVISOR_LOOP.md).

The API only writes intake (a ``DRAFT`` task, a pending cancellation, a pending revision). This loop is the other half:
level-triggered, it reads durable state on every pass, builds the project's supervisor through
``service.build_supervisor`` (so its standing policy, ``context_provider`` included, applies) and drives each task
that has work. It keeps no queue of its own: a restart rebuilds the same picture from the store, and
``supervisor.recovery`` is run once at start-up. Single host, single process, one task at a time: the supervisor's
single-writer lease is one ``flock`` per database file.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

from contracts import submission_branch
from contracts.limits import format_utc, parse_utc
from state import StateStoreError, TaskState
from state.availability import AvailabilityStore
from supervisor.context import ContextBuildError
from supervisor.provider_wait import ProviderWaitReconciler, RetryAtElapsedProber
from supervisor.supervisor import SupervisorAlreadyRunning

from . import service
from .service import Context

OptionsFor = Callable[[Context, str], Mapping[str, Any]]
# The plan role for a project (docs/PLANNER.md): a ``planner.generate.GatewayPlanner``, or ``None`` when the loop has none.
PlannerFor = Callable[[Context, str], Any]

# States a supervisor advances on its own. PROVIDER_WAIT and RETRYABLE are woken by this loop's reconcile steps
# (below) and become READY; BLOCKED, ESCALATED and the terminal states need intake (a human) to move.
DRIVEN_STATES = frozenset(
    {TaskState.DRAFT.value, TaskState.READY.value, TaskState.RUNNING.value, TaskState.SELF_TEST.value,
     TaskState.REVIEW.value, TaskState.INTEGRATION.value}
)
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_MAX_SECONDS = 300.0

# A task that keeps hitting its provider's limit is not parked for ever: after this many resumes that ended in another
# limit, or this long since it first parked (weekly windows are the longest real ones), it becomes ESCALATED.
MAX_PROVIDER_RESUMES = 3
PROVIDER_WAIT_DEADLINE = timedelta(days=8)
# A RETRYABLE task (a failed attempt with budget left, ``retry_count <= max_retries`` by the store) is retried after
# a short backoff measured from the moment it became RETRYABLE: 15 s, 30 s, 60 s ... capped at 5 minutes.
RETRY_BACKOFF_BASE = timedelta(seconds=15)
RETRY_BACKOFF_MAX = timedelta(minutes=5)
# A task whose worker context cannot be built (``ContextBuildError``: the mandatory context does not fit, a repository
# read fails, a recorded context artifact no longer matches) is tried this many times in a row, through the back-off
# above, and is then BLOCKED (``context_build_failed: <cause>``) for the owner to fix and ``retry``. Most causes are
# permanent; the few extra attempts only absorb a transient repository read failure.
MAX_CONTEXT_BUILD_ATTEMPTS = 3
CONTEXT_CAUSE_CHARS = 200
# Reaching one of these states means the attempt made it past the provider call: a later limit starts a new streak.
_PROGRESS_STATES = frozenset({"SELF_TEST", "REVIEW", "INTEGRATION", "DONE"})
ACTOR = "loop"


@dataclass
class _Failure:
    count: int = 0
    retry_at: float = 0.0
    fingerprint: str = ""
    version: int | None = None
    context_errors: int = 0  # consecutive ContextBuildError drives


@dataclass
class SupervisorLoop:
    """Drive submitted tasks. ``options_for(ctx, project_id)`` supplies the engine options for ``build_supervisor``
    (``configured_execution`` or legacy plans); it never supplies ``context_provider``, which comes from policy."""

    ctx: Context
    options_for: OptionsFor
    interval: float = 2.0
    log: Callable[[str], None] = lambda message: print(message, file=sys.stderr, flush=True)
    clock: Callable[[], float] = time.monotonic
    # Wall clock (UTC) for everything durable and absolute: a provider's ``retry_at``, probe schedules, deadlines. One
    # injectable source, so a fake clock drives the whole wait/resume path in tests. ``clock`` above is only the
    # in-memory error back-off.
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    max_provider_resumes: int = MAX_PROVIDER_RESUMES
    provider_wait_deadline: timedelta = PROVIDER_WAIT_DEADLINE
    # Confirms remote workers (T3 threads) stopped during start-up recovery; ``None`` blocks tasks with one.
    remote_run_prober: Callable[[Mapping[str, Any]], bool] | None = None
    max_context_build_attempts: int = MAX_CONTEXT_BUILD_ATTEMPTS
    # The plan role (docs/PLANNER.md). Without one, plans written by hand still execute; a plan waiting for a generated
    # draft stays GENERATING until a loop with a planner runs.
    planner_for: PlannerFor | None = None
    review_enabled: Callable[[], bool] | None = None
    _executor: Any = field(default=None, init=False)
    _reconciler: ProviderWaitReconciler | None = field(default=None, init=False)
    _stop: threading.Event = field(default_factory=threading.Event, init=False)
    _wake: threading.Event = field(default_factory=threading.Event, init=False)
    _progress: bool = field(default=False, init=False)
    # Replace a single immutable sample so an HTTP reader cannot combine two different drives.
    activity: tuple[str, str | None, datetime | None] = field(default=("starting", None, None), init=False)
    _last_outcome: dict[str, str] = field(default_factory=dict, init=False)
    _thread: threading.Thread | None = field(default=None, init=False)
    _failures: dict[str, _Failure] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        # Persist absolute times, measure this process's wait monotonically. Clamp after a wall-clock correction.
        for item in self.ctx.store.drive_incidents():
            delay = (parse_utc(item["retry_at"]) - self.now()).total_seconds()
            self._failures[item["subject"]] = _Failure(
                count=item["count"], retry_at=self.clock() + min(BACKOFF_MAX_SECONDS, max(delay, 0)),
                fingerprint=item["fingerprint"], version=item["version"],
            )

    def pending(self) -> list[dict[str, Any]]:
        """Tasks with work, oldest first. A pending cancel is never held up by backoff."""
        now = self.clock()
        work = []
        for task, cancelling in self.ctx.store.drive_candidates(DRIVEN_STATES):
            if not cancelling and task["state"] == "REVIEW" and self.review_enabled and not self.review_enabled():
                continue
            failure = self._failures.get(task["id"])
            if failure and failure.version is not None and failure.version != task["version"]:
                self._recovered(task["id"])
                failure = None
            if cancelling or not failure or failure.retry_at <= now:
                work.append(task)
        return work

    def tick(self) -> int:
        """Drive every task that has work once, serially. Returns how many were driven. Never raises.

        Afterwards ``_progress`` tells whether the pass changed any driven task's durable state (its version)."""

        driven = 0
        self._progress = False
        self.activity = ("provider checks", None, self.now())
        try:
            self.reconcile_waits()
            self.activity = ("plan checks", None, self.now())
            self.reconcile_plans()
            for task in self.pending():
                if self._stop.is_set():
                    break
                self.activity = ("driving", task["id"], self.now())
                self._drive(task)
                driven += 1
        except BaseException:
            self.activity = ("fault", None, self.now())
            raise
        self.activity = ("idle", None, self.now())
        return driven

    def wake(self) -> None:
        """Cut the idle wait short: new intake (a submission, cancel, retry, revise ...) was just written."""

        self._wake.set()

    # --- PROVIDER_WAIT and RETRYABLE: level-triggered wake-up ----------------------------------------------------

    def reconcile_waits(self) -> None:
        """Wake what has waited long enough, from durable state only. Never raises.

        ``PROVIDER_WAIT``: the availability tracker holds each limited key's ``retry_at`` and its next probe time
        (reset time plus 1-3 minutes of jitter, drawn once and stored). ``ProviderWaitReconciler`` makes no provider
        call before then (``AvailabilityStore.begin_probe`` refuses) and its probe for these providers is the
        next real attempt, so waking costs nothing; it moves the task ``PROVIDER_WAIT -> READY`` through the
        transition table and the drive below dispatches it. A task still limited after ``max_provider_resumes`` resumes,
        or parked for longer than ``provider_wait_deadline``, is ``ESCALATED`` instead, with the reason in its event.
        ``RETRYABLE``: moved to ``READY`` after its backoff; the retry budget (``max_retries``) is the bound.
        """

        if self._waiting(":waits"):
            return
        try:
            waiting = self.ctx.store.list_tasks(state=TaskState.PROVIDER_WAIT)
            retryable = self.ctx.store.list_tasks(state=TaskState.RETRYABLE)
            if not waiting and not retryable:
                self._recovered(":waits")
                return
            mode = self.ctx.store.get_control_mode()["mode"]
            if mode != "RUNNING":
                return
            for task in waiting:
                self._bound_provider_wait(task)
            if self.ctx.store.list_tasks(state=TaskState.PROVIDER_WAIT):
                for error in self._provider_reconciler().tick().errors:
                    self.log(f"orchid loop: provider wait: {error}")
            for task in retryable:
                self._auto_retry(task)
            self._recovered(":waits")
        except Exception as error:
            self._fault(":waits", error)

    # --- plans: generation, release, dependency blocks, roll-up (docs/PLANNER.md) ----------------------------

    def _held(self, task: Mapping[str, Any]) -> bool:
        if not isinstance(task.get("contract"), Mapping) or "plan" not in task["contract"]:
            return False
        from planner.store import PlanStore

        return not PlanStore(self.ctx.store).is_released(task["id"])

    def plan_executor(self) -> Any:
        if self._executor is None:
            from planner.executor import PlanExecutor

            from .plans import executor_validate

            self._executor = PlanExecutor(
                self.ctx.store, checkout_root=Path(self.ctx.root) / "worktrees" / "plans", validate=executor_validate,
                log=self.log, on_generation_done=self.wake,
            )
        return self._executor

    def reconcile_plans(self) -> None:
        """Release, hold and roll up approved plans; start the plan role for a GENERATING one and collect a finished
        run. Never raises, never waits for a plan-role run (it has its own thread, one plan at a time).

        Under STOPPED nothing moves; under PAUSED the bookkeeping continues and a finished run is collected, but no new
        plan-role run (a model call) starts."""

        if self._waiting(":plans"):
            return
        try:
            mode = self.ctx.store.get_control_mode()["mode"]
            if mode == "STOPPED":
                return
            executor = self.plan_executor()
            changed = executor.tick()
            planner_for = self.planner_for
            changed |= executor.generate_pending(
                (lambda project_id: planner_for(self.ctx, project_id)) if planner_for is not None else None,
                start=mode == "RUNNING" and not self._stop.is_set(),
            )
            self._progress = self._progress or changed
            self._recovered(":plans")
        except Exception as error:
            self._fault(":plans", error)

    def _provider_reconciler(self) -> ProviderWaitReconciler:
        if self._reconciler is None:
            self._reconciler = ProviderWaitReconciler(
                AvailabilityStore(self.ctx.store, clock=self.now), RetryAtElapsedProber()
            )
        return self._reconciler

    def _bound_provider_wait(self, task: Mapping[str, Any]) -> None:
        if self.ctx.store.is_task_paused(task["id"]):
            return
        events = self.ctx.store.list_events(task_id=task["id"])
        resumes, first_wait = wait_streak(events)
        if resumes >= self.max_provider_resumes:
            why = f"still limited after {resumes} resumes"
        elif first_wait is not None and self.now() - first_wait > self.provider_wait_deadline:
            why = f"waiting since {format_utc(first_wait)}, longer than {self.provider_wait_deadline}"
        else:
            return
        evidence = next((e["evidence"] for e in reversed(events) if e["event_type"] == "provider_wait"), None)
        evidence = evidence or next(e["evidence"] for e in events if e["evidence"])
        try:
            self.ctx.store.transition_task(
                task["id"], TaskState.ESCALATED, evidence=evidence, actor=ACTOR, unless_stopped=True,
                reason=f"provider_wait_exhausted: {why}",
            )
        except StateStoreError as error:
            self.log(f"orchid loop: {task['id']}: cannot escalate a waiting task: {error}")
            return
        availability = AvailabilityStore(self.ctx.store, clock=self.now)
        for provider, account in availability.task_open_waits(task["id"]):
            availability.release_wait(task["id"], provider, account, "provider_wait_exhausted")
        self.log(f"orchid loop: {task['id']} -> ESCALATED (provider_wait_exhausted: {why})")

    def _auto_retry(self, task: Mapping[str, Any]) -> None:
        store = self.ctx.store
        if store.is_task_paused(task["id"]):
            return
        delay = min(RETRY_BACKOFF_MAX, RETRY_BACKOFF_BASE * 2 ** max(task["retry_count"] - 1, 0))
        if self.now() < parse_utc(task["updated_at"]) + delay:
            return
        try:
            store.transition_task(
                task["id"], TaskState.READY, evidence=_evidence_of(store, task["id"]), actor=ACTOR,
                reason="automatic retry", unless_stopped=True,
            )
        except StateStoreError as error:  # e.g. review-only continuation forbids writer scheduling: a human decides
            self.log(f"orchid loop: {task['id']}: not retried: {error}")

    def _drive(self, task: Mapping[str, Any]) -> None:
        task_id = task["id"]
        try:
            self._drive_once(task)
        finally:
            version = self._version(task_id)
            if version is None or version != task.get("version"):
                self._progress = True

    def _version(self, task_id: str) -> int | None:
        try:
            return self.ctx.store.get_task(task_id)["version"]
        except Exception:  # unreadable: the caller treats it as changed; the next pass reads it again
            return None

    def _drive_once(self, task: Mapping[str, Any]) -> None:
        task_id = task["id"]
        try:
            ticket = ticket_for(self.ctx, task)
            project = self.ctx.store.get_project(task["project_id"])
            # Idempotent (create-if-missing, compare-and-swap forward), and needed whatever the stored state: a BLOCKED or
            # RETRYABLE task with a pending ``retry`` becomes READY inside the supervisor's own pass.
            prepare_integration_branch(project["repo_path"], ticket)
            supervisor = service.build_supervisor(
                self.ctx, task["project_id"], project["repo_path"], review_enabled=self.review_enabled,
                **dict(self.options_for(self.ctx, task["project_id"]))
            )
            supervisor.availability.clock = self.now  # one clock for retry_at and the probe schedule
            outcome = supervisor.run(ticket)
        except SupervisorAlreadyRunning:
            self.log(f"orchid loop: another supervisor holds the lease; {task_id} waits for the next pass")
            self._back_off(task_id)
        except ContextBuildError as error:
            self._context_build_failed(task_id, error)
        except Exception as error:  # a failing task must not stop the loop or the API
            self._fault(task_id, error)
        else:
            failure = self._failures.get(task_id)
            if failure and (not failure.fingerprint or self._version(task_id) != failure.version):
                self._recovered(task_id)
            line = f"{outcome.state} ({outcome.reason or 'ok'})"
            key = f"{line}@{self._version(task_id)}"
            if self._last_outcome.get(task_id) != key:  # a drive that changed nothing is not logged again
                self._last_outcome[task_id] = key
                self.log(f"orchid loop: {task_id} -> {line}")

    def _waiting(self, subject: str) -> bool:
        failure = self._failures.get(subject)
        return bool(failure and failure.retry_at > self.clock())

    def _recovered(self, subject: str) -> None:
        failure = self._failures.get(subject)
        if failure and failure.fingerprint:
            self.ctx.store.clear_drive_failure(subject)
        self._failures.pop(subject, None)

    def _fault(self, subject: str, error: Exception) -> None:
        # Never persist exception text (subprocess arguments, provider payloads, paths). Keep the
        # exception class, failing method and a stable equality digest for recurrence detection.
        frame = error.__traceback__
        while frame and frame.tb_next:
            frame = frame.tb_next
        method = frame.tb_frame.f_code.co_name if frame else "drive"
        cause = f"{type(error).__name__} in {method}"[:160]
        fingerprint = hashlib.sha256(f"{cause} {error}".encode(errors="replace")).hexdigest()
        previous = self._failures.get(subject)
        if previous and previous.fingerprint != fingerprint:
            previous.count = 0
        failure = self._back_off(subject)
        failure.fingerprint = fingerprint
        now = self.now()
        retry = now + timedelta(seconds=max(0, failure.retry_at - self.clock()))
        try:
            item = self.ctx.store.record_drive_failure(
                subject, cause, fingerprint, format_utc(now), format_utc(retry), threshold=3,
            )
            failure.count, failure.version = item["count"], item["version"]
        except Exception as storage_error:
            self.log(f"orchid loop: failed to persist incident on {subject} ({type(storage_error).__name__})")
        self.log(f"orchid loop: {subject} failed: {cause} (attempt {failure.count}, retry {format_utc(retry)})")

    def _back_off(self, task_id: str) -> _Failure:
        failure = self._failures.setdefault(task_id, _Failure())
        failure.count += 1
        failure.retry_at = self.clock() + min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** min(failure.count - 1, 10))
        return failure

    def _context_build_failed(self, task_id: str, error: ContextBuildError) -> None:
        """Back off; after ``max_context_build_attempts`` in a row, move the task to BLOCKED for the owner."""

        cause = " ".join(str(error).split()) or type(error).__name__
        if len(cause) > CONTEXT_CAUSE_CHARS:
            cause = cause[: CONTEXT_CAUSE_CHARS - 3] + "..."
        failure = self._back_off(task_id)
        failure.context_errors += 1
        if failure.context_errors < self.max_context_build_attempts:
            self.log(f"orchid loop: {task_id}: context build failed "
                     f"({failure.context_errors}/{self.max_context_build_attempts}): {cause}")
            return
        reason = f"context_build_failed: {cause}"
        store = self.ctx.store
        try:
            task = store.transition_task(
                task_id, TaskState.BLOCKED, evidence=_evidence_of(store, task_id), actor=ACTOR, reason=reason,
                unless_stopped=True,
            )
        except StateStoreError as error:  # e.g. moved on meanwhile; the back-off stands and the next pass looks again
            self.log(f"orchid loop: {task_id}: cannot block after a context build failure: {error}")
            return
        if task["state"] == TaskState.BLOCKED.value:
            self._failures.pop(task_id, None)
            self.log(f"orchid loop: {task_id} -> BLOCKED ({reason})")

    # --- lifecycle ------------------------------------------------------------------------------------------

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self) -> None:
        """Recover once (level-triggered, idempotent), then reconcile on a background thread."""

        if self._thread is not None:
            raise RuntimeError("loop already started")
        service.recover(self.ctx, remote_run_prober=self.remote_run_prober)
        self._provider_reconciler().recover()  # abandon a probe a crash left half-finished
        self._thread = threading.Thread(target=self._run, name="orchid-supervisor-loop", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()  # a wake() during the pass below still cuts the following wait short
            try:
                busy = self.tick()
            except Exception as error:  # reading the store failed; try again next pass
                self.log(f"orchid loop: pass failed: {type(error).__name__}: {error}")
                busy = 0
            # Go straight on only when a pass moved something; a pass that drove tasks without changing any of them
            # (global STOP_ALL, a revision waiting on a remote worker ...) would otherwise spin back to back.
            if not (busy and self._progress) and not self._stop.is_set():
                self._wake.wait(self.interval)

    def stop(self, grace_seconds: float = 30.0) -> bool:
        """Stop picking up work and wait up to ``grace_seconds`` for the task in flight and a plan-role run (cancelled).
        True if both ended.

        A task still running after the grace period is left as it is: its state is durable, nothing is cancelled, and
        the next start resumes it through recovery."""

        deadline = time.monotonic() + grace_seconds
        self._stop.set()
        self._wake.set()
        if self._executor is not None:
            self._executor.cancel_generation()  # a plan-role run stops too; its plan stays GENERATING for the restart
        exited = True
        if self._thread is not None:
            self._thread.join(grace_seconds)
            exited = not self._thread.is_alive()
        if self._executor is not None:  # the plan-role run gets what is left of the same grace period
            exited = self._executor.join_generation(max(0.0, deadline - time.monotonic())) and exited
        return exited


def wait_streak(events: list[Mapping[str, Any]]) -> tuple[int, datetime | None]:
    """``(resumes, first_wait)`` of the task's current run of provider waits, from its immutable events.

    ``resumes`` counts ``provider_ready`` events since the streak began, ``first_wait`` is when it first parked. A
    streak starts when the task is parked in ``PROVIDER_WAIT`` and ends when the task gets past the provider call (SELF_TEST or later)
    or leaves through a revision or an accepted owner ``retry`` (the owner decided to try again: a fresh streak); an attempt that is limited again does not end it."""

    resumes, first = 0, None
    for event in events:
        kind, to_state = event["event_type"], event.get("to_state")
        if kind == "task_transitioned" and to_state == "PROVIDER_WAIT" and first is None:
            first = parse_utc(event["created_at"])  # also covers a park that journaled no ``provider_wait``
        elif kind == "provider_ready":
            resumes += 1
        elif (
            (kind == "task_transitioned" and to_state in _PROGRESS_STATES)
            or kind == "revision_requested"
            or _is_applied_owner_retry(event)
        ):
            resumes, first = 0, None
    return resumes, first


def _is_applied_owner_retry(event: Mapping[str, Any]) -> bool:
    """The transition ``StateStore.reconcile_retries`` makes when it accepts an owner ``retry`` (a refused one is no transition)."""

    return (
        event["event_type"] == "task_transitioned"
        and event.get("to_state") == "READY"
        and event.get("from_state") in {"BLOCKED", "RETRYABLE"}
        and (event.get("details") or {}).get("reason") == "operator retry"
    )


def _evidence_of(store: Any, task_id: str) -> list[dict[str, Any]]:
    """Any recorded evidence of the task, for a transition the loop makes itself (the store requires some)."""

    for event in reversed(store.list_events(task_id=task_id)):
        if event["evidence"]:
            return event["evidence"]
    raise StateStoreError(f"task {task_id} has no recorded evidence")


def ticket_for(ctx: Context, task: Mapping[str, Any]) -> dict[str, Any]:
    """The supervisor ticket of a stored task.

    A task submitted through the API stores the wire submission; its ticket is the submission's ``task`` plus the fields
    the wire form leaves to the server (id, project, mirror path, branch, base). The branch is the task's own
    (``repo.default_branch``, else ``repo.base_ref``, of its submission), not the project's: one remote is one project,
    and two tasks on it may target different branches. A task that already stores a full ticket is used as it is."""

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
        "default_branch": submission_branch(submission["repo"]),
        "base_sha": task["base_sha"],
        "max_retries": task["max_retries"],
    }


def prepare_integration_branch(repo_path: str | Path, ticket: Mapping[str, Any]) -> None:
    """Make sure the mirror has a local copy of the ticket's branch for the supervisor to fast-forward.

    A mirror keeps the remote's branches under ``refs/remotes/origin/*`` only, while the supervisor integrates into
    ``refs/heads/<default_branch>`` of the repository it works in; ``default_branch`` is the ticket's (the task's own
    branch), so tasks of one project on different branches each get theirs. The branch is created at the task's
    ``base_sha`` when missing and moved forward to it only when that is a fast-forward (compare-and-swap), so work
    already integrated locally is never discarded; if the two have diverged the branch is left alone and integration
    reports it.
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
