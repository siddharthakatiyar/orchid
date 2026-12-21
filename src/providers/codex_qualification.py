"""Host-bound Codex native containment qualification evidence."""

from __future__ import annotations

import json
import os
import platform
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from .codex_launch import observe_parent_launch, HISTORICAL_LAUNCH_FIELDS, CURRENT_LAUNCH_FIELDS
from types import MappingProxyType
from typing import Any, Mapping


CODEX_QUALIFICATION_VERSION = 1
CODEX_PROBE_SUITE_VERSION = "phase2d3-runtime-pair-offline-v7"

MANAGED_PROPOSAL_PROBE_SUITE = 'phase2b2-b3-managed-transport-v1'


def managed_proposal_code_binding():
    """Bind the exercised transport/launcher/parser/runtime implementations."""
    root = Path(__file__).parents[1]
    names = ('providers/codex_launch.py', 'providers/codex_code_mode_probe.py', 'providers/codex_host_qualification.py', 'execution/process/managed.py', 'execution/process/managed_launcher.py',
             'execution/process/managed_transport.py', 'providers/codex_cli.py',
             'providers/_work_rules.py', 'providers/codex_proposal.py', 'providers/codex_failure_diagnostics.py', 'providers/codex_smoke.py',
             'providers/codex_account_runtime.py', 'providers/codex_runtime_retirement.py',
             'execution/candidate_layout.py', 'providers/codex_account_status.py', 'providers/codex_account_preflight.py',
             'providers/codex_permissions.py', 'providers/codex_qualification.py',
             'providers/codex_trial_authorization.py',
             'supervisor/restricted_candidate.py', 'supervisor/candidate_execution.py',
             'execution/candidate_completion.py', 'execution/candidate_failure.py',
             'execution/candidate_contained.py', 'execution/candidate_checks.py',
             'execution/candidate_test_completion.py', 'execution/process/runner.py',
             'providers/proposal.py', 'providers/gateway.py', 'execution/candidate.py', 'execution/candidate_proposal.py')
    return {name: sha256_file(root / name) for name in names}


