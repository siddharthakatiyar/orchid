"""Prospectively claimed offline worker handoffs; never provider generation."""
import json
from providers.codex_launch import CURRENT_OFFLINE_QUALIFICATION
from pathlib import Path
import tempfile
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import os

import pytest

from execution.candidate_completion import CandidateCompletionBridge, HandoffInterrupted
from execution.candidate import CandidateError
from config import canonical_json_bytes
from contracts import CancellationToken
from execution.candidate_contained import QualifiedFixtureRunner
from execution.candidate_demo import prepare_candidate_fixture
from execution.candidate_proposal import run_candidate_proposal
from supervisor.supervisor import TruthSliceSupervisor
from tests.providers.test_candidate_proposal import prepared, CHECKS

QUALIFICATION = CURRENT_OFFLINE_QUALIFICATION.resolve()
EXECUTION = 'exec-TS-0001-1'


@pytest.fixture
def tmp_path():
    return Path(tempfile.mkdtemp(prefix='.orchid-handoff-regression-', dir=Path(os.environ.get("ORCHID_NATIVE_TEST_ROOT", str(Path.home())))))


def assigned(tmp_path, monkeypatch, *, minimum_commits=1):
    supervisors = []
    def claim(inputs):
        supervisor = TruthSliceSupervisor(inputs.store, inputs.git.repository,
            inputs.authority / 'supervisor', implementation_plan={})
        supervisor.worktrees.worktree_root = tmp_path / 'assigned'
        supervisor._accept(inputs.task)
        supervisor._dispatch_implementation(inputs.task, inputs.store.get_task(inputs.task['task_id']))
        supervisors.append(supervisor)
    fixture = prepare_candidate_fixture(tmp_path / 'run', operation_id=EXECUTION,
        mount_scaffolds=True, before_source=claim, minimum_commits=minimum_commits)
    evidence = json.loads(QUALIFICATION.read_text())
    operation = prepared(tmp_path, monkeypatch, managed=True, timeout=180, fixture=fixture,
        native_binary=Path(evidence['launch_binding']['codex_binary_path']),
        fixture_identity=True, execution_id=EXECUTION, mount_scaffolds=True)
    supervisor = supervisors[0]
    supervisor.configured_execution = operation.service
    bridge = CandidateCompletionBridge(fixture[0], supervisor)
    bridge.bind(fixture[1], operation.request.snapshot)
    checks = QualifiedFixtureRunner(fixture[0], qualification_path=QUALIFICATION,
        binary=Path(evidence['launch_binding']['codex_binary_path']),
        launcher=Path(evidence['launch_binding']['codex_launcher_path']))
    return operation, bridge, checks


def produced(tmp_path, monkeypatch):
    operation, bridge, checks = assigned(tmp_path, monkeypatch)
    result = run_candidate_proposal(operation, checks=CHECKS, check_runner=checks)
    assert result['status'] == 'candidate_produced', result
    assert result['candidate_accepted'], result
    return operation, bridge, result


