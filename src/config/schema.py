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
PROJECT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_alias(value: str, *, field_name: str = "alias") -> str:
    if not isinstance(value, str) or ALIAS_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{field_name} must match {ALIAS_PATTERN.pattern}")
    return value


def validate_project_id(value: str) -> str:
    if not isinstance(value, str) or PROJECT_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"project_id must match {PROJECT_ID_PATTERN.pattern}")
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


def _require_non_negative_integer(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _require_positive_integer(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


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
    COOLDOWN = "cooldown"
    CIRCUIT_OPEN = "circuit_open"
    TRANSIENT_FAILURE = "transient_failure"
    TIMEOUT = "timeout"
    CAPACITY_EXHAUSTED = "capacity_exhausted"
    BILLING_UNAVAILABLE = "billing_unavailable"
    QUALIFICATION_UNAVAILABLE = "qualification_unavailable"
    ADAPTER_UNAVAILABLE = "adapter_unavailable"
    PROJECT_DISALLOWED = "project_disallowed"
    RISK_DISALLOWED = "risk_disallowed"
    CAPABILITY_MISMATCH = "capability_mismatch"
    INDEPENDENCE_CONFLICT = "independence_conflict"
    ENGINE_PROVIDER_MISMATCH = "engine_provider_mismatch"
    BILLING_MODE_UNSUPPORTED = "billing_mode_unsupported"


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


class LifecycleRole(str, Enum):
    IMPLEMENT = "implement"
    REVISE = "revise"
    REVIEW = "review"


class AvailabilityStatus(str, Enum):
    READY = "ready"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    MISCONFIGURED = "misconfigured"
    COOLDOWN = "cooldown"
    CIRCUIT_OPEN = "circuit_open"
    CAPACITY_EXHAUSTED = "capacity_exhausted"


class RoutingReasonCode(str, Enum):
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    MISCONFIGURED = "misconfigured"
    COOLDOWN = "cooldown"
    CIRCUIT_OPEN = "circuit_open"
    BILLING_UNAVAILABLE = "billing_unavailable"
    ADAPTER_UNAVAILABLE = "adapter_unavailable"
    TRANSIENT_FAILURE = "transient_failure"
    TIMEOUT = "timeout"
    CAPACITY_EXHAUSTED = "capacity_exhausted"
    QUALIFICATION_UNAVAILABLE = "qualification_unavailable"
    PROJECT_DISALLOWED = "project_disallowed"
    RISK_DISALLOWED = "risk_disallowed"
    CAPABILITY_MISMATCH = "capability_mismatch"
    INDEPENDENCE_CONFLICT = "independence_conflict"
    ENGINE_PROVIDER_MISMATCH = "engine_provider_mismatch"
    BILLING_MODE_UNSUPPORTED = "billing_mode_unsupported"
    ACTIVATION_NOT_SATISFIED = "activation_not_satisfied"
    RETRY_LIMIT_EXHAUSTED = "retry_limit_exhausted"
    CANDIDATE_SWITCH_LIMIT_EXHAUSTED = "candidate_switch_limit_exhausted"
    TOTAL_INVOCATION_LIMIT_EXHAUSTED = "total_invocation_limit_exhausted"
    UNCERTAIN_PRIOR_INVOCATION = "uncertain_prior_invocation"


class CandidateEvaluationOutcome(str, Enum):
    SELECTED = "selected"
    REJECTED = "rejected"
    NOT_REACHED = "not_reached"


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


class IntegrationMode(str, Enum):
    LOCAL_FF = "local_ff"
    PULL_REQUEST = "pull_request"


@dataclass(frozen=True)
class ProjectPolicy:
    provider_allowlist: frozenset[str]
    required_capabilities_by_role: Mapping[LogicalRole, frozenset[Capability]]
    integration_mode: IntegrationMode = IntegrationMode.LOCAL_FF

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
    timeout_seconds: float | None
    qualification_required: bool

    def __post_init__(self) -> None:
        _freeze_field(self, "allowed_risks")
        _freeze_field(self, "required_capabilities")
        if self.timeout_seconds is not None:
            _require_positive(self.timeout_seconds, "timeout_seconds")


@dataclass(frozen=True)
class RolePolicy:
    enabled: bool
    required_at_startup: bool
    required_capabilities: frozenset[Capability]
    allowed_risks: frozenset[TaskRisk]
    timeout_seconds: float | None
    selection: SelectionPolicy
    retries: RetryPolicy
    candidates: Mapping[str, CandidateConfig]

    def __post_init__(self) -> None:
        for name in ("required_capabilities", "allowed_risks", "candidates"):
            _freeze_field(self, name)
        if self.timeout_seconds is not None:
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
    base_sha256: str | None = None
    profile_sha256: str | None = None
    runtime_override_sha256: str | None = None
    environment_overrides: tuple["AppliedEnvironmentOverride", ...] = ()
    runtime_override_metadata: "RuntimeOverrideMetadata | None" = None

    def __post_init__(self) -> None:
        _freeze_field(self, "environment_override_names")
        _freeze_field(self, "environment_overrides")


@dataclass(frozen=True)
class AppliedEnvironmentOverride:
    """Safe, declared override fact; credential environment references are never values here."""

    name: str
    target_path: str
    parsed_value: Any

    def __post_init__(self) -> None:
        if CREDENTIAL_ENV_PATTERN.fullmatch(self.name) is None:
            raise ValueError("environment override name has invalid syntax")
        if not isinstance(self.target_path, str) or not self.target_path.startswith("/"):
            raise ValueError("environment override target_path must be a JSON pointer")
        _freeze_field(self, "parsed_value")


@dataclass(frozen=True)
class RuntimeOverrideMetadata:
    """Redacted operational metadata for one loaded runtime override revision."""

    actor: str
    created_at: str
    expires_at: str | None
    reason_sha256: str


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


@dataclass(frozen=True)
class ContributorIdentity:
    """Authoritative identity copied from a previously persisted execution fact."""

    snapshot_id: str
    logical_role: LogicalRole
    engine_alias: str
    provider_alias: str
    independence_group: str
    model_alias: str

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot_id, str) or not self.snapshot_id:
            raise ValueError("snapshot_id must be a non-empty string")
        for name in ("engine_alias", "provider_alias", "independence_group", "model_alias"):
            validate_alias(getattr(self, name), field_name=name)
        if not isinstance(self.logical_role, LogicalRole):
            raise ValueError("logical_role must be a LogicalRole")

    @classmethod
    def from_selected_target(
        cls,
        snapshot_id: str,
        target: "SelectedExecutionTarget",
    ) -> "ContributorIdentity":
        return cls(
            snapshot_id=snapshot_id,
            logical_role=target.logical_role,
            engine_alias=target.engine_alias,
            provider_alias=target.provider_alias,
            independence_group=target.independence_group,
            model_alias=target.model_alias,
        )


@dataclass(frozen=True)
class PriorFailure:
    candidate_alias: str
    failure_kind: RoutingReasonCode
    candidate_invocation_number: int
    candidate_index: int
    known_terminal: bool

    def __post_init__(self) -> None:
        validate_alias(self.candidate_alias, field_name="candidate_alias")
        if not isinstance(self.failure_kind, RoutingReasonCode):
            raise ValueError("failure_kind must be a RoutingReasonCode")
        _require_positive_integer(self.candidate_invocation_number, "candidate_invocation_number")
        _require_non_negative_integer(self.candidate_index, "candidate_index")
        if type(self.known_terminal) is not bool:
            raise ValueError("known_terminal must be a boolean")


@dataclass(frozen=True)
class RetryContext:
    candidate_invocation_counts: Mapping[str, int]
    candidate_switch_count: int
    total_invocation_count: int

    def __post_init__(self) -> None:
        _freeze_field(self, "candidate_invocation_counts")
        for alias, count in self.candidate_invocation_counts.items():
            validate_alias(alias, field_name="candidate alias")
            _require_non_negative_integer(count, f"candidate invocation count for {alias}")
        _require_non_negative_integer(self.candidate_switch_count, "candidate_switch_count")
        _require_non_negative_integer(self.total_invocation_count, "total_invocation_count")


@dataclass(frozen=True)
class ExecutionRoutingRequest:
    routing_request_version: int
    execution_id: str
    project_id: str
    logical_role: LogicalRole
    lifecycle_role: LifecycleRole
    risk: TaskRisk
    required_capabilities: frozenset[Capability]
    contributors: tuple[ContributorIdentity, ...]
    prior_failures: tuple[PriorFailure, ...]
    escalation_authorized: bool
    retry_context: RetryContext

    def __post_init__(self) -> None:
        if type(self.routing_request_version) is not int or self.routing_request_version != 1:
            raise ValueError("unsupported routing request version")
        if not isinstance(self.execution_id, str) or not self.execution_id:
            raise ValueError("execution_id must be a non-empty string")
        validate_project_id(self.project_id)
        for name in ("required_capabilities", "contributors", "prior_failures"):
            _freeze_field(self, name)
        if not isinstance(self.logical_role, LogicalRole):
            raise ValueError("logical_role must be a LogicalRole")
        if not isinstance(self.lifecycle_role, LifecycleRole):
            raise ValueError("lifecycle_role must be a LifecycleRole")
        if not isinstance(self.risk, TaskRisk):
            raise ValueError("risk must be a TaskRisk")
        if any(not isinstance(item, Capability) for item in self.required_capabilities):
            raise ValueError("required_capabilities must contain only Capability values")
        if any(not isinstance(item, ContributorIdentity) for item in self.contributors):
            raise ValueError("contributors must contain only ContributorIdentity values")
        if any(not isinstance(item, PriorFailure) for item in self.prior_failures):
            raise ValueError("prior_failures must contain only PriorFailure values")
        if not isinstance(self.retry_context, RetryContext):
            raise ValueError("retry_context must be a RetryContext")
        if type(self.escalation_authorized) is not bool:
            raise ValueError("escalation_authorized must be a boolean")


@dataclass(frozen=True)
class AvailabilityRecord:
    status: AvailabilityStatus
    reason_code: RoutingReasonCode | None = None
    retry_at: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, AvailabilityStatus):
            raise ValueError("status must be an AvailabilityStatus")
        if self.reason_code is not None and not isinstance(self.reason_code, RoutingReasonCode):
            raise ValueError("reason_code must be a RoutingReasonCode")
        if self.status is AvailabilityStatus.READY:
            if self.reason_code is not None or self.retry_at is not None:
                raise ValueError("ready availability cannot carry a reason or retry time")
        if self.retry_at is not None and (not isinstance(self.retry_at, str) or not self.retry_at):
            raise ValueError("retry_at must be a non-empty supplied value")


