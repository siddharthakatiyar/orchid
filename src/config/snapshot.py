"""Canonical configuration hashes and immutable pre-invocation snapshots.

This module never reads the ambient environment, credentials, a clock, provider availability, or
current aliases on its own.  Operational facts and timestamps are explicit caller inputs.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from hashlib import sha256
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .schema import (
    ALIAS_PATTERN,
    CREDENTIAL_ENV_PATTERN,
    AppliedEnvironmentOverride,
    AvailabilityRecord,
    AvailabilityStatus,
    AvailabilityView,
    BillingMode,
    CandidateEvaluationOutcome,
    Capability,
    ContributorIdentity,
    ControlPlaneConfig,
    EngineKind,
    ExecutionRoutingRequest,
    LoadedConfiguration,
    LifecycleRole,
    LogicalRole,
    ProviderFamily,
    RetryContext,
    RoutingReasonCode,
    RuntimeOverrideMetadata,
    SelectedExecutionTarget,
    ShadowCostBasis,
    TaskRisk,
    to_primitive,
)


SNAPSHOT_VERSION = 1
SNAPSHOT_ID_PREFIX = "cfgsnap-v1-"
_SHA256_LENGTH = 64


class SnapshotError(ValueError):
    """Stable, path-qualified snapshot construction or verification failure."""

    def __init__(self, code: str, path: str, message: str) -> None:
        self.code = code
        self.path = path
        self.message = message
        super().__init__(f"{code} {path}: {message}")


def _canonical_number(value: int | float | Decimal) -> str:
    if isinstance(value, bool):
        raise TypeError("boolean is not a canonical number")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite numbers are not canonicalizable")
        if value == 0:
            return "0"
        decimal_value = Decimal(str(value))
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite numbers are not canonicalizable")
        if value.is_zero():
            return "0"
        decimal_value = value
    else:  # pragma: no cover - callers guard the closed numeric types
        raise TypeError("unsupported canonical number type")
    try:
        normalized = decimal_value.normalize()
    except InvalidOperation:
        raise ValueError("invalid decimal number") from None
    # Fixed-point form deliberately removes exponent spelling as another representation choice.
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def _canonical_text(value: Any, path: str = "$") -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return _canonical_number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, Enum):
        return _canonical_text(value.value, path)
    if is_dataclass(value) and not isinstance(value, type):
        return _canonical_text(
            {field.name: getattr(value, field.name) for field in fields(value)}, path
        )
    if isinstance(value, Mapping):
        converted: dict[str, Any] = {}
        for key, item in value.items():
            string_key = key.value if isinstance(key, Enum) else key
            if not isinstance(string_key, str):
                raise TypeError(f"canonical mapping key at {path} must be a string")
            if string_key in converted:
                raise ValueError(f"canonical mapping key collision at {path}")
            converted[string_key] = item
        return "{" + ",".join(
            f"{_canonical_text(key)}:{_canonical_text(converted[key], f'{path}.{key}')}"
            for key in sorted(converted)
        ) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(
            _canonical_text(item, f"{path}[{index}]") for index, item in enumerate(value)
        ) + "]"
    if isinstance(value, (set, frozenset)):
        encoded = sorted(_canonical_text(item, f"{path}[]") for item in value)
        if len(encoded) != len(set(encoded)):
            raise ValueError(f"canonical set collision at {path}")
        return "[" + ",".join(encoded) + "]"
    raise TypeError(f"unsupported canonical value type at {path}: {type(value).__name__}")


def canonical_json_bytes(value: Any) -> bytes:
    """Encode a JSON-compatible or configuration dataclass value deterministically as UTF-8.

    Integers, floats, and ``Decimal`` values share one normalized fixed-point spelling.  Integral
    values omit the decimal point, trailing fractional zeroes are removed, exponents are expanded,
    and every positive or negative zero is encoded as ``0``.  NaN and infinities are rejected.
    """

    return _canonical_text(value).encode("utf-8")


def sha256_hex(data: bytes | bytearray | memoryview) -> str:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("sha256 input must be bytes-like")
    return sha256(bytes(data)).hexdigest()


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _validate_sha256(value: str | None, path: str, *, optional: bool = False) -> None:
    if optional and value is None:
        return
    if (
        not isinstance(value, str)
        or len(value) != _SHA256_LENGTH
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", path, "expected lowercase SHA-256")


def _normalized_source_path(raw_path: str, repository_root: str | Path | None) -> str:
    path = Path(raw_path)
    candidates: list[Path] = []
    if repository_root is not None:
        candidates.append(Path(repository_root))
    candidates.append(Path.cwd())
    if path.is_absolute():
        for root in candidates:
            try:
                relative = path.resolve().relative_to(root.resolve())
            except (OSError, ValueError):
                continue
            return PurePosixPath(relative).as_posix()
        parts = path.parts
        for marker in ("config", "var"):
            if marker in parts:
                return PurePosixPath(*parts[parts.index(marker) :]).as_posix()
        return PurePosixPath(path.name).as_posix()
    normalized = PurePosixPath(path).as_posix()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


@dataclass(frozen=True)
class SourceHashMetadata:
    logical_name: str
    path: str
    sha256: str

    def __post_init__(self) -> None:
        if self.logical_name not in {"base", "profile", "runtime_override"}:
            raise ValueError("unknown source logical name")
        if not self.path or Path(self.path).is_absolute():
            raise ValueError("source path must be a non-empty logical relative path")
        _validate_sha256(self.sha256, f"sources.{self.logical_name}.sha256")


@dataclass(frozen=True)
class ResolvedEnvironmentOverride:
    name: str
    target_path: str
    parsed_safe_value: Any
    safe_value_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "parsed_safe_value", _freeze(self.parsed_safe_value))
        _validate_sha256(self.safe_value_sha256, f"environment_overrides.{self.name}.sha256")


@dataclass(frozen=True)
class ResolvedControlPlaneConfig:
    config_version: int
    configuration_id: str
    selected_profile: str | None
    reload_generation: int
    config: ControlPlaneConfig
    resolved_config_hash: str
    sources: Mapping[str, SourceHashMetadata]
    applied_environment_overrides: tuple[ResolvedEnvironmentOverride, ...]
    runtime_override_revision: int | None
    runtime_override_metadata: RuntimeOverrideMetadata | None
    defaults_version: str

    def __post_init__(self) -> None:
        if type(self.reload_generation) is not int or self.reload_generation < 0:
            raise ValueError("reload_generation must be a non-negative integer")
        _validate_sha256(self.resolved_config_hash, "resolved_config_hash")
        object.__setattr__(self, "sources", _freeze(self.sources))
        object.__setattr__(
            self, "applied_environment_overrides", tuple(self.applied_environment_overrides)
        )


def _source_hash(existing: str | None, path: str) -> str:
    if existing is not None:
        _validate_sha256(existing, "source.sha256")
        return existing
    try:
        return sha256_hex(Path(path).read_bytes())
    except OSError:
        raise SnapshotError("SNAPSHOT_SOURCE_UNREADABLE", path, "source bytes unavailable") from None


def build_resolved_control_plane_config(
    loaded: LoadedConfiguration,
    *,
    reload_generation: int,
    repository_root: str | Path | None = None,
) -> ResolvedControlPlaneConfig:
    """Bind one typed loader result to source hashes and explicit reload metadata."""

    config_primitive = to_primitive(loaded.config)
    resolved_hash = sha256_hex(canonical_json_bytes(config_primitive))
    source_items: dict[str, SourceHashMetadata] = {}
    source_items["base"] = SourceHashMetadata(
        "base",
        _normalized_source_path(loaded.sources.base_path, repository_root),
        _source_hash(loaded.sources.base_sha256, loaded.sources.base_path),
    )
    if loaded.sources.profile_name is not None and loaded.sources.profile_path is not None:
        source_items["profile"] = SourceHashMetadata(
            "profile",
            _normalized_source_path(loaded.sources.profile_path, repository_root),
            _source_hash(loaded.sources.profile_sha256, loaded.sources.profile_path),
        )
    if (
        loaded.sources.runtime_override_applied
        and loaded.sources.runtime_override_path is not None
    ):
        source_items["runtime_override"] = SourceHashMetadata(
            "runtime_override",
            _normalized_source_path(loaded.sources.runtime_override_path, repository_root),
            _source_hash(
                loaded.sources.runtime_override_sha256,
                loaded.sources.runtime_override_path,
            ),
        )
    applied = tuple(
        ResolvedEnvironmentOverride(
            name=item.name,
            target_path=item.target_path,
            parsed_safe_value=to_primitive(item.parsed_value),
            safe_value_sha256=sha256_hex(canonical_json_bytes(to_primitive(item.parsed_value))),
        )
        for item in loaded.sources.environment_overrides
    )
    return ResolvedControlPlaneConfig(
        config_version=loaded.config.config_version,
        configuration_id=loaded.config.configuration_id,
        selected_profile=loaded.sources.profile_name,
        reload_generation=reload_generation,
        config=loaded.config,
        resolved_config_hash=resolved_hash,
        sources=source_items,
        applied_environment_overrides=applied,
        runtime_override_revision=(
            loaded.sources.runtime_override_revision
            if loaded.sources.runtime_override_applied
            else None
        ),
        runtime_override_metadata=(
            loaded.sources.runtime_override_metadata
            if loaded.sources.runtime_override_applied
            else None
        ),
        defaults_version=loaded.sources.defaults_version,
    )


def resolved_config_to_primitive(resolved: ResolvedControlPlaneConfig) -> dict[str, Any]:
    """Return the complete secret-free resolved representation, excluding host paths by design."""

    return {
        "config_version": resolved.config_version,
        "configuration_id": resolved.configuration_id,
        "selected_profile": resolved.selected_profile,
        "reload_generation": resolved.reload_generation,
        "resolved_config_hash": resolved.resolved_config_hash,
        "defaults_version": resolved.defaults_version,
        "sources": to_primitive(resolved.sources),
        "applied_environment_overrides": to_primitive(
            resolved.applied_environment_overrides
        ),
        "runtime_override_revision": resolved.runtime_override_revision,
        "runtime_override_metadata": to_primitive(resolved.runtime_override_metadata),
        "config": to_primitive(resolved.config),
    }


@dataclass(frozen=True)
class ExecutionConfigurationSnapshot:
    snapshot_version: int
    snapshot_id: str
    resolved_config_hash: str
    selected_profile: str | None
    runtime_override_revision: int | None
    execution_id: str
    invocation_id: str
    project_id: str
    logical_role: str
    lifecycle_role: str
    risk: str
    required_capabilities: tuple[str, ...]
    selection: Mapping[str, Any]
    candidate_evaluation: tuple[Mapping[str, Any], ...]
    review_constraints: Mapping[str, Any]
    availability: Mapping[str, Any]
    retry_context: Mapping[str, Any]
    source_hashes: Mapping[str, str | None]
    created_at: str

    def __post_init__(self) -> None:
        for name in (
            "required_capabilities",
            "selection",
            "candidate_evaluation",
            "review_constraints",
            "availability",
            "retry_context",
            "source_hashes",
        ):
            object.__setattr__(self, name, _freeze(getattr(self, name)))


def _availability_record(
    records: Mapping[str, AvailabilityRecord], alias: str
) -> dict[str, Any]:
    record = records.get(alias)
    if record is None:
        record = AvailabilityRecord(AvailabilityStatus.UNAVAILABLE)
    primitive = to_primitive(record)
    return {"alias": alias, **primitive}


def _review_constraints(
    resolved: ResolvedControlPlaneConfig,
    logical_role: LogicalRole,
    contributors: Sequence[ContributorIdentity],
) -> dict[str, Any]:
    if logical_role is LogicalRole.STANDARD_REVIEWER:
        policy = resolved.config.review_independence.standard_reviewer
    elif logical_role is LogicalRole.CRITICAL_REVIEWER:
        policy = resolved.config.review_independence.critical_reviewer
    else:
        policy = None
    compared = (
        tuple(item for item in contributors if item.logical_role in policy.compare_against_roles)
        if policy is not None
        else ()
    )
    return {
        "contributor_snapshot_ids": [item.snapshot_id for item in compared],
        "compared_independence_groups": [item.independence_group for item in compared],
        "compared_provider_aliases": [item.provider_alias for item in compared],
        "compared_model_aliases": [item.model_alias for item in compared],
        "compared_engine_aliases": [item.engine_alias for item in compared],
        "require_different_independence_group": policy is not None,
        "require_different_provider_alias": (
            False if policy is None else policy.require_different_provider_alias
        ),
        "require_different_model_alias": (
            False if policy is None else policy.require_different_model_alias
        ),
        "require_different_engine_alias": (
            False if policy is None else policy.require_different_engine_alias
        ),
    }


def _validate_created_at(value: str) -> None:
    if not isinstance(value, str) or not value:
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", "created_at", "timestamp is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD", "created_at", "expected RFC 3339 timestamp"
        ) from None
    if parsed.tzinfo is None:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD", "created_at", "timestamp requires timezone"
        )


def build_execution_snapshot(
    resolved: ResolvedControlPlaneConfig,
    routing_request: ExecutionRoutingRequest,
    selected_target: SelectedExecutionTarget,
    availability: AvailabilityView,
    *,
    invocation_id: str,
    created_at: str,
    retry_context: RetryContext | None = None,
    contributors: Sequence[ContributorIdentity] | None = None,
) -> ExecutionConfigurationSnapshot:
    """Purely capture one selected invocation; no clock or provider is consulted."""

    if not invocation_id:
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", "invocation_id", "value is required")
    _validate_created_at(created_at)
    if not isinstance(selected_target, SelectedExecutionTarget):
        raise SnapshotError(
            "SNAPSHOT_INPUT_MISMATCH", "selected_target", "a selected execution target is required"
        )
    if routing_request.execution_id == "":
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", "execution_id", "value is required")
    if selected_target.logical_role is not routing_request.logical_role:
        raise SnapshotError(
            "SNAPSHOT_INPUT_MISMATCH", "logical_role", "selected target and request differ"
        )
    selected_retry = retry_context or routing_request.retry_context
    selected_contributors = tuple(
        routing_request.contributors if contributors is None else contributors
    )
    if selected_retry != routing_request.retry_context:
        raise SnapshotError(
            "SNAPSHOT_INPUT_MISMATCH", "retry_context", "request facts cannot be replaced"
        )
    if selected_contributors != routing_request.contributors:
        raise SnapshotError(
            "SNAPSHOT_INPUT_MISMATCH", "contributors", "request facts cannot be replaced"
        )

    selection = {
        "candidate_alias": selected_target.candidate_alias,
        "candidate_index": selected_target.candidate_index,
        "engine_alias": selected_target.engine_alias,
        "engine_kind": selected_target.engine_kind.value,
        "adapter_alias": selected_target.adapter_alias,
        "provider_alias": selected_target.provider_alias,
        "provider_family": selected_target.provider_family.value,
        "independence_group": selected_target.independence_group,
        "model_alias": selected_target.model_alias,
        "native_model_id": selected_target.native_model_id,
        "billing_mode": selected_target.billing_mode.value,
        "timeout_seconds": selected_target.timeout_seconds,
        "credential_env_refs": list(selected_target.credential_env_refs),
        "subscription_capacity_shadow_cost": to_primitive(
            selected_target.subscription_capacity_shadow_cost
        ),
        "effective_required_capabilities": sorted(
            item.value for item in selected_target.effective_required_capabilities
        ),
    }
    source_hashes = {
        "base": resolved.sources["base"].sha256,
        "profile": (
            resolved.sources["profile"].sha256 if "profile" in resolved.sources else None
        ),
        "runtime_override": (
            resolved.sources["runtime_override"].sha256
            if "runtime_override" in resolved.sources
            else None
        ),
    }
    retry_primitive = {
        "candidate_invocation_counts": to_primitive(
            selected_retry.candidate_invocation_counts
        ),
        "candidate_switch_count": selected_retry.candidate_switch_count,
        "total_invocation_count": selected_retry.total_invocation_count,
        "selected_candidate_invocation_number": (
            selected_retry.candidate_invocation_counts.get(
                selected_target.candidate_alias, 0
            )
            + 1
        ),
        "prior_failures": to_primitive(routing_request.prior_failures),
        "escalation_authorized": routing_request.escalation_authorized,
    }
    content = {
        "snapshot_version": SNAPSHOT_VERSION,
        "resolved_config_hash": resolved.resolved_config_hash,
        "selected_profile": resolved.selected_profile,
        "runtime_override_revision": resolved.runtime_override_revision,
        "execution_id": routing_request.execution_id,
        "invocation_id": invocation_id,
        "project_id": routing_request.project_id,
        "logical_role": routing_request.logical_role.value,
        "lifecycle_role": routing_request.lifecycle_role.value,
        "risk": routing_request.risk.value,
        "required_capabilities": sorted(
            item.value for item in selected_target.effective_required_capabilities
        ),
        "selection": selection,
        "candidate_evaluation": to_primitive(selected_target.candidate_evaluation),
        "review_constraints": _review_constraints(
            resolved, routing_request.logical_role, selected_contributors
        ),
        "availability": {
            "engine": _availability_record(
                availability.engines, selected_target.engine_alias
            ),
            "provider": _availability_record(
                availability.providers, selected_target.provider_alias
            ),
            "model": _availability_record(
                availability.models, selected_target.model_alias
            ),
            "adapter": _availability_record(
                availability.adapters, selected_target.adapter_alias
            ),
        },
        "retry_context": retry_primitive,
        "source_hashes": source_hashes,
        "created_at": created_at,
    }
    snapshot_id = SNAPSHOT_ID_PREFIX + sha256_hex(canonical_json_bytes(content))
    return ExecutionConfigurationSnapshot(snapshot_id=snapshot_id, **content)


def snapshot_to_primitive(snapshot: ExecutionConfigurationSnapshot) -> dict[str, Any]:
    return to_primitive(snapshot)


_SNAPSHOT_FIELDS = tuple(field.name for field in fields(ExecutionConfigurationSnapshot))


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", path, "expected mapping")
    if any(not isinstance(key, str) for key in value):
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", path, "mapping keys must be strings")
    return value


def _require_exact_fields(value: Mapping[str, Any], expected: set[str], path: str) -> None:
    missing = sorted(expected - set(value))
    if missing:
        raise SnapshotError(
            "SNAPSHOT_MISSING_FIELD", f"{path}.{missing[0]}", "required field is missing"
        )
    unknown = sorted(set(value) - expected)
    if unknown:
        raise SnapshotError(
            "SNAPSHOT_UNKNOWN_FIELD", f"{path}.{unknown[0]}", "unknown field"
        )


def _string(value: Any, path: str, *, nullable: bool = False) -> str | None:
    if nullable and value is None:
        return None
    if not isinstance(value, str) or not value:
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", path, "expected non-empty string")
    return value


def _integer(value: Any, path: str, *, nullable: bool = False) -> int | None:
    if nullable and value is None:
        return None
    if type(value) is not int or value < 0:
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", path, "expected non-negative integer")
    return value


def _alias(value: Any, path: str) -> str:
    parsed = _string(value, path)
    if ALIAS_PATTERN.fullmatch(parsed) is None:
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", path, "expected safe alias")
    return parsed


def _enum_value(value: Any, enum_type: type[Enum], path: str) -> str:
    parsed = _string(value, path)
    try:
        enum_type(parsed)
    except ValueError:
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", path, "unknown closed-enum value") from None
    return parsed


def _string_sequence(value: Any, path: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(item, str) or not item for item in value
    ):
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", path, "expected string sequence")
    return tuple(value)


def snapshot_from_primitive(value: Mapping[str, Any]) -> ExecutionConfigurationSnapshot:
    """Strictly parse persisted snapshot data without repairing or re-resolving it."""

    raw = _mapping(value, "$")
    _require_exact_fields(raw, set(_SNAPSHOT_FIELDS), "$")
    version = raw["snapshot_version"]
    if type(version) is not int or version != SNAPSHOT_VERSION:
        raise SnapshotError(
            "SNAPSHOT_UNSUPPORTED_VERSION", "$.snapshot_version", "unsupported version"
        )
    _validate_sha256(raw["resolved_config_hash"], "$.resolved_config_hash")
    _validate_created_at(raw["created_at"])
    required_capabilities = _string_sequence(
        raw["required_capabilities"], "$.required_capabilities"
    )
    for index, capability in enumerate(required_capabilities):
        _enum_value(
            capability, Capability, f"$.required_capabilities[{index}]"
        )
    if tuple(sorted(set(required_capabilities))) != required_capabilities:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.required_capabilities",
            "capabilities must be unique and sorted",
        )
    candidate_evaluation = raw["candidate_evaluation"]
    if not isinstance(candidate_evaluation, (list, tuple)) or any(
        not isinstance(item, Mapping) for item in candidate_evaluation
    ):
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD", "$.candidate_evaluation", "expected mapping sequence"
        )
    for name in ("selection", "review_constraints", "availability", "retry_context"):
        _mapping(raw[name], f"$.{name}")
    selection = _mapping(raw["selection"], "$.selection")
    _require_exact_fields(
        selection,
        {
            "candidate_alias",
            "candidate_index",
            "engine_alias",
            "engine_kind",
            "adapter_alias",
            "provider_alias",
            "provider_family",
            "independence_group",
            "model_alias",
            "native_model_id",
            "billing_mode",
            "timeout_seconds",
            "credential_env_refs",
            "subscription_capacity_shadow_cost",
            "effective_required_capabilities",
        },
        "$.selection",
    )
    for name in (
        "candidate_alias",
        "engine_alias",
        "adapter_alias",
        "provider_alias",
        "independence_group",
        "model_alias",
    ):
        _alias(selection[name], f"$.selection.{name}")
    _enum_value(selection["engine_kind"], EngineKind, "$.selection.engine_kind")
    _enum_value(
        selection["provider_family"], ProviderFamily, "$.selection.provider_family"
    )
    _enum_value(selection["billing_mode"], BillingMode, "$.selection.billing_mode")
    _string(selection["native_model_id"], "$.selection.native_model_id")
    _integer(selection["candidate_index"], "$.selection.candidate_index")
    timeout = selection["timeout_seconds"]
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float, Decimal))
        or not Decimal(str(timeout)).is_finite()
        or timeout <= 0
    ):
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD", "$.selection.timeout_seconds", "expected positive finite number"
        )
    credential_refs = _string_sequence(
        selection["credential_env_refs"], "$.selection.credential_env_refs"
    )
    if len(set(credential_refs)) != len(credential_refs) or any(
        CREDENTIAL_ENV_PATTERN.fullmatch(item) is None for item in credential_refs
    ):
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.selection.credential_env_refs",
            "credential reference names must be valid and unique",
        )
    effective_capabilities = _string_sequence(
        selection["effective_required_capabilities"],
        "$.selection.effective_required_capabilities",
    )
    for index, capability in enumerate(effective_capabilities):
        _enum_value(
            capability,
            Capability,
            f"$.selection.effective_required_capabilities[{index}]",
        )
    if tuple(sorted(set(effective_capabilities))) != effective_capabilities:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.selection.effective_required_capabilities",
            "capabilities must be unique and sorted",
        )
    if effective_capabilities != required_capabilities:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.required_capabilities",
            "top-level and selected effective capabilities differ",
        )
    shadow_cost = selection["subscription_capacity_shadow_cost"]
    if shadow_cost is not None and not isinstance(shadow_cost, Mapping):
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.selection.subscription_capacity_shadow_cost",
            "expected mapping or null",
        )
    if shadow_cost is not None:
        shadow_cost = _mapping(
            shadow_cost, "$.selection.subscription_capacity_shadow_cost"
        )
        _require_exact_fields(
            shadow_cost,
            {"basis", "amount_usd"},
            "$.selection.subscription_capacity_shadow_cost",
        )
        _enum_value(
            shadow_cost["basis"],
            ShadowCostBasis,
            "$.selection.subscription_capacity_shadow_cost.basis",
        )
        amount = shadow_cost["amount_usd"]
        if (
            isinstance(amount, bool)
            or not isinstance(amount, (int, float, Decimal))
            or not Decimal(str(amount)).is_finite()
            or amount <= 0
        ):
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD",
                "$.selection.subscription_capacity_shadow_cost.amount_usd",
                "expected positive finite number",
            )
    evaluation_fields = {
        "candidate_alias",
        "candidate_index",
        "outcome",
        "reason_codes",
        "retry_at",
    }
    for index, item in enumerate(candidate_evaluation):
        item = _mapping(item, f"$.candidate_evaluation[{index}]")
        _require_exact_fields(item, evaluation_fields, f"$.candidate_evaluation[{index}]")
        _alias(item["candidate_alias"], f"$.candidate_evaluation[{index}].candidate_alias")
        observed_index = _integer(
            item["candidate_index"], f"$.candidate_evaluation[{index}].candidate_index"
        )
        if observed_index != index:
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD",
                f"$.candidate_evaluation[{index}].candidate_index",
                "trace indices must be contiguous and ordered",
            )
        _enum_value(
            item["outcome"],
            CandidateEvaluationOutcome,
            f"$.candidate_evaluation[{index}].outcome",
        )
        reasons = _string_sequence(
            item["reason_codes"], f"$.candidate_evaluation[{index}].reason_codes"
        )
        for reason_index, reason in enumerate(reasons):
            _enum_value(
                reason,
                RoutingReasonCode,
                f"$.candidate_evaluation[{index}].reason_codes[{reason_index}]",
            )
        if tuple(sorted(set(reasons))) != reasons:
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD",
                f"$.candidate_evaluation[{index}].reason_codes",
                "reason codes must be unique and sorted",
            )
        retry_at = _string_sequence(
            item["retry_at"], f"$.candidate_evaluation[{index}].retry_at"
        )
        if tuple(sorted(set(retry_at))) != retry_at:
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD",
                f"$.candidate_evaluation[{index}].retry_at",
                "retry times must be unique and sorted",
            )
    selected_evaluations = [
        item for item in candidate_evaluation if item["outcome"] == "selected"
    ]
    if (
        len(selected_evaluations) != 1
        or selected_evaluations[0]["candidate_alias"] != selection["candidate_alias"]
        or selected_evaluations[0]["candidate_index"] != selection["candidate_index"]
        or candidate_evaluation[-1] is not selected_evaluations[0]
    ):
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.candidate_evaluation",
            "trace must end in the captured selected candidate",
        )
    review = _mapping(raw["review_constraints"], "$.review_constraints")
    _require_exact_fields(
        review,
        {
            "contributor_snapshot_ids",
            "compared_independence_groups",
            "compared_provider_aliases",
            "compared_model_aliases",
            "compared_engine_aliases",
            "require_different_independence_group",
            "require_different_provider_alias",
            "require_different_model_alias",
            "require_different_engine_alias",
        },
        "$.review_constraints",
    )
    for name in (
        "contributor_snapshot_ids",
        "compared_independence_groups",
        "compared_provider_aliases",
        "compared_model_aliases",
        "compared_engine_aliases",
    ):
        _string_sequence(review[name], f"$.review_constraints.{name}")
    contributor_ids = tuple(review["contributor_snapshot_ids"])
    compared_groups = tuple(review["compared_independence_groups"])
    compared_providers = tuple(review["compared_provider_aliases"])
    compared_models = tuple(review["compared_model_aliases"])
    compared_engines = tuple(review["compared_engine_aliases"])
    if any(not item.startswith(SNAPSHOT_ID_PREFIX) for item in contributor_ids):
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.review_constraints.contributor_snapshot_ids",
            "contributor snapshot ID has invalid prefix",
        )
    for name, values in (
        ("compared_independence_groups", compared_groups),
        ("compared_provider_aliases", compared_providers),
        ("compared_model_aliases", compared_models),
        ("compared_engine_aliases", compared_engines),
    ):
        for index, alias in enumerate(values):
            _alias(alias, f"$.review_constraints.{name}[{index}]")
    if len({len(contributor_ids), len(compared_groups), len(compared_providers), len(compared_models), len(compared_engines)}) != 1:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.review_constraints",
            "compared contributor dimensions must have equal lengths",
        )
    for name in (
        "require_different_independence_group",
        "require_different_provider_alias",
        "require_different_model_alias",
        "require_different_engine_alias",
    ):
        if type(review[name]) is not bool:
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD", f"$.review_constraints.{name}", "expected boolean"
            )
    if raw["logical_role"] in {
        LogicalRole.STANDARD_REVIEWER.value,
        LogicalRole.CRITICAL_REVIEWER.value,
    } and review["require_different_independence_group"] is not True:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.review_constraints.require_different_independence_group",
            "review snapshots cannot disable the immutable independence floor",
        )
    captured_availability = _mapping(raw["availability"], "$.availability")
    _require_exact_fields(
        captured_availability, {"engine", "provider", "model", "adapter"}, "$.availability"
    )
    for dimension in ("engine", "provider", "model", "adapter"):
        record = _mapping(
            captured_availability[dimension], f"$.availability.{dimension}"
        )
        _require_exact_fields(
            record, {"alias", "status", "reason_code", "retry_at"}, f"$.availability.{dimension}"
        )
        _alias(record["alias"], f"$.availability.{dimension}.alias")
        selected_alias_key = {
            "engine": "engine_alias",
            "provider": "provider_alias",
            "model": "model_alias",
            "adapter": "adapter_alias",
        }[dimension]
        if record["alias"] != selection[selected_alias_key]:
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD",
                f"$.availability.{dimension}.alias",
                "availability alias does not match selection",
            )
        _enum_value(
            record["status"],
            AvailabilityStatus,
            f"$.availability.{dimension}.status",
        )
        if record["reason_code"] is not None:
            _enum_value(
                record["reason_code"],
                RoutingReasonCode,
                f"$.availability.{dimension}.reason_code",
            )
        if record["retry_at"] is not None:
            _string(record["retry_at"], f"$.availability.{dimension}.retry_at")
        if record["status"] == AvailabilityStatus.READY.value and (
            record["reason_code"] is not None or record["retry_at"] is not None
        ):
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD",
                f"$.availability.{dimension}",
                "ready availability cannot include reason or retry time",
            )
    captured_retry = _mapping(raw["retry_context"], "$.retry_context")
    _require_exact_fields(
        captured_retry,
        {
            "candidate_invocation_counts",
            "candidate_switch_count",
            "total_invocation_count",
            "selected_candidate_invocation_number",
            "prior_failures",
            "escalation_authorized",
        },
        "$.retry_context",
    )
    counts = _mapping(
        captured_retry["candidate_invocation_counts"],
        "$.retry_context.candidate_invocation_counts",
    )
    for alias, count in counts.items():
        _alias(alias, "$.retry_context.candidate_invocation_counts")
        _integer(count, f"$.retry_context.candidate_invocation_counts.{alias}")
    for name in (
        "candidate_switch_count",
        "total_invocation_count",
        "selected_candidate_invocation_number",
    ):
        _integer(captured_retry[name], f"$.retry_context.{name}")
    if type(captured_retry["escalation_authorized"]) is not bool:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD", "$.retry_context.escalation_authorized", "expected boolean"
        )
    if not isinstance(captured_retry["prior_failures"], (list, tuple)) or any(
        not isinstance(item, Mapping) for item in captured_retry["prior_failures"]
    ):
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD", "$.retry_context.prior_failures", "expected mapping sequence"
        )
    prior_failure_fields = {
        "candidate_alias",
        "failure_kind",
        "candidate_invocation_number",
        "candidate_index",
        "known_terminal",
    }
    for index, failure in enumerate(captured_retry["prior_failures"]):
        failure = _mapping(failure, f"$.retry_context.prior_failures[{index}]")
        _require_exact_fields(
            failure, prior_failure_fields, f"$.retry_context.prior_failures[{index}]"
        )
        _alias(
            failure["candidate_alias"],
            f"$.retry_context.prior_failures[{index}].candidate_alias",
        )
        _enum_value(
            failure["failure_kind"],
            RoutingReasonCode,
            f"$.retry_context.prior_failures[{index}].failure_kind",
        )
        invocation_number = failure["candidate_invocation_number"]
        if type(invocation_number) is not int or invocation_number < 1:
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD",
                f"$.retry_context.prior_failures[{index}].candidate_invocation_number",
                "expected positive integer",
            )
        _integer(
            failure["candidate_index"],
            f"$.retry_context.prior_failures[{index}].candidate_index",
        )
        if type(failure["known_terminal"]) is not bool:
            raise SnapshotError(
                "SNAPSHOT_INVALID_FIELD",
                f"$.retry_context.prior_failures[{index}].known_terminal",
                "expected boolean",
            )
    selected_invocation_number = captured_retry["selected_candidate_invocation_number"]
    if selected_invocation_number != counts.get(selection["candidate_alias"], 0) + 1:
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD",
            "$.retry_context.selected_candidate_invocation_number",
            "selected invocation number disagrees with captured candidate count",
        )
    source_hashes = _mapping(raw["source_hashes"], "$.source_hashes")
    _require_exact_fields(source_hashes, {"base", "profile", "runtime_override"}, "$.source_hashes")
    _validate_sha256(source_hashes["base"], "$.source_hashes.base")
    _validate_sha256(source_hashes["profile"], "$.source_hashes.profile", optional=True)
    _validate_sha256(
        source_hashes["runtime_override"],
        "$.source_hashes.runtime_override",
        optional=True,
    )
    snapshot_id = _string(raw["snapshot_id"], "$.snapshot_id")
    if not snapshot_id.startswith(SNAPSHOT_ID_PREFIX):
        raise SnapshotError("SNAPSHOT_INVALID_FIELD", "$.snapshot_id", "invalid ID prefix")
    for name in ("execution_id", "invocation_id", "project_id"):
        _string(raw[name], f"$.{name}")
    _enum_value(raw["logical_role"], LogicalRole, "$.logical_role")
    _enum_value(raw["lifecycle_role"], LifecycleRole, "$.lifecycle_role")
    _enum_value(raw["risk"], TaskRisk, "$.risk")
    if raw["selected_profile"] is not None:
        _alias(raw["selected_profile"], "$.selected_profile")
    return ExecutionConfigurationSnapshot(
        snapshot_version=version,
        snapshot_id=snapshot_id,
        resolved_config_hash=raw["resolved_config_hash"],
        selected_profile=_string(raw["selected_profile"], "$.selected_profile", nullable=True),
        runtime_override_revision=_integer(
            raw["runtime_override_revision"], "$.runtime_override_revision", nullable=True
        ),
        execution_id=_string(raw["execution_id"], "$.execution_id"),
        invocation_id=_string(raw["invocation_id"], "$.invocation_id"),
        project_id=_string(raw["project_id"], "$.project_id"),
        logical_role=_string(raw["logical_role"], "$.logical_role"),
        lifecycle_role=_string(raw["lifecycle_role"], "$.lifecycle_role"),
        risk=_string(raw["risk"], "$.risk"),
        required_capabilities=tuple(required_capabilities),
        selection=dict(raw["selection"]),
        candidate_evaluation=tuple(dict(item) for item in candidate_evaluation),
        review_constraints=dict(raw["review_constraints"]),
        availability=dict(raw["availability"]),
        retry_context=dict(raw["retry_context"]),
        source_hashes=dict(source_hashes),
        created_at=raw["created_at"],
    )


def verify_execution_snapshot(
    snapshot: ExecutionConfigurationSnapshot | Mapping[str, Any],
) -> ExecutionConfigurationSnapshot:
    """Verify the persisted facts and self-authenticating snapshot ID without current config."""

    parsed = snapshot_from_primitive(
        snapshot_to_primitive(snapshot)
        if isinstance(snapshot, ExecutionConfigurationSnapshot)
        else snapshot
    )
    primitive = snapshot_to_primitive(parsed)
    supplied_id = primitive.pop("snapshot_id")
    expected_id = SNAPSHOT_ID_PREFIX + sha256_hex(canonical_json_bytes(primitive))
    if supplied_id != expected_id:
        raise SnapshotError(
            "SNAPSHOT_ID_MISMATCH", "$.snapshot_id", "snapshot content does not match ID"
        )
    return parsed


def contributor_identity_from_snapshot(
    snapshot: ExecutionConfigurationSnapshot | Mapping[str, Any],
) -> ContributorIdentity:
    """Convert only verified persisted facts into a resolver contributor identity."""

    verified = verify_execution_snapshot(snapshot)
    selection = verified.selection
    try:
        return ContributorIdentity(
            snapshot_id=verified.snapshot_id,
            logical_role=LogicalRole(verified.logical_role),
            engine_alias=str(selection["engine_alias"]),
            provider_alias=str(selection["provider_alias"]),
            independence_group=str(selection["independence_group"]),
            model_alias=str(selection["model_alias"]),
        )
    except (KeyError, TypeError, ValueError):
        raise SnapshotError(
            "SNAPSHOT_INVALID_FIELD", "$.selection", "contributor identity fields are invalid"
        ) from None


class ExecutionSnapshotReadState(str, Enum):
    VERIFIED = "verified"
    LEGACY_UNRESOLVED = "legacy-unresolved"


@dataclass(frozen=True)
class ExecutionSnapshotReadResult:
    state: ExecutionSnapshotReadState
    snapshot: ExecutionConfigurationSnapshot | None
    automatic_redispatch_allowed: bool


def read_execution_snapshot_metadata(
    metadata: Mapping[str, Any] | None,
) -> ExecutionSnapshotReadResult:
    """Classify old metadata narrowly; malformed new snapshots fail instead of becoming legacy."""

    if metadata is None or "configuration_snapshot" not in metadata:
        return ExecutionSnapshotReadResult(
            ExecutionSnapshotReadState.LEGACY_UNRESOLVED, None, False
        )
    snapshot = verify_execution_snapshot(
        _mapping(metadata["configuration_snapshot"], "$.configuration_snapshot")
    )
    return ExecutionSnapshotReadResult(
        ExecutionSnapshotReadState.VERIFIED, snapshot, False
    )


def persist_execution_snapshot(
    store: Any,
    *,
    task_id: str,
    snapshot: ExecutionConfigurationSnapshot | Mapping[str, Any],
) -> dict[str, Any]:
    """Persist a complete verified pre-call snapshot using the existing artifact table."""

    verified = verify_execution_snapshot(snapshot)
    primitive = snapshot_to_primitive(verified)
    canonical_bytes = canonical_json_bytes(primitive)
    artifact_sha256 = sha256_hex(canonical_bytes)
    snapshot_hash = verified.snapshot_id[len(SNAPSHOT_ID_PREFIX) :]
    return store.record_artifact(
        artifact_id=verified.snapshot_id,
        task_id=task_id,
        kind="configuration_snapshot",
        stage="pre_provider_invocation",
        sha256=artifact_sha256,
        payload={
            "snapshot_id": verified.snapshot_id,
            "snapshot_hash": snapshot_hash,
            "artifact_sha256": artifact_sha256,
            "execution_id": verified.execution_id,
            "invocation_id": verified.invocation_id,
            "configuration_snapshot": primitive,
        },
    )


def load_persisted_execution_snapshot(
    store: Any, snapshot_id: str
) -> ExecutionConfigurationSnapshot:
    """Retrieve an artifact and verify artifact bytes, references, and snapshot identity."""

    artifact = store.get_artifact(snapshot_id)
    if artifact is None:
        raise SnapshotError(
            "SNAPSHOT_ARTIFACT_NOT_FOUND", "artifact", "snapshot artifact is missing"
        )
    if artifact.get("kind") != "configuration_snapshot" or artifact.get("id") != snapshot_id:
        raise SnapshotError(
            "SNAPSHOT_ARTIFACT_MISMATCH", "artifact", "artifact identity is invalid"
        )
    payload = _mapping(artifact.get("payload"), "artifact.payload")
    primitive = _mapping(
        payload.get("configuration_snapshot"),
        "artifact.payload.configuration_snapshot",
    )
    verified = verify_execution_snapshot(primitive)
    artifact_hash = sha256_hex(canonical_json_bytes(snapshot_to_primitive(verified)))
    expected_snapshot_hash = verified.snapshot_id[len(SNAPSHOT_ID_PREFIX) :]
    if (
        verified.snapshot_id != snapshot_id
        or payload.get("snapshot_id") != snapshot_id
        or payload.get("snapshot_hash") != expected_snapshot_hash
        or payload.get("artifact_sha256") != artifact_hash
        or artifact.get("sha256") != artifact_hash
        or payload.get("execution_id") != verified.execution_id
        or payload.get("invocation_id") != verified.invocation_id
    ):
        raise SnapshotError(
            "SNAPSHOT_ARTIFACT_MISMATCH", "artifact", "artifact references do not verify"
        )
    return verified


def attach_execution_snapshot_to_metadata(
    store: Any,
    *,
    execution_record_id: str,
    snapshot: ExecutionConfigurationSnapshot | Mapping[str, Any],
    artifact: Mapping[str, Any],
) -> dict[str, Any]:
    """Attach a verified snapshot and artifact reference after the execution row exists."""

    verified = verify_execution_snapshot(snapshot)
    if artifact.get("id") != verified.snapshot_id:
        raise SnapshotError(
            "SNAPSHOT_ARTIFACT_MISMATCH", "artifact.id", "artifact and snapshot differ"
        )
    artifact_sha = artifact.get("sha256")
    _validate_sha256(artifact_sha, "artifact.sha256")
    persisted = load_persisted_execution_snapshot(store, verified.snapshot_id)
    if (
        snapshot_to_primitive(persisted) != snapshot_to_primitive(verified)
        or store.get_artifact(verified.snapshot_id) != dict(artifact)
    ):
        raise SnapshotError(
            "SNAPSHOT_ARTIFACT_MISMATCH", "artifact", "persisted artifact and snapshot differ"
        )
    return store.attach_execution_configuration_snapshot(
        execution_record_id,
        snapshot=snapshot_to_primitive(verified),
        artifact_id=verified.snapshot_id,
        artifact_sha256=artifact_sha,
        snapshot_hash=verified.snapshot_id[len(SNAPSHOT_ID_PREFIX) :],
    )


__all__ = [
    "ExecutionConfigurationSnapshot",
    "ExecutionSnapshotReadResult",
    "ExecutionSnapshotReadState",
    "ResolvedControlPlaneConfig",
    "ResolvedEnvironmentOverride",
    "SNAPSHOT_ID_PREFIX",
    "SNAPSHOT_VERSION",
    "SnapshotError",
    "SourceHashMetadata",
    "attach_execution_snapshot_to_metadata",
    "build_execution_snapshot",
    "build_resolved_control_plane_config",
    "canonical_json_bytes",
    "contributor_identity_from_snapshot",
    "load_persisted_execution_snapshot",
    "persist_execution_snapshot",
    "read_execution_snapshot_metadata",
    "resolved_config_to_primitive",
    "sha256_hex",
    "snapshot_from_primitive",
    "snapshot_to_primitive",
    "verify_execution_snapshot",
]
