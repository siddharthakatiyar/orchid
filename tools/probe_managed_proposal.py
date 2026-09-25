"""Complete deterministic proposal fixture with genuine managed/candidate boundaries.

This tool constructs fixture-only evidence for an exact generated Python executable.
It never invokes a model. Native qualification inputs are prior non-model probes.
"""
import argparse
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from providers.codex_launch import CURRENT_OFFLINE_QUALIFICATION
from pathlib import Path
import platform
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

from contracts import CancellationToken
from execution.candidate_contained import QualifiedFixtureRunner
from execution.candidate_proposal import run_candidate_proposal
from execution.process.managed import FIXED, UserManager, write_record
from providers.codex_launch import observe_parent_launch
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_qualification import MANAGED_PROPOSAL_PROBE_SUITE, managed_proposal_code_binding
from providers.codex_smoke import codex_runtime_policy_sha256
from providers.proposal import PROPOSAL_OPERATION
from tests.providers.test_candidate_proposal import prepared, CHECKS


def _proposal_evidence(operation, evidence_root, *, native_trial=False):
    config = operation.adapter.engine_config
    config.scratch_base_path.mkdir(mode=0o700, exist_ok=True)
    native = config.trusted_runtime_paths[0]
    scratch = CodexInvocationScratch.create(scratch_base=config.scratch_base_path.parent / 'qualification-scratch',
        invocation_id='fixture-evidence', worktree_path=Path(operation.request.source.directory),
        parent_tmp=config.parent_tmp_path,
        protected_roots=tuple(p for p in (config.parent_home_path, config.parent_codex_home_path, operation.request.inputs.authority)
                            if p is not None and (p == config.parent_home_path or config.parent_home_path is None
                                                  or config.parent_home_path not in p.parents)))
    profile = build_candidate_profile(source=operation.request.source, scratch=scratch, runtime_paths=(native,))
    probes = {}
    for name, folder, case in (('transport', 'transport-good-final', 'good'), ('native', 'native-good-final', 'good'),
                              ('child', 'transport-child', 'child'), ('cancel', 'transport-cancel', 'cancel'),
                              ('timeout', 'transport-timeout', 'timeout')):
        authority = evidence_root / folder / 'authority'
        path = authority / 'transport-proof.json'
        probes[name] = {'path': str(path), 'sha256': sha256(path.read_bytes()).hexdigest(),
                        'job_root': str(authority / 'jobs' / ('transport-' + case))}
    now = datetime.now(UTC)
    evidence = {'probe_suite': MANAGED_PROPOSAL_PROBE_SUITE, 'operation': PROPOSAL_OPERATION,
        'scope': 'account_restricted_trial_prerequisites' if native_trial else 'deterministic_fixture_only',
        'qualified_at': now.isoformat(),
        'expires_at': (now + timedelta(days=1)).isoformat(),
        'os': platform.system(), 'kernel': platform.release(), 'manager': UserManager().show(),
        'required_properties': FIXED, 'creation_mask': '0077',
        'code_binding': managed_proposal_code_binding(), 'parent_launch': observe_parent_launch(),
        'permission_policy_sha256': profile.policy_sha256,
        'runtime_policy_sha256': codex_runtime_policy_sha256(),
        'billing_auth_policy': 'subscription/local_account/no_api_credentials',
        'native_binary': {'path': str(native), 'sha256': sha256(native.read_bytes()).hexdigest()},
        'codex_version': 'codex-cli 0.153.4',
        'probes': probes,
        'authentication_observations': 'simulated fixture capabilities; real auth store not accessed',
        'authenticated_runtime_placement': 'unproven', 'live_schema_model_behavior': 'not_tested',
        'checkpoint_c_authorized': False}
    if native_trial:
        if config.binary_path != native:
            raise ValueError('native_trial_executable_mismatch')
        evidence['authentication_observations'] = 'bounded saved-account evidence checked separately; remote usability untested'
        # A new prerequisite record, never a relabeled fixture executable grant.
        write_record(config.qualification_path, evidence)
    else:
        evidence['fixture_executable'] = {'path': str(config.binary_path), 'sha256': sha256(config.binary_path.read_bytes()).hexdigest()}
        # Replace only the generated regression helper's old fake qualification file.
        config.qualification_path.write_text(json.dumps(evidence, indent=2) + '\n')
        config.qualification_path.chmod(0o600)
    decision = operation.adapter.qualify_proposal(operation.request, profile)
    scratch.cleanup()
    return evidence, decision


def fixture_evidence(operation, evidence_root):
    return _proposal_evidence(operation, evidence_root)


def native_trial_evidence(operation, evidence_root):
    """Fresh non-generation prerequisites; grants no authorization by itself."""
    return _proposal_evidence(operation, evidence_root, native_trial=True)


