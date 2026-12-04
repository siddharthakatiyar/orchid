from __future__ import annotations

import pytest

from policy import ActionRequest, PolicyError, evaluate, normalize_policy, parse_policy, policy_sha256


def doc(**overrides):
    base = {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"],
        "allowed_commands": ["git status", "ruff check"], "test_commands": ["pytest -q"],
        "network": {"mode": "allowlist", "allowlist": ["github.com"]},
        "max_runtime_seconds": 1800, "budget": {"max_usd_per_task": 5, "max_usd_per_day": 20},
    }
    base.update(overrides)
    return base


def decide(request: ActionRequest, **overrides):
    return evaluate(parse_policy(doc(**overrides)), request)


def test_valid_policy_round_trips_to_a_canonical_document_with_a_stable_hash() -> None:
    first = normalize_policy(doc())
    assert normalize_policy(first) == first
    assert policy_sha256(first) == policy_sha256(normalize_policy(doc(allowed_engines=["codex_cli", "codex_cli"])))
    assert first["human_grant_required"] == ["deploy", "escalation", "merge", "paid_api_spend"]
    assert first["policy_version"] == 1


def test_everything_defaults_to_nothing_allowed() -> None:
    policy = parse_policy({"max_runtime_seconds": 60})
    assert policy.allowed_engines == () and policy.test_commands == () and policy.network.mode == "none"
    assert policy.budget.max_usd_per_task == 0
    for request in (ActionRequest("provider_call", engine="e", provider="p"),
                    ActionRequest("test_command", command=("pytest",)),
                    ActionRequest("command", command=("ls",)),
                    ActionRequest("provider_call", network_hosts=("github.com",))):
        assert not evaluate(policy, request).allowed


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"max_runtime_seconds": None}, "max_runtime_seconds is required"),
        ({"max_runtime_seconds": 0}, "positive integer"),
        ({"max_runtime_seconds": True}, "positive integer"),
        ({"surprise": 1}, "unknown field 'surprise'"),
        ({"allowed_engines": "codex"}, "list of non-empty strings"),
        ({"allowed_engines": ["bad name!"]}, "not a valid name"),
        ({"allowed_commands": ["make test; rm -rf /"]}, "shell syntax"),
        ({"allowed_commands": ["echo $(id)"]}, "shell syntax"),
        ({"test_commands": ["pytest 'unterminated"]}, "cannot be split"),
        ({"network": {"mode": "open"}}, "network.mode must be one of"),
        ({"network": {"mode": "allowlist"}}, "non-empty network.allowlist"),
        ({"network": {"mode": "none", "allowlist": ["github.com"]}}, "only meaningful"),
        ({"budget": {"max_usd_per_task": -1}}, "must be a number >= 0"),
        ({"budget": {"max_usd_per_task": 50, "max_usd_per_day": 20}}, "cannot exceed"),
        ({"human_grant_required": ["teleport"]}, "unknown action 'teleport'"),
        ({"policy_version": 2}, "policy_version must be 1"),
    ],
)
def test_invalid_policies_are_rejected_with_every_reason(overrides, fragment) -> None:
    with pytest.raises(PolicyError) as caught:
        parse_policy(doc(**overrides))
    assert any(fragment in error for error in caught.value.errors), caught.value.errors


def test_all_problems_are_listed_together() -> None:
    with pytest.raises(PolicyError) as caught:
        parse_policy({"allowed_engines": 3, "network": {"mode": "x"}, "extra": 1})
    assert len(caught.value.errors) >= 4


def test_non_object_is_rejected() -> None:
    with pytest.raises(PolicyError):
        parse_policy(["not", "an", "object"])


def test_in_policy_provider_call_is_allowed() -> None:
    request = ActionRequest("provider_call", engine="codex_cli", provider="openai_primary", billing_mode="subscription",
                            runtime_seconds=900)
    assert decide(request).allowed


@pytest.mark.parametrize(
    ("request_kwargs", "reason"),
    [
        ({"engine": "claude_code"}, "engine_not_allowed"),
        ({"provider": "deepseek_primary"}, "provider_not_allowed"),
        ({"runtime_seconds": 1801}, "runtime_exceeds_policy"),
        ({"network_hosts": ("evil.example",)}, "network_not_allowed"),
        ({"escalation": True}, "escalation_needs_grant"),
        ({"actions": ("deploy",)}, "deploy_needs_grant"),
        ({"actions": ("unheard_of",)}, "unheard_of_needs_grant"),
    ],
)
def test_outside_policy_needs_a_grant_and_says_why(request_kwargs, reason) -> None:
    decision = decide(ActionRequest("provider_call", **request_kwargs))
    assert not decision.allowed and reason in decision.reasons and decision.outcome == "needs_grant"


def test_network_allowlist_subset_and_unrestricted() -> None:
    assert decide(ActionRequest("command", network_hosts=("github.com",))).allowed
    assert not decide(ActionRequest("command", network_hosts=("github.com", "pypi.org"))).allowed
    assert decide(ActionRequest("command", network_hosts=("anything.example",)), network={"mode": "unrestricted"}).allowed
    assert not decide(ActionRequest("command", network_hosts=("github.com",)), network={"mode": "none"}).allowed


def test_commands_match_by_argv_prefix_never_by_substring() -> None:
    assert decide(ActionRequest("command", command=("git", "status", "--short"))).allowed
    assert decide(ActionRequest("command", command=("pytest", "-q", "tests/x.py"))).allowed  # tests are commands too
    assert not decide(ActionRequest("command", command=("git", "push"))).allowed
    assert not decide(ActionRequest("command", command=("git",))).allowed
    assert not decide(ActionRequest("command", command=("sh", "-c", "git status"))).allowed
    assert not decide(ActionRequest("command", command=("pytestx", "-q"))).allowed


def test_test_commands_are_only_the_test_list() -> None:
    assert decide(ActionRequest("test_command", command=("pytest", "-q", "tests"))).allowed
    denied = decide(ActionRequest("test_command", command=("git", "status")))
    assert not denied.allowed and denied.reasons == ("test_command_not_allowed",)


def test_paid_spend_needs_a_grant_by_default() -> None:
    decision = decide(ActionRequest("provider_call", billing_mode="api", estimated_usd=0.01))
    assert decision.reasons == ("paid_api_spend_needs_grant",)


def test_paid_spend_inside_budget_when_the_owner_removed_the_grant_requirement() -> None:
    owner = {"human_grant_required": ["deploy", "merge", "escalation"]}
    assert decide(ActionRequest("provider_call", billing_mode="api", estimated_usd=4.0), **owner).allowed
    assert decide(ActionRequest("provider_call", billing_mode="api", estimated_usd=6.0), **owner).reasons == ("budget_exceeded",)
    assert decide(ActionRequest("provider_call", billing_mode="api"), **owner).reasons == ("budget_not_established",)
    assert decide(ActionRequest("provider_call", billing_mode="api", estimated_usd=1), budget={}, **owner).reasons == (
        "budget_not_established",)


def test_subscription_calls_do_not_spend() -> None:
    assert decide(ActionRequest("provider_call", billing_mode="subscription")).allowed


def test_owner_can_pre_authorize_escalation_and_still_keep_merge_gated() -> None:
    owner = {"human_grant_required": ["merge"]}
    assert decide(ActionRequest("provider_call", escalation=True), **owner).allowed
    assert decide(ActionRequest("provider_call", actions=("merge",)), **owner).reasons == ("merge_needs_grant",)
