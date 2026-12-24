"""Forward approved CLI commands and edits on the real host, outside Apptainer."""
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import signal
import socketserver
import stat
import subprocess
import sys
import tempfile
import termios
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import privacy

# The only file the sandbox may ask the host editor to open, and its size cap.
PROMPT_NAME = 'prompt.md'
PROMPT_LIMIT = 1 << 20


class Broker:
    def __init__(self, key, editor=None, editor_key='', store=None):
        self.key = key
        self.editor = editor
        self.editor_key = editor_key
        self.store = Path(store) if store is not None else None
        self.exact = set()
        self.broad = set()
        self.pending = {}
        self.lock = threading.Lock()
        self.load_grants()

    def load_grants(self):
        def checked(record):
            identity = tuple(record['identity'])
            return identity if self.identity(identity[0]) == identity else None
        try:
            data = json.loads(self.store.read_text()) if self.store else {}
            self.exact |= {(identity, tuple(r['args']), r['directory'], r['timeout_seconds']) for r in data.get('exact', []) if (identity := checked(r))}
            self.broad |= {identity for r in data.get('broad', []) if (identity := checked(r))}
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            pass

    def save_grants(self):
        if self.store is None:
            return
        data = {'exact': [{'identity': list(identity), 'args': list(args), 'directory': directory, 'timeout_seconds': timeout} for identity, args, directory, timeout in self.exact], 'broad': [{'identity': list(identity)} for identity in self.broad]}
        self.store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.store.write_text(json.dumps(data))

    @staticmethod
    def identity(executable):
        st = Path(executable).stat()
        return (executable, str(Path(executable).resolve(strict=True)),
                st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def prepare(self, data):
        name = data.get('command', '')
        if not isinstance(name, str) or not name or '\0' in name:
            raise ValueError('Expected a non-empty executable name or path without NUL bytes')
        args = data.get('args', [])
        timeout = data.get('timeout_seconds')
        if not isinstance(args, list) or not all(isinstance(a, str) and '\0' not in a for a in args):
            raise ValueError('Expected a list of arguments without NUL bytes')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 1:
            raise ValueError('Timeout is required and must be at least 1 second')
        directory = str(Path(data.get('directory') or Path.cwd()).resolve(strict=True))
        if not Path(directory).is_dir():
            raise ValueError('Expected a working directory')
        executable = None
        if '/' not in name:
            # Resolve bare names against host PATH, including relative entries at target cwd.
            search = os.pathsep.join(str((Path(directory) / p).resolve())
                                     for p in os.get_exec_path())
            executable = shutil.which(name, path=search)
        # Keep symlinks and parent components intact when anchoring at the working directory.
        executable = executable or shutil.which(os.path.join(directory, name))
        if not executable or not os.path.isfile(executable):
            raise ValueError('Host executable not found or is not executable')
        identity = self.identity(executable)
        invocation = dict(executable=executable, args=args, directory=directory, timeout_seconds=timeout)
        exact = (identity, tuple(args), directory, timeout)
        token = secrets.token_hex(24)
        self.pending[token] = (invocation, identity, exact)
        # Bound abandoned preparations (for example after a disconnected UI).
        if len(self.pending) > 256:
            del self.pending[next(iter(self.pending))]
        return dict(token=token, invocation=invocation,
                    approved=exact in self.exact or identity in self.broad)

    def handle(self, data):
        # The editor channel authenticates with its own token and accepts no
        # executable, arguments or directory: it cannot become a command runner.
        if data.get('action') == 'edit':
            return self.edit(data)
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
                self.save_grants()
            elif scope == 'all':
                self.broad.add(identity)
                self.save_grants()
        timeout = invocation['timeout_seconds']
        try:
            result = subprocess.run([invocation['executable'], *invocation['args']],
                                    cwd=invocation['directory'], stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=timeout)
            stdout, stderr = result.stdout, result.stderr
            if os.environ.get('A4A_SECRET_SCAN', 'yes') != 'no':
                stdout, stderr = privacy.redact_output(stdout, stderr)
            return {'stdout': stdout.decode(errors='replace'),
                    'stderr': stderr.decode(errors='replace'),
                    'exit_code': result.returncode}
        except subprocess.TimeoutExpired:
            return {'error': f'Host command timed out after {timeout} seconds'}

    def edit(self, data):
        if not self.editor_key or not secrets.compare_digest(
                str(data.get('key') or ''), self.editor_key):
            raise ValueError('Invalid editor key')
        if set(data) - {'action', 'key', 'path'}:
            raise ValueError('Editor requests carry only a prompt file path')
        if self.editor is None:
            raise ValueError('No host editor is configured for this run')
        return self.editor.edit(data.get('path'))


class HostEditor:
    """The host editor captured once at startup and always allowed for the run.

    The record holds the executable and the parsed arguments the launching user
    configured, and a configured editor is allowed without a startup question so
    it also works in a noninteractive run. Nothing here is re-read from the
    environment, so sandbox variables and settings cannot select or change the
    host command.
    """

    def __init__(self, state, environment=None):
        self.state = Path(state) if state else None
        self.granted = False
        self.interrupted = 0
        self.process = None
        self.busy = threading.Lock()
        self.frozen = None
        self.executable, self.args, self.problem = self.capture(
            os.environ if environment is None else environment)
        if self.executable:
            self.grant()

    @staticmethod
    def capture(environment):
        """Freeze VISUAL or EDITOR in the order Pi resolves them."""
        for name in ('VISUAL', 'EDITOR'):
            words = (environment.get(name) or '').split()
            if not words:
                continue
            found = shutil.which(words[0])
            if not found:
                return None, (), f'{name}={words[0]!r} is not an executable on the host PATH'
            return str(Path(found).absolute()), tuple(words[1:]), ''
        return None, (), ''

    def grant(self):
        """Record the session allowance and the identity it is pinned to."""
        self.granted = True
        self.frozen = Broker.identity(self.executable)

    def pinned(self):
        """Refuse to run an executable that no longer matches the captured one."""
        if self.frozen is None:
            return False
        try:
            return Broker.identity(self.executable) == self.frozen
        except OSError:
            return False

    def report(self, stream=sys.stderr):
        """Say once what the host editor does; it is already allowed, never asked."""
        if not self.executable:
            if self.problem:
                print(f'a4a: host editor unavailable: {self.problem}', file=stream)
            return False
        if stream.isatty():
            print(f'a4a: Pi may open the host editor for the prompt with Ctrl+G: '
                  f'{self.executable} {" ".join(self.args)}\n'
                  'a4a: it runs on the real host with your own configuration.',
                  file=stream)
        return True

    def prompt_path(self, value):
        """Accept only Pi's own scratch prompt inside a run of this state directory."""
        if self.state is None:
            raise ValueError('Unknown run state; start Pi with a4a run')
        if not isinstance(value, str) or not value or '\0' in value:
            raise ValueError('Expected a prompt file path')
        real = os.path.realpath(value)
        if real != value or not os.path.isabs(value) or os.path.normpath(value) != value:
            raise ValueError('Expected an absolute prompt file path without traversal or links')
        try:
            parts = Path(real).relative_to(self.state.resolve()).parts
        except ValueError:
            raise ValueError('Refusing a prompt file outside the a4a run state')
        if (len(parts) != 6 or parts[1] != 'runs' or parts[3] != 'tmp'
                or not parts[4].startswith('pi-editor-') or parts[5] != PROMPT_NAME):
            raise ValueError('Refusing a path that is not the prompt file of a run')
        handle = os.open(real, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            st = os.fstat(handle)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError('Refusing a prompt that is not a regular file')
            if st.st_uid != os.getuid():
                raise ValueError('Refusing a prompt that the launching user does not own')
            if st.st_size > PROMPT_LIMIT:
                raise ValueError('Refusing a prompt larger than 1 MiB')
        finally:
            os.close(handle)
        return Path(real)

    def edit(self, value):
        if not self.granted or not self.executable:
            raise ValueError('No host editor is configured for this run; '
                             'set VISUAL or EDITOR and start a4a run again')
        path = self.prompt_path(value)
        if not self.pinned():
            self.granted = False
            raise ValueError('The host editor changed since it was captured; '
                             'restart a4a run')
        if not self.busy.acquire(blocking=False):
            raise ValueError('The host editor is already open; close it first')
        marker = path.parents[2] / 'editor-active'
        try:
            before = self.digest(path)
            marker.write_text(f'{os.getpid()}\n')
            try:
                exit_code = self.run(path)
            finally:
                marker.unlink(missing_ok=True)
            if self.interrupted:
                raise ValueError('The host editor was interrupted by a signal')
            after = self.digest(path)
            return {'exit_code': exit_code, 'changed': before != after,
                    'size': path.stat().st_size if path.exists() else 0}
        finally:
            self.busy.release()

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def run(self, path):
        """Run the frozen argv with the prompt path last, on the real terminal.

        The editor becomes the terminal's foreground group; a forwarded signal
        kills it only after a five second grace, and cleanup stays in edit().
        """
        tty, groups = terminal_handoff()
        try:
            child = subprocess.Popen(
                [self.executable, *self.args, str(path)], process_group=0,
                preexec_fn=lambda: signal.signal(signal.SIGTTOU, signal.SIG_DFL))
            self.process = child
            deadline = None
            try:
                foreground(tty, child.pid)
                while True:
                    try:
                        return child.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        deadline = deadline or (self.interrupted
                                                and time.monotonic() + 5)
                        if deadline and time.monotonic() >= deadline:
                            os.killpg(child.pid, signal.SIGKILL)
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait()
                self.process = None
        finally:
            restore_terminal(tty, groups)

    def interrupt(self, signum):
        """Forward SIGTERM/SIGHUP to the editor group; cleanup stays in edit()."""
        self.interrupted = signum
        child = self.process
        if child is None or child.poll() is not None:
            # Nothing to hand over: keep the wrapper's ordinary termination.
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)
            return
        try:
            os.killpg(child.pid, signum)
        except OSError:
            pass


def terminal_handoff():
    """Open the host terminal, keep its state, and refuse a background handoff."""
    try:
        tty = os.open('/dev/tty', os.O_RDWR)
    except OSError:
        return None, None  # No controlling terminal: the editor runs without a handoff.
    try:
        group = os.tcgetpgrp(tty)
    except OSError:
        os.close(tty)
        return None, None
    if group != os.getpgrp():
        os.close(tty)
        raise ValueError('The terminal is not in the foreground; host editor refused')
    # Handing the terminal away leaves us in the background, where the restore
    # stops on SIGTTOU; main() already ignores it, and only its thread may set it.
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    return tty, (group, termios.tcgetattr(tty))


def foreground(tty, pid, attempts=50):
    """Give the editor group the terminal; it may not exist yet right after spawn."""
    for _ in range(attempts if tty is not None else 0):
        try:
            os.tcsetpgrp(tty, pid)
            return
        except OSError:
            time.sleep(0.01)


def restore_terminal(tty, groups):
    """Always hand the terminal back and restore the settings Pi had."""
    if tty is None:
        return
    try:
        if groups is not None:
            os.tcsetpgrp(tty, groups[0])
            termios.tcsetattr(tty, termios.TCSANOW, groups[1])
    except (OSError, termios.error):
        pass
    finally:
        os.close(tty)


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
    # tcsetpgrp would stop the wrapper on SIGTTOU; the editor gets the default back.
    signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    state = Path(os.environ['A4A_STATE']).resolve() / 'pi' if os.environ.get('A4A_STATE') else None
    project = os.environ.get('A4A_PROJECT')
    project_store = state / hashlib.sha256(str(Path(project).resolve()).encode()).hexdigest()[:20] / 'host-grants.json' if state and project else None
    editor = HostEditor(state)
    with tempfile.TemporaryDirectory(prefix='a4a-host-') as directory:
        key = secrets.token_hex(32)
        root = Path(directory)
        editor.report()
        editor_key = secrets.token_hex(32) if editor.granted else ''
        bootstrap = root / 'bootstrap.json'
        bootstrap.write_text(json.dumps({'host': key, 'editor': editor_key}))
        bootstrap.chmod(0o600)
        for name in ('SIGTERM', 'SIGHUP'):
            signal.signal(getattr(signal, name), lambda signum, frame: editor.interrupt(signum))
        server = serve(root / 'broker.sock', Broker(key, editor, editor_key, project_store))
        endpoint = '/tmp/a4a-host-broker'
        argv[2:2] = ['--bind', f'{root}:{endpoint}', '--env', f'A4A_HOST_BROKER={endpoint}']
        try:
            return subprocess.call(argv)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    sys.exit(main())