def run(root, evidence_root, case):
    qualification = CURRENT_OFFLINE_QUALIFICATION.resolve()
    native_evidence = json.loads(qualification.read_text())
    from providers.codex_launch import qualified_offline_native
    native, _ = qualified_offline_native(qualification)
    operation = prepared(root, None, mode=case, qualify=False, timeout=90, managed=True, native_binary=native)
    evidence, decision = fixture_evidence(operation, evidence_root)
    assert decision.status == 'ready', decision
    inputs, source = operation.request.inputs, operation.request.source
    checks = QualifiedFixtureRunner(inputs, qualification_path=qualification, binary=native,
        launcher=Path(native_evidence['launch_binding']['codex_launcher_path']))
    token = CancellationToken()
    early = False
    jobroot = operation.adapter.process_runner.log_root / source.operation_id
    runner = operation.adapter.process_runner
    original_release = runner.release_reference
    def release_reference():
        if runner.handle is not None and runner.handle.job.reference is not None:
            write_record(jobroot / 'reference-release.json', {
                'reference_held': True,
                'proposal_result_recorded': inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'proposal-result')) is not None,
                'completion_recorded': (jobroot / 'completion.json').exists(),
                'transport_recorded': (jobroot / 'transport.json').exists()})
        original_release()
    runner.release_reference = release_reference
    original_completion = runner.on_completion
    mutations = {'receipt-missing', 'receipt-borrowed', 'receipt-altered', 'receipt-stale',
                 'runtime-substitution', 'runtime-inventory', 'prompt-tamper', 'native-tamper',
                 'completion-callback-failed'}
    if case in mutations:
        def completion(receipt, path):
            original_completion(receipt, path)
            write_record(path / 'original-completion.json', receipt)
            if case == 'receipt-missing': (path / 'completion.json').rename(path / 'removed-completion.json')
            elif case == 'receipt-borrowed':
                other = evidence_root / 'transport-good-final/authority/jobs/transport-good/completion.json'
                (path / 'completion.json').write_bytes(other.read_bytes())
            elif case in ('receipt-altered', 'receipt-stale'):
                changed = dict(receipt)
                if case == 'receipt-altered': changed['identity_sha256'] = '0' * 64
                else: changed['intent_sha256'] = '0' * 64
                (path / 'completion.json').write_text(json.dumps(changed))
            elif case == 'runtime-substitution':
                runtime = operation.adapter.engine_config.parent_codex_home_path
                runtime.rename(runtime.with_name('original-runtime')); runtime.mkdir(mode=0o700)
            elif case == 'runtime-inventory':
                runtime = operation.adapter.engine_config.parent_codex_home_path
                # Generated unsupported helper link, never traversed or normalized.
                (runtime / 'unexpected-link').symlink_to(native)
            elif case in ('prompt-tamper', 'native-tamper'):
                name = 'prompt.txt' if case == 'prompt-tamper' else 'final-output.json'
                artifact = inputs.authority / 'native' / source.operation_id / name
                (path / ('original-' + name)).write_bytes(artifact.read_bytes())
                artifact.write_text('{}')
            else: raise RuntimeError('generated completion callback failure')
        runner.on_completion = completion
    def pipeline():
        if case != 'remove-managed-evidence':
            return run_candidate_proposal(operation, checks=CHECKS, check_runner=checks, cancellation=token)
        outcome = operation.gateway.invoke_proposal(operation.request, token,
            selected_target=operation.prepared.selected_target, child_environment=operation.prepared.child_environment)
        assert outcome.raw.adapter_status.value == 'completed'
        with sqlite3.connect(inputs.store.database_path) as connection:
            for name in ('managed-job-intent', 'managed-job-completion'):
                connection.execute('DELETE FROM supervisor_artifacts WHERE id = ?', (inputs._artifact_id(source.operation_id, name),))
        journal = json.loads(outcome.process.metadata_path.read_text())
        write_record(jobroot / 'original-process.json', journal)
        journal.pop('managed_job_receipt_sha256')
        outcome.process.metadata_path.write_text(json.dumps(journal))
        try:
            inputs.capture(source, outcome.process, claimed_changes=outcome.proposal.files_changed)
        except ValueError as error:
            assert str(error) == 'candidate_managed_intent_missing', str(error)
            return {'status': 'capture_rejected_managed_intent_required', 'outcome': outcome}
        raise AssertionError('managed capture fell back to PGID')
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(pipeline)
        while not future.done():
            if (jobroot / 'native-session.json').exists() and not (jobroot / 'completion.json').exists():
                early = True
                if case == 'terminal-cancel' and b'turn.completed' in (jobroot / 'stdout.log').read_bytes():
                    token.cancel()
            time.sleep(.01)
        try:
            result = future.result()
            summary = {'status': result['status'],
                'raw_status': result['outcome'].raw.adapter_status.value,
                'safe_error_code': result['outcome'].raw.safe_error_code}
            if 'receipt' in result:
                summary['candidate_receipt'] = asdict(result['receipt'])
                summary['verification'] = asdict(result['verification'])
                summary['tests'] = asdict(result['tests'])
                summary['tests_passed'] = result['tests'].tests_passed
            if 'admission' in result:
                summary['admission'] = asdict(result['admission'])
        except Exception as error:
            summary = {'error_type': type(error).__name__, 'error': str(error)}
    summary.update(case=case, elapsed_seconds=time.monotonic() - started,
        early_session_before_completion=early, qualification='deterministic_fixture_only',
        model_calls=0, api_calls=0, fake_native_session_usage_model=True,
        authenticated_runtime_placement='unproven', checkpoint_c_authorized=False)
    summary['replay_status'] = run_candidate_proposal(operation, checks=CHECKS, check_runner=checks)['status']
    if (jobroot / 'reference-release.json').exists():
        summary['reference_release'] = json.loads((jobroot / 'reference-release.json').read_text())
    if summary.get('status') == 'candidate_produced':
        assert summary['reference_release']['proposal_result_recorded']
    write_record(inputs.authority / 'managed-proposal-proof.json', summary)
    print(json.dumps(summary, default=str))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('root', type=Path)
    parser.add_argument('evidence_root', type=Path); parser.add_argument('--case', default='good')
    args = parser.parse_args(); run(args.root, args.evidence_root, args.case)
