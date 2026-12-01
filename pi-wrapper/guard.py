#!/usr/bin/env python3
"""Run pi read-only; restart after explicit terminal approval of directory grants."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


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


def command(real, options, control, grants):
    args = ['bwrap', '--die-with-parent', '--new-session', '--unshare-user',
            '--unshare-pid', '--unshare-ipc', '--unshare-uts', '--cap-drop', 'ALL',
            '--ro-bind', '/', '/', '--proc', '/proc', '--dev', '/dev',
            '--tmpfs', '/tmp', '--tmpfs', '/run',
            '--bind', str(control), '/run/a4a-pi',
            '--setenv', 'PI_CODING_AGENT_DIR', '/run/a4a-pi/agent',
            '--unsetenv', 'DBUS_SESSION_BUS_ADDRESS', '--unsetenv', 'SSH_AUTH_SOCK',
            '--unsetenv', 'HERDR_SOCKET', '--unsetenv', 'WAYLAND_DISPLAY',
            '--unsetenv', 'DISPLAY']
    for path in grants:
        args += ['--bind', str(path), str(path)]
    return args + ['--', real, *options, '--session', '/run/a4a-pi/session.jsonl',
                   '-e', '/opt/a4a/pi-wrapper/request.ts']


def main():
    if not shutil.which('bwrap'):
        sys.exit('pi: Bubblewrap is required; refusing unrestricted launch')
    # Lifecycle/storage options are owned by this wrapper.
    forbidden = ('--session', '--session-dir', '--session-id', '--no-session',
                 '--continue', '--resume', '--fork', '--mode')
    if any(a.split('=')[0] in forbidden or a in ('-c', '-r', '-p', '--print') for a in sys.argv[1:]):
        sys.exit('pi: wrapper manages session/resume; interactive mode only')
    roots = [Path.home().resolve(), Path.cwd().resolve()]
    grants = []
    # Keep session logs after exit for recovery, never in the writable host home.
    state = Path('/var/tmp/a4a-pi-sessions')
    state.mkdir(mode=0o700, exist_ok=True)
    control = Path(tempfile.mkdtemp(prefix='session-', dir=state))
    seed_agent(Path(os.environ.get('PI_CODING_AGENT_DIR', str(Path.home() / '.pi/agent'))),
               control / 'agent')
    print(f'pi session files: {control}', file=sys.stderr)
    while True:
        result = subprocess.run(command('/usr/local/bin/pi-real', sys.argv[1:], control, grants))
        request = control / 'request.json'
        if not request.is_file():
            return result.returncode
        try:
            data = json.loads(request.read_text()[:8192])
            reason = reason_from(data)
            path = validate(data['directory'], roots)
        except (ValueError, KeyError, OSError) as exc:
            print(f'Invalid write request: {exc}', file=sys.stderr)
            request.unlink(missing_ok=True)
            continue
        request.unlink()
        # Pi and all sandbox descendants have exited. Approval is outside the sandbox.
        try:
            with open('/dev/tty', 'r+') as tty:
                tty.write(f'\nReason (agent-provided): {reason!r}\nAllow real writes to {str(path)!r} until pi exits? Type yes: ')
                tty.flush()
                answer = tty.readline()
        except OSError:
            answer = ''
        if approved(answer):
            grants.append(path)
            print('Granted. Restarting pi with the saved conversation.', file=sys.stderr)
        else:
            print('Denied. Restarting pi read-only.', file=sys.stderr)


if __name__ == '__main__':
    sys.exit(main())
