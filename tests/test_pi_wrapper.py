import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('guard', Path(__file__).resolve().parents[1] / 'src/a4a/assets/pi-wrapper/guard.py')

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
        for flag in ['--unshare-pid', '--unshare-user', '--cap-drop', '--new-session']:
            self.assertIn(flag, args)
        self.assertNotIn('/workspace', args)
        self.assertNotIn('--session-dir', args)

    def test_root_writable_home_readonly(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [Path('/home/agent/project')])
        self.assertIn('--bind', args[:args.index('--proc')])
        self.assertIn('/', args[args.index('--bind') + 1:args.index('--proc')])
        self.assertNotIn('--ro-bind', ' '.join(args[:args.index('--proc')]))
        self.assertIn('--ro-bind', args)

    def test_private_state_mounts_after_readonly_home(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
        home = next(i for i in range(len(args)) if args[i] == '--ro-bind' and args[i + 1] != '/dev/null')
        state = max(i for i in range(len(args)) if args[i] == '--bind' and args[i + 1] == '/tmp/control')
        self.assertGreater(state, home)

    def test_private_agent_state(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'host-agent'
            source.mkdir()
            (source / 'settings.json').write_text('{}')
            (source / 'trust.json.lock').mkdir()
            (source / 'npm').mkdir()
            target = root / 'private-agent'
            self.g.seed_agent(source, target)
            self.assertEqual((target / 'settings.json').read_text(), '{}')
            self.assertFalse((target / 'trust.json.lock').exists())
            self.assertTrue((target / 'npm').is_symlink())
            (target / 'settings.json').write_text('private')
            self.assertEqual((source / 'settings.json').read_text(), '{}')
            self.g.seed_agent(source, target)
            self.assertEqual((target / 'settings.json').read_text(), 'private')
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
        self.assertIn('PI_CODING_AGENT_DIR', args)
        self.assertIn('/tmp/control/agent', args)

    def test_grant_is_explicit(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [Path('/home/agent/project')])
        i = args.index('/home/agent/project')
        self.assertEqual(args[i-1:i+2], ['--bind', '/home/agent/project', '/home/agent/project'])

    def test_revoke_parent_and_child_grants(self):
        grants = [Path('/home/agent'), Path('/home/agent/project'), Path('/workspace')]
        kept = self.g.revoke(grants, Path('/home/agent/project'))
        self.assertEqual(kept, [Path('/workspace')])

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
