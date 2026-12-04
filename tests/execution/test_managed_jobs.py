"""Fake manager observations only; actual host probes live under tools/."""
import copy
import json
import os
from pathlib import Path
import pytest
from execution.process import LocalProcessRunner
from execution.process.managed import (FIXED, ManagedJob, ManagedJobError, UserManager,
    boot_id, digest, read_record, terminal_facts, validate_completion, validate_effective,
    validate_identity, write_record)


def evidence(root, *, operation='fake', pid=123, command=None, snapshot=None, source=None):
    root.mkdir(mode=0o700)
    command=command or ['/usr/bin/true']
    launch={'command':command,'cwd':str(root.parent),'environment':{'PATH':'/usr/bin:/bin'},'runtime_seconds':10,'stop_seconds':2}
    nonce='a'*32
    unit='orchid-job-'+operation+'-'+nonce+'.service'
    intent={'version':1,'operation_id':operation,'nonce':nonce,'unit':unit,'launch':launch,
            'launch_sha256':digest(launch),'requested_properties':FIXED,
            'snapshot_id':snapshot,'source_manifest_sha256':source,'recovery_policy':'stop_without_redispatch'}
    identity={'uid':os.getuid(),'boot_id':boot_id(),'invocation_id':'b'*32,
              'pid':pid,'cgroup':'/user.slice/'+unit,'start_monotonic':'100',
              'pgid':pid,'process_start_ticks':99}
    initial={**FIXED,'Id':unit,'LoadState':'loaded','InvocationID':'b'*32,'ExecMainPID':str(pid),
             'ExecMainStartTimestampMonotonic':'100','ControlGroup':identity['cgroup'],
             'RuntimeMaxUSec':'10s','TimeoutStopUSec':'2s','NRestarts':'0',
             'ActiveState':'active','SubState':'running','ExecMainCode':'0','ExecMainExitTimestampMonotonic':'0'}
    terminal={**initial,'ControlGroup':'','SubState':'exited','ExecMainCode':'1',
              'ExecMainStatus':'0','ExecMainExitTimestampMonotonic':'200','Result':'success'}
    receipt={'version':1,'intent_sha256':digest(intent),'identity_sha256':digest(identity),
             'initial_sha256':digest(initial),'identity':identity,'terminal':terminal,'populated':None,
             'teardown_basis':'verified_retained_manager_ExitType_cgroup_terminal','outcome':'succeeded'}
    for name,value in [('intent',intent),('identity',identity),('initial',initial),('completion',receipt)]:
        write_record(root/(name+'.json'),value)
    return intent,identity,initial,receipt


@pytest.mark.linux_only
def test_valid_retained_manager_teardown(tmp_path):
    root=tmp_path/'job'; *_,receipt=evidence(root)
    assert validate_completion(root,operation_id='fake',receipt_sha256=digest(receipt))==receipt


@pytest.mark.linux_only
@pytest.mark.parametrize('seconds,display', [(59,'59s'), (60,'1min'), (90,'1min 30s'), (300,'5min')])
def test_exact_manager_duration_format(tmp_path, seconds, display):
    intent, _, initial, _ = evidence(tmp_path / 'job')
    intent['launch']['runtime_seconds'] = seconds
    initial['RuntimeMaxUSec'] = display
    validate_effective(intent, initial)
    initial['RuntimeMaxUSec'] = 'infinity'
    with pytest.raises(ManagedJobError, match='deadline'):
        validate_effective(intent, initial)


@pytest.mark.linux_only
@pytest.mark.parametrize('property',list(FIXED)+['RuntimeMaxUSec','TimeoutStopUSec','Id','LoadState','NRestarts'])
def test_unsupported_or_ineffective_properties(tmp_path,property):
    intent,_,observed,_=evidence(tmp_path/'job');observed[property]='wrong'
    with pytest.raises(ManagedJobError): validate_effective(intent,observed)


