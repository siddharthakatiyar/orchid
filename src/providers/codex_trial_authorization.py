"""One controller-issued Checkpoint C grant, outside all worker-controlled roots.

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
_ISSUED = object()


@dataclass(frozen=True)
class RestrictedTrialAuthorization:
    record_sha256: str
    _issuer: object = field(default=None, repr=False, compare=False)


def _private_root() -> Path:
    descriptor = _directory_fd(CONTROLLER_ROOT)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise CandidateError('restricted_trial_controller_root_unsafe')
    finally:
        os.close(descriptor)
    return CONTROLLER_ROOT


def _record(name):
    path = _private_root() / name
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise CandidateError('restricted_trial_controller_record_unsafe')
    return read_record(path)


def _grant(authorization):
    if (type(authorization) is not RestrictedTrialAuthorization
            or authorization._issuer is not _ISSUED):
        raise CandidateError('restricted_trial_controller_reference_required')
    grant = _record('authorization.json')
    if (grant['version'] != 'restricted-codex-trial/v1'
            or grant['authorization_id'] != AUTHORIZATION_ID
            or grant['owner_approval_reference'] != OWNER_APPROVAL_REFERENCE
            or digest(grant) != authorization.record_sha256):
        raise CandidateError('restricted_trial_authorization_changed')
    return grant


def authorization_reference(authorization):
    _grant(authorization)
    return {'authorization_id': AUTHORIZATION_ID,
            'path': str(CONTROLLER_ROOT / 'authorization.json'),
            'sha256': authorization.record_sha256}


def load_restricted_trial_authorization():
    """Load only the already-issued controller record; never provision or refund."""
    authorization = RestrictedTrialAuthorization(digest(_record('authorization.json')), _ISSUED)
    _grant(authorization)
    return authorization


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


def _binding(adapter, request, profile):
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
    roots = (Path(source.directory), request.inputs.authority, config.scratch_base_path,
             request.inputs.git.repository)
    if any(root == CONTROLLER_ROOT or root in CONTROLLER_ROOT.parents
           or CONTROLLER_ROOT in root.parents for root in roots):
        raise CandidateError('restricted_trial_controller_scope_overlap')
    return {'project_id': source.project_id, 'task_id': source.task_id,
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


def provision_restricted_trial(operation, profile, *, account_proofs):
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
    binding = _binding(adapter, request, profile)
    evidence = read_record(adapter.engine_config.qualification_path)
    now = datetime.now(UTC)
    status = adapter.process_runner.runtime_binding['status']['normalized']
    expires = min(_timestamp(evidence['expires_at']),
                  _timestamp(status['observed_at']) + timedelta(seconds=STATUS_MAX_AGE_SECONDS),
                  now + timedelta(hours=2))
    if expires <= now:
        raise CandidateError('restricted_trial_prerequisites_expired')
    grant = {'version': 'restricted-codex-trial/v1', 'authorization_id': AUTHORIZATION_ID,
             'owner_approval_reference': OWNER_APPROVAL_REFERENCE,
             'issued_at': now.isoformat(), 'expires_at': expires.isoformat(),
             'binding': binding, 'account_proofs': _proof_references(account_proofs)}
    CONTROLLER_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_record(_private_root() / 'authorization.json', grant)
    authorization = RestrictedTrialAuthorization(digest(grant), _ISSUED)
    return attach_restricted_trial(operation, authorization)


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
    if canonical_json_bytes(grant['binding']) != canonical_json_bytes(_binding(adapter, request, profile)):
        raise CandidateError('restricted_trial_binding_changed')
    decision = evaluate_account_trial_prerequisites(adapter, request, profile,
                                                    account_proofs=_load_proofs(grant['account_proofs']))
    if decision['status'] != 'eligible_for_separately_authorized_restricted_trial':
        raise CandidateError('restricted_trial_prerequisites_unavailable')
    if (CONTROLLER_ROOT / 'disposition.json').exists():
        raise CandidateError('restricted_trial_attempt_closed')
    if (CONTROLLER_ROOT / 'reservation.json').exists():
        reservation = _record('reservation.json')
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
    write_record(_private_root() / 'reservation.json', reservation)
    request.inputs.persist(request.source.operation_id, 'restricted-trial-reservation', reservation)


def bind_managed_reservation(inputs, source, intent, root):
    proposal = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'proposal-intent'))
    if proposal is None or 'restricted_trial_authorization' not in proposal['payload']:
        return
    reservation = _record('reservation.json')
    inputs.verify_record(source.operation_id, 'restricted-trial-reservation', reservation)
    if (reservation['proposal_intent_sha256'] != digest(proposal['payload'])
            or reservation['managed_root'] != str(root)
            or intent['operation_id'] != source.operation_id
            or intent['snapshot_id'] != reservation['snapshot_id']):
        raise CandidateError('restricted_trial_managed_reservation_mismatch')
    write_record(_private_root() / 'managed-reservation.json',
                 {'root': str(root), 'intent_sha256': digest(intent), 'unit': intent['unit'],
                  'reservation_sha256': digest(reservation)})


def authorize_managed_release(request):
    reservation, managed = _record('reservation.json'), _record('managed-reservation.json')
    request.inputs.verify_record(request.source.operation_id, 'restricted-trial-reservation', reservation)
    if (managed['reservation_sha256'] != digest(reservation)
            or managed['root'] != reservation['managed_root']):
        raise CandidateError('restricted_trial_managed_link_changed')
    # This records permission to release, not an assertion that exec occurred.
    write_record(_private_root() / 'release-authorized.json', {
        'managed_reservation_sha256': digest(managed), 'at': datetime.now(UTC).isoformat()})


def verify_authorization_link(inputs, source, intent, *, terminal):
    reference = intent.get('restricted_trial_authorization')
    binding = intent.get('runtime_binding', {})
    native = (binding.get('mode') == 'persistent_account_v1'
              and intent['command'][0] == binding.get('pinned_binary'))
    linked = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'restricted-trial-authorization'))
    if reference is None and not native and linked is None:
        return
    authorization = load_restricted_trial_authorization()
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
    if terminal:
        reservation, managed = _record('reservation.json'), _record('managed-reservation.json')
        inputs.verify_record(source.operation_id, 'restricted-trial-reservation', reservation)
        job = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'managed-job-intent'))['payload']
        if (reservation['proposal_intent_sha256'] != digest(intent)
                or managed['reservation_sha256'] != digest(reservation)
                or managed['root'] != job['root'] or managed['intent_sha256'] != job['intent_sha256']
                or _record('release-authorized.json')['managed_reservation_sha256'] != digest(managed)):
            raise CandidateError('restricted_trial_terminal_authorization_changed')


def record_trial_disposition(request, process):
    """Durable observations; an unknown exec is never a refundable reservation."""
    if not (CONTROLLER_ROOT / 'reservation.json').exists():
        return
    reservation = _record('reservation.json')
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
    write_record(_private_root() / 'disposition.json', value)
