#!/usr/bin/env python3
"""Run pi read-only; restart after explicit terminal approval of directory grants."""
import fcntl
import hashlib
import termios
import time
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import privacy


def revoke(grants, path):
    # Remove ancestors too: a parent grant would otherwise bypass revocation.
    return [g for g in grants if g != path and g not in path.parents and path not in g.parents]


def approved(answer):
    return answer.strip().lower() == 'yes'


def validate(value, roots):
    path = Path(value).expanduser().resolve(strict=True)
    if not path.is_dir() or not any(path == r or r in path.parents for r in roots):
        raise ValueError('Choose an existing directory inside HOME or the project')
    return path


def reason_from(data):
    reason = data.get('reason')
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('A non-empty reason explaining the requested writes is required')
    return reason.strip()


def seed_agent(source, target):
    """Copy mutable pi state once; reuse installed resources read-only."""
    if target.exists():
        return
    target.mkdir(mode=0o700)
    if not source.is_dir():
        return
    resources = {'npm', 'extensions', 'skills', 'prompts', 'themes', 'node_modules'}
    for item in source.iterdir():
        if item.name.endswith('.lock') or item.name == 'sessions':
            continue
        dest = target / item.name
        if item.name in resources:
            dest.symlink_to(item.resolve(), target_is_directory=item.is_dir())
        elif item.is_file():
            shutil.copyfile(item, dest)
            dest.chmod(0o600)


def session_control(project):
    """Keep live requests and sockets private to one supervisor, across exec."""
    runs = project / 'runs'
    runs.mkdir(mode=0o700, exist_ok=True)
    run_id = os.environ.get('A4A_RUN_ID', '')
    if sys.orig_argv[0] == 'pi' and run_id and Path(run_id).name == run_id:
        control = runs / run_id
        if control.is_dir():
            return control
    return Path(tempfile.mkdtemp(prefix='run-', dir=runs))


def link_sessions(project, control):
    """Share project transcripts, not settings, requests, notices or sockets."""
    sessions = project / 'sessions'
    sessions.mkdir(exist_ok=True)
    for link in (control / 'sessions', control / 'agent/sessions'):
        if not link.exists():
            link.symlink_to(sessions, target_is_directory=True)


def advertise_supervisor(control):
    """Expose the wrapper's Pi identity and store to host process discovery.

    Linux /proc/<pid>/environ reflects the environment at exec, not later
    os.environ updates. Re-exec before taking locks or starting threads.
    Only argv[0] changes; Python still executes this supervisor, not Pi.
    """
    agent = str(control / 'agent')
    if sys.orig_argv[0] == 'pi' and os.environ.get('PI_CODING_AGENT_DIR') == agent:
        return
    env = os.environ.copy()
    env.setdefault('A4A_SOURCE_AGENT_DIR', env.get('PI_CODING_AGENT_DIR', str(Path.home() / '.pi/agent')))
    env['A4A_RUN_ID'] = control.name
    env['PI_CODING_AGENT_DIR'] = agent
    env.pop('PI_CODING_AGENT_SESSION_DIR', None)
    os.execve(sys.executable, ['pi', str(Path(__file__).resolve()), *sys.argv[1:]], env)


def credential_args(control, home):
    """Forward only explicitly selected agent endpoints; never private GPG keys."""
    args = ['--setenv', 'HOME', '/home/agent',
            '--setenv', 'GIT_CONFIG_GLOBAL', str(home / '.gitconfig'),
            '--unsetenv', 'GNUPGHOME', '--unsetenv', 'GPG_AGENT_INFO']
    ssh = os.environ.get('A4A_SSH_AGENT_SOCKET')
    if ssh:
        args += ['--bind', ssh, '/run/a4a-ssh-agent', '--setenv', 'SSH_AUTH_SOCK', '/run/a4a-ssh-agent']
    gpg = os.environ.get('A4A_GPG_AGENT_SOCKET')
    if gpg:
        private = control / 'gnupg'
        private.mkdir(mode=0o700, exist_ok=True)
        source = Path(os.environ.get('A4A_GPG_HOME', str(home / '.gnupg')))
        # Public keyrings only. No private-keys-v1.d, agent config or keyboxd socket.
        for name in ('pubring.kbx', 'pubring.gpg', 'trustdb.gpg'):
            if (source / name).is_file() and not (private / name).exists():
                shutil.copyfile(source / name, private / name)
                (private / name).chmod(0o600)
        # Short socket paths avoid AF_UNIX's length limit on deep project state.
        target = '/run/a4a-gnupg'
        endpoint = subprocess.check_output(['gpgconf', '--homedir', target, '--list-dirs', 'agent-socket'], text=True).strip()
        args += ['--bind', str(private), target,
                 '--dir', str(Path(endpoint).parent), '--bind', gpg, endpoint,
                 '--setenv', 'GNUPGHOME', target]
    return args


