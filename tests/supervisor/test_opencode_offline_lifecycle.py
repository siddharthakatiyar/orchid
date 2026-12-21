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
def test_FAKE_native_review_supervisor_lifecycle(monkeypatch,response_kind):
    import providers.opencode_review as adapter
    import supervisor.opencode_review as continuation
    import http.client
    def no_external(*a,**kw):raise AssertionError('external API request forbidden in D4.1')
    monkeypatch.setattr(http.client,'HTTPSConnection',no_external)
    parent=Path(tempfile.mkdtemp(prefix='d41-'+response_kind+'-',dir=os.environ.get('ORCHID_NATIVE_TEST_ROOT',str(Path.home()))))
    root=parent/'fixture'
    transport=Path(os.environ.get('ORCHID_TRANSPORT_EVIDENCE_ROOT',str(Path.home()/'.orchid-combined-20260923/final/ordinary/transport')))
    supervisor,task=prepare(root,transport)
    route=supervisor.offline_candidate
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
        if response_kind=='copied_changes':
            output['changed_files']=['greeting.py','test_greeting.py'];output['commit_shas']=[worker.candidate_sha]
        if response_kind=='reject':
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
    outcome=supervisor.run(task)
    store=supervisor.store
    assert calls==['FAKE']
    assert len(store.list_executions(task['task_id']))==2
    review=store.list_executions(task['task_id'])[-1]
    assert review['provider_org']=='deepseek_primary_organization'
    assert review['model']=='deepseek-flash'
    prompt=read_record(route.review_root/'prompt.txt')
    assert 'files YOU changed' in prompt['instruction'] and 'commit_shas: []' in prompt['instruction']
    assert 'Do not request code comments unless the owner explicitly asks' in prompt['instruction']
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
    assert len(store.list_executions(task['task_id']))==before and calls==['FAKE']
    write_record(root/'FAKE-result.json',{'simulation':True,'external_api_requests':0,'live_grants_issued':0,
        'state':outcome.state,'response':response_kind,'candidate':outcome.candidate_sha,'fake_calls':len(calls),
        'reviewer_group':review['provider_org'],'review_verdict':reviews[0]['verdict'] if reviews else None,
        'integration':store.get_integration_result(task['task_id']),'no_redispatch':True})
    print('FAKE lifecycle evidence:',root,flush=True)
