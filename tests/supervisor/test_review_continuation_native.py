"""Fresh FAKE reviewer lifecycle using installed native OpenCode and contained tests.

All authority/account observations here are synthetic and confined to the new
fixture. The real adapter, gateway, snapshot, prompt, parser, review ingestion,
managed native process and exact integration implementation are exercised.
"""
from datetime import UTC,datetime,timedelta
from pathlib import Path
import json
import os
import tempfile
from types import MethodType

import pytest
from ruamel.yaml import YAML
from config import AdapterCapabilityView,build_ready_availability_view,build_resolved_control_plane_config,load_configuration
from contracts import WorkerOutput
from execution.process.managed import write_record,read_record
from providers.opencode_review_transport import OneUseGate
from supervisor.opencode_review import IndependentReviewContinuation
from tools.probe_supervisor_candidate import prepare
from tools.run_independent_review import compose,CONFIG

pytestmark = pytest.mark.linux_only


def fake_stream(output):
    chunks=[{'id':'FAKE-response','object':'chat.completion.chunk','created':1,'model':'deepseek-flash',
        'choices':[{'index':0,'delta':{'role':'assistant','content':json.dumps(output)},'finish_reason':None}]},
        {'id':'FAKE-response','object':'chat.completion.chunk','created':1,'model':'deepseek-flash',
        'choices':[{'index':0,'delta':{},'finish_reason':'stop'}],
        'usage':{'prompt_tokens':100,'completion_tokens':50,'total_tokens':150}}]
    return (''.join('data: '+json.dumps(c)+'\n\n' for c in chunks)+'data: [DONE]\n\n').encode()


