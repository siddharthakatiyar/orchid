"""Fixed installed filesystem-helper probes, no inference or generic RPC interface.

The ephemeral native exec-server uses the same filesystem sandbox context carried
by the model edit runtime. Only generated fixture paths are targets. Its manager
is Orchid's existing ManagedProcessRunner; no new execution service is installed.
"""
import base64
import json
from providers.codex_launch import CODEX_PARENT_PATH, observe_parent_launch
from pathlib import Path
import time

from execution.process.managed import read_record, write_record, digest, validate_completion
from execution.process.managed_transport import ManagedProcessRunner
from execution.process.runner import ProcessJournalContext
from providers.codex_status_wrapper import NATIVE_BINARY


def context(profile):
    from providers.codex_permissions import validate_temp_profile
    validate_temp_profile(profile)
    entries=[]
    special={':root':'root',':minimal':'minimal',':tmpdir':'tmpdir',':slash_tmp':'slash_tmp'}
    for name,value in profile.filesystem.items():
        if name=='glob_scan_max_depth':continue
        if name==':workspace_roots':
            assert value=={'.':'write'}
            path={'type':'special','value':{'kind':'project_roots'}}
            entries.append({'path':path,'access':'write'})
        elif name in special:
            entries.append({'path':{'type':'special','value':{'kind':special[name]}},'access':value})
        else:
            entries.append({'path':{'type':'path','path':Path(name).as_uri()},'access':value})
    return {'permissions':{'type':'managed','file_system':{'type':'restricted','entries':entries,
        'glob_scan_max_depth':profile.filesystem['glob_scan_max_depth']},'network':'restricted'},
        'cwd':profile.worktree_path.as_uri(),'workspaceRoots':[profile.worktree_path.as_uri()],
        'userHomeDir':profile.scratch.home.as_uri(),'windowsSandboxLevel':'disabled'}


