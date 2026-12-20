"""Robustness of ``orchidctl serve --loop`` (docs/SUPERVISOR_LOOP.md): a context that cannot be built blocks the task
instead of retrying it for ever, a cancel is not held up by the loop's back-off, and an idle loop sleeps."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from orchidctl import service
from orchidctl.loop import MAX_CONTEXT_BUILD_ATTEMPTS, SupervisorLoop
from supervisor.context import ContextBuildError, ContextBuilder
from tests.orchidctl.test_loop import TASK, Rig, api, rig  # noqa: F401 - fixtures
from tests.orchidctl.test_server import Client


def _failing_context(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def build(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(1)
        raise ContextBuildError("mandatory task context is 99999 bytes, above 1024 byte budget")

    monkeypatch.setattr(ContextBuilder, "build", build)
    return calls


def test_a_context_that_cannot_be_built_blocks_the_task_after_a_few_attempts(
    rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.post("/v1/tasks", rig.submission())
    now = [0.0]
    loop = SupervisorLoop(rig.ctx, rig.options, log=lambda message: None, clock=lambda: now[0])
    with monkeypatch.context() as injected:
        calls = _failing_context(injected)
        for _ in range(20):  # far more passes than the bound, each after its back-off
            loop.tick()
            now[0] += 1000
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED"
    assert task["state_reason"].startswith("context_build_failed: mandatory task context is 99999 bytes")
    assert len(calls) == MAX_CONTEXT_BUILD_ATTEMPTS
    assert loop.pending() == []  # a human decides now: nothing keeps retrying it

    # The owner fixes the cause and retries: the task runs to DONE on a new attempt.
    assert service.retry(rig.ctx, TASK)["accepted"]
    loop.tick()
    assert rig.ctx.store.get_task(TASK)["state"] == "DONE"


def test_a_cancel_is_not_held_up_by_the_loop_back_off(rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    api.post("/v1/tasks", rig.submission())
    _failing_context(monkeypatch)
    loop = SupervisorLoop(rig.ctx, rig.options, log=lambda message: None, clock=lambda: 0.0)  # time stands still
    loop.tick()
    assert rig.ctx.store.get_task(TASK)["state"] == "RUNNING" and loop.pending() == []  # backed off
    assert service.cancel(rig.ctx, TASK)["accepted"]
    assert [t["id"] for t in loop.pending()] == [TASK]
    loop.tick()
    assert rig.ctx.store.get_task(TASK)["state"] == "CANCELLED"


def test_a_pass_that_changes_nothing_does_not_spin(rig: Rig, api: Client) -> None:
    # Global STOP_ALL after the submission: the task stays DRAFT and every drive returns at once without a change.
    api.post("/v1/tasks", rig.submission())
    rig.ctx.store.set_control_mode("STOPPED", reason="test")
    drives: list[float] = []
    loop = SupervisorLoop(rig.ctx, rig.options, interval=0.2, log=lambda message: None)
    real = loop._drive
    loop._drive = lambda task: (drives.append(time.monotonic()), real(task))[1]  # type: ignore[method-assign]
    loop.start()
    try:
        time.sleep(1.0)
    finally:
        assert loop.stop(10)
    assert rig.ctx.store.get_task(TASK)["state"] == "DRAFT"
    assert 1 <= len(drives) <= 7, f"{len(drives)} drives in 1 s with a 0.2 s interval"


def test_wake_cuts_an_idle_wait_short(rig: Rig) -> None:
    passes: list[float] = []
    loop = SupervisorLoop(rig.ctx, rig.options, interval=30.0, log=lambda message: None)
    real = loop.tick
    loop.tick = lambda: (passes.append(time.monotonic()), real())[1]  # type: ignore[method-assign]
    loop.start()
    try:
        deadline = time.monotonic() + 5
        while not passes and time.monotonic() < deadline:
            time.sleep(0.01)
        loop.wake()
        while len(passes) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        assert loop.stop(10)
    assert len(passes) >= 2 and passes[1] - passes[0] < 5  # not the 30 s interval


def test_api_intake_wakes_the_loop(rig: Rig) -> None:
    from orchidctl import server
    from tests.orchidctl.test_server import TOKEN

    woken = threading.Event()
    httpd = server.make_server(rig.ctx, port=0, token=TOKEN, on_intake=woken.set)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        status, _ = Client(httpd).post("/v1/tasks", rig.submission())
        assert status == 201 and woken.wait(5)
        woken.clear()
        status, _ = Client(httpd).post(f"/v1/tasks/{TASK}/actions", {
            "schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "c-1",
            "action": "cancel"})
        assert status == 200 and woken.wait(5)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_repeated_fault_survives_restart_escalates_once_and_clears_on_progress(rig: Rig, api: Client) -> None:
    from datetime import UTC, datetime, timedelta

    from tests.orchidctl.conftest import assert_valid

    api.post("/v1/tasks", rig.submission())
    elapsed = [0.0]

    def options(*args):
        raise RuntimeError("private provider response")

    def start():
        return SupervisorLoop(rig.ctx, options, log=lambda line: None, clock=lambda: elapsed[0],
                              now=lambda: datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=elapsed[0]))

    for count in range(1, 7):
        loop = start()
        assert loop.tick() == 1
        assert start().pending() == []
        task = api.get(f"/v1/tasks/{TASK}")[1]
        assert_valid(task, "task")
        incident = task["drive_incident"]
        assert incident["count"] == count and incident["escalated"] == (count >= 3)
        assert incident["progress_at"] == task["updated_at"]
        assert "private provider response" not in str(incident)
        assert incident["first_at"] <= incident["last_at"] < incident["retry_at"]
        if count < 6:
            elapsed[0] += 301
    page = api.get("/v1/events?since=0")[1]
    assert_valid(page, "event_page")
    assert sum(e["payload"].get("reason", "").startswith("driver stalled:") for e in page["events"]) == 1

    # A separate eligible task still makes progress while the first task waits.
    api.post("/v1/tasks", rig.submission("DEMO-2"))
    loop = start()
    loop.options_for = rig.options
    assert loop.tick() == 1 and rig.ctx.store.get_task("DEMO-2-r1")["state"] == "DONE"
    assert service.cancel(rig.ctx, TASK)["accepted"]
    assert [t["id"] for t in loop.pending()] == [TASK]
    loop.tick()
    assert rig.ctx.store.get_task(TASK)["state"] == "CANCELLED"
    assert not rig.ctx.store.drive_incidents()


def test_lease_contention_is_transient_and_plan_failures_appear_in_capacity(
    rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from supervisor.supervisor import SupervisorAlreadyRunning
    from tests.orchidctl.conftest import assert_valid

    api.post("/v1/tasks", rig.submission())

    def leased(*args):
        raise SupervisorAlreadyRunning()

    def failed():
        raise RuntimeError("unavailable")

    clock = [0.0]
    loop = SupervisorLoop(rig.ctx, leased, clock=lambda: clock[0])
    with monkeypatch.context() as patch:
        patch.setattr(loop.plan_executor(), "tick", failed)
        for _ in range(3):
            loop.tick()
            clock[0] += 301
    assert not rig.ctx.store.drive_incidents(TASK)
    capacity = service.capacity_document(rig.ctx)
    assert_valid(capacity, "capacity")
    assert capacity["reconcilers"]["plans"]["escalated"]
    loop.options_for = rig.options
    loop.tick()
    assert not rig.ctx.store.drive_incidents()
    assert rig.ctx.store.get_task(TASK)["state"] == "DONE"


def test_archived_tasks_add_no_connections_and_pending_revisions_win(
    rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch,
) -> None:
    api.post("/v1/tasks", rig.submission())
    loop = SupervisorLoop(rig.ctx, rig.options)
    store = rig.ctx.store
    assert loop.tick() == 1
    assert store.get_task(TASK)["state"] == "DONE"
    original, calls = store._connect, []

    def counted():
        calls.append(True)
        return original()

    monkeypatch.setattr(store, "_connect", counted)
    assert loop.pending() == [] and len(calls) == 1
    store._write(lambda db: db.executemany(
        """INSERT INTO tasks(id,project_id,title,base_sha,state,created_at,updated_at)
           SELECT ?,project_id,title,base_sha,'CANCELLED',created_at,updated_at FROM tasks WHERE id=?""",
        ((f"archived-{n}", TASK) for n in range(10000)),
    ))
    calls.clear()
    assert loop.pending() == [] and len(calls) == 1
    assert service.revise(rig.ctx, TASK, feedback="another pass")["accepted"]
    calls.clear()
    assert [t["id"] for t in loop.pending()] == [TASK] and len(calls) == 1


@pytest.mark.parametrize("slots", [1, 6])
def test_review_occupies_the_only_dispatch_lane_even_with_extra_configured_slots(rig, monkeypatch, slots):
    from tests.orchidctl.conftest import assert_valid
    from supervisor.supervisor import TruthSliceSupervisor

    started, release = threading.Event(), threading.Event()
    review = TruthSliceSupervisor._review

    def wait_in_review(self, task):
        started.set()
        if not release.wait(timeout=30):
            raise RuntimeError("review test timed out")
        return review(self, task)

    monkeypatch.setattr(TruthSliceSupervisor, "_review", wait_in_review)
    loop = SupervisorLoop(rig.ctx, rig.options, interval=0.05)
    service.submit(rig.ctx, rig.submission())
    loop.start()
    try:
        assert started.wait(timeout=25)
        capacity = service.capacity_document(rig.ctx, slots_total=slots, loop=loop)
        assert_valid(capacity, "capacity")
        assert capacity["workers"] == {"slots_total": slots, "slots_free": 0, "running": 1}
        d = capacity["dispatch"]
        assert d["heartbeat"] and d["stage"] == "review" and d["task_id"] == TASK
        assert d["status"] == "busy" and not d["can_start"] and d["queued"] == 0
        rig.ctx.store.set_control_mode("PAUSED")
        assert service.capacity_document(rig.ctx, loop=loop)["dispatch"]["status"] == "paused"
        rig.ctx.store.set_control_mode("RUNNING")
    finally:
        release.set()
        assert loop.stop()


def test_capacity_counts_queued_tasks_and_conservatively_handles_missing_heartbeat(rig, monkeypatch):
    from datetime import timedelta

    loop = SupervisorLoop(rig.ctx, rig.options)
    monkeypatch.setattr(loop, "running", lambda: True)
    now = loop.now()
    loop.activity = ("idle", None, now)
    capacity = service.capacity_document(rig.ctx, loop=loop, slots_total=8)
    assert capacity["workers"]["slots_free"] == 1 and capacity["dispatch"]["can_start"]
    loop.activity = ("idle", None, now - timedelta(hours=1))
    assert service.capacity_document(rig.ctx, loop=loop)["dispatch"]["status"] == "stale"
    loop.activity = ("idle", None, now)
    service.submit(rig.ctx, rig.submission())
    queued = service.capacity_document(rig.ctx, loop=loop)["dispatch"]
    assert queued["status"] == "queued" and queued["oldest_request_seconds"] >= 0 and queued["queued"] == 1
