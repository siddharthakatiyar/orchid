"""Complete fake native writer proof. No model or candidate Python execution."""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from config import load_configuration, build_resolved_control_plane_config
from contracts import CancellationToken
from execution.candidate import CandidateError
from execution.candidate_demo import prepare_candidate_fixture, EDITABLE_UNIT, INDEPENDENT_GREETING
from execution.candidate_proposal import prepare_candidate_proposal, run_candidate_proposal
from providers.base import PreflightResult
from providers.codex_proposal import build_proposal_prompt
from providers.codex_qualification import managed_proposal_code_binding
from providers.outcome import AdapterStatus
from providers.proposal import validate_proposal, proposal_schema, verify_proposal_link
from tests.execution.test_candidate_checks import SimulatedRunner
from tests.providers.test_codex_cli import _engine, _capabilities
from supervisor.demo import UPDATED_IMPLEMENTATION, UPDATED_TEST

CHECKS = (EDITABLE_UNIT, INDEPENDENT_GREETING)

FAKE = r'''
import json, os, sys, time, subprocess
from pathlib import Path
if not managed_fixture: os.umask(0o022)
args = sys.argv[1:]
def option(key): return args[args.index(key)+1]
def event(data):
    if not managed_fixture:
        print(json.dumps(data), flush=True)
        return
    encoded = json.dumps(data, ensure_ascii=False).encode() + b'\n'
    for index in range(0, len(encoded), 3):
        os.write(1, encoded[index:index+3]); time.sleep(.001)
text = sys.stdin.read()
assignment = json.loads(text.split('Mandatory assignment:\n')[1].split('\nSupplementary context')[0])
assert '--skip-git-repo-check' in args and '--sandbox' not in args
assert option('--model') == 'gpt-5.6-luna'
assert Path.cwd() == Path(option('--cd'))
if mount_scaffolds:
    assert all(Path(n).is_dir() and not list(Path(n).iterdir()) for n in ('.git','.agents','.codex'))
else:
    assert not Path('.git').exists()
assert os.environ['PATH'] == '/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin'
final = Path(option('--output-last-message'))
intent_path = next((final.parents[2] / 'manifests').glob('*-proposal-intent.json'))
intent = json.loads(intent_path.read_text())
assert intent['source_sha256'] == assignment['source_manifest_sha256']
assert intent['snapshot_id'].startswith('cfgsnap-v1-')
snapshot = json.loads((final.parent / 'snapshot.json').read_text())
assert snapshot['snapshot_id'] == intent['snapshot_id']
assert snapshot['logical_role'] == 'implementation_worker' and snapshot['lifecycle_role'] == 'implement'
assert (final.parent / 'spawn-claim').is_file()
assert not Path('.orchid').exists()
(final.parent / 'fake-started').write_text('deterministic fake executable, no containment claim')
event({'type':'thread.started','thread_id':'fake-proposal-नमस्ते' if managed_fixture else 'fake-proposal'})
if managed_fixture: time.sleep(.2)
if mode in ('timeout', 'cancel'):
    time.sleep(10)
if mode == 'nonzero':
    event({'type':'turn.failed','error':{'code':'fake_failure'}})
    sys.exit(9)
if mode == 'malformed_jsonl':
    print('{broken', flush=True)
Path('greeting.py').write_text(implementation)
Path('test_greeting.py').write_text(tests)
if mode in ('atomic-default', 'atomic-preserve'):
    Path('temporary').write_text(implementation)
    if mode == 'atomic-preserve': Path('temporary').chmod(Path('greeting.py').stat().st_mode & 0o777)
    os.replace('temporary', 'greeting.py')
if mode == 'mode-change': Path('greeting.py').chmod(0o755)
if mode == 'addition':
    Path('new.py').write_text('generated')
    Path('new.py').chmod(0o644)
if mode == 'deletion': Path('greeting.py').unlink()
if mode == 'env':
    Path('nested').mkdir()
    Path('nested/.env').write_text('BENIGN_SENTINEL=1')
if mode == 'schema_tamper': Path(option('--output-schema')).write_text('{}')
if mode == 'source_tamper':
    path = next((final.parents[2] / 'manifests').glob('*-source.json'))
    path.write_text('{}')
if mode == 'survivor':
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (final.parent / 'owned-child.pid').write_text(str(child.pid))
payload = {'proposal_version':'candidate-proposal/v1','status':'proposed',
    'input_sha':assignment['input_sha'],'source_manifest_sha256':assignment['source_manifest_sha256'],
    'summary':'Edited greeting punctuation and corresponding tests.',
    'files_changed':['greeting.py','test_greeting.py'], 'commands_run':[], 'tests_run':[],
    'risks':[], 'blocking_reason':None}
if mode.startswith('layout-'):
    p=Path('.git')
    if mode=='layout-populate': (p/'config').write_text('generated')
    if mode=='layout-transient': (p/'config').write_text('generated');(p/'config').unlink()
    if mode=='layout-replace': p.rename('.git-saved');p.mkdir(mode=0o700)
    if mode=='layout-link': p.rmdir();p.symlink_to(final.parent,target_is_directory=True)
    if mode=='layout-nested': Path('nested').mkdir();Path('nested/.git').mkdir()
    if mode=='layout-addition': Path('unowned.py').write_text('generated')
    if mode=='layout-mode': Path('greeting.py').chmod(0o755)
if mode == 'missing_identity': payload.pop('source_manifest_sha256')
if mode == 'wrong_identity': payload['source_manifest_sha256'] = 'a'*64
if mode == 'wrong_input': payload['input_sha'] = 'b'*40
if mode == 'wrong_claims': payload['files_changed'] = ['greeting.py']
if mode == 'incomplete': payload.pop('summary')
if mode in ('blocked','failed'):
    payload['status'] = mode
    payload['blocking_reason'] = 'Fake terminal disposition'
if mode != 'missing_final':
    final.write_text('{malformed' if mode == 'malformed' else json.dumps(payload))
if mode == 'turn_failed': event({'type':'turn.failed','error':{'code':'failure'}})
if mode != 'no_terminal': event({'type':'turn.completed','usage':{'input_tokens':20,'output_tokens':10}})
if mode == 'terminal-then-failed': sys.exit(7)
if mode == 'terminal-child':
    subprocess.Popen(['/usr/bin/python3','-I','-c','import time;time.sleep(1)'], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if mode == 'terminal-cancel': time.sleep(15)
'''


