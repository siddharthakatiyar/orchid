"""Configuration-driven composition and invocation bridge for deterministic mocks only."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from config import (
    ResolvedControlPlaneConfig,
    SelectedExecutionTarget,
    canonical_json_bytes,
    sha256_hex,
    validate_cross_catalog,
)
from config.schema import (
    BillingMode,
    CapacityShadowCost,
    EngineKind,
    LogicalRole,
    ProviderFamily,
)
from contracts import (
    AdapterIdentity,
    CancellationToken,
    NormalizedOutcome,
    ProviderExecutionResult,
    ProviderRequest,
    WorkerInput,
)

from .base import ProviderAdapter
from .gateway import ProviderGateway
from .mock import DeterministicMockProvider
from .registry import ProviderRegistry


class CompositionError(ValueError):
    """Stable, secret-free composition failure."""

    def __init__(self, code: str, path: str, message: str) -> None:
        self.code = code
        self.path = path
        self.message = message
        super().__init__(f"{code} {path}: {message}")


@dataclass(frozen=True)
class ConfiguredMockAdapterIdentity:
    engine_alias: str
    engine_kind: EngineKind
    adapter_alias: str
    provider_alias: str
    provider_family: ProviderFamily
    independence_group: str
    model_alias: str
    native_model_id: str
    billing_mode: BillingMode
    credential_env_refs: tuple[str, ...]
    subscription_capacity_shadow_cost: CapacityShadowCost | None


@dataclass(frozen=True)
class ConfiguredMockRoute:
    logical_role: LogicalRole
    candidate_alias: str
    candidate_index: int
    identity: ConfiguredMockAdapterIdentity
    timeout_seconds: float

    @property
    def key(self) -> str:
        return f"{self.logical_role.value}:{self.candidate_alias}"


AdapterFactory = Callable[
    [ConfiguredMockAdapterIdentity, Mapping[str, Any]], ProviderAdapter
]


@dataclass(frozen=True)
class ConfiguredMockComposition:
    """Constructed mock gateway plus immutable configured route/adapter identities."""

    registry: ProviderRegistry
    gateway: ProviderGateway
    active_routes: Mapping[str, ConfiguredMockRoute]
    adapter_identities: Mapping[str, ConfiguredMockAdapterIdentity]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "active_routes", MappingProxyType(dict(self.active_routes))
        )
        object.__setattr__(
            self,
            "adapter_identities",
            MappingProxyType(dict(self.adapter_identities)),
        )


def deterministic_mock_factory(
    identity: ConfiguredMockAdapterIdentity,
    plan: Mapping[str, Any],
) -> ProviderAdapter:
    """Create the existing deterministic mock with configured execution identity and plan."""

    return DeterministicMockProvider(
        name=identity.provider_alias,
        provider_org=identity.independence_group,
        model=identity.native_model_id,
        plan=plan,
    )


def _effective_timeout(resolved: ResolvedControlPlaneConfig, role: Any, candidate: Any) -> float:
    if candidate.timeout_seconds is not None:
        return candidate.timeout_seconds
    if role.timeout_seconds is not None:
        return role.timeout_seconds
    return resolved.config.runtime.limits.provider_timeout_seconds_default


def _active_mock_routes(
    resolved: ResolvedControlPlaneConfig,
) -> dict[str, ConfiguredMockRoute]:
    config = resolved.config
    routes: dict[str, ConfiguredMockRoute] = {}
    for logical_role in sorted(config.roles, key=lambda item: item.value):
        role = config.roles[logical_role]
        if not role.enabled:
            continue
        for candidate_index, candidate_alias in enumerate(role.selection.candidate_order):
            candidate = role.candidates.get(candidate_alias)
            if candidate is None:
                raise CompositionError(
                    "COMPOSITION_INVALID_CONFIG",
                    f"roles.{logical_role.value}.selection.candidate_order[{candidate_index}]",
                    "candidate is not declared",
                )
            if not candidate.enabled:
                continue
            engine = config.engines.get(candidate.engine)
            model = config.models.get(candidate.model)
            if engine is None or model is None:
                raise CompositionError(
                    "COMPOSITION_INVALID_CONFIG",
                    f"roles.{logical_role.value}.candidates.{candidate_alias}",
                    "candidate catalog reference is missing",
                )
            provider = config.providers.get(model.provider)
            if provider is None:
                raise CompositionError(
                    "COMPOSITION_INVALID_CONFIG",
                    f"models.{candidate.model}.provider",
                    "provider reference is missing",
                )
            billing = provider.billing.modes.get(candidate.billing_mode)
            if (
                not engine.enabled
                or not model.enabled
                or not provider.enabled
                or billing is None
                or not billing.enabled
            ):
                continue
            if engine.kind is not EngineKind.MOCK:
                # This checkpoint is deliberately a mock-only composition root. Real routes are
                # neither instantiated nor treated as startup failures here.
                continue
            if provider.family is not ProviderFamily.LOCAL_MOCK:
                raise CompositionError(
                    "COMPOSITION_MOCK_PROVIDER_FAMILY",
                    f"providers.{model.provider}.family",
                    "mock engine requires local_mock provider family",
                )
            identity = ConfiguredMockAdapterIdentity(
                engine_alias=candidate.engine,
                engine_kind=engine.kind,
                adapter_alias=engine.adapter,
                provider_alias=model.provider,
                provider_family=provider.family,
                independence_group=provider.independence_group,
                model_alias=candidate.model,
                native_model_id=model.native_model_id,
                billing_mode=candidate.billing_mode,
                credential_env_refs=billing.auth.credential_env_refs,
                subscription_capacity_shadow_cost=(
                    billing.capacity_shadow_cost
                    if candidate.billing_mode is BillingMode.SUBSCRIPTION
                    else None
                ),
            )
            route = ConfiguredMockRoute(
                logical_role=logical_role,
                candidate_alias=candidate_alias,
                candidate_index=candidate_index,
                identity=identity,
                timeout_seconds=_effective_timeout(resolved, role, candidate),
            )
            routes[route.key] = route
    return routes


def _validate_factory_identity(
    adapter: ProviderAdapter,
    configured: ConfiguredMockAdapterIdentity,
) -> None:
    try:
        identity = adapter.identity()
        if not isinstance(identity, AdapterIdentity):
            raise TypeError("invalid adapter identity type")
        matches = (
            identity.provider == configured.provider_alias
            and identity.provider_org == configured.independence_group
            and "cheap" in identity.qualified_model_classes
            and identity.model_by_class.get("cheap") == configured.native_model_id
        )
    except Exception as error:
        raise CompositionError(
            "COMPOSITION_FACTORY_ERROR",
            f"adapter_factories.{configured.adapter_alias}",
            f"adapter identity failed with {type(error).__name__}",
        ) from None
    if not matches:
        raise CompositionError(
            "COMPOSITION_IDENTITY_MISMATCH",
            f"providers.{configured.provider_alias}",
            "adapter identity disagrees with configured provider, independence, or model facts",
        )


def build_mock_composition(
    resolved: ResolvedControlPlaneConfig,
    *,
    adapter_factories: Mapping[str, AdapterFactory],
    mock_plans: Mapping[str, Mapping[str, Any]],
) -> ConfiguredMockComposition:
    """Instantiate each reachable configured mock provider exactly once.

    Factories are selected only by the configured engine adapter alias. There is no first factory,
    first provider, registry iteration, or real-adapter fallback.
    """

    if sha256_hex(canonical_json_bytes(resolved.config)) != resolved.resolved_config_hash:
        raise CompositionError(
            "COMPOSITION_RESOLVED_HASH_MISMATCH",
            "resolved_config_hash",
            "resolved configuration content does not match its hash",
        )
    diagnostics = validate_cross_catalog(resolved.config)
    if diagnostics:
        first = diagnostics[0]
        raise CompositionError(
            "COMPOSITION_INVALID_CONFIG", first.path, first.message
        )
    routes = _active_mock_routes(resolved)
    provider_specs: dict[str, ConfiguredMockAdapterIdentity] = {}
    for route_key in sorted(routes):
        spec = routes[route_key].identity
        existing = provider_specs.get(spec.provider_alias)
        if existing is not None and existing != spec:
            raise CompositionError(
                "COMPOSITION_PROVIDER_TARGET_CONFLICT",
                f"providers.{spec.provider_alias}",
                "one frozen provider adapter cannot represent multiple configured mock targets",
            )
        provider_specs[spec.provider_alias] = spec

    registry = ProviderRegistry()
    for provider_alias in sorted(provider_specs):
        configured = provider_specs[provider_alias]
        factory = adapter_factories.get(configured.adapter_alias)
        if factory is None:
            raise CompositionError(
                "COMPOSITION_ADAPTER_UNKNOWN",
                f"engines.{configured.engine_alias}.adapter",
                "required mock adapter factory is not installed",
            )
        if provider_alias not in mock_plans:
            raise CompositionError(
                "COMPOSITION_MOCK_PLAN_MISSING",
                f"mock_plans.{provider_alias}",
                "active configured mock provider requires an explicit plan",
            )
        plan = mock_plans[provider_alias]
        if not isinstance(plan, Mapping):
            raise CompositionError(
                "COMPOSITION_MOCK_PLAN_INVALID",
                f"mock_plans.{provider_alias}",
                "mock plan must be a mapping",
            )
        try:
            adapter = factory(configured, plan)
        except CompositionError:
            raise
        except Exception as error:
            raise CompositionError(
                "COMPOSITION_FACTORY_ERROR",
                f"adapter_factories.{configured.adapter_alias}",
                f"adapter construction failed with {type(error).__name__}",
            ) from None
        _validate_factory_identity(adapter, configured)
        registry.register(provider_alias, adapter)

    return ConfiguredMockComposition(
        registry=registry,
        gateway=ProviderGateway(registry),
        active_routes=routes,
        adapter_identities=provider_specs,
    )


def _selected_target_matches(
    route: ConfiguredMockRoute,
    selected: SelectedExecutionTarget,
) -> bool:
    identity = route.identity
    return (
        selected.logical_role is route.logical_role
        and selected.candidate_alias == route.candidate_alias
        and selected.candidate_index == route.candidate_index
        and selected.engine_alias == identity.engine_alias
        and selected.engine_kind is identity.engine_kind
        and selected.adapter_alias == identity.adapter_alias
        and selected.provider_alias == identity.provider_alias
        and selected.provider_family is identity.provider_family
        and selected.independence_group == identity.independence_group
        and selected.model_alias == identity.model_alias
        and selected.native_model_id == identity.native_model_id
        and selected.billing_mode is identity.billing_mode
        and selected.timeout_seconds == route.timeout_seconds
        and selected.credential_env_refs == identity.credential_env_refs
        and selected.subscription_capacity_shadow_cost
        == identity.subscription_capacity_shadow_cost
    )


def provider_request_for_selected_target(
    composition: ConfiguredMockComposition,
    selected_target: SelectedExecutionTarget,
    worker_input: WorkerInput,
    *,
    invocation_id: str,
    output_path: str | Path | None = None,
) -> ProviderRequest:
    """Contain the temporary ``cheap`` compatibility token at the configured bridge."""

    route_key = f"{selected_target.logical_role.value}:{selected_target.candidate_alias}"
    route = composition.active_routes.get(route_key)
    if route is None or not _selected_target_matches(route, selected_target):
        raise CompositionError(
            "COMPOSITION_SELECTED_TARGET_MISMATCH",
            "selected_target",
            "selected target is not an exact active configured mock route",
        )
    # ProviderRequest v1 still requires cheap|strong. The compatibility token is contained here;
    # adapter construction binds both the token and authoritative audit result to the selected
    # native model. Neither token nor native identity enters WorkerInput or the task contract.
    configured_worker = replace(
        worker_input, timeout_seconds=selected_target.timeout_seconds
    )
    return ProviderRequest(
        invocation_id=invocation_id,
        worker=configured_worker,
        provider_name=selected_target.provider_alias,
        model_class="cheap",
        output_path=output_path,
    )


def invoke_selected_target(
    composition: ConfiguredMockComposition,
    selected_target: SelectedExecutionTarget,
    worker_input: WorkerInput,
    cancellation: CancellationToken | None = None,
    *,
    invocation_id: str,
    output_path: str | Path | None = None,
    child_environment: Mapping[str, str] | None = None,
) -> ProviderExecutionResult:
    """Adapt a resolver target to the frozen gateway request without changing worker contracts."""

    request = provider_request_for_selected_target(
        composition,
        selected_target,
        worker_input,
        invocation_id=invocation_id,
        output_path=output_path,
    )
    result = composition.gateway.invoke(
        request, cancellation, child_environment=child_environment
    )
    if (
        result.audit.provider != selected_target.provider_alias
        or result.audit.provider_org != selected_target.independence_group
        or result.audit.model != selected_target.native_model_id
    ):
        configured_audit = replace(
            result.audit,
            provider=selected_target.provider_alias,
            provider_org=selected_target.independence_group,
            model=selected_target.native_model_id,
        )
        return ProviderExecutionResult(
            NormalizedOutcome.NEEDS_HUMAN,
            configured_audit,
            failure_reason="configured_identity_mismatch",
            exit_code=result.exit_code,
            stdout_path=result.stdout_path,
            stderr_path=result.stderr_path,
            usage=result.usage,
        )
    return result


__all__ = [
    "AdapterFactory",
    "CompositionError",
    "ConfiguredMockAdapterIdentity",
    "ConfiguredMockComposition",
    "ConfiguredMockRoute",
    "build_mock_composition",
    "deterministic_mock_factory",
    "invoke_selected_target",
    "provider_request_for_selected_target",
]
