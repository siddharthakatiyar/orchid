"""A T3 thread is judged finished or stopped only from a full, current, strictly read view of it (second review of PR #25),
against the fake T3 server.

1. A reconnect never judges a partial replay: every subscription starts from a full snapshot.
2. Without the attempt's own record, a thread found by its launch intent with no run is not idle.
3. A snapshot with a run that has no id, two entries for one run or an unknown status is never judged.
4. A final record written by an earlier Orchid is not proof of a stop: the thread is read again.
Plus the protocol nits: semver without leading zeros, ``run.interrupt`` always names its run.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import providers.t3_adapter as t3_adapter_module
import providers.t3_protocol as proto
from contracts import CancellationToken
from providers import AdapterStatus
from tests.providers.t3_fake import FakeT3Server
from tests.providers.test_t3_stop_confirmation import record, run_appears_after, runs_forever, state_file, subscribed, two_runs
from tests.providers.test_t3_thread import adapter_for, request_for

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "t3" / "protocol-0.1.13.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def quick_stop_confirmation(monkeypatch):
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 1.5)


def runs_rewritten(rewrite):
    """A snapshot override that keeps the real projection and replaces its run list with ``rewrite(runs)``."""

    def override(thread):
        projection = thread.projection()
        projection["runs"] = rewrite([dict(run) for run in projection["runs"]])
        return projection

    return override


# -- 1: a reconnect never judges a partial replay ---------------------------------------------------------------------


def test_a_reconnect_never_finalizes_from_a_partial_replay(tmp_path):
    """While Orchid is disconnected run-1 is cancelled and run-2 starts. Replaying the missed events one by one passes a
    point where every run *seen so far* is terminal; at 4978931 the attempt was finalized there and recovery retired the
    checkout while run-2 ran."""

    request = request_for(tmp_path / "wt", timeout=2.5)

    async def script(thread, _message):
        await thread.run_started()
        await subscribed(thread)
        await thread.drop_connections()
        await thread.emit("run.updated", {"id": "run-1", "ordinal": 1, "status": "cancelled"})
        await thread.emit("run.created", {"id": "run-2", "ordinal": 2, "status": "running"})
        await asyncio.sleep(60)

    with FakeT3Server(script, honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert thread.runs["run-2"]["status"] == "running"
        assert state_file(tmp_path)["final"] is None  # nothing was finalized
        assert {item["runId"] for item in thread.interrupts} == {"run-2"}  # the live run was seen and interrupted
        assert adapter.confirm_stopped(record(tmp_path)) is False  # recovery must not retire the checkout
        server.honor_interrupts = True
        assert adapter.confirm_stopped(record(tmp_path)) is True
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"


# -- 2: a lost state file keeps the dispatch uncertainty --------------------------------------------------------------


def test_a_lost_state_file_never_makes_an_empty_thread_idle(tmp_path):
    """The prompt was accepted but its reply lost and the run is late. With the state file the stop is unconfirmed; with
    it gone, recovery finds the thread again by its launch intent: still unconfirmed (at 4978931: idle, checkout retired)."""

    request = request_for(tmp_path / "wt")
    with FakeT3Server(run_appears_after(30.0)) as server:
        server.drop_after_dispatch = True
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        assert raw.adapter_status is AdapterStatus.UNCERTAIN
        path = tmp_path / "t3-state" / "exec-1.json"
        intent = adapter.remote_run_record(request, t3_adapter_module._AttemptState(path, "exec-1"))
        assert adapter.confirm_stopped(intent) is False

        path.unlink()
        assert adapter.confirm_stopped(intent) is False
        assert server.threads["thread-1"].runs == {}  # the run has not appeared yet: nothing showed it never would
        path.write_text("{not json")  # an unreadable record says nothing either
        assert adapter.confirm_stopped(intent) is False


def test_a_lost_state_file_still_confirms_a_thread_whose_runs_all_ended(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(runs_forever()) as server:
        adapter = adapter_for(server, tmp_path)
        assert adapter.invoke_raw(request, CancellationToken()).adapter_status is AdapterStatus.TIMED_OUT
        path = tmp_path / "t3-state" / "exec-1.json"
        intent = adapter.remote_run_record(request, t3_adapter_module._AttemptState(path, "exec-1"))
        path.unlink()
        assert adapter.confirm_stopped(intent) is True  # run-1 is visible and interrupted: positively stopped


# -- 3: malformed snapshots are never judged --------------------------------------------------------------------------


def test_following_never_drops_a_run_without_an_id(tmp_path):
    """The snapshot lists a live run without an id next to a newer cancelled run. At 4978931 the id-less run was dropped
    and the cancelled one accepted as the final run."""

    def strip_run_1(runs):
        return [{k: v for k, v in run.items() if k != "id"} if run["id"] == "run-1" else run for run in runs]

    request = request_for(tmp_path / "wt", timeout=2.0)
    with FakeT3Server(two_runs(), honor_interrupts=False) as server:
        server.snapshot_override = runs_rewritten(strip_run_1)
        adapter = adapter_for(server, tmp_path)
        raw = adapter.invoke_raw(request, CancellationToken())
        assert state_file(tmp_path)["final"] is None
        assert adapter.confirm_stopped(record(tmp_path)) is False
        assert server.threads["thread-1"].runs["run-1"]["status"] == "running"
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"


@pytest.mark.parametrize("rewrite", [
    # two entries for one run: the cancelled one overwrote the running one at 4978931
    lambda runs: [*runs, {**runs[0], "status": "cancelled"}],
    lambda runs: [{**runs[0], "status": "cancelled"}, *runs],
    # a status outside the pinned set
    lambda runs: [{**run, "status": "paused"} for run in runs],
    lambda runs: [{k: v for k, v in run.items() if k != "status"} for run in runs],
], ids=["duplicate-after", "duplicate-before", "unknown-status", "no-status"])
def test_stop_confirmation_never_judges_an_inconsistent_snapshot(tmp_path, rewrite):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(runs_forever(), honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        adapter.invoke_raw(request, CancellationToken())
        server.snapshot_override = runs_rewritten(rewrite)
        assert adapter.confirm_stopped(record(tmp_path)) is False
        server.honor_interrupts = True
        server.snapshot_override = None
        assert adapter.confirm_stopped(record(tmp_path)) is True


def test_following_never_finalizes_from_a_snapshot_with_duplicate_runs(tmp_path):
    def duplicate(runs):
        live = next(run for run in runs if run["id"] == "run-1")
        return [*runs, {**live, "status": "cancelled"}]

    request = request_for(tmp_path / "wt", timeout=2.0)
    with FakeT3Server(two_runs(), honor_interrupts=False) as server:
        server.snapshot_override = runs_rewritten(duplicate)
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert state_file(tmp_path)["final"] is None
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"


# -- 4: a legacy final record is read again ---------------------------------------------------------------------------


def test_a_final_record_from_an_earlier_version_is_not_proof_of_a_stop(tmp_path):
    """main wrote a final record for a newer cancelled run while an older run was live, and the stop record was lost. At
    4978931 recovery trusted that record without asking T3 and retired the checkout."""

    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(two_runs(), honor_interrupts=False) as server:
        adapter = adapter_for(server, tmp_path)
        adapter.invoke_raw(request, CancellationToken())
        path = tmp_path / "t3-state" / "exec-1.json"
        data = json.loads(path.read_text())
        data["final"] = {"run": {"id": "run-2", "ordinal": 2, "status": "cancelled"}, "attempts": [], "failures": []}
        path.write_text(json.dumps(data))
        subscriptions = len(server.threads["thread-1"].subscriptions)

        assert adapter.confirm_stopped(record(tmp_path)) is False
        assert len(server.threads["thread-1"].subscriptions) > subscriptions  # T3 was asked
        server.honor_interrupts = True
        assert adapter.confirm_stopped(record(tmp_path)) is True


def test_a_legacy_final_record_with_t3_unreachable_is_unconfirmed(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(two_runs()) as server:
        adapter = adapter_for(server, tmp_path)
        adapter.invoke_raw(request, CancellationToken())
        path = tmp_path / "t3-state" / "exec-1.json"
        data = json.loads(path.read_text())
        data["final"] = {"run": {"id": "run-2", "ordinal": 2, "status": "cancelled"}, "attempts": [], "failures": []}
        path.write_text(json.dumps(data))
    # The server is gone.
    assert adapter.confirm_stopped(record(tmp_path)) is False


def test_a_final_record_from_a_strict_view_is_trusted(tmp_path):
    from tests.providers.test_t3_thread import complete_script

    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        adapter = adapter_for(server, tmp_path)
        assert adapter.invoke_raw(request, CancellationToken()).adapter_status is AdapterStatus.COMPLETED
        assert state_file(tmp_path)["final"]["basis"] == t3_adapter_module.FINAL_BASIS
    assert adapter.confirm_stopped(record(tmp_path)) is True  # no connection needed


# -- the strict reader over the recorded protocol ---------------------------------------------------------------------


def test_the_reader_accepts_the_recorded_stream():
    launch = FIXTURE["launch"]["exit"]["exit"]["value"]
    reader = proto.ThreadStreamReader(launch["threadId"])
    reader.read({"kind": "snapshot", "snapshotSequence": 53800, "projection": launch["projection"]})
    reader.read({"kind": "synchronized"})
    for item in FIXTURE["stream_items"]:
        reader.read(item)
    assert reader.current and reader.view.runs


@pytest.mark.parametrize("items", [
    [{"kind": "event", "sequence": 1, "event": {"type": "run.created", "payload": {"id": "r", "status": "running"}}}],
    [{"kind": "synchronized"}],
    [{"kind": "snapshot", "snapshotSequence": 1, "projection": {"thread": {"id": "t"}, "runs": []}},
     {"kind": "event", "sequence": 1, "event": {"type": "run.created", "payload": {"id": "r", "status": "running"}}}],
    [{"kind": "snapshot", "snapshotSequence": 1, "projection": {"thread": {"id": "t"}, "runs": []}},
     {"kind": "event", "sequence": 2, "event": {"type": "run.created", "payload": {"status": "running"}}}],
    [{"kind": "snapshot", "snapshotSequence": 1, "projection": {"thread": {"id": "t"}, "runs": []}},
     {"kind": "event", "sequence": 2, "event": {"threadId": "other", "type": "run.created", "payload": {"id": "r", "status": "running"}}}],
    [{"kind": "snapshot", "snapshotSequence": 1, "projection": {"thread": {"id": "t"}, "runs": []}},
     {"kind": "event", "sequence": 2, "event": {"type": "run.output-submitted", "payload": {"runId": "r", "output": {}}}}],
    [{"kind": "snapshot", "snapshotSequence": 1, "projection": {"thread": {"id": "t"}, "runs": []}}, {"kind": "mystery"}],
    [{"kind": "snapshot", "projection": {"thread": {"id": "t"}, "runs": []}}],
], ids=["event-first", "synchronized-first", "out-of-sequence", "id-less-event", "other-thread", "unknown-run-output",
        "unknown-kind", "no-snapshot-sequence"])
def test_the_reader_refuses_anything_that_could_hide_a_run(items):
    reader = proto.ThreadStreamReader("t")
    with pytest.raises(proto.ProtocolError):
        for item in items:
            reader.read(item)


def test_the_final_run_needs_distinct_ordinals():
    reader = proto.ThreadStreamReader("t")
    reader.read({"kind": "snapshot", "snapshotSequence": 1, "projection": {"thread": {"id": "t"}, "runs": [
        {"id": "a", "ordinal": 1, "status": "failed"}, {"id": "b", "ordinal": 1, "status": "completed"}]}})
    with pytest.raises(proto.ProtocolError):
        reader.final_run()


# -- nits -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("version, exact", [
    ("0.1.13", True), ("0.1.15-nightly.20261205.5786", True), ("10.0.0", True), ("1.2.3+001", True),
    ("01.2.3", False), ("0.01.3", False), ("0.1.013", False), ("0.1.15-01", False), ("0.1.15-nightly.05", False),
])
def test_server_versions_follow_semver_numbers(version, exact):
    assert proto.is_exact_server_version(version) is exact


@pytest.mark.parametrize("run_id", [None, ""])
def test_an_interrupt_always_names_its_run(run_id):
    with pytest.raises(proto.ProtocolError):
        proto.interrupt_payload(command_id="c-1", thread_id="thread-1", run_id=run_id)