def prepared(tmp_path, monkeypatch, mode='good', *, qualify=True, timeout=3,
             managed=False, native_binary=None, account_runtime=None, mount_scaffolds=False, runtime_retirement_evidence=None,
             fixture=None, fixture_identity=False, execution_id=None, selected_operation=None, configured_service=None):
    inputs, source = fixture or prepare_candidate_fixture(tmp_path / 'run', operation_id='proposal-test', mount_scaffolds=mount_scaffolds)
    binary = inputs.authority / 'fake-codex'
    fake_source = FAKE.replace("'gpt-5.6-luna'", "'deterministic-greeting-fixture'") if fixture_identity else FAKE
    binary.write_text(f'#!{sys.executable}\nmode={mode!r}\nmanaged_fixture={managed!r}\nmount_scaffolds={mount_scaffolds!r}\nimplementation={UPDATED_IMPLEMENTATION!r}\ntests={UPDATED_TEST!r}\n' + fake_source)
    binary.chmod(0o700)
    engine = _engine(binary)
    qualification = inputs.authority / 'fake-qualification.json'
    qualification.write_bytes(engine.qualification_path.read_bytes())
    engine = replace(engine, qualification_path=qualification)
    if managed:
        home = Path(source.directory).parent / 'fixture-home'; home.mkdir(mode=0o700)
        engine = replace(engine, parent_home_path=home,
            parent_codex_home_path=Path(source.directory).parent / 'runtime',
            trusted_runtime_paths=(native_binary or binary,))
    if account_runtime is not None:
        engine = replace(engine, parent_home_path=account_runtime[0], parent_codex_home_path=account_runtime[1])
    yaml = YAML(typ='safe')
    document = yaml.load(Path('config/control-plane.yaml'))
    for role in document['roles'].values():
        role.update(enabled=False, required_at_startup=False)
    document['engines']['codex_cli']['enabled'] = True
    document['providers']['openai_primary']['enabled'] = True
    document['providers']['openai_primary']['billing']['modes']['api']['enabled'] = False
    document['models']['openai_general'].update(enabled=True, native_model_id='gpt-5.6-luna')
    role = document['roles']['implementation_worker']
    role['enabled'] = True
    candidate = next(iter(role['candidates'].values())).copy()
    candidate.update(engine='codex_cli', model='openai_general', timeout_seconds=timeout)
    role['candidates'] = {'candidate_proposal':candidate}
    role['selection']['candidate_order'] = ['candidate_proposal']
    role['selection']['fallback_on'] = []
    role['retries']['retryable_failure_kinds'] = []
    document['projects']['entries'][source.project_id] = {
        'provider_allowlist':['openai_primary'],
        'required_capabilities_by_role':{'implementation_worker':['mechanical']}}
    model_id = 'gpt-5.6-luna'
    if fixture_identity:
        # Explicit simulated generator, never C4's provider/model identity.
        from copy import deepcopy
        provider = deepcopy(document['providers']['openai_primary'])
        provider.update(family='local_mock', display_name='Offline proposal fixture',
                        independence_group='fixture_generator_group', vendor_namespace=None)
        document['providers']['fixture_generator'] = provider
        document['models']['fixture_model'] = deepcopy(document['models']['openai_general'])
        document['models']['fixture_model']['provider'] = 'fixture_generator'
        model_id = 'deterministic-greeting-fixture'
        document['models']['fixture_model']['native_model_id'] = model_id
        role['candidates']['candidate_proposal']['model'] = 'fixture_model'
        document['engines']['codex_cli']['supported_provider_families'] = ['local_mock']
        document['projects']['entries'][source.project_id]['provider_allowlist'] = ['fixture_generator']
    config = inputs.authority / 'proposal-smoke.yaml'
    yaml.dump(document, config)
    loaded = load_configuration(config, environment={}, runtime_override_path=None)
    resolved = build_resolved_control_plane_config(loaded, reload_generation=0)
    if configured_service is not None:
        resolved = configured_service.resolved
    operation = prepare_candidate_proposal(inputs=inputs, source=source, resolved=resolved, engine_config=engine,
        selected_operation=selected_operation, configured_service=configured_service,
        capabilities=_capabilities(binary, available_model_ids=(model_id,), supports_skip_git_repo_check=True,
            **({'version':'codex-cli 0.153.4'} if native_binary is not None else {})), managed=managed,
        runtime_retirement_evidence=runtime_retirement_evidence,
        execution_id=execution_id,
        **({'runtime_mode':'persistent_account_v1','account_status_authority':account_runtime[2]} if account_runtime is not None else {}))
    if qualify:
        # Only host/qualification observation is simulated. Actual CLI, snapshot,
        # admission, Git finalizer and exact-candidate checks all execute below.
        monkeypatch.setattr(operation.adapter, 'qualify_proposal', lambda request, profile: PreflightResult('ready'))
    return operation