@pytest.mark.linux_only
def test_prospective_worker_completion(tmp_path, monkeypatch):
    operation, bridge, candidate = produced(tmp_path, monkeypatch)
    inputs = operation.request.inputs
    native_path = candidate['outcome'].native_path
    native_bytes = native_path.read_bytes()
    assignment = bridge._load(EXECUTION, 'assignment')
    report_path = Path(assignment['worktree_record']['path']) / '.orchid/worker-output.json'
    for stage in ('intent', 'ref', 'report', 'completion'):
        with pytest.raises(HandoffInterrupted):
            bridge.complete(EXECUTION, interrupt_after=stage)
        assert len(inputs.store.list_executions('TS-0001')) == (1 if stage == 'completion' else 0)
        assert bridge.finalizer._current_ref(assignment['branch']) == (
            operation.request.source.base_sha if stage == 'intent' else candidate['receipt'].commit_id)
        assert report_path.exists() == (stage in {'report', 'completion'})
        if stage == 'ref':
            stopped = CancellationToken()
            stopped.cancel()
            with pytest.raises(CandidateError, match='not_owned'):
                bridge.complete(EXECUTION, cancellation=stopped)
            original_published = bridge._published
            rolled_back = []
            def rollback_before_observation(a, receipt, intent):
                inputs.git.run('update-ref', '--no-deref', a['branch'], a['base_sha'], receipt.commit_id)
                rolled_back.append(True)
                original_published(a, receipt, intent)
            with monkeypatch.context() as patch:
                patch.setattr(bridge, '_published', rollback_before_observation)
                try:
                    with pytest.raises(CandidateError, match='assigned_ref_conflict'):
                        bridge.complete(EXECUTION)
                    assert rolled_back == [True]
                    assert inputs.store.list_executions('TS-0001') == []
                finally:
                    if rolled_back:
                        inputs.git.run('update-ref', '--no-deref', assignment['branch'],
                                       candidate['receipt'].commit_id, assignment['base_sha'])
            report_path.write_text('{}')
            try:
                with pytest.raises(CandidateError):
                    bridge.complete(EXECUTION)
                assert inputs.store.list_executions('TS-0001') == []
            finally:
                report_path.unlink()
        if stage == 'report':
            from state.store import ClaimUnavailableError
            original_record = inputs.store.record_execution
            def stop_at_ingestion(*args, **kwargs):
                inputs.store.set_control_mode('STOPPED')
                return original_record(*args, **kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(inputs.store, 'record_execution', stop_at_ingestion)
                try:
                    with pytest.raises(ClaimUnavailableError):
                        bridge.complete(EXECUTION)
                    assert inputs.store.list_executions('TS-0001') == []
                finally:
                    inputs.store.set_control_mode('RUNNING')
    result = bridge.verify_completion(EXECUTION)
    assert result['status'] == 'succeeded'
    assert result['observed_head_sha'] == candidate['receipt'].commit_id
    assert result['provider'] == 'fixture_generator'
    assert result['provider_org'] == 'fixture_generator_group'
    assert result['model'] == 'deterministic-greeting-fixture'
    assert result['usage']['input_tokens'] == 20
    report = json.loads(Path(result['worker_report']['path']).read_text())
    assert report['tests_claimed'] == []
    assert report['commit_shas'] == [candidate['receipt'].commit_id]
    assert native_path.read_bytes() == native_bytes
    commit = inputs.git.read_object(candidate['receipt'].commit_id, 'commit', limit=65536)
    assert f'Orchid-Execution: {EXECUTION}\n'.encode() in commit
    external = Path(bridge._load(EXECUTION, 'handoff-intent')['external_report_path'])
    assert external.read_bytes() == report_path.read_bytes()
    assert inputs.git.text('rev-parse', 'refs/heads/main') == operation.request.source.base_sha
    assert inputs.store.get_task('TS-0001')['state'] == 'RUNNING'
    assert len(inputs.store.get_task('TS-0001')['attempts']) == 1
    assert len(inputs.store.list_executions('TS-0001')) == 1
    assert inputs.store.list_reviews('TS-0001') == []
    assert not (Path(operation.request.source.directory) / '.orchid').exists()
    assert bridge.complete(EXECUTION) == result
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _: bridge.complete(EXECUTION), range(2))) == [result, result]
    assert len(inputs.store.list_executions('TS-0001')) == 1
    original = report_path.read_bytes()
    report_path.write_bytes(original + b' ')
    with pytest.raises(CandidateError):
        bridge.verify_completion(EXECUTION)
    report_path.write_bytes(original)
    # Byte-identical replacement is still a substituted compatibility artifact.
    replacement = report_path.with_suffix('.replacement')
    replacement.write_bytes(original)
    os.replace(replacement, report_path)
    with pytest.raises(CandidateError):
        bridge.verify_completion(EXECUTION)


@pytest.fixture(scope='module')
def pending_candidate():
    root = Path(tempfile.mkdtemp(prefix='.orchid-handoff-negatives-', dir=Path(os.environ.get("ORCHID_NATIVE_TEST_ROOT", str(Path.home())))))
    with pytest.MonkeyPatch.context() as patch:
        yield produced(root, patch)


@contextmanager
def changed_record(inputs, stage, change):
    """Adversarial test: even a consistently rehashed foreign record is rejected."""
    key = inputs._artifact_id(EXECUTION, stage)
    row = inputs.store.get_artifact(key)
    path = Path(row['path'])
    original = path.read_bytes()
    payload = deepcopy(row['payload'])
    change(payload)
    data = canonical_json_bytes(payload)
    def update(value, digest):
        inputs.store._write(lambda conn: conn.execute(
            'UPDATE supervisor_artifacts SET payload_json=?, sha256=? WHERE id=?',
            (json.dumps(value, sort_keys=True, separators=(',', ':')), digest, key)))
    path.write_bytes(data)
    update(payload, sha256(data).hexdigest())
    try:
        yield
    finally:
        path.write_bytes(original)
        update(row['payload'], row['sha256'])


@pytest.mark.linux_only
@pytest.mark.parametrize('stage', ['assignment', 'native-runtime-binding', 'managed-job-completion',
    'source-layout', 'source-projection', 'capture', 'admission', 'intent', 'objects', 'receipt', 'object-verification',
    'test-disposition', 'contained-result-independent-acceptance', 'proposal-transport'])
def test_missing_evidence_cannot_complete(pending_candidate, stage):
    operation, bridge, _ = pending_candidate
    inputs = operation.request.inputs
    row = inputs.store.get_artifact(inputs._artifact_id(EXECUTION, stage))
    path = Path(row['path'])
    backup = path.with_suffix('.missing')
    path.rename(backup)
    try:
        with pytest.raises((CandidateError, OSError, ValueError)):
            bridge.complete(EXECUTION)
        assert inputs.store.list_executions('TS-0001') == []
        if stage != 'assignment':
            assert bridge.finalizer._current_ref(bridge._load(EXECUTION, 'assignment')['branch']) == operation.request.source.base_sha
    finally:
        backup.rename(path)


