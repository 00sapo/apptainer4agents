import importlib.util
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

    def test_masks_cover_aliases_and_parent_reads_keep_nested_denials(self):
        home = Path('/home/user')
        args = privacy.mount_args({home / '.env'}, [], home, home)
        self.assertIn('/home/agent/.env', args)
        self.assertIn('/workspace/.env', args)
        self.assertIn('/home/user/.env', args)
        args = privacy.mount_args({home / '.env'}, [home], home, home)
        self.assertEqual(args[-3:], ['--ro-bind', '/dev/null', '/workspace/.env'])

    def test_nested_masks_do_not_create_mounts_inside_readonly_empty_dirs(self):
        with tempfile.TemporaryDirectory() as d:
            parent = Path(d)
            child = parent / 'file'
            child.write_text('secret')
            args = privacy.mount_args({parent, child}, [], Path('/unrelated'), Path('/elsewhere'))
            self.assertNotIn(str(child), args)
            self.assertIn('--remount-ro', args)

    def test_real_gitleaks_on_synthetic_secret(self):
        if not privacy.shutil.which('gitleaks'):
            self.skipTest('Gitleaks not installed')
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / 'test.env').write_text('STRIPE_API_KEY=sk_live_' + 'aB3dE6fG9hJ2kL5mN8pQ1rS4' + '\n')
            self.assertEqual(privacy.scan_home(home, set()), {home / 'test.env'})

    def test_scan_filters_and_never_uses_home_scanner_configuration(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / 'text').write_text('secret')
            (home / 'binary').write_bytes(b'x\0x')
            (home / 'large').write_bytes(b'x' * 500_000)
            (home / 'link').symlink_to(home / 'text')
            (home / '.ssh').mkdir()
            (home / '.ssh/key').write_text('private')
            def run(args, **kwargs):
                snapshot = Path(args[2])
                self.assertEqual([p.name for p in snapshot.iterdir()], ['text'])
                self.assertNotEqual(kwargs['cwd'], home)
                self.assertEqual(kwargs['env'].get('GITLEAKS_CONFIG'), None)
                Path(args[-1]).write_text(json.dumps([{'File': str(snapshot / 'text')}]))
                return type('Result', (), {'returncode': 0})()
            with patch.object(privacy.shutil, 'which', return_value='/bin/gitleaks'), patch.object(privacy.subprocess, 'run', side_effect=run):
                self.assertEqual(privacy.scan_home(home, {home / '.ssh'}), {home / 'text'})

    def test_missing_scanner_fails_closed(self):
        with patch.object(privacy.shutil, 'which', return_value=None):
            with self.assertRaises(ValueError):
                privacy.scan_home(Path('/unused'), set())
