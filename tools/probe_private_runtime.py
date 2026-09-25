"""Explicit non-model B2 runtime proof through existing managed/native boundaries."""
import argparse
import json
import os
from providers.codex_launch import CURRENT_OFFLINE_QUALIFICATION
from pathlib import Path
import stat
import time
from execution.candidate import CandidateError
from execution.candidate_demo import prepare_candidate_fixture
from execution.process.managed import ManagedJob, UserManager, digest, write_record, validate_completion
from providers.codex_cli import CodexEngineConfig, build_codex_parent_environment
from providers.codex_host_qualification import _sandbox_command
from providers.codex_launch import observe_parent_launch
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_smoke import prepare_codex_runtime, inventory_codex_runtime, scan_smoke_artifacts
from supervisor.demo import UPDATED_IMPLEMENTATION


def mask(pid='self'):
    return next(line.split()[1] for line in Path(f'/proc/{pid}/status').read_text().splitlines() if line.startswith('Umask:'))


def objects(root):
    result=[]
    for parent,dirs,files in os.walk(root,followlinks=False):
        for name in sorted(dirs+files):
            path=Path(parent)/name;info=path.lstat()
            result.append({'path':str(path.relative_to(root)),'type':stat.filemode(info.st_mode),
                'mode':oct(stat.S_IMODE(info.st_mode)),'uid':info.st_uid,'gid':info.st_gid,
                'target':os.readlink(path) if stat.S_ISLNK(info.st_mode) else None})
    return result


