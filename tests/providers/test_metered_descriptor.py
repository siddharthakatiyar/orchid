from __future__ import annotations

import json
import math
from types import SimpleNamespace

import pytest

from contracts import ContractValidationError
from orchidctl.t3_engine import ENGINE_ALIAS, T3Engine, T3EngineError, T3RoleTarget, provider_alias
from policy import PolicyStore, gate
from providers.t3_client import Secret
from providers.t3_config import T3InstanceDescriptor, T3RoleBinding, load_t3_config, parse_t3_config
from state import StateStore
from tests.providers.t3_fake import TOKEN


def base_doc(instances=None, roles=None):
    return {
        "t3": {
            "url": "ws://127.0.0.1:3773/ws",
            "project_id": "t3-proj",
            "instances": instances
            if instances is not None
            else [
                {
                    "instance_id": "claudeAgent",
                    "provider_family": "anthropic",
                    "models": ["claude-sonnet-5-5"],
                    "billing_mode": "api",
                    "estimated_usd": 1.5,
                    "allow_estimated_spend": True,
                },
                {
                    "instance_id": "codex",
                    "provider_family": "openai",
                    "models": ["gpt-5-codex"],
                },
            ],
            "roles": roles
            if roles is not None
            else {
                "implementation": {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"},
                "review": {"instance_id": "codex", "model": "gpt-5-codex"},
            },
        }
    }


def policy_doc(**overrides):
    doc = {
        "allowed_engines": [ENGINE_ALIAS],
        "allowed_providers": [provider_alias("claudeAgent"), provider_alias("codex")],
        "max_runtime_seconds": 3600,
        "budget": {"max_usd_per_task": 2.0, "max_usd_per_day": 10.0},
        "human_grant_required": ["deploy", "escalation", "merge"],
    }
    doc.update(overrides)
    return doc


def test_subscription_defaults_are_preserved():
    descriptor = T3InstanceDescriptor("codex", "openai", ("gpt-5-codex",))
    assert descriptor.billing_mode == "subscription"
    assert descriptor.estimated_usd is None
    assert descriptor.allow_estimated_spend is False
    assert "estimated_usd" not in descriptor.to_dict()
    assert "allow_estimated_spend" not in descriptor.to_dict()

    cfg = parse_t3_config(
        base_doc(
            instances=[
                {"instance_id": "claudeAgent", "provider_family": "anthropic", "models": ["claude-sonnet-5-5"]},
                {
                    "instance_id": "codex",
                    "provider_family": "openai",
                    "models": ["gpt-5-codex"],
                    "billing_mode": "subscription",
                    "estimated_usd": None,
                    "allow_estimated_spend": False,
                },
            ]
        )
    )
    for item in cfg.instances:
        assert item.billing_mode == "subscription"
        assert item.estimated_usd is None
        assert item.allow_estimated_spend is False


def test_valid_api_descriptor_parses_and_normalizes_estimate(tmp_path):
    descriptor = T3InstanceDescriptor(
        "claudeAgent",
        "anthropic",
        ("claude-sonnet-5-5",),
        billing_mode="api",
        estimated_usd=2,
        allow_estimated_spend=True,
    )
    assert descriptor.billing_mode == "api"
    assert descriptor.estimated_usd == 2.0
    assert type(descriptor.estimated_usd) is float
    assert descriptor.allow_estimated_spend is True
    assert descriptor.to_dict()["estimated_usd"] == 2.0
    assert descriptor.to_dict()["allow_estimated_spend"] is True

    cfg = parse_t3_config(base_doc())
    api = cfg.descriptor("claudeAgent")
    assert api is not None
    assert api.billing_mode == "api"
    assert api.estimated_usd == 1.5
    assert api.allow_estimated_spend is True

    config_path = tmp_path / "t3.json"
    config_path.write_text(json.dumps(base_doc()), encoding="utf-8")
    loaded = load_t3_config(config_path)
    assert loaded.descriptor("claudeAgent") == api


@pytest.mark.parametrize(
    "extra",
    [
        {"billing_mode": "api"},
        {"billing_mode": "api", "allow_estimated_spend": False},
        {"billing_mode": "api", "allow_estimated_spend": True},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": None},
        {"billing_mode": "api", "estimated_usd": 1.0},
        {"billing_mode": "api", "allow_estimated_spend": False, "estimated_usd": 1.0},
        {"billing_mode": "api", "allow_estimated_spend": 1, "estimated_usd": 1.0},
        {"billing_mode": "api", "allow_estimated_spend": "true", "estimated_usd": 1.0},
        {"billing_mode": "api", "allow_estimated_spend": None, "estimated_usd": 1.0},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": 0},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": 0.0},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": -0.5},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": math.nan},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": math.inf},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": -math.inf},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": True},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": False},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": "1.5"},
        {"billing_mode": "api", "allow_estimated_spend": True, "estimated_usd": 10**400},
    ],
)
def test_api_billing_requires_explicit_true_and_finite_positive_estimate(extra):
    with pytest.raises(ContractValidationError):
        T3InstanceDescriptor("claudeAgent", "anthropic", ("claude-sonnet-5-5",), **extra)
    doc = base_doc(
        instances=[
            {"instance_id": "claudeAgent", "provider_family": "anthropic", "models": ["claude-sonnet-5-5"], **extra},
            {"instance_id": "codex", "provider_family": "openai", "models": ["gpt-5-codex"]},
        ]
    )
    with pytest.raises(ContractValidationError):
        parse_t3_config(doc)


