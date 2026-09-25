"""Retained Phase 2C1 proof: simulated generator, real Git/checks/completion.

Accepts fresh generated-runtime policy/transport proofs. No provider generation,
real account access, review dispatch or integration is performed.
"""
from pathlib import Path
import argparse
import json

from execution.candidate import CandidateInputs
from execution.candidate_completion import CandidateCompletionBridge, HandoffInterrupted
from execution.candidate_demo import prepare_candidate_fixture
from execution.process.managed import write_record
from git.candidate import CandidateGit
from providers.codex_account_status import observe_account_status
from providers.codex_status_wrapper import NATIVE_BINARY
from supervisor.supervisor import TruthSliceSupervisor
from tests.providers.test_candidate_proposal import prepared
from tools.probe_account_proposal import run as account_proposal

EXECUTION = 'exec-TS-0001-1'


def reopen(root):
    """Fresh-process verification from retained paths, without preparing an invocation."""
    from datetime import UTC, datetime
    from config import (AdapterCapabilityView, build_ready_availability_view,
                        load_configuration, build_resolved_control_plane_config)
    from execution.environment import ExplicitEnvironmentCredentialSource
    from providers import build_mock_composition
    from state import StateStore
    from supervisor.configured_execution import ConfiguredExecutionService
    authority = root / 'candidate/authority'
    store = StateStore(authority / 'state.sqlite')
    task = store.get_task('TS-0001')['contract']
    inputs = CandidateInputs(task=task, store=store,
        git=CandidateGit(Path(task['repo_path']), authority), authority=authority)
    loaded = load_configuration(authority / 'proposal-smoke.yaml', environment={}, runtime_override_path=None)
    resolved = build_resolved_control_plane_config(loaded, reload_generation=0)
    capabilities = AdapterCapabilityView(frozenset({'codex_cli_v1'}))
    service = ConfiguredExecutionService(resolved=resolved,
        availability=build_ready_availability_view(resolved.config, capabilities), adapter_capabilities=capabilities,
        composition=build_mock_composition(resolved, adapter_factories={}, mock_plans={}), store=store,
        clock=lambda: datetime.now(UTC), invocation_id_generator=lambda _: EXECUTION,
        credential_source=ExplicitEnvironmentCredentialSource(), process_environment={})
    supervisor = TruthSliceSupervisor(store, inputs.git.repository, authority / 'supervisor',
                                      configured_execution=service)
    bridge = CandidateCompletionBridge(inputs, supervisor)
    normalized = bridge.verify_completion(EXECUTION)
    assignment = bridge._load(EXECUTION, 'assignment')
    artifact = store.get_artifact(f'execution-result-{EXECUTION}')
    packet = json.loads((authority / 'supervisor/TS-0001' / EXECUTION / 'context.json').read_text())
    recovered = supervisor._recover_configured_result(task,
        attempt_id=assignment['attempt_id'], execution_id=EXECUTION, role='implement',
        attempt=assignment['attempt'], branch=assignment['worktree_record']['branch'],
        worktree=Path(assignment['worktree_record']['path']), input_sha=assignment['base_sha'],
        candidate_sha=None, packet=packet, output_path=Path(normalized['worker_report']['path']),
        artifact=artifact)
    assert recovered.normalized == normalized
    assert recovered.worker_output.head_sha == normalized['observed_head_sha']
    assert len(store.list_executions('TS-0001')) == 1
    return normalized


