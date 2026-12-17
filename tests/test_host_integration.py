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

    def test_reuses_host_pi_and_has_no_update_command(self):
        assets = Path(__file__).resolve().parents[1] / 'src/a4a/assets'
        launcher = (assets / 'launcher.sh').read_text()
        self.assertIn('build|run|shell', launcher)
        self.assertNotIn('update', launcher)
        self.assertFalse((assets / 'update-pi.sh').exists())
        self.assertIn('command -v pi', launcher)
        self.assertIn('A4A_PI_REAL', launcher)
        self.assertIn('readlink -f -- "$pi_bin"', launcher)
        self.assertIn('args+=(--bind "$PI_MOUNT:$PI_MOUNT:ro")', launcher)
        # The default image no longer installs pi; it only keeps the guard entrypoint.
        recipe = (assets / 'container.def').read_text()
        self.assertNotIn('@earendil-works/pi-coding-agent', recipe)
        self.assertNotIn('pi-real', recipe)
        self.assertIn('ln -s /opt/a4a/pi-wrapper/guard.py /usr/local/bin/pi', recipe)
        # The guard launches the host path passed by the launcher.
        guard = (assets / 'pi-wrapper/guard.py').read_text()
        self.assertIn("os.environ.get('A4A_PI_REAL')", guard)
        self.assertNotIn('/usr/local/bin/pi-real', guard)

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
