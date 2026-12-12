"""The plan executor: level-triggered reconcile of plans, run by the supervisor loop on every pass (docs/PLANNER.md).

It keeps no state of its own; every pass reads the plans and their tasks from the store:

* a GENERATING plan gets its draft from the ``plan`` role (when the loop has a planner for the project);
* a task of an approved plan is held in DRAFT until every dependency is DONE, then released (``READY``) on the tip its
  dependencies were integrated into, so it builds on their work;
* a held task whose dependency is BLOCKED, ESCALATED or CANCELLED becomes ``BLOCKED`` with a reason naming that
  dependency (``dependency_blocked: ...``); it is released all the same once the dependency is DONE after all (an owner
  ``retry`` of the failed task), since it never ran;
* the plan's status is rolled up from its tasks (RUNNING, BLOCKED, DONE), one ``plan_status_changed`` event per change.

A restart loses nothing: the next pass sees the same tasks and makes the same decisions, and every step is one store
transaction that checks its own precondition, so a step is never applied twice.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from state import StateStore, TaskState

from .generate import MAX_GENERATION_ATTEMPTS, GatewayPlanner, generate
from .model import DEPENDENCY_BLOCKED, EXECUTING_STATUSES, DraftCheck
from .store import FAILED_STATES, PlanStore, is_dependency_blocked, rollup

PlannerFor = Callable[[str], "GatewayPlanner | None"]
_REASON_CHARS = 300


def _git(repo: str | Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False, timeout=60)


def _is_ancestor(repo: str | Path, ancestor: str, descendant: str) -> bool:
    return _git(repo, "merge-base", "--is-ancestor", ancestor, descendant).returncode == 0


class PlanExecutor:
    def __init__(
        self, store: StateStore, *, checkout_root: Path, validate: Callable[[Mapping[str, Any], Any, int], DraftCheck],
        log: Callable[[str], None] = lambda message: None,
    ) -> None:
        self.store = store
        self.plans = PlanStore(store)
        self.checkout_root = Path(checkout_root)
        self.validate = validate  # (plan, draft, revision) -> DraftCheck
        self.log = log
        self._no_planner_logged: set[str] = set()

    # --- generation -------------------------------------------------------------------------------------------

    def generate_pending(self, planner_for: PlannerFor | None) -> bool:
        """Run the plan role for every GENERATING plan that has a planner. True if any plan changed."""

        changed = False
        for plan in self.plans.list(status="GENERATING"):
            planner = planner_for(plan["project_id"]) if planner_for is not None else None
            if planner is None:
                if plan["plan_id"] not in self._no_planner_logged:
                    self._no_planner_logged.add(plan["plan_id"])
                    self.log(f"orchid planner: {plan['plan_id']} waits: no plan role is configured for this loop")
                continue
            changed |= self.generate_one(plan, planner)
        return changed

    def generate_one(self, plan: Mapping[str, Any], planner: GatewayPlanner) -> bool:
        plan_id, revision = plan["plan_id"], plan["revision"]
        current = next(item for item in plan["revisions"] if item["revision"] == revision)
        previous = next(
            (item["draft"] for item in reversed(plan["revisions"]) if item["revision"] < revision and item["draft"]),
            None,
        )
        project = self.store.get_project(plan["project_id"])
        outcome = generate(
            planner, plan, revision, repository=Path(project["repo_path"]), checkout_root=self.checkout_root,
            begin_attempt=lambda: self.plans.begin_generation(plan_id, revision, max_attempts=MAX_GENERATION_ATTEMPTS),
            validate=lambda draft: self.validate(plan, draft, revision),
            owner_notes=current["owner_notes"], previous_plan=previous,
        )
        if outcome is None:
            # Every attempt was spent before this pass (a crash or restart mid-run): fail clearly, never a third run.
            reason = (f"plan generation was interrupted after {current['generation_attempts']} attempt(s); "
                      "revise the plan to try again")
            return self.plans.finish_generation(plan_id, revision, check=None, reason=reason)
        finished = self.plans.finish_generation(plan_id, revision, check=outcome.check, reason=outcome.reason)
        self.log(f"orchid planner: {plan_id} r{revision} -> "
                 + ("DRAFT" if outcome.check is not None else f"FAILED ({outcome.reason})"))
        return finished

    # --- execution --------------------------------------------------------------------------------------------

    def tick(self) -> bool:
        """Release, block and roll up every executing plan. True if anything changed. Errors are logged per plan."""

        changed = False
        for plan in self.plans.list(statuses=sorted(EXECUTING_STATUSES)):
            try:
                changed |= self._reconcile(plan)
            except Exception as error:  # one broken plan must not stop the others or the loop
                self.log(f"orchid planner: {plan['plan_id']}: reconcile failed: {type(error).__name__}: {error}")
        return changed

    def _reconcile(self, plan: Mapping[str, Any]) -> bool:
        changed = False
        # Topological order (creation order): a block or release decided this pass is seen by later tasks of the pass.
        for _ in range(2):
            tasks = {task["task_id"]: task for task in self.plans.get(plan["plan_id"])["tasks"]}
            moved = False
            for task in tasks.values():
                moved |= self._advance(plan, task, tasks)
            changed |= moved
            if not moved:
                break
        tasks = list(self.plans.get(plan["plan_id"])["tasks"])
        status, counts, blocking = rollup(tasks)
        reason = None
        if status == "BLOCKED" and blocking is not None:
            node = blocking["node_id"]
            why = str(blocking.get("state_reason") or "").strip()
            reason = f"node {node} ({blocking['task_id']}) is {blocking['state']}" + (
                f": {why[:_REASON_CHARS]}" if why else "")
        elif status == "DONE":
            reason = "every task is DONE"
        elif status == "RUNNING":
            reason = f"{counts['done']}/{counts['total']} done"
        if status == "RUNNING" and plan["status"] == "RUNNING":
            reason = plan["status_reason"]  # progress lives in the counts; no event per finished task
        changed |= self.plans.set_rollup(plan["plan_id"], status, reason=reason, counts=counts)
        return changed

    def _advance(self, plan: Mapping[str, Any], task: Mapping[str, Any], tasks: Mapping[str, Mapping[str, Any]]) -> bool:
        held = task["state"] == TaskState.DRAFT.value or is_dependency_blocked(task)
        if not held:
            return False
        deps = [tasks.get(dep) or self._task(dep) for dep in task["depends_on"]]
        if all(dep["state"] == TaskState.DONE.value for dep in deps):
            base, details = self._release_base(plan, deps)
            reason = "dependencies done" if deps else "plan approved"
            if self.plans.release_task(task["task_id"], base, reason=f"{reason}; base {base[:12]}",
                                       details={"plan_id": plan["plan_id"], **details}):
                self.log(f"orchid planner: {task['task_id']} released on {base[:12]} ({details['base_source']})")
                return True
            return False
        if task["state"] != TaskState.DRAFT.value:
            return False  # already blocked for a dependency; released once the dependencies are DONE
        failed = next((dep for dep in deps if dep["state"] in FAILED_STATES), None)
        if failed is None:
            return False  # dependencies still running or waiting
        node = failed.get("node_id") or failed["task_id"]
        why = str(failed.get("state_reason") or "").strip()
        reason = (f"{DEPENDENCY_BLOCKED}: depends on {failed['task_id']} (node {node}), which is {failed['state']}"
                  + (f": {why[:_REASON_CHARS]}" if why else ""))
        if self.plans.block_task(task["task_id"], reason):
            self.log(f"orchid planner: {task['task_id']} -> BLOCKED ({reason})")
            return True
        return False

    def _task(self, task_id: str) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        return {"task_id": task_id, "state": task["state"], "state_reason": task["state_reason"], "node_id": None}

    def _release_base(self, plan: Mapping[str, Any], deps: list[Mapping[str, Any]]) -> tuple[str, dict[str, Any]]:
        """Where a released task starts: the plan's base for a root; for a dependent, the integration branch tip when
        it contains every dependency's integrated commit (local fast-forward integration), else the plan's base (a
        pull-request project: the dependencies' changes are in open PRs, not on the branch yet)."""

        base = plan["base_sha"]
        if not deps:
            return base, {"base_source": "plan_base"}
        project = self.store.get_project(plan["project_id"])
        repo = project["repo_path"]
        head = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{project['default_branch']}^{{commit}}")
        tip = head.stdout.strip() if head.returncode == 0 else ""
        integrated = []
        for dep in deps:
            result = self.store.get_integration_result(dep["task_id"])
            integrated.append(result.get("integrated_sha") if result else None)
        if tip and all(integrated) and _is_ancestor(repo, base, tip) and all(
            _is_ancestor(repo, sha, tip) for sha in integrated
        ):
            return tip, {"base_source": "integrated", "dependencies": {
                dep["task_id"]: sha for dep, sha in zip(deps, integrated)}}
        return base, {"base_source": "plan_base",
                      "note": "a dependency's integrated commit is not on the integration branch (pull request mode?)"}