@pytest.mark.parametrize('stage,key,value', [
    ('assignment', 'execution_id', 'foreign-execution'),
    ('assignment', 'task_id', 'OTHER-0001'),
    ('assignment', 'snapshot_id', 'cfgsnap-v1-' + '0' * 64),
    ('assignment', 'base_sha', '0' * 40),
    ('assignment', 'source_sha256', '0' * 64),
    ('receipt', 'task_id', 'OTHER-0001'),
    ('receipt', 'commit_id', '0' * 40),
    ('intent', 'message', 'Wrong subject\n\nOrchid-Execution: foreign\n'),
    ('admission', 'accepted', False),
    ('test-disposition', 'candidate_sha', '0' * 40),
    ('proposal-transport', 'native_session_id', 'foreign-session'),
])
@pytest.mark.linux_only
def test_foreign_rehashed_evidence_is_not_authority(pending_candidate, stage, key, value):
    operation, bridge, _ = pending_candidate
    inputs = operation.request.inputs
    with changed_record(inputs, stage, lambda record: record.update({key: value})):
        with pytest.raises((CandidateError, OSError, ValueError)):
            bridge.complete(EXECUTION)
    assert inputs.store.list_executions('TS-0001') == []


@pytest.mark.linux_only
@pytest.mark.parametrize('mode', ['simulated', 'failed', 'wrong-check'])
def test_real_acceptance_cannot_be_replaced(pending_candidate, mode):
    operation, bridge, _ = pending_candidate
    def change(record):
        observation = record['observations'][1]
        if mode == 'simulated': observation['mode'] = 'simulated'
        elif mode == 'failed': observation.update(status='failed', exit_code=1)
        else: observation['check_sha256'] = '0' * 64
    with changed_record(operation.request.inputs, 'test-disposition', change):
        with pytest.raises(CandidateError):
            bridge.complete(EXECUTION)


@pytest.mark.linux_only
@pytest.mark.parametrize('kind', ['symbolic', 'conflict', 'physical'])
def test_assigned_ref_conflicts_preserve_main(pending_candidate, kind):
    operation, bridge, _ = pending_candidate
    inputs = operation.request.inputs
    assignment = bridge._load(EXECUTION, 'assignment')
    ref = inputs.git.git_dir / assignment['branch']
    original = ref.read_bytes()
    if kind == 'symbolic': ref.write_text('ref: refs/heads/main\n')
    elif kind == 'conflict': ref.write_text('0' * 40 + '\n')
    else:
        ref.unlink()
        ref.symlink_to(inputs.git.git_dir / 'refs/heads/main')
    try:
        with pytest.raises((CandidateError, ValueError)):
            bridge.complete(EXECUTION)
        assert inputs.git.text('rev-parse', 'refs/heads/main') == operation.request.source.base_sha
        assert inputs.store.list_executions('TS-0001') == []
    finally:
        ref.unlink()
        ref.write_bytes(original)


@pytest.mark.linux_only
@pytest.mark.parametrize('kind', ['token', 'stop_all'])
def test_cancellation_prevents_completion(pending_candidate, kind):
    operation, bridge, _ = pending_candidate
    inputs = operation.request.inputs
    token = CancellationToken()
    if kind == 'token': token.cancel()
    else: inputs.store.set_control_mode('STOPPED')
    try:
        with pytest.raises(CandidateError, match='not_owned'):
            bridge.complete(EXECUTION, cancellation=token)
        assert inputs.store.list_executions('TS-0001') == []
    finally:
        if kind == 'stop_all': inputs.store.set_control_mode('RUNNING')


@pytest.mark.linux_only
def test_report_directory_substitution(pending_candidate):
    operation, bridge, _ = pending_candidate
    assignment = bridge._load(EXECUTION, 'assignment')
    directory = Path(assignment['worktree_record']['path']) / '.orchid'
    backup = directory.with_name('held-report-dir')
    directory.rename(backup)
    directory.symlink_to(backup)
    try:
        with pytest.raises(ValueError):
            bridge.complete(EXECUTION)
    finally:
        directory.unlink()
        backup.rename(directory)


@pytest.mark.linux_only
@pytest.mark.parametrize('name', ['untracked.py', '.orchid/extra.json', '.orchid/worker-output.json'])
def test_extra_or_premature_outputs_remain_nonaccepted(pending_candidate, name):
    operation, bridge, _ = pending_candidate
    assignment = bridge._load(EXECUTION, 'assignment')
    path = Path(assignment['worktree_record']['path']) / name
    path.write_text('{}')
    try:
        with pytest.raises(CandidateError):
            bridge.complete(EXECUTION)
        assert operation.request.inputs.store.list_executions('TS-0001') == []
        assert bridge.finalizer._current_ref(assignment['branch']) == operation.request.source.base_sha
    finally:
        path.unlink()


@pytest.mark.linux_only
def test_assignment_cannot_be_backdated(pending_candidate):
    operation, bridge, _ = pending_candidate
    with pytest.raises(CandidateError, match='too_late'):
        bridge.bind(operation.request.source, operation.request.snapshot)


@pytest.mark.linux_only
def test_minimum_commit_count_is_not_reinterpreted(tmp_path, monkeypatch):
    with pytest.raises(CandidateError, match='commit_count_unsupported'):
        assigned(tmp_path, monkeypatch, minimum_commits=2)
