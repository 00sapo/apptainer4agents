#!/usr/bin/env python3
"""Release a4a: bump, test, build, upload, commit, tag, then publish."""
from pathlib import Path
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / 'pyproject.toml'
LEVELS = {'major', 'minor', 'patch'}


def run(*args):
    print('+', ' '.join(args))
    subprocess.run(args, cwd=ROOT, check=True)


def version():
    return re.search(r'^version = "([^"]+)"', PROJECT.read_text(), re.M)[1]


def bump(level):
    major, minor, patch = map(int, version().split('.'))
    if level == 'major':
        return f'{major + 1}.0.0'
    if level == 'minor':
        return f'{major}.{minor + 1}.0'
    return f'{major}.{minor}.{patch + 1}'


def prepare_release(new, directory):
    """Build and test with fresh metadata, restoring the version on failure."""
    original = PROJECT.read_bytes()
    try:
        PROJECT.write_text(re.sub(r'^version = .*$', f'version = "{new}"',
                                  original.decode(), flags=re.M))
        artifacts = directory / 'dist'
        run(sys.executable, '-m', 'build', '--outdir', str(artifacts))
        wheel, = artifacts.glob('*.whl')
        environment = directory / 'venv'
        venv.EnvBuilder(with_pip=True, system_site_packages=True).create(environment)
        python = str(environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))
        run(python, '-m', 'pip', 'install', '--no-deps', '--force-reinstall', str(wheel))
        run(python, '-m', 'unittest', 'discover', '-s', 'tests')
        run('node', 'tests/test_request.mjs')
        return sorted(str(path) for path in artifacts.iterdir() if path.is_file())
    except BaseException:
        # No upload has started: retrying must not bump the version twice.
        PROJECT.write_bytes(original)
        raise


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in LEVELS:
        sys.exit('Usage: scripts/release.py major|minor|patch')
    if subprocess.run(['git', 'diff', '--quiet'], cwd=ROOT).returncode:
        sys.exit('Commit or discard working-tree changes first')
    new = bump(sys.argv[1])
    tag = f'v{new}'
    existing = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', f'refs/tags/{tag}'], cwd=ROOT)
    if existing.returncode == 0:
        sys.exit(f'Tag {tag} already exists')
    try:
        confirmed = input(f'Release {new} as tag {tag}? Type yes: ').strip().lower()
    except EOFError:
        sys.exit('Confirmation requires an interactive terminal; release cancelled')
    if confirmed != 'yes':
        sys.exit('Cancelled')

    with TemporaryDirectory(prefix='a4a-release-') as temporary:
        artifacts = prepare_release(new, Path(temporary))
        # Keep the new version if upload fails: PyPI may have accepted some files.
        # Upload first: a failed PyPI upload leaves no tag blocking a retry.
        run(sys.executable, '-m', 'twine', 'upload', *artifacts)
    run('git', 'add', 'pyproject.toml')
    run('git', 'commit', '-m', f'Release {new}')
    run('git', 'tag', '-a', tag, '-m', f'Release {new}')
    run('git', 'push', 'origin', 'HEAD', tag)
    run('gh', 'release', 'create', tag, '--generate-notes')
    print(f'Released {new}')


if __name__ == '__main__':
    main()
