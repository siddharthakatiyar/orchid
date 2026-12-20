"""Scope amendments (docs/SCOPE_AMENDMENTS.md, roadmap 6.2.1): a worker may ask to widen ``owned_files``; the standing
policy approves or denies the routine cases, the owner decides the rest, and every amendment is a recorded event.

End to end with the deterministic mock engine and the real supervisor loop: the API only writes intake, the supervisor
reconciles it, and everything survives a restart."""

from __future__ import annotations

import copy
import json
import shlex
import threading
from pathlib import Path
from typing import Any, Iterator

import pytest

from orchidctl import cli, server, service
from orchidctl.loop import SupervisorLoop
from supervisor.supervisor import SupervisorCrash
from tests.orchidctl.conftest import assert_valid
from tests.orchidctl.test_loop import TASK, Rig
from tests.orchidctl.test_server import TOKEN, Client

PROJECT = "example.test-acme-demo"  # slug of the rig's repo URL
DOCS = "docs/NOTES.md"
LIB = "lib/helpers.py"


@pytest.fixture()
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


@pytest.fixture()
def api(rig: Rig) -> Iterator[Client]:
    httpd = server.make_server(rig.ctx, port=0, token=TOKEN)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(httpd)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def policy(rig: Rig, **scope: Any) -> None:
    """A standing policy with a ``scope_amendment`` section (the fixture's own test command stays allowed)."""

    command = shlex.join(rig.fixture.ticket["required_tests"][0]["command"])
    service.policy_set(rig.ctx, PROJECT, {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "test_commands": [command],
        "max_runtime_seconds": 1800, "scope_amendment": scope})


def worker(
    rig: Rig, writes: dict[str, str], amendment: dict[str, Any] | None = None, before_add: list[list[str]] | None = None
) -> None:
    """The mock worker also edits ``writes`` (outside the fixture's owned_files) and may report a scope_amendment;
    ``before_add`` are extra git commands run before the worker stages its files (for example a ``git mv``)."""

    plan = copy.deepcopy(rig.fixture.worker_plan)
    plan["writes"].update(writes)
    for index, command in enumerate(plan["commands"]):
        if command["command"][:2] == ["git", "add"]:
            command["command"] += list(writes)
            plan["commands"][index:index] = [{"command": argv} for argv in (before_add or [])]
            break
    if amendment is not None:
        plan["scope_amendment"] = amendment
    rig.options = lambda ctx, project_id: {
        "implementation_plan": plan, "review_plan": rig.fixture.review_plan, "provider_timeout_seconds": 20}


def submit(rig: Rig) -> None:
    service.submit(rig.ctx, rig.submission())


def loop(rig: Rig, ctx: Any = None) -> SupervisorLoop:
    return SupervisorLoop(ctx or rig.ctx, rig.options, interval=0.05, log=lambda message: None)


def state(ctx: Any) -> dict[str, Any]:
    return ctx.store.get_task(TASK)


def events(ctx: Any, *types: str) -> list[dict[str, Any]]:
    page = service.global_event_page(ctx, 0, task_id=TASK)
    assert_valid(page, "event_page")
    return [e for e in page["events"] if not types or e["type"] in types]


def decision(ctx: Any, gate: str, verdict: str, key: str = "k-1", **extra: Any) -> dict[str, Any]:
    return service.apply_action(ctx, TASK, {
        "schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": key,
        "action": "approve", "gate": gate, "decision": verdict, **extra})


def gate_of(ctx: Any) -> str:
    (event,) = events(ctx, "approval_required")
    assert event["payload"]["reason_code"] == "scope_amendment_required"
    return event["payload"]["gate"]


def integrated(rig: Rig) -> set[str]:
    project = rig.ctx.store.get_project(state(rig.ctx)["project_id"])
    import subprocess
    out = subprocess.run(["git", "-C", project["repo_path"], "diff", "--name-only", rig.fixture.base_sha, "main"],
                         capture_output=True, text=True, check=True).stdout
    return set(out.split())


# --- policy: auto-approved, then continues ---------------------------------------------------------------------------
def test_an_auto_approved_amendment_widens_the_scope_and_the_task_continues(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "the change needs a note"})
    submit(rig)
    assert loop(rig).tick() == 1
    assert state(rig.ctx)["state"] == "DONE" and DOCS in integrated(rig)

    requested, approved = events(rig.ctx, "scope_amendment_requested", "scope_amendment_approved")
    assert requested["payload"] == {"amendment_id": 1, "paths": [DOCS], "source": "explicit",
                                    "reason": "the change needs a note"}
    assert requested["actor"] == "worker" and approved["actor"] == "supervisor"
    assert approved["payload"]["decided_by"] == {"kind": "policy", "rule": "auto_approve:@docs"}
    assert events(rig.ctx, "approval_required") == []  # policy decided: the owner was never asked
    # the widening is durable and the submitted contract is untouched
    assert rig.ctx.store.approved_amendment_paths(TASK) == [DOCS]
    assert DOCS not in state(rig.ctx)["contract"]["execution_api"]["task"]["owned_files"]


def test_a_scope_failure_is_an_implicit_amendment_request(rig: Rig) -> None:
    policy(rig, auto_approve=["@same_directory", "@docs"])
    worker(rig, {"extra_greeting.py": "X = 1\n"})  # no explicit request: only the scope check would have failed it
    submit(rig)
    assert loop(rig).tick() == 1 and state(rig.ctx)["state"] == "DONE"
    (row,) = rig.ctx.store.list_scope_amendments(TASK)
    assert (row["source"], row["status"], row["decided_by"]) == ("implicit", "approved", "policy")
    assert row["paths"] == ["extra_greeting.py"] and row["decision_rule"] == "auto_approve:@same_directory"


def test_without_the_policy_section_a_scope_failure_fails_exactly_as_before(rig: Rig) -> None:
    command = shlex.join(rig.fixture.ticket["required_tests"][0]["command"])
    service.policy_set(rig.ctx, PROJECT, {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "test_commands": [command],
        "max_runtime_seconds": 1800})  # a policy, but no scope_amendment section
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "ignored: the feature is off"})
    submit(rig)
    loop(rig).tick()
    assert state(rig.ctx)["state"] == "RETRYABLE"
    assert events(rig.ctx, "failed")[-1]["payload"]["reason"] == "deterministic_verification_failed"
    assert rig.ctx.store.list_scope_amendments(TASK) == [] and events(rig.ctx, "scope_amendment_requested") == []


