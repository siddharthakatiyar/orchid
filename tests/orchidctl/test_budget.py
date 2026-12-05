"""Per-task and per-day dollar budgets (docs/BUDGET.md, roadmap Phase 2): enforced from durable cost events."""

from __future__ import annotations

import shlex
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from orchidctl import service
from orchidctl.loop import SupervisorLoop
from policy import BudgetGuard
from policy.budget import task_limit_usd
from policy.model import Budget
from state import StateStore
from supervisor.supervisor import TruthSliceSupervisor
from tests.orchidctl.conftest import assert_valid
from tests.orchidctl.test_loop import TASK, Rig

PROJECT = "example.test-acme-demo"  # slug of the rig's repo URL


@pytest.fixture()
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


def submit(rig: Rig, usd: float | None = None) -> None:
    document = rig.submission()
    if usd is not None:
        document["budget"]["usd"] = usd
    service.submit(rig.ctx, document)
    mirror = rig.ctx.store.get_project(rig.ctx.store.get_task(TASK)["project_id"])["repo_path"]
    import subprocess
    for key, value in (("user.name", "Orchid Test"), ("user.email", "orchid-test@example.invalid")):
        subprocess.run(["git", "-C", mirror, "config", key, value], check=True)


def report_cost(store: StateStore, usd: float, key: str, task_id: str = TASK, *, replay: bool = False) -> None:
    """What the supervisor appends when a provider reports dollars (``_announce_cost``)."""

    evidence = [{"kind": "execution_result", "id": key, "sha256": "0" * 64, "git_sha": None, "path": None}]
    assert replay != store.append_event_once(
        task_id=task_id, event_type="cost_recorded", dedup_key=key, evidence=evidence,
        details={"usd": usd, "input_tokens": 1, "output_tokens": 1, "provider": "p", "model": "m", "role": "implement"})


def loop(rig: Rig, ctx: Any = None) -> SupervisorLoop:
    return SupervisorLoop(ctx or rig.ctx, rig.options, interval=0.05, log=lambda message: None)


def state(ctx: Any) -> dict[str, Any]:
    return ctx.store.get_task(TASK)


def reason_codes(ctx: Any) -> list[tuple[str, str]]:
    page = service.global_event_page(ctx, 0, task_id=TASK)
    assert_valid(page, "event_page")
    return [(e["payload"].get("reason_code"), e["payload"]["reason"]) for e in page["events"] if e["type"] == "blocked"]


# --- the limit: submission, capped by the standing policy -----------------------------------------------------------
def test_the_limit_is_the_submissions_budget_capped_by_the_policy() -> None:
    task = lambda usd: {"contract": {"execution_api": {"budget": {"attempts": 2, **({} if usd is None else {"usd": usd})}}}}
    assert task_limit_usd(task(None), None) is None  # no budget anywhere: nothing to enforce
    assert task_limit_usd(task(5.0), None) == 5.0
    assert task_limit_usd(task(5.0), Budget(max_usd_per_task=2.0)) == 2.0  # the policy caps a larger request
    assert task_limit_usd(task(1.0), Budget(max_usd_per_task=2.0)) == 1.0
    assert task_limit_usd(task(None), Budget(max_usd_per_task=2.0)) == 2.0  # no request: the policy's cap
    assert task_limit_usd(task(None), Budget()) is None  # 0 in the policy means "no cap set"
    assert task_limit_usd({"contract": {"task_id": "legacy"}}, Budget()) is None  # a pre-API ticket has no budget


# --- plan-billed providers are never blocked ---------------------------------------------------------------------------
def test_a_provider_that_reports_no_dollars_is_not_blocked_by_a_dollar_budget(rig: Rig) -> None:
    submit(rig, usd=0.0)  # even a zero-dollar budget: nothing was spent, no estimate was given
    assert loop(rig).tick() == 1 and state(rig.ctx)["state"] == "DONE"
    assert rig.ctx.store.reported_spend_usd(task_id=TASK) == 0.0


# --- exhaustion before dispatch, durable across a restart ---------------------------------------------------------------
def test_an_exhausted_task_is_blocked_visibly_before_any_provider_call_and_stays_so_after_a_restart(rig: Rig) -> None:
    submit(rig, usd=1.0)
    report_cost(rig.ctx.store, 0.6, "inv-1")
    report_cost(rig.ctx.store, 0.6, "inv-2")  # 1.2 of 1.0 reported
    first = loop(rig)
    assert first.tick() == 1
    task = state(rig.ctx)
    assert task["state"] == "BLOCKED" and task["state_reason"].startswith("budget_exhausted: task spent $1.2000 of $1.0000")
    assert rig.ctx.store.list_executions(TASK) == []  # refused before dispatch: no provider call
    (code, reason), = reason_codes(rig.ctx)
    assert code == "budget_cap" and reason.startswith("budget_exhausted")  # the contract's reason_code

    # a new process: no memory, the same picture from the store, and BLOCKED needs intake to move
    again = service.open_context(rig.root)
    assert state(again)["state"] == "BLOCKED" and again.store.reported_spend_usd(task_id=TASK) == pytest.approx(1.2)
    assert loop(rig, again).tick() == 0 and state(again)["state"] == "BLOCKED"


