"""The standing policy is consulted before the per-call grant; no policy leaves behaviour unchanged."""

from __future__ import annotations

import pytest

from policy import ActionRequest, PolicyStore
from policy import gate
from state import StateStore
from supervisor.demo import create_demo_fixture
from supervisor.supervisor import TruthSliceSupervisor

PROJECT = "truth-slice-demo"


def policy_for(fixture, **overrides):
    test = fixture.ticket["required_tests"][0]["command"]
    document = {
        "allowed_engines": ["mock_local"],
        "allowed_providers": ["mock_b_provider", "mock_c_provider"],
        "test_commands": [" ".join(test[:3])],  # "<python> -m unittest"
        "max_runtime_seconds": 3600,
    }
    document.update(overrides)
    return document


def authorizations(store, task="TS-0001"):
    return [a for a in store.list_artifacts(task) if a["kind"] == "policy_authorization"]


def run(fixture, document=None, *, grant=False, monkeypatch=None):
    if document is not None:
        PolicyStore(StateStore(fixture.database)).set(PROJECT, document, actor="owner", reason="test")
    supervisor = fixture.configured_supervisor(profile="mock_a")
    if grant:
        monkeypatch.setattr(TruthSliceSupervisor, "_per_call_grant_present", staticmethod(lambda *_: True))
    outcome = supervisor.run(fixture.ticket)
    return outcome, StateStore(fixture.database)


def test_without_a_policy_nothing_changes_and_no_authorization_is_recorded(tmp_path) -> None:
    fixture = create_demo_fixture(tmp_path / "fx")
    outcome, store = run(fixture)
    assert outcome.state == "DONE" and authorizations(store) == []


def test_calls_inside_the_standing_policy_proceed_without_a_grant_and_record_who_authorized_them(tmp_path) -> None:
    fixture = create_demo_fixture(tmp_path / "fx")
    outcome, store = run(fixture, policy_for(fixture))
    assert outcome.state == "DONE"
    records = authorizations(store)
    assert {r["payload"]["subject"]["kind"] for r in records} == {"provider_call", "test_command"}
    assert {r["payload"]["source"] for r in records} == {"standing_policy"}
    assert all(r["payload"]["policy_sha256"] for r in records)
    providers = {r["payload"]["subject"]["provider"] for r in records if r["payload"]["subject"]["kind"] == "provider_call"}
    assert providers == {"mock_b_provider", "mock_c_provider"}


def test_provider_outside_the_policy_blocks_before_any_provider_runs(tmp_path) -> None:
    fixture = create_demo_fixture(tmp_path / "fx")
    outcome, store = run(fixture, policy_for(fixture, allowed_providers=["mock_c_provider"]))
    task = store.get_task("TS-0001")
    assert task["state"] == "BLOCKED"
    assert task["state_reason"] == "policy_grant_required:provider_not_allowed"
    assert store.list_executions("TS-0001") == []  # nothing was invoked
    assert authorizations(store)[0]["payload"]["source"] == "grant_required"


def test_engine_and_runtime_limits_are_enforced(tmp_path) -> None:
    for overrides, reason in (({"allowed_engines": ["other"]}, "engine_not_allowed"),
                              ({"max_runtime_seconds": 1}, "runtime_exceeds_policy")):
        fixture = create_demo_fixture(tmp_path / reason)
        run(fixture, policy_for(fixture, **overrides))
        task = StateStore(fixture.database).get_task("TS-0001")
        assert task["state"] == "BLOCKED" and reason in task["state_reason"]


def test_a_per_call_grant_is_the_fallback_for_a_call_outside_the_policy(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "fx")
    outcome, store = run(fixture, policy_for(fixture, allowed_providers=["mock_c_provider"]), grant=True, monkeypatch=monkeypatch)
    sources = {r["payload"]["subject"]["kind"] + ":" + r["payload"]["source"] for r in authorizations(store)}
    assert "provider_call:per_call_grant" in sources and "provider_call:standing_policy" in sources
    assert outcome.state == "DONE"


