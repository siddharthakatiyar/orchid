"""Simulated evidence fixtures verify rejection logic, never host qualification."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import platform

import pytest

from execution.process.managed import FIXED, UserManager, digest
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_qualification import MANAGED_PROPOSAL_PROBE_SUITE, managed_proposal_code_binding
from providers import codex_qualification
from providers.codex_smoke import codex_runtime_policy_sha256
from providers.proposal import PROPOSAL_OPERATION
from tests.execution.test_managed_jobs import evidence as job_evidence
from tests.providers.test_candidate_proposal import prepared

pytestmark = pytest.mark.linux_only


def fixture(tmp_path, monkeypatch, *, account_runtime=None):
    binary = tmp_path / 'native-fixture'; binary.write_text('simulated native bytes'); binary.chmod(0o700)
    operation = prepared(tmp_path, monkeypatch, qualify=False, managed=True, native_binary=binary, account_runtime=account_runtime)
    config = operation.adapter.engine_config
    config.scratch_base_path.mkdir(mode=0o700)
    scratch = CodexInvocationScratch.create(scratch_base=config.scratch_base_path, invocation_id='qualification',
        worktree_path=Path(operation.request.source.directory))
    profile = build_candidate_profile(source=operation.request.source, scratch=scratch, runtime_paths=(binary,))
    manager = {'Version': 'fake-manager', 'ControlGroup': '/fake'}
    monkeypatch.setattr(UserManager, 'show', lambda self: manager)
    probes = {}
    for kind, case, outcome in (('transport', 'good', 'succeeded'), ('native', 'good', 'succeeded'),
                                ('child', 'child', 'succeeded'), ('cancel', 'cancel', 'cancelled'),
                                ('timeout', 'timeout', 'timed_out')):
        root = tmp_path / ('fake-job-' + kind)
        intent, identity, initial, receipt = job_evidence(root, operation=kind,
            command=[str(binary)] if kind == 'native' else ['/usr/bin/true'])
        intent['launch'].update(creation_mask='0077', stdin={'fixture': 'bounded input'})
        intent['launch_sha256'] = digest(intent['launch'])
        intent['launcher_sha256'] = managed_proposal_code_binding()['execution/process/managed_launcher.py']
        initial['UMask'] = '0077'; receipt['terminal']['UMask'] = '0077'
        receipt.update(intent_sha256=digest(intent), initial_sha256=digest(initial), outcome=outcome)
        for name, value in (('intent', intent), ('initial', initial), ('completion', receipt)):
            (root / (name + '.json')).write_text(json.dumps(value))
        if kind == 'child':
            pending = {'observed': {**initial, 'ExecMainCode': '1', 'ExecMainExitTimestampMonotonic': '150'},
                'populated': 1, 'identity_sha256': digest(identity)}
            (root / 'target-exited-job-running.json').write_text(json.dumps(pending))
        observed = {'level': 'native sandbox helper, simulated JSONL' if kind == 'native' else 'real manager, simulated CLI',
            'case': case, 'code_binding': managed_proposal_code_binding(),
            'early_session_before_completion': True, 'outcome': outcome,
            'runtime': {'findings': []}, 'authority_scan': {'findings': []},
            'model_calls': 0, 'api_calls': 0, 'candidate_policy_sha256': profile.policy_sha256,
            'receipt_sha256': digest(receipt)}
        path = tmp_path / (kind + '-simulated-proof.json'); path.write_text(json.dumps(observed)); path.chmod(0o600)
        probes[kind] = {'path': str(path), 'sha256': sha256(path.read_bytes()).hexdigest(), 'job_root': str(root)}
    now = datetime.now(UTC)
    evidence = {'probe_suite': MANAGED_PROPOSAL_PROBE_SUITE, 'operation': PROPOSAL_OPERATION,
        'qualified_at': (now - timedelta(hours=1)).isoformat(), 'expires_at': (now + timedelta(hours=1)).isoformat(),
        'kernel': platform.release(), 'os': platform.system(), 'manager': manager,
        'required_properties': dict(FIXED), 'creation_mask': '0077', 'code_binding': managed_proposal_code_binding(),
        'parent_launch': codex_qualification.observe_parent_launch(), 'permission_policy_sha256': profile.policy_sha256,
        'runtime_policy_sha256': codex_runtime_policy_sha256(),
        'billing_auth_policy': 'subscription/local_account/no_api_credentials',
        'native_binary': {'path': str(binary), 'sha256': sha256(binary.read_bytes()).hexdigest()},
        'codex_version': 'codex-cli 0.153.4', 'scope': 'deterministic_fixture_only',
        'fixture_executable': {'path': str(config.binary_path), 'sha256': sha256(config.binary_path.read_bytes()).hexdigest()},
        'probes': probes}
    return operation, profile, evidence


@pytest.mark.parametrize('mutation', ['valid', 'absent', 'legacy', 'operation', 'expiry', 'host', 'manager',
    'properties', 'mask', 'code', 'policy', 'runtime_policy', 'billing', 'binary', 'fixture',
    'probe_missing', 'probe_changed', 'receipt_missing', 'receipt_changed', 'runtime_substitution',
    'runtime_unsafe', 'authenticated_scope'])
def test_combined_request_qualification(tmp_path, monkeypatch, mutation):
    operation, profile, evidence = fixture(tmp_path, monkeypatch)
    config = operation.adapter.engine_config
    if mutation == 'absent': config.qualification_path.unlink()
    elif mutation == 'legacy': evidence['probe_suite'] = 'phase2a3d-parent-launch-v3'
    elif mutation == 'operation': evidence['operation'] = 'review'
    elif mutation == 'expiry': evidence['expires_at'] = '2000-01-01T00:00:00Z'
    elif mutation == 'host': evidence['kernel'] = 'other'
    elif mutation == 'manager': evidence['manager'] = {'Version': 'other'}
    elif mutation == 'properties': evidence['required_properties']['ExitType'] = 'main'
    elif mutation == 'mask': evidence['creation_mask'] = '0022'
    elif mutation == 'code': evidence['code_binding']['execution/process/managed.py'] = '0' * 64
    elif mutation == 'policy': evidence['permission_policy_sha256'] = '0' * 64
    elif mutation == 'runtime_policy': evidence['runtime_policy_sha256'] = '0' * 64
    elif mutation == 'billing': evidence['billing_auth_policy'] = 'api'
    elif mutation == 'binary': evidence['native_binary']['sha256'] = '0' * 64
    elif mutation == 'fixture': evidence['fixture_executable']['sha256'] = '0' * 64
    elif mutation == 'probe_missing': del evidence['probes']['child']
    elif mutation == 'probe_changed': Path(evidence['probes']['native']['path']).write_text('{}')
    elif mutation == 'receipt_missing': (Path(evidence['probes']['native']['job_root']) / 'completion.json').unlink()
    elif mutation == 'receipt_changed': (Path(evidence['probes']['native']['job_root']) / 'completion.json').write_text('{}')
    elif mutation == 'runtime_substitution':
        root = config.parent_codex_home_path; root.rename(root.with_name('original-runtime')); root.mkdir(mode=0o700)
    elif mutation == 'runtime_unsafe':
        path = config.parent_codex_home_path / 'unsafe'; path.mkdir(mode=0o777); path.chmod(0o777)
    elif mutation == 'authenticated_scope': evidence['scope'] = 'local_account'
    if mutation != 'absent':
        config.qualification_path.write_text(json.dumps(evidence)); config.qualification_path.chmod(0o600)
    decision = operation.adapter.qualify_proposal(operation.request, profile)
    if mutation == 'valid': assert decision.status == 'ready', decision
    else: assert decision.status == 'misconfigured', (mutation, decision)
    if mutation == 'authenticated_scope': assert decision.reason_code == 'codex_candidate_authenticated_runtime_unproven'
    assert operation.adapter.process_runner.handle is None
