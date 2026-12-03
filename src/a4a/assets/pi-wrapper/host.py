"""Forward approved CLI commands on the real host, outside Apptainer."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading


class Broker:
    def __init__(self, key):
        self.key = key
        self.exact = set()
        self.broad = set()
        self.pending = {}
        self.lock = threading.Lock()

    @staticmethod
    def identity(executable):
        st = Path(executable).stat()
        return (executable, str(Path(executable).resolve(strict=True)),
                st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def prepare(self, data):
        name = data.get('command', '')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.+-]*', name):
            raise ValueError('Expected a bare executable name')
        args = data.get('args', [])
        timeout = data.get('timeout_seconds', 60)
        if not isinstance(args, list) or not all(isinstance(a, str) and '\0' not in a for a in args):
            raise ValueError('Expected a list of arguments without NUL bytes')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 3600:
            raise ValueError('Timeout must be between 1 and 3600 seconds')
        directory = str(Path(data.get('directory') or Path.cwd()).resolve(strict=True))
        if not Path(directory).is_dir():
            raise ValueError('Expected a working directory')
        # Resolve against the host PATH, including relative PATH entries at the target cwd.
        search = os.pathsep.join(str((Path(directory) / p).resolve())
                                 for p in os.get_exec_path())
        found = shutil.which(name, path=search)
        if not found:
            raise ValueError('Host executable not found')
        # Preserve argv[0] and symlink location (venvs and multicall tools use them).
        executable = str(Path(found).absolute())
        identity = self.identity(executable)
        invocation = dict(executable=executable, args=args, directory=directory, timeout_seconds=timeout)
        exact = (identity, tuple(args), directory, timeout)
        token = secrets.token_hex(24)
        self.pending[token] = (invocation, identity, exact)
        # Bound abandoned preparations (for example after a disconnected UI).
        if len(self.pending) > 256:
            del self.pending[next(iter(self.pending))]
        return dict(token=token, invocation=invocation,
                    approved=exact in self.exact or identity in self.broad,
                    options=[
                        dict(scope='once', label='only once'),
                        dict(scope='exact', label='exact arguments for this session'),
                        dict(scope='all', label='this CLI with any argument for this session'),
                    ], warning='Exact arguments do not freeze scripts or config. Reusable grants can be exploited by poisoned requests. All grants expire when a4a exits.')

    def handle(self, data):
        if data.get('key') != self.key:
            raise ValueError('Invalid request key')
        with self.lock:
            if data.get('action') == 'prepare':
                return self.prepare(data)
            if data.get('action') != 'run':
                raise ValueError('Unknown host action')
            prepared = self.pending.pop(data.get('token'), None)
            if prepared is None:
                raise ValueError('Unknown or consumed invocation token; prepare again')
            invocation, identity, exact = prepared
            if self.identity(invocation['executable']) != identity:
                raise ValueError('Host executable changed; prepare and approve again')
            scope = data.get('approval')
            if scope is not None and scope not in ('once', 'exact', 'all'):
                raise ValueError('Invalid approval scope')
            if scope is None and exact not in self.exact and identity not in self.broad:
                raise ValueError('Invocation has not been approved')
            if scope == 'exact':
                self.exact.add(exact)
            elif scope == 'all':
                self.broad.add(identity)
        timeout = invocation['timeout_seconds']
        try:
            result = subprocess.run([invocation['executable'], *invocation['args']],
                                    cwd=invocation['directory'], stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=timeout)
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
