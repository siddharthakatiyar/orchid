"""Deterministic stream/controller regressions, not systemd/native qualification."""
from pathlib import Path
from types import SimpleNamespace
import json

import pytest

from contracts import CancellationToken
from execution.process import ProcessExecutionError, ProcessResult, ProcessState
from providers.codex_cli import CodexCliAdapter, CodexEngineConfig

pytestmark = pytest.mark.linux_only


class FixtureRunner:
    managed_required = True

    def __init__(self, root, steps, *, session_error=False):
        self.root = root
        self.steps = iter(steps)
        self.session_error = session_error
        self.cancelled = 0
        self.released = False
        self.early = False
        self.result = None
        self.record = None

    def start(self, *args, **kwargs):
        stdout, stderr = self.root / 'stdout', self.root / 'stderr'
        for path in (stdout, stderr):
            path.write_bytes(b''); path.chmod(0o600)
        self.handle = SimpleNamespace(stdout_path=stdout, stderr_path=stderr, native_session_id=None,
            stream_identities={path: (path.stat().st_dev, path.stat().st_ino) for path in (stdout, stderr)})
        return self.handle

    def terminal(self, state):
        self.result = ProcessResult('fixture', state, 123, 0, '2026-09-08T00:00:00Z',
            '2026-09-08T00:00:01Z', 1, self.handle.stdout_path, self.handle.stderr_path, self.root / 'process.json')
        return self.result

    def poll(self, handle):
        if self.result is not None:
            return self.result
        try:
            step = next(self.steps)
        except StopIteration:
            return self.terminal(ProcessState.SUCCEEDED)
        step(handle)
        return None

    def record_native_session(self, handle, identity):
        if self.session_error:
            raise ProcessExecutionError('fixture_callback_failure')
        self.early = self.result is None
        handle.native_session_id = identity

    def cancel(self, handle):
        if self.result is None:
            self.cancelled += 1
            return self.terminal(ProcessState.CANCELLED)
        return self.result

    def abort_active(self):
        self.cancel(self.handle)

    def release_reference(self):
        self.released = True

    def record_transport(self, handle, record):
        self.record = record


def append(channel, data):
    def step(handle):
        with getattr(handle, channel + '_path').open('ab') as stream:
            stream.write(data)
    return step


def execute(tmp_path, steps, *, cancellation=None, session_error=False):
    adapter = object.__new__(CodexCliAdapter)
    adapter.engine_config = CodexEngineConfig(binary_path=Path('/usr/bin/true'),
        version_constraint=None, auth_kind='local_account', parent_home_path=tmp_path,
        max_total_output_bytes=200000, max_event_line_bytes=10000)
    runner = FixtureRunner(tmp_path, steps, session_error=session_error)
    adapter.process_runner = runner
    def run():
        return adapter._execute_cli(command=('/usr/bin/true',), cwd=tmp_path, timeout_seconds=3,
            invocation_id='fixture', snapshot_id='fixture-snapshot', prompt_path=tmp_path / 'prompt',
            child_environment={}, cancellation=cancellation or CancellationToken())
    return run, runner


def test_split_utf8_session_and_final_line_without_newline(tmp_path):
    data = json.dumps({'type': 'thread.started', 'thread_id': 'café-नमस्ते'}, ensure_ascii=False).encode() + b'\n'
    split = data.index('é'.encode()) + 1
    steps = [append('stdout', data[:split]), append('stdout', data[split:]),
        append('stdout', b'{"type":"future.progress","text":"unconstrained progress"}\n'),
        append('stdout', b'{"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":3}}')]
    run, runner = execute(tmp_path, steps)
    result, parsed, _ = run()
    assert result.state is ProcessState.SUCCEEDED
    assert runner.early and runner.released and runner.record is not None
    assert parsed.native_session_id == 'café-नमस्ते'
    assert parsed.invalid_output_code is None
    assert len([event for event in parsed.events if event.event_type == 'turn.completed']) == 1


def test_large_stderr_and_stdout_final_drain(tmp_path):
    progress = b'{"type":"unknown.progress","text":"' + b'x' * 9000 + b'"}\n'
    run, runner = execute(tmp_path, [append('stdout', progress * 20), append('stderr', b'x' * 190000),
        append('stdout', b'{"type":"turn.completed"}\n')])
    result, parsed, _ = run()
    assert result.state is ProcessState.SUCCEEDED and parsed.invalid_output_code is None
    assert runner.record is not None and runner.cancelled == 0


@pytest.mark.parametrize('channel', ['stdout', 'stderr'])
def test_oversized_stream_stops_owned_handle(tmp_path, channel):
    run, runner = execute(tmp_path, [append(channel, b'x' * 200001)])
    with pytest.raises(ProcessExecutionError, match='oversized'):
        run()
    assert runner.cancelled == 1 and runner.released


@pytest.mark.parametrize('data', [b'{bad\n', b'x' * 10001,
    b'{"type":"thread.started","thread_id":"first"}\n{"type":"thread.started","thread_id":"changed"}\n'])
def test_parser_failure_stops_without_accepting_success(tmp_path, data):
    run, runner = execute(tmp_path, [append('stdout', data), append('stdout', b'{"type":"turn.completed"}\n')])
    result, parsed, _ = run()
    assert result.state is ProcessState.CANCELLED and parsed.invalid_output_code is not None
    assert runner.cancelled == 1 and runner.released


@pytest.mark.parametrize('change', ['replace', 'truncate', 'rewrite'])
def test_stream_tampering_rejected(tmp_path, change):
    def mutate(handle):
        if change == 'replace':
            other = tmp_path / 'replacement'; other.write_bytes(b''); other.chmod(0o600)
            other.replace(handle.stdout_path)
        elif change == 'truncate':
            handle.stdout_path.write_bytes(b'')
        else:
            data = handle.stdout_path.read_bytes().replace(b'progress', b'replaced')
            handle.stdout_path.write_bytes(data)
    run, runner = execute(tmp_path, [append('stdout', b'{"type":"progress"}\n'), mutate])
    with pytest.raises(ProcessExecutionError, match='stream_'):
        run()
    assert runner.released
    if change != 'rewrite': assert runner.cancelled == 1


def test_native_session_callback_failure_stops_handle(tmp_path):
    run, runner = execute(tmp_path, [append('stdout', b'{"type":"thread.started","thread_id":"fixture"}\n')],
        session_error=True)
    with pytest.raises(ProcessExecutionError, match='callback'):
        run()
    assert runner.cancelled == 1 and runner.released


def test_cancellation_after_terminal_event_before_job_exit(tmp_path):
    token = CancellationToken()
    run, runner = execute(tmp_path, [append('stdout', b'{"type":"turn.completed"}\n'), lambda _: token.cancel()],
        cancellation=token)
    result, parsed, _ = run()
    assert result.state is ProcessState.CANCELLED
    assert [event.event_type for event in parsed.events] == ['turn.completed']
    assert runner.cancelled == 1


def test_proposal_owner_can_retain_reference_through_result_publication(tmp_path):
    run, runner = execute(tmp_path, [append('stdout', b'{"type":"turn.completed"}\n')])
    runner.defer_reference_release = True
    result, _, _ = run()
    assert result.state is ProcessState.SUCCEEDED and runner.record is not None
    assert not runner.released
    runner.release_reference()
    assert runner.released
