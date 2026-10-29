"""Fixed controller-issued Checkpoint C grants, outside all worker-controlled roots.

The issuing/loading APIs are trusted controller APIs, not provider inputs. A hash
is only a reference: acceptance also requires the fixed controller record, its
private filesystem boundary, and its exact persisted invocation linkage. As with
CandidateInputs, hostile code already running inside the controller is outside
the threat model. No task/config/model payload can select an issuer or mint a grant.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import pwd
import re
import stat

from config import canonical_json_bytes
from execution.candidate import CandidateError, CandidateInputs, _directory_fd
from execution.process.managed import digest, read_record, write_record

AUTHORIZATION_ID = 'phase2b2-checkpoint-c-20260909'
OWNER_APPROVAL_REFERENCE = 'f8a9eb58765ad69f9dccb54065f75d53dc6ceadec58a7a51ec7aa91f3f8c0f51'
# Deliberately not selected by a request, environment variable, or fixture root.
CONTROLLER_ROOT = (Path(pwd.getpwuid(os.getuid()).pw_dir) / '.local/state/orchid'
                   / 'restricted-trials' / AUTHORIZATION_ID)
SECOND_TRIAL_ID = 'phase2b2-checkpoint-c-trial2-180s'
SECOND_TRIAL_ROOT = CONTROLLER_ROOT.parent / SECOND_TRIAL_ID
SECOND_APPROVAL_REFERENCE = 'be5fe1041c881d58154a02f1e1787d2cd84d5bfc55d09bcf9a09b36b754cd560'
THIRD_TRIAL_ID = 'phase2b2-checkpoint-c-trial3-compat180s'
THIRD_TRIAL_ROOT = CONTROLLER_ROOT.parent / THIRD_TRIAL_ID
THIRD_APPROVAL_REFERENCE = '76e89e00158df73b214ffa4688895e0cd9d2abffaf262cab8f958572d1e778b7'
FIRST_CONTACT_ID = 'phase2d3-2-first-contact-20261026'
FIRST_CONTACT_ROOT = CONTROLLER_ROOT.parent / FIRST_CONTACT_ID
FIRST_CONTACT_APPROVAL_REFERENCE = 'c6d30719cf0bc18772b2c41a4b840594e28020da706fa40d48be1008792a4d98'
RUNTIME_PAIR_ID = 'phase2d3-3-runtime-pair-20261027'
RUNTIME_PAIR_ROOT = CONTROLLER_ROOT.parent / RUNTIME_PAIR_ID
RUNTIME_PAIR_APPROVAL_REFERENCE = '3893cdada887a1502f00f33065a428716346941881247c7bdee6be137d1e8e50'
_ISSUED = object()
SUCCESSOR_APPROVAL_REFERENCE = '6e23098ce2437ae21d7f3b8a25eaf37b90fd9af9e79ada55b5914516b27d35ef'
# Exact immutable predecessor records independently indexed in the prior report.
PREDECESSOR_RECORDS = {
    'authorization.json': '4c2a2bcebe103f1ffe7ebc79f0f8f79e2924b431acd6e8961d9031c04f558de6',
    'disposition.json': 'dc3c8c8f5039341f4c9638fafc3815fd5abf14e7829820fae547ec329eb68960',
    'preflight-blocked.json': '49c01cc5ee8244bad25e62b1f6ec5f03c4ef462091f9144038cbeb4e3e910d21',
}


@dataclass(frozen=True)
class RestrictedTrialAuthorization:
    record_sha256: str
    _issuer: object = field(default=None, repr=False, compare=False)
    successor: bool = False
    second_trial: bool = False
    third_trial: bool = False
    first_contact: bool = False
    runtime_pair: bool = False


def controller_root(authorization=None) -> Path:
    if authorization is None:
        return CONTROLLER_ROOT
    if (type(authorization) is not RestrictedTrialAuthorization
            or authorization._issuer is not _ISSUED
            or type(authorization.second_trial) is not bool
            or type(authorization.successor) is not bool
            or type(authorization.third_trial) is not bool
            or type(authorization.runtime_pair) is not bool
            or type(authorization.first_contact) is not bool
            or sum((authorization.second_trial, authorization.third_trial, authorization.successor, authorization.first_contact, authorization.runtime_pair)) > 1):
        raise CandidateError('restricted_trial_controller_reference_required')
    return RUNTIME_PAIR_ROOT if authorization.runtime_pair else FIRST_CONTACT_ROOT if authorization.first_contact else THIRD_TRIAL_ROOT if authorization.third_trial else SECOND_TRIAL_ROOT if authorization.second_trial else CONTROLLER_ROOT


def _private_root(authorization=None) -> Path:
    root = controller_root(authorization)
    descriptor = _directory_fd(root)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise CandidateError('restricted_trial_controller_root_unsafe')
    finally:
        os.close(descriptor)
    return root


def _record(name, authorization=None):
    path = _private_root(authorization) / name
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise CandidateError('restricted_trial_controller_record_unsafe')
    return read_record(path)


def _grant(authorization):
    if (type(authorization) is not RestrictedTrialAuthorization
            or authorization._issuer is not _ISSUED):
        raise CandidateError('restricted_trial_controller_reference_required')
    grant = _record('successor-authorization.json' if authorization.successor else 'authorization.json', authorization)
    if authorization.successor:
        _verify_successor_publication(grant)
    if (grant['version'] != 'restricted-codex-trial/v1'
            or grant['authorization_id'] != (RUNTIME_PAIR_ID if authorization.runtime_pair else FIRST_CONTACT_ID if authorization.first_contact else THIRD_TRIAL_ID if authorization.third_trial else SECOND_TRIAL_ID if authorization.second_trial else AUTHORIZATION_ID)
            or grant['owner_approval_reference'] != (RUNTIME_PAIR_APPROVAL_REFERENCE if authorization.runtime_pair else FIRST_CONTACT_APPROVAL_REFERENCE if authorization.first_contact else THIRD_APPROVAL_REFERENCE if authorization.third_trial else SECOND_APPROVAL_REFERENCE if authorization.second_trial else OWNER_APPROVAL_REFERENCE)
            or digest(grant) != authorization.record_sha256):
        raise CandidateError('restricted_trial_authorization_changed')
    return grant


def authorization_reference(authorization):
    grant = _grant(authorization)
    return {'authorization_id': grant['authorization_id'],
            'path': str(controller_root(authorization) / ('successor-authorization.json' if authorization.successor else 'authorization.json')),
            'sha256': authorization.record_sha256}


def load_restricted_trial_authorization(*, successor=False, second_trial=False, third_trial=False, first_contact=False, runtime_pair=False):
    """Load only the already-issued controller record; never provision or refund."""
    scope = RestrictedTrialAuthorization('', _ISSUED, successor, second_trial, third_trial, first_contact, runtime_pair)
    authorization = replace(scope, record_sha256=digest(_record(
        'successor-authorization.json' if successor else 'authorization.json', scope)))
    _grant(authorization)
    return authorization


def _authorization_from_reference(reference):
    # Only the six fixed controller publications can be selected by a linkage.
    # The reference itself is never authority and cannot supply a root or grant.
    for second, successor, third, first, pair in ((False, False, False, False, False), (False, True, False, False, False), (True, False, False, False, False), (False, False, True, False, False), (False, False, False, True, False), (False, False, False, False, True)):
        scope = RestrictedTrialAuthorization('', _ISSUED, successor, second, third, first, pair)
        name = 'successor-authorization.json' if successor else 'authorization.json'
        identity = RUNTIME_PAIR_ID if pair else FIRST_CONTACT_ID if first else THIRD_TRIAL_ID if third else SECOND_TRIAL_ID if second else AUTHORIZATION_ID
        if (isinstance(reference, dict) and reference.get('authorization_id') == identity
                and reference.get('path') == str(controller_root(scope) / name)):
            authorization = load_restricted_trial_authorization(successor=successor, second_trial=second, third_trial=third, first_contact=first, runtime_pair=pair)
            if reference == authorization_reference(authorization):
                return authorization
    raise CandidateError('restricted_trial_authorization_link_missing')


def _proof_references(proofs):
    from .codex_account_runtime import verify_historical
    return [{'authority': str(inputs.authority), 'operation_id': source.operation_id,
             'source_sha256': source.sha256, 'binding_sha256': digest(binding),
             'receipt_sha256': digest(verify_historical(inputs, source, binding))}
            for inputs, source, binding in proofs]


def _load_proofs(references):
    from git.candidate import CandidateGit
    from state import StateStore
    proofs = []
    for reference in references:
        authority = Path(reference['authority'])
        operation_id = reference['operation_id']
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,95}', operation_id) is None:
            raise CandidateError('restricted_trial_proof_operation_invalid')
        # Reopen explicit safe authority records only, never the account home.
        database = authority / 'state.sqlite'
        if not database.is_file():
            raise CandidateError('restricted_trial_proof_store_missing')
        store = StateStore(database)
        record = store.get_artifact(f'candidate-v1-{operation_id}-source')
        if record is None:
            raise CandidateError('restricted_trial_proof_source_missing')
        task = store.get_task(record['task_id'])['contract']
        inputs = CandidateInputs(task=task, store=store,
            git=CandidateGit(Path(task['repo_path']), authority), authority=authority)
        source = inputs.load_source(operation_id)
        binding = store.get_artifact(inputs._artifact_id(operation_id, 'native-runtime-binding'))['payload']
        proofs.append((inputs, source, binding))
    if _proof_references(proofs) != references:
        raise CandidateError('restricted_trial_prerequisite_reference_changed')
    return proofs


def _binding(adapter, request, profile, *, second_trial=False, third_trial=False, first_contact=False, runtime_pair=False):
    from supervisor.configured_execution import selected_target_from_snapshot
    from .codex_proposal import build_proposal_prompt
    from .codex_qualification import managed_proposal_code_binding
    from .proposal import evidence_file, proposal_schema, PROPOSAL_OPERATION
    request.verify()
    config, source = adapter.engine_config, request.source
    target = selected_target_from_snapshot(request.snapshot)
    if (adapter.selected_target != target or adapter.preflight().status != 'ready'
            or target.native_model_id != 'gpt-5.6-luna'
            or target.billing_mode.value != 'subscription' or target.credential_env_refs
            or config.auth_kind != 'local_account' or config.credential_env_refs
            or set(request.inputs.task['owned_files']) != {'greeting.py', 'test_greeting.py'}
            or 'README.md' not in request.inputs.task['prohibited_files']):
        raise CandidateError('restricted_trial_route_or_scope_mismatch')
    if request.inputs.store.get_control_mode()['mode'] != 'RUNNING':
        raise CandidateError('restricted_trial_control_stopped')
    if (second_trial or third_trial or first_contact or runtime_pair) and target.timeout_seconds != 180:
        raise CandidateError('restricted_trial_third_budget_required' if third_trial else 'restricted_trial_second_budget_required')
    roots = (Path(source.directory), request.inputs.authority, config.scratch_base_path,
             request.inputs.git.repository)
    if any(root == scope or root in scope.parents or scope in root.parents
           for root in roots for scope in (CONTROLLER_ROOT, SECOND_TRIAL_ROOT, THIRD_TRIAL_ROOT, FIRST_CONTACT_ROOT, RUNTIME_PAIR_ROOT)):
        raise CandidateError('restricted_trial_controller_scope_overlap')
    compatibility = {}
    if third_trial or first_contact or runtime_pair:
        from execution.candidate_layout import load, verify_qualification, sha
        from .codex_runtime_retirement import validate_policy, POLICY
        layout = load(request.inputs, source, required=True)
        verify_qualification(request.inputs, source, profile)
        runtime = adapter.process_runner.runtime_binding.get('retirement_policy')
        if runtime is None or runtime.get('policy') != POLICY:
            raise CandidateError('restricted_trial_third_runtime_policy_required')
        validate_policy(runtime, current=True)
        qualified = request.inputs.store.get_artifact(request.inputs._artifact_id(source.operation_id, 'source-layout-qualification'))['payload']
        compatibility = {'compatibility': {'runtime_policy': runtime, 'layout_policy': layout['version'],
                         'layout_sha256': sha(layout), 'layout_qualification': qualified}}
    if first_contact or runtime_pair:
        compatibility['first_contact'] = _first_contact_binding(adapter, request)
    if runtime_pair:
        from .codex_launch import REVIEWED_CODE_MODE_HOST, REVIEWED_HOST_BUILD, REVIEWED_BUILD_MANIFEST
        compatibility['first_contact']['trial'] = RUNTIME_PAIR_ID
        from .codex_launch import REVIEWED_CODE_MODE_HOST_SHA256, REVIEWED_HOST_BUILD_SHA256, REVIEWED_BUILD_SHA256
        compatibility['runtime_pair'] = {name: {'path':str(path),'sha256':sha} for name,path,sha in (
            ('host',REVIEWED_CODE_MODE_HOST,REVIEWED_CODE_MODE_HOST_SHA256),
            ('host_build',REVIEWED_HOST_BUILD,REVIEWED_HOST_BUILD_SHA256),
            ('cli_build',REVIEWED_BUILD_MANIFEST,REVIEWED_BUILD_SHA256))}
    return {**compatibility, 'project_id': source.project_id, 'task_id': source.task_id,
        'operation': PROPOSAL_OPERATION, 'operation_id': source.operation_id,
        'execution_id': request.snapshot.execution_id, 'snapshot_id': request.snapshot.snapshot_id,
        'source_sha256': source.sha256, 'task_sha256': source.task_sha256,
        'selection': dict(request.snapshot.selection),
        'resolved_config_hash': request.snapshot.resolved_config_hash,
        'source_directory': source.directory, 'authority': str(request.inputs.authority),
        'scratch_base': str(config.scratch_base_path), 'artifact_base': str(config.artifact_base_path),
        'managed_root': str(adapter.process_runner.log_root / source.operation_id),
        'native_binary': str(config.binary_path),
        'qualification': evidence_file(config.qualification_path),
        'runtime_binding_sha256': digest(adapter.process_runner.runtime_binding),
        'prompt_sha256': digest_bytes(build_proposal_prompt(request)),
        'schema_sha256': digest(proposal_schema()),
        'permission_policy_sha256': profile.policy_sha256,
        'code_binding': managed_proposal_code_binding(),
        'limits': {'timeout_seconds': target.timeout_seconds,
                   'max_event_line_bytes': config.max_event_line_bytes,
                   'max_total_output_bytes': config.max_total_output_bytes,
                   'max_final_output_bytes': config.max_final_output_bytes,
                   'candidate': asdict(source.limits), 'max_invocations': 1,
                   'retries': 0, 'fallback': False},
        'authentication': config.auth_kind, 'billing': target.billing_mode.value}


def digest_bytes(data):
    from hashlib import sha256
    return sha256(data).hexdigest()


def _build_grant(operation, profile, *, account_proofs, second_trial=False, third_trial=False, first_contact=False, runtime_pair=False):
    """Owner-authorized controller action. Exclusive issue in the fixed scope.

    Not called by preparation, qualification, the gateway, or an invocation retry.
    Existing grants (including interrupted/reserved ones) are never overwritten.
    """
    from .codex_qualification import evaluate_account_trial_prerequisites, _timestamp
    from .codex_account_runtime import STATUS_MAX_AGE_SECONDS
    adapter, request = operation.adapter, operation.request
    decision = evaluate_account_trial_prerequisites(adapter, request, profile, account_proofs=account_proofs)
    if decision['status'] != 'eligible_for_separately_authorized_restricted_trial':
        raise CandidateError('restricted_trial_prerequisites_unavailable')
    binding = _binding(adapter, request, profile, second_trial=second_trial, third_trial=third_trial, first_contact=first_contact, runtime_pair=runtime_pair)
    evidence = read_record(adapter.engine_config.qualification_path)
    now = datetime.now(UTC)
    status = adapter.process_runner.runtime_binding['status']['normalized']
    expires = min(_timestamp(evidence['expires_at']),
                  _timestamp(status['observed_at']) + timedelta(seconds=STATUS_MAX_AGE_SECONDS),
                  now + timedelta(hours=2))
    if expires <= now:
        raise CandidateError('restricted_trial_prerequisites_expired')
    grant = {'version': 'restricted-codex-trial/v1',
             'authorization_id': RUNTIME_PAIR_ID if runtime_pair else FIRST_CONTACT_ID if first_contact else THIRD_TRIAL_ID if third_trial else SECOND_TRIAL_ID if second_trial else AUTHORIZATION_ID,
             'owner_approval_reference': RUNTIME_PAIR_APPROVAL_REFERENCE if runtime_pair else FIRST_CONTACT_APPROVAL_REFERENCE if first_contact else THIRD_APPROVAL_REFERENCE if third_trial else SECOND_APPROVAL_REFERENCE if second_trial else OWNER_APPROVAL_REFERENCE,
             'issued_at': now.isoformat(), 'expires_at': expires.isoformat(),
             'binding': binding, 'account_proofs': _proof_references(account_proofs)}
    return grant


def provision_restricted_trial(operation, profile, *, account_proofs):
    grant = _build_grant(operation, profile, account_proofs=account_proofs)
    CONTROLLER_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_record(_private_root() / 'authorization.json', grant)
    authorization = RestrictedTrialAuthorization(digest(grant), _ISSUED)
    return attach_restricted_trial(operation, authorization)


def provision_second_trial(operation, profile, *, account_proofs):
    """Explicit C2 owner action: one separate 180-second approval, no successor."""
    # An interrupted/partial scope is not adopted or recycled. The exclusive
    # authorization publication remains the concurrent issuance arbiter.
    if SECOND_TRIAL_ROOT.exists() and any(SECOND_TRIAL_ROOT.iterdir()):
        raise CandidateError('restricted_trial_second_scope_already_used')
    grant = _build_grant(operation, profile, account_proofs=account_proofs, second_trial=True)
    scope = RestrictedTrialAuthorization(digest(grant), _ISSUED, second_trial=True)
    SECOND_TRIAL_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_record(_private_root(scope) / 'authorization.json', grant)
    return attach_restricted_trial(operation, scope)


def provision_third_trial(operation, profile, *, account_proofs):
    """Explicit C4 owner action: one fixed combined-policy approval."""
    if THIRD_TRIAL_ROOT.exists() and any(THIRD_TRIAL_ROOT.iterdir()):
        raise CandidateError('restricted_trial_third_scope_already_used')
    grant = _build_grant(operation, profile, account_proofs=account_proofs, third_trial=True)
    scope = RestrictedTrialAuthorization(digest(grant), _ISSUED, third_trial=True)
    THIRD_TRIAL_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_record(_private_root(scope) / 'authorization.json', grant)
    return attach_restricted_trial(operation, scope)


def _first_contact_binding(adapter, request):
    """Only remote eligibility may be UNKNOWN; no local gate is bypassed."""
    from .codex_launch import qualified_offline_native, CURRENT_OFFLINE_QUALIFICATION
    from .proposal import evidence_file
    native, _ = qualified_offline_native()
    target = adapter.selected_target
    status = adapter.process_runner.runtime_binding['status']['normalized']
    if (request.snapshot.lifecycle_role != 'implement'
            or request.snapshot.logical_role != 'implementation_worker'
            or target.provider_family.value != 'openai'
            or target.adapter_alias != 'codex_cli_v1'
            or target.engine_kind.value != 'codex_cli'
            or adapter.engine_config.binary_path != native
            or adapter.engine_config.trusted_runtime_paths != (native,)
            or status['status'] != 'local_account_label_observed'
            or status['remote_credentials_verified'] is not False
            or status['generation_qualified'] is not False):
        raise CandidateError('first_contact_local_prerequisites_required')
    return {'trial': FIRST_CONTACT_ID, 'local_native_prerequisites': 'VERIFIED',
            'remote_account_model_eligibility': 'UNKNOWN',
            'owner_authorization': 'VALID', 'bootstrap_admission': 'ALLOWED',
            'remote_credentials_verified': False, 'generation_qualified': False,
            'offline_qualification': evidence_file(CURRENT_OFFLINE_QUALIFICATION),
            'max_revisions': 0, 'max_reviewer_calls': 0, 'max_integrations': 0}


def provision_first_contact(operation, profile, *, account_proofs):
    """Explicit owner action for Phase 2D3.2 only; never a production default.

    This fixed scope accepts UNKNOWN remote eligibility for one release. It does
    not promote account status or qualify subsequent model requests. Exclusive
    publication and the existing reservation/disposition gates forbid reuse.
    """
    if FIRST_CONTACT_ROOT.exists() and any(FIRST_CONTACT_ROOT.iterdir()):
        raise CandidateError('first_contact_scope_already_used')
    grant = _build_grant(operation, profile, account_proofs=account_proofs, first_contact=True)
    scope = RestrictedTrialAuthorization(digest(grant), _ISSUED, first_contact=True)
    FIRST_CONTACT_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_record(_private_root(scope) / 'authorization.json', grant)
    return attach_restricted_trial(operation, scope)



def provision_runtime_pair_trial(operation, profile, *, account_proofs):
    """Owner-authorized D3.3 scope; prior grants are neither adopted nor reset."""
    if RUNTIME_PAIR_ROOT.exists() and any(RUNTIME_PAIR_ROOT.iterdir()):
        raise CandidateError('runtime_pair_scope_already_used')
    grant = _build_grant(operation, profile, account_proofs=account_proofs, runtime_pair=True)
    scope = RestrictedTrialAuthorization(digest(grant), _ISSUED, runtime_pair=True)
    RUNTIME_PAIR_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_record(_private_root(scope) / 'authorization.json', grant)
    return attach_restricted_trial(operation, scope)


def verify_pending_selection(authorization, snapshot, task_id):
    """Read-only pre-preparation gate; no account access and no reservation."""
    from .codex_qualification import _timestamp
    grant = _grant(authorization)
    if not _timestamp(grant['issued_at']) <= datetime.now(UTC) < _timestamp(grant['expires_at']):
        raise CandidateError('restricted_trial_authorization_expired')
    binding = grant['binding']
    expected = {'task_id': task_id, 'project_id': snapshot.project_id,
        'execution_id': snapshot.execution_id, 'operation_id': snapshot.invocation_id,
        'snapshot_id': snapshot.snapshot_id, 'selection': dict(snapshot.selection),
        'resolved_config_hash': snapshot.resolved_config_hash}
    if (snapshot.lifecycle_role != 'implement' or snapshot.logical_role != 'implementation_worker'
            or any(canonical_json_bytes(binding.get(key)) != canonical_json_bytes(value)
                   for key, value in expected.items())
            or binding['limits']['max_invocations'] != 1 or binding['limits']['retries'] != 0
            or binding['limits']['fallback']):
        raise CandidateError('restricted_trial_selection_changed')
    root = controller_root(authorization)
    if any(os.path.lexists(root / name) for name in ('reservation.json', disposition_name(authorization))):
        raise CandidateError('restricted_trial_attempt_closed')


def attach_restricted_trial(operation, authorization):
    """Bind the issued reference to the existing immutable invocation manifest."""
    grant = _grant(authorization)
    source = operation.request.source
    if (grant['binding']['source_sha256'] != source.sha256
            or grant['binding']['snapshot_id'] != operation.request.snapshot.snapshot_id
            or grant['binding']['authority'] != str(operation.request.inputs.authority)):
        raise CandidateError('restricted_trial_wrong_invocation')
    operation.request.inputs.persist(source.operation_id, 'restricted-trial-authorization',
                                     authorization_reference(authorization))
    return replace(operation, request=replace(operation.request, authorization=authorization))


def verify_request_authorization(request):
    reference = authorization_reference(request.authorization)
    request.inputs.verify_record(request.source.operation_id, 'restricted-trial-authorization', reference)
    grant = _grant(request.authorization)
    if (grant['binding']['source_sha256'] != request.source.sha256
            or grant['binding']['snapshot_id'] != request.snapshot.snapshot_id
            or grant['binding']['authority'] != str(request.inputs.authority)):
        raise CandidateError('restricted_trial_wrong_invocation')


def validate_restricted_trial(adapter, request, profile, authorization):
    from .codex_qualification import evaluate_account_trial_prerequisites, _timestamp
    grant = _grant(authorization)
    if request.authorization is not authorization:
        raise CandidateError('restricted_trial_context_mismatch')
    verify_request_authorization(request)
    if not _timestamp(grant['issued_at']) <= datetime.now(UTC) < _timestamp(grant['expires_at']):
        raise CandidateError('restricted_trial_authorization_expired')
    if canonical_json_bytes(grant['binding']) != canonical_json_bytes(_binding(adapter, request, profile, second_trial=authorization.second_trial, third_trial=authorization.third_trial, first_contact=authorization.first_contact, runtime_pair=authorization.runtime_pair)):
        raise CandidateError('restricted_trial_binding_changed')
    decision = evaluate_account_trial_prerequisites(adapter, request, profile,
                                                    account_proofs=_load_proofs(grant['account_proofs']))
    if decision['status'] != 'eligible_for_separately_authorized_restricted_trial':
        raise CandidateError('restricted_trial_prerequisites_unavailable')
    root = controller_root(authorization)
    if os.path.lexists(root / disposition_name(authorization)):
        raise CandidateError('restricted_trial_attempt_closed')
    if (controller_root(request.authorization) / 'reservation.json').exists():
        reservation = _record('reservation.json', request.authorization)
        if (reservation['authorization'] != authorization_reference(authorization)
                or reservation['managed_root'] != grant['binding']['managed_root']):
            raise CandidateError('restricted_trial_reservation_changed')
        request.inputs.verify_record(request.source.operation_id, 'restricted-trial-reservation', reservation)
        intent = request.inputs.store.get_artifact(
            request.inputs._artifact_id(request.source.operation_id, 'proposal-intent'))['payload']
        request.inputs.verify_record(request.source.operation_id, 'proposal-intent', intent)
        from .proposal import evidence_file
        if (digest(intent) != reservation['proposal_intent_sha256']
                or evidence_file(Path(reservation['spawn_claim']['path'])) != reservation['spawn_claim']):
            raise CandidateError('restricted_trial_reservation_link_changed')


def reserve_restricted_trial(adapter, request, profile, intent, spawn_claim):
    from .proposal import evidence_file
    validate_restricted_trial(adapter, request, profile, request.authorization)
    request.inputs.verify_record(request.source.operation_id, 'proposal-intent', intent)
    # Global-to-this-approval exclusive publication. A collision is never success,
    # even for the same invocation. Qualification rechecks do not call this API.
    reservation = {'authorization': authorization_reference(request.authorization),
        'operation_id': request.source.operation_id, 'snapshot_id': request.snapshot.snapshot_id,
        'proposal_intent_sha256': digest(intent), 'spawn_claim': evidence_file(spawn_claim),
        'managed_root': str(adapter.process_runner.log_root / request.source.operation_id),
        'reserved_at': datetime.now(UTC).isoformat(), 'recovery': 'never_redispatch'}
    write_record(_private_root(request.authorization) / 'reservation.json', reservation)
    request.inputs.persist(request.source.operation_id, 'restricted-trial-reservation', reservation)


def bind_managed_reservation(inputs, source, intent, root):
    proposal = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'proposal-intent'))
    if proposal is None or 'restricted_trial_authorization' not in proposal['payload']:
        return
    authorization = _authorization_from_reference(proposal['payload']['restricted_trial_authorization'])
    reservation = _record('reservation.json', authorization)
    inputs.verify_record(source.operation_id, 'restricted-trial-reservation', reservation)
    if (reservation['proposal_intent_sha256'] != digest(proposal['payload'])
            or reservation['managed_root'] != str(root)
            or intent['operation_id'] != source.operation_id
            or intent['snapshot_id'] != reservation['snapshot_id']):
        raise CandidateError('restricted_trial_managed_reservation_mismatch')
    write_record(_private_root(authorization) / 'managed-reservation.json',
                 {'root': str(root), 'intent_sha256': digest(intent), 'unit': intent['unit'],
                  'reservation_sha256': digest(reservation)})


def authorize_managed_release(request):
    reservation, managed = _record('reservation.json', request.authorization), _record('managed-reservation.json', request.authorization)
    request.inputs.verify_record(request.source.operation_id, 'restricted-trial-reservation', reservation)
    if (managed['reservation_sha256'] != digest(reservation)
            or managed['root'] != reservation['managed_root']):
        raise CandidateError('restricted_trial_managed_link_changed')
    # This records permission to release, not an assertion that exec occurred.
    write_record(_private_root(request.authorization) / 'release-authorized.json', {
        'managed_reservation_sha256': digest(managed), 'at': datetime.now(UTC).isoformat()})


def verify_authorization_link(inputs, source, intent, *, terminal):
    reference = intent.get('restricted_trial_authorization')
    binding = intent.get('runtime_binding', {})
    native = (binding.get('mode') == 'persistent_account_v1'
              and intent['command'][0] == binding.get('pinned_binary'))
    linked = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'restricted-trial-authorization'))
    if reference is None and not native and linked is None:
        return
    authorization = _authorization_from_reference(reference)
    if reference != authorization_reference(authorization):
        raise CandidateError('restricted_trial_authorization_link_missing')
    inputs.verify_record(source.operation_id, 'restricted-trial-authorization', reference)
    grant = _grant(authorization)
    if (grant['binding']['source_sha256'] != source.sha256
            or grant['binding']['snapshot_id'] != intent['snapshot_id']
            or grant['binding']['authority'] != str(inputs.authority)
            or grant['binding']['prompt_sha256'] != intent['artifacts']['prompt.txt']['sha256']
            or grant['binding']['schema_sha256'] != intent['artifacts']['output-schema.json']['sha256']
            or grant['binding']['native_binary'] != intent['command'][0]):
        raise CandidateError('restricted_trial_wrong_invocation')
    if authorization.third_trial or authorization.first_contact or authorization.runtime_pair:
        compatibility = grant['binding']['compatibility']
        if (digest(intent.get('runtime_binding')) != grant['binding']['runtime_binding_sha256']
                or intent.get('source_layout_sha256') != compatibility['layout_sha256']
                or intent.get('source_layout_qualification_sha256') != digest(compatibility['layout_qualification'])):
            raise CandidateError('restricted_trial_third_policy_link_changed')
    if terminal:
        reservation, managed = _record('reservation.json', authorization), _record('managed-reservation.json', authorization)
        inputs.verify_record(source.operation_id, 'restricted-trial-reservation', reservation)
        job = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'managed-job-intent'))['payload']
        if (reservation['proposal_intent_sha256'] != digest(intent)
                or managed['reservation_sha256'] != digest(reservation)
                or managed['root'] != job['root'] or managed['intent_sha256'] != job['intent_sha256']
                or _record('release-authorized.json', authorization)['managed_reservation_sha256'] != digest(managed)):
            raise CandidateError('restricted_trial_terminal_authorization_changed')


def record_trial_disposition(request, process):
    """Durable observations; an unknown exec is never a refundable reservation."""
    if not (controller_root(request.authorization) / 'reservation.json').exists():
        return
    reservation = _record('reservation.json', request.authorization)
    if reservation['authorization'] != authorization_reference(request.authorization):
        raise CandidateError('restricted_trial_disposition_mismatch')
    root = Path(reservation['managed_root'])
    released = (root / 'release').exists()
    # Launcher diagnostics never use target stdout/stderr. Any target output or
    # attributed native session establishes that the native executable started.
    output = any((root / name).is_file() and (root / name).stat().st_size > 0
                 for name in ('stdout.log', 'stderr.log', 'native-session.json'))
    observation = request.inputs.store.get_artifact(
        request.inputs._artifact_id(request.source.operation_id, 'account-runtime-observation-0'))
    attributed = False
    if observation is not None:
        request.inputs.verify_record(request.source.operation_id, 'account-runtime-observation-0', observation['payload'])
        attributed = True
    value = {'authorization': reservation['authorization'], 'reservation_sha256': digest(reservation),
             'managed_release_observed': released,
             'actual_dispatch_count': 1 if output or attributed else (None if released else 0),
             'dispatch_observation': ('native_runtime_attributed' if attributed else 'native_output' if output
                                      else 'uncertain' if released else 'not_observed'),
             'process_state': process.state.value if process is not None else 'unreported',
             'managed_root': str(root), 'at': datetime.now(UTC).isoformat(),
             'allowance_reusable': False}
    write_record(_private_root(request.authorization) / disposition_name(request.authorization), value)


def disposition_name(authorization):
    return 'successor-disposition.json' if authorization.successor else 'disposition.json'


def _closed_predecessor():
    values = {name: _record(name) for name in PREDECESSOR_RECORDS}
    if {name: digest(value) for name, value in values.items()} != PREDECESSOR_RECORDS:
        raise CandidateError('restricted_trial_predecessor_changed')
    grant, closure, stop = (values[name] for name in ('authorization.json', 'disposition.json', 'preflight-blocked.json'))
    expected_reference = {'authorization_id': AUTHORIZATION_ID,
        'path': str(CONTROLLER_ROOT / 'authorization.json'), 'sha256': digest(grant)}
    if (closure.get('authorization') != expected_reference
            or closure.get('status') != 'blocked_before_reservation'
            or closure.get('reservation_created') is not False or closure.get('reservation_sha256') is not None
            or closure.get('actual_dispatch_count') != 0 or closure.get('managed_release_observed') is not False
            or closure.get('invocation_allowance_consumed') is not False
            or closure.get('allowance_reusable') is not False or closure.get('process_state') != 'not_started'
            or closure.get('managed_root') is not None
            or closure.get('evidence') != str(CONTROLLER_ROOT / 'preflight-blocked.json')
            or stop.get('status') != 'blocked_before_reservation' or stop.get('controller_stopped') is not True
            or stop.get('actual_provider_dispatch_count') != 0 or stop.get('reservation_created') is not False
            or stop.get('replacement_attempt_started') is not False):
        raise CandidateError('restricted_trial_predecessor_not_closed_unreserved')
    return grant


def verify_unreserved_predecessor():
    """Corroborate the pinned closure with immutable invocation and current launch state."""
    from git.candidate import CandidateGit
    from state import StateStore
    from execution.candidate import _inventory
    grant = _closed_predecessor()
    if any(os.path.lexists(CONTROLLER_ROOT / name) for name in (
            'reservation.json', 'managed-reservation.json', 'release-authorized.json',
            'successor-selection.json', 'successor-authorization.json', 'successor.json', 'successor-disposition.json')):
        raise CandidateError('restricted_trial_family_already_attempted')
    if set(p.name for p in _private_root().iterdir()) != set(PREDECESSOR_RECORDS):
        raise CandidateError('restricted_trial_unclassified_controller_evidence')
    binding = grant['binding']
    authority, operation_id = Path(binding['authority']), binding['operation_id']
    database = authority / 'state.sqlite'
    if not database.is_file():
        raise CandidateError('restricted_trial_predecessor_store_missing')
    store = StateStore(database)
    artifact = store.get_artifact(f'candidate-v1-{operation_id}-source')
    if artifact is None:
        raise CandidateError('restricted_trial_predecessor_source_missing')
    task = store.get_task(artifact['task_id'])['contract']
    inputs = CandidateInputs(task=task, store=store, git=CandidateGit(Path(task['repo_path']), authority), authority=authority)
    source = inputs.load_source(operation_id)
    if (source.sha256 != binding['source_sha256'] or source.directory != binding['source_directory']
            or _inventory(Path(source.directory), inputs.limits, inputs.git.object_format)[0] != source.files):
        raise CandidateError('restricted_trial_predecessor_source_changed')
    linked = {'authorization_id': AUTHORIZATION_ID, 'path': str(CONTROLLER_ROOT / 'authorization.json'),
              'sha256': digest(grant)}
    inputs.verify_record(operation_id, 'restricted-trial-authorization', linked)
    runtime_record = store.get_artifact(inputs._artifact_id(operation_id, 'native-runtime-binding'))
    if runtime_record is None or digest(runtime_record['payload']) != binding['runtime_binding_sha256']:
        raise CandidateError('restricted_trial_predecessor_runtime_changed')
    inputs.verify_record(operation_id, 'native-runtime-binding', runtime_record['payload'])
    dry = store.get_artifact(inputs._artifact_id(operation_id, 'restricted-trial-dry-run'))
    if dry is None:
        raise CandidateError('restricted_trial_predecessor_dry_run_missing')
    inputs.verify_record(operation_id, 'restricted-trial-dry-run', dry['payload'])
    record = dry['payload']
    if (record['authorization'] != linked or record['snapshot_id'] != binding['snapshot_id']
            or record['source_sha256'] != source.sha256 or record['provider_dispatch_count'] != 0
            or record['reservation_created'] is not False or record['status'] != 'ready'):
        raise CandidateError('restricted_trial_predecessor_dry_run_changed')
    stages = ('proposal-intent', 'proposal-result', 'restricted-trial-reservation', 'managed-job-intent',
              'managed-job-completion', 'account-runtime-observation-0', 'account-runtime-receipt',
              'restricted-trial-dispatch-context', 'capture', 'admission', 'finalization')
    for stage in stages:
        name = inputs._artifact_id(operation_id, stage)
        if store.get_artifact(name) is not None or os.path.lexists(authority / 'manifests' / (name + '.json')):
            raise CandidateError('restricted_trial_predecessor_possible_execution')
    # The adapter exclusively creates these before launch. Retain any partial
    # directory as uncertainty, even if a reservation/spawn-claim was removed.
    if os.path.lexists(Path(binding['managed_root'])) or os.path.lexists(Path(binding['artifact_base'])):
        raise CandidateError('restricted_trial_predecessor_possible_execution')
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            argv = (proc / 'cmdline').read_bytes().split(b'\0')
        except (FileNotFoundError, ProcessLookupError):
            continue
        if (b'tools.run_restricted_candidate' in argv or any(a.endswith(b'/run_restricted_candidate.py') for a in argv)):
            if str(authority.parent).encode() in argv:
                raise CandidateError('restricted_trial_predecessor_controller_live')
    return {'predecessor': linked, 'closed_records': dict(PREDECESSOR_RECORDS),
            'dry_run_sha256': digest(record), 'source_sha256': source.sha256,
            'account_identity': {key: runtime_record['payload'][key]
                                 for key in ('home', 'root', 'pinned_binary', 'pinned_sha256')},
            'route': {key: binding[key] for key in ('native_binary', 'authentication', 'billing', 'selection', 'limits')},
            'operation_id': operation_id, 'no_launch_evidence': True,
            'controller_absent_observed_at': datetime.now(UTC).isoformat()}


def _verify_successor_publication(grant):
    _closed_predecessor()
    publication, selection = _record('successor.json'), _record('successor-selection.json')
    if (publication != {'version': 1, 'selection_sha256': digest(selection), 'grant_sha256': digest(grant)}
            or selection['approval_reference'] != SUCCESSOR_APPROVAL_REFERENCE
            or selection['predecessor']['closed_records'] != PREDECESSOR_RECORDS
            or selection['grant_sha256'] != digest(grant)
            or grant.get('successor_of') != selection['predecessor']['predecessor']
            or grant.get('amendment_reference') != SUCCESSOR_APPROVAL_REFERENCE):
        raise CandidateError('restricted_trial_successor_not_published')


def provision_restricted_trial_successor(operation, profile, *, account_proofs):
    """One explicit amendment, never a retry/refund or a caller-selected budget."""
    predecessor = verify_unreserved_predecessor()
    grant = _build_grant(operation, profile, account_proofs=account_proofs)
    if (canonical_json_bytes({key: grant['binding'][key] for key in predecessor['route']}) != canonical_json_bytes(predecessor['route'])
            or {key: operation.adapter.process_runner.runtime_binding[key] for key in predecessor['account_identity']}
               != predecessor['account_identity']):
        raise CandidateError('restricted_trial_successor_route_changed')
    if (grant['binding']['source_sha256'] == predecessor['source_sha256']
            or grant['binding']['operation_id'] == predecessor['operation_id']):
        raise CandidateError('restricted_trial_successor_requires_fresh_request')
    grant.update(successor_of=predecessor['predecessor'], amendment_reference=SUCCESSOR_APPROVAL_REFERENCE)
    # Exclusive selection comes first. A crash before the final publication leaves
    # an unusable attempt; nothing adopts, overwrites, deletes or refunds it.
    selection = {'approval_reference': SUCCESSOR_APPROVAL_REFERENCE,
                 'predecessor': predecessor, 'grant_sha256': digest(grant)}
    write_record(_private_root() / 'successor-selection.json', selection)
    write_record(_private_root() / 'successor-authorization.json', grant)
    write_record(_private_root() / 'successor.json',
                 {'version': 1, 'selection_sha256': digest(selection), 'grant_sha256': digest(grant)})
    authorization = RestrictedTrialAuthorization(digest(grant), _ISSUED, True)
    return attach_restricted_trial(operation, authorization)


def close_unreserved_trial(request, reason):
    """Preserve a failed preflight without extending or replacing its grant."""
    grant = _grant(request.authorization)
    if (os.path.lexists(controller_root(request.authorization) / 'reservation.json')
            or os.path.lexists(Path(grant['binding']['managed_root']))):
        raise CandidateError('restricted_trial_reserved_closure_requires_reconciliation')
    write_record(_private_root(request.authorization) / disposition_name(request.authorization), {
        'authorization': authorization_reference(request.authorization),
        'status': 'blocked_before_reservation', 'reservation_created': False,
        'actual_dispatch_count': 0, 'allowance_reusable': False,
        'invocation_allowance_consumed': False, 'reason': reason,
        'at': datetime.now(UTC).isoformat()})
