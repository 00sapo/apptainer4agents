import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('guard', Path(__file__).resolve().parents[1] / 'pi-wrapper/guard.py')

class GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(cls.g)

    def test_validate_directory(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'project').mkdir()
            self.assertEqual(self.g.validate(str(root / 'project'), [root]), root / 'project')
            with self.assertRaises(ValueError):
                self.g.validate('/', [root])
            (root / 'escape').symlink_to('/etc')
            with self.assertRaises(ValueError):
                self.g.validate(str(root / 'escape'), [root])

    def test_sandbox_readonly_and_private_namespaces(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
        self.assertIn('--ro-bind', args)
        self.assertEqual(args[args.index('--ro-bind')+1:args.index('--ro-bind')+3], ['/', '/'])
        for flag in ['--unshare-pid', '--unshare-user', '--cap-drop', '--new-session']:
            self.assertIn(flag, args)
        self.assertNotIn('/workspace', args)
        self.assertIn('--session', args)

    def test_grant_is_explicit(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [Path('/home/agent/project')])
        i = args.index('/home/agent/project')
        self.assertEqual(args[i-1:i+2], ['--bind', '/home/agent/project', '/home/agent/project'])

    def test_reason_required(self):
        for reason in [None, '', '  \n', 42]:
            with self.assertRaises(ValueError):
                self.g.reason_from({'reason': reason})
        with self.assertRaises(ValueError):
            self.g.reason_from({})
        self.assertEqual(self.g.reason_from({'reason': '  Run tests  '}), 'Run tests')

    def test_approval_default_deny(self):
        self.assertFalse(self.g.approved(''))
        self.assertFalse(self.g.approved('no'))
        self.assertTrue(self.g.approved('yes'))