def _evaluate_candidate_proposal(adapter, request, profile, *, eligibility_only=False, authorization=None):
    """Request-specific qualification with a separate restricted native branch.

    A fixture grant binds one deterministic executable and genuine managed/native
    probe receipts. It cannot qualify the native executable for generation.
    Historical read-only evidence is never interpreted as a candidate grant.
    """
    from execution.candidate import read_trusted_file
    from execution.process.managed import FIXED, UserManager, read_record, validate_completion
    from .codex_smoke import codex_runtime_policy_sha256, inventory_codex_runtime
    from .proposal import PROPOSAL_OPERATION
    runner, config = adapter.process_runner, adapter.engine_config
    if not getattr(runner, 'managed_required', False):
        return False, 'codex_candidate_proposal_unqualified'
    try:
        from execution.candidate_layout import verify_qualification
        verify_qualification(request.inputs, request.source, profile)
        if config.qualification_path is None or not config.qualification_path.is_file():
            return False, 'codex_candidate_evidence_missing'
        if (request.inputs.authority not in config.qualification_path.parents
                or request.inputs.authority not in runner.log_root.parents):
            return False, 'codex_candidate_authority_topology_invalid'
        evidence = json.loads(read_trusted_file(config.qualification_path, 65536))
        if evidence.get('probe_suite') != MANAGED_PROPOSAL_PROBE_SUITE:
            return False, 'codex_candidate_evidence_scope_mismatch'
        if evidence.get('operation') != PROPOSAL_OPERATION:
            return False, 'codex_candidate_operation_mismatch'
        now = datetime.now(UTC)
        if not _timestamp(evidence['qualified_at']) <= now < _timestamp(evidence['expires_at']):
            return False, 'codex_candidate_evidence_expired'
        if (evidence['kernel'] != platform.release() or evidence['os'] != platform.system()
                or evidence['manager'] != UserManager().show()
                or evidence['required_properties'] != FIXED
                or evidence['creation_mask'] != '0077'
                or evidence['code_binding'] != managed_proposal_code_binding()
                or evidence['parent_launch'] != observe_parent_launch()):
            return False, 'codex_candidate_host_or_transport_changed'
        if (evidence['permission_policy_sha256'] != profile.policy_sha256
                or evidence['runtime_policy_sha256'] != codex_runtime_policy_sha256()):
            return False, 'codex_candidate_policy_changed'
        if (config.auth_kind != 'local_account'
                or getattr(adapter.selected_target.billing_mode, 'value', adapter.selected_target.billing_mode) != 'subscription'
                or adapter.selected_target.credential_env_refs
                or evidence['billing_auth_policy'] != 'subscription/local_account/no_api_credentials'):
            return False, 'codex_candidate_billing_auth_mismatch'
        native = Path(evidence['native_binary']['path'])
        if (tuple(config.trusted_runtime_paths) != (native,)
                or sha256_file(native) != evidence['native_binary']['sha256']
                or evidence['codex_version'] != adapter.capabilities.version):
            return False, 'codex_candidate_native_identity_changed'
        # Every materialized invocation gets a fresh runtime and topology check.
        binding = runner.runtime_binding
        record = request.inputs.store.get_artifact(request.inputs._artifact_id(request.source.operation_id, 'native-runtime-binding'))
        if record is None or record['payload'] != binding:
            return False, 'codex_candidate_runtime_binding_missing'
        request.inputs.verify_record(request.source.operation_id, 'native-runtime-binding', binding)
        if str(config.parent_codex_home_path) != binding['root']:
            return False, 'codex_candidate_runtime_mapping_changed'
        from .codex_account_runtime import ACCOUNT_MODE, validate_live
        if binding.get('mode') == ACCOUNT_MODE:
            validate_live(binding)
            if (str(config.parent_home_path) != binding['home']
                    or binding['operation_id'] != request.source.operation_id
                    or binding['snapshot_id'] != request.snapshot.snapshot_id
                    or binding['source_sha256'] != request.source.sha256):
                return False, 'codex_candidate_account_binding_changed'
            roots = (Path(request.source.directory), request.inputs.authority, config.scratch_base_path)
        else:
            inventory = inventory_codex_runtime(Path(binding['root']), native,
                evidence['native_binary']['sha256'], runtime_binding=binding)
            if inventory['findings']:
                return False, 'codex_candidate_runtime_invalid'
            roots = (Path(request.source.directory), request.inputs.authority,
                     config.scratch_base_path, Path(binding['root']), config.parent_home_path)
        if any(root is None or root != root.resolve(strict=True) or not root.is_dir()
               or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077 for root in roots):
            return False, 'codex_candidate_topology_invalid'
        if any(a == b or a in b.parents or b in a.parents for i, a in enumerate(roots) for b in roots[i+1:]):
            return False, 'codex_candidate_topology_overlap'
        for kind, expected_level, case, outcome in (
                ('transport', 'real manager, simulated CLI', 'good', 'succeeded'),
                ('native', 'native sandbox helper, simulated JSONL', 'good', 'succeeded'),
                ('child', 'real manager, simulated CLI', 'child', 'succeeded'),
                ('cancel', 'real manager, simulated CLI', 'cancel', 'cancelled'),
                ('timeout', 'real manager, simulated CLI', 'timeout', 'timed_out')):
            probe = evidence['probes'][kind]
            data = read_trusted_file(Path(probe['path']), 65536)
            if sha256(data).hexdigest() != probe['sha256']:
                return False, 'codex_candidate_probe_changed'
            observed = json.loads(data)
            if (observed['level'] != expected_level or observed['case'] != case
                    or observed['code_binding'] != evidence['code_binding']
                    or not observed['early_session_before_completion']
                    or observed['outcome'] != outcome
                    or observed['runtime']['findings'] or observed['authority_scan']['findings']
                    or observed['model_calls'] != 0 or observed['api_calls'] != 0
                    or observed['candidate_policy_sha256'] != profile.policy_sha256):
                return False, 'codex_candidate_probe_incomplete'
            jobroot = Path(probe['job_root'])
            intent = read_record(jobroot / 'intent.json')
            receipt = validate_completion(jobroot, operation_id=intent['operation_id'],
                receipt_sha256=observed['receipt_sha256'], snapshot_id=intent['snapshot_id'],
                source_manifest_sha256=intent['source_manifest_sha256'], require_success=outcome == 'succeeded')
            if receipt['outcome'] != outcome:
                return False, 'codex_candidate_probe_outcome_mismatch'
            if (intent['launch'].get('creation_mask') != '0077'
                    or intent['launcher_sha256'] != evidence['code_binding']['execution/process/managed_launcher.py']
                    or not intent['launch'].get('stdin')):
                return False, 'codex_candidate_probe_launch_mismatch'
            if kind == 'native' and intent['launch']['command'][0] != str(native):
                return False, 'codex_candidate_native_probe_command_mismatch'
            if kind == 'child':
                pending = read_record(jobroot / 'target-exited-job-running.json')
                from execution.process.managed import digest, validate_identity
                identity = read_record(jobroot / 'identity.json')
                validate_identity(intent, identity, pending['observed'])
                if (pending['populated'] != 1 or pending['identity_sha256'] != digest(identity)
                        or pending['observed'].get('ExecMainCode') != '1'
                        or int(pending['observed'].get('ExecMainExitTimestampMonotonic', '0')) <= 0):
                    return False, 'codex_candidate_child_observation_invalid'
        if eligibility_only:
            if binding.get('mode') != ACCOUNT_MODE or config.binary_path != native:
                return False, 'codex_candidate_account_trial_topology_required'
            request.verify()
            return True, None
        if config.binary_path == native or config.binary_path.resolve() == native.resolve():
            if binding.get('mode') != ACCOUNT_MODE:
                return False, 'codex_candidate_authenticated_runtime_unproven'
            if authorization is None:
                return False, 'codex_candidate_restricted_trial_authorization_required'
            if (evidence.get('scope') != 'account_restricted_trial_prerequisites'
                    or 'fixture_executable' in evidence or config.binary_path != native):
                return False, 'codex_candidate_native_trial_evidence_required'
            from .codex_trial_authorization import validate_restricted_trial
            validate_restricted_trial(adapter, request, profile, authorization)
            request.verify()
            return True, None
        if authorization is not None:
            return False, 'codex_candidate_authorization_native_only'
        if evidence.get('scope') != 'deterministic_fixture_only':
            return False, 'codex_candidate_authenticated_runtime_unproven'
        fixture = evidence['fixture_executable']
        if (str(config.binary_path) != fixture['path']
                or sha256_file(config.binary_path) != fixture['sha256']):
            return False, 'codex_candidate_fixture_identity_changed'
        request.verify()
        return True, None
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return False, 'codex_candidate_combined_evidence_invalid'