@pytest.mark.parametrize(
    "extra",
    [
        {"allow_estimated_spend": True},
        {"estimated_usd": 1.0},
        {"allow_estimated_spend": True, "estimated_usd": 1.0},
        {"billing_mode": "subscription", "allow_estimated_spend": True},
        {"billing_mode": "subscription", "estimated_usd": 1.0},
        {"billing_mode": "subscription", "allow_estimated_spend": True, "estimated_usd": 1.0},
        {"billing_mode": "subscription", "estimated_usd": 0.0},
        {"billing_mode": "subscription", "allow_estimated_spend": "false"},
        {"billing_mode": "metered", "allow_estimated_spend": True, "estimated_usd": 1.0},
        {"billing_mode": "API", "allow_estimated_spend": True, "estimated_usd": 1.0},
        {"billing_mode": " api ", "allow_estimated_spend": True, "estimated_usd": 1.0},
        {"billing_mode": "offline"},
        {"billing_mode": ""},
        {"billing_mode": None},
        {"billing_mode": 1},
        {"billing_mode": True},
    ],
)
def test_ambiguous_or_invalid_billing_is_rejected(extra):
    with pytest.raises(ContractValidationError):
        T3InstanceDescriptor("claudeAgent", "anthropic", ("claude-sonnet-5-5",), **extra)
    doc = base_doc(
        instances=[
            {"instance_id": "claudeAgent", "provider_family": "anthropic", "models": ["claude-sonnet-5-5"], **extra},
            {"instance_id": "codex", "provider_family": "openai", "models": ["gpt-5-codex"]},
        ]
    )
    with pytest.raises(ContractValidationError):
        parse_t3_config(doc)


def test_unknown_instance_keys_are_rejected():
    doc = base_doc()
    doc["t3"]["instances"][0]["estimated_cost_usd"] = 1.0
    with pytest.raises(ContractValidationError, match="unknown t3 instance keys"):
        parse_t3_config(doc)


def test_engine_target_exposes_estimated_usd_and_allow_estimated_spend(tmp_path):
    engine = T3Engine(parse_t3_config(base_doc()), Secret(TOKEN))
    api_target = engine._target(engine.implementation)
    sub_target = engine._target(engine.review)

    assert api_target.billing_mode == "api"
    assert api_target.estimated_usd == 1.5
    assert api_target.allow_estimated_spend is True

    assert sub_target.billing_mode == "subscription"
    assert sub_target.estimated_usd is None
    assert sub_target.allow_estimated_spend is False

    ctx = SimpleNamespace(root=tmp_path / "home", store=StateStore(tmp_path / "state.db"))
    options = engine.options_for(ctx, "acme")
    adapter = options["gateway"]._registry.get(provider_alias("claudeAgent"))
    assert adapter.selected_target == api_target
    assert adapter.selected_target.estimated_usd == 1.5
    assert adapter.selected_target.allow_estimated_spend is True


