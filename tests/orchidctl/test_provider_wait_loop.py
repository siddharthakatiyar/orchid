"""PROVIDER_WAIT, RETRYABLE and the owner ``retry`` action under ``orchidctl serve --loop``.

The phase 1 exit criterion: a task that hits a subscription window limit waits in ``PROVIDER_WAIT`` and resumes by itself
after the reset, with no human action and no probe before ``retry_at``. Everything runs on the deterministic mock engine
and one fake wall clock that drives ``retry_at``, the probe schedule and the loop's deadlines; nothing sleeps."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from contracts.limits import format_utc
from orchidctl import service
from orchidctl.loop import SupervisorLoop, wait_streak
from state import TaskState
from state.availability import AvailabilityState, AvailabilityStore
from tests.availability.helpers import FakeClock, limited_mock_factory
from tests.orchidctl.conftest import assert_valid
from tests.orchidctl.test_loop import TASK, Rig
from tests.orchidctl.test_server import Client

RESET = timedelta(hours=5)
PROVIDER = "mock_b_provider"


@pytest.fixture()
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    # The configured engine routes by project id (the repo URL's slug) against config/control-plane.yaml's allowlist;
    # https://truth/slice/demo is the slug `truth-slice-demo`, the project that file lists for the mock providers.
    monkeypatch.setattr("tests.orchidctl.test_loop.REMOTE_URL", "https://truth/slice/demo")
    return Rig(tmp_path, monkeypatch)


class Engine:
    """Options for the loop: a configured mock engine on the loop's own store whose provider is limited on demand."""

    def __init__(self, rig: Rig, clock: FakeClock) -> None:
        self.rig, self.clock = rig, clock
        self.limited = True
        self.builds = 0
        self.limit: dict[str, Any] = {"retry_at": format_utc(clock.now() + RESET)}

    def __call__(self, ctx: Any, project_id: str) -> dict[str, Any]:
        self.builds += 1
        if not self.limited:
            return {"configured_execution": self.rig.fixture.configured_execution(ctx.store)}
        plan = {"summary": "limited", "outcome": "SESSION_LIMIT", "failure_reason": "usage_limit",
                "limit_kind": "usage_window", **self.limit}
        return {"configured_execution": self.rig.fixture.configured_execution(
            ctx.store, worker_plan=plan, adapter_factory=limited_mock_factory(self.clock))}


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock(datetime.now(UTC).replace(microsecond=0))  # event timestamps are real: stay near them


@pytest.fixture()
def engine(rig: Rig, clock: FakeClock) -> Engine:
    return Engine(rig, clock)


def make_loop(rig: Rig, engine: Engine, clock: FakeClock, **kw: Any) -> SupervisorLoop:
    return SupervisorLoop(rig.ctx, engine, interval=0.05, log=lambda message: None, now=clock.now, **kw)


def submit(rig: Rig) -> None:
    document, _ = service.submit(rig.ctx, rig.submission())
    # The mock worker commits in a worktree of the project's mirror and runs with a scrubbed environment (no
    # GIT_CONFIG_GLOBAL), so the identity has to live in the mirror's own config.
    mirror = rig.ctx.store.get_project(rig.ctx.store.get_task(TASK)["project_id"])["repo_path"]
    for key, value in (("user.name", "Orchid Test"), ("user.email", "orchid-test@example.invalid")):
        subprocess.run(["git", "-C", mirror, "config", key, value], check=True)


def state(rig: Rig) -> str:
    return rig.ctx.store.get_task(TASK)["state"]


def executions(rig: Rig) -> int:
    return len(rig.ctx.store.list_executions(TASK))


def tracker(rig: Rig, clock: FakeClock) -> AvailabilityStore:
    return AvailabilityStore(rig.ctx.store, clock=clock.now)


def contract_events(rig: Rig) -> list[dict[str, Any]]:
    page = service.global_event_page(rig.ctx, 0, task_id=TASK)
    assert_valid(page, "event_page")
    return page["events"]


def park(rig: Rig, engine: Engine, clock: FakeClock) -> SupervisorLoop:
    loop = make_loop(rig, engine, clock)
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"
    return loop


def after_probe_time(rig: Rig, clock: FakeClock) -> None:
    record = tracker(rig, clock).get(PROVIDER)
    clock.set(record.next_probe_at)


