"""Non-generating qualification of the fixed OpenCode reviewer runtime.

Uses an isolated synthetic source and fake SSE exchange. Never reads credentials.
"""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import time

from contracts import WorkerInput, ProviderRequest, WorkerOutput
from execution.process.managed import ManagedJob, digest, read_record, validate_completion, write_record
from providers.opencode_review import parse_review_stream
from providers.opencode_review_runtime import (
    CANDIDATE, EXECUTION, TASK, native_config, runtime_identity, sandbox_command,
)
from providers.opencode_review_transport import OneUseGate


def qualify(root: Path):
    root.mkdir(mode=0o700)
    source=root/'source'; source.mkdir(mode=0o700)
    for name in ('greeting.py','test_greeting.py','README.md'):
        (source/name).write_text('Offline synthetic fixture\n')
    scratch=root/'scratch'; scratch.mkdir(mode=0o700); (scratch/'home').mkdir(mode=0o700)
    prompt='OFFLINE synthetic protocol qualification, never a real review.'
    (root/'prompt.txt').write_text(prompt); (root/'prompt.txt').chmod(0o600)
    capability='offline-only-no-credentials'
    write_record(root/'config.json',native_config(capability))
    task={'task_id':TASK}
    worker=WorkerInput(EXECUTION,task,source,source,{},('filesystem.read',),180,1,
                       role='review',input_sha=CANDIDATE,candidate_sha=CANDIDATE)
    request=ProviderRequest(EXECUTION,worker,'deepseek_primary')
    output=WorkerOutput(EXECUTION,TASK,'review','completed','OFFLINE synthetic protocol response',
                        input_sha=CANDIDATE,head_sha=CANDIDATE).to_dict()
    chunks=[{'id':'fake','object':'chat.completion.chunk','created':1,'model':'deepseek-flash',
             'choices':[{'index':0,'delta':{'role':'assistant','content':json.dumps(output)},'finish_reason':None}]},
            {'id':'fake','object':'chat.completion.chunk','created':1,'model':'deepseek-flash',
             'choices':[{'index':0,'delta':{},'finish_reason':'stop'}],
             'usage':{'prompt_tokens':100,'completion_tokens':50,'total_tokens':150}}]
    stream=(''.join('data: '+json.dumps(c)+'\n\n' for c in chunks)+'data: [DONE]\n\n').encode()
    jobs=[]
    checks={}
    def fake(body,key,timeout):
        assert key=='FAKE'
        write_record(root/'fake-request.json',json.loads(body))
        return 200,'text/event-stream',stream
    gate=OneUseGate(root,prompt=prompt,capability=capability,account='FAKE',deadline=time.monotonic()+90,exchange=fake).start()
    def run(name, script=None, runtime=20, cancel=False):
        job=ManagedJob(root/name)
        cmd=sandbox_command(source,scratch,root/'config.json',gate.socket_path)
        if script:cmd=cmd[:-3]+['/usr/bin/python3','-I','-c',script]
        job.start(cmd,operation_id=name,environment={'PATH':'/usr/bin:/bin'},cwd=root,
                  runtime_seconds=runtime,stop_seconds=1,creation_mask='0077',
                  stdin_path=root/'prompt.txt',snapshot_id='offline-native',source_manifest_sha256=digest({'synthetic':True}))
        receipt=job.cancel() if cancel else job.wait()
        result=job.process_result()
        validate_completion(job.root,operation_id=name,receipt_sha256=digest(receipt),
                            snapshot_id='offline-native',source_manifest_sha256=digest({'synthetic':True}), require_success=False)
        jobs.append({'root':str(job.root),'operation_id':name,'receipt_sha256':digest(receipt),
                     'snapshot_id':'offline-native','source_manifest_sha256':digest({'synthetic':True})})
        return receipt,result
    try:
        receipt,result=run('native-json')
        assert result.exit_code==0 and gate.attempts==1 and gate.denied==0
        parsed,session,turn,usage=parse_review_stream(result.stdout_path.read_bytes(),request)
        assert parsed.to_dict()==output
        checks.update(native_json=True,one_upstream=True,managed_completion=True)
        body=json.dumps(read_record(root/'fake-request.json')).encode()
        for actual_gate in (gate,OneUseGate(root,prompt=prompt,capability=capability,account='FAKE',deadline=time.monotonic()+20,exchange=fake)):
            try:actual_gate.handle('/v1/chat/completions','Bearer '+capability,body)
            except ValueError as e:assert str(e)=='opencode_transport_allowance_consumed'
            else:raise AssertionError('redispatched')
        checks.update(retry_denied=True,no_redispatch=True)
        altered=json.loads(body); altered['model']='wrong-model'
        try:gate.handle('/v1/chat/completions','Bearer '+capability,json.dumps(altered).encode())
        except ValueError as e:assert str(e)=='opencode_transport_scope_mismatch'
        else:raise AssertionError('wrong model accepted')
        checks['wrong_scope_denied']=True
        diagnostic=r'''
import os,socket,json
from pathlib import Path
p=Path('/candidate/greeting.py'); assert p.read_text()=='Offline synthetic fixture\n'
for operation in (lambda:p.write_text('modified'),lambda:p.chmod(0o777)):
 try:operation()
 except OSError:pass
 else:raise AssertionError('source writable')
for path in ('/home','/run/user','/dev/shm/od33-29','/sys','/work/home/.local/share/opencode/auth.json'):
 assert not Path(path).exists(),path
p=Path('/tmp/qualification-private');p.write_text('ok');assert p.read_text()=='ok'
s=socket.socket();s.settimeout(1)
try:s.connect(('1.1.1.1',443))
except OSError:pass
else:raise AssertionError('external network available')
finally:s.close()
print(json.dumps({'source_readonly':True,'home_masked':True,'external_network_denied':True,'private_tmp':True}))
'''
        _,result=run('isolation',diagnostic)
        assert result.exit_code==0,result.stderr_path.read_text()
        checks.update(json.loads(result.stdout_path.read_text()))
        assert not Path('/tmp/qualification-private').exists()
        receipt,_=run('timeout','import time; time.sleep(60)',runtime=1)
        assert receipt['outcome']=='timed_out';checks['timeout']=True
        receipt,_=run('cancellation','import time; time.sleep(60)',cancel=True)
        assert receipt['outcome']=='cancelled';checks['cancellation']=True
    finally:gate.close()
    # A failed synthetic upstream must terminate native processing without retry.
    failure=root/'failure';failure.mkdir(mode=0o700)
    calls=[]
    def fail(body,key,timeout):calls.append(1);return 503,'application/json',b'{"error":"offline failure"}'
    gate=OneUseGate(failure,prompt=prompt,capability=capability,account='FAKE',deadline=time.monotonic()+30,exchange=fail).start()
    try:
        _,result=run('native-failure')
        assert len(calls)==1 and gate.attempts==1 and gate.denied==0
        try:parse_review_stream(result.stdout_path.read_bytes(),request)
        except (ValueError,KeyError):pass
        else:raise AssertionError('failed upstream accepted')
    finally:gate.close()
    files={str(p):sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file() and not p.is_symlink()}
    record={'version':'opencode-review-offline-v1','identity':runtime_identity(),'real_generation_calls':0,
            'checks':checks,'jobs':jobs,'evidence_files':files,
            'expires_at':(datetime.now(UTC)+timedelta(hours=24)).isoformat()}
    write_record(root/'qualification.json',record)
    return record


if __name__=='__main__':
    import sys
    result=qualify(Path(sys.argv[1]))
    print(json.dumps({'checks':result['checks'],'real_generation_calls':0}))
