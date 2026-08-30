"""Immutable schema types for control-plane configuration version 1.

This module deliberately contains no provider SDK types and no credential values.  Authentication
records contain environment-variable *names* only; resolving their values is a later concern.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping


CONFIG_VERSION = 1
ALIAS_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
CREDENTIAL_ENV_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def validate_alias(value: str, *, field_name: str = "alias") -> str:
    if not isinstance(value, str) or ALIAS_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{field_name} must match {ALIAS_PATTERN.pattern}")
    return value


def freeze_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType({key: freeze_value(item) for key, item in value.items()})


def freeze_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return freeze_mapping(value)
    if isinstance(value, (list, tuple)):
        return tuple(freeze_value(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze_value(item) for item in value)
    return value


def _freeze_field(instance: Any, name: str) -> None:
    object.__setattr__(instance, name, freeze_value(getattr(instance, name)))


def _require_positive(value: int | float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric")
    if not math.isfinite(float(value)) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")


def to_primitive(value: Any) -> Any:
    """Return only JSON-compatible primitives, with deterministic set ordering."""

    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: to_primitive(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {
            (key.value if isinstance(key, Enum) else str(key)): to_primitive(item)
            for key, item in value.items()
        }
    if isinstance(value, (tuple, list)):
        return [to_primitive(item) for item in value]
    if isinstance(value, (set, frozenset)):
        converted = [to_primitive(item) for item in value]
        return sorted(converted, key=lambda item: str(item))
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite numbers are not serializable")
        return value
    raise TypeError(f"unsupported configuration value type: {type(value).__name__}")


class LogicalRole(str, Enum):
    PARENT_ORCHESTRATOR = "parent_orchestrator"
    DOMAIN_ORCHESTRATOR = "domain_orchestrator"
    IMPLEMENTATION_WORKER = "implementation_worker"
    TEST_WORKER = "test_worker"
    STANDARD_REVIEWER = "standard_reviewer"
    CRITICAL_REVIEWER = "critical_reviewer"
    INTEGRATION_INVESTIGATOR = "integration_investigator"
    RELEASE_MANAGER = "release_manager"


class Capability(str, Enum):
    ORCHESTRATION_COMPLEX = "orchestration_complex"
    ORCHESTRATION_STANDARD = "orchestration_standard"
    BACKEND_STANDARD = "backend_standard"
    BACKEND_COMPLEX = "backend_complex"
    FRONTEND_SIMPLE = "frontend_simple"
    FRONTEND_COMPLEX = "frontend_complex"
    MECHANICAL = "mechanical"
    DOCUMENTATION = "documentation"
    TEST_GENERATION = "test_generation"
    DEBUGGING = "debugging"
    MIGRATION_SENSITIVE = "migration_sensitive"
    CONCURRENCY_SENSITIVE = "concurrency_sensitive"
    SECURITY_SENSITIVE = "security_sensitive"
    INFRASTRUCTURE_STANDARD = "infrastructure_standard"
    INFRASTRUCTURE_SENSITIVE = "infrastructure_sensitive"


class EngineKind(str, Enum):
    MOCK = "mock"
    CODEX_CLI = "codex_cli"
    CLAUDE_CODE = "claude_code"
    OPENCODE = "opencode"
    DIRECT_API = "direct_api"


class ProviderFamily(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    DEEPSEEK = "deepseek"
    LOCAL_MOCK = "local_mock"
    OTHER = "other"


class BillingMode(str, Enum):
    SUBSCRIPTION = "subscription"
    API = "api"


class AuthenticationKind(str, Enum):
    NONE = "none"
    LOCAL_ACCOUNT = "local_account"
    ENVIRONMENT = "environment"


class TaskRisk(str, Enum):
    ORDINARY = "ordinary"
    HIGH_RISK = "high_risk"


class ShadowCostBasis(str, Enum):
    PER_EXECUTION = "per_execution"
    PER_ACTIVE_MINUTE = "per_active_minute"
    PER_ACTIVE_HOUR = "per_active_hour"


class QualificationStatus(str, Enum):
    UNASSESSED = "unassessed"
    PROVISIONAL = "provisional"
    QUALIFIED = "qualified"
    DISQUALIFIED = "disqualified"


class CandidateActivation(str, Enum):
    NORMAL = "normal"
    FALLBACK_ONLY = "fallback_only"
    ESCALATION_ONLY = "escalation_only"


class FallbackCondition(str, Enum):
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    MISCONFIGURED = "misconfigured"
    CIRCUIT_OPEN = "circuit_open"
    TRANSIENT_FAILURE = "transient_failure"
    TIMEOUT = "timeout"
    CAPACITY_EXHAUSTED = "capacity_exhausted"
    BILLING_UNAVAILABLE = "billing_unavailable"
    QUALIFICATION_UNAVAILABLE = "qualification_unavailable"


class RetryableFailureKind(str, Enum):
    PROVIDER_TRANSIENT = "provider_transient"
    TIMEOUT = "timeout"


class ExhaustedBehavior(str, Enum):
    PROVIDER_WAIT = "provider_wait"
    BLOCK = "block"
    ESCALATE = "escalate"


class EnvironmentValueType(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    STRING_ARRAY = "string_array"


class ReloadFailureBehavior(str, Enum):
    PAUSE_NEW_DISPATCH = "pause_new_dispatch"


@dataclass(frozen=True)
class ReloadConfig:
    enabled: bool
    failure_behavior: ReloadFailureBehavior


@dataclass(frozen=True)
class RuntimeLimits:
    provider_timeout_seconds_default: float
    provider_timeout_seconds_max: float
    integration_git_timeout_seconds: float
    context_max_bytes: int
    max_output_bytes: int
    cancellation_grace_seconds: float

    def __post_init__(self) -> None:
        for field in fields(self):
            _require_positive(getattr(self, field.name), field.name)
        if self.provider_timeout_seconds_default > self.provider_timeout_seconds_max:
            raise ValueError("provider timeout default must not exceed maximum")


@dataclass(frozen=True)
class RuntimeConcurrency:
    global_limit: int
    implementation: int
    review: int
    per_role: Mapping[LogicalRole, int]
    per_engine: Mapping[str, int]
    per_provider: Mapping[str, int]

    def __post_init__(self) -> None:
        for name in ("global_limit", "implementation", "review"):
            _require_positive(getattr(self, name), name)
        for name in ("per_role", "per_engine", "per_provider"):
            _freeze_field(self, name)
            for limit in getattr(self, name).values():
                _require_positive(limit, name)


@dataclass(frozen=True)
class RuntimeConfig:
    reload: ReloadConfig
    limits: RuntimeLimits
    concurrency: RuntimeConcurrency


@dataclass(frozen=True)
class EngineEnvironment:
    inherit_allowlist: tuple[str, ...]

    def __post_init__(self) -> None:
        _freeze_field(self, "inherit_allowlist")


@dataclass(frozen=True)
class EngineConfig:
    enabled: bool
    kind: EngineKind
    adapter: str
    command: tuple[str, ...]
    supported_provider_families: frozenset[ProviderFamily]
    supported_billing_modes: frozenset[BillingMode]
    max_concurrency: int | None
    version_constraint: str | None
    environment: EngineEnvironment

    def __post_init__(self) -> None:
        for name in ("command", "supported_provider_families", "supported_billing_modes"):
            _freeze_field(self, name)
        if self.max_concurrency is not None:
            _require_positive(self.max_concurrency, "max_concurrency")


@dataclass(frozen=True)
class AuthenticationConfig:
    kind: AuthenticationKind
    credential_env_refs: tuple[str, ...]

    def __post_init__(self) -> None:
        _freeze_field(self, "credential_env_refs")
        refs = self.credential_env_refs
        if self.kind in {AuthenticationKind.NONE, AuthenticationKind.LOCAL_ACCOUNT} and refs:
            raise ValueError(f"{self.kind.value} authentication forbids credential references")
        if self.kind is AuthenticationKind.ENVIRONMENT and not refs:
            raise ValueError("environment authentication requires credential references")
        if any(CREDENTIAL_ENV_PATTERN.fullmatch(ref) is None for ref in refs):
            raise ValueError("credential reference has invalid syntax")
        if len(refs) != len(set(refs)):
            raise ValueError("credential references must be unique")


@dataclass(frozen=True)
class CapacityShadowCost:
    basis: ShadowCostBasis
    amount_usd: float

    def __post_init__(self) -> None:
        _require_positive(self.amount_usd, "amount_usd")


@dataclass(frozen=True)
class BillingModeConfig:
    enabled: bool
    auth: AuthenticationConfig
    capacity_shadow_cost: CapacityShadowCost | None


@dataclass(frozen=True)
class BillingConfig:
    default_mode: BillingMode
    modes: Mapping[BillingMode, BillingModeConfig]

    def __post_init__(self) -> None:
        _freeze_field(self, "modes")
        if self.default_mode not in self.modes:
            raise ValueError("default billing mode must be declared")


@dataclass(frozen=True)
class ProviderConfig:
    enabled: bool
    family: ProviderFamily
    display_name: str
    independence_group: str
    optional: bool
    vendor_namespace: str | None
    billing: BillingConfig


@dataclass(frozen=True)
class ModelLimits:
    context_tokens: int
    max_output_tokens: int

    def __post_init__(self) -> None:
        _require_positive(self.context_tokens, "context_tokens")
        _require_positive(self.max_output_tokens, "max_output_tokens")


@dataclass(frozen=True)
class ModelEconomics:
    api_input_usd_per_million_tokens: float | None
    api_output_usd_per_million_tokens: float | None

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if value is not None:
                _require_positive(value, field.name)


@dataclass(frozen=True)
class QualificationMetadata:
    status: QualificationStatus
    benchmark_suite: str | None
    evidence_ref: str | None
    measured_at: str | None
    expires_at: str | None


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    native_model_id: str
    enabled: bool
    capabilities: frozenset[Capability]
    allowed_risks: frozenset[TaskRisk]
    limits: ModelLimits
    economics: ModelEconomics
    qualification: QualificationMetadata

    def __post_init__(self) -> None:
        _freeze_field(self, "capabilities")
        _freeze_field(self, "allowed_risks")


@dataclass(frozen=True)
class ProjectPolicy:
    provider_allowlist: frozenset[str]
    required_capabilities_by_role: Mapping[LogicalRole, frozenset[Capability]]

    def __post_init__(self) -> None:
        _freeze_field(self, "provider_allowlist")
        _freeze_field(self, "required_capabilities_by_role")


@dataclass(frozen=True)
class ProjectsConfig:
    defaults: ProjectPolicy
    entries: Mapping[str, ProjectPolicy]

    def __post_init__(self) -> None:
        _freeze_field(self, "entries")


@dataclass(frozen=True)
class IndependenceFloor:
    require_different_independence_group: bool

    def __post_init__(self) -> None:
        if self.require_different_independence_group is not True:
            raise ValueError("review independence floor cannot be disabled")


@dataclass(frozen=True)
class ReviewerIndependencePolicy:
    compare_against_roles: frozenset[LogicalRole]
    require_different_provider_alias: bool
    require_different_model_alias: bool
    require_different_engine_alias: bool

    def __post_init__(self) -> None:
        _freeze_field(self, "compare_against_roles")


@dataclass(frozen=True)
class ReviewIndependenceConfig:
    immutable_floor: IndependenceFloor
    standard_reviewer: ReviewerIndependencePolicy
    critical_reviewer: ReviewerIndependencePolicy


@dataclass(frozen=True)
class SelectionPolicy:
    strategy: str
    candidate_order: tuple[str, ...]
    fallback_on: frozenset[FallbackCondition]
    on_exhausted: ExhaustedBehavior

    def __post_init__(self) -> None:
        _freeze_field(self, "candidate_order")
        _freeze_field(self, "fallback_on")
        if self.strategy != "ordered":
            raise ValueError("only ordered selection is supported")


@dataclass(frozen=True)
class RetryPolicy:
    max_invocations_per_candidate: int
    max_candidate_switches: int
    max_total_invocations: int
    retryable_failure_kinds: frozenset[RetryableFailureKind]

    def __post_init__(self) -> None:
        _require_positive(self.max_invocations_per_candidate, "max_invocations_per_candidate")
        if isinstance(self.max_candidate_switches, bool) or self.max_candidate_switches < 0:
            raise ValueError("max_candidate_switches must be a non-negative integer")
        _require_positive(self.max_total_invocations, "max_total_invocations")
        _freeze_field(self, "retryable_failure_kinds")


@dataclass(frozen=True)
class CandidateConfig:
    enabled: bool
    engine: str
    model: str
    billing_mode: BillingMode
    activation: CandidateActivation
    allowed_risks: frozenset[TaskRisk]
    required_capabilities: frozenset[Capability]
    timeout_seconds: float
    qualification_required: bool

    def __post_init__(self) -> None:
        _freeze_field(self, "allowed_risks")
        _freeze_field(self, "required_capabilities")
        _require_positive(self.timeout_seconds, "timeout_seconds")


@dataclass(frozen=True)
class RolePolicy:
    enabled: bool
    required_at_startup: bool
    required_capabilities: frozenset[Capability]
    allowed_risks: frozenset[TaskRisk]
    timeout_seconds: float
    selection: SelectionPolicy
    retries: RetryPolicy
    candidates: Mapping[str, CandidateConfig]

    def __post_init__(self) -> None:
        for name in ("required_capabilities", "allowed_risks", "candidates"):
            _freeze_field(self, name)
        _require_positive(self.timeout_seconds, "timeout_seconds")


@dataclass(frozen=True)
class FutureRoutingFeature:
    enabled: bool
    minimum_samples: int | None
    maximum_evidence_age_seconds: float | None

    def __post_init__(self) -> None:
        if self.enabled:
            raise ValueError("future routing features are disabled in config version 1")
        if self.minimum_samples is not None:
            _require_positive(self.minimum_samples, "minimum_samples")
        if self.maximum_evidence_age_seconds is not None:
            _require_positive(self.maximum_evidence_age_seconds, "maximum_evidence_age_seconds")


@dataclass(frozen=True)
class FutureRoutingConfig:
    benchmark_qualification: FutureRoutingFeature
    expected_cost_per_accepted_task: FutureRoutingFeature


@dataclass(frozen=True)
class EnvironmentOverrideDeclaration:
    path: str
    type: EnvironmentValueType


@dataclass(frozen=True)
class ControlPlaneConfig:
    config_version: int
    configuration_id: str
    runtime: RuntimeConfig
    environment_overrides: Mapping[str, EnvironmentOverrideDeclaration]
    engines: Mapping[str, EngineConfig]
    providers: Mapping[str, ProviderConfig]
    models: Mapping[str, ModelConfig]
    projects: ProjectsConfig
    review_independence: ReviewIndependenceConfig
    roles: Mapping[LogicalRole, RolePolicy]
    future_routing: FutureRoutingConfig

    def __post_init__(self) -> None:
        if self.config_version != CONFIG_VERSION:
            raise ValueError("unsupported configuration version")
        for name in ("environment_overrides", "engines", "providers", "models", "roles"):
            _freeze_field(self, name)


@dataclass(frozen=True)
class RuntimeOverrideDocument:
    override_version: int
    revision: int
    actor: str
    reason: str
    created_at: str
    expires_at: str | None
    patch: Mapping[str, Any]

    def __post_init__(self) -> None:
        if self.override_version != 1:
            raise ValueError("unsupported runtime override version")
        _require_positive(self.revision, "revision")
        _freeze_field(self, "patch")


@dataclass(frozen=True)
class LoadedLayerSources:
    defaults_version: str
    base_path: str
    profile_name: str | None
    profile_path: str | None
    environment_override_names: tuple[str, ...]
    runtime_override_path: str | None
    runtime_override_revision: int | None
    runtime_override_applied: bool

    def __post_init__(self) -> None:
        _freeze_field(self, "environment_override_names")


@dataclass(frozen=True)
class ConfigDiagnostic:
    code: str
    path: str
    message: str


@dataclass(frozen=True)
class LoadedConfiguration:
    config: ControlPlaneConfig
    sources: LoadedLayerSources
    diagnostics: tuple[ConfigDiagnostic, ...]

    def __post_init__(self) -> None:
        _freeze_field(self, "diagnostics")