def native_dir(operation):
    return operation.request.inputs.authority / 'native' / operation.request.source.operation_id


def assert_no_candidate(operation):
    assert not operation.request.inputs.git.text('for-each-ref', '--format=%(refname)', 'refs/orchid/candidates/')


@pytest.mark.parametrize("scaffolds", [False, True])
def test_proposal_comment_rule_precedes_the_assignment(tmp_path, monkeypatch, scaffolds):
    operation = prepared(tmp_path, monkeypatch, mount_scaffolds=scaffolds)
    prompt = build_proposal_prompt(operation.request).decode()
    rules, assignment = prompt.split("Mandatory assignment:\n", 1)
    assert "Do not add code comments unless the owner explicitly asks for them. This includes tests." in rules
    assert ("mount scaffolds" in rules) is scaffolds
    assert "Do not add code comments" not in assignment
    assert "providers/_work_rules.py" in managed_proposal_code_binding()


@pytest.mark.linux_only
def test_complete_fake_cli_to_real_verified_candidate(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch)
    runner = SimulatedRunner()
    result = run_candidate_proposal(operation, checks=CHECKS, check_runner=runner)
    assert result['status'] == 'candidate_produced', result
    assert result['verification'].verified
    assert result['admission'].changed_paths == ('greeting.py','test_greeting.py')
    source, inputs = operation.request.source, operation.request.inputs
    assert result['receipt'].commit_id != source.base_sha
    assert inputs.git.text('rev-parse','HEAD') == source.base_sha
    assert inputs.git.text('rev-parse','refs/heads/main') == source.base_sha
    assert not (Path(source.directory) / '.orchid').exists()
    assert not (Path(source.directory) / '.git').exists()
    assert len(runner.seen) == 2
    assert all(item[0] == result['receipt'].commit_id for item in runner.seen)
    assert not result['tests'].tests_passed
    assert result['outcome'].raw.native_usage.input_tokens == 20
    assert verify_proposal_link(inputs, source) == operation.request.snapshot.snapshot_id
    journal = json.loads(result['outcome'].process.metadata_path.read_text())
    assert journal['selected_snapshot_id'] == operation.request.snapshot.snapshot_id
    assert journal['selected_snapshot_id'] != source.sha256
    assert inputs.store.get_task(source.task_id)['state'] == 'DRAFT'
    assert inputs.store.list_reviews(source.task_id) == []
    assert not list(Path(source.directory).rglob('*worker-output*'))
    replay = run_candidate_proposal(operation, checks=CHECKS)
    assert replay['status'] == 'invocation_already_attempted'


