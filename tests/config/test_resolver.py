import json
from dataclasses import replace
from pathlib import Path

import pytest

from config import (
    AdapterCapabilityView,
    AvailabilityRecord,
    AvailabilityStatus,
    AvailabilityView,
    ContributorIdentity,
    ExecutionRoutingRequest,
    LifecycleRole,
    PriorFailure,
    RetryContext,
    RouteExhaustedDecision,
    RoutingReasonCode,
    SelectedExecutionTarget,
    build_ready_availability_view,
    load_configuration,
    resolve_execution_target,
    to_primitive,
)
from config.schema import (
    BillingConfig,
    BillingMode,
    CandidateActivation,
    CandidateEvaluationOutcome,
    Capability,
    ExhaustedBehavior,
    FallbackCondition,
    LogicalRole,
    ProjectPolicy,
    RetryableFailureKind,
    TaskRisk,
)


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "config" / "control-plane.yaml"
MOCK_ADAPTERS = AdapterCapabilityView(frozenset({"deterministic_mock_v1"}))
ROLE = LogicalRole.IMPLEMENTATION_WORKER


def _config(profile="mock_a"):
    return load_configuration(
        BASE, profile_name=profile, environment={}, runtime_override_path=None
    ).config


def _request(
    role=ROLE,
    *,
    project_id="truth-slice-demo",
    risk=TaskRisk.ORDINARY,
    capabilities=frozenset(),
    contributors=(),
    failures=(),
    escalation=False,
    counts=None,
    switches=0,
    total=0,
):
    lifecycle = (
        LifecycleRole.REVIEW
        if role in {LogicalRole.STANDARD_REVIEWER, LogicalRole.CRITICAL_REVIEWER}
        else LifecycleRole.IMPLEMENT
    )
    return ExecutionRoutingRequest(
        routing_request_version=1,
        execution_id="exec-test",
        project_id=project_id,
        logical_role=role,
        lifecycle_role=lifecycle,
        risk=risk,
        required_capabilities=capabilities,
        contributors=contributors,
        prior_failures=failures,
        escalation_authorized=escalation,
        retry_context=RetryContext(counts or {}, switches, total),
    )


def _replace_role(config, role, policy):
    roles = dict(config.roles)
    roles[role] = policy
    return replace(config, roles=roles)


def _replace_model(config, alias, model):
    models = dict(config.models)
    models[alias] = model
    return replace(config, models=models)


def _replace_engine(config, alias, engine):
    engines = dict(config.engines)
    engines[alias] = engine
    return replace(config, engines=engines)


def _replace_provider(config, alias, provider):
    providers = dict(config.providers)
    providers[alias] = provider
    return replace(config, providers=providers)


def _with_candidates(
    config,
    order,
    candidates,
    *,
    fallback_on=None,
    max_per_candidate=1,
    max_switches=1,
    max_total=3,
    role=ROLE,
):
    policy = config.roles[role]
    selection = replace(
        policy.selection,
        candidate_order=tuple(order),
        fallback_on=frozenset(
            fallback_on
            if fallback_on is not None
            else {
                FallbackCondition.DISABLED,
                FallbackCondition.UNAVAILABLE,
                FallbackCondition.TRANSIENT_FAILURE,
            }
        ),
    )
    retries = replace(
        policy.retries,
        max_invocations_per_candidate=max_per_candidate,
        max_candidate_switches=max_switches,
        max_total_invocations=max_total,
        retryable_failure_kinds=frozenset(
            {RetryableFailureKind.PROVIDER_TRANSIENT, RetryableFailureKind.TIMEOUT}
        ),
    )
    return _replace_role(
        config,
        role,
        replace(policy, selection=selection, retries=retries, candidates=candidates),
    )


def _resolve(config, request=None, availability=None, adapters=MOCK_ADAPTERS):
    return resolve_execution_target(
        config,
        request or _request(),
        availability or build_ready_availability_view(config, adapters),
        adapters,
    )


def _reason_codes(result, index=0):
    return result.candidate_evaluation[index].reason_codes