def test_implicit_requests_can_be_switched_off_and_an_explicit_request_still_works(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"], implicit_requests=False)
    worker(rig, {DOCS: "notes\n"})
    submit(rig)
    loop(rig).tick()
    assert state(rig.ctx)["state"] == "RETRYABLE" and rig.ctx.store.list_scope_amendments(TASK) == []


def test_an_explicit_request_covers_only_what_it_names_when_implicit_requests_are_off(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"], implicit_requests=False)
    worker(rig, {DOCS: "notes\n", "docs/other.md": "x\n"}, amendment={"paths": [DOCS], "reason": "just the notes"})
    submit(rig)
    loop(rig).tick()
    (row,) = rig.ctx.store.list_scope_amendments(TASK)
    assert row["paths"] == [DOCS] and row["source"] == "explicit" and row["status"] == "approved"
    # docs/other.md was not asked for: after the approval the scope gate still fails it, as before
    assert state(rig.ctx)["state"] == "RETRYABLE"


# --- policy: denied, blocks --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", [".github/workflows/ci.yml", "poetry.lock", "migrations/0002_add_column.sql"])
def test_a_never_path_is_denied_even_if_auto_approve_would_match_it(rig: Rig, path: str) -> None:
    policy(rig, auto_approve=[".github/*", "*.lock", "migrations/*"])
    worker(rig, {path: "x\n"}, amendment={"paths": [path], "reason": "needed"})
    submit(rig)
    assert loop(rig).tick() == 1
    task = state(rig.ctx)
    assert task["state"] == "BLOCKED" and task["state_reason"].startswith(f"scope_amendment_denied: {path} (policy never:")
    (denied,) = events(rig.ctx, "scope_amendment_denied")
    assert denied["payload"]["decided_by"]["kind"] == "policy" and denied["payload"]["decided_by"]["rule"].startswith("never:")
    blocked = events(rig.ctx, "blocked")[-1]["payload"]
    assert blocked["reason_code"] == "scope_amendment_denied" and "policy never:" in blocked["reason"]
    assert integrated(rig) == set()  # nothing integrated, no review ran
    assert [e["role"] for e in rig.ctx.store.list_executions(TASK)] == ["implement"]
    assert rig.ctx.store.approved_amendment_paths(TASK) == []


def test_a_denied_amendment_blocks_with_the_reason_and_the_next_attempt_is_told(rig: Rig) -> None:
    from supervisor.context import scope_amendment_context

    policy(rig, never=["secrets_demo/*"])
    worker(rig, {"secrets_demo/a.txt": "x\n"})
    submit(rig)
    loop(rig).tick()
    (row,) = rig.ctx.store.list_scope_amendments(TASK)
    assert row["status"] == "denied" and row["decision_rule"] == "never:secrets_demo/*"
    told = scope_amendment_context([row])
    assert told["approved"] == [] and told["denied"] == [
        {"paths": ["secrets_demo/a.txt"], "decided_by": "policy", "rule": "never:secrets_demo/*"}]
    assert state(rig.ctx)["state"] == "BLOCKED"


# --- caps ----------------------------------------------------------------------------------------------------------------
def test_max_paths_per_task_denies_a_request_that_would_exceed_it(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"], max_paths_per_task=1)
    worker(rig, {DOCS: "a\n", "docs/two.md": "b\n"})
    submit(rig)
    loop(rig).tick()
    (row,) = rig.ctx.store.list_scope_amendments(TASK)
    assert row["status"] == "denied" and row["decision_rule"] == "cap:max_paths_per_task"
    assert state(rig.ctx)["state"] == "BLOCKED" and "cap:max_paths_per_task" in state(rig.ctx)["state_reason"]


def test_max_amendments_per_task_zero_allows_none(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"], max_amendments_per_task=0)
    worker(rig, {DOCS: "a\n"})
    submit(rig)
    loop(rig).tick()
    (row,) = rig.ctx.store.list_scope_amendments(TASK)
    assert row["status"] == "denied" and row["decision_rule"] == "cap:max_amendments_per_task"


def test_caps_count_what_the_task_already_had_approved(rig: Rig) -> None:
    from policy.scope_amendment import ScopeAmendmentPolicy, decide

    ticket = {"owned_files": ["a.py"], "prohibited_files": [], "frozen_interfaces": []}
    rules = ScopeAmendmentPolicy(auto_approve=("@docs",), max_paths_per_task=3, max_amendments_per_task=2)
    ok = decide(rules, ticket, ["docs/a.md", "docs/b.md"], amendments_so_far=1, approved_paths_so_far=1)
    assert ok.outcome == "approved"
    over = decide(rules, ticket, ["docs/a.md", "docs/b.md"], amendments_so_far=1, approved_paths_so_far=2)
    assert over.outcome == "denied" and over.rule == "cap:max_paths_per_task"
    many = decide(rules, ticket, ["docs/a.md"], amendments_so_far=2, approved_paths_so_far=0)
    assert many.outcome == "denied" and many.rule == "cap:max_amendments_per_task"


# --- the owner decides -------------------------------------------------------------------------------------------------
def test_an_owner_approval_widens_the_scope_and_the_task_continues(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {LIB: "X = 1\n"}, amendment={"paths": [LIB], "reason": "the helper moved"})
    submit(rig)
    runner = loop(rig)
    assert runner.tick() == 1
    assert state(rig.ctx)["state"] == "SELF_TEST"  # waiting for the owner, nothing was blocked or retried
    gate = gate_of(rig.ctx)
    (ask,) = events(rig.ctx, "approval_required")
    assert LIB in ask["payload"]["summary"] and "the helper moved" in ask["payload"]["summary"]
    assert runner.pending() == [] and runner.tick() == 0  # nothing to drive until the owner answers

    current = service.task_document(rig.ctx, TASK)
    assert_valid(current, "task")
    change = current["scope_amendment"]
    assert change["gate"] == gate and change["paths"] == [LIB] and change["reason"] == "the helper moved"
    assert change["original"] == rig.submission()["task"]["owned_files"] and change["decision"] is None
    receipt = decision(rig.ctx, gate, "approve", reason="fine by me")
    queued = service.task_document(rig.ctx, TASK)["scope_amendment"]
    assert queued["status"] == "pending" and queued["decision"] == "approve"
    assert receipt["accepted"] and receipt["status"] == "pending" and receipt["state"] == "SELF_TEST"
    assert rig.ctx.store.approved_amendment_paths(TASK) == []  # intake only: the API did not widen anything
    assert runner.tick() == 1
    assert state(rig.ctx)["state"] == "DONE" and LIB in integrated(rig)
    assert service.task_document(rig.ctx, TASK)["scope_amendment"]["status"] == "approved"
    approved = events(rig.ctx, "scope_amendment_approved")[0]["payload"]
    assert approved["decided_by"] == {"kind": "owner", "rule": "owner"} and approved["decision_reason"] == "fine by me"
    assert rig.ctx.store.approved_amendment_paths(TASK) == [LIB]
    # the same key now reports the applied outcome
    again = decision(rig.ctx, gate, "approve", reason="fine by me")
    assert again["status"] == "applied" and again["accepted"]


def test_an_owner_rejection_blocks_the_task_with_a_clear_reason(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {LIB: "X = 1\n"}, amendment={"paths": [LIB], "reason": "the helper moved"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    assert decision(rig.ctx, gate, "reject", reason="out of scope")["accepted"]
    assert runner.tick() == 1
    task = state(rig.ctx)
    assert task["state"] == "BLOCKED" and task["state_reason"] == f"scope_amendment_denied: {LIB} (owner)"
    denied = events(rig.ctx, "scope_amendment_denied")[0]["payload"]
    assert denied["decided_by"]["kind"] == "owner" and denied["decision_reason"] == "out of scope"
    assert events(rig.ctx, "blocked")[-1]["payload"]["reason_code"] == "scope_amendment_denied"
    assert rig.ctx.store.approved_amendment_paths(TASK) == [] and integrated(rig) == set()
    assert runner.tick() == 0  # BLOCKED needs the owner (retry / revise), as ever


def test_only_a_pending_scope_gate_can_be_answered(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {LIB: "X = 1\n"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    assert decision(rig.ctx, "scope_amendment:99", "approve", key="a")["accepted"] is False  # not this task's gate
    gate = gate_of(rig.ctx)
    assert decision(rig.ctx, gate, "approve", key="b")["accepted"]
    second = decision(rig.ctx, gate, "reject", key="c")  # a different key cannot flip a queued answer
    assert second["accepted"] is False and "already queued" in second["reason"]
    runner.tick()
    late = decision(rig.ctx, gate, "reject", key="d")
    assert late["accepted"] is False and "already approved" in late["reason"]
    with pytest.raises(service.CliError) as unknown:  # no other gate exists
        service.apply_action(rig.ctx, TASK, {
            "schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "e",
            "action": "approve", "gate": "merge", "decision": "approve"})
    assert unknown.value.code == "not_implemented"


# --- restart ---------------------------------------------------------------------------------------------------------------
def test_a_restart_while_the_owner_has_not_answered_keeps_one_pending_amendment(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {LIB: "X = 1\n"})
    submit(rig)
    loop(rig).tick()
    gate = gate_of(rig.ctx)
    for _ in range(2):  # new processes: no memory, the same picture from the store
        fresh = service.open_context(rig.root)
        assert loop(rig, fresh).tick() == 0 and state(fresh)["state"] == "SELF_TEST"
        assert len(fresh.store.list_scope_amendments(TASK)) == 1 and len(events(fresh, "approval_required")) == 1
    restarted = service.open_context(rig.root)
    assert decision(restarted, gate, "approve")["accepted"]
    restarted_again = service.open_context(rig.root)  # a restart between the intake and the supervisor's pass
    assert loop(rig, restarted_again).tick() == 1 and state(restarted_again)["state"] == "DONE"
    assert [e["payload"]["amendment_id"] for e in events(restarted_again, "scope_amendment_approved")] == [1]


def _resume_after_crash(runner: SupervisorLoop) -> SupervisorLoop:
    # The owner gate has resolved. The persisted drive failure must still defer work after a restart.
    assert runner.pending() == []
    clock = runner.clock
    runner.clock = lambda: clock() + 300
    assert [task["id"] for task in runner.pending()] == [TASK]
    return runner


def test_a_crash_between_the_decision_and_the_gate_resumes_without_a_second_amendment(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {DOCS: "notes\n"})
    submit(rig)
    store = rig.ctx.store
    create = store.create_scope_amendment

    def crash_after_recording(*args: Any, **kwargs: Any):
        result = create(*args, **kwargs)
        raise SupervisorCrash("killed right after the amendment was recorded")

    monkeypatch.setattr(store, "create_scope_amendment", crash_after_recording)
    loop(rig).tick()  # the loop logs the crash and backs the task off
    assert state(rig.ctx)["state"] == "SELF_TEST" and len(store.list_scope_amendments(TASK)) == 1
    monkeypatch.undo()

    survivor = service.open_context(rig.root)
    assert _resume_after_crash(loop(rig, survivor)).tick() == 1 and state(survivor)["state"] == "DONE"
    assert len(survivor.store.list_scope_amendments(TASK)) == 1
    assert [e["type"] for e in events(survivor) if e["type"].startswith("scope_amendment")] == [
        "scope_amendment_requested", "scope_amendment_approved"]


def test_a_crash_after_a_denial_is_recorded_still_blocks_once(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    policy(rig, never=["secrets_demo/*"])
    worker(rig, {"secrets_demo/a.txt": "x\n"})
    submit(rig)
    store = rig.ctx.store
    create = store.create_scope_amendment

    def crash_after_recording(*args: Any, **kwargs: Any):
        create(*args, **kwargs)
        raise SupervisorCrash("killed right after the denial was recorded")

    monkeypatch.setattr(store, "create_scope_amendment", crash_after_recording)
    loop(rig).tick()
    monkeypatch.undo()
    survivor = service.open_context(rig.root)
    assert _resume_after_crash(loop(rig, survivor)).tick() == 1 and state(survivor)["state"] == "BLOCKED"
    assert len(events(survivor, "scope_amendment_denied")) == 1
    blocks = [a for a in survivor.store.list_actions(TASK) if a["kind"] == "BLOCK_TASK"]
    assert len(blocks) == 1 and blocks[0]["status"] == "applied"


# --- idempotent re-delivery ---------------------------------------------------------------------------------------------
def test_redelivering_the_approve_action_applies_it_once(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {LIB: "X = 1\n"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    first = decision(rig.ctx, gate, "approve", key="slack-1", reason="ok")
    count = len(rig.ctx.store.list_events(task_id=TASK))
    assert decision(rig.ctx, gate, "approve", key="slack-1", reason="ok") == first  # a retried request: same receipt
    assert len(rig.ctx.store.list_events(task_id=TASK)) == count  # ... and nothing written
    with pytest.raises(service.CliError) as conflict:  # the same key with another body is a conflict
        decision(rig.ctx, gate, "reject", key="slack-1", reason="ok")
    assert conflict.value.code == "idempotency_conflict"
    runner.tick()
    assert state(rig.ctx)["state"] == "DONE"
    done_events = len(rig.ctx.store.list_events(task_id=TASK))
    replay = decision(rig.ctx, gate, "approve", key="slack-1", reason="ok")  # redelivered after it was applied
    assert replay["accepted"] and replay["status"] == "applied" and replay["event_sequence"] == first["event_sequence"]
    assert len(rig.ctx.store.list_events(task_id=TASK)) == done_events
    assert len(events(rig.ctx, "scope_amendment_approved")) == 1


# --- the HTTP API and the CLI --------------------------------------------------------------------------------------------
def test_the_approve_action_over_http_and_events_in_the_event_stream(rig: Rig, api: Client) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {LIB: "X = 1\n"}, amendment={"paths": [LIB], "reason": "needed"})
    assert api.post("/v1/tasks", rig.submission())[0] == 201
    runner = loop(rig)
    runner.tick()
    status, page = api.get("/v1/events?since=0")
    assert status == 200
    assert_valid(page, "event_page")
    gate = next(e for e in page["events"] if e["type"] == "approval_required")["payload"]["gate"]
    body = {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "h-1",
            "action": "approve", "gate": gate, "decision": "approve"}
    status, result = api.post(f"/v1/tasks/{TASK}/actions", body)
    assert status == 200 and result["status"] == "pending"
    assert_valid(result, "action_result")
    assert api.post(f"/v1/tasks/{TASK}/actions", body) == (status, result)  # redelivery over the wire
    status, refused = api.post(f"/v1/tasks/{TASK}/actions", {**body, "idempotency_key": "h-2", "gate": "scope_amendment:77"})
    assert status == 409 and refused["accepted"] is False
    assert api.post(f"/v1/tasks/{TASK}/actions", {**body, "idempotency_key": "h-3", "gate": "merge"})[0] == 501
    runner.tick()
    status, page = api.get(f"/v1/events?since=0&task_id={TASK}")
    assert_valid(page, "event_page")
    kinds = [e["type"] for e in page["events"] if e["type"].startswith("scope_amendment") or e["type"] == "approval_required"]
    assert kinds == ["scope_amendment_requested", "approval_required", "scope_amendment_approved"]


def test_orchidctl_approves_and_shows_the_amendment_events(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {LIB: "X = 1\n"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    capsys.readouterr()
    assert cli.main(["approve", TASK, "--gate", gate, "--decision", "approve", "--idempotency-key", "c-1", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert_valid(result, "action_result")
    assert result["status"] == "pending"
    assert cli.main(["approve", TASK, "--gate", gate, "--decision", "approve", "--idempotency-key", "c-2"]) == 4  # refused
    capsys.readouterr()
    runner.tick()
    assert cli.main(["events", TASK]) == 0
    text = capsys.readouterr().out
    assert "scope_amendment_requested" in text and "approval_required" in text and "scope_amendment_approved" in text
    assert LIB in text and "(owner: owner)" in text
    assert cli.main(["approve", TASK, "--gate", "merge", "--decision", "approve"]) == 2


# --- the policy document ----------------------------------------------------------------------------------------------------
def test_policy_validation_and_hash_stability(rig: Rig) -> None:
    from policy.model import PolicyError, normalize_policy, parse_policy, policy_sha256

    base = {"max_runtime_seconds": 60}
    assert "scope_amendment" not in normalize_policy(base)  # absent when unset: existing policy hashes do not change
    document = normalize_policy({**base, "scope_amendment": {"auto_approve": ["@docs", "src/*.md"]}})
    assert document["scope_amendment"] == {
        "auto_approve": ["@docs", "src/*.md"], "never": [], "max_paths_per_task": 10, "max_amendments_per_task": 3,
        "implicit_requests": True}
    assert policy_sha256(document) != policy_sha256(normalize_policy(base))
    assert normalize_policy(document) == document  # round trip
    bad = {**base, "scope_amendment": {"auto_approve": ["@nope", "../x", "**"], "never": ["@docs"], "max_paths_per_task": -1,
                                       "max_amendments_per_task": True, "implicit_requests": "yes", "extra": 1}}
    with pytest.raises(PolicyError) as error:
        parse_policy(bad)
    text = "\n".join(error.value.errors)
    for needle in ("unknown rule '@nope'", "safe repository-relative", "matches everything", "only meaningful in auto_approve",
                   "max_paths_per_task must be", "max_amendments_per_task must be", "implicit_requests must be",
                   "unknown field 'extra'"):
        assert needle in text, text


def test_named_rules_and_the_always_denied_floor() -> None:
    from policy.scope_amendment import ScopeAmendmentPolicy, decide_path

    task = {"owned_files": ["src/app/*.py", "greeting.py"], "prohibited_files": ["README.md"],
            "frozen_interfaces": [{"interface_id": "i", "locations": ["api/schema.json"], "rule": "r"}]}
    rules = ScopeAmendmentPolicy(auto_approve=("@docs", "@same_directory", "@tests_next_to_owned", "extra/*.txt"),
                                 never=("generated/*",))
    verdict = lambda path: (lambda d: (d.status, d.rule))(decide_path(rules, task, path))
    assert verdict("docs/guide.md") == ("approve", "auto_approve:@docs")
    assert verdict("src/app/util.py") == ("approve", "auto_approve:@same_directory")
    assert verdict("src/app/test_util.py")[0] == "approve"
    assert verdict("tests/test_app.py") == ("approve", "auto_approve:@tests_next_to_owned")
    assert verdict("src/app/tests/test_x.py")[0] == "approve"
    assert verdict("extra/notes.txt") == ("approve", "auto_approve:extra/*.txt")
    assert verdict("src/other/util.py") == ("owner", None)  # a different directory: the owner decides
    assert verdict("README.md") == ("deny", "prohibited_by_contract")
    assert verdict("api/schema.json") == ("deny", "frozen_interface")
    assert verdict("generated/x.py") == ("deny", "never:generated/*")
    for denied in (".github/workflows/ci.yml", "package-lock.json", "a/b/Cargo.lock", ".env", "config/.env.production",
                   "terraform/main.tf", "db/migrate/001.rb", "svc/migrations/0001.sql", "AGENTS.md", ".claude/settings.json",
                   "docs/HOST_PINNED_PATHS.md", "src/execution/process/runner.py", "src/execution/process/managed.py",
                   "src/execution/process/managed_launcher.py", "src/providers/codex_launch.py", "deploy/prod.yaml"):
        assert decide_path(ScopeAmendmentPolicy(auto_approve=("@docs", "**/*.py", "src/*", ".github/*")), task,
                           denied).status == "deny", denied


# --- the worker's request ---------------------------------------------------------------------------------------------------
def test_worker_output_scope_amendment_is_optional_additive_and_validated() -> None:
    from contracts import ContractValidationError, validate_worker_output

    sha = "a" * 40
    base = {"contract_version": "1", "schema": "worker_output/v1", "execution_id": "e", "task_id": "t", "role": "implement",
            "status": "completed", "summary": "s", "input_sha": sha, "head_sha": "b" * 40, "commit_shas": ["b" * 40],
            "changed_files": ["a.py"], "requirements_addressed": [], "tests_claimed": [], "findings": [], "blockers": [],
            "open_questions": []}
    plain = validate_worker_output(base)
    assert plain.scope_amendment is None and "scope_amendment" not in plain.to_dict()  # reports and hashes are unchanged
    asked = validate_worker_output({**base, "scope_amendment": {"paths": ["docs/*.md", "docs/*.md", "x.py"], "reason": " why "}})
    assert asked.to_dict()["scope_amendment"] == {"paths": ["docs/*.md", "x.py"], "reason": "why"}
    assert validate_worker_output(asked.to_dict()).scope_amendment == asked.scope_amendment
    for bad in ({"paths": [], "reason": "r"}, {"paths": ["/etc/passwd"], "reason": "r"}, {"paths": ["../x"], "reason": "r"},
                {"paths": [".git/hooks/x"], "reason": "r"}, {"paths": ["a"], "reason": " "}, {"paths": ["a"]},
                {"paths": ["a"], "reason": "r", "extra": 1}, "docs", {"paths": ["a"] * 51, "reason": "r"}):
        with pytest.raises(ContractValidationError):
            validate_worker_output({**base, "scope_amendment": bad})
    with pytest.raises(ContractValidationError):  # a reviewer cannot widen anything
        validate_worker_output({**base, "role": "review", "status": "completed", "scope_amendment": {"paths": ["a"], "reason": "r"}})


# =====================================================================================================================
# Review blockers of PR #22 (each test below fails on 4820fdf)
# =====================================================================================================================
def amendment_rows(ctx: Any) -> list[dict[str, Any]]:
    return ctx.store.list_scope_amendments(TASK)


# --- 1. one NUL-delimited, rename-safe diff for the gate and the verifier ------------------------------------------------
def test_a_rename_cannot_hide_its_source_from_the_scope_checks(rig: Rig) -> None:
    # README.md is prohibited and a frozen interface. Renaming it into docs/ used to be reported as the destination only.
    policy(rig, auto_approve=["@docs"])
    worker(rig, {"docs/keep.md": "x\n"}, before_add=[["git", "mv", "README.md", "docs/README.md"]])
    submit(rig)
    loop(rig).tick()
    (row,) = amendment_rows(rig.ctx)
    assert "README.md" in row["paths"] and "docs/README.md" in row["paths"]  # both ends of the rename
    assert row["status"] == "denied" and row["decision_rule"] == "prohibited_by_contract"
    assert state(rig.ctx)["state"] == "BLOCKED" and integrated(rig) == set()


def test_a_quoted_filename_is_judged_by_its_real_name(rig: Rig) -> None:
    name = "docs/caf\u00e9.md"  # `git diff --name-only` quotes this unless the diff is NUL-delimited
    policy(rig, auto_approve=["@docs"], never=[name])
    worker(rig, {name: "x\n"})
    submit(rig)
    loop(rig).tick()
    (row,) = amendment_rows(rig.ctx)
    assert row["paths"] == [name]
    assert row["status"] == "denied" and row["decision_rule"] == f"never:{name}"


def test_the_verifier_and_the_gate_share_one_diff(rig: Rig, tmp_path: Path) -> None:
    import subprocess

    from supervisor.verification import DeterministicVerifier

    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *argv: subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True, text=True).stdout
    run("init", "-q", "-b", "main")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    (repo / "old.txt").write_text("line one\nline two\nline three\n")
    run("add", "old.txt")
    run("commit", "-q", "-m", "base")
    base = run("rev-parse", "HEAD").strip()
    (repo / "docs").mkdir()
    run("mv", "old.txt", "docs/new.txt")
    (repo / "docs" / "caf\u00e9\nbar.md").write_text("x\n")  # a newline in the name must not split it
    run("add", "-A")
    run("commit", "-q", "-m", "change")
    head = run("rev-parse", "HEAD").strip()
    verifier = DeterministicVerifier.__new__(DeterministicVerifier)
    assert verifier.changed_files(repo, base, head) == ("docs/caf\u00e9\nbar.md", "docs/new.txt", "old.txt")


# --- 2. the deny floor and the policy patterns ------------------------------------------------------------------------------
def test_the_never_floor_survives_case_aliases_nesting_and_dot_slash() -> None:
    from policy.scope_amendment import ScopeAmendmentPolicy, decide_path, parse_scope_amendment

    task = {"owned_files": ["src/*.py"], "prohibited_files": [], "frozen_interfaces": []}
    rules = ScopeAmendmentPolicy(auto_approve=("@docs", "docs/*", "./docs/*"))
    for path in ("docs/host_pinned_paths.md", "Docs/HOST_PINNED_PATHS.md", "./docs/HOST_PINNED_PATHS.md",
                 "docs/infra/settings.yaml", "docs/.claude/settings.json", "pkg/.github/workflows/ci.yml",
                 "docs/sub/terraform/main.tf", "app/db/migrate/001.rb", "docs/Migrations/0001.sql", "docs/agents.md",
                 "docs/CLAUDE.MD", "docs/ENV/.Env", "SRC/EXECUTION/PROCESS/RUNNER.PY"):
        assert decide_path(rules, task, path).status == "deny", path
    assert decide_path(rules, task, "docs/guide.md").status == "approve"  # the floor is not a blanket
    assert decide_path(rules, task, "docs/infrastructure-notes.md").status == "approve"  # a file, not the directory

    errors: list[str] = []
    parsed = parse_scope_amendment({"never": ["./docs/private/*", "docs//Secret/"], "auto_approve": ["./docs/*"]}, errors)
    assert errors == [] and parsed is not None
    assert parsed.never == ("docs/private/*", "docs/Secret/") and parsed.auto_approve == ("docs/*",)
    assert decide_path(parsed, task, "docs/private/notes.md").rule == "never:docs/private/*"
    assert decide_path(parsed, task, "DOCS/PRIVATE/notes.md").status == "deny"
    assert decide_path(parsed, task, "docs/secret/x.md").status == "deny"

    for bad in (["docs/../x"], ["a/../../x"], ["docs\\x"], ["\u0000"], ["do\ncs"], ["./"], ["."]):
        errors = []
        parse_scope_amendment({"never": bad}, errors)
        assert errors, bad


# --- 3. bound to the candidate -----------------------------------------------------------------------------------------------
def test_worktree_drift_after_the_worker_finished_records_nothing(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from supervisor.supervisor import TruthSliceSupervisor

    policy(rig, auto_approve=["@docs"])
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    original = TruthSliceSupervisor._scope_amendment_gate

    def drifting(self: Any, task: Any, *, execution_id: str, worktree: Path, worker_output: Any) -> Any:
        # after the report was written, the worktree moves to a different commit that adds another file
        git = lambda *argv: subprocess.run(["git", "-C", str(worktree), *argv], check=True, capture_output=True)
        (worktree / "docs").mkdir(exist_ok=True)
        (worktree / "docs" / "drift.md").write_text("not the candidate\n")
        git("add", "docs/drift.md")
        git("commit", "-q", "-m", "drift")
        return original(self, task, execution_id=execution_id, worktree=worktree, worker_output=worker_output)

    monkeypatch.setattr(TruthSliceSupervisor, "_scope_amendment_gate", drifting)
    loop(rig).tick()
    assert amendment_rows(rig.ctx) == []  # nothing is recorded for a commit the worker never reported
    assert events(rig.ctx, "scope_amendment_requested", "scope_amendment_approved") == []
    assert state(rig.ctx)["state"] != "DONE" and "docs/drift.md" not in integrated(rig)


def test_an_amendment_records_the_paths_of_its_candidate_sha(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    loop(rig).tick()
    import subprocess
    (row,) = amendment_rows(rig.ctx)
    project = rig.ctx.store.get_project(state(rig.ctx)["project_id"])
    # the candidate sha is a real commit whose diff against the base is exactly the recorded paths plus owned edits
    diff = subprocess.run(["git", "-C", project["repo_path"], "diff", "--name-only", rig.fixture.base_sha, row["candidate_sha"]],
                          capture_output=True, text=True, check=True).stdout.split()
    assert DOCS in diff and set(row["paths"]) <= set(diff)


# --- 4. an approval is re-checked when it is committed -----------------------------------------------------------------------
def test_a_queued_approval_does_not_outlive_a_policy_that_now_denies_the_path(rig: Rig) -> None:
    policy(rig)  # feature on, nothing auto-approved: the owner decides
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    policy(rig, never=["docs/*"])  # the owner tightens the policy while the gate waits
    receipt = decision(rig.ctx, gate, "approve", key="late")
    assert receipt["accepted"] and receipt["status"] == "pending"
    runner.tick()
    assert rig.ctx.store.approved_amendment_paths(TASK) == []
    (row,) = amendment_rows(rig.ctx)
    assert row["status"] == "denied" and row["decided_by"] == "policy" and row["decision_rule"] == "never:docs/*"
    task = state(rig.ctx)
    assert task["state"] == "BLOCKED" and "scope_amendment_denied" in task["state_reason"] and integrated(rig) == set()
    replay = decision(rig.ctx, gate, "approve", key="late")
    assert replay["accepted"] is False and replay["status"] == "refused" and "not applied" in replay["reason"]


def test_a_queued_approval_does_not_widen_a_cancelled_task(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    assert decision(rig.ctx, gate, "approve", key="a-1")["status"] == "pending"
    service.cancel(rig.ctx, TASK, idempotency_key="c-1")  # both queued before the supervisor's next pass
    runner.tick()
    assert state(rig.ctx)["state"] == "CANCELLED"
    assert rig.ctx.store.approved_amendment_paths(TASK) == []  # a cancelled task is never widened
    (row,) = amendment_rows(rig.ctx)
    assert row["status"] == "denied" and row["decision_rule"].startswith("void:")
    replay = decision(rig.ctx, gate, "approve", key="a-1")
    assert replay["status"] != "applied" and replay["accepted"] is False
    assert events(rig.ctx, "scope_amendment_approved") == []


def test_a_queued_approval_after_the_feature_was_switched_off_widens_nothing(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    command = shlex.join(rig.fixture.ticket["required_tests"][0]["command"])
    service.policy_set(rig.ctx, PROJECT, {  # no scope_amendment section any more
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "test_commands": [command],
        "max_runtime_seconds": 1800})
    assert decision(rig.ctx, gate, "approve", key="off")["accepted"]
    runner.tick()
    assert rig.ctx.store.approved_amendment_paths(TASK) == [] and state(rig.ctx)["state"] != "DONE"
    assert amendment_rows(rig.ctx)[0]["decision_rule"] == "void:scope_amendment_disabled"


# --- 5. the worker prompt only mentions amendments when they apply -------------------------------------------------------------
def _t3_prompt(tmp_path: Path, role: str, context_packet: dict[str, Any]) -> str:
    from contracts import ProviderRequest, WorkerInput
    from providers.t3_adapter import build_t3_prompt

    worktree = tmp_path / f"wt-{role}"
    worktree.mkdir(exist_ok=True)
    task = {"task_id": "T-1", "owned_files": ["a.py"], "prohibited_files": [], "acceptance_criteria": [],
            "required_tests": []}
    worker_input = WorkerInput(
        execution_id="e-1", task=task, repository_path=tmp_path, worktree_path=worktree, context_packet=context_packet,
        permitted_tools=(), timeout_seconds=10, maximum_attempts=1, role=role, input_sha="a" * 40,
        candidate_sha="b" * 40 if role == "review" else None)
    return build_t3_prompt(ProviderRequest("invoke-1", worker_input, "t3"))


def test_the_t3_prompt_offers_amendments_only_when_enabled_and_only_to_implementers(tmp_path: Path) -> None:
    on = {"scope_amendments": {"kind": "scope_amendments", "enabled": True, "approved": [], "denied": []}}
    assert "scope_amendment" in _t3_prompt(tmp_path, "implement", on)
    assert "scope_amendment" in _t3_prompt(tmp_path, "revise", on)
    assert "scope_amendment" not in _t3_prompt(tmp_path, "review", on)  # a review report would be rejected
    assert "scope_amendment" not in _t3_prompt(tmp_path, "implement", {})  # the project did not opt in
    assert "scope_amendment" not in _t3_prompt(
        tmp_path, "implement", {"scope_amendments": {"kind": "scope_amendments", "enabled": False}})


def _first_context_packet(ctx: Any) -> dict[str, Any]:
    artifact = next(a for a in ctx.store.list_artifacts(TASK) if a["kind"] == "context_manifest")
    return json.loads(Path(artifact["path"]).read_text())


def test_the_context_packet_announces_amendments_only_for_opted_in_projects(rig: Rig) -> None:
    policy(rig, auto_approve=["@docs"])
    submit(rig)
    loop(rig).tick()
    assert _first_context_packet(rig.ctx)["scope_amendments"]["enabled"] is True  # what the T3 prompt keys off


def test_the_context_packet_is_unchanged_for_a_project_that_did_not_opt_in(rig: Rig) -> None:
    command = shlex.join(rig.fixture.ticket["required_tests"][0]["command"])
    service.policy_set(rig.ctx, PROJECT, {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "test_commands": [command],
        "max_runtime_seconds": 1800})
    submit(rig)
    loop(rig).tick()
    assert "scope_amendments" not in _first_context_packet(rig.ctx)


# --- 6. contract compatibility ---------------------------------------------------------------------------------------------------
def test_a_project_that_did_not_opt_in_sees_only_the_v1_event_vocabulary(rig: Rig) -> None:
    command = shlex.join(rig.fixture.ticket["required_tests"][0]["command"])
    service.policy_set(rig.ctx, PROJECT, {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "test_commands": [command],
        "max_runtime_seconds": 1800})
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "ignored"})
    submit(rig)
    loop(rig).tick()
    seen = {e["type"] for e in events(rig.ctx)}
    assert seen <= {"accepted", "state_changed", "gate_result", "artifact", "cost", "done", "blocked", "failed"}, seen
    assert all("reason_code" not in e["payload"] or e["payload"]["reason_code"] != "scope_amendment_denied" for e in events(rig.ctx))


def test_the_contract_states_the_forward_compatibility_rule() -> None:
    root = Path(__file__).resolve().parents[2]
    schema = json.loads((root / "contracts" / "execution-api.v1.json").read_text())
    rule = schema["x-forward-compatibility"]
    assert "MUST ignore unknown event types" in rule and "MUST ignore unknown optional fields" in rule
    assert "scope_amendment" in rule  # and says when the additions can appear
    readme = (root / "contracts" / "README.md").read_text()
    assert "MUST ignore unknown event types" in readme and "opted in" in readme
    assert "MUST ignore unknown event types" in (root / "docs" / "SCOPE_AMENDMENTS.md").read_text()


# --- 8. nit: gate ids are ASCII digits ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("suffix", ["\u00b2", "\u0663", "1\u00b2", "", " 1", "-1", "1e3"])
def test_a_malformed_gate_id_is_refused_not_a_server_error(rig: Rig, suffix: str) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"})
    submit(rig)
    loop(rig).tick()
    result = decision(rig.ctx, f"scope_amendment:{suffix}", "approve", key="bad")
    assert result["accepted"] is False and result["status"] == "refused"


# =====================================================================================================================
# Review blockers, round 3 of PR #22 (each test below fails on 32fd93c)
# =====================================================================================================================
def _worktree_of(ctx: Any) -> Path:
    (row,) = ctx.store.list_scope_amendments(TASK)
    return Path(ctx.store.get_worktree(row["execution_id"])["path"])


def _assert_vetoed_and_blocked(rig: Rig, gate: str, key: str, rule_prefix: str) -> None:
    assert rig.ctx.store.approved_amendment_paths(TASK) == []  # nothing widened
    (row,) = amendment_rows(rig.ctx)
    assert row["status"] == "denied" and row["decided_by"] == "policy" and row["decision_rule"].startswith(rule_prefix)
    task = state(rig.ctx)
    assert task["state"] == "BLOCKED" and "scope_amendment_denied" in task["state_reason"]  # not DONE, not stuck
    assert integrated(rig) == set() and events(rig.ctx, "scope_amendment_approved") == []
    replay = decision(rig.ctx, gate, "approve", key=key)  # the owner's receipt must say so too
    assert replay["accepted"] is False and replay["status"] == "refused" and "not applied" in replay["reason"]


# --- R1. the owner's approval is judged inside the write transaction, against the current policy -----------------------
def test_an_approval_queued_between_the_read_and_the_write_transaction_is_still_vetoed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from state.store import StateStore

    policy(rig)  # the owner decides
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    real_reconcile, real_write = StateStore.reconcile_scope_amendments, StateStore._write
    armed = {"inside": False, "fired": False}

    def reconcile(self: Any, *args: Any, **kwargs: Any) -> Any:
        armed["inside"] = True
        try:
            return real_reconcile(self, *args, **kwargs)
        finally:
            armed["inside"] = False

    def write(self: Any, operation: Any) -> Any:
        # The gate has just recorded the pending amendment and its reconciliation has read what it needs; its write
        # transaction is next. In this gap the owner tightens the policy and the approval arrives.
        if armed["inside"] and not armed["fired"] and self.list_scope_amendments(TASK):
            armed["fired"], armed["inside"] = True, False
            policy(rig, never=["docs/*"])
            assert decision(rig.ctx, "scope_amendment:1", "approve", key="race")["status"] == "pending"
            armed["inside"] = True
        return real_write(self, operation)

    monkeypatch.setattr(StateStore, "reconcile_scope_amendments", reconcile)
    monkeypatch.setattr(StateStore, "_write", write)
    loop(rig).tick()
    monkeypatch.undo()
    assert armed["fired"]
    _assert_vetoed_and_blocked(rig, gate_of(rig.ctx), "race", "never:docs/*")


def test_a_supervisor_built_before_the_policy_tightened_does_not_approve_with_the_old_policy(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[Any] = []
    real_build = service.build_supervisor

    def one_long_lived_supervisor(*args: Any, **kwargs: Any) -> Any:
        if not built:
            built.append(real_build(*args, **kwargs))
        return built[0]

    monkeypatch.setattr(service, "build_supervisor", one_long_lived_supervisor)
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    policy(rig, never=["docs/*"])  # the process keeps the supervisor it constructed under the previous policy
    assert decision(rig.ctx, gate, "approve", key="old")["status"] == "pending"
    runner.tick()
    assert len(built) == 1
    _assert_vetoed_and_blocked(rig, gate, "old", "never:docs/*")


def test_the_store_judges_the_row_it_approves_inside_its_transaction(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    assert decision(rig.ctx, gate, "approve", key="cas")["status"] == "pending"
    seen: list[Any] = []

    def veto(row: Any, earlier: Any) -> str | None:
        seen.append((row["paths"], row["candidate_sha"], list(earlier)))
        return "never:store-test"

    rig.ctx.store.reconcile_scope_amendments(TASK, veto=veto)
    (row,) = amendment_rows(rig.ctx)
    assert seen == [([DOCS], row["candidate_sha"], [])]  # the exact stored row, called while the transaction is open
    assert row["status"] == "denied" and row["decision_rule"] == "never:store-test"
    assert rig.ctx.store.approved_amendment_paths(TASK) == []


# --- R2. a gitlink change cannot be hidden from the scope diff -------------------------------------------------------------
def _git(repo: Path, *argv: str, env: dict[str, str] | None = None, stdin: bytes | None = None) -> str:
    import os
    import subprocess

    identity = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True, input=stdin,
                          env={**os.environ, **identity, **(env or {})}).stdout.decode("utf-8", "surrogateescape").strip()


def test_a_protected_submodule_change_survives_every_ignore_setting(tmp_path: Path) -> None:
    from policy.scope_amendment import ScopeAmendmentPolicy, decide_path
    from supervisor.verification import DeterministicVerifier

    inner = tmp_path / "inner"
    inner.mkdir()
    _git(inner, "init", "-q", "-b", "main")
    (inner / "lib.txt").write_text("1\n")
    _git(inner, "add", "lib.txt")
    _git(inner, "commit", "-q", "-m", "inner")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "docs").mkdir()
    (repo / "docs" / "NOTES.md").write_text("notes\n")
    _git(repo, "add", "docs/NOTES.md")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "docs/vendor")
    for scope in ((), ("-f", ".gitmodules")):  # hidden by .gitmodules and by .git/config, plus the global switch
        _git(repo, "config", *scope, "submodule.docs/vendor.ignore", "all")
    _git(repo, "config", "diff.ignoreSubmodules", "all")
    _git(repo, "commit", "-q", "-am", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _git(inner, "commit", "-q", "--allow-empty", "-m", "newer")
    newer = _git(inner, "rev-parse", "HEAD")
    _git(repo, "update-index", "--cacheinfo", f"160000,{newer},docs/vendor")  # the protected gitlink moves ...
    (repo / "docs" / "NOTES.md").write_text("changed\n")  # ... next to a harmless doc edit
    _git(repo, "commit", "-q", "-am", "candidate")
    head = _git(repo, "rev-parse", "HEAD")

    # the setup really does hide the change from a plain diff (otherwise this test would prove nothing)
    assert _git(repo, "diff", "--name-only", base, head).splitlines() == ["docs/NOTES.md"]
    verifier = DeterministicVerifier.__new__(DeterministicVerifier)
    changed = verifier.changed_files(repo, base, head)
    assert changed == ("docs/NOTES.md", "docs/vendor")
    task = {"owned_files": [], "prohibited_files": [], "frozen_interfaces": []}
    rules = ScopeAmendmentPolicy(auto_approve=("@docs",), never=("docs/vendor",))
    assert [decide_path(rules, task, path).status for path in changed] == ["approve", "deny"]


# --- R3. case-insensitive deny matching keeps the glob's meaning -------------------------------------------------------------
def test_case_insensitive_deny_matching_does_not_change_what_a_glob_means() -> None:
    from policy.scope_amendment import ScopeAmendmentPolicy, decide_path, pattern_matches

    task = {"owned_files": ["src/*.py"], "prohibited_files": [], "frozen_interfaces": []}
    rules = ScopeAmendmentPolicy(auto_approve=("@docs",), never=("docs/file?.md",))
    for name in ("docs/file\u00df.md", "docs/FILE\u00df.md", "docs/fileA.md", "docs/filea.md", "DOCS/FILE\u00c4.MD"):
        assert decide_path(rules, task, name).status == "deny", name  # casefold made \u00df into ``ss``: ``?`` stopped matching
    assert decide_path(rules, task, "docs/fileab.md").status == "approve"  # two characters: the glob never covered them
    assert pattern_matches("docs/file\u00df.md", "docs/file?.md", fold=True)
    assert pattern_matches("docs/\u017fecret.md", "docs/secret.md", fold=True)  # a 1:1 mapping alias still denies
    assert pattern_matches("DOCS/Straße.md", "docs/straße.md", fold=True)


def test_a_prohibited_pattern_without_a_slash_is_anchored_at_the_root_like_the_contract() -> None:
    from policy.scope_amendment import ScopeAmendmentPolicy, decide_path

    task = {"owned_files": ["a.py"], "prohibited_files": ["README.md", "api/*.json"], "frozen_interfaces": []}
    rules = ScopeAmendmentPolicy(auto_approve=("@docs",))
    assert decide_path(rules, task, "README.md").rule == "prohibited_by_contract"
    assert decide_path(rules, task, "readme.MD").rule == "prohibited_by_contract"  # the case alias still denies
    assert decide_path(rules, task, "API/V1/Schema.JSON").rule == "prohibited_by_contract"  # ``*`` crosses ``/``
    assert decide_path(rules, task, "docs/README.md") == decide_path(rules, task, "docs/guide.md")  # not the root file
    assert decide_path(rules, task, "docs/README.md").status == "approve"


def test_a_pattern_with_a_control_character_or_line_separator_is_rejected_before_stripping() -> None:
    from policy.scope_amendment import parse_scope_amendment

    for bad in ("docs/*\n", "docs/*\t", "docs/*\x85", "\x85docs/*", "docs/*\u2028", "docs/\u2029*", "\x1cdocs/*", "do\x00cs",
                "docs/*\r", "docs/*\x0b", "docs/*\x7f"):
        for section in ("never", "auto_approve"):
            errors: list[str] = []
            parsed = parse_scope_amendment({section: [bad]}, errors)
            assert errors and parsed is not None and getattr(parsed, section) == (), repr(bad)
    errors = []
    parsed = parse_scope_amendment({"never": [" docs/private/* "]}, errors)  # plain surrounding spaces are still trimmed
    assert errors == [] and parsed is not None and parsed.never == ("docs/private/*",)


# --- R4. an approval is bound to the candidate commit -------------------------------------------------------------------------
def test_a_pending_approval_does_not_survive_the_worktree_moving_to_another_commit(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    worktree = _worktree_of(rig.ctx)
    _git(worktree, "commit", "-q", "--allow-empty", "-m", "an empty commit while the gate waited")
    assert decision(rig.ctx, gate, "approve", key="drift")["status"] == "pending"
    runner.tick()
    _assert_vetoed_and_blocked(rig, gate, "drift", "void:candidate_drift")
    assert runner.tick() == 0  # nothing left to drive, and the task is not stranded in SELF_TEST


def test_a_waiting_gate_whose_candidate_moved_is_denied_even_before_the_owner_answers(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    runner = loop(rig)
    runner.tick()
    gate = gate_of(rig.ctx)
    assert runner.pending() == []  # waiting for the owner: nothing drives it
    # any pass that does look (a restart, the gate itself) invalidates the gate once its candidate moved
    rig.ctx.store.reconcile_scope_amendments(TASK, stale=lambda row: "void:candidate_drift")
    (row,) = amendment_rows(rig.ctx)
    assert row["status"] == "denied" and row["decided_by"] == "policy" and row["decision_rule"] == "void:candidate_drift"
    assert runner.tick() == 1  # no longer waiting: the gate reports the denial and the task blocks, it is not stranded
    assert state(rig.ctx)["state"] == "BLOCKED" and integrated(rig) == set()
    assert decision(rig.ctx, gate, "approve", key="late")["accepted"] is False  # already decided


def test_a_worktree_that_moved_without_any_amendment_fails_verification_instead_of_stranding_the_task(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from supervisor.supervisor import TruthSliceSupervisor

    policy(rig)  # feature on, but the worker edits only what it owns: no amendment is involved
    submit(rig)
    original = TruthSliceSupervisor._scope_amendment_gate

    def drifting(self: Any, task: Any, *, execution_id: str, worktree: Path, worker_output: Any) -> Any:
        _git(worktree, "commit", "-q", "--allow-empty", "-m", "moved after the report")
        return original(self, task, execution_id=execution_id, worktree=worktree, worker_output=worker_output)

    monkeypatch.setattr(TruthSliceSupervisor, "_scope_amendment_gate", drifting)
    errors: list[str] = []
    runner = SupervisorLoop(rig.ctx, rig.options, interval=0.05, log=errors.append)
    runner.tick()
    assert not any("failed" in line and "NotFoundError" in line for line in errors), errors  # the action it finished exists
    assert state(rig.ctx)["state"] == "RETRYABLE" and amendment_rows(rig.ctx) == []  # judged and failed, not stuck


# --- nit: an unreadable file name cannot be confused with a readable one ---------------------------------------------------
def test_a_raw_byte_and_a_literal_escape_sequence_are_different_changed_files(tmp_path: Path) -> None:
    from supervisor.verification import DeterministicVerifier

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")

    def commit(entries: dict[bytes, bytes], parent: str | None) -> str:
        index = {"GIT_INDEX_FILE": str(repo / ".git" / "scratch-index")}
        lines = b""
        for path, content in entries.items():
            blob = _git(repo, "hash-object", "-w", "--stdin", stdin=content)
            lines += b"100644 " + blob.encode() + b"\t" + path + b"\0"
        _git(repo, "update-index", "--add", "-z", "--index-info", env=index, stdin=lines)
        tree = _git(repo, "write-tree", env=index)
        return _git(repo, "commit-tree", tree, *(["-p", parent] if parent else []), "-m", "c")

    base = commit({b"keep.txt": b"1\n"}, None)
    head = commit({b"keep.txt": b"1\n", b"docs/\xff.md": b"raw\n", b"docs/\\xff.md": b"literal\n"}, base)
    changed = DeterministicVerifier.__new__(DeterministicVerifier).changed_files(repo, base, head)
    assert len(changed) == len(set(changed)) == 2  # backslashreplace folded both into ``docs/\\xff.md``
    assert "docs/\\xff.md" in changed and b"docs/\xff.md".decode("utf-8", "surrogateescape") in changed


# --- R5. a gate lives exactly as long as its attempt's SELF_TEST, and a restart re-checks it ----------------------------------
def _leave_self_test(ctx: Any, target: str = "BLOCKED", reason: str = "recovery:remote_run_unconfirmed") -> None:
    """Move the task out of SELF_TEST without the gate deciding, as start-up recovery does when a remote worker (T3
    thread) is not confirmed stopped."""

    from orchidctl.loop import _evidence_of

    ctx.store.transition_task(TASK, target, evidence=_evidence_of(ctx.store, TASK), actor="recovery", reason=reason)


def test_a_gate_left_unanswered_when_its_attempt_left_self_test_is_closed_with_it(rig: Rig) -> None:
    policy(rig)  # the owner decides
    worker(rig, {LIB: "X = 1\n"}, amendment={"paths": [LIB], "reason": "needed"})
    submit(rig)
    loop(rig).tick()
    old_gate = gate_of(rig.ctx)
    _leave_self_test(rig.ctx)
    (row,) = amendment_rows(rig.ctx)
    # closed in the same transaction that moved the task: no gate outlives the attempt it was asked for
    assert row["status"] == "denied" and row["decided_by"] == "policy" and row["decision_rule"] == "void:task_blocked"
    assert [e["payload"]["amendment_id"] for e in events(rig.ctx, "scope_amendment_denied")] == [row["id"]]
    assert rig.ctx.store.awaiting_owner_amendment(TASK) is False
    # the owner retries; the next attempt edits the same file and opens a gate of its own
    assert service.retry(rig.ctx, TASK, idempotency_key="r-1")["accepted"]
    loop(rig).tick()
    assert state(rig.ctx)["state"] == "SELF_TEST" and len(amendment_rows(rig.ctx)) == 2
    # the earlier attempt's gate cannot be answered any more, so it can never widen the scope of this attempt
    late = decision(rig.ctx, old_gate, "approve", key="old")
    assert late["accepted"] is False and "already denied" in late["reason"]
    loop(rig).tick()
    assert rig.ctx.store.approved_amendment_paths(TASK) == [] and events(rig.ctx, "scope_amendment_approved") == []


def test_a_later_attempt_is_not_mistaken_for_one_waiting_on_an_earlier_gate(rig: Rig) -> None:
    policy(rig)
    worker(rig, {LIB: "X = 1\n"}, amendment={"paths": [LIB], "reason": "needed"})
    submit(rig)
    loop(rig).tick()
    _leave_self_test(rig.ctx)
    assert service.retry(rig.ctx, TASK, idempotency_key="r-1")["accepted"]
    worker(rig, {})  # the next attempt edits only what it owns: nothing to amend
    base = rig.options
    rig.options = lambda ctx, project_id: {**base(ctx, project_id), "crash_after_state": "SELF_TEST"}
    loop(rig).tick()  # the process dies right after the next attempt reached SELF_TEST
    assert state(rig.ctx)["state"] == "SELF_TEST"
    rig.options = base
    fresh = service.open_context(rig.root)
    runner = loop(rig, fresh)
    _resume_after_crash(runner)
    assert runner.tick() == 1 and state(fresh)["state"] == "DONE"


def test_no_gate_is_opened_for_a_task_that_left_self_test_while_the_gate_was_deciding(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    import supervisor.supervisor as module

    policy(rig)
    worker(rig, {LIB: "X = 1\n"}, amendment={"paths": [LIB], "reason": "needed"})
    submit(rig)
    real = module.decide_scope_amendment

    def stopped_meanwhile(*args: Any, **kwargs: Any) -> Any:
        verdict = real(*args, **kwargs)
        if state(rig.ctx)["state"] == "SELF_TEST":  # stop_all from another thread lands while the gate decides
            _leave_self_test(rig.ctx, target="CANCELLED", reason="operator_stop_all")
        return verdict

    monkeypatch.setattr(module, "decide_scope_amendment", stopped_meanwhile)
    loop(rig).tick()
    monkeypatch.undo()
    assert state(rig.ctx)["state"] == "CANCELLED"
    assert amendment_rows(rig.ctx) == []  # nothing recorded for a task that is no longer at the gate
    assert events(rig.ctx, "approval_required", "scope_amendment_requested") == []


def test_recovery_closes_a_waiting_gate_whose_candidate_moved_while_orchid_was_down(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    loop(rig).tick()
    gate = gate_of(rig.ctx)
    _git(_worktree_of(rig.ctx), "commit", "-q", "--allow-empty", "-m", "moved while the supervisor was down")
    fresh = service.open_context(rig.root)
    service.recover(fresh)  # what `serve --loop` runs at start-up
    (row,) = amendment_rows(fresh)
    assert row["status"] == "denied" and row["decided_by"] == "policy" and row["decision_rule"] == "void:candidate_drift"
    runner = loop(rig, fresh)
    assert runner.tick() == 1  # not stranded as "waiting for the owner" on a commit that no longer exists
    task = state(fresh)
    assert task["state"] == "BLOCKED" and "scope_amendment_denied" in task["state_reason"]
    assert decision(fresh, gate, "approve", key="late")["accepted"] is False
    assert fresh.store.approved_amendment_paths(TASK) == [] and integrated(rig) == set()


def test_recovery_never_applies_a_queued_approval_itself(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    loop(rig).tick()
    gate = gate_of(rig.ctx)
    assert decision(rig.ctx, gate, "approve", key="q-1")["status"] == "pending"
    fresh = service.open_context(rig.root)
    service.recover(fresh)
    (row,) = amendment_rows(fresh)
    assert row["status"] == "pending" and row["owner_decision"] == "approve"  # the supervisor applies it, with its checks
    assert loop(rig, fresh).tick() == 1 and state(fresh)["state"] == "DONE"
    assert [e["payload"]["amendment_id"] for e in events(fresh, "scope_amendment_approved")] == [row["id"]]


# --- R4. review round 4 --------------------------------------------------------------------------------------------------
def _policy_changes_after_the_first_decision(rig: Rig, monkeypatch: pytest.MonkeyPatch, change: Any) -> list[str]:
    """The gate decides under the old policy; ``change`` lands before its write transaction records the decision."""

    import supervisor.supervisor as module

    real = module.decide_scope_amendment
    outcomes: list[str] = []

    def tightened_meanwhile(*args: Any, **kwargs: Any) -> Any:
        verdict = real(*args, **kwargs)
        outcomes.append(verdict.outcome)
        if len(outcomes) == 1:
            change()
        return verdict

    monkeypatch.setattr(module, "decide_scope_amendment", tightened_meanwhile)
    return outcomes


def test_an_auto_approval_is_re_decided_when_the_policy_tightens_before_it_is_recorded(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    outcomes = _policy_changes_after_the_first_decision(
        rig, monkeypatch, lambda: policy(rig, auto_approve=["@docs"], never=["docs/*"]))
    loop(rig).tick()
    monkeypatch.undo()
    assert outcomes[0] == "approved"  # the old policy would have approved it
    (row,) = amendment_rows(rig.ctx)
    assert row["status"] == "denied" and row["decided_by"] == "policy" and row["decision_rule"] == "never:docs/*"
    assert rig.ctx.store.approved_amendment_paths(TASK) == [] and events(rig.ctx, "scope_amendment_approved") == []
    task = state(rig.ctx)
    assert task["state"] == "BLOCKED" and "scope_amendment_denied" in task["state_reason"] and integrated(rig) == set()


def test_an_auto_approval_is_not_recorded_when_the_feature_is_switched_off_before_it_is(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = shlex.join(rig.fixture.ticket["required_tests"][0]["command"])
    policy(rig, auto_approve=["@docs"])
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    _policy_changes_after_the_first_decision(rig, monkeypatch, lambda: service.policy_set(rig.ctx, PROJECT, {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "test_commands": [command],
        "max_runtime_seconds": 1800}))
    loop(rig).tick()
    monkeypatch.undo()
    (row,) = amendment_rows(rig.ctx)
    assert row["status"] == "denied" and row["decision_rule"] == "void:scope_amendment_disabled"
    assert rig.ctx.store.approved_amendment_paths(TASK) == [] and state(rig.ctx)["state"] != "DONE"


def test_a_tightened_policy_sends_an_auto_approval_to_the_owner_instead(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy(rig, auto_approve=["@docs"])
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    _policy_changes_after_the_first_decision(rig, monkeypatch, lambda: policy(rig))  # no auto_approve any more
    loop(rig).tick()
    monkeypatch.undo()
    (row,) = amendment_rows(rig.ctx)
    assert row["status"] == "pending" and row["decided_by"] is None
    assert state(rig.ctx)["state"] == "SELF_TEST" and gate_of(rig.ctx) == f"scope_amendment:{row['id']}"
    assert rig.ctx.store.approved_amendment_paths(TASK) == []


def test_recovery_reports_a_closed_gate_as_a_change(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    loop(rig).tick()
    _git(_worktree_of(rig.ctx), "commit", "-q", "--allow-empty", "-m", "moved while the supervisor was down")
    report = service.recover(service.open_context(rig.root))
    assert [item["action"] for item in report["tasks"]] == ["scope_amendment_closed"]
    assert report["changed"] is True


def test_replaying_a_rejection_overtaken_by_the_supervisor_reports_the_real_outcome(rig: Rig) -> None:
    policy(rig)
    worker(rig, {DOCS: "notes\n"}, amendment={"paths": [DOCS], "reason": "needed"})
    submit(rig)
    loop(rig).tick()
    gate = gate_of(rig.ctx)
    assert decision(rig.ctx, gate, "reject", key="r-1")["status"] == "pending"
    _git(_worktree_of(rig.ctx), "commit", "-q", "--allow-empty", "-m", "moved while the supervisor was down")
    fresh = service.open_context(rig.root)
    service.recover(fresh)  # recovery closes the gate before the supervisor applies the owner's rejection
    (row,) = amendment_rows(fresh)
    assert row["status"] == "denied" and row["decided_by"] == "policy"
    replay = decision(fresh, gate, "reject", key="r-1")
    assert replay["accepted"] is False and replay["status"] == "refused"
    assert "by the owner" not in replay["reason"] and "void:candidate_drift" in replay["reason"]
