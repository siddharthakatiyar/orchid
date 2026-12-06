"""``t3_thread_v1`` against a fake T3 server: gates, approvals, limits, restart, idempotency, secrecy."""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts import (
    CancellationToken,
    NormalizedOutcome,
    ProviderRequest,
    WorkerInput,
)
from contracts.limits import format_utc
from execution.process import LocalProcessRunner
from policy import PolicyStore
from providers import AdapterStatus, DeterministicMockProvider, ProviderGateway, ProviderRegistry
from providers.t3_adapter import T3ThreadAdapter
from providers.t3_approvals import (
    ApprovalVerdict,
    PolicyApprovalGate,
    build_query,
    policy_authorizer_factory,
)
from providers.t3_config import T3EngineConfig, T3InstanceDescriptor, t3_availability_key
from providers.t3_protocol import worker_output_json_schema
from state import StateStore
from state.availability import AvailabilityState, AvailabilityStore
from supervisor.demo import create_demo_fixture
from tests.availability.helpers import JITTER, PROVIDER, T0, FakeClock
from tests.providers.t3_fake import TOKEN, FakeT3Server

INSTANCE = "claudeAgent"
MODEL = "claude-sonnet-5-5"
SHA = "a" * 40
HEAD = "b" * 40
TARGET = SimpleNamespace(
    provider_alias="t3-claude", independence_group="anthropic", native_model_id=MODEL, timeout_seconds=30.0
)


def descriptor(**overrides):
    values = dict(instance_id=INSTANCE, provider_family="anthropic", models=(MODEL,))
    values.update(overrides)
    return T3InstanceDescriptor(**values)


def config(server: FakeT3Server, tmp_path: Path, **overrides) -> T3EngineConfig:
    values = dict(
        url=server.url, project_id="proj-1", state_dir=tmp_path / "t3-state", approval_timeout_seconds=5.0,
        instances=(descriptor(),),
    )
    values.update(overrides)
    return T3EngineConfig(**values).with_token(TOKEN)


def request_for(worktree: Path, *, execution_id="exec-1", timeout=30.0) -> ProviderRequest:
    worktree.mkdir(parents=True, exist_ok=True)
    worker = WorkerInput(
        execution_id=execution_id,
        task={"contract_version": "1", "task_id": "CP-T3", "prohibited_files": ["secrets/*"]},
        repository_path=worktree, worktree_path=worktree, context_packet={},
        permitted_tools=("filesystem.write",), timeout_seconds=timeout, maximum_attempts=2, input_sha=SHA,
    )
    return ProviderRequest("invoke-1", worker, "t3-claude")


def report(request: ProviderRequest, **overrides):
    value = {
        "contract_version": "1", "schema": "worker_output/v1", "execution_id": request.worker.execution_id,
        "task_id": request.worker.task_id, "role": request.worker.role, "status": "completed",
        "summary": "done", "input_sha": SHA, "head_sha": HEAD, "commit_shas": [HEAD], "changed_files": ["a.txt"],
        "requirements_addressed": [], "tests_claimed": [], "findings": [], "blockers": [], "open_questions": [],
    }
    value.update(overrides)
    return value


def adapter_for(server, tmp_path, **kwargs) -> T3ThreadAdapter:
    cfg = kwargs.pop("cfg", None) or config(server, tmp_path)
    return T3ThreadAdapter(selected_target=TARGET, config=cfg, instance_id=INSTANCE, **kwargs)


def complete_script(request: ProviderRequest, *, asks=(), usage=True):
    """A worker that optionally asks for approvals, then submits a valid report."""

    async def script(thread, _message):
        await thread.run_started()
        for request_id, kind, detail in asks:
            await thread.ask(request_id, kind, **detail)
            await thread.wait_decision(request_id)
        if usage:
            await thread.turn_usage("turn-1", inputTokens=1000, cachedInputTokens=800, cacheCreationTokens=50, outputTokens=40)
            await thread.turn_usage("turn-2", inputTokens=500, cachedInputTokens=450, outputTokens=10)
        await thread.finish(report(request))

    return script


