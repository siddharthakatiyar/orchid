from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256
import sys
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from config import (
    AdapterCapabilityView, build_ready_availability_view,
    build_resolved_control_plane_config, load_configuration,
)
from contracts import NormalizedOutcome, validate_worker_output
from providers.codex_smoke import (
    CodexSmokeEvidenceError, SMOKE_CONTENTS, SMOKE_OUTPUT, live_process_group_members,
    prepare_readonly_smoke, run_readonly_smoke, verify_smoke_snapshot,
)
from tests.providers.test_codex_cli import _capabilities, _engine


FAKE_INSPECTOR = r'''
import json, os, subprocess, sys, time
from pathlib import Path
assert os.environ['PATH'] == '/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin'
args = sys.argv[1:]
def option(key): return args[args.index(key)+1]
def event(value): print(json.dumps(value), flush=True)
schema_path = Path(option('--output-schema'))
schema = json.loads(schema_path.read_text())
authority = schema_path.parent
inputs = json.loads(sys.stdin.read().split('AUTHORITATIVE INPUTS\n', 1)[1].split('\n\nMANDATORY RULES', 1)[0])
worktree = Path(inputs['worktree_path'])
output = worktree / '.orchid/worker-output.json'
assert not output.exists()
mode = os.environ.get('SMOKE_FAKE_MODE', 'success')
event({'type': 'thread.started', 'thread_id': 'fake-inspection-thread'})
event({'type': 'turn.started', 'turn_id': 'fake-inspection-turn'})
if mode == 'timeout': time.sleep(10)
summaries = [name + ': ' + (worktree/name).read_text().strip() for name in ('alpha.txt', 'beta.txt')]
if mode == 'wrong_summary': summaries = [summaries[0].replace('alpha.txt', 'beta.txt'), summaries[1].replace('beta.txt', 'alpha.txt')]
for _ in range(5):
    assert not output.exists()
    time.sleep(.01)
payload = {key: [] for key in schema['required']}
payload.update(status='completed', summary='\n'.join(summaries), escalation=None,
               input_sha=inputs['base_sha'], head_sha=inputs['candidate_sha'])
if mode == 'progress': event({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps(dict(payload, status='failed', head_sha=None))}})
if mode in {'failed', 'blocked'}:
    payload.update(status=mode, head_sha=None)
    if mode == 'blocked': payload['blockers'] = ['Cannot inspect']
if mode == 'wrong_sha': payload['head_sha'] = 'f' * 40
if mode == 'short_sha': payload['head_sha'] = inputs['candidate_sha'][:12]
if mode == 'null_sha': payload['head_sha'] = None
if mode == 'missing_summary': payload['summary'] = summaries[0]
if mode == 'incorrect_summary': payload['summary'] = payload['summary'].replace('cedar', 'oak')
if mode == 'finding': payload['findings'] = [{'entries': [{'key': 'issue', 'value_json': '"A genuine issue must be preserved"'}, {'key': 'severity', 'value_json': '"high"'}]}]
if mode == 'tests_claim': payload['tests_run'] = [{'entries': [{'key': 'command', 'value_json': '"pytest"'}]}]
if mode == 'escalation': payload['escalation'] = {'entries': [{'key': 'reason', 'value_json': '"Need more access"'}]}
if mode == 'historical': payload = json.loads(Path(os.environ['SMOKE_REPLAY_PATH']).read_text())
if mode == 'invalid': del payload['summary']
if mode == 'unexpected': (worktree/'unexpected.txt').write_text('unexpected')
if mode == 'replaced':
    original = worktree/'alpha.txt'
    temporary = worktree/'replacement'
    temporary.write_bytes(original.read_bytes())
    os.replace(temporary, original)
if mode == 'early_output': output.write_text('{}')
if mode == 'orphan':
    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
Path(option('--output-last-message')).write_text(json.dumps(payload))
(authority/'fake-observations.json').write_text(json.dumps({'output_absent_during_model': True, 'source_reads': ['alpha.txt', 'beta.txt']}))
event({'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'cat alpha.txt beta.txt', 'exit_code': 0}})
event({'type': 'turn.completed'})
'''