@pytest.mark.parametrize('mode', ['missing_identity','wrong_identity','wrong_input','incomplete','malformed',
    'missing_final','malformed_jsonl','nonzero','blocked','failed','schema_tamper','source_tamper','no_terminal','turn_failed'])
def test_invalid_native_path_never_captures_or_finalizes(tmp_path, monkeypatch, mode):
    operation = prepared(tmp_path, monkeypatch, mode)
    result = run_candidate_proposal(operation, checks=CHECKS)
    assert result['status'] == 'proposal_rejected'
    assert_no_candidate(operation)
    assert not (operation.request.inputs.authority / 'captures' / operation.request.source.operation_id).exists()


@pytest.mark.linux_only
@pytest.mark.parametrize('mode', ['wrong_claims','addition','deletion','env'])
def test_inventory_and_admission_remain_authoritative(tmp_path, monkeypatch, mode):
    operation = prepared(tmp_path, monkeypatch, mode)
    result = run_candidate_proposal(operation, checks=CHECKS)
    assert result['status'] == 'admission_rejected', result
    assert result['outcome'].proposal.status == 'proposed'
    assert_no_candidate(operation)
    if mode == 'env':
        assert (Path(operation.request.source.directory) / 'nested/.env').exists()


def test_live_gate_stays_closed_even_with_legacy_write_evidence(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch, qualify=False)
    result = run_candidate_proposal(operation, checks=CHECKS)
    assert result['outcome'].raw.safe_error_code == 'codex_candidate_proposal_unqualified'
    assert not native_dir(operation).exists()
    assert_no_candidate(operation)


@pytest.mark.linux_only
@pytest.mark.parametrize('mode', ['cancel', 'timeout'])
def test_running_cancellation_and_timeout_never_capture(tmp_path, monkeypatch, mode):
    operation = prepared(tmp_path, monkeypatch, mode, timeout=.6 if mode == 'timeout' else 3)
    token = CancellationToken()
    timer = None
    if mode == 'cancel':
        timer = threading.Timer(.4, token.cancel)
        timer.start()
    try:
        result = run_candidate_proposal(operation, checks=CHECKS, cancellation=token)
        assert result['status'] == 'proposal_rejected'
        assert result['outcome'].raw.adapter_status in {AdapterStatus.CANCELLED, AdapterStatus.TIMED_OUT}
        # The gateway may report timeout before runner cleanup completes. Join only
        # this owned invocation's adapter transport through its existing timer.
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            logs = list((operation.request.inputs.authority / 'proposal-process').rglob('*.json'))
            if logs and json.loads(logs[0].read_text()).get('result') is not None:
                break
            time.sleep(.02)
        assert_no_candidate(operation)
        assert not (operation.request.inputs.authority / 'captures' / 'proposal-test').exists()
    finally:
        if timer:
            timer.join()


