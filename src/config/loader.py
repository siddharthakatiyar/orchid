"""Strict YAML loading and deterministic five-layer configuration composition."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import DuplicateKeyError
from ruamel.yaml.tokens import AliasToken, AnchorToken, DirectiveToken, ScalarToken, TagToken

from .schema import (
    AppliedEnvironmentOverride,
    CONFIG_VERSION,
    ConfigDiagnostic,
    EnvironmentOverrideDeclaration,
    EnvironmentValueType,
    LoadedConfiguration,
    LoadedLayerSources,
    RuntimeOverrideDocument,
    RuntimeOverrideMetadata,
    validate_alias,
)
from .validation import ConfigError, build_control_plane_config, is_allowed_narrowing_path


MAX_CONFIG_BYTES = 1_048_576
MAX_CONFIG_DEPTH = 64
DEFAULT_BASE_PATH = Path("config/control-plane.yaml")
DEFAULT_RUNTIME_OVERRIDE_PATH = Path("var/state/config/runtime-override.json")

SAFE_DEFAULTS: dict[str, Any] = {
    "config_version": 1,
    "configuration_id": "control_plane",
    "runtime": {
        "reload": {"enabled": False, "failure_behavior": "pause_new_dispatch"},
        "limits": {
            "provider_timeout_seconds_default": 1800,
            "provider_timeout_seconds_max": 7200,
            "integration_git_timeout_seconds": 60,
            "context_max_bytes": 65536,
            "max_output_bytes": 1048576,
            "cancellation_grace_seconds": 2,
        },
        "concurrency": {
            "global": 1,
            "implementation": 1,
            "review": 1,
            "per_role": {},
            "per_engine": {},
            "per_provider": {},
        },
    },
    "environment_overrides": {},
    "engines": {},
    "providers": {},
    "models": {},
    "projects": {
        "defaults": {"provider_allowlist": [], "required_capabilities_by_role": {}},
        "entries": {},
    },
    "review_independence": {
        "immutable_floor": {"require_different_independence_group": True},
        "standard_reviewer": {
            "compare_against_roles": ["implementation_worker", "test_worker"],
            "require_different_provider_alias": False,
            "require_different_model_alias": False,
            "require_different_engine_alias": False,
        },
        "critical_reviewer": {
            "compare_against_roles": ["implementation_worker", "test_worker", "integration_investigator"],
            "require_different_provider_alias": True,
            "require_different_model_alias": True,
            "require_different_engine_alias": False,
        },
    },
    "roles": {},
    "future_routing": {
        "benchmark_qualification": {"enabled": False, "minimum_samples": None, "maximum_evidence_age_seconds": None},
        "expected_cost_per_accepted_task": {"enabled": False, "minimum_samples": None, "maximum_evidence_age_seconds": None},
    },
}


def _read_utf8_bytes(path: Path, *, max_bytes: int = MAX_CONFIG_BYTES) -> tuple[str, bytes]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise ConfigError("CFG_FILE_NOT_FOUND", str(path), "configuration file does not exist") from None
    except OSError:
        raise ConfigError("CFG_FILE_READ", str(path), "configuration file cannot be read") from None
    if len(raw) > max_bytes:
        raise ConfigError("CFG_INPUT_TOO_LARGE", str(path), f"configuration exceeds {max_bytes} bytes")
    try:
        return raw.decode("utf-8", errors="strict"), raw
    except UnicodeDecodeError:
        raise ConfigError("CFG_INVALID_UTF8", str(path), "configuration is not valid UTF-8") from None


def _scan_yaml(text: str, path: Path) -> None:
    yaml = YAML(typ="safe", pure=True)
    yaml.version = (1, 2)
    document_starts = 0
    try:
        for token in yaml.scan(text):
            if isinstance(token, AnchorToken):
                raise ConfigError("CFG_YAML_ANCHOR", str(path), "YAML anchors are forbidden")
            if isinstance(token, AliasToken):
                raise ConfigError("CFG_YAML_ALIAS", str(path), "YAML aliases are forbidden")
            if isinstance(token, TagToken):
                raise ConfigError("CFG_YAML_TAG", str(path), "YAML tags are forbidden")
            if isinstance(token, DirectiveToken) and token.name != "YAML":
                raise ConfigError("CFG_YAML_TAG", str(path), "YAML tag directives are forbidden")
            if isinstance(token, DirectiveToken) and token.name == "YAML" and token.value != (1, 2):
                raise ConfigError("CFG_YAML_VERSION", str(path), "only YAML 1.2 is supported")
            if token.__class__.__name__ == "DocumentStartToken":
                document_starts += 1
                if document_starts > 1:
                    raise ConfigError("CFG_YAML_MULTIPLE_DOCUMENTS", str(path), "multiple YAML documents are forbidden")
            if isinstance(token, ScalarToken) and token.value == "<<":
                raise ConfigError("CFG_YAML_MERGE_KEY", str(path), "YAML merge keys are forbidden")
    except ConfigError:
        raise
    except Exception:
        raise ConfigError("CFG_YAML_PARSE", str(path), "invalid YAML syntax") from None


def _detach(value: Any, path: str, depth: int = 0) -> Any:
    if depth > MAX_CONFIG_DEPTH:
        raise ConfigError("CFG_INPUT_TOO_DEEP", path, f"configuration nesting exceeds {MAX_CONFIG_DEPTH}")
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ConfigError("CFG_YAML_KEY", path, "mapping keys must be strings")
            result[key] = _detach(item, f"{path}.{key}", depth + 1)
        return result
    if isinstance(value, list):
        return [_detach(item, f"{path}[{index}]", depth + 1) for index, item in enumerate(value)]
    if value is None or type(value) in {str, bool, int}:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ConfigError("CFG_NONFINITE_NUMBER", path, "number must be finite")
        return value
    raise ConfigError("CFG_YAML_SCALAR", path, "unsupported YAML scalar type")


def _load_yaml_primitives_with_raw(path: str | Path) -> tuple[dict[str, Any], bytes]:
    source = Path(path)
    text, raw = _read_utf8_bytes(source)
    _scan_yaml(text, source)
    yaml = YAML(typ="safe", pure=True)
    yaml.version = (1, 2)
    yaml.allow_duplicate_keys = False
    try:
        documents = list(yaml.load_all(text))
    except DuplicateKeyError:
        raise ConfigError("CFG_YAML_DUPLICATE_KEY", str(source), "duplicate mapping key") from None
    except Exception:
        raise ConfigError("CFG_YAML_PARSE", str(source), "invalid YAML syntax") from None
    if len(documents) != 1:
        code = "CFG_YAML_MULTIPLE_DOCUMENTS" if len(documents) > 1 else "CFG_YAML_EMPTY"
        raise ConfigError(code, str(source), "exactly one YAML document is required")
    document = _detach(documents[0], "$")
    if not isinstance(document, dict):
        raise ConfigError("CFG_TYPE", "$", "top-level configuration must be a mapping")
    return document, raw


def load_yaml_primitives(path: str | Path) -> dict[str, Any]:
    """Strictly load one YAML mapping into detached ordinary primitives."""

    document, _ = _load_yaml_primitives_with_raw(path)
    return document


def _merge(lower: Mapping[str, Any], higher: Mapping[str, Any]) -> dict[str, Any]:
    result = deepcopy(dict(lower))
    for key, value in higher.items():
        if key in result and isinstance(result[key], Mapping) and isinstance(value, Mapping):
            result[key] = _merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _find_null(value: Any, path: str = "$") -> str | None:
    if value is None:
        return path
    if isinstance(value, Mapping):
        for key in sorted(value):
            found = _find_null(value[key], f"{path}.{key}")
            if found is not None:
                return found
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found = _find_null(item, f"{path}[{index}]")
            if found is not None:
                return found
    return None


def _profile_document(raw: dict[str, Any], profile_name: str, base: Mapping[str, Any]) -> dict[str, Any]:
    allowed = set(SAFE_DEFAULTS) | {"profile"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ConfigError("CFG_UNKNOWN_FIELD", f"$.{unknown[0]}", "unknown profile field")
    for required in ("config_version", "profile"):
        if required not in raw:
            raise ConfigError("CFG_MISSING_FIELD", f"$.{required}", "required profile field is missing")
    if raw["config_version"] != CONFIG_VERSION or raw["config_version"] != base.get("config_version"):
        raise ConfigError("CFG_PROFILE_VERSION", "$.config_version", "profile and base versions must match version 1")
    if raw["profile"] != profile_name:
        raise ConfigError("CFG_PROFILE_NAME", "$.profile", "profile metadata must match its selected filename")
    if "environment_overrides" in raw:
        raise ConfigError("CFG_PROFILE_ENV_DECLARATION", "$.environment_overrides", "profiles cannot redefine environment overrides")
    if "configuration_id" in raw and raw["configuration_id"] != base.get("configuration_id"):
        raise ConfigError("CFG_PROFILE_ID", "$.configuration_id", "profile configuration ID must match the base")
    null_path = _find_null(raw)
    if null_path is not None:
        raise ConfigError("CFG_NULL_DELETE", null_path, "null deletion is forbidden in profiles")
    result = dict(raw)
    del result["profile"]
    return result


def parse_environment_value(value_type: EnvironmentValueType, raw: str, path: str = "environment") -> Any:
    """Parse one declared environment value without exposing it in errors."""

    if not isinstance(raw, str):
        raise ConfigError("CFG_ENV_VALUE", path, "environment override value must be a string")
    if value_type is EnvironmentValueType.STRING:
        return raw
    if value_type is EnvironmentValueType.BOOLEAN:
        normalized = raw.lower()
        if normalized not in {"true", "false"}:
            raise ConfigError("CFG_ENV_VALUE", path, "expected true or false")
        return normalized == "true"
    if value_type is EnvironmentValueType.INTEGER:
        digits = raw[1:] if raw.startswith("-") else raw
        if not digits.isdigit() or not digits:
            raise ConfigError("CFG_ENV_VALUE", path, "expected an integer without decimal or exponent syntax")
        return int(raw)
    if value_type is EnvironmentValueType.NUMBER:
        try:
            number = float(raw)
        except ValueError:
            raise ConfigError("CFG_ENV_VALUE", path, "expected a finite number") from None
        if not math.isfinite(number):
            raise ConfigError("CFG_ENV_VALUE", path, "expected a finite number")
        return number
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        raise ConfigError("CFG_ENV_VALUE", path, "expected a JSON array of strings") from None
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ConfigError("CFG_ENV_VALUE", path, "expected a JSON array of strings")
    return value


def _pointer_parts(path: str) -> tuple[str, ...]:
    if not path.startswith("/") or "~" in path:
        raise ConfigError("CFG_OVERRIDE_PATH", path, "invalid configuration pointer")
    parts = tuple(path[1:].split("/"))
    if not parts or any(not part for part in parts):
        raise ConfigError("CFG_OVERRIDE_PATH", path, "invalid configuration pointer")
    return parts


def _get_path(document: Mapping[str, Any], path: str) -> Any:
    current: Any = document
    for part in _pointer_parts(path):
        if not isinstance(current, Mapping) or part not in current:
            raise ConfigError("CFG_OVERRIDE_TARGET", path, "override target does not exist")
        current = current[part]
    return current


def _set_path(document: dict[str, Any], path: str, value: Any) -> None:
    parts = _pointer_parts(path)
    current: dict[str, Any] = document
    for part in parts[:-1]:
        item = current.get(part)
        if not isinstance(item, dict):
            raise ConfigError("CFG_OVERRIDE_TARGET", path, "override target does not exist")
        current = item
    if parts[-1] not in current:
        raise ConfigError("CFG_OVERRIDE_TARGET", path, "override target does not exist")
    current[parts[-1]] = deepcopy(value)


def _ensure_narrowing(old: Any, new: Any, path: str) -> None:
    if type(old) is bool:
        if type(new) is not bool or (old is False and new is True):
            raise ConfigError("CFG_AUTHORITY_WIDENING", path, "override may disable but cannot enable")
        return
    if isinstance(old, (int, float)) and not isinstance(old, bool):
        if isinstance(new, bool) or not isinstance(new, (int, float)) or not math.isfinite(float(new)) or new <= 0 or new > old:
            raise ConfigError("CFG_AUTHORITY_WIDENING", path, "numeric override must be finite, positive, and no greater than the lower layer")
        return
    if isinstance(old, list):
        if not isinstance(new, (list, tuple)) or any(item not in old for item in new):
            raise ConfigError("CFG_AUTHORITY_WIDENING", path, "list override must be a subset of the lower layer")
        return
    raise ConfigError("CFG_AUTHORITY_WIDENING", path, "target has no version-1 narrowing operation")


def _apply_narrowing(document: dict[str, Any], path: str, value: Any) -> None:
    if not is_allowed_narrowing_path(path):
        raise ConfigError("CFG_OVERRIDE_PATH", path, "target is not an allowed narrowing path")
    old = _get_path(document, path)
    _ensure_narrowing(old, value, path)
    if isinstance(old, list) and isinstance(value, tuple):
        value = list(value)
    _set_path(document, path, value)


def _load_runtime_override(
    path: Path, *, previous_revision: int | None
) -> tuple[RuntimeOverrideDocument, bytes]:
    text, source_bytes = _read_utf8_bytes(path)

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ConfigError("CFG_RUNTIME_DUPLICATE_KEY", str(path), "duplicate runtime override key")
            result[key] = value
        return result

    try:
        raw = json.loads(
            text,
            object_pairs_hook=pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
    except ConfigError:
        raise
    except (json.JSONDecodeError, ValueError):
        raise ConfigError("CFG_RUNTIME_JSON", str(path), "invalid runtime override JSON") from None
    raw = _detach(raw, "$")
    if not isinstance(raw, dict):
        raise ConfigError("CFG_TYPE", "$", "runtime override must be a mapping")
    required = {"override_version", "revision", "actor", "reason", "created_at", "patch"}
    optional = {"expires_at"}
    unknown = sorted(set(raw) - required - optional)
    missing = sorted(required - set(raw))
    if unknown:
        raise ConfigError("CFG_UNKNOWN_FIELD", f"$.{unknown[0]}", "unknown runtime override field")
    if missing:
        raise ConfigError("CFG_MISSING_FIELD", f"$.{missing[0]}", "required runtime override field is missing")
    if type(raw["override_version"]) is not int or raw["override_version"] != 1:
        raise ConfigError("CFG_RUNTIME_VERSION", "$.override_version", "unsupported runtime override version")
    revision = raw["revision"]
    if type(revision) is not int or revision <= 0:
        raise ConfigError("CFG_RUNTIME_REVISION", "$.revision", "runtime revision must be a positive integer")
    if previous_revision is not None and revision <= previous_revision:
        raise ConfigError("CFG_RUNTIME_REVISION", "$.revision", "runtime revision must increase monotonically")
    actor = raw["actor"]
    reason = raw["reason"]
    if not isinstance(actor, str) or not actor.strip():
        raise ConfigError("CFG_RUNTIME_ACTOR", "$.actor", "actor must be a non-empty string")
    if not isinstance(reason, str) or not reason.strip():
        raise ConfigError("CFG_RUNTIME_REASON", "$.reason", "reason must be a non-empty string")
    created = _parse_timestamp(raw["created_at"], "$.created_at")
    expires_raw = raw.get("expires_at")
    expires = None if expires_raw is None else _parse_timestamp(expires_raw, "$.expires_at")
    if expires is not None and expires <= created:
        raise ConfigError("CFG_RUNTIME_EXPIRY", "$.expires_at", "expiry must be later than creation")
    patch = raw["patch"]
    if not isinstance(patch, dict):
        raise ConfigError("CFG_TYPE", "$.patch", "patch must be a mapping")
    null_path = _find_null(patch, "$.patch")
    if null_path is not None:
        raise ConfigError("CFG_NULL_DELETE", null_path, "null deletion is forbidden in runtime patches")
    return RuntimeOverrideDocument(
        override_version=1,
        revision=revision,
        actor=actor,
        reason=reason,
        created_at=raw["created_at"],
        expires_at=expires_raw,
        patch=patch,
    ), source_bytes


def _parse_timestamp(value: Any, path: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ConfigError("CFG_TIMESTAMP", path, "expected an RFC 3339 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ConfigError("CFG_TIMESTAMP", path, "expected an RFC 3339 timestamp") from None
    if parsed.tzinfo is None:
        raise ConfigError("CFG_TIMESTAMP", path, "timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _flatten_patch(value: Mapping[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    result: list[tuple[str, Any]] = []
    for key in sorted(value):
        if not isinstance(key, str) or not key or "/" in key or "~" in key:
            raise ConfigError("CFG_OVERRIDE_PATH", f"$.patch{prefix}", "invalid runtime patch key")
        item = value[key]
        path = f"{prefix}/{key}"
        if isinstance(item, Mapping):
            result.extend(_flatten_patch(item, path))
        else:
            result.append((path, item))
    return result


def load_configuration(
    base_path: str | Path = DEFAULT_BASE_PATH,
    *,
    profile_name: str | None = None,
    environment: Mapping[str, str] | None = None,
    runtime_override_path: str | Path | None = DEFAULT_RUNTIME_OVERRIDE_PATH,
    previous_runtime_revision: int | None = None,
    now: datetime | None = None,
) -> LoadedConfiguration:
    """Load safe defaults, base, one profile, declared environment, then runtime override."""

    environment = environment if environment is not None else {}
    base_path = Path(base_path)
    base_raw, base_source_bytes = _load_yaml_primitives_with_raw(base_path)
    if "config_version" not in base_raw:
        raise ConfigError("CFG_MISSING_FIELD", "$.config_version", "base configuration version is required")
    if type(base_raw["config_version"]) is not int or base_raw["config_version"] != CONFIG_VERSION:
        raise ConfigError("CFG_UNSUPPORTED_VERSION", "$.config_version", "unsupported configuration version")
    base_merged = _merge(SAFE_DEFAULTS, base_raw)
    base_config = build_control_plane_config(base_merged)

    selected_from_environment = environment.get("ORCHID_CONFIG_PROFILE")
    if profile_name is not None and selected_from_environment is not None and profile_name != selected_from_environment:
        raise ConfigError("CFG_PROFILE_CONFLICT", "ORCHID_CONFIG_PROFILE", "explicit and environment profile selections conflict")
    selected = profile_name if profile_name is not None else selected_from_environment
    profile_path: Path | None = None
    profile_source_bytes: bytes | None = None
    merged = base_merged
    if selected is not None:
        try:
            validate_alias(selected, field_name="profile")
        except ValueError:
            raise ConfigError("CFG_PROFILE_NAME", "ORCHID_CONFIG_PROFILE", "unsafe profile name") from None
        profile_path = base_path.parent / "profiles" / f"{selected}.yaml"
        loaded_profile, profile_source_bytes = _load_yaml_primitives_with_raw(profile_path)
        profile_raw = _profile_document(loaded_profile, selected, base_raw)
        merged = _merge(merged, profile_raw)
        build_control_plane_config(merged)

    applied_environment: list[str] = []
    applied_environment_records: list[AppliedEnvironmentOverride] = []
    for name, declaration in sorted(base_config.environment_overrides.items()):
        if name in environment:
            value = parse_environment_value(declaration.type, environment[name], name)
            _apply_narrowing(merged, declaration.path, value)
            applied_environment.append(name)
            applied_environment_records.append(
                AppliedEnvironmentOverride(
                    name=name,
                    target_path=declaration.path,
                    parsed_value=value,
                )
            )
    build_control_plane_config(merged)

    diagnostics: list[ConfigDiagnostic] = []
    runtime_path = Path(runtime_override_path) if runtime_override_path is not None else None
    runtime_revision: int | None = None
    runtime_applied = False
    runtime_source_bytes: bytes | None = None
    runtime_metadata: RuntimeOverrideMetadata | None = None
    if runtime_path is not None and runtime_path.exists():
        override, runtime_source_bytes = _load_runtime_override(
            runtime_path, previous_revision=previous_runtime_revision
        )
        runtime_revision = override.revision
        runtime_metadata = RuntimeOverrideMetadata(
            actor=override.actor,
            created_at=override.created_at,
            expires_at=override.expires_at,
            reason_sha256=sha256(override.reason.encode("utf-8")).hexdigest(),
        )
        current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        expires = None if override.expires_at is None else _parse_timestamp(override.expires_at, "$.expires_at")
        if expires is not None and expires <= current_time:
            diagnostics.append(ConfigDiagnostic("CFG_RUNTIME_OVERRIDE_EXPIRED", "$.expires_at", "expired runtime override ignored"))
        else:
            leaves = _flatten_patch(override.patch)
            for target, value in leaves:
                _apply_narrowing(merged, target, value)
            runtime_applied = True

    config = build_control_plane_config(merged)
    sources = LoadedLayerSources(
        defaults_version="config_defaults_v1",
        base_path=str(base_path),
        profile_name=selected,
        profile_path=None if profile_path is None else str(profile_path),
        environment_override_names=tuple(applied_environment),
        runtime_override_path=None if runtime_path is None or not runtime_path.exists() else str(runtime_path),
        runtime_override_revision=runtime_revision,
        runtime_override_applied=runtime_applied,
        base_sha256=sha256(base_source_bytes).hexdigest(),
        profile_sha256=(
            None if profile_source_bytes is None else sha256(profile_source_bytes).hexdigest()
        ),
        runtime_override_sha256=(
            None
            if runtime_source_bytes is None or not runtime_applied
            else sha256(runtime_source_bytes).hexdigest()
        ),
        environment_overrides=tuple(applied_environment_records),
        runtime_override_metadata=runtime_metadata,
    )
    return LoadedConfiguration(config=config, sources=sources, diagnostics=tuple(diagnostics))


__all__ = [
    "ConfigError",
    "MAX_CONFIG_BYTES",
    "MAX_CONFIG_DEPTH",
    "SAFE_DEFAULTS",
    "load_configuration",
    "load_yaml_primitives",
    "parse_environment_value",
]
