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
            self.assertEqual(self.g.run_child([sys.executable, '-c', code], request, 'secret'), 0)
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
            self.assertEqual(self.g.run_child(args, Path(d) / 'request'), 0)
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
                f' g.run_child([sys.executable,{str(app)!r},str(info.fileno())],Path({str(root / "request")!r}),resize_info=info)\n')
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
                (root / 'request').write_text('{}')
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

    def test_approval_and_denial_restart_flow(self):
        for answer, allowed in [('yes\n', True), ('no\n', False)]:
            with self.subTest(answer=answer), tempfile.TemporaryDirectory() as d:
                state = Path(d) / 'state'
                directory = Path(d) / 'project'
                directory.mkdir()
                calls = []
                def child(args, request, permission_key=None):
                    calls.append(args)
                    if len(calls) == 1:
                        key = json.loads((request.parent / 'startup-key.json').read_text())['permission']
                        request.write_text(json.dumps({'directory': str(directory), 'key': key,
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
