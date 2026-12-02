"""Read and validate config.toml; the launcher receives only checked values."""
import json
import os
from pathlib import Path
import tomllib

from .errors import Failure

GPUS = ('none', 'nvidia', 'amd')
GUIS = ('auto', 'none', 'x11', 'wayland', 'both')
DEFAULT_STATE = '~/.local/share/apptainer4agents'
KEYS = {'root', 'writable', 'gpu', 'gui', 'state', 'extra', 'denied_home_paths', 'secret_scan'}


class Settings:
    """Validated settings, ready to pass to the Bash launcher."""

    def __init__(self, root=True, writable=True, gpu='nvidia', gui='auto',
                 state=DEFAULT_STATE, extra=(), denied_home_paths=(), secret_scan=True):
        self.root = root
        self.writable = writable
        self.gpu = gpu
        self.gui = gui
        self.state = state
        self.extra = list(extra)
        self.denied_home_paths = list(denied_home_paths)
        self.secret_scan = secret_scan

    @property
    def state_dir(self):
        return Path(self.state).expanduser()


def _boolean(data, key, default):
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise Failure(f'config.toml: {key} must be true or false')
    return value


def _choice(data, key, allowed, default):
    value = data.get(key, default)
    if value not in allowed:
        raise Failure(f'config.toml: {key} must be one of {", ".join(allowed)}')
    return value


def build(data):
    """Turn parsed TOML data into Settings, rejecting unknown keys."""
    unknown = set(data) - KEYS
    if unknown:
        raise Failure(f'config.toml: unknown key(s): {", ".join(sorted(unknown))}')
    state = data.get('state', DEFAULT_STATE)
    if not isinstance(state, str) or not state.strip():
        raise Failure('config.toml: state must be a non-empty path string')
    extra = data.get('extra', [])
    if not isinstance(extra, list) or not all(isinstance(a, str) for a in extra):
        raise Failure('config.toml: extra must be a list of strings')
    if any('\n' in a for a in extra):
        raise Failure('config.toml: extra entries cannot contain newlines')
    denied = data.get('denied_home_paths', [])
    if not isinstance(denied, list) or not all(isinstance(p, str) and p.strip() and not Path(p).is_absolute() and '..' not in Path(p).parts and Path(p).parts for p in denied):
        raise Failure('config.toml: denied_home_paths must be home-relative paths without ..')
    return Settings(
        root=_boolean(data, 'root', True),
        writable=_boolean(data, 'writable', True),
        gpu=_choice(data, 'gpu', GPUS, 'nvidia'),
        gui=_choice(data, 'gui', GUIS, 'auto'),
        state=os.path.expanduser(state),
        extra=extra,
        denied_home_paths=denied,
        secret_scan=_boolean(data, 'secret_scan', True),
    )


def load(path):
    """Read config.toml. A missing file yields the built-in defaults."""
    path = Path(path)
    if not path.exists():
        return Settings()
    try:
        with path.open('rb') as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise Failure(f'{path}: {error}') from error
    except OSError as error:
        raise Failure(f'cannot read {path}: {error.strerror}') from error
    try:
        return build(data)
    except Failure as error:
        raise Failure(f'{path}: {error}') from error


def render(settings):
    """Write settings back as commented TOML."""
    extra = ', '.join(json.dumps(a) for a in settings.extra)
    return f'''\
# a4a settings. Plain data: nothing here is executed.
# Every key is optional; the defaults shown below apply when a key is absent.

# Run with fakeroot. Equivalent to --no-root when false.
root = {json.dumps(settings.root)}

# Writable container system filesystem. Home and project stay writable either way.
writable = {json.dumps(settings.writable)}

# GPU passthrough: "none", "nvidia", or "amd".
# A build records its own choice; this value applies before the first build.
gpu = {json.dumps(settings.gpu)}

# Display sharing: "auto", "none", "x11", "wayland", or "both".
# "auto" and "both" skip the displays this shell cannot reach.
gui = {json.dumps(settings.gui)}

# Persistent environment location.
state = {json.dumps(settings.state)}

# Extra Apptainer arguments, placed before the image.
extra = [{extra}]

# Additional home-relative files/directories hidden from Pi.
denied_home_paths = {json.dumps(settings.denied_home_paths)}
# Scan UTF-8 non-binary files smaller than 500,000 bytes with Gitleaks.
secret_scan = {json.dumps(settings.secret_scan)}
'''


# Bare KEY=value lines copied from the old config.sh. Anything cleverer than a
# plain literal is skipped, because config.sh was code and this is not.
BASH_KEYS = {'ROOT': 'root', 'WRITABLE': 'writable', 'GPU': 'gpu',
             'GUI': 'gui', 'STATE': 'state'}


def from_bash(text):
    """Best-effort, non-executing read of a legacy config.sh."""
    data = {}
    skipped = []
    for line in text.splitlines():
        line = line.split('#', 1)[0].strip()
        if '=' not in line:
            continue
        name, value = (part.strip() for part in line.split('=', 1))
        if name == 'EXTRA':
            skipped.append('EXTRA')  # arrays are shell syntax; tOML needs a list
            continue
        target = BASH_KEYS.get(name)
        if target is None:
            continue
        if not value or any(ch in value for ch in '$`("') or value.startswith("'"):
            skipped.append(name)
            continue
        if target in ('root', 'writable'):
            if value not in ('yes', 'no'):
                skipped.append(name)
                continue
            data[target] = value == 'yes'
        else:
            data[target] = value
    try:
        return build(data), skipped
    except Failure:
        return Settings(), sorted(BASH_KEYS)
