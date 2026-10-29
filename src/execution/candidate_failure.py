"""Prospective terminal rejection recovery; never candidate acceptance or redispatch."""
from pathlib import Path

from config import canonical_json_bytes
from config.snapshot import sha256_hex
from contracts import AuditMetadata, NormalizedOutcome, ProviderExecutionResult, ProviderUsage
from execution.candidate import CandidateError, read_trusted_file
from execution.candidate_completion import CandidateCompletionBridge
from execution.candidate_test_completion import load_stage
from execution.process.managed import read_record, validate_completion
from providers.codex_cli import CodexJsonlParser
from providers.proposal import _verify_proposal_link
from supervisor.configured_execution import selected_target_from_snapshot


def verify_failure(inputs, operation, kind):
    if kind not in ('terminal_blocked_proposal', 'candidate_admission_rejected'):
        raise CandidateError('candidate_terminal_failure_kind_invalid')
    source = inputs.load_source(operation)
    blocked = kind == 'terminal_blocked_proposal'
    snapshot = _verify_proposal_link(inputs, source, blocked_failure=blocked)
    result = load_stage(inputs, operation, 'proposal-result')
    raw = load_stage(inputs, operation, 'proposal-transport')
    process = result['process_result']
    if (raw['adapter_status'] != 'completed' or raw['exit_code'] != 0
            or raw['started_at'] != process['started_at'] or raw['completed_at'] != process['finished_at']
            or process['exit_code'] != 0):
        raise CandidateError('candidate_terminal_transport_incomplete')
    parser = CodexJsonlParser(max_line_bytes=inputs.limits.manifest_bytes,
                             max_total_bytes=inputs.limits.manifest_bytes)
    for key,name in (('stdout_artifact','stdout_path'),('stderr_artifact','stderr_path')):
        artifact = raw[key]
        data = read_trusted_file(Path(artifact['path']), inputs.limits.manifest_bytes)
        if (artifact['path'] != process[name] or sha256_hex(data) != artifact['sha256']
                or len(data) != artifact['byte_count']):
            raise CandidateError('candidate_terminal_stream_changed')
        if key == 'stdout_artifact': parser.feed(data)
    parsed = parser.finalize()
    if (parsed.invalid_output_code or parsed.native_session_id != raw['native_session_id']
            or parsed.native_turn_id != raw['native_turn_id'] or parsed.usage != ProviderUsage(**raw['native_usage'])
            or [e.event_type for e in parsed.events if e.event_type in {'turn.completed','turn.failed'}] != ['turn.completed']):
        raise CandidateError('candidate_terminal_native_incomplete')
    intent = load_stage(inputs, operation, 'proposal-intent')
    if not intent.get('managed_required'):
        raise CandidateError('candidate_terminal_managed_required')
    job = load_stage(inputs, operation, 'managed-job-intent')
    completion = load_stage(inputs, operation, 'managed-job-completion')
    root = Path(job['root'])
    if inputs.authority not in root.parents:
        raise CandidateError('candidate_terminal_job_outside_authority')
    receipt = validate_completion(root, operation_id=operation, receipt_sha256=completion['receipt_sha256'],
        snapshot_id=snapshot, source_manifest_sha256=source.sha256)
    journal = read_record(Path(process['metadata_path']))
    if (receipt['intent_sha256'] != job['intent_sha256'] or receipt['identity']['pid'] != process['pid']
            or journal.get('managed_job_receipt_sha256') != completion['receipt_sha256']
            or journal['command_sha256'] != intent['command_sha256']):
        raise CandidateError('candidate_terminal_process_changed')
    if blocked:
        rejection = load_stage(inputs, operation, 'proposal-rejection')
        if rejection != {'status':'completed','reason':'proposal_not_proposed',
                         'snapshot_id':snapshot,'source_sha256':source.sha256}:
            raise CandidateError('candidate_terminal_rejection_changed')
    else:
        capture = inputs.load_capture(source)
        admission = inputs.admit(source, capture)
        if admission.accepted:
            raise CandidateError('candidate_terminal_admission_not_rejected')
    return {'version':1,'kind':kind,'snapshot_id':snapshot,'source_sha256':source.sha256,
        'result_sha256':sha256_hex(canonical_json_bytes(result)),
        'transport_sha256':sha256_hex(canonical_json_bytes(raw)),
        'receipt_sha256':completion['receipt_sha256']}


def retain_failure(inputs, operation, kind):
    inputs.persist(operation, 'terminal-failure', verify_failure(inputs, operation, kind))


def recover_failure(inputs, supervisor, operation):
    # No marker means historical records and genuinely uncertain invocations
    # keep their existing treatment. No native call is made during recovery.
    if inputs.store.get_artifact(inputs._artifact_id(operation, 'terminal-failure')) is None:
        return None
    retained = load_stage(inputs, operation, 'terminal-failure')
    if retained != verify_failure(inputs, operation, retained['kind']):
        raise CandidateError('candidate_terminal_failure_changed')
    bridge = CandidateCompletionBridge(inputs, supervisor)
    source = inputs.load_source(operation)
    assignment,snapshot = bridge._assignment(source, None)
    intent = load_stage(inputs, operation, 'proposal-intent')
    if intent.get('assignment_sha256') != sha256_hex(canonical_json_bytes(assignment)):
        raise CandidateError('candidate_terminal_assignment_changed')
    target = selected_target_from_snapshot(snapshot)
    raw = load_stage(inputs, operation, 'proposal-transport')
    result = ProviderExecutionResult(NormalizedOutcome.FAILED,
        AuditMetadata(invocation_id=snapshot.invocation_id, execution_id=operation,
            provider=target.provider_alias, provider_org=target.independence_group,
            model=target.native_model_id, model_class=bridge._request(source, assignment, snapshot).model_class,
            adapter_version='candidate-terminal-recovery/v1', started_at=raw['started_at'], finished_at=raw['completed_at']),
        failure_reason='worker_blocked' if retained['kind']=='terminal_blocked_proposal' else 'worker_failed',
        exit_code=raw['exit_code'], stdout_path=Path(raw['stdout_artifact']['path']),
        stderr_path=Path(raw['stderr_artifact']['path']), usage=ProviderUsage(**raw['native_usage']))
    _,artifact = supervisor._persist_configured_result(inputs.task, attempt_id=assignment['attempt_id'],
        request=bridge._request(source, assignment, snapshot), result=result, output=None,
        snapshot=snapshot, snapshot_artifact=inputs.store.get_artifact(snapshot.snapshot_id), target=target,
        candidate_completion={'terminal_failure_artifact_id':inputs._artifact_id(operation,'terminal-failure'),
                              'terminal_failure_sha256':sha256_hex(canonical_json_bytes(retained))})
    return artifact
