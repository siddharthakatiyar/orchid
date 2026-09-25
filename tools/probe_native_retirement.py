"""Generated account, zero-turn native shutdown proof; never a generation entrypoint."""
import json
import fcntl
import os
from providers.codex_launch import CODEX_PARENT_PATH, observe_parent_launch
from pathlib import Path
import time

from execution.candidate_demo import prepare_candidate_fixture
from execution.process.managed import digest, write_record, validate_completion, read_record
from execution.process.managed_transport import ManagedProcessRunner
from execution.process.runner import ProcessJournalContext
from providers.codex_account_runtime import prepare_account_runtime, AccountRuntimeObserver
from providers.codex_account_status import observe_account_status
from providers.codex_cli import CONTROL_PLANE_DISABLED_CODEX_FEATURES
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_startup_diagnostic import initialization_messages
from providers.codex_status_wrapper import NATIVE_BINARY, NATIVE_SHA256
from providers.codex_smoke import scan_smoke_artifacts


def initialization_command(profile, *, idle_thread=False, binary=NATIVE_BINARY):
    if not idle_thread:
        return [str(binary),'exec-server','--listen','stdio://','--strict-config']
    command = [str(binary), 'app-server', '--stdio', '--strict-config']
    for override in profile.config_overrides: command.extend(('-c',override))
    for feature in CONTROL_PLANE_DISABLED_CODEX_FEATURES: command.extend(('--disable',feature))
    command.extend(('--enable','skip_host_skill_discovery','-c','approval_policy="never"'))
    return command


def initialization_driver(command, directory, gate, *, idle_thread=False):
    return '''import json,os,selectors,subprocess,time,resource
from pathlib import Path
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
p=subprocess.Popen(COMMAND,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,close_fds=True)
s=selectors.DefaultSelector();s.register(p.stdout,selectors.EVENT_READ)
def send(m):
 p.stdin.write(json.dumps(m).encode()+b'\\n');p.stdin.flush()
messages=MESSAGES
send(messages[0]);pending=b'';total=0;ready=False;deadline=time.monotonic()+25
while not ready and time.monotonic()<deadline:
 for key,_ in s.select(.05):
  chunk=os.read(key.fileobj.fileno(),65536);assert chunk
  total+=len(chunk);assert total<1000000;pending+=chunk
  while b'\\n' in pending:
   line,pending=pending.split(b'\\n',1);m=json.loads(line)
   if m.get('id')==1:
    assert 'result' in m;send(messages[1])
    if IDLE_THREAD:send(messages[2])
    else:ready=True
   if m.get('id')==2:
    t=m['result']['thread'];assert t['turns']==[] and t['ephemeral'] is True
    ready=True
assert ready
print(json.dumps({'initialized':True,'turns':0,'ephemeral':IDLE_THREAD,'native_pid':p.pid}),flush=True)
while not Path(GATE).exists():
 assert time.monotonic()<deadline;time.sleep(.01)
p.stdin.close()
# EOF is the supported stdio transport shutdown; drain bounded output to EOF.
while p.poll() is None and time.monotonic()<deadline:
 for key,_ in s.select(.05):
  chunk=os.read(key.fileobj.fileno(),65536);total+=len(chunk);assert total<1000000
  if not chunk:s.unregister(key.fileobj)
assert p.wait(timeout=2)==0
print(json.dumps({'orderly_stdio_eof':True,'native_exit':0}),flush=True)
'''.replace('COMMAND',repr(command)).replace('MESSAGES',repr(initialization_messages(directory) if idle_thread else ({'id':1,'method':'initialize','params':{'clientName':'orchid_non_model_retirement'}},{'method':'initialized'}))).replace('GATE',repr(str(gate))).replace('IDLE_THREAD',repr(idle_thread))


