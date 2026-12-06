"""Fifth review of PR #25 (independent review at 554bcff), against the fake T3 server speaking 0.1.15.

T3 commits a ``rejected`` receipt for every command refused while it is dispatched, and answers any later dispatch with that
commandId ``OrchestratorCommandPreviouslyRejectedError`` before it reads the payload (``dispatchCommandWithReceipt`` /
``replayCommandReceipt``). A commandId is therefore kept only while the outcome of its send is unknown (a lost reply: T3 may
have applied it); once T3 refused it, or the payload changed, the same answer goes out under a new deterministic commandId,
persisted before it is sent, without asking the policy again or auditing again.

Nits: ``_abort_thread`` cancels a queued run instead of interrupting it; derived commandIds stay within ``safe_id``'s cap for
long execution ids; blank feedback is never sent; a non-numeric run ordinal is a ``ProtocolError``; idle compaction is judged
only on enabled instances.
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
from providers.t3_client import T3Error
from tests.providers.t3_fake import FakeT3Server
from tests.providers.test_t3_round4 import CODEX_CAPABILITY, NIGHTLY, declines, settings_config
from tests.providers.test_t3_stop_confirmation import state_file
from tests.providers.test_t3_thread import adapter_for, complete_script, config, descriptor, request_for


@pytest.fixture(autouse=True)
def quick_stop_confirmation(monkeypatch):
    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 3.0)


class CountingDecline:
    def __init__(self) -> None:
        self.calls = 0

    def decide(self, _query):
        self.calls += 1
        return ApprovalVerdict(False, "not_allowed")


def answers(thread) -> list[dict]:
    return [c for c in thread.dispatched_all if c["type"] == "runtime-request.respond"]


def audit_lines(tmp_path, execution_id="exec-1") -> list[dict]:
    path = tmp_path / "t3-state" / f"{execution_id}.approvals.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# -- (a) a recorded answer whose feedback T3 refused --------------------------------------------------------------------


def test_a_legacy_answer_t3_rejected_with_its_feedback_lands_under_a_new_command_id(tmp_path):
    """An earlier Orchid recorded a decline with feedback for a Codex approval and sent it: T3 refused it and keeps a
    ``rejected`` receipt for its commandId. At 554bcff the answer was replayed without feedback under the same commandId,
    refused before its payload was read, every tick until the approval timeout killed the healthy run."""

    request = request_for(tmp_path / "wt", timeout=10.0)
    legacy_id = t3_adapter_module._respond_command_id("exec-1", "req-1", 0)
    with FakeT3Server(declines(request, responseCapability=CODEX_CAPABILITY)) as server:
        authorizer = CountingDecline()
        adapter = adapter_for(server, tmp_path, cfg=config(server, tmp_path, approval_timeout_seconds=2.0), authorizer=authorizer)
        state = t3_adapter_module._AttemptState(tmp_path / "t3-state" / "exec-1.json", "exec-1")
        state.binding = adapter._binding(request)
        state.decided["req-1"] = {
            "command_id": legacy_id, "decision": "decline", "reason": "no_authorizer",
            "feedback": "Declined by Orchid policy: no_authorizer.",
        }
        state.save()
        server.receipts[legacy_id] = ("rejected", None)  # what T3 committed when it refused the feedback

        raw = adapter.invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        sent = answers(thread)
        assert thread.decisions == {"req-1": "decline"}
        assert all(c["commandId"] != legacy_id and "feedback" not in c for c in sent)
    assert raw.adapter_status is AdapterStatus.COMPLETED, raw
    recorded = state_file(tmp_path)["decided"]["req-1"]
    assert recorded["command_id"] == t3_adapter_module._respond_command_id("exec-1", "req-1", 1)
    assert recorded["feedback"] is None and recorded["reason"] == "no_authorizer"
    assert authorizer.calls == 0 and audit_lines(tmp_path) == []  # never decided or audited again


# -- (b) an answer T3 refused outright ----------------------------------------------------------------------------------


def test_an_answer_t3_refused_once_is_sent_again_under_a_new_command_id(tmp_path):
    """T3 refused the first send of a fresh answer while dispatching it (``OrchestratorDispatchError``). At 554bcff the same
    commandId was retried each tick, refused as previously rejected, until the approval timeout stopped the healthy run."""

    request = request_for(tmp_path / "wt", timeout=10.0)
    with FakeT3Server(declines(request)) as server:
        server.fail_next_respond = 1
        authorizer = CountingDecline()
        adapter = adapter_for(server, tmp_path, cfg=config(server, tmp_path, approval_timeout_seconds=3.0), authorizer=authorizer)
        raw = adapter.invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        first, rotated = (t3_adapter_module._respond_command_id("exec-1", "req-1", n) for n in (0, 1))
        assert [c["commandId"] for c in thread.responds_refused] == [first]
        assert [c["commandId"] for c in answers(thread)][-1] == rotated and first not in [c["commandId"] for c in thread.replays]
        assert thread.decisions == {"req-1": "decline"}
    assert raw.adapter_status is AdapterStatus.COMPLETED, raw
    recorded = state_file(tmp_path)["decided"]["req-1"]
    assert recorded["command_id"] == rotated and recorded["rotation"] == 1 and recorded["decision"] == "decline"
    assert authorizer.calls == 1
    assert [line["request_id"] for line in audit_lines(tmp_path)] == ["req-1"]  # audited once


def test_an_answer_whose_reply_was_lost_keeps_its_command_id(tmp_path):
    """Unknown outcome (the reply was lost with the connection): T3 may have applied it, so the same commandId is replayed
    on the new connection and T3 answers it from its accepted receipt."""

    request = request_for(tmp_path / "wt", timeout=10.0)
    with FakeT3Server(declines(request)) as server:
        server.drop_after_respond.add("req-1")
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        ids = {c["commandId"] for c in answers(thread)}
        assert ids == {t3_adapter_module._respond_command_id("exec-1", "req-1", 0)}
        assert thread.responds_refused == []
    assert raw.adapter_status is AdapterStatus.COMPLETED, raw
    assert state_file(tmp_path)["decided"]["req-1"]["rotation"] == 0


# -- the prompt (message.dispatch) ----------------------------------------------------------------------------------------


def test_a_prompt_whose_command_id_t3_rejected_goes_out_under_the_next_id(tmp_path):
    """The prompt's commandId already has a ``rejected`` receipt (an earlier send refused, its reply lost): T3 proves no
    prompt was accepted under it, so the prompt goes to the thread (fresh, with no run) under the next id, once."""

    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request)) as server:
        server.receipts["exec-1-message"] = ("rejected", None)
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        thread = server.threads["thread-1"]
        assert [(c["commandId"], c["messageId"]) for c in thread.dispatched] == [("exec-1-message-r1", "exec-1-m1-r1")]
    assert raw.adapter_status is AdapterStatus.COMPLETED, raw
    assert state_file(tmp_path)["prompt_rotation"] == 1


class _Raising:
    def __init__(self, error: T3Error) -> None:
        self.error, self.sent = error, []

    async def call(self, _method, payload):
        self.sent.append(payload)
        raise self.error


@pytest.mark.parametrize("error", [
    T3Error("t3_connection_closed"), T3Error("t3_call_timeout"), T3Error("t3_call_failed", "Fail>OrchestratorDispatchError"),
    T3Error("t3_call_failed", None),
], ids=["lost", "timeout", "refused", "defect"])
def test_a_prompt_is_never_sent_under_a_new_id_without_proof_it_was_rejected(tmp_path, error):
    """Anything short of ``OrchestratorCommandPreviouslyRejectedError`` leaves the prompt's commandId as it is: a resend
    with it is idempotent, while a new id could start a second run."""

    adapter = adapter_for(SimpleNamespace(url="ws://127.0.0.1:9/ws"), tmp_path)
    state = t3_adapter_module._AttemptState(tmp_path / "t3-state" / "exec-1.json", "exec-1")
    client = _Raising(error)
    with pytest.raises(T3Error):
        asyncio.run(adapter._dispatch_prompt(client, request_for(tmp_path / "wt"), state, "thread-1"))
    assert [c["commandId"] for c in client.sent] == ["exec-1-message"] and state.prompt_rotation == 0


# -- nits -----------------------------------------------------------------------------------------------------------------


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def call(self, _method, payload):
        self.sent.append(payload)
        return {"sequence": 1}


def test_abort_cancels_a_queued_run_and_interrupts_a_running_one(tmp_path):
    adapter = adapter_for(SimpleNamespace(url="ws://127.0.0.1:9/ws"), tmp_path)
    state = t3_adapter_module._AttemptState(tmp_path / "t3-state" / "exec-1.json", "exec-1")
    view = proto.ThreadView()
    view.runs["run-1"] = {"id": "run-1", "ordinal": 1, "status": "running"}
    view.runs["run-2"] = {"id": "run-2", "ordinal": 2, "status": "queued"}
    client = _Recorder()
    asyncio.run(adapter._abort_thread(client, state, "thread-1", view))
    assert sorted((c["type"], c["runId"]) for c in client.sent) == [("queued-run.cancel", "run-2"), ("run.interrupt", "run-1")]
    assert len({c["commandId"] for c in client.sent}) == 2


def test_derived_ids_stay_within_the_safe_id_cap():
    base = "e" * 128
    for suffix in ("-message", "-m1-r1", f"-tstop-{10**18}", f"-stop-{10**18}"):
        derived = t3_adapter_module._derived_id(base, suffix)
        assert proto.safe_id(derived) == derived and derived.endswith(suffix) and len(derived) <= 128
    respond = t3_adapter_module._respond_command_id(base, "req-1", 12)
    assert proto.safe_id(respond) and len(respond) <= 128
    assert t3_adapter_module._derived_id(base, "-x") != t3_adapter_module._derived_id("f" * 128, "-x")
    assert t3_adapter_module._derived_id("exec-1", "-message") == "exec-1-message"  # short ids unchanged


def test_a_run_with_a_long_execution_id_is_served(tmp_path):
    execution_id = "e" * 128
    request = request_for(tmp_path / "wt", execution_id=execution_id)
    asks = (("req-1", "command", {"command": "git status"}),)
    with FakeT3Server(complete_script(request, asks=asks)) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        commands = server.threads["thread-1"].dispatched_all
        assert {c["type"] for c in commands} >= {"message.dispatch", "runtime-request.respond"}
        assert all(len(c["commandId"]) <= 128 for c in commands)
    assert raw.adapter_status is AdapterStatus.COMPLETED, raw


@pytest.mark.parametrize("feedback", ["", "   ", "\n\t", None])
def test_blank_feedback_is_never_sent(feedback):
    payload = proto.respond_payload(command_id="c-1", thread_id="t", request_id="r", decision="decline", feedback=feedback)
    assert "feedback" not in payload


@pytest.mark.parametrize("ordinal", ["first", {"n": 1}, [1]])
def test_a_non_numeric_run_ordinal_is_a_protocol_error(ordinal):
    view = proto.ThreadView()
    view.runs["run-1"] = {"id": "run-1", "ordinal": ordinal, "status": "running"}
    with pytest.raises(proto.ProtocolError):
        view.latest_run()


def _with_other_instance(enabled: bool):
    return dict(instances=(descriptor(), descriptor(instance_id="claudeOther", enabled=enabled)),
                accepted_server_versions=(NIGHTLY,))


IDLE_ON_OTHER = {"providerInstances": {"claudeOther": {"driver": "claudeAgent", "config": {"idleCompaction": "beforeCacheExpires"}}}}


def test_idle_compaction_on_a_disabled_instance_is_not_refused(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), server_config=settings_config(**IDLE_ON_OTHER)) as server:
        raw = adapter_for(server, tmp_path, cfg=config(server, tmp_path, **_with_other_instance(False))).invoke_raw(
            request, CancellationToken(),
        )
    assert raw.adapter_status is AdapterStatus.COMPLETED, raw


def test_idle_compaction_on_another_enabled_instance_is_refused(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), server_config=settings_config(**IDLE_ON_OTHER)) as server:
        raw = adapter_for(server, tmp_path, cfg=config(server, tmp_path, **_with_other_instance(True))).invoke_raw(
            request, CancellationToken(),
        )
        assert server.launches == []
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_idle_compaction_enabled"


def test_failure_tags_read_the_defect_name_t3_0_1_15_wraps_dispatch_errors_in():
    """0.1.15 wraps every dispatchCommand failure in OrchestrationV2DispatchCommandError; the real error is a Defect
    cause encoded with ``name``. Rotation keys off that name, so it must be read (shape from the bundled server)."""

    from providers.t3_adapter import _previously_rejected
    from providers.t3_client import T3Error, _failure_tags

    frame = {"_tag": "Failure", "cause": [{"_tag": "Fail", "error": {
        "_tag": "OrchestrationV2DispatchCommandError", "commandId": "exec-1-message", "commandType": "message.dispatch",
        "message": "Command exec-1-message was previously rejected: Previously rejected.",
        "detail": "Command exec-1-message was previously rejected: Previously rejected.",
        "cause": {"name": "OrchestratorCommandPreviouslyRejectedError",
                  "message": "Command exec-1-message was previously rejected: Previously rejected."}}}]}
    tags = _failure_tags(frame)
    assert tags == "Failure>Fail>OrchestrationV2DispatchCommandError>OrchestratorCommandPreviouslyRejectedError"
    assert _previously_rejected(T3Error("t3_call_failed", tags))
    # a name that is not a safe identifier is never carried into the detail
    frame["cause"][0]["error"]["cause"]["name"] = "bad name; rm -rf"
    assert "bad" not in (_failure_tags(frame) or "")
