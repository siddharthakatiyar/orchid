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
    """Every builder reproduces, byte for byte, the payload recorded from the live server."""

    launch = FIXTURE["launch"]["request"]["payload"]
    built = proto.launch_payload(
        command_id=launch["commandId"], project_id=launch["projectId"], title=launch["title"],
        instance_id=launch["modelSelection"]["instanceId"], model=launch["modelSelection"]["model"],
        worktree_path=launch["workspaceStrategy"]["worktreePath"], branch=launch["workspaceStrategy"]["branch"],
    )
    assert built == launch
    assert "reuseExistingThread" not in built  # needs a threadId at 0.1.13; the commandId already makes the launch idempotent
    assert proto.request_frame("2", proto.METHOD_LAUNCH_THREAD, built) == FIXTURE["launch"]["request"]
    recorded = FIXTURE["message_dispatch"]
    assert proto.message_dispatch_payload(
        command_id=recorded["commandId"], thread_id=recorded["threadId"], message_id=recorded["messageId"],
        text=recorded["text"], output_schema=recorded["outputSchema"],
    ) == recorded
    assert recorded["createdBy"] == "user" and recorded["creationSource"] == "mcp"  # required by the real server
    sub = FIXTURE["subscribe_request_payload"]
    assert proto.subscribe_payload(sub["threadId"], sub["afterSequence"]) == sub
    for name, decision in (("respond_decline", "decline"), ("respond_accept", "accept")):
        rec = FIXTURE[name]
        assert proto.respond_payload(
            command_id=rec["commandId"], thread_id=rec["threadId"], request_id=rec["requestId"], decision=decision,
            feedback=rec.get("feedback"),
        ) == rec
    assert proto.interrupt_payload(command_id="exec-1-abort", thread_id="thread-1", run_id="run-1") == FIXTURE["interrupt"]


def test_recorded_responses_parse():
    exit_value = FIXTURE["launch"]["exit"]["exit"]["value"]
    view = proto.ThreadView()
    view.ingest_projection(exit_value["projection"])
    assert view.runtime_mode == proto.RESTRICTED_RUNTIME_MODE and view.instance_id == "claudeAgent"

    pending_seen = []
    for item in FIXTURE["stream_items"]:
        view.ingest_event(item["event"])
        pending_seen.extend(view.pending_requests())
    # the recorded session asked twice (decline, then accept): both are command approvals
    assert {request["kind"] for request in pending_seen} == {"command"}
    assert view.pending_requests() == []  # both resolved in the end
    request = pending_seen[0]
    assert request.get("command") is None  # the request itself carries no command text...
    assert view.approval_prompt(request["id"], request) == ("command", "touch recorded.txt")  # ...its approval item does
    usage = [u for u in view.turns.values() if u.complete]
    assert usage and all(u.input_tokens >= u.cached_input_tokens > 0 and u.output_tokens > 0 for u in usage)
    run = view.latest_run()
    assert run["status"] == "completed" and run["output"]["value"] == {"created": True}
    assert proto.read_provider_failure(view.failures()) is None


def test_usage_limit_failure_is_read_from_an_error_turn_item():
    """Synthesised from the schema (an exhausted account was not available): see ``synthesised`` in the fixture."""

    item = FIXTURE["synthesised"]["usage_limit_error_item"]
    view = proto.ThreadView()
    view.ingest_event({"type": "turn-item.updated", "payload": item})
    failure = proto.read_provider_failure(view.failures())
    assert failure.is_usage_limit and failure.reset_at == datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    assert proto.read_provider_failure({"status": "failed"}) is None


def test_a_failed_call_keeps_only_the_server_error_tags():
    from providers.t3_client import _failure_tags

    exit_value = {"_tag": "Failure", "cause": [{"_tag": "Fail", "error": {
        "_tag": "OrchestrationV2ThreadLaunchError", "message": "secret path /Users/x", "cause": {"message": "m"}}}]}
    assert _failure_tags(exit_value) == "Failure>Fail>OrchestrationV2ThreadLaunchError"  # tags only, never messages
    assert _failure_tags({"_tag": "Failure", "cause": [{"_tag": "Die", "defect": "Missing key"}]}) == "Failure>Die"
    assert _failure_tags("boom") is None


def test_recorded_replay_resumes_after_the_cursor():
    replay = FIXTURE["replay"]
    assert replay["replayed_sequences"] == list(range(replay["afterSequence"] + 1, replay["afterSequence"] + 4))


def test_the_server_config_does_not_expose_load_balancing_so_the_guard_cannot_see_it():
    settings = FIXTURE["config_excerpt"]["settings"]
    assert FIXTURE["config_excerpt"]["settings_keys_without_loadBalancingEnabled"] is True
    assert proto.forbidden_server_flags({"settings": settings}) == ["autoResumeLimitedThreads", "snoozeLimitedThreads"]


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
