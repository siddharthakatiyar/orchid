"""Fresh native non-model checks and acceptance-link tampering regressions."""
from dataclasses import replace
import json
import os
from providers.codex_launch import CURRENT_OFFLINE_QUALIFICATION
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from execution.candidate_checks import CandidateTestDisposition, CandidateTestView, CheckObservation
from execution.candidate_contained import QualifiedFixtureRunner
from execution.candidate_demo import EDITABLE_UNIT, INDEPENDENT_GREETING, run_candidate_demo
from execution.candidate_test_completion import load_stage, verify_contained_completion
from execution.process import LocalProcessRunner
from providers.codex_smoke import inventory_codex_runtime

QUALIFICATION = CURRENT_OFFLINE_QUALIFICATION.resolve()


@pytest.fixture
def tmp_path():
    # Keep failed fixtures private and inspectable. The regression command may
    # select its recorded filesystem; native parent TMPDIR remains a separate
    # prepared directory rather than an ancestor of CODEX_HOME.
    return Path(tempfile.mkdtemp(prefix='.orchid-contained-regression-', dir=Path(os.environ.get("ORCHID_NATIVE_TEST_ROOT", str(Path.home())))))


def native_args():
    evidence = json.loads(QUALIFICATION.read_text())
    binary = Path(evidence['launch_binding']['codex_binary_path'])
    launcher = Path(evidence['launch_binding']['codex_launcher_path'])
    if not binary.is_file() or not launcher.is_file():
        pytest.skip('pinned native non-model fixture unavailable on this host')
    return dict(qualification_path=QUALIFICATION, binary=binary, launcher=launcher)


@pytest.mark.linux_only
def test_optional_child_mask_preserves_controller_and_default_runner(tmp_path):
    before = next(line for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('Umask:'))
    environment = dict(os.environ)
    script = '''
import json,sys
from pathlib import Path
from execution.process import LocalProcessRunner
root=Path(sys.argv[1])
runner=LocalProcessRunner(root/'logs')
for name,kwargs in [('default',{}),('private',{'creation_mask':0o077})]:
 h=runner.start([sys.executable,'-c',"from pathlib import Path;Path('created').mkdir();Path('created/lock').touch()"],cwd=root/name,**kwargs)
 r=runner.wait(h)
 assert r.exit_code==0
print(json.dumps({name:{'dir':(root/name/'created').stat().st_mode&0o777,'file':(root/name/'created/lock').stat().st_mode&0o777} for name in ('default','private')}))
'''
    for name in ('default', 'private'):
        (tmp_path / name).mkdir()
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path)], capture_output=True, text=True,
                            check=True, umask=0o002, env={**environment, 'PYTHONPATH':str(Path('src').resolve())})
    assert json.loads(result.stdout) == {'default': {'dir':0o775, 'file':0o664}, 'private':{'dir':0o700, 'file':0o600}}
    assert before == next(line for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('Umask:'))
    assert dict(os.environ) == environment
    journals = [json.loads(p.read_text()) for p in (tmp_path/'logs').glob('*/process.json')]
    assert sorted(j.get('creation_mask','default') for j in journals) == ['0077','default']


@pytest.fixture
def completed(tmp_path, monkeypatch):
    seen = []
    original = QualifiedFixtureRunner.run
    def capture(self, view, check):
        item = original(self, view, check)
        seen.append((self.inputs, view, check, item))
        return item
    monkeypatch.setattr(QualifiedFixtureRunner, 'run', capture)
    summary = run_candidate_demo(tmp_path/'positive', **native_args())
    assert summary['tests_passed']
    assert len(seen) == 2
    return seen


def test_native_completion_contains_actual_private_modes_and_exact_references(completed):
    for inputs, view, check, observation in completed:
        assert verify_contained_completion(inputs, view, check, observation)
        receipt = load_stage(inputs, view.operation_id, f'contained-result-{check.check_id}')
        postflight = receipt['postflight']
        assert postflight['eligible'] and receipt['cleanup_ok']
        inventory = postflight['runtime_inventories']['codex']
        assert not inventory['findings'] and len(inventory['validated_references']) == 4
        for entry in postflight['retained_runtime']['codex']:
            if entry['path'].endswith('/.lock'):
                assert entry['mode'] == 0o600
            elif entry['type'] == 0o040000:
                assert entry['mode'] == 0o700
        assert all(not scan['findings'] for scan in postflight['artifact_scans'].values())
        assert not list(inputs.authority.glob('runtime-*'))


@pytest.mark.parametrize('mutation', ['missing', 'altered', 'borrowed', 'hash', 'root', 'mode', 'wrong-reference',
                                      'authority-symlink', 'nested-runtime', 'unclassified', 'scratch-symlink', 'source-mode',
                                      'parent-tmp-replaced', 'parent-tmp-file', 'worker-tmp-replaced'])
