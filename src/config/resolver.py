"""Pure deterministic ordered routing, preflight planning, and readiness assessment.

The functions in this module consume only immutable values supplied by their callers.  They do
not instantiate adapters, probe resources, read the environment, call clocks, or mutate state.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Iterable

from .schema import (
    AdapterCapabilityView,
    AvailabilityRecord,
    AvailabilityStatus,
    AvailabilityView,
    BillingMode,
    BillingModeConfig,
    CandidateActivation,
    CandidateConfig,
    CandidateEvaluation,
    CandidateEvaluationOutcome,
    Capability,
    ConfigDiagnostic,
    ContributorIdentity,
    ControlPlaneConfig,
    EngineConfig,
    ExecutionRoutingRequest,
    LogicalRole,
    ModelConfig,
    OperationalReadinessReport,
    PreflightPlan,
    PreflightProviderRoute,
    PriorFailure,
    ProviderConfig,
    ResolutionResult,
    RetryableFailureKind,
    RolePolicy,
    RoleReadiness,
    RouteExhaustedDecision,
    RoutingReasonCode,
    SelectedExecutionTarget,
    TaskRisk,
)


class ResolverInputError(ValueError):
    """Typed error for a malformed request or configuration/history mismatch."""

    def __init__(self, code: str, path: str, message: str) -> None:
        self.code = code
        self.path = path
        self.message = message
        super().__init__(f"{code} {path}: {message}")


_STATUS_REASON = {
    AvailabilityStatus.DISABLED: RoutingReasonCode.DISABLED,
    AvailabilityStatus.UNAVAILABLE: RoutingReasonCode.UNAVAILABLE,
    AvailabilityStatus.MISCONFIGURED: RoutingReasonCode.MISCONFIGURED,
    AvailabilityStatus.COOLDOWN: RoutingReasonCode.COOLDOWN,
    AvailabilityStatus.CIRCUIT_OPEN: RoutingReasonCode.CIRCUIT_OPEN,
    AvailabilityStatus.CAPACITY_EXHAUSTED: RoutingReasonCode.CAPACITY_EXHAUSTED,
}

_RETRYABLE_REASON = {
    RetryableFailureKind.PROVIDER_TRANSIENT: RoutingReasonCode.TRANSIENT_FAILURE,
    RetryableFailureKind.TIMEOUT: RoutingReasonCode.TIMEOUT,
}


def _ordered_reasons(reasons: Iterable[RoutingReasonCode]) -> tuple[RoutingReasonCode, ...]:
    return tuple(sorted(set(reasons), key=lambda item: item.value))


def _ordered_retry_times(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(values)))


def _evaluation(
    alias: str,
    index: int,
    outcome: CandidateEvaluationOutcome,
    reasons: Iterable[RoutingReasonCode] = (),
    retry_at: Iterable[str] = (),
) -> CandidateEvaluation:
    return CandidateEvaluation(
        candidate_alias=alias,
        candidate_index=index,
        outcome=outcome,
        reason_codes=_ordered_reasons(reasons),
        retry_at=_ordered_retry_times(retry_at),
    )


def build_ready_availability_view(
    config: ControlPlaneConfig,
    adapter_capabilities: AdapterCapabilityView,
) -> AvailabilityView:
    """Build an explicit complete-ready view, primarily for deterministic fixtures."""

    ready = AvailabilityRecord(AvailabilityStatus.READY)
    return AvailabilityView(
        engines={alias: ready for alias in sorted(config.engines)},
        providers={alias: ready for alias in sorted(config.providers)},
        models={alias: ready for alias in sorted(config.models)},
        adapters={alias: ready for alias in sorted(adapter_capabilities.aliases)},
    )


def _availability_reason(
    records: Mapping[str, AvailabilityRecord],
    alias: str,
    reasons: set[RoutingReasonCode],
    retry_at: set[str],
) -> None:
    record = records.get(alias)
    if record is None:
        reasons.add(RoutingReasonCode.UNAVAILABLE)
        return
    if record.status is AvailabilityStatus.READY:
        return
    reasons.add(record.reason_code or _STATUS_REASON[record.status])
    if record.retry_at is not None:
        retry_at.add(record.retry_at)


def _project_requirements(
    config: ControlPlaneConfig,
    project_id: str,
    role: LogicalRole,
) -> tuple[frozenset[str], frozenset[Capability]]:
    project = config.projects.entries.get(project_id, config.projects.defaults)
    return (
        project.provider_allowlist,
        project.required_capabilities_by_role.get(role, frozenset()),
    )


def _effective_timeout(
    config: ControlPlaneConfig,
    role: RolePolicy,
    candidate: CandidateConfig,
) -> float:
    if candidate.timeout_seconds is not None:
        return candidate.timeout_seconds
    if role.timeout_seconds is not None:
        return role.timeout_seconds
    return config.runtime.limits.provider_timeout_seconds_default


@dataclass(frozen=True)
class _CandidateFacts:
    reasons: tuple[RoutingReasonCode, ...]
    retry_at: tuple[str, ...]
    effective_required_capabilities: frozenset[Capability]
    timeout_seconds: float
    engine: EngineConfig | None
    model: ModelConfig | None
    provider: ProviderConfig | None
    billing_route: BillingModeConfig | None


def _evaluate_candidate(
    config: ControlPlaneConfig,
    *,
    logical_role: LogicalRole,
    role: RolePolicy,
    candidate: CandidateConfig,
    risk: TaskRisk | None,
    base_required_capabilities: frozenset[Capability],
    project_allowlist: frozenset[str] | None,
    contributors: tuple[ContributorIdentity, ...],
    escalation_authorized: bool,
    preceding_activation_satisfied: bool,
    adapter_capabilities: AdapterCapabilityView,
    availability: AvailabilityView,
) -> _CandidateFacts:
    reasons: set[RoutingReasonCode] = set()
    retry_at: set[str] = set()
    effective_required = base_required_capabilities | candidate.required_capabilities
    timeout = _effective_timeout(config, role, candidate)

    if not role.enabled or not candidate.enabled:
        reasons.add(RoutingReasonCode.DISABLED)
    if candidate.activation is CandidateActivation.FALLBACK_ONLY and not preceding_activation_satisfied:
        reasons.add(RoutingReasonCode.ACTIVATION_NOT_SATISFIED)
    if candidate.activation is CandidateActivation.ESCALATION_ONLY and not escalation_authorized:
        reasons.add(RoutingReasonCode.ACTIVATION_NOT_SATISFIED)

    engine = config.engines.get(candidate.engine)
    model = config.models.get(candidate.model)
    provider = None if model is None else config.providers.get(model.provider)
    billing_route = None if provider is None else provider.billing.modes.get(candidate.billing_mode)

    if engine is None or model is None or provider is None:
        reasons.add(RoutingReasonCode.MISCONFIGURED)
    if engine is not None and not engine.enabled:
        reasons.add(RoutingReasonCode.DISABLED)
    if model is not None and not model.enabled:
        reasons.add(RoutingReasonCode.DISABLED)
    if provider is not None and not provider.enabled:
        reasons.add(RoutingReasonCode.DISABLED)
    if billing_route is None or not billing_route.enabled:
        reasons.add(RoutingReasonCode.BILLING_UNAVAILABLE)

    if risk is None:
        if model is not None and not (role.allowed_risks & candidate.allowed_risks & model.allowed_risks):
            reasons.add(RoutingReasonCode.RISK_DISALLOWED)
    elif (
        risk not in role.allowed_risks
        or risk not in candidate.allowed_risks
        or model is None
        or risk not in model.allowed_risks
    ):
        reasons.add(RoutingReasonCode.RISK_DISALLOWED)

    if model is None or not effective_required.issubset(model.capabilities):
        reasons.add(RoutingReasonCode.CAPABILITY_MISMATCH)
    if project_allowlist is not None and (
        provider is None or model is None or model.provider not in project_allowlist
    ):
        reasons.add(RoutingReasonCode.PROJECT_DISALLOWED)

    if engine is not None and provider is not None:
        if provider.family not in engine.supported_provider_families:
            reasons.add(RoutingReasonCode.ENGINE_PROVIDER_MISMATCH)
        if candidate.billing_mode not in engine.supported_billing_modes:
            reasons.add(RoutingReasonCode.BILLING_MODE_UNSUPPORTED)

    if timeout <= 0 or timeout > config.runtime.limits.provider_timeout_seconds_max:
        reasons.add(RoutingReasonCode.MISCONFIGURED)
    if candidate.qualification_required:
        reasons.add(RoutingReasonCode.QUALIFICATION_UNAVAILABLE)

    if engine is not None:
        if not adapter_capabilities.supports(engine.adapter):
            reasons.add(RoutingReasonCode.ADAPTER_UNAVAILABLE)
        elif candidate.enabled and role.enabled and engine.enabled:
            _availability_reason(availability.adapters, engine.adapter, reasons, retry_at)
    if candidate.enabled and role.enabled:
        if engine is not None and engine.enabled:
            _availability_reason(availability.engines, candidate.engine, reasons, retry_at)
        if provider is not None and provider.enabled:
            _availability_reason(availability.providers, model.provider, reasons, retry_at)
        if model is not None and model.enabled:
            _availability_reason(availability.models, candidate.model, reasons, retry_at)

    if logical_role in {LogicalRole.STANDARD_REVIEWER, LogicalRole.CRITICAL_REVIEWER} and provider is not None:
        policy = (
            config.review_independence.standard_reviewer
            if logical_role is LogicalRole.STANDARD_REVIEWER
            else config.review_independence.critical_reviewer
        )
        for contributor in contributors:
            if contributor.logical_role not in policy.compare_against_roles:
                continue
            conflict = (
                str(provider.independence_group).strip().casefold()
                == str(contributor.independence_group).strip().casefold()
            )
            conflict = conflict or (
                policy.require_different_provider_alias
                and model.provider == contributor.provider_alias
            )
            conflict = conflict or (
                policy.require_different_model_alias
                and candidate.model == contributor.model_alias
            )
            conflict = conflict or (
                policy.require_different_engine_alias
                and candidate.engine == contributor.engine_alias
            )
            if conflict:
                reasons.add(RoutingReasonCode.INDEPENDENCE_CONFLICT)

    return _CandidateFacts(
        reasons=_ordered_reasons(reasons),
        retry_at=_ordered_retry_times(retry_at),
        effective_required_capabilities=effective_required,
        timeout_seconds=timeout,
        engine=engine,
        model=model,
        provider=provider,
        billing_route=billing_route,
    )


def _fallback_allowed(role: RolePolicy, reasons: Iterable[RoutingReasonCode]) -> bool:
    allowed = {condition.value for condition in role.selection.fallback_on}
    return any(reason.value in allowed for reason in reasons)


def _retry_allowed(role: RolePolicy, reason: RoutingReasonCode) -> bool:
    return reason in {_RETRYABLE_REASON[item] for item in role.retries.retryable_failure_kinds}


def _validate_history(role: RolePolicy, request: ExecutionRoutingRequest) -> None:
    order = role.selection.candidate_order
    for index, failure in enumerate(request.prior_failures):
        if failure.candidate_index >= len(order):
            raise ResolverInputError(
                "ROUTE_HISTORY_INDEX",
                f"prior_failures[{index}].candidate_index",
                "candidate index is outside the configured order",
            )
        if order[failure.candidate_index] != failure.candidate_alias:
            raise ResolverInputError(
                "ROUTE_HISTORY_CANDIDATE",
                f"prior_failures[{index}].candidate_alias",
                "candidate alias and index do not match the configured order",
            )


def _exhausted(
    request: ExecutionRoutingRequest,
    role: RolePolicy,
    trace: list[CandidateEvaluation],
    base_required: frozenset[Capability],
    allowlist: frozenset[str],
    *,
    recovery_required: bool = False,
) -> RouteExhaustedDecision:
    return RouteExhaustedDecision(
        logical_role=request.logical_role,
        on_exhausted_action=role.selection.on_exhausted,
        candidate_evaluation=tuple(trace),
        effective_required_capabilities=base_required,
        project_allowlist=allowlist,
        recovery_required=recovery_required,
    )


def resolve_execution_target(
    config: ControlPlaneConfig,
    request: ExecutionRoutingRequest,
    availability: AvailabilityView,
    adapter_capabilities: AdapterCapabilityView,
) -> ResolutionResult:
    """Select the first eligible candidate in committed order, or return typed exhaustion."""

    role = config.roles.get(request.logical_role)
    if role is None:
        raise ResolverInputError("ROUTE_ROLE_UNKNOWN", "logical_role", "logical role is not configured")
    if len(role.selection.candidate_order) != len(set(role.selection.candidate_order)):
        raise ResolverInputError(
            "ROUTE_CONFIG_DUPLICATE_ORDER",
            f"roles.{request.logical_role.value}.selection.candidate_order",
            "candidate order contains duplicates",
        )
    _validate_history(role, request)

    project_allowlist, project_required = _project_requirements(
        config, request.project_id, request.logical_role
    )
    base_required = role.required_capabilities | project_required | request.required_capabilities
    order = role.selection.candidate_order
    trace: list[CandidateEvaluation] = []

    uncertain = sorted(
        (failure for failure in request.prior_failures if not failure.known_terminal),
        key=lambda item: (item.candidate_index, item.candidate_invocation_number, item.candidate_alias),
    )
    if uncertain:
        uncertain_index = uncertain[-1].candidate_index
        for index, alias in enumerate(order):
            if index < uncertain_index:
                trace.append(_evaluation(alias, index, CandidateEvaluationOutcome.NOT_REACHED))
            elif index == uncertain_index:
                trace.append(
                    _evaluation(
                        alias,
                        index,
                        CandidateEvaluationOutcome.REJECTED,
                        (RoutingReasonCode.UNCERTAIN_PRIOR_INVOCATION,),
                    )
                )
            else:
                trace.append(
                    _evaluation(
                        alias,
                        index,
                        CandidateEvaluationOutcome.NOT_REACHED,
                        (RoutingReasonCode.UNCERTAIN_PRIOR_INVOCATION,),
                    )
                )
        return _exhausted(
            request,
            role,
            trace,
            base_required,
            project_allowlist,
            recovery_required=True,
        )

    terminal = sorted(
        request.prior_failures,
        key=lambda item: (item.candidate_index, item.candidate_invocation_number, item.candidate_alias),
    )
    last_failure: PriorFailure | None = terminal[-1] if terminal else None
    floor_index = 0 if last_failure is None else last_failure.candidate_index

    if request.retry_context.total_invocation_count >= role.retries.max_total_invocations:
        for index, alias in enumerate(order):
            outcome = (
                CandidateEvaluationOutcome.REJECTED
                if index == floor_index
                else CandidateEvaluationOutcome.NOT_REACHED
            )
            trace.append(
                _evaluation(
                    alias,
                    index,
                    outcome,
                    (RoutingReasonCode.TOTAL_INVOCATION_LIMIT_EXHAUSTED,),
                )
            )
        return _exhausted(request, role, trace, base_required, project_allowlist)

    gate_reasons: tuple[RoutingReasonCode, ...] | None = None
    switches_used = request.retry_context.candidate_switch_count
    retrying_floor = False
    if last_failure is not None:
        count = request.retry_context.candidate_invocation_counts.get(last_failure.candidate_alias, 0)
        retrying_floor = (
            _retry_allowed(role, last_failure.failure_kind)
            and count < role.retries.max_invocations_per_candidate
        )

    for index, alias in enumerate(order):
        if index < floor_index:
            trace.append(_evaluation(alias, index, CandidateEvaluationOutcome.NOT_REACHED))
            continue

        candidate = role.candidates.get(alias)
        if candidate is None:
            trace.append(
                _evaluation(
                    alias,
                    index,
                    CandidateEvaluationOutcome.REJECTED,
                    (RoutingReasonCode.MISCONFIGURED,),
                )
            )
            gate_reasons = (RoutingReasonCode.MISCONFIGURED,)
            continue

        if index == floor_index and last_failure is not None and not retrying_floor:
            count = request.retry_context.candidate_invocation_counts.get(alias, 0)
            reasons = {last_failure.failure_kind}
            if count >= role.retries.max_invocations_per_candidate or not _retry_allowed(
                role, last_failure.failure_kind
            ):
                reasons.add(RoutingReasonCode.RETRY_LIMIT_EXHAUSTED)
            trace.append(
                _evaluation(alias, index, CandidateEvaluationOutcome.REJECTED, reasons)
            )
            gate_reasons = (last_failure.failure_kind,)
            continue

        preceding_satisfied = index > floor_index or last_failure is not None
        if index > floor_index:
            if gate_reasons is None or not _fallback_allowed(role, gate_reasons):
                trace.append(
                    _evaluation(
                        alias,
                        index,
                        CandidateEvaluationOutcome.NOT_REACHED,
                        (RoutingReasonCode.ACTIVATION_NOT_SATISFIED,),
                    )
                )
                continue
            if switches_used >= role.retries.max_candidate_switches:
                trace.append(
                    _evaluation(
                        alias,
                        index,
                        CandidateEvaluationOutcome.NOT_REACHED,
                        (RoutingReasonCode.CANDIDATE_SWITCH_LIMIT_EXHAUSTED,),
                    )
                )
                gate_reasons = (RoutingReasonCode.CANDIDATE_SWITCH_LIMIT_EXHAUSTED,)
                continue
            switches_used += 1

        facts = _evaluate_candidate(
            config,
            logical_role=request.logical_role,
            role=role,
            candidate=candidate,
            risk=request.risk,
            base_required_capabilities=base_required,
            project_allowlist=project_allowlist,
            contributors=request.contributors,
            escalation_authorized=request.escalation_authorized,
            preceding_activation_satisfied=preceding_satisfied,
            adapter_capabilities=adapter_capabilities,
            availability=availability,
        )
        if facts.reasons:
            trace.append(
                _evaluation(
                    alias,
                    index,
                    CandidateEvaluationOutcome.REJECTED,
                    facts.reasons,
                    facts.retry_at,
                )
            )
            gate_reasons = facts.reasons
            continue

        trace.append(_evaluation(alias, index, CandidateEvaluationOutcome.SELECTED))
        engine = facts.engine
        model = facts.model
        provider = facts.provider
        billing_route = facts.billing_route
        assert engine is not None and model is not None and provider is not None and billing_route is not None
        return SelectedExecutionTarget(
            logical_role=request.logical_role,
            candidate_alias=alias,
            candidate_index=index,
            engine_alias=candidate.engine,
            engine_kind=engine.kind,
            adapter_alias=engine.adapter,
            provider_alias=model.provider,
            provider_family=provider.family,
            independence_group=provider.independence_group,
            model_alias=candidate.model,
            native_model_id=model.native_model_id,
            billing_mode=candidate.billing_mode,
            timeout_seconds=facts.timeout_seconds,
            credential_env_refs=billing_route.auth.credential_env_refs,
            subscription_capacity_shadow_cost=(
                billing_route.capacity_shadow_cost
                if candidate.billing_mode is BillingMode.SUBSCRIPTION
                else None
            ),
            effective_required_capabilities=facts.effective_required_capabilities,
            risk=request.risk,
            candidate_evaluation=tuple(trace),
        )

    return _exhausted(request, role, trace, base_required, project_allowlist)


def build_preflight_plan(config: ControlPlaneConfig) -> PreflightPlan:
    """List only enabled resources referenced by active ordered candidate routes."""

    adapters: set[str] = set()
    engines: set[str] = set()
    provider_routes: dict[tuple[str, str], PreflightProviderRoute] = {}
    required_roles: list[LogicalRole] = []

    for logical_role, role in sorted(config.roles.items(), key=lambda item: item[0].value):
        if not role.enabled:
            continue
        if role.required_at_startup:
            required_roles.append(logical_role)
        for alias in role.selection.candidate_order:
            candidate = role.candidates.get(alias)
            if candidate is None or not candidate.enabled:
                continue
            engine = config.engines.get(candidate.engine)
            model = config.models.get(candidate.model)
            provider = None if model is None else config.providers.get(model.provider)
            route = None if provider is None else provider.billing.modes.get(candidate.billing_mode)
            if (
                engine is None
                or model is None
                or provider is None
                or route is None
                or not engine.enabled
                or not model.enabled
                or not provider.enabled
                or not route.enabled
                or provider.family not in engine.supported_provider_families
                or candidate.billing_mode not in engine.supported_billing_modes
            ):
                continue
            adapters.add(engine.adapter)
            engines.add(candidate.engine)
            key = (model.provider, candidate.billing_mode.value)
            provider_routes[key] = PreflightProviderRoute(
                provider_alias=model.provider,
                billing_mode=candidate.billing_mode,
                auth_kind=route.auth.kind,
                credential_env_refs=route.auth.credential_env_refs,
            )

    return PreflightPlan(
        adapters=tuple(sorted(adapters)),
        engines=tuple(sorted(engines)),
        provider_routes=tuple(provider_routes[key] for key in sorted(provider_routes)),
        required_startup_roles=tuple(sorted(required_roles, key=lambda item: item.value)),
    )


def validate_operational_readiness(
    config: ControlPlaneConfig,
    availability: AvailabilityView,
    adapter_capabilities: AdapterCapabilityView,
) -> OperationalReadinessReport:
    """Assess every enabled role; only required-at-startup failures fail readiness."""

    roles: list[RoleReadiness] = []
    errors: list[ConfigDiagnostic] = []
    for logical_role, role in sorted(config.roles.items(), key=lambda item: item[0].value):
        trace: list[CandidateEvaluation] = []
        available = False
        if role.enabled:
            gate_reasons: tuple[RoutingReasonCode, ...] | None = None
            switches_used = 0
            for index, alias in enumerate(role.selection.candidate_order):
                if index > 0:
                    if gate_reasons is None or not _fallback_allowed(role, gate_reasons):
                        trace.append(
                            _evaluation(
                                alias,
                                index,
                                CandidateEvaluationOutcome.NOT_REACHED,
                                (RoutingReasonCode.ACTIVATION_NOT_SATISFIED,),
                            )
                        )
                        continue
                    if switches_used >= role.retries.max_candidate_switches:
                        trace.append(
                            _evaluation(
                                alias,
                                index,
                                CandidateEvaluationOutcome.NOT_REACHED,
                                (RoutingReasonCode.CANDIDATE_SWITCH_LIMIT_EXHAUSTED,),
                            )
                        )
                        gate_reasons = (
                            RoutingReasonCode.CANDIDATE_SWITCH_LIMIT_EXHAUSTED,
                        )
                        continue
                    switches_used += 1
                candidate = role.candidates.get(alias)
                if candidate is None:
                    trace.append(
                        _evaluation(
                            alias,
                            index,
                            CandidateEvaluationOutcome.REJECTED,
                            (RoutingReasonCode.MISCONFIGURED,),
                        )
                    )
                    gate_reasons = (RoutingReasonCode.MISCONFIGURED,)
                    continue
                facts = _evaluate_candidate(
                    config,
                    logical_role=logical_role,
                    role=role,
                    candidate=candidate,
                    risk=None,
                    base_required_capabilities=role.required_capabilities,
                    project_allowlist=None,
                    contributors=(),
                    escalation_authorized=False,
                    preceding_activation_satisfied=index > 0,
                    adapter_capabilities=adapter_capabilities,
                    availability=availability,
                )
                if facts.reasons:
                    trace.append(
                        _evaluation(
                            alias,
                            index,
                            CandidateEvaluationOutcome.REJECTED,
                            facts.reasons,
                            facts.retry_at,
                        )
                    )
                    gate_reasons = facts.reasons
                    continue
                trace.append(_evaluation(alias, index, CandidateEvaluationOutcome.SELECTED))
                available = True
                break
        else:
            for index, alias in enumerate(role.selection.candidate_order):
                trace.append(
                    _evaluation(
                        alias,
                        index,
                        CandidateEvaluationOutcome.REJECTED,
                        (RoutingReasonCode.DISABLED,),
                    )
                )
        roles.append(
            RoleReadiness(
                logical_role=logical_role,
                required_at_startup=role.required_at_startup,
                available=available,
                candidate_evaluation=tuple(trace),
            )
        )
        if role.enabled and role.required_at_startup and not available:
            errors.append(
                ConfigDiagnostic(
                    code="CFG_READINESS_ROLE_UNAVAILABLE",
                    path=f"$.roles.{logical_role.value}",
                    message="required-at-startup role has no usable candidate",
                )
            )

    errors.sort(key=lambda item: (item.path, item.code, item.message))
    return OperationalReadinessReport(
        ready=not errors,
        roles=tuple(roles),
        errors=tuple(errors),
    )


__all__ = [
    "ResolverInputError",
    "build_preflight_plan",
    "build_ready_availability_view",
    "resolve_execution_target",
    "validate_operational_readiness",
]
