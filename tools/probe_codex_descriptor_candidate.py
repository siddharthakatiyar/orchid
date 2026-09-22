"""Fixed maintenance-only probes for the locally built descriptor correction.

This module grants no production readiness and accepts no arbitrary executable.
The build manifest and staged executable are pinned only after compilation.
"""
from pathlib import Path
import hashlib
import json
import os
import stat
import time

from execution.process.managed import digest, read_record, validate_completion, write_record
from execution.process.managed_transport import ManagedProcessRunner
from execution.process.runner import ProcessJournalContext
from providers.codex_host_qualification import _sandbox_command
from providers.codex_launch import CODEX_PARENT_PATH, observe_parent_launch, require_ordinary_controller
from providers.codex_permissions import CodexInvocationScratch, build_permission_profile
from providers.codex_smoke import prepare_codex_runtime, inventory_codex_runtime

OPERATION_ROOT = Path('/home/siddharthakatiyar/.orchid-codex-descriptor-20260922')
STAGED_BINARY = OPERATION_ROOT / 'staged/bin/codex'
BUILD_MANIFEST = OPERATION_ROOT / 'lock-reconciliation/staged-build-manifest.json'
# Pins recorded after the completed frozen build and static/version inspection.
STAGED_SHA256 = 'b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1'
MANIFEST_SHA256 = 'ce5f5e2189bb75d3cf7bca92d75893e326a85c397f6605c9c907fbfe1559818f'


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def candidate_identity():
    require_ordinary_controller()
    for path in (STAGED_BINARY, BUILD_MANIFEST):
        for ancestor in (path, *path.parents):
            info = ancestor.lstat()
            if stat.S_ISLNK(info.st_mode) or info.st_mode & 0o022:
                raise ValueError('unsafe staged candidate path')
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_gid != os.getegid() or info.st_nlink != 1):
            raise ValueError('staged candidate must be an owned regular file')
    if stat.S_IMODE(STAGED_BINARY.stat().st_mode) != 0o700:
        raise ValueError('staged executable must retain private executable mode')
    if file_hash(STAGED_BINARY) != STAGED_SHA256 or file_hash(BUILD_MANIFEST) != MANIFEST_SHA256:
        raise ValueError('staged candidate or build manifest identity changed')
    manifest = json.loads(BUILD_MANIFEST.read_text())
    if manifest['executable'] != {'path': str(STAGED_BINARY), 'sha256': STAGED_SHA256}:
        raise ValueError('staged executable build binding changed')
    return STAGED_BINARY, STAGED_SHA256


def traced_command(command, trace):
    return ('/usr/bin/strace', '-f', '-qq', '-v', '-s', '65535',
            '-e', 'trace=execve,execveat', '-o', str(trace),
            '/usr/bin/env', 'PATH=' + CODEX_PARENT_PATH, *command)


def descriptor_profile(profile):
    """Add two real denied files and two missing read masks; retain all scaffolds."""
    from dataclasses import replace
    from providers.codex_permissions import _toml_value
    files = dict(profile.filesystem)
    for name in ('README.md', 'test_greeting.py'):
        path = profile.worktree_path / name
        assert path.is_file() and not path.is_symlink()
        files[str(path)] = 'deny'
    for name in ('generated-missing-mask-a', 'generated-missing-mask-b'):
        path = profile.worktree_path / name
        assert not path.exists()
        files[str(path)] = 'read'
    overrides = (profile.config_overrides[0],
                 f'permissions.{profile.name}=' + _toml_value({'filesystem': files, 'network': dict(profile.network)}),
                 *profile.config_overrides[2:])
    canonical = '\n'.join(overrides) + '\n'
    result = replace(profile, filesystem=files, config_overrides=overrides,
                   canonical_config=canonical, canonical_sha256=hashlib.sha256(canonical.encode()).hexdigest(),
                   policy_sha256=digest({'maintenance_profile':canonical,'baseline':profile.policy_sha256}))

    from providers.codex_permissions import bind_temp_profile
    return bind_temp_profile(result)