def _two_candidates(config, *, fallback_activation=CandidateActivation.NORMAL, **kwargs):
    original = config.roles[ROLE].candidates["mock_implementation"]
    primary = replace(original, model="mock_model_b")
    fallback = replace(
        original, model="mock_model_c", activation=fallback_activation
    )
    return _with_candidates(
        config,
        ("primary", "fallback"),
        {"fallback": fallback, "primary": primary},
        **kwargs,
    )


def test_first_eligible_candidate_wins_and_later_candidate_is_not_evaluated():
    config = _two_candidates(_config())
    result = _resolve(config)
    assert isinstance(result, SelectedExecutionTarget)
    assert result.candidate_alias == "primary"
    assert result.model_alias == "mock_model_b"
    assert [item.candidate_alias for item in result.candidate_evaluation] == ["primary"]


def test_mapping_insertion_order_does_not_affect_explicit_candidate_order():
    config = _two_candidates(_config())
    policy = config.roles[ROLE]
    reversed_mapping = dict(reversed(tuple(policy.candidates.items())))
    reordered = _replace_role(config, ROLE, replace(policy, candidates=reversed_mapping))
    assert _resolve(config) == _resolve(reordered)


def test_enabled_candidate_outside_candidate_order_is_inert():
    config = _config()
    policy = config.roles[ROLE]
    candidates = dict(policy.candidates)
    candidates["inert_first_in_map"] = replace(
        candidates["mock_implementation"], model="mock_model_c"
    )
    config = _replace_role(config, ROLE, replace(policy, candidates=candidates))
    result = _resolve(config)
    assert isinstance(result, SelectedExecutionTarget)
    assert result.candidate_alias == "mock_implementation"
    assert "inert_first_in_map" not in {
        item.candidate_alias for item in result.candidate_evaluation
    }


def test_profile_candidate_order_changes_selection_without_map_changes():
    config = _two_candidates(_config())
    policy = config.roles[ROLE]
    reversed_order = _replace_role(
        config,
        ROLE,
        replace(
            policy,
            selection=replace(policy.selection, candidate_order=("fallback", "primary")),
        ),
    )
    assert _resolve(config).model_alias == "mock_model_b"
    assert _resolve(reversed_order).model_alias == "mock_model_c"


def test_effective_capabilities_are_additive_across_all_four_layers():
    config = _config()
    policy = config.roles[ROLE]
    candidate = replace(
        policy.candidates["mock_implementation"],
        required_capabilities=frozenset({Capability.DEBUGGING}),
    )
    config = _replace_role(
        config,
        ROLE,
        replace(policy, candidates={"mock_implementation": candidate}),
    )
    result = _resolve(
        config,
        _request(capabilities=frozenset({Capability.DOCUMENTATION})),
    )
    assert isinstance(result, SelectedExecutionTarget)
    assert result.effective_required_capabilities == frozenset(
        {
            Capability.BACKEND_STANDARD,
            Capability.MECHANICAL,
            Capability.DEBUGGING,
            Capability.DOCUMENTATION,
        }
    )


def test_missing_one_explicit_capability_rejects_and_complex_does_not_imply_standard():
    config = _config()
    model = config.models["mock_model_b"]
    capabilities = set(model.capabilities)
    capabilities.remove(Capability.BACKEND_STANDARD)
    assert Capability.BACKEND_COMPLEX in capabilities
    config = _replace_model(
        config,
        "mock_model_b",
        replace(model, capabilities=frozenset(capabilities)),
    )
    result = _resolve(config)
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.CAPABILITY_MISMATCH in _reason_codes(result)


@pytest.mark.parametrize("layer", ["role", "candidate", "model"])
def test_each_risk_layer_can_disallow_risk(layer):
    config = _config()
    policy = config.roles[ROLE]
    candidate = policy.candidates["mock_implementation"]
    model = config.models["mock_model_b"]
    high = frozenset({TaskRisk.HIGH_RISK})
    both = frozenset({TaskRisk.ORDINARY, TaskRisk.HIGH_RISK})
    policy = replace(policy, allowed_risks=both)
    candidate = replace(candidate, allowed_risks=both)
    model = replace(model, allowed_risks=both)
    if layer == "role":
        policy = replace(policy, allowed_risks=frozenset({TaskRisk.ORDINARY}))
    elif layer == "candidate":
        candidate = replace(candidate, allowed_risks=frozenset({TaskRisk.ORDINARY}))
    else:
        model = replace(model, allowed_risks=frozenset({TaskRisk.ORDINARY}))
    policy = replace(policy, candidates={"mock_implementation": candidate})
    config = _replace_model(_replace_role(config, ROLE, policy), "mock_model_b", model)
    result = _resolve(config, _request(risk=next(iter(high))))
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.RISK_DISALLOWED in _reason_codes(result)