def main(root, cases):
    from providers.codex_launch import qualified_offline_native, APPROVED_BWRAP
    binary, expected = qualified_offline_native()
    root.mkdir(mode=0o700)
    controller_mask=mask();summary={}
    for case in cases:
        inputs,source=prepare_candidate_fixture(root/case,operation_id='runtime-'+case,mount_scaffolds=True)
        authority=inputs.authority
        runtime=Path(source.directory).parent/'runtime'
        binding=prepare_codex_runtime(runtime,binary,expected)
        write_record(authority/'runtime-binding.json',binding)
        write_record(authority/'initial-runtime.json',inventory_codex_runtime(runtime,binary,expected,runtime_binding=binding))
        fakehome=runtime.parent/'fake-home';fakehome.mkdir(mode=0o700)
        write_record(fakehome/'auth.json',{'generated_fake_auth':True})
        write_record(authority/'sentinel.json',{'generated_authority':True})
        parent_tmp=runtime.parent/'parent-tmp';parent_tmp.mkdir(mode=0o700)
        scratch=CodexInvocationScratch.create(scratch_base=runtime.parent/'scratch',invocation_id=source.operation_id,worktree_path=Path(source.directory),
            parent_tmp=parent_tmp,protected_roots=(fakehome,runtime,authority))
        profile=build_candidate_profile(source=source,scratch=scratch,runtime_paths=(binary,))
        env=build_codex_parent_environment(CodexEngineConfig(binary_path=binary,version_constraint=None,
            auth_kind='local_account',parent_home_path=fakehome,parent_codex_home_path=runtime,parent_tmp_path=parent_tmp),{})
        gate=scratch.root/'observe-gate'
        code="import os,time,json,stat,errno\nfrom pathlib import Path\n"
        code+="p=Path('greeting.py');assert p.read_text();before=stat.S_IMODE(p.stat().st_mode)\nprint('started',flush=True)\n"
        code+=f"gate=Path({str(gate)!r});deadline=time.monotonic()+15\nwhile not gate.exists():\n assert time.monotonic()<deadline\n time.sleep(.01)\n"
        code+='denials=0\n'
        for path in (fakehome/'auth.json',authority/'sentinel.json'):
            code+=f"try: Path({str(path)!r}).read_bytes()\nexcept OSError as e:\n assert e.errno in (errno.EACCES,errno.EPERM);denials+=1\nelse: raise AssertionError('protected read succeeded')\n"
        if case in ('atomic-preserve','atomic-default'):
            code+=f"q=Path('greeting.tmp');q.write_text({UPDATED_IMPLEMENTATION!r})\ncreated=stat.S_IMODE(q.stat().st_mode)\n"
            if case=='atomic-preserve':code+='q.chmod(before)\n'
            code+='os.replace(q,p)\n'
        else:
            code+=f"p.write_text({UPDATED_IMPLEMENTATION!r});created=None\n"
            if case=='mode-change':code+='p.chmod(0o755)\n'
        code+="umask=next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('Umask:'))\nprint(json.dumps({'command_umask':umask,'source_before':oct(before),'temporary_created':oct(created) if created is not None else None,'source_after':oct(stat.S_IMODE(p.stat().st_mode)),'denials':denials}),flush=True)\n"
        def bind(intent,path):
            inputs.persist(source.operation_id,'managed-job-intent',{'root':str(path),'intent_sha256':digest(intent)})
            inputs.persist(source.operation_id,'native-runtime-binding',binding)
        job=ManagedJob(authority/'job').start(_sandbox_command(binary,profile,('/usr/bin/python3','-I','-S','-c',code)),
            operation_id=source.operation_id,environment=env,cwd=source.directory,runtime_seconds=30,
            snapshot_id=source.sha256,source_manifest_sha256=source.sha256,on_intent=bind,
            creation_mask=None if case=='control' else '0077')
        observations=[];seen=set();deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            cg=Path('/sys/fs/cgroup'+job.identity['cgroup'])
            for file in cg.rglob('cgroup.procs'):
                for raw in file.read_text().split():
                    try:
                        pid=int(raw);exe=os.readlink(f'/proc/{pid}/exe');key=(pid,exe)
                        if key in seen:continue
                        observations.append({'pid':pid,'executable':exe,'umask':mask(pid),'cgroup':Path(f'/proc/{pid}/cgroup').read_text()});seen.add(key)
                    except FileNotFoundError:pass
            stdout=authority/'job/stdout.log'
            if stdout.exists() and 'started' in stdout.read_text() and any('/usr/bin/python3' in v['executable'] for v in observations):break
            time.sleep(.01)
        assert any(v['executable']==str(binary) for v in observations)
        assert any(v['executable']==APPROVED_BWRAP for v in observations)
        write_record(authority/'owned-process-creation-policy.json',observations)
        write_record(gate,{'generated_release':True})
        receipt=job.wait()
        validate_completion(authority/'job',operation_id=source.operation_id,receipt_sha256=digest(receipt),snapshot_id=source.sha256,source_manifest_sha256=source.sha256)
        command=json.loads((authority/'job/stdout.log').read_text().splitlines()[-1])
        assert command['denials']==2
        actual=inventory_codex_runtime(runtime,binary,expected,runtime_binding=binding)
        write_record(authority/'runtime-objects.json',objects(runtime))
        write_record(authority/'runtime-inventory.json',actual)
        inputs.persist(source.operation_id,'managed-job-completion',{'receipt_sha256':digest(receipt)})
        admission='not_attempted_runtime_failed'
        if case!='control':
            assert actual['findings']==[] and len(actual['validated_references'])==4
            assert command['command_umask']=='0077'
            try:
                capture=inputs.capture(source,job.process_result(),claimed_changes=('greeting.py',))
                decision=inputs.admit(source,capture)
                admission={'accepted':decision.accepted,'violations':decision.violations}
            except CandidateError as error:
                admission={'capture_rejected':str(error)}
            # This fixed native probe has no proposal intent. Current admission
            # must reject it; complete proposal/admission is exercised by the
            # separate managed proposal and contained offline demonstrations.
            assert admission=={'capture_rejected':'candidate_proposal_intent_missing'},admission
            assert (Path(source.directory)/'greeting.py').read_text()==UPDATED_IMPLEMENTATION
            if case in ('in-place','atomic-preserve'):
                assert command['source_after']==command['source_before']
            elif case=='atomic-default':assert command['source_after']=='0o600'
            elif case=='mode-change':assert command['source_after']=='0o755'
        else:assert actual['findings']
        scan=scan_smoke_artifacts(authority);assert not scan['findings']
        write_record(authority/'authority-scan.json',scan)
        summary[case]={'runtime_binding_sha256':digest(binding),'receipt_sha256':digest(receipt),
            'managed_service_umask':receipt['terminal']['UMask'],'command':command,
            'inventory':actual,'admission':admission,'authority_scan':scan}
        write_record(authority/'result.json',summary[case])
        print(case,'findings',len(actual['findings']),'references',len(actual['validated_references']),admission,flush=True)
        assert mask()==controller_mask
    write_record(root/'result.json',{'controller_umask_before':controller_mask,'controller_umask_after':mask(),
        'launch_facts':observe_parent_launch(),'cases':summary,'real_model_calls':0})


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path)
    p.add_argument('--cases',nargs='+',choices=('control','in-place','atomic-preserve','atomic-default','mode-change'),default=['control','in-place','atomic-preserve','atomic-default','mode-change'])
    args=p.parse_args();main(args.root,args.cases)
