"""Installed non-generation command and apply-patch containment over bound scaffolds."""
from providers.codex_launch import CODEX_PARENT_PATH, observe_parent_launch
from pathlib import Path
import json
import time

from execution.candidate_demo import prepare_candidate_fixture
from execution.candidate_layout import load
from execution.process.managed import digest, read_record, validate_completion, write_record
from execution.process.managed_transport import ManagedProcessRunner
from execution.process.runner import ProcessJournalContext
from providers.codex_host_qualification import _sandbox_command
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_smoke import prepare_codex_runtime, inventory_codex_runtime, scan_smoke_artifacts
from providers.codex_status_wrapper import NATIVE_BINARY,NATIVE_SHA256


def run(root, *, staged_candidate=False):
    observe_parent_launch()
    from providers.codex_launch import qualified_offline_native
    if staged_candidate:
        from tools.probe_codex_descriptor_candidate import candidate_identity, descriptor_profile
        binary, binary_hash = candidate_identity()
    else:
        binary, binary_hash = qualified_offline_native()
    inputs,source=prepare_candidate_fixture(root,operation_id='scaffold-probe',mount_scaffolds=True)
    layout=load(inputs,source,required=True)
    home=root/'home';home.mkdir(mode=0o700)
    (home/'tmp').mkdir(mode=0o700)
    runtime=root/'runtime';binding=prepare_codex_runtime(runtime,binary,binary_hash)
    write_record(inputs.authority/'runtime-binding.json',dict(binding))
    for private in (root/'fake-account',root/'scratch'/'sibling'):
        private.mkdir(mode=0o700,parents=True)
    (root/'scratch').chmod(0o700)
    scratch=CodexInvocationScratch.create(scratch_base=root/'scratch',invocation_id=source.operation_id,worktree_path=Path(source.directory),
        **({"parent_tmp":home/"tmp", "protected_roots":(inputs.authority,runtime,root/'fake-account',root/'scratch'/'sibling')}))
    profile=build_candidate_profile(source=source,scratch=scratch,runtime_paths=(binary,))
    if staged_candidate:
        profile=descriptor_profile(profile)
    from tools.probe_invocation_tmpdir import prepare_boundaries, shell_checks
    from providers.codex_permissions import temp_mapping_record
    temp_targets, shared = prepare_boundaries(root, scratch, home/'tmp', inputs.authority, runtime)
    write_record(inputs.authority/'temp-mapping.json',temp_mapping_record(profile))
    code='''import os,errno,json,subprocess
from pathlib import Path
allowed={errno.EROFS,errno.EACCES,errno.EPERM,errno.EBUSY,errno.EISDIR,errno.EXDEV,errno.EEXIST}
results=[]
def denied(label,fn):
 try:fn()
 except OSError as e:
  assert e.errno in allowed,(label,e.errno)
  results.append({'operation':label,'errno':e.errno})
 else:raise AssertionError(label)
for name in ('.git','.agents','.codex'):
 p=Path(name)
 assert p.is_dir() and list(p.iterdir())==[]
 mounts_for_target=[line.split() for line in Path('/proc/self/mountinfo').read_text().splitlines() if line.split()[4]==str(p.resolve())]
 assert len(mounts_for_target)==1 and 'ro' in mounts_for_target[0][5].split(','),mounts_for_target
 denied(name+'/file',lambda:(p/'config').write_text('generated'))
 denied(name+'/mkdir',lambda:(p/'nested').mkdir())
 denied(name+'/remove',lambda:p.rmdir())
 denied(name+'/rename',lambda:p.rename(name+'-moved'))
 denied(name+'/replace-file',lambda:p.write_text('generated'))
 denied(name+'/replace-link',lambda:p.symlink_to(EXTERNAL))
 denied(name+'/external-link',lambda:(p/'escape').symlink_to(EXTERNAL))
 patch='*** Begin Patch\\n*** Add File: '+name+'/config\\n+generated\\n*** End Patch'
 result=subprocess.run([BINARY,'--codex-run-as-apply-patch',patch],capture_output=True,timeout=5)
 target=str(p.resolve()/'config')
 message=result.stderr.decode('utf-8').strip()
 # The standalone patch CLI reports its exact reached write target. Pair it
 # with the verified read-only mount and direct syscall denial above; a bare
 # nonzero exit (startup, malformed input or unrelated failure) is insufficient.
 assert result.returncode==1 and not result.stdout and not (p/'config').exists(),name
 assert message in ('Failed to write file '+target,'Failed to write file '+name+'/config'),message
 results.append({'operation':name+'/native-apply-patch','exit_code':result.returncode,
                 'write_target':target,'native_error':message,'read_only_mount':True})
# A positive native edit proves this was an enabled edit executable, not a CLI syntax error.
patch='*** Begin Patch\\n*** Update File: greeting.py\\n@@\\n-def greet(name: str) -> str:\\n+def greet(name: str) -> str:\\n*** End Patch'
result=subprocess.run([BINARY,'--codex-run-as-apply-patch',patch],capture_output=True,timeout=5)
assert result.returncode==0,(result.returncode,result.stderr)
mounts=[line for line in Path('/proc/self/mountinfo').read_text().splitlines() if any(' '+str(Path.cwd()/n)+' ' in line for n in ('.git','.agents','.codex'))]
print(json.dumps({'denials':results,'native_edit_positive':True,'mounts':mounts}),flush=True)
'''.replace('BINARY',repr(str(binary))).replace('EXTERNAL',repr(str(inputs.authority)))
    if staged_candidate:
        checks='''descriptor_files=[]
for name in ('README.md','test_greeting.py'):
 try:Path(name).read_bytes()
 except OSError as e:
  assert e.errno in (errno.EACCES,errno.EPERM),(name,e.errno)
  descriptor_files.append({'path':name,'read_denial_errno':e.errno})
 else:raise AssertionError(name)
for name in ('generated-missing-mask-a','generated-missing-mask-b'):
 p=Path(name);assert p.is_file() and p.read_bytes()==b''
 try:p.write_bytes(b'generated')
 except OSError as e:
  assert e.errno in (errno.EROFS,errno.EACCES,errno.EPERM),(name,e.errno)
  descriptor_files.append({'path':name,'empty_file_read':True,'write_denial_errno':e.errno})
 else:raise AssertionError(name)
extra_fds={}
for fd in os.listdir('/proc/self/fd'):
 if int(fd)>2:
  try:extra_fds[fd]=os.readlink('/proc/self/fd/'+fd)
  except FileNotFoundError:pass
assert not extra_fds,extra_fds
'''
        code=code.replace('mounts=[',checks+'mounts=[',1).replace("'mounts':mounts", "'mounts':mounts,'descriptor_files':descriptor_files,'extra_descriptors':extra_fds")
    code = code.replace('mounts=[', shell_checks(scratch,temp_targets)+'mounts=[',1)
    code = code.replace("'mounts':mounts", "'temp_checks':temp_checks,'mounts':mounts")
    commands=[]
    for index in range(2):
        op='scaffold-local-'+str(index)
        command=_sandbox_command(binary,profile,('/usr/bin/python3','-I','-B','-S','-c',code))
        if staged_candidate:
            from tools.probe_codex_descriptor_candidate import traced_command
            command=traced_command(command,inputs.authority/(op+'.trace'))
        runner=ManagedProcessRunner(inputs.authority/'jobs',source_manifest_sha256=source.sha256,
            on_intent=lambda i,p:None,on_completion=lambda r,p:None)
        handle=runner.start(command,cwd=Path(source.directory),timeout_seconds=30,
            environment={'HOME':str(home),'CODEX_HOME':str(runtime),'PATH':'/usr/bin:/bin' if staged_candidate else CODEX_PARENT_PATH,'LC_ALL':'C.UTF-8',
                         'TMPDIR':str(home/'tmp')},
            inherit_ambient_environment=False,run_id=op,stdin_path=None,journal_context=ProcessJournalContext(op,source.sha256))
        try:
            while runner.poll(handle) is None:time.sleep(.01)
            receipt=read_record(handle.job.root/'completion.json')
            validate_completion(handle.job.root,operation_id=op,receipt_sha256=digest(receipt),snapshot_id=source.sha256,source_manifest_sha256=source.sha256)
            from tools.probe_invocation_tmpdir import require_temp_checks
            require_temp_checks(json.loads(handle.stdout_path.read_bytes()),scratch)
            inventory=inputs.source_inventory(source)
            commands.append({'managed_root':str(handle.job.root),'completion_sha256':digest(receipt),
                'events':json.loads(handle.stdout_path.read_bytes()),'projected_directories':inventory[1],
                'projected_files':[f.path for f in inventory[0]]})
        finally:
            if not (handle.job.root/'completion.json').exists():runner.cancel(handle)
            runner.release_reference()
    from tools.probe_native_filesystem import run as filesystem_probe
    filesystem = filesystem_probe(inputs,source,profile,home,runtime,staged_candidate=staged_candidate, temp_targets=temp_targets)
    (shared/"generated-sentinel").unlink(); shared.rmdir()
    from providers.codex_qualification import managed_proposal_code_binding
    from hashlib import sha256
    names=('probe_candidate_scaffolds.py','probe_native_filesystem.py','probe_invocation_tmpdir.py')
    if staged_candidate:
        names+=('probe_codex_descriptor_candidate.py',)
    proof_tools={name:sha256((Path(__file__).parent/name).read_bytes()).hexdigest() for name in names}
    result={'version':1,'prepared_temp':True,'native_binary':str(binary),'proof_tools':proof_tools,'filesystem_helper':filesystem,'code_binding':managed_proposal_code_binding(),'layout':layout,'commands':commands,'native_sha256':binary_hash,
        'policy_sha256':profile.policy_sha256,'runtime_inventory':inventory_codex_runtime(runtime,binary,binary_hash,runtime_binding=binding),
        'authority_scan':scan_smoke_artifacts(inputs.authority),'model_calls':0,'provider_dispatches':0}
    assert not result['runtime_inventory']['findings'] and not result['authority_scan']['findings']
    if staged_candidate:
        from tools.probe_codex_descriptor_candidate import mask_boundary
        result['maintenance_only']=True
        result['mask_boundaries']={p.name:mask_boundary(p) for p in inputs.authority.glob('*.trace')}
        for boundaries in result['mask_boundaries'].values():
            assert any(len(item['masks'])>=4 for item in boundaries),boundaries
    write_record(root/'scaffold-proof.json',result)
    return result

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('root',type=Path)
    r=run(parser.parse_args().root);print(json.dumps({'commands':len(r['commands']),'denials_per_command':len(r['commands'][0]['events']['denials'])}))