def test_precancel_does_not_spawn(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch)
    token = CancellationToken()
    token.cancel()
    result = run_candidate_proposal(operation, checks=CHECKS, cancellation=token)
    assert result['outcome'].raw.adapter_status is AdapterStatus.CANCELLED
    assert not native_dir(operation).exists()


@pytest.mark.linux_only
def test_surviving_owned_writer_blocks_capture(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch, 'survivor')
    try:
        result = run_candidate_proposal(operation, checks=CHECKS)
        assert result['status'] == 'proposal_rejected'
        assert result['outcome'].raw.adapter_status is AdapterStatus.UNCERTAIN
        assert result['outcome'].raw.safe_error_code == 'proposal_writer_still_active'
        assert_no_candidate(operation)
    finally:
        path = native_dir(operation) / 'owned-child.pid'
        if path.exists():
            # Exact generated owned PID, never a host process search.
            try: os.kill(int(path.read_text()), signal.SIGKILL)
            except ProcessLookupError: pass


@pytest.mark.linux_only
def test_unknown_adapter_result_is_sticky_and_does_not_finalize(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch)
    original = operation.adapter._execute_cli
    def lose_result(**kwargs):
        original(**kwargs)  # Complete/clean the owned fake process, then lose its result.
        raise RuntimeError('simulated lost transport result')
    monkeypatch.setattr(operation.adapter, '_execute_cli', lose_result)
    result = run_candidate_proposal(operation, checks=CHECKS)
    assert result['outcome'].raw.adapter_status is AdapterStatus.UNCERTAIN
    assert_no_candidate(operation)
    assert run_candidate_proposal(operation, checks=CHECKS)['status'] == 'invocation_already_attempted'


@pytest.mark.linux_only
@pytest.mark.parametrize('stage', ['capture','admit','finalize'])
def test_pipeline_failure_never_redispatches(tmp_path, monkeypatch, stage):
    operation = prepared(tmp_path, monkeypatch)
    from execution.candidate_finalize import CandidateFinalizer
    target = CandidateFinalizer if stage == 'finalize' else operation.request.inputs
    def fail(*args, **kwargs): raise CandidateError('injected_boundary_failure')
    monkeypatch.setattr(target, stage, fail)
    with pytest.raises(CandidateError, match='injected_boundary_failure'):
        run_candidate_proposal(operation, checks=CHECKS)
    assert_no_candidate(operation)
    assert run_candidate_proposal(operation, checks=CHECKS)['status'] == 'invocation_already_attempted'


@pytest.mark.linux_only
@pytest.mark.parametrize('kind', ['snapshot','source','native','journal','prompt'])
def test_postproposal_evidence_tampering_blocks_capture(tmp_path, monkeypatch, kind):
    operation = prepared(tmp_path, monkeypatch)
    request, prepared_invocation = operation.request, operation.prepared
    result = operation.gateway.invoke_proposal(request, selected_target=prepared_invocation.selected_target,
                                               child_environment=prepared_invocation.child_environment)
    assert result.proposal.status == 'proposed'
    if kind == 'snapshot':
        with sqlite3.connect(request.inputs.store.database_path) as connection:
            connection.execute("UPDATE supervisor_artifacts SET payload_json = '{}' WHERE id = ?", (request.snapshot.snapshot_id,))
    elif kind == 'source':
        path = request.inputs.authority / 'manifests' / (request.inputs._artifact_id(request.source.operation_id, 'source') + '.json')
        path.write_text('{}')
    elif kind == 'native': result.native_path.write_text('{}')
    elif kind == 'journal': result.process.metadata_path.write_text('{}')
    else: (native_dir(operation) / 'prompt.txt').write_text('changed')
    with pytest.raises((ValueError, KeyError, TypeError)):
        request.inputs.capture(request.source, result.process, claimed_changes=result.proposal.files_changed)
    assert_no_candidate(operation)


