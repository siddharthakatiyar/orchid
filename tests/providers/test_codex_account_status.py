from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from contracts.worker import CancellationToken
from providers import codex_account_status as status
from providers import codex_status_wrapper as wrapper

SECRET = 'generated-secret-value-for-output-test'
EMAIL = 'generated-owner@example.invalid'


def account(tmp_path):
    home = tmp_path / 'home'; home.mkdir(mode=0o700)
    root = home / '.codex'; root.mkdir(mode=0o700)
    (root / 'tmp').mkdir(mode=0o700); (root / 'tmp/arg0').mkdir(mode=0o700)
    return home, root


def fake_native(tmp_path, source):
    binary = tmp_path / 'fake-native'
    binary.write_text('#!/usr/bin/python3\n' + source)
    binary.chmod(0o700)
    return binary


@pytest.mark.parametrize('stdout,stderr,code,expected', [
    (b'', b'Logged in using ChatGPT\n', 0, 'local_account_label_observed'),
    (b'', b'Not logged in\n', 1, 'not_logged_in'),
    (b'', f'Logged in using an API key - {SECRET} {EMAIL}'.encode(), 0, 'api_mode_observed'),
    (b'', f'Error loading configuration: {SECRET} {EMAIL}'.encode(), 1, 'configuration_error'),
    (b'', f'Logged in using ChatGPT\n{EMAIL}'.encode(), 0, 'status_unavailable'),
    (SECRET.encode(), b'Logged in using ChatGPT', 0, 'status_unavailable'),
    (b'', b'Logged in using ChatGPT', 7, 'status_unavailable'),
    (b'', b'x' * (wrapper.OUTPUT_LIMIT + 1), 0, 'status_unavailable'),
])
def test_normalized_status_is_closed_and_never_credential_validation(stdout, stderr, code, expected):
    value = wrapper.normalize(stdout, stderr, code)
    assert value['status'] == expected
    assert not value['remote_credentials_verified'] and not value['generation_qualified']
    assert SECRET not in json.dumps(value) and EMAIL not in json.dumps(value)
    status._validate_normalized(value)


@pytest.mark.parametrize('source,reason', [
    (f'import sys\nprint({SECRET!r})\nprint({EMAIL!r},file=sys.stderr)\n', 'unexpected_output'),
    ('import os\nos.write(2,b"x"*100000)\n', 'output_limit'),
    ('import time\ntime.sleep(10)\n', 'native_timeout'),
])
@pytest.mark.linux_only
def test_capture_is_bounded_memory_and_reaps_native(tmp_path, monkeypatch, capsys, source, reason):
    binary = fake_native(tmp_path, source)
    monkeypatch.setattr(wrapper, 'NATIVE_BINARY', binary)
    monkeypatch.setattr(wrapper, 'STATUS_SECONDS', .2)
    original = subprocess.Popen
    children = []
    def start(argv, **kwargs):
        assert argv == [str(binary), 'login', 'status']
        assert kwargs['stdout'] == subprocess.PIPE and kwargs['stderr'] == subprocess.PIPE
        assert kwargs['stdin'] == subprocess.DEVNULL and kwargs['close_fds'] and not kwargs['shell']
        child = original(argv, **kwargs); children.append(child); return child
    monkeypatch.setattr(wrapper.subprocess, 'Popen', start)
    result = wrapper.capture_status({'PATH': '/usr/bin:/bin'})
    assert result['reason'] == reason
    assert children[0].poll() is not None
    assert capsys.readouterr() == ('', '')
    assert SECRET not in str(result) and EMAIL not in str(result)
    assert list(tmp_path.iterdir()) == [binary]


@pytest.mark.linux_only
def test_standalone_wrapper_persists_only_normalized_fields(tmp_path):
    home, root = account(tmp_path)
    request, _ = status.status_request(home, root)
    binary = fake_native(tmp_path, f'import sys\nprint("Error loading configuration: " + {SECRET!r} + " " + {EMAIL!r}, file=sys.stderr)\nsys.exit(1)\n')
    code = ('import importlib.util,sys\n'
        f's=importlib.util.spec_from_file_location("wrapper",{str(status.WRAPPER)!r})\n'
        'w=importlib.util.module_from_spec(s);s.loader.exec_module(w)\n'
        f'w.NATIVE_BINARY=w.Path({str(binary)!r});w.NATIVE_SHA256={sha256(binary.read_bytes()).hexdigest()!r}\n'
        'sys.argv=["wrapper"];w.main()\n')
    completed = subprocess.run([sys.executable, '-I', '-S', '-c', code],
        env=request['environment'], input=json.dumps(request).encode(),
        capture_output=True, timeout=5)
    assert completed.returncode == 0 and completed.stderr == b''
    assert json.loads(completed.stdout)['status'] == 'configuration_error'
    assert SECRET.encode() not in completed.stdout and EMAIL.encode() not in completed.stdout


