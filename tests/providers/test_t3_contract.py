"""Contract test for the pinned T3 Code protocol, and the capability descriptors.

``tests/fixtures/t3/protocol-0.1.13.json`` holds the messages the engine sends and expects. Moving
``T3_PINNED_VERSION`` without replacing the fixture (or changing a builder without the fixture)
fails here, so an upgrade breaks a test instead of production. See ``docs/T3_ENGINE.md``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from contracts import ContractValidationError
from providers import t3_protocol as proto
from providers.t3_config import (
    T3InstanceDescriptor,
    check_independence,
    eligible_instances,
    parse_t3_config,
    reviewer_candidates,
)

FIXTURE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "t3" / "protocol-0.1.13.json").read_text())
ROOT = Path(__file__).resolve().parents[2]


def test_the_pin_and_the_fixture_move_together():
    assert proto.T3_PINNED_VERSION == FIXTURE["t3_version"]
    assert proto.T3_PINNED_COMMIT == FIXTURE["t3_commit"]
    assert proto.ORCHESTRATION_PROTOCOL_VERSION == FIXTURE["orchestration_protocol_version"]
    assert sorted(proto.USED_METHODS) == FIXTURE["methods"]
    assert FIXTURE["upgrade_url"].endswith(f"?orchestrationProtocol={proto.ORCHESTRATION_PROTOCOL_VERSION}")
    assert proto.T3_PINNED_VERSION in (ROOT / "docs" / "T3_ENGINE.md").read_text()
    assert proto.websocket_query("ws://127.0.0.1:3773/ws") == FIXTURE["upgrade_url"]


def test_requests_match_the_recorded_shapes():
    launch = FIXTURE["launch"]["request"]
    built = proto.launch_payload(
        command_id="exec-1", project_id="proj-1", title="orchid CP-1 implement #1", instance_id="claudeAgent",
        model="claude-sonnet-5-5", worktree_path="/work/wt", branch="orchid/cp-1",
    )
    assert built == launch["payload"]
    assert proto.request_frame("1", proto.METHOD_LAUNCH_THREAD, built) == launch
    assert proto.message_dispatch_payload(
        command_id="exec-1-message", thread_id="thread-1", message_id="exec-1-m1", text="prompt",
        output_schema={"type": "object"},
    ) == FIXTURE["message_dispatch"]
    assert proto.subscribe_payload("thread-1", 7) == FIXTURE["subscribe_request_payload"]
    assert proto.respond_payload(
        command_id="exec-1-resp-req-1", thread_id="thread-1", request_id="req-1", decision="decline",
        feedback="Declined by Orchid policy: command_not_allowed.",
    ) == FIXTURE["respond"]
    assert proto.interrupt_payload(command_id="exec-1-abort", thread_id="thread-1", run_id="run-1") == FIXTURE["interrupt"]


def test_recorded_responses_parse():
    exit_value = FIXTURE["launch"]["exit"]["exit"]["value"]
    view = proto.ThreadView()
    view.ingest_projection(exit_value["projection"])
    assert view.runtime_mode == proto.RESTRICTED_RUNTIME_MODE and view.instance_id == "claudeAgent"

    for item in FIXTURE["stream_items"]:
        view.ingest_event(item["event"])
    (pending,) = view.pending_requests()
    assert pending["id"] == "req-1" and pending["kind"] == "command"
    usage = view.turns["turn-1"]
    assert (usage.input_tokens, usage.cached_input_tokens, usage.cache_creation_tokens, usage.output_tokens) == (
        160920, 133365, 27549, 228,
    )
    run = view.latest_run()
    assert run["status"] == "failed" and run["output"]["value"] == {"summary": "ok"}
    failure = proto.read_provider_failure(run)
    assert failure.is_usage_limit and failure.reset_at == datetime(2026, 12, 4, 15, 0, tzinfo=UTC)


def test_dangerous_server_settings_are_found_anywhere_in_the_config():
    assert proto.forbidden_server_flags(FIXTURE["dangerous_server_config"]) == ["autoResumeLimitedThreads"]
    assert proto.forbidden_server_flags({"settings": {"loadBalancingEnabled": False}}) == []


def test_unsafe_identifiers_are_refused():
    with pytest.raises(proto.ProtocolError):
        proto.launch_payload(command_id="bad id;", project_id="p", title="t", instance_id="i", model="m", worktree_path="/w")
    with pytest.raises(proto.ProtocolError):
        proto.respond_payload(command_id="c", thread_id="t", request_id="r", decision="maybe")


# -- capability descriptors and reviewer independence ---------------------------------------------
def descriptors():
    return (
        T3InstanceDescriptor("claudeAgent", "anthropic", ("claude-sonnet-5-5",)),
        T3InstanceDescriptor("claude_second", "anthropic", ("claude-haiku-5-5",)),
        T3InstanceDescriptor("codex", "openai", ("gpt-5-codex",)),
        T3InstanceDescriptor("grok", "xai", ("grok-4",), approval_support=("full-access",)),
        T3InstanceDescriptor("opencode", "deepseek", ("deepseek-v4",), enabled=False),
    )


def test_reviewers_come_from_a_different_provider_family():
    items = descriptors()
    assert [d.instance_id for d in reviewer_candidates(items, "claudeAgent")] == ["codex"]
    assert [d.instance_id for d in reviewer_candidates(items, "codex")] == ["claudeAgent", "claude_second"]
    assert check_independence(items, "claudeAgent", "codex")
    assert not check_independence(items, "claudeAgent", "claude_second")  # same family, different instance
    assert not check_independence(items, "claudeAgent", "missing")
    with pytest.raises(ContractValidationError):
        reviewer_candidates(items, "missing")


def test_instances_without_restricted_approvals_or_disabled_are_not_eligible():
    ids = [d.instance_id for d in eligible_instances(descriptors())]
    assert ids == ["claudeAgent", "claude_second", "codex"]  # grok: no approval-required; opencode: disabled
    assert [d.instance_id for d in eligible_instances(descriptors(), model="gpt-5-codex")] == ["codex"]


def test_descriptors_load_from_config_and_validate():
    cfg = parse_t3_config({"t3": {
        "url": "ws://127.0.0.1:3773/ws", "project_id": "p",
        "instances": [{"instance_id": "claudeAgent", "provider_family": "anthropic", "models": ["claude-sonnet-5-5"]}],
    }})
    assert cfg.descriptor("claudeAgent").availability_key("claude-sonnet-5-5") == ("t3", "claudeAgent/claude-sonnet-5-5")
    with pytest.raises(ContractValidationError):
        parse_t3_config({"t3": {"url": "ws://h/ws", "project_id": "p", "instances": [{"instance_id": "x", "provider_family": "y", "models": []}]}})
    with pytest.raises(ContractValidationError):
        parse_t3_config({"t3": {"url": "ws://h/ws", "project_id": "p", "instances": [
            {"instance_id": "x", "provider_family": "y", "models": ["m"], "approval_support": ["yolo"]}]}})


def test_malformed_projection_lists_are_ignored_not_fatal():
    view = proto.ThreadView()
    view.ingest_projection({"thread": {"runtimeMode": "approval-required"}, "runs": 5, "attempts": "x",
                            "runtimeRequests": {"a": 1}, "nodes": None, "providerTurns": 7})
    assert view.runtime_mode == "approval-required" and view.runs == {} and view.turns == {}


def test_malformed_chunk_values_do_not_close_the_connection():
    import asyncio

    from providers.t3_client import T3Client

    client = T3Client.__new__(T3Client)
    queue: asyncio.Queue = asyncio.Queue()
    client._queues = {"r1": queue}
    sent: list = []

    async def fake_send(frame):
        sent.append(frame)

    client._send = fake_send
    asyncio.run(client._dispatch({"_tag": "Chunk", "requestId": "r1", "values": 5}))
    assert queue.empty() and sent  # nothing queued, the chunk is still acknowledged
