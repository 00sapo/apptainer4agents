import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

WRAPPER = Path(__file__).resolve().parents[1] / 'src/a4a/assets/pi-wrapper'
sys.path.insert(0, str(WRAPPER))
import privacy


class PrivacyTests(unittest.TestCase):
    def test_denials_include_symlink_targets_and_custom_paths(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / 'real').mkdir()
            (home / '.ssh').symlink_to(home / 'real')
            (home / 'custom').write_text('private')
            paths = privacy.denied_paths(home, ['custom'])
            self.assertTrue({home / '.ssh', home / 'real', home / 'custom'} <= paths)
            with self.assertRaises(ValueError):
                privacy.denied_paths(home, ['../escape'])

    def test_masks_cover_aliases(self):
        home = Path('/home/user')
        args = privacy.mount_args({home / '.env'}, home, home)
        for alias in ('/home/agent/.env', '/workspace/.env', '/home/user/.env'):
            self.assertIn(alias, args)

    def test_nested_masks_are_redundant(self):
        with tempfile.TemporaryDirectory() as d:
            parent = Path(d)
            child = parent / 'file'
            child.write_text('secret')
            args = privacy.mount_args({parent, child}, Path('/unrelated'), Path('/elsewhere'))
            self.assertNotIn(str(child), args)
            self.assertIn('--remount-ro', args)

    def test_one_scan_filters_large_findings_and_ignores_home_config(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / 'text').write_text('secret')
            (home / 'large').write_bytes(b'x' * 500_000)
            def run(args, **kwargs):
                source = Path(args[args.index('--source') + 1])
                self.assertEqual([p.name for p in source.iterdir()], ['text'])
                self.assertIn('--no-git', args)
                self.assertIn('--max-target-megabytes', args)
                self.assertNotEqual(kwargs['cwd'], home)
                self.assertNotIn('GITLEAKS_CONFIG', kwargs['env'])
                Path(args[-1]).write_text(json.dumps([{'File': str(source / 'text')}]))
                return type('Result', (), {'returncode': 0})()
            with patch.object(privacy, 'scan_candidates', return_value=[home / 'text', home / 'large']), \
                    patch.object(privacy.subprocess, 'run', side_effect=run):
                self.assertEqual(privacy.scan_home(home), {home / 'text'})

    def test_unreadable_candidate_does_not_abort_other_scans(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            unreadable = home / 'private.json'
            readable = home / 'config.json'
            readable.write_text('test')
            original_open = privacy.os.open

            def open_file(path, *args, **kwargs):
                if path == unreadable:
                    raise PermissionError(13, 'Permission denied', str(path))
                return original_open(path, *args, **kwargs)

            def run(args, **kwargs):
                source = Path(args[args.index('--source') + 1])
                self.assertEqual([p.name for p in source.iterdir()], ['config.json'])
                Path(args[-1]).write_text(json.dumps([{'File': str(source / 'config.json')}]))
                return type('Result', (), {'returncode': 0})()

            with patch.object(privacy, 'scan_candidates', return_value=[unreadable, readable]), \
                    patch.object(privacy.os, 'open', side_effect=open_file), \
                    patch.object(privacy.subprocess, 'run', side_effect=run), \
                    patch.object(privacy.sys, 'stderr') as stderr:
                self.assertEqual(privacy.scan_home(home), {readable})
                self.assertIn('skipped 1', ''.join(c.args[0] for c in stderr.write.call_args_list))

    def test_vanished_candidate_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            with patch.object(privacy, 'scan_candidates', return_value=[home / 'gone.json']), \
                    patch.object(privacy.subprocess, 'run') as run, \
                    patch.object(privacy.sys, 'stderr'):
                self.assertEqual(privacy.scan_home(home), set())
                run.assert_not_called()

    def test_scan_error_fails_closed(self):
        with patch.object(privacy.subprocess, 'run', return_value=type('Result', (), {'returncode': 2})()):
            with self.assertRaises(ValueError):
                privacy.scan_home(Path('/unused'))

    def test_fd_search_flags_and_null_delimited_paths(self):
        result = type('Result', (), {'returncode': 0,
                                     'stdout': b'/home/user/config\nname.json\0'})()
        with patch.object(privacy.subprocess, 'run', return_value=result) as run:
            self.assertEqual(privacy.scan_candidates(Path('/home/user')),
                             [Path('/home/user/config\nname.json')])
        args = run.call_args.args[0]
        for flag in ('--unrestricted', '--ignore-case', '--one-file-system', '--print0'):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index('--max-depth') + 1], '12')
        with patch.object(privacy.subprocess, 'run', return_value=result) as run:
            privacy.scan_candidates(Path('/home/user'), depth=3)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index('--max-depth') + 1], '3')
        self.assertEqual(args[args.index('--size') + 1], '-499999b')

    def test_fd_selects_patterns_depth_and_size(self):
        import shutil
        if not shutil.which('fdfind'):
            self.skipTest('fdfind not installed')
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            names = ['.env', '.env.local', 'env-production', 'TOKEN',
                     'credentials', 'app.secret.json', 'api-token.txt',
                     'private.key', 'certificate.pem', 'bundle.p12', 'bundle.pfx',
                     'id_rsa', 'id_dsa', 'id_ecdsa', 'id_ed25519']
            for name in names:
                (home / name).write_text('test')
            (home / '.gitignore').write_text('*')
            for name in ['unrelated.txt', 'settings.json', 'config.toml',
                         'config.yaml', 'config.yml', 'app.ini', 'app.conf',
                         'id_rsa.pub', 'id_ed25519.pub',
                         'tokenizer.json', 'mysecret.txt']:
                (home / name).write_text('test')
            (home / 'large.key').write_bytes(b'x' * 500_000)
            (home / 'linked.env').symlink_to(home / '.env')
            directory = home
            for depth in range(1, 13):
                directory /= str(depth)
                directory.mkdir()
            (home / '1/2/3/4/5/6/credentials.json').write_text('test')
            (home / '1/2/3/4/5/6/7/8/9/10/11/credentials.json').write_text('test')
            (directory / 'credentials.json').write_text('test')
            self.assertEqual(set(privacy.scan_candidates(home)),
                             {home / n for n in names} |
                             {home / '1/2/3/4/5/6/credentials.json',
                              home / '1/2/3/4/5/6/7/8/9/10/11/credentials.json'})

    def test_no_candidates_skips_gitleaks(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(privacy, 'scan_candidates', return_value=[]), \
                    patch.object(privacy.subprocess, 'run') as run:
                self.assertEqual(privacy.scan_home(Path(d)), set())
                run.assert_not_called()

    def test_redact_output_replaces_reported_secrets_without_touching_other_bytes(self):
        secret = b'sk_live_testsecret'
        def run(args, **kwargs):
            source = Path(args[args.index('--source') + 1])
            self.assertEqual(sorted(p.name for p in source.iterdir()), ['stderr', 'stdout'])
            self.assertNotIn('--redact', args)
            self.assertNotIn('--max-target-megabytes', args)
            Path(args[-1]).write_text(json.dumps([
                {'File': str(source / 'stdout'), 'Secret': secret.decode()},
                {'File': 'stderr', 'Secret': secret.decode()},
            ]))
            return type('Result', (), {'returncode': 0})()
        with patch.object(privacy.subprocess, 'run', side_effect=run):
            self.assertEqual(privacy.redact_output(b'hello ' + secret + b' world', b'err ' + secret),
                             (b'hello [REDACTED] world', b'err [REDACTED]'))

    def test_redact_output_empty_streams_skip_gitleaks(self):
        with patch.object(privacy.subprocess, 'run') as run:
            self.assertEqual(privacy.redact_output(b'', b''), (b'', b''))
            run.assert_not_called()

    def test_redact_output_fails_closed(self):
        with patch.object(privacy.subprocess, 'run', return_value=type('Result', (), {'returncode': 1})()):
            with self.assertRaises(ValueError):
                privacy.redact_output(b'output', b'')
        with patch.object(privacy.subprocess, 'run', side_effect=OSError('missing')), \
                patch.dict(privacy.os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'Gitleaks output scan failed; host output hidden'):
                privacy.redact_output(b'output', b'')
        def run(args, **kwargs):
            Path(args[-1]).write_text(json.dumps([{'File': 'stdout', 'Secret': 'missing'}]))
            return type('Result', (), {'returncode': 0})()
        with patch.object(privacy.subprocess, 'run', side_effect=run):
            with self.assertRaises(ValueError):
                privacy.redact_output(b'output', b'')

    def test_configured_gitleaks_binary_is_used(self):
        def run(args, **kwargs):
            self.assertEqual(args[0], '/state/rootfs/usr/bin/gitleaks')
            Path(args[-1]).write_text('[]')
            return type('Result', (), {'returncode': 0})()
        with patch.dict(privacy.os.environ, {'A4A_GITLEAKS': '/state/rootfs/usr/bin/gitleaks'}), \
                patch.object(privacy.subprocess, 'run', side_effect=run) as subprocess_run:
            self.assertEqual(privacy.redact_output(b'output', b''), (b'output', b''))
            subprocess_run.assert_called_once()

    def test_real_gitleaks_on_synthetic_secret(self):
        import shutil
        if not shutil.which('gitleaks'):
            self.skipTest('Gitleaks not installed')
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / '.env.test').write_text('STRIPE_API_KEY=sk_live_' + 'aB3dE6fG9hJ2kL5mN8pQ1rS4' + '\n')
            self.assertEqual(privacy.scan_home(home), {home / '.env.test'})

    def test_real_gitleaks_redacts_synthetic_host_output(self):
        import shutil
        if not shutil.which('gitleaks'):
            self.skipTest('Gitleaks not installed')
        secret = b'sk_live_' + b'aB3dE6fG9hJ2kL5mN8pQ1rS4'
        stdout, stderr = privacy.redact_output(b'before ' + secret + b' after\n',
                                                b'error: ' + secret + b'\n')
        self.assertEqual(stdout, b'before [REDACTED] after\n')
        self.assertEqual(stderr, b'error: [REDACTED]\n')
