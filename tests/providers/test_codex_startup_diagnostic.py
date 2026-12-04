import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from providers import codex_startup_diagnostic as diagnostic


def test_context_reads_only_allowlisted_observations(monkeypatch):
    reads = []
    links = []

    def read(path):
        reads.append(str(path))
        if path.name == 'status':
            return ('Uid:\t1000 1000 1000 1000\nPPid:\t42\nSeccomp:\t2\n'
                    'CapEff:\t0000000000000000\nSecret:\tPRIVATE\nName:\tPRIVATE\n')
        return None

    monkeypatch.setattr(diagnostic, '_read', read)
    monkeypatch.setattr(diagnostic, '_link', lambda path: links.append(str(path)))
    context = diagnostic.capture_context(proc=Path('/proc/123'))
    assert set(context['status']) == diagnostic.STATUS_FIELDS
    assert context['status']['Seccomp'] == '2'
    assert context['status']['Gid'] is None
    assert 'PRIVATE' not in json.dumps(context)
    assert set(reads) == {'/proc/123/status', '/proc/123/uid_map', '/proc/123/gid_map', '/proc/123/attr/current'}
    assert set(links) == {'/proc/123/exe', '/proc/42/exe', '/proc/123/ns/user', '/proc/123/ns/net', '/proc/123/ns/mnt'}


def test_inaccessible_context_is_unknown(tmp_path):
    context = diagnostic.capture_context(proc=tmp_path / 'missing')
    assert all(value is None for value in context['status'].values())
    assert all(value is None for value in context['namespaces'].values())
    assert context['executable'] is context['parent_executable'] is context['lsm_profile'] is None
    assert context['uid_map'] is context['gid_map'] is None


def test_denied_read_is_unavailable(monkeypatch, tmp_path):
    def denied(*args, **kwargs):
        raise PermissionError('denied')
    monkeypatch.setattr(Path, 'open', denied)
    monkeypatch.setattr(os, 'readlink', denied)
    assert diagnostic._read(tmp_path) is None
    assert diagnostic._link(tmp_path) is None


def test_malformed_status_values_are_unknown(monkeypatch):
    monkeypatch.setattr(diagnostic, '_read', lambda path: 'Uid: secret\nPPid: ../other\nCapEff: secret')
    monkeypatch.setattr(diagnostic, '_link', lambda path: None)
    assert all(value is None for value in diagnostic.capture_context()['status'].values())


@pytest.mark.parametrize(('code', 'stdout', 'expected'), [
    (0, diagnostic.SUCCESS + '\n', 'read_and_denial_verified'),
    (1, diagnostic.SUCCESS, 'failed_probe'),
    (1, '', 'failed_probe'),
    (None, '', 'failed_probe'),
    (0, '', 'failed_probe'),
    (0, diagnostic.SUCCESS + '\nextra', 'failed_probe'),
])
def test_positive_read_and_denial_require_success(code, stdout, expected):
    assert diagnostic.probe_outcome(code, stdout) == expected


def test_protocol_has_no_generation_or_discovery():
    messages = diagnostic.initialization_messages(Path('/fixture'))
    assert [message['method'] for message in messages] == ['initialize', 'initialized', 'thread/start']
    assert messages[2]['params'] == {'cwd': '/fixture', 'approvalPolicy': 'never', 'ephemeral': True}
    assert all('input' not in message.get('params', {}) for message in messages)


@pytest.mark.linux_only
@pytest.mark.parametrize('fail', [False, True])
def test_real_pipe_exchange_sends_only_initialization_and_cleans_up(tmp_path, fail):
    log = tmp_path / 'messages.jsonl'
    pid_file = tmp_path / 'pid'
    binary = tmp_path / 'fake-codex'
    binary.write_text(f'''#!/usr/bin/python3
import json,sys,time,os
with open({str(pid_file)!r}, 'w') as pid_file:
    pid_file.write(str(os.getpid()))
with open({str(log)!r}, 'w') as log:
    for line in sys.stdin:
        message=json.loads(line)
        log.write(line);log.flush()
        if message['method']=='initialize':
            print(json.dumps({{'id':1,'result':{{}}}}),flush=True)
        elif message['method']=='thread/start':
            response={{'error':{{'code':-32603,'message':'failed to load AGENTS.md instructions: bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted'}}}} if {fail!r} else {{'result':{{'thread':{{'turns':[],'ephemeral':True,'status':{{'type':'idle'}}}}}}}}
            print(json.dumps(dict(id=2,**response)),flush=True)
            time.sleep(60)
''')
    binary.chmod(0o700)
    profile = SimpleNamespace(config_overrides=(), worktree_path=tmp_path)
    result = diagnostic.initialize_only(binary, profile, {'HOME': str(tmp_path), 'CODEX_HOME': str(tmp_path), 'PATH': diagnostic.CODEX_PARENT_PATH})
    messages = [json.loads(line) for line in log.read_text().splitlines()]
    assert messages == list(diagnostic.initialization_messages(tmp_path))
    assert result['sent_methods'] == ['initialize', 'initialized', 'thread/start']
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert result['outcome'] == ('initialization_failed' if fail else 'initialized')
    if fail:
        assert result['error_code'] == -32603
        assert result['thread_turn_count'] is None
    else:
        assert result['thread_turn_count'] == 0


def test_stderr_drops_unrelated_data():
    assert diagnostic.safe_stderr('private payload\nbwrap: loopback: Failed RTM_NEWADDR: Operation not permitted\nprivate') == (
        'bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted')
