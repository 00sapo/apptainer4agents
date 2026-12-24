"""Asset installation and config.toml handling: no runtime, no downloads."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from a4a import cli, config  # noqa: E402
from a4a.errors import Failure  # noqa: E402


class Assets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.saved = os.environ.get('XDG_CONFIG_HOME')
        os.environ['XDG_CONFIG_HOME'] = str(self.home)
        self.addCleanup(self.restore)

    def restore(self):
        if self.saved is None:
            os.environ.pop('XDG_CONFIG_HOME', None)
        else:
            os.environ['XDG_CONFIG_HOME'] = self.saved

    def test_only_settings_are_persistent(self):
        target = cli.install()
        self.assertEqual([p.name for p in target.iterdir()], ['config.toml'])
        self.assertEqual((target / 'config.toml').stat().st_mode & 0o777, 0o600)
        (target / 'config.toml').write_text('gui = "none"\n')
        cli.install()
        self.assertEqual((target / 'config.toml').read_text(), 'gui = "none"\n')

    def test_legacy_config_is_ignored(self):
        target = self.home / 'apptainer4agents'
        target.mkdir()
        (target / 'config.sh').write_text('ROOT=no\n')
        cli.install()
        self.assertTrue(config.load(target / 'config.toml').root)


class Settings(unittest.TestCase):
    def test_defaults(self):
        settings = config.build({})
        self.assertEqual((settings.root, settings.writable), (True, True))
        self.assertEqual((settings.gpu, settings.gui), ('nvidia', 'auto'))
        self.assertTrue(settings.state_dir.name == 'apptainer4agents')

    def test_rejects_unknown_and_bad_types(self):
        for data in ({'nonsense': 1}, {'gpu': 'bad'}, {'gui': 2}, {'root': 'yes'},
                     {'extra': 'x'}, {'extra': [1]}, {'state': ''}, {'state': 3},
                     {'secret_scan_depth': 0}, {'secret_scan_depth': True},
                     {'secret_scan_depth': '12'}, {'billion_context': 'yes'}):
            with self.assertRaises(Failure, msg=data):
                config.build(data)

    def test_rejects_multiline_extra(self):
        with self.assertRaises(Failure):
            config.build({'extra': ['--bind\n/etc:/etc']})

    def test_missing_file_gives_defaults(self):
        settings = config.load(Path(tempfile.gettempdir()) / 'no such a4a file.toml')
        self.assertEqual(settings.gui, 'auto')

    def test_bad_toml_reports_path(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.toml'
            path.write_text('gpu = \n')
            with self.assertRaises(Failure) as caught:
                config.load(path)
            self.assertIn('config.toml', str(caught.exception))

    def test_shipped_config_parses_to_defaults(self):
        shipped = config.load(ROOT / 'src/a4a/assets/config.toml')
        defaults = config.Settings()
        for name in ('root', 'writable', 'gpu', 'gui', 'extra',
                     'denied_home_paths', 'secret_scan', 'secret_scan_depth',
                     'billion_context'):
            self.assertEqual(getattr(shipped, name), getattr(defaults, name), name)
        self.assertEqual(shipped.state_dir, defaults.state_dir)


if __name__ == '__main__':
    unittest.main()
