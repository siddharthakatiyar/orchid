"""Fixed-scope OpenCode/DeepSeek review adapter for the existing provider gateway."""
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import stat
import time

from contracts import AdapterIdentity, ProviderUsage, validate_worker_output
from execution.process.managed import ManagedJob, digest, read_record, validate_completion, write_record
from providers.base import PreflightResult
from providers.outcome import AdapterArtifact, AdapterStatus, RawAdapterOutcome
from providers.opencode_review_runtime import (
    CANDIDATE, EXECUTION, TASK, native_config, runtime_identity, sandbox_command, verify_qualification,
)
from providers.opencode_review_transport import OneUseGate, account_identity

GRANT_ROOT = Path('/home/siddharthakatiyar/.local/state/orchid/restricted-trials/phase2d4-review-D33-0001')


def parse_review_stream(data, request):
    if len(data) > 1048576:
        raise ValueError('opencode_stream_limit')
    events = [json.loads(line) for line in data.decode('utf-8').splitlines() if line.strip()]
    if not events or any(e.get('type') not in {'step_start', 'step_finish', 'text', 'reasoning'} for e in events):
        raise ValueError('opencode_unexpected_event')
    sessions = {e.get('sessionID') for e in events}
    if len(sessions) != 1 or not isinstance(next(iter(sessions)), str) or not next(iter(sessions)):
        raise ValueError('opencode_session_mismatch')
    starts = [e for e in events if e['type'] == 'step_start']
    finishes = [e for e in events if e['type'] == 'step_finish']
    texts = [e for e in events if e['type'] == 'text']
    if len(starts) != 1 or len(finishes) != 1 or len(texts) != 1:
        raise ValueError('opencode_single_turn_required')
    finish = finishes[0]['part']
    turn = finish.get('messageID')
    if (not isinstance(turn, str) or not turn or finish.get('reason') != 'stop'
            or any(e['part'].get('messageID') != turn for e in events)):
        raise ValueError('opencode_terminal_turn_invalid')
    tokens = finish['tokens']
    if any(type(tokens.get(k)) is not int or tokens[k] < 0 for k in ('input', 'output')):
        raise ValueError('opencode_usage_invalid')
    payload = json.loads(texts[0]['part']['text'])
    output = validate_worker_output(payload, request)
    if (output.role != 'review' or output.input_sha != request.worker.candidate_sha or output.head_sha != request.worker.candidate_sha
            or output.files_changed or output.commit_shas):
        raise ValueError('opencode_review_revision_invalid')
    return output, next(iter(sessions)), turn, ProviderUsage(tokens['input'], tokens['output'], None, True)


def view_identity(path):
    path = Path(path)
    from providers.codex_account_preflight import _directory
    _directory(path)
    if path.is_symlink() or {p.name for p in path.iterdir()} != {'greeting.py', 'test_greeting.py', 'README.md'}:
        raise ValueError('opencode_review_view_scope')
    result = {}
    for p in sorted(path.iterdir()):
        s = p.lstat()
        if p.is_symlink() or not p.is_file() or s.st_size > 65536 or s.st_uid != os.getuid() or s.st_mode & 0o022 or s.st_nlink != 1:
            raise ValueError('opencode_review_view_invalid')
        result[p.name] = {'sha256': sha256(p.read_bytes()).hexdigest(), 'mode': s.st_mode,
                          'device': s.st_dev, 'inode': s.st_ino}
    return result


def issue_review_authorization(binding):
    if (binding['task_id'] != TASK or binding['execution_id'] != EXECUTION
            or binding['candidate_sha'] != CANDIDATE or binding['model'] != 'deepseek-flash'
            or binding['provider'] != 'deepseek_primary' or binding['billing'] != 'api'
            or binding['independence_group'] != 'deepseek_primary_organization'
            or binding['role'] != 'review' or binding['deadline_seconds'] != 150):
        raise ValueError('opencode_review_fixed_scope_required')
    GRANT_ROOT.mkdir(mode=0o700, parents=False)
    write_record(GRANT_ROOT/'authorization.json', {'version': 1, 'scope': GRANT_ROOT.name,
        'binding': binding, 'maximum_invocations': 1, 'maximum_upstream_requests': 1,
        'retries': 0, 'fallbacks': 0, 'implementation_calls': 0})


