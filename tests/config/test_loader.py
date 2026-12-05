import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from config.loader import (
    ConfigError,
    MAX_CONFIG_DEPTH,
    load_configuration,
    load_yaml_primitives,
    parse_environment_value,
)
from config.schema import EnvironmentValueType, FallbackCondition, LogicalRole, to_primitive


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "config" / "control-plane.yaml"
PROFILES = ("codex_heavy", "claude_max_active", "deepseek_economy", "mock_a", "mock_b")


def _write(path: Path, text: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def _copy_config(tmp_path: Path) -> Path:
    target = tmp_path / "config"
    shutil.copytree(ROOT / "config", target)
    return target / "control-plane.yaml"


def _runtime(path: Path, patch: dict, *, revision: int = 1, expires_at=None) -> Path:
    return _write(
        path,
        json.dumps(
            {
                "override_version": 1,
                "revision": revision,
                "actor": "test_operator",
                "reason": "test narrowing",
                "created_at": "2026-08-31T00:00:00Z",
                "expires_at": expires_at,
                "patch": patch,
            }
        ),
    )


def test_committed_base_loads():
    loaded = load_configuration(BASE, environment={}, runtime_override_path=None)
    assert loaded.config.config_version == 1
    assert set(loaded.config.roles) == set(LogicalRole)
    assert loaded.config.projects.defaults.provider_allowlist == frozenset()
    assert set(loaded.config.projects.entries) == {"truth-slice-demo"}


def test_pull_request_mode_is_per_project(tmp_path):
    raw = load_yaml_primitives(BASE)
    raw["projects"]["entries"]["truth-slice-demo"]["integration_mode"] = "pull_request"
    path = _write(tmp_path / "control-plane.yaml", json.dumps(raw))
    projects = load_configuration(path, environment={}, runtime_override_path=None).config.projects
    assert projects.entries["truth-slice-demo"].integration_mode.value == "pull_request"
    assert projects.defaults.integration_mode.value == "local_ff"

    raw["projects"]["defaults"]["integration_mode"] = "pull_request"
    _write(path, json.dumps(raw))
    with pytest.raises(ConfigError, match="pull_request must be enabled per project"):
        load_configuration(path, environment={}, runtime_override_path=None)


@pytest.mark.parametrize("profile", PROFILES)
def test_every_committed_profile_loads(profile):
    loaded = load_configuration(BASE, profile_name=profile, environment={}, runtime_override_path=None)
    assert loaded.sources.profile_name == profile


def test_mock_acceptance_profile_mappings():
    a = load_configuration(BASE, profile_name="mock_a", environment={}, runtime_override_path=None).config
    b = load_configuration(BASE, profile_name="mock_b", environment={}, runtime_override_path=None).config
    assert a.roles[LogicalRole.PARENT_ORCHESTRATOR].candidates["mock_parent"].model == "mock_model_a"
    assert a.roles[LogicalRole.IMPLEMENTATION_WORKER].candidates["mock_implementation"].model == "mock_model_b"
    assert a.roles[LogicalRole.STANDARD_REVIEWER].candidates["mock_reviewer"].model == "mock_model_c"
    assert b.roles[LogicalRole.PARENT_ORCHESTRATOR].candidates["mock_parent"].model == "mock_model_c"
    assert b.roles[LogicalRole.IMPLEMENTATION_WORKER].candidates["mock_implementation"].model == "mock_model_a"
    assert b.roles[LogicalRole.STANDARD_REVIEWER].candidates["mock_reviewer"].model == "mock_model_b"


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("a: 1\na: 2\n", "CFG_YAML_DUPLICATE_KEY"),
        ("<<: 1\n<<: 2\n", "CFG_YAML_MERGE_KEY"),
        ("a: &anchor 1\n", "CFG_YAML_ANCHOR"),
        ("a: *anchor\n", "CFG_YAML_ALIAS"),
        ("<<: {a: 1}\n", "CFG_YAML_MERGE_KEY"),
        ("a: !custom value\n", "CFG_YAML_TAG"),
        ("---\na: 1\n---\nb: 2\n", "CFG_YAML_MULTIPLE_DOCUMENTS"),
        ("%YAML 1.1\n---\na: 1\n", "CFG_YAML_VERSION"),
        ("a: .nan\n", "CFG_NONFINITE_NUMBER"),
    ],
)
def test_strict_yaml_rejections(tmp_path, text, code):
    path = _write(tmp_path / "invalid.yaml", text)
    with pytest.raises(ConfigError) as error:
        load_yaml_primitives(path)
    assert error.value.code == code


