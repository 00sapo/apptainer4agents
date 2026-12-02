"""Real host broker tests, without Apptainer or real credentials."""
import importlib.util
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest

WRAPPER = Path(__file__).resolve().parents[1] / 'src/a4a/assets/pi-wrapper'
sys.path.insert(0, str(WRAPPER))
spec = importlib.util.spec_from_file_location('host_escape', WRAPPER / 'host.py')
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


class HostEscape(unittest.TestCase):
    def setUp(self):
        self.key = 'test-key'
        self.broker = host.Broker(self.key)

    def request(self, **overrides):
        data = dict(action='run', command='printf', args=['%s', '$(not a shell); hello'],
                    reason='Test host command', key=self.key)
        data.update(overrides)
        return self.broker.handle(data)

    def test_denial_then_approval_any_arguments_and_new_run(self):
        with self.assertRaises(ValueError):
            self.request()
        result = self.request(approved=True)
        self.assertEqual(result['stdout'], '$(not a shell); hello')
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(self.request(args=['different'])['stdout'], 'different')
        self.assertFalse(host.Broker(self.key).allowed)

    def test_key_required(self):
        for key in (None, '', 'wrong'):
            with self.assertRaises(ValueError):
                self.broker.handle({'action': 'status', 'key': key})

    def test_bare_name_only(self):
        for name in ['/bin/sh', '../sh', 'sh -c', 'echo;id']:
            with self.assertRaises(ValueError):
                self.request(command=name, approved=True)

    def test_streams_exit_and_timeout(self):
        from unittest.mock import patch
        with patch.object(host.subprocess, 'run', return_value=host.subprocess.CompletedProcess([], 3, b'out', b'err')) as run:
            result = self.request(approved=True)
            self.assertEqual(result, {'stdout': 'out', 'stderr': 'err', 'exit_code': 3})
            self.assertEqual(run.call_args.kwargs['timeout'], 60)
        with patch.object(host.subprocess, 'run', side_effect=host.subprocess.TimeoutExpired('printf', 1)):
            self.assertIn('timed out', self.request(timeout_seconds=1)['error'])

    def test_real_host_wrapper_bootstrap_and_cleanup(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            runtime = Path(d) / 'apptainer'
            runtime.write_text('#!/usr/bin/env python3\nimport sys,json\nprint(json.dumps(sys.argv[1:]))\n')
            runtime.chmod(0o755)
            result = subprocess.run([sys.executable, str(WRAPPER / 'host.py'),
                                     str(runtime), 'exec', 'image', 'pi'],
                                    capture_output=True, text=True, check=True)
            args = json.loads(result.stdout)
            self.assertEqual(args[0], 'exec')
            self.assertEqual(args[-2:], ['image', 'pi'])
            mount = args[args.index('--bind') + 1]
            self.assertTrue(mount.endswith(':/tmp/a4a-host-broker'))
            self.assertFalse(Path(mount.split(':')[0]).exists())

    def test_socket_request(self):
        with tempfile.TemporaryDirectory() as d:
            server = host.serve(Path(d) / 'broker.sock', self.broker)
            try:
                with socket.socket(socket.AF_UNIX) as peer:
                    peer.connect(d + '/broker.sock')
                    peer.sendall(json.dumps({'action': 'status', 'key': self.key}).encode() + b'\n')
                    result = json.loads(peer.makefile('rb').readline())
                    self.assertEqual(result['allowed'], [])
            finally:
                server.shutdown()
                server.server_close()
