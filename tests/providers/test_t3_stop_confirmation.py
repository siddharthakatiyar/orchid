"""A T3 run is claimed stopped only when that is positively confirmed (review of PR #25), against the fake T3 server.

1. A prompt whose acknowledgement was lost may still start a run: an empty thread is then *not* idle.
2. Every live run of the thread is interrupted (each by its ``runId``) and all must be terminal: a newer finished run never
   hides an older live one.
3. A malformed or foreign snapshot says nothing about what runs: unconfirmed, never idle.
4. Every (re)connection checks the server version before anything is read or answered on it.
"""

from __future__ import annotations

import asyncio
import json

import pytest

import providers.t3_adapter as t3_adapter_module
from contracts import CancellationToken
from providers import AdapterStatus
from providers.t3_client import Secret, T3Client
from providers.t3_protocol import METHOD_DISPATCH_COMMAND, interrupt_payload
from tests.providers.t3_fake import TOKEN, FakeT3Server
from tests.providers.test_t3_thread import adapter_for, complete_script, request_for


@pytest.fixture(autouse=True)
def quick_stop_confirmation(monkeypatch):
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 1.5)


def served(version: str) -> dict:
    return {"settings": {"snoozeLimitedThreads": False}, "environment": {"serverVersion": version}}


def record(tmp_path, execution_id="exec-1", **overrides):
    """What ``supervisor.remote_runs`` hands ``confirm_stopped`` for the attempt (recovery or an operator retry): the
    remote-run record of the default attempt (``request_for(tmp_path / "wt")`` on ``adapter_for``), binding included."""

    from types import SimpleNamespace

    from tests.providers.test_t3_thread import INSTANCE, TARGET, config

    request = request_for(tmp_path / "wt", execution_id=execution_id)
    adapter = t3_adapter_module.T3ThreadAdapter(
        selected_target=TARGET, config=config(SimpleNamespace(url="ws://127.0.0.1:9/ws"), tmp_path), instance_id=INSTANCE,
    )
    path = tmp_path / "t3-state" / f"{execution_id}.json"
    value = adapter.remote_run_record(request, t3_adapter_module._AttemptState(path, execution_id))
    value.update(overrides)
    return value


def state_file(tmp_path, execution_id="exec-1"):
    return json.loads((tmp_path / "t3-state" / f"{execution_id}.json").read_text())


def run_appears_after(delay: float):
    """The prompt is accepted, but its run shows up only ``delay`` seconds later (T3 starts runs asynchronously)."""

    async def script(thread, _message):
        await asyncio.sleep(delay)
        await thread.run_started()
        await asyncio.sleep(60)

    return script


def two_runs(older_status="running", newer_status="cancelled"):
    """An older run still going next to a newer one that already ended."""

    async def script(thread, _message):
        await thread.emit("run.created", {"id": "run-1", "ordinal": 1, "status": older_status})
        await thread.emit("run.created", {"id": "run-2", "ordinal": 2, "status": newer_status})
        await asyncio.sleep(60)

    return script


async def subscribed(thread, count=1):
    """Wait until the adapter follows the thread (so dropping connections drops its subscription)."""

    for _ in range(200):
        if len(thread.subscriptions) >= count and thread.connections:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the adapter never subscribed")


def runs_forever():
    async def script(thread, _message):
        await thread.run_started()
        await asyncio.sleep(60)

    return script


# -- 1: a lost prompt acknowledgement ----------------------------------------------------------------------------------