def test_invalid_utf8_is_rejected(tmp_path):
    path = _write(tmp_path / "invalid.yaml", b"config_version: \xff\n")
    with pytest.raises(ConfigError) as error:
        load_yaml_primitives(path)
    assert error.value.code == "CFG_INVALID_UTF8"


def test_excessive_depth_is_rejected(tmp_path):
    nested = "value"
    for _ in range(MAX_CONFIG_DEPTH + 2):
        nested = f"[{nested}]"
    path = _write(tmp_path / "deep.yaml", f"root: {nested}\n")
    with pytest.raises(ConfigError) as error:
        load_yaml_primitives(path)
    assert error.value.code == "CFG_INPUT_TOO_DEEP"


def test_unknown_fields_and_versions_are_rejected(tmp_path):
    raw = load_yaml_primitives(BASE)
    raw["unexpected"] = True
    path = _write(tmp_path / "unknown.yaml", json.dumps(raw))
    with pytest.raises(ConfigError) as error:
        load_configuration(path, environment={}, runtime_override_path=None)
    assert error.value.code == "CFG_UNKNOWN_FIELD"
    del raw["unexpected"]
    raw["config_version"] = 2
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load_configuration(path, environment={}, runtime_override_path=None)
    assert error.value.code == "CFG_UNSUPPORTED_VERSION"


def test_environment_declaration_target_must_exist(tmp_path):
    raw = load_yaml_primitives(BASE)
    raw["environment_overrides"]["ORCHID_MISSING_PROVIDER"] = {
        "path": "/providers/missing_provider/enabled",
        "type": "boolean",
    }
    path = _write(tmp_path / "missing-target.yaml", json.dumps(raw))
    with pytest.raises(ConfigError) as error:
        load_configuration(path, environment={}, runtime_override_path=None)
    assert error.value.code == "CFG_OVERRIDE_TARGET"


def test_errors_are_deterministic_and_redact_values(tmp_path):
    secret = "FAKE_OPENAI_KEY_value_that_must_not_leak"
    raw = load_yaml_primitives(BASE)
    raw["zzz_unknown"] = secret
    raw["aaa_unknown"] = secret
    path = _write(tmp_path / "redact.yaml", json.dumps(raw))
    messages = []
    for _ in range(2):
        with pytest.raises(ConfigError) as error:
            load_configuration(path, environment={}, runtime_override_path=None)
        messages.append(str(error.value))
    assert messages[0] == messages[1]
    assert "aaa_unknown" in messages[0]
    assert secret not in messages[0]


@pytest.mark.parametrize(
    ("kind", "raw", "expected"),
    [
        (EnvironmentValueType.STRING, "value", "value"),
        (EnvironmentValueType.INTEGER, "-12", -12),
        (EnvironmentValueType.NUMBER, "1.25e2", 125.0),
        (EnvironmentValueType.BOOLEAN, "TrUe", True),
        (EnvironmentValueType.STRING_ARRAY, '["a", "b"]', ["a", "b"]),
    ],
)
def test_environment_value_types(kind, raw, expected):
    assert parse_environment_value(kind, raw) == expected


@pytest.mark.parametrize(
    ("kind", "raw"),
    [
        (EnvironmentValueType.BOOLEAN, "yes"),
        (EnvironmentValueType.INTEGER, "1.0"),
        (EnvironmentValueType.INTEGER, "1e2"),
        (EnvironmentValueType.NUMBER, "NaN"),
        (EnvironmentValueType.NUMBER, "inf"),
        (EnvironmentValueType.STRING_ARRAY, '["a", 2]'),
    ],
)
def test_invalid_environment_values_fail(kind, raw):
    with pytest.raises(ConfigError):
        parse_environment_value(kind, raw)


