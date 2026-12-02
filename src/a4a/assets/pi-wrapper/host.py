"""Forward approved CLI commands on the real host, outside Apptainer."""
import json
from pathlib import Path
import re
import secrets
import socketserver
import subprocess
import sys
import tempfile
import threading


class Broker:
    def __init__(self, key):
        self.key = key
        self.allowed = set()

    def handle(self, data):
        if data.get('key') != self.key:
            raise ValueError('Invalid request key')
        if data.get('action') == 'status':
            return {'allowed': sorted(self.allowed)}
        name = data.get('command', '')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.+-]*', name):
            raise ValueError('Expected a bare executable name')
        args = data.get('args', [])
        timeout = data.get('timeout_seconds', 60)
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ValueError('Expected a list of arguments')
        if not isinstance(timeout, (int, float)) or not 1 <= timeout <= 3600:
            raise ValueError('Timeout must be between 1 and 3600 seconds')
        if name not in self.allowed:
            if data.get('approved') is not True:
                raise ValueError('Command has not been approved')
            self.allowed.add(name)
        try:
            result = subprocess.run([name, *args], cwd=data.get('directory'),
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=timeout)
            return {'stdout': result.stdout.decode(errors='replace'),
                    'stderr': result.stderr.decode(errors='replace'),
                    'exit_code': result.returncode}
        except subprocess.TimeoutExpired:
            return {'error': f'Host command timed out after {timeout} seconds'}


def serve(path, broker):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                result = broker.handle(json.loads(self.rfile.readline()))
            except (ValueError, KeyError, TypeError, OSError) as exc:
                result = {'error': str(exc)}
            self.wfile.write(json.dumps(result).encode() + b'\n')
    server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main():
    argv = sys.argv[1:]
    with tempfile.TemporaryDirectory(prefix='a4a-host-') as directory:
        key = secrets.token_hex(32)
        root = Path(directory)
        bootstrap = root / 'key'
        bootstrap.write_text(key)
        bootstrap.chmod(0o600)
        server = serve(root / 'broker.sock', Broker(key))
        endpoint = '/tmp/a4a-host-broker'
        argv[2:2] = ['--bind', f'{root}:{endpoint}', '--env', f'A4A_HOST_BROKER={endpoint}']
        try:
            return subprocess.call(argv)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    sys.exit(main())