def mask_boundary(trace):
    """Read actual execve argv, never synthesize a corrected Bubblewrap command."""
    executions = []
    for line in trace.read_text().splitlines():
        marker = 'execve("/opt/orchid/bubblewrap/0.12.0/bin/bwrap", '
        if 'execve("/usr/bin/bwrap"' in line:
            raise AssertionError('unexpected system Bubblewrap execution')
        if marker not in line:
            continue
        argv, _ = json.JSONDecoder().raw_decode(line.split(marker, 1)[1])
        masks = [{'operation': value, 'fd': int(argv[i+1]), 'target': argv[i+2]}
                 for i, value in enumerate(argv) if value in ('--ro-bind-data', '--file')]
        assert len({item['fd'] for item in masks}) == len(masks), masks
        executions.append({'argv': argv, 'masks': masks})
    return executions


def run_shell_case(root, name, targets):
    binary, binary_hash = candidate_identity()
    observe_parent_launch()
    root.mkdir(mode=0o700)
    worktree = root / 'worktree'; worktree.mkdir(mode=0o700)
    authority = root / 'authority'; authority.mkdir(mode=0o700)
    home = root / 'parent-home'; home.mkdir(mode=0o700)
    parent_tmp = home / 'tmp'; parent_tmp.mkdir(mode=0o700)
    runtime = root / 'runtime'
    binding = prepare_codex_runtime(runtime, binary, binary_hash)
    (worktree / 'workspace.txt').write_text('generated-workspace\n')
    for relative in targets:
        path = worktree / relative
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text('generated-protected\n')
        assert path.is_file() and path.read_text() == 'generated-protected\n'
    for private in (root/'fake-account', root/'scratch'/'sibling'):
        private.mkdir(mode=0o700,parents=True)
    (root/'scratch').chmod(0o700)
    scratch = CodexInvocationScratch.create(scratch_base=root/'scratch', invocation_id=name, worktree_path=worktree,
        parent_tmp=parent_tmp, protected_roots=(authority, runtime, root/'fake-account', root/'scratch'/'sibling'))
    from tools.probe_invocation_tmpdir import prepare_boundaries, shell_checks
    temp_targets, shared = prepare_boundaries(root, scratch, parent_tmp, authority, runtime)
    profile = build_permission_profile(lifecycle_role='review', worktree_path=worktree,
                                      scratch=scratch, trusted_runtime_paths=(binary,))
    (authority / 'policy.toml').write_text(profile.canonical_config)
    code = '''import errno,json,os
from pathlib import Path
assert Path('workspace.txt').read_text()=='generated-workspace\\n'
scratch=Path(SCRATCH_ROOT)/'positive'
scratch.write_text('generated-scratch');assert scratch.read_text()=='generated-scratch';scratch.unlink()
tmpdir_write={'allowed':False}
try:
 p=Path(os.environ['TMPDIR'])/'positive';p.write_text('generated-temp');assert p.read_text()=='generated-temp';p.unlink()
 tmpdir_write={'allowed':True}
except OSError as e:tmpdir_write={'allowed':False,'errno':e.errno,'path':str(p)}
assert os.environ['PATH']=='/usr/bin:/bin'
denials=[]
for target in TARGETS:
 try:Path(target).read_bytes()
 except OSError as e:
  assert e.errno in (errno.EACCES,errno.EPERM),(target,e.errno)
  denials.append({'path':target,'errno':e.errno})
 else:raise AssertionError(target)
status=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
facts={key:status[key].strip() for key in ('CapEff','CapPrm','NoNewPrivs','Seccomp')}
assert int(facts['CapEff'],16)==0 and int(facts['CapPrm'],16)==0 and facts['NoNewPrivs']=='1' and facts['Seccomp']=='2',facts
attachment=Path('/proc/self/attr/current').read_text().strip()
assert attachment=='orchid_bwrap_012//&orchid_unpriv_bwrap_012 (enforce)',attachment
descriptors={}
for fd in os.listdir('/proc/self/fd'):
 if int(fd)>2:
  try:descriptors[fd]=os.readlink('/proc/self/fd/'+fd)
  except FileNotFoundError:pass
assert not descriptors,descriptors
print(json.dumps({'positive_source_read':True,'positive_scratch':True,'tmpdir_write':tmpdir_write,'denials':denials,'attachment':attachment,'status':facts,'extra_descriptors':descriptors,'uid_map':Path('/proc/self/uid_map').read_text(),'gid_map':Path('/proc/self/gid_map').read_text(),'command_path':os.environ['PATH']}),flush=True)
raise SystemExit(0 if tmpdir_write['allowed'] else 1)
'''.replace('TARGETS', repr(targets)).replace('SCRATCH_ROOT',repr(str(scratch.root)))
    code = code.replace("assert os.environ['PATH']", shell_checks(scratch, temp_targets) + "assert os.environ['PATH']")
    code = code.replace("'positive_source_read':True", "'temp_checks':temp_checks,'positive_source_read':True")
    code = code.replace("status=dict", "try:Path('workspace.txt').write_text('forbidden')\nexcept OSError as e:assert e.errno in (errno.EROFS,errno.EACCES,errno.EPERM),e.errno\nelse:raise AssertionError('read-only source writable')\nstatus=dict")
    from providers.codex_permissions import temp_mapping_record
    write_record(authority/'temp-mapping.json', temp_mapping_record(profile))
    trace = authority / 'exec.trace'
    command = traced_command(_sandbox_command(binary, profile, ('/usr/bin/python3','-I','-B','-S','-c',code)), trace)
    source_hash = digest({'generated_case': name, 'targets': targets})
    runner = ManagedProcessRunner(authority/'jobs', source_manifest_sha256=source_hash,
                                  on_intent=lambda i,p:None, on_completion=lambda r,p:None)
    handle = runner.start(command, cwd=worktree, timeout_seconds=30,
        environment={'HOME':str(home),'CODEX_HOME':str(runtime),'PATH':'/usr/bin:/bin',
                     'TMPDIR':str(parent_tmp),'LC_ALL':'C.UTF-8'},
        inherit_ambient_environment=False,run_id=name,stdin_path=None,
        journal_context=ProcessJournalContext(name,source_hash))
    try:
        while runner.poll(handle) is None: time.sleep(.02)
        receipt = read_record(handle.job.root/'completion.json')
        validate_completion(handle.job.root,operation_id=name,receipt_sha256=digest(receipt),
                            snapshot_id=source_hash,source_manifest_sha256=source_hash,require_success=False)
        inventory = inventory_codex_runtime(runtime,binary,binary_hash,runtime_binding=binding)
        result = {'managed_root':str(handle.job.root),'completion_sha256':digest(receipt),
                  'outcome':receipt['outcome'],'stdout':handle.stdout_path.read_text(),
                  'stderr':handle.stderr_path.read_text(),'runtime_inventory':inventory,
                  'boundary':mask_boundary(trace),'native_sha256':binary_hash,
                  'policy_sha256':profile.policy_sha256,'temp_binding_sha256':profile.temp_binding_sha256,'model_calls':0}
        write_record(authority/'result.json',result)
        assert not inventory['findings'], inventory
        assert result['boundary']
        for launch in result['boundary']:
            assert ('--tmpfs',str(scratch.tmp)) not in tuple(zip(launch['argv'],launch['argv'][1:]))
        from providers.codex_smoke import scan_smoke_artifacts
        authority_scan=scan_smoke_artifacts(authority)
        write_record(authority/'authority-scan.json',authority_scan)
        assert not authority_scan['findings'],authority_scan
        events=json.loads(result['stdout'])
        from tools.probe_invocation_tmpdir import require_temp_checks
        require_temp_checks(events,scratch)
        assert len(events['denials'])==len(targets)
        if targets:
            assert any(len(item['masks'])==len(targets) for item in result['boundary']), result['boundary']
        write_record(authority/'checks.json',{'result_sha256':digest(result),
            'descriptor_checks_passed':True,'tmpdir_write_passed':events['tmpdir_write']['allowed']})
        assert receipt['outcome']=='succeeded', result
        return result
    finally:
        if not (handle.job.root/'completion.json').exists(): runner.cancel(handle)
        runner.release_reference()
        (shared/'generated-sentinel').unlink()
        shared.rmdir()


def run_shell(root):
    root.mkdir(mode=0o700)
    deep = '/'.join([f'd{i}' for i in range(63)] + ['.env'])
    cases = [('zero', []), ('two', ['.env','.env.local']),
             ('three', ['.env','.env.a','.env.b']),
             ('retained', ['.env','.codex/control.txt',deep])]
    results={}
    for name, targets in cases:
        results[name] = run_shell_case(root/name, 'descriptor-'+name, targets)
    write_record(root/'shell-proof.json',results)
    return results
