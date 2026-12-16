import importlib.util
import json
from pathlib import Path
import socket
import threading
import tempfile
import unittest

class HostIntegration(unittest.TestCase):
    def test_run_targets_pi_and_advertises_host_state(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / 'src/a4a/assets/launcher.sh').read_text()
        self.assertIn('set -- /usr/bin/python3 /opt/a4a/pi-wrapper/guard.py "$@"', text)
        self.assertIn('A4A_PI_STATE', text)
        self.assertIn('export A4A_PROJECT=$PROJECT', text)
        self.assertNotIn('"$HERDR" "$@"', text)

    def test_update_command_keeps_guard_and_replaces_only_pi(self):
        assets = Path(__file__).resolve().parents[1] / 'src/a4a/assets'
        launcher = (assets / 'launcher.sh').read_text()
        self.assertIn('build|run|shell|update', launcher)
        self.assertIn('exec apptainer exec --fakeroot --writable --cleanenv --no-home "$IMAGE"',
                      launcher)
        self.assertIn('/bin/bash -s < "$BASE/update-pi.sh"', launcher)
        self.assertNotIn('/bin/bash -s --', launcher)
        self.assertIn("(($# == 0)) || die 'a4a update takes no arguments'", launcher)
        self.assertIn('update             Install the latest pi inside the environment', launcher)
        # Options that would contradict the forced --writable --fakeroot are rejected.
        self.assertIn("'a4a update needs the writable container; do not use --read-only", launcher)
        self.assertIn("'a4a update needs fakeroot; do not use --no-root", launcher)
        update = (assets / 'update-pi.sh').read_text()
        # Local, script-free install: npm cannot write /usr/local/bin or run hooks.
        self.assertIn('--no-bin-links', update)
        self.assertIn('--ignore-scripts', update)
        self.assertIn('"$package@$version"', update)
        # The version comes from npm metadata inside the container, not from argv.
        self.assertIn('version=$(npm view "$package" version', update)
        self.assertNotIn('@latest', update)
        self.assertNotIn('"$1"', update)
        self.assertIn("(($# == 0)) || die 'a4a update takes no arguments'", update)
        # Only pi-real is switched, atomically, after the staged copy runs.
        self.assertIn('mv -T -- "$new" "$bin_dir/pi-real"', update)
        # The activated tree is verified, including an already installed version.
        self.assertIn('relative=$(verify "$stage")', update)
        self.assertIn('relative=$(verify "$final")', update)
        self.assertIn('command -v npm', update)
        self.assertIn('command -v python3', update)
        self.assertIn('"$target" --version', update)
        self.assertNotIn('npm install -g', update)
        self.assertEqual(update.count('ln -s'), 1)
        self.assertNotIn('"$bin_dir/pi"', update)
        # The guard still launches the swapped binary.
        guard = (assets / 'pi-wrapper/guard.py').read_text()
        self.assertIn("command('/usr/local/bin/pi-real'", guard)

    def test_bridge_forwards_only_to_launching_pane(self):
        spec = importlib.util.spec_from_file_location('bridge', Path(__file__).resolve().parents[1] / 'src/a4a/assets/pi-wrapper/herdr_bridge.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as d:
            upstream = socket.socket(socket.AF_UNIX)
            upstream.bind(d + '/host.sock')
            upstream.listen(1)
            received = []
            def host():
                peer, _ = upstream.accept()
                with peer:
                    received.append(json.loads(peer.recv(4096)))
                    peer.sendall(b'{"ok":true}\n')
            thread = threading.Thread(target=host)
            thread.start()
            server = mod.start(Path(d) / 'proxy.sock', d + '/host.sock', 'launch-pane')
            try:
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(d + '/proxy.sock')
                    client.sendall(b'{"method":"pane.report_agent","params":{"pane_id":"other"}}\n')
                    self.assertIn(b'true', client.recv(4096))
                thread.join(2)
                self.assertEqual(received[0]['params']['pane_id'], 'launch-pane')
            finally:
                server.shutdown()
                server.server_close()
                upstream.close()

    def test_bridge_denies_host_execution(self):
        spec = importlib.util.spec_from_file_location('bridge', Path(__file__).resolve().parents[1] / 'src/a4a/assets/pi-wrapper/herdr_bridge.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'bridge.sock'
            server = mod.start(path, '/nonexistent', 'pane1')
            try:
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(str(path))
                    client.sendall(json.dumps({'method':'pane.send_text','params':{}}).encode()+b'\n')
                    self.assertIn(b'denied',client.recv(4096))
            finally:
                server.shutdown()
                server.server_close()