def test_five_layer_precedence_and_merge_semantics(tmp_path):
    base = _copy_config(tmp_path)
    profile = base.parent / "profiles" / "layer_test.yaml"
    _write(
        profile,
        """config_version: 1
profile: layer_test
runtime:
  concurrency:
    global: 3
roles:
  parent_orchestrator:
    selection:
      fallback_on: [timeout]
    candidates:
      mock_parent:
        timeout_seconds: 20
""",
    )
    runtime = _runtime(tmp_path / "runtime.json", {"runtime": {"concurrency": {"global": 1}}})
    assert load_configuration(base, environment={}, runtime_override_path=None).config.runtime.concurrency.global_limit == 4
    profile_only = load_configuration(base, profile_name="layer_test", environment={}, runtime_override_path=None)
    assert profile_only.config.runtime.concurrency.global_limit == 3
    parent = profile_only.config.roles[LogicalRole.PARENT_ORCHESTRATOR]
    assert parent.candidates["mock_parent"].engine == "mock_local"
    assert parent.candidates["mock_parent"].timeout_seconds == 20
    assert parent.selection.fallback_on == frozenset({FallbackCondition.TIMEOUT})
    env = {"ORCHID_GLOBAL_MAX_CONCURRENCY": "2"}
    environment_only = load_configuration(base, profile_name="layer_test", environment=env, runtime_override_path=None)
    assert environment_only.config.runtime.concurrency.global_limit == 2
    final = load_configuration(base, profile_name="layer_test", environment=env, runtime_override_path=runtime)
    assert final.config.runtime.concurrency.global_limit == 1
    assert final.sources.runtime_override_applied is True


def test_safe_defaults_fill_omitted_base_values(tmp_path):
    raw = load_yaml_primitives(BASE)
    del raw["runtime"]["concurrency"]["global"]
    path = _write(tmp_path / "control-plane.yaml", json.dumps(raw))
    loaded = load_configuration(path, environment={}, runtime_override_path=None)
    assert loaded.config.runtime.concurrency.global_limit == 1


def test_null_deletion_and_profile_declaration_are_rejected(tmp_path):
    base = _copy_config(tmp_path)
    _write(base.parent / "profiles" / "null_profile.yaml", "config_version: 1\nprofile: null_profile\nruntime:\n  concurrency:\n    global: null\n")
    with pytest.raises(ConfigError) as error:
        load_configuration(base, profile_name="null_profile", environment={}, runtime_override_path=None)
    assert error.value.code == "CFG_NULL_DELETE"
    _write(base.parent / "profiles" / "env_profile.yaml", "config_version: 1\nprofile: env_profile\nenvironment_overrides: {}\n")
    with pytest.raises(ConfigError) as error:
        load_configuration(base, profile_name="env_profile", environment={}, runtime_override_path=None)
    assert error.value.code == "CFG_PROFILE_ENV_DECLARATION"


@pytest.mark.parametrize("name", ["mock-a", "../mock_a", "mock_a.yaml", "mock/a", " mock_a", "mock_a "])
def test_unsafe_profile_names_are_rejected(name):
    with pytest.raises(ConfigError) as error:
        load_configuration(BASE, profile_name=name, environment={}, runtime_override_path=None)
    assert error.value.code == "CFG_PROFILE_NAME"


def test_only_one_profile_selection_is_allowed():
    with pytest.raises(ConfigError) as error:
        load_configuration(BASE, profile_name="mock_a", environment={"ORCHID_CONFIG_PROFILE": "mock_b"}, runtime_override_path=None)
    assert error.value.code == "CFG_PROFILE_CONFLICT"


def test_environment_runs_after_profile_and_cannot_widen():
    loaded = load_configuration(
        BASE,
        profile_name="deepseek_economy",
        environment={"ORCHID_DEEPSEEK_ENABLED": "false"},
        runtime_override_path=None,
    )
    assert loaded.config.providers["deepseek_primary"].enabled is False
    with pytest.raises(ConfigError) as error:
        load_configuration(BASE, environment={"ORCHID_DEEPSEEK_ENABLED": "true"}, runtime_override_path=None)
    assert error.value.code == "CFG_AUTHORITY_WIDENING"


def test_runtime_override_narrowing_allowed_paths_and_revision(tmp_path):
    runtime = _runtime(
        tmp_path / "runtime.json",
        {
            "engines": {"mock_local": {"enabled": False}},
            "projects": {"entries": {"truth-slice-demo": {"provider_allowlist": ["mock_a_provider"]}}},
        },
        revision=4,
    )
    loaded = load_configuration(BASE, environment={}, runtime_override_path=runtime, previous_runtime_revision=3)
    assert loaded.config.engines["mock_local"].enabled is False
    assert loaded.config.projects.entries["truth-slice-demo"].provider_allowlist == frozenset({"mock_a_provider"})
    with pytest.raises(ConfigError) as error:
        load_configuration(BASE, environment={}, runtime_override_path=runtime, previous_runtime_revision=4)
    assert error.value.code == "CFG_RUNTIME_REVISION"


