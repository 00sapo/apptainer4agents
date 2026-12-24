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
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import privacy
import secrets


def verify_request(data, key):
    if data.pop('key', None) != key:
        raise ValueError('Invalid request key')
    return data


def revoke(grants, path):
    # Remove ancestors too: a parent grant would otherwise bypass revocation.
    return [g for g in grants if g != path and g not in path.parents and path not in g.parents]


def load_grants(path, roots):
    try:
        values = json.loads(path.read_text())
        return [validate(value, roots) for value in values] if isinstance(values, list) else []
    except (OSError, ValueError, TypeError):
        return []


def host_home():
    """The launching user's home, which is not this supervisor's HOME.

    Apptainer maps the host home to /home/agent, so writing it here looks like
    work outside HOME; grants must be checked against the host path that the
    sandbox also binds at its own location. Fall back to HOME when the launcher
    did not record it.
    """
    path = Path(os.environ.get('A4A_HOST_HOME') or Path.home()).resolve()
    if path == Path('/'):
        raise ValueError('A4A_HOST_HOME must not be the host root')
    return path


def validate(value, roots):
    path = Path(value).expanduser().resolve(strict=True)
    if not path.is_dir() or not any(path == r or r in path.parents for r in roots):
        raise ValueError('Choose an existing directory inside HOME or the project')
    return path


def permissions_text(grants, project):
    lines = [f"Writable real directories (no approval prompt): {', '.join(map(str, grants))}." if grants
             else "No real directory is writable yet; request_write_access asks the user."]
    try:
        data = json.loads((project / 'host-grants.json').read_text())
        data = data if isinstance(data, dict) else {}
        records = list(data.get('exact', [])) + list(data.get('broad', []))
    except (OSError, ValueError, TypeError):
        records = []
    for record in records:
        try:
            if 'args' in record:
                lines.append(f"Exact host command (same executable, arguments, directory and timeout): {record['identity'][0]} {record['args']} in {record['directory']} (timeout {record['timeout_seconds']}s).")
            else:
                lines.append(f"Any-argument host command: {record['identity'][0]}.")
        except (KeyError, IndexError, TypeError):
            continue
    if len(lines) == 1:
        lines.append("No host command is approved yet; forward_bash_host asks the user.")
    return 'Existing permissions from earlier user approvals:\n' + '\n'.join(lines)


def reason_from(data):
    reason = data.get('reason')
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('A non-empty reason explaining the requested writes is required')
    return reason.strip()


def seed_agent(source, target):
    """Mirror the whole source pi config tree, except .lock files and sessions.

    Directories become symlinks; source symlinks are recreated as symlinks with
    the same target; regular files are copied once (mode 0600), never
    overwriting existing private state.
    """
    if not target.exists():
        target.mkdir(mode=0o700)
    if not source.is_dir():
        return
    for item in source.iterdir():
        if item.name.endswith('.lock') or item.name == 'sessions':
            continue
        dest = target / item.name
        if dest.exists() or dest.is_symlink():
            continue
        if item.is_symlink():
            dest.symlink_to(os.readlink(item))
        elif item.is_dir():
            dest.symlink_to(item.resolve(), target_is_directory=True)
        elif item.is_file():
            shutil.copyfile(item, dest)
            dest.chmod(0o600)


def billion_context_dirs(home):
    """Create and return the directories billion-context writes."""
    paths = [home / '.config/billion-context', home / '.cache/billion-context',
             home / '.local/state/billion-context', home / '.local/share/billion-context']
    for path in paths:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return paths


def prune_dead_runs(runs):
    """Delete scratch of dead supervisors so old /tmp paths do not survive."""
    for item in list(runs.iterdir()):
        lock_path = item / 'supervisor.lock'
        if not item.is_dir() or not lock_path.is_file():
            continue
        try:
            with open(lock_path) as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            continue
        shutil.rmtree(item, ignore_errors=True)


def session_control(project):
    """Keep live requests and sockets private to one supervisor, across exec."""
    runs = project / 'runs'
    runs.mkdir(mode=0o700, exist_ok=True)
    run_id = os.environ.get('A4A_RUN_ID', '')
    if sys.orig_argv[0] == 'pi' and run_id and Path(run_id).name == run_id:
        control = runs / run_id
        if control.is_dir():
            return control
    prune_dead_runs(runs)
    return Path(tempfile.mkdtemp(prefix='run-', dir=runs))


