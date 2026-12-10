"""Host editor tests: freeze, allowance, path confinement, terminal handoff."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

WRAPPER = Path(__file__).resolve().parents[1] / 'src/a4a/assets/pi-wrapper'
sys.path.insert(0, str(WRAPPER))


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, WRAPPER / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


host = load('host_editor_broker', 'host.py')
bridge = load('host_editor_bridge', 'host_editor.py')


def make_state(base):
    """A state root with one run scratch directory shaped like guard.py's."""
    scratch = Path(base) / 'hash' / 'runs' / 'run-abc' / 'tmp' / 'pi-editor-xyz'
    scratch.mkdir(parents=True)
    prompt = scratch / 'prompt.md'
    prompt.write_text('original prompt\n')
    return Path(os.path.realpath(base)), prompt


# Run by the pty session leader: fork the wrapper as a background job, then watch it.
PTY_RESTORE = r'''
import importlib.util, os, signal, subprocess, sys, time
spec = importlib.util.spec_from_file_location('h', sys.argv[1])
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)

def wrapper():
    deadline = time.monotonic() + 10
    control = os.open('/dev/tty', os.O_RDWR)
    while os.tcgetpgrp(control) != os.getpgrp():
        if time.monotonic() > deadline:
            print('NEVER FOREGROUND', flush=True)
            return
        time.sleep(0.01)
    os.close(control)
    tty, groups = h.terminal_handoff()
    editor = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(0.2)'],
                              process_group=0)
    h.foreground(tty, editor.pid)
    editor.wait()
    h.restore_terminal(tty, groups)
    print('RESTORED', flush=True)

pid = os.fork()
if pid == 0:
    os.setpgid(0, 0)
    wrapper()
    os._exit(0)
control = os.open('/dev/tty', os.O_RDWR)
os.tcsetpgrp(control, pid)
os.close(control)
signal.signal(signal.SIGTTOU, signal.SIG_IGN)   # our own report is not under test
deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    done, status = os.waitpid(pid, os.WNOHANG | os.WUNTRACED)
    if done:
        break
    time.sleep(0.01)
else:
    print('TIMEOUT', flush=True)
    os.kill(pid, signal.SIGKILL)
    raise SystemExit(1)
print('STOPPED' if os.WIFSTOPPED(status) else 'EXITED %d' % os.WEXITSTATUS(status), flush=True)
'''


def make_editor(directory, body='', name='editor'):
    path = Path(directory) / name
    path.write_text('#!/usr/bin/env python3\nimport os, sys\n' + body)
    path.chmod(0o755)
    return path


class CaptureTests(unittest.TestCase):
    def test_visual_is_preferred_and_argv_is_frozen(self):
        environment = {'VISUAL': 'code --wait', 'EDITOR': 'other -x'}
        with tempfile.TemporaryDirectory() as d:
            editor = make_editor(d)
            with patch.object(host.shutil, 'which', side_effect=lambda name: str(editor)):
                record = host.HostEditor(None, environment)
            environment.update(VISUAL='replaced --nowait', EDITOR='evil')
            record.grant()
            self.assertEqual(record.executable, str(editor))
            self.assertEqual(record.args, ('--wait',))
            self.assertEqual(f'{record.executable} {" ".join(record.args)}',
                             f'{editor} --wait')

    def test_editor_used_when_visual_is_unset(self):
        with tempfile.TemporaryDirectory() as d:
            editor = make_editor(d)
            with patch.object(host.shutil, 'which', return_value=str(editor)):
                record = host.HostEditor(None, {'EDITOR': str(editor)})
            self.assertEqual(record.executable, str(editor))
            self.assertEqual(record.args, ())

    def test_no_editor_and_unresolvable_editor(self):
        self.assertIsNone(host.HostEditor(None, {}).executable)
        self.assertEqual(host.HostEditor(None, {}).problem, '')
        with patch.object(host.shutil, 'which', return_value=None):
            record = host.HostEditor(None, {'VISUAL': 'missing-editor', 'EDITOR': 'nano'})
        self.assertIsNone(record.executable)
        self.assertIn('VISUAL', record.problem)

    def test_explicit_empty_environment_is_not_the_host_environment(self):
        """An explicit mapping is the whole environment; only None reads the host's."""
        with patch.dict(os.environ, {'VISUAL': 'nvim', 'EDITOR': 'nano'}), \
             patch.object(host.shutil, 'which', return_value=sys.executable):
            empty = host.HostEditor(None, {})
            self.assertIsNone(empty.executable)
            self.assertFalse(empty.granted)
            fallback = host.HostEditor(None, None)
        self.assertEqual(fallback.executable, str(Path(sys.executable).absolute()))
        self.assertTrue(fallback.granted)


