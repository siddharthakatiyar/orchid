"""Per-task and per-day dollar budgets (docs/BUDGET.md).

The budget of a task is the submission's ``budget.usd``, capped by the project's standing policy
(``budget.max_usd_per_task``; ``0`` there means "no cap set", the default). ``budget.max_usd_per_day`` optionally caps
what a project spends in one UTC day. Spend is the sum of the provider-reported ``cost_recorded`` events, read from the
durable event log on every check: nothing is cached, so a restart changes nothing, and a provider that reports no dollars
(a plan or subscription route) never adds to it and is never stopped by a dollar budget.

The guard decides; the supervisor acts on it (``BLOCKED`` with a ``budget_exhausted`` reason, never an auto-raise).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable, Mapping

from .model import Budget

REASON_PREFIX = "budget_exhausted"
CONTRACT_REASON_CODE = "budget_cap"  # contracts/execution-api.v1.json, `budget`: the reason_code clients see

# ``estimate(task, role)``: a conservative dollar estimate of the next paid call, or ``None`` when the provider cannot
# give one (then the budget is enforced after each step instead).
Estimator = Callable[[Mapping[str, Any], str], "float | None"]


@dataclass(frozen=True)
class BudgetVerdict:
    """A refusal: which cap, what it is, what was spent, and the estimate that did not fit (if any)."""

    scope: str  # "task" or "day"
    limit_usd: float
    spent_usd: float
    estimate_usd: float | None = None

    @property
    def reason(self) -> str:
        why = f"task spent ${self.spent_usd:.4f} of ${self.limit_usd:.4f}" if self.scope == "task" else (
            f"project spent ${self.spent_usd:.4f} of its ${self.limit_usd:.4f} daily cap"
        )
        if self.estimate_usd is not None:
            why += f"; the next call is estimated at ${self.estimate_usd:.4f}"
        return f"{REASON_PREFIX}: {why} ({self.scope} budget)"


def task_limit_usd(task: Mapping[str, Any], policy: Budget | None) -> float | None:
    """The task's dollar ceiling: the lower of the submission's ``budget.usd`` and the policy's per-task cap."""

    limits: list[float] = []
    submission = (task.get("contract") or {}).get("execution_api") or {}
    usd = (submission.get("budget") or {}).get("usd")
    if isinstance(usd, (int, float)) and not isinstance(usd, bool) and math.isfinite(usd) and usd >= 0:
        limits.append(float(usd))  # an explicit 0 is a real ceiling: no paid spend
    if policy is not None and policy.max_usd_per_task > 0:
        limits.append(float(policy.max_usd_per_task))
    return min(limits) if limits else None


def _exhausted(limit: float, spent: float, estimate: float | None) -> bool:
    if estimate is not None:
        return spent + estimate > limit  # the next call cannot be covered by what remains
    return spent > 0 and spent >= limit  # no estimate: stop once the reported spend has used the budget up


class BudgetGuard:
    """Answers "may this task make another paid call?" from durable state. Holds no spend of its own."""

    def __init__(
        self, store: Any, policy: Budget | None = None, *, estimate: Estimator | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store, self.policy, self.estimate, self.now = store, policy, estimate, now

    def check(self, task: Mapping[str, Any], role: str) -> BudgetVerdict | None:
        task_id = str(task["id"])
        estimate = self.estimate(task, role) if self.estimate is not None else None
        if estimate is not None and (isinstance(estimate, bool) or not math.isfinite(estimate) or estimate < 0):
            estimate = None  # a malformed estimate is no estimate; the after-step check still applies
        limit = task_limit_usd(task, self.policy)
        if limit is not None:
            spent = self.store.reported_spend_usd(task_id=task_id)
            if _exhausted(limit, spent, estimate):
                return BudgetVerdict("task", limit, spent, estimate)
        if self.policy is not None and self.policy.max_usd_per_day > 0:
            now = self.now()
            if now.utcoffset() is None:
                raise ValueError("budget clock must be timezone-aware")
            midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
            spent = self.store.reported_spend_usd(
                project_id=str(task["project_id"]), since=midnight.isoformat(timespec="microseconds").replace("+00:00", "Z")
            )
            if _exhausted(float(self.policy.max_usd_per_day), spent, estimate):
                return BudgetVerdict("day", float(self.policy.max_usd_per_day), spent, estimate)
        return None
