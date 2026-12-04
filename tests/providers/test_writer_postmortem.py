"""C1 offline failure replay; no model calls or historical-source execution."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
import json

import pytest

from contracts import CancellationToken
from execution.process.managed import digest, write_record
from providers.codex_failure_diagnostics import failure_diagnostics
from providers.outcome import AdapterStatus
from tests.execution.test_managed_jobs import evidence
from tests.providers.test_candidate_proposal import prepared, native_dir, assert_no_candidate, CHECKS
from tests.providers.test_managed_codex_transport import execute, append


def diagnostic_fixture(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch)
    adapter, request = operation.adapter, operation.request
    inputs, source = request.inputs, request.source
    root = adapter.process_runner.log_root / source.operation_id
    root.parent.mkdir(parents=True, exist_ok=True)
    intent, identity, _, receipt = evidence(root, operation=source.operation_id,
        snapshot=request.snapshot.snapshot_id, source=source.sha256)
    inputs.persist(source.operation_id,'managed-job-intent',{'root':str(root),'intent_sha256':digest(intent)})
    inputs.persist(source.operation_id,'managed-job-completion',{'receipt_sha256':digest(receipt)})
    session = {'native_session_id':'fixture-session','pid':identity['pid'],
               'intent_sha256':digest(intent),'identity_sha256':digest(identity)}
    write_record(root/'native-session.json',session)
    stdout=b'{"type":"thread.started","thread_id":"fixture-session"}\n'
    (root/'stdout.log').write_bytes(stdout); (root/'stderr.log').write_bytes(b'')
    write_record(root/'transport.json',{'pid':identity['pid'],'native_session_id':'fixture-session',
        'stdout_sha256':sha256(stdout).hexdigest(),'stderr_sha256':sha256(b'').hexdigest()})
    return operation, root, session


@pytest.mark.linux_only
@pytest.mark.parametrize('mutation',['valid','session','snapshot','source','pid','intent','identity','log','no-event','oversized','missing','symlink'])
def test_failure_session_requires_same_native_event_and_invocation(tmp_path, monkeypatch, mutation):
    operation, root, session = diagnostic_fixture(tmp_path,monkeypatch)
    if mutation in ('session','pid','intent','identity','oversized'):
        key={'session':'native_session_id','pid':'pid','intent':'intent_sha256','identity':'identity_sha256','oversized':'native_session_id'}[mutation]
        session[key] = 999 if mutation=='pid' else 'x'*257 if mutation=='oversized' else 'borrowed'
        (root/'native-session.json').write_text(json.dumps(session))
    elif mutation in ('snapshot','source'):
        request=operation.request
        request=replace(request,snapshot=SimpleNamespace(snapshot_id='borrowed')) if mutation=='snapshot' else replace(request,source=SimpleNamespace(operation_id=request.source.operation_id,sha256='0'*64))
        operation=replace(operation,request=request)
    elif mutation=='log': (root/'stdout.log').write_text('changed')
    elif mutation=='no-event':
        (root/'stdout.log').write_bytes(b'')
        transport=json.loads((root/'transport.json').read_text());transport['stdout_sha256']=sha256(b'').hexdigest()
        (root/'transport.json').write_text(json.dumps(transport))
    elif mutation=='missing': (root/'native-session.json').unlink()
    elif mutation=='symlink':
        (root/'native-session.json').rename(root/'saved.json');(root/'native-session.json').symlink_to(root/'saved.json')
    result=failure_diagnostics(operation.adapter,operation.request)
    if mutation=='valid':
        assert result['native_session_id']=='fixture-session'
        assert result['diagnostic_artifact'].path==root/'native-session.json'
        assert result['diagnostic_artifact'].redacted
        assert set(result)=={'native_session_id','diagnostic_artifact'}
    else: assert result=={}


@pytest.mark.linux_only
def test_cancellation_during_stream_processing_precedes_next_poll(tmp_path):
    token=CancellationToken()
    run,runner=execute(tmp_path,[append('stdout',b'{"type":"thread.started","thread_id":"fixture"}\n')],cancellation=token)
    original=runner.record_native_session
    def record(handle,identity):
        original(handle,identity);token.cancel()
    runner.record_native_session=record
    result,parsed,common=run()
    assert result.state.value=='cancelled' and runner.cancelled==1
    assert common['native_session_id']=='fixture'
    assert not parsed.usage.provider_reported


@pytest.mark.linux_only
def test_progress_json_does_not_complete_turn(tmp_path):
    progress=json.dumps({'type':'item.completed','item':{'type':'agent_message','text':json.dumps({'status':'proposed','summary':'finished'})}}).encode()+b'\n'
    run,runner=execute(tmp_path,[append('stdout',progress)])
    result,parsed,_=run()
    assert result.state.value=='succeeded'
    assert all(event.event_type!='turn.completed' for event in parsed.events)
    assert not parsed.usage.provider_reported


@pytest.mark.linux_only
@pytest.mark.parametrize('metadata_name',['.agents','.codex','.git'])
def test_unexpected_empty_metadata_is_not_admitted(tmp_path,monkeypatch,metadata_name):
    from execution.candidate import CandidateError
    from execution.candidate_proposal import run_candidate_proposal
    from tests.providers import test_candidate_proposal as fixture
    monkeypatch.setattr(fixture,'FAKE',fixture.FAKE.replace("payload = {'proposal_version'",f"Path({metadata_name!r}).mkdir()\npayload = {{'proposal_version'"))
    operation=prepared(tmp_path,monkeypatch)
    try:
        result=run_candidate_proposal(operation,checks=CHECKS)
    except (ValueError,CandidateError):
        pass
    else:
        assert result['status']=='admission_rejected',result
    assert_no_candidate(operation)
    assert (Path(operation.request.source.directory)/metadata_name).is_dir()


@pytest.mark.linux_only
def test_edits_and_complete_looking_progress_without_final_stay_timed_out(tmp_path,monkeypatch):
    from execution.candidate_proposal import run_candidate_proposal
    from concurrent.futures import ThreadPoolExecutor as RealExecutor
    import providers.gateway as gateway
    from tests.providers import test_candidate_proposal as fixture
    marker="payload = {'proposal_version'"
    monkeypatch.setattr(fixture,'FAKE',fixture.FAKE.replace(marker,
        "event({'type':'item.completed','item':{'type':'agent_message','text':'finished; status proposed'}})\ntime.sleep(3)\n"+marker))
    operation=prepared(tmp_path,monkeypatch,timeout=.8)
    futures=[]
    class TrackingExecutor(RealExecutor):
        def submit(self,*args,**kwargs):
            future=super().submit(*args,**kwargs);futures.append(future);return future
    monkeypatch.setattr(gateway,'ThreadPoolExecutor',TrackingExecutor)
    result=run_candidate_proposal(operation,checks=CHECKS)
    assert result['status']=='proposal_rejected'
    assert result['outcome'].raw.adapter_status is AdapterStatus.TIMED_OUT
    for future in futures:future.result(timeout=4)
    assert 'Hello,' in (Path(operation.request.source.directory)/'greeting.py').read_text()
    assert not (native_dir(operation)/'final-output.json').exists()
    assert not result['outcome'].raw.native_usage.provider_reported
    assert result['outcome'].raw.native_usage.cost_usd is None
    assert_no_candidate(operation)
    assert not (operation.request.inputs.authority/'captures'/operation.request.source.operation_id).exists()
    assert run_candidate_proposal(operation,checks=CHECKS)['status']=='invocation_already_attempted'


@pytest.mark.parametrize('budget,elapsed,launched',[(90,5.6,True),(90,90.1,False),
                                                   (180,5.6,True),(180,180.1,False)])
def test_managed_launch_uses_remaining_proposal_budget(tmp_path,monkeypatch,budget,elapsed,launched):
    from providers import codex_proposal
    from execution.process import ProcessExecutionError
    operation=prepared(tmp_path,monkeypatch,timeout=budget,managed=True)
    times=iter((100.0,100.0+elapsed))
    monkeypatch.setattr(codex_proposal,'time',SimpleNamespace(monotonic=lambda:next(times)))
    observed=[]
    def execute(**kwargs):
        observed.append(kwargs['timeout_seconds'])
        raise ProcessExecutionError('generated stop before process launch')
    monkeypatch.setattr(operation.adapter,'_execute_cli',execute)
    result=operation.adapter.invoke_proposal(operation.request,CancellationToken(),operation.prepared.child_environment)
    assert observed==([pytest.approx(budget-elapsed)] if launched else [])
    assert result.raw.adapter_status is (AdapterStatus.UNCERTAIN if launched else AdapterStatus.TIMED_OUT)
    assert not (operation.request.inputs.authority/'captures'/operation.request.source.operation_id).exists()


@pytest.mark.linux_only
@pytest.mark.parametrize('late_status',['completed','cancelled','exception','still-running'])
def test_gateway_timeout_keeps_verified_session_but_never_late_success(tmp_path,monkeypatch,late_status):
    from concurrent.futures import TimeoutError
    import providers.gateway as gateway
    from providers.outcome import RawAdapterOutcome
    from providers.proposal import ProposalExecutionResult, verify_proposal_link
    operation,root,_=diagnostic_fixture(tmp_path,monkeypatch)
    monkeypatch.setattr(operation.adapter.process_runner,'managed_required',True,raising=False)
    calls=[]
    class Future:
        def result(self,timeout):
            calls.append(timeout)
            if len(calls)==1 or late_status=='still-running': raise TimeoutError()
            if late_status=='exception':raise RuntimeError('generated adapter exception')
            return ProposalExecutionResult(RawAdapterOutcome(AdapterStatus(late_status),'start','end',
                cancelled=late_status=='cancelled',native_session_id='borrowed-late-session'))
    class Executor:
        def __init__(self,**kwargs):pass
        def submit(self,*args):return Future()
        def shutdown(self,**kwargs):pass
    monkeypatch.setattr(gateway,'ThreadPoolExecutor',Executor)
    token=CancellationToken()
    result=operation.gateway.invoke_proposal(operation.request,token,
        selected_target=operation.prepared.selected_target,child_environment=operation.prepared.child_environment)
    assert token.cancelled and calls==[operation.prepared.selected_target.timeout_seconds,35]
    assert result.raw.adapter_status is (AdapterStatus.UNCERTAIN if late_status=='still-running' else AdapterStatus.TIMED_OUT)
    assert result.proposal is None and result.process is None
    assert result.raw.native_session_id==(None if late_status=='still-running' else 'fixture-session')
    assert not result.raw.native_usage.provider_reported and result.raw.native_usage.cost_usd is None
    with pytest.raises(ValueError,match='proposal_operation_rejected'):
        verify_proposal_link(operation.request.inputs,operation.request.source)
    assert_no_candidate(operation)


@pytest.mark.linux_only
def test_actual_emitted_prompt_identifies_toolchain_and_postfinalization_tests(tmp_path,monkeypatch):
    from execution.candidate_proposal import run_candidate_proposal
    from tests.execution.test_candidate_checks import SimulatedRunner
    from providers.codex_qualification import WORKSPACE_REQUIRED_PROBES
    operation=prepared(tmp_path,monkeypatch)
    result=run_candidate_proposal(operation,checks=CHECKS,check_runner=SimulatedRunner())
    assert result['status']=='candidate_produced'
    prompt=(native_dir(operation)/'prompt.txt').read_text()
    assert '/usr/bin/python3' in prompt and '`python` is not provided' in prompt
    assert 'Orchid runs the required checks after trusted finalization' in prompt
    assert 'Editing-time tests are not required' in prompt
    assert 'return the structured proposal after the authorized edits' in prompt
    assert 'Report only commands/tests actually run' in prompt
    assert 'Preserve each assigned file' in prompt and 'report, cache or control files' in prompt
    assert 'usr_bin_python3_exec_allowed' in WORKSPACE_REQUIRED_PROBES
    assert '"PATH"="/usr/bin:/bin"' in (native_dir(operation)/'permission-policy.txt').read_text()
    assignment=json.loads(prompt.split('Mandatory assignment:\n')[1].split('\nSupplementary context')[0])
    assert assignment['requirements']==list(operation.request.inputs.task['requirements'])
    # The exact independent check remains controller-side, never supplied as code.
    assert CHECKS[1].source not in prompt
