"""Non-generating V1 host protocol proof, separate from model/CLI dispatch.

The trusted probe delegates one fixed command to the CLI's sandbox subcommand.
It does not claim to exercise the CLI's model-initiated Code Mode dispatcher.
"""
import json
import os
import select
import signal
import struct
import subprocess
import time

from .codex_launch import REVIEWED_CODE_MODE_HOST, reviewed_offline_identity


def probe_host(*, root, binary, profile, environment, runner, source):
    from .codex_host_qualification import _sandbox_command
    from .codex_smoke import live_process_group_members
    reviewed_offline_identity()
    events = []
    deadline = time.monotonic() + 45
    command_result = None
    with (root/'code-mode.stderr').open('xb') as stderr:
        host = subprocess.Popen([str(REVIEWED_CODE_MODE_HOST)], cwd=profile.worktree_path,
            env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
            start_new_session=True, close_fds=True, umask=0o077)
        def send(value):
            data = json.dumps(value).encode()
            events.append({'send': value})
            host.stdin.write(struct.pack('<I', len(data)) + data)
            host.stdin.flush()
        def read(count):
            data = b''
            while len(data) < count:
                if not select.select([host.stdout], [], [], max(0, deadline-time.monotonic()))[0]:
                    raise ValueError('code_mode_protocol_timeout')
                chunk = os.read(host.stdout.fileno(), count-len(data))
                if not chunk:
                    raise ValueError('code_mode_protocol_eof')
                data += chunk
            return data
        def receive():
            length = struct.unpack('<I', read(4))[0]
            if length > 1024*1024:
                raise ValueError('code_mode_protocol_oversized')
            value = json.loads(read(length)); events.append({'receive': value})
            return value
        def request(number, method, **fields):
            send({'type':'operation/request', 'id':number,
                  'request':{'method':method, 'sessionId':'offline-proof', **fields}})
        try:
            send({'type':'connection/hello', 'supportedVersions':[1],
                  'requiredCapabilities':[], 'optionalCapabilities':[]})
            assert receive() == {'type':'connection/ready', 'selectedVersion':1, 'capabilities':[]}
            request(1, 'session/open')
            assert receive()['result']['value']['type'] == 'session/ready'
            request(2, 'session/execute', request={'tool_call_id':'fixed-local-proof',
                'enabled_tools':[{'name':'fixed_command','tool_name':{'name':'fixed_command','namespace':None},
                    'description':'Run the single trusted containment probe', 'kind':'function',
                    'input_schema':None,'output_schema':None}],
                'source':'const r = await tools.fixed_command({}); text(r);',
                'yield_time_ms':10000,'max_output_tokens':1024})
            completed = False
            while not completed:
                event = receive()
                if event['type'] == 'delegate/request':
                    assert command_result is None and event['request']['type'] == 'tool/invoke'
                    invocation = event['request']['invocation']
                    assert invocation['tool_name'] == {'name':'fixed_command','namespace':None}
                    handle = runner.start(_sandbox_command(binary, profile,
                        ('/usr/bin/python3','-I','-B','-S','-c',source)),
                        cwd=profile.worktree_path, timeout_seconds=15, environment=environment,
                        inherit_ambient_environment=False, run_id='code-mode-fixed-command', creation_mask=0o077)
                    result = runner.wait(handle)
                    command_result = {'exit_code':result.exit_code,
                        'stdout':result.stdout_path.read_text(), 'stderr':result.stderr_path.read_text(),
                        'pid':handle.pid, 'pgid':handle.pgid}
                    assert result.exit_code == 0 and not live_process_group_members(handle.pgid), command_result
                    send({'type':'delegate/response','id':event['id'],
                        'result':{'status':'ok','value':{'type':'tool/result','result':command_result}}})
                elif event['type'] == 'execute/initialResponse':
                    assert event['result']['status'] == 'ok'
                    response = event['result']['value']
                    assert 'Result' in response and response['Result']['error_text'] is None, response
                    completed = True
            assert command_result is not None
            request(3, 'session/shutdown')
            while True:
                event = receive()
                if event.get('id') == 3:
                    assert event['result']['value']['type'] == 'session/closed'
                    break
            host.stdin.close()
            assert host.wait(timeout=5) == 0 and not live_process_group_members(host.pid)
            return {'coverage':'direct-host-protocol-with-CLI-sandbox-delegate',
                'actual_cli_to_host':False, 'model_calls':0, 'host_pid':host.pid,
                'exit_code':host.returncode, 'command':command_result, 'events':events}
        finally:
            if host.poll() is None:
                os.killpg(host.pid, signal.SIGKILL); host.wait(timeout=5)
            (root/'code-mode-events.json').write_text(json.dumps(events,indent=2)+'\n')