def test_complete_risk_intersection_allows_risk():
    config = _config()
    policy = config.roles[ROLE]
    candidate = policy.candidates["mock_implementation"]
    both = frozenset({TaskRisk.ORDINARY, TaskRisk.HIGH_RISK})
    config = _replace_role(
        config,
        ROLE,
        replace(
            policy,
            allowed_risks=both,
            candidates={"mock_implementation": replace(candidate, allowed_risks=both)},
        ),
    )
    assert isinstance(_resolve(config, _request(risk=TaskRisk.HIGH_RISK)), SelectedExecutionTarget)


def test_explicit_project_entry_allows_exact_provider_alias():
    result = _resolve(_config(), _request(project_id="truth-slice-demo"))
    assert isinstance(result, SelectedExecutionTarget)
    assert result.provider_alias == "mock_b_provider"


@pytest.mark.parametrize("project_id", ["unknown-project", "another.unknown"])
def test_unknown_project_uses_deny_all_defaults(project_id):
    result = _resolve(_config(), _request(project_id=project_id))
    assert isinstance(result, RouteExhaustedDecision)
    assert result.project_allowlist == frozenset()
    assert RoutingReasonCode.PROJECT_DISALLOWED in _reason_codes(result)


def test_empty_exact_project_allowlist_denies_all_providers():
    config = _config()
    entries = dict(config.projects.entries)
    entries["truth-slice-demo"] = ProjectPolicy(frozenset(), {})
    config = replace(config, projects=replace(config.projects, entries=entries))
    result = _resolve(config)
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.PROJECT_DISALLOWED in _reason_codes(result)


def test_provider_family_is_insufficient_when_exact_alias_is_not_allowed():
    config = _config()
    entries = dict(config.projects.entries)
    entries["truth-slice-demo"] = ProjectPolicy(
        frozenset({"mock_a_provider"}), {}
    )
    config = replace(config, projects=replace(config.projects, entries=entries))
    assert (
        config.providers["mock_a_provider"].family
        == config.providers["mock_b_provider"].family
    )
    result = _resolve(config)
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.PROJECT_DISALLOWED in _reason_codes(result)


def test_normal_activation_is_immediately_eligible():
    assert isinstance(_resolve(_config()), SelectedExecutionTarget)


def test_fallback_only_is_not_eligible_before_a_preceding_failure():
    config = _config()
    policy = config.roles[ROLE]
    candidate = replace(
        policy.candidates["mock_implementation"],
        activation=CandidateActivation.FALLBACK_ONLY,
    )
    config = _replace_role(
        config, ROLE, replace(policy, candidates={"mock_implementation": candidate})
    )
    result = _resolve(config)
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.ACTIVATION_NOT_SATISFIED in _reason_codes(result)


def _terminal_failure(kind=RoutingReasonCode.TRANSIENT_FAILURE, *, known=True, index=0, alias="primary"):
    return PriorFailure(alias, kind, 1, index, known)


def test_fallback_only_is_eligible_after_an_allowed_known_failure():
    config = _two_candidates(
        _config(), fallback_activation=CandidateActivation.FALLBACK_ONLY
    )
    result = _resolve(
        config,
        _request(
            failures=(_terminal_failure(),),
            counts={"primary": 1},
            total=1,
        ),
    )
    assert isinstance(result, SelectedExecutionTarget)
    assert result.candidate_alias == "fallback"


def test_fallback_only_is_not_reached_after_a_disallowed_failure():
    config = _two_candidates(
        _config(),
        fallback_activation=CandidateActivation.FALLBACK_ONLY,
        fallback_on={FallbackCondition.TIMEOUT},
    )
    result = _resolve(
        config,
        _request(
            failures=(_terminal_failure(),),
            counts={"primary": 1},
            total=1,
        ),
    )
    assert isinstance(result, RouteExhaustedDecision)
    assert result.candidate_evaluation[1].outcome is CandidateEvaluationOutcome.NOT_REACHED
    assert result.candidate_evaluation[1].reason_codes == (
        RoutingReasonCode.ACTIVATION_NOT_SATISFIED,
    )


