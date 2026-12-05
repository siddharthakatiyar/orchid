"""Round-2 review regressions for the served T3 engine (PR #24), all against the fake T3 server.

1. A restart (or an owner ``retry``) never cleans up a live T3 worker's checkout or starts a second worker beside it.
2. A cached final report is bound to its checkout, T3 project, instance, model and role.
3. An approval decision is made once, persisted, and replayed unchanged after a lost acknowledgement.
4. API-billed T3 instances are refused at load.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import providers.t3_adapter as t3_adapter_module
from contracts import CancellationToken, ContractValidationError
from execution.process import LocalProcessRunner
from orchidctl.t3_engine import T3Engine
from policy import PolicyStore
from providers import AdapterStatus
from providers.t3_approvals import ApprovalVerdict
from providers.t3_client import Secret, T3Client, T3Error
from providers.t3_config import parse_t3_config
from state import StateStore
from supervisor.demo import create_demo_fixture
from supervisor.recovery import recover_after_restart
from supervisor.remote_runs import unresolved_remote_runs
from supervisor.supervisor import TruthSliceSupervisor
from tests.orchidctl.test_t3_engine import demo_policy, demo_t3_worker, table
from tests.providers.t3_fake import TOKEN, FakeT3Server
from tests.providers.test_t3_thread import adapter_for, complete_script, config, report, request_for


@pytest.fixture(autouse=True)
def quick_stop_confirmation(monkeypatch):
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 1.5)


class Crash(BaseException):
    """``orchidctl serve`` dies mid-run: nothing in Orchid gets to clean up."""


async def stuck(thread, _message):
    await thread.run_started()
    await asyncio.sleep(120)


def crashed_mid_run(tmp_path, monkeypatch, server):
    """Drive a task until its T3 worker is running, then kill Orchid. Returns (fixture, store, engine, ctx)."""

    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")
    engine = T3Engine(parse_t3_config(table(url=server.url, provider_timeout_seconds=60)), Secret(TOKEN))
    ctx = SimpleNamespace(root=tmp_path / "home", store=store)
    original = t3_adapter_module.T3ThreadAdapter._follow

    async def follow_then_die(self, client, request, cancellation, state, thread_id, view, deadline):
        for _ in range(50):  # until the worker's run is visible
            if server.threads.get(thread_id) and server.threads[thread_id].runs:
                break
            await asyncio.sleep(0.05)
        raise Crash()

    monkeypatch.setattr(t3_adapter_module.T3ThreadAdapter, "_follow", follow_then_die)
    supervisor = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo"))
    with pytest.raises(Crash):
        supervisor.run(fixture.ticket)
    monkeypatch.setattr(t3_adapter_module.T3ThreadAdapter, "_follow", original)
    task_id = fixture.ticket["task_id"]
    assert store.get_task(task_id)["state"] == "RUNNING"
    assert server.threads["thread-1"].runs["run-1"]["status"] == "running"
    assert len(unresolved_remote_runs(store, task_id)) == 1
    return fixture, store, engine, ctx


def worktree_paths(store, task_id):
    return [Path(row["path"]) for row in store.list_worktrees(task_id)]


# -- 1: restart recovery and retry -----------------------------------------------------------------


def test_recovery_interrupts_and_confirms_a_live_t3_worker_before_it_retries(tmp_path, monkeypatch):
    with FakeT3Server(stuck) as server:
        fixture, store, engine, _ctx = crashed_mid_run(tmp_path, monkeypatch, server)
        report_ = recover_after_restart(store, log_roots=[tmp_path / "no-journals"], remote_run_prober=engine.remote_run_prober)
        thread = server.threads["thread-1"]
        assert thread.interrupts and thread.runs["run-1"]["status"] == "interrupted"
    task_id = fixture.ticket["task_id"]
    assert store.get_task(task_id)["state"] == "RETRYABLE", report_.to_json()
    assert unresolved_remote_runs(store, task_id) == []


@pytest.mark.parametrize("prober", ["engine_cannot_confirm", "no_engine"])
def test_recovery_keeps_the_checkout_and_blocks_while_a_t3_worker_may_be_live(tmp_path, monkeypatch, prober):
    with FakeT3Server(stuck) as server:
        fixture, store, engine, _ctx = crashed_mid_run(tmp_path, monkeypatch, server)
        server.honor_interrupts = False
        calls_before = len(server.calls)
        recover_after_restart(
            store, log_roots=[tmp_path / "no-journals"],
            remote_run_prober=engine.remote_run_prober if prober == "engine_cannot_confirm" else None,
        )
        if prober == "no_engine":
            assert len(server.calls) == calls_before  # nothing was asked of T3, nothing was decided about it
        assert server.threads["thread-1"].runs["run-1"]["status"] == "running"
        assert len(server.launches) == 1  # no second worker
    task = store.get_task(fixture.ticket["task_id"])
    assert task["state"] == "BLOCKED" and task["state_reason"] == "recovery:remote_run_unconfirmed"
    assert all(path.is_dir() for path in worktree_paths(store, fixture.ticket["task_id"]))  # checkout kept


def test_an_owner_retry_is_refused_until_the_old_t3_worker_is_confirmed_stopped(tmp_path, monkeypatch):
    with FakeT3Server(stuck) as server:
        fixture, store, engine, ctx = crashed_mid_run(tmp_path, monkeypatch, server)
        server.honor_interrupts = False
        recover_after_restart(store, log_roots=[tmp_path / "no-journals"], remote_run_prober=engine.remote_run_prober)
        task_id = fixture.ticket["task_id"]
        assert store.get_task(task_id)["state"] == "BLOCKED"

        # 1) A --loop-plan supervisor (no T3 engine) cannot confirm the stop: the retry is refused, nothing starts.
        store.request_retry(task_id, idempotency_key="r1", request_sha256="a" * 64, reason="again")
        legacy = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, implementation_plan=fixture.worker_plan,
                                      review_plan=fixture.review_plan, provider_timeout_seconds=20)
        legacy.run(fixture.ticket)
        assert store.list_retries(task_id)[-1]["status"] == "refused"
        assert store.get_task(task_id)["state"] == "BLOCKED" and len(server.launches) == 1

        # 2) The T3 engine, while the old run will not stop: refused again.
        store.request_retry(task_id, idempotency_key="r2", request_sha256="b" * 64, reason="again")
        options = engine.options_for(ctx, "truth-slice-demo")
        TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
        assert store.list_retries(task_id)[-1]["status"] == "refused" and len(server.launches) == 1

        # 3) The old run stops when interrupted: the retry is applied and the task completes on a new thread.
        server.honor_interrupts = True
        server.script = demo_t3_worker(fixture, LocalProcessRunner(tmp_path / "logs"))
        store.request_retry(task_id, idempotency_key="r3", request_sha256="c" * 64, reason="again")
        outcome = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
        assert server.threads["thread-1"].runs["run-1"]["status"] == "interrupted"
    assert store.list_retries(task_id)[-1]["status"] == "applied"
    assert outcome.state == "DONE", outcome


# -- 2: a cached final report belongs to one checkout ---------------------------------------------


def test_a_cached_completion_is_not_reused_for_another_checkout_or_project(tmp_path):
    first = request_for(tmp_path / "wt-a")
    with FakeT3Server(complete_script(first)) as server:
        assert adapter_for(server, tmp_path).invoke_raw(first, CancellationToken()).adapter_status is AdapterStatus.COMPLETED
        calls = len(server.calls)
        moved = request_for(tmp_path / "wt-b")  # same execution id and state dir, another checkout
        raw = adapter_for(server, tmp_path).invoke_raw(moved, CancellationToken())
        assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_attempt_binding_mismatch"
        assert not moved.output_path.exists()  # the old report was not written into the new checkout
        other_project = config(server, tmp_path, project_id="proj-2")
        raw = adapter_for(server, tmp_path, cfg=other_project).invoke_raw(first, CancellationToken())
        assert raw.safe_error_code == "t3_attempt_binding_mismatch"
        assert len(server.calls) == calls  # no T3 call for either
        assert adapter_for(server, tmp_path).invoke_raw(first, CancellationToken()).adapter_status is AdapterStatus.COMPLETED


def test_a_state_file_without_a_binding_is_never_trusted(tmp_path):
    request = request_for(tmp_path / "wt")
    state = tmp_path / "t3-state" / "exec-1.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"command_id": "exec-1", "thread_id": "thread-9",
                                 "final": {"run": {"id": "run-1", "status": "completed", "output": {"value": report(request)}}}}))
    with FakeT3Server(complete_script(request)) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.calls == []
    assert raw.safe_error_code == "t3_attempt_binding_mismatch" and not request.output_path.exists()


# -- 3: one approval, one decision -----------------------------------------------------------------


def test_a_lost_approval_ack_resumes_and_replays_the_same_decision(tmp_path):
    request = request_for(tmp_path / "wt")
    asked: list[str] = []

    class FlippingPolicy:
        """Accepts the first time it is asked about a request, declines afterwards (the policy "changed")."""

        def decide(self, query):
            asked.append(query.request_id)
            return ApprovalVerdict(asked.count(query.request_id) == 1, "standing_policy" if asked.count(query.request_id) == 1 else "changed")

    async def script(thread, _message):
        await thread.run_started()
        await thread.ask("req-1", "command", command="git status")
        await thread.ask("req-2", "command", command="git status")  # queued behind req-1
        assert await thread.wait_decision("req-1") == "accept"
        assert await thread.wait_decision("req-2") == "accept"
        await thread.finish(report(request))

    with FakeT3Server(script) as server:
        server.drop_after_respond.add("req-1")
        raw = adapter_for(server, tmp_path, authorizer=FlippingPolicy()).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        answers = [c for c in thread.dispatched_all if c["type"] == "runtime-request.respond" and c["requestId"] == "req-1"]
        assert thread.interrupts == []  # a healthy run is resumed, not interrupted
        assert len(thread.subscriptions) >= 2
    assert raw.adapter_status is AdapterStatus.COMPLETED
    assert sorted(asked) == ["req-1", "req-2"]  # the policy is asked once per approval
    assert len(answers) >= 2 and {(a["commandId"], a["decision"]) for a in answers} == {(answers[0]["commandId"], "accept")}
    audit = (tmp_path / "t3-state" / "exec-1.approvals.jsonl").read_text().splitlines()
    assert [json.loads(line)["decision"] for line in audit] == ["accept", "accept"]


def test_a_send_on_a_closed_socket_is_a_closed_connection_not_an_error(tmp_path):
    async def run(url):
        async with T3Client(url, Secret(TOKEN)) as client:
            await client._ws.close()
            with pytest.raises(T3Error) as error:
                await client.call("server.getConfig", {})
            return error.value.code

    with FakeT3Server() as server:
        assert asyncio.run(run(server.url)) == "t3_connection_closed"


# -- 4: subscription billing only ----------------------------------------------------------------------


def test_api_billed_t3_instances_are_refused_at_load():
    document = table()
    document["t3"]["instances"][0]["billing_mode"] = "api"
    with pytest.raises(ContractValidationError, match="subscription billing only"):
        parse_t3_config(document)
    document["t3"]["instances"][0]["billing_mode"] = "subscription"
    assert parse_t3_config(document).instances[0].billing_mode == "subscription"