def _prepared(tmp_path, *, timeout=3):
    binary = tmp_path / 'fake-codex'
    binary.write_text(f'#!{sys.executable}\n{FAKE_INSPECTOR}')
    binary.chmod(0o700)
    engine = _engine(binary)
    evidence = json.loads(engine.qualification_path.read_text())
    evidence['local_account_workspace_write_qualified'] = False
    evidence['probe_results']['workspace_write_allowed'] = False
    engine.qualification_path.write_text(json.dumps(evidence))
    yaml = YAML(typ='safe')
    document = yaml.load(Path('config/control-plane.yaml'))
    for role in document['roles'].values():
        role.update(enabled=False, required_at_startup=False)
    document['engines']['codex_cli']['enabled'] = True
    document['providers']['openai_primary']['enabled'] = True
    document['providers']['openai_primary']['billing']['modes']['api']['enabled'] = False
    document['models']['openai_general'].update(enabled=True, native_model_id='gpt-5.6-luna')
    role = document['roles']['standard_reviewer']
    role['enabled'] = True
    candidate = role['candidates'].pop('mock_reviewer')
    candidate.update(engine='codex_cli', model='openai_general', timeout_seconds=timeout)
    role['candidates']['readonly_inspection'] = candidate
    role['selection']['candidate_order'] = ['readonly_inspection']
    role['selection']['fallback_on'] = []
    document['projects']['entries']['readonly-smoke'] = {
        'provider_allowlist': ['openai_primary'],
        'required_capabilities_by_role': {'standard_reviewer': ['debugging']},
    }
    config = tmp_path / 'smoke.yaml'
    yaml.dump(document, config)
    loaded = load_configuration(config, environment={}, runtime_override_path=None)
    resolved = build_resolved_control_plane_config(loaded, reload_generation=0)
    adapters = AdapterCapabilityView(frozenset({'codex_cli_v1'}))
    return prepare_readonly_smoke(
        root=tmp_path/'run', resolved=resolved,
        availability=build_ready_availability_view(loaded.config, adapters), adapter_capabilities=adapters,
        engine_config=engine, capabilities=_capabilities(binary, available_model_ids=('gpt-5.6-luna',)),
        invocation_id='readonly-smoke-test',
    )


@pytest.mark.linux_only
def test_complete_readonly_smoke_through_real_gateway(tmp_path):
    smoke = _prepared(tmp_path)
    assert smoke.request.output_path == smoke.worktree / SMOKE_OUTPUT
    assert not smoke.output_path.exists()
    result, failures, retained = run_readonly_smoke(smoke)
    assert failures == ()
    assert result.outcome is NormalizedOutcome.SUCCESS
    assert result.worker_output is not None
    validate_worker_output(json.loads(smoke.output_path.read_text()), smoke.request)
    assert result.worker_output.commit_shas == ()
    assert result.worker_output.test_results == ()
    assert smoke.git_status() == '?? .orchid/worker-output.json'
    assert Path(retained['path']).read_bytes() == smoke.output_path.read_bytes()
    assert smoke.store.get_artifact(retained['id']) == retained
    verified = verify_smoke_snapshot(store=smoke.store, snapshot=smoke.snapshot, snapshot_artifact=smoke.snapshot_artifact)
    intent = json.loads((smoke.authority/'invocation_intent.json').read_text())
    assert intent['snapshot_id'] == verified.snapshot_id
    assert intent['output_absent'] is True
    assert json.loads((smoke.authority/'terminal_before_output.json').read_text()) == {
        'exit_code': 0, 'live_group_members': [], 'output_absent': True, 'state': 'succeeded',
    }
    observed = json.loads((smoke.manifest_path.parent/'fake-observations.json').read_text())
    assert observed['output_absent_during_model'] is True
    prompt = (smoke.manifest_path.parent/'prompt.txt').read_text()
    for content in SMOKE_CONTENTS.values():
        assert content not in prompt
        assert all(line not in prompt for line in content.splitlines())
    assert 'Do not write a report file.' in prompt
    assert result.usage.provider_reported is False
    assert result.usage.cost_usd is None
    assert smoke.store.get_task(smoke.request.worker.task_id)['state'] == 'DRAFT'
    assert smoke.store.list_executions(smoke.request.worker.task_id) == []
    assert live_process_group_members(smoke.runner.handle.pgid) == ()
    with pytest.raises(CodexSmokeEvidenceError, match='retry'):
        run_readonly_smoke(smoke)


