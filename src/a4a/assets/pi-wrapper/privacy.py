"""Home path masks and offline Gitleaks scanning (no credential verification)."""
import json
import os
from pathlib import Path
import subprocess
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


def scan_home(home):
    """One offline scan; keep only small-file paths, discard the redacted report."""
    with tempfile.TemporaryDirectory(prefix='a4a-secret-scan-') as tmp:
        root = Path(tmp)
        report = root / 'report.json'
        # Built-in rules only; don't load .gitleaks.toml or .gitleaksignore from home.
        env = {k: v for k, v in os.environ.items() if not k.startswith('GITLEAKS_')}
        config = root / 'rules.toml'
        config.write_text('[extend]\nuseDefault = true\n')
        result = subprocess.run(['gitleaks', 'detect', '--no-git', '--source', str(home), '--max-target-megabytes', '1', '--config', str(config),
                                 '--no-banner',
                                 '--redact', '--exit-code', '0', '--report-format', 'json',
                                 '--report-path', str(report)], cwd=root, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode != 0 or not report.exists():
            raise ValueError('Gitleaks scan failed; Pi was not started (secret_scan = false opts out)')
        found = set()
        for finding in json.loads(report.read_text()):
            path = Path(finding['File'])
            path = path if path.is_absolute() else home / path
            if not path.is_relative_to(home) or '..' in path.parts:
                raise ValueError('Invalid Gitleaks report path')
            if path.is_file() and path.stat().st_size < MAX_BYTES:
                found.add(path)
        return found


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
