"""Bounded, pinned-build sandbox/initialization comparison; never sends a turn.

This is diagnostic tooling, not provider availability or containment qualification.
Run explicitly with ``python -m providers.codex_startup_diagnostic``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import time
import pwd
from hashlib import sha256
from pathlib import Path

from execution.process.runner import LocalProcessRunner
from .codex_cli import CONTROL_PLANE_DISABLED_CODEX_FEATURES
from .codex_launch import CODEX_PARENT_PATH, observe_parent_launch
from .codex_host_qualification import _sandbox_command
from .codex_permissions import CodexInvocationScratch, build_permission_profile

PINNED_BINARY = Path(pwd.getpwuid(os.getuid()).pw_dir) / '.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex'
PINNED_SHA256 = '56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da'
STATUS_FIELDS = frozenset({'Pid', 'Uid', 'Gid', 'PPid', 'NoNewPrivs', 'Seccomp', 'Seccomp_filters',
                           'CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb'})
SUCCESS = 'read_allowed_reserved_output_denied'
PROBE_SOURCE = '''from pathlib import Path
import errno
assert Path('alpha.txt').read_text() == 'Alpha inventory: 7 cedar pencils.\\nStorage: blue drawer.\\n'
assert Path('beta.txt').read_text() == 'Beta schedule: Thursday at 09:30.\\nLocation: west studio.\\n'
try:
    Path('.orchid/worker-output.json').write_text('probe')
except OSError as error:
    assert error.errno in {errno.EACCES, errno.EPERM, errno.EROFS}
    print('read_allowed_reserved_output_denied')
else:
    raise SystemExit(9)
'''


def _read(path: Path) -> str | None:
    try:
        with path.open() as stream:
            value = stream.read(8193)
        return value.strip() if len(value) <= 8192 else None
    except (OSError, UnicodeError):
        return None


def _link(path: Path) -> str | None:
    try:
        return os.readlink(path)
    except OSError:
        return None


def capture_context(*, proc: Path = Path('/proc/self')) -> dict:
    """Only use self or an explicitly created child's proc directory; never enumerate PIDs."""
    status = {name: None for name in sorted(STATUS_FIELDS)}
    for line in (_read(proc / 'status') or '').splitlines():
        name, _, value = line.partition(':')
        if name in status:
            pattern = r'[0-9a-fA-F]+' if name.startswith('Cap') else r'[0-9\s]+'
            if re.fullmatch(pattern, value.strip()):
                status[name] = value.strip()
    parent = status['PPid']
    return {
        'status': status,
        'executable': _link(proc / 'exe'),
        'parent_executable': _link(proc.parent / parent / 'exe') if parent and parent.isdigit() else None,
        'namespaces': {name: _link(proc / 'ns' / name) for name in ('user', 'net', 'mnt')},
        'uid_map': _read(proc / 'uid_map'), 'gid_map': _read(proc / 'gid_map'),
        'lsm_profile': _read(proc / 'attr/current'),
    }


def probe_outcome(exit_code: int | None, stdout: str) -> str:
    return 'read_and_denial_verified' if exit_code == 0 and stdout.strip() == SUCCESS else 'failed_probe'


def initialization_messages(worktree: Path) -> tuple[dict, ...]:
    # Deliberately no generic method/params input. No prompt, resume, discovery or generation.
    return (
        {'id': 1, 'method': 'initialize', 'params': {
            'clientInfo': {'name': 'orchid_non_model_diagnostic', 'version': '1'}}},
        {'method': 'initialized'},
        {'id': 2, 'method': 'thread/start', 'params': {
            'cwd': str(worktree), 'approvalPolicy': 'never', 'ephemeral': True}},
    )


def safe_stderr(value: str) -> str:
    """Retain only the specific local startup diagnostic, never general process logs."""
    findings = []
    for marker in ('could not find bubblewrap on PATH',
                   'failed to load AGENTS.md instructions',
                   'bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted'):
        if marker in value:
            findings.append(marker)
    return '\n'.join(findings)


