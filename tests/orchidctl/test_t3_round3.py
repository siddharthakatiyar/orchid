"""Round-3 review regressions for the served T3 engine (PR #24), all against the fake T3 server.

The invariant: never two live workers per task, and never remove a checkout while its T3 thread may run.

1. The remote-run record is written before ``launchThread``; if it cannot be written nothing is launched, and a thread
   whose id never reached local state is found again on T3 by its deterministic launch ``commandId``.
2. Recovery keeps any checkout (whatever the task state, CANCELLED included) whose remote worker is not confirmed stopped.
3. A crash during REVIEW: recovery confirms the reviewer's thread stopped or blocks; the supervisor's
   prior-invocation path does the same instead of burning a retry.
Plus: a ``revise`` waits while a remote worker may still run.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

import providers.t3_adapter as t3_adapter_module
import supervisor.remote_runs as remote_runs_module
from execution.process import LocalProcessRunner
from orchidctl.t3_engine import T3Engine
from policy import PolicyStore
from providers.t3_client import Secret
from providers.t3_config import parse_t3_config
from state import StateStore
from supervisor.demo import create_demo_fixture
from supervisor.recovery import recover_after_restart
from supervisor.remote_runs import unresolved_remote_runs
from supervisor.supervisor import TruthSliceSupervisor
from tests.orchidctl.test_t3_engine import demo_policy, demo_t3_worker, table
from tests.orchidctl.test_t3_round2 import Crash, crashed_mid_run, stuck, worktree_paths
from tests.providers.t3_fake import TOKEN, FakeT3Server


@pytest.fixture(autouse=True)
def quick_stop_confirmation(monkeypatch):
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 1.5)


def setup(tmp_path, server, timeout=60):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")
    engine = T3Engine(parse_t3_config(table(url=server.url, provider_timeout_seconds=timeout)), Secret(TOKEN))
    ctx = SimpleNamespace(root=tmp_path / "home", store=store)
    return fixture, store, engine, ctx


def recover(store, tmp_path, prober):
    return recover_after_restart(store, log_roots=[tmp_path / "no-journals"], remote_run_prober=prober)


# -- 1: the record comes first ------------------------------------------------------------------------


def test_a_remote_run_that_cannot_be_recorded_is_never_launched(tmp_path, monkeypatch):
    def broken_store(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(remote_runs_module, "record_remote_run", broken_store)
    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = setup(tmp_path, server)
        outcome = TruthSliceSupervisor(
            store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo")
        ).run(fixture.ticket)
        assert server.launches == [] and server.threads == {}  # no thread exists that Orchid could lose track of
    assert outcome.state == "BLOCKED", outcome  # fail closed for a human, not a retry


def test_the_intent_is_recorded_before_launch_thread(tmp_path, monkeypatch):
    seen_at_launch = []
    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = setup(tmp_path, server, timeout=2)
        original = server._launch

        async def launch(connection, request_id, payload):
            seen_at_launch.append(len(unresolved_remote_runs(store, fixture.ticket["task_id"])))
            await original(connection, request_id, payload)

        server._launch = launch
        TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo")).run(
            fixture.ticket
        )
    assert seen_at_launch and seen_at_launch[0] == 1


@pytest.mark.parametrize("honor, expected", [(True, "RETRYABLE"), (False, "BLOCKED")])
def test_a_thread_id_lost_in_a_crash_is_found_again_by_its_launch_command_id(tmp_path, monkeypatch, honor, expected):
    """Orchid dies after launchThread with the thread id never persisted locally; the thread is running."""

    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = setup(tmp_path, server)

        async def die_forgetting_the_thread(self, client, request, cancellation, state, thread_id, view, deadline):
            for _ in range(50):
                if server.threads.get(thread_id) and server.threads[thread_id].runs:
                    break
                await asyncio.sleep(0.05)
            data = json.loads(state.path.read_text())
            data["thread_id"] = None
            state.path.write_text(json.dumps(data))
            raise Crash()

        monkeypatch.setattr(t3_adapter_module.T3ThreadAdapter, "_follow", die_forgetting_the_thread)
        with pytest.raises(Crash):
            TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo")).run(
                fixture.ticket
            )
        server.honor_interrupts = honor
        recover(store, tmp_path, engine.remote_run_prober)
        assert len(server.threads) == 1  # the lookup resolved the same thread, it did not start another worker
        thread = server.threads["thread-1"]
        assert thread.interrupts
        assert thread.runs["run-1"]["status"] == ("interrupted" if honor else "running")
    task = store.get_task(fixture.ticket["task_id"])
    assert task["state"] == expected
    if not honor:
        assert all(path.is_dir() for path in worktree_paths(store, fixture.ticket["task_id"]))


# -- 2: checkouts of any state ------------------------------------------------------------------------


@pytest.mark.parametrize("stoppable, prober", [(False, "engine"), (False, "none"), (True, "engine")])
def test_a_cancelled_task_keeps_its_checkout_while_its_t3_worker_may_run(tmp_path, monkeypatch, stoppable, prober):
    """UNCERTAIN -> BLOCKED by the supervisor (checkout still active), the operator cancels, then serve restarts."""

    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = crashed_mid_run(tmp_path, monkeypatch, server)
        server.honor_interrupts = False
        task_id = fixture.ticket["task_id"]
        options = engine.options_for(ctx, "truth-slice-demo")
        TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
        assert store.get_task(task_id)["state"] == "BLOCKED"
        store.request_cancellation(task_id, idempotency_key="c1", request_sha256="d" * 64, reason="stop")
        TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
        assert store.get_task(task_id)["state"] == "CANCELLED"
        paths = worktree_paths(store, task_id)
        assert paths and all(path.is_dir() for path in paths)
        assert {row["status"] for row in store.list_worktrees(task_id)} == {"active"}

        server.honor_interrupts = stoppable
        report = recover(store, tmp_path, engine.remote_run_prober if prober == "engine" else None)
        status = server.threads["thread-1"].runs["run-1"]["status"]
    if stoppable:
        assert status == "interrupted" and unresolved_remote_runs(store, task_id) == []
        assert not any(path.is_dir() for path in paths)
    else:
        assert status == "running"
        assert all(path.is_dir() for path in paths)
        assert {finding.action for finding in report.worktrees} == {"retained"}


def test_cancelling_a_task_interrupts_its_t3_worker(tmp_path, monkeypatch):
    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = crashed_mid_run(tmp_path, monkeypatch, server)
        server.honor_interrupts = False
        recover(store, tmp_path, engine.remote_run_prober)
        server.honor_interrupts = True
        task_id = fixture.ticket["task_id"]
        store.request_cancellation(task_id, idempotency_key="c1", request_sha256="d" * 64, reason="stop")
        TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo")).run(
            fixture.ticket
        )
        assert server.threads["thread-1"].runs["run-1"]["status"] == "interrupted"
    assert store.get_task(task_id)["state"] == "CANCELLED" and unresolved_remote_runs(store, task_id) == []


# -- 3: a crash during REVIEW --------------------------------------------------------------------------


def crashed_in_review(tmp_path, monkeypatch, server):
    fixture, store, engine, ctx = setup(tmp_path, server)
    implement = demo_t3_worker(fixture, LocalProcessRunner(tmp_path / "logs"))

    async def script(thread, message):
        if '"worker_role": "review"' in message["text"]:
            await thread.run_started()
            await asyncio.sleep(120)  # the reviewer is still working when Orchid dies
        else:
            await implement(thread, message)

    server.script = script
    original = t3_adapter_module.T3ThreadAdapter._follow

    async def die_in_review(self, client, request, cancellation, state, thread_id, view, deadline):
        if request.worker.role != "review":
            return await original(self, client, request, cancellation, state, thread_id, view, deadline)
        for _ in range(50):
            if server.threads.get(thread_id) and server.threads[thread_id].runs:
                break
            await asyncio.sleep(0.05)
        raise Crash()

    monkeypatch.setattr(t3_adapter_module.T3ThreadAdapter, "_follow", die_in_review)
    with pytest.raises(Crash):
        TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo")).run(
            fixture.ticket
        )
    monkeypatch.setattr(t3_adapter_module.T3ThreadAdapter, "_follow", original)
    task_id = fixture.ticket["task_id"]
    assert store.get_task(task_id)["state"] == "REVIEW"
    assert server.threads["thread-2"].runs["run-1"]["status"] == "running"
    return fixture, store, engine, ctx


def test_recovery_blocks_a_review_whose_t3_reviewer_may_still_run(tmp_path, monkeypatch):
    with FakeT3Server(stuck) as server:
        fixture, store, engine, _ctx = crashed_in_review(tmp_path, monkeypatch, server)
        server.honor_interrupts = False
        recover(store, tmp_path, engine.remote_run_prober)
        assert server.threads["thread-2"].runs["run-1"]["status"] == "running" and len(server.threads) == 2
    task = store.get_task(fixture.ticket["task_id"])
    assert task["state"] == "BLOCKED" and task["state_reason"] == "recovery:remote_run_unconfirmed"


def test_recovery_stops_the_t3_reviewer_before_the_review_resumes(tmp_path, monkeypatch):
    with FakeT3Server(stuck) as server:
        fixture, store, engine, _ctx = crashed_in_review(tmp_path, monkeypatch, server)
        recover(store, tmp_path, engine.remote_run_prober)
        assert server.threads["thread-2"].runs["run-1"]["status"] == "interrupted"
    assert store.get_task(fixture.ticket["task_id"])["state"] == "REVIEW"
    assert unresolved_remote_runs(store, fixture.ticket["task_id"]) == []


@pytest.mark.parametrize("with_engine", [True, False])
def test_the_prior_invocation_path_never_retries_beside_a_live_reviewer(tmp_path, monkeypatch, with_engine):
    """No recovery pass: the supervisor itself meets the reviewer invocation that has no result."""

    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = crashed_in_review(tmp_path, monkeypatch, server)
        server.honor_interrupts = False
        options = engine.options_for(ctx, "truth-slice-demo")
        if not with_engine:
            options["remote_run_prober"] = None
        outcome = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
        assert len(server.threads) == 2  # no third worker
    task = store.get_task(fixture.ticket["task_id"])
    assert outcome.state == "BLOCKED" and task["retry_count"] == 0, outcome


# -- revise waits too --------------------------------------------------------------------------------------


def test_a_revision_waits_while_a_t3_worker_may_still_run(tmp_path, monkeypatch):
    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = crashed_mid_run(tmp_path, monkeypatch, server)
        server.honor_interrupts = False
        recover(store, tmp_path, engine.remote_run_prober)
        task_id = fixture.ticket["task_id"]
        store.request_revision(task_id, idempotency_key="v1", request_sha256="e" * 64, feedback="try again")
        TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo")).run(
            fixture.ticket
        )
        assert len(server.threads) == 1
    assert store.get_task(task_id)["state"] == "BLOCKED"
    assert [r["status"] for r in store.list_revisions(task_id)] == ["pending"]  # the feedback is not consumed
