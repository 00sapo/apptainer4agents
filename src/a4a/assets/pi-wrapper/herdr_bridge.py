"""Allow only pi status/session reports to the host herdr socket."""
import json
import socket
import socketserver
import threading


def start(path, upstream, pane):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                request = json.loads(self.rfile.readline(65537))
                if request.get('method') not in ('pane.report_agent', 'pane.report_agent_session'):
                    raise ValueError('Only agent reporting is permitted')
                request['params']['pane_id'] = pane
                with socket.socket(socket.AF_UNIX) as peer:
                    peer.settimeout(2)
                    peer.connect(upstream)
                    peer.sendall(json.dumps(request).encode() + b'\n')
                    self.wfile.write(peer.recv(65536))
            except (ValueError, KeyError, TypeError, OSError):
                self.wfile.write(b'{"error":"herdr bridge denied request"}\n')
    server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
