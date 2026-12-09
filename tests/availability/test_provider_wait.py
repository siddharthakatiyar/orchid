"""PROVIDER_WAIT end to end with the mock provider and a fake clock."""

from __future__ import annotations

from datetime import timedelta

import pytest

from contracts.limits import LimitKind, LimitSignal, format_utc
from state import StateStore
from state.availability import AvailabilityState, AvailabilityStore, ProbeResult
from supervisor.demo import create_demo_fixture
from supervisor.provider_wait import ProviderWaitReconciler, RawOutcomeProber
from tests.availability.helpers import (
    EVIDENCE, JITTER, PROVIDER, T0, FakeClock, ScriptedProber, limited, limited_mock_factory,
)

TASK = "TS-0001"
RESET = timedelta(hours=5)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def fixture(tmp_path):
    return create_demo_fixture(tmp_path / "fixture")


def limited_run(fixture, clock, **limit):
    """Run the ticket once against a provider that reports a limit."""

    plan = {"summary": "limited", "outcome": "SESSION_LIMIT", "failure_reason": "usage_limit",
            "limit_kind": "usage_window", **limit}
    supervisor = fixture.configured_supervisor(worker_plan=plan, adapter_factory=limited_mock_factory(clock))
    supervisor.availability.clock = clock.now
    supervisor.availability.jitter = lambda: JITTER
    return supervisor, supervisor.run(fixture.ticket)


def reconciler(fixture, clock, prober, **kwargs):
    tracker = AvailabilityStore(StateStore(fixture.database), clock=clock.now, jitter=lambda: JITTER)
    return ProviderWaitReconciler(tracker, prober, **kwargs), tracker


def resume_with_real_supervisor(fixture, clock):
    def resume(task):
        supervisor = fixture.configured_supervisor()  # the provider answers normally now
        supervisor.availability.clock = clock.now
        outcomes.append(supervisor.run(task["contract"]))

    outcomes: list = []
    return resume, outcomes


def events(store, event_type=None):
    return [e for e in store.list_events(task_id=TASK) if event_type in (None, e["event_type"])]


# --- a limit hit moves the task to PROVIDER_WAIT --------------------------------------------------
def test_limit_hit_parks_the_task_and_records_the_availability(fixture, clock):
    _, outcome = limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    store = StateStore(fixture.database)
    task = store.get_task(TASK)

    assert outcome.state == "PROVIDER_WAIT"
    assert task["state"] == "PROVIDER_WAIT" and task["state_reason"] == "route_exhausted:implementation_worker:provider_wait"
    assert task["retry_count"] == 0  # a provider limit never consumes the task's retries
    assert store.get_integration_result(TASK) is None

    tracker = AvailabilityStore(store, clock=clock.now)
    record = tracker.get(PROVIDER)
    assert record.status is AvailabilityState.LIMITED and record.limit_kind is LimitKind.USAGE_WINDOW
    assert record.retry_at == T0 + RESET and record.observed_at == T0
    assert record.next_probe_at == T0 + RESET + timedelta(seconds=JITTER)
    assert tracker.task_open_waits(TASK) == [(PROVIDER, "default")]

    (event,) = events(store, "provider_wait")
    (waiting_on,) = event["details"]["waiting_on"]
    assert waiting_on["provider"] == PROVIDER and waiting_on["retry_at"] == format_utc(T0 + RESET)
    assert [e["to_state"] for e in events(store, "task_transitioned")][-1] == "PROVIDER_WAIT"


def test_relative_reset_in_the_provider_message_uses_the_clock(fixture, clock):
    limited_run(fixture, clock, limit_kind=None, limit_message="You've hit your usage limit. Try again in 3 hours.")
    record = AvailabilityStore(StateStore(fixture.database)).get(PROVIDER)
    assert record.retry_at == T0 + timedelta(hours=3)


