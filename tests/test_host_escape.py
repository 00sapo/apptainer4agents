"""Real host broker tests, without Apptainer or real credentials."""
import importlib.util
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

WRAPPER = Path(__file__).resolve().parents[1] / 'src/a4a/assets/pi-wrapper'
sys.path.insert(0, str(WRAPPER))
spec = importlib.util.spec_from_file_location('host_escape', WRAPPER / 'host.py')
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


class HostEscape(unittest.TestCase):
    def setUp(self):
        self.key = 'test-key'
        self.broker = host.Broker(self.key)
        patcher = patch.object(host.privacy, 'redact_output', side_effect=lambda out, err: (out, err))
        patcher.start()
        self.addCleanup(patcher.stop)

    def request(self, **overrides):
        data = dict(action='run', command='printf', args=['%s', '$(not a shell); hello'],
                    reason='Test host command', key=self.key)
        data.update(overrides)
        return self.broker.handle(data)

    def prepare(self, **overrides):
        return self.request(action='prepare', **{'timeout_seconds': 60, **overrides})

    def run_prepared(self, prepared, scope=None):
        return self.broker.handle(dict(action='run', key=self.key,
                                      token=prepared['token'], approval=scope))

    def test_once_is_not_reusable_and_token_is_consumed(self):
        prepared = self.prepare()
        self.assertFalse(prepared['approved'])
        result = self.run_prepared(prepared, 'once')
        self.assertEqual(result['stdout'], '$(not a shell); hello')
        with self.assertRaises(ValueError):
            self.run_prepared(prepared, 'once')
        self.assertFalse(self.prepare()['approved'])

    def test_persisted_exact_and_broad_grants_validate_identity(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            executable = Path(d) / 'helper'
            executable.write_text('#!/bin/sh\\necho helper\\n')
            executable.chmod(0o755)
            store = Path(d) / 'project/host-grants.json'
            with patch.object(host.shutil, 'which', return_value=str(executable)):
                broker = host.Broker(self.key, store=store)
                prepared = broker.prepare({'command': 'helper', 'args': ['one'], 'directory': d, 'timeout_seconds': 60})
                with patch.object(host.subprocess, 'run', return_value=host.subprocess.CompletedProcess([], 0, b'', b'')):
                    broker.handle({'action': 'run', 'key': self.key, 'token': prepared['token'], 'approval': 'exact'})
                    prepared = broker.prepare({'command': 'helper', 'args': ['two'], 'directory': d, 'timeout_seconds': 60})
                    broker.handle({'action': 'run', 'key': self.key, 'token': prepared['token'], 'approval': 'all'})
                saved_exact, saved_broad = broker.exact.copy(), broker.broad.copy()
                loaded = host.Broker(self.key, store=store)
                self.assertEqual(loaded.exact, saved_exact)
                self.assertEqual(loaded.broad, saved_broad)
                self.assertTrue(loaded.prepare({'command': 'helper', 'args': ['one'], 'directory': d, 'timeout_seconds': 60})['approved'])
                self.assertTrue(loaded.prepare({'command': 'helper', 'args': ['different'], 'directory': d, 'timeout_seconds': 60})['approved'])
                changed_identity = ('changed',) + host.Broker.identity(str(executable))[1:]
                store.write_text(json.dumps({'exact': [{'identity': list(changed_identity), 'args': ['one'],
                                                        'directory': d, 'timeout_seconds': 60}],
                                             'broad': [{'identity': ['missing-executable']},
                                                       {'identity': list(changed_identity)}]}))
                dropped = host.Broker(self.key, store=store)
                self.assertFalse(dropped.exact)
                self.assertFalse(dropped.broad)
            empty = host.Broker(self.key)
            self.assertFalse(empty.store)
            self.assertFalse(empty.exact)
            self.assertFalse(empty.broad)

    def test_exact_grants_bind_args_directory_timeout_and_executable(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            prepared = self.prepare(directory=d)
            self.run_prepared(prepared, 'exact')
            self.assertTrue(self.prepare(directory=d)['approved'])
            self.assertTrue(self.prepare(directory=d + '/.')['approved'])
            self.assertFalse(self.prepare(directory=d, args=['different'])['approved'])
            self.assertFalse(self.prepare(directory=d, timeout_seconds=1)['approved'])
            self.assertFalse(self.prepare()['approved'])
            with patch.object(host.shutil, 'which', return_value='/bin/ls'):
                self.assertFalse(self.prepare(directory=d)['approved'])
        self.assertFalse(host.Broker(self.key).exact)

    def test_all_arguments_is_explicit_and_legacy_approval_is_rejected(self):
        with self.assertRaises(ValueError):
            self.request(approved=True)
        self.run_prepared(self.prepare(), 'all')
        prepared = self.prepare(args=['different'])
        self.assertTrue(prepared['approved'])
        self.assertEqual(self.run_prepared(prepared)['stdout'], 'different')
        self.assertFalse(host.Broker(self.key).broad)

    def test_fail_closed_and_run_cannot_replace_prepared_arguments(self):
        for approval in (None, True, 'invalid'):
            with self.assertRaises(ValueError):
                self.run_prepared(self.prepare(), approval)
        prepared = self.prepare()
        result = self.broker.handle(dict(action='run', key=self.key,
                                        token=prepared['token'], approval='once',
                                        command='sh', args=['-c', 'false']))
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(result['stdout'], '$(not a shell); hello')

    def test_changed_executable_invalidates_prepared_request_and_grants(self):
        from unittest.mock import patch
        for scope in ('exact', 'all'):
            with self.subTest(scope=scope), tempfile.TemporaryDirectory() as d:
                executable = Path(d) / 'helper'
                executable.write_text('#!/bin/sh\necho original\n')
                executable.chmod(0o755)
                with patch.object(host.shutil, 'which', return_value=str(executable)):
                    self.run_prepared(self.prepare(), scope)
                    prepared = self.prepare()
                    self.assertTrue(prepared['approved'])
                    executable.write_text('#!/bin/sh\necho replaced executable\n')
                    with self.assertRaises(ValueError):
                        self.run_prepared(prepared)
                    self.assertFalse(self.prepare()['approved'])

    def test_symlink_location_and_argv_zero_are_preserved(self):
        import venv
        with tempfile.TemporaryDirectory() as d:
            env = Path(d).resolve() / '.venv'
            venv.EnvBuilder(with_pip=False, symlinks=True).create(env)
            executable = env / 'bin/python'
            args = ['-c', 'import sys; print(sys.prefix)']
            prepared = self.prepare(command='.venv/bin/python', directory=d, args=args)
            self.assertEqual(prepared['invocation']['executable'], str(executable))
            self.assertEqual(self.run_prepared(prepared, 'exact')['stdout'].strip(), str(env))
            self.assertTrue(self.prepare(command=str(executable), directory=d, args=args)['approved'])

    def test_relative_paths_and_bare_name_path_precedence(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            project = root / 'project'
            tools = root / 'tool dir'
            project.mkdir()
            tools.mkdir()
            for path, output in ((project / 'helper', 'local'), (tools / 'helper', 'PATH')):
                path.write_text(f'#!/bin/sh\nprintf %s {output}\n')
                path.chmod(0o755)
            for search, command, expected in (
                ([str(tools)], 'helper', 'PATH'),
                ([str(root)], 'helper', 'local'),
                ([str(tools)], './helper', 'local'),
                ([str(root)], '../tool dir/helper', 'PATH'),
            ):
                with self.subTest(command=command, search=search):
                    with patch.object(host.os, 'get_exec_path', return_value=search):
                        prepared = self.prepare(command=command, directory=str(project), args=[])
                    self.assertFalse(prepared['approved'])
                    self.assertEqual(self.run_prepared(prepared, 'once')['stdout'], expected)

    def test_prepare_returns_only_token_invocation_and_approval(self):
        prepared = self.prepare(command='printf', args=['ls'])
        self.assertEqual(sorted(prepared), ['approved', 'invocation', 'token'])

    def test_key_required(self):
        for key in (None, '', 'wrong'):
            with self.assertRaises(ValueError):
                self.broker.handle({'action': 'status', 'key': key})

    def test_invalid_commands_fail_before_approval(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'not-executable').touch()
            for name in ('', '\0', './missing', './not-executable', './', 'sh -c', 'echo;id'):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    self.prepare(command=name, directory=d)
            self.assertFalse(self.broker.pending)

    def test_timeout_is_required_without_upper_bound(self):
        self.assertRaises(ValueError, self.request, action='prepare', timeout_seconds=None)
        self.assertEqual(self.prepare(timeout_seconds=86400)['invocation']['timeout_seconds'], 86400)

    def test_streams_exit_and_timeout(self):
        from unittest.mock import patch
        with patch.object(host.subprocess, 'run', return_value=host.subprocess.CompletedProcess([], 3, b'out', b'err')) as run, \
                patch.object(host.privacy, 'redact_output', side_effect=lambda out, err: (out, err)) as redact:
            result = self.run_prepared(self.prepare(), 'once')
            self.assertEqual(result, {'stdout': 'out', 'stderr': 'err', 'exit_code': 3})
            self.assertEqual(run.call_args.kwargs['timeout'], 60)
            redact.assert_called_once_with(b'out', b'err')
        with patch.object(host.subprocess, 'run', side_effect=host.subprocess.TimeoutExpired('printf', 1)):
            self.assertIn('timed out', self.run_prepared(self.prepare(timeout_seconds=1), 'once')['error'])

    def test_host_output_scan_redacts_secrets_and_fails_closed(self):
        from unittest.mock import patch
        secret = 'sk_live_' + 'aB3dE6fG9hJ2kL5mN8pQ1rS4'
        with patch.object(host.privacy, 'redact_output', return_value=(b'[REDACTED]', b'')):
            result = self.run_prepared(self.prepare(), 'once')
        self.assertEqual(result['stdout'], '[REDACTED]')
        with patch.object(host.privacy, 'redact_output', side_effect=ValueError('scan failed')):
            with self.assertRaises(ValueError):
                self.run_prepared(self.prepare(), 'once')
        with patch.dict(host.os.environ, {'A4A_SECRET_SCAN': 'no'}), \
                patch.object(host.privacy, 'redact_output') as redact:
            result = self.run_prepared(self.prepare(command='printf', args=['%s', secret]), 'once')
            redact.assert_not_called()
        self.assertEqual(result['stdout'], secret)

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
                    peer.sendall(json.dumps({'action': 'prepare', 'key': self.key,
                                             'command': 'printf', 'args': [],
                                             'timeout_seconds': 60}).encode() + b'\n')
                    result = json.loads(peer.makefile('rb').readline())
                    self.assertFalse(result['approved'])
                    self.assertTrue(Path(result['invocation']['executable']).is_absolute())
            finally:
                server.shutdown()
                server.server_close()
