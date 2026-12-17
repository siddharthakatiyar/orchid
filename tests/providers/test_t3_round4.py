"""Fourth review of PR #25 (independent review at aa32238), against the fake T3 server speaking 0.1.15. The invariant: a T3
thread is never taken as stopped (or finished) unless that is positively confirmed, and a healthy run is never hung or
killed by Orchid's own logic.

1. Background work left after every run settled. Work T3 does not wait on (a dev server, ``awaited`` unset) still ends in a
   wake run, so it is stopped with ``thread.stop`` once the worker's report is in, and the settled thread is then taken.
   Work T3 waits on, or work of a worker whose report is not in, is waited for. A stop or recovery that finds every run
   settled but such work left sends ``thread.stop`` (no run is left for ``run.interrupt`` to name) instead of nothing.
2. A decline carries ``feedback`` only where T3 takes it (``responseCapability`` live with ``supportsFeedback``, not
   ``user_input``); anywhere else T3 refuses the whole answer. A decision recorded with feedback by an earlier Orchid is
   replayed without it.
3. ``IdleCompactionService`` (``beforeCacheExpires``) would dispatch ``/compact`` into a finished thread by itself: refused.
Nit: ``provider-thread.updated`` replaces the record, so an emptied ``pendingBackgroundTasks`` does not linger.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import providers.t3_adapter as t3_adapter_module
import providers.t3_protocol as proto
from contracts import CancellationToken
from providers import AdapterStatus
from providers.t3_approvals import ApprovalVerdict
from tests.providers.t3_fake import FakeT3Server
from tests.providers.test_t3_stop_confirmation import record, served, state_file
from tests.providers.test_t3_thread import adapter_for, config, report, request_for

NIGHTLY = "0.1.15-nightly.20261205.5786"
CODEX_CAPABILITY = {"type": "live", "providerSessionId": "ps-codex-1"}  # 0.1.15 Codex: no supportsFeedback
CLAUDE_CAPABILITY = {"type": "live", "providerSessionId": "ps-claude-1", "supportsFeedback": True}


@pytest.fixture(autouse=True)
def quick_stop_confirmation(monkeypatch):
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 3.0)


def other_commands(thread) -> list[str]:
    return [command["type"] for command in thread.dispatched_all if command["type"] != "message.dispatch"]


# -- 1: background work left after the runs settled -------------------------------------------------------------------


def leaves_background_work(request, *, task=None, item=None, output=True):
    async def script(thread, _message):
        await thread.run_started()
        if task is not None:
            await thread.emit("provider-thread.updated", {
                "id": "pt-1", "appThreadId": thread.id, "status": "idle", "pendingBackgroundTasks": [task],
            })
        if item is not None:
            await thread.emit("turn-item.updated", {"id": "turn-item:bg", "runId": "run-1", "status": "running", **item})
        if output:
            await thread.finish(report(request))
        else:
            await thread.emit("run.updated", {"id": "run-1", "ordinal": 1, "status": "completed"})

    return script


@pytest.mark.parametrize("left", [
    {"task": {"taskId": "bg-server-1", "kind": "command", "runId": "run-1"}},
    {"task": {"taskId": "monitor-1", "kind": "monitor"}},
    {"item": {"type": "command_execution", "input": "npm run dev"}},
], ids=["provider-task-command", "provider-task-monitor", "command-item"])
def test_a_finished_worker_leaving_unawaited_background_work_completes(tmp_path, left):
    """The worker submitted its report and ended its run, leaving a dev server running (0.1.15: a non-awaited command does
    not hold completion, but ending it would wake the thread). At aa32238 the attempt hung until its deadline, sent no
    stop (no live run to name) and reported the thread may be running."""

    request = request_for(tmp_path / "wt", timeout=4.0)
    with FakeT3Server(leaves_background_work(request, **left)) as server:
        server.settle_items_on_run_end = False
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert raw.adapter_status is AdapterStatus.COMPLETED, raw
        assert set(other_commands(thread)[:-1]) == {"thread.stop"}
        assert other_commands(thread)[-1] == "thread.settle"
        assert thread.dispatched_all[-1]["expectedLatestRunId"] == "run-1"
        assert state_file(tmp_path)["final"]["run"]["id"] == "run-1"
        assert not proto.ThreadView(provider_threads=dict(thread.projected["providerThreads"])).background_tasks()


def test_a_leftover_stop_t3_does_not_apply_is_never_concluded(tmp_path):
    request = request_for(tmp_path / "wt", timeout=2.0)
    task = {"taskId": "bg-server-1", "kind": "command"}
    with FakeT3Server(leaves_background_work(request, task=task), honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        assert server.threads["thread-1"].thread_stops  # asked
        assert state_file(tmp_path)["final"] is None
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"


def test_background_work_of_a_worker_without_a_report_is_waited_for(tmp_path):
    """No report yet: the worker may be waiting for the background command to wake it. Nothing is stopped; the wake run
    finishes the work."""

    request = request_for(tmp_path / "wt", timeout=10.0)

    async def script(thread, _message):
        await leaves_background_work(request, item={"type": "command_execution", "input": "pytest -q"}, output=False)(thread, _message)
        await asyncio.sleep(1.5)
        await thread.emit("turn-item.updated", {**thread.projected["turnItems"]["turn-item:bg"], "status": "completed"})
        await thread.emit("run.created", {"id": "run-2", "ordinal": 2, "status": "running"})
        await thread.emit("run.output-submitted", {"runId": "run-2", "output": {"value": report(request)}})
        await thread.emit("run.updated", {"id": "run-2", "ordinal": 2, "status": "completed"})

    with FakeT3Server(script) as server:
        server.settle_items_on_run_end = False
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert other_commands(server.threads["thread-1"]) == ["thread.settle"]
        assert server.threads["thread-1"].dispatched_all[-1]["expectedLatestRunId"] == "run-2"
    assert raw.adapter_status is AdapterStatus.COMPLETED and raw.native_turn_id == "run-2"


def test_awaited_background_work_is_waited_for_and_its_end_is_read_from_the_whole_record(tmp_path):
    """An awaited task holds completion (T3 waits on it): waited for, not stopped. T3 then writes the provider thread's whole
    record without the task; at aa32238 the view merged it with the old record, kept the stale task and hung."""

    request = request_for(tmp_path / "wt", timeout=4.0)
    task = {"taskId": "bg-tests-1", "kind": "command", "awaited": True}

    async def script(thread, _message):
        await leaves_background_work(request, task=task)(thread, _message)
        await asyncio.sleep(1.0)
        await thread.emit("provider-thread.updated", {"id": "pt-1", "appThreadId": thread.id, "status": "idle"})

    with FakeT3Server(script) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert other_commands(server.threads["thread-1"]) == ["thread.settle"]
    assert raw.adapter_status is AdapterStatus.COMPLETED


def subagent_left_running(cancel: CancellationToken | None = None):
    async def script(thread, _message):
        thread.server.settle_items_on_run_end = False
        await thread.run_started()
        await thread.emit("subagent.updated", {"id": "sub-1", "origin": "app_owned", "runId": "run-1", "status": "running"})
        await thread.emit("turn-item.updated", {"id": "ti-sub-1", "type": "subagent", "runId": "run-1", "status": "running"})
        await thread.emit("run.updated", {"id": "run-1", "ordinal": 1, "status": "completed"})
        if cancel is not None:
            cancel.cancel()

    return script


def test_a_cancel_after_the_runs_settled_stops_the_remaining_work(tmp_path):
    """run-1 completed after starting a subagent; the attempt is cancelled before the wake run. At aa32238 the stop sent
    nothing (no live run) and the attempt was reported possibly running, for good."""

    cancel = CancellationToken()
    request = request_for(tmp_path / "wt", timeout=10.0)
    with FakeT3Server(subagent_left_running(cancel)) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, cancel)
        thread = server.threads["thread-1"]
        assert "thread.stop" in other_commands(thread)
        assert thread.projected["subagents"]["sub-1"]["status"] == "interrupted"
    assert raw.adapter_status is AdapterStatus.CANCELLED


def test_recovery_of_a_thread_whose_runs_settled_stops_the_remaining_work(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.0)
    with FakeT3Server(subagent_left_running(), honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        assert raw.adapter_status is AdapterStatus.UNCERTAIN  # the stop was not applied: never concluded
        server.honor_interrupts = True
        before = len(server.threads["thread-1"].thread_stops)
        assert adapter.confirm_stopped(record(tmp_path)) is True
        assert len(server.threads["thread-1"].thread_stops) > before


# -- 2: feedback only where T3 takes it -------------------------------------------------------------------------------


def declines(request, request_id="req-1", kind="command", **detail):
    async def script(thread, _message):
        await thread.run_started()
        await thread.ask(request_id, kind, command="rm -rf /tmp/forbidden", **detail)
        if await thread.wait_decision(request_id, timeout=8.0) == "decline":
            await thread.finish(report(request))

    return script


@pytest.mark.parametrize("kind, capability", [
    ("command", CODEX_CAPABILITY), ("user_input", CLAUDE_CAPABILITY), ("command", None),
], ids=["codex-live-no-feedback", "user-input", "no-capability"])
def test_a_decline_where_t3_takes_no_feedback_is_sent_without_it(tmp_path, kind, capability):
    """At aa32238 every decline carried feedback: T3 refused the answer each time until the approval timeout, then the
    healthy run was stopped (``t3_call_failed``)."""

    request = request_for(tmp_path / "wt", timeout=10.0)
    detail = {} if capability is None else {"responseCapability": capability}
    with FakeT3Server(declines(request, kind=kind, **detail)) as server:
        adapter = adapter_for(server, tmp_path, cfg=config(server, tmp_path, approval_timeout_seconds=2.0))
        raw = adapter.invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        answers = [c for c in thread.dispatched_all if c["type"] == "runtime-request.respond"]
        assert thread.responds_refused == [] and answers and all("feedback" not in c for c in answers)
        assert thread.decisions == {"req-1": "decline"}
    assert raw.adapter_status is AdapterStatus.COMPLETED
    assert state_file(tmp_path)["decided"]["req-1"]["feedback"] is None


def test_a_decline_of_a_claude_approval_keeps_its_feedback(tmp_path):
    request = request_for(tmp_path / "wt", timeout=10.0)
    with FakeT3Server(declines(request, responseCapability=CLAUDE_CAPABILITY)) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        answers = [c for c in server.threads["thread-1"].dispatched_all if c["type"] == "runtime-request.respond"]
        assert [c["feedback"] for c in answers] == ["Declined by Orchid policy: no_authorizer."]
    assert raw.adapter_status is AdapterStatus.COMPLETED


class _Client:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def call(self, method, payload):
        self.sent.append(payload)
        return {"sequence": 1}


def test_a_recorded_decision_with_feedback_t3_would_refuse_is_replayed_without_it(tmp_path):
    adapter = t3_adapter_module.T3ThreadAdapter(
        selected_target=SimpleNamespace(provider_alias="t3-claude", independence_group="anthropic", native_model_id="m"),
        config=config(SimpleNamespace(url="ws://127.0.0.1:9/ws"), tmp_path), instance_id="claudeAgent",
    )
    state = t3_adapter_module._AttemptState(tmp_path / "t3-state" / "exec-1.json", "exec-1")
    state.decided["req-1"] = {
        "command_id": "exec-1-resp-x", "decision": "decline", "reason": "no_authorizer",
        "feedback": "Declined by Orchid policy: no_authorizer.",
    }
    view = proto.ThreadView()
    view.requests["req-1"] = {"id": "req-1", "kind": "command", "status": "pending", "responseCapability": CODEX_CAPABILITY}
    client = _Client()

    class Never:
        def decide(self, _query):
            raise AssertionError("a recorded decision is never decided again")

    asyncio.run(adapter._answer_pending(client, state, "thread-1", view, Never(), {}, 0.0))
    # The payload changed, and T3 keeps a ``rejected`` receipt for the old commandId: sent under the next one (round 5).
    rotated = t3_adapter_module._respond_command_id("exec-1", "req-1", 1)
    assert client.sent == [proto.respond_payload(
        command_id=rotated, thread_id="thread-1", request_id="req-1", decision="decline",
    )]
    recorded = json.loads(state.path.read_text())["decided"]["req-1"]
    assert recorded["feedback"] is None and recorded["command_id"] == rotated and recorded["rotation"] == 1


@pytest.mark.parametrize("request_, decision, expected", [
    ({"kind": "command", "responseCapability": CLAUDE_CAPABILITY}, "decline", True),
    ({"kind": "command", "responseCapability": CLAUDE_CAPABILITY}, "accept", False),
    ({"kind": "user_input", "responseCapability": CLAUDE_CAPABILITY}, "decline", False),
    ({"kind": "command", "responseCapability": CODEX_CAPABILITY}, "decline", False),
    ({"kind": "command", "responseCapability": {**CLAUDE_CAPABILITY, "supportsFeedback": "true"}}, "decline", False),
    ({"kind": "command", "responseCapability": {"type": "message", "supportsFeedback": True}}, "decline", False),
    ({"kind": "command"}, "decline", False),
])
def test_feedback_follows_the_0_1_15_rule(request_, decision, expected):
    assert proto.request_accepts_feedback(request_, decision) is expected


# -- 3: server-side idle compaction -----------------------------------------------------------------------------------


def settings_config(**settings):
    return {**served(NIGHTLY), "settings": {"snoozeLimitedThreads": False, "continueThreadsAfterServerUpdate": False,
                                             "compactIdleThreads": False, **settings}}


@pytest.mark.parametrize("settings", [
    {"compactIdleThreads": True},
    {"compactIdleThreads": "beforeCacheExpires"},
    {"idleCompaction": "beforeCacheExpires"},
    {"providerInstances": {"claudeAgent": {"driver": "claudeAgent", "config": {"idleCompaction": "beforeCacheExpires"}}}},
    # A per-instance "off" does not lift a global on: T3 uses the global mode whenever the instance config fails to decode.
    {"idleCompaction": "beforeCacheExpires",
     "providerInstances": {"claudeAgent": {"driver": "claudeAgent", "config": {"idleCompaction": "off"}}}},
], ids=["legacy-switch", "legacy-mode", "global-mode", "instance-override", "global-on-instance-off"])
def test_idle_compaction_that_dispatches_by_itself_is_refused(tmp_path, settings):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(leaves_background_work(request), server_config=settings_config(**settings)) as server:
        raw = adapter_for(server, tmp_path, cfg=config(server, tmp_path, accepted_server_versions=(NIGHTLY,))).invoke_raw(
            request, CancellationToken(),
        )
        assert server.launches == []
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_idle_compaction_enabled"


def test_idle_compaction_off_by_default_is_served(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(leaves_background_work(request), server_config=settings_config()) as server:
        raw = adapter_for(server, tmp_path, cfg=config(server, tmp_path, accepted_server_versions=(NIGHTLY,))).invoke_raw(
            request, CancellationToken(),
        )
    assert raw.adapter_status is AdapterStatus.COMPLETED


@pytest.mark.parametrize("settings, expected", [
    ({}, []),  # decoded defaults: compactIdleThreads false, no idleCompaction -> onReturn
    ({"compactIdleThreads": False, "idleCompaction": "onReturn"}, []),
    ({"idleCompaction": "off"}, []),
    ({"idleCompaction": "beforeCacheExpires"}, ["claudeAgent", "claude-work"]),
    # Only claudeAgent instances compact (``IdleCompactionService``): a Codex instance, or an id with another driver, never.
    ({"idleCompaction": "beforeCacheExpires", "providerInstances": {"claudeAgent": {"driver": "codex"}}}, ["claude-work"]),
    ({"providerInstances": {"claude-work": {"driver": "claudeAgent", "config": {"idleCompaction": "beforeCacheExpires"}}}},
     ["claude-work"]),
    ({"providerInstances": {"codex": {"driver": "codex", "config": {"idleCompaction": "beforeCacheExpires"}}}}, []),
    ({"providerInstances": {"claude-work": {"driver": "claudeAgent", "config": {"idleCompaction": "default"}}}}, []),
    ({"providerInstances": {"claude-work": {"driver": "claudeAgent", "config": {"idleCompaction": "bogus"}}},
      "compactIdleThreads": True}, ["claudeAgent", "claude-work"]),
])
def test_resolve_idle_compaction_mirrors_t3(settings, expected):
    instances = {"claude-work": {"driver": "claudeAgent"}, **settings.get("providerInstances", {})}
    merged = {**settings, "providerInstances": instances}
    assert proto.idle_compaction_instances({"settings": merged}, ["claudeAgent", "claude-work", "codex"]) == sorted(expected)
    assert proto.idle_compaction_instances({"environment": {}}, ["claudeAgent"]) == []


# -- nit / mirrors ----------------------------------------------------------------------------------------------------


def test_provider_thread_updates_replace_the_record():
    view = proto.ThreadView()
    view.ingest_event({"type": "provider-thread.updated", "payload": {
        "id": "pt-1", "pendingBackgroundTasks": [{"taskId": "x", "kind": "command", "awaited": True}]}})
    assert view.pending_continuation() and view.continuation_holds()
    view.ingest_event({"type": "provider-thread.updated", "payload": {"id": "pt-1", "status": "idle"}})
    assert not view.pending_continuation()


@pytest.mark.parametrize("tasks, holds", [
    ([{"taskId": "a", "kind": "command"}], False),
    ([{"taskId": "a", "kind": "monitor"}], False),
    ([{"taskId": "a", "kind": "command", "awaited": True}], True),
    ([{"taskId": "a", "kind": "subagent"}], True),
    ([{"taskId": "a", "kind": "background_task"}], True),
    ([{"taskId": "a", "kind": "something-new"}], True),
    (["not-a-task"], True),
])
def test_continuation_holds_mirrors_background_work_holds_completion(tasks, holds):
    view = proto.ThreadView(provider_threads={"pt-1": {"id": "pt-1", "pendingBackgroundTasks": tasks}})
    assert view.pending_continuation() and view.continuation_holds() is holds


@pytest.mark.parametrize("watch, snapshot, holds", [
    ({"checksPending": True}, {"state": "open"}, True),
    ({"checksPending": False, "until": "checks"}, {"state": "open"}, False),
    ({"checksPending": False, "until": "merged"}, {"state": "open"}, True),
])
def test_a_watched_pull_request_is_pending_work(watch, snapshot, holds):
    reader = proto.ThreadStreamReader("t")
    link = {"host": "github.com", "repository": "o/r", "number": 1, "source": "agent", "snapshot": snapshot, "watch": watch}
    reader.read({"kind": "snapshot", "snapshotSequence": 3, "projection": {
        "thread": {"id": "t", "pullRequests": [link]}, "runs": [{"id": "run-1", "ordinal": 1, "status": "completed"}],
    }})
    assert reader.view.pending_continuation() and not reader.quiescent() and reader.view.continuation_holds() is holds
    reader.read({"kind": "event", "sequence": 4, "event": {"type": "thread.pull-request-link-updated", "payload": {
        **{k: v for k, v in link.items() if k != "watch"}}}})
    assert reader.quiescent()


def test_settlement_can_be_disabled(tmp_path):
    from dataclasses import replace
    request = request_for(tmp_path / "wt", timeout=4.0)

    async def script(thread, _message):
        await thread.finish(report(request))

    with FakeT3Server(script) as server:
        adapter = adapter_for(server, tmp_path)
        adapter.config = replace(adapter.config, settle_threads=False)
        raw = adapter.invoke_raw(request, CancellationToken())
        assert raw.adapter_status is AdapterStatus.COMPLETED
        assert other_commands(server.threads["thread-1"]) == []
