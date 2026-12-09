"""Strict primitive-to-schema conversion and cross-catalog validation."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, TypeVar

from .schema import (
    CONFIG_VERSION,
    AuthenticationConfig,
    AuthenticationKind,
    BillingConfig,
    BillingMode,
    BillingModeConfig,
    CandidateActivation,
    CandidateConfig,
    Capability,
    CapacityShadowCost,
    ConfigDiagnostic,
    ControlPlaneConfig,
    EngineConfig,
    EngineEnvironment,
    EngineKind,
    EnvironmentOverrideDeclaration,
    EnvironmentValueType,
    ExhaustedBehavior,
    FallbackCondition,
    FutureRoutingConfig,
    FutureRoutingFeature,
    IndependenceFloor,
    LogicalRole,
    ModelConfig,
    ModelEconomics,
    ModelLimits,
    IntegrationMode,
    ProjectPolicy,
    ProjectsConfig,
    ProviderConfig,
    ProviderFamily,
    QualificationMetadata,
    QualificationStatus,
    ReloadConfig,
    ReloadFailureBehavior,
    RetryPolicy,
    RetryableFailureKind,
    ReviewIndependenceConfig,
    ReviewerIndependencePolicy,
    RolePolicy,
    RuntimeConcurrency,
    RuntimeConfig,
    RuntimeLimits,
    SelectionPolicy,
    ShadowCostBasis,
    TaskRisk,
    validate_alias,
)


class ConfigError(ValueError):
    """A redacted, stable configuration error."""

    def __init__(
        self,
        code: str,
        path: str,
        message: str,
        *,
        errors: tuple[ConfigDiagnostic, ...] | None = None,
    ) -> None:
        self.code = code
        self.path = path
        self.message = message
        self.errors = errors or (ConfigDiagnostic(code, path, message),)
        super().__init__(f"{code} {path}: {message}")


T = TypeVar("T")
_PROJECT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ENV_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def _error(code: str, path: str, message: str) -> None:
    raise ConfigError(code, path, message)


def _mapping(
    value: Any,
    path: str,
    required: set[str],
    optional: set[str] | None = None,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _error("CFG_TYPE", path, "expected a mapping")
    if any(not isinstance(key, str) for key in value):
        _error("CFG_TYPE", path, "mapping keys must be strings")
    optional = optional or set()
    actual = set(value)
    unknown = sorted(actual - required - optional)
    if unknown:
        _error("CFG_UNKNOWN_FIELD", f"{path}.{unknown[0]}", "unknown field")
    missing = sorted(required - actual)
    if missing:
        _error("CFG_MISSING_FIELD", f"{path}.{missing[0]}", "required field is missing")
    return value


def _list(value: Any, path: str) -> Sequence[Any]:
    if not isinstance(value, list):
        _error("CFG_TYPE", path, "expected a list")
    return value


def _string(value: Any, path: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        _error("CFG_TYPE", path, "expected a non-empty string")
    return value


def _optional_string(value: Any, path: str) -> str | None:
    if value is None:
        return None
    return _string(value, path)


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        _error("CFG_TYPE", path, "expected a boolean")
    return value


def _integer(value: Any, path: str, *, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        _error("CFG_NUMERIC_BOUND", path, f"expected an integer >= {minimum}")
    return value


def _number(value: Any, path: str, *, positive: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _error("CFG_TYPE", path, "expected a number")
    number = float(value)
    if not math.isfinite(number):
        _error("CFG_NONFINITE_NUMBER", path, "number must be finite")
    if positive and number <= 0:
        _error("CFG_NUMERIC_BOUND", path, "number must be positive")
    return number


def _optional_number(value: Any, path: str) -> float | None:
    if value is None:
        return None
    return _number(value, path)


def _enum(enum_type: type[T], value: Any, path: str) -> T:
    if not isinstance(value, str):
        _error("CFG_ENUM", path, "expected an enum string")
    try:
        return enum_type(value)  # type: ignore[call-arg]
    except ValueError:
        _error("CFG_ENUM", path, "unknown enum value")


def _alias(value: Any, path: str) -> str:
    value = _string(value, path)
    try:
        return validate_alias(value)
    except ValueError:
        _error("CFG_ALIAS", path, "invalid internal alias")


def _alias_keyed_mapping(value: Any, path: str) -> Mapping[str, Any]:
    mapping = _mapping(value, path, set(), set(value) if isinstance(value, Mapping) else set())
    for key in sorted(mapping):
        _alias(key, f"{path}.{key}")
    return mapping


def _unique_strings(value: Any, path: str, *, aliases: bool = False) -> tuple[str, ...]:
    result = tuple(
        _alias(item, f"{path}[{index}]") if aliases else _string(item, f"{path}[{index}]")
        for index, item in enumerate(_list(value, path))
    )
    if len(result) != len(set(result)):
        _error("CFG_DUPLICATE_LIST_VALUE", path, "list values must be unique")
    return result


def _enum_set(enum_type: type[T], value: Any, path: str) -> frozenset[T]:
    result = tuple(_enum(enum_type, item, f"{path}[{i}]") for i, item in enumerate(_list(value, path)))
    if len(result) != len(set(result)):
        _error("CFG_DUPLICATE_LIST_VALUE", path, "list values must be unique")
    return frozenset(result)


def _authentication(value: Any, path: str) -> AuthenticationConfig:
    value = _mapping(value, path, {"kind", "credential_env_refs"})
    refs = _unique_strings(value["credential_env_refs"], f"{path}.credential_env_refs")
    for index, ref in enumerate(refs):
        if _ENV_PATTERN.fullmatch(ref) is None:
            _error("CFG_CREDENTIAL_REF", f"{path}.credential_env_refs[{index}]", "invalid credential environment reference")
    try:
        return AuthenticationConfig(
            kind=_enum(AuthenticationKind, value["kind"], f"{path}.kind"),
            credential_env_refs=refs,
        )
    except ValueError as exc:
        _error("CFG_AUTH_INVARIANT", path, str(exc))


def _shadow_cost(value: Any, path: str) -> CapacityShadowCost | None:
    if value is None:
        return None
    value = _mapping(value, path, {"basis", "amount_usd"})
    return CapacityShadowCost(
        basis=_enum(ShadowCostBasis, value["basis"], f"{path}.basis"),
        amount_usd=_number(value["amount_usd"], f"{path}.amount_usd"),
    )


def _runtime(value: Any, path: str) -> RuntimeConfig:
    value = _mapping(value, path, {"reload", "limits", "concurrency"})
    reload_value = _mapping(value["reload"], f"{path}.reload", {"enabled", "failure_behavior"})
    limits = _mapping(
        value["limits"],
        f"{path}.limits",
        {
            "provider_timeout_seconds_default",
            "provider_timeout_seconds_max",
            "integration_git_timeout_seconds",
            "context_max_bytes",
            "max_output_bytes",
            "cancellation_grace_seconds",
        },
    )
    concurrency = _mapping(
        value["concurrency"],
        f"{path}.concurrency",
        {"global", "implementation", "review", "per_role", "per_engine", "per_provider"},
    )
    per_role_raw = _mapping(concurrency["per_role"], f"{path}.concurrency.per_role", set(), set(concurrency["per_role"]) if isinstance(concurrency["per_role"], Mapping) else set())
    per_engine_raw = _alias_keyed_mapping(concurrency["per_engine"], f"{path}.concurrency.per_engine")
    per_provider_raw = _alias_keyed_mapping(concurrency["per_provider"], f"{path}.concurrency.per_provider")
    result = RuntimeConfig(
        reload=ReloadConfig(
            enabled=_boolean(reload_value["enabled"], f"{path}.reload.enabled"),
            failure_behavior=_enum(ReloadFailureBehavior, reload_value["failure_behavior"], f"{path}.reload.failure_behavior"),
        ),
        limits=RuntimeLimits(
            provider_timeout_seconds_default=_number(limits["provider_timeout_seconds_default"], f"{path}.limits.provider_timeout_seconds_default"),
            provider_timeout_seconds_max=_number(limits["provider_timeout_seconds_max"], f"{path}.limits.provider_timeout_seconds_max"),
            integration_git_timeout_seconds=_number(limits["integration_git_timeout_seconds"], f"{path}.limits.integration_git_timeout_seconds"),
            context_max_bytes=_integer(limits["context_max_bytes"], f"{path}.limits.context_max_bytes"),
            max_output_bytes=_integer(limits["max_output_bytes"], f"{path}.limits.max_output_bytes"),
            cancellation_grace_seconds=_number(limits["cancellation_grace_seconds"], f"{path}.limits.cancellation_grace_seconds"),
        ),
        concurrency=RuntimeConcurrency(
            global_limit=_integer(concurrency["global"], f"{path}.concurrency.global"),
            implementation=_integer(concurrency["implementation"], f"{path}.concurrency.implementation"),
            review=_integer(concurrency["review"], f"{path}.concurrency.review"),
            per_role={_enum(LogicalRole, key, f"{path}.concurrency.per_role.{key}"): _integer(item, f"{path}.concurrency.per_role.{key}") for key, item in per_role_raw.items()},
            per_engine={key: _integer(item, f"{path}.concurrency.per_engine.{key}") for key, item in per_engine_raw.items()},
            per_provider={key: _integer(item, f"{path}.concurrency.per_provider.{key}") for key, item in per_provider_raw.items()},
        ),
    )
    if result.limits.provider_timeout_seconds_default > result.limits.provider_timeout_seconds_max:
        _error("CFG_LIMIT_CONTRADICTION", f"{path}.limits", "default provider timeout exceeds maximum")
    return result


def _engines(value: Any, path: str) -> dict[str, EngineConfig]:
    result: dict[str, EngineConfig] = {}
    for alias, raw in _alias_keyed_mapping(value, path).items():
        item_path = f"{path}.{alias}"
        raw = _mapping(raw, item_path, {"enabled", "kind", "adapter", "command", "supported_provider_families", "supported_billing_modes", "max_concurrency", "version_constraint", "environment"})
        environment = _mapping(raw["environment"], f"{item_path}.environment", {"inherit_allowlist"})
        command = _unique_strings(raw["command"], f"{item_path}.command")
        inherit_allowlist = _unique_strings(environment["inherit_allowlist"], f"{item_path}.environment.inherit_allowlist")
        for index, name in enumerate(inherit_allowlist):
            if _ENV_PATTERN.fullmatch(name) is None:
                _error("CFG_ENV_NAME", f"{item_path}.environment.inherit_allowlist[{index}]", "invalid environment variable name")
        kind = _enum(EngineKind, raw["kind"], f"{item_path}.kind")
        if kind in {EngineKind.CODEX_CLI, EngineKind.CLAUDE_CODE, EngineKind.OPENCODE} and not command:
            _error("CFG_ENGINE_COMMAND", f"{item_path}.command", "CLI engines require a command")
        if kind in {EngineKind.MOCK, EngineKind.DIRECT_API} and command:
            _error("CFG_ENGINE_COMMAND", f"{item_path}.command", "in-process engines require an empty command")
        max_concurrency = raw["max_concurrency"]
        result[alias] = EngineConfig(
            enabled=_boolean(raw["enabled"], f"{item_path}.enabled"),
            kind=kind,
            adapter=_alias(raw["adapter"], f"{item_path}.adapter"),
            command=command,
            supported_provider_families=_enum_set(ProviderFamily, raw["supported_provider_families"], f"{item_path}.supported_provider_families"),
            supported_billing_modes=_enum_set(BillingMode, raw["supported_billing_modes"], f"{item_path}.supported_billing_modes"),
            max_concurrency=None if max_concurrency is None else _integer(max_concurrency, f"{item_path}.max_concurrency"),
            version_constraint=_optional_string(raw["version_constraint"], f"{item_path}.version_constraint"),
            environment=EngineEnvironment(inherit_allowlist),
        )
    return result


def _providers(value: Any, path: str) -> dict[str, ProviderConfig]:
    result: dict[str, ProviderConfig] = {}
    for alias, raw in _alias_keyed_mapping(value, path).items():
        item_path = f"{path}.{alias}"
        raw = _mapping(raw, item_path, {"enabled", "family", "display_name", "independence_group", "optional", "vendor_namespace", "billing"})
        billing_raw = _mapping(raw["billing"], f"{item_path}.billing", {"default_mode", "modes"})
        modes_raw = _mapping(billing_raw["modes"], f"{item_path}.billing.modes", set(), set(billing_raw["modes"]) if isinstance(billing_raw["modes"], Mapping) else set())
        modes: dict[BillingMode, BillingModeConfig] = {}
        for mode_name, mode_raw in modes_raw.items():
            mode = _enum(BillingMode, mode_name, f"{item_path}.billing.modes.{mode_name}")
            mode_path = f"{item_path}.billing.modes.{mode_name}"
            mode_raw = _mapping(mode_raw, mode_path, {"enabled", "auth", "capacity_shadow_cost"})
            modes[mode] = BillingModeConfig(
                enabled=_boolean(mode_raw["enabled"], f"{mode_path}.enabled"),
                auth=_authentication(mode_raw["auth"], f"{mode_path}.auth"),
                capacity_shadow_cost=_shadow_cost(mode_raw["capacity_shadow_cost"], f"{mode_path}.capacity_shadow_cost"),
            )
        default_mode = _enum(BillingMode, billing_raw["default_mode"], f"{item_path}.billing.default_mode")
        family = _enum(ProviderFamily, raw["family"], f"{item_path}.family")
        vendor_namespace = _optional_string(raw["vendor_namespace"], f"{item_path}.vendor_namespace")
        if family is ProviderFamily.OTHER and vendor_namespace is None:
            _error("CFG_PROVIDER_VENDOR", f"{item_path}.vendor_namespace", "other providers require a vendor namespace")
        if family is not ProviderFamily.OTHER and vendor_namespace is not None:
            _error("CFG_PROVIDER_VENDOR", f"{item_path}.vendor_namespace", "vendor namespace is only valid for other providers")
        try:
            billing = BillingConfig(default_mode=default_mode, modes=modes)
        except ValueError as exc:
            _error("CFG_BILLING_MODE", f"{item_path}.billing", str(exc))
        if not modes[default_mode].enabled:
            _error("CFG_BILLING_MODE", f"{item_path}.billing.default_mode", "default billing mode must be enabled")
        result[alias] = ProviderConfig(
            enabled=_boolean(raw["enabled"], f"{item_path}.enabled"),
            family=family,
            display_name=_string(raw["display_name"], f"{item_path}.display_name"),
            independence_group=_alias(raw["independence_group"], f"{item_path}.independence_group"),
            optional=_boolean(raw["optional"], f"{item_path}.optional"),
            vendor_namespace=vendor_namespace,
            billing=billing,
        )
    return result


def _models(value: Any, path: str) -> dict[str, ModelConfig]:
    result: dict[str, ModelConfig] = {}
    for alias, raw in _alias_keyed_mapping(value, path).items():
        item_path = f"{path}.{alias}"
        raw = _mapping(raw, item_path, {"provider", "native_model_id", "enabled", "capabilities", "allowed_risks", "limits", "economics", "qualification"})
        limits = _mapping(raw["limits"], f"{item_path}.limits", {"context_tokens", "max_output_tokens"})
        economics = _mapping(raw["economics"], f"{item_path}.economics", {"api_input_usd_per_million_tokens", "api_output_usd_per_million_tokens"})
        qualification = _mapping(raw["qualification"], f"{item_path}.qualification", {"status", "benchmark_suite", "evidence_ref", "measured_at", "expires_at"})
        def optional_cost(name: str) -> float | None:
            raw_cost = economics[name]
            return None if raw_cost is None else _number(raw_cost, f"{item_path}.economics.{name}")
        result[alias] = ModelConfig(
            provider=_alias(raw["provider"], f"{item_path}.provider"),
            native_model_id=_string(raw["native_model_id"], f"{item_path}.native_model_id"),
            enabled=_boolean(raw["enabled"], f"{item_path}.enabled"),
            capabilities=_enum_set(Capability, raw["capabilities"], f"{item_path}.capabilities"),
            allowed_risks=_enum_set(TaskRisk, raw["allowed_risks"], f"{item_path}.allowed_risks"),
            limits=ModelLimits(
                context_tokens=_integer(limits["context_tokens"], f"{item_path}.limits.context_tokens"),
                max_output_tokens=_integer(limits["max_output_tokens"], f"{item_path}.limits.max_output_tokens"),
            ),
            economics=ModelEconomics(optional_cost("api_input_usd_per_million_tokens"), optional_cost("api_output_usd_per_million_tokens")),
            qualification=QualificationMetadata(
                status=_enum(QualificationStatus, qualification["status"], f"{item_path}.qualification.status"),
                benchmark_suite=_optional_string(qualification["benchmark_suite"], f"{item_path}.qualification.benchmark_suite"),
                evidence_ref=_optional_string(qualification["evidence_ref"], f"{item_path}.qualification.evidence_ref"),
                measured_at=_optional_string(qualification["measured_at"], f"{item_path}.qualification.measured_at"),
                expires_at=_optional_string(qualification["expires_at"], f"{item_path}.qualification.expires_at"),
            ),
        )
    return result


def _project_policy(value: Any, path: str) -> ProjectPolicy:
    value = _mapping(value, path, {"provider_allowlist", "required_capabilities_by_role"},
                     {"integration_mode"})
    role_caps_raw = _mapping(value["required_capabilities_by_role"], f"{path}.required_capabilities_by_role", set(), set(value["required_capabilities_by_role"]) if isinstance(value["required_capabilities_by_role"], Mapping) else set())
    return ProjectPolicy(
        integration_mode=_enum(IntegrationMode, value.get("integration_mode", "local_ff"), f"{path}.integration_mode"),
        provider_allowlist=frozenset(_unique_strings(value["provider_allowlist"], f"{path}.provider_allowlist", aliases=True)),
        required_capabilities_by_role={
            _enum(LogicalRole, role, f"{path}.required_capabilities_by_role.{role}"): _enum_set(Capability, caps, f"{path}.required_capabilities_by_role.{role}")
            for role, caps in role_caps_raw.items()
        },
    )


def _projects(value: Any, path: str) -> ProjectsConfig:
    value = _mapping(value, path, {"defaults", "entries"})
    entries_raw = _mapping(value["entries"], f"{path}.entries", set(), set(value["entries"]) if isinstance(value["entries"], Mapping) else set())
    entries: dict[str, ProjectPolicy] = {}
    for project_id, raw in entries_raw.items():
        if not isinstance(project_id, str) or _PROJECT_PATTERN.fullmatch(project_id) is None:
            _error("CFG_PROJECT_ID", f"{path}.entries", "invalid project identifier")
        entries[project_id] = _project_policy(raw, f"{path}.entries.{project_id}")
    defaults = _project_policy(value["defaults"], f"{path}.defaults")
    if defaults.integration_mode is IntegrationMode.PULL_REQUEST:
        _error("CFG_ENUM", f"{path}.defaults.integration_mode", "pull_request must be enabled per project")
    return ProjectsConfig(defaults=defaults, entries=entries)


def _reviewer_policy(value: Any, path: str) -> ReviewerIndependencePolicy:
    value = _mapping(value, path, {"compare_against_roles", "require_different_provider_alias", "require_different_model_alias", "require_different_engine_alias"})
    return ReviewerIndependencePolicy(
        compare_against_roles=_enum_set(LogicalRole, value["compare_against_roles"], f"{path}.compare_against_roles"),
        require_different_provider_alias=_boolean(value["require_different_provider_alias"], f"{path}.require_different_provider_alias"),
        require_different_model_alias=_boolean(value["require_different_model_alias"], f"{path}.require_different_model_alias"),
        require_different_engine_alias=_boolean(value["require_different_engine_alias"], f"{path}.require_different_engine_alias"),
    )


def _review(value: Any, path: str) -> ReviewIndependenceConfig:
    value = _mapping(value, path, {"immutable_floor", "standard_reviewer", "critical_reviewer"})
    floor = _mapping(value["immutable_floor"], f"{path}.immutable_floor", {"require_different_independence_group"})
    if _boolean(floor["require_different_independence_group"], f"{path}.immutable_floor.require_different_independence_group") is not True:
        _error("CFG_REVIEW_FLOOR", f"{path}.immutable_floor.require_different_independence_group", "review independence floor cannot be disabled")
    return ReviewIndependenceConfig(
        immutable_floor=IndependenceFloor(True),
        standard_reviewer=_reviewer_policy(value["standard_reviewer"], f"{path}.standard_reviewer"),
        critical_reviewer=_reviewer_policy(value["critical_reviewer"], f"{path}.critical_reviewer"),
    )


def _candidate(value: Any, path: str) -> CandidateConfig:
    value = _mapping(value, path, {"enabled", "engine", "model", "billing_mode", "activation", "allowed_risks", "required_capabilities", "timeout_seconds", "qualification_required"})
    return CandidateConfig(
        enabled=_boolean(value["enabled"], f"{path}.enabled"),
        engine=_alias(value["engine"], f"{path}.engine"),
        model=_alias(value["model"], f"{path}.model"),
        billing_mode=_enum(BillingMode, value["billing_mode"], f"{path}.billing_mode"),
        activation=_enum(CandidateActivation, value["activation"], f"{path}.activation"),
        allowed_risks=_enum_set(TaskRisk, value["allowed_risks"], f"{path}.allowed_risks"),
        required_capabilities=_enum_set(Capability, value["required_capabilities"], f"{path}.required_capabilities"),
        timeout_seconds=_optional_number(value["timeout_seconds"], f"{path}.timeout_seconds"),
        qualification_required=_boolean(value["qualification_required"], f"{path}.qualification_required"),
    )


def _roles(value: Any, path: str) -> dict[LogicalRole, RolePolicy]:
    roles_raw = _mapping(value, path, set(), set(value) if isinstance(value, Mapping) else set())
    result: dict[LogicalRole, RolePolicy] = {}
    for role_name, raw in roles_raw.items():
        role = _enum(LogicalRole, role_name, f"{path}.{role_name}")
        role_path = f"{path}.{role_name}"
        raw = _mapping(raw, role_path, {"enabled", "required_at_startup", "required_capabilities", "allowed_risks", "timeout_seconds", "selection", "retries", "candidates"})
        selection = _mapping(raw["selection"], f"{role_path}.selection", {"strategy", "candidate_order", "fallback_on", "on_exhausted"})
        retries = _mapping(raw["retries"], f"{role_path}.retries", {"max_invocations_per_candidate", "max_candidate_switches", "max_total_invocations", "retryable_failure_kinds"})
        candidates_raw = _alias_keyed_mapping(raw["candidates"], f"{role_path}.candidates")
        candidates = {alias: _candidate(item, f"{role_path}.candidates.{alias}") for alias, item in candidates_raw.items()}
        order = _unique_strings(selection["candidate_order"], f"{role_path}.selection.candidate_order", aliases=True)
        strategy = _string(selection["strategy"], f"{role_path}.selection.strategy")
        if strategy != "ordered":
            _error("CFG_SELECTION_STRATEGY", f"{role_path}.selection.strategy", "only ordered selection is supported")
        result[role] = RolePolicy(
            enabled=_boolean(raw["enabled"], f"{role_path}.enabled"),
            required_at_startup=_boolean(raw["required_at_startup"], f"{role_path}.required_at_startup"),
            required_capabilities=_enum_set(Capability, raw["required_capabilities"], f"{role_path}.required_capabilities"),
            allowed_risks=_enum_set(TaskRisk, raw["allowed_risks"], f"{role_path}.allowed_risks"),
            timeout_seconds=_optional_number(raw["timeout_seconds"], f"{role_path}.timeout_seconds"),
            selection=SelectionPolicy(
                strategy=strategy,
                candidate_order=order,
                fallback_on=_enum_set(FallbackCondition, selection["fallback_on"], f"{role_path}.selection.fallback_on"),
                on_exhausted=_enum(ExhaustedBehavior, selection["on_exhausted"], f"{role_path}.selection.on_exhausted"),
            ),
            retries=RetryPolicy(
                max_invocations_per_candidate=_integer(retries["max_invocations_per_candidate"], f"{role_path}.retries.max_invocations_per_candidate"),
                max_candidate_switches=_integer(retries["max_candidate_switches"], f"{role_path}.retries.max_candidate_switches", minimum=0),
                max_total_invocations=_integer(retries["max_total_invocations"], f"{role_path}.retries.max_total_invocations"),
                retryable_failure_kinds=_enum_set(RetryableFailureKind, retries["retryable_failure_kinds"], f"{role_path}.retries.retryable_failure_kinds"),
            ),
            candidates=candidates,
        )
        if result[role].retries.max_total_invocations < result[role].retries.max_invocations_per_candidate:
            _error("CFG_RETRY_LIMIT", f"{role_path}.retries.max_total_invocations", "total invocation limit cannot be lower than the per-candidate limit")
    expected = set(LogicalRole)
    actual = set(result)
    if expected != actual:
        missing = sorted(role.value for role in expected - actual)
        extra = sorted(role.value for role in actual - expected)
        name = (missing or extra)[0]
        _error("CFG_ROLE_SET", f"{path}.{name}", "all and only the eight logical roles are required")
    return result


def _future_feature(value: Any, path: str) -> FutureRoutingFeature:
    value = _mapping(value, path, {"enabled", "minimum_samples", "maximum_evidence_age_seconds"})
    enabled = _boolean(value["enabled"], f"{path}.enabled")
    if enabled:
        _error("CFG_FUTURE_ROUTING", f"{path}.enabled", "future routing features must be disabled under config version 1")
    minimum = value["minimum_samples"]
    age = value["maximum_evidence_age_seconds"]
    return FutureRoutingFeature(
        enabled=False,
        minimum_samples=None if minimum is None else _integer(minimum, f"{path}.minimum_samples"),
        maximum_evidence_age_seconds=None if age is None else _number(age, f"{path}.maximum_evidence_age_seconds"),
    )


_ALLOWED_OVERRIDE_PATTERNS = (
    re.compile(r"^/runtime/concurrency/(global|implementation|review)$"),
    re.compile(r"^/runtime/limits/(provider_timeout_seconds_default|provider_timeout_seconds_max|integration_git_timeout_seconds|cancellation_grace_seconds)$"),
    re.compile(r"^/runtime/reload/enabled$"),
    re.compile(r"^/(engines|providers|models)/[a-z][a-z0-9_]{0,63}/enabled$"),
    re.compile(r"^/roles/(parent_orchestrator|domain_orchestrator|implementation_worker|test_worker|standard_reviewer|critical_reviewer|integration_investigator|release_manager)/candidates/[a-z][a-z0-9_]{0,63}/enabled$"),
    re.compile(r"^/projects/entries/[A-Za-z0-9][A-Za-z0-9._-]{0,127}/provider_allowlist$"),
)


def is_allowed_narrowing_path(path: str) -> bool:
    return any(pattern.fullmatch(path) is not None for pattern in _ALLOWED_OVERRIDE_PATTERNS)


def _environment_overrides(value: Any, path: str) -> dict[str, EnvironmentOverrideDeclaration]:
    raw = _mapping(value, path, set(), set(value) if isinstance(value, Mapping) else set())
    result: dict[str, EnvironmentOverrideDeclaration] = {}
    for name, declaration in raw.items():
        if not isinstance(name, str) or _ENV_PATTERN.fullmatch(name) is None:
            _error("CFG_ENV_NAME", path, "invalid environment override name")
        item_path = f"{path}.{name}"
        declaration = _mapping(declaration, item_path, {"path", "type"})
        target = _string(declaration["path"], f"{item_path}.path")
        if not is_allowed_narrowing_path(target):
            _error("CFG_OVERRIDE_PATH", f"{item_path}.path", "target is not an allowed narrowing path")
        value_type = _enum(EnvironmentValueType, declaration["type"], f"{item_path}.type")
        if target.endswith("/enabled") and value_type is not EnvironmentValueType.BOOLEAN:
            _error("CFG_OVERRIDE_TYPE", f"{item_path}.type", "enabled targets require boolean values")
        if "/concurrency/" in target and value_type is not EnvironmentValueType.INTEGER:
            _error("CFG_OVERRIDE_TYPE", f"{item_path}.type", "concurrency targets require integer values")
        if target.endswith("/provider_allowlist") and value_type is not EnvironmentValueType.STRING_ARRAY:
            _error("CFG_OVERRIDE_TYPE", f"{item_path}.type", "allowlist targets require string arrays")
        result[name] = EnvironmentOverrideDeclaration(path=target, type=value_type)
    return result


def build_control_plane_config(document: Mapping[str, Any]) -> ControlPlaneConfig:
    """Validate detached primitives and build a deeply immutable version-1 object."""

    document = _mapping(
        document,
        "$",
        {"config_version", "configuration_id", "runtime", "environment_overrides", "engines", "providers", "models", "projects", "review_independence", "roles", "future_routing"},
    )
    version = _integer(document["config_version"], "$.config_version")
    if version != CONFIG_VERSION:
        _error("CFG_UNSUPPORTED_VERSION", "$.config_version", "unsupported configuration version")
    runtime = _runtime(document["runtime"], "$.runtime")
    engines = _engines(document["engines"], "$.engines")
    providers = _providers(document["providers"], "$.providers")
    models = _models(document["models"], "$.models")
    projects = _projects(document["projects"], "$.projects")
    roles = _roles(document["roles"], "$.roles")
    future_raw = _mapping(document["future_routing"], "$.future_routing", {"benchmark_qualification", "expected_cost_per_accepted_task"})
    config = ControlPlaneConfig(
        config_version=version,
        configuration_id=_string(document["configuration_id"], "$.configuration_id"),
        runtime=runtime,
        environment_overrides=_environment_overrides(document["environment_overrides"], "$.environment_overrides"),
        engines=engines,
        providers=providers,
        models=models,
        projects=projects,
        review_independence=_review(document["review_independence"], "$.review_independence"),
        roles=roles,
        future_routing=FutureRoutingConfig(
            benchmark_qualification=_future_feature(future_raw["benchmark_qualification"], "$.future_routing.benchmark_qualification"),
            expected_cost_per_accepted_task=_future_feature(future_raw["expected_cost_per_accepted_task"], "$.future_routing.expected_cost_per_accepted_task"),
        ),
    )
    for name, declaration in config.environment_overrides.items():
        current: Any = document
        for part in declaration.path[1:].split("/"):
            if not isinstance(current, Mapping) or part not in current:
                _error("CFG_OVERRIDE_TARGET", f"$.environment_overrides.{name}.path", "override target does not exist")
            current = current[part]
    errors = validate_cross_catalog(config)
    if errors:
        first = errors[0]
        raise ConfigError(first.code, first.path, first.message, errors=errors)
    return config


def validate_cross_catalog(config: ControlPlaneConfig) -> tuple[ConfigDiagnostic, ...]:
    """Collect safe whole-set errors in stable path/code/message order."""

    diagnostics: list[ConfigDiagnostic] = []

    def add(code: str, path: str, message: str) -> None:
        diagnostics.append(ConfigDiagnostic(code=code, path=path, message=message))

    def check_aliases(catalog: Mapping[str, Any], path: str) -> None:
        for alias in sorted(catalog):
            try:
                validate_alias(alias)
            except ValueError:
                add("CFG_ALIAS", f"{path}.{alias}", "invalid internal alias")

    check_aliases(config.engines, "$.engines")
    check_aliases(config.providers, "$.providers")
    check_aliases(config.models, "$.models")

    for alias in sorted(config.providers):
        provider = config.providers[alias]
        mode = provider.billing.modes.get(provider.billing.default_mode)
        if mode is None:
            add(
                "CFG_BILLING_MODE",
                f"$.providers.{alias}.billing.default_mode",
                "default billing mode is not declared",
            )
        elif not mode.enabled:
            add(
                "CFG_BILLING_MODE",
                f"$.providers.{alias}.billing.default_mode",
                "default billing mode is not enabled",
            )

    for alias in sorted(config.models):
        model = config.models[alias]
        if model.provider not in config.providers:
            add("CFG_MODEL_PROVIDER", f"$.models.{alias}.provider", "unknown provider alias")

    for role in sorted(config.runtime.concurrency.per_role, key=lambda item: item.value):
        if role not in config.roles:
            add(
                "CFG_CONCURRENCY_REFERENCE",
                f"$.runtime.concurrency.per_role.{role.value}",
                "unknown logical role",
            )
    for alias in sorted(config.runtime.concurrency.per_engine):
        if alias not in config.engines:
            add(
                "CFG_CONCURRENCY_REFERENCE",
                f"$.runtime.concurrency.per_engine.{alias}",
                "unknown engine alias",
            )
    for alias in sorted(config.runtime.concurrency.per_provider):
        if alias not in config.providers:
            add(
                "CFG_CONCURRENCY_REFERENCE",
                f"$.runtime.concurrency.per_provider.{alias}",
                "unknown provider alias",
            )

    policies = [
        ("$.projects.defaults", config.projects.defaults),
        *(
            (f"$.projects.entries.{project_id}", project)
            for project_id, project in sorted(config.projects.entries.items())
        ),
    ]
    for project_path, project in policies:
        for provider_alias in sorted(project.provider_allowlist):
            if provider_alias not in config.providers:
                add(
                    "CFG_PROJECT_PROVIDER",
                    f"{project_path}.provider_allowlist",
                    f"unknown provider alias: {provider_alias}",
                )
        for role in sorted(project.required_capabilities_by_role, key=lambda item: item.value):
            if role not in config.roles:
                add(
                    "CFG_PROJECT_ROLE",
                    f"{project_path}.required_capabilities_by_role.{role.value}",
                    "unknown logical role",
                )

    active_routes: dict[LogicalRole, list[tuple[str, CandidateConfig]]] = {}
    for role, policy in sorted(config.roles.items(), key=lambda pair: pair[0].value):
        role_path = f"$.roles.{role.value}"
        order = policy.selection.candidate_order
        if len(order) != len(set(order)):
            add(
                "CFG_CANDIDATE_ORDER_DUPLICATE",
                f"{role_path}.selection.candidate_order",
                "candidate order contains duplicate aliases",
            )
        for candidate_alias in order:
            if candidate_alias not in policy.candidates:
                add(
                    "CFG_CANDIDATE_ORDER",
                    f"{role_path}.selection.candidate_order",
                    f"unknown candidate alias: {candidate_alias}",
                )

        if (
            policy.timeout_seconds is not None
            and policy.timeout_seconds > config.runtime.limits.provider_timeout_seconds_max
        ):
            add(
                "CFG_TIMEOUT_BOUND",
                f"{role_path}.timeout_seconds",
                "role timeout exceeds runtime maximum",
            )

        active_routes[role] = []
        for candidate_alias, candidate in sorted(policy.candidates.items()):
            candidate_path = f"{role_path}.candidates.{candidate_alias}"
            try:
                validate_alias(candidate_alias)
            except ValueError:
                add("CFG_ALIAS", candidate_path, "invalid candidate alias")
            active = policy.enabled and candidate.enabled and candidate_alias in order
            if active:
                active_routes[role].append((candidate_alias, candidate))

            engine = config.engines.get(candidate.engine)
            model = config.models.get(candidate.model)
            if engine is None:
                add(
                    "CFG_CANDIDATE_ENGINE",
                    f"{candidate_path}.engine",
                    "unknown engine alias",
                )
            if model is None:
                add(
                    "CFG_CANDIDATE_MODEL",
                    f"{candidate_path}.model",
                    "unknown model alias",
                )
            if engine is None or model is None:
                continue
            provider = config.providers.get(model.provider)
            if provider is None:
                continue
            if provider.family not in engine.supported_provider_families:
                add(
                    "CFG_ENGINE_PROVIDER_MISMATCH",
                    candidate_path,
                    "engine does not declare the model provider family",
                )
            if candidate.billing_mode not in engine.supported_billing_modes:
                add(
                    "CFG_ENGINE_BILLING_MISMATCH",
                    f"{candidate_path}.billing_mode",
                    "engine does not support the billing mode",
                )
            mode = provider.billing.modes.get(candidate.billing_mode)
            if mode is None:
                add(
                    "CFG_PROVIDER_BILLING_MISMATCH",
                    f"{candidate_path}.billing_mode",
                    "provider billing mode is not declared",
                )
            elif active and not mode.enabled:
                add(
                    "CFG_PROVIDER_BILLING_MISMATCH",
                    f"{candidate_path}.billing_mode",
                    "provider billing mode is not enabled",
                )
            if not active:
                continue
            required = policy.required_capabilities | candidate.required_capabilities
            if not required.issubset(model.capabilities):
                add(
                    "CFG_CAPABILITY_MISMATCH",
                    candidate_path,
                    "model lacks explicitly required capabilities",
                )
            if not (policy.allowed_risks & candidate.allowed_risks & model.allowed_risks):
                add(
                    "CFG_RISK_MISMATCH",
                    candidate_path,
                    "role, candidate, and model risks have an empty intersection",
                )
            timeout = (
                candidate.timeout_seconds
                if candidate.timeout_seconds is not None
                else policy.timeout_seconds
                if policy.timeout_seconds is not None
                else config.runtime.limits.provider_timeout_seconds_default
            )
            if timeout <= 0 or timeout > config.runtime.limits.provider_timeout_seconds_max:
                add(
                    "CFG_TIMEOUT_BOUND",
                    f"{candidate_path}.timeout_seconds",
                    "effective candidate timeout exceeds runtime bounds",
                )
            if candidate.qualification_required:
                add(
                    "CFG_FUTURE_ROUTING",
                    f"{candidate_path}.qualification_required",
                    "qualification enforcement is disabled in version 1",
                )

        if (
            policy.enabled
            and policy.required_at_startup
            and not any(
                candidate.activation is CandidateActivation.NORMAL
                for _, candidate in active_routes[role]
            )
        ):
            add(
                "CFG_ROLE_NO_CANDIDATE",
                role_path,
                "required role has no normally activatable ordered candidate",
            )

    for project_id, project in sorted(config.projects.entries.items()):
        for role, required in sorted(
            project.required_capabilities_by_role.items(), key=lambda pair: pair[0].value
        ):
            policy = config.roles.get(role)
            if policy is None:
                continue
            for candidate_alias, candidate in active_routes.get(role, []):
                model = config.models.get(candidate.model)
                if model is None or model.provider not in project.provider_allowlist:
                    continue
                complete = required | policy.required_capabilities | candidate.required_capabilities
                if not complete.issubset(model.capabilities):
                    add(
                        "CFG_PROJECT_CAPABILITY_MISMATCH",
                        f"$.roles.{role.value}.candidates.{candidate_alias}",
                        f"model lacks explicit requirements for project {project_id}",
                    )

    reviewer_policies = {
        LogicalRole.STANDARD_REVIEWER: config.review_independence.standard_reviewer,
        LogicalRole.CRITICAL_REVIEWER: config.review_independence.critical_reviewer,
    }
    for reviewer_role, independence_policy in reviewer_policies.items():
        for contributor_role in sorted(
            independence_policy.compare_against_roles, key=lambda item: item.value
        ):
            if contributor_role not in config.roles:
                add(
                    "CFG_REVIEW_ROLE_REFERENCE",
                    f"$.review_independence.{reviewer_role.value}.compare_against_roles",
                    f"unknown contributor role: {contributor_role.value}",
                )
        reviewer_role_policy = config.roles.get(reviewer_role)
        if (
            reviewer_role_policy is None
            or not reviewer_role_policy.enabled
            or not reviewer_role_policy.required_at_startup
        ):
            continue

        reviewers: list[tuple[str, str, str, str]] = []
        for _, candidate in active_routes.get(reviewer_role, []):
            model = config.models.get(candidate.model)
            provider = None if model is None else config.providers.get(model.provider)
            if model is not None and provider is not None:
                reviewers.append(
                    (provider.independence_group, model.provider, candidate.model, candidate.engine)
                )
        contributors: list[tuple[str, str, str, str]] = []
        for contributor_role in independence_policy.compare_against_roles:
            contributor_policy = config.roles.get(contributor_role)
            if contributor_policy is None or not contributor_policy.required_at_startup:
                continue
            for _, candidate in active_routes.get(contributor_role, []):
                model = config.models.get(candidate.model)
                provider = None if model is None else config.providers.get(model.provider)
                if model is not None and provider is not None:
                    contributors.append(
                        (provider.independence_group, model.provider, candidate.model, candidate.engine)
                    )

        def independent(
            reviewer: tuple[str, str, str, str],
            contributor: tuple[str, str, str, str],
        ) -> bool:
            if reviewer[0] == contributor[0]:
                return False
            if independence_policy.require_different_provider_alias and reviewer[1] == contributor[1]:
                return False
            if independence_policy.require_different_model_alias and reviewer[2] == contributor[2]:
                return False
            if independence_policy.require_different_engine_alias and reviewer[3] == contributor[3]:
                return False
            return True

        if not reviewers or any(
            not any(independent(reviewer, contributor) for reviewer in reviewers)
            for contributor in contributors
        ):
            add(
                "CFG_REVIEW_NO_INDEPENDENT_ROUTE",
                f"$.roles.{reviewer_role.value}",
                "required reviewer role lacks a potentially independent route",
            )

    unique = {
        (item.path, item.code, item.message): item
        for item in diagnostics
    }
    return tuple(unique[key] for key in sorted(unique))


def require_valid_cross_catalog(config: ControlPlaneConfig) -> None:
    """Raise the first stable diagnostic while retaining the complete set on the error."""

    errors = validate_cross_catalog(config)
    if not errors:
        return
    first = errors[0]
    raise ConfigError(first.code, first.path, first.message, errors=errors)