def command(real, options, control, grants, blocked=(), reads=()):
    args = ['bwrap', '--die-with-parent', '--new-session', '--unshare-user',
            '--unshare-pid', '--unshare-ipc', '--unshare-uts', '--cap-drop', 'ALL',
            '--bind', '/', '/', '--proc', '/proc', '--dev', '/dev',
            '--tmpfs', '/tmp', '--tmpfs', '/run',
            '--bind', str(control), '/run/a4a-pi',
            '--setenv', 'PI_CODING_AGENT_DIR', str(control / 'agent'),
            '--unsetenv', 'PI_CODING_AGENT_SESSION_DIR',
            '--unsetenv', 'DBUS_SESSION_BUS_ADDRESS', '--unsetenv', 'SSH_AUTH_SOCK',
            '--unsetenv', 'HERDR_SOCKET',
            '--setenv', 'HERDR_SOCKET_PATH', str(control / 'herdr.sock'), '--unsetenv', 'WAYLAND_DISPLAY',
            '--unsetenv', 'DISPLAY']
    # The container root stays writable; real user data does not.
    home = Path(os.environ.get('A4A_HOST_HOME', Path.home()))
    args += ['--ro-bind', str(home), '/home/agent', '--ro-bind', str(home), str(home),
             '--ro-bind', str(Path.cwd()), str(Path.cwd()),
             # Private state lives under the home, so restore it after the read-only home.
             '--bind', str(control), str(control)]
    # The shared store is a sibling of the private run directory, under RO home.
    sessions = control / 'sessions'
    if sessions.exists():
        shared = str(sessions.resolve())
        args += ['--bind', shared, shared]
    for path in grants:
        args += ['--bind', str(path), str(path)]
    args += privacy.mount_args(blocked, reads, home, Path.cwd())
    args += credential_args(control, home)
    # The real socket is reachable through home aliases: hide both after grants.
    upstream = os.environ.get('HERDR_SOCKET_PATH')
    if upstream:
        for socket_path in {Path(upstream), Path('/home/agent') / Path(upstream).relative_to(Path(os.environ.get('A4A_HOST_HOME', str(Path.home())))) if Path(upstream).is_relative_to(Path(os.environ.get('A4A_HOST_HOME', str(Path.home())))) else Path(upstream)}:
            args += ['--ro-bind', '/dev/null', str(socket_path)]
    return args + ['--', real, '-e', '/opt/a4a/pi-wrapper/request.ts', *options]


def normalize_options(options):
    # Pi prints these sandbox paths in its resume hint. Keep storage private.
    result = []
    i = 0
    while i < len(options):
        arg = options[i]
        if arg == '--':
            result.extend(options[i:])
            break
        key = arg.split('=')[0]
        if key in ('--agent-dir', '--session-dir'):
            value = arg.split('=', 1)[1] if '=' in arg else options[i + 1]
            expected = '/run/a4a-pi/agent' if key == '--agent-dir' else '/run/a4a-pi'
            if value not in (expected, expected + '/sessions'):
                raise ValueError(f'{key} must use private wrapper storage: {expected}')
            i += 1 if '=' in arg else 2
            continue
        result.append(arg)
        i += 1
    return result


def resume_options(options, session):
    result = []
    i = 0
    while i < len(options):
        arg = options[i]
        if arg == '--':
            break  # Do not replay an initial prompt after restarting.
        key = arg.split('=')[0]
        if key in ('--session', '--session-id', '--fork'):
            i += 1 if '=' in arg else 2
        elif arg in ('--continue', '-c', '--resume', '-r', '--no-session'):
            i += 1
        else:
            result.append(arg)
            i += 1
    return result + ['--session', session]


def run_child(args, request):
    """Stop from outside the sandbox, even if pi never exits voluntarily."""
    terminal = None
    try:
        terminal = open('/dev/tty', 'rb')
        attrs = termios.tcgetattr(terminal)
    except (OSError, termios.error):
        if terminal:
            terminal.close()
        terminal = None
    child = subprocess.Popen(args)
    try:
        while child.poll() is None:
            if request.is_file():
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                break
            time.sleep(0.05)
        return child.wait()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        if terminal:
            termios.tcsetattr(terminal, termios.TCSANOW, attrs)
            terminal.close()