def test_runtime_override_expiry_field_is_optional(tmp_path):
    runtime = _runtime(tmp_path / "runtime.json", {"runtime": {"concurrency": {"global": 1}}})
    raw = json.loads(runtime.read_text(encoding="utf-8"))
    del raw["expires_at"]
    runtime.write_text(json.dumps(raw), encoding="utf-8")
    loaded = load_configuration(BASE, environment={}, runtime_override_path=runtime)
    assert loaded.config.runtime.concurrency.global_limit == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"providers": {"deepseek_primary": {"enabled": True}}},
        {"runtime": {"concurrency": {"global": 99}}},
        {"projects": {"entries": {"truth-slice-demo": {"provider_allowlist": ["openai_primary"]}}}},
        {"models": {"openai_general": {"native_model_id": "changed"}}},
        {"review_independence": {"immutable_floor": {"require_different_independence_group": False}}},
    ],
)
def test_runtime_override_cannot_widen_or_change_forbidden_paths(tmp_path, patch):
    runtime = _runtime(tmp_path / "runtime.json", patch)
    with pytest.raises(ConfigError) as error:
        load_configuration(BASE, environment={}, runtime_override_path=runtime)
    assert error.value.code in {"CFG_AUTHORITY_WIDENING", "CFG_OVERRIDE_PATH"}


def test_expired_runtime_override_is_ignored_with_diagnostic(tmp_path):
    runtime = _runtime(tmp_path / "runtime.json", {"runtime": {"concurrency": {"global": 1}}}, expires_at="2026-08-31T01:00:00Z")
    loaded = load_configuration(BASE, environment={}, runtime_override_path=runtime, now=datetime(2026, 8, 31, 2, tzinfo=timezone.utc))
    assert loaded.config.runtime.concurrency.global_limit == 4
    assert [diagnostic.code for diagnostic in loaded.diagnostics] == ["CFG_RUNTIME_OVERRIDE_EXPIRED"]
    assert loaded.sources.runtime_override_applied is False


def test_repeated_loads_are_equivalent():
    first = to_primitive(load_configuration(BASE, profile_name="mock_b", environment={}, runtime_override_path=None))
    second = to_primitive(load_configuration(BASE, profile_name="mock_b", environment={}, runtime_override_path=None))
    assert first == second


class GuardedEnvironment(dict):
    def __init__(self):
        super().__init__(
            {
                "UNRELATED_SECRET": "unrelated-value",
                "FAKE_AWS_SECRET": "aws-value",
                "FAKE_OPENAI_KEY": "openai-value",
                "FAKE_ANTHROPIC_KEY": "anthropic-value",
                "OPENAI_API_KEY": "credential-value",
            }
        )
        self.accessed = []

    def __getitem__(self, key):
        self.accessed.append(key)
        if key in self:
            raise AssertionError(f"loader accessed forbidden value for {key}")
        return super().__getitem__(key)

    def get(self, key, default=None):
        self.accessed.append(key)
        if key in self and key != "ORCHID_CONFIG_PROFILE":
            raise AssertionError(f"loader accessed forbidden value for {key}")
        return super().get(key, default)


def test_unrelated_and_credential_environment_values_are_never_accessed_or_serialized():
    environment = GuardedEnvironment()
    loaded = load_configuration(BASE, environment=environment, runtime_override_path=None)
    assert environment.accessed == ["ORCHID_CONFIG_PROFILE"]
    encoded = json.dumps(to_primitive(loaded), sort_keys=True)
    for name in ("UNRELATED_SECRET", "FAKE_AWS_SECRET", "FAKE_OPENAI_KEY", "FAKE_ANTHROPIC_KEY"):
        assert name not in encoded
    for value in ("unrelated-value", "aws-value", "openai-value", "anthropic-value", "credential-value"):
        assert value not in encoded


def test_loaded_sources_capture_raw_hashes_and_safe_declared_override_metadata():
    loaded = load_configuration(
        BASE,
        profile_name="mock_a",
        environment={"ORCHID_GLOBAL_MAX_CONCURRENCY": "2"},
        runtime_override_path=None,
    )
    assert loaded.sources.base_sha256 is not None
    assert loaded.sources.profile_sha256 is not None
    assert loaded.sources.runtime_override_sha256 is None
    assert loaded.sources.environment_override_names == (
        "ORCHID_GLOBAL_MAX_CONCURRENCY",
    )
    assert len(loaded.sources.environment_overrides) == 1
    applied = loaded.sources.environment_overrides[0]
    assert applied.name == "ORCHID_GLOBAL_MAX_CONCURRENCY"
    assert applied.target_path == "/runtime/concurrency/global"
    assert applied.parsed_value == 2