@dataclass(frozen=True)
class AvailabilityView:
    engines: Mapping[str, AvailabilityRecord]
    providers: Mapping[str, AvailabilityRecord]
    models: Mapping[str, AvailabilityRecord]
    adapters: Mapping[str, AvailabilityRecord]

    def __post_init__(self) -> None:
        for name in ("engines", "providers", "models", "adapters"):
            _freeze_field(self, name)
            for alias, record in getattr(self, name).items():
                validate_alias(alias, field_name=f"{name} alias")
                if not isinstance(record, AvailabilityRecord):
                    raise ValueError(f"{name} must contain only AvailabilityRecord values")


@dataclass(frozen=True)
class AdapterCapabilityView:
    """Installed adapter implementation aliases, without adapter instances or SDK imports."""

    aliases: frozenset[str]

    def __post_init__(self) -> None:
        _freeze_field(self, "aliases")
        for alias in self.aliases:
            validate_alias(alias, field_name="adapter alias")

    def supports(self, adapter_alias: str) -> bool:
        return adapter_alias in self.aliases


@dataclass(frozen=True)
class CandidateEvaluation:
    candidate_alias: str
    candidate_index: int
    outcome: CandidateEvaluationOutcome
    reason_codes: tuple[RoutingReasonCode, ...]
    retry_at: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_alias(self.candidate_alias, field_name="candidate_alias")
        _require_non_negative_integer(self.candidate_index, "candidate_index")
        if not isinstance(self.outcome, CandidateEvaluationOutcome):
            raise ValueError("outcome must be a CandidateEvaluationOutcome")
        _freeze_field(self, "reason_codes")
        _freeze_field(self, "retry_at")
        if any(not isinstance(item, RoutingReasonCode) for item in self.reason_codes):
            raise ValueError("reason_codes must contain only RoutingReasonCode values")
        if len(self.reason_codes) != len(set(self.reason_codes)):
            raise ValueError("candidate reason codes must be unique")
        if tuple(sorted(self.reason_codes, key=lambda item: item.value)) != self.reason_codes:
            raise ValueError("candidate reason codes must be deterministically ordered")
        if tuple(sorted(set(self.retry_at))) != self.retry_at:
            raise ValueError("candidate retry times must be unique and ordered")