# --- a limit leads to PROVIDER_WAIT, with the reset time durable ---------------------------------------------------
def test_a_window_limit_parks_the_task_and_records_retry_at_durably(rig, engine, clock) -> None:
    submit(rig)
    t0 = clock.now()
    park(rig, engine, clock)

    task = rig.ctx.store.get_task(TASK)
    assert task["retry_count"] == 0  # a provider limit never spends the task's retries
    record = tracker(rig, clock).get(PROVIDER)
    assert record.status is AvailabilityState.LIMITED and record.retry_at == t0 + RESET
    assert t0 + RESET + timedelta(seconds=60) <= record.next_probe_at <= t0 + RESET + timedelta(seconds=180)
    # the same fact, read through a brand new store handle: it is in the database, not in the loop
    again = AvailabilityStore(type(rig.ctx.store)(rig.ctx.store.database_path)).get(PROVIDER)
    assert again.retry_at == t0 + RESET and again.next_probe_at == record.next_probe_at

    (blocked,) = [e for e in contract_events(rig) if e["type"] == "blocked"]
    assert blocked["payload"]["reason_code"] == "provider_wait"
    assert blocked["payload"]["retry_at"] == format_utc(t0 + RESET)
    assert blocked["payload"]["next_probe_at"] == format_utc(record.next_probe_at)


def test_without_a_reset_hint_the_wait_is_bounded_by_a_backoff(rig, engine, clock) -> None:
    engine.limit = {"limit_kind": "usage_window"}  # the provider named no reset time
    submit(rig)
    t0 = clock.now()
    loop = park(rig, engine, clock)
    record = tracker(rig, clock).get(PROVIDER)
    assert record.retry_at is None and record.next_probe_at == t0 + timedelta(seconds=30)
    clock.set(t0 + timedelta(seconds=29))
    before = executions(rig)
    assert loop.tick() == 0 and state(rig) == "PROVIDER_WAIT" and executions(rig) == before
    engine.limited = False
    clock.set(t0 + timedelta(seconds=30))
    loop.tick()
    assert state(rig) == "DONE"


# --- before retry_at: no dispatch, no provider call, no probe ----------------------------------------------------
def test_nothing_is_dispatched_or_probed_before_retry_at(rig, engine, clock) -> None:
    submit(rig)
    t0 = clock.now()
    loop = park(rig, engine, clock)
    record = tracker(rig, clock).get(PROVIDER)
    calls, builds = executions(rig), engine.builds
    engine.limited = False  # the provider would answer now, but nobody may ask yet

    for moment in (t0 + timedelta(minutes=1), t0 + timedelta(hours=1), t0 + RESET - timedelta(seconds=1), t0 + RESET,
                   record.next_probe_at - timedelta(seconds=1)):
        clock.set(moment)
        assert loop.pending() == [] and loop.tick() == 0, moment
        assert state(rig) == "PROVIDER_WAIT"
    assert executions(rig) == calls and engine.builds == builds  # no provider call, no supervisor even built
    assert tracker(rig, clock).list_probes(PROVIDER) == []


# --- after retry_at: it resumes by itself and finishes ------------------------------------------------------------
def test_after_retry_at_the_task_resumes_by_itself_to_done(rig, engine, clock) -> None:
    submit(rig)
    loop = park(rig, engine, clock)
    engine.limited = False
    after_probe_time(rig, clock)

    assert loop.tick() == 1  # one pass: wake (PROVIDER_WAIT -> READY), dispatch, run to the end
    assert state(rig) == "DONE" and rig.ctx.store.get_task(TASK)["retry_count"] == 0
    assert [a["attempt_number"] for a in rig.ctx.store.get_task(TASK)["attempts"]] == [1, 2]
    assert tracker(rig, clock).get(PROVIDER).status is AvailabilityState.AVAILABLE
    assert [p["result"] for p in tracker(rig, clock).list_probes(PROVIDER)] == ["ok"]

    changed = [e for e in contract_events(rig) if e["type"] == "state_changed"]
    resume = [e["payload"] for e in changed if e["payload"]["from"] == "PROVIDER_WAIT"]
    assert resume == [{"from": "PROVIDER_WAIT", "to": "READY", "reason": "provider_ready"}]
    assert any(e["event_type"] == "provider_ready" for e in rig.ctx.store.list_events(task_id=TASK))
    assert contract_events(rig)[-1]["type"] == "done"
    assert loop.tick() == 0  # level-triggered: nothing more to do


