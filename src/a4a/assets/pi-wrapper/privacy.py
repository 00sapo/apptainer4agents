"""Home path masks and offline Gitleaks scanning (no credential verification)."""
import json
import os
from pathlib import Path
import subprocess
import stat
import sys
import tempfile

DENIED_HOME_PATHS: tuple[str, ...] = (
    '.ssh', '.gnupg', '.gpg', '.aws', '.azure', '.boto', '.s3cmd', '.kube',
    '.docker', '.netrc', '.npmrc', '.pypirc', '.pgpass', '.env',
    '.git-credentials', '.git-credential-cache', '.password-store', '.pki',
    '.vaults', '.cert', '.terraform.d', '.config/gcloud', '.config/gh',
    '.config/hub', '.config/glab-cli', '.config/op', '.config/rclone',
    '.config/keybase', '.config/msmtp', '.config/1Password', '.config/Bitwarden',
    '.config/keepassxc', '.config/filezilla', '.config/remmina',
    '.config/git/credentials', '.config/google-chrome', '.config/chromium',
    '.config/BraveSoftware', '.config/microsoft-edge', '.config/vivaldi',
    '.local/share/keyrings', '.local/share/kwalletd', '.local/share/plasma-vault',
    '.local/share/pki', '.cargo/credentials', '.cargo/credentials.toml',
    '.m2/settings.xml', '.m2/settings-security.xml', '.gradle/gradle.properties',
    '.gem/credentials', '.pub-cache/credentials.json', '.config/npm/npmrc',
    '.config/pnpm/rc', '.local/share/uv/credentials', '.cache/huggingface/token',
    '.cache/huggingface/stored_tokens',
)
MAX_BYTES = 500_000
DEFAULT_SCAN_DEPTH = 12
# Match basenames, not directory names. Case-insensitive to include TOKEN, etc.
SCAN_PATTERN = (
    r'(^|[._-])(credentials?|secrets?|tokens?|passwords?)([._-]|$)'
    r'|^\.?env([._-].*)?$'
    r'|^id_(rsa|dsa|ecdsa|ed25519)$'
    r'|\.(pem|key|p12|pfx)$'
)


def denied_paths(home, additions):
    paths = set()
    for name in (*DENIED_HOME_PATHS, *additions):
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or not relative.parts:
            raise ValueError('denied_home_paths must be non-empty home-relative paths without ..')
        path = home / relative
        if path.exists():
            paths.add(path)
            paths.add(path.resolve())
    return paths


def scan_candidates(home, depth=DEFAULT_SCAN_DEPTH):
    """Let fd traverse metadata; never walk or read unrelated files in Python."""
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1:
        raise ValueError('secret_scan_depth must be a positive integer')
    # fd counts files as a level: depth 12 includes files eleven directories below home.
    result = subprocess.run(
        ['fdfind', '--unrestricted', '--ignore-case', '--type', 'f',
         '--max-depth', str(depth), '--one-file-system', '--size', '-499999b',
         '--absolute-path', '--print0', '--color', 'never', SCAN_PATTERN, str(home)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise ValueError('fd candidate search failed; Pi was not started')
    return [Path(os.fsdecode(path)) for path in result.stdout.split(b'\0') if path]


def scan_home(home, depth=DEFAULT_SCAN_DEPTH):
    """One scan of fd-selected files; discard temporary copies and report."""
    with tempfile.TemporaryDirectory(prefix='a4a-secret-scan-') as tmp:
        root = Path(tmp)
        report = root / 'report.json'
        source = root / 'selected'
        source.mkdir()
        selected = {}
        skipped = 0
        for path in scan_candidates(home, depth):
            if not path.is_relative_to(home) or '..' in path.parts:
                raise ValueError('Invalid fd candidate path')
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, 'rb') as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_size >= MAX_BYTES:
                        continue
                    data = stream.read(MAX_BYTES)
            except (PermissionError, FileNotFoundError):
                skipped += 1
                continue
            if len(data) >= MAX_BYTES:
                continue
            dest = source / path.relative_to(home)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            selected[dest] = path
        if skipped:
            print(f'Privacy: skipped {skipped} unreadable or vanished scan candidates.',
                  file=sys.stderr)
        if not selected:
            return set()
        _gitleaks(source, report, root,
                  ('--max-target-megabytes', '1', '--redact'),
                  'Gitleaks scan failed; Pi was not started (secret_scan = false opts out)')
        found = set()
        for finding in json.loads(report.read_text()):
            found.add(selected[_finding_path(finding, source, selected)])
        return found


def redact_output(stdout, stderr):
    """Redact secrets Gitleaks finds in host command stdout/stderr."""
    streams = (stdout, stderr)
    if not any(streams):
        return streams
    with tempfile.TemporaryDirectory(prefix='a4a-output-scan-') as tmp:
        root = Path(tmp)
        report = root / 'report.json'
        source = root / 'output'
        source.mkdir()
        selected = {source / 'stdout': 0, source / 'stderr': 1}
        for path, index in selected.items():
            path.write_bytes(streams[index])
        _gitleaks(source, report, root, (),
                  'Gitleaks output scan failed; host output hidden')
        secrets = {}
        for finding in json.loads(report.read_text()):
            path = _finding_path(finding, source, selected)
            secret = finding.get('Secret')
            if not isinstance(secret, str) or not secret:
                raise ValueError('Gitleaks output scan reported no secret; host output hidden')
            secrets.setdefault(selected[path], set()).add(secret.encode())
        redacted = list(streams)
        for index, values in secrets.items():
            data = streams[index]
            for secret in sorted(values, key=len, reverse=True):
                if secret not in streams[index]:
                    raise ValueError('Gitleaks output scan secret not found; host output hidden')
                data = data.replace(secret, b'[REDACTED]')
            redacted[index] = data
        return tuple(redacted)


def _gitleaks(source, report, root, flags, error):
    # Built-in rules only; don't load .gitleaks.toml or .gitleaksignore from home.
    env = {k: v for k, v in os.environ.items() if not k.startswith('GITLEAKS_')}
    config = root / 'rules.toml'
    config.write_text('[extend]\nuseDefault = true\n')
    try:
        result = subprocess.run([os.environ.get('A4A_GITLEAKS', 'gitleaks'), 'detect', '--no-git', '--source', str(source), *flags,
                                 '--config', str(config), '--no-banner', '--exit-code', '0',
                                 '--report-format', 'json', '--report-path', str(report)],
                                cwd=root, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise ValueError(error) from exc
    if result.returncode != 0 or not report.exists():
        raise ValueError(error)


def _finding_path(finding, source, selected):
    path = Path(finding['File'])
    path = path if path.is_absolute() else source / path
    if path not in selected or '..' in path.parts:
        raise ValueError('Invalid Gitleaks report path')
    return path


def aliases(path, home, cwd):
    result = {path}
    for source, target in ((home, Path('/home/agent')), (cwd, Path('/workspace'))):
        if path == source or source in path.parents:
            result.add(target / path.relative_to(source))
    return result


def mount_args(blocked, home, cwd):
    args = []
    readonly_dirs = []
    # Parents first: a nested mask must never be undone by a later parent mount.
    minimal = {p for p in blocked if not any(parent in blocked for parent in p.parents)}
    for path in sorted(minimal, key=lambda p: (len(p.parts), str(p))):
        for target in sorted(aliases(path, home, cwd)):
            if path.is_dir():
                args += ['--tmpfs', str(target)]
                readonly_dirs.append(target)
            else:
                args += ['--ro-bind', '/dev/null', str(target)]
    for target in readonly_dirs:
        args += ['--remount-ro', str(target)]
    return args