@pytest.mark.parametrize('response_kind',['approve','copied_changes','reject'])
def test_FAKE_native_blocked_review_continuation(monkeypatch,response_kind):
    import providers.opencode_review as adapter
    import supervisor.opencode_review as continuation
    import http.client
    def no_external(*a,**kw):raise AssertionError('external API request forbidden in D4.1')
    monkeypatch.setattr(http.client,'HTTPSConnection',no_external)
    parent=Path(tempfile.mkdtemp(prefix='d42-'+response_kind[:3]+'-',dir=os.environ.get('ORCHID_NATIVE_TEST_ROOT',str(Path.home()))))
    root=parent/'fixture'
    transport=Path(os.environ.get('ORCHID_TRANSPORT_EVIDENCE_ROOT',str(Path.home()/'.orchid-combined-20260923/final/ordinary/transport')))
    supervisor,task=prepare(root,transport)
    route=supervisor.offline_candidate
    writer_calls=[]
    writer_factory=route.operation_factory
    def counted_writer(*args):
        writer_calls.append(args[1].operation_id)
        return writer_factory(*args)
    route.operation_factory=counted_writer
    yaml=YAML(typ='safe');document=yaml.load(root/'offline.yaml');approved=yaml.load(CONFIG)
    document['roles']['standard_reviewer']=approved['roles']['standard_reviewer']
    document['engines']['opencode']=approved['engines']['opencode']
    document['providers']['deepseek_primary']=approved['providers']['deepseek_primary']
    document['models']['deepseek_general']=approved['models']['deepseek_general']
    document['projects']['entries'][task['project_id']]['provider_allowlist'].append('deepseek_primary')
    config=root/'FAKE-review.yaml';yaml.dump(document,config)
    service=supervisor.configured_execution
    service.resolved=build_resolved_control_plane_config(load_configuration(config,environment={},runtime_override_path=None),reload_generation=0)
    service.adapter_capabilities=AdapterCapabilityView(frozenset({'codex_cli_v1','opencode_v1'}))
    service.availability=build_ready_availability_view(service.resolved.config,service.adapter_capabilities)
    service.composition=compose(service.resolved)
    route.review_root=root/'FAKE-review'
    route.qualification=root/'FAKE-qualification'
    route.account_status=root/'FAKE-account-status.json'
    route.owner_authority=root/'FAKE-authority.json'
    write_record(route.owner_authority,{'simulation':True,'real_calls_authorized':0})
    fake_account={'simulation':True,'account':'NO-REAL-CREDENTIALS'}
    write_record(route.account_status,{'account':fake_account,'model':'deepseek-flash','eligible':True,
        'generation_calls':0,'expires_at':(datetime.now(UTC)+timedelta(hours=1)).isoformat()})
    grant=root/'synthetic-review-authority'
    for module in (adapter,continuation):
        monkeypatch.setattr(module,'GRANT_ROOT',grant)
        monkeypatch.setattr(module,'account_identity',lambda:(fake_account,'FAKE-NOT-A-KEY'))
        monkeypatch.setattr(module,'verify_qualification',lambda path:'FAKE-qualification-only')
        monkeypatch.setattr(module,'TASK',task['task_id'])
        monkeypatch.setattr(module,'EXECUTION','review-'+task['task_id']+'-1')
    def synthetic_authority(binding):
        grant.mkdir(mode=0o700)
        write_record(grant/'authorization.json',{'binding':binding,'simulation':True,'real_calls_authorized':0})
    monkeypatch.setattr(continuation,'issue_review_authorization',synthetic_authority)
    supplied={};calls=[]
    class FakeGate(OneUseGate):
        def __init__(self,*a,**kw):
            def exchange(body,key,timeout):
                assert key=='FAKE-NOT-A-KEY';calls.append('FAKE')
                return 200,'text/event-stream',fake_stream(supplied['output'])
            super().__init__(*a,**kw,exchange=exchange)
    monkeypatch.setattr(adapter,'OneUseGate',FakeGate)
    original_selection=route.validate_selection
    def selection(self,owner,ticket,prepared,worker):
        if worker.role!='review':return original_selection(owner,ticket,prepared,worker)
        for module in (adapter,continuation):monkeypatch.setattr(module,'CANDIDATE',worker.candidate_sha)
        output=WorkerOutput(worker.execution_id,task['task_id'],'review','completed',
            'FAKE transport review; no external model invocation.',input_sha=worker.candidate_sha,head_sha=worker.candidate_sha).to_dict()
        if supplied.get('phase', 'initial') == 'initial' or response_kind=='copied_changes':
            output['changed_files']=['greeting.py','test_greeting.py'];output['commit_shas']=[worker.candidate_sha]
        if supplied.get('phase') == 'continuation' and response_kind=='reject':
            # An injected finding tests verdict derivation, not a claim about this good candidate.
            output['findings']=[{'contract_version':'1','finding_id':'FAKE-major','task_id':task['task_id'],
                'review_execution_id':worker.execution_id,'candidate_sha':worker.candidate_sha,'severity':'major',
                'blocking':True,'category':'correctness','file':'greeting.py','line':1,
                'summary':'FAKE injected defect for rejection test','evidence':'Synthetic negative evidence',
                'required_change':'Correct the synthetic defect','acceptance_test':'Synthetic regression case'}]
        supplied['output']=output
        return IndependentReviewContinuation.validate_selection(self,owner,ticket,prepared,worker)
    route.validate_selection=MethodType(selection,route)
    route.review_evidence=MethodType(IndependentReviewContinuation.review_evidence,route)
    from supervisor.review_continuation import authorize_review_continuation
    from supervisor.supervisor import TruthSliceSupervisor
    import uuid
    outcome=supervisor.run(task)
    assert outcome.state == 'BLOCKED'
    store=supervisor.store
    original_rows=store.list_executions(task['task_id'])
    assert original_rows[-1]['status'] == 'invalid_output'
    original_grant={p.name:p.read_bytes() for p in grant.iterdir() if p.is_file()}
    implementation=original_rows[0]
    contributor=service.contributor_from_execution(implementation)
    candidate=implementation['output_sha']
    from supervisor.review_continuation import inspect_candidate
    from execution.candidate import CandidateError
    with pytest.raises(CandidateError,match='prior_execution_ineligible'):
        inspect_candidate(supervisor,task,'f'*40)
    op=implementation['metadata']['configuration_snapshot']['execution_id']
    authority=route.root/op/'authority'
    manifest=authority/'manifests'/('candidate-v1-'+op+'-admission.json')
    missing=manifest.with_suffix('.withheld')
    manifest.rename(missing)
    try:
        with pytest.raises((CandidateError,OSError,ValueError)):
            inspect_candidate(supervisor,task,candidate)
        assert not manifest.exists()  # Read-only reopening cannot repair authority.
    finally:
        missing.rename(manifest)
    source=route.root/op/'editable'
    withheld=source.with_name('withheld-original-source')
    source.rename(withheld)
    try:
        with pytest.raises((CandidateError,OSError,ValueError)):
            inspect_candidate(supervisor,task,candidate)
        assert not source.exists()  # Audit bytes cannot replace inode-bound source.
    finally:
        withheld.rename(source)
    auth={'mode':'review_only/v1','purpose':'operator_review_continuation','authorization_id':uuid.uuid4().hex,'reason':'FAKE operator continuation',
        'task_id':task['task_id'],'candidate_sha':candidate,'expected_version':store.get_task(task['task_id'])['version'],
        'failed_review_id':original_rows[-1]['id'],'contributor_snapshot_id':contributor.snapshot_id,
        'contributor_group':contributor.independence_group,'provider':'deepseek_primary','model':'deepseek-flash',
        'reviewer_group':'deepseek_primary_organization','maximum_review_calls':1,'implementation_calls':0,'retries':0,
        'expires_at':(datetime.now(UTC)+timedelta(hours=1)).isoformat(),'simulation':True}
    owner=root/'operator-continuation.json';write_record(owner,auth)
    for stage in ('before_authorization','authorization'):
        with pytest.raises(RuntimeError, match='injected'):
            authorize_review_continuation(supervisor,task,authorization_path=owner,interrupt_after=stage)
        assert store.get_task(task['task_id'])['state']=='BLOCKED'
        assert calls==['FAKE']
    with pytest.raises(RuntimeError, match='injected'):
        authorize_review_continuation(supervisor,task,authorization_path=owner,interrupt_after='transition')
    action=authorize_review_continuation(supervisor,task,authorization_path=owner)
    assert store.get_task(task['task_id'])['state']=='REVIEW'
    assert action['details']['review_execution_id'] != original_rows[-1]['external_id']
    # Separate synthetic native grant authority, through the actual issuer, only
    # below this disposable fixture. Never use the live grant parent.
    route.grant_parent=root/'synthetic-continuation-grants';route.grant_parent.mkdir(mode=0o700)
    route.review_root=parent/'r'  # Keep the native Unix-socket address below 108 bytes.
    route.owner_authority=root/'synthetic-native-owner.json'
    write_record(route.owner_authority,dict(auth,purpose='native_review_grant',api_billing_approved=True,
        execution_id=action['details']['review_execution_id'],continuation_id=action['idempotency_key']))
    supplied['phase']='continuation'
    # Restart with the persisted store and route. Writer adapter/factory is still
    # present, so the durable dispatch restriction (not missing composition) matters.
    supervisor=TruthSliceSupervisor(store,supervisor.repo_path,supervisor.artifact_root,
        configured_execution=service,offline_candidate=route)
    class Crash(BaseException):
        pass
    recovery=[]
    def restart():
        return TruthSliceSupervisor(store,supervisor.repo_path,supervisor.artifact_root,
            configured_execution=service,offline_candidate=route)
    def next_authority():
        nonlocal auth, owner, action, supervisor
        last=store.list_executions(task['task_id'])[-1]
        auth=dict(auth,authorization_id=uuid.uuid4().hex,failed_review_id=last['id'],
            expected_version=store.get_task(task['task_id'])['version'])
        owner=root/(auth['authorization_id']+'.json');write_record(owner,auth)
        action=authorize_review_continuation(supervisor,task,authorization_path=owner)
        route.owner_authority=root/(auth['authorization_id']+'-native.json')
        write_record(route.owner_authority,dict(auth,purpose='native_review_grant',api_billing_approved=True,
            execution_id=action['details']['review_execution_id'],continuation_id=action['idempotency_key']))
    if response_kind=='approve':
        for fault in ('snapshot','reservation','uncertain_dispatch','terminal_before_ingestion'):
            old_calls=len(calls)
            with monkeypatch.context() as patch:
                if fault=='snapshot':
                    original=service.prepare_invocation
                    def crash(*a,**kw):
                        original(*a,**kw)
                        raise Crash()
                    patch.setattr(service,'prepare_invocation',crash)
                elif fault=='reservation':
                    original=adapter.write_record
                    def crash(path,data):
                        original(path,data)
                        if Path(path).name=='reservation.json':raise Crash()
                    patch.setattr(adapter,'write_record',crash)
                elif fault=='uncertain_dispatch':
                    original=adapter.parse_review_stream
                    def crash(*a,**kw):
                        original(*a,**kw)
                        raise Crash()
                    patch.setattr(adapter,'parse_review_stream',crash)
                else:
                    original=service.invoke_prepared
                    def crash(*a,**kw):
                        original(*a,**kw)
                        raise Crash()
                    patch.setattr(service,'invoke_prepared',crash)
                with pytest.raises(Crash):supervisor.run(task)
            after_calls=len(calls)
            assert after_calls==old_calls+(fault in {'uncertain_dispatch','terminal_before_ingestion'})
            supervisor=restart()
            assert supervisor.run(task).state=='BLOCKED'
            assert len(calls)==after_calls
            assert store.get_integration_result(task['task_id']) is None
            assert not store.list_reviews(task['task_id'])
            recovery.append({'fault':fault,'state':'BLOCKED','no_redispatch':True})
            next_authority()
        # Persisted ordinary review approval survives interruption before integration.
        supervisor.crash_after_state='INTEGRATION'
        from supervisor.supervisor import SupervisorCrash
        with pytest.raises(SupervisorCrash):supervisor.run(task)
        assert store.get_task(task['task_id'])['state']=='INTEGRATION'
        final_calls=len(calls)
        supervisor=restart()
        original=store.record_integration_result
        with monkeypatch.context() as patch:
            def publication_crash(*a,**kw):raise Crash()
            patch.setattr(store,'record_integration_result',publication_crash)
            with pytest.raises(Crash):supervisor.run(task)
        assert supervisor._git(supervisor.repo_path,'rev-parse','refs/heads/'+task['default_branch']).strip()==candidate
        supervisor=restart();supervisor.crash_after_state='DONE'
        with pytest.raises(SupervisorCrash):supervisor.run(task)
        supervisor=restart()
        assert len(calls)==final_calls
        recovery.extend({'fault':f,'no_redispatch':True} for f in ('approved_before_integration','integration_publication','done_persisted'))
    expected_calls=len(calls)+(0 if response_kind=='approve' else 1)
    outcome=supervisor.run(task)
    assert writer_calls == [op]
    assert store.list_executions(task['task_id'])[:2] == original_rows
    assert {p.name:p.read_bytes() for p in grant.iterdir() if p.is_file()} == original_grant
    assert authorize_review_continuation(supervisor,task,authorization_path=owner) == action
    store=supervisor.store
    assert len(calls)==expected_calls
    assert len([e for e in store.list_executions(task['task_id']) if e['role']=='implement'])==1
    review=store.list_executions(task['task_id'])[-1]
    assert review['provider_org']=='deepseek_primary_organization'
    assert review['model']=='deepseek-flash'
    prompt=read_record(route.review_root/'prompt.txt')
    assert 'files YOU changed' in prompt['instruction'] and 'commit_shas: []' in prompt['instruction']
    assert read_record(grant/'authorization.json')['simulation'] is True
    reviews=store.list_reviews(task['task_id'])
    if response_kind=='approve':
        assert outcome.state=='DONE',outcome
        assert reviews[0]['verdict']=='APPROVED'
        integration=store.get_integration_result(task['task_id'])
        assert integration['tests_passed'] and integration['default_head_verified']
        assert integration['integrated_sha']==outcome.candidate_sha
        assert store.list_test_results(task['task_id'],stage='integration',candidate_sha=outcome.candidate_sha)
    else:
        assert outcome.state=='BLOCKED',outcome
        assert store.get_integration_result(task['task_id']) is None
        if response_kind=='copied_changes':assert review['status']=='invalid_output' and not reviews
        else:assert reviews and reviews[0]['blocking_count']==1 and reviews[0]['verdict']!='APPROVED'
    if outcome.state=='BLOCKED':
        from state.models import is_legal_transition
        assert not is_legal_transition('BLOCKED','REVIEW')
        supervisor.resume(reason='FAKE control resume does not reopen a blocked task')
        assert store.get_task(task['task_id'])['state']=='BLOCKED'
    before=len(store.list_executions(task['task_id']))
    assert supervisor.run(task).state==outcome.state
    assert len(store.list_executions(task['task_id']))==before and len(calls)==expected_calls
    write_record(root/'FAKE-result.json',{'simulation':True,'external_api_requests':0,'live_grants_issued':0,
        'state':outcome.state,'response':response_kind,'candidate':outcome.candidate_sha,'fake_calls':len(calls),
        'reviewer_group':review['provider_org'],'review_verdict':reviews[0]['verdict'] if reviews else None,
        'integration':store.get_integration_result(task['task_id']),'no_redispatch':True,'continuation_id':action['id'],'historical_records_unchanged':True,'implementation_dispatches':len(writer_calls),'recovery':recovery})
    print('FAKE lifecycle evidence:',root,flush=True)