def run(root, transport, layout, retirement):
    from providers.codex_launch import qualified_offline_native, REVIEWED_OFFLINE_CANDIDATE
    native, _ = qualified_offline_native()
    root.mkdir(mode=0o700)
    generated = root / 'generated'
    home = generated / 'home'
    account = home / '.codex'
    (account / 'tmp/arg0').mkdir(mode=0o700, parents=True)
    generated.chmod(0o700)
    home.chmod(0o700)
    account.chmod(0o700)
    (account / 'tmp').chmod(0o700)
    (account / 'auth.json').write_text('{"generated_fake_auth":true}')
    status = generated / 'status'
    observed = observe_account_status(authority=status, home=home, codex_home=account,
                                      operation_id='completion-fixture-status', native_selection=REVIEWED_OFFLINE_CANDIDATE.value)
    assert observed['status'] == 'local_account_label_observed'
    assigned = []
    def claim(inputs):
        supervisor = TruthSliceSupervisor(inputs.store, inputs.git.repository,
            inputs.authority / 'supervisor', implementation_plan={})
        supervisor.worktrees.worktree_root = root / 'assigned'
        supervisor._accept(inputs.task)
        supervisor._dispatch_implementation(inputs.task, inputs.store.get_task('TS-0001'))
        assigned.append(supervisor)
    fixture = prepare_candidate_fixture(root / 'candidate', operation_id=EXECUTION,
                                        mount_scaffolds=True, before_source=claim)
    inputs, source = fixture
    operation = prepared(root, None, qualify=False, timeout=180, managed=True,
        native_binary=native, account_runtime=(home, account, status),
        mount_scaffolds=True, runtime_retirement_evidence=retirement,
        fixture=fixture, fixture_identity=True, execution_id=EXECUTION)
    supervisor = assigned[0]
    supervisor.configured_execution = operation.service
    bridge = CandidateCompletionBridge(inputs, supervisor)
    assignment = bridge.bind(source, operation.request.snapshot)
    operation, candidate = account_proposal(root, transport, generated,
        layout_proof=layout, retirement_proof=retirement, prepared_operation=operation)
    assert candidate['candidate_accepted']
    recovery = []
    for stage in ('intent', 'ref', 'report', 'completion'):
        try:
            bridge.complete(EXECUTION, interrupt_after=stage)
        except HandoffInterrupted as error:
            recovery.append({'stage': stage, 'interruption': str(error),
                'executions': len(inputs.store.list_executions('TS-0001')),
                'assigned_sha': bridge.finalizer._current_ref(assignment['branch'])})
        else:
            raise AssertionError('expected interruption was not reached')
    # Fresh boundary object and reopened Git/source authority, with no fake
    # executable or proposal outcome object passed to completion validation.
    reopened = CandidateInputs(task=inputs.task, store=inputs.store,
        git=CandidateGit(inputs.git.repository, inputs.authority), authority=inputs.authority)
    fresh = CandidateCompletionBridge(reopened, supervisor)
    normalized = fresh.verify_completion(EXECUTION)
    assert fresh.complete(EXECUTION) == normalized
    task = inputs.store.get_task('TS-0001')
    summary = {'version': 1, 'model_calls': 0, 'api_calls': 0,
        'generator_session_usage': 'deterministic_fixture_simulations',
        'native_edits_runtime_checks_git_completion': 'real',
        'source_sha256': source.sha256, 'snapshot_id': operation.request.snapshot.snapshot_id,
        'assignment': assignment, 'candidate_sha': candidate['receipt'].commit_id,
        'candidate_ref': candidate['receipt'].candidate_ref,
        'assigned_before': source.base_sha, 'assigned_after': fresh.finalizer._current_ref(assignment['branch']),
        'main_sha': inputs.git.text('rev-parse', 'refs/heads/main'),
        'primary_head': inputs.git.text('rev-parse', 'HEAD'),
        'worker_report': normalized['worker_report'], 'normalized_result': normalized,
        'task_state': task['state'], 'attempt_count': len(task['attempts']),
        'execution_count': len(inputs.store.list_executions('TS-0001')),
        'review_count': len(inputs.store.list_reviews('TS-0001')),
        'integration_result': inputs.store.get_integration_result('TS-0001'),
        'recovery': recovery, 'independent_reopening': 'passed'}
    assert summary['task_state'] == 'RUNNING' and summary['execution_count'] == 1
    assert summary['review_count'] == 0 and summary['integration_result'] is None
    assert summary['main_sha'] == summary['primary_head'] == source.base_sha
    write_record(root / 'worker-completion-proof.json', summary)
    print(json.dumps(summary))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'transport', 'layout', 'retirement'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    run(args.root, args.transport, args.layout, args.retirement)