@pytest.mark.parametrize("authorized", [False, True])
def test_escalation_only_requires_request_authorization(authorized):
    config = _config()
    policy = config.roles[ROLE]
    candidate = replace(
        policy.candidates["mock_implementation"],
        activation=CandidateActivation.ESCALATION_ONLY,
    )
    config = _replace_role(
        config, ROLE, replace(policy, candidates={"mock_implementation": candidate})
    )
    result = _resolve(config, _request(escalation=authorized))
    assert isinstance(
        result, SelectedExecutionTarget if authorized else RouteExhaustedDecision
    )


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (AvailabilityStatus.DISABLED, RoutingReasonCode.DISABLED),
        (AvailabilityStatus.UNAVAILABLE, RoutingReasonCode.UNAVAILABLE),
        (AvailabilityStatus.MISCONFIGURED, RoutingReasonCode.MISCONFIGURED),
        (AvailabilityStatus.COOLDOWN, RoutingReasonCode.COOLDOWN),
        (AvailabilityStatus.CIRCUIT_OPEN, RoutingReasonCode.CIRCUIT_OPEN),
        (AvailabilityStatus.CAPACITY_EXHAUSTED, RoutingReasonCode.CAPACITY_EXHAUSTED),
    ],
)
def test_operational_availability_statuses_are_distinct(status, reason):
    config = _config()
    availability = build_ready_availability_view(config, MOCK_ADAPTERS)
    providers = dict(availability.providers)
    providers["mock_b_provider"] = AvailabilityRecord(status)
    result = _resolve(config, availability=replace(availability, providers=providers))
    assert isinstance(result, RouteExhaustedDecision)
    assert reason in _reason_codes(result)


def test_complete_ready_availability_selects_and_absent_entry_is_not_ready():
    config = _config()
    availability = build_ready_availability_view(config, MOCK_ADAPTERS)
    assert isinstance(_resolve(config, availability=availability), SelectedExecutionTarget)
    models = dict(availability.models)
    del models["mock_model_b"]
    result = _resolve(config, availability=replace(availability, models=models))
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.UNAVAILABLE in _reason_codes(result)


def test_explicit_retry_time_is_preserved_without_reading_a_clock():
    config = _config()
    availability = build_ready_availability_view(config, MOCK_ADAPTERS)
    providers = dict(availability.providers)
    providers["mock_b_provider"] = AvailabilityRecord(
        AvailabilityStatus.COOLDOWN,
        retry_at="2026-09-01T00:00:00Z",
    )
    result = _resolve(config, availability=replace(availability, providers=providers))
    assert result.candidate_evaluation[0].retry_at == ("2026-09-01T00:00:00Z",)


def test_same_candidate_retry_allowed_for_known_retryable_failure():
    config = _two_candidates(_config(), max_per_candidate=2)
    result = _resolve(
        config,
        _request(
            failures=(_terminal_failure(),),
            counts={"primary": 1},
            total=1,
        ),
    )
    assert isinstance(result, SelectedExecutionTarget)
    assert result.candidate_alias == "primary"


def test_same_candidate_retry_exhaustion_is_stable():
    config = _with_candidates(
        _config(),
        ("primary",),
        {"primary": _config().roles[ROLE].candidates["mock_implementation"]},
        max_per_candidate=1,
        max_switches=0,
        max_total=2,
    )
    result = _resolve(
        config,
        _request(
            failures=(_terminal_failure(),),
            counts={"primary": 1},
            total=1,
        ),
    )
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.RETRY_LIMIT_EXHAUSTED in _reason_codes(result)


def test_candidate_switch_allowed_after_static_rejection():
    config = _two_candidates(_config())
    policy = config.roles[ROLE]
    candidates = dict(policy.candidates)
    candidates["primary"] = replace(candidates["primary"], enabled=False)
    config = _replace_role(config, ROLE, replace(policy, candidates=candidates))
    result = _resolve(config)
    assert isinstance(result, SelectedExecutionTarget)
    assert result.candidate_alias == "fallback"


