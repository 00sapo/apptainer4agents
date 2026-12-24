"""Keep user settings persistent; run code directly from the installed package."""
import os
import json
from pathlib import Path
import sys

from . import __version__, config
from .errors import Failure

ASSETS = Path(__file__).with_name('assets')


def config_dir():
    return Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'apptainer4agents'


def install():
    """Create only config.toml; upgrades always use the current package code."""
    target = config_dir()
    target.mkdir(parents=True, exist_ok=True)
    path = target / "config.toml"
    if not path.exists():
        path.write_bytes((ASSETS / "config.toml").read_bytes())
        path.chmod(0o600)
    return target


def environment(settings):
    """Validated settings as launcher inputs, not shell code."""
    return {
        'A4A_ROOT': 'yes' if settings.root else 'no',
        'A4A_WRITABLE': 'yes' if settings.writable else 'no',
        'A4A_GPU': settings.gpu,
        'A4A_GUI': settings.gui,
        'A4A_STATE': str(settings.state_dir),
        'A4A_EXTRA': '\n'.join(settings.extra),
        'A4A_DENIED_HOME_PATHS': json.dumps(settings.denied_home_paths),
        'A4A_SECRET_SCAN': 'yes' if settings.secret_scan else 'no',
        'A4A_SECRET_SCAN_DEPTH': str(settings.secret_scan_depth),
        'A4A_BILLION_CONTEXT': 'yes' if settings.billion_context else 'no',
    }


def main():
    if sys.argv[1:2] in (['--version'], ['-V']):
        print(f'a4a {__version__}')
        return 0
    try:
        target = install()
        settings = config.load(target / 'config.toml')
        env = dict(os.environ, **environment(settings), A4A_ASSETS=str(ASSETS), A4A_HOST_PYTHON=sys.executable)
        # exec keeps signals and the exit code; the launcher ends with exec.
        os.execvpe('bash', ['bash', str(ASSETS / 'launcher.sh'), *sys.argv[1:]], env)
    except Failure as error:
        print(f'a4a: {error}', file=sys.stderr)
        return 1
    except FileNotFoundError:
        print('a4a: bash is required', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
