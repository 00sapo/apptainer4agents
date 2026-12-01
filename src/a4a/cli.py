"""Install default assets on first use, then run the Bash launcher."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

__version__ = '0.6.0'


def assets():
    """Copy defaults once; subsequent runs and upgrades keep user edits."""
    root = Path(__file__).with_name('assets')
    config = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'apptainer4agents'
    config.mkdir(parents=True, exist_ok=True)
    for name in ('config.sh', 'container.def', 'bootstrap.sh', 'launcher.sh'):
        target = config / name
        if not target.exists():
            target.write_bytes((root / name).read_bytes())
    (config / 'config.sh').chmod(0o600)
    wrapper = config / 'pi-wrapper'
    if not wrapper.exists():
        shutil.copytree(root / 'pi-wrapper', wrapper)
    os.environ['A4A_ASSETS'] = str(config)
    os.environ['A4A_CONFIG'] = str(config)
    return config / 'launcher.sh'


def main():
    try:
        return subprocess.call(['bash', str(assets()), *sys.argv[1:]])
    except FileNotFoundError:
        print('a4a: bash is required', file=sys.stderr)
        return 1
