import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

CLI = Path(__file__).resolve().parents[1] / 'src/a4a/cli.py'


class Assets(unittest.TestCase):
    def test_copies_defaults_once(self):
        spec = importlib.util.spec_from_file_location('cli', CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {'XDG_CONFIG_HOME': d}):
            launcher = cli.assets()
            config = Path(d) / 'apptainer4agents'
            self.assertTrue(launcher.is_file())
            self.assertTrue((config / 'config.sh').is_file())
            self.assertTrue((config / 'pi-wrapper/guard.py').is_file())
            (config / 'config.sh').write_text('# mine\n')
            cli.assets()
            self.assertEqual((config / 'config.sh').read_text(), '# mine\n')