def link_sessions(project, control):
    """Share project transcripts, not settings, requests, notices or sockets."""
    sessions = project / 'sessions'
    sessions.mkdir(exist_ok=True)
    link = control / 'agent/sessions'
    if not link.exists():
        link.symlink_to(sessions, target_is_directory=True)


def prompt_scratch(control):
    """Keep Pi temporary files reachable from the host and across restarts.

    Pi's external editor writes prompts under TMPDIR, and an editor running on
    the host needs the same file, so the directory keeps its host path.
    command() mounts it at /tmp too, so ordinary temporary files survive a
    restart. It is world-writable and sticky like /tmp because apt and other
    tools drop privileges and expect those permissions.
    """
    path = control / 'tmp'
    path.mkdir(mode=0o1777, exist_ok=True)
    path.chmod(0o1777)  # umask can only remove bits.
    return path


def session_file(value, store):
    """Accept a saved transcript only inside the shared store."""
    if not isinstance(value, str) or not value:
        raise ValueError('Choose a saved session file')
    path = Path(value).resolve()
    if path.suffix != '.jsonl' or not (path == store or store in path.parents):
        raise ValueError('Choose a saved session inside the shared session store')
    return str(path)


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


def credential_args(home):
    """Preserve user identity, without forwarding credential-agent sockets."""
    return ['--setenv', 'HOME', str(home),
            '--setenv', 'GIT_CONFIG_GLOBAL', str(home / '.gitconfig'),
            '--unsetenv', 'GNUPGHOME', '--unsetenv', 'GPG_AGENT_INFO']


def gpu_device_args(dev=Path('/dev')):
    """Keep GPU character devices exposed by Apptainer, not the whole /dev."""
    args = []
    patterns = ('nvidia[0-9]*', 'nvidiactl', 'nvidia-modeset', 'nvidia-uvm',
                'nvidia-uvm-tools', 'nvidia-caps/nvidia-cap[0-9]*',
                'dri/card[0-9]*', 'dri/renderD[0-9]*', 'kfd')
    for pattern in patterns:
        for path in sorted(dev.glob(pattern)):
            if path.is_char_device():
                args += ['--dev-bind', str(path), str(path)]
    return args


def command(real, options, control, grants, blocked=(), editor_key='', extension_dirs=()):
    args = ['bwrap', '--die-with-parent', '--new-session', '--unshare-user',
            '--unshare-pid', '--unshare-ipc', '--unshare-uts', '--cap-drop', 'ALL',
            '--bind', '/', '/', '--proc', '/proc', '--dev', '/dev',
            '--tmpfs', '/run',
            '--bind', str(control), '/run/a4a-pi', '--bind', str(control / 'tmp'), '/tmp',
            '--setenv', 'PI_CODING_AGENT_DIR', str(control / 'agent'),
            '--setenv', 'TMPDIR', str(control / 'tmp'),
            '--unsetenv', 'PI_CODING_AGENT_SESSION_DIR',
            '--unsetenv', 'DBUS_SESSION_BUS_ADDRESS', '--unsetenv', 'SSH_AUTH_SOCK',
            '--unsetenv', 'HERDR_SOCKET',
            '--setenv', 'HERDR_SOCKET_PATH', str(control / 'herdr.sock'), '--unsetenv', 'WAYLAND_DISPLAY',
            '--unsetenv', 'DISPLAY']
    broker = os.environ.get('A4A_HOST_BROKER')
    if broker:
        args += ['--bind', broker, '/run/a4a-host', '--unsetenv', 'A4A_HOST_BROKER']
    # The narrow editor token lets Pi's external editor reach the frozen host
    # command the launching user approved; it grants nothing else.
    if editor_key:
        args += ['--setenv', 'A4A_EDITOR_KEY', editor_key]
    # Restore GPU nodes after --dev replaces Apptainer's device tree.
    args += gpu_device_args()
    # The container root stays writable; real user data does not.
    # Resolve through host_home(), so binds, masks and grants agree on one home.
    home = host_home()
    args += ['--ro-bind', str(home), '/home/agent', '--ro-bind', str(home), str(home),
             '--ro-bind', str(Path.cwd()), str(Path.cwd()),
             '--ro-bind', str(Path.cwd()), '/workspace']
    for path in (*grants, *extension_dirs):
        args += ['--bind', str(path), str(path)]
    # Hide the host runtime (especially writable rootfs) through every alias,
    # even after a grant to HOME. Restore only this run and shared transcripts.
    state_aliases = set()
    if os.environ.get('A4A_STATE'):
        state_aliases = privacy.aliases(Path(os.environ['A4A_STATE']), home, Path.cwd())
        for path in sorted(state_aliases):
            args += ['--tmpfs', str(path)]
    args += ['--bind', str(control), str(control)]
    # The shared store is a sibling of the private run directory, under RO home.
    link = control / 'agent/sessions'
    if link.exists():
        shared = os.path.realpath(link)
        args += ['--bind', shared, shared]
    for path in sorted(state_aliases):
        args += ['--remount-ro', str(path)]
    args += privacy.mount_args(blocked, home, Path.cwd())
    args += credential_args(home)
    # The real socket is reachable through home aliases: hide all of them after grants.
    upstream = os.environ.get('HERDR_SOCKET_PATH')
    if upstream:
        for socket_path in sorted(privacy.aliases(Path(upstream), home, Path.cwd())):
            args += ['--ro-bind', '/dev/null', str(socket_path)]
    return args + ['--', real, '-e', '/opt/a4a/pi-wrapper/request.ts', *options]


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


