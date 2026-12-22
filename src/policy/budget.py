"""Orchid admission uses the actual billing route, durable time and reserved plus reported spend.

Explicitly approved T3 estimates can be reserved. Ordinary forecasts never authorize spending. Subscription and deterministic offline routes are explicit.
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
# give one. An estimate is advisory only.
Estimator = Callable[[Mapping[str, Any], str], "float | None"]


@dataclass(frozen=True)
class BudgetVerdict:
    """A refusal: which cap, what it is, what was spent, and the estimate that did not fit (if any)."""

    scope: str
    limit_usd: float = 0.0
    spent_usd: float = 0.0
    estimate_usd: float | None = None
    message: str = ""

    @property
    def reason(self) -> str:
        why = self.message or (
            f"project spent ${self.spent_usd:.4f} of its ${self.limit_usd:.4f} daily cap" if self.scope == "day"
            else f"{self.scope} spent ${self.spent_usd:.4f} of ${self.limit_usd:.4f} including reservations"
        )
        if self.estimate_usd is not None:
            why += f", the next call is estimated at ${self.estimate_usd:.4f}"
        return f"{REASON_PREFIX}: {why} ({self.scope} budget)"


class BudgetStop(Exception):
    """Refuse a dispatch without spending or consuming another fallback."""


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


def _amount(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def remaining_seconds(task: Mapping[str, Any], now: datetime) -> float | None:
    """One clock from first attempt, including retries, revisions, waiting and restarts."""
    budget = ((task.get("contract") or {}).get("execution_api") or {}).get("budget", {})
    limit = budget.get("wall_clock_seconds")
    if not limit:
        return None
    attempts = task.get("attempts") or []
    if not attempts:
        return float(limit)
    start = datetime.fromisoformat(attempts[0]["started_at"].replace("Z", "+00:00"))
    return max(0.0, min(float(limit), limit - (now - start).total_seconds()))


class BudgetGuard:
    """Answers "may this task make another paid call?" from durable state. Holds no spend of its own."""

    def __init__(
        self, store: Any, policy: Budget | None = None, *, estimate: Estimator | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store, self.policy, self.estimate, self.now = store, policy, estimate, now

    def _midnight(self) -> str:
        now = self.now()
        if now.utcoffset() is None:
            raise ValueError("budget clock must be timezone-aware")
        return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def check(self, task: Mapping[str, Any], role: str, *, billing_mode: str = "unknown") -> BudgetVerdict | None:
        """A decision for an unmetered call, or a non-authorizing early check before a route is selected."""
        return self._decide(task, role, billing_mode, None)

    def reserve(self, task: Mapping[str, Any], role: str, invocation: str, *, billing_mode: str,
                bound_usd: float | None = None, approved_estimate: float | None = None) -> BudgetVerdict | None:
        """Reserve a provider bound or approved estimate under a single SQLite write lock. Never reuse an invocation ID."""
        if billing_mode in ("subscription", "offline"):
            return self.check(task, role, billing_mode=billing_mode)
        estimated = bound_usd is None and approved_estimate is not None
        if estimated:
            bound_usd = approved_estimate
        if billing_mode != "api" or not invocation or not _amount(bound_usd) or not bound_usd:
            return BudgetVerdict("call", message="no verified unmetered route or provider-enforced paid-call bound")
        return self._decide(task, role, billing_mode, (invocation, bound_usd), estimated=estimated)

    def _decide(self, task: Mapping[str, Any], role: str, billing: str,
                reservation: tuple[str, float] | None, *, estimated: bool = False) -> BudgetVerdict | None:
        task_cap = task_limit_usd(task, self.policy)
        daily = (self.policy.max_usd_per_day or None) if self.policy else None
        estimate = self.estimate(task, role) if self.estimate else None
        estimate = estimate if _amount(estimate) else None
        if remaining_seconds(task, self.now()) == 0:
            return BudgetVerdict("time", message="wall clock expired since first attempt")
        if task_cap is None and daily is None and not task["contract"].get("plan") and billing in {"precheck", "subscription", "offline"}:
            return None

        def decide(window: dict[str, Any]) -> BudgetVerdict | None:
            if window["duplicate"]:
                return BudgetVerdict("call", message="this invocation already has a reservation")
            for scope, limit in (("task", task_cap), ("day", daily), ("plan", window["plan_cap"])):
                if limit is None:
                    continue
                spent = window[scope]
                if spent > 0 and spent >= limit or estimate is not None and spent + estimate > limit:
                    return BudgetVerdict(scope, limit, spent, estimate)
                if reservation and spent + reservation[1] > limit:
                    return BudgetVerdict(scope, limit, spent, message=f"the paid-call reservation exceeds the remaining {scope} allowance")
            if reservation:
                if (task_cap is None and not (estimated and self.policy is not None)) or (window["plan_id"] and window["plan_cap"] is None):
                    return BudgetVerdict("call", message="paid work needs a task allowance and a shared ceiling for plan children")
            elif billing not in {"precheck", "subscription", "offline"}:
                return BudgetVerdict("call", message="unknown or paid billing needs a bounded reservation")
            return None

        return self.store.budget_window(str(task["id"]), midnight=self._midnight(), decide=decide, reservation=reservation)
