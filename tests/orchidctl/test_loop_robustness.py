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
    calls = _failing_context(monkeypatch)
    now = [0.0]
    loop = SupervisorLoop(rig.ctx, rig.options, log=lambda message: None, clock=lambda: now[0])
    for _ in range(20):  # far more passes than the bound, each after its back-off
        loop.tick()
        now[0] += 1000
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED"
    assert task["state_reason"].startswith("context_build_failed: mandatory task context is 99999 bytes")
    assert len(calls) == MAX_CONTEXT_BUILD_ATTEMPTS
    assert loop.pending() == []  # a human decides now: nothing keeps retrying it

    # The owner fixes the cause and retries: the task runs to DONE on a new attempt.
    monkeypatch.undo()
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
    # Global STOP_ALL after the submission: the task stays READY and every drive returns at once without a change.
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
    assert rig.ctx.store.get_task(TASK)["state"] == "READY"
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