def run_child(args, request, permission_key, resize_info=None):
    """Stop from outside the sandbox, even if pi never exits voluntarily.

    Returns the exit status and the verified request payload, if any. The
    request file is consumed here, so no later reader can see a stale copy.
    """
    terminal = None
    try:
        terminal = open('/dev/tty', 'rb')
        attrs = termios.tcgetattr(terminal)
    except (OSError, termios.error):
        if terminal:
            terminal.close()
        terminal = None
    # --new-session deliberately keeps Pi out of the terminal foreground group.
    # Its descriptors still expose the current size, but it receives no kernel
    # SIGWINCH. Poll size here and notify only Bubblewrap's reported session.
    info = resize_info if resize_info is not None else tempfile.TemporaryFile()
    if args[0] == 'bwrap':
        args = [args[0], '--info-fd', str(info.fileno()), *args[1:]]
    child = None
    size = None
    group = None
    payload = None
    try:
        child = subprocess.Popen(args, pass_fds=(info.fileno(),))
        while True:
            status = child.poll()
            if group is None:
                try:
                    group = json.loads(os.pread(info.fileno(), 4096, 0))['child-pid']
                except (ValueError, KeyError):
                    pass  # Bubblewrap has not published the session PID yet.
            try:
                # The host editor owns the terminal during an edit: leave its
                # size alone and repaint Pi only after the edit has finished.
                if not (request.parent / 'editor-active').exists():
                    current = os.get_terminal_size(sys.stdout.fileno())
                    if current != size and group is not None:
                        # Confirm setsid has completed; never signal our own group.
                        if group != os.getpgrp() and os.getpgid(group) == group:
                            os.killpg(group, signal.SIGWINCH)
                            size = current
            except (OSError, ValueError):
                pass  # Non-interactive output or a child that has just exited.
            if request.is_file():
                try:
                    payload = verify_request(json.loads(request.read_text()), permission_key)
                except (ValueError, KeyError, TypeError, OSError):
                    payload = None
                request.unlink(missing_ok=True)
            if payload is not None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                break
            # Read after polling: an exited child cannot publish another request.
            if status is not None:
                break
            time.sleep(0.05)
        return child.wait(), payload
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()
        if resize_info is None:
            info.close()
        if terminal:
            termios.tcsetattr(terminal, termios.TCSANOW, attrs)
            terminal.close()