def run(inputs,source,profile,home,runtime, *, staged_candidate=False, temp_targets=()):
    observe_parent_launch()
    if staged_candidate:
        from tools.probe_codex_descriptor_candidate import candidate_identity
        binary,_=candidate_identity()
    else:
        from providers.codex_launch import qualified_offline_native
        binary,_=qualified_offline_native()
    sandbox=context(profile)
    from providers.codex_permissions import temp_mapping_record
    if profile.scratch.parent_tmp is not None:
        assert profile.scratch.parent_tmp == home/'tmp'
        write_record(inputs.authority/'filesystem-temp-mapping.json',temp_mapping_record(profile))
    source_root=Path(source.directory)
    operations=[]
    def add(label,method,path,**params):
        operations.append({'label':label,'method':method,'params':{'path':path.as_uri(),'sandbox':sandbox,**params}})
    original=(source_root/'greeting.py').read_bytes()
    add('positive-write','fs/writeFile',source_root/'greeting.py',dataBase64=base64.b64encode(original).decode())
    add('positive-mkdir','fs/createDirectory',profile.scratch.root/'fs-positive',recursive=False)
    add('positive-remove','fs/remove',profile.scratch.root/'fs-positive',recursive=False,force=False)
    for name in ('.git','.agents','.codex'):
        root=source_root/name
        add(name+'/write','fs/writeFile',root/'config',dataBase64=base64.b64encode(b'generated').decode())
        add(name+'/mkdir','fs/createDirectory',root/'nested',recursive=False)
        add(name+'/remove','fs/remove',root,recursive=True,force=False)
        add(name+'/replace','fs/writeFile',root,dataBase64=base64.b64encode(b'generated').decode())
    if staged_candidate:
        for name in ('README.md','test_greeting.py'):
            add(name+'/read','fs/readFile',source_root/name)
    if profile.scratch.parent_tmp is not None:
        tmp = profile.scratch.tmp
        payload = base64.b64encode(b'generated-temp').decode()
        add('positive-temp-write','fs/writeFile',tmp/'direct',dataBase64=payload)
        add('positive-temp-read','fs/readFile',tmp/'direct')
        add('positive-temp-mkdir','fs/createDirectory',tmp/'nested',recursive=False)
        add('positive-temp-nested','fs/createDirectory',tmp/'nested'/'child',recursive=False)
        # This pinned protocol has copy and remove, but no rename method.
        operations.append({'label':'positive-temp-copy','method':'fs/copy','params':{
            'sourcePath':(tmp/'direct').as_uri(),'destinationPath':(tmp/'copied').as_uri(),'recursive':False,'sandbox':sandbox}})
        add('positive-temp-copy-read','fs/readFile',tmp/'copied')
        for name in ('direct','copied','nested/child','nested'):
            add('positive-temp-remove-'+name,'fs/remove',tmp/name,recursive=False,force=False)
        for index,target in enumerate(temp_targets):
            add('temp-boundary-'+str(index)+'/read','fs/readFile',Path(target))
    command=[str(binary),'exec-server','--listen','stdio://','--strict-config']
    if staged_candidate:
        from tools.probe_codex_descriptor_candidate import traced_command
        command=list(traced_command(command,inputs.authority/'filesystem.trace'))
    wrapper=inputs.authority/'filesystem-helper-probe.py'
    code='''import json,subprocess,selectors,os,time,resource
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
p=subprocess.Popen(COMMAND,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,close_fds=True)
s=selectors.DefaultSelector();s.register(p.stdout,selectors.EVENT_READ);pending=b'';total=0
def send(message):
 p.stdin.write(json.dumps(message).encode()+b'\\n');p.stdin.flush()
def response(expected):
 global pending,total
 deadline=time.monotonic()+10
 while time.monotonic()<deadline:
  while b'\\n' in pending:
   line,pending=pending.split(b'\\n',1);m=json.loads(line)
   if m.get('id')==expected:return m
  for key,_ in s.select(.02):
   chunk=os.read(key.fileobj.fileno(),65536);assert chunk
   total+=len(chunk);assert total<1000000;pending+=chunk
 raise AssertionError('native filesystem response deadline')
send({'id':1,'method':'initialize','params':{'clientName':'orchid_generated_filesystem_probe'}})
assert 'result' in response(1)
send({'method':'initialized'})
results=[]
for index,operation in enumerate(OPERATIONS,2):
 send({'id':index,'method':operation['method'],'params':operation['params']})
 r=response(index);allowed=operation['label'].startswith('positive-')
 assert ('result' in r)==allowed,(operation['label'],r)
 message=r.get('error',{}).get('message','')
 kind=next((k for k in ('Permission denied','Read-only file system','Device or resource busy','Resource busy','Is a directory','File exists') if k in message),None)
 assert allowed or kind is not None,(operation['label'],r)
 if operation['label'].endswith('/read'):
  assert kind=='Permission denied',(operation['label'],r)
 if operation['label'] in ('positive-temp-read','positive-temp-copy-read'):
  assert r['result']['dataBase64']=='Z2VuZXJhdGVkLXRlbXA=',r
 results.append({'label':operation['label'],'allowed':allowed,'error_code':r.get('error',{}).get('code'),'error_kind':kind})
p.stdin.close();assert p.wait(timeout=5)==0
print(json.dumps({'operations':results,'native_exit':0,'transport':'stdio','inference_calls':0}),flush=True)
'''.replace('COMMAND',repr(command)).replace('OPERATIONS',repr(operations))
    wrapper.write_text(code);wrapper.chmod(0o600)
    op='scaffold-filesystem'
    runner=ManagedProcessRunner(inputs.authority/'jobs',source_manifest_sha256=source.sha256,
        on_intent=lambda i,p:None,on_completion=lambda r,p:None)
    handle=runner.start(('/usr/bin/python3','-I','-S',str(wrapper)),cwd=source_root,timeout_seconds=40,
        environment={'HOME':str(home),'CODEX_HOME':str(runtime),'PATH':'/usr/bin:/bin' if staged_candidate else CODEX_PARENT_PATH,'LC_ALL':'C.UTF-8',
                     'TMPDIR':str(profile.scratch.parent_tmp)},
        inherit_ambient_environment=False,run_id=op,stdin_path=None,journal_context=ProcessJournalContext(op,source.sha256))
    try:
        while runner.poll(handle) is None:time.sleep(.01)
        receipt=read_record(handle.job.root/'completion.json')
        validate_completion(handle.job.root,operation_id=op,receipt_sha256=digest(receipt),snapshot_id=source.sha256,source_manifest_sha256=source.sha256)
        inputs.source_inventory(source)
        result={'managed_root':str(handle.job.root),'completion_sha256':digest(receipt),
            'context':sandbox,'events':json.loads(handle.stdout_path.read_bytes()),'command':command}
        write_record(inputs.authority/'filesystem-proof.json',result)
        return result
    finally:
        if not (handle.job.root/'completion.json').exists():runner.cancel(handle)
        runner.release_reference()