def evaluate_candidate_proposal(adapter, request, profile, *, authorization=None):
    # A prerequisite evaluation alone remains non-dispatch and non-consuming.
    return _evaluate_candidate_proposal(adapter, request, profile, authorization=authorization)


def evaluate_account_trial_prerequisites(adapter, request, profile, *, account_proofs):
    """Separate offline decision: no dispatch and no claim of remote validation.

    Proofs are explicit (CandidateInputs, SourceView, binding) triples, verified
    through the same durable capture gate. No current helper discovery is used.
    """
    from .codex_account_runtime import ACCOUNT_MODE, verify_historical, validate_live
    from execution.process.managed import digest
    unavailable = {'status': 'ineligible', 'remote_credentials_verified': False,
                   'schema_model_behavior_verified': False, 'dispatch_authorized': False}
    ready, reason = _evaluate_candidate_proposal(adapter, request, profile, eligibility_only=True)
    if not ready:
        return {**unavailable, 'reason': reason}
    try:
        binding = adapter.process_runner.runtime_binding
        validate_live(binding)
        generated, actual = [], []
        for inputs, source, proof_binding in account_proofs:
            receipt = verify_historical(inputs, source, proof_binding)
            if proof_binding['pinned_binary'] != binding['pinned_binary'] or proof_binding['pinned_sha256'] != binding['pinned_sha256']:
                raise ValueError('native identity mismatch')
            if proof_binding['root'] == binding['root'] and proof_binding['home'] == binding['home']:
                if proof_binding['roots'] != binding['roots'] or proof_binding['parent_launch'] != binding['parent_launch']:
                    raise ValueError('selected account proof identity mismatch')
                actual.append((proof_binding, receipt))
            else:
                generated.append((proof_binding, receipt))
        if (binding['mode'] != ACCOUNT_MODE or len(actual) != 1 or len(generated) != 2
                or generated[0][0]['root'] != generated[1][0]['root']
                or generated[0][1]['managed_root'] == generated[1][1]['managed_root']
                or {v['helper']['path'] for v in generated[0][1]['inventories']} &
                   {v['helper']['path'] for v in generated[1][1]['inventories']}):
            raise ValueError('required invocation proofs missing or borrowed')
        return {'status': 'eligible_for_separately_authorized_restricted_trial',
                'structural_prerequisites': 'verified_current',
                'saved_account_label': binding['status']['normalized']['status'],
                'managed_transport_lifetime': 'verified_non_generation',
                'native_runtime_attribution_inventory': 'verified_generated_and_selected_account',
                'request_topology': 'verified_current',
                'proof_receipt_sha256': [digest(r) for _, r in generated + actual],
                'remote_credentials_verified': False, 'schema_model_behavior_verified': False,
                'dispatch_authorized': False}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return {**unavailable, 'reason': 'codex_candidate_account_runtime_proofs_invalid'}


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
    "review_native_initialization", "review_native_system_bwrap", "review_native_policy_attachment",
)