# --- a restart while waiting ----------------------------------------------------------------------------------------
def test_a_restart_while_waiting_keeps_the_schedule_and_resumes(rig, engine, clock) -> None:
    submit(rig)
    t0 = clock.now()
    first = park(rig, engine, clock)
    record = tracker(rig, clock).get(PROVIDER)
    clock.set(t0 + timedelta(hours=2))
    assert first.tick() == 0
    del first  # the process goes away; the loop kept no timer

    second = make_loop(rig, engine, clock)  # a new process: same database, no memory
    second.start()  # recovery runs once, then the background thread reconciles
    try:
        clock.set(record.next_probe_at - timedelta(seconds=1))
        assert second.tick() == 0 and state(rig) == "PROVIDER_WAIT"
        assert tracker(rig, clock).get(PROVIDER).next_probe_at == record.next_probe_at  # jitter not re-rolled
    finally:
        assert second.stop(30)
    engine.limited = False
    clock.set(record.next_probe_at)
    third = make_loop(rig, engine, clock)
    assert third.tick() == 1 and state(rig) == "DONE"


# --- still limited on resume: re-wait, then escalate -------------------------------------------------------------
def test_still_limited_on_resume_waits_again_then_escalates_visibly(rig, engine, clock) -> None:
    engine.limit = {"limit_message": "You've hit your usage limit. Try again in 5 hours.", "limit_kind": None}
    submit(rig)
    loop = make_loop(rig, engine, clock, max_provider_resumes=2)
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"
    first_reset = tracker(rig, clock).get(PROVIDER).retry_at

    after_probe_time(rig, clock)
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"  # resumed, limited again: parked with the new reset
    second_reset = tracker(rig, clock).get(PROVIDER).retry_at
    assert second_reset > first_reset and executions(rig) == 2

    after_probe_time(rig, clock)
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"  # second resume, limited a third time
    assert executions(rig) == 3

    calls = executions(rig)
    assert loop.tick() == 0  # the bound is checked before anything is woken: escalated, no further provider call
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "ESCALATED" and task["state_reason"].startswith("provider_wait_exhausted")
    assert executions(rig) == calls and tracker(rig, clock).task_open_waits(TASK) == []
    escalated = [e for e in contract_events(rig) if e["type"] == "blocked"][-1]["payload"]
    assert escalated["reason_code"] == "provider_wait_exhausted" and "2 resumes" in escalated["reason"]
    clock.advance(days=30)
    assert loop.tick() == 0 and state(rig) == "ESCALATED"  # a human decision from here on


def test_the_overall_deadline_escalates_a_task_that_has_waited_too_long(rig, engine, clock) -> None:
    submit(rig)
    loop = make_loop(rig, engine, clock, provider_wait_deadline=timedelta(days=8))
    loop.tick()
    engine.limited = False
    calls = executions(rig)
    clock.advance(days=9)  # long past retry_at: it would resume, but the deadline comes first
    assert loop.tick() == 0
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "ESCALATED" and "longer than" in task["state_reason"] and executions(rig) == calls


# --- RETRYABLE ------------------------------------------------------------------------------------------------------
def retryable(rig: Rig) -> None:
    store = rig.ctx.store
    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": rig.fixture.base_sha, "path": None}]
    store.transition_task(TASK, TaskState.READY, evidence=evidence, actor="supervisor")
    store.claim_task(TASK, "w1")
    store.transition_task(TASK, TaskState.RETRYABLE, evidence=evidence, reason="tests failed")


def test_a_retryable_task_is_retried_automatically_after_its_backoff(rig, engine, clock) -> None:
    engine.limited = False
    submit(rig)
    retryable(rig)
    loop = make_loop(rig, engine, clock)
    updated = datetime.fromisoformat(rig.ctx.store.get_task(TASK)["updated_at"].replace("Z", "+00:00"))
    clock.set(updated + timedelta(seconds=14))
    assert loop.tick() == 0 and state(rig) == "RETRYABLE"
    clock.set(updated + timedelta(seconds=16))
    assert loop.tick() == 1 and state(rig) == "DONE"


def test_blocked_and_escalated_tasks_are_never_woken_by_the_loop(rig, engine, clock) -> None:
    engine.limited = False
    submit(rig)
    store = rig.ctx.store
    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": rig.fixture.base_sha, "path": None}]
    store.transition_task(TASK, TaskState.BLOCKED, evidence=evidence, reason="needs a human")
    loop = make_loop(rig, engine, clock)
    clock.advance(days=30)
    assert loop.pending() == [] and loop.tick() == 0 and state(rig) == "BLOCKED"
    store.transition_task(TASK, TaskState.ESCALATED, evidence=evidence, reason="needs a human")
    assert loop.tick() == 0 and state(rig) == "ESCALATED"