def main(state=None):
    if not shutil.which('bwrap'):
        sys.exit('pi: Bubblewrap is required; refusing unrestricted launch')
    real = os.environ.get('A4A_PI_REAL')
    if not real or not os.path.isabs(real):
        sys.exit('pi: host pi path is not configured; run through a4a')
    options = sys.argv[1:]
    if any(arg.split('=')[0] in ('--agent-dir', '--session-dir') for arg in options):
        sys.exit('pi: agent and session directories are managed by a4a')
    try:
        home = host_home()
    except ValueError as exc:
        sys.exit(f'pi: {exc}')
    roots = [home, Path.cwd().resolve()]
    grants = []
    # Keep session logs after exit for recovery, never in the writable host home.
    state = Path(state or os.environ.get('A4A_PI_STATE', '/var/tmp/a4a-pi-sessions'))
    state.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(str(roots[1]).encode()).hexdigest()[:20]
    project = state / key
    project.mkdir(mode=0o700, exist_ok=True)
    grants_path = project / 'write-grants.json'
    grants = load_grants(grants_path, roots)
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
    prompt_scratch(control)
    store = Path(os.path.realpath(project / 'sessions'))
    extension_dirs = ()
    if os.environ.get('A4A_BILLION_CONTEXT') == 'yes':
        extension_dirs = billion_context_dirs(home)
    try:
        blocked = privacy.denied_paths(home, json.loads(os.environ.get('A4A_DENIED_HOME_PATHS', '[]')))
        if os.environ.get('A4A_SECRET_SCAN', 'yes') != 'no':
            depth = int(os.environ.get('A4A_SECRET_SCAN_DEPTH', privacy.DEFAULT_SCAN_DEPTH))
            print(f'Scanning matching config and credential files under 500 KB (depth {depth})...', file=sys.stderr)
            blocked |= privacy.scan_home(home, depth)
    except (ValueError, OSError) as exc:
        sys.exit(f'pi: privacy setup failed: {exc}')
    print(f'Privacy: {len(blocked)} paths hidden.', file=sys.stderr)
    bridge = None
    if os.environ.get('HERDR_SOCKET_PATH') and os.environ.get('HERDR_PANE_ID'):
        import herdr_bridge
        endpoint = control / 'herdr.sock'
        endpoint.unlink(missing_ok=True)
        bridge = herdr_bridge.start(endpoint, os.environ['HERDR_SOCKET_PATH'], os.environ['HERDR_PANE_ID'])
    print(f'pi agent directory: {control / "agent"}\n'
          f'pi session directory: {control / "agent/sessions"}', file=sys.stderr)
    broker = os.environ.get('A4A_HOST_BROKER')
    host_key = None
    editor_key = ''
    if broker:
        bootstrap = Path(broker) / 'bootstrap.json'
        keys = json.loads(bootstrap.read_text())
        host_key = keys.get('host')
        editor_key = keys.get('editor') or ''
        bootstrap.unlink()
    try:
        while True:
            permission_key = secrets.token_hex(32)
            startup = control / 'startup-key.json'
            startup.write_text(json.dumps({'permission': permission_key, 'host': host_key, 'permissions': permissions_text(grants, project)}))
            startup.chmod(0o600)
            status, data = run_child(command(real, options, control, grants,
                                             blocked, editor_key, extension_dirs),
                                     control / 'request.json', permission_key)
            startup.unlink(missing_ok=True)
            if data is None:
                return status
            try:
                reason_from(data)
                path = validate(data['directory'], roots)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                print(f'Invalid write request: {exc}', file=sys.stderr)
                continue
            try:
                session = session_file(data.get('session'), store)
            except (ValueError, OSError) as exc:
                sys.exit(f'pi: cannot safely resume: {exc}')
            options = resume_options(options, session)
            if data.get('action') == 'revoke':
                grants = revoke(grants, path)
                grants_path.write_text(json.dumps([str(g) for g in grants]))
                (control / 'notice.txt').write_text(f'Write access was revoked for {str(path)!r} and overlapping grants.')
                continue
            # Only the extension can observe the user, and it publishes grants alone.
            if data.get('approved') is not True:
                print(f'Ignored unapproved write request for {str(path)!r}.', file=sys.stderr)
                continue
            grants.append(path)
            grants_path.write_text(json.dumps([str(g) for g in grants]))
            (control / 'notice.txt').write_text(f'Write access was granted to {str(path)!r}. Other paths remain read-only.')
    finally:
        # One exit path: the bridge and the supervisor lock are always released.
        if bridge:
            bridge.shutdown()
            bridge.server_close()
        lock.close()


if __name__ == '__main__':
    sys.exit(main())
