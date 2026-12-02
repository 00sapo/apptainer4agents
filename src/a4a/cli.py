"""Install default assets on first use, then run the Bash launcher."""
import os
import json
from pathlib import Path
import shutil
import sys

from . import __version__, config
from .errors import Failure

ASSETS = ('container.def', 'bootstrap.sh', 'launcher.sh')


def config_dir():
    return Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'apptainer4agents'


def install():
    """Copy defaults once; later runs and upgrades keep user edits.

    A pre-existing config.sh is migrated to config.toml without executing it,
    and then left in place so nothing is lost.
    """
    source = Path(__file__).with_name('assets')
    target = config_dir()
    target.mkdir(parents=True, exist_ok=True)
    for name in ASSETS:
        path = target / name
        if not path.exists():
            path.write_bytes((source / name).read_bytes())
    wrapper = target / 'pi-wrapper'
    if not wrapper.exists():
        shutil.copytree(source / 'pi-wrapper', wrapper)
    toml_path = target / 'config.toml'
    legacy = target / 'config.sh'
    if not toml_path.exists():
        if legacy.exists():
            settings, skipped = config.from_bash(legacy.read_text())
            toml_path.write_text(config.render(settings))
            toml_path.chmod(0o600)
            note = f'a4a: moved settings into {toml_path}; {legacy.name} is no longer read'
            if skipped:
                note += f' (check these by hand: {", ".join(skipped)})'
            print(note, file=sys.stderr)
        else:
            toml_path.write_bytes((source / 'config.toml').read_bytes())
            toml_path.chmod(0o600)
    os.environ['A4A_ASSETS'] = str(target)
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
    }


def main():
    if sys.argv[1:2] in (['--version'], ['-V']):
        print(f'a4a {__version__}')
        return 0
    try:
        target = install()
        settings = config.load(target / 'config.toml')
        env = dict(os.environ, **environment(settings))
        # exec keeps signals and the exit code; the launcher ends with exec.
        os.execvpe('bash', ['bash', str(target / 'launcher.sh'), *sys.argv[1:]], env)
    except Failure as error:
        print(f'a4a: {error}', file=sys.stderr)
        return 1
    except FileNotFoundError:
        print('a4a: bash is required', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