class AllowanceTests(unittest.TestCase):
    """A configured host editor is allowed at startup; a4a asks no question."""

    def editor(self, directory):
        script = make_editor(directory, 'open(os.environ["MARK"], "w").write("ran")\n')
        with patch.object(host.shutil, 'which', return_value=str(script)):
            return host.HostEditor(None, {'EDITOR': str(script)})

    def test_configured_editor_is_allowed_without_a_question(self):
        with tempfile.TemporaryDirectory() as d:
            record = self.editor(d)
            self.assertTrue(record.granted)
            self.assertTrue(record.pinned())
            # No startup question is left to answer, so nothing can block.
            self.assertFalse(hasattr(record, 'approve'))
            self.assertFalse(record.problem)

    def test_editor_runs_in_a_noninteractive_process(self):
        with tempfile.TemporaryDirectory() as d:
            record = self.editor(d)
            state, prompt = make_state(Path(d) / 'state')
            record.state = state
            with patch.dict(os.environ, {'MARK': str(Path(d) / 'ran')}):
                result = record.edit(str(prompt))
            self.assertEqual(result['exit_code'], 0)
            self.assertEqual((Path(d) / 'ran').read_text(), 'ran')

    def test_each_run_allows_only_its_own_editor(self):
        with tempfile.TemporaryDirectory() as d:
            record = self.editor(d)
            self.assertTrue(record.granted)
            unconfigured = host.HostEditor(None, {'PATH': os.environ['PATH']})
            self.assertIsNone(unconfigured.executable)
            self.assertFalse(unconfigured.granted)
            with self.assertRaises(ValueError) as error:
                unconfigured.edit('/tmp/prompt.md')
            self.assertIn('No host editor is configured', str(error.exception))


