"""DeepSeek-only, one-use HTTP transport for the bounded OpenCode reviewer.

The native client has no upstream key and lives in a private network namespace.
Its local relay can reach only this Unix socket. Reservation precedes even the
first upstream connection; errors never restore it. No redirect or retry exists.
"""
import hashlib
import hmac
import http.client
import http.server
import json
import os
from pathlib import Path
import socketserver
import socket
import stat
import threading
import time

from execution.process.managed import write_record

AUTH_FILE = Path('/home/siddharthakatiyar/.local/share/opencode/auth.json')


def account_identity(path=AUTH_FILE):
    from providers.codex_account_preflight import _directory
    _directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 65536 or info.st_nlink != 1):
            raise ValueError('opencode_account_file_unsafe')
        data = os.read(fd, 65537)
        after = os.fstat(fd)
        if ((after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) !=
                (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                or len(data) != info.st_size):
            raise ValueError('opencode_account_file_changed')
        record = json.loads(data)
        account = record.get('deepseek', {})
        if account.get('type') != 'api' or not isinstance(account.get('key'), str) or not account['key']:
            raise ValueError('opencode_deepseek_api_account_absent')
        identity = {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest(),
                    'device': info.st_dev, 'inode': info.st_ino, 'uid': info.st_uid,
                    'mode': stat.S_IMODE(info.st_mode), 'provider': 'deepseek', 'auth': 'api'}
        return identity, account['key']
    finally:
        os.close(fd)


def upstream_once(body, key, timeout):
    started = time.monotonic()
    connection = http.client.HTTPSConnection('api.deepseek.com', timeout=min(10, timeout))
    timer = None
    try:
        connection.connect()
        transport = connection.sock
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise TimeoutError('opencode_upstream_deadline')
        transport.settimeout(remaining)
        def terminate():
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(remaining, terminate)
        timer.daemon = True
        timer.start()
        connection.request('POST', '/chat/completions', body, {
            'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
            'User-Agent': 'Orchid-OpenCode-Review/1',
        })
        response = connection.getresponse()
        data = response.read(2097153)
        if len(data) > 2097152:
            raise ValueError('opencode_upstream_output_limit')
        return response.status, response.getheader('Content-Type', ''), data
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


class OneUseGate:
    def __init__(self, root, *, prompt, capability, account, deadline, exchange=upstream_once):
        self.root = Path(root)
        self.prompt = prompt
        self.capability = capability
        self.account = account
        self.deadline = deadline
        self.exchange = exchange
        self.lock = threading.Lock()
        self.attempts = 0
        self.denied = 0

    def handle(self, path, authorization, data):
        with self.lock:
            if (path != '/v1/chat/completions'
                    or not hmac.compare_digest(authorization, 'Bearer ' + self.capability)
                    or not 0 < len(data) <= 131072):
                raise ValueError('opencode_transport_request_denied')
            request = json.loads(data)
            messages = request.get('messages', [])
            if (request.get('model') != 'deepseek-flash' or request.get('stream') is not True
                    or request.get('tools') or request.get('n', 1) != 1
                    or not any(m.get('role') == 'user' and m.get('content') == self.prompt for m in messages)
                    or len(messages) > 4):
                raise ValueError('opencode_transport_scope_mismatch')
            if self.attempts or (self.root / 'upstream-reservation.json').exists():
                self.denied += 1
                raise ValueError('opencode_transport_allowance_consumed')
            timeout = min(160, self.deadline - time.monotonic())
            if timeout <= 0:
                raise ValueError('opencode_transport_deadline')
            # The record exists before socket connection, including uncertain failures.
            write_record(self.root / 'upstream-reservation.json', {
                'request_sha256': hashlib.sha256(data).hexdigest(), 'model': 'deepseek-flash',
                'endpoint': 'https://api.deepseek.com/chat/completions',
                'maximum_upstream_requests': 1, 'allowance_reusable': False,
            })
            self.attempts = 1
        status, kind, result = self.exchange(data, self.account, timeout)
        # Preserve the bounded provider stream, independently of native JSON events.
        stream_path = self.root / 'upstream-response.bin'
        fd = os.open(stream_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(result)
            output.flush()
            os.fsync(output.fileno())
        write_record(self.root / 'upstream-result.json', {
            'status': status, 'content_type': kind, 'bytes': len(result),
            'sha256': hashlib.sha256(result).hexdigest(),
        })
        if status != 200 or 'text/event-stream' not in kind:
            raise ValueError('opencode_upstream_not_successful_stream')
        return kind, result

    def start(self):
        gate = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 131072:
                        raise ValueError('request_size')
                    kind, data = gate.handle(self.path, self.headers.get('Authorization', ''), self.rfile.read(size))
                    status = 200
                except Exception:
                    # Never relay upstream secrets or retryable status/text to the native client.
                    status, kind = 400, 'application/json'
                    data = b'{"error":{"message":"Orchid review transport closed","type":"invalid_request_error"}}'
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = False

        self.socket_path = self.root / 'bridge.sock'
        self.server = Server(str(self.socket_path), Handler)
        os.chmod(self.socket_path, 0o600)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.socket_path.unlink()