def test_provider_call_request_and_standing_policy_enforce_metered_rules(tmp_path):
    store = StateStore(tmp_path / "state.db")
    engine = T3Engine(parse_t3_config(base_doc()), Secret(TOKEN))
    api_target = engine._target(engine.implementation)
    sub_target = engine._target(engine.review)

    api_call = gate.provider_call_request(api_target)
    assert api_call.billing_mode == "api"
    assert api_call.estimated_usd == 1.5

    sub_call = gate.provider_call_request(sub_target)
    assert sub_call.billing_mode == "subscription"
    assert sub_call.estimated_usd is None

    assert gate.authorize(store, "acme", api_call, per_call_grant=False).source == gate.NO_POLICY

    PolicyStore(store).set(
        "acme",
        policy_doc(human_grant_required=["deploy", "escalation", "merge", "paid_api_spend"]),
        actor="owner",
        reason="default grant requirement",
    )
    denied_grant = gate.authorize(store, "acme", api_call, per_call_grant=False)
    assert denied_grant.source == gate.BLOCKED
    assert denied_grant.decision is not None
    assert denied_grant.decision.reasons == ("paid_api_spend_needs_grant",)

    PolicyStore(store).set("acme", policy_doc(budget={}), actor="owner", reason="no budget")
    denied_unestablished = gate.authorize(store, "acme", api_call, per_call_grant=False)
    assert denied_unestablished.source == gate.BLOCKED
    assert denied_unestablished.decision is not None
    assert denied_unestablished.decision.reasons == ("budget_not_established",)

    PolicyStore(store).set(
        "acme",
        policy_doc(budget={"max_usd_per_task": 1.0, "max_usd_per_day": 10.0}),
        actor="owner",
        reason="below estimate",
    )
    denied_exceeded = gate.authorize(store, "acme", api_call, per_call_grant=False)
    assert denied_exceeded.source == gate.BLOCKED
    assert denied_exceeded.decision is not None
    assert denied_exceeded.decision.reasons == ("budget_exceeded",)

    PolicyStore(store).set("acme", policy_doc(), actor="owner", reason="approved estimate")
    allowed = gate.authorize(store, "acme", api_call, per_call_grant=False)
    assert allowed.source == gate.STANDING_POLICY
    assert allowed.permitted is True


@pytest.mark.parametrize(
    "target",
    [
        T3RoleTarget("t3-claudeAgent", ENGINE_ALIAS, "anthropic", "claude-sonnet-5-5", 60.0, "api", 1.0, False),
        SimpleNamespace(
            provider_alias="t3-claudeAgent",
            engine_alias=ENGINE_ALIAS,
            billing_mode="api",
            timeout_seconds=60.0,
            estimated_usd=1.0,
            allow_estimated_spend=1,
        ),
        SimpleNamespace(
            provider_alias="t3-claudeAgent",
            engine_alias=ENGINE_ALIAS,
            billing_mode="api",
            timeout_seconds=60.0,
            estimated_usd=math.nan,
            allow_estimated_spend=True,
        ),
        SimpleNamespace(
            provider_alias="t3-claudeAgent",
            engine_alias=ENGINE_ALIAS,
            billing_mode="api",
            timeout_seconds=60.0,
            estimated_usd=math.inf,
            allow_estimated_spend=True,
        ),
        SimpleNamespace(
            provider_alias="t3-claudeAgent",
            engine_alias=ENGINE_ALIAS,
            billing_mode="api",
            timeout_seconds=60.0,
            estimated_usd=0.0,
            allow_estimated_spend=True,
        ),
        SimpleNamespace(
            provider_alias="t3-claudeAgent",
            engine_alias=ENGINE_ALIAS,
            billing_mode="api",
            timeout_seconds=60.0,
            estimated_usd=-1.0,
            allow_estimated_spend=True,
        ),
        SimpleNamespace(
            provider_alias="t3-claudeAgent",
            engine_alias=ENGINE_ALIAS,
            billing_mode="api",
            timeout_seconds=60.0,
            estimated_usd=True,
            allow_estimated_spend=True,
        ),
        SimpleNamespace(
            provider_alias="t3-claudeAgent",
            engine_alias=ENGINE_ALIAS,
            billing_mode="api",
            timeout_seconds=60.0,
            estimated_usd=10**400,
            allow_estimated_spend=True,
        ),
        SimpleNamespace(
            provider_alias="t3-claudeAgent",
            engine_alias=ENGINE_ALIAS,
            billing_mode="api",
            timeout_seconds=60.0,
        ),
    ],
)
def test_provider_call_request_fails_closed_for_unapproved_or_invalid_target_estimates(tmp_path, target):
    call = gate.provider_call_request(target)
    assert call.estimated_usd is None
    store = StateStore(tmp_path / "state.db")
    PolicyStore(store).set("acme", policy_doc(), actor="owner", reason="approved budget")
    result = gate.authorize(store, "acme", call, per_call_grant=False)
    assert result.source == gate.BLOCKED
    assert result.decision is not None
    assert result.decision.reasons == ("budget_not_established",)


