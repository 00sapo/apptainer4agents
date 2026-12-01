"""Apptainer launcher for coding agents."""
from importlib.metadata import PackageNotFoundError, version

try:
    # pyproject.toml is the single source of truth; release.py bumps it there.
    __version__ = version('apptainer4agents')
except PackageNotFoundError:
    # Running from a source tree that was never installed.
    __version__ = 'unknown'
