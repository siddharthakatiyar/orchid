"""Generated metadata and simulated manager tests; never host qualification."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from execution.candidate_demo import prepare_candidate_fixture
from execution.process.managed import digest, write_record
from execution.process.runner import LocalProcessRunner
from providers import codex_account_runtime as runtime
from providers.codex_account_status import status_request
from providers.codex_smoke import CODEX_RUNTIME_POLICY
from tests.providers.test_codex_account_status import account
from tests.providers.test_candidate_proposal import prepared


def bound(tmp_path, monkeypatch, *, retirement=False):
    home, root = account(tmp_path)
    (root / 'auth.json').write_text('generated confidential sentinel')
    inputs, source = prepare_candidate_fixture(tmp_path/'run',operation_id='runtime-test')
    binary = Path(sys.executable).resolve()
    normalized = {'native_binary':str(binary),'native_sha256':sha256(binary.read_bytes()).hexdigest(),
                  'authority':str(tmp_path/'status'),'normalized':{'status':'local_account_label_observed'}}
    monkeypatch.setattr(runtime,'validate_status',lambda *a,**k: deepcopy(normalized))
    binding = runtime.prepare_account_runtime(home=home,account=root,native=binary,
        native_sha256=normalized['native_sha256'],status_authority=tmp_path/'status',
        operation_id=source.operation_id,snapshot_id=source.sha256,source_sha256=source.sha256,
        source=source.directory,scratch=tmp_path/'scratch',authority=inputs.authority,
        retirement_evidence='generated-simulated-qualification' if retirement else None)
    inputs.persist(source.operation_id,'native-runtime-binding',binding)
    return inputs,source,binding


def owned(tmp_path, monkeypatch, *, retirement=False):
    inputs,source,binding=bound(tmp_path,monkeypatch,retirement=retirement)
    helper=Path(binding['root'])/'tmp/arg0/codex-arg0OWNED';helper.mkdir(mode=0o700)
    lock=(helper/'.lock').open('w');os.chmod(helper/'.lock',0o600)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    for name in CODEX_RUNTIME_POLICY['aliases']: (helper/name).symlink_to(binding['pinned_binary'])
    pid=os.getpid();cgroup=Path(f'/proc/{pid}/cgroup').read_text().split('0::')[1].strip()
    identity={'pid':pid,'process_start_ticks':LocalProcessRunner._process_start_ticks(pid),'cgroup':cgroup}
    intent={'operation_id':source.operation_id,'snapshot_id':source.sha256,'source_manifest_sha256':source.sha256,
        'launch':{'creation_mask':'0077','cwd':source.directory,
        'environment':{'HOME':binding['home'],'CODEX_HOME':binding['root'],'PATH':binding['parent_launch']['parent_path']}}}
    job=SimpleNamespace(intent=intent,identity=identity)
    monkeypatch.setattr(runtime,'validate_identity',lambda *a:None) # simulated manager only
    observer=runtime.AccountRuntimeObserver(binding,lambda name,value:inputs.persist(source.operation_id,name,value), inputs=inputs, source=source)
    return inputs,source,binding,helper,lock,job,observer


@pytest.mark.linux_only
@pytest.mark.parametrize('change',['account-substitution','shared-substitution','permissions','dotenv','parent-timestamps','auth-change'])
def test_live_roots_and_bootstrap_policy(tmp_path,monkeypatch,change):
    _,_,binding=bound(tmp_path,monkeypatch)
    root=Path(binding['root'])
    if change.endswith('substitution'):
        path=root if change=='account-substitution' else root/'tmp/arg0'
        path.rename(path.with_name(path.name+'-original'));path.mkdir(mode=0o700)
    elif change=='permissions': (root/'tmp').chmod(0o777)
    elif change=='dotenv': (root/'.env').symlink_to('/missing-generated')
    elif change=='parent-timestamps': os.utime(root/'tmp/arg0',None)
    else: (root/'auth.json').write_text('native legitimate generated update')
    if change in ('parent-timestamps','auth-change'): runtime.validate_live(binding)
    else:
        with pytest.raises(ValueError): runtime.validate_live(binding)
    assert 'confidential sentinel' not in json.dumps(binding)


@pytest.mark.linux_only
@pytest.mark.parametrize('change',['valid','wrong-start','wrong-executable','wrong-cgroup','unlocked','unknown-object','wrong-target','missing-alias','unsafe-lock','borrowed-sibling'])
def test_bounded_observer_checks_real_lock_metadata_with_simulated_manager(tmp_path,monkeypatch,change):
    inputs,source,binding,helper,lock,job,observer=owned(tmp_path,monkeypatch)
    try:
        if change=='wrong-start': job.identity['process_start_ticks']='wrong'
        elif change=='wrong-executable': binding['pinned_binary']='/generated-wrong-executable'
        elif change=='wrong-cgroup': job.identity['cgroup']='/generated-wrong-cgroup'
        elif change=='unlocked': fcntl.flock(lock,fcntl.LOCK_UN)
        elif change=='unknown-object': (helper/'unexpected').write_text('generated')
        elif change=='wrong-target':
            (helper/'apply_patch').unlink();(helper/'apply_patch').symlink_to('/usr/bin/true')
        elif change=='missing-alias': (helper/'apply_patch').unlink()
        elif change=='unsafe-lock': (helper/'.lock').chmod(0o666)
        elif change=='borrowed-sibling':
            sibling=helper.with_name('codex-arg0SIBLING');sibling.mkdir(mode=0o700)
            (sibling/'.lock').write_text('unowned')
        observer(job,{},1)
        if change in ('valid','borrowed-sibling'):
            assert list(observer.observed)==[str(helper)] and observer.failure is None
            record=next(iter(observer.observed.values()))
            assert record['pid']==os.getpid() and record['inventory']['findings']==[]
        else: assert not observer.observed
    finally: lock.close()


def complete_simulated(inputs,source,binding,job,observer,monkeypatch):
    root=inputs.authority/'job';root.mkdir(mode=0o700)
    receipt={'outcome':'succeeded','intent_sha256':digest(job.intent),'identity_sha256':digest(job.identity),'identity':job.identity}
    write_record(root/'intent.json',job.intent)
    monkeypatch.setattr(runtime,'validate_completion',lambda *a,**k:receipt)
    inputs.persist(source.operation_id,'managed-job-intent',{'root':str(root),'intent_sha256':digest(job.intent)})
    inputs.persist(source.operation_id,'managed-job-completion',{'receipt_sha256':digest(receipt)})
    observer.finalize(receipt,root)
    return receipt,root


@pytest.mark.linux_only
@pytest.mark.parametrize('change',['cleanup-before','cleanup-after','missing-receipt','changed-receipt','changed-binding','no-observation','cancelled'])
def test_durable_receipt_gate_and_cleanup(tmp_path,monkeypatch,change):
    inputs,source,binding,helper,lock,job,observer=owned(tmp_path,monkeypatch)
    try:
        if change!='no-observation': observer(job,{},1)
        lock.close()
        if change=='cleanup-before':
            for item in helper.iterdir(): item.unlink()
            helper.rmdir()
        if change=='cancelled': observer.failure='runtime_attribution_unavailable'
        if change in ('cleanup-before','no-observation','cancelled'):
            with pytest.raises((OSError,ValueError)):
                complete_simulated(inputs,source,binding,job,observer,monkeypatch)
            assert inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-receipt')) is None
            return
        complete_simulated(inputs,source,binding,job,observer,monkeypatch)
        if change=='cleanup-after':
            for item in helper.iterdir(): item.unlink()
            helper.rmdir()
            # Root history does not consult auth/bootstrap or new shared parents.
            (Path(binding['root'])/'.env').write_text('generated later change')
            monkeypatch.setattr(runtime,'validate_live',lambda *a:pytest.fail('historical live scan'))
            assert runtime.verify_historical(inputs,source,binding)['disposition']=='complete'
            return
        name='native-runtime-binding' if change=='changed-binding' else 'account-runtime-receipt'
        path=inputs.authority/'manifests'/f'{inputs._artifact_id(source.operation_id,name)}.json'
        if change=='missing-receipt': path.unlink()
        else: path.write_text('{}')
        with pytest.raises((OSError,ValueError)): runtime.verify_historical(inputs,source,binding)
    finally: lock.close()


@pytest.mark.parametrize('managed,mode',[(False,runtime.ACCOUNT_MODE),(True,'unknown')])
def test_explicit_mode_has_no_local_fallback(tmp_path,monkeypatch,managed,mode):
    from execution.candidate_proposal import prepare_candidate_proposal
    with pytest.raises(ValueError,match='proposal_runtime_mode_invalid'):
        prepare_candidate_proposal(inputs=None,source=None,resolved=None,engine_config=None,
            capabilities=None,managed=managed,runtime_mode=mode)


def test_status_freshness_and_receipt_links(tmp_path,monkeypatch):
    """Closed status fixture with simulated completion, no native subprocess."""
    home,root=account(tmp_path);authority=tmp_path/'status';authority.mkdir(mode=0o700)
    job=authority/'job';job.mkdir(mode=0o700)
    request,_=status_request(home,root)
    normalized={'version':1,'status':'local_account_label_observed','reason':'native_label_only','native_exit_code':0,
        'observed_at':datetime.now(UTC).isoformat(),'remote_credentials_verified':False,'generation_qualified':False}
    write_record(authority/'request.json',request)
    write_record(authority/'status-policy.json',{'policy':runtime.STATUS_POLICY,'wrapper_path':str(runtime.WRAPPER),
        'wrapper_sha256':sha256(runtime.WRAPPER.read_bytes()).hexdigest(),'command':['login','status'],
        'native_binary':str(runtime.NATIVE_BINARY),'native_sha256':runtime.NATIVE_SHA256,'raw_output_persistence':False})
    write_record(authority/'observation.json',{**normalized,'managed_completion_verified':True,
        'policy':runtime.STATUS_POLICY,'receipt_sha256':'fixture'})
    write_record(job/'stdout.log',normalized);(job/'stderr.log').write_bytes(b'');(job/'stderr.log').chmod(0o600)
    write_record(job/'intent.json',{'operation_id':'simulated','launch':{'environment':request['environment'],
        'command':['/usr/bin/python3','-I','-S',str(runtime.WRAPPER)],'creation_mask':'0077',
        'stdin':runtime.stdin_binding(authority/'request.json')}})
    monkeypatch.setattr(runtime,'validate_completion',lambda *a,**k:{'simulated':True})
    runtime.validate_status(authority,home,root)
    with pytest.raises(ValueError,match='stale'):
        runtime.validate_status(authority,home,root,now=datetime.now(UTC)+timedelta(days=2))
    wrong=tmp_path/'wrong';wrong.mkdir(mode=0o700)
    with pytest.raises(ValueError): runtime.validate_status(authority,wrong,root)
    def unavailable(*a,**k): raise ValueError('managed receipt missing')
    monkeypatch.setattr(runtime,'validate_completion',unavailable)
    with pytest.raises(ValueError,match='receipt missing'): runtime.validate_status(authority,home,root)


@pytest.mark.linux_only
@pytest.mark.parametrize('change',['valid','dotenv','status-changed','mode-switch','missing-binding','local-fallback','root-substitution'])
def test_account_mode_integrated_qualification_is_fail_closed(tmp_path,monkeypatch,change):
    from tests.providers.test_managed_proposal_qualification import fixture
    home,root=account(tmp_path)
    native=tmp_path/'native-fixture'
    def status(*a,**k):
        return {'native_binary':str(native),'native_sha256':sha256(native.read_bytes()).hexdigest(),
                'authority':str(tmp_path/'status'),'normalized':{'status':'local_account_label_observed'}}
    monkeypatch.setattr(runtime,'validate_status',status)
    operation,profile,evidence=fixture(tmp_path,monkeypatch,account_runtime=(home,root,tmp_path/'status'))
    adapter=operation.adapter;inputs=operation.request.inputs;source=operation.request.source
    adapter.engine_config.qualification_path.write_text(json.dumps(evidence))
    adapter.engine_config.qualification_path.chmod(0o600)
    if change=='dotenv': (root/'.env').touch()
    elif change=='status-changed': monkeypatch.setattr(runtime,'validate_status',lambda *a,**k:{})
    elif change=='mode-switch': adapter.process_runner.runtime_binding={**adapter.process_runner.runtime_binding,'mode':'fresh_private_v1'}
    elif change=='missing-binding':
        with sqlite3.connect(inputs.store.database_path) as connection:
            connection.execute('DELETE FROM supervisor_artifacts WHERE id = ?',
                (inputs._artifact_id(source.operation_id,'native-runtime-binding'),))
    elif change=='local-fallback': adapter.process_runner.managed_required=False
    elif change=='root-substitution':
        (root/'tmp/arg0').rename(root/'tmp/original');(root/'tmp/arg0').mkdir(mode=0o700)
    decision=adapter.qualify_proposal(operation.request,profile)
    assert decision.status==('ready' if change=='valid' else 'misconfigured'),decision
    assert adapter.process_runner.handle is None


@pytest.mark.linux_only
def test_missing_account_receipt_blocks_proposal_publication_even_with_fixture_qualification(tmp_path,monkeypatch):
    """Integrated adapter path: a transport success is insufficient for account mode."""
    from providers.base import PreflightResult
    from providers.codex_cli import CodexCliAdapter
    from providers.proposal import verify_proposal_link
    home,root=account(tmp_path)
    native=Path(sys.executable).resolve()
    monkeypatch.setattr(runtime,'validate_status',lambda *a,**k:{'native_binary':str(native),
        'native_sha256':sha256(native.read_bytes()).hexdigest(),'authority':str(tmp_path/'status')})
    operation=prepared(tmp_path,monkeypatch,qualify=True,managed=True,native_binary=native,
        account_runtime=(home,root,tmp_path/'status'))
    # Stop exactly at transport; this test does not dispatch a managed/native job.
    def transport(**kwargs):
        raise ValueError('simulated missing account completion')
    monkeypatch.setattr(operation.adapter,'_execute_cli',transport)
    from contracts import CancellationToken
    result=operation.gateway.invoke_proposal(operation.request,CancellationToken(),
        selected_target=operation.prepared.selected_target,child_environment=operation.prepared.child_environment)
    assert result.proposal is None and result.raw.adapter_status.value=='misconfigured'
    inputs,source=operation.request.inputs,operation.request.source
    assert inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'proposal-result')) is None
    with pytest.raises(ValueError,match='account_runtime_evidence_missing'):
        verify_proposal_link(inputs,source)


@pytest.mark.linux_only
@pytest.mark.parametrize('outcome',['cancelled','timed_out','uncertain'])
def test_known_unsuccessful_completion_preserves_transport_and_has_no_runtime_receipt(tmp_path,monkeypatch,outcome):
    inputs,source,binding,helper,lock,job,observer=owned(tmp_path,monkeypatch)
    try:
        observer(job,{},1)
        monkeypatch.setattr(runtime,'validate_completion',lambda *a,**k:{'outcome':outcome})
        assert observer.finalize({'outcome':outcome},inputs.authority/'job') is None
        assert inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-receipt')) is None
        failure=inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-disposition'))['payload']
        assert failure['reason']=='managed_'+outcome and failure['accepted'] is False
        with pytest.raises(ValueError): runtime.verify_historical(inputs,source,binding)
    finally: lock.close()


@pytest.mark.linux_only
def test_controller_loss_cannot_recover_by_adopting_a_new_helper(tmp_path,monkeypatch):
    inputs,source,binding,helper,lock,job,observer=owned(tmp_path,monkeypatch)
    observer(job,{},1);lock.close()
    for item in helper.iterdir(): item.unlink()
    helper.rmdir()
    replacement=helper.with_name('codex-arg0NEW');replacement.mkdir(mode=0o700)
    monkeypatch.setattr(runtime,'inventory_helper',lambda *a:pytest.fail('recovery attempted helper adoption'))
    with pytest.raises(ValueError,match='evidence_missing'): runtime.verify_historical(inputs,source,binding)


@pytest.mark.linux_only
def test_wrong_lock_owner_does_not_attribute_helper(tmp_path,monkeypatch):
    import io
    inputs,source,binding,helper,lock,job,observer=owned(tmp_path,monkeypatch)
    original=Path.open
    def opened(path,*args,**kwargs):
        if '/fdinfo/' in str(path):
            with original(path,*args,**kwargs) as stream: text=stream.read()
            return io.StringIO(text.replace(f' {os.getpid()} ',f' {os.getpid()+100000} '))
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',opened)
    try:
        observer(job,{},1)
        assert not observer.observed and observer.failure=='runtime_attribution_unavailable'
    finally: lock.close()


@pytest.mark.linux_only
def test_multiple_owned_locks_are_explicit_bounded_set(tmp_path,monkeypatch):
    inputs,source,binding,helper,lock,job,observer=owned(tmp_path,monkeypatch)
    second=helper.with_name('codex-arg0SECOND');second.mkdir(mode=0o700)
    extra=(second/'.lock').open('w');(second/'.lock').chmod(0o600)
    fcntl.flock(extra,fcntl.LOCK_EX|fcntl.LOCK_NB)
    for name in CODEX_RUNTIME_POLICY['aliases']:(second/name).symlink_to(binding['pinned_binary'])
    try:
        observer(job,{},1)
        assert set(observer.observed)=={str(helper),str(second)} and observer.failure is None
        complete_simulated(inputs,source,binding,job,observer,monkeypatch)
        assert len(runtime.verify_historical(inputs,source,binding)['inventories'])==2
    finally: lock.close();extra.close()