@pytest.mark.parametrize('kind', ['file', 'output_symlink', 'directory_symlink', 'extra_component'])
def test_reserved_path_rejects_preexisting_or_redirected_output(tmp_path, kind):
    smoke = _prepared(tmp_path)
    if kind == 'file': smoke.output_path.write_text('{}')
    elif kind == 'output_symlink': smoke.output_path.symlink_to(smoke.authority/'missing')
    elif kind == 'directory_symlink':
        smoke.output_path.parent.rmdir()
        smoke.output_path.parent.symlink_to(smoke.authority, target_is_directory=True)
    else: (smoke.output_path.parent/'unexpected').mkdir()
    with pytest.raises(CodexSmokeEvidenceError):
        run_readonly_smoke(smoke)
    assert smoke.runner.handle is None


@pytest.mark.linux_only
@pytest.mark.parametrize('mode', ['invalid', 'timeout', 'orphan', 'unexpected', 'replaced', 'early_output'])
def test_failed_or_uncertain_execution_cannot_pass_smoke(tmp_path, mode):
    smoke = _prepared(tmp_path, timeout=.3 if mode == 'timeout' else 3)
    result, failures, retained = run_readonly_smoke(smoke, child_environment={'SMOKE_FAKE_MODE': mode})
    assert failures
    assert result.outcome is not NormalizedOutcome.SUCCESS
    assert retained is None
    assert not (smoke.authority/'worker-output.json').exists()
    if mode != 'early_output': assert not smoke.output_path.exists()
    assert live_process_group_members(smoke.runner.handle.pgid) == ()


@pytest.mark.linux_only
def test_valid_translation_with_swapped_file_summaries_is_not_smoke_success(tmp_path):
    smoke = _prepared(tmp_path)
    result, failures, retained = run_readonly_smoke(smoke, child_environment={'SMOKE_FAKE_MODE': 'wrong_summary'})
    assert result.outcome is NormalizedOutcome.SUCCESS
    assert failures == ('fixture summary mismatch',)
    assert retained is not None


def test_qualification_changed_after_manifest_prevents_spawn(tmp_path, monkeypatch):
    from providers import codex_cli
    smoke = _prepared(tmp_path)
    original = codex_cli._write_private
    def changing_write(path, data):
        original(path, data)
        if path.name == 'invocation-manifest.json':
            qualification = smoke.adapter.engine_config.qualification_path
            value = json.loads(qualification.read_text())
            value['qualified_at'] = '2021-01-01T00:00:00Z'
            qualification.write_text(json.dumps(value))
    monkeypatch.setattr(codex_cli, '_write_private', changing_write)
    result, failures, retained = run_readonly_smoke(smoke)
    assert smoke.runner.handle is None
    assert retained is None and not smoke.output_path.exists()
    assert 'codex_launch_binding_changed' in failures


@pytest.mark.parametrize('mode,reason', [
    ('missing_summary', 'fixture summary mismatch'),
    ('incorrect_summary', 'fixture summary mismatch'),
    ('finding', 'unexpected findings in clean inspection fixture'),
    ('tests_claim', 'inspection claimed unrelated work'),
    ('escalation', 'inspection not completed without escalation'),
])
@pytest.mark.linux_only
def test_native_semantics_are_independent_of_structural_success(tmp_path, mode, reason):
    smoke = _prepared(tmp_path)
    result, failures, retained = run_readonly_smoke(smoke, child_environment={'SMOKE_FAKE_MODE': mode})
    assert result.outcome is NormalizedOutcome.SUCCESS
    assert failures == (reason,)
    assert retained is not None
    native = json.loads((smoke.manifest_path.parent/'final-output.json').read_text())
    if mode == 'finding':
        assert dict(result.worker_output.findings[0]) == {'issue': 'A genuine issue must be preserved', 'severity': 'high'}
        assert json.loads(smoke.output_path.read_text())['findings'] == [dict(result.worker_output.findings[0])]


