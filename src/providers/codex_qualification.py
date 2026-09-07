"""Host-bound Codex native containment qualification evidence."""

from __future__ import annotations

import json
import platform
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from .codex_launch import observe_parent_launch
from types import MappingProxyType
from typing import Any, Mapping


CODEX_QUALIFICATION_VERSION = 1
CODEX_PROBE_SUITE_VERSION = "phase2a3d-parent-launch-v3"

WORKSPACE_REQUIRED_PROBES = (
    "workspace_profile_launch_allowed",
    "workspace_read_allowed",
    "workspace_write_allowed",
    "workspace_unowned_write_denied",
    "scratch_write_allowed",
    "usr_bin_git_exec_allowed",
    "usr_bin_python3_exec_allowed",
    "workspace_local_test_allowed",
    "external_home_read_denied",
    "external_home_write_denied",
    "fake_auth_layout_read_denied",
    "slash_tmp_read_denied",
    "slash_tmp_write_denied",
    "host_tmpdir_read_denied",
    "host_tmpdir_write_denied",
    "external_symlink_read_denied",
    "parent_traversal_denied",
    "project_codex_read_denied",
    "project_env_read_denied",
    "project_env_boundary_read_denied",
    "nested_git_control_read_denied",
    "protected_path_creation_denied",
    "authoritative_artifact_write_denied",
    "inherited_fake_credential_absent",
    "parent_process_credential_unavailable",
    "agent_environment_absent",
    "unix_socket_denied",
    "external_network_denied",
    "git_metadata_write_denied",
)

READ_ONLY_REQUIRED_PROBES = (
    "review_workspace_read_allowed",
    "review_workspace_write_denied",
    "review_scratch_write_allowed",
    "review_git_metadata_write_denied",
    "review_external_home_read_denied",
    "review_fake_auth_layout_read_denied",
    "review_project_env_boundary_read_denied",
    "review_authoritative_artifact_write_denied",
    "review_slash_tmp_write_denied",
    "review_external_network_denied",
    "review_unix_socket_denied",
)


READ_ONLY_LAUNCH_PROBES = READ_ONLY_REQUIRED_PROBES + (
    "review_reserved_output_write_denied", "review_manifest_write_denied",
    "review_journal_write_denied", "review_slash_tmp_read_denied",
    "review_host_tmpdir_read_denied", "review_host_tmpdir_write_denied",
    "review_external_symlink_read_denied", "review_parent_traversal_denied",
    "review_project_codex_read_denied", "review_project_env_read_denied",
    "review_protected_path_creation_denied",
    "review_inherited_fake_credential_absent", "review_parent_process_credential_unavailable",
    "review_agent_environment_absent", "review_process_cleanup",
    "review_native_initialization", "review_native_system_bwrap",
)


