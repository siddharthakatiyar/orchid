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


def worker(rig: Rig, writes: dict[str, str], amendment: dict[str, Any] | None = None) -> None:
    """The mock worker also edits ``writes`` (outside the fixture's owned_files) and may report a scope_amendment."""

    plan = copy.deepcopy(rig.fixture.worker_plan)
    plan["writes"].update(writes)
    for command in plan["commands"]:
        if command["command"][:2] == ["git", "add"]:
            command["command"] += list(writes)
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

    receipt = decision(rig.ctx, gate, "approve", reason="fine by me")
    assert receipt["accepted"] and receipt["status"] == "pending" and receipt["state"] == "SELF_TEST"
    assert rig.ctx.store.approved_amendment_paths(TASK) == []  # intake only: the API did not widen anything
    assert runner.tick() == 1
    assert state(rig.ctx)["state"] == "DONE" and LIB in integrated(rig)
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
    assert loop(rig, survivor).tick() == 1 and state(survivor)["state"] == "DONE"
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
    assert loop(rig, survivor).tick() == 1 and state(survivor)["state"] == "BLOCKED"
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