def issue_continuation_review_authorization(binding, grant_root, owner_authority):
    """A separate prospective one-call capability, never the operator state action."""
    from supervisor.review_continuation import read_operator_authorization
    owner, owner_hash = read_operator_authorization(owner_authority)
    expected = {key: binding[key] for key in ('task_id', 'execution_id', 'candidate_sha',
        'contributor_snapshot_id', 'contributor_group', 'continuation_id')}
    if (any(owner.get(k) != v for k, v in expected.items())
            or owner.get('purpose') != 'native_review_grant' or owner.get('api_billing_approved') is not True
            or owner_hash != binding['owner_authority_sha256']
            or datetime.now(UTC) >= datetime.fromisoformat(owner['expires_at'])
            or Path(grant_root).name != binding['execution_id']
            or binding['execution_id'] != 'review-cont-' + binding['continuation_id'].split(':')[-1]
            or binding['model'] != 'deepseek-flash' or binding['provider'] != 'deepseek_primary'
            or binding['independence_group'] != 'deepseek_primary_organization'
            or binding['contributor_group'] == binding['independence_group']
            or binding['role'] != 'review' or binding['billing'] != 'api' or binding['deadline_seconds'] != 150):
        raise ValueError('opencode_continuation_review_authority_invalid')
    Path(grant_root).mkdir(mode=0o700)
    write_record(Path(grant_root)/'authorization.json', {'version': 1, 'scope': Path(grant_root).name, 'expires_at': owner['expires_at'],
        'simulation': owner.get('simulation', False),
        'binding': binding, 'maximum_invocations': 1, 'maximum_upstream_requests': 1,
        'retries': 0, 'fallbacks': 0, 'implementation_calls': 0})