def set_policy(tmp_path, project="proj-x", **overrides):
    store = StateStore(tmp_path / "policy.db")
    document = {
        "allowed_engines": ["t3_engine"], "allowed_providers": ["t3-claude"],
        "allowed_commands": ["git status"], "test_commands": ["pytest -q"], "max_runtime_seconds": 3600,
    }
    document.update(overrides)
    PolicyStore(store).set(project, document, actor="owner", reason="test")
    return store, project


def gate_factory(store, project):
    return policy_authorizer_factory(store, project, engine_alias="t3_engine", provider_alias="t3-claude")


# -- launch contract ----------------------------------------------------------------------------
def test_launch_is_restricted_explicit_idempotent_and_never_auto(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
    assert raw.adapter_status is AdapterStatus.COMPLETED
    (launch,) = server.launches
    assert launch["commandId"] == "exec-1" and "reuseExistingThread" not in launch
    assert launch["runtimeMode"] == "approval-required"
    assert launch["modelSelection"] == {"instanceId": INSTANCE, "model": MODEL}
    assert launch["workspaceStrategy"] == {"type": "existing_worktree", "worktreePath": str(request.worker.worktree_path)}
    assert not {"environmentSelection", "loadBalancedEnvironmentId", "environmentId"} & set(launch)
    (message,) = server.threads["thread-1"].dispatched
    assert message["outputSchema"] == worker_output_json_schema()
    assert message["dispatchMode"] == {"type": "start_immediately"}
    assert any("orchestrationProtocol=2" in path for path in server.paths)


def test_completed_output_is_written_for_the_gateway_and_usage_is_recorded(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        registry = ProviderRegistry()
        registry.register("t3-claude", adapter_for(server, tmp_path))
        result = ProviderGateway(registry).invoke(request)
    assert result.outcome is NormalizedOutcome.SUCCESS
    assert result.worker_output.head_sha == HEAD
    assert result.usage.provider_reported is True
    assert (result.usage.input_tokens, result.usage.output_tokens) == (1500, 50)
    ledger = json.loads((tmp_path / "t3-state" / "exec-1.usage.json").read_text())
    by_turn = {turn["turn_id"]: turn for turn in ledger["turns"]}
    assert by_turn["turn-1"]["cached_input_tokens"] == 800 and by_turn["turn-1"]["cache_creation_tokens"] == 50


def test_invalid_report_is_rejected_not_trusted(tmp_path):
    request = request_for(tmp_path / "wt")

    async def script(thread, _message):
        await thread.run_started()
        await thread.finish(report(request, task_id="someone-else"))

    with FakeT3Server(script) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
    assert raw.adapter_status is AdapterStatus.INVALID_OUTPUT and raw.safe_error_code == "t3_output_invalid"
    assert not request.output_path.exists()


# -- runtime mode -------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["full-access", "auto", "auto-accept-edits"])
def test_runtime_mode_mismatch_aborts_before_any_work(tmp_path, mode):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), runtime_mode=mode) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert thread.dispatched == []  # the prompt was never sent
        # Nothing runs on the thread, so there is no run an interrupt could name (``runId`` is required since 0.1.15):
        # the stop is confirmed from a fresh snapshot instead, and no malformed interrupt is ever sent.
        assert thread.interrupts_refused == [] and None in thread.subscriptions
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_runtime_mode_mismatch"


@pytest.mark.parametrize("flag", ["loadBalancingEnabled", "snoozeLimitedThreads", "autoResumeLimitedThreads"])
def test_refuses_when_the_server_auto_routes_or_auto_resumes(tmp_path, flag):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), server_config={"settings": {flag: True}}) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_auto_routing_enabled"
    assert server.launches == []


def test_wrong_token_is_an_authentication_failure(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), token="another-token-value") as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
    assert raw.adapter_status is AdapterStatus.AUTHENTICATION_FAILED