def run(root, *, idle_thread=False, staged_candidate=False):
    from providers.codex_launch import qualified_offline_native, reviewed_offline_identity, REVIEWED_OFFLINE_CANDIDATE
    binary, native_hash = reviewed_offline_identity() if staged_candidate else qualified_offline_native()
    observe_parent_launch()
    root.mkdir(mode=0o700)
    home = root/'home'; home.mkdir(mode=0o700)
    account = home/'.codex'; account.mkdir(mode=0o700)
    (account/'tmp').mkdir(mode=0o700); (account/'tmp/arg0').mkdir(mode=0o700)
    (account/'auth.json').write_text('{"generated_fake_auth":true}')
    sibling = account/'tmp/arg0/codex-arg0SIBLING'
    sibling.mkdir(mode=0o700)
    sibling_lock = os.open(sibling/'.lock',os.O_RDWR|os.O_CREAT|os.O_EXCL,0o600)
    fcntl.flock(sibling_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    for alias in ('apply_patch','applypatch','codex-execve-wrapper','codex-linux-sandbox'):
        (sibling/alias).symlink_to(binary)
    sibling_identity = [(p.name,p.lstat().st_dev,p.lstat().st_ino,p.lstat().st_mode) for p in [sibling,*sorted(sibling.iterdir())]]
    status = root/'status'
    assert observe_account_status(authority=status, home=home, codex_home=account,
        operation_id='retirement-status', native_selection=REVIEWED_OFFLINE_CANDIDATE.value)['status']=='local_account_label_observed'
    inputs, source = prepare_candidate_fixture(root/'run', operation_id='retirement-init')
    parent_tmp = root/'parent-tmp'; parent_tmp.mkdir(mode=0o700)
    scratch = CodexInvocationScratch.create(scratch_base=root/'scratch', invocation_id=source.operation_id,
        worktree_path=Path(source.directory), parent_tmp=parent_tmp,
        protected_roots=(home, inputs.authority))
    profile = build_candidate_profile(source=source, scratch=scratch, runtime_paths=(binary,))
    binding = prepare_account_runtime(home=home, account=account, native=binary,
        native_sha256=native_hash, status_authority=status, operation_id=source.operation_id,
        snapshot_id=source.sha256, source_sha256=source.sha256, source=source.directory,
        scratch=root/'scratch', authority=inputs.authority, parent_tmp=parent_tmp)
    inputs.persist(source.operation_id, 'native-runtime-binding', binding)
    observer = AccountRuntimeObserver(binding, lambda name,value:inputs.persist(source.operation_id,name,value))
    command = initialization_command(profile,idle_thread=idle_thread,binary=binary)
    gate = inputs.authority/'shutdown-release.json'
    wrapper = inputs.authority/'initialize-wrapper.py'
    code = initialization_driver(command, Path(source.directory), gate, idle_thread=idle_thread)
    wrapper.write_text(code); wrapper.chmod(0o600)
    def observe(job,facts,populated):
        observer(job,facts,populated)
        if observer.observed and not gate.exists() and b'"initialized": true' in (job.root/'stdout.log').read_bytes():
            write_record(gate,{'observation_digests':[digest(v) for v in observer.observed.values()]})
    def complete(receipt,path):
        inputs.persist(source.operation_id,'managed-job-completion',{'receipt_sha256':digest(receipt)})
        # This proof observes native cleanup; it does not request legacy acceptance.
    runner = ManagedProcessRunner(inputs.authority/'jobs',source_manifest_sha256=source.sha256,
        on_intent=lambda intent,path:inputs.persist(source.operation_id,'managed-job-intent',{'root':str(path),'intent_sha256':digest(intent)}),
        on_observation=observe,on_completion=complete)
    handle=runner.start(('/usr/bin/python3','-I','-S',str(wrapper)),cwd=Path(source.directory),timeout_seconds=40,
        environment={'HOME':str(home),'CODEX_HOME':str(account),'PATH':CODEX_PARENT_PATH,'LC_ALL':'C.UTF-8','TMPDIR':str(parent_tmp)},
        inherit_ambient_environment=False,run_id=source.operation_id,stdin_path=None,
        journal_context=ProcessJournalContext(source.operation_id,source.sha256))
    try:
        while runner.poll(handle) is None:time.sleep(.01)
        receipt=validate_completion(handle.job.root,operation_id=source.operation_id,
            receipt_sha256=digest(read_record(handle.job.root/'completion.json')),
            snapshot_id=source.sha256,source_manifest_sha256=source.sha256)
        assert observer.observed and observer.failure is None
        result={'version':1,'model_calls':0,'provider_dispatches':0,'native_sha256':native_hash,
            'command':command,'generated_account':True,'idle_thread':idle_thread,
            'proof_tool_sha256':__import__('hashlib').sha256(Path(__file__).read_bytes()).hexdigest(),
            'code_binding':__import__('providers.codex_qualification',fromlist=['managed_proposal_code_binding']).managed_proposal_code_binding(),
            'binding':binding,'completion_sha256':digest(receipt),'managed_root':str(handle.job.root),
            'observations':list(observer.observed.values()),
            'helper_present_after_completion':{p:Path(p).exists() for p in observer.observed},
            'events':[json.loads(line) for line in handle.stdout_path.read_text().splitlines()],
            'authority_scan':scan_smoke_artifacts(inputs.authority),
            'generated_sibling_before':sibling_identity,
            'generated_sibling_after':[(p.name,p.lstat().st_dev,p.lstat().st_ino,p.lstat().st_mode) for p in [sibling,*sorted(sibling.iterdir())]],
            'locked_generated_sibling_preserved':sibling_identity == [(p.name,p.lstat().st_dev,p.lstat().st_ino,p.lstat().st_mode) for p in [sibling,*sorted(sibling.iterdir())]]}
        assert result['locked_generated_sibling_preserved']
        assert not result['authority_scan']['findings']
        write_record(root/'retirement-proof.json',result)
        return result
    finally:
        if not (handle.job.root/'completion.json').exists():runner.cancel(handle)
        runner.release_reference()
        os.close(sibling_lock)

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('root',type=Path);parser.add_argument('--idle-thread',action='store_true')
    args=parser.parse_args();result=run(args.root,idle_thread=args.idle_thread)
    print(json.dumps({'helper_present_after_completion':result['helper_present_after_completion'],'events':result['events']}))