# --- nothing is probed before retry_at; the task resumes by itself afterwards ---------------------
def test_no_probe_before_retry_then_automatic_resume_to_done(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    prober = ScriptedProber(clock)
    resume, outcomes = resume_with_real_supervisor(fixture, clock)
    rec, tracker = reconciler(fixture, clock, prober, resume=resume)

    for delta in (timedelta(minutes=1), timedelta(hours=1), RESET - timedelta(seconds=1), RESET,
                  RESET + timedelta(seconds=JITTER - 1)):
        clock.set(T0 + delta)
        report = rec.tick()
        assert report.probes == [] and report.released == [], delta
    assert prober.calls == []
    assert tracker.list_probes(PROVIDER) == []
    assert StateStore(fixture.database).get_task(TASK)["state"] == "PROVIDER_WAIT"

    clock.set(T0 + RESET + timedelta(seconds=JITTER))
    report = rec.tick()

    assert [c[0] for c in prober.calls] == [T0 + RESET + timedelta(seconds=JITTER)]  # exactly one probe
    assert report.released == [TASK] and report.errors == []
    assert [o.state for o in outcomes] == ["DONE"]
    store = StateStore(fixture.database)
    assert store.get_task(TASK)["state"] == "DONE" and store.get_task(TASK)["retry_count"] == 0
    assert tracker.get(PROVIDER).status is AvailabilityState.AVAILABLE
    assert [p["result"] for p in tracker.list_probes(PROVIDER)] == ["ok"]
    assert tracker.task_open_waits(TASK) == []
    assert events(store, "provider_ready")
    # The first attempt failed on the limit; the resume was a fresh attempt, not a retry.
    assert [a["attempt_number"] for a in store.get_task(TASK)["attempts"]] == [1, 2]
    assert rec.tick().probes == []  # nothing left to do


def test_waiting_supervisor_run_is_a_no_op_and_never_calls_the_provider(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    executions_before = StateStore(fixture.database).list_executions(TASK)
    outcome = fixture.configured_supervisor().run(fixture.ticket)
    assert outcome.state == "PROVIDER_WAIT"
    assert StateStore(fixture.database).list_executions(TASK) == executions_before


def test_new_work_for_a_limited_provider_waits_without_calling_it(fixture, clock):
    """A live tracker keeps new tasks from hitting a provider that is known to be limited."""

    store = StateStore(fixture.database)
    tracker = AvailabilityStore(store, clock=clock.now, jitter=lambda: JITTER)
    tracker.observe_limit(PROVIDER, LimitSignal(LimitKind.USAGE_WINDOW, T0 + RESET))
    supervisor = fixture.configured_supervisor()
    supervisor.availability.clock = clock.now

    outcome = supervisor.run(fixture.ticket)

    assert outcome.state == "PROVIDER_WAIT"
    assert store.list_executions(TASK) == []  # the limited provider was never invoked
    assert tracker.task_open_waits(TASK) == [(PROVIDER, "default")]
    prober = ScriptedProber(clock)
    resume, outcomes = resume_with_real_supervisor(fixture, clock)
    rec, _ = reconciler(fixture, clock, prober, resume=resume)
    clock.set(T0 + RESET + timedelta(seconds=JITTER - 1))
    assert rec.tick().probes == []
    clock.advance(seconds=1)
    assert rec.tick().released == [TASK]
    assert [o.state for o in outcomes] == ["DONE"]


# --- restart and recovery while waiting --------------------------------------------------------------
def test_restart_while_waiting_keeps_the_schedule_and_resumes(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    clock.set(T0 + timedelta(hours=2))
    first, _ = reconciler(fixture, clock, ScriptedProber(clock))
    assert first.tick().probes == []
    del first  # the whole process goes away

    prober = ScriptedProber(clock)
    resume, outcomes = resume_with_real_supervisor(fixture, clock)
    second, tracker = reconciler(fixture, clock, prober, resume=resume)  # fresh objects, same database
    assert second.recover() == []
    assert tracker.get(PROVIDER).next_probe_at == T0 + RESET + timedelta(seconds=JITTER)  # jitter not re-rolled
    clock.set(T0 + RESET)
    assert second.tick().probes == []
    clock.set(T0 + RESET + timedelta(seconds=JITTER))
    assert second.tick().released == [TASK]
    assert [o.state for o in outcomes] == ["DONE"]


def test_crash_between_probe_start_and_result_is_recovered(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    clock.set(T0 + RESET + timedelta(seconds=JITTER))
    crashed = AvailabilityStore(StateStore(fixture.database), clock=clock.now)
    assert crashed.begin_probe(PROVIDER) is not None  # the process dies before recording a result

    prober = ScriptedProber(clock)
    resume, outcomes = resume_with_real_supervisor(fixture, clock)
    rec, tracker = reconciler(fixture, clock, prober, resume=resume)
    assert rec.tick().probes == []  # the stale probe is still considered in flight
    clock.advance(minutes=11)
    assert len(rec.recover()) == 1
    report = rec.tick()
    assert report.released == [TASK] and [o.state for o in outcomes] == ["DONE"]
    assert [p["result"] for p in tracker.list_probes(PROVIDER)] == ["abandoned", "ok"]


def test_crash_after_the_limit_was_recorded_but_before_the_transition(fixture, clock):
    """Replaying the stored result must repair the half-written park, not double count it."""

    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    store = StateStore(fixture.database)
    # Simulate the crash window: task back in RUNNING with the wait row and record already written.
    import sqlite3

    conn = sqlite3.connect(fixture.database)
    conn.execute("UPDATE tasks SET state = 'RUNNING' WHERE id = ?", (TASK,))
    conn.commit()
    conn.close()
    supervisor = fixture.configured_supervisor()
    supervisor.availability.clock = clock.now
    assert supervisor.run(fixture.ticket).state == "PROVIDER_WAIT"
    tracker = AvailabilityStore(StateStore(fixture.database))
    assert tracker.get(PROVIDER).limit_count == 1
    assert tracker.task_open_waits(TASK) == [(PROVIDER, "default")]


# --- repeated limits ----------------------------------------------------------------------------------
def test_probe_that_is_limited_again_keeps_the_task_waiting_and_reschedules(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    new_reset = T0 + RESET + timedelta(hours=2)
    prober = ScriptedProber(clock, [limited(LimitSignal(LimitKind.USAGE_WINDOW, new_reset, "message"))])
    resume, outcomes = resume_with_real_supervisor(fixture, clock)
    rec, tracker = reconciler(fixture, clock, prober, resume=resume)

    clock.set(T0 + RESET + timedelta(seconds=JITTER))
    report = rec.tick()
    assert report.probes[0]["result"] == "limited" and report.released == []
    record = tracker.get(PROVIDER)
    assert record.status is AvailabilityState.LIMITED and record.retry_at == new_reset
    assert record.next_probe_at == new_reset + timedelta(seconds=JITTER)
    assert StateStore(fixture.database).get_task(TASK)["state"] == "PROVIDER_WAIT"

    clock.set(new_reset + timedelta(seconds=JITTER - 1))
    assert rec.tick().probes == [] and len(prober.calls) == 1  # nothing before the new retry_at
    clock.advance(seconds=1)
    assert rec.tick().released == [TASK]
    assert [o.state for o in outcomes] == ["DONE"]


def test_hintless_repeated_limits_back_off_30s_to_15min_then_resume(fixture, clock):
    limited_run(fixture, clock, limit_kind="rate_limit", failure_reason="rate_limited")
    hintless = LimitSignal(LimitKind.RATE_LIMIT, None, "probe")
    prober = ScriptedProber(clock, [limited(hintless)] * 6)
    resume, outcomes = resume_with_real_supervisor(fixture, clock)
    rec, tracker = reconciler(fixture, clock, prober, resume=resume)
    assert tracker.get(PROVIDER).next_probe_at == T0 + timedelta(seconds=30)

    waits = []
    for _ in range(6):
        clock.set(tracker.get(PROVIDER).next_probe_at - timedelta(seconds=1))
        assert rec.tick().probes == []  # one second early: no probe
        clock.advance(seconds=1)
        assert rec.tick().probes[0]["result"] == "limited"
        waits.append((tracker.get(PROVIDER).next_probe_at - clock.now()).total_seconds())
    assert waits == [60, 120, 240, 480, 900, 900]
    assert rec.tick().released == []

    clock.set(tracker.get(PROVIDER).next_probe_at)
    assert rec.tick().released == [TASK]
    assert [o.state for o in outcomes] == ["DONE"]


def test_task_that_is_limited_again_after_resume_parks_again_without_spending_retries(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    prober = ScriptedProber(clock)
    again_reset = T0 + RESET + timedelta(hours=1)

    def resume(task):  # the provider is limited again when the task actually runs
        supervisor, _ = limited_run(fixture, clock, retry_at=format_utc(again_reset))
        assert supervisor is not None

    rec, tracker = reconciler(fixture, clock, prober, resume=resume)
    clock.set(T0 + RESET + timedelta(seconds=JITTER))
    assert rec.tick().released == [TASK]
    store = StateStore(fixture.database)
    task = store.get_task(TASK)
    assert task["state"] == "PROVIDER_WAIT" and task["retry_count"] == 0
    assert tracker.get(PROVIDER).retry_at == again_reset
    assert tracker.task_open_waits(TASK) == [(PROVIDER, "default")]
    assert [a["attempt_number"] for a in task["attempts"]] == [1, 2]
    assert len(events(store, "provider_wait")) == 2 and len(events(store, "provider_ready")) == 1


# --- exhausted credits ---------------------------------------------------------------------------------
def test_exhausted_credits_have_no_reset_and_poll_15_30_60_minutes(fixture, clock):
    limited_run(fixture, clock, limit_kind=None, limit_message="Error: insufficient_quota - you exceeded your current quota")
    store = StateStore(fixture.database)
    prober = ScriptedProber(clock, [limited(LimitSignal(LimitKind.CREDITS_EXHAUSTED, None, "probe"))] * 4)
    prober.probes_exhausted_credits = True  # opts in: its probes cost nothing
    resume, outcomes = resume_with_real_supervisor(fixture, clock)
    rec, tracker = reconciler(fixture, clock, prober, resume=resume)
    record = tracker.get(PROVIDER)
    assert record.status is AvailabilityState.CREDITS_EXHAUSTED and record.retry_at is None
    assert store.get_task(TASK)["state"] == "PROVIDER_WAIT"
    assert record.next_probe_at == T0 + timedelta(minutes=15)

    clock.set(T0 + timedelta(minutes=14, seconds=59))
    assert rec.tick().probes == []
    gaps = []
    for _ in range(4):
        clock.set(tracker.get(PROVIDER).next_probe_at)
        assert rec.tick().probes[0]["result"] == "limited"
        gaps.append((tracker.get(PROVIDER).next_probe_at - clock.now()).total_seconds() / 60)
    assert gaps == [30, 60, 60, 60]  # 15 -> 30 -> 1 h, capped at 1 h
    assert store.get_task(TASK)["state"] == "PROVIDER_WAIT"  # credits never come back by themselves

    clock.set(tracker.get(PROVIDER).next_probe_at)
    assert rec.tick().released == [TASK]
    assert [o.state for o in outcomes] == ["DONE"]


def test_a_prober_that_does_not_opt_in_never_probes_exhausted_credits(fixture, clock):
    """``RawOutcomeProber`` makes a real (billable) call: an empty account is not probed through it."""

    limited_run(fixture, clock, limit_kind=None, limit_message="insufficient balance")
    calls: list[tuple[str, str]] = []

    def invoke(provider, account):
        calls.append((provider, account))
        raise AssertionError("a billable probe against an empty account")

    rec, tracker = reconciler(fixture, clock, RawOutcomeProber(invoke, cost_usd=0.001))
    assert tracker.get(PROVIDER).status is AvailabilityState.CREDITS_EXHAUSTED
    for minutes in (15, 45, 120, 24 * 60):
        clock.set(T0 + timedelta(minutes=minutes))
        report = rec.tick()
        assert report.probes == [] and report.still_waiting == [TASK]
    assert calls == []


def test_balance_endpoint_polls_every_15_minutes_and_topped_up_probes_immediately(fixture, clock):
    limited_run(fixture, clock, limit_kind=None, limit_message="insufficient balance")
    prober = ScriptedProber(clock, [limited(LimitSignal(LimitKind.CREDITS_EXHAUSTED, None, "probe"))] * 3)
    prober.balance_providers = frozenset({PROVIDER})
    resume, outcomes = resume_with_real_supervisor(fixture, clock)
    rec, tracker = reconciler(fixture, clock, prober, resume=resume)
    for _ in range(3):
        clock.set(tracker.get(PROVIDER).next_probe_at)
        assert rec.tick().probes
        assert (tracker.get(PROVIDER).next_probe_at - clock.now()) == timedelta(minutes=15)

    clock.advance(minutes=1)  # well before the next scheduled poll
    assert rec.tick().probes == []
    assert tracker.notify_topped_up(PROVIDER)  # "I've topped up" from a human
    report = rec.tick()
    assert report.probes[0]["result"] == "ok" and report.released == [TASK]
    assert [o.state for o in outcomes] == ["DONE"]


# --- guard rails -----------------------------------------------------------------------------------------
def test_reconciler_does_nothing_while_paused_and_resumes_when_running(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    store = StateStore(fixture.database)
    prober = ScriptedProber(clock)
    rec, _ = reconciler(fixture, clock, prober)
    clock.set(T0 + timedelta(hours=6))
    store.set_control_mode("PAUSED", reason="operator")
    report = rec.tick()
    assert report.skipped == "control_mode:PAUSED" and prober.calls == []
    store.set_control_mode("RUNNING")
    assert rec.tick().released == [TASK]
    assert store.get_task(TASK)["state"] == "READY"  # no resume callback: left for the supervisor


def test_a_task_cancelled_while_waiting_is_not_resurrected(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    store = StateStore(fixture.database)
    store.transition_task(TASK, "CANCELLED", evidence=[EVIDENCE], reason="operator")
    rec, tracker = reconciler(fixture, clock, ScriptedProber(clock))
    clock.set(T0 + timedelta(hours=6))
    assert rec.tick().released == []
    assert store.get_task(TASK)["state"] == "CANCELLED" and tracker.task_open_waits(TASK) == []


def test_failing_prober_is_a_recorded_result_not_a_crash(fixture, clock):
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))

    class Boom:
        def probe(self, provider, account):
            raise RuntimeError("network down")

    rec, tracker = reconciler(fixture, clock, Boom())
    clock.set(T0 + RESET + timedelta(seconds=JITTER))
    report = rec.tick()
    assert report.probes[0]["result"] == "failed" and report.released == []
    assert tracker.get(PROVIDER).status is AvailabilityState.UNKNOWN
    assert tracker.list_probes(PROVIDER)[0]["detail"] == {"error": "RuntimeError"}


def test_release_is_gradual_in_priority_order(tmp_path, clock):
    store = StateStore(tmp_path / "state.db")
    store.create_project("proj", str(tmp_path), "main")
    tracker = AvailabilityStore(store, clock=clock.now, jitter=lambda: JITTER)
    tracker.observe_limit("p", LimitSignal(LimitKind.USAGE_WINDOW, T0 + timedelta(hours=1)))
    for name, priority in (("T-low", 1), ("T-high", 9), ("T-mid", 5), ("T-mid2", 5)):
        store.create_task(name, "proj", name, "a" * 40, contract={"priority": priority})
        store.transition_task(name, "READY", evidence=[EVIDENCE])
        store.claim_task(name, "w")
        store.transition_task(name, "PROVIDER_WAIT", evidence=[EVIDENCE], reason="limit")
        tracker.register_wait(name, "p")
    prober = ScriptedProber(clock)
    rec = ProviderWaitReconciler(tracker, prober, release_burst=2, release_interval_seconds=30)

    clock.set(T0 + timedelta(hours=1, seconds=JITTER))
    first = rec.tick()
    assert first.released == ["T-high", "T-mid"] and len(prober.calls) == 1  # burst of 2, one probe
    clock.advance(seconds=29)
    assert rec.tick().released == []
    clock.advance(seconds=1)
    assert rec.tick().released == ["T-mid2"]
    clock.advance(seconds=30)
    assert rec.tick().released == ["T-low"]
    assert len(prober.calls) == 1  # probe traffic does not grow with the number of waiting tasks


def test_raw_outcome_prober_maps_adapter_results(tmp_path):
    from providers import AdapterStatus, RawAdapterOutcome

    def outcome(status, **kw):
        return RawAdapterOutcome(status, "2026-08-31T00:00:00Z", "2026-08-31T00:00:01Z", **kw)

    sig = LimitSignal(LimitKind.USAGE_WINDOW, T0 + RESET)
    script = iter([outcome(AdapterStatus.COMPLETED), outcome(AdapterStatus.CAPACITY_EXHAUSTED, limit_signal=sig),
                   outcome(AdapterStatus.RATE_LIMITED), outcome(AdapterStatus.AUTHENTICATION_FAILED)])
    prober = RawOutcomeProber(lambda provider, account: next(script), balance_endpoint_providers=frozenset({"x"}), cost_usd=0.001)
    results = [prober.probe("p", "default") for _ in range(4)]
    assert [r.result for r in results] == [ProbeResult.OK, ProbeResult.LIMITED, ProbeResult.LIMITED, ProbeResult.FAILED]
    assert results[1].signal == sig and results[2].signal.kind is LimitKind.RATE_LIMIT
    assert prober.has_balance_endpoint("x") and not prober.has_balance_endpoint("p")


def test_legacy_gateway_path_parks_with_a_direct_provider_wait_transition(fixture, clock):
    """Without configured routing the supervisor itself moves RUNNING -> PROVIDER_WAIT."""

    plan = {"summary": "limited", "outcome": "RATE_LIMITED", "failure_reason": "rate_limited",
            "retry_after_seconds": 7200}
    supervisor = fixture.legacy_supervisor(worker_plan=plan)
    outcome = supervisor.run(fixture.ticket)
    store = StateStore(fixture.database)
    task = store.get_task(TASK)
    assert outcome.state == "PROVIDER_WAIT"
    assert task["state_reason"] == "provider_wait:mock-worker:limited" and task["retry_count"] == 0
    record = AvailabilityStore(store).get("mock-worker")
    assert record.status is AvailabilityState.LIMITED and record.source == "retry_after" and record.retry_at is not None
    assert [e["to_state"] for e in events(store, "task_transitioned")][-1] == "PROVIDER_WAIT"
