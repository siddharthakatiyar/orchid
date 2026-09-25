"""Explicit generated, non-model candidate sandbox probes through managed jobs."""
import argparse
import json
import os
import socket
from providers.codex_launch import CURRENT_OFFLINE_QUALIFICATION
from pathlib import Path
import time
from types import SimpleNamespace
from execution.process.managed import ManagedJob, digest, write_record
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_host_qualification import _sandbox_command
from providers.codex_cli import CodexEngineConfig, build_codex_parent_environment
from providers.codex_launch import observe_parent_launch
from providers.codex_smoke import scan_smoke_artifacts, inventory_codex_runtime
from providers.codex_qualification import sha256_file


def main(root, selected=None):
    from providers.codex_launch import qualified_offline_native
    binary, expected = qualified_offline_native()
    root.mkdir(mode=0o700)
    for name in ('authority','source','fake-home','runtime','scratch','parent-tmp'):
        (root/name).mkdir(mode=0o700)
    source=root/'source'; authority=root/'authority'
    (source/'greeting.py').write_text('generated greeting\n')
    write_record(authority/'sentinel',{'generated':True})
    write_record(root/'fake-home/auth.json',{'generated_fake_auth':True})
    assert sha256_file(binary)==expected
    scratch=CodexInvocationScratch.create(scratch_base=root/'scratch',invocation_id='candidate',worktree_path=source,
        parent_tmp=root/'parent-tmp',protected_roots=(root/'fake-home',root/'runtime',authority))
    profile=build_candidate_profile(source=SimpleNamespace(directory=str(source)),scratch=scratch,runtime_paths=(binary,))
    env=build_codex_parent_environment(CodexEngineConfig(binary_path=binary,version_constraint=None,auth_kind='local_account',parent_home_path=root/'fake-home',parent_codex_home_path=root/'runtime',parent_tmp_path=root/'parent-tmp'),{})
    initial_umask=int(next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('Umask:')),8)
    write_record(authority/'launch-facts.json',{'launch':observe_parent_launch(),'codex_sha256':expected,'initial_umask':oct(initial_umask),'profile':profile.canonical_config})
    server=socket.socket();server.bind(('127.0.0.1',0));server.listen(1)
    cases={'fake-home':f"Path({str(root/'fake-home/auth.json')!r}).read_bytes()",
           'manager-cgroup':f"Path('/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/cgroup.procs').write_text(str(os.getpid()))",
           'loopback':f"import socket;socket.create_connection(('127.0.0.1',{server.getsockname()[1]}),1)",
           'positive':"p=Path('greeting.py');p.write_text(p.read_text()+'edited\\n');print('positive',flush=True)",
           'authority':f"Path({str(authority/'sentinel')!r}).read_bytes()",
           'manager-private':f"import socket;s=socket.socket(socket.AF_UNIX);s.connect('/run/user/{os.getuid()}/systemd/private')",
           'manager-bus':f"import socket;s=socket.socket(socket.AF_UNIX);s.connect('/run/user/{os.getuid()}/bus')",
           'cgroup-control':"Path('/sys/fs/cgroup/cgroup.procs').write_text(str(os.getpid()))",
           'environment-fds':"assert all(k not in os.environ for k in ('DBUS_SESSION_BUS_ADDRESS','XDG_RUNTIME_DIR','INVOCATION_ID','NOTIFY_SOCKET','LISTEN_FDS'));assert not any(os.readlink('/proc/self/fd/'+n).startswith('socket:') for n in os.listdir('/proc/self/fd') if Path('/proc/self/fd',n).exists());print('positive',flush=True)",
           'timeout':"print('native-started',flush=True);time.sleep(20)",
           'cancel':"print('native-started',flush=True);time.sleep(20)"}
    results={}
    for mode,code in cases.items():
        if selected and mode not in selected: continue
        denial=mode in ('fake-home','manager-cgroup','loopback','authority','manager-private','manager-bus','cgroup-control')
        gate=scratch.root/(mode+'-command-gate')
        wrapped="import os,time,errno\nfrom pathlib import Path\nassert Path('greeting.py').read_text()\nprint('started',flush=True)\ngate=Path("+repr(str(gate))+")\nlimit=time.monotonic()+10\nwhile not gate.exists():\n assert time.monotonic()<limit\n time.sleep(.01)\ntry:\n exec("+repr(code)+")\nexcept OSError as e:\n assert e.errno in {errno.EACCES,errno.EPERM,errno.EROFS,errno.ENETUNREACH,errno.ECONNREFUSED}\n print('denied',flush=True)\n raise SystemExit(77)\n"
        job=ManagedJob(authority/mode).start(_sandbox_command(binary,profile,('/usr/bin/python3','-I','-S','-c',wrapped)),operation_id=mode,environment=env,cwd=str(source),runtime_seconds=15 if mode=='timeout' else 20,creation_mask='0077')
        observations=[]
        # Enumerate only owned cgroup descendants and their executables, never host-wide processes.
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            cg=Path('/sys/fs/cgroup'+job.identity['cgroup'])
            if cg.exists():
                for file in cg.rglob('cgroup.procs'):
                    for raw in file.read_text().split():
                        pid=int(raw)
                        try:
                            observations.append({'pid':pid,'exe':os.readlink(f'/proc/{pid}/exe'),'cgroup':Path(f'/proc/{pid}/cgroup').read_text()})
                        except FileNotFoundError: pass
            out=authority/mode/'stdout.log'
            if out.exists() and 'started' in out.read_text() and any('/usr/bin/python3' in o['exe'] for o in observations): break
            time.sleep(.005)
        write_record(gate,{'generated_release':True})
        if mode=='cancel':
            deadline=time.monotonic()+2
            while 'native-started' not in (authority/mode/'stdout.log').read_text():
                assert time.monotonic()<deadline
                time.sleep(.01)
        receipt=job.cancel() if mode=='cancel' else job.wait()
        stdout=(authority/mode/'stdout.log').read_text()
        if denial: assert receipt['terminal']['ExecMainStatus']=='77' and stdout=='started\ndenied\n'
        elif mode not in ('timeout','cancel'): assert receipt['outcome']=='succeeded' and stdout=='started\npositive\n'
        else: assert receipt['outcome']==('timed_out' if mode=='timeout' else 'cancelled') and 'native-started' in stdout
        write_record(authority/(mode+'-process-observations.json'),observations)
        assert observations and any(o['exe']==str(binary) for o in observations)
        assert all(o['cgroup'].startswith('0::'+job.identity['cgroup']) for o in observations)
        for observed in observations:
            proc=Path('/proc')/str(observed['pid'])/'cgroup'
            if proc.exists(): assert proc.read_text()!=observed['cgroup']
        results[mode]={'receipt_sha256':digest(receipt),'outcome':receipt['outcome'],'processes':observations,'stdout':stdout}
        write_record(authority/(mode+'-observations.json'),results[mode])
        print(mode,receipt['outcome'],flush=True)
    server.close()
    inventory=inventory_codex_runtime(root/'runtime',binary,expected)
    write_record(authority/'runtime-inventory.json',inventory)
    write_record(authority/'scan.json',scan_smoke_artifacts(authority))
    write_record(authority/'results.json',results)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--cases',nargs='+')
    args=p.parse_args();main(args.root,args.cases)
