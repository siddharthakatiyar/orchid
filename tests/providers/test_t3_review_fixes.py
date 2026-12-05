"""Regressions from the review of the served T3 engine (PR #24), all against the fake T3 server.

Covered here at adapter / gateway level: mutating calls after a timeout or cancellation, a remote run that may still be
going, a reused thread in another checkout or project, ambient proxies, a missing server version and family case.
The policy check before dispatch and the supervisor's handling are in ``tests/orchidctl/test_t3_engine.py``.
"""

from __future__ import annotations

import asyncio
import time

import pytest

import providers.t3_adapter as t3_adapter_module
from contracts import CancellationToken, ContractValidationError, NormalizedOutcome
from providers import AdapterStatus, ProviderGateway, ProviderRegistry
from providers.t3_approvals import ApprovalVerdict
from providers.t3_config import T3InstanceDescriptor, check_independence, parse_t3_config, reviewer_candidates
from tests.providers.t3_fake import FakeT3Server
from tests.providers.test_t3_thread import (
    INSTANCE,
    TARGET,
    adapter_for,
    complete_script,
    config,
    descriptor,
    request_for,
)


@pytest.fixture(autouse=True)
def quick_stop_confirmation(monkeypatch):
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 1.5)


def asks_then_waits(request_id="req-1"):
    async def script(thread, _message):
        await thread.run_started()
        await thread.ask(request_id, "command", command="git status")
        await asyncio.sleep(30)

    return script


def runs_forever():
    async def script(thread, _message):
        await thread.run_started()
        await asyncio.sleep(60)

    return script


# -- 2: nothing mutating after a timeout or cancellation -----------------------------------------


def test_a_slow_server_config_past_the_gateway_timeout_sends_no_launch_and_no_prompt(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.0)
    with FakeT3Server(complete_script(request), config_delay=2.0) as server:
        registry = ProviderRegistry()
        registry.register("t3-claude", adapter_for(server, tmp_path))
        result = ProviderGateway(registry).invoke(request)
        time.sleep(0.5)  # anything the adapter thread would still send arrives by now
        assert server.launches == []
        assert all(not thread.dispatched for thread in server.threads.values())
    assert result.outcome is NormalizedOutcome.TIMEOUT  # nothing was launched, so a plain timeout


def test_a_late_policy_decision_is_never_sent_after_the_attempt_timed_out(tmp_path):
    request = request_for(tmp_path / "wt", timeout=2.0)

    class SlowAccept:
        def decide(self, query):
            time.sleep(2.5)
            return ApprovalVerdict(True, "standing_policy")

    with FakeT3Server(asks_then_waits()) as server:
        raw = adapter_for(server, tmp_path, authorizer=SlowAccept()).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert "accept" not in thread.decisions.values()
        assert thread.interrupts  # only the interrupt went out
    assert raw.adapter_status is AdapterStatus.TIMED_OUT


def test_a_cancelled_attempt_answers_no_pending_approval(tmp_path):
    request = request_for(tmp_path / "wt", timeout=30.0)
    token = CancellationToken()

    class CancelThenAccept:
        def decide(self, query):
            token.cancel()  # the gateway gives up while the decision is being made
            return ApprovalVerdict(True, "standing_policy")

    with FakeT3Server(asks_then_waits()) as server:
        raw = adapter_for(server, tmp_path, authorizer=CancelThenAccept()).invoke_raw(request, token)
        thread = server.threads["thread-1"]
        assert thread.decisions == {} and thread.interrupts
    assert raw.adapter_status is AdapterStatus.CANCELLED


