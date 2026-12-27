"""Per-task and per-day dollar budgets (docs/BUDGET.md, roadmap Phase 2): enforced from durable cost events."""

from __future__ import annotations

import shlex
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from config import canonical_json_bytes, sha256_hex
from config.schema import LogicalRole, RetryableFailureKind
from contracts.worker import ProviderUsage
from orchidctl import service
from orchidctl.loop import SupervisorLoop
from policy import BudgetGuard
from policy.budget import task_limit_usd
from policy.model import Budget, PolicyError, parse_policy
from providers import AdapterStatus, DeterministicMockProvider, ProviderGateway, RawAdapterOutcome
from state import StateStore
from supervisor.supervisor import SupervisorCrash, TruthSliceSupervisor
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
    blocks = [a for a in rig.ctx.store.list_actions(TASK) if a["kind"] == "BLOCK_TASK"]
    assert [a["status"] for a in blocks] == ["applied", "applied"]
    assert len({a["idempotency_key"] for a in blocks}) == 2


def test_stop_all_can_win_the_race_to_block_an_exhausted_retry(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    submit(rig, usd=1.0)
    report_cost(rig.ctx.store, 1.0, "inv-1")
    runner = loop(rig)
    assert runner.tick() == 1 and state(rig.ctx)["state"] == "BLOCKED"
    result = service.apply_action(rig.ctx, TASK, {
        "schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "retry",
        "action": "retry",
    })
    assert result["accepted"]
    plan_action = TruthSliceSupervisor._plan_action

    def stop_before_transition(self, *args, **kwargs):
        action = plan_action(self, *args, **kwargs)
        if action["kind"] == "BLOCK_TASK":
            self.stop_all()
        return action

    monkeypatch.setattr(TruthSliceSupervisor, "_plan_action", stop_before_transition)
    assert runner.tick() == 1 and state(rig.ctx)["state"] == "CANCELLED"
    blocks = [a for a in rig.ctx.store.list_actions(TASK) if a["kind"] == "BLOCK_TASK"]
    assert [(a["status"], a["details"].get("outcome")) for a in blocks] == [
        ("applied", None), ("failed", "STOP_ALL"),
    ]


# --- exhaustion in the middle of a task ---------------------------------------------------------------------------------
@pytest.mark.parametrize("action", ["retry", "revise"])
def test_budget_refuses_review_and_blocks_again_after_owner_intake(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    submit(rig, usd=1.0)
    original = TruthSliceSupervisor._verify

    def costly_step(self: TruthSliceSupervisor, task: Any) -> Any:
        report_cost(self.store, 1.5, "inv-writer")  # the writer's reported cost lands before the reviewer is dispatched
        return original(self, task)

    monkeypatch.setattr(TruthSliceSupervisor, "_verify", costly_step)
    runner = loop(rig)
    assert runner.tick() == 1
    task = state(rig.ctx)
    assert task["state"] == "BLOCKED" and task["state_reason"].startswith("budget_exhausted")
    roles = [e["role"] for e in rig.ctx.store.list_executions(TASK)]
    assert roles == ["implement"]  # the writer ran; the review was refused
    assert reason_codes(rig.ctx)[-1][0] == "budget_cap"
    response = service.apply_action(rig.ctx, TASK, {
        "schema_version": "orchid.execution-api/v1", "kind": "action_request",
        "idempotency_key": "follow-up", "action": action,
        **({"feedback": "Tighten the implementation."} if action == "revise" else {}),
    })
    assert response["accepted"] and state(rig.ctx)["state"] == "BLOCKED"
    assert runner.tick() == 1
    assert state(rig.ctx)["state"] == "BLOCKED"
    assert state(rig.ctx)["state_reason"] == task["state_reason"]
    assert [e["role"] for e in rig.ctx.store.list_executions(TASK)] == ["implement"]
    blocks = [a for a in rig.ctx.store.list_actions(TASK) if a["kind"] == "BLOCK_TASK"]
    assert [(a["from_state"], a["status"]) for a in blocks] == [("REVIEW", "applied"), ("READY", "applied")]


@pytest.mark.parametrize(("retry_limit", "cost", "estimate"), [
    (3, 1.5, None),  # an eligible retry would exceed the budget
    (1, 1.5, None),  # budget exhaustion takes precedence over route exhaustion
    (3, 0.6, 0.5),  # an estimate can refuse a retry even before the cap is reached
])
def test_configured_timeout_cannot_spend_past_the_budget_in_the_retry_loop(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, retry_limit: int, cost: float, estimate: float | None,
) -> None:
    submit(rig, usd=1.0)
    calls = []

    def timeout(self, request, cancellation, environment):
        calls.append(request.invocation_id)
        return RawAdapterOutcome(
            AdapterStatus.TIMED_OUT, "2026-08-31T00:00:00Z", "2026-08-31T00:00:01Z",
            timed_out=True, safe_error_code="timeout",
            native_usage=ProviderUsage(cost_usd=cost, provider_reported=True),
        )

    monkeypatch.setattr(DeterministicMockProvider, "invoke_raw_with_environment", timeout)
    configured = rig.fixture.configured_execution(rig.ctx.store)
    roles = dict(configured.resolved.config.roles)
    role = roles[LogicalRole.IMPLEMENTATION_WORKER]
    roles[LogicalRole.IMPLEMENTATION_WORKER] = replace(role, retries=replace(
        role.retries,
        max_invocations_per_candidate=retry_limit,
        max_total_invocations=retry_limit,
        retryable_failure_kinds=frozenset({RetryableFailureKind.TIMEOUT}),
    ))
    projects = configured.resolved.config.projects
    config = replace(
        configured.resolved.config, roles=roles,
        projects=replace(projects, entries={**projects.entries, PROJECT: projects.entries["truth-slice-demo"]}),
    )
    configured.resolved = replace(
        configured.resolved, config=config, resolved_config_hash=sha256_hex(canonical_json_bytes(config)),
    )
    if estimate is not None:
        monkeypatch.setattr(service, "budget_guard_for", lambda ctx, project: BudgetGuard(
            ctx.store, estimate=lambda task, role: estimate,
        ))
    messages = []
    runner = SupervisorLoop(
        rig.ctx, lambda ctx, project: {"configured_execution": configured},
        interval=0.05, log=messages.append,
    )
    assert runner.tick() == 1
    assert len(calls) == 1, messages
    assert rig.ctx.store.reported_spend_usd(task_id=TASK) == pytest.approx(cost)
    assert state(rig.ctx)["state"] == "BLOCKED"
    (code, reason), = reason_codes(rig.ctx)
    assert code == "budget_cap" and reason.startswith("budget_exhausted")
    if estimate is not None:
        assert "estimated at $0.5000" in reason


@pytest.mark.parametrize("recover", [False, True], ids=["fresh", "recovered"])
def test_legacy_gateway_records_cost_and_blocks_the_next_paid_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, recover: bool,
) -> None:
    submit(rig, usd=1.0)
    invoke = ProviderGateway.invoke
    calls = []

    def costly_implementation(self, request, cancellation):
        calls.append(request.worker.role)
        result = invoke(self, request, cancellation)
        if request.worker.role == "implement":
            return replace(result, usage=ProviderUsage(2, 3, cost_usd=1.5, provider_reported=True))
        return result

    monkeypatch.setattr(ProviderGateway, "invoke", costly_implementation)
    if recover:
        invoke_or_recover = TruthSliceSupervisor._invoke_or_recover

        def crash_after_result(self, *args, **kwargs):
            invoke_or_recover(self, *args, **kwargs)
            raise SupervisorCrash("restart after persisting the legacy result")

        with monkeypatch.context() as patch:
            # Recreate a result persisted before legacy invocations recorded cost events.
            patch.setattr(TruthSliceSupervisor, "_announce_cost", lambda *args, **kwargs: None)
            patch.setattr(TruthSliceSupervisor, "_invoke_or_recover", crash_after_result)
            assert loop(rig).tick() == 1 and state(rig.ctx)["state"] == "RUNNING"
        assert rig.ctx.store.reported_spend_usd(task_id=TASK) == 0.0

    resumed = loop(rig)
    if recover:  # The first crash persisted a retry time. Simulate the end of backoff on the restarted loop.
        assert resumed.pending() == []
        clock = resumed.clock
        resumed.clock = lambda: clock() + 300
    assert resumed.tick() == 1
    assert state(rig.ctx)["state"] == "BLOCKED"
    assert calls == ["implement"]
    assert [e["role"] for e in rig.ctx.store.list_executions(TASK)] == ["implement"]
    assert rig.ctx.store.reported_spend_usd(task_id=TASK) == 1.5


# --- estimates ----------------------------------------------------------------------------------------------------------
def test_a_conservative_estimate_refuses_a_call_the_remaining_budget_cannot_cover(rig: Rig) -> None:
    submit(rig, usd=1.0)
    report_cost(rig.ctx.store, 0.4, "inv-1")
    task = state(rig.ctx)
    assert BudgetGuard(rig.ctx.store).check(task, "implement").scope == "call"  # billing is unknown
    assert BudgetGuard(rig.ctx.store, estimate=lambda t, role: 0.5).check(task, "implement", billing_mode="precheck") is None  # advisory only
    verdict = BudgetGuard(rig.ctx.store, estimate=lambda t, role: 0.7).check(task, "implement")
    assert verdict is not None and verdict.scope == "task" and "estimated at $0.7000" in verdict.reason
    assert BudgetGuard(rig.ctx.store, estimate=lambda t, role: float("nan")).check(task, "implement").scope == "call"
    assert BudgetGuard(rig.ctx.store, estimate=lambda t, role: None).check(task, "implement", billing_mode="subscription") is None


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
    assert guard.check(store.get_task(TASK), "implement", billing_mode="subscription") is None


def test_daily_budget_rejects_a_naive_clock(rig: Rig) -> None:
    submit(rig)
    guard = BudgetGuard(rig.ctx.store, Budget(max_usd_per_day=1.0), now=lambda: datetime(2026, 8, 31))
    with pytest.raises(ValueError, match="timezone-aware"):
        guard.check(state(rig.ctx), "implement")


@pytest.mark.parametrize("field", ["max_usd_per_task", "max_usd_per_day"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_policy_budget_limits_must_be_finite(field: str, value: float) -> None:
    with pytest.raises(PolicyError, match=rf"budget\.{field}.*finite"):
        parse_policy({"max_runtime_seconds": 30, "budget": {field: value}})


@pytest.mark.parametrize("cap", [None, 0.0, 1.0])
def test_metered_or_unknown_route_cannot_spend_based_on_a_guess(rig: Rig, monkeypatch, cap) -> None:
    submit(rig, usd=cap)
    guard = BudgetGuard(rig.ctx.store, estimate=lambda *_: 0.0)
    for mode in ("api", "unknown"):
        assert guard.reserve(state(rig.ctx), "implement", "no-bound", billing_mode=mode).scope == "call"
    assert guard.check(state(rig.ctx), "implement", billing_mode="subscription") is None
    if not cap:
        assert guard.reserve(state(rig.ctx), "implement", "bounded", billing_mode="api", bound_usd=0.1)
    monkeypatch.setattr(ProviderGateway, "billing_mode", lambda *_: "api")
    monkeypatch.setattr(ProviderGateway, "invoke", lambda *_: pytest.fail("unbounded metered call"))
    assert loop(rig).tick() == 1
    assert state(rig.ctx)["state"] == "BLOCKED"
    assert "bound" in state(rig.ctx)["state_reason"]


def test_reservations_survive_restart_rollover_unknown_usage_and_duplicate_claims(rig: Rig):
    submit(rig, usd=1)
    store = rig.ctx.store
    guard = BudgetGuard(store, Budget(max_usd_per_day=0.8))
    assert not guard.reserve(state(rig.ctx), "implement", "first", billing_mode="api", bound_usd=0.6)
    restart = service.open_context(rig.root)
    later = BudgetGuard(restart.store, guard.policy, now=lambda: datetime.now(UTC) + timedelta(days=1))
    assert later.reserve(state(restart), "implement", "first", billing_mode="api", bound_usd=0.6).scope == "call"
    assert later.reserve(state(restart), "review", "second", billing_mode="api", bound_usd=0.3).scope == "day"
    report_cost(store, 0.2, "first")
    assert not later.reserve(state(restart), "review", "second", billing_mode="api", bound_usd=0.7)
    assert guard.reserve(state(restart), "review", "third", billing_mode="api", bound_usd=0.2).scope == "task"


def test_wall_clock_survives_restart_and_stops_review(rig: Rig, monkeypatch):
    document = rig.submission()
    document["budget"]["wall_clock_seconds"] = 60
    service.submit(rig.ctx, document)
    original = ProviderGateway.invoke
    calls = []
    def advance(self, request, cancellation):
        calls.append(request.worker.role)
        result = original(self, request, cancellation)
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(rig.ctx.store.database_path)) as conn, conn:
            conn.execute("UPDATE task_attempts SET started_at='2000-01-01T00:00:00Z' WHERE task_id=?", (TASK,))
        return result
    monkeypatch.setattr(ProviderGateway, "invoke", advance)
    assert loop(rig).tick() == 1
    again = service.open_context(rig.root)
    task = service.task_document(again, TASK)
    assert task["state"] == "BLOCKED" and calls == ["implement"]
    assert task["budget_status"]["remaining_seconds"] == 0 and "wall clock" in task["budget_status"]["stop_reason"]
    assert_valid(task, "task")


def test_task_budget_discloses_unsettled_and_over_estimate_attempts(rig: Rig):
    submit(rig, usd=1)
    guard = BudgetGuard(rig.ctx.store)
    assert not guard.reserve(state(rig.ctx), "implement", "paid", billing_mode="api", approved_estimate=0.3)
    doc = service.task_document(rig.ctx, TASK)
    assert_valid(doc, "task")
    assert doc["budget_status"]["metered_attempts"] == [
        {"invocation_id": "paid", "estimated_usd": 0.3, "reported_usd": None}
    ]
    report_cost(rig.ctx.store, 1.2, "paid")
    doc = service.task_document(rig.ctx, TASK)
    assert_valid(doc, "task")
    assert doc["budget_status"]["metered_attempts"][0]["reported_usd"] == 1.2
    assert guard.reserve(state(rig.ctx), "review", "next", billing_mode="api", approved_estimate=0.1).scope == "task"


@pytest.mark.parametrize("limit, scope", [(0, "task"), (None, "day")])
def test_t3_estimated_spend_respects_independent_limits(rig: Rig, limit, scope):
    submit(rig, usd=limit)
    guard = BudgetGuard(rig.ctx.store, Budget(max_usd_per_day=1))
    task = state(rig.ctx)
    if limit is None:
        assert guard.reserve(task, "implement", "first", billing_mode="api", approved_estimate=0.6) is None
    assert guard.reserve(task, "implement", "next", billing_mode="api", approved_estimate=0.5).scope == scope
