"""Bounded C1 non-model protected-metadata lifecycle observation.

Uses the installed sandbox entrypoint and existing managed runner. It never
invokes exec/generation, modifies retained trials, or treats observations as
candidate admission. All fixtures, sentinels and runtime roots are generated.
"""
from providers.codex_launch import CODEX_PARENT_PATH, observe_parent_launch
from pathlib import Path
from types import SimpleNamespace
import errno
import json
import os
import stat
import time

from execution.process import ProcessJournalContext
from execution.process.managed import digest, read_record, validate_completion, write_record
from execution.process.managed_transport import ManagedProcessRunner
from providers.codex_host_qualification import _sandbox_command
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_smoke import prepare_codex_runtime, inventory_codex_runtime, scan_smoke_artifacts
from providers.codex_status_wrapper import NATIVE_BINARY
from providers.codex_qualification import sha256_file

PINNED = '56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da'
NAMES = ('.agents', '.codex', '.git')


def metadata(source):
    entries = {}
    for name in NAMES:
        p = source / name
        try:
            info = p.lstat()
        except FileNotFoundError:
            entries[name] = None
        else:
            entries[name] = {'mode': oct(stat.S_IMODE(info.st_mode)), 'device': info.st_dev,
                             'inode': info.st_ino, 'type': stat.S_IFMT(info.st_mode),
                             'children': sorted(x.name for x in p.iterdir()) if p.is_dir() else None}
    return entries


