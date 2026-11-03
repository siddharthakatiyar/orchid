"""Deterministic protocol/authority tests. No real provider or credential access."""
from dataclasses import replace
import json
from pathlib import Path
import time

import pytest

from contracts import ProviderRequest, WorkerInput, WorkerOutput
from providers.opencode_review import parse_review_stream, view_identity, issue_review_authorization
from providers.opencode_review_runtime import CANDIDATE, EXECUTION, TASK, native_config
from providers.opencode_review_transport import OneUseGate


def request(tmp_path):
    worker = WorkerInput(EXECUTION, {'task_id': TASK}, tmp_path, tmp_path, {},
                        ('filesystem.read',), 180, 1, role='review',
                        input_sha=CANDIDATE, candidate_sha=CANDIDATE)
    return ProviderRequest(EXECUTION, worker, 'deepseek_primary')


def events():
    output = WorkerOutput(EXECUTION, TASK, 'review', 'completed', 'Synthetic review',
                          input_sha=CANDIDATE, head_sha=CANDIDATE).to_dict()
    return [
        {'type':'step_start', 'sessionID':'ses_fake', 'part':{'messageID':'msg_fake'}},
        {'type':'text', 'sessionID':'ses_fake', 'part':{'messageID':'msg_fake','text':json.dumps(output)}},
        {'type':'step_finish','sessionID':'ses_fake','part':{'messageID':'msg_fake','reason':'stop',
            'tokens':{'input':100,'output':50},'cost':1.23}},
    ]


def stream(rows):
    return ('\n'.join(json.dumps(e) for e in rows)+'\n').encode()


def test_native_review_usage_and_exact_candidate(tmp_path):
    output, session, turn, usage = parse_review_stream(stream(events()), request(tmp_path))
    assert output.head_sha == CANDIDATE and not output.files_changed
    assert (session, turn) == ('ses_fake','msg_fake')
    assert (usage.input_tokens, usage.output_tokens, usage.cost_usd) == (100,50,None)


@pytest.mark.parametrize('change', ['error','tool','session','turn','incomplete','duplicate',
                                  'truncated','usage','revision','writes','commit','identity','json'])
def test_native_review_rejects_untrusted_terminal_evidence(tmp_path, change):
    rows=events()
    if change=='error':rows.append({'type':'error','sessionID':'ses_fake'})
    if change=='tool':rows.append({'type':'tool_use','sessionID':'ses_fake'})
    if change=='session':rows[1]['sessionID']='other'
    if change=='turn':rows[1]['part']['messageID']='other'
    if change=='incomplete':rows.pop()
    if change=='duplicate':rows.append(rows[-1])
    if change=='truncated':rows[-1]['part']['reason']='length'
    if change=='usage':rows[-1]['part']['tokens']['input']=-1
    if change in ('revision','writes','commit','identity'):
        payload=json.loads(rows[1]['part']['text'])
        key,value={'revision':('head_sha','a'*40),'writes':('changed_files',['greeting.py']),
                   'commit':('commit_shas',[CANDIDATE]),'identity':('execution_id','other')}[change]
        payload[key]=value;rows[1]['part']['text']=json.dumps(payload)
    if change=='json':rows[1]['part']['text']='not json'
    with pytest.raises(ValueError):parse_review_stream(stream(rows),request(tmp_path))


def body(**changes):
    return json.dumps({'model':'deepseek-flash','stream':True,'messages':[{'role':'user','content':'bound prompt'}],**changes}).encode()


def gate(tmp_path, exchange):
    return OneUseGate(tmp_path,prompt='bound prompt',capability='synthetic',account='fake',
                     deadline=time.monotonic()+10,exchange=exchange)


@pytest.mark.parametrize('failure', [False,True])
def test_one_request_even_after_uncertain_transport(tmp_path,failure):
    calls=[]
    def exchange(*args):
        calls.append(args)
        if failure:raise OSError('synthetic network loss')
        return 200,'text/event-stream',b'data: [DONE]\n\n'
    g=gate(tmp_path,exchange)
    if failure:
        with pytest.raises(OSError):g.handle('/v1/chat/completions','Bearer synthetic',body())
    else:g.handle('/v1/chat/completions','Bearer synthetic',body())
    with pytest.raises(ValueError,match='consumed'):g.handle('/v1/chat/completions','Bearer synthetic',body())
    restarted=gate(tmp_path,exchange)
    with pytest.raises(ValueError,match='consumed'):restarted.handle('/v1/chat/completions','Bearer synthetic',body())
    assert len(calls)==1


@pytest.mark.parametrize('change', ['model','tools','prompt','path','auth','deadline','multiple'])
def test_transport_scope_before_any_upstream(tmp_path,change):
    calls=[];g=gate(tmp_path,lambda *args:calls.append(args))
    data=body();path='/v1/chat/completions';auth='Bearer synthetic'
    if change=='model':data=body(model='other')
    if change=='tools':data=body(tools=[{'type':'function','function':{'name':'bash'}}])
    if change=='prompt':data=body(messages=[{'role':'user','content':'altered'}])
    if change=='multiple':data=body(n=2)
    if change=='path':path='/other'
    if change=='auth':auth='Bearer wrong'
    if change=='deadline':g.deadline=time.monotonic()-1
    with pytest.raises(ValueError):g.handle(path,auth,data)
    assert not calls and not (tmp_path/'upstream-reservation.json').exists()


def test_view_rejects_extra_file_or_symlink(tmp_path):
    for name in ('greeting.py','test_greeting.py','README.md'):(tmp_path/name).write_text('x')
    original=view_identity(tmp_path)
    (tmp_path/'greeting.py').write_text('changed')
    assert view_identity(tmp_path)!=original
    (tmp_path/'extra').write_text('x')
    with pytest.raises(ValueError):view_identity(tmp_path)
    (tmp_path/'extra').unlink();(tmp_path/'greeting.py').unlink()
    (tmp_path/'greeting.py').symlink_to(tmp_path/'README.md')
    with pytest.raises(ValueError):view_identity(tmp_path)


def test_native_configuration_disables_tools_and_auxiliary_models():
    cfg=native_config('synthetic')
    assert cfg['permission']=={'*':'deny'} and cfg['enabled_providers']==['deepseek']
    assert cfg['agent']['orchid-review']['steps']==1
    assert all(cfg['agent'][name]['disable'] for name in ('title','summary','compaction'))
    assert not cfg['snapshot'] and cfg['share']=='disabled' and not cfg['plugin']


def binding():
    return {'task_id':TASK,'execution_id':EXECUTION,'candidate_sha':CANDIDATE,'model':'deepseek-flash',
            'provider':'deepseek_primary','billing':'api','independence_group':'deepseek_primary_organization',
            'role':'review','deadline_seconds':150}


def test_fixed_review_grant_cannot_be_reissued(tmp_path,monkeypatch):
    import providers.opencode_review as adapter
    monkeypatch.setattr(adapter,'GRANT_ROOT',tmp_path/'grant')
    issue_review_authorization(binding())
    with pytest.raises(FileExistsError):issue_review_authorization(binding())


@pytest.mark.parametrize('field', ['task_id','execution_id','candidate_sha','model','provider','billing',
                                  'independence_group','role','deadline_seconds'])
def test_writer_same_group_wrong_candidate_or_route_cannot_authorize_review(tmp_path,monkeypatch,field):
    import providers.opencode_review as adapter
    monkeypatch.setattr(adapter,'GRANT_ROOT',tmp_path/'grant')
    bad=binding();bad[field]='wrong'
    with pytest.raises(ValueError):issue_review_authorization(bad)
    assert not (tmp_path/'grant').exists()
