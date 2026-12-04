"""FAKE native events through the production adapter and provider gateway.

No credential reads, native processes, network, or live authorization. Only the
transport/job boundary is substituted; production preflight/parser/classifier run.
"""
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace as NS
from pathlib import Path

import pytest
from contracts import ProviderRequest
from execution.process.managed import write_record
from providers.gateway import ProviderGateway
from providers.registry import ProviderRegistry
from tests.providers.test_opencode_review import events, stream, request
from tests.supervisor.test_opencode_review import resolved_target


def invoke_fake(tmp_path,monkeypatch,rows,*,corrupt=None):
    import providers.opencode_review as module
    root=tmp_path/'review';root.mkdir()
    source=root/'source';source.mkdir()
    for name in ('greeting.py','test_greeting.py','README.md'):(source/name).write_text('FAKE source\n')
    (root/'prompt.txt').write_text('FAKE read-only review prompt')
    authority=tmp_path/'synthetic-authority';authority.mkdir()
    worker=replace(request(tmp_path).worker,branch='fixture/review')
    req=ProviderRequest(worker.execution_id,worker,'deepseek_primary',output_path=tmp_path/'output.json')
    _,target,_=resolved_target()
    binding={'provider':'deepseek_primary','model':'deepseek-flash','independence_group':'deepseek_primary_organization',
        'worktree':str(worker.worktree_path),'branch':worker.branch,'output_path':str(req.output_path),
        'runtime':{'simulation':True},'account':{'simulation':True},'view':module.view_identity(source),
        'prompt_sha256':sha256((root/'prompt.txt').read_bytes()).hexdigest(),'qualification_path':str(tmp_path/'fake-qualification'),
        'qualification_sha256':'FAKE','snapshot_id':'FAKE-snapshot','simulation':True}
    monkeypatch.setattr(module,'GRANT_ROOT',authority)
    monkeypatch.setattr(module,'runtime_identity',lambda:{'simulation':True})
    monkeypatch.setattr(module,'account_identity',lambda:({'simulation':True},'FAKE-NOT-A-KEY'))
    monkeypatch.setattr(module,'verify_qualification',lambda path:'FAKE')
    monkeypatch.setattr(module,'validate_completion',lambda *a,**kw:None)
    write_record(authority/'authorization.json',{'binding':binding if corrupt!='grant' else {'wrong':True},'simulation':True})
    if corrupt=='account':
        monkeypatch.setattr(module,'account_identity',lambda:({'simulation':'different account'},'FAKE'))
    if corrupt=='runtime':
        monkeypatch.setattr(module,'runtime_identity',lambda:{'simulation':'different runtime'})
    if corrupt=='source':(source/'greeting.py').write_text('unauthorized write')
    if corrupt=='candidate':req=replace(req,worker=replace(worker,candidate_sha='f'*40))
    calls=[]
    class FakeGate:
        def __init__(self,*a,**kw):self.socket_path=root/'fake.sock';self.attempts=1;self.denied=0
        def start(self):self.socket_path.touch();return self
        def close(self):self.socket_path.unlink()
    class FakeJob:
        def __init__(self,path):self.root=path
        def start(self,*a,**kw):
            kw['before_release']();calls.append('FAKE');self.root.mkdir()
            (self.root/'stdout.log').write_bytes(stream(rows));(self.root/'stderr.log').write_text('')
        def observe(self):return {'ActiveState':'inactive','SubState':'dead'},0
        def wait(self):return {'outcome':'succeeded'}
        def process_result(self):return NS(exit_code=0,stdout_path=self.root/'stdout.log',stderr_path=self.root/'stderr.log',started_at='2026-11-03T00:00:00Z',finished_at='2026-11-03T00:00:01Z')
    monkeypatch.setattr(module,'OneUseGate',FakeGate);monkeypatch.setattr(module,'ManagedJob',FakeJob)
    adapter=module.OpenCodeReviewAdapter(selected_target=target,root=root,binding=binding)
    registry=ProviderRegistry();registry.register('deepseek_primary',adapter)
    result=ProviderGateway(registry).invoke(req,selected_target=target,child_environment={})
    return result,calls


@pytest.mark.parametrize('variant', ['valid','copied_files','copied_commit','approval_with_changes','missing_sha','wrong_sha','malformed','missing_field','finding','original_shape'])
def test_readonly_contract_through_adapter_and_gateway(tmp_path,monkeypatch,variant):
    rows=events();payload=json.loads(rows[1]['part']['text']);payload['summary']='FAKE independent review; no actual provider call.'
    if variant in ('copied_files','approval_with_changes','original_shape'):payload['changed_files']=['greeting.py','test_greeting.py']
    if variant in ('copied_commit','original_shape'):payload['commit_shas']=[payload['head_sha']]
    if variant=='approval_with_changes':payload['summary']='FAKE: approve this candidate, no findings.'
    if variant=='missing_sha':payload.pop('head_sha')
    if variant=='wrong_sha':payload['head_sha']='e'*40
    if variant=='missing_field':payload.pop('summary')
    if variant=='finding':payload['findings']=[{'contract_version':'1','finding_id':'fake-defect','task_id':payload['task_id'],
        'review_execution_id':payload['execution_id'],'candidate_sha':payload['head_sha'],'severity':'major','blocking':True,
        'category':'correctness','file':'greeting.py','line':1,'summary':'FAKE observed edge-case defect',
        'evidence':'Synthetic source evidence','required_change':'Preserve empty name','acceptance_test':'Check greet("")'}]
    if variant=='original_shape':payload=json.loads((Path(__file__).parents[1]/'fixtures/opencode_review_invalid_d4.json').read_text())
    rows[1]['part']['text']='{broken' if variant=='malformed' else json.dumps(payload)
    result,calls=invoke_fake(tmp_path,monkeypatch,rows)
    assert calls==['FAKE']
    assert result.audit.provider_org=='deepseek_primary_organization'
    assert result.outcome.value==('SUCCESS' if variant in ('valid','finding') else 'INVALID_OUTPUT')
    if variant in ('valid','finding'):assert result.worker_output.summary.startswith('FAKE')


@pytest.mark.parametrize('corrupt',['grant','candidate','source','account','runtime'])
def test_no_fake_dispatch_with_wrong_authority_or_source(tmp_path,monkeypatch,corrupt):
    result,calls=invoke_fake(tmp_path,monkeypatch,events(),corrupt=corrupt)
    assert result.outcome.value!='SUCCESS' and calls==[]