def test_request_environment_bootstrap_and_substitution(tmp_path, monkeypatch):
    home, root = account(tmp_path)
    (root / 'config.toml').write_text('generated data')
    monkeypatch.setenv('OPENAI_API_KEY', SECRET)
    monkeypatch.setenv('UNRELATED', EMAIL)
    request, _ = status.status_request(home, root)
    assert request['environment'] == {'HOME': str(home), 'CODEX_HOME': str(root),
                                     'PATH': '/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'}
    binary = fake_native(tmp_path, '')
    monkeypatch.setattr(wrapper, 'NATIVE_BINARY', binary)
    monkeypatch.setattr(wrapper, 'NATIVE_SHA256', sha256(binary.read_bytes()).hexdigest())
    wrapper.verify_request(request, request['environment'])
    with pytest.raises(ValueError):
        wrapper.verify_request(request, {**request['environment'], 'OPENAI_API_KEY': SECRET})
    (root / '.env').symlink_to(root / 'absent')
    with pytest.raises(ValueError): status.status_request(home, root)
    with pytest.raises(ValueError): wrapper.verify_request(request, request['environment'])
    (root / '.env').unlink()
    (root / 'tmp/arg0').rename(root / 'tmp/old')
    (root / 'tmp/arg0').mkdir(mode=0o700)
    with pytest.raises(ValueError): wrapper.verify_request(request, request['environment'])


@pytest.mark.parametrize('failure', [None, 'cancel', 'timeout', 'unknown_teardown', 'failed_native'])
def test_managed_observation_requires_verified_completion(tmp_path, monkeypatch, failure):
    home, root = account(tmp_path)
    binary = fake_native(tmp_path, '')
    monkeypatch.setattr(status, 'NATIVE_BINARY', binary)
    monkeypatch.setattr(status, 'NATIVE_SHA256', sha256(binary.read_bytes()).hexdigest())
    token = CancellationToken()
    calls = []
    class FakeJob:
        def __init__(self, path): self.root = path; self.deadline = time.monotonic() + 2
        def start(self, command, **kw):
            assert command == ('/usr/bin/python3','-I','-S',str(status.WRAPPER))
            assert kw['creation_mask'] == '0077' and kw['runtime_seconds'] == 20
            assert kw['environment'] == {'HOME': str(home), 'CODEX_HOME': str(root),
                                         'PATH': '/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'}
            assert Path(kw['cwd']).name == 'neutral'
            kw['before_release']()
            self.root.mkdir(mode=0o700)
            native = wrapper.observation('local_account_label_observed', 'native_label_only',
                                          9 if failure == 'failed_native' else 0)
            (self.root / 'stdout.log').write_text(json.dumps(native))
            (self.root / 'stderr.log').write_text('')
            if failure == 'cancel': token.cancel()
            return self
        def observe(self):
            if failure == 'unknown_teardown': raise ValueError(SECRET)
            return {}, 0
        def wait(self):
            receipt = {'outcome': 'timed_out' if failure == 'timeout' else 'succeeded'}
            (self.root / 'completion.json').write_text(json.dumps(receipt))
            return receipt
        def cancel(self): calls.append('cancel'); return self.wait()
    monkeypatch.setattr(status, 'ManagedJob', FakeJob)
    def validate(*a, **kw):
        if failure in ('timeout', 'cancel'): raise ValueError('not successful')
    monkeypatch.setattr(status, 'validate_completion', validate)
    result = status.observe_account_status(authority=tmp_path / 'authority', home=home,
        codex_home=root, operation_id='test-status', cancellation=token)
    assert (result['status'] == 'local_account_label_observed') == (failure is None)
    assert not result['generation_qualified'] and not result['remote_credentials_verified']
    assert SECRET not in (tmp_path / 'authority/observation.json').read_text()
    if failure == 'unknown_teardown': assert calls == ['cancel']


def test_wrapper_has_no_arbitrary_command_entry_point(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['wrapper', 'exec'])
    monkeypatch.setattr(wrapper.resource, 'setrlimit', lambda *args: None)
    def forbidden(*args, **kwargs): raise AssertionError('must not spawn')
    monkeypatch.setattr(wrapper, 'capture_status', forbidden)
    wrapper.main()
    captured = capsys.readouterr()
    assert captured.err == ''
    assert json.loads(captured.out)['status'] == 'status_unavailable'