def test_retained_completion_tampering_rejects_acceptance(completed, mutation, tmp_path):
    inputs, view, check, observation = completed[0]
    intent = load_stage(inputs, view.operation_id, f'contained-intent-{check.check_id}')
    root = Path(intent['scope']['root'])
    artifact = inputs.store.get_artifact(observation.process_evidence_id)
    path = Path(artifact['path'])
    if mutation == 'missing': path.rename(path.with_suffix('.removed'))
    elif mutation == 'altered': path.write_text('{}')
    elif mutation == 'borrowed':
        path.write_bytes(Path(inputs.store.get_artifact(completed[1][3].process_evidence_id)['path']).read_bytes())
    elif mutation == 'hash': observation = replace(observation, completion_sha256='0'*64)
    elif mutation == 'root':
        (root/'codex').rename(root/'original'); (root/'codex').mkdir(mode=0o700)
    elif mutation == 'mode': (root/'codex/tmp').chmod(0o775)
    elif mutation == 'wrong-reference':
        link = next((root/'codex/tmp/arg0').glob('*/apply_patch'))
        link.unlink();link.symlink_to('/bin/false')
    elif mutation == 'authority-symlink': (inputs.authority/'unexpected-link').symlink_to(tmp_path)
    elif mutation == 'nested-runtime':
        (root/'codex/nested').mkdir(mode=0o700);(root/'codex/nested/runtime').symlink_to(tmp_path)
    elif mutation == 'unclassified': (root/'another-runtime').mkdir(mode=0o700)
    elif mutation == 'scratch-symlink':
        (root/'scratch').rename(root/'old-scratch');(root/'scratch').symlink_to(root/'old-scratch')
    elif mutation == 'source-mode': (Path(view.directory)/'greeting.py').chmod(0o755)
    elif mutation == 'parent-tmp-replaced':
        (root/'parent-tmp').rename(tmp_path/'retained-parent-tmp')
        (root/'parent-tmp').mkdir(mode=0o700)
    elif mutation == 'parent-tmp-file':
        (root/'parent-tmp'/'unexpected').write_text('generated postflight mutation')
    elif mutation == 'worker-tmp-replaced':
        temporary=Path(intent['temp_mapping']['worker_tmp'])
        temporary.rename(tmp_path/'retained-worker-tmp');temporary.mkdir(mode=0o700)
    assert not verify_contained_completion(inputs, view, check, observation)


def test_exit_zero_with_inventory_rejection_keeps_behavior_passed(tmp_path, monkeypatch):
    original = LocalProcessRunner.wait
    def unsafe(self, handle):
        result = original(self, handle)
        # Mutation belongs only to this fresh regression; historical evidence is untouched.
        for path in tmp_path.glob('**/contained-*/codex/tmp'):
            path.chmod(0o775)
        return result
    monkeypatch.setattr(LocalProcessRunner, 'wait', unsafe)
    summary = run_candidate_demo(tmp_path/'rejected', **native_args())
    assert [o['exit_code'] for o in summary['test_dispositions']] == [0,0]
    assert all(o['status']=='passed' and not o['verification_eligible'] for o in summary['test_dispositions'])
    assert not summary['tests_passed']


def test_uncertain_cleanup_cannot_accept_zero_exit(tmp_path, monkeypatch):
    def uncertain(*args):
        raise ValueError('unavailable process identity')
    monkeypatch.setattr('execution.candidate_contained.live_process_group_members', uncertain)
    summary = run_candidate_demo(tmp_path/'uncertain', **native_args())
    assert all(o['status']=='passed' and o['exit_code']==0 for o in summary['test_dispositions'])
    assert not summary['tests_passed']


def test_weak_candidate_preserves_independent_failure_and_clean_inventory(tmp_path):
    summary = run_candidate_demo(tmp_path/'weak', variant='weakened', **native_args())
    assert [o['status'] for o in summary['test_dispositions']] == ['passed','failed']
    assert not summary['tests_passed']
    for path in (tmp_path/'weak/authority/manifests').glob('*-contained-result-*.json'):
        value = json.loads(path.read_text())
        assert value['postflight']['eligible'] and value['cleanup_ok']


def test_missing_completion_cannot_be_contained_success():
    observation = CheckObservation('a','b',EDITABLE_UNIT.sha256,'contained','passed','legacy',0,'historical')
    disposition = CandidateTestDisposition('op','a','b',(INDEPENDENT_GREETING,),(observation,))
    assert not disposition.tests_passed


def direct_runner(tmp_path, check):
    from execution.candidate_demo import prepare_candidate_fixture
    inputs, source = prepare_candidate_fixture(tmp_path/'direct',operation_id='bounded-check')
    view = CandidateTestView(source.operation_id,source.project_id,source.repository,source.base_sha,
        source.sha256,source.read_scope,source.directory,source.files,source.omissions)
    return inputs,view,QualifiedFixtureRunner(inputs,**native_args())


def test_actual_timeout_retains_cleanup_inventory_and_original_exit(tmp_path):
    from execution.candidate_checks import PythonCheck
    check = PythonCheck('timeout',"import time\nprint('started',flush=True)\ntime.sleep(30)",True)
    inputs,view,runner = direct_runner(tmp_path,check)
    observation = runner.run(view,check)
    receipt = load_stage(inputs,view.operation_id,'contained-result-timeout')
    assert receipt['process']['state']=='timed_out'
    assert observation.exit_code == receipt['process']['exit_code']
    assert observation.status=='failed' and not receipt['verification_eligible']
    assert receipt['postflight']['eligible'] and receipt['cleanup_ok']
    assert verify_contained_completion(inputs,view,check,observation,require_success=False)
    assert not verify_contained_completion(inputs,view,check,observation)


def test_launch_failure_still_records_bounded_postflight(tmp_path,monkeypatch):
    from execution.candidate_checks import PythonCheck
    from execution.process import ProcessExecutionError
    check=PythonCheck('startup','pass',True)
    inputs,view,runner=direct_runner(tmp_path,check)
    def fail(*args,**kwargs): raise ProcessExecutionError('generated start failure')
    monkeypatch.setattr(LocalProcessRunner,'start',fail)
    observation=runner.run(view,check)
    receipt=load_stage(inputs,view.operation_id,'contained-result-startup')
    assert receipt['launch_limitation']=='fixture_launch_or_wait_failed'
    assert receipt['process'] is None and observation.exit_code is None
    assert 'runtime_inventories' in receipt['postflight']
    assert not receipt['verification_eligible'] and not observation.verification_eligible