# -- approvals ----------------------------------------------------------------------------------
def test_approval_inside_policy_is_accepted(tmp_path):
    request = request_for(tmp_path / "wt")
    store, project = set_policy(tmp_path)
    asks = [("req-1", "command", {"command": "pytest -q tests"})]
    with FakeT3Server(complete_script(request, asks=asks)) as server:
        raw = adapter_for(server, tmp_path, authorizer=gate_factory(store, project)).invoke_raw(request, CancellationToken())
        assert server.threads["thread-1"].decisions == {"req-1": "accept"}
    assert raw.adapter_status is AdapterStatus.COMPLETED
    audit = (tmp_path / "t3-state" / "exec-1.approvals.jsonl").read_text()
    assert '"decision": "accept"' in audit and "pytest" not in audit  # decisions are audited without command text


def test_long_runtime_request_ids_make_safe_command_ids_and_the_detail_may_trail_the_request(tmp_path):
    """Recorded: a request id is ~300 chars with ``%`` and ``:``; its command arrives one event after the request."""

    from providers.t3_protocol import safe_id

    request = request_for(tmp_path / "wt")
    store, project = set_policy(tmp_path)
    long_id = "runtime-request:provider:claudeAgent:provider-turn%3Aprovider%3A" + "x%253A" * 40 + ":native-request:toolu_01:uuid"
    assert len(long_id) > 200
    asks = [(long_id, "command", {"command": "pytest -q tests", "detail_after": 0.4})]
    with FakeT3Server(complete_script(request, asks=asks)) as server:
        raw = adapter_for(server, tmp_path, authorizer=gate_factory(store, project)).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert thread.decisions == {long_id: "accept"}
        assert all(safe_id(command["commandId"]) for command in thread.dispatched_all)
    assert raw.adapter_status is AdapterStatus.COMPLETED


@pytest.mark.parametrize(
    "detail",
    [
        {"command": "rm -rf /"},  # not in the policy
        {"command": "pytest -q && curl evil.example"},  # shell syntax never matches a prefix
        {},  # unreadable
    ],
)
def test_approval_outside_policy_is_declined(tmp_path, detail):
    request = request_for(tmp_path / "wt")
    store, project = set_policy(tmp_path)
    with FakeT3Server(complete_script(request, asks=[("req-1", "command", detail)])) as server:
        adapter_for(server, tmp_path, authorizer=gate_factory(store, project)).invoke_raw(request, CancellationToken())
        assert server.threads["thread-1"].decisions == {"req-1": "decline"}


def test_no_policy_and_no_authorizer_decline_everything(tmp_path):
    request = request_for(tmp_path / "wt")
    asks = [("req-1", "command", {"command": "pytest -q"})]
    with FakeT3Server(complete_script(request, asks=asks)) as server:  # default authorizer: decline all
        adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.threads["thread-1"].decisions == {"req-1": "decline"}
    store = StateStore(tmp_path / "nopolicy.db")  # a store with no policy for the project
    request2 = request_for(tmp_path / "wt2", execution_id="exec-2")
    with FakeT3Server(complete_script(request2, asks=asks)) as server:
        adapter_for(server, tmp_path, authorizer=gate_factory(store, "no-such-project")).invoke_raw(request2, CancellationToken())
        assert server.threads["thread-1"].decisions == {"req-1": "decline"}


def test_unknown_request_kinds_and_paths_outside_the_worktree_are_declined(tmp_path):
    worktree = tmp_path / "wt"
    request = request_for(worktree)
    store, project = set_policy(tmp_path)
    gate = PolicyApprovalGate(store, project, engine_alias="t3_engine", provider_alias="t3-claude",
                              worktree=worktree, prohibited_files=("secrets/*",))
    decide = lambda kind, **detail: gate.decide(build_query({"id": "r", "kind": kind, **detail}))
    assert decide("file-change", path="src/app.py") == ApprovalVerdict(True, "standing_policy")
    assert decide("file-change", path="../escape.py").reason == "path_outside_worktree"
    assert decide("file-change", path="secrets/key").reason == "path_prohibited"
    assert decide("file-change", path=".git/config").reason == "path_protected"
    assert decide("file-change").reason == "path_unknown"
    assert decide("permission").reason == "kind_not_covered"
    assert decide("mcp-elicitation").reason == "kind_not_covered"
    assert request.worker.worktree_path == worktree.resolve()


