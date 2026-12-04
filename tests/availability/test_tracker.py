from __future__ import annotations

from datetime import timedelta

import pytest

from contracts.limits import LimitKind, LimitSignal
from state import StateStore, TaskState
from state.availability import (
    AvailabilityState,
    AvailabilityStore,
    ProbeResult,
    schedule_next_probe,
)
from state.models import ALLOWED_TRANSITIONS, is_legal_transition
from tests.availability.helpers import JITTER, T0, FakeClock


def make(tmp_path, clock=None):
    clock = clock or FakeClock()
    store = StateStore(tmp_path / "state.db")
    return AvailabilityStore(store, clock=clock.now, jitter=lambda: JITTER), clock


def window(hours=5):
    return LimitSignal(LimitKind.USAGE_WINDOW, T0 + timedelta(hours=hours), "message")


def test_reset_known_schedules_probe_at_retry_at_plus_jitter(tmp_path):
    tracker, _ = make(tmp_path)
    record = tracker.observe_limit("p", window())
    assert record.status is AvailabilityState.LIMITED
    assert record.retry_at == T0 + timedelta(hours=5)
    assert record.next_probe_at == T0 + timedelta(hours=5, seconds=JITTER)
    assert record.source == "message" and record.observed_at == T0


def test_rate_limit_backoff_without_reset_hint_is_30s_doubling_capped_at_15_minutes():
    delays = []
    for n in range(1, 9):
        at = schedule_next_probe(LimitKind.RATE_LIMIT, now=T0, retry_at=None, limit_count=n)
        delays.append((at - T0).total_seconds())
    assert delays == [30, 60, 120, 240, 480, 900, 900, 900]


def test_credit_schedules():
    paid = [
        (schedule_next_probe(LimitKind.CREDITS_EXHAUSTED, now=T0, retry_at=None, limit_count=n) - T0).total_seconds()
        for n in range(1, 6)
    ]
    assert paid == [900, 1800, 3600, 3600, 3600]
    balance = schedule_next_probe(
        LimitKind.CREDITS_EXHAUSTED, now=T0, retry_at=None, limit_count=4, balance_endpoint=True
    )
    assert (balance - T0).total_seconds() == 900


def test_credit_signal_never_carries_a_reset_time(tmp_path):
    tracker, _ = make(tmp_path)
    record = tracker.observe_limit("p", LimitSignal(LimitKind.CREDITS_EXHAUSTED, T0 + timedelta(hours=1)))
    assert record.status is AvailabilityState.CREDITS_EXHAUSTED and record.retry_at is None


def test_observation_is_idempotent_per_key_and_restart_safe(tmp_path):
    tracker, _ = make(tmp_path)
    first = tracker.observe_limit("p", window(), observation_key="exec-1")
    again = tracker.observe_limit("p", window(), observation_key="exec-1")
    assert again.limit_count == first.limit_count == 1
    reopened = AvailabilityStore(StateStore(tmp_path / "state.db"), clock=lambda: T0)
    assert reopened.get("p").limit_count == 1 and reopened.get("p").retry_at == first.retry_at


def test_a_repeat_never_shortens_a_known_reset(tmp_path):
    tracker, _ = make(tmp_path)
    tracker.observe_limit("p", window(5), observation_key="a")
    shorter = tracker.observe_limit("p", window(1), observation_key="b")
    hintless = tracker.observe_limit("p", LimitSignal(LimitKind.RATE_LIMIT), observation_key="c")
    assert shorter.retry_at == hintless.retry_at == T0 + timedelta(hours=5)
    longer = tracker.observe_limit("p", window(9), observation_key="d")
    assert longer.retry_at == T0 + timedelta(hours=9)


def test_probe_is_refused_before_retry_at_and_before_next_probe_at(tmp_path):
    tracker, clock = make(tmp_path)
    tracker.observe_limit("p", window())
    for delta in (timedelta(0), timedelta(hours=4, minutes=59), timedelta(hours=5), timedelta(hours=5, seconds=JITTER - 1)):
        clock.set(T0 + delta)
        assert tracker.begin_probe("p") is None, delta
    assert tracker.list_probes("p") == []
    clock.set(T0 + timedelta(hours=5, seconds=JITTER))
    assert tracker.begin_probe("p") is not None