# --- the owner's retry action: intake the loop reconciles -----------------------------------------------------------
def retry_request(key: str = "r-1", **extra: Any) -> dict[str, Any]:
    return {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": key,
            "action": "retry", **extra}


def block(rig: Rig) -> None:
    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": rig.fixture.base_sha, "path": None}]
    rig.ctx.store.transition_task(TASK, TaskState.BLOCKED, evidence=evidence, reason="needs a human")


def test_retry_on_a_blocked_task_is_intake_and_the_loop_makes_it_ready_and_runs_it(rig, engine, clock) -> None:
    engine.limited = False
    submit(rig)
    block(rig)
    result = service.apply_action(rig.ctx, TASK, retry_request(reason="fixed the credentials"))
    assert_valid(result, "action_result")
    assert result["accepted"] is True and result["status"] == "pending" and result["state"] == "BLOCKED"
    assert state(rig) == "BLOCKED"  # the API changed no state

    replay = service.apply_action(rig.ctx, TASK, retry_request(reason="fixed the credentials"))
    assert replay == result  # same key, same body: applied once
    with pytest.raises(service.CliError) as conflict:
        service.apply_action(rig.ctx, TASK, retry_request(reason="a different reason"))
    assert conflict.value.code == "idempotency_conflict"
    twice = service.apply_action(rig.ctx, TASK, retry_request("r-2"))
    assert twice["accepted"] is False and "already pending" in twice["reason"]

    loop = make_loop(rig, engine, clock)
    assert [t["id"] for t in loop.pending()] == [TASK]
    assert loop.tick() == 1 and state(rig) == "DONE"
    assert [r["status"] for r in rig.ctx.store.list_retries(TASK)] == ["applied"]
    done = service.apply_action(rig.ctx, TASK, retry_request(reason="fixed the credentials"))  # same key: the outcome
    assert done["status"] == "applied" and done["accepted"] is True and done["state"] == "DONE"
    types = [e["type"] for e in contract_events(rig)]
    assert "state_changed" in types and types[-1] == "done"
    reasons = [e["payload"]["reason"] for e in contract_events(rig) if e["type"] == "state_changed"]
    assert "retry requested: fixed the credentials" in reasons and "operator retry" in reasons


def test_retry_on_a_retryable_task_skips_the_backoff(rig, engine, clock) -> None:
    engine.limited = False
    submit(rig)
    retryable(rig)
    assert service.apply_action(rig.ctx, TASK, retry_request())["status"] == "pending"
    assert make_loop(rig, engine, clock).tick() == 1 and state(rig) == "DONE"  # no waiting for the 15 s backoff


@pytest.mark.parametrize("current", ["READY", "ESCALATED", "PROVIDER_WAIT", "DONE"])
def test_retry_is_refused_outside_blocked_and_retryable(rig, engine, clock, current: str) -> None:
    engine.limited = False
    submit(rig)
    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": rig.fixture.base_sha, "path": None}]
    rig.ctx.store.transition_task(TASK, TaskState.READY, evidence=evidence, actor="supervisor")
    if current == "ESCALATED":
        rig.ctx.store.transition_task(TASK, TaskState.ESCALATED, evidence=evidence, reason="needs a human")
    elif current == "PROVIDER_WAIT":
        rig.ctx.store.claim_task(TASK, "w1")
        rig.ctx.store.transition_task(TASK, TaskState.PROVIDER_WAIT, evidence=evidence, reason="limited")
    elif current == "DONE":
        make_loop(rig, engine, clock).tick()
    result = service.apply_action(rig.ctx, TASK, retry_request())
    assert_valid(result, "action_result")
    assert result["accepted"] is False and result["state"] == current and "retry needs one of" in result["reason"]
    assert state(rig) == current and rig.ctx.store.list_retries(TASK) == []


def test_a_paused_task_keeps_its_retry_pending_until_resumed(rig, engine, clock) -> None:
    engine.limited = False
    submit(rig)
    block(rig)
    service.apply_action(rig.ctx, TASK, retry_request())
    service.hold(rig.ctx, TASK, paused=True)
    loop = make_loop(rig, engine, clock)
    assert loop.pending() == [] and loop.tick() == 0 and state(rig) == "BLOCKED"
    service.hold(rig.ctx, TASK, paused=False)
    assert loop.tick() == 1 and state(rig) == "DONE"


def test_retry_over_http_returns_the_pending_receipt(rig, engine, clock) -> None:
    import threading
    from orchidctl import server
    from tests.orchidctl.test_server import TOKEN

    engine.limited = False
    submit(rig)
    block(rig)
    httpd = server.make_server(rig.ctx, port=0, token=TOKEN)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        status, result = Client(httpd).post(f"/v1/tasks/{TASK}/actions", retry_request())
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    assert status == 200 and result["accepted"] is True and result["status"] == "pending"
    assert_valid(result, "action_result")