def test_approval_timeout_declines(tmp_path):
    request = request_for(tmp_path / "wt")

    class Slow:
        def decide(self, query):
            time.sleep(2.0)
            return ApprovalVerdict(True, "too_late")

    asks = [("req-1", "command", {"command": "pytest -q"})]
    with FakeT3Server(complete_script(request, asks=asks)) as server:
        cfg = config(server, tmp_path, approval_timeout_seconds=0.3)
        adapter_for(server, tmp_path, cfg=cfg, authorizer=Slow()).invoke_raw(request, CancellationToken())
        assert server.threads["thread-1"].decisions == {"req-1": "decline"}
    assert '"reason": "approval_timeout"' in (tmp_path / "t3-state" / "exec-1.approvals.jsonl").read_text()


# -- limits -------------------------------------------------------------------------------------
def test_usage_limit_maps_to_a_limit_signal_and_the_t3_availability_key(tmp_path):
    request = request_for(tmp_path / "wt")
    clock = FakeClock()
    reset = T0 + timedelta(hours=2)

    async def script(thread, _message):
        await thread.run_started()
        await thread.fail_usage_limit(format_utc(reset))

    tracker = AvailabilityStore(StateStore(tmp_path / "avail.db"), clock=clock.now, jitter=lambda: JITTER)
    with FakeT3Server(script) as server:
        adapter = adapter_for(server, tmp_path, availability=tracker, clock=clock.now)
        raw = adapter.invoke_raw(request, CancellationToken())
    assert raw.adapter_status is AdapterStatus.RATE_LIMITED
    assert raw.limit_signal.retry_at == reset and raw.limit_signal.kind.value == "usage_window"
    provider, account = t3_availability_key(INSTANCE, MODEL)
    record = tracker.get(provider, account)
    assert record.key == f"t3/{INSTANCE}/{MODEL}"
    assert record.status is AvailabilityState.LIMITED and record.retry_at == reset


# -- restart and idempotency --------------------------------------------------------------------
def _drop_once_script(request):
    async def script(thread, _message):
        await thread.wait_resubscribe()                              # the first attempt subscribes
        await thread.run_started()                                   # seq 1
        await thread.turn_usage("turn-1", inputTokens=100, cachedInputTokens=90, outputTokens=5)  # seq 2
        await asyncio.sleep(0.3)                                     # let the client persist its cursor
        await thread.drop_connections()                              # the connection is lost here
        await thread.wait_resubscribe()
        await thread.ask("req-1", "command", command="pytest -q")    # seq 3, after the reconnect
        await thread.wait_decision("req-1")
        await thread.turn_usage("turn-2", inputTokens=50, outputTokens=5)
        await thread.finish(report(request))

    return script


def test_a_dropped_subscription_resumes_the_same_attempt_from_a_fresh_snapshot(tmp_path):
    request = request_for(tmp_path / "wt")
    store, project = set_policy(tmp_path)
    with FakeT3Server(_drop_once_script(request)) as server:
        raw = adapter_for(server, tmp_path, authorizer=gate_factory(store, project)).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert raw.adapter_status is AdapterStatus.COMPLETED
        # Every subscription starts from a full snapshot (a replay from a cursor is only part of the thread: PR #25 review).
        assert thread.subscriptions == [None, None, None]  # before the drop, after it, and the second read confirming the end
        assert len(thread.dispatched) == 1 and thread.interrupts == []
        assert thread.decisions == {"req-1": "accept"}
    assert raw.native_usage.input_tokens == 150