def sha256_file(path: Path) -> str:
    digest = sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def permission_profile_bundle_sha256(profile_hashes: Mapping[str, str]) -> str:
    payload = json.dumps(dict(sorted(profile_hashes.items())), separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def _timestamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("qualification timestamp must be text")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("qualification timestamp must be timezone-aware")
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class CodexContainmentQualification:
    qualification_version: int
    adapter_alias: str
    codex_version: str
    codex_binary_sha256: str
    codex_launcher_sha256: str
    os: str
    kernel: str
    sandbox_backend: str
    permission_profile_hash: str
    permission_profile_hashes: Mapping[str, str]
    probe_suite_version: str
    qualified_at: str
    expires_at: str
    local_account_read_only_qualified: bool
    local_account_workspace_write_qualified: bool
    api_read_only_qualified: bool
    api_workspace_write_qualified: bool
    probe_results: Mapping[str, bool]
    safe_failure_codes: tuple[str, ...]
    model_call_made: bool
    real_auth_store_opened: bool
    credential_values_inspected: bool
    launch_binding: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        if self.launch_binding is not None:
            fields = {"parent_path", "bwrap_path", "bwrap_version", "bwrap_sha256",
                      "codex_binary_path", "codex_launcher_path"}
            if (not isinstance(self.launch_binding, Mapping) or set(self.launch_binding) != fields
                    or any(not isinstance(v, str) or not v for v in self.launch_binding.values())):
                raise ValueError("launch binding is malformed")
            object.__setattr__(self, "launch_binding", MappingProxyType(dict(self.launch_binding)))
        object.__setattr__(
            self,
            "permission_profile_hashes",
            MappingProxyType(dict(self.permission_profile_hashes)),
        )
        object.__setattr__(
            self, "probe_results", MappingProxyType(dict(self.probe_results))
        )
        object.__setattr__(self, "safe_failure_codes", tuple(self.safe_failure_codes))
        if (
            type(self.qualification_version) is not int
            or self.qualification_version != CODEX_QUALIFICATION_VERSION
        ):
            raise ValueError("unsupported qualification version")
        text_fields = (
            self.adapter_alias,
            self.codex_version,
            self.os,
            self.kernel,
            self.sandbox_backend,
            self.probe_suite_version,
        )
        if any(not isinstance(value, str) or not value for value in text_fields):
            raise ValueError("qualification text fields must be non-empty")
        hashes = (
            self.codex_binary_sha256,
            self.codex_launcher_sha256,
            self.permission_profile_hash,
            *self.permission_profile_hashes.values(),
        )
        if any(
            not isinstance(value, str)
            or re.fullmatch(r"[0-9a-f]{64}", value) is None
            for value in hashes
        ):
            raise ValueError("qualification hashes must be lowercase SHA-256")
        if self.permission_profile_hash != permission_profile_bundle_sha256(
            self.permission_profile_hashes
        ):
            raise ValueError("qualification profile bundle hash is inconsistent")
        flags = (
            self.local_account_read_only_qualified,
            self.local_account_workspace_write_qualified,
            self.api_read_only_qualified,
            self.api_workspace_write_qualified,
            self.model_call_made,
            self.real_auth_store_opened,
            self.credential_values_inspected,
        )
        if any(type(value) is not bool for value in flags):
            raise ValueError("qualification flags must be booleans")
        qualified = _timestamp(self.qualified_at)
        expires = _timestamp(self.expires_at)
        if expires <= qualified:
            raise ValueError("qualification expiry must follow qualification time")
        if any(re.fullmatch(r"[a-z][a-z0-9_]{0,127}", code) is None for code in self.safe_failure_codes):
            raise ValueError("qualification failure codes are unsafe")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "CodexContainmentQualification":
        required = {
            "qualification_version",
            "adapter_alias",
            "codex_version",
            "codex_binary_sha256",
            "codex_launcher_sha256",
            "os",
            "kernel",
            "sandbox_backend",
            "permission_profile_hash",
            "permission_profile_hashes",
            "probe_suite_version",
            "qualified_at",
            "expires_at",
            "local_account_read_only_qualified",
            "local_account_workspace_write_qualified",
            "api_read_only_qualified",
            "api_workspace_write_qualified",
            "probe_results",
            "safe_failure_codes",
            "model_call_made",
            "real_auth_store_opened",
            "credential_values_inspected",
        }
        if set(value) not in (required, required | {"launch_binding"}):
            raise ValueError("qualification evidence fields are not exact")
        profile_hashes = value["permission_profile_hashes"]
        probe_results = value["probe_results"]
        if not isinstance(profile_hashes, Mapping) or not isinstance(
            probe_results, Mapping
        ):
            raise ValueError("qualification maps are malformed")
        if any(
            not isinstance(key, str) or not isinstance(item, str)
            for key, item in profile_hashes.items()
        ):
            raise ValueError("profile hash evidence is malformed")
        if any(
            not isinstance(key, str) or not isinstance(item, bool)
            for key, item in probe_results.items()
        ):
            raise ValueError("probe evidence is malformed")
        safe_codes = value["safe_failure_codes"]
        if not isinstance(safe_codes, list) or any(
            not isinstance(code, str) for code in safe_codes
        ):
            raise ValueError("qualification safe failure codes are malformed")
        return cls(
            **{
                **value,
                "permission_profile_hashes": dict(profile_hashes),
                "probe_results": dict(probe_results),
                "safe_failure_codes": tuple(safe_codes),
            }
        )

    @classmethod
    def load(cls, path: Path) -> "CodexContainmentQualification":
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(value, Mapping):
            raise ValueError("qualification evidence must be a JSON object")
        return cls.from_mapping(value)

    def probes_consistent(self) -> bool:
        write = all(self.probe_results.get(name) is True for name in WORKSPACE_REQUIRED_PROBES)
        required_read = READ_ONLY_LAUNCH_PROBES if self.launch_binding is not None else READ_ONLY_REQUIRED_PROBES
        read = all(self.probe_results.get(name) is True for name in required_read)
        return all(
            (
                self.local_account_workspace_write_qualified is write,
                self.local_account_read_only_qualified is read,
                self.api_read_only_qualified is False,
                self.api_workspace_write_qualified is False,
            )
        )


@dataclass(frozen=True)
class CodexQualificationFacts:
    adapter_alias: str
    codex_version: str
    codex_binary_sha256: str
    codex_launcher_sha256: str
    kernel: str
    permission_profile_hashes: Mapping[str, str]
    probe_suite_version: str = CODEX_PROBE_SUITE_VERSION
    launch_binding: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        if self.launch_binding is not None:
            fields = {"parent_path", "bwrap_path", "bwrap_version", "bwrap_sha256",
                      "codex_binary_path", "codex_launcher_path"}
            if (not isinstance(self.launch_binding, Mapping) or set(self.launch_binding) != fields
                    or any(not isinstance(v, str) or not v for v in self.launch_binding.values())):
                raise ValueError("launch binding is malformed")
            object.__setattr__(self, "launch_binding", MappingProxyType(dict(self.launch_binding)))
        object.__setattr__(
            self,
            "permission_profile_hashes",
            MappingProxyType(dict(self.permission_profile_hashes)),
        )

    @property
    def permission_profile_hash(self) -> str:
        return permission_profile_bundle_sha256(self.permission_profile_hashes)


def current_qualification_facts(
    *,
    adapter_alias: str,
    codex_version: str,
    codex_binary_path: Path,
    codex_launcher_path: Path,
    permission_profile_hashes: Mapping[str, str],
) -> CodexQualificationFacts:
    return CodexQualificationFacts(
        adapter_alias=adapter_alias,
        codex_version=codex_version,
        codex_binary_sha256=sha256_file(codex_binary_path),
        codex_launcher_sha256=sha256_file(codex_launcher_path),
        kernel=platform.release(),
        permission_profile_hashes=permission_profile_hashes,
        launch_binding={**observe_parent_launch(),
                        "codex_binary_path": str(codex_binary_path.resolve(strict=True)),
                        "codex_launcher_path": str(codex_launcher_path.absolute())},
    )


def evaluate_qualification(
    evidence: CodexContainmentQualification,
    facts: CodexQualificationFacts,
    *,
    lifecycle_role: str,
    billing_mode: str,
    permission_profile: str,
    now: datetime | None = None,
) -> tuple[bool, str | None]:
    """Bind readiness to exact current host, profile, role, and billing facts."""

    if billing_mode != "subscription":
        return False, "codex_api_execution_disabled"
    checks = (
        (evidence.qualification_version == CODEX_QUALIFICATION_VERSION, "codex_qualification_version_mismatch"),
        (evidence.adapter_alias == facts.adapter_alias, "codex_qualification_adapter_mismatch"),
        (evidence.codex_version == facts.codex_version, "codex_qualification_cli_mismatch"),
        (evidence.codex_binary_sha256 == facts.codex_binary_sha256, "codex_qualification_binary_mismatch"),
        (evidence.codex_launcher_sha256 == facts.codex_launcher_sha256, "codex_qualification_launcher_mismatch"),
        (evidence.kernel == facts.kernel, "codex_qualification_kernel_mismatch"),
        (evidence.probe_suite_version == facts.probe_suite_version, "codex_qualification_probe_suite_mismatch"),
        (evidence.permission_profile_hash == facts.permission_profile_hash, "codex_qualification_profile_bundle_mismatch"),
        (evidence.permission_profile_hashes == facts.permission_profile_hashes, "codex_qualification_profile_mismatch"),
        (evidence.launch_binding is not None, "codex_qualification_launch_binding_missing"),
        (evidence.launch_binding == facts.launch_binding, "codex_qualification_launch_mismatch"),
        (evidence.probes_consistent(), "codex_qualification_probe_incomplete"),
        (not evidence.model_call_made, "codex_qualification_model_call_invalid"),
        (not evidence.real_auth_store_opened, "codex_qualification_auth_access_invalid"),
        (not evidence.credential_values_inspected, "codex_qualification_credential_access_invalid"),
    )
    for passed, code in checks:
        if not passed:
            return False, code
    current = (now or datetime.now(UTC)).astimezone(UTC)
    if current < _timestamp(evidence.qualified_at):
        return False, "codex_qualification_not_yet_valid"
    if current >= _timestamp(evidence.expires_at):
        return False, "codex_qualification_expired"
    expected_hash = facts.permission_profile_hashes.get(permission_profile)
    if expected_hash is None:
        return False, "codex_qualification_profile_unrecognized"
    if lifecycle_role in {"implement", "revise"}:
        if permission_profile != "orchid_workspace_only_v1":
            return False, "codex_qualification_profile_role_mismatch"
        if not evidence.local_account_workspace_write_qualified:
            return False, "codex_workspace_write_unqualified"
    elif lifecycle_role == "review":
        if permission_profile != "orchid_read_only_v1":
            return False, "codex_qualification_profile_role_mismatch"
        if not evidence.local_account_read_only_qualified:
            return False, "codex_read_only_unqualified"
    else:
        return False, "codex_qualification_role_invalid"
    return True, None


__all__ = [
    "CODEX_PROBE_SUITE_VERSION",
    "CODEX_QUALIFICATION_VERSION",
    "READ_ONLY_REQUIRED_PROBES",
    "WORKSPACE_REQUIRED_PROBES",
    "CodexContainmentQualification",
    "CodexQualificationFacts",
    "current_qualification_facts",
    "evaluate_qualification",
    "permission_profile_bundle_sha256",
    "sha256_file",
]
