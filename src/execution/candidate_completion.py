"""Offline, prospective candidate handoff at the trusted completion boundary.

Ordering is recoverable, not atomic across Git, files, and SQLite. The explicit offline
supervisor route and standalone C1 bridge share this boundary. Assignment precedes generation;
reopening uses original evidence and never invokes an adapter or creates a commit.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import stat

from config import canonical_json_bytes, load_persisted_execution_snapshot
from config.snapshot import sha256_hex
from contracts import CancellationToken, ProviderUsage, WorkerInput, WorkerOutput, validate_worker_output
from execution.candidate import AdmissionDecision, CandidateError, CandidateFile, _identity as file_identity, _inventory, read_trusted_file
from execution.candidate_checks import CandidateTestView, CheckObservation, PythonCheck, python_check_command
from execution.candidate_finalize import CandidateFinalizer, FinalizationReceipt
from execution.candidate_test_completion import load_stage, verify_contained_completion
from execution.process.managed import write_record
from git.candidate import real_directory
from providers.outcome import (AdapterArtifact, AdapterStatus, OutcomeClassificationContext,
                               RawAdapterOutcome, classify_adapter_outcome)
from providers.proposal import validate_proposal, verify_proposal_link
from supervisor.configured_execution import ConfiguredExecutionService, selected_target_from_snapshot


class HandoffInterrupted(RuntimeError):
    """Test interruption; only the original handoff may resume."""


def _identity(path):
    info = path.lstat()
    return [info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IFMT(info.st_mode)]


@contextmanager
def _exclusive(store, supervisor=None):
    # Same ownership boundary as TruthSliceSupervisor.run: the lifecycle driver
    # cannot concurrently dispatch while this explicit completion is in progress.
    import threading
    if (supervisor is not None and supervisor.store is store
            and getattr(supervisor, '_owned_thread', None) == threading.get_ident()):
        yield
        return
    path = store.database_path.resolve().with_name(store.database_path.name + '.supervisor.lock')
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_nlink != 1:
            raise CandidateError('handoff_lock_unsafe')
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def assignment_owner(inputs, assignment, cancellation=None):
    """Recheck the existing claim and global stop authority before mutations."""
    task = inputs.store.get_task(inputs.task['task_id'])
    attempts = task['attempts']
    if (cancellation is not None and cancellation.cancelled
            or inputs.store.get_control_mode()['mode'] != 'RUNNING'
            or task['state'] != 'RUNNING' or task['claimed_by'] != assignment['execution_id']
            or not attempts or attempts[-1]['id'] != assignment['attempt_id']
            or attempts[-1]['worker_id'] != assignment['execution_id']
            or attempts[-1]['status'] != 'RUNNING'):
        raise CandidateError('handoff_assignment_not_owned')
    if inputs.store.get_worktree(assignment['execution_id']) != assignment['worktree_record']:
        raise CandidateError('handoff_worktree_record_changed')
    return task


class CandidateCompletionBridge:
    """One implementation assignment, one exact candidate, one ordinary result.

    Local fixtures and explicitly authorized native snapshots share exact handoff.
    The bridge neither grants live authority nor treats the finalizer as a contributor.
    Assigned worktrees must be outside the protected primary checkout and source.
    """

    def __init__(self, inputs, supervisor):
        self.inputs, self.supervisor = inputs, supervisor
        self.finalizer = CandidateFinalizer(inputs)
        if supervisor.store is not inputs.store or supervisor.repo_path != inputs.git.repository:
            raise CandidateError('handoff_supervisor_identity_mismatch')

    def _load(self, operation, stage):
        return load_stage(self.inputs, operation, stage)

    def _metadata(self, worktree, branch):
        real_directory(worktree)
        data = read_trusted_file(worktree / '.git', 4096)
        if not data.startswith(b'gitdir: ') or not data.endswith(b'\n'):
            raise CandidateError('handoff_worktree_git_identity_invalid')
        metadata = Path(data[8:-1].decode())
        real_directory(metadata)
        if metadata.parent != self.inputs.git.git_dir / 'worktrees':
            raise CandidateError('handoff_worktree_git_identity_invalid')
        if (read_trusted_file(metadata / 'gitdir', 4096) != (str(worktree / '.git') + '\n').encode()
                or read_trusted_file(metadata / 'commondir', 4096) != b'../..\n'
                or read_trusted_file(metadata / 'HEAD', 4096) != f'ref: {branch}\n'.encode()):
            raise CandidateError('handoff_worktree_git_identity_invalid')
        return metadata

    def bind(self, source, snapshot, *, authorization=None):
        """Bind an actual claim, selected snapshot and report destination before edits."""
        inputs = self.inputs
        with _exclusive(inputs.store, self.supervisor):
            if inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'proposal-intent')):
                raise CandidateError('handoff_assignment_too_late')
            inputs.verify_source(source)
            if inputs.source_inventory(source)[0] != source.files:
                raise CandidateError('handoff_source_edited_before_assignment')
            snapshot = load_persisted_execution_snapshot(inputs.store, snapshot.snapshot_id)
            mode = 'offline_fixture'
            reference = None
            if snapshot.selection['provider_family'] != 'local_mock':
                from providers.proposal import ProposalRequest
                from providers.codex_trial_authorization import verify_request_authorization, authorization_reference
                verify_request_authorization(ProposalRequest(inputs, source, snapshot, authorization=authorization))
                reference = authorization_reference(authorization)
                mode = 'restricted_native'
            task = inputs.store.get_task(source.task_id)
            if (snapshot.execution_id != source.operation_id or snapshot.invocation_id != source.operation_id
                    or snapshot.lifecycle_role != 'implement' or snapshot.project_id != source.project_id
                    or inputs.store.get_artifact(snapshot.snapshot_id)['task_id'] != source.task_id
                    or not task['attempts']):
                raise CandidateError('handoff_prospective_fixture_assignment_required')
            record = inputs.store.get_worktree(snapshot.execution_id)
            branch = f'refs/heads/task/{source.task_id}/{snapshot.execution_id}'
            if (record is None or record['branch'] != branch.removeprefix('refs/heads/')
                    or record['task_id'] != source.task_id or record['role'] != 'implement'
                    or record['base_sha'] != source.base_sha):
                raise CandidateError('handoff_assignment_mismatch')
            worktree = Path(record['path'])
            for protected in (inputs.git.repository, inputs.authority, Path(source.directory)):
                if worktree == protected or worktree in protected.parents or protected in worktree.parents:
                    raise CandidateError('handoff_authority_domains_overlap')
            metadata = self._metadata(worktree, branch)
            if self.finalizer._current_ref(branch) != source.base_sha:
                raise CandidateError('handoff_assigned_ref_conflict')
            if _inventory(worktree, inputs.limits, inputs.git.object_format, trusted_checkout=True)[0] != source.base_entries:
                raise CandidateError('handoff_initial_checkout_changed')
            base_tree = inputs.git.read_object(source.base_sha, 'commit', limit=inputs.limits.manifest_bytes).split(b'\n')[0][5:].decode()
            if inputs.git.text_with_index(metadata / 'index', 'write-tree') != base_tree:
                raise CandidateError('handoff_initial_index_changed')
            assignment_owner(inputs, {'execution_id': snapshot.execution_id,
                'attempt_id': task['attempts'][-1]['id'], 'worktree_record': record})
            message = self.finalizer._message(snapshot.execution_id)
            if inputs.task['required_report']['relative_path'] != '.orchid/worker-output.json':
                raise CandidateError('handoff_report_destination_unsupported')
            report_dir = worktree / '.orchid'
            if os.path.lexists(report_dir):
                raise CandidateError('handoff_premature_report')
            # Bind this controller-owned directory before report publication. No
            # source ignore policy changes and no report enters candidate capture.
            report_dir.mkdir(mode=0o700)
            descriptor = os.open(worktree, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            assignment = dict(version='candidate-assignment/v1', mode=mode,
                operation_id=source.operation_id, execution_id=snapshot.execution_id,
                task_id=source.task_id, repository=source.repository, source_sha256=source.sha256,
                task_sha256=source.task_sha256, snapshot_id=snapshot.snapshot_id,
                attempt_id=task['attempts'][-1]['id'], attempt=task['attempts'][-1]['attempt_number'],
                base_sha=source.base_sha, branch=branch, expected_old_sha=source.base_sha,
                message=message, worktree_record=record,
                worktree_identity=_identity(worktree), git_metadata=str(metadata),
                git_metadata_identity=_identity(metadata), report_directory_identity=_identity(report_dir),
                index_sha256=sha256_hex(read_trusted_file(metadata / 'index', inputs.limits.manifest_bytes)))
            if reference is not None:
                assignment['restricted_trial_authorization'] = reference
            assignment_owner(inputs, assignment)
            inputs.persist(source.operation_id, 'assignment', assignment)
            return assignment

    def _assignment(self, source, cancellation, *, completed=False, inspect_blocked=False):
        a = self._load(source.operation_id, 'assignment')
        snapshot = load_persisted_execution_snapshot(self.inputs.store, a['snapshot_id'])
        expected_mode = 'offline_fixture' if snapshot.selection['provider_family'] == 'local_mock' else 'restricted_native'
        if expected_mode == 'restricted_native':
            reference = self._load(source.operation_id, 'restricted-trial-authorization')
            if a.get('restricted_trial_authorization') != reference:
                raise CandidateError('handoff_authorization_changed')
        if (a['version'] != 'candidate-assignment/v1' or a['mode'] != expected_mode
                or a['source_sha256'] != source.sha256 or a['task_sha256'] != source.task_sha256
                or a['repository'] != source.repository or a['base_sha'] != source.base_sha
                or a['expected_old_sha'] != source.base_sha or a['task_id'] != source.task_id
                or a['execution_id'] != source.operation_id or snapshot.execution_id != source.operation_id
                or snapshot.invocation_id != source.operation_id or snapshot.project_id != source.project_id
                or snapshot.lifecycle_role != 'implement'
                or a['branch'] != f'refs/heads/task/{source.task_id}/{source.operation_id}'
                or a['message'] != self.finalizer._message(source.operation_id)):
            raise CandidateError('handoff_assignment_identity_changed')
        if completed:
            task = self.inputs.store.get_task(source.task_id)
            if (task['state'] not in ({'RUNNING', 'SELF_TEST', 'REVIEW', 'INTEGRATION', 'DONE'} | ({'BLOCKED'} if inspect_blocked else set()))
                    or not task['attempts'] or task['attempts'][-1]['id'] != a['attempt_id']
                    or self.inputs.store.get_worktree(a['execution_id']) != a['worktree_record']):
                raise CandidateError('handoff_completed_assignment_changed')
        else:
            assignment_owner(self.inputs, a, cancellation)
        worktree = Path(a['worktree_record']['path'])
        metadata = self._metadata(worktree, a['branch'])
        report_dir = real_directory(worktree / '.orchid')
        if (str(metadata) != a['git_metadata'] or _identity(metadata) != a['git_metadata_identity']
                or _identity(worktree) != a['worktree_identity']
                or _identity(report_dir) != a['report_directory_identity']
                or stat.S_IMODE(report_dir.lstat().st_mode) != 0o700):
            raise CandidateError('handoff_destination_substituted')
        return a, snapshot

    def _evidence(self, source, assignment, snapshot, transition=None):
        inputs, op = self.inputs, source.operation_id
        if verify_proposal_link(inputs, source) != snapshot.snapshot_id:
            raise CandidateError('handoff_proposal_snapshot_mismatch')
        intent = self._load(op, 'proposal-intent')
        if intent.get('assignment_sha256') != sha256_hex(canonical_json_bytes(assignment)):
            raise CandidateError('handoff_assignment_not_prospective')
        if assignment['mode'] == 'restricted_native' and (
                intent.get('restricted_trial_authorization') != assignment['restricted_trial_authorization']
                or intent.get('runtime_binding', {}).get('mode') != 'persistent_account_v1'
                or intent['command'][0] != intent['runtime_binding'].get('pinned_binary')):
            raise CandidateError('handoff_native_authority_required')
        if not intent.get('managed_required'):
            raise CandidateError('handoff_managed_completion_required')
        # Capture reopening verifies successful process, transport, managed job,
        # runtime retirement (where applicable), layout and sealed admission.
        capture = inputs.load_capture(source)
        admission_record = dict(self._load(op, 'admission'))
        for key in ('changed_paths', 'violations'):
            admission_record[key] = tuple(admission_record[key])
        admission = AdmissionDecision(**admission_record)
        receipt = FinalizationReceipt(**self._load(op, 'receipt'))
        self._load(op, 'object-verification')
        verification = self.finalizer.verify(source, capture, admission, receipt,
                                             handoff_intent_sha256=transition)
        if self._load(op, 'intent')['message'] != assignment['message']:
            raise CandidateError('handoff_commit_message_mismatch')
        raw_view = dict(self._load(op, 'test-view'))
        raw_view['files'] = tuple(CandidateFile(**item) for item in raw_view['files'])
        for key in ('read_scope', 'omissions'):
            raw_view[key] = tuple(raw_view[key])
        view = CandidateTestView(**raw_view)
        disposition = self._load(op, 'test-disposition')
        checks = tuple(PythonCheck(**item) for item in disposition['checks'])
        observations = tuple(CheckObservation(**item) for item in disposition['observations'])
        if (view.candidate_sha != receipt.commit_id or view.source_sha256 != source.sha256
                or view.repository != source.repository or view.operation_id != op
                or disposition['candidate_sha'] != receipt.commit_id or disposition['view_sha256'] != view.sha256
                or not checks or not any(c.independently_authored for c in checks)
                or len(checks) != len(observations) or len(checks) != len(inputs.task['required_tests'])
                or any(o.mode != 'contained' or not o.verification_eligible for o in observations)
                or any(t['test_id'] != c.check_id or tuple(t['command']) != python_check_command(c)
                       or t['timeout_seconds'] != 10 for t, c in zip(inputs.task['required_tests'], checks))
                or any(not verify_contained_completion(inputs, view, c, o) for c, o in zip(checks, observations))):
            raise CandidateError('handoff_real_acceptance_required')
        native = self._load(op, 'proposal-result')['native']
        proposal = validate_proposal(read_trusted_file(Path(native['path']), 65536), source)
        raw = dict(self._load(op, 'proposal-transport'))
        for key in ('stdout_artifact', 'stderr_artifact', 'structured_output_artifact', 'diagnostic_artifact'):
            if raw[key] is not None:
                raw[key] = AdapterArtifact(**raw[key])
        raw['native_usage'] = ProviderUsage(**raw['native_usage'])
        transport = RawAdapterOutcome(**raw)
        process = self._load(op, 'proposal-result')['process_result']
        if (transport.adapter_status != AdapterStatus.COMPLETED or transport.exit_code != 0
                or transport.started_at != process['started_at'] or transport.completed_at != process['finished_at']):
            raise CandidateError('handoff_transport_mismatch')
        # Reparse the retained native stream rather than manufacturing session/usage.
        from providers.codex_cli import CodexJsonlParser
        parser = CodexJsonlParser(max_line_bytes=inputs.limits.manifest_bytes,
                                 max_total_bytes=inputs.limits.manifest_bytes)
        for artifact, name in ((transport.stdout_artifact, 'stdout_path'), (transport.stderr_artifact, 'stderr_path')):
            if artifact is None or str(artifact.path) != process[name]:
                raise CandidateError('handoff_transport_stream_mismatch')
            data = read_trusted_file(artifact.path, inputs.limits.manifest_bytes)
            if sha256_hex(data) != artifact.sha256 or len(data) != artifact.byte_count:
                raise CandidateError('handoff_transport_stream_changed')
            if name == 'stdout_path':
                parser.feed(data)
        parsed = parser.finalize()
        if (parsed.invalid_output_code or parsed.native_session_id != transport.native_session_id
                or parsed.native_turn_id != transport.native_turn_id or parsed.usage != transport.native_usage
                or [e.event_type for e in parsed.events if e.event_type in {'turn.completed', 'turn.failed'}] != ['turn.completed']):
            raise CandidateError('handoff_native_transport_changed')
        output = WorkerOutput(execution_id=assignment['execution_id'], task_id=source.task_id,
            role='implement', status='completed', input_sha=source.base_sha, head_sha=receipt.commit_id,
            commit_shas=(receipt.commit_id,), files_changed=verification.changed_paths,
            summary=('Native proposal summary (simulated generator): ' if assignment['mode'] == 'offline_fixture'
                     else 'Restricted native proposal summary: ') + proposal.summary)
        # Native free-form commands remain in the proposal. They cannot be
        # truthfully turned into frozen {test_id, argv, claimed_exit_code} entries.
        # Orchid's real tests are bound separately, never copied to tests_claimed.
        return receipt, output, transport

    def _retain_report(self, operation, output, intent):
        """Retain precisely the compatibility report bytes, including its newline."""
        path = Path(intent['external_report_path'])
        path.parent.mkdir(mode=0o700, exist_ok=True)
        real_directory(path.parent)
        expected = canonical_json_bytes(output.to_dict()) + b'\n'
        if os.path.lexists(path):
            if read_trusted_file(path, self.inputs.limits.manifest_bytes) != expected:
                raise CandidateError('handoff_external_report_changed')
        else:
            write_record(path, output.to_dict())
        return self.inputs.store.record_artifact(artifact_id=intent['report_artifact_id'],
            task_id=output.task_id, kind='candidate_worker_report', stage='offline_candidate',
            path=str(path), sha256=sha256_hex(expected), git_sha=output.head_sha,
            payload={'handoff_intent_sha256': sha256_hex(canonical_json_bytes(intent))})

    def _request(self, source, assignment, snapshot):
        context = self.inputs.store.get_artifact(f"context-{assignment['execution_id']}")
        if context is None or context['task_id'] != source.task_id:
            raise CandidateError('handoff_assigned_context_missing')
        expected = self.supervisor.artifact_root / source.task_id / assignment['execution_id'] / 'context.json'
        if context['path'] != str(expected):
            raise CandidateError('handoff_assigned_context_changed')
        content = read_trusted_file(expected, self.inputs.limits.manifest_bytes)
        if sha256_hex(content) != context['sha256']:
            raise CandidateError('handoff_assigned_context_changed')
        worker = WorkerInput(execution_id=assignment['execution_id'], task=self.inputs.task,
            repository_path=self.inputs.git.repository, worktree_path=Path(assignment['worktree_record']['path']),
            context_packet=json.loads(content), permitted_tools=(), timeout_seconds=snapshot.selection['timeout_seconds'],
            maximum_attempts=1, role='implement', attempt=assignment['attempt'], input_sha=source.base_sha,
            branch=assignment['worktree_record']['branch'])
        return ConfiguredExecutionService.provider_request_from_snapshot(snapshot, worker)

    def _published(self, assignment, receipt, intent):
        if self.finalizer._current_ref(assignment['branch']) != receipt.commit_id:
            raise CandidateError('handoff_assigned_ref_conflict')
        original = self._load(receipt.operation_id, 'intent')
        self.finalizer._protected_matches(receipt.operation_id, receipt.candidate_ref,
            original['protected_sha256'], sha256_hex(canonical_json_bytes(intent)))

    def verify_completion(self, operation_id, *, inspect_blocked=False):
        """Independently reopen a completed chain; missing effects are not repaired."""
        inputs = self.inputs
        with _exclusive(inputs.store, self.supervisor):
            source = inputs.load_source(operation_id)
            assignment, snapshot = self._assignment(source, None, completed=True, inspect_blocked=inspect_blocked)
            self.finalizer.inspect_blocked = inspect_blocked
            intent = self._load(operation_id, 'handoff-intent')
            intent_hash = sha256_hex(canonical_json_bytes(intent))
            completed = self._load(operation_id, 'handoff-receipt')
            if completed['intent_sha256'] != intent_hash or self._load(operation_id, 'handoff-publication') != intent:
                raise CandidateError('handoff_completion_receipt_changed')
            receipt, output, raw = self._evidence(source, assignment, snapshot, intent_hash)
            if (self.finalizer._current_ref(assignment['branch']) != receipt.commit_id
                    or completed['candidate_sha'] != receipt.commit_id):
                raise CandidateError('handoff_assigned_ref_conflict')
            report = canonical_json_bytes(output.to_dict()) + b'\n'
            path = Path(assignment['worktree_record']['path']) / '.orchid/worker-output.json'
            if (intent['report_path'] != str(path) or read_trusted_file(path, inputs.limits.manifest_bytes) != report
                    or intent['report_sha256'] != sha256_hex(report)
                    or self._load(operation_id, 'worker-report-publication') != {
                        'path': str(path), 'sha256': sha256_hex(report), 'identity': _identity(path),
                        'directory_identity': assignment['report_directory_identity']}):
                raise CandidateError('handoff_report_changed')
            external = inputs.store.get_artifact(intent['report_artifact_id'])
            expected_external = inputs.authority / 'worker-reports' / f'{operation_id}.json'
            if (external is None or external['path'] != str(expected_external)
                    or intent['external_report_path'] != str(expected_external)
                    or external['sha256'] != sha256_hex(report)
                    or external['git_sha'] != receipt.commit_id or external['task_id'] != source.task_id
                    or read_trusted_file(expected_external, inputs.limits.manifest_bytes) != report
                    or external['payload'] != {'handoff_intent_sha256': intent_hash}):
                raise CandidateError('handoff_external_report_changed')
            self._checkout(assignment, receipt, report=report)
            artifact = inputs.store.get_artifact(completed['result_artifact_id'])
            expected_path = self.supervisor.artifact_root / source.task_id / assignment['execution_id'] / f'{snapshot.invocation_id}-execution-result.json'
            if (artifact is None or artifact['id'] != f'execution-result-{snapshot.invocation_id}'
                    or artifact['path'] != str(expected_path) or artifact['sha256'] != completed['result_sha256']
                    or sha256_hex(read_trusted_file(expected_path, inputs.limits.manifest_bytes)) != artifact['sha256']):
                raise CandidateError('handoff_result_artifact_changed')
            normalized = json.loads(read_trusted_file(expected_path, inputs.limits.manifest_bytes))
            rows = [row for row in inputs.store.list_executions(source.task_id) if row['external_id'] == snapshot.invocation_id]
            target = selected_target_from_snapshot(snapshot)
            if (len(rows) != 1 or any(rows[0][key] != value for key, value in {
                    'task_attempt_id': assignment['attempt_id'], 'role': 'implement', 'status': 'succeeded',
                    'input_sha': source.base_sha, 'output_sha': receipt.commit_id,
                    'provider': target.provider_alias, 'provider_org': target.independence_group,
                    'model': target.native_model_id}.items())
                    or rows[0]['metadata']['execution_result_sha256'] != artifact['sha256']):
                raise CandidateError('handoff_ingested_result_changed')
            self.supervisor.configured_execution.contributor_from_execution(rows[0])
            request = self._request(source, assignment, snapshot)
            validated = validate_worker_output(json.loads(report), request)
            result = replace(classify_adapter_outcome(raw, target, OutcomeClassificationContext(request, 'codex_cli_v1')),
                             worker_output=validated)
            expected = self.supervisor._normalized_payload(inputs.task, request, result, validated,
                provider=target.provider_alias, provider_org=target.independence_group,
                model=target.native_model_id, adapter_version=f'configured:{target.adapter_alias}')
            provenance = self._load(operation_id, 'worker-provenance')
            expected['candidate_completion'] = {
                'provenance_artifact_id': inputs._artifact_id(operation_id, 'worker-provenance'),
                'provenance_sha256': sha256_hex(canonical_json_bytes(provenance))}
            if normalized != expected:
                raise CandidateError('handoff_normalized_result_changed')
            return normalized

    def _checkout(self, assignment, receipt, *, publish=False, report=None):
        inputs = self.inputs
        worktree = Path(assignment['worktree_record']['path'])
        observed, directories, _, identities = _inventory(worktree, inputs.limits, inputs.git.object_format, trusted_checkout=True)
        files = {f.path: f for f in observed}
        base = {f.path: f for f in inputs.base_files()}
        target = {f.path: f for f in inputs.revision_files(receipt.commit_id)}
        report_name = '.orchid/worker-output.json'
        if report is not None and report_name in files:
            data = read_trusted_file(worktree / report_name, inputs.limits.manifest_bytes)
            if data != report or stat.S_IMODE((worktree / report_name).lstat().st_mode) != 0o600:
                raise CandidateError('handoff_report_changed')
            del files[report_name]
        if set(files) != set(base) or set(target) != set(base):
            raise CandidateError('handoff_checkout_inventory_changed')
        allowed_dirs = {'.orchid'}
        for name in base:
            allowed_dirs.update(str(p) for p in Path(name).parents if str(p) != '.')
        if set(directories) != allowed_dirs:
            raise CandidateError('handoff_checkout_directories_changed')
        for name, actual in files.items():
            if actual != target[name] and (not publish or actual != base[name]):
                raise CandidateError('handoff_checkout_content_changed')
        metadata = Path(assignment['git_metadata'])
        index = metadata / 'index'
        # Isolated plumbing verifies the actual linked-worktree index. Never
        # checkout/reset: no filters/hooks or candidate code can execute here.
        index_tree = inputs.git.text_with_index(index, 'write-tree')
        base_tree = inputs.git.read_object(assignment['base_sha'], 'commit', limit=inputs.limits.manifest_bytes).split(b'\n')[0][5:].decode()
        if index_tree not in ({base_tree, receipt.tree_id} if publish else {receipt.tree_id}):
            raise CandidateError('handoff_checkout_index_changed')
        if publish:
            for name, actual in files.items():
                if actual != target[name]:
                    path = worktree / name
                    real_directory(path.parent)
                    content = inputs.git.read_object(target[name].object_id, 'blob', limit=inputs.limits.max_file_bytes)
                    # The source is trusted sealed bytes; existing worktree files
                    # must still be ordinary, singly linked base/candidate files.
                    fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
                    with os.fdopen(fd, 'wb') as stream:
                        if (os.fstat(stream.fileno()).st_nlink != 1
                                or file_identity(os.fstat(stream.fileno())) != identities[name]):
                            raise CandidateError('handoff_checkout_file_aliased')
                        stream.write(content)
                        stream.truncate()
                        stream.flush()
                        os.fsync(stream.fileno())
            inputs.git.run('read-tree', receipt.tree_id, extra_environment={'GIT_INDEX_FILE': str(index)})
            self._checkout(assignment, receipt, report=report)

    def complete(self, operation_id, *, cancellation=None, interrupt_after=None):
        """Reopen, publish exact ref, publish exact report, ingest, then return."""
        if interrupt_after not in {None, 'intent', 'ref', 'report', 'completion'}:
            raise CandidateError('handoff_interruption_invalid')
        inputs = self.inputs
        token = cancellation or CancellationToken()
        with _exclusive(inputs.store, self.supervisor):
            source = inputs.load_source(operation_id)
            assignment, snapshot = self._assignment(source, token)
            existing = inputs.store.get_artifact(inputs._artifact_id(operation_id, 'handoff-intent'))
            transition = sha256_hex(canonical_json_bytes(self._load(operation_id, 'handoff-intent'))) if existing else None
            receipt, output, raw = self._evidence(source, assignment, snapshot, transition)
            report = canonical_json_bytes(output.to_dict()) + b'\n'
            request = self._request(source, assignment, snapshot)
            intent = dict(version='candidate-handoff-intent/v1', assignment_sha256=sha256_hex(canonical_json_bytes(assignment)),
                task_id=source.task_id, execution_id=request.worker.execution_id, snapshot_id=snapshot.snapshot_id,
                source_sha256=source.sha256, candidate_sha=receipt.commit_id, candidate_ref=receipt.candidate_ref,
                branch=assignment['branch'], expected_old_sha=source.base_sha,
                report_path=str(request.output_path), report_sha256=sha256_hex(report),
                external_report_path=str(inputs.authority / 'worker-reports' / f'{operation_id}.json'),
                report_artifact_id=inputs._artifact_id(operation_id, 'worker-report'))
            if existing is None and os.path.lexists(request.output_path):
                raise CandidateError('handoff_premature_report')
            inputs.persist(operation_id, 'handoff-intent', intent)
            self._retain_report(operation_id, output, intent)
            if interrupt_after == 'intent':
                raise HandoffInterrupted('before_assigned_ref_publication')
            self._assignment(source, token)
            current = self.finalizer._current_ref(assignment['branch'])
            if current == source.base_sha:
                self._checkout(assignment, receipt, publish=True)
                self._assignment(source, token)
                if self.finalizer._current_ref(assignment['branch']) != source.base_sha:
                    raise CandidateError('handoff_assigned_ref_conflict')
                result = inputs.git.run('update-ref', '--no-deref', assignment['branch'], receipt.commit_id, source.base_sha, check=False)
                if result.returncode:
                    raise CandidateError('handoff_assigned_ref_conflict')
            elif current != receipt.commit_id:
                raise CandidateError('handoff_assigned_ref_conflict')
            inputs.persist(operation_id, 'handoff-publication', intent)
            # Exact ref transition is independently checked while all protected
            # checkout/ref facts retain their original finalization bindings.
            self._evidence(source, assignment, snapshot, sha256_hex(canonical_json_bytes(intent)))
            self._published(assignment, receipt, intent)
            if interrupt_after == 'ref':
                raise HandoffInterrupted('after_ref_before_report')
            self._assignment(source, token)
            self._checkout(assignment, receipt, report=report)
            if os.path.lexists(request.output_path):
                if read_trusted_file(request.output_path, inputs.limits.manifest_bytes) != report:
                    raise CandidateError('handoff_report_changed')
            else:
                write_record(request.output_path, output.to_dict())
            inputs.persist(operation_id, 'worker-report-publication', {
                'path': str(request.output_path), 'sha256': sha256_hex(report),
                'identity': _identity(request.output_path),
                'directory_identity': assignment['report_directory_identity']})
            self._checkout(assignment, receipt, report=report)
            validated = validate_worker_output(json.loads(read_trusted_file(request.output_path, inputs.limits.manifest_bytes)), request)
            if validated.to_dict() != output.to_dict():
                raise CandidateError('handoff_worker_validation_mismatch')
            if interrupt_after == 'report':
                raise HandoffInterrupted('after_report_before_ingestion')
            self._assignment(source, token)
            self._published(assignment, receipt, intent)
            target = selected_target_from_snapshot(snapshot)
            result = classify_adapter_outcome(raw, target, OutcomeClassificationContext(request, 'codex_cli_v1'))
            if not result.succeeded:
                raise CandidateError('handoff_transport_not_successful')
            result = replace(result, worker_output=validated)
            provenance = dict(version='candidate-worker-provenance/v1',
                generator_snapshot_id=snapshot.snapshot_id, native_proposal=self._load(operation_id, 'proposal-result')['native'],
                transport_sha256=sha256_hex(canonical_json_bytes(self._load(operation_id, 'proposal-transport'))),
                commit_origin='orchid_trusted_finalizer', report_origin='trusted_execution_completion',
                check_disposition_sha256=sha256_hex(canonical_json_bytes(self._load(operation_id, 'test-disposition'))),
                generation_session_usage=('simulated_fixture' if assignment['mode'] == 'offline_fixture'
                                          else 'restricted_native_transport'), handoff_intent_sha256=sha256_hex(canonical_json_bytes(intent)))
            inputs.persist(operation_id, 'worker-provenance', provenance)
            normalized, artifact = self.supervisor._persist_configured_result(inputs.task,
                attempt_id=assignment['attempt_id'], request=request, result=result, output=validated,
                snapshot=snapshot, snapshot_artifact=inputs.store.get_artifact(snapshot.snapshot_id), target=target,
                candidate_completion={'provenance_artifact_id': inputs._artifact_id(operation_id, 'worker-provenance'),
                                      'provenance_sha256': sha256_hex(canonical_json_bytes(provenance))})
            # Existing ingestion is idempotent by invocation; independently reject
            # a foreign/changed row instead of equating its presence with success.
            rows = [row for row in inputs.store.list_executions(source.task_id)
                    if row['external_id'] == snapshot.invocation_id]
            if (len(rows) != 1 or any(rows[0][key] != value for key, value in {
                    'task_attempt_id': assignment['attempt_id'], 'role': 'implement', 'status': 'succeeded',
                    'input_sha': source.base_sha, 'output_sha': receipt.commit_id,
                    'provider': target.provider_alias, 'provider_org': target.independence_group,
                    'model': target.native_model_id}.items())
                    or rows[0]['metadata']['execution_result_sha256'] != artifact['sha256']
                    or sha256_hex(read_trusted_file(Path(artifact['path']), inputs.limits.manifest_bytes)) != artifact['sha256']):
                raise CandidateError('handoff_ingested_result_changed')
            inputs.persist(operation_id, 'handoff-receipt', dict(intent_sha256=sha256_hex(canonical_json_bytes(intent)),
                result_artifact_id=artifact['id'], result_sha256=artifact['sha256'], candidate_sha=receipt.commit_id))
            if interrupt_after == 'completion':
                raise HandoffInterrupted('after_completion_before_return')
            return normalized