def test_spend_accumulates_across_restarts(rig: Rig) -> None:
    submit(rig, usd=1.0)
    report_cost(rig.ctx.store, 0.6, "inv-1")
    second = service.open_context(rig.root)  # restart between the two reports
    report_cost(second.store, 0.6, "inv-2")
    report_cost(second.store, 0.6, "inv-2", replay=True)  # a replay of the same invocation counts once
    assert second.store.reported_spend_usd(task_id=TASK) == pytest.approx(1.2)
    assert loop(rig, second).tick() == 1 and state(second)["state"] == "BLOCKED"


def test_a_retry_of_an_exhausted_task_stops_again_instead_of_continuing(rig: Rig) -> None:
    submit(rig, usd=1.0)
    report_cost(rig.ctx.store, 1.0, "inv-1")
    runner = loop(rig)
    runner.tick()
    assert state(rig.ctx)["state"] == "BLOCKED"
    result = service.apply_action(rig.ctx, TASK, {
        "schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "r-1", "action": "retry"})
    assert result["accepted"] is True
    runner.tick()
    assert state(rig.ctx)["state"] == "BLOCKED" and rig.ctx.store.list_executions(TASK) == []  # never auto-raised


# --- exhaustion in the middle of a task ---------------------------------------------------------------------------------
def test_a_budget_used_up_by_a_step_stops_the_task_before_the_next_paid_step(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    submit(rig, usd=1.0)
    original = TruthSliceSupervisor._verify

    def costly_step(self: TruthSliceSupervisor, task: Any) -> Any:
        report_cost(self.store, 1.5, "inv-writer")  # the writer's reported cost lands before the reviewer is dispatched
        return original(self, task)

    monkeypatch.setattr(TruthSliceSupervisor, "_verify", costly_step)
    assert loop(rig).tick() == 1
    task = state(rig.ctx)
    assert task["state"] == "BLOCKED" and task["state_reason"].startswith("budget_exhausted")
    roles = [e["role"] for e in rig.ctx.store.list_executions(TASK)]
    assert roles == ["implement"]  # the writer ran; the review was refused
    assert reason_codes(rig.ctx)[-1][0] == "budget_cap"


# --- estimates ----------------------------------------------------------------------------------------------------------
def test_a_conservative_estimate_refuses_a_call_the_remaining_budget_cannot_cover(rig: Rig) -> None:
    submit(rig, usd=1.0)
    report_cost(rig.ctx.store, 0.4, "inv-1")
    task = state(rig.ctx)
    assert BudgetGuard(rig.ctx.store).check(task, "implement") is None  # no estimate: checked after each step
    assert BudgetGuard(rig.ctx.store, estimate=lambda t, role: 0.5).check(task, "implement") is None  # 0.9 <= 1.0
    verdict = BudgetGuard(rig.ctx.store, estimate=lambda t, role: 0.7).check(task, "implement")
    assert verdict is not None and verdict.scope == "task" and "estimated at $0.7000" in verdict.reason
    assert BudgetGuard(rig.ctx.store, estimate=lambda t, role: float("nan")).check(task, "implement") is None
    assert BudgetGuard(rig.ctx.store, estimate=lambda t, role: None).check(task, "implement") is None  # plan-billed


# --- the standing policy ------------------------------------------------------------------------------------------------
def _policy(rig: Rig, **budget: float) -> None:
    ticket = rig.fixture.ticket
    service.policy_set(rig.ctx, PROJECT, {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "allowed_commands": ["git status"],
        "test_commands": [shlex.join(ticket["required_tests"][0]["command"])], "max_runtime_seconds": 1800,
        "budget": budget})


def test_the_standing_policy_caps_a_larger_submission_and_the_loop_applies_it(rig: Rig) -> None:
    _policy(rig, max_usd_per_task=0.5, max_usd_per_day=5.0)
    submit(rig, usd=100.0)
    guard = service.budget_guard_for(rig.ctx, PROJECT)
    assert guard.policy == Budget(0.5, 5.0)
    report_cost(rig.ctx.store, 0.5, "inv-1")
    assert loop(rig).tick() == 1
    assert state(rig.ctx)["state"] == "BLOCKED" and "of $0.5000" in state(rig.ctx)["state_reason"]


def test_a_daily_cap_per_project_blocks_every_task_of_the_day_and_resets_at_midnight_utc(rig: Rig) -> None:
    _policy(rig, max_usd_per_task=1.0, max_usd_per_day=2.0)
    submit(rig)
    document = rig.submission("DEMO-2")
    service.submit(rig.ctx, document)
    other = "DEMO-2-r1"
    report_cost(rig.ctx.store, 1.0, "a-1", task_id=other)
    report_cost(rig.ctx.store, 1.0, "a-2", task_id=other)  # the project spent its 2.0 today, on the other task
    store = rig.ctx.store
    guard = service.budget_guard_for(rig.ctx, PROJECT)
    verdict = guard.check(store.get_task(TASK), "implement")
    assert verdict is not None and verdict.scope == "day" and "daily cap" in verdict.reason
    assert loop(rig).tick() >= 1
    assert state(rig.ctx)["state"] == "BLOCKED" and "daily cap" in state(rig.ctx)["state_reason"]
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    guard.now = lambda: tomorrow  # the next UTC day: yesterday's spend no longer counts
    assert guard.check(store.get_task(TASK), "implement") is None