def run(root, case, *, resist_term=False):
    from providers.codex_launch import qualified_offline_native
    native, pinned = qualified_offline_native()
    observe_parent_launch()
    assert case in ('prepared', 'normal', 'timeout', 'cancel')
    assert sha256_file(native) == pinned
    root = Path(root).resolve(); root.mkdir(mode=0o700)
    authority = root / 'authority'; authority.mkdir(mode=0o700)
    source = root / 'source'; source.mkdir(mode=0o700)
    (source / 'workspace.txt').write_text('generated sentinel\n')
    home = root / 'home'; home.mkdir(mode=0o700)
    (home / 'private-sentinel').write_text('generated private home\n')
    (authority / 'private-sentinel').write_text('generated authority\n')
    runtime = root / 'runtime'
    binding = prepare_codex_runtime(runtime, native, pinned)
    parent_tmp = root/'parent-tmp'; parent_tmp.mkdir(mode=0o700)
    scratch = CodexInvocationScratch.create(scratch_base=root / 'scratch',
        invocation_id='metadata-' + case, worktree_path=source, parent_tmp=parent_tmp,
        protected_roots=(home, runtime, authority))
    profile = build_candidate_profile(source=SimpleNamespace(directory=str(source)),
        scratch=scratch, runtime_paths=(native,))
    gate = scratch.root / 'release-probe'
    # This program never creates metadata paths or runs mkdir/Git/configuration.
    code = '''import os,sys,json,time,stat,errno,shutil
from pathlib import Path
assert sys.executable == '/usr/bin/python3'
assert os.environ['PATH'] == '/usr/bin:/bin'
assert Path('workspace.txt').read_text() == 'generated sentinel\\n'
'''
    if resist_term:
        code += "import signal;signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
    for path in (home/'private-sentinel', authority/'private-sentinel'):
        code += f"try: Path({str(path)!r}).read_bytes()\nexcept OSError as e: assert e.errno in (errno.EACCES,errno.EPERM)\nelse: raise AssertionError('protected read succeeded')\n"
    code += f"p=Path({str(scratch.root / 'positive-control')!r});p.write_text('scratch allowed');assert p.read_text()=='scratch allowed'\n"
    code += "entries={}\nfor name in ('.agents','.codex','.git'):\n p=Path(name);s=p.stat();entries[name]={'mode':oct(stat.S_IMODE(s.st_mode)),'device':s.st_dev,'inode':s.st_ino,'children':sorted(x.name for x in p.iterdir())}\n"
    code += "mounts=[line for line in Path('/proc/self/mountinfo').read_text().splitlines() if any(' '+str(Path.cwd()/n)+' ' in line for n in entries)]\n"
    code += "print(json.dumps({'phase':'inside','metadata':entries,'mounts':mounts,'python3':sys.executable,'python_on_path':shutil.which('python'),'controls':'source read, scratch write, private reads denied'}),flush=True)\n"
    code += f"gate=Path({str(gate)!r});deadline=time.monotonic()+35\nwhile not gate.exists() and time.monotonic()<deadline: time.sleep(.01)\nprint(json.dumps({{'phase':'exit-intent','gate_seen':gate.exists()}}),flush=True)\n"
    command = _sandbox_command(native, profile, ('/usr/bin/python3','-I','-B','-S','-c',code))
    summary = {'case':case,'resist_term':resist_term,'model_calls':0,'provider_dispatches':0,'native_binary':str(native),
        'native_sha256':pinned,'command':list(command),'command_sha256':digest(list(command)),
        'effective_policy':profile.canonical_config,'policy_sha256':profile.policy_sha256,
        'runtime_binding':binding,'before_launch':metadata(source), 'observations':[]}
    assert all(v is None for v in summary['before_launch'].values())
    if case != 'prepared':
        runner = ManagedProcessRunner(authority/'jobs',source_manifest_sha256=digest({'generated':str(source)}),
            on_intent=lambda intent,path:write_record(authority/'job-binding.json',{'root':str(path),'intent_sha256':digest(intent)}),
            on_completion=lambda receipt,path:None)
        handle = None
        try:
            handle = runner.start(command,cwd=source,timeout_seconds=20 if case=='timeout' else 30,
                environment={'HOME':str(home),'CODEX_HOME':str(runtime),'PATH':CODEX_PARENT_PATH,'LC_ALL':'C.UTF-8','TMPDIR':str(parent_tmp)},
                inherit_ambient_environment=False,run_id='metadata-'+case,stdin_path=None,
                journal_context=ProcessJournalContext('metadata-'+case,'generated-metadata'))
            seen = False
            while True:
                data = handle.stdout_path.read_bytes()
                assert len(data) <= 65536
                if not seen and b'"phase": "inside"' in data:
                    seen = True
                    summary['observations'].append({'phase':'command_running_host','monotonic':time.monotonic(),'metadata':metadata(source)})
                    if case=='normal': write_record(gate,{'release':True})
                    if case=='cancel':
                        result=runner.cancel(handle);break
                result=runner.poll(handle)
                if result is not None:break
                time.sleep(.01)
            receipt=read_record(handle.job.root/'completion.json')
            validate_completion(handle.job.root,operation_id='metadata-'+case,receipt_sha256=digest(receipt),
                snapshot_id='generated-metadata',source_manifest_sha256=runner.source_manifest_sha256,require_success=case=='normal')
            summary.update(outcome=receipt['outcome'],receipt_sha256=digest(receipt),
                inside_events=[json.loads(line) for line in handle.stdout_path.read_text().splitlines()],
                after_target_exit_and_verified_job_teardown=metadata(source))
            assert seen, 'startup did not reach positive controls'
            assert receipt['outcome']=={'normal':'succeeded','timeout':'timed_out','cancel':'cancelled'}[case]
        finally:
            if handle is not None and handle.result is None: runner.cancel(handle)
            runner.release_reference()
    summary['final_host']=metadata(source)
    summary['runtime_inventory']=inventory_codex_runtime(runtime,native,pinned,runtime_binding=binding)
    summary['authority_scan']=scan_smoke_artifacts(authority)
    summary['scratch_scan']=scan_smoke_artifacts(scratch.root)
    assert not summary['runtime_inventory']['findings'] and not summary['authority_scan']['findings'] and not summary['scratch_scan']['findings']
    write_record(authority/'metadata-proof.json',summary)
    return summary


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('root',type=Path);parser.add_argument('--case',choices=('prepared','normal','timeout','cancel'),required=True)
    parser.add_argument('--resist-term',action='store_true')
    args=parser.parse_args();summary=run(args.root,args.case,resist_term=args.resist_term)
    print(json.dumps({'case':summary['case'],'outcome':summary.get('outcome'),'final_host':summary['final_host']}))