@dataclass(frozen=True)
class SelectedExecutionTarget:
    logical_role: LogicalRole
    candidate_alias: str
    candidate_index: int
    engine_alias: str
    engine_kind: EngineKind
    adapter_alias: str
    provider_alias: str
    provider_family: ProviderFamily
    independence_group: str
    model_alias: str
    native_model_id: str
    billing_mode: BillingMode
    timeout_seconds: float
    credential_env_refs: tuple[str, ...]
    subscription_capacity_shadow_cost: CapacityShadowCost | None
    effective_required_capabilities: frozenset[Capability]
    risk: TaskRisk
    candidate_evaluation: tuple[CandidateEvaluation, ...]

    def __post_init__(self) -> None:
        for name in (
            "candidate_alias",
            "engine_alias",
            "adapter_alias",
            "provider_alias",
            "independence_group",
            "model_alias",
        ):
            validate_alias(getattr(self, name), field_name=name)
        _require_non_negative_integer(self.candidate_index, "candidate_index")
        _require_positive(self.timeout_seconds, "timeout_seconds")
        for name in (
            "credential_env_refs",
            "effective_required_capabilities",
            "candidate_evaluation",
        ):
            _freeze_field(self, name)


@dataclass(frozen=True)
class RouteExhaustedDecision:
    logical_role: LogicalRole
    on_exhausted_action: ExhaustedBehavior
    candidate_evaluation: tuple[CandidateEvaluation, ...]
    effective_required_capabilities: frozenset[Capability]
    project_allowlist: frozenset[str]
    recovery_required: bool = False

    def __post_init__(self) -> None:
        for name in (
            "candidate_evaluation",
            "effective_required_capabilities",
            "project_allowlist",
        ):
            _freeze_field(self, name)