class EditTests(unittest.TestCase):
    def approved(self, base, body='', args=()):
        editor = make_editor(base, body)
        state, prompt = make_state(Path(base) / 'state')
        record = host.HostEditor(state, {})
        record.executable, record.args = str(editor), tuple(args)
        record.grant()
        return record, prompt

    def test_exact_argv_with_path_last_and_no_shell(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'argv.json'
            record, prompt = self.approved(
                d, f'import json; json.dump(sys.argv[1:], open({str(out)!r}, "w"))\n',
                args=('--wait', '-c', '$(id); rm -rf /', 'a b'))
            result = record.edit(str(prompt))
            self.assertEqual(result['exit_code'], 0)
            self.assertFalse(result['changed'])
            self.assertEqual(json.loads(out.read_text()),
                             ['--wait', '-c', '$(id); rm -rf /', 'a b', str(prompt)])

    def test_edit_reports_changes_and_leaves_others_alone(self):
        with tempfile.TemporaryDirectory() as d:
            record, prompt = self.approved(
                d, 'p = sys.argv[-1]\nopen(p, "a").write("edited\\n")\n')
            result = record.edit(str(prompt))
            self.assertTrue(result['changed'])
            self.assertEqual(prompt.read_text(), 'original prompt\nedited\n')

    def test_marker_bounds_the_terminal_handoff(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / 'state/hash/runs/run-abc/editor-active'
            body = (f'from pathlib import Path\n'
                    f'open({str(Path(d) / "seen")!r}, "w").write(str(Path({str(marker)!r}).exists()))\n')
            record, prompt = self.approved(d, body)
            record.edit(str(prompt))
            self.assertEqual((Path(d) / 'seen').read_text(), 'True')
            self.assertFalse(marker.exists())

    def test_editor_key_is_separate_from_the_request_key(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'ran'
            record, prompt = self.approved(
                d, f'open({str(out)!r}, "w").write("ran")\n')
            broker = host.Broker('request-key', record, 'editor-key')
            for key in (None, '', 'request-key', 'editor-key-wrong'):
                with self.subTest(key=key):
                    with self.assertRaises(ValueError):
                        broker.handle({'action': 'edit', 'key': key, 'path': str(prompt)})
            self.assertFalse(out.exists())
            for extra in ({'command': 'sh'}, {'args': []}, {'directory': str(d)}):
                with self.subTest(extra=extra):
                    with self.assertRaises(ValueError):
                        broker.handle({'action': 'edit', 'key': 'editor-key',
                                       'path': str(prompt), **extra})
            # The editor token grants nothing on the command channel.
            with self.assertRaises(ValueError):
                broker.handle({'action': 'prepare', 'key': 'editor-key', 'command': 'sh'})
            self.assertEqual(broker.handle({'action': 'edit', 'key': 'editor-key',
                                            'path': str(prompt)})['exit_code'], 0)
            self.assertEqual(out.read_text(), 'ran')

    def test_broker_without_editor_refuses(self):
        broker = host.Broker('request-key', None, 'editor-key')
        with self.assertRaises(ValueError):
            broker.handle({'action': 'edit', 'key': 'editor-key', 'path': '/tmp/prompt.md'})

    def test_changed_executable_invalidates_the_grant(self):
        with tempfile.TemporaryDirectory() as d:
            record, prompt = self.approved(d, 'pass\n')
            self.assertTrue(record.granted)
            Path(record.executable).write_text('#!/bin/sh\nexit 0\n')
            with self.assertRaises(ValueError) as error:
                record.edit(str(prompt))
            self.assertIn('changed since it was captured', str(error.exception))
            self.assertFalse(record.granted)

    def test_one_edit_at_a_time(self):
        with tempfile.TemporaryDirectory() as d:
            record, prompt = self.approved(d, 'pass\n')
            record.busy.acquire()
            try:
                with self.assertRaises(ValueError) as error:
                    record.edit(str(prompt))
                self.assertIn('already open', str(error.exception))
            finally:
                record.busy.release()

    def test_prompt_path_confinement(self):
        with tempfile.TemporaryDirectory() as d:
            record, prompt = self.approved(d, 'pass\n')
            scratch = prompt.parent
            (scratch / 'other.md').write_text('x')
            (scratch / 'named').mkdir()
            link = scratch / 'link.md'
            link.symlink_to(prompt)
            big = scratch / 'prompt.md.big'
            big.write_text('x' * (host.PROMPT_LIMIT + 1))
            rejected = [
                'prompt.md', '../prompt.md', str(prompt) + '\0',
                str(scratch / '..' / 'prompt.md'),
                '/etc/passwd',
                str(Path(d) / 'outside/prompt.md'),
                str(scratch / 'other.md'),
                str(scratch / 'named'),
                str(link),
                str(scratch / 'missing.md'),
            ]
            for value in rejected:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    record.prompt_path(value)
            self.assertEqual(record.prompt_path(str(prompt)), prompt)

    def test_oversized_prompt_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            record, prompt = self.approved(d, 'pass\n')
            prompt.write_bytes(b'x' * (host.PROMPT_LIMIT + 1))
            with self.assertRaises(ValueError) as error:
                record.edit(str(prompt))
            self.assertIn('larger than 1 MiB', str(error.exception))

    def test_unknown_state_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            record, prompt = self.approved(d, 'pass\n')
            record.state = None
            with self.assertRaises(ValueError):
                record.edit(str(prompt))


class TerminalTests(unittest.TestCase):
    def test_restore_survives_a_background_group_that_is_not_orphaned(self):
        """A real shell leaves the wrapper background but not orphaned: no stop.

        pty.fork alone is not enough, because that group is orphaned and the
        kernel answers EIO instead of SIGTTOU. So the pty session spawns the
        wrapper as its own job, exactly like a shell running one command.
        """
        import pty
        import select
        pid, fd = pty.fork()
        if pid == 0:  # pragma: no cover - child process of the test
            os.execv(sys.executable,
                     [sys.executable, '-c', PTY_RESTORE, str(WRAPPER / 'host.py')])
        output = b''
        try:
            while b'EXITED' not in output and b'STOPPED' not in output:
                ready, _, _ = select.select([fd], [], [], 60)
                chunk = os.read(fd, 4096) if ready else b''
                if not chunk:
                    break
                output += chunk
        finally:
            os.close(fd)
            os.waitpid(pid, 0)
        text = output.decode(errors='replace')
        self.assertIn('RESTORED', text)
        self.assertIn('EXITED 0', text)

    def test_restore_hands_back_the_terminal_and_termios(self):
        calls = []
        with patch.object(host.os, 'tcsetpgrp', side_effect=lambda fd, group: calls.append(('pgrp', group))), \
             patch.object(host.termios, 'tcsetattr', side_effect=lambda fd, when, attrs: calls.append(('attrs', when))), \
             patch.object(host.os, 'close'):
            host.restore_terminal(3, (7, ['saved']))
        self.assertEqual(calls, [('pgrp', 7), ('attrs', host.termios.TCSANOW)])

    def test_restore_runs_on_a_raised_error(self):
        with patch.object(host.os, 'tcsetpgrp'), \
             patch.object(host.termios, 'tcsetattr', side_effect=host.termios.error), \
             patch.object(host.os, 'close') as close:
            host.restore_terminal(3, (7, ['saved']))
        self.assertTrue(close.called)

    def test_background_terminal_is_refused(self):
        """A refusal leaves the SIGTTOU disposition exactly as it found it."""
        for start in (signal.SIG_DFL, signal.SIG_IGN):
            with self.subTest(start=start):
                before = signal.getsignal(signal.SIGTTOU)
                signal.signal(signal.SIGTTOU, start)
                try:
                    with patch.object(host.os, 'open', return_value=5), \
                         patch.object(host.os, 'tcgetpgrp', return_value=99), \
                         patch.object(host.os, 'getpgrp', return_value=42), \
                         patch.object(host.os, 'close') as close:
                        with self.assertRaises(ValueError):
                            host.terminal_handoff()
                    self.assertTrue(close.called)
                    self.assertIs(signal.getsignal(signal.SIGTTOU), start)
                finally:
                    signal.signal(signal.SIGTTOU, before)

    def test_handoff_ignores_the_tty_stop_before_the_terminal_is_restored(self):
        """The restore runs from the background group: SIGTTOU must not stop us."""
        before = signal.getsignal(signal.SIGTTOU)
        try:
            with patch.object(host.os, 'open', return_value=5), \
                 patch.object(host.os, 'tcgetpgrp', return_value=os.getpgrp()), \
                 patch.object(host.termios, 'tcgetattr', return_value=['saved']):
                tty, groups = host.terminal_handoff()
            self.assertEqual((tty, groups[0]), (5, os.getpgrp()))
            self.assertIs(signal.getsignal(signal.SIGTTOU), signal.SIG_IGN)
        finally:
            signal.signal(signal.SIGTTOU, before)

    def test_handoff_from_a_broker_thread_keeps_the_disposition(self):
        """Only the main thread may set signals; a broker thread must not raise."""
        import threading
        before = signal.getsignal(signal.SIGTTOU)
        handoffs = []

        def handoff():
            with patch.object(host.os, 'open', return_value=5), \
                 patch.object(host.os, 'tcgetpgrp', return_value=os.getpgrp()), \
                 patch.object(host.termios, 'tcgetattr', return_value=['saved']):
                handoffs.append(host.terminal_handoff())

        thread = threading.Thread(target=handoff)
        thread.start()
        thread.join()
        self.assertEqual([groups[0] for _, groups in handoffs], [os.getpgrp()])
        self.assertIs(signal.getsignal(signal.SIGTTOU), before)

    def test_editor_receives_a_foreground_terminal_and_restores_it(self):
        import pty
        import termios
        with tempfile.TemporaryDirectory() as d:
            editor = make_editor(
                d, 'import termios\n'
                   'print("tty", os.isatty(0), "fg", os.tcgetpgrp(0) == os.getpgrp())\n'
                   'sys.stdout.flush()\n')
            state, prompt = make_state(Path(d) / 'state')
            code = (
                'import importlib.util, sys, termios\n'
                f'spec = importlib.util.spec_from_file_location("h", {str(WRAPPER / "host.py")!r})\n'
                'h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)\n'
                f'record = h.HostEditor({str(state)!r}, {{}})\n'
                f'record.executable = {str(editor)!r}; record.grant()\n'
                'before = termios.tcgetattr(0)\n'
                f'print("result", record.edit({str(prompt)!r}))\n'
                'print("restored", termios.tcgetattr(0) == before)\n'
                'sys.stdout.flush()\n')
            pid, fd = pty.fork()
            if pid == 0:  # pragma: no cover - child process of the test
                os.execv(sys.executable, [sys.executable, '-c', code])
            output = b''
            try:
                while True:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output += chunk
            finally:
                os.close(fd)
                os.waitpid(pid, 0)
            text = output.decode()
            self.assertIn('tty True fg True', text)
            self.assertIn("'changed': False", text)
            self.assertIn('restored True', text)


class SignalTests(unittest.TestCase):
    def test_termination_is_unchanged_when_no_editor_runs(self):
        import subprocess
        code = (
            'import importlib.util, os, signal\n'
            f'spec = importlib.util.spec_from_file_location("h", {str(WRAPPER / "host.py")!r})\n'
            'h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)\n'
            'editor = h.HostEditor(None, {})\n'
            'signal.signal(signal.SIGTERM, lambda signum, frame: editor.interrupt(signum))\n'
            'os.kill(os.getpid(), signal.SIGTERM)\n'
            'print("survived")\n')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, -signal.SIGTERM)
        self.assertNotIn('survived', result.stdout)

    def test_signal_reaches_the_open_editor_group(self):
        import subprocess
        editor = host.HostEditor(None, {})
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                 process_group=0)
        try:
            editor.process = child
            editor.interrupt(signal.SIGTERM)
            self.assertEqual(editor.interrupted, signal.SIGTERM)
            self.assertEqual(child.wait(timeout=5), -signal.SIGTERM)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


class BridgeTests(unittest.TestCase):
    def test_missing_key_is_reported_without_a_request(self):
        self.assertEqual(bridge.edit('/tmp/prompt.md', ''), bridge.MISSING)

    def test_bridge_round_trip_and_failures(self):
        with tempfile.TemporaryDirectory() as d:
            appends = make_editor(d, 'open(sys.argv[-1], "a").write("edited\\n")\n', 'appends')
            fails = make_editor(d, 'sys.exit(3)\n', 'fails')
            state, prompt = make_state(Path(d) / 'state')
            record = host.HostEditor(state, {})
            record.executable = str(appends)
            record.grant()
            endpoint = str(Path(d) / 'broker.sock')
            server = host.serve(endpoint, host.Broker('request-key', record, 'editor-key'))
            try:
                self.assertIsNone(bridge.edit(str(prompt), 'editor-key', endpoint))
                self.assertEqual(prompt.read_text(), 'original prompt\nedited\n')
                self.assertIn('Invalid editor key',
                              bridge.edit(str(prompt), 'wrong-key', endpoint))
                self.assertIn('outside the a4a run state',
                              bridge.edit('/etc/passwd', 'editor-key', endpoint))
                record.executable = str(fails)
                record.grant()
                message = bridge.edit(str(prompt), 'editor-key', endpoint)
                self.assertIn('exited with code 3', message)
                record.executable = str(make_editor(d, 'pass\n', 'nochange'))
                record.grant()
                self.assertIn('without changes', bridge.edit(str(prompt), 'editor-key', endpoint))
            finally:
                server.shutdown()
                server.server_close()

    def test_bridge_script_refuses_extra_arguments(self):
        import subprocess
        result = subprocess.run([sys.executable, str(WRAPPER / 'host_editor.py'), 'a', 'b'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('exactly one prompt file', result.stderr)


class ServiceTests(unittest.TestCase):
    def test_wrapper_writes_a_narrow_bootstrap_and_binds_the_broker(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            runtime = Path(d) / 'apptainer'
            # Read the bootstrap before the wrapper's temporary directory disappears.
            runtime.write_text(
                '#!/usr/bin/env python3\nimport json, sys\n'
                'from pathlib import Path\n'
                'args = sys.argv[1:]\n'
                'root = Path(args[args.index("--bind") + 1].split(":")[0])\n'
                'bootstrap = root / "bootstrap.json"\n'
                'print(json.dumps({"args": args, "bootstrap": json.loads(bootstrap.read_text()),\n'
                '                  "mode": oct(bootstrap.stat().st_mode & 0o777),\n'
                '                  "key_file": (root / "key").exists()}))\n')
            runtime.chmod(0o755)
            result = subprocess.run(
                [sys.executable, str(WRAPPER / 'host.py'), str(runtime), 'exec', 'image', 'pi'],
                capture_output=True, text=True, check=True, env={'PATH': os.environ['PATH']})
            payload = json.loads(result.stdout)
            self.assertEqual(sorted(payload['bootstrap']), ['editor', 'host'])
            self.assertEqual(len(payload['bootstrap']['host']), 64)
            self.assertEqual(payload['bootstrap']['editor'], '')  # No approval, no token.
            self.assertEqual(payload['mode'], '0o600')
            self.assertFalse(payload['key_file'])
            self.assertIn('a4a-host-', payload['args'][payload['args'].index('--bind') + 1])

    def test_wrapper_allows_a_configured_editor_without_reading_input(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            editor = make_editor(d, 'pass\n')
            runtime = Path(d) / 'apptainer'
            runtime.write_text(
                '#!/usr/bin/env python3\nimport json, sys\n'
                'from pathlib import Path\n'
                'args = sys.argv[1:]\n'
                'root = Path(args[args.index("--bind") + 1].split(":")[0])\n'
                'bootstrap = json.loads((root / "bootstrap.json").read_text())\n'
                'print(json.dumps(bootstrap["editor"]))\n')
            runtime.chmod(0o755)
            result = subprocess.run(
                [sys.executable, str(WRAPPER / 'host.py'), str(runtime), 'exec', 'image', 'pi'],
                capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
                env={'PATH': os.environ['PATH'], 'EDITOR': str(editor)})
            self.assertEqual(len(json.loads(result.stdout)), 64)


if __name__ == '__main__':
    unittest.main()
