"""Fail-closed Codex native permission-profile capability primitives.

The capability detector is deliberately pure.  It consumes sanitized output already observed
from the installed CLI and never discovers configuration, authentication, or credentials itself.
Runtime profile rendering and host qualification are added in later checkpoints.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping, Sequence


PERMISSION_CAPABILITY_FIELDS = (
    "supports_permission_profiles",
    "supports_default_permissions",
    "supports_permission_profile_extends",
    "supports_root_deny",
    "supports_minimal_read",
    "supports_workspace_root_rules",
    "supports_tmpdir_deny",
    "supports_slash_tmp_deny",
    "supports_filesystem_permission_rules",
    "supports_network_disable",
    "supports_permission_selection",
    "supports_shell_environment_none",
    "supports_shell_environment_set",
    "supports_execution_scoped_permission_config",
    "supports_local_account_with_execution_scoped_permissions",
)


@dataclass(frozen=True)
class CodexPermissionCapabilityObservations:
    """Sanitized installed-output slice used to decide permission support."""

    version_output: str
    exec_help: str
    sandbox_help: str
    protocol_schema: str
    resolved_session_config: Mapping[str, Any]
    profile_name: str
    named_profile_probe_succeeded: bool
    external_read_denied: bool
    workspace_read_succeeded: bool
    slash_tmp_denied: bool
    observed_auth_mode: str
    session_overrides_observed: bool


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else MappingProxyType({})


def detect_permission_capabilities(
    observations: CodexPermissionCapabilityObservations,
) -> Mapping[str, bool]:
    """Derive capability booleans only from explicit installed observations.

    Every feature has independent positive evidence.  An absent marker, malformed config slice,
    or failed non-model probe leaves the corresponding result false.
    """

    config = _mapping(observations.resolved_session_config)
    profile = _mapping(_mapping(config.get("permissions")).get(observations.profile_name))
    filesystem = _mapping(profile.get("filesystem"))
    workspace_roots = _mapping(filesystem.get(":workspace_roots"))
    network = _mapping(profile.get("network"))
    shell_environment = _mapping(config.get("shell_environment_policy"))
    shell_set = _mapping(shell_environment.get("set"))

    exec_help = observations.exec_help
    sandbox_help = observations.sandbox_help
    schema = observations.protocol_schema
    profile_probe = observations.named_profile_probe_succeeded

    supports_permission_profiles = all(
        (
            profile_probe,
            observations.version_output.startswith("codex-cli "),
            "--permission-profile <NAME>" in sandbox_help,
            "permissionProfile" in schema,
            observations.profile_name in _mapping(config.get("permissions")),
        )
    )
    supports_default_permissions = all(
        (
            config.get("default_permissions") == observations.profile_name,
            "default_permissions" in schema,
        )
    )
    supports_permission_profile_extends = all(
        (
            profile.get("extends") == ":workspace",
            '"extends"' in schema,
        )
    )
    supports_root_deny = all(
        (
            filesystem.get(":root") == "deny",
            observations.external_read_denied,
        )
    )
    supports_minimal_read = all(
        (
            filesystem.get(":minimal") == "read",
            profile_probe,
        )
    )
    supports_workspace_root_rules = all(
        (
            workspace_roots.get(".") in {"read", "write"},
            observations.workspace_read_succeeded,
            ":workspace_roots" in schema,
        )
    )
    supports_tmpdir_deny = filesystem.get(":tmpdir") == "deny"
    supports_slash_tmp_deny = all(
        (
            filesystem.get(":slash_tmp") == "deny",
            observations.slash_tmp_denied,
        )
    )
    supports_filesystem_rules = all(
        (
            supports_root_deny,
            supports_minimal_read,
            supports_workspace_root_rules,
            supports_tmpdir_deny,
            supports_slash_tmp_deny,
        )
    )
    supports_network_disable = all(
        (
            network.get("enabled") is False,
            "network" in schema,
            "enabled" in schema,
        )
    )
    supports_permission_selection = all(
        (
            supports_permission_profiles,
            "-P, --permission-profile <NAME>" in sandbox_help,
            supports_default_permissions,
        )
    )
    supports_shell_environment_none = shell_environment.get("inherit") == "none"
    supports_shell_environment_set = all(
        (
            isinstance(shell_set.get("HOME"), str),
            isinstance(shell_set.get("TMPDIR"), str),
            isinstance(shell_set.get("PATH"), str),
        )
    )
    supports_execution_scoped_permission_config = all(
        (
            supports_permission_profiles,
            supports_default_permissions,
            "--config <key=value>" in exec_help,
            "--ignore-user-config" in exec_help,
            "auth still uses `CODEX_HOME`" in exec_help,
            observations.session_overrides_observed,
        )
    )
    supports_local_account = all(
        (
            observations.observed_auth_mode == "local_account",
            supports_execution_scoped_permission_config,
        )
    )
    return MappingProxyType(
        {
            "supports_permission_profiles": supports_permission_profiles,
            "supports_default_permissions": supports_default_permissions,
            "supports_permission_profile_extends": supports_permission_profile_extends,
            "supports_root_deny": supports_root_deny,
            "supports_minimal_read": supports_minimal_read,
            "supports_workspace_root_rules": supports_workspace_root_rules,
            "supports_tmpdir_deny": supports_tmpdir_deny,
            "supports_slash_tmp_deny": supports_slash_tmp_deny,
            "supports_filesystem_permission_rules": supports_filesystem_rules,
            "supports_network_disable": supports_network_disable,
            "supports_permission_selection": supports_permission_selection,
            "supports_shell_environment_none": supports_shell_environment_none,
            "supports_shell_environment_set": supports_shell_environment_set,
            "supports_execution_scoped_permission_config": (
                supports_execution_scoped_permission_config
            ),
            "supports_local_account_with_execution_scoped_permissions": (
                supports_local_account
            ),
        }
    )


def required_permission_capabilities_present(capabilities: Mapping[str, Any]) -> bool:
    """Return true only when every mandatory native-profile fact is exactly true."""

    return all(capabilities.get(name) is True for name in PERMISSION_CAPABILITY_FIELDS)


def validate_permission_mechanism(
    *,
    permission_profile: str | None,
    sandbox_policy: str | None,
    config_overrides: Sequence[str] = (),
) -> None:
    """Reject mixing native permission profiles with the legacy sandbox mechanism."""

    sandbox_overrides = tuple(
        value
        for value in config_overrides
        if value.startswith("sandbox_mode=")
        or value.startswith("sandbox_workspace_write.")
    )
    permission_overrides = tuple(
        value
        for value in config_overrides
        if value.startswith("default_permissions=")
        or value.startswith("permissions.")
        or value.startswith("permissions=")
    )
    if permission_profile is not None and (sandbox_policy is not None or sandbox_overrides):
        raise ValueError("Codex permission profiles cannot be combined with legacy sandbox policy")
    if sandbox_policy is not None and permission_overrides:
        raise ValueError("Codex legacy sandbox cannot be combined with permission profiles")
    if permission_profile is None and sandbox_policy is None:
        raise ValueError("Codex invocation requires exactly one permission mechanism")


__all__ = [
    "CodexPermissionCapabilityObservations",
    "PERMISSION_CAPABILITY_FIELDS",
    "detect_permission_capabilities",
    "required_permission_capabilities_present",
    "validate_permission_mechanism",
]