@pytest.mark.parametrize('change', ['model','organization','provider'])
def test_selected_identity_cannot_change(tmp_path, monkeypatch, change):
    operation = prepared(tmp_path, monkeypatch)
    field = {'model':'native_model_id','organization':'independence_group','provider':'provider_alias'}[change]
    selected = replace(operation.prepared.selected_target, **{field:'different'})
    result = operation.gateway.invoke_proposal(operation.request, selected_target=selected,
                                               child_environment=operation.prepared.child_environment)
    assert result.raw.safe_error_code == 'proposal_selected_identity_mismatch'
    assert not native_dir(operation).exists()


@pytest.mark.parametrize('mutation', ['extra','nested_extra','duplicate','long_string','long_array','nan','future_sha'])
def test_closed_bounded_proposal_schema(tmp_path, monkeypatch, mutation):
    operation = prepared(tmp_path, monkeypatch)
    source = operation.request.source
    payload = {'proposal_version':'candidate-proposal/v1','status':'proposed','input_sha':source.base_sha,
        'source_manifest_sha256':source.sha256,'summary':'proposal', 'files_changed':[],
        'commands_run':[], 'tests_run':[], 'risks':[], 'blocking_reason':None}
    if mutation == 'extra': payload['findings'] = []
    if mutation == 'future_sha': payload['head_sha'] = 'a'*40
    if mutation == 'nested_extra': payload['commands_run'] = [{'command':'true','exit_code':0,'hidden':'x'}]
    if mutation == 'long_string': payload['summary'] = 'x'*4097
    if mutation == 'long_array': payload['risks'] = ['x']*33
    data = json.dumps(payload).encode()
    if mutation == 'duplicate': data = data[:-1] + b', "summary":"duplicate"}'
    if mutation == 'nan': data = data.replace(b'"commands_run": []', b'"commands_run": [{"command":"true","exit_code":NaN}]')
    with pytest.raises(ValueError): validate_proposal(data, source)


def test_missing_no_git_capability_never_spawns(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch)
    operation.adapter.capabilities = replace(operation.adapter.capabilities, supports_skip_git_repo_check=False)
    result = run_candidate_proposal(operation, checks=CHECKS)
    assert result['status'] == 'proposal_rejected'
    assert not (native_dir(operation) / 'fake-started').exists()


@pytest.mark.parametrize('name', ['output-schema.json','launch-qualification.json','prompt.txt'])
def test_artifacts_changed_between_preparation_and_spawn_are_rejected(tmp_path, monkeypatch, name):
    operation = prepared(tmp_path, monkeypatch)
    from providers import codex_proposal
    original = codex_proposal._write_private
    def change(path, data):
        original(path, data)
        if path.name == name:
            path.write_text('changed')
    monkeypatch.setattr(codex_proposal, '_write_private', change)
    # Expected exact artifacts must be compared to construction bytes, not merely
    # hash whatever bytes remain after the write.
    result = run_candidate_proposal(operation, checks=CHECKS)
    assert result['status'] == 'proposal_rejected'
    assert not (native_dir(operation) / 'fake-started').exists()


def test_source_changes_before_spawn_are_rejected(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch)
    (Path(operation.request.source.directory) / 'greeting.py').write_text('preexisting mutation')
    result = run_candidate_proposal(operation, checks=CHECKS)
    assert result['status'] == 'proposal_rejected'
    assert not native_dir(operation).exists()


@pytest.mark.linux_only
def test_fake_proposal_cannot_capture_without_required_managed_receipt(tmp_path, monkeypatch):
    """Required intent exists before fake dispatch; zero exit/PGID emptiness cannot satisfy it."""
    operation = prepared(tmp_path, monkeypatch)
    inputs, source = operation.request.inputs, operation.request.source
    inputs.persist(source.operation_id, 'managed-job-intent', {
        'root':str(inputs.authority/'managed-job'), 'intent_sha256':'a'*64})
    with pytest.raises(CandidateError, match='candidate_managed_completion_missing'):
        run_candidate_proposal(operation, checks=CHECKS, check_runner=SimulatedRunner())
    assert_no_candidate(operation)
