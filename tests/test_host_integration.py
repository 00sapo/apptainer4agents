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
        self.assertNotIn('"$HERDR" "$@"', text)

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