def test_static_policy_rejection_advances_only_when_explicitly_permitted():
    config = _two_candidates(
        _config(), fallback_on={FallbackCondition.CAPABILITY_MISMATCH}
    )
    primary_model = config.models["mock_model_b"]
    config = _replace_model(
        config,
        "mock_model_b",
        replace(
            primary_model,
            capabilities=primary_model.capabilities - {Capability.DOCUMENTATION},
        ),
    )
    result = _resolve(
        config,
        _request(capabilities=frozenset({Capability.DOCUMENTATION})),
    )
    assert isinstance(result, SelectedExecutionTarget)
    assert result.candidate_alias == "fallback"
    assert RoutingReasonCode.CAPABILITY_MISMATCH in result.candidate_evaluation[0].reason_codes


def test_candidate_switch_limit_prevents_advancement():
    config = _two_candidates(_config(), max_switches=0)
    policy = config.roles[ROLE]
    candidates = dict(policy.candidates)
    candidates["primary"] = replace(candidates["primary"], enabled=False)
    config = _replace_role(config, ROLE, replace(policy, candidates=candidates))
    result = _resolve(config)
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.CANDIDATE_SWITCH_LIMIT_EXHAUSTED in _reason_codes(
        result, 1
    )


def test_total_invocation_limit_prevents_dispatch():
    config = _two_candidates(_config(), max_total=1)
    result = _resolve(
        config,
        _request(
            failures=(_terminal_failure(),),
            counts={"primary": 1},
            total=1,
        ),
    )
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.TOTAL_INVOCATION_LIMIT_EXHAUSTED in _reason_codes(result)


def test_history_never_moves_backward_or_cycles():
    config = _two_candidates(_config(), max_per_candidate=2)
    failure = _terminal_failure(index=1, alias="fallback")
    result = _resolve(
        config,
        _request(
            failures=(failure,),
            counts={"fallback": 1},
            switches=1,
            total=1,
        ),
    )
    assert isinstance(result, SelectedExecutionTarget)
    assert result.candidate_alias == "fallback"
    assert result.candidate_evaluation[0].outcome is CandidateEvaluationOutcome.NOT_REACHED
    assert all(item.candidate_alias != "primary" or item.outcome is not CandidateEvaluationOutcome.SELECTED for item in result.candidate_evaluation)


def test_uncertain_prior_invocation_fails_closed_without_retry_or_switch():
    config = _two_candidates(_config())
    result = _resolve(
        config,
        _request(
            failures=(_terminal_failure(known=False),),
            counts={"primary": 1},
            total=1,
        ),
    )
    assert isinstance(result, RouteExhaustedDecision)
    assert result.recovery_required is True
    assert RoutingReasonCode.UNCERTAIN_PRIOR_INVOCATION in _reason_codes(result)
    assert not any(
        item.outcome is CandidateEvaluationOutcome.SELECTED
        for item in result.candidate_evaluation
    )


def test_engine_provider_family_mismatch_is_distinct():
    config = _config()
    engine = config.engines["mock_local"]
    config = _replace_engine(
        config,
        "mock_local",
        replace(engine, supported_provider_families=frozenset()),
    )
    result = _resolve(config)
    assert RoutingReasonCode.ENGINE_PROVIDER_MISMATCH in _reason_codes(result)


def test_billing_mode_unsupported_by_engine_is_distinct():
    config = _config()
    engine = config.engines["mock_local"]
    config = _replace_engine(
        config,
        "mock_local",
        replace(engine, supported_billing_modes=frozenset()),
    )
    result = _resolve(config)
    assert RoutingReasonCode.BILLING_MODE_UNSUPPORTED in _reason_codes(result)


def test_billing_mode_absent_from_provider_is_billing_unavailable():
    config = _config()
    policy = config.roles[ROLE]
    candidate = replace(
        policy.candidates["mock_implementation"], billing_mode=BillingMode.API
    )
    config = _replace_role(
        config, ROLE, replace(policy, candidates={"mock_implementation": candidate})
    )
    result = _resolve(config)
    assert RoutingReasonCode.BILLING_UNAVAILABLE in _reason_codes(result)