@dataclass(frozen=True)
class PreflightProviderRoute:
    provider_alias: str
    billing_mode: BillingMode
    auth_kind: AuthenticationKind
    credential_env_refs: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_alias(self.provider_alias, field_name="provider_alias")
        _freeze_field(self, "credential_env_refs")


@dataclass(frozen=True)
class PreflightPlan:
    adapters: tuple[str, ...]
    engines: tuple[str, ...]
    provider_routes: tuple[PreflightProviderRoute, ...]
    required_startup_roles: tuple[LogicalRole, ...]

    def __post_init__(self) -> None:
        for name in ("adapters", "engines", "provider_routes", "required_startup_roles"):
            _freeze_field(self, name)


@dataclass(frozen=True)
class RoleReadiness:
    logical_role: LogicalRole
    required_at_startup: bool
    available: bool
    candidate_evaluation: tuple[CandidateEvaluation, ...]

    def __post_init__(self) -> None:
        _freeze_field(self, "candidate_evaluation")


@dataclass(frozen=True)
class OperationalReadinessReport:
    ready: bool
    roles: tuple[RoleReadiness, ...]
    errors: tuple[ConfigDiagnostic, ...]

    def __post_init__(self) -> None:
        _freeze_field(self, "roles")
        _freeze_field(self, "errors")


ResolutionResult = SelectedExecutionTarget | RouteExhaustedDecision
