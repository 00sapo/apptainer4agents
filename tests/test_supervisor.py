import json
import io
from unittest.mock import patch
import sys
import tempfile
import unittest
from pathlib import Path
import test_pi_wrapper

class SupervisorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_pi_wrapper.GuardTests.setUpClass()
        cls.g = test_pi_wrapper.GuardTests.g
    def test_external_stop(self):
        with tempfile.TemporaryDirectory() as d:
            request = Path(d) / 'request.json'
            code = 'import pathlib,time; pathlib.Path(%r).write_text("{}"); time.sleep(60)' % str(request)
            result = self.g.run_child([sys.executable, '-c', code], request)
            self.assertNotEqual(result, 0)

    def test_session_flags_preserved(self):
        args = self.g.command('/real/pi', ['-c', '--model', 'test'], Path('/tmp/control'), [])
        self.assertIn('-c', args)
        self.assertNotIn('--session-dir', args)
        self.assertIn('/tmp/control/agent', args)
        self.assertNotIn('--session', args)

    def test_resume_keeps_model_and_replaces_selector(self):
        self.assertEqual(self.g.resume_options(['-c', '--model', 'test'], '/saved.jsonl'),
                         ['--model', 'test', '--session', '/saved.jsonl'])

    def test_printed_resume_flags(self):
        self.assertEqual(self.g.normalize_options(['--agent-dir', '/run/a4a-pi/agent',
                         '--session-dir', '/run/a4a-pi', '--session', 'id']), ['--session', 'id'])
        with self.assertRaises(ValueError):
            self.g.normalize_options(['--agent-dir', '/home/agent/.pi/agent'])

    def test_approval_and_denial_restart_flow(self):
        for answer, allowed in [('yes\n', True), ('no\n', False)]:
            with self.subTest(answer=answer), tempfile.TemporaryDirectory() as d:
                state = Path(d) / 'state'
                directory = Path(d) / 'project'
                directory.mkdir()
                calls = []
                def child(args, request):
                    calls.append(args)
                    if len(calls) == 1:
                        request.write_text(json.dumps({'directory': str(directory),
                            'reason': 'Run tests', 'approved': allowed, 'session': '/run/a4a-pi/sessions/saved.jsonl'}))
                    return 0
                original_open = open
                class Terminal(io.StringIO):
                    def write(self, text):
                        return len(text)
                def opener(path, *args, **kwargs):
                    if str(path) == '/dev/tty':
                        self.assertIn(args[0], ('r', 'w'), 'TTY must use separate read/write handles')
                        return Terminal(answer)
                    return original_open(path, *args, **kwargs)
                with patch.object(self.g.shutil, 'which', return_value='/bin/bwrap'), \
                     patch.object(self.g, 'run_child', side_effect=child), \
                     patch.object(self.g, 'advertise_supervisor'), \
                     patch.object(self.g, 'seed_agent', side_effect=lambda source, target: target.mkdir()), \
                     patch.dict(self.g.os.environ, {'HERDR_SOCKET_PATH': '', 'A4A_SECRET_SCAN': 'no'}), \
                     patch.object(self.g.Path, 'cwd', return_value=directory), \
                     patch.object(sys, 'argv', ['pi', '-c', '--model', 'test']), \
                     patch('builtins.open', side_effect=opener):
                    self.assertEqual(self.g.main(state), 0)
                self.assertEqual(len(calls), 2)
                self.assertIn('/run/a4a-pi/sessions/saved.jsonl', calls[1])
                self.assertIn('test', calls[1])
                pairs = list(zip(calls[1], calls[1][1:], calls[1][2:]))
                writable = any(a == '--bind' and b == str(directory) for a, b, _ in pairs)
                self.assertEqual(writable, allowed)