@pytest.mark.linux_only
@pytest.mark.parametrize('field',['InvocationID','ExecMainPID','ExecMainStartTimestampMonotonic','ControlGroup'])
def test_replaced_job_identity(tmp_path,field):
    intent,identity,observed,_=evidence(tmp_path/'job');observed[field]='wrong'
    with pytest.raises(ManagedJobError): validate_identity(intent,identity,observed)


@pytest.mark.linux_only
@pytest.mark.parametrize('mutation',['populated','target_missing','unknown','pgid_only','boot','borrowed','stale','unit','snapshot','cancelled','timeout','uncertain','restart'])
def test_capture_receipt_rejects_missing_stale_borrowed_or_nonterminal(tmp_path,mutation):
    root=tmp_path/'job';intent,identity,initial,receipt=evidence(root)
    expected=digest(receipt)
    if mutation=='populated': receipt['populated']=1
    elif mutation=='target_missing': receipt['terminal']['ExecMainCode']='0'
    elif mutation=='unknown': receipt['terminal']['SubState']='running'
    elif mutation=='pgid_only': receipt['teardown_basis']='original_pgid_empty'
    elif mutation=='boot': receipt['identity']['boot_id']='wrong'
    elif mutation=='borrowed': receipt['terminal']['InvocationID']='c'*32
    elif mutation=='stale': receipt['initial_sha256']='d'*64
    elif mutation=='unit': receipt['terminal']['Id']='other.service'
    elif mutation=='snapshot': intent['snapshot_id']='different'
    elif mutation=='restart': receipt['terminal']['NRestarts']='1'
    else: receipt['outcome']=mutation
    # Even a refreshed outer digest cannot repair invalid terminal/binding facts.
    (root/'completion.json').write_text(json.dumps(receipt));(root/'intent.json').write_text(json.dumps(intent))
    with pytest.raises(ManagedJobError): validate_completion(root,operation_id='fake',receipt_sha256=digest(receipt))
    with pytest.raises(ManagedJobError): validate_completion(root,operation_id='other',receipt_sha256=expected)


@pytest.mark.linux_only
def test_target_zero_with_child_is_not_terminal(tmp_path):
    _,_,initial,receipt=evidence(tmp_path/'job')
    observed={**receipt['terminal'],'SubState':'running'}
    with pytest.raises(ManagedJobError,match='populated'): terminal_facts(observed,1)
    with pytest.raises(ManagedJobError): terminal_facts(observed,None)


def test_manager_unavailable_reserves_no_redispatch(tmp_path):
    class Unavailable:
        calls=0
        def show(self): raise ManagedJobError('manager_unavailable')
        def create(self,*args): self.calls+=1
    manager=Unavailable();root=tmp_path/'job'
    args=dict(operation_id='fake',environment={'PATH':'/usr/bin:/bin'},cwd=str(tmp_path))
    with pytest.raises(ManagedJobError): ManagedJob(root,manager=manager).start(['/usr/bin/true'],**args)
    assert (root/'intent.json').exists() and manager.calls==0
    with pytest.raises(FileExistsError): ManagedJob(root,manager=manager).start(['/usr/bin/true'],**args)
    assert manager.calls==0


@pytest.mark.linux_only
def test_explicit_launcher_argv_and_environment(tmp_path):
    intent,*_=evidence(tmp_path/'job');calls=[]
    manager=UserManager();manager.call=lambda argv:calls.append(argv) or ''
    manager.create(intent,tmp_path/'job')
    argv=calls[0];index=argv.index('/usr/bin/env')
    assert argv[index:index+6]==['/usr/bin/env','-i','PATH=/usr/bin:/bin','/usr/bin/python3','-I',str(Path(__import__('execution.process.managed',fromlist=['x']).__file__).with_name('managed_launcher.py'))]
    assert '--scope' not in argv and not any('Delegate=yes' in arg for arg in argv)
    assert '--property=ExitType=cgroup' in argv and '--property=Restart=no' in argv


@pytest.mark.parametrize('name',['','../job','bad.service','space here','a'*65])
def test_invalid_operation_name(tmp_path,name):
    with pytest.raises(ManagedJobError): ManagedJob(tmp_path/'job').start(['/usr/bin/true'],operation_id=name,environment={'PATH':'/usr/bin:/bin'},cwd=str(tmp_path))
    assert not (tmp_path/'job').exists()


