#!/usr/bin/env python3
"""Release a4a: choose the bump from the commits, test, build, upload, tag, publish."""
from pathlib import Path
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / 'pyproject.toml'
# Strongest first: the first level any commit asks for is the release level.
LEVELS = ('major', 'minor', 'patch')
HEADER = re.compile(r'^(?P<type>[A-Za-z][\w-]*)(?:\((?P<scope>[^)]*)\))?(?P<breaking>!)?:(?=\s|$)')
FOOTER = re.compile(r'^BREAKING[ -]CHANGE:')
TYPES = {'feat': 'minor', 'fix': 'patch'}
USAGE = ('Usage: scripts/release.py [--dry-run]\n'
         'The bump level comes from the commits since the last vX.Y.Z tag: any commit '
         'with a BREAKING CHANGE or BREAKING-CHANGE footer, or a type(scope)!: or '
         'type!: header, is major; otherwise any feat is minor; otherwise any fix is '
         'patch; otherwise there is nothing to release.')


def run(*args, env=None):
    print('+', ' '.join(args))
    subprocess.run(args, cwd=ROOT, check=True, env=env)


def test_environment(site):
    """Put the built wheel first on the path, so tests read its metadata."""
    existing = os.environ.get('PYTHONPATH')
    return dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(site), existing])))


def version():
    return re.search(r'^version = "([^"]+)"', PROJECT.read_text(), re.M)[1]


def commit_level(message):
    """Bump one commit message asks for, read from its header and its footers."""
    lines = [line.rstrip() for line in message.strip().splitlines()]
    if not lines:
        return None
    if any(FOOTER.match(line) for line in lines):
        return 'major'
    header = HEADER.match(lines[0])
    if not header:
        return None
    if header['breaking']:
        return 'major'
    return TYPES.get(header['type'].lower())


def release_level(messages):
    """Strongest level across messages, or None when nothing qualifies."""
    found = {commit_level(message) for message in messages}
    return next((level for level in LEVELS if level in found), None)


def last_tag():
    """Newest release tag reachable from HEAD, or None before the first release."""
    result = subprocess.run(['git', 'describe', '--tags', '--abbrev=0', '--match', 'v[0-9]*'],
                            cwd=ROOT, capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def messages(rev_range):
    """Whole commit messages in the range: bodies carry the BREAKING CHANGE footers."""
    output = subprocess.run(['git', 'log', '--format=%x1e%B', rev_range],
                            cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return [message for message in output.split('\x1e') if message.strip()]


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
        # Unpack instead of installing: no pip or virtual environment needed,
        # and the interpreter is the same one that runs the tests.
        site = directory / 'site'
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(site)
        environment = test_environment(site)
        run(sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', env=environment)
        run('node', 'tests/test_request.mjs')
        return sorted(str(path) for path in artifacts.iterdir() if path.is_file())
    except BaseException:
        # No upload has started: retrying must not bump the version twice.
        PROJECT.write_bytes(original)
        raise


def main():
    if sys.argv[1:] not in ([], ['--dry-run']):
        sys.exit(USAGE)
    dry_run = sys.argv[1:] == ['--dry-run']
    if subprocess.run(['git', 'diff', '--quiet'], cwd=ROOT).returncode:
        sys.exit('Commit or discard working-tree changes first')
    current = version()
    released = last_tag()
    if released and released != f'v{current}':
        sys.exit(f'Latest tag {released} does not match project version {current}')
    since = f'since {released}' if released else 'since the first commit, as no tag exists'
    commits = messages(f'{released}..HEAD' if released else 'HEAD')
    level = release_level(commits)
    if level is None:
        print(f'No breaking change, feature or fix {since}; nothing to release')
        return
    new = bump(level)
    print(f'{len(commits)} commit(s) {since}: {level} release {current} -> {new}')
    tag = f'v{new}'
    existing = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', f'refs/tags/{tag}'], cwd=ROOT)
    if existing.returncode == 0:
        sys.exit(f'Tag {tag} already exists')
    if dry_run:
        print(f'Dry run: would release {new} as tag {tag}; nothing was changed')
        return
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
