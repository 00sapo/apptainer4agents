import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

class PortableTests(unittest.TestCase):
    def test_single_file_bootstrap_and_move(self):
        source = Path(__file__).resolve().parents[1] / 'a4a'
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            launcher = root / 'a4a'
            shutil.copy2(source, launcher)
            env = dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'))
            result = subprocess.run([str(launcher), '--help'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            config = root / 'config/apptainer4agents'
            self.assertTrue((config / 'config.sh').is_file())
            self.assertEqual(len(list((config / 'bundles').glob('*/pi-wrapper/guard.py'))), 1)
            state = root / 'state'
            runtime = state / 'runtime/bin'
            runtime.mkdir(parents=True)
            stub = runtime / 'apptainer'
            stub.write_text('#!/bin/sh\ntest -f container.def && test -f pi-wrapper/guard.py\n')
            stub.chmod(0o755)
            result = subprocess.run([str(launcher), '--state', str(state), 'build'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            (config / 'config.sh').write_text('# user settings\n')
            launcher.rename(root / 'moved')
            result = subprocess.run([str(root / 'moved'), '--help'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((config / 'config.sh').read_text(), '# user settings\n')