def test_disabled_billing_route_is_billing_unavailable():
    config = _config()
    provider = config.providers["mock_b_provider"]
    modes = dict(provider.billing.modes)
    modes[BillingMode.SUBSCRIPTION] = replace(
        modes[BillingMode.SUBSCRIPTION], enabled=False
    )
    provider = replace(
        provider,
        billing=BillingConfig(default_mode=BillingMode.SUBSCRIPTION, modes=modes),
    )
    config = _replace_provider(config, "mock_b_provider", provider)
    result = _resolve(config)
    assert RoutingReasonCode.BILLING_UNAVAILABLE in _reason_codes(result)


def test_absent_adapter_is_not_replaced_by_any_registry_order():
    config = _config()
    result = _resolve(
        config,
        adapters=AdapterCapabilityView(frozenset()),
        availability=AvailabilityView(
            engines=build_ready_availability_view(config, MOCK_ADAPTERS).engines,
            providers=build_ready_availability_view(config, MOCK_ADAPTERS).providers,
            models=build_ready_availability_view(config, MOCK_ADAPTERS).models,
            adapters={},
        ),
    )
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.ADAPTER_UNAVAILABLE in _reason_codes(result)


def test_timeout_above_runtime_maximum_rejects_as_misconfigured():
    config = _config()
    policy = config.roles[ROLE]
    candidate = replace(
        policy.candidates["mock_implementation"],
        timeout_seconds=config.runtime.limits.provider_timeout_seconds_max + 1,
    )
    config = _replace_role(
        config, ROLE, replace(policy, candidates={"mock_implementation": candidate})
    )
    result = _resolve(config)
    assert RoutingReasonCode.MISCONFIGURED in _reason_codes(result)


def test_timeout_precedence_candidate_then_role_then_runtime_default():
    config = _config()
    policy = config.roles[ROLE]
    candidate = policy.candidates["mock_implementation"]
    candidate_value = _resolve(config).timeout_seconds
    assert candidate_value == candidate.timeout_seconds
    no_candidate = _replace_role(
        config,
        ROLE,
        replace(
            policy,
            timeout_seconds=47,
            candidates={"mock_implementation": replace(candidate, timeout_seconds=None)},
        ),
    )
    assert _resolve(no_candidate).timeout_seconds == 47
    no_role = _replace_role(
        no_candidate,
        ROLE,
        replace(no_candidate.roles[ROLE], timeout_seconds=None),
    )
    assert (
        _resolve(no_role).timeout_seconds
        == config.runtime.limits.provider_timeout_seconds_default
    )


def test_qualification_required_is_deterministically_unavailable():
    config = _config()
    policy = config.roles[ROLE]
    candidate = replace(
        policy.candidates["mock_implementation"], qualification_required=True
    )
    config = _replace_role(
        config, ROLE, replace(policy, candidates={"mock_implementation": candidate})
    )
    result = _resolve(config)
    assert RoutingReasonCode.QUALIFICATION_UNAVAILABLE in _reason_codes(result)


def _contributor(
    *,
    group="mock_group_b",
    provider="mock_b_provider",
    model="mock_model_b",
    engine="mock_local",
    role=ROLE,
    snapshot="snapshot-1",
):
    return ContributorIdentity(snapshot, role, engine, provider, group, model)


def test_independent_reviewer_provider_passes_and_mock_profile_proof_is_exact():
    expected = {
        "mock_a": ("mock_model_a", "mock_model_b", "mock_model_c"),
        "mock_b": ("mock_model_c", "mock_model_a", "mock_model_b"),
    }
    for profile, models in expected.items():
        config = _config(profile)
        availability = build_ready_availability_view(config, MOCK_ADAPTERS)
        parent = _resolve(
            config,
            _request(role=LogicalRole.PARENT_ORCHESTRATOR),
            availability,
        )
        implementer = _resolve(config, availability=availability)
        contributor = ContributorIdentity.from_selected_target(
            f"{profile}-implementation", implementer
        )
        reviewer = _resolve(
            config,
            _request(
                role=LogicalRole.STANDARD_REVIEWER,
                contributors=(contributor,),
            ),
            availability,
        )
        assert (parent.model_alias, implementer.model_alias, reviewer.model_alias) == models
        assert reviewer.independence_group != contributor.independence_group


