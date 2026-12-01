#!/usr/bin/env python3
"""Release a4a: bump, test, build, upload, commit, tag, then publish."""
from pathlib import Path
import re
import subprocess
import sys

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
    if input(f'Release {new} as tag {tag}? Type yes: ').strip().lower() != 'yes':
        sys.exit('Cancelled')

    PROJECT.write_text(re.sub(r'^version = .*$', f'version = "{new}"', PROJECT.read_text(), flags=re.M))
    run('python3', '-m', 'unittest', 'discover', '-s', 'tests')
    run('node', 'tests/test_request.mjs')
    run('python3', '-m', 'build', '--outdir', 'dist')
    # Upload first: a failed PyPI upload leaves no tag blocking a retry.
    run('python3', '-m', 'twine', 'upload', 'dist/*')
    run('git', 'add', 'pyproject.toml')
    run('git', 'commit', '-m', f'Release {new}')
    run('git', 'tag', '-a', tag, '-m', f'Release {new}')
    run('git', 'push', 'origin', 'HEAD', tag)
    run('gh', 'release', 'create', tag, '--generate-notes')
    print(f'Released {new}')


if __name__ == '__main__':
    main()