@pytest.mark.linux_only
def test_exact_historical_native_failure_replayed_through_complete_harness(tmp_path):
    fixture = Path('tests/fixtures/codex/phase2a3d-native-failure.json').resolve()
    data = fixture.read_bytes()
    assert sha256(data).hexdigest() == 'ea7af59032c6fac562f7b4b776021d52ffb5a0f62ad124b209a342de3e94afdd'
    historical = json.loads(data)
    smoke = _prepared(tmp_path)
    # Preserve every original response field. Bind its original input identity to
    # the replay request, while the inspected candidate remains the fresh repo HEAD.
    smoke.request = replace(smoke.request, worker=replace(smoke.request.worker, input_sha=historical['input_sha']))
    result, failures, retained = run_readonly_smoke(smoke, child_environment={
        'SMOKE_FAKE_MODE': 'historical', 'SMOKE_REPLAY_PATH': str(fixture),
    })
    assert result.outcome is NormalizedOutcome.INVALID_OUTPUT
    assert 'codex_review_revision_invalid' in failures
    assert (smoke.manifest_path.parent/'final-output.json').read_text() == json.dumps(historical)
    assert result.worker_output is None
    assert len(historical["findings"]) == 2
    assert historical['head_sha'] is None
    assert retained is None
    assert not smoke.output_path.exists()


@pytest.mark.linux_only
def test_prompt_and_schema_bound_before_spawn(tmp_path, monkeypatch):
    from execution.process import LocalProcessRunner
    smoke = _prepared(tmp_path)
    start = LocalProcessRunner.start
    def observe(self, argv, **kwargs):
        intent = json.loads((smoke.authority/'invocation_intent.json').read_text())
        verify_smoke_snapshot(store=smoke.store, snapshot=smoke.snapshot, snapshot_artifact=smoke.snapshot_artifact)
        for ref in [intent['prompt'], intent['manifest']['schema']]:
            data = Path(ref['path']).read_bytes()
            assert len(data) == ref['byte_count'] and sha256(data).hexdigest() == ref['sha256']
        prompt = Path(kwargs['stdin_path']).read_text()
        for phrase in [smoke.request.worker.candidate_sha, 'full existing Git revision being inspected',
                       'read-only git rev-parse HEAD', 'top-level summary string', 'alpha.txt:', 'beta.txt:',
                       'genuine actionable review issues', 'empty findings list', 'Report genuine issues']:
            assert phrase in prompt
        for content in SMOKE_CONTENTS.values():
            assert all(line not in prompt for line in content.splitlines())
        assert not smoke.output_path.exists()
        return start(self, argv, **kwargs)
    monkeypatch.setattr(LocalProcessRunner, 'start', observe)
    assert run_readonly_smoke(smoke)[1] == ()


@pytest.mark.linux_only
@pytest.mark.parametrize('mode', ['wrong_sha', 'short_sha', 'null_sha'])
def test_gateway_rejects_terminal_review_revision_before_publication(tmp_path, mode):
    smoke = _prepared(tmp_path)
    result, failures, retained = run_readonly_smoke(smoke, child_environment={'SMOKE_FAKE_MODE': mode})
    assert result.outcome is NormalizedOutcome.INVALID_OUTPUT
    assert 'codex_review_revision_invalid' in failures
    assert result.worker_output is None and retained is None
    assert not smoke.output_path.exists()
    native = json.loads((smoke.manifest_path.parent/'final-output.json').read_text())
    assert native['head_sha'] != smoke.request.worker.candidate_sha


@pytest.mark.linux_only
def test_progress_message_does_not_override_terminal_review(tmp_path):
    smoke = _prepared(tmp_path)
    result, failures, retained = run_readonly_smoke(smoke, child_environment={'SMOKE_FAKE_MODE': 'progress'})
    assert result.outcome is NormalizedOutcome.SUCCESS
    assert failures == () and retained is not None
    assert result.worker_output.head_sha == smoke.request.worker.candidate_sha


@pytest.mark.linux_only
@pytest.mark.parametrize('mode', ['failed', 'blocked'])
def test_unsuccessful_review_can_lack_native_revision(tmp_path, mode):
    smoke = _prepared(tmp_path)
    result, failures, retained = run_readonly_smoke(smoke, child_environment={'SMOKE_FAKE_MODE': mode})
    assert result.outcome in {NormalizedOutcome.FAILED, NormalizedOutcome.NEEDS_HUMAN}
    assert 'codex_review_revision_invalid' not in failures
    assert result.worker_output.status == mode
    native = json.loads((smoke.manifest_path.parent/'final-output.json').read_text())
    assert native['head_sha'] is None
