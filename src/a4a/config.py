"""Read and validate config.toml; the launcher receives only checked values."""
import os
from pathlib import Path
import tomllib

from .errors import Failure

GPUS = ('none', 'nvidia', 'amd')
GUIS = ('auto', 'none', 'x11', 'wayland', 'both')
DEFAULT_STATE = '~/.local/share/apptainer4agents'
KEYS = {'root', 'writable', 'gpu', 'gui', 'state', 'extra', 'denied_home_paths',
        'secret_scan', 'secret_scan_depth', 'billion_context'}


class Settings:
    """Validated settings, ready to pass to the Bash launcher."""

    def __init__(self, root=True, writable=True, gpu='nvidia', gui='auto',
                 state=DEFAULT_STATE, extra=(), denied_home_paths=(), secret_scan=True,
                 secret_scan_depth=12, billion_context=False):
        self.root = root
        self.writable = writable
        self.gpu = gpu
        self.gui = gui
        self.state = state
        self.extra = list(extra)
        self.denied_home_paths = list(denied_home_paths)
        self.secret_scan = secret_scan
        self.secret_scan_depth = secret_scan_depth
        self.billion_context = billion_context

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
    depth = data.get('secret_scan_depth', 12)
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1:
        raise Failure('config.toml: secret_scan_depth must be a positive integer')
    return Settings(
        root=_boolean(data, 'root', True),
        writable=_boolean(data, 'writable', True),
        gpu=_choice(data, 'gpu', GPUS, 'nvidia'),
        gui=_choice(data, 'gui', GUIS, 'auto'),
        state=os.path.expanduser(state),
        extra=extra,
        denied_home_paths=denied,
        secret_scan=_boolean(data, 'secret_scan', True),
        secret_scan_depth=depth,
        billion_context=_boolean(data, 'billion_context', False),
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