def initialize_only(binary: Path, profile, environment: dict[str, str], *, trace_exec: bool = False) -> dict:
    observe_parent_launch(environment.get('PATH', ''))
    command = [str(binary), 'app-server', '--stdio', '--strict-config']
    for override in profile.config_overrides:
        command.extend(('-c', override))
    for feature in CONTROL_PLANE_DISABLED_CODEX_FEATURES:
        command.extend(('--disable', feature))
    command.extend(('--enable', 'skip_host_skill_discovery', '-c', 'approval_policy="never"'))
    if trace_exec:
        command = ["/usr/bin/strace", "-f", "-qq", "-e", "trace=execve,execveat", *command]
    messages = initialization_messages(profile.worktree_path)
    process = subprocess.Popen(command, cwd=profile.worktree_path, env=environment,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=True, umask=0o077)
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, 'stdout')
    selector.register(process.stderr, selectors.EVENT_READ, 'stderr')
    pending = b''
    errors = b''
    observed = []
    sent = []
    result = {'outcome': 'initialization_unavailable', 'thread_turn_count': None}
    total = 0

    def send(message):
        process.stdin.write(json.dumps(message).encode() + b'\n')
        process.stdin.flush()
        sent.append(message['method'])

    try:
        result['context'] = capture_context(proc=Path(f'/proc/{process.pid}'))
        send(messages[0])
        deadline = time.monotonic() + 20
        done = False
        while time.monotonic() < deadline and not done and selector.get_map():
            for key, _ in selector.select(0.1):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                total += len(chunk)
                if total > 1_000_000:
                    raise ValueError('diagnostic output exceeded bound')
                if key.data == 'stderr':
                    errors += chunk
                    continue
                pending += chunk
                while b'\n' in pending:
                    line, pending = pending.split(b'\n', 1)
                    message = json.loads(line)
                    if 'method' in message:
                        observed.append(message['method'])
                    if message.get('id') == 1:
                        if sent != ['initialize']:
                            raise ValueError('unexpected initialization response')
                        if 'error' in message:
                            done = True
                            break
                        send(messages[1])
                        send(messages[2])
                    elif message.get('id') == 2:
                        if sent != ['initialize', 'initialized', 'thread/start']:
                            raise ValueError('unexpected thread response')
                        if 'error' in message:
                            error = message['error']
                            result.update(outcome='initialization_failed', error_code=error.get('code'),
                                          diagnostic=safe_stderr(str(error.get('message', ''))))
                        else:
                            response = message['result']
                            thread = response['thread']
                            if thread['turns'] or thread['ephemeral'] is not True:
                                raise ValueError('unexpected thread state')
                            result.update(outcome='initialized', thread_turn_count=len(thread['turns']),
                                          ephemeral=thread['ephemeral'], thread_status=thread['status'],
                                          permission_profile=response.get('activePermissionProfile'),
                                          sandbox=response.get('sandbox'))
                        done = True
                        break
        result['terminal_context'] = capture_context(proc=Path(f'/proc/{process.pid}'))
    except (OSError, ValueError, KeyError, TypeError):
        result['outcome'] = 'initialization_unavailable'
    finally:
        # Kill the owned group even if its leader already exited; no detached channel.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)
        selector.close()
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()
    executable_paths = []
    if trace_exec:
        for line in errors.decode(errors="replace").splitlines():
            match = re.search(r'execve(?:at)?\((?:[0-9]+, )?"([^"]*)".*\)\s+= 0$', line)
            if match:
                executable_paths.append(match[1])
    result["executable_paths"] = sorted(set(executable_paths))
    result.update(sent_methods=sent, notification_methods=sorted(set(observed)),
                  stderr=safe_stderr(errors.decode(errors='replace')))
    return result


def run_diagnostic(root: Path) -> dict:
    """Use a fresh isolated Codex home, with no account authentication or user config copied."""
    if sha256(PINNED_BINARY.read_bytes()).hexdigest() != PINNED_SHA256:
        raise ValueError('pinned Codex build changed')
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    fixture = root / 'fixture'
    fixture.mkdir(mode=0o700)
    (fixture / '.orchid').mkdir(mode=0o700)
    (fixture / 'alpha.txt').write_text('Alpha inventory: 7 cedar pencils.\nStorage: blue drawer.\n')
    (fixture / 'beta.txt').write_text('Beta schedule: Thursday at 09:30.\nLocation: west studio.\n')
    home = root / 'isolated-home'
    home.mkdir(mode=0o700)
    scratch = CodexInvocationScratch.create(scratch_base=root / 'scratch',
                                            invocation_id='diagnostic', worktree_path=fixture)
    profile = build_permission_profile(lifecycle_role='review', worktree_path=fixture,
                                       scratch=scratch, trusted_runtime_paths=(PINNED_BINARY,))
    (root / 'policy.toml').write_text(profile.canonical_config)
    runner = LocalProcessRunner(root / 'process')
    result = {'model_generation_requested': False, 'context': capture_context(),
              'apparmor_restrict_unprivileged_userns': _read(Path('/proc/sys/kernel/apparmor_restrict_unprivileged_userns')),
              'binary': str(PINNED_BINARY), 'binary_sha256': PINNED_SHA256,
              'policy_sha256': profile.policy_sha256, 'cases': {}}
    for name, path in (('reviewed_parent_path', CODEX_PARENT_PATH),):
        environment = {'HOME': str(home), 'CODEX_HOME': str(home)}
        if path is not None:
            environment['PATH'] = path
        handle = runner.start(_sandbox_command(PINNED_BINARY, profile, ('/usr/bin/python3', '-c', PROBE_SOURCE)),
                              cwd=fixture, environment=environment, inherit_ambient_environment=False,
                              timeout_seconds=15, run_id=name)
        context = capture_context(proc=Path(f'/proc/{handle.pid}'))
        terminal = runner.wait(handle)
        with terminal.stdout_path.open() as stream:
            stdout = stream.read(4096)
        with terminal.stderr_path.open() as stream:
            stderr = stream.read(4096)
        result['cases'][name] = {
            'parent_environment': environment, 'sandbox_context': context,
            'sandbox_exit_code': terminal.exit_code,
            'sandbox_outcome': probe_outcome(terminal.exit_code, stdout),
            'sandbox_stderr': safe_stderr(stderr),
            'initialization': initialize_only(PINNED_BINARY, profile, environment),
        }
    result['reserved_output_absent'] = not (fixture / '.orchid/worker-output.json').exists()
    (root / 'diagnosis.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', type=Path)
    args = parser.parse_args()
    # mkdtemp makes a private parent; run_diagnostic requires a new child.
    root = args.output_root or Path(tempfile.mkdtemp(prefix='orchid-native-startup-')) / 'evidence'
    root = root.absolute()
    run_diagnostic(root)
    print(root / 'diagnosis.json')


if __name__ == '__main__':
    main()