@pytest.mark.linux_only
def test_recovery_never_redispatches_or_trusts_changed_identity(tmp_path):
    root=tmp_path/'job';intent,identity,_,_=evidence(root)
    class NeverCalled:
        def __getattr__(self,name): raise AssertionError('manager called before evidence verified')
    with pytest.raises(ManagedJobError,match='recovery_evidence_mismatch'):
        ManagedJob.recover(root,intent_sha256='0'*64,identity_sha256=digest(identity),manager=NeverCalled())
    with pytest.raises(ManagedJobError,match='terminal_already_recorded'):
        ManagedJob.recover(root,intent_sha256=digest(intent),identity_sha256=digest(identity),manager=NeverCalled())


@pytest.mark.linux_only
@pytest.mark.parametrize('outcome',['cancelled','timed_out','uncertain'])
def test_cleanup_preserves_original_outcome(tmp_path,outcome):
    root=tmp_path/'job';intent,identity,initial,receipt=evidence(root)
    # Keep fake observations separate from any host exercise.
    (root/'completion.json').unlink()
    intent['created_at']='2026-09-08T00:00:00+00:00'
    class Manager:
        stopped=[]
        def stop(self,unit): self.stopped.append(unit)
    job=ManagedJob(root,manager=Manager());job.intent=intent;job.identity=identity
    terminal=receipt['terminal']
    if outcome=='timed_out': terminal['Result']='timeout'
    else: write_record(root/'stop-intent.json',{'outcome':outcome})
    job.observe=lambda:(terminal,None)
    result=job.wait()
    assert result['outcome']==outcome
    assert job.manager.stopped==[intent['unit']]
    assert read_record(root/'process.json')['pid']==identity['pid']


@pytest.mark.linux_only
def test_recovery_stops_only_known_job_without_restart(tmp_path):
    root=tmp_path/'job';intent,identity,_,receipt=evidence(root)
    (root/'completion.json').unlink()
    intent['created_at']='2026-09-08T00:00:00+00:00'
    (root/'intent.json').write_text(json.dumps(intent))
    calls=[]
    class Reference:
        def close(self): calls.append('unref')
    class Manager:
        def reference(self,unit): calls.append(('ref',unit));return Reference()
        def show(self,unit): calls.append(('show',unit));return receipt['terminal']
        def stop(self,unit): calls.append(('stop',unit))
    result=ManagedJob.recover(root,intent_sha256=digest(intent),identity_sha256=digest(identity),manager=Manager())
    assert result['outcome']=='uncertain'
    assert all(item=='unref' or item[1]==intent['unit'] for item in calls)
    assert 'unref'==calls[-1]


@pytest.mark.linux_only
def test_missing_receipt_cannot_use_process_group_observation(tmp_path):
    root=tmp_path/'job';*_,receipt=evidence(root)
    (root/'completion.json').unlink()
    write_record(root/'pgid.json',{'empty':True,'exit_code':0})
    with pytest.raises(OSError): validate_completion(root,operation_id='fake',receipt_sha256=digest(receipt))


