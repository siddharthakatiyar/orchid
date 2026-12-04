"""C4 public gates with explicitly simulated native observations; no generation."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

import pytest

from config import load_configuration, build_resolved_control_plane_config
from execution.candidate_demo import prepare_candidate_fixture
from execution.candidate_layout import bind_native_proof, PATHS
from execution.candidate_proposal import prepare_candidate_proposal, dry_run_candidate_proposal
from execution.process.managed import digest, write_record, read_record
from providers import codex_trial_authorization as trial
from providers import codex_status_wrapper
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_launch import REVIEWED_CODEX, REVIEWED_CODEX_SHA256
from providers.codex_proposal import build_candidate_profile, build_proposal_prompt
from providers.codex_qualification import managed_proposal_code_binding
from tests.execution.test_managed_jobs import evidence as job_evidence
from tests.providers.test_second_writer_trial import second_fixture
from tests.providers.test_restricted_trial_authorization import intercept, invoke
from tools import run_restricted_candidate as driver


@pytest.fixture(autouse=True)
def fake_host_launch_observation(monkeypatch):
    # These current scaffold records use the real qualified native identity.
    # Observe the host launch binding so the unchanged qualification gate can
    # validate it; native dispatch remains intercepted by the existing fixture.
    from providers.codex_launch import observe_parent_launch
    monkeypatch.setattr('providers.codex_qualification.observe_parent_launch', observe_parent_launch)


def simulated_policy_proofs(root, binary, profile):
    """Generated observation records tested by unmodified policy validators."""
    root.mkdir(mode=0o700)
    jobs=root/'jobs';jobs.mkdir(mode=0o700)
    manifests=root/'manifests';manifests.mkdir(mode=0o700)
    wrapper=root/'wrapper.py';wrapper.write_text('# simulated process boundary\n');wrapper.chmod(0o600)
    binding={'operation_id':'retirement','snapshot_id':'simulated','source_sha256':'simulated',
             'pinned_binary':str(binary),'pinned_sha256':sha256(binary.read_bytes()).hexdigest()}
    job=jobs/'retirement'
    intent,identity,_,receipt=job_evidence(job,operation='retirement',snapshot='simulated',source='simulated',
        command=['/usr/bin/python3','-I','-S',str(wrapper)])
    observation={'pid':123,'native_executable':str(binary),'managed_identity_sha256':digest(identity),
        'managed_intent_sha256':digest(intent),'binding_sha256':digest(binding),
        'inventory':{'findings':[],'helper':{'path':str(root/'simulated-helper')}}}
    write_record(manifests/'candidate-v1-retirement-account-runtime-observation-0.json',observation)
    events=[{'initialized':True,'turns':0,'native_pid':123},{'orderly_stdio_eof':True,'native_exit':0}]
    (job/'stdout.log').write_text(''.join(json.dumps(e)+'\n' for e in events));(job/'stdout.log').chmod(0o600)
    toolroot=Path(__file__).resolve().parents[2]/'tools'
    sibling=[[name] for name in ('codex-arg0SIBLING','.lock','apply_patch','applypatch','codex-execve-wrapper','codex-linux-sandbox')]
    proof={'version':1,'generated_account':True,'model_calls':0,'provider_dispatches':0,
        'native_sha256':binding['pinned_sha256'],'command':[str(binary),'exec-server','--listen','stdio://','--strict-config'],
        'code_binding':managed_proposal_code_binding(),'proof_tool_sha256':sha256((toolroot/'probe_native_retirement.py').read_bytes()).hexdigest(),
        'authority_scan':{'findings':[]},'locked_generated_sibling_preserved':True,
        'generated_sibling_before':sibling,'generated_sibling_after':sibling,'binding':binding,
        'managed_root':str(job),'completion_sha256':digest(receipt),'events':events,'observations':[observation],
        'helper_present_after_completion':{str(root/'simulated-helper'):False}}
    retirement=root/'retirement.json';write_record(retirement,proof)
    commands=[]
    for i in range(2):
        job=jobs/f'scaffold{i}'
        *_,receipt=job_evidence(job,operation=f'scaffold{i}',command=[str(REVIEWED_CODEX),'sandbox','-C','simulated'])
        events={'native_edit_positive':True,'denials':[{'operation':n+'/'+op,'exit_code':1} for n in PATHS for op in
            ('file','mkdir','remove','rename','replace-file','replace-link','external-link','native-apply-patch')]}
        cwd = Path(read_record(job/'intent.json')['launch']['cwd'])
        events['mounts'] = [f'1 0 0:1 / {cwd/name} ro - tmpfs tmpfs ro' for name in PATHS]
        for denied in events['denials']:
            if denied['operation'].endswith('/native-apply-patch'):
                target = str(cwd/denied['operation'].split('/')[0]/'config')
                denied.update(write_target=target, read_only_mount=True,
                    native_error='Failed to write file '+target)
        write_record(job/'stdout.log',events)
        commands.append({'managed_root':str(job),'completion_sha256':digest(receipt),'events':events,'projected_directories':[]})
    job=jobs/'filesystem';*_,receipt=job_evidence(job,operation='filesystem')
    events={'operations':[{'label':'positive-'+op,'allowed':True} for op in ('write','mkdir','remove')]+
        [{'label':n+'/'+op,'allowed':False,'error_kind':'Permission denied'} for n in PATHS for op in ('write','mkdir','remove','replace')],
        'native_exit':0,'inference_calls':0}
    events['operations'].extend({'label':'positive-temp-'+name,'allowed':True} for name in
        ('write','read','mkdir','nested','copy','copy-read','remove-direct','remove-copied',
         'remove-nested/child','remove-nested'))
    events['operations'].extend({'label':f'temp-boundary-{i}/read','allowed':False,
        'error_kind':'Permission denied'} for i in range(7))
    write_record(job/'stdout.log',events)
    layout=root/'layout.json'
    write_record(layout,{'version':1,'prepared_temp':True,'native_binary':str(REVIEWED_CODEX),
        'native_sha256':REVIEWED_CODEX_SHA256,'model_calls':0,'provider_dispatches':0,
        'runtime_inventory':{'findings':[]},'authority_scan':{'findings':[]},'commands':commands,
        'code_binding':managed_proposal_code_binding(),'policy_sha256':profile.policy_sha256,
        'proof_tools':{n:sha256((toolroot/n).read_bytes()).hexdigest() for n in ('probe_candidate_scaffolds.py','probe_native_filesystem.py','probe_invocation_tmpdir.py')},
        'filesystem_helper':{'managed_root':str(job),'completion_sha256':digest(receipt),'events':events,
            'command':[str(REVIEWED_CODEX),'exec-server','--listen','stdio://','--strict-config']}})
    return retirement,layout


def third_fixture(tmp_path, monkeypatch, *, issue=True):
    first,second,profile,proofs,_=second_fixture(tmp_path,monkeypatch)
    intercept(monkeypatch,second,profile);invoke(second)
    baseline={str(p):p.read_bytes() for root in (trial.CONTROLLER_ROOT,trial.SECOND_TRIAL_ROOT) for p in root.iterdir()}
    monkeypatch.setattr(trial,'THIRD_TRIAL_ROOT',tmp_path/'controller/third-fixed-approval')
    binary=second.adapter.engine_config.binary_path
    monkeypatch.setattr(codex_status_wrapper,'NATIVE_BINARY',binary)
    monkeypatch.setattr(codex_status_wrapper,'NATIVE_SHA256',sha256(binary.read_bytes()).hexdigest())
    retirement,layout=simulated_policy_proofs(tmp_path/'policy-proofs',binary,profile)
    inputs,source=prepare_candidate_fixture(tmp_path/'third',operation_id='trial-three',mount_scaffolds=True)
    bind_native_proof(inputs,source,layout)
    resolved=build_resolved_control_plane_config(load_configuration(driver.THIRD_TRIAL_CONFIGURATION,
        environment={},runtime_override_path=None),reload_generation=0)
    qualification=inputs.authority/'qualification.json';write_record(qualification,read_record(second.adapter.engine_config.qualification_path))
    operation=prepare_candidate_proposal(inputs=inputs,source=source,resolved=resolved,
        engine_config=replace(second.adapter.engine_config,qualification_path=qualification),
        capabilities=second.adapter.capabilities,managed=True,runtime_mode='persistent_account_v1',
        account_status_authority=tmp_path/'status',runtime_retirement_evidence=retirement)
    scratch=CodexInvocationScratch.create(scratch_base=operation.adapter.engine_config.scratch_base_path,
        invocation_id='profile',worktree_path=Path(source.directory))
    profile=build_candidate_profile(source=source,scratch=scratch,runtime_paths=(binary,))
    if issue:operation=trial.provision_third_trial(operation,profile,account_proofs=proofs)
    return first,second,operation,profile,proofs,baseline


@pytest.mark.linux_only
def test_third_public_dispatch_binds_both_policies_and_preserves_old_scopes(tmp_path,monkeypatch):
    first,second,op,profile,proofs,baseline=third_fixture(tmp_path,monkeypatch)
    for _ in range(3):assert dry_run_candidate_proposal(op).status=='ready'
    assert not (trial.THIRD_TRIAL_ROOT/'reservation.json').exists()
    for old in (first,second):assert dry_run_candidate_proposal(old).status!='ready' and invoke(old).proposal is None
    grant=read_record(trial.THIRD_TRIAL_ROOT/'authorization.json')
    assert grant['binding']['limits']['timeout_seconds']==180
    selected=grant['binding']['compatibility']
    assert selected['runtime_policy']['policy']=='account-native-retirement/v2'
    assert selected['layout_policy']=='candidate-empty-mount-scaffolds/v1'
    prompt=build_proposal_prompt(op.request).decode()
    assert 'The source payload has no initialized Git repository.' in prompt
    assert 'mount scaffolds. Do not modify, populate, remove, rename or repair them.' in prompt
    assert '/usr/bin/python3' in prompt and 'names = (' not in prompt
    calls=intercept(monkeypatch,op,profile);invoke(op)
    assert len(calls)==1 and not read_record(trial.THIRD_TRIAL_ROOT/'disposition.json')['allowance_reusable']
    loaded=trial.load_restricted_trial_authorization(third_trial=True)
    invoke(replace(op,request=replace(op.request,authorization=loaded)))
    assert len(calls)==1
    assert {p:Path(p).read_bytes() for p in baseline}==baseline
    with pytest.raises((ValueError,OSError)):trial.provision_third_trial(op,profile,account_proofs=proofs)


@pytest.mark.linux_only
def test_concurrent_third_issuance(tmp_path,monkeypatch):
    _,_,op,profile,proofs,_=third_fixture(tmp_path,monkeypatch,issue=False)
    def issue(_):
        try:return trial.provision_third_trial(op,profile,account_proofs=proofs)
        except (ValueError,OSError):return None
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(issue,range(2)))
    winners=[r for r in results if r is not None]
    assert len(winners)==1 and dry_run_candidate_proposal(winners[0]).status=='ready'


@pytest.mark.linux_only
@pytest.mark.parametrize('mutation',['runtime','runtime-proof','layout','layout-proof','budget','stop','scope','caller'])
def test_third_policy_loss_blocks_public_path(tmp_path,monkeypatch,mutation):
    _,_,op,profile,_,_=third_fixture(tmp_path,monkeypatch)
    inputs,source=op.request.inputs,op.request.source
    if mutation=='runtime':op.adapter.process_runner.runtime_binding.pop('retirement_policy')
    elif mutation=='runtime-proof':Path(op.adapter.process_runner.runtime_binding['retirement_policy']['proof']['path']).unlink()
    elif mutation in ('layout','layout-proof'):
        key='source-layout' if mutation=='layout' else 'source-layout-qualification'
        Path(inputs.store.get_artifact(inputs._artifact_id(source.operation_id,key))['path']).unlink()
    elif mutation=='budget':op.adapter.selected_target=replace(op.adapter.selected_target,timeout_seconds=90)
    elif mutation=='stop':inputs.store.set_control_mode('STOPPED')
    elif mutation=='scope':op=replace(op,request=replace(op.request,authorization=replace(op.request.authorization,third_trial=False)))
    else:op=replace(op,request=replace(op.request,authorization=trial.RestrictedTrialAuthorization(op.request.authorization.record_sha256,third_trial=True)))
    calls=intercept(monkeypatch,op,profile) if mutation not in ('scope','caller') else []
    assert dry_run_candidate_proposal(op).status!='ready'
    assert invoke(op).proposal is None and not calls
    assert not (trial.THIRD_TRIAL_ROOT/'reservation.json').exists()


def test_third_configuration_preserves_second_settings():
    assert driver.THIRD_TRIAL_CONFIGURATION.read_bytes()==driver.SECOND_TRIAL_CONFIGURATION.read_bytes()


@pytest.mark.parametrize('blocker',['existing-scope','uncommitted','missing-offline-proof','wrong-config','missing-runtime','missing-layout'])
def test_third_driver_blocks_before_source_or_grant(tmp_path,monkeypatch,blocker):
    scope=tmp_path/'controller';monkeypatch.setattr(driver,'THIRD_TRIAL_ROOT',scope)
    if blocker=='existing-scope':scope.mkdir()
    def head(_):
        if blocker=='uncommitted':raise ValueError('implementation_commit_or_clean_tree_required')
    monkeypatch.setattr(driver,'verify_implementation_head',head)
    monkeypatch.setattr(driver,'prepare_candidate_fixture',lambda *a,**k:pytest.fail('must stop before preparation'))
    with pytest.raises(ValueError):
        driver.prepare(tmp_path/'fresh',tmp_path/'wrong' if blocker=='wrong-config' else driver.THIRD_TRIAL_CONFIGURATION,
            tmp_path/'transport',[],account_home=tmp_path/'home',account_root=tmp_path/'account',
            status_authority=tmp_path/'status',third_trial=True,implementation_head='a'*40,
            retirement_proof=None if blocker=='missing-runtime' else tmp_path/'runtime-proof',
            layout_proof=None if blocker=='missing-layout' else tmp_path/'layout-proof')


@pytest.mark.linux_only
@pytest.mark.parametrize('cancel_at',['before-invoke','before-release','concurrent'])
def test_third_cancellation_and_concurrent_gateway(tmp_path,monkeypatch,cancel_at):
    import threading
    from contracts import CancellationToken
    _,_,op,profile,_,_=third_fixture(tmp_path,monkeypatch)
    token=CancellationToken()
    if cancel_at=='before-invoke':
        calls=intercept(monkeypatch,op,profile);token.cancel();invoke(op,token)
        assert not calls and not (trial.THIRD_TRIAL_ROOT/'reservation.json').exists()
    elif cancel_at=='before-release':
        calls=intercept(monkeypatch,op,profile,cancel=token);invoke(op,token)
        assert len(calls)==1 and not (trial.THIRD_TRIAL_ROOT/'release-authorized.json').exists()
        assert not read_record(trial.THIRD_TRIAL_ROOT/'disposition.json')['allowance_reusable']
    else:
        entered,released=threading.Event(),threading.Event()
        # This fixture now validates the real 1.25 GB artifact at each gate.
        # Bound synchronization separately from the production job timeouts.
        calls=intercept(monkeypatch,op,profile,gate=(entered,released),gate_timeout=120)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(invoke,op)
            assert entered.wait(120)
            second=pool.submit(invoke,op)
            assert second.result(timeout=120).proposal is None
            released.set();first.result(timeout=120)
        assert len(calls)==1
