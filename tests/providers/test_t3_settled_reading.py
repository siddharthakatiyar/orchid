"""Third review of PR #25 (independent review at 3958098), against the fake T3 server. The invariant: a T3 thread is never
taken as stopped (or finished) unless that is positively confirmed from a complete, consistent, current view.

1. A ``remote_run_stopped`` record written by an earlier Orchid (no basis) is not evidence for a T3 run: it is confirmed again.
2. Nothing is concluded from a snapshot while the events after it may still be on their way: a view seen settled is taken
   as the thread's state only once a second full snapshot, after a quiet interval, shows exactly the same position. Work T3
   itself waits on (background items, subagents, a delegated completion) keeps the thread running, and T3's default-on
   ``continueThreadsAfterServerUpdate`` is refused.
3. ``confirm_stopped`` never trusts a state file bound to another attempt (or to none).
4. A launch lost in transit leaves a record that the prompt was never sent, and a thread the recovery lookup itself created
   is idle: the task is not wedged.
Plus the nits: ``v``-prefixed accepted versions in code, ``remote_run_unconfirmed`` in the BLOCKED reason, the version
detail of a refusal met while stopping, and queued runs cancelled instead of interrupted.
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
from state import StateStore
from supervisor import remote_runs
from tests.providers.t3_fake import FakeT3Server
from tests.providers.test_t3_stop_confirmation import record, runs_forever, served, state_file
from tests.providers.test_t3_thread import adapter_for, complete_script, config, report, request_for


@pytest.fixture(autouse=True)
def quick_stop_confirmation(monkeypatch):
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 3.0)


def interrupted_runs(thread) -> set[str]:
    return {item["runId"] for item in thread.interrupts}


# -- 1: stop records from an earlier Orchid ---------------------------------------------------------------------------


def test_a_stop_recorded_by_an_earlier_orchid_is_confirmed_again(tmp_path):
    """Pre-PR Orchid wrote ``remote-run-stopped-<id>`` after concluding from a partial replay. At 3958098 that record
    resolved the run for good: the prober was never asked, a retry launched a second worker beside the live one."""

    store = StateStore(tmp_path / "state.db")
    task_id = "task-legacy"
    store.create_project("proj", str(tmp_path), "main")
    store.create_task(task_id, "proj", "title", "a" * 40)
    remote_runs.record_remote_run(
        store, task_id=task_id, stage="implement", payload={"execution_id": "exec-legacy", "engine": "t3"}
    )
    legacy = {"execution_id": "exec-legacy", "thread_id": "thread-9", "engine": "t3"}
    store.record_artifact(
        artifact_id="remote-run-stopped-exec-legacy", task_id=task_id, kind=remote_runs.REMOTE_RUN_STOPPED_KIND,
        stage="implement", sha256=remote_runs._digest(legacy), payload=legacy,
    )
    assert [run["execution_id"] for run in remote_runs.unresolved_remote_runs(store, task_id)] == ["exec-legacy"]

    probed: list[str] = []
    still_running = lambda run: probed.append(run["execution_id"]) or False  # noqa: E731
    assert remote_runs.confirm_remote_runs_stopped(store, task_id, still_running, stage="retry") is False
    assert probed == ["exec-legacy"]  # the strict reader was asked
    assert remote_runs.confirm_remote_runs_stopped(store, task_id, lambda run: True, stage="retry") is True
    assert remote_runs.unresolved_remote_runs(store, task_id) == []
    stamped = store.get_artifact("remote-run-stopped-v2-exec-legacy")
    assert stamped is not None and stamped["payload"]["basis"] == remote_runs.REMOTE_STOP_BASIS


# -- 2: nothing is concluded before the events after the snapshot -----------------------------------------------------


async def run_two_starts(thread):
    await thread.emit("run.created", {"id": "run-2", "ordinal": 2, "status": "running"})


def test_a_stop_is_never_concluded_from_the_snapshot_alone(tmp_path):
    """0.1.15 sends the snapshot at S, then the events after S. run-1 is stopped; run-2 is created at S+1. At 3958098 the
    snapshot alone (every run terminal) confirmed the stop and run-2 was never interrupted."""

    request = request_for(tmp_path / "wt", timeout=1.0)
    with FakeT3Server(runs_forever()) as server:
        adapter = adapter_for(server, tmp_path)
        assert adapter.invoke_raw(request, CancellationToken()).adapter_status is AdapterStatus.TIMED_OUT
        thread = server.threads["thread-1"]
        server.after_snapshot = run_two_starts
        server.honor_interrupts = False
        assert adapter.confirm_stopped(record(tmp_path)) is False
        assert thread.runs["run-2"]["status"] == "running" and "run-2" in interrupted_runs(thread)
        server.honor_interrupts = True
        assert adapter.confirm_stopped(record(tmp_path)) is True


def test_a_run_is_never_finalized_from_the_snapshot_alone(tmp_path):
    """run-1 finished with its report; right after Orchid's snapshot T3 starts run-2 (a continuation). At 3958098 the
    attempt completed on run-1 while run-2 kept working in the checkout."""

    request = request_for(tmp_path / "wt", timeout=3.0)

    async def finishes_then_continues(thread, _message):
        await thread.run_started()
        await thread.finish(report(request))

    async def continuation_after_run_one(thread):
        for _ in range(200):
            if thread.runs.get("run-1", {}).get("status") == "completed":
                break
            await asyncio.sleep(0.01)
        await run_two_starts(thread)

    with FakeT3Server(finishes_then_continues) as server:
        server.after_snapshot = continuation_after_run_one
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert raw.adapter_status is AdapterStatus.TIMED_OUT, raw
        assert state_file(tmp_path)["final"] is None
        assert "run-2" in interrupted_runs(thread) and thread.runs["run-2"]["status"] == "interrupted"


def test_a_finished_run_completes_after_the_second_read(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert raw.adapter_status is AdapterStatus.COMPLETED
        assert len(server.threads["thread-1"].subscriptions) == 2  # the follow, then the confirming second read
    assert state_file(tmp_path)["final"]["basis"] == t3_adapter_module.FINAL_BASIS


@pytest.mark.parametrize("settings", [
    {"continueThreadsAfterServerUpdate": True},
    {"continueThreadsAfterServerUpdate": False, "projectSettingsOverrides": {"proj-1": {"continueThreadsAfterServerUpdate": True}}},
], ids=["global", "project-override"])
def test_t3_continuing_threads_after_its_own_restart_is_refused(tmp_path, settings):
    """0.1.15 defaults ``continueThreadsAfterServerUpdate`` to true: on a T3 restart it ends run-1 and dispatches run-2 by
    itself. Orchid refuses to work while it is on, like snooze and auto-resume."""

    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), server_config={**served("0.1.13"), "settings": settings}) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.launches == []
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_auto_routing_enabled"


def test_background_work_t3_waits_on_keeps_the_thread_running(tmp_path):
    """run-1 completed, but a background command it started is still running: when it ends T3 wakes the thread with a new
    run (``ProviderContinuationService``, no setting). At 3958098 the attempt completed and recovery retired the checkout.
    Since round 4 the report being in, the leftover command is stopped (``thread.stop``) and the settled thread taken; while
    T3 does not apply that stop, nothing is concluded."""

    request = request_for(tmp_path / "wt", timeout=2.0)

    async def leaves_a_background_command(thread, _message):
        await thread.run_started()
        await thread.emit("turn-item.updated", {
            "id": "turn-item:bg", "type": "command_execution", "input": "sleep 600", "status": "running", "runId": "run-1",
        })
        await thread.finish(report(request))

    with FakeT3Server(leaves_a_background_command, honor_interrupts=False) as server:
        server.settle_items_on_run_end = False
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        assert state_file(tmp_path)["final"] is None
        assert server.threads["thread-1"].thread_stops  # the leftover work was asked to stop
        assert adapter.confirm_stopped(record(tmp_path)) is False
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"


def snapshot(sequence: int, **projection):
    return {"kind": "snapshot", "snapshotSequence": sequence, "projection": {
        "thread": {"id": "t"}, "runs": [{"id": "run-1", "ordinal": 1, "status": "completed"}], **projection,
    }}


@pytest.mark.parametrize("projection", [
    {"subagents": [{"id": "node-1", "status": "running"}]},
    {"providerThreads": [{"id": "pt-1", "pendingBackgroundTasks": [{"taskId": "x", "kind": "background_task"}]}]},
    {"runs": [{"id": "run-1", "ordinal": 1, "status": "completed", "delegatedCompletion": {
        "disposition": "open", "nextGeneration": 2, "delivery": {"generation": 1, "messageId": "m-1", "taskIds": ["a"]}}}]},
    {"turnItems": [{"id": "item-1", "type": "dynamic_tool", "status": "waiting"}]},
], ids=["subagent", "provider-background-task", "delegated-completion", "dynamic-tool"])
def test_work_t3_waits_on_is_never_quiescent(projection):
    reader = proto.ThreadStreamReader("t")
    reader.read(snapshot(5, **projection))
    assert not reader.quiescent() and reader.final_run() is None


def test_only_a_second_snapshot_at_the_same_position_confirms():
    first = proto.ThreadStreamReader("t")
    first.read(snapshot(5))
    same, ahead, other = (proto.ThreadStreamReader("t") for _ in range(3))
    same.read(snapshot(5))
    ahead.read(snapshot(6))  # events the first reader has not applied yet
    other.read(snapshot(5, runs=[{"id": "run-1", "ordinal": 1, "status": "failed"}]))
    assert first.settled_against(same)
    assert not first.settled_against(ahead) and not first.settled_against(other)
    assert not first.settled_against(proto.ThreadStreamReader("t"))  # no snapshot at all


# -- 3: a foreign or unbound state file -------------------------------------------------------------------------------


@pytest.mark.parametrize("bound_to", [None, "another-checkout"])
def test_a_foreign_or_unbound_state_file_is_never_proof_of_a_stop(tmp_path, bound_to):
    """This attempt's thread still runs, but its state file was replaced by one of the same execution id holding a final
    record with the current basis, bound to another checkout (a state directory shared across projects) or to none. At
    3958098 ``confirm_stopped`` returned True on that file without contacting T3."""

    request = request_for(tmp_path / "wt", timeout=1.0)
    with FakeT3Server(runs_forever(), honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        assert adapter.invoke_raw(request, CancellationToken()).adapter_status is AdapterStatus.UNCERTAIN
        intent = record(tmp_path)
        binding = None if bound_to is None else {**state_file(tmp_path)["binding"], "worktree_path": str(tmp_path / bound_to)}
        path = tmp_path / "t3-state" / "exec-1.json"
        path.write_text(json.dumps({
            "command_id": "exec-1", "thread_id": "thread-1", "prompt": "sent", "message_dispatched": True, "binding": binding,
            "final": {"basis": t3_adapter_module.FINAL_BASIS, "run": {"id": "run-1", "ordinal": 1, "status": "completed"}},
        }))
        assert adapter.confirm_stopped(intent) is False  # run-1 still runs: T3 is read, not the foreign file
        assert server.threads["thread-1"].runs["run-1"]["status"] == "running"
        assert json.loads(path.read_text())["binding"] == binding  # and the foreign file is left as it was


# -- 4: a launch lost in transit --------------------------------------------------------------------------------------


def test_a_launch_lost_in_transit_never_wedges_the_task(tmp_path):
    """The connection drops during ``launchThread`` before the thread exists. At 3958098 no state file existed, recovery
    created a fresh thread and judged it "prompt may have been sent": never confirmed, retries refused for good."""

    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        server.drop_on_launch = True
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        assert raw.adapter_status is not AdapterStatus.COMPLETED and server.threads == {}
        assert state_file(tmp_path)["prompt"] == "unsent" and state_file(tmp_path)["binding"] is not None
        assert adapter.confirm_stopped(record(tmp_path)) is True
        assert server.threads["thread-1"].dispatched == []  # the lookup never prompts


def test_a_thread_the_recovery_lookup_created_itself_is_idle(tmp_path):
    """Even with the state file gone, ``resumed: false`` shows the lookup created the thread: it never had a prompt."""

    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        server.drop_on_launch = True
        adapter = adapter_for(server, tmp_path)
        adapter.invoke_raw(request, CancellationToken())
        (tmp_path / "t3-state" / "exec-1.json").unlink(missing_ok=True)
        assert adapter.confirm_stopped(record(tmp_path)) is True


# -- nits -------------------------------------------------------------------------------------------------------------


def test_accepted_versions_built_in_code_are_normalized_like_the_parser():
    cfg = config(SimpleNamespace(url="ws://127.0.0.1:9/ws"), __import__("pathlib").Path("/tmp"),
                 accepted_server_versions=("v0.1.15", "0.1.15"))
    assert cfg.accepted_server_versions == ("0.1.15",) and cfg.accepts_server_version("0.1.15")


def test_a_version_refusal_met_while_stopping_keeps_its_detail(tmp_path):
    """The attempt timed out; meanwhile T3 was replaced by a version the owner did not accept, so the stop cannot be
    confirmed. The result says which version to vet (at 3958098 only ``t3_thread_may_be_running`` remained)."""

    request = request_for(tmp_path / "wt", timeout=1.0)

    async def replaced_while_running(thread, _message):
        await thread.run_started()
        thread.server.server_config = served("0.1.99")
        await asyncio.sleep(60)

    with FakeT3Server(replaced_while_running) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"
    assert raw.safe_error_detail == (("server_version", "0.1.99"),)


def test_a_queued_run_is_cancelled_not_interrupted(tmp_path):
    """0.1.15 refuses ``run.interrupt`` for a queued run ("not interruptible"); at 3958098 that refusal made the stop
    unconfirmed (BLOCKED) although cancelling the queued run stops it."""

    request = request_for(tmp_path / "wt", timeout=1.0)

    async def with_a_queued_run(thread, _message):
        await thread.run_started()
        await thread.emit("run.created", {"id": "run-2", "ordinal": 2, "status": "queued"})
        await asyncio.sleep(60)

    with FakeT3Server(with_a_queued_run) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert thread.runs["run-2"]["status"] == "cancelled"
        assert any(item["type"] == "queued-run.cancel" and item["runId"] == "run-2" for item in thread.dispatched_all)
    assert raw.adapter_status is AdapterStatus.TIMED_OUT


def test_the_blocked_reason_says_the_remote_run_is_unconfirmed(tmp_path, monkeypatch):
    """The supervisor meets a reviewer invocation without a result while its T3 thread may still run: the BLOCKED reason
    names ``remote_run_unconfirmed`` (at 3958098 only ``needs_human``)."""

    from supervisor.supervisor import TruthSliceSupervisor
    from tests.orchidctl.test_t3_round3 import crashed_in_review, stuck

    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = crashed_in_review(tmp_path, monkeypatch, server)
        server.honor_interrupts = False
        options = engine.options_for(ctx, "truth-slice-demo")
        outcome = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
    task = store.get_task(fixture.ticket["task_id"])
    assert outcome.state == "BLOCKED" and task["state_reason"].endswith(":remote_run_unconfirmed"), task["state_reason"]
