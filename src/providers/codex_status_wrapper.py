"""Fixed local administrative status child; stdout contains only a closed record.

Executed by the existing managed launcher with Python -I -S. Native pipes are
memory-only, never inherited log/journal descriptors. No command argument,
credential input, login action, model prompt or generation entry point exists.
"""
from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import selectors
import stat
import subprocess
import sys
import time

NATIVE_BINARY = Path('/home/siddharthakatiyar/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex')
NATIVE_SHA256 = '56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da'
OUTPUT_LIMIT = 4096
STATUS_SECONDS = 10
STATUSES = frozenset({'local_account_label_observed', 'api_mode_observed',
                     'not_logged_in', 'configuration_error', 'status_unavailable'})
REASONS = frozenset({'native_label_only', 'incompatible_api_mode', 'native_not_logged_in',
                    'native_configuration_error', 'unexpected_output', 'output_limit',
                    'native_timeout', 'native_failed', 'wrapper_preflight_failed',
                    'wrapper_failed'})


def observation(status='status_unavailable', reason='wrapper_failed', exit_code=None):
    return {'version': 1, 'status': status, 'reason': reason, 'native_exit_code': exit_code,
            'observed_at': datetime.now(UTC).isoformat(),
            'remote_credentials_verified': False, 'generation_qualified': False}


def normalize(stdout: bytes, stderr: bytes, exit_code: int) -> dict:
    """Classify bounded output; do not echo text, excerpts, hashes or identifiers."""
    if len(stdout) + len(stderr) > OUTPUT_LIMIT:
        return observation(reason='output_limit', exit_code=exit_code)
    value = stderr.strip()
    if not stdout.strip():
        if exit_code == 0 and value == b'Logged in using ChatGPT':
            return observation('local_account_label_observed', 'native_label_only', exit_code)
        if exit_code == 0 and value.startswith(b'Logged in using an API key - ') and b'\n' not in value:
            return observation('api_mode_observed', 'incompatible_api_mode', exit_code)
        if exit_code == 1 and value == b'Not logged in':
            return observation('not_logged_in', 'native_not_logged_in', exit_code)
        if exit_code == 1 and value.startswith(b'Error loading configuration:'):
            return observation('configuration_error', 'native_configuration_error', exit_code)
    return observation(reason='native_failed' if exit_code not in (0, 1) else 'unexpected_output',
                       exit_code=exit_code)


def _directory(path: Path):
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError()
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError()
        return {'path': str(path), 'device': info.st_dev, 'inode': info.st_ino,
                'uid': info.st_uid, 'gid': info.st_gid, 'mode': stat.S_IMODE(info.st_mode)}
    finally:
        os.close(fd)


def selected_native(selection=None):
    if selection is None:
        return NATIVE_BINARY, NATIVE_SHA256
    # This child runs under -I -S. Load only the adjacent reviewed stdlib-only
    # selection module, never ambient imports or a caller-supplied executable.
    import importlib.util
    spec = importlib.util.spec_from_file_location('orchid_native_selection', Path(__file__).with_name('codex_launch.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if selection != module.REVIEWED_OFFLINE_CANDIDATE.value:
        raise ValueError('unreviewed status selection')
    return module.reviewed_offline_identity()


def verify_request(request: dict, environment: dict):
    """Only structural, non-secret facts arrive on the protected finite stdin."""
    if (set(environment) != {'HOME', 'CODEX_HOME', 'PATH', 'LC_ALL'}
            or environment['PATH'] != '/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin' or environment['LC_ALL'] != 'C.UTF-8'):
        raise ValueError()
    if set(request) not in ({'version', 'environment', 'roots'}, {'version', 'environment', 'roots', 'native_selection'}) or request['version'] != 1:
        raise ValueError()
    if request['environment'] != environment or set(request['roots']) != {'home', 'codex_home', 'tmp', 'tmp/arg0'}:
        raise ValueError()
    account = Path(environment['CODEX_HOME'])
    paths = {'home': Path(environment['HOME']), 'codex_home': account,
             'tmp': account / 'tmp', 'tmp/arg0': account / 'tmp/arg0'}
    if any(_directory(path) != request['roots'][key] for key, path in paths.items()):
        raise ValueError()
    # Existence of any object, including a dangling link, blocks bootstrap.
    try:
        (account / '.env').lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError()
    binary, expected = selected_native(request.get("native_selection"))
    if binary.is_symlink() or sha256(binary.read_bytes()).hexdigest() != expected:
        raise ValueError()

    return binary

def capture_status(environment: dict, binary=None) -> dict:
    """One subprocess in this managed cgroup; descendants stay manager-owned."""
    binary = NATIVE_BINARY if binary is None else binary
    process = None
    selector = selectors.DefaultSelector()
    buffers = {'stdout': bytearray(), 'stderr': bytearray()}
    try:
        process = subprocess.Popen([str(binary), 'login', 'status'], env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            close_fds=True, shell=False)
        for name in buffers:
            selector.register(getattr(process, name), selectors.EVENT_READ, name)
        deadline = time.monotonic() + STATUS_SECONDS
        total = 0
        while selector.get_map() or process.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return observation(reason='native_timeout')
            for key, _ in selector.select(min(.05, remaining)):
                data = os.read(key.fileobj.fileno(), min(1024, OUTPUT_LIMIT + 1 - total))
                total += len(data)
                if total > OUTPUT_LIMIT:
                    return observation(reason='output_limit')
                if data:
                    buffers[key.data].extend(data)
                else:
                    selector.unregister(key.fileobj)
        return normalize(bytes(buffers['stdout']), bytes(buffers['stderr']), process.returncode)
    except BaseException:
        return observation(reason='wrapper_failed')
    finally:
        selector.close()
        if process is not None:
            try:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=1)
            except BaseException:
                pass  # The outer manager still owns the native child/cgroup.
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()
        buffers.clear()


def main():
    result = observation(reason='wrapper_preflight_failed')
    try:
        # Invocation-local only; memory containing native output cannot enter a
        # core file. This does not modify the host's global crash configuration.
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if len(sys.argv) != 1:
            raise ValueError()
        data = sys.stdin.buffer.read(16385)
        if len(data) > 16384:
            raise ValueError()
        request = json.loads(data)
        environment = dict(os.environ)
        binary = verify_request(request, environment)
        result = capture_status(environment, binary)
    except BaseException:
        pass  # Never include exception text or native bytes in logs/journal.
    try:
        sys.stdout.write(json.dumps(result, sort_keys=True) + '\n')
        sys.stdout.flush()
    except BaseException:
        pass


if __name__ == '__main__':
    main()