COMBINED_OFFLINE_PROBES = READ_ONLY_LAUNCH_PROBES + (
    'review_tmpdir_write_allowed', 'review_sibling_read_denied', 'review_runtime_read_denied',
    'review_descriptor_shell_matrix', 'review_native_filesystem_parity',
    'review_native_retirement', 'review_managed_transport', 'review_managed_lifetime_recovery',
    'review_code_mode_host_protocol',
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
    operation_scope: str = "historical"

    def __post_init__(self) -> None:
        if self.operation_scope not in {"historical", "offline_contained_checks"}:
            raise ValueError("qualification operation scope invalid")
        if self.launch_binding is not None:
            fields = HISTORICAL_LAUNCH_FIELDS | {"codex_binary_path", "codex_launcher_path"}
            current_fields = CURRENT_LAUNCH_FIELDS | {"codex_binary_path", "codex_launcher_path"}
            if (not isinstance(self.launch_binding, Mapping) or set(self.launch_binding) not in (fields, current_fields)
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
        if set(value) not in (required, required | {"launch_binding"}, required | {"launch_binding", "operation_scope"}):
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
        if self.launch_binding is not None and self.probe_suite_version == 'phase2a3d-parent-launch-v3':
            # Interpret its original probe set, but current evaluation still rejects
            # the old suite/launch bindings. Never retrofit new probes into old receipts.
            required_read = tuple(n for n in READ_ONLY_LAUNCH_PROBES if n != 'review_native_policy_attachment')
        if self.probe_suite_version == 'phase2c2-combined-offline-v5':
            # Retained development records precede the strict native patch-error
            # check. The first development matrix also lacked the runtime probe.
            required_read = tuple(n for n in COMBINED_OFFLINE_PROBES
                if n != 'review_code_mode_host_protocol'
                and (n != 'review_runtime_read_denied' or n in self.probe_results))
        if self.probe_suite_version == 'phase2c2-combined-offline-v6':
            required_read = tuple(n for n in COMBINED_OFFLINE_PROBES if n != 'review_code_mode_host_protocol')
        if self.probe_suite_version == CODEX_PROBE_SUITE_VERSION:
            required_read = COMBINED_OFFLINE_PROBES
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
            fields = HISTORICAL_LAUNCH_FIELDS | {"codex_binary_path", "codex_launcher_path"}
            current_fields = CURRENT_LAUNCH_FIELDS | {"codex_binary_path", "codex_launcher_path"}
            if (not isinstance(self.launch_binding, Mapping) or set(self.launch_binding) not in (fields, current_fields)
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
    operation_scope: str = "model_dispatch",
) -> tuple[bool, str | None]:
    """Bind readiness to exact current host, profile, role, and billing facts."""

    if evidence.operation_scope == "offline_contained_checks" and operation_scope != "offline_contained_checks":
        return False, "codex_qualification_offline_only"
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