def test_same_independence_group_fails_even_when_all_aliases_differ():
    config = _config()
    contributor = _contributor(
        group="mock_group_c",
        provider="mock_a_provider",
        model="mock_model_a",
        engine="other_engine",
    )
    result = _resolve(
        config,
        _request(role=LogicalRole.STANDARD_REVIEWER, contributors=(contributor,)),
    )
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.INDEPENDENCE_CONFLICT in _reason_codes(result)
    assert result.on_exhausted_action is ExhaustedBehavior.BLOCK


@pytest.mark.parametrize(
    ("field", "contributor"),
    [
        (
            "require_different_provider_alias",
            _contributor(group="other_group", provider="mock_c_provider"),
        ),
        (
            "require_different_model_alias",
            _contributor(group="other_group", model="mock_model_c"),
        ),
        (
            "require_different_engine_alias",
            _contributor(group="other_group", engine="mock_local"),
        ),
    ],
)
def test_stricter_review_alias_dimensions_are_enforced(field, contributor):
    config = _config()
    independence = config.review_independence
    policy = replace(
        independence.standard_reviewer,
        **{field: True},
    )
    config = replace(
        config,
        review_independence=replace(independence, standard_reviewer=policy),
    )
    result = _resolve(
        config,
        _request(role=LogicalRole.STANDARD_REVIEWER, contributors=(contributor,)),
    )
    assert RoutingReasonCode.INDEPENDENCE_CONFLICT in _reason_codes(result)


def test_review_compares_against_every_relevant_contributor():
    config = _config()
    independent = _contributor(group="mock_group_a", snapshot="snapshot-a")
    conflicting = _contributor(group="mock_group_c", snapshot="snapshot-c")
    result = _resolve(
        config,
        _request(
            role=LogicalRole.STANDARD_REVIEWER,
            contributors=(independent, conflicting),
        ),
    )
    assert isinstance(result, RouteExhaustedDecision)
    assert RoutingReasonCode.INDEPENDENCE_CONFLICT in _reason_codes(result)


@pytest.mark.parametrize(
    ("role", "action"),
    [
        (LogicalRole.IMPLEMENTATION_WORKER, ExhaustedBehavior.PROVIDER_WAIT),
        (LogicalRole.STANDARD_REVIEWER, ExhaustedBehavior.BLOCK),
        (LogicalRole.CRITICAL_REVIEWER, ExhaustedBehavior.ESCALATE),
    ],
)
def test_exhausted_decision_preserves_configured_action(role, action):
    config = _config()
    policy = config.roles[role]
    candidates = {
        alias: replace(candidate, enabled=False)
        for alias, candidate in policy.candidates.items()
    }
    config = _replace_role(config, role, replace(policy, candidates=candidates))
    risk = TaskRisk.HIGH_RISK if role is LogicalRole.CRITICAL_REVIEWER else TaskRisk.ORDINARY
    result = _resolve(config, _request(role=role, risk=risk))
    assert isinstance(result, RouteExhaustedDecision)
    assert result.on_exhausted_action is action


def test_repeated_inputs_are_deeply_equal_and_trace_bytes_are_identical():
    config = _config()
    first = _resolve(config)
    second = _resolve(config)
    assert first == second
    first_bytes = json.dumps(
        to_primitive(first.candidate_evaluation),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    second_bytes = json.dumps(
        to_primitive(second.candidate_evaluation),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    assert first_bytes == second_bytes


def test_reason_code_order_is_lexical_and_stable_for_multiple_rejections():
    config = _config()
    policy = config.roles[ROLE]
    candidate = replace(policy.candidates["mock_implementation"], enabled=False)
    config = _replace_role(
        config, ROLE, replace(policy, candidates={"mock_implementation": candidate})
    )
    result = _resolve(config, _request(project_id="unknown-project", risk=TaskRisk.HIGH_RISK))
    values = tuple(reason.value for reason in _reason_codes(result))
    assert values == tuple(sorted(values))
    assert values == tuple(
        reason.value for reason in _resolve(
            config, _request(project_id="unknown-project", risk=TaskRisk.HIGH_RISK)
        ).candidate_evaluation[0].reason_codes
    )
