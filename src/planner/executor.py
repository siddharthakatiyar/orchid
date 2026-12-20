"""The plan executor: level-triggered reconcile of plans, run by the supervisor loop on every pass (docs/PLANNER.md).

It keeps no durable state of its own; every pass reads the plans and their tasks from the store:

* a GENERATING plan gets its draft from the ``plan`` role on a worker thread of its own (one plan at a time), so a
  slow planner never holds up the loop; the loop only starts runs and collects their results;
* a task of an approved plan is created DRAFT and held; once every dependency is DONE it is *released*: its base is set
  to the tip its dependencies were integrated into and the supervisor's own accept step (ticket, repository checks,
  the ``high_risk`` gate) takes it to READY. The executor never moves a task's state itself;
* a held task whose dependency is BLOCKED, ESCALATED or CANCELLED (or itself held for one) records a hold reason
  naming that dependency (``dependency_blocked: ...``); it is released all the same once the dependency is DONE after
  all (an owner ``retry`` of the failed task);
* the plan's status is rolled up from its tasks (RUNNING, BLOCKED, DONE), one ``plan_status_changed`` event per change.

A restart loses nothing: the next pass sees the same tasks and makes the same decisions, and every step is one store
transaction that checks its own precondition, so a step is never applied twice.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from contracts import CancellationToken, stored_task_branch, submission_branch
from state import StateStore, TaskState
from state.models import TERMINAL_STATES

from .generate import MAX_GENERATION_ATTEMPTS, GatewayPlanner, GenerationOutcome, generate
from .model import DEPENDENCY_BLOCKED, DEPENDENCY_NOT_INTEGRATED, DraftCheck
from .store import FAILED_STATES, PlanStore, rollup

PlannerFor = Callable[[str], "GatewayPlanner | None"]
# Orchid's own per-task branches in a mirror (git.worktree, supervisor.pull_request).
_TASK_BRANCH = re.compile(
    r"refs/heads/(?:agent/[^/]+/(?P<a>[^/]+)|(?:task|review|integration)/(?P<b>[^/]+)/[^/]+|orchid/(?P<c>[^/]+))"
)
_REASON_CHARS = 300
# Plans whose tasks the executor still reconciles. A DONE plan is finished: it is left out of every pass.
RECONCILED_STATUSES = ("APPROVED", "RUNNING", "BLOCKED")


def _git(repo: str | Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False, timeout=60)


def _is_ancestor(repo: str | Path, ancestor: str, descendant: str) -> bool:
    return _git(repo, "merge-base", "--is-ancestor", ancestor, descendant).returncode == 0


@dataclass
class _Generation:
    """One plan-role run on its worker thread. ``outcome`` is set by the thread; the loop collects it."""

    plan_id: str
    revision: int
    token: CancellationToken
    thread: threading.Thread | None = None
    outcome: GenerationOutcome | None = None
    attempts_before: int = 0
    error: str | None = None
    finished: threading.Event = field(default_factory=threading.Event)


class PlanExecutor:
    def __init__(
        self, store: StateStore, *, checkout_root: Path, validate: Callable[[Mapping[str, Any], Any, int], DraftCheck],
        log: Callable[[str], None] = lambda message: None, on_generation_done: Callable[[], None] = lambda: None,
    ) -> None:
        self.store = store
        self.plans = PlanStore(store)
        self.checkout_root = Path(checkout_root)
        self.validate = validate  # (plan, draft, revision) -> DraftCheck
        self.log = log
        self.on_generation_done = on_generation_done  # wakes the loop to collect a finished run
        self._no_planner_logged: set[str] = set()
        self._generation: _Generation | None = None
        self._lock = threading.Lock()

    # --- generation -------------------------------------------------------------------------------------------

    def generate_pending(self, planner_for: PlannerFor | None, *, start: bool = True) -> bool:
        """Collect a finished plan-role run, cancel one whose revision moved on, and (``start``) begin the next one.
        True if any plan changed. Never blocks on a run."""

        changed = self.collect_generation()
        if self._generation is not None or not start:
            return changed
        for plan in self.plans.list(status="GENERATING"):
            try:
                planner = planner_for(plan["project_id"]) if planner_for is not None else None
            except Exception:
                planner = None  # Other projects may have a working role.
            if planner is None:
                changed |= self.plans.planner_wait(plan["plan_id"], plan["revision"],
                    "planner_unavailable: restore this project's plan role, supply a draft or reject and request a smaller task.")
                if plan["plan_id"] not in self._no_planner_logged:
                    self._no_planner_logged.add(plan["plan_id"])
                    self.log(f"orchid planner: {plan['plan_id']} waits: no plan role is configured for this loop")
                continue
            changed |= self.plans.planner_wait(plan["plan_id"], plan["revision"], None)
            self._no_planner_logged.discard(plan["plan_id"])
            self._start(plan, planner)
            break
        return changed

    def _start(self, plan: Mapping[str, Any], planner: GatewayPlanner) -> None:
        revision = plan["revision"]
        current = next(item for item in plan["revisions"] if item["revision"] == revision)
        job = _Generation(plan["plan_id"], revision, CancellationToken(),
                          attempts_before=current["generation_attempts"])
        job.thread = threading.Thread(target=self._run_generation, args=(job, plan, planner),
                                      name=f"orchid-planner-{plan['plan_id']}", daemon=True)
        with self._lock:
            self._generation = job
        job.thread.start()

    def _run_generation(self, job: _Generation, plan: Mapping[str, Any], planner: GatewayPlanner) -> None:
        try:
            plan_id, revision = plan["plan_id"], plan["revision"]
            current = next(item for item in plan["revisions"] if item["revision"] == revision)
            previous = next(
                (item["draft"] for item in reversed(plan["revisions"]) if item["revision"] < revision and item["draft"]),
                None,
            )
            project = self.store.get_project(plan["project_id"])
            job.outcome = generate(
                planner, plan, revision, repository=Path(project["repo_path"]), checkout_root=self.checkout_root,
                begin_attempt=lambda: (None if job.token.cancelled else self.plans.begin_generation(
                    plan_id, revision, max_attempts=MAX_GENERATION_ATTEMPTS)),
                validate=lambda draft: self.validate(plan, draft, revision),
                owner_notes=current["owner_notes"], previous_plan=previous, cancellation=job.token,
                expected_ref_change=lambda ref, old, new, since: self._orchid_moved(project, ref, old, new, since),
                orchid_branch=self._orchid_branch,
            )
        except Exception as error:  # reported by the collecting pass; the plan stays GENERATING
            job.error = f"{type(error).__name__}: {error}"
        finally:
            job.finished.set()
            self.on_generation_done()

    def _orchid_moved(self, project: Mapping[str, Any], ref: str, old: str | None, new: str | None,
                      since: str) -> bool:
        """Whether a branch move seen during a plan-role run is Orchid's own. Each task of the project integrates into
        its own branch (``contracts.stored_task_branch``: the one its submission named; the project's
        ``default_branch`` for a contract that names none), so only that branch of a task of this project counts, and
        only for one of two moves: a fast-forward to a commit Orchid recorded as integrated for the task after the run
        began (the supervisor's integration), or creating the branch at, or fast-forwarding it to, the ``base_sha`` of
        a task that is not finished (``orchidctl.loop.prepare_integration_branch`` before a drive). Anything else (a
        roll-back, a jump to an older integrated commit, another new branch, a deleted one) is not."""

        if not ref.startswith("refs/heads/") or not new:
            return False
        if old and not _is_ancestor(project["repo_path"], old, new):
            return False
        branch = ref.removeprefix("refs/heads/")
        conn = self.store._connect()
        try:
            # A finished task (DONE, CANCELLED) is not driven again on its own, so its base licenses no move.
            terminal = sorted(state.value for state in TERMINAL_STATES)
            stored = [row["contract_json"] for row in conn.execute(
                "SELECT contract_json FROM tasks WHERE project_id = ? AND base_sha = ?"
                f" AND state NOT IN ({', '.join('?' * len(terminal))})",
                (project["id"], new, *terminal),
            )]
            if old:
                stored += [row["contract_json"] for row in conn.execute(
                    "SELECT t.contract_json FROM integration_results AS r JOIN tasks AS t ON t.id = r.task_id"
                    " WHERE t.project_id = ? AND r.integrated_sha = ? AND r.created_at >= ?",
                    (project["id"], new, since),
                )]
        finally:
            conn.close()
        default = project["default_branch"]
        return any((stored_task_branch(json.loads(contract)) or default) == branch for contract in stored)

    def _orchid_branch(self, ref: str) -> bool:
        """An Orchid per-task branch of an existing task (``agent/<domain>/<task>``, ``task|review|integration/<task>/
        <execution>``, ``orchid/<task>`` for pull requests): moved by the supervisor, not compared."""

        match = _TASK_BRANCH.fullmatch(ref)
        if match is None:
            return False
        task_id = match.group("a") or match.group("b") or match.group("c")
        conn = self.store._connect()
        try:
            return conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is not None
        finally:
            conn.close()

    def collect_generation(self) -> bool:
        """Apply a finished run's result (the loop thread). A cancelled run, or one whose plan moved on (rejected,
        revised), is dropped: ``finish_generation`` checks the revision and status again. True if the plan changed."""

        job = self._generation
        if job is None:
            return False
        if not job.finished.is_set():
            plan = self.plans.find(job.plan_id)
            if plan is None or plan["status"] != "GENERATING" or plan["revision"] != job.revision:
                job.token.cancel()  # the owner rejected or revised it meanwhile: stop the run early
            return False
        with self._lock:
            self._generation = None
        if job.token.cancelled:
            self.log(f"orchid planner: {job.plan_id} r{job.revision}: plan-role run cancelled; result dropped")
            return False
        if job.error is not None:
            self.log(f"orchid planner: {job.plan_id} r{job.revision}: generation failed: {job.error}")
            return False
        outcome = job.outcome
        if outcome is None:
            # Every attempt was spent before this run (a crash or restart mid-run): fail clearly, never a third run.
            reason = (f"plan generation was interrupted after {job.attempts_before} attempt(s); "
                      "revise the plan to try again")
            return self.plans.finish_generation(job.plan_id, job.revision, check=None, reason=reason)
        finished = self.plans.finish_generation(job.plan_id, job.revision, check=outcome.check, reason=outcome.reason)
        if finished:
            self.log(f"orchid planner: {job.plan_id} r{job.revision} -> "
                     + ("DRAFT" if outcome.check is not None else f"FAILED ({outcome.reason})"))
        return finished

    def cancel_generation(self) -> None:
        """Ask a running plan-role run to stop (the loop is stopping). Its result is dropped; attempts already counted
        stay counted, so after a restart the plan gets at most what is left of its two."""

        job = self._generation
        if job is not None:
            job.token.cancel()

    def join_generation(self, timeout: float | None = None) -> bool:
        """Wait for a running plan-role run to finish. True when none is running (any more)."""

        job = self._generation
        return job is None or job.finished.wait(timeout)

    # --- execution --------------------------------------------------------------------------------------------

    def tick(self) -> bool:
        """Release, hold and roll up every executing plan. True if anything changed. Errors are logged per plan."""

        changed = False
        for plan in self.plans.list(statuses=RECONCILED_STATUSES):
            try:
                changed |= self._reconcile(plan)
            except Exception as error:  # one broken plan must not stop the others or the loop
                self.log(f"orchid planner: {plan['plan_id']}: reconcile failed: {type(error).__name__}: {error}")
        return changed

    def _reconcile(self, plan: Mapping[str, Any]) -> bool:
        changed = False
        # Topological order (creation order): a hold decided this pass is seen by later tasks of the same pass.
        for _ in range(2):
            tasks = {task["task_id"]: task for task in self.plans.get(plan["plan_id"])["tasks"]}
            moved = False
            for task in tasks.values():
                moved |= self._advance(plan, task, tasks)
                tasks = {t["task_id"]: t for t in self.plans.get(plan["plan_id"])["tasks"]} if moved else tasks
            changed |= moved
            if not moved:
                break
        tasks = list(self.plans.get(plan["plan_id"])["tasks"])
        status, counts, blocking = rollup(tasks)
        reason = None
        if status == "BLOCKED" and blocking is not None:
            node = blocking["node_id"]
            why = str((blocking.get("hold_reason") if blocking["state"] == TaskState.DRAFT.value else None)
                      or blocking.get("state_reason") or "").strip()
            what = "is held" if blocking["state"] == TaskState.DRAFT.value else f"is {blocking['state']}"
            reason = f"node {node} ({blocking['task_id']}) {what}" + (f": {why[:_REASON_CHARS]}" if why else "")
        elif status == "DONE":
            reason = "every task is DONE"
        elif status == "RUNNING":
            reason = f"{counts['done']}/{counts['total']} done"
        if status == "RUNNING" and plan["status"] == "RUNNING":
            reason = plan["status_reason"]  # progress lives in the counts; no event per finished task
        changed |= self.plans.set_rollup(plan["plan_id"], status, reason=reason, counts=counts)
        return changed

    def _advance(self, plan: Mapping[str, Any], task: Mapping[str, Any], tasks: Mapping[str, Mapping[str, Any]]) -> bool:
        if task["state"] != TaskState.DRAFT.value or task["released_at"] is not None:
            return False  # not held: the supervisor (or the owner) has it
        deps = [tasks.get(dep) or self._task(dep) for dep in task["depends_on"]]
        if all(dep["state"] == TaskState.DONE.value for dep in deps):
            base, details, problem = self._release_base(plan, deps)
            if problem is not None:
                return self.plans.set_hold(task["task_id"], f"{DEPENDENCY_NOT_INTEGRATED}: {problem}")
            reason = "dependencies done" if deps else "plan approved"
            if self.plans.release_task(task["task_id"], base, reason=f"{reason}; base {base[:12]}",
                                       details={"plan_id": plan["plan_id"], **details}):
                self.log(f"orchid planner: {task['task_id']} released on {base[:12]} ({details['base_source']})")
                return True
            return False
        failed = next((dep for dep in deps if dep["state"] in FAILED_STATES), None)
        held = next((dep for dep in deps if dep["state"] == TaskState.DRAFT.value and dep.get("hold_reason")), None)
        culprit = failed or held
        if culprit is None:
            return self.plans.set_hold(task["task_id"], None)  # dependencies still running or waiting
        node = culprit.get("node_id") or culprit["task_id"]
        if culprit is failed:
            why, what = str(culprit.get("state_reason") or "").strip(), culprit["state"]
        else:
            why, what = str(culprit.get("hold_reason") or "").strip(), "held"
        reason = (f"{DEPENDENCY_BLOCKED}: depends on {culprit['task_id']} (node {node}), which is {what}"
                  + (f": {why[:_REASON_CHARS]}" if why else ""))
        if self.plans.set_hold(task["task_id"], reason):
            self.log(f"orchid planner: {task['task_id']} held ({reason})")
            return True
        return False

    def _task(self, task_id: str) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        return {"task_id": task_id, "state": task["state"], "state_reason": task["state_reason"], "node_id": None,
                "hold_reason": None}

    def _release_base(
        self, plan: Mapping[str, Any], deps: list[Mapping[str, Any]]
    ) -> tuple[str, dict[str, Any], str | None]:
        """``(base, details, problem)``: where a released task starts. A root starts on the plan's base. A dependent
        starts on the integration branch tip, which must contain every dependency's integrated commit; when it does
        not (a pull-request project: the dependencies' changes are in open PRs, not on the branch), ``problem`` says
        so and the task stays held rather than start without its dependencies' work."""

        base = plan["base_sha"]
        if not deps:
            return base, {"base_source": "plan_base"}, None
        project = self.store.get_project(plan["project_id"])
        # The plan's own branch (its tasks inherit it), not the project's: the dependencies integrated into it.
        repo, branch = project["repo_path"], submission_branch(plan["submission"]["repo"])
        head = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
        tip = head.stdout.strip() if head.returncode == 0 else ""
        integrated = {}
        for dep in deps:
            result = self.store.get_integration_result(dep["task_id"])
            integrated[dep["task_id"]] = result.get("integrated_sha") if result else None
        missing = [task_id for task_id, sha in integrated.items()
                   if not sha or not tip or not _is_ancestor(repo, sha, tip)]
        if missing or not _is_ancestor(repo, base, tip):
            return base, {}, (
                f"the integrated work of {', '.join(missing) or 'the plan base'} is not on {branch} "
                "(pull request integration?), so this task would start without it; plans with dependencies need "
                "local integration. Cancel this task, or plan it again without the dependency"
            )
        return tip, {"base_source": "integrated", "dependencies": integrated}, None