class OpenCodeReviewAdapter:
    def __init__(self, *, selected_target, root, binding, grant_root=None):
        self.selected_target = selected_target
        self.root = Path(root)
        self.binding = binding
        self.grant_root = Path(grant_root) if grant_root is not None else None

    def identity(self):
        t = self.selected_target
        return AdapterIdentity(t.provider_alias, t.independence_group, 'opencode_cli_v1',
                               frozenset({'cheap'}), {'cheap': t.native_model_id})

    def verify(self, request, *, reserved=False):
        b = self.binding
        t = self.selected_target
        w = request.worker
        task, execution, candidate = ((b['task_id'], b['execution_id'], b['candidate_sha'])
            if self.grant_root is not None else (TASK, EXECUTION, CANDIDATE))
        if self.grant_root is not None and (not b.get('continuation_id')
                or self.grant_root.name != execution
                or execution != 'review-cont-' + b['continuation_id'].split(':')[-1]):
            raise ValueError('opencode_continuation_scope_invalid')
        if (w.task_id != task or w.execution_id != execution or request.invocation_id != execution
                or w.role != 'review' or w.candidate_sha != candidate or w.input_sha != candidate
                or w.branch != b['branch'] or request.provider_name != b['provider']
                or w.maximum_attempts != 1 or w.timeout_seconds > 180
                or 'filesystem.write' in w.permitted_tools
                or t.logical_role.value != 'standard_reviewer' or t.adapter_alias != 'opencode_v1'
                or t.engine_kind.value != 'opencode' or t.provider_family.value != 'deepseek'
                or t.provider_alias != b['provider'] or t.native_model_id != b['model']
                or t.independence_group != b['independence_group'] or t.billing_mode.value != 'api'
                or t.credential_env_refs or str(w.worktree_path) != b['worktree']
                or str(request.output_path) != b['output_path']):
            raise ValueError('opencode_review_request_mismatch')
        grant = read_record((self.grant_root or GRANT_ROOT)/'authorization.json')
        if grant['binding'] != b:
            raise ValueError('opencode_review_grant_mismatch')
        if self.grant_root is not None and (datetime.now(UTC) >= datetime.fromisoformat(grant['expires_at'])
                or any(grant.get(k) != v for k, v in {'maximum_invocations':1, 'maximum_upstream_requests':1,
                    'retries':0, 'fallbacks':0, 'implementation_calls':0}.items())):
            raise ValueError('opencode_review_grant_expired_or_unbounded')
        if not reserved and ((self.grant_root or GRANT_ROOT)/'reservation.json').exists():
            raise ValueError('opencode_review_allowance_consumed')
        if (runtime_identity() != b['runtime'] or view_identity(self.root/'source') != b['view']
                or sha256((self.root/'prompt.txt').read_bytes()).hexdigest() != b['prompt_sha256']
                or verify_qualification(Path(b['qualification_path'])) != b['qualification_sha256']
                or account_identity()[0] != b['account']):
            raise ValueError('opencode_review_prerequisite_changed')

    def preflight(self):
        return PreflightResult('misconfigured', 'opencode_review_bound_request_required')

    def preflight_for_request(self, request):
        try:
            self.verify(request)
            return PreflightResult('ready')
        except (OSError, ValueError, KeyError):
            return PreflightResult('misconfigured', 'opencode_review_prerequisite_invalid')

    def invoke_raw(self, request, cancellation):
        return self.invoke_raw_with_environment(request, cancellation, {})

    def invoke_raw_with_environment(self, request, cancellation, child_environment):
        self.verify(request)
        started = datetime.now(UTC).isoformat()
        if cancellation.cancelled:
            return RawAdapterOutcome(AdapterStatus.CANCELLED, started, started, cancelled=True)
        write_record((self.grant_root or GRANT_ROOT)/'reservation.json', {'binding_sha256': digest(self.binding),
            'invocation_id': request.invocation_id, 'allowance_reusable': False})
        scratch = self.root/'scratch'
        scratch.mkdir(mode=0o700)
        (scratch/'home').mkdir(mode=0o700)
        capability = secrets.token_hex(32)
        write_record(self.root/'native-config.json', native_config(capability))
        identity, key = account_identity()
        if identity != self.binding['account']:
            raise ValueError('opencode_review_account_changed')
        deadline = time.monotonic() + 145
        gate = OneUseGate(self.root, prompt=(self.root/'prompt.txt').read_text(),
                          capability=capability, account=key, deadline=deadline).start()
        job = ManagedJob(self.root/'managed')
        try:
            command = sandbox_command(self.root/'source', scratch, self.root/'native-config.json', gate.socket_path)
            job.start(command, operation_id=request.invocation_id, environment={'PATH':'/usr/bin:/bin'},
                      cwd=self.root, runtime_seconds=150, stop_seconds=2,
                      snapshot_id=self.binding['snapshot_id'], source_manifest_sha256=digest(self.binding['view']),
                      creation_mask='0077', stdin_path=self.root/'prompt.txt',
                      before_release=lambda: self.verify(request, reserved=True))
            while True:
                observed, populated = job.observe()
                if cancellation.cancelled:
                    receipt = job.cancel()
                    break
                if observed['ActiveState'] in ('failed', 'inactive') or (observed['SubState'] == 'exited' and not populated):
                    receipt = job.wait()
                    break
                time.sleep(.05)
        finally:
            gate.close()
            key = None
        result = job.process_result()
        validate_completion(job.root, operation_id=request.invocation_id, receipt_sha256=digest(receipt),
            snapshot_id=self.binding['snapshot_id'], source_manifest_sha256=digest(self.binding['view']), require_success=False)
        self.verify(request, reserved=True)
        status = (AdapterStatus.TIMED_OUT if receipt['outcome'] == 'timed_out' else
                  AdapterStatus.CANCELLED if cancellation.cancelled else
                  AdapterStatus.COMPLETED if result.exit_code == 0 else AdapterStatus.PROCESS_FAILED)
        output = session = turn = None
        usage = ProviderUsage()
        error = None
        if status is AdapterStatus.COMPLETED:
            try:
                if gate.attempts != 1 or gate.denied:
                    raise ValueError('opencode_review_request_count_invalid')
                output, session, turn, usage = parse_review_stream(result.stdout_path.read_bytes(), request)
                request.output_path.parent.mkdir(mode=0o700, exist_ok=True)
                write_record(request.output_path, output.to_dict())
            except (ValueError, KeyError, OSError):
                output = None
                status, error = AdapterStatus.INVALID_OUTPUT, 'opencode_review_output_invalid'
        proof = {'binding_sha256': digest(self.binding), 'managed_receipt_sha256': digest(receipt),
            'snapshot_id': self.binding['snapshot_id'], 'candidate_sha': request.worker.candidate_sha,
            'upstream_attempts': gate.attempts, 'extra_requests_denied': gate.denied,
            'status': status.value, 'native_session_id': session, 'native_turn_id': turn,
            'stdout_sha256': sha256(result.stdout_path.read_bytes()).hexdigest(),
            'stderr_sha256': sha256(result.stderr_path.read_bytes()).hexdigest(),
            'output_sha256': sha256(request.output_path.read_bytes()).hexdigest() if output else None,
            'source_unchanged': True, 'account_unchanged': True, 'socket_removed': not gate.socket_path.exists()}
        write_record(self.root/'completion.json', proof)
        write_record((self.grant_root or GRANT_ROOT)/'disposition.json', {'consumed': True, 'allowance_reusable': False,
            'upstream_attempts': gate.attempts, 'status': status.value, 'completion_sha256': digest(proof)})
        return RawAdapterOutcome(status, result.started_at, result.finished_at, exit_code=result.exit_code,
            timed_out=status is AdapterStatus.TIMED_OUT, cancelled=status is AdapterStatus.CANCELLED,
            stdout_artifact=AdapterArtifact(result.stdout_path), stderr_artifact=AdapterArtifact(result.stderr_path),
            structured_output_artifact=AdapterArtifact(request.output_path) if output else None,
            native_session_id=session, native_turn_id=turn, native_usage=usage, safe_error_code=error)
