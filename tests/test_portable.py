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

    def test_copies_defaults_once(self):
        target = cli.install()
        self.assertTrue((target / 'launcher.sh').is_file())
        self.assertTrue((target / 'container.def').is_file())
        self.assertTrue((target / 'bootstrap.sh').is_file())
        self.assertTrue((target / 'config.toml').is_file())
        self.assertTrue((target / 'pi-wrapper/guard.py').is_file())
        self.assertEqual((target / 'config.toml').stat().st_mode & 0o777, 0o600)
        (target / 'config.toml').write_text('gui = "none"\n')
        cli.install()
        self.assertEqual((target / 'config.toml').read_text(), 'gui = "none"\n')

    def test_installed_launcher_does_not_source_shell_config(self):
        target = cli.install()
        text = (target / 'launcher.sh').read_text()
        self.assertNotIn('source "$A4A_CONFIG', text)
        self.assertNotIn('config.sh', text)

    def test_legacy_config_is_migrated_without_executing(self):
        target = self.home / 'apptainer4agents'
        target.mkdir()
        marker = self.home / 'should-not-exist'
        (target / 'config.sh').write_text(
            f'ROOT=no\nGPU=amd\n# comment\nSTATE=$(touch {marker})\nGUI=both\n')
        cli.install()
        migrated = (target / 'config.toml').read_text()
        self.assertIn('root = false', migrated)
        self.assertIn('gpu = "amd"', migrated)
        self.assertIn('gui = "both"', migrated)
        self.assertFalse(marker.exists(), 'config.sh must never be executed')
        self.assertTrue((target / 'config.sh').exists(), 'legacy file is kept')
        settings = config.load(target / 'config.toml')
        self.assertEqual(settings.gpu, 'amd')
        self.assertFalse(settings.root)


class Settings(unittest.TestCase):
    def test_defaults(self):
        settings = config.build({})
        self.assertEqual((settings.root, settings.writable), (True, True))
        self.assertEqual((settings.gpu, settings.gui), ('nvidia', 'auto'))
        self.assertTrue(settings.state_dir.name == 'apptainer4agents')

    def test_rejects_unknown_and_bad_types(self):
        for data in ({'nonsense': 1}, {'gpu': 'bad'}, {'gui': 2}, {'root': 'yes'},
                     {'extra': 'x'}, {'extra': [1]}, {'state': ''}, {'state': 3}):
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

    def test_render_round_trips(self):
        original = config.build({'root': False, 'gpu': 'amd', 'gui': 'both',
                                 'extra': ['--bind', '/data:/data'],
                                 'state': '/tmp/x'})
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.toml'
            path.write_text(config.render(original))
            again = config.load(path)
        self.assertEqual((again.root, again.gpu, again.gui), (False, 'amd', 'both'))
        self.assertEqual(again.extra, ['--bind', '/data:/data'])
        self.assertEqual(again.state, '/tmp/x')

    def test_bash_migration_skips_expressions(self):
        settings, skipped = config.from_bash('ROOT=yes\nSTATE=${XDG_DATA_HOME}/x\nGPU=amd\n')
        self.assertEqual(settings.gpu, 'amd')
        self.assertTrue(settings.root)
        self.assertIn('STATE', skipped)


if __name__ == '__main__':
    unittest.main()
