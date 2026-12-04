"""Transport regression fixtures; these are not native host qualification."""
import json
import os
from pathlib import Path
import subprocess
import time
from hashlib import sha256

import pytest

from execution.process.managed import ManagedJobError, stdin_binding, write_record
from execution.process import managed_launcher


@pytest.mark.linux_only
@pytest.mark.parametrize('data', [b'', 'नमस्ते café 🌱\n'.encode(), b'x' * 65536])
def test_launcher_finite_exact_prompt_eof(tmp_path, data):
    prompt = tmp_path / 'prompt'; prompt.write_bytes(data); prompt.chmod(0o600)
    root = tmp_path / 'job'; root.mkdir(mode=0o700)
    code = "import sys,hashlib;d=sys.stdin.buffer.read();print(hashlib.sha256(d).hexdigest());print('target stderr',file=sys.stderr)"
    write_record(root / 'launch.json', {'command': ['/usr/bin/python3', '-I', '-c', code],
        'cwd': str(tmp_path), 'environment': {'PATH': '/usr/bin:/bin'},
        'runtime_seconds': 3, 'stdin': stdin_binding(prompt)})
    process = subprocess.Popen(['/usr/bin/python3', '-I', managed_launcher.__file__, str(root)],
        env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, umask=0o077)
    try:
        deadline = time.monotonic() + 3
        while not (root / 'launcher-ready.json').exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(.01)
        ready = json.loads((root / 'launcher-ready.json').read_text())
        assert ready['stdin'] == stdin_binding(prompt)
        assert ready['pid'] == process.pid
        assert (root / 'stdout.log').read_bytes() == b''
        write_record(root / 'release', {})
        diagnostics = process.communicate(timeout=3)
        assert process.returncode == 0 and diagnostics == (b'', b'')
        assert (root / 'stdout.log').read_text().strip() == sha256(data).hexdigest()
        assert (root / 'stderr.log').read_text() == 'target stderr\n'
    finally:
        if process.poll() is None:
            process.kill(); process.wait()


@pytest.mark.parametrize('kind', ['fifo', 'symlink', 'writable', 'oversized', 'directory'])
def test_prompt_rejects_unbounded_or_unprotected_sources(tmp_path, kind):
    path = tmp_path / 'input'
    if kind == 'fifo': os.mkfifo(path)
    elif kind == 'symlink': path.symlink_to('/dev/null')
    elif kind == 'directory': path.mkdir()
    else:
        path.write_bytes(b'x' * (65537 if kind == 'oversized' else 1))
        path.chmod(0o666 if kind == 'writable' else 0o600)
    with pytest.raises((ManagedJobError, OSError)):
        stdin_binding(path)


def test_prompt_identity_distinguishes_same_bytes_replacement(tmp_path):
    path = tmp_path / 'input'; path.write_bytes(b'same'); path.chmod(0o600)
    before = stdin_binding(path)
    other = tmp_path / 'other'; other.write_bytes(b'same'); other.chmod(0o600)
    other.replace(path)
    assert stdin_binding(path) != before


def test_launcher_tampered_input_never_reaches_target(tmp_path):
    prompt = tmp_path / 'prompt'; prompt.write_bytes(b'original'); prompt.chmod(0o600)
    root = tmp_path / 'job'; root.mkdir()
    write_record(root / 'launch.json', {'command': ['/usr/bin/touch', str(tmp_path / 'executed')],
        'cwd': str(tmp_path), 'environment': {'PATH': '/usr/bin:/bin'},
        'runtime_seconds': 1, 'stdin': stdin_binding(prompt)})
    prompt.write_bytes(b'changed')
    result = subprocess.run(['/usr/bin/python3', '-I', managed_launcher.__file__, str(root)],
        env={'PATH': '/usr/bin:/bin'}, capture_output=True, timeout=3)
    assert result.returncode != 0
    assert not (tmp_path / 'executed').exists()
    assert not (root / 'launcher-ready.json').exists()
    assert not (root / 'stdout.log').exists()


@pytest.mark.linux_only
def test_exec_failure_stays_in_launcher_diagnostics(tmp_path):
    root = tmp_path / 'job'; root.mkdir()
    write_record(root / 'launch.json', {'command': [str(tmp_path / 'missing-executable')],
        'cwd': str(tmp_path), 'environment': {'PATH': '/usr/bin:/bin'}, 'runtime_seconds': 1})
    write_record(root / 'release', {})
    result = subprocess.run(['/usr/bin/python3', '-I', managed_launcher.__file__, str(root)],
        env={'PATH': '/usr/bin:/bin'}, capture_output=True, timeout=3)
    assert result.returncode != 0 and b'FileNotFoundError' in result.stderr
    assert (root / 'stdout.log').read_bytes() == b''
    assert (root / 'stderr.log').read_bytes() == b''
