"""FAKE transport and manager/account observations, never host qualification.

The existing trial gate binds inert ``simulated native bytes``. This test-only
transport refuses any other target and runs only a generated, fixed Python
protocol program. It cannot execute the supplied native command or a model.
All synthetic receipts stay inside the disposable test authority.
"""
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import time

from execution.process.managed import ManagedJob, digest, read_record, write_record
from execution.process.managed_transport import ManagedHandle
from providers.codex_account_runtime import ACCOUNT_MODE, verify_historical
from supervisor.demo import UPDATED_IMPLEMENTATION, UPDATED_TEST
from tests.execution.test_managed_jobs import evidence


PROGRAM = '''import json,sys
from pathlib import Path
args=sys.argv[1:]
def option(name): return args[args.index(name)+1]
assignment=json.loads(sys.stdin.read().split('Mandatory assignment:\\n')[1].split('\\nSupplementary context')[0])
assert '--skip-git-repo-check' in args
assert option('--model')=='gpt-5.6-luna'
assert Path.cwd()==Path(option('--cd'))
Path('greeting.py').write_text(%r)
Path('test_greeting.py').write_text(%r)
print(json.dumps({'type':'thread.started','thread_id':'FAKE-restricted-proposal'}))
Path(option('--output-last-message')).write_text(json.dumps({
 'proposal_version':'candidate-proposal/v1','status':'proposed',
 'input_sha':assignment['input_sha'],'source_manifest_sha256':assignment['source_manifest_sha256'],
 'summary':'FAKE deterministic protocol writer; no model call',
 'files_changed':['greeting.py','test_greeting.py'],'commands_run':[],'tests_run':[],
 'risks':[],'blocking_reason':None}))
print(json.dumps({'type':'turn.completed','usage':{'input_tokens':20,'output_tokens':10}}))
''' % (UPDATED_IMPLEMENTATION, UPDATED_TEST)


def install(monkeypatch, operation):
    runner=operation.adapter.process_runner
    inputs=operation.request.inputs;source=operation.request.source
    binary=operation.adapter.engine_config.binary_path
    assert binary.read_bytes()==b'simulated native bytes'
    program=inputs.authority/'FAKE-protocol.py'
    program.write_text(PROGRAM);program.chmod(0o600)
    pinned=sha256(PROGRAM.encode()).hexdigest()
    calls=[]

    def start(command, **arguments):
        assert command[0]==str(binary) and binary.read_bytes()==b'simulated native bytes'
        assert sha256(program.read_bytes()).hexdigest()==pinned
        assert arguments['run_id']==source.operation_id and Path(arguments['cwd'])==Path(source.directory)
        assert arguments['journal_context'].selected_snapshot_id==operation.request.snapshot.snapshot_id
        assert not {'ORCHID_EXECUTION_ID','ORCHID_INVOCATION_ROLE'} & arguments['environment'].keys()
        assert not calls
        calls.append(tuple(command))
        root=runner.log_root/source.operation_id
        intent,identity,initial,completion=evidence(root,operation=source.operation_id.lower(),
            command=list(command),snapshot=operation.request.snapshot.snapshot_id,source=source.sha256)
        intent.update(operation_id=source.operation_id,created_at=datetime.now(UTC).isoformat())
        intent['launch'].update(cwd=source.directory,environment=arguments['environment'],creation_mask='0077')
        # The launch digest covers only launch, just as in the real manager.
        intent['launch_sha256']=digest(intent['launch'])
        initial['UMask']=completion['terminal']['UMask']='0077'
        completion.update(intent_sha256=digest(intent),initial_sha256=digest(initial))
        for name,value in (('intent',intent),('initial',initial)):
            (root/(name+'.json')).write_text(json.dumps(value))
        (root/'completion.json').unlink()
        runner.on_intent(intent,root)
        runner.before_release()  # Real lower-boundary authorization, not patched.
        child=subprocess.run([sys.executable,'-I','-S',str(program),*command[1:]],
            cwd=source.directory,input=Path(arguments['stdin_path']).read_bytes(),capture_output=True,
            timeout=5,env={'PATH':'/usr/bin:/bin'},umask=0o077,check=True)
        for name,data in (('stdout',child.stdout),('stderr',child.stderr)):
            (root/(name+'.log')).write_bytes(data);(root/(name+'.log')).chmod(0o600)
        job=ManagedJob(root);job.intent=intent;job.identity=identity
        write_record(root/'launcher-ready.json', {'streams':{
            name:{'device':(root/name).stat().st_dev,'inode':(root/name).stat().st_ino}
            for name in ('stdout.log','stderr.log')}})
        handle=ManagedHandle(job,time.monotonic()+10)
        handle.fake_completion=completion
        runner.handle=handle
        return handle

    def poll(handle):
        if handle.result is not None:return handle.result
        job=handle.job;completion=handle.fake_completion
        completion['finished_at']=datetime.now(UTC).isoformat()
        write_record(job.root/'completion.json',completion)
        inputs.persist(source.operation_id,'managed-job-completion',{'receipt_sha256':digest(completion)})
        binding=runner.runtime_binding
        inventory={'helper':{'path':binding['root']+'/tmp/arg0/codex-arg0FAKE'},'findings':[]}
        observation={'binding_sha256':digest(binding),'managed_intent_sha256':digest(job.intent),
            'managed_identity_sha256':digest(job.identity),'cgroup':job.identity['cgroup'],'inventory':inventory}
        inputs.persist(source.operation_id,'account-runtime-observation-0',observation)
        receipt={'version':1,'mode':ACCOUNT_MODE,'binding_sha256':digest(binding),
            'operation_id':source.operation_id,'snapshot_id':binding['snapshot_id'],'source_sha256':source.sha256,
            'disposition':'complete','findings':[],'managed_root':str(job.root),
            'completion_sha256':digest(completion),'observations':[observation],'inventories':[inventory],
            'terminal_requirement':'exact_helper_present_and_unchanged_after_whole_job_completion'}
        inputs.persist(source.operation_id,'account-runtime-receipt',receipt)
        assert verify_historical(inputs,source,binding)==receipt
        handle.result=job._write_process_result(completion)
        return handle.result

    def unexpected_cancel(handle):
        raise AssertionError('FAKE success transport cancelled unexpectedly')
    monkeypatch.setattr(runner,'start',start)
    monkeypatch.setattr(runner,'poll',poll)
    monkeypatch.setattr(runner,'cancel',unexpected_cancel)
    monkeypatch.setattr(runner,'abort_active',lambda:None)
    return calls