def test_dispatch_guard_and_selectors_use_estimated_usd_without_bypass(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.create_project("acme", str(tmp_path / "repo"), "main")
    store.create_task("T-1", "acme", "Metered worker", "a" * 40, contract={"task_id": "T-1"})
    ctx = SimpleNamespace(root=tmp_path / "home", store=store)
    doc = base_doc(
        roles={
            "implementation": {
                "candidates": [
                    {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"},
                    {"instance_id": "codex", "model": "gpt-5-codex"},
                ]
            },
            "review": {"candidates": [{"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"}]},
        }
    )
    engine = T3Engine(parse_t3_config(doc), Secret(TOKEN))
    options = engine.options_for(ctx, "acme")
    guard = engine._dispatch_guard(ctx, "acme", engine.implementation)
    request = SimpleNamespace(invocation_id="inv-1", worker=SimpleNamespace(task_id="T-1", role="implement"))

    assert guard(request) == "no_policy"

    PolicyStore(store).set(
        "acme",
        policy_doc(budget={"max_usd_per_task": 1.0, "max_usd_per_day": 10.0}),
        actor="owner",
        reason="too small",
    )
    request2 = SimpleNamespace(invocation_id="inv-2", worker=SimpleNamespace(task_id="T-1", role="implement"))
    assert guard(request2) == "budget_exceeded"
    artifacts = [a for a in store.list_artifacts("T-1") if a["kind"] == "policy_authorization"]
    assert artifacts[-1]["payload"]["subject"]["estimated_usd"] == 1.5

    impl_selector = options["implementation_selector"]
    rev_selector = options["review_selector"]
    api_impl = engine.implementer_candidates()[0]
    api_rev = engine.reviewer_candidates()[0]
    assert impl_selector.refusal(api_impl, {"task_id": "T-1"}) == "policy_refused:budget_exceeded"
    assert rev_selector.refusal(api_rev) == "policy_refused:budget_exceeded"

    PolicyStore(store).set("acme", policy_doc(), actor="owner", reason="approved")
    from orchidctl.service import budget_guard_for

    assert guard(request2) == "metered_reservation_missing"
    assert budget_guard_for(ctx, "acme").reserve(
        store.get_task("T-1"), "implement", request2.invocation_id, billing_mode="api", approved_estimate=1.5
    ) is None
    assert guard(request2) is None
    assert impl_selector.refusal(api_impl, {"task_id": "T-1"}) is None
    assert rev_selector.refusal(api_rev) is None


def test_api_planner_stays_disabled(tmp_path):
    doc = base_doc(
        roles={
            "implementation": {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"},
            "review": {"instance_id": "codex", "model": "gpt-5-codex"},
            "plan": {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"},
        }
    )
    with pytest.raises(ContractValidationError, match="plan role supports subscription billing only"):
        parse_t3_config(doc)

    sub_plan_doc = base_doc(
        roles={
            "implementation": {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"},
            "review": {"instance_id": "codex", "model": "gpt-5-codex"},
            "plan": {"instance_id": "codex", "model": "gpt-5-codex"},
        }
    )
    engine = T3Engine(parse_t3_config(sub_plan_doc), Secret(TOKEN))
    ctx = SimpleNamespace(root=tmp_path / "home", store=StateStore(tmp_path / "state.db"))
    assert engine.planner_for(ctx, "acme") is not None

    engine.plan = T3RoleBinding("plan", "claudeAgent", "claude-sonnet-5-5")
    assert engine.planner_for(ctx, "acme") is None

    fake_cfg = SimpleNamespace(
        role=lambda name: T3RoleBinding(name, "claudeAgent", "claude-sonnet-5-5")
        if name in ("implementation", "plan")
        else None,
        review_declared=True,
        require_server_config=True,
        implementation_candidates=(),
        reviewer_chain=lambda: (T3RoleBinding("review", "codex", "gpt-5-codex"),),
        last_resort_reviewer=lambda: None,
        descriptor=lambda instance_id: engine.config.descriptor(instance_id),
    )
    with pytest.raises(T3EngineError, match="plan role supports subscription billing only"):
        T3Engine(fake_cfg, Secret(TOKEN))
