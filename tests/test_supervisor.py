import json
from unittest.mock import patch
import sys
import tempfile
import unittest
from pathlib import Path
import test_pi_wrapper


def publish_request(request, directory, **extra):
    """Sign and publish the payload run_child would return for this turn."""
    key = json.loads((request.parent / 'startup-key.json').read_text())['permission']
    payload = {'directory': str(directory), 'reason': 'Run tests',
               'session': str(request.parent.parent.parent / 'sessions/saved.jsonl'), **extra}
    request.write_text(json.dumps({'key': key, **payload}))
    return payload


class SupervisorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_pi_wrapper.GuardTests.setUpClass()
        cls.g = test_pi_wrapper.GuardTests.g
    def test_gpu_devices_only(self):
        with tempfile.TemporaryDirectory() as d:
            dev = Path(d)
            devices = ['nvidia0', 'nvidia12', 'nvidiactl', 'nvidia-modeset',
                       'nvidia-uvm', 'nvidia-uvm-tools', 'nvidia-caps/nvidia-cap1',
                       'dri/card0', 'dri/renderD128', 'kfd']
            for name in devices + ['sda', 'input/event0', 'nvidia-unrelated']:
                path = dev / name
                path.parent.mkdir(exist_ok=True)
                path.symlink_to('/dev/null')  # Character-device fixtures without mknod.
            (dev / 'nvidia99').write_text('not a device')
            args = self.g.gpu_device_args(dev)
            expected = {str(dev / name) for name in devices}
            self.assertEqual(len(args), len(expected) * 3)
            for i in range(0, len(args), 3):
                flag, source, target = args[i:i+3]
                self.assertEqual(flag, '--dev-bind')
                self.assertEqual(source, target)
                self.assertIn(source, expected)
            self.assertEqual(set(args[1::3]), expected)

    def test_no_gpu_devices(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.g.gpu_device_args(Path(d)), [])

    def test_gpu_mounts_follow_private_dev(self):
        mounts = ['--dev-bind', '/dev/nvidia0', '/dev/nvidia0']
        with patch.object(self.g, 'gpu_device_args', return_value=mounts):
            args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
        self.assertIn('--dev', args)
        self.assertGreater(args.index('--dev-bind'), args.index('--dev'))
        self.assertLess(args.index('--dev-bind'), args.index('--'))
        self.assertEqual(args[args.index('--dev-bind'):args.index('--dev-bind')+3], mounts)
        self.assertNotIn(['--dev-bind', '/dev', '/dev'],
                         [args[i:i+3] for i in range(len(args)-2)])

    def test_unsigned_request_does_not_stop_child(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            request = Path(d) / 'request.json'
            code = 'import pathlib,time; pathlib.Path(%r).write_text("{}"); time.sleep(.2)' % str(request)
            self.assertEqual(self.g.run_child([sys.executable, '-c', code], request, 'secret'), (0, None))
            self.assertFalse(request.exists())

    def test_signed_request_is_consumed_and_returned(self):
        with tempfile.TemporaryDirectory() as d:
            request = Path(d) / 'request.json'
            request.write_text(json.dumps({'key': 'secret', 'reason': 'Run tests'}))
            status, payload = self.g.run_child(
                [sys.executable, '-c', 'import time; time.sleep(60)'], request, 'secret')
            self.assertNotEqual(status, 0)
            self.assertEqual(payload, {'reason': 'Run tests'})
            self.assertFalse(request.exists())

    def test_request_published_before_exit_is_applied(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as d:
            request = Path(d) / 'request.json'
            request.write_text(json.dumps({'key': 'secret', 'reason': 'Run tests'}))
            # The child has already exited when the first poll would happen.
            child = MagicMock()
            child.poll.return_value = 0
            child.wait.return_value = 0
            with patch.object(self.g.subprocess, 'Popen', return_value=child), \
                 tempfile.TemporaryFile() as info:
                self.assertEqual(self.g.run_child([sys.executable, '-c', 'pass'], request, 'secret', info),
                                 (0, {'reason': 'Run tests'}))
            self.assertFalse(request.exists())

    def test_host_broker_restored_in_private_run(self):
        with patch.dict(self.g.os.environ, {'A4A_HOST_BROKER': '/tmp/a4a-host-broker'}):
            args = self.g.command('/real/pi', [], Path('/control'), [])
        self.assertIn(['--bind', '/tmp/a4a-host-broker', '/run/a4a-host'],
                      [args[i:i+3] for i in range(len(args)-2)])

    def test_bwrap_resize_info_fd_and_isolation(self):
        from unittest.mock import MagicMock
        args = self.g.command('/real/pi', [], Path('/control'), [])
        child = MagicMock()
        child.poll.return_value = 0
        child.wait.return_value = 0
        with tempfile.TemporaryDirectory() as d, \
             patch.object(self.g.subprocess, 'Popen', return_value=child) as launch:
            self.assertEqual(self.g.run_child(args, Path(d) / 'request', 'secret'), (0, None))
        argv = launch.call_args.args[0]
        self.assertIn('--new-session', argv)
        self.assertIn('--unshare-pid', argv)
        self.assertEqual(argv[1], '--info-fd')
        self.assertEqual(launch.call_args.kwargs['pass_fds'], (int(argv[2]),))

    def test_resize_reaches_detached_session(self):
        import os
        import pty
        import signal
        import subprocess
        import termios
        import time

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ready, seen = root / 'ready', root / 'seen'
            # Model Bubblewrap: publish session-leader PID on info-fd, then
            # fork the app so signalling only the leader would not suffice.
            app = root / 'app.py'
            app.write_text(
                'import json,os,signal,sys,time\n'
                'from pathlib import Path\n'
                'os.setsid()\n'
                'os.write(int(sys.argv[1]), json.dumps({"child-pid":os.getpid()}).encode())\n'
                'if os.fork() == 0:\n'
                f' signal.signal(signal.SIGWINCH, lambda *_: Path({str(seen)!r}).write_text(str(os.get_terminal_size(1))))\n'
                f' Path({str(ready)!r}).write_text(str(os.getpgrp()))\n'
                ' while True: time.sleep(.01)\n'
                'os.wait()\n')
            runner = root / 'runner.py'
            runner.write_text(
                'import importlib.util,sys,tempfile\n'
                'from pathlib import Path\n'
                f'spec=importlib.util.spec_from_file_location("guard", {str(test_pi_wrapper.SPEC.origin)!r})\n'
                'g=importlib.util.module_from_spec(spec); spec.loader.exec_module(g)\n'
                'with tempfile.TemporaryFile() as info:\n'
                f' g.run_child([sys.executable,{str(app)!r},str(info.fileno())],Path({str(root / "request")!r}),"secret",resize_info=info)\n')
            master, slave = pty.openpty()
            termios.tcsetwinsize(slave, (24, 80))
            previous = signal.getsignal(signal.SIGWINCH)
            proc = subprocess.Popen([sys.executable, str(runner)], stdin=slave, stdout=slave, stderr=subprocess.PIPE)
            try:
                def wait_for(predicate):
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        if predicate():
                            return
                        if proc.poll() is not None:
                            self.fail(proc.stderr.read().decode())
                        time.sleep(.02)
                    self.fail('Timed out waiting for detached-session resize')
                wait_for(ready.exists)
                for rows, cols in [(36, 110), (18, 60), (45, 140)]:
                    termios.tcsetwinsize(slave, (rows, cols))
                    wait_for(lambda: seen.exists() and f'columns={cols}, lines={rows}' in seen.read_text())
                (root / 'request').write_text('{"key": "secret"}')
                proc.wait(timeout=5)
                self.assertEqual(signal.getsignal(signal.SIGWINCH), previous)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                if ready.exists():
                    try:
                        os.killpg(int(ready.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.stderr.close()
                os.close(master)
                os.close(slave)

    def test_external_stop(self):
        with tempfile.TemporaryDirectory() as d:
            request = Path(d) / 'request.json'
            code = 'import pathlib,time; pathlib.Path(%r).write_text(\'{"key": "secret", "reason": "stop"}\'); time.sleep(60)' % str(request)
            status, payload = self.g.run_child([sys.executable, '-c', code], request, 'secret')
            self.assertNotEqual(status, 0)
            self.assertEqual(payload, {'reason': 'stop'})

    def test_session_flags_preserved(self):
        args = self.g.command('/real/pi', ['-c', '--model', 'test'], Path('/tmp/control'), [])
        self.assertIn('-c', args)
        self.assertNotIn('--session-dir', args)
        self.assertIn('/tmp/control/agent', args)
        self.assertNotIn('--session', args)

    def test_resume_keeps_model_and_replaces_selector(self):
        self.assertEqual(self.g.resume_options(['-c', '--model', 'test'], '/saved.jsonl'),
                         ['--model', 'test', '--session', '/saved.jsonl'])

    def run_main(self, state, directory, child, env=None):
        """Run main() with a stubbed child runner and no host state."""
        environment = {'HERDR_SOCKET_PATH': '', 'A4A_SECRET_SCAN': 'no',
                       'A4A_PI_REAL': '/real/pi', **(env or {})}
        with patch.object(self.g.shutil, 'which', return_value='/bin/bwrap'), \
             patch.object(self.g, 'run_child', side_effect=child), \
             patch.object(self.g, 'advertise_supervisor'), \
             patch.object(self.g, 'seed_agent', side_effect=lambda source, target: target.mkdir()), \
             patch.dict(self.g.os.environ, environment), \
             patch.object(self.g.Path, 'cwd', return_value=directory), \
             patch.object(sys, 'argv', ['pi', '-c', '--model', 'test']):
            return self.g.main(state)

    def test_host_home_is_the_grant_root_when_supervisor_home_differs(self):
        """Apptainer maps the host home to /home/agent, so HOME is not the root."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            host_home = root / 'host-home'
            supervisor_home = root / 'supervisor-home'  # Stands in for /home/agent.
            target = host_home / 'project'
            project = root / 'project'
            for path in (target, project, supervisor_home, host_home / '.ssh'):
                path.mkdir(parents=True, exist_ok=True)
            calls = []
            def child(args, request, permission_key):
                calls.append(args)
                if len(calls) == 1:
                    return 0, publish_request(request, target, approved=True)
                return 0, None
            self.assertEqual(self.run_main(root / 'state', project, child,
                                           env={'HOME': str(supervisor_home),
                                                'A4A_HOST_HOME': str(host_home)}), 0)
            self.assertEqual(len(calls), 2)
            self.assertNotIn(str(supervisor_home), ' '.join(calls[1]))
            triples = [calls[1][i:i+3] for i in range(len(calls[1])-2)]
            # The host home is what the launch binds, at its own path and the alias.
            self.assertIn(['--ro-bind', str(host_home), '/home/agent'], triples)
            readonly = ['--ro-bind', str(host_home), str(host_home)]
            self.assertIn(readonly, triples)
            grant = ['--bind', str(target), str(target)]
            self.assertIn(grant, triples)
            # A grant only wins because it is applied after the read-only home.
            self.assertGreater(triples.index(grant), triples.index(readonly))
            # Privacy masks still hide sensitive host paths after the grant.
            masks = [i for i, triple in enumerate(triples)
                     if triple[0] == '--tmpfs' and Path(triple[1]).name == '.ssh']
            self.assertTrue(masks)
            self.assertGreater(min(masks), triples.index(grant))
            self.assertIn('granted', next((root / 'state').glob('*/runs/*/notice.txt')).read_text())

    def test_grant_outside_host_home_and_project_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            host_home = root / 'host-home'
            supervisor_home = root / 'supervisor-home'
            project = root / 'project'
            for path in (host_home, supervisor_home, project):
                path.mkdir(parents=True, exist_ok=True)
            # Neither a stranger path nor the supervisor's own HOME may be granted.
            for outside in (root / 'outside', supervisor_home / 'nested'):
                with self.subTest(outside=outside):
                    outside.mkdir(exist_ok=True)
                    calls = []
                    def child(args, request, permission_key):
                        calls.append(args)
                        if len(calls) == 1:
                            return 0, publish_request(request, outside, approved=True)
                        return 0, None
                    state = root / ('state-' + outside.name)
                    self.assertEqual(self.run_main(state, project, child,
                                                   env={'HOME': str(supervisor_home),
                                                        'A4A_HOST_HOME': str(host_home)}), 0)
                    self.assertEqual(len(calls), 2)
                    triples = [calls[1][i:i+3] for i in range(len(calls[1])-2)]
                    self.assertNotIn(['--bind', str(outside), str(outside)], triples)
                    self.assertEqual(list(state.glob('*/runs/*/notice.txt')), [])

    def test_host_home_falls_back_to_home_and_refuses_the_host_root(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            with patch.dict(self.g.os.environ, {'A4A_HOST_HOME': ''}):
                self.assertEqual(self.g.host_home(), Path.home().resolve())
            with patch.dict(self.g.os.environ, {'A4A_HOST_HOME': str(home)}):
                self.assertEqual(self.g.host_home(), home.resolve())
            for value in ('/', str(Path('/tmp') / '..')):
                with self.subTest(value=value), \
                     patch.dict(self.g.os.environ, {'A4A_HOST_HOME': value}):
                    self.assertEqual(Path(value).resolve(), Path('/'))
                    with self.assertRaises(ValueError):
                        self.g.host_home()

    def test_empty_host_home_agrees_across_binds_masks_and_grants(self):
        """An empty value must not become '.', or the privacy masks vanish."""
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / 'home'
            project = home / 'project'
            for path in (project, home / '.ssh', Path(d) / 'outside'):
                path.mkdir(parents=True, exist_ok=True)
            for value in ('', str(home)):
                with self.subTest(value=value), \
                     patch.dict(self.g.os.environ, {'A4A_HOST_HOME': value,
                                                    'A4A_STATE': ''}), \
                     patch.object(self.g.Path, 'cwd', return_value=home):
                    resolved = self.g.host_home()
                    self.assertEqual(resolved, home.resolve() if value else Path.home().resolve())
                    # command() binds the same home that host_home() resolved,
                    # never the relative '.' that an empty value would produce.
                    args = self.g.command('/real/pi', [], Path(d) / 'control', [])
                    triples = [args[i:i+3] for i in range(len(args)-2)]
                    self.assertIn(['--ro-bind', str(resolved), '/home/agent'], triples)
                    self.assertIn(['--ro-bind', str(resolved), str(resolved)], triples)
                    self.assertNotIn('.', args)
            # With a real empty value the home masks must still be produced: the
            # fallback home is used for the masks, the binds and the grant check.
            with patch.dict(self.g.os.environ, {'A4A_HOST_HOME': '', 'HOME': str(home)}), \
                 patch.object(self.g.Path, 'home', return_value=home), \
                 patch.object(self.g.Path, 'cwd', return_value=home):
                self.assertEqual(self.g.host_home(), home.resolve())
                blocked = self.g.privacy.denied_paths(self.g.host_home(), [])
                self.assertIn(home.resolve() / '.ssh', blocked)
                args = self.g.command('/real/pi', [], Path(d) / 'control', [], blocked)
                pairs = [args[i:i+2] for i in range(len(args)-1)]
                self.assertIn(['--tmpfs', '/home/agent/.ssh'], pairs)
                self.assertIn(['--tmpfs', str(home.resolve() / '.ssh')], pairs)
                self.assertEqual(self.g.validate(str(project), [self.g.host_home()]),
                                 project.resolve())

    def test_guard_launches_configured_host_pi(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / 'state'
            directory = Path(d) / 'project'
            directory.mkdir()
            calls = []
            def child(args, request, permission_key):
                calls.append(args)
                return 0, None
            self.assertEqual(self.run_main(state, directory, child,
                                           env={'A4A_PI_REAL': '/host/bin/pi'}), 0)
            self.assertIn(['--', '/host/bin/pi'],
                          [calls[0][i:i+2] for i in range(len(calls[0])-1)])

    def test_missing_host_pi_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit) as exit:
                self.run_main(Path(d) / 'state', Path(d), lambda *_: (0, None),
                              env={'A4A_PI_REAL': ''})
            self.assertIn('host pi path', str(exit.exception))

    def test_write_grant_restart_and_unapproved_rejection(self):
        for published, allowed in [({'approved': True}, True),
                                   ({'approved': False}, False), ({}, False)]:
            with self.subTest(published=published), tempfile.TemporaryDirectory() as d:
                state = Path(d) / 'state'
                directory = Path(d) / 'project'
                directory.mkdir()
                calls, granted = [], []
                def child(args, request, permission_key):
                    calls.append(args)
                    if len(calls) == 1:
                        granted.append(publish_request(request, directory, **published))
                        return 0, granted[-1]
                    return 0, None
                self.assertEqual(self.run_main(state, directory, child), 0)
                self.assertEqual(len(calls), 2)
                self.assertIn(granted[0]['session'], calls[1])
                self.assertIn('test', calls[1])
                triples = [calls[1][i:i+3] for i in range(len(calls[1])-2)]
                self.assertEqual(['--bind', str(directory), str(directory)] in triples, allowed)

    def test_revoke_after_grant_removes_write_access(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / 'state'
            directory = Path(d) / 'project'
            directory.mkdir()
            calls = []
            def child(args, request, permission_key):
                calls.append(args)
                if len(calls) == 1:
                    return 0, publish_request(request, directory, approved=True)
                if len(calls) == 2:
                    # Revocation is not gated on the extension's approval field.
                    return 0, publish_request(request, directory, action='revoke')
                return 0, None
            self.assertEqual(self.run_main(state, directory, child), 0)
            self.assertEqual(len(calls), 3)
            write = ['--bind', str(directory), str(directory)]
            self.assertIn(write, [calls[1][i:i+3] for i in range(len(calls[1])-2)])
            self.assertNotIn(write, [calls[2][i:i+3] for i in range(len(calls[2])-2)])
            self.assertIn(['--ro-bind', str(directory), str(directory)],
                          [calls[2][i:i+3] for i in range(len(calls[2])-2)])
            self.assertIn('revoked', next(state.glob('*/runs/*/notice.txt')).read_text())

    def test_prompt_tmpdir_exists_private_before_child_starts(self):
        import stat
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / 'state'
            directory = Path(d) / 'project'
            directory.mkdir()
            seen = []
            def child(args, request, permission_key):
                tmp = Path(args[args.index('TMPDIR') + 1])
                triples = [args[i:i+3] for i in range(len(args)-2)]
                seen.append((tmp, stat.S_IMODE(tmp.stat().st_mode),
                             ['--bind', str(tmp.parent), str(tmp.parent)] in triples))
                return 0, None
            self.assertEqual(self.run_main(state, directory, child), 0)
            tmp, mode, same_path = seen[0]
            self.assertEqual(tmp.name, 'tmp')
            self.assertEqual(tmp.parent.parent.name, 'runs')
            self.assertIn(str(state), str(tmp))
            self.assertEqual(mode, 0o1777)
            self.assertTrue(same_path)

    def test_host_editor_token_and_bootstrap(self):
        with tempfile.TemporaryDirectory() as d:
            bootstrap_dir = Path(d) / 'host'
            bootstrap_dir.mkdir()
            (bootstrap_dir / 'bootstrap.json').write_text(
                json.dumps({'host': 'host-key', 'editor': 'editor-key'}))
            state = Path(d) / 'state'
            directory = Path(d) / 'project'
            directory.mkdir()
            seen = []
            def child(args, request, permission_key):
                startup = json.loads((request.parent / 'startup-key.json').read_text())
                seen.append((startup, args[args.index('A4A_EDITOR_KEY') + 1]))
                return 0, None
            with patch.dict(self.g.os.environ, {'A4A_HOST_BROKER': str(bootstrap_dir)}):
                self.assertEqual(self.run_main(state, directory, child), 0)
            startup, token = seen[0]
            self.assertEqual(startup['host'], 'host-key')
            self.assertEqual(token, 'editor-key')
            # Pi itself never receives the narrow editor token.
            self.assertNotIn('editor', startup)
            self.assertFalse((bootstrap_dir / 'bootstrap.json').exists())

    def test_editor_token_is_absent_without_host_broker(self):
        args = self.g.command('/real/pi', [], Path('/control'), [])
        self.assertNotIn('A4A_EDITOR_KEY', args)
        args = self.g.command('/real/pi', [], Path('/control'), [], editor_key='token')
        self.assertIn(['--setenv', 'A4A_EDITOR_KEY', 'token'],
                      [args[i:i+3] for i in range(len(args)-2)])

    def test_resize_pauses_while_the_host_editor_owns_the_terminal(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            request = root / 'request.json'
            marker = root / 'editor-active'
            info = tempfile.TemporaryFile()
            info.write(json.dumps({'child-pid': 424242}).encode())
            info.seek(0)
            child = MagicMock()
            child.poll.return_value = 0
            child.wait.return_value = 0
            calls = []
            def run():
                calls.clear()
                with patch.object(self.g.subprocess, 'Popen', return_value=child), \
                     patch.object(self.g.os, 'get_terminal_size', return_value=(80, 24)), \
                     patch.object(self.g.os, 'getpgrp', return_value=1), \
                     patch.object(self.g.os, 'getpgid', return_value=424242), \
                     patch.object(self.g.os, 'killpg',
                                  side_effect=lambda group, sig: calls.append(group)):
                    self.g.run_child([sys.executable, '-c', 'pass'], request, 'secret', info)
                return list(calls)
            try:
                marker.write_text('1')
                self.assertEqual(run(), [])
                marker.unlink()
                self.assertEqual(run(), [424242])
            finally:
                info.close()

    def test_invalid_session_fails_fast(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / 'state'
            directory = Path(d) / 'project'
            directory.mkdir()
            outside = Path(d) / 'outside'
            outside.mkdir()
            calls = []
            def child(args, request, permission_key):
                calls.append(args)
                if len(calls) > 1:
                    return 0, None
                return 0, publish_request(request, directory, approved=True,
                                          session=str(outside / 'saved.jsonl'))
            with self.assertRaises(SystemExit) as exit:
                self.run_main(state, directory, child)
            self.assertIn('cannot safely resume', str(exit.exception))
            self.assertEqual(len(calls), 1)

    def test_invalid_directory_restarts_read_only(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / 'state'
            directory = Path(d) / 'project'
            directory.mkdir()
            calls = []
            def child(args, request, permission_key):
                calls.append(args)
                if len(calls) == 1:
                    return 0, publish_request(request, directory / 'missing', approved=True)
                return 0, None
            self.assertEqual(self.run_main(state, directory, child), 0)
            self.assertEqual(len(calls), 2)
            self.assertEqual(list(state.glob('*/runs/*/notice.txt')), [])