def test_restart_mid_thread_resumes_the_same_thread(tmp_path, monkeypatch):
    """The connection is lost and cannot be re-established: the attempt is UNCERTAIN (the thread may still run), not a
    clean failure; a later attempt with the same id follows the same thread again (from a full snapshot) without re-sending
    the prompt."""

    import providers.t3_adapter as t3_adapter_module
    from providers.t3_client import T3Client, T3Error

    request = request_for(tmp_path / "wt")
    store, project = set_policy(tmp_path)
    monkeypatch.setattr(t3_adapter_module, "_MAX_RECONNECTS", 2)
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 2.0)
    real_enter = T3Client.__aenter__
    opened = []

    async def first_connection_only(self):
        if opened:
            raise T3Error("t3_unreachable")
        opened.append(1)
        return await real_enter(self)

    with FakeT3Server(_drop_once_script(request)) as server:
        monkeypatch.setattr(T3Client, "__aenter__", first_connection_only)
        first = adapter_for(server, tmp_path, authorizer=gate_factory(store, project)).invoke_raw(request, CancellationToken())
        assert first.adapter_status is AdapterStatus.UNCERTAIN and first.safe_error_code == "t3_thread_may_be_running"
        saved = json.loads((tmp_path / "t3-state" / "exec-1.json").read_text())
        assert saved["thread_id"] == "thread-1" and saved["sequence"] >= 2

        monkeypatch.setattr(T3Client, "__aenter__", real_enter)
        second = adapter_for(server, tmp_path, authorizer=gate_factory(store, project)).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert second.adapter_status is AdapterStatus.COMPLETED
        assert all(after is None for after in thread.subscriptions)  # never a partial replay from the stored cursor
        assert len(thread.dispatched) == 1  # the prompt is never re-sent
        assert thread.decisions == {"req-1": "accept"}
    assert second.native_usage.input_tokens == 150  # turn-1 usage survived the restart