def test_intent_and_reservation_precede_create_and_bad_property_never_releases(tmp_path):
    root=tmp_path/'job';calls=[]
    class Reference:
        def close(self): calls.append('unref')
    class Manager:
        def show(self,unit=None): return {'Version':'fake'} if unit is None else {'Type':'simple'}
        def create(self,intent,path):
            assert read_record(path/'intent.json')==intent
            assert (path.parent/'.orchid-managed-fake.json').exists()
            assert calls==['bound'] and not (path/'release').exists()
            write_record(path/'launcher-ready.json',{'pid':123,'pgid':123,'cgroup':'0::/fake\n'})
            calls.append(('create',intent['unit']));return ''
        def reference(self,unit):return Reference()
        def stop(self,unit):calls.append(('stop',unit))
    with pytest.raises(ManagedJobError,match='required_property_ineffective'):
        ManagedJob(root,manager=Manager()).start(['/usr/bin/true'],operation_id='fake',
            environment={'PATH':'/usr/bin:/bin'},cwd=str(tmp_path),on_intent=lambda *_:calls.append('bound'))
    assert not (root/'release').exists() and not (root/'completion.json').exists()
    assert calls[1][1]==calls[2][1] and calls[-1]=='unref'
    # Changing only the output directory cannot redispatch the operation in this namespace.
    with pytest.raises(FileExistsError):
        ManagedJob(tmp_path/'another',manager=Manager()).start(['/usr/bin/true'],operation_id='fake',
            environment={'PATH':'/usr/bin:/bin'},cwd=str(tmp_path))
    assert len(calls)==4


@pytest.mark.linux_only
def test_partial_launch_without_identity_has_no_recovery_authority(tmp_path):
    root=tmp_path/'job';intent,identity,_,_=evidence(root)
    (root/'identity.json').unlink()
    with pytest.raises(OSError):
        ManagedJob.recover(root,intent_sha256=digest(intent),identity_sha256=digest(identity))


@pytest.mark.linux_only
def test_retained_terminal_pairs_and_signalled_success_rejected(tmp_path):
    root=tmp_path/'job';*_,receipt=evidence(root)
    receipt['terminal']['ActiveState']='inactive'
    with pytest.raises(ManagedJobError):terminal_facts(receipt['terminal'],0)
    receipt['terminal']['ActiveState']='active'
    receipt['terminal']['ExecMainCode']='2'
    (root/'completion.json').write_text(json.dumps(receipt))
    with pytest.raises(ManagedJobError,match='not_successful'):
        validate_completion(root,operation_id='fake',receipt_sha256=digest(receipt))


@pytest.mark.linux_only
def test_private_creation_mask_requested_and_verified(tmp_path):
    intent,_,observed,_=evidence(tmp_path/'job')
    intent['launch']['creation_mask']='0077'
    calls=[];manager=UserManager();manager.call=lambda argv:calls.append(argv) or ''
    manager.create(intent,tmp_path/'job')
    assert '--property=UMask=0077' in calls[0]
    for actual in (None,'0002','0022'):
        observed['UMask']=actual
        with pytest.raises(ManagedJobError,match='creation_mask'):validate_effective(intent,observed)
    observed['UMask']='0077';validate_effective(intent,observed)


@pytest.mark.linux_only
def test_changed_creation_mask_invalidates_receipt(tmp_path):
    root=tmp_path/'job';intent,_,_,receipt=evidence(root)
    intent['launch']['creation_mask']='0077'
    (root/'intent.json').write_text(json.dumps(intent))
    with pytest.raises(ManagedJobError):validate_completion(root,operation_id='fake',receipt_sha256=digest(receipt))
    with pytest.raises(ManagedJobError,match='creation_mask'):
        ManagedJob(tmp_path/'second').start(['/usr/bin/true'],operation_id='second',
            environment={'PATH':'/usr/bin:/bin'},cwd=str(tmp_path),creation_mask='0002')


def test_launcher_mask_must_match_private_service_request(tmp_path):
    class Reference:
        def close(self):pass
    class Manager:
        stopped=[]
        def show(self):return {'Version':'fake'}
        def create(self,intent,root):
            write_record(root/'launcher-ready.json',{'creation_mask':'0002'})
            return ''
        def reference(self,unit):return Reference()
        def stop(self,unit):self.stopped.append(unit)
    manager=Manager();root=tmp_path/'job'
    with pytest.raises(ManagedJobError,match='launcher_creation_mask_mismatch'):
        ManagedJob(root,manager=manager).start(['/usr/bin/true'],operation_id='private',
            environment={'PATH':'/usr/bin:/bin'},cwd=str(tmp_path),creation_mask='0077')
    assert not (root/'release').exists() and not (root/'completion.json').exists()
    assert manager.stopped==[read_record(root/'intent.json')['unit']]