def test_an_empty_thread_after_a_lost_prompt_reply_is_not_confirmed_stopped(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(run_appears_after(4.0)) as server:
        server.drop_after_dispatch = True
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert len(thread.dispatched) == 1 and thread.runs == {}  # the prompt went out; no run is visible yet
        assert state_file(tmp_path)["prompt"] == "sending"
        # Recovery / an operator retry asks again before the run shows up: still not stopped.
        assert adapter.confirm_stopped(record(tmp_path)) is False
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"


def test_a_run_that_appears_after_a_lost_prompt_reply_is_interrupted_and_then_confirmed(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(run_appears_after(0.3)) as server:
        server.drop_after_dispatch = True
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert [item["runId"] for item in thread.interrupts] == ["run-1"]
        assert thread.runs["run-1"]["status"] == "interrupted"
    assert raw.adapter_status is AdapterStatus.PROCESS_FAILED and raw.safe_error_code == "t3_connection_closed"


def test_a_thread_that_was_never_prompted_is_idle(tmp_path):
    """A launch refused before the prompt (here: cancelled) leaves an idle thread: that is confirmed at once."""

    request = request_for(tmp_path / "wt")
    token = CancellationToken()
    with FakeT3Server(runs_forever()) as server:
        adapter = adapter_for(server, tmp_path)
        original = adapter._launch

        async def launch_then_cancel(client, req, state):
            result = await original(client, req, state)
            token.cancel()
            return result

        adapter._launch = launch_then_cancel
        raw = adapter.invoke_raw(request, token)
        assert server.threads["thread-1"].dispatched == []
        assert state_file(tmp_path)["prompt"] == "unsent"
        assert adapter.confirm_stopped(record(tmp_path)) is True
    assert raw.adapter_status is AdapterStatus.CANCELLED


def test_a_state_file_from_before_prompt_tracking_is_read_conservatively(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(run_appears_after(4.0)) as server:
        server.drop_after_dispatch = True
        adapter = adapter_for(server, tmp_path)
        adapter.invoke_raw(request, CancellationToken())
        path = tmp_path / "t3-state" / "exec-1.json"
        data = json.loads(path.read_text())
        del data["prompt"]  # as an older Orchid wrote it: thread known, prompt not acknowledged
        path.write_text(json.dumps(data))
        assert adapter.confirm_stopped(record(tmp_path)) is False


# -- 2: every run, not only the latest -----------------------------------------------------------------------------------


def test_a_newer_finished_run_never_hides_an_older_live_one(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(two_runs(), honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        # Only the live run is interrupted, by its own id; the finished one is never named.
        assert thread.interrupts and {item["runId"] for item in thread.interrupts} == {"run-1"}
        assert thread.runs["run-1"]["status"] == "running"
        assert adapter.confirm_stopped(record(tmp_path)) is False  # an operator retry would start a second worker

        server.honor_interrupts = True
        assert adapter.confirm_stopped(record(tmp_path)) is True
        assert thread.runs["run-1"]["status"] == "interrupted" and thread.runs["run-2"]["status"] == "cancelled"
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"


def test_every_live_run_is_interrupted_by_its_own_id(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(two_runs(newer_status="running")) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert {item["runId"] for item in thread.interrupts} == {"run-1", "run-2"}
        assert thread.interrupts_refused == []
        assert {run["status"] for run in thread.runs.values()} == {"interrupted"}
    assert raw.adapter_status is AdapterStatus.TIMED_OUT


def test_the_fake_interrupts_only_the_named_run(tmp_path):
    """The fake follows the real command: ``run.interrupt`` stops the run it names and no other."""

    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(two_runs(newer_status="running"), honor_interrupts=False) as server:
        adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        server.honor_interrupts = True

        async def interrupt_run_2():
            async with T3Client(server.url, Secret(TOKEN)) as client:
                await client.call(
                    METHOD_DISPATCH_COMMAND,
                    interrupt_payload(command_id="probe-1", thread_id="thread-1", run_id="run-2"),
                )

        asyncio.run(interrupt_run_2())
        thread = server.threads["thread-1"]
        assert thread.runs["run-1"]["status"] == "running" and thread.runs["run-2"]["status"] == "interrupted"


# -- 3: malformed snapshots --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("override", [
    lambda thread: {"thread": {"id": thread.id}, "runs": "not-a-list"},
    lambda thread: {"thread": {"id": thread.id}},  # no run list at all
    lambda thread: {"thread": {"id": thread.id}, "runs": [{"status": "running"}]},  # a run without an id
    lambda thread: {"thread": {"id": "thread-other"}, "runs": []},  # another thread's projection
    lambda thread: {"runs": []},  # no thread
    lambda thread: ["not", "a", "projection"],
])
def test_a_malformed_snapshot_is_never_read_as_idle(tmp_path, override):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(runs_forever(), honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        adapter.invoke_raw(request, CancellationToken())
        server.honor_interrupts = True
        server.snapshot_override = override
        assert adapter.confirm_stopped(record(tmp_path)) is False
        assert server.threads["thread-1"].runs["run-1"]["status"] == "running"
        server.snapshot_override = None
        assert adapter.confirm_stopped(record(tmp_path)) is True


def test_a_thread_read_failure_is_unconfirmed(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(runs_forever(), honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        adapter.invoke_raw(request, CancellationToken())
        original = server._subscribe

        async def broken(connection, request_id, payload):
            await server._send(connection, {"_tag": "Exit", "requestId": request_id, "exit": {"_tag": "Failure"}})

        server._subscribe = broken
        assert adapter.confirm_stopped(record(tmp_path)) is False
        server._subscribe = original


# -- 4: the version pin holds across reconnects --------------------------------------------------------------------------


def test_a_server_replaced_during_a_disconnect_is_refused_before_anything_is_answered(tmp_path):
    request = request_for(tmp_path / "wt")

    async def script(thread, _message):
        await thread.run_started()
        await subscribed(thread)
        # The server is upgraded while Orchid's connection is down.
        thread.server.server_config = served("0.1.16")
        await thread.drop_connections()
        await thread.ask("req-1", "command", command="git status")
        await asyncio.sleep(0.5)
        await thread.finish(
            {"contract_version": "1"}  # never read: the adapter must stop before it follows the thread again
        )
        await asyncio.sleep(60)

    class AcceptAll:
        def decide(self, query):
            from providers.t3_approvals import ApprovalVerdict

            return ApprovalVerdict(True, "standing_policy")

    with FakeT3Server(script) as server:
        raw = adapter_for(server, tmp_path, authorizer=AcceptAll()).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert thread.decisions == {}  # no approval answered on the unapproved server
        assert thread.interrupts == []  # nothing at all is sent to it, an interrupt included
        assert len(thread.subscriptions) == 1  # the thread was never followed again
    # The run may still be going on a server Orchid will not talk to: a human decides (BLOCKED), with the version named.
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"
    assert raw.safe_error_detail == (("server_version", "0.1.16"),)


def test_a_reconnect_to_the_same_approved_server_resumes(tmp_path):
    request = request_for(tmp_path / "wt")

    async def script(thread, message):
        await thread.run_started()
        await subscribed(thread)
        await thread.drop_connections()
        await asyncio.sleep(0.3)
        await complete_script(request, usage=False)(thread, message)

    with FakeT3Server(script) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.calls.count("server.getConfig") >= 2  # checked again on the new connection
    assert raw.adapter_status is AdapterStatus.COMPLETED, raw.safe_error_code