def test_an_unconfirmed_stop_is_uncertain_not_a_clean_timeout(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(runs_forever(), honor_interrupts=False) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.threads["thread-1"].interrupts
    assert raw.adapter_status is AdapterStatus.UNCERTAIN and raw.safe_error_code == "t3_thread_may_be_running"


def test_a_confirmed_stop_keeps_the_timeout(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.5)
    with FakeT3Server(runs_forever()) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert thread.runs["run-1"]["status"] == "interrupted"
        # Every interrupt names the run: 0.1.15's command schema requires ``runId`` and rejects one without it.
        assert thread.interrupts and all(item.get("runId") == "run-1" for item in thread.interrupts)
        assert thread.interrupts_refused == []
    assert raw.adapter_status is AdapterStatus.TIMED_OUT


def test_the_gateway_reports_uncertain_when_the_remote_run_was_not_confirmed_stopped(tmp_path):
    request = request_for(tmp_path / "wt", timeout=1.0)
    with FakeT3Server(runs_forever(), honor_interrupts=False, config_delay=0.0) as server:
        adapter = adapter_for(server, tmp_path)
        adapter.remote_stop_grace_seconds = 10.0
        # The adapter's own deadline is longer than the gateway's, so the gateway gives up first.
        adapter_deadline = request_for(tmp_path / "wt", timeout=60.0)
        registry = ProviderRegistry()
        registry.register("t3-claude", adapter)
        original = adapter._attempt

        async def slow_attempt(req, cancellation, token, state):
            return await original(adapter_deadline, cancellation, token, state)

        adapter._attempt = slow_attempt
        result = ProviderGateway(registry).invoke(request)
    assert result.outcome is NormalizedOutcome.NEEDS_HUMAN and result.failure_reason == "remote_stop_unconfirmed"


def test_a_lost_connection_that_cannot_resume_is_uncertain_while_the_run_goes_on(tmp_path, monkeypatch):
    from providers.t3_client import T3Client, T3Error

    monkeypatch.setattr(t3_adapter_module, "_MAX_RECONNECTS", 1)
    request = request_for(tmp_path / "wt")
    real_enter, opened = T3Client.__aenter__, []

    async def first_connection_only(self):
        if opened:
            raise T3Error("t3_unreachable")
        opened.append(1)
        return await real_enter(self)

    async def script(thread, _message):
        await thread.run_started()
        await asyncio.sleep(0.3)
        await thread.drop_connections()
        await asyncio.sleep(30)

    with FakeT3Server(script) as server:
        monkeypatch.setattr(T3Client, "__aenter__", first_connection_only)
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.threads["thread-1"].runs["run-1"]["status"] == "running"
    assert raw.adapter_status is AdapterStatus.UNCERTAIN


# -- 3: a reused thread must be this attempt's checkout and project --------------------------------


def test_a_thread_reused_from_another_checkout_gets_no_prompt_and_its_report_is_refused(tmp_path):
    first = request_for(tmp_path / "wt-a")
    with FakeT3Server(complete_script(first)) as server:
        assert adapter_for(server, tmp_path).invoke_raw(first, CancellationToken()).adapter_status is AdapterStatus.COMPLETED
        other = request_for(tmp_path / "wt-b")  # same execution id, another checkout, fresh local state
        cfg = config(server, tmp_path, state_dir=tmp_path / "other-state")
        raw = adapter_for(server, tmp_path, cfg=cfg).invoke_raw(other, CancellationToken())
        assert len(server.threads["thread-1"].dispatched) == 1
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_worktree_mismatch"
    assert raw.structured_output_artifact is None


def test_a_thread_reused_from_another_t3_project_is_refused(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        cfg = config(server, tmp_path, state_dir=tmp_path / "other-state", project_id="proj-2")
        raw = adapter_for(server, tmp_path, cfg=cfg).invoke_raw(request, CancellationToken())
        assert len(server.threads["thread-1"].dispatched) == 1
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_project_mismatch"


def test_a_thread_without_a_reported_checkout_is_refused(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        original = server._launch

        async def launch_without_path(connection, request_id, payload):
            payload = {**payload, "workspaceStrategy": {"type": "existing_worktree"}}
            await original(connection, request_id, payload)

        server._launch = launch_without_path
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.threads["thread-1"].dispatched == []
    assert raw.safe_error_code == "t3_worktree_mismatch"


# -- 4: never through an ambient proxy -----------------------------------------------------------


def test_proxy_environment_is_ignored_for_the_t3_connection(tmp_path, monkeypatch):
    import socket

    import websockets

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        dead = probe.getsockname()[1]  # nothing listens here once the probe closes
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{dead}")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    seen = []
    real_connect = websockets.connect

    def spy(*args, **kwargs):
        seen.append(kwargs.get("proxy", "unset"))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(websockets, "connect", spy)
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
    assert raw.adapter_status is AdapterStatus.COMPLETED
    assert seen and all(value is None for value in seen)


# -- 5: the version pin fails closed --------------------------------------------------------------


@pytest.mark.parametrize("server_config", [
    {"settings": {"snoozeLimitedThreads": False}},
    {"settings": {}, "environment": {"serverVersion": 13}},
])
def test_a_missing_or_unreadable_server_version_is_refused(tmp_path, server_config):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), server_config=server_config) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.launches == []
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_version_unknown"


def test_another_server_version_is_refused(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), server_config={"environment": {"serverVersion": "0.1.14"}}) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.launches == []
    assert raw.safe_error_code == "t3_version_not_pinned"


# -- 6: provider families compare case-insensitively ------------------------------------------------


def test_provider_families_differing_only_by_case_are_one_family():
    items = [
        T3InstanceDescriptor("claudeAgent", "anthropic", ("m",)),
        T3InstanceDescriptor("claude_second", " Anthropic ", ("m",)),
        T3InstanceDescriptor("codex", "OpenAI", ("m",)),
    ]
    assert items[1].provider_family == "anthropic" and items[2].provider_family == "openai"
    assert not check_independence(items, "claudeAgent", "claude_second")
    assert [item.instance_id for item in reviewer_candidates(items, "claudeAgent")] == ["codex"]
    with pytest.raises(ContractValidationError, match="different provider_family"):
        parse_t3_config({"t3": {
            "url": "ws://127.0.0.1:1/ws", "project_id": "p",
            "instances": [
                {"instance_id": "claudeAgent", "provider_family": "anthropic", "models": ["m"]},
                {"instance_id": "claude_second", "provider_family": "Anthropic", "models": ["m"]},
            ],
            "roles": {"implementation": {"instance_id": "claudeAgent", "model": "m"},
                      "review": {"instance_id": "claude_second", "model": "m"}},
        }})


def test_the_adapter_family_check_ignores_case(tmp_path):
    from types import SimpleNamespace

    target = SimpleNamespace(**{**vars(TARGET), "independence_group": "Anthropic"})
    cfg = config(FakeT3Server(), tmp_path, url="ws://127.0.0.1:1/ws", instances=(descriptor(provider_family="ANTHROPIC"),))
    adapter = t3_adapter_module.T3ThreadAdapter(selected_target=target, config=cfg, instance_id=INSTANCE)
    assert adapter.preflight().status == "ready"
