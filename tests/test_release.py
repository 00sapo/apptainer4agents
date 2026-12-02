"""Release preparation tests: never upload or change the real project version."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release', ROOT / 'scripts/release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleasePreparation(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.project = self.directory / 'pyproject.toml'
        self.original = b'[project]\nname = "apptainer4agents"\nversion = "0.1.1"\n'
        self.project.write_bytes(self.original)
        self.project_patch = patch.object(release, 'PROJECT', self.project)
        self.project_patch.start()
        self.addCleanup(self.project_patch.stop)

    def fake_run(self, *args, env=None):
        if args[1:3] == ('-m', 'build'):
            artifacts = Path(args[-1])
            artifacts.mkdir()
            wheel = artifacts / 'apptainer4agents-0.1.2-py3-none-any.whl'
            with zipfile.ZipFile(wheel, 'w') as archive:
                archive.writestr('apptainer4agents-0.1.2.dist-info/METADATA',
                                 'Metadata-Version: 2.1\nName: apptainer4agents\nVersion: 0.1.2\n')
            (artifacts / 'apptainer4agents-0.1.2.tar.gz').touch()

    def test_build_then_unpack_before_tests(self):
        with patch.object(release, 'run', side_effect=self.fake_run) as run:
            artifacts = release.prepare_release('0.1.2', self.directory)
        calls = [call.args for call in run.call_args_list]
        self.assertEqual(calls[0][:3], (sys.executable, '-m', 'build'))
        self.assertEqual(calls[1], (sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'))
        self.assertEqual(calls[2], ('node', 'tests/test_request.mjs'))
        # Tests must see the new metadata through PYTHONPATH, not an install.
        environment = run.call_args_list[1].kwargs['env']
        site = str(self.directory / 'site')
        self.assertEqual(environment['PYTHONPATH'].split(os.pathsep)[0], site)
        self.assertTrue((self.directory / 'site/apptainer4agents-0.1.2.dist-info/METADATA').is_file())
        self.assertEqual(len(artifacts), 2)
        self.assertIn('version = "0.1.2"', self.project.read_text())

    def test_original_pythonpath_is_preserved(self):
        with patch.dict(os.environ, {'PYTHONPATH': '/existing/path'}):
            environment = release.test_environment(self.directory / 'site')
        self.assertEqual(environment['PYTHONPATH'].split(os.pathsep),
                         [str(self.directory / 'site'), '/existing/path'])

    def test_preparation_failures_restore_exact_original(self):
        for stage in ('build', 'unittest', 'node'):
            with self.subTest(stage=stage), TemporaryDirectory(dir=self.directory) as work:
                def fail(*args, env=None):
                    if stage in args:
                        raise subprocess.CalledProcessError(1, args)
                    self.fake_run(*args)
                with patch.object(release, 'run', side_effect=fail):
                    with self.assertRaises(subprocess.CalledProcessError):
                        release.prepare_release('0.1.2', Path(work))
                self.assertEqual(self.project.read_bytes(), self.original)

    def test_keyboard_interrupt_restores_original(self):
        with patch.object(release, 'run', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                release.prepare_release('0.1.2', self.directory)
        self.assertEqual(self.project.read_bytes(), self.original)

    def test_eof_cancels_without_changing_project(self):
        with patch.object(sys, 'argv', ['release.py', 'patch']), \
                patch.object(release.subprocess, 'run') as command, \
                patch('builtins.input', side_effect=EOFError):
            command.return_value.returncode = 1
            command.side_effect = [subprocess.CompletedProcess([], 0),
                                   subprocess.CompletedProcess([], 1)]
            with self.assertRaisesRegex(SystemExit, 'interactive terminal'):
                release.main()
        self.assertEqual(self.project.read_bytes(), self.original)


if __name__ == '__main__':
    unittest.main()