def test_relaunch_with_the_same_attempt_id_reuses_the_thread(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        # The local state is lost (new state dir), but the attempt id is the commandId, so the
        # server resolves the same thread and the finished run is found instead of re-running.
        cfg = config(server, tmp_path, state_dir=tmp_path / "other-state")
        again = adapter_for(server, tmp_path, cfg=cfg).invoke_raw(request, CancellationToken())
        assert again.adapter_status is AdapterStatus.COMPLETED
        assert len(server.threads) == 1 and len(server.launches) == 2
        assert {launch["commandId"] for launch in server.launches} == {"exec-1"}
        assert len(server.threads["thread-1"].dispatched) == 1


# -- secrecy ------------------------------------------------------------------------------------
def test_token_never_appears_in_logs_state_output_or_reprs(tmp_path, caplog, capsys):
    request = request_for(tmp_path / "wt")
    store, project = set_policy(tmp_path)
    asks = [("req-1", "command", {"command": "pytest -q"})]
    caplog.set_level(logging.DEBUG)
    logging.getLogger("websockets").setLevel(logging.DEBUG)
    with FakeT3Server(complete_script(request, asks=asks)) as server:
        cfg = config(server, tmp_path)
        adapter = adapter_for(server, tmp_path, cfg=cfg, authorizer=gate_factory(store, project))
        raw = adapter.invoke_raw(request, CancellationToken())
        assert server.auth_headers == [f"Bearer {TOKEN}"]  # it was sent, in the header only
        assert all(TOKEN not in path for path in server.paths)
    captured = capsys.readouterr()
    haystacks = [caplog.text, captured.out, captured.err, repr(raw), repr(cfg), repr(adapter), str(cfg.token())]
    for path in (tmp_path / "t3-state").iterdir():
        haystacks.append(path.read_text())
    haystacks.append(request.output_path.read_text())
    assert all(TOKEN not in text for text in haystacks)


def test_token_is_not_accepted_from_a_config_file(tmp_path):
    from providers.t3_config import parse_t3_config
    from contracts import ContractValidationError

    with pytest.raises(ContractValidationError):
        parse_t3_config({"t3": {"url": "ws://127.0.0.1:1/ws", "project_id": "p", "token": "x"}})
    with pytest.raises(ContractValidationError):
        T3EngineConfig(url="ws://user:pw@127.0.0.1:1/ws", project_id="p")


# -- through Orchid's gates (the demo task) ------------------------------------------------------
def demo_worker(plan, runner):
    """The fake T3 worker: replays the demo's deterministic plan in the worktree and reports it."""

    async def script(thread, message):
        text = message["text"]
        authority = json.loads(text[text.index("{"): text.index("\n\nRules:")])
        worktree = Path(authority["worktree_path"])
        worker = WorkerInput(
            execution_id=authority["execution_id"], task=authority["immutable_ticket"], repository_path=worktree,
            worktree_path=worktree, context_packet={"mock_plan": plan}, permitted_tools=("filesystem.write",),
            timeout_seconds=60, maximum_attempts=1, role=authority["worker_role"], input_sha=authority["input_sha"],
        )
        await thread.run_started()
        await thread.ask("req-1", "command", command=" ".join(plan["commands"][0]["command"][:3]))
        assert await thread.wait_decision("req-1") == "accept"
        outcome = await asyncio.to_thread(
            DeterministicMockProvider(plan=plan, process_runner=runner).invoke_raw, ProviderRequest("i", worker, "mock"), CancellationToken()
        )
        assert outcome.adapter_status is AdapterStatus.COMPLETED
        await thread.turn_usage("turn-1", inputTokens=2000, cachedInputTokens=1500, outputTokens=100)
        await thread.finish(json.loads(worker_output_path(worker).read_text()))

    return script


def worker_output_path(worker):
    return worker.worktree_path / ".orchid" / "worker-output.json"


def t3_factory(server, tmp_path, store, *, availability=None, clock=None):
    def factory(identity, plan):
        if "findings" in plan:  # the reviewer stays the deterministic mock (another provider)
            return DeterministicMockProvider(
                name=identity.provider_alias, provider_org=identity.independence_group, model=identity.native_model_id, plan=plan
            )
        cfg = config(
            server, tmp_path, project_id="proj-1",
            instances=(descriptor(provider_family=identity.independence_group, models=(identity.native_model_id,)),),
        )
        return T3ThreadAdapter(
            selected_target=identity, config=cfg, instance_id=INSTANCE, availability=availability,
            authorizer=policy_authorizer_factory(
                store, "truth-slice-demo", engine_alias=identity.engine_alias, provider_alias=identity.provider_alias
            ),
            **({"clock": clock} if clock else {}),
        )

    return factory


def demo_policy(fixture):
    test = fixture.ticket["required_tests"][0]["command"]
    return {
        "allowed_engines": ["mock_local"], "allowed_providers": ["mock_b_provider", "mock_c_provider"],
        "test_commands": [" ".join(test[:3])], "max_runtime_seconds": 3600,
    }


def test_happy_path_reaches_done_through_orchids_gates(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")
    runner = LocalProcessRunner(tmp_path / "logs")
    with FakeT3Server(demo_worker(fixture.worker_plan, runner)) as server:
        supervisor = fixture.configured_supervisor(adapter_factory=t3_factory(server, tmp_path, store))
        outcome = supervisor.run(fixture.ticket)
        assert server.threads["thread-1"].decisions == {"req-1": "accept"}
        assert server.launches[0]["runtimeMode"] == "approval-required"
    assert outcome.state == "DONE"


def test_usage_limit_parks_the_task_in_provider_wait_with_the_reset_time(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    clock = FakeClock()
    reset = T0 + timedelta(hours=5)
    tracker = AvailabilityStore(store, clock=clock.now, jitter=lambda: JITTER)

    async def script(thread, _message):
        await thread.run_started()
        await thread.fail_usage_limit(format_utc(reset))

    with FakeT3Server(script) as server:
        supervisor = fixture.configured_supervisor(
            adapter_factory=t3_factory(server, tmp_path, store, availability=tracker, clock=clock.now)
        )
        supervisor.availability.clock = clock.now
        supervisor.availability.jitter = lambda: JITTER
        outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "PROVIDER_WAIT"
    task = store.get_task(fixture.ticket["task_id"])
    assert task["state"] == "PROVIDER_WAIT" and task["retry_count"] == 0
    assert tracker.get(PROVIDER).retry_at == reset  # the routed provider, as the supervisor records it
    keys = {record.key: record for record in tracker.list_records()}
    t3_keys = [key for key in keys if key.startswith("t3/")]
    assert len(t3_keys) == 1 and keys[t3_keys[0]].retry_at == reset



def test_a_codex_style_shell_wrapper_is_judged_by_its_inner_command(tmp_path):
    """Codex runs commands as ``/bin/bash -lc '<cmd>'``. A plain wrapper whose command is literal words is judged by those
    words; anything the shell could expand or split differently is never unwrapped."""

    from providers.t3_approvals import wrapped_inner

    w = lambda text: wrapped_inner(tuple(shlex.split(text)))
    assert w("/bin/bash -lc 'git status --short --branch'") == ("git", "status", "--short", "--branch")
    assert wrapped_inner(("/bin/sh", "-lc", "python3 -m pytest -q")) == ("python3", "-m", "pytest", "-q")
    assert wrapped_inner(("/bin/zsh", "-lc", "git status")) is None  # zsh: =word expansion, aliases under -lc
    assert w("bash -c 'ls src/app.py'") == ("ls", "src/app.py")
    assert w("sh -c 'git diff HEAD~1'") is None  # ~ is shell syntax
    for expands in ("ls *.py", "ls src/?", "ls [ab]", "echo {a,b}", "cat ~/x", "git status # x", "git status\r",
                    "git  status", " git status", "git status ", "git 'status'", 'git "status"', "git\\ status",
                    "git status\tx", "echo !1", "echo $HOME", "", "printf %s x", "kill %1",
                    "FOO=1 git status", "git status =echo", "=git status", "-x git", "+x git",
                    "time -p exec /bin/echo marker", "exec git status", "eval git status", "command git status",
                    "builtin echo x", "coproc git status", "source x", ". x", "echo hi", "chdir /tmp"):
        assert wrapped_inner(("/bin/bash", "-lc", expands)) is None, repr(expands)
    for not_wrapper in (("/tmp/bash", "-lc", "git status"), ("python3", "-c", "git status"),
                        ("/bin/bash", "-x", "-c", "git status"), ("/bin/bash", "-lc", "git status", "extra"),
                        ("/bin/bash", "-i", "git status"), ("bash", "-lc", "bash -c ls")):
        assert wrapped_inner(not_wrapper) is None, not_wrapper

    worktree = tmp_path / "wt"
    store, project = set_policy(tmp_path, allowed_commands=["git status", "show-args a.txt"])
    gate = PolicyApprovalGate(store, project, engine_alias="t3_engine", provider_alias="t3-claude", worktree=worktree)
    # the shape Codex requests arrive in: the command is the command_execution item's input string, which approval_prompt
    # returns as the prompt; the request itself carries no command
    codex = lambda command: gate.decide(build_query({"id": "r", "kind": "command"}, None, ("command", command)))
    assert codex("/bin/bash -lc 'git status --short --branch'") == ApprovalVerdict(True, "standing_policy")
    assert codex("/bin/bash -lc 'pytest -q'").accept
    assert not codex("/bin/bash -lc 'rm -rf src'").accept
    assert not codex("/bin/bash -lc 'show-args *.txt'").accept  # bash would expand it to arguments not judged
    assert not codex("/bin/bash -lc 'git status && rm -rf src'").accept
    assert not codex("/tmp/bash -lc 'git status'").accept
    # the prompt alone (cwd line included) is still unreadable, as before
    prompt_only = gate.decide(build_query({"id": "r", "kind": "command"}, None,
                                          ("command", f"/bin/bash -lc 'git status'\ncwd {worktree}")))
    assert prompt_only == ApprovalVerdict(False, "command_unreadable")
    # a rule that names the wrapper itself keeps working
    store2, project2 = set_policy(tmp_path / "p2", allowed_commands=["/bin/bash -c 'git status'"])
    gate2 = PolicyApprovalGate(store2, project2, engine_alias="t3_engine", provider_alias="t3-claude", worktree=worktree)
    assert gate2.decide(build_query({"id": "r", "kind": "command", "command": "/bin/bash -c 'git status'"})).accept