def test_retry_command_writes_the_same_intake(rig, engine, clock, capsys) -> None:
    from orchidctl import cli

    engine.limited = False
    submit(rig)
    block(rig)
    assert cli.main(["retry", TASK, "--reason", "creds fixed", "--idempotency-key", "c-1", "--json",
                     "--root", str(rig.root)]) == 0
    result = __import__("json").loads(capsys.readouterr().out)
    assert result["status"] == "pending" and result["accepted"] is True
    assert cli.main(["retry", "nope", "--root", str(rig.root)]) != 0  # unknown task is an error, not a crash
    capsys.readouterr()
    assert make_loop(rig, engine, clock).tick() == 1 and state(rig) == "DONE"


# --- review nits of PR #20 --------------------------------------------------------------------------------------------
def test_a_paused_waiting_task_stays_parked_past_its_probe_time_until_resumed(rig, engine, clock) -> None:
    submit(rig)
    loop = park(rig, engine, clock)
    service.hold(rig.ctx, TASK, paused=True)
    engine.limited = False
    calls = executions(rig)
    after_probe_time(rig, clock)
    clock.advance(days=1)  # far past the reset and the probe time
    assert loop.tick() == 0
    assert state(rig) == "PROVIDER_WAIT" and executions(rig) == calls  # not READY, nothing dispatched
    assert tracker(rig, clock).task_open_waits(TASK) != []  # the wait is still open for the resume to find
    assert "provider_ready" not in [e["event_type"] for e in rig.ctx.store.list_events(task_id=TASK)]

    service.hold(rig.ctx, TASK, paused=False)
    assert loop.tick() == 1 and state(rig) == "DONE"  # resumed: woken and finished


def test_an_accepted_owner_retry_starts_a_fresh_wait_streak(rig, engine, clock) -> None:
    engine.limit = {"limit_message": "You've hit your usage limit. Try again in 5 hours.", "limit_kind": None}
    submit(rig)
    loop = make_loop(rig, engine, clock, max_provider_resumes=2)
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"
    after_probe_time(rig, clock)
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"  # one resume that ended in another limit
    assert wait_streak(rig.ctx.store.list_events(task_id=TASK))[0] == 1

    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": rig.fixture.base_sha, "path": None}]
    rig.ctx.store.transition_task(TASK, TaskState.BLOCKED, evidence=evidence, reason="needs a human")
    assert service.apply_action(rig.ctx, TASK, retry_request())["accepted"] is True
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"  # retried, limited on the new attempt
    assert wait_streak(rig.ctx.store.list_events(task_id=TASK))[0] == 0  # the retry reset the streak

    after_probe_time(rig, clock)
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"  # without the reset this resume would hit the bound
    assert wait_streak(rig.ctx.store.list_events(task_id=TASK))[0] == 1
    after_probe_time(rig, clock)
    assert loop.tick() == 1 and state(rig) == "PROVIDER_WAIT"  # resumes == 2 only now; escalation is the next pass
    assert loop.tick() == 0 and state(rig) == "ESCALATED"


def test_a_refused_retry_does_not_reset_the_wait_streak() -> None:
    def event(kind, to_state=None, from_state=None, reason=None):
        return {"event_type": kind, "to_state": to_state, "from_state": from_state, "details": {"reason": reason},
                "created_at": "2026-12-04T10:00:00.000000Z"}

    events = [event("task_transitioned", "PROVIDER_WAIT"), event("provider_ready"),
              event("retry_requested", "PROVIDER_WAIT"), event("retry_refused", "PROVIDER_WAIT", reason="not blocked")]
    assert wait_streak(events)[0] == 1
    events.append(event("task_transitioned", "READY", from_state="BLOCKED", reason="operator retry"))
    assert wait_streak(events) == (0, None)


def test_dispatch_guidance_shows_provider_wait_until_probe(rig, engine, clock, monkeypatch):
    submit(rig)
    runner = park(rig, engine, clock)
    monkeypatch.setattr(runner, "running", lambda: True)
    dispatch = service.capacity_document(rig.ctx, loop=runner)["dispatch"]
    assert dispatch["provider_wait"] == 1 and dispatch["status"] == "provider_wait" and not dispatch["can_start"]
    assert dispatch["next_probe_at"] == format_utc(tracker(rig, clock).get(PROVIDER).next_probe_at)