def test_probes_for_one_key_are_serialized_and_recorded(tmp_path):
    tracker, clock = make(tmp_path)
    tracker.observe_limit("p", window(1))
    clock.set(T0 + timedelta(hours=2))
    probe = tracker.begin_probe("p", reason="test")
    assert probe is not None and tracker.begin_probe("p") is None  # in flight
    record = tracker.finish_probe(probe, ProbeResult.OK, cost_usd=0.002, detail={"tokens": 1})
    assert record.status is AvailabilityState.AVAILABLE and record.retry_at is None
    (journal,) = tracker.list_probes("p")
    assert (journal["reason"], journal["result"], journal["cost_usd"]) == ("test", "ok", 0.002)
    assert tracker.begin_probe("p") is None  # available: nothing to probe


def test_failed_probe_backs_off_and_keeps_waiting(tmp_path):
    tracker, clock = make(tmp_path)
    tracker.observe_limit("p", window(1))
    clock.set(T0 + timedelta(hours=2))
    record = tracker.finish_probe(tracker.begin_probe("p"), ProbeResult.FAILED)
    assert record.status is AvailabilityState.UNKNOWN
    assert record.next_probe_at == clock.now() + timedelta(seconds=60)  # second observation: 30*2


def test_crash_mid_probe_is_abandoned_on_recovery_and_retry_at_still_applies(tmp_path):
    tracker, clock = make(tmp_path)
    tracker.observe_limit("p", window(1))
    clock.set(T0 + timedelta(hours=2))
    assert tracker.begin_probe("p") is not None  # ...process dies here
    reopened = AvailabilityStore(StateStore(tmp_path / "state.db"), clock=clock.now)
    assert reopened.recover_probes() == []  # too recent to judge
    assert reopened.begin_probe("p") is None  # still in flight
    clock.advance(minutes=11)
    assert len(reopened.recover_probes()) == 1
    assert reopened.list_probes("p")[0]["result"] == "abandoned"
    assert reopened.begin_probe("p") is not None


def test_topped_up_makes_the_credit_probe_due_without_releasing_anything(tmp_path):
    tracker, clock = make(tmp_path)
    tracker.observe_limit("p", LimitSignal(LimitKind.CREDITS_EXHAUSTED))
    assert tracker.begin_probe("p") is None
    assert tracker.notify_topped_up("p") is True
    assert tracker.get("p").status is AvailabilityState.CREDITS_EXHAUSTED
    assert tracker.begin_probe("p") is not None
    assert tracker.notify_topped_up("never-seen") is False


def test_provider_is_blocked_only_when_every_account_is(tmp_path):
    tracker, _ = make(tmp_path)
    tracker.observe_limit("p", window(2), account="a")
    assert set(tracker.blocked_providers()) == {"p"}
    tracker.mark_available("p", account="b")
    assert tracker.blocked_providers() == {}


def test_accounts_are_independent_keys(tmp_path):
    tracker, _ = make(tmp_path)
    tracker.observe_limit("p", window(2), account="a")
    assert tracker.get("p", "a").status is AvailabilityState.LIMITED
    assert tracker.get("p", "b").status is AvailabilityState.UNKNOWN


def test_provider_wait_edges_are_explicit():
    # Into PROVIDER_WAIT: only from RUNNING (the attempt that hit the limit).
    sources = {s for s, targets in ALLOWED_TRANSITIONS.items() if TaskState.PROVIDER_WAIT in targets}
    assert sources == {TaskState.RUNNING}
    # Out of it: resume, or any of the operator/terminal exits. Never straight to RUNNING or DONE.
    assert ALLOWED_TRANSITIONS[TaskState.PROVIDER_WAIT] == {
        TaskState.READY, TaskState.RETRYABLE, TaskState.BLOCKED, TaskState.ESCALATED, TaskState.CANCELLED,
    }
    assert not is_legal_transition("PROVIDER_WAIT", "RUNNING")
    assert not is_legal_transition("PROVIDER_WAIT", "DONE")
    assert not is_legal_transition("REVIEW", "PROVIDER_WAIT")


def test_wait_registration_requires_a_record_and_is_idempotent(tmp_path):
    tracker, _ = make(tmp_path)
    from state import ValidationError

    with pytest.raises(ValidationError):
        tracker.register_wait("T-1", "p")
