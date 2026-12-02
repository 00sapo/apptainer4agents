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
                self.assertIn(str(home), args)
                self.assertIn('--no-git', args)
                self.assertIn('--max-target-megabytes', args)
                self.assertNotEqual(kwargs['cwd'], home)
                self.assertNotIn('GITLEAKS_CONFIG', kwargs['env'])
                Path(args[-1]).write_text(json.dumps([{'File': str(home / name)} for name in ('text', 'large')]))
                return type('Result', (), {'returncode': 0})()
            with patch.object(privacy.subprocess, 'run', side_effect=run):
                self.assertEqual(privacy.scan_home(home), {home / 'text'})

    def test_scan_error_fails_closed(self):
        with patch.object(privacy.subprocess, 'run', return_value=type('Result', (), {'returncode': 2})()):
            with self.assertRaises(ValueError):
                privacy.scan_home(Path('/unused'))

    def test_real_gitleaks_on_synthetic_secret(self):
        import shutil
        if not shutil.which('gitleaks'):
            self.skipTest('Gitleaks not installed')
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / 'test.env').write_text('STRIPE_API_KEY=sk_live_' + 'aB3dE6fG9hJ2kL5mN8pQ1rS4' + '\n')
            self.assertEqual(privacy.scan_home(home), {home / 'test.env'})
