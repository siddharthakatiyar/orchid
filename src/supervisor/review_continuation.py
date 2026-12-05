"""Trusted operator review-only continuation; no provider dispatch or grant issuance.

The owner supplies an immutable private authorization file to the control plane.
Neither task content nor WorkerOutput can call this operation. The existing action
journal holds its identity; the state store atomically applies its guarded edge.
"""
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import threading

from config import resolve_execution_target, RouteExhaustedDecision
from execution.candidate import CandidateError, read_trusted_file
from execution.candidate_completion import _exclusive

MODE = 'review_only/v1'


def read_operator_authorization(path):
    path = Path(path)
    info = path.lstat()
    if (not path.is_absolute() or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
        raise CandidateError('review_continuation_private_operator_authority_required')
    raw = read_trusted_file(path, 16384)
    record = json.loads(raw)
    if (record.get('mode') != MODE or not re.fullmatch(r'[a-f0-9]{32}', record.get('authorization_id', ''))
            or not isinstance(record.get('reason'), str) or not record['reason'].strip()
            or record.get('reviewer_group') != 'deepseek_primary_organization'
            or record.get('provider') != 'deepseek_primary' or record.get('model') != 'deepseek-flash'
            or record.get('maximum_review_calls') != 1 or record.get('implementation_calls') != 0
            or record.get('retries') != 0):
        raise CandidateError('review_continuation_operator_scope_invalid')
    return record, sha256(raw).hexdigest()


def verify_live_source(inputs, op):
    """Require live original source authority, including native layout inodes."""
    source = inputs.load_source(op)
    capture = inputs.load_capture(source)
    inventory = inputs.source_inventory(source)
    if inventory[0] != capture.files or inventory[1] != capture.directories:
        raise CandidateError('review_continuation_live_source_changed')
    from execution.candidate_layout import load as load_layout
    from execution.candidate_test_completion import load_stage
    assignment = load_stage(inputs, op, 'assignment')
    if assignment['mode'] == 'restricted_native':
        # Native source layouts carry the prospectively recorded root/scaffold
        # inodes; source_inventory validates them, not a reconstructed byte copy.
        load_layout(inputs, source, required=True)


def inspect_candidate(supervisor, task, candidate):
    """Read-only reopening of original inode-bound acceptance, never repair it."""
    store = supervisor.store
    durable = store.get_task(task['task_id'])
    if durable['state'] != 'BLOCKED' or store.get_integration_result(task['task_id']) is not None:
        raise CandidateError('review_continuation_requires_unintegrated_blocked_task')
    executions = store.list_executions(task['task_id'])
    implementations = [e for e in executions if e['role'] in {'implement', 'revise'}]
    reviews = [e for e in executions if e['role'] == 'review']
    if (len(implementations) != 1 or implementations[0]['role'] != 'implement'
            or implementations[0]['status'] != 'succeeded' or implementations[0]['output_sha'] != candidate
            or not reviews or reviews[-1]['status'] not in {'invalid_output', 'failed', 'provider_failed', 'timed_out', 'cancelled', 'process_failed'}
            or reviews[-1]['input_sha'] != candidate):
        raise CandidateError('review_continuation_prior_execution_ineligible')
    if supervisor.offline_candidate is None or supervisor.configured_execution is None:
        raise CandidateError('review_continuation_candidate_authority_required')
    inputs, op, normalized = supervisor.offline_candidate.verify(task, inspect_blocked=True)
    if normalized['observed_head_sha'] != candidate:
        raise CandidateError('review_continuation_candidate_changed')
    verify_live_source(inputs, op)
    implementation = implementations[0]
    contributor = supervisor.configured_execution.contributor_from_execution(implementation)
    failed = reviews[-1]
    supervisor.configured_execution.contributor_from_execution(failed)
    artifact = store.get_artifact('execution-result-' + failed['external_id'])
    if artifact is None or artifact['sha256'] != failed['metadata']['execution_result_sha256']:
        raise CandidateError('review_continuation_failed_result_missing')
    result = supervisor._read_json_hashed(Path(artifact['path']), artifact['sha256'])
    if (result['status'] != failed['status'] or result['invocation_id'] != failed['external_id']
            or result['task_id'] != task['task_id'] or result['input_sha'] != candidate):
        raise CandidateError('review_continuation_failed_result_changed')
    binding_artifact = store.get_artifact('native-review-binding-' + failed['external_id'])
    if binding_artifact is not None:
        from execution.process.managed import digest, read_record, validate_completion
        binding = supervisor._read_json_hashed(Path(binding_artifact['path']), binding_artifact['sha256'])
        native = Path(binding_artifact['path']).parent/'managed'
        # A partially started manager is not safe to overlap, even with a fresh
        # operator authorization. No completion means no continuation admission.
        if native.exists():
            receipt = read_record(native/'completion.json')
            validate_completion(native, operation_id=failed['external_id'], receipt_sha256=digest(receipt),
                snapshot_id=binding['snapshot_id'], source_manifest_sha256=digest(binding['view']), require_success=False)

    # The existing completion bridge has reopened Git objects, original source,
    # admission, finalization, contained independent tests, WorkerOutput and native
    # retirement. Require ordinary supervisor acceptance as well.
    artifact = store.get_artifact('verification-' + op)
    if artifact is None:
        raise CandidateError('review_continuation_verification_missing')
    verification = supervisor._read_json_hashed(Path(artifact['path']), artifact['sha256'])
    if verification['candidate_sha'] != candidate or not verification['passed']:
        raise CandidateError('review_continuation_verification_failed')
    return durable, implementation, reviews[-1], contributor, artifact


def select_reviewer(supervisor, task, execution, contributor):
    service = supervisor.configured_execution
    request = service.routing_request(execution_id=execution, project_id=task['project_id'],
        lifecycle_role='review', risk=task['risk'], contributors=(contributor,))
    target = resolve_execution_target(service.resolved.config, request, service.availability, service.adapter_capabilities)
    if (isinstance(target, RouteExhaustedDecision) or target.provider_alias != 'deepseek_primary'
            or target.independence_group != 'deepseek_primary_organization'
            or str(target.independence_group).strip().casefold() == str(contributor.independence_group).strip().casefold()
            or target.native_model_id != 'deepseek-flash' or target.provider_family.value != 'deepseek'
            or target.adapter_alias != 'opencode_v1' or target.billing_mode.value != 'api'
            or target.credential_env_refs):
        raise CandidateError('review_continuation_independent_selection_required')
    return target


def authorize_review_continuation(supervisor, task, *, authorization_path, interrupt_after=None):
    """Operator-only entry point. Idempotent commands never dispatch a provider."""
    record, authority_hash = read_operator_authorization(authorization_path)
    task_id = task['task_id']
    if record.get('purpose') != 'operator_review_continuation':
        raise CandidateError('review_continuation_operator_purpose_required')
    if record.get('task_id') != task_id:
        raise CandidateError('review_continuation_wrong_task')
    key = 'review-continuation:' + record['authorization_id']
    execution = 'review-cont-' + record['authorization_id']
    with _exclusive(supervisor.store, supervisor):
        prior_thread = getattr(supervisor, '_owned_thread', None)
        supervisor._owned_thread = threading.get_ident()
        try:
            actions = supervisor.store.list_actions(task_id)
            prior = next((a for a in actions if a['idempotency_key'] == key), None)
            if prior is not None:
                if prior['details']['operator_authority_sha256'] != authority_hash:
                    raise CandidateError('review_continuation_authority_changed')
                if prior['status'] == 'applied':
                    return prior
            if datetime.now(UTC) >= datetime.fromisoformat(record['expires_at']):
                raise CandidateError('review_continuation_authority_expired')
            if supervisor.store.get_control_mode()['mode'] != 'RUNNING':
                raise CandidateError('review_continuation_control_not_running')
            durable, implementation, failed, contributor, verification = inspect_candidate(
                supervisor, task, record['candidate_sha'])
            if (durable['version'] != record['expected_version']
                    or failed['id'] != record['failed_review_id']
                    or contributor.snapshot_id != record['contributor_snapshot_id']
                    or contributor.independence_group != record['contributor_group']):
                raise CandidateError('review_continuation_stale_binding')
            latest = supervisor.store.review_continuation(task_id)
            if latest is not None and latest['idempotency_key'] != key:
                if latest['status'] != 'applied' or failed['external_id'] != latest['details']['review_execution_id']:
                    raise CandidateError('review_continuation_already_pending')
            select_reviewer(supervisor, task, execution, contributor)
            details = dict(record, implementation_id=implementation['id'], review_execution_id=execution,
                operator_authority_sha256=authority_hash, operator_authority_path=str(Path(authorization_path)),
                verification_sha256=verification['sha256'])
            if interrupt_after == 'before_authorization':
                raise RuntimeError('injected before_authorization')
            action = supervisor.store.plan_action(action_id=key, idempotency_key=key, task_id=task_id,
                kind='UNBLOCK_TASK', from_state='BLOCKED', to_state='REVIEW', reason_code=record['reason'],
                candidate_sha=record['candidate_sha'], details=details, actor='operator',
                evidence=[supervisor._artifact_evidence(verification, 'test_result'),
                          supervisor._commit_evidence('candidate', record['candidate_sha'])])
            if action['details'] != details:
                raise CandidateError('review_continuation_intent_changed')
            if interrupt_after == 'authorization':
                raise RuntimeError('injected authorization')
            supervisor.store.transition_task(task_id, 'REVIEW', evidence=action['evidence'],
                actor='operator', reason=record['reason'], review_continuation_key=key)
            if interrupt_after == 'transition':
                raise RuntimeError('injected transition')
            return supervisor.store.review_continuation(task_id)
        finally:
            supervisor._owned_thread = prior_thread


def enforce_review_only(supervisor, task, *, role=None, execution=None, candidate=None):
    action = supervisor.store.review_continuation(task['task_id'])
    if action is None:
        return None
    if role in {'implement', 'revise'}:
        raise CandidateError('review_continuation_writer_forbidden')
    if action['status'] != 'applied':
        raise CandidateError('review_continuation_not_applied')
    if role == 'review' and (execution != action['details']['review_execution_id'] or candidate != action['candidate_sha']):
        raise CandidateError('review_continuation_dispatch_binding_changed')
    return action


def fresh_review_composition(composition):
    """Keep configured routes and writer registrations; replace only stale review binding.

    Each immutable prepared invocation captures its own existing gateway composition.
    The previous adapter/authority remains attached to its previous invocation.
    """
    from dataclasses import replace
    from providers.registry import ProviderRegistry
    from providers.gateway import ProviderGateway
    registry = ProviderRegistry()
    for name in composition.registry.names():
        if name != 'deepseek_primary':
            registry.register(name, composition.registry.get(name))
    return replace(composition, registry=registry, gateway=ProviderGateway(registry))
