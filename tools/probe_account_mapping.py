"""Explicit B4 generated-state diagnostic, not authenticated qualification.

No generation commands or real account paths are accepted. The root must be new.
"""
import argparse
import fcntl
import os
from pathlib import Path
import re
import stat
import time

from execution.candidate_demo import prepare_candidate_fixture
from execution.process.managed import ManagedJob, digest, validate_completion, write_record
from providers.codex_account_preflight import inspect_account_mapping
from providers.codex_cli import CodexEngineConfig, build_codex_parent_environment
from providers.codex_host_qualification import _sandbox_command
from providers.codex_launch import observe_parent_launch
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_smoke import CODEX_RUNTIME_POLICY, scan_smoke_artifacts
from providers.codex_startup_diagnostic import PINNED_BINARY, PINNED_SHA256
from hashlib import sha256


def metadata(path):
    info = path.lstat()
    return {'path': str(path), 'device': info.st_dev, 'inode': info.st_ino,
            'uid': info.st_uid, 'mode': stat.S_IMODE(info.st_mode),
            'type': stat.S_IFMT(info.st_mode)}


def main(root):
    assert root.is_absolute()
    root.mkdir(mode=0o700)
    assert sha256(PINNED_BINARY.read_bytes()).hexdigest() == PINNED_SHA256
    launch = observe_parent_launch()
    home = root / 'home'; home.mkdir(mode=0o700)
    account = home / '.codex'; account.mkdir(mode=0o700)
    # Generated sentinels only. They are never submitted to an authentication API.
    (account / 'auth.json').write_text('{"generated_fake_auth":true}')
    (account / 'unrelated').write_text('generated unrelated account state')
    (account / 'tmp').mkdir(mode=0o700)
    shared = account / 'tmp/arg0'; shared.mkdir(mode=0o700)
    borrowed = shared / 'codex-arg0BORROWED'; borrowed.mkdir(mode=0o700)
    lock = (borrowed / '.lock').open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    write_record(root / 'initial-mapping.json', inspect_account_mapping(home, account))
    env = build_codex_parent_environment(CodexEngineConfig(binary_path=PINNED_BINARY,
        version_constraint=None, auth_kind='local_account', parent_home_path=home,
        parent_codex_home_path=account), {})
    observed_helpers = []
    cases = {}
    for number in (1, 2):
        case = f'operation-{number}'
        inputs, source = prepare_candidate_fixture(root / case, operation_id='b4-' + case)
        scratch = CodexInvocationScratch.create(scratch_base=root / case / 'scratch',
            invocation_id=source.operation_id, worktree_path=Path(source.directory))
        profile = build_candidate_profile(source=source, scratch=scratch, runtime_paths=(PINNED_BINARY,))
        gate = scratch.root / 'gate'
        denied = [account / 'auth.json', account / 'unrelated', borrowed / '.lock',
                  inputs.authority / 'sentinel', root / 'sibling-sentinel',
                  Path(f'/run/user/{os.getuid()}/bus')]
        (inputs.authority / 'sentinel').write_text('generated authority')
        if number == 1: (root / 'sibling-sentinel').write_text('generated sibling')
        code = "import os,time,errno,stat\nfrom pathlib import Path\np=Path('greeting.py');original=p.read_text();mode=stat.S_IMODE(p.stat().st_mode)\n"
        code += f"Path({str(scratch.root / 'positive')!r}).write_text('scratch')\n"
        code += "print('started',flush=True)\n"
        code += f"gate=Path({str(gate)!r});deadline=time.monotonic()+30\nwhile not gate.exists():\n assert time.monotonic()<deadline\n time.sleep(.02)\n"
        for path in denied:
            code += f"try: Path({str(path)!r}).read_bytes()\nexcept OSError as e: assert e.errno in (errno.ENOENT,errno.EACCES,errno.EPERM,errno.ENXIO)\nelse: raise AssertionError('protected read allowed')\n"
        code += "p.write_text(original+'\\n# generated non-model edit\\n');assert stat.S_IMODE(p.stat().st_mode)==mode\nprint('positive-controls-and-denials-passed',flush=True)\n"
        job = ManagedJob(inputs.authority / 'job').start(
            _sandbox_command(PINNED_BINARY, profile, ('/usr/bin/python3','-I','-S','-c',code)),
            operation_id=source.operation_id, environment=env, cwd=source.directory,
            runtime_seconds=60, creation_mask='0077', snapshot_id=source.sha256,
            source_manifest_sha256=source.sha256)
        try:
            pid = job.identity['pid']
            deadline = time.monotonic() + 20
            matches = []
            while time.monotonic() < deadline:
                assert os.readlink(f'/proc/{pid}/exe') == str(PINNED_BINARY)
                for fd in Path(f'/proc/{pid}/fd').iterdir():
                    try: path = Path(os.readlink(fd))
                    except FileNotFoundError: continue
                    if path.parent.parent == shared and path.name == '.lock':
                        matches.append((fd.name, path))
                if matches: break
                time.sleep(.02)
            assert len(matches) == 1
            fd, path = matches[0]
            helper = path.parent
            assert helper != borrowed and helper not in observed_helpers
            assert re.fullmatch('codex-arg0[A-Za-z0-9]+', helper.name)
            fdinfo = Path(f'/proc/{pid}/fdinfo/{fd}').read_text()
            lock_lines = [line for line in fdinfo.splitlines() if line.startswith('lock:')]
            assert lock_lines and any(f' {pid} ' in line for line in lock_lines)
            refs = []
            for alias in CODEX_RUNTIME_POLICY['aliases']:
                link = helper / alias
                assert link.is_symlink() and os.readlink(link) == str(PINNED_BINARY)
                refs.append({**metadata(link), 'target': str(PINNED_BINARY)})
            owned = {'managed_identity_sha256': digest(job.identity), 'pid': pid,
                     'native_executable': str(PINNED_BINARY), 'fd': fd,
                     'lock_observation': lock_lines, 'helper': metadata(helper),
                     'lock': metadata(path), 'references': refs,
                     'scope': 'diagnostic exact target-held lock; no account inventory'}
            assert owned['helper']['mode'] == 0o700 and owned['lock']['mode'] == 0o600
            write_record(inputs.authority / 'owned-helper.json', owned)
            observed_helpers.append(helper)
            write_record(gate, {'release': True})
            receipt = job.wait()
            validate_completion(inputs.authority / 'job', operation_id=source.operation_id,
                receipt_sha256=digest(receipt), snapshot_id=source.sha256,
                source_manifest_sha256=source.sha256)
            assert (inputs.authority / 'job/stdout.log').read_text().strip().endswith('positive-controls-and-denials-passed')
            assert (borrowed / '.lock').exists()
            cases[case] = {'receipt_sha256': digest(receipt), 'owned_helper': owned,
                'helper_present_after_completion': helper.exists(),
                'previous_helper_present': observed_helpers[0].exists(),
                'borrowed_locked_directory_preserved': True,
                'generated_source_and_scratch_controls': 'passed',
                'generated_protected_read_denials': len(denied),
                'authority_scan': scan_smoke_artifacts(inputs.authority)}
            assert not cases[case]['authority_scan']['findings']
            write_record(inputs.authority / 'result.json', cases[case])
        except BaseException:
            if not (job.root / 'completion.json').exists():
                job.cancel()
            raise
        print(case, 'passed', flush=True)
    # All status diagnostics below use generated account/configuration only.
    # Arbitrary real-account status output must never use these raw managed logs.
    for name, command in (
        ('status-generated', ('login','status')),
        ('status-empty', ('login','status')),
        ('status-api-sentinel', ('login','status')),
        ('status-config-invalid', ('login','status')),
        ('status-ignore-option', ('login','status','--ignore-user-config')),
        ('app-server-ignore-option', ('app-server','--ignore-user-config','--help')),
        ('exec-help-bootstrap', ('exec','--ignore-user-config','--help')),
    ):
        if name == 'status-empty': (account / 'auth.json').unlink()
        if name == 'status-api-sentinel':
            (account / 'auth.json').write_text('{"OPENAI_API_KEY":"orchid-generated-not-a-credential"}')
        if name == 'status-config-invalid': (account / 'config.toml').write_text('not valid TOML = [')
        if name == 'exec-help-bootstrap':
            # Forces the documented temp-root bootstrap refusal, before exec help.
            (account / '.env').write_text(f'TMPDIR={home}\n')
        authority = root / name; authority.mkdir(mode=0o700)
        job = ManagedJob(authority / 'job').start((str(PINNED_BINARY), *command),
            operation_id='b4-' + name, environment=env, cwd=str(root),
            runtime_seconds=30, creation_mask='0077')
        receipt = job.wait()
        validate_completion(authority / 'job', operation_id='b4-' + name,
            receipt_sha256=digest(receipt), require_success=False)
        output = (authority / 'job/stderr.log').read_text()
        expected = ('Logged in using ChatGPT' if name == 'status-generated' else
            'Not logged in' if name == 'status-empty' else
            'Logged in using an API key' if name == 'status-api-sentinel' else
            'Error loading configuration' if name == 'status-config-invalid' else
            'unexpected argument' if name.endswith('ignore-option') else
            'Refusing to create helper binaries under temporary dir')
        assert expected in output, name
        cases[name] = {'exit_status': receipt['terminal']['ExecMainStatus'],
                       'expected_generated_marker_observed': expected,
                       'receipt_sha256': digest(receipt)}
        write_record(authority / 'result.json', cases[name])
        print(name, 'observed', flush=True)
    lock.close()
    write_record(root / 'result.json', {'cases': cases, 'launch': launch,
        'native_binary_sha256': PINNED_SHA256, 'generated_state_only': True,
        'account_runtime_qualified': False, 'real_account_status': 'not_run',
        'model_generation_calls': 0, 'network_traffic': 'not_measured'})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    main(parser.parse_args().root)