def test_test_command_outside_the_policy_blocks_and_a_grant_does_not_cover_it(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "fx")
    outcome, store = run(fixture, policy_for(fixture, test_commands=["pytest -q"]), grant=True, monkeypatch=monkeypatch)
    task = store.get_task("TS-0001")
    assert task["state"] == "BLOCKED" and task["state_reason"] == "policy_grant_required:test_command_not_allowed"
    assert [e["role"] for e in store.list_executions("TS-0001")] == ["implement"]  # blocked at verification
    assert any(r["payload"]["subject"]["kind"] == "test_command" and r["payload"]["source"] == "grant_required"
               for r in authorizations(store))


def test_a_blocked_task_resumes_after_the_owner_widens_the_policy(tmp_path) -> None:
    fixture = create_demo_fixture(tmp_path / "fx")
    run(fixture, policy_for(fixture, allowed_providers=["mock_c_provider"]))
    store = StateStore(fixture.database)
    assert store.get_task("TS-0001")["state"] == "BLOCKED"
    PolicyStore(store).set(PROJECT, policy_for(fixture), actor="owner", reason="allow the worker provider")
    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": fixture.base_sha, "path": None}]
    store.transition_task("TS-0001", "READY", evidence=evidence, actor="operator")
    outcome = fixture.configured_supervisor(profile="mock_a").run(fixture.ticket)
    assert outcome.state == "DONE"


def test_clearing_the_policy_restores_todays_behaviour(tmp_path) -> None:
    fixture = create_demo_fixture(tmp_path / "fx")
    store = StateStore(fixture.database)
    PolicyStore(store).set(PROJECT, policy_for(fixture, allowed_providers=["nobody"]), actor="o")
    PolicyStore(store).clear(PROJECT, actor="o")
    outcome, _ = run(fixture)
    assert outcome.state == "DONE"


def test_policy_for_another_project_does_not_apply(tmp_path) -> None:
    fixture = create_demo_fixture(tmp_path / "fx")
    PolicyStore(StateStore(fixture.database)).set("other-project", policy_for(fixture, allowed_providers=["nobody"]), actor="o")
    outcome, store = run(fixture)
    assert outcome.state == "DONE" and authorizations(store) == []


# --- the gate itself --------------------------------------------------------------------------


def test_gate_outcomes(tmp_path) -> None:
    store = StateStore(tmp_path / "s.db")
    request = ActionRequest("provider_call", engine="e", provider="p")
    assert gate.authorize(store, "x", request).source == gate.NO_POLICY
    PolicyStore(store).set("x", {"allowed_engines": ["e"], "allowed_providers": ["p"], "max_runtime_seconds": 5}, actor="o")
    assert gate.authorize(store, "x", request).source == gate.STANDING_POLICY
    outside = ActionRequest("provider_call", engine="e", provider="q")
    denied = gate.authorize(store, "x", outside)
    assert denied.source == gate.BLOCKED and not denied.permitted and denied.decision.reasons == ("provider_not_allowed",)
    assert gate.authorize(store, "x", outside, per_call_grant=True).source == gate.PER_CALL_GRANT
    assert gate.authorize(store, "y", outside).permitted  # other projects: no policy, deferred


def test_escalation_is_pre_authorized_only_when_the_owner_says_so(tmp_path) -> None:
    store = StateStore(tmp_path / "s.db")
    assert gate.allows_escalation(store, "x") is False
    base = {"allowed_engines": ["e"], "max_runtime_seconds": 5}
    PolicyStore(store).set("x", base, actor="o")
    assert gate.allows_escalation(store, "x") is False  # default keeps escalation behind a grant
    PolicyStore(store).set("x", {**base, "human_grant_required": ["merge", "deploy", "paid_api_spend"]}, actor="o")
    assert gate.allows_escalation(store, "x") is True


def test_a_restricted_trial_or_operator_authorization_counts_as_the_per_call_grant() -> None:
    present = TruthSliceSupervisor._per_call_grant_present
    assert present(None, None) is False
    assert present(object(), None) is False

    class Trial:
        authorization = object()

    assert present(Trial(), None) is True
    assert present(None, {"details": {}}) is True