def main(state=None):
    if not shutil.which('bwrap'):
        sys.exit('pi: Bubblewrap is required; refusing unrestricted launch')
    try:
        options = normalize_options(sys.argv[1:])
    except (ValueError, IndexError) as exc:
        sys.exit(f'pi: {exc}')
    roots = [Path.home().resolve(), Path.cwd().resolve()]
    grants = []
    reads = []
    # Keep session logs after exit for recovery, never in the writable host home.
    state = Path(state or os.environ.get('A4A_PI_STATE', '/var/tmp/a4a-pi-sessions'))
    state.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(str(Path.cwd().resolve()).encode()).hexdigest()[:20]
    project = state / key
    project.mkdir(mode=0o700, exist_ok=True)
    control = session_control(project)
    advertise_supervisor(control)
    lock = open(control / 'supervisor.lock', 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        sys.exit('pi: this supervisor run is already active')
    (control / 'request.json').unlink(missing_ok=True)
    source = os.environ.get('A4A_SOURCE_AGENT_DIR', os.environ.get('PI_CODING_AGENT_DIR', str(Path.home() / '.pi/agent')))
    seed_agent(Path(source), control / 'agent')
    link_sessions(project, control)
    home = Path(os.environ.get('A4A_HOST_HOME', Path.home()))
    try:
        blocked = privacy.denied_paths(home, json.loads(os.environ.get('A4A_DENIED_HOME_PATHS', '[]')))
        if os.environ.get('A4A_SECRET_SCAN', 'yes') != 'no':
            print('Scanning home text files under 500 KB for secrets...', file=sys.stderr)
            blocked |= privacy.scan_home(home, blocked | {state.resolve()})
    except (ValueError, OSError) as exc:
        sys.exit(f'pi: privacy setup failed: {exc}')
    print(f'Privacy: {len(blocked)} paths hidden; explicit read approval required.', file=sys.stderr)
    bridge = None
    if os.environ.get('HERDR_SOCKET_PATH') and os.environ.get('HERDR_PANE_ID'):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import herdr_bridge
        endpoint = control / 'herdr.sock'
        endpoint.unlink(missing_ok=True)
        bridge = herdr_bridge.start(endpoint, os.environ['HERDR_SOCKET_PATH'], os.environ['HERDR_PANE_ID'])
    print(f'pi agent directory: {control / "agent"}', file=sys.stderr)
    print(f'pi session directory: {control / "agent/sessions"}', file=sys.stderr)
    while True:
        result = run_child(command('/usr/local/bin/pi-real', options, control, grants, blocked, reads), control / 'request.json')
        request = control / 'request.json'
        if not request.is_file():
            if bridge:
                bridge.shutdown()
                bridge.server_close()
            lock.close()
            return result
        try:
            data = json.loads(request.read_text()[:8192])
            reason = reason_from(data)
            if data.get('action') == 'read':
                value = Path(data['directory']).expanduser()
                if value.is_relative_to('/home/agent'):
                    value = home / value.relative_to('/home/agent')
                elif value.is_relative_to('/workspace'):
                    value = Path.cwd() / value.relative_to('/workspace')
                path = value.resolve(strict=True)
                if not any(path == r or r in path.parents for r in [home.resolve(), Path.cwd().resolve()]):
                    raise ValueError('Read access must be inside HOME or the project')
                if not (path.is_dir() or path.is_file()):
                    raise ValueError('Choose an existing file or directory')
            else:
                path = validate(data['directory'], roots)
        except (ValueError, KeyError, OSError) as exc:
            print(f'Invalid write request: {exc}', file=sys.stderr)
            request.unlink(missing_ok=True)
            continue
        request.unlink()
        session = data.get('session')
        if not isinstance(session, str) or not session.endswith('.jsonl') or '..' in Path(session).parts or not any(session.startswith(prefix) for prefix in ('/run/a4a-pi/sessions/', str(control / 'sessions') + '/', str(control / 'agent/sessions') + '/', str(project / 'sessions') + '/', str(project / 'agent/sessions') + '/')):
            lock.close()
            sys.exit('pi: cannot safely resume: invalid session path in request')
        options = resume_options(options, session)
        if data.get('action') == 'read':
            if data.get('approved') is True:
                reads.append(path)
                notice = f'Read-only access was granted to {str(path)!r}. Other blocked paths remain hidden.'
            else:
                notice = f'Read access was denied for {str(path)!r}.'
            (control / 'notice.txt').write_text(notice)
            continue
        if data.get('action') == 'revoke':
            grants = revoke(grants, path)
            reads = revoke(reads, path)
            (control / 'notice.txt').write_text(f'Write access was revoked for {str(path)!r} and overlapping grants.')
            continue
        # The extension obtained TUI/RPC confirmation before publishing the request.
        if data.get('approved') is True:
            grants.append(path)
            notice = f'Write access was granted to {str(path)!r}. Other paths remain read-only.'
        else:
            notice = f'Write access was DENIED for {str(path)!r}. Do not retry without new user direction.'
        (control / 'notice.txt').write_text(notice)


if __name__ == '__main__':
    sys.exit(main())
