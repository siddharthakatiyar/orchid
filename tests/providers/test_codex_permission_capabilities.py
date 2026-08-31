from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from providers.codex_permissions import (
    CodexPermissionCapabilityObservations,
    PERMISSION_CAPABILITY_FIELDS,
    detect_permission_capabilities,
    required_permission_capabilities_present,
    validate_permission_mechanism,
)


PROFILE = "orchid_workspace_only_v1"


def _observations(**changes):
    values = {
        "version_output": "codex-cli 0.151.0",
        "exec_help": (
            "--config <key=value> --ignore-user-config "
            "Do not load `$CODEX_HOME/config.toml`; auth still uses `CODEX_HOME`"
        ),
        "sandbox_help": (
            "-P, --permission-profile <NAME> Named permissions profile to apply"
        ),
        "protocol_schema": (
            '{"permissionProfile":{},"default_permissions":{},"extends":{},'
            '":workspace_roots":{},"network":{"enabled":false}}'
        ),
        "resolved_session_config": {
            "default_permissions": PROFILE,
            "permissions": {
                PROFILE: {
                    "extends": ":workspace",
                    "filesystem": {
                        ":root": "deny",
                        ":minimal": "read",
                        ":tmpdir": "deny",
                        ":slash_tmp": "deny",
                        ":workspace_roots": {".": "write"},
                    },
                    "network": {"enabled": False},
                }
            },
            "shell_environment_policy": {
                "inherit": "none",
                "set": {
                    "HOME": "/execution/home",
                    "TMPDIR": "/execution/tmp",
                    "PATH": "/usr/bin:/bin",
                },
            },
        },
        "profile_name": PROFILE,
        "named_profile_probe_succeeded": True,
        "external_read_denied": True,
        "workspace_read_succeeded": True,
        "slash_tmp_denied": True,
        "observed_auth_mode": "local_account",
        "session_overrides_observed": True,
    }
    values.update(changes)
    return CodexPermissionCapabilityObservations(**values)


def test_capability_detection_uses_only_observed_installed_output(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("pure capability detection cannot open files or spawn commands")

    monkeypatch.setattr("builtins.open", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    detected = detect_permission_capabilities(_observations())

    assert set(detected) == set(PERMISSION_CAPABILITY_FIELDS)
    assert required_permission_capabilities_present(detected)


@pytest.mark.parametrize(
    "change",
    [
        {"sandbox_help": "permission profiles absent"},
        {"protocol_schema": "{}"},
        {"named_profile_probe_succeeded": False},
        {"external_read_denied": False},
        {"workspace_read_succeeded": False},
        {"slash_tmp_denied": False},
        {"observed_auth_mode": "unknown"},
        {"session_overrides_observed": False},
        {"version_output": ""},
        {"exec_help": "--config <key=value>"},
        {"resolved_session_config": {}},
    ],
)
def test_absent_permission_features_fail_closed(change):
    detected = detect_permission_capabilities(_observations(**change))
    assert not required_permission_capabilities_present(detected)


def test_legacy_sandbox_and_permission_profile_cannot_coexist():
    with pytest.raises(ValueError, match="cannot be combined"):
        validate_permission_mechanism(
            permission_profile=PROFILE,
            sandbox_policy="workspace-write",
        )
    with pytest.raises(ValueError, match="cannot be combined"):
        validate_permission_mechanism(
            permission_profile=PROFILE,
            sandbox_policy=None,
            config_overrides=("sandbox_workspace_write.network_access=false",),
        )
    with pytest.raises(ValueError, match="cannot be combined"):
        validate_permission_mechanism(
            permission_profile=None,
            sandbox_policy="read-only",
            config_overrides=(f'default_permissions="{PROFILE}"',),
        )


def test_exactly_one_permission_mechanism_is_required():
    validate_permission_mechanism(
        permission_profile=PROFILE,
        sandbox_policy=None,
        config_overrides=(f'default_permissions="{PROFILE}"',),
    )
    validate_permission_mechanism(
        permission_profile=None,
        sandbox_policy="read-only",
    )
    with pytest.raises(ValueError, match="exactly one"):
        validate_permission_mechanism(permission_profile=None, sandbox_policy=None)


def test_capability_record_is_sanitized_and_leaves_qualification_false():
    record_path = (
        Path(__file__).resolve().parents[2]
        / "docs"
        / "phase2a1_codex_permission_capabilities.json"
    )
    raw = record_path.read_text(encoding="utf-8")
    record = json.loads(raw)

    assert record["audit_kind"] == "installed_non_model_permission_profile"
    assert record["model_call_made"] is False
    assert record["global_config_modified"] is False
    assert record["auth_file_opened_by_audit_code"] is False
    assert record["supports_local_account_credential_isolation"] is False
    assert record["supports_api_credential_isolation"] is False
    assert required_permission_capabilities_present(record)
    assert "auth.json" not in raw
    assert "sk-orchid-fake-secret" not in raw


def test_capability_detection_does_not_retain_observed_secret_values():
    observations = _observations(
        version_output="codex-cli 0.151.0 sk-orchid-fake-secret"
    )
    serialized = json.dumps(dict(detect_permission_capabilities(observations)))
    assert "sk-orchid-fake-secret" not in serialized
