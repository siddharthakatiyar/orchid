"""Private-network OpenCode launcher; no credentials or upstream network authority.

Executed by the existing managed-job runner inside Bubblewrap. The only socket
exposed from the host is an invocation-specific, one-request transport gate.
"""
import http.client
import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import threading


class UnixConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect('/bridge.sock')


def main():
    class Relay(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 131072:
                self.send_error(400)
                return
            body = self.rfile.read(size)
            connection = UnixConnection('localhost', timeout=170)
            try:
                connection.request('POST', self.path, body, {
                    'Authorization': self.headers.get('Authorization', ''),
                    'Content-Type': 'application/json',
                })
                response = connection.getresponse()
                data = response.read(2097153)
                if len(data) > 2097152:
                    raise ValueError('response too large')
                self.send_response(response.status)
                self.send_header('Content-Type', response.getheader('Content-Type', 'application/json'))
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (OSError, ValueError, http.client.HTTPException):
                self.send_error(400, 'review transport closed')
            finally:
                connection.close()

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Relay)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = json.loads(Path('/config.json').read_text())
    config['provider']['deepseek']['options']['baseURL'] = f'http://127.0.0.1:{server.server_port}/v1'
    env = {
        'HOME': '/work/home', 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'TMPDIR': '/tmp',
        'OPENCODE_CONFIG_CONTENT': json.dumps(config), 'OPENCODE_PURE': '1',
        'OPENCODE_DISABLE_PROJECT_CONFIG': '1', 'OPENCODE_DISABLE_MODELS_FETCH': '1',
        'OPENCODE_DISABLE_AUTOUPDATE': '1', 'OPENCODE_DISABLE_AUTOCOMPACT': '1',
        'OPENCODE_EXPERIMENTAL_DISABLE_FILEWATCHER': '1',
    }
    command = ['/opencode', '--pure', 'run', '--format', 'json', '--model',
               'deepseek/deepseek-flash', '--agent', 'orchid-review', '--title', 'Orchid exact candidate review']
    try:
        return subprocess.call(command, cwd='/candidate', env=env, close_fds=True)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    raise SystemExit(main())
