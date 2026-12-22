"""Deny loopback publishers that didn't enter through the scoped TLS gateway."""
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
import threading
from urllib.parse import parse_qs

from .publisher import LOOPBACK


class Check(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(1)
        ok = False
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.path == "/publish" and 1 <= size <= 4096:
                body = parse_qs(self.rfile.read(size).decode("ascii"), max_num_fields=36)
                owner = self.server.owner
                ok = (body.get("app") == [owner.app] and body.get("name") == [owner.name] and
                      body.get("call") == ["publish"] and len(body.get("ticket", [])) == 1
                      and owner.consume(body["ticket"][0]))
        except (ValueError, OSError, TypeError):
            pass
        self.send_response(204 if ok else 403)
        self.send_header("Content-Length", "0")
        self.end_headers()


class LocalServer(HTTPServer):
    def handle_error(self, *args):
        pass


class Ownership:
    def __init__(self, app, name, port):
        self.app, self.name, self.port = app, name, port
        self._ticket = None
        self._lock = threading.Lock()

    def issue(self):
        with self._lock:
            self._ticket = secrets.token_hex(32)
            return self._ticket

    def consume(self, provided):
        with self._lock:
            if self._ticket is None or not hmac.compare_digest(self._ticket, provided):
                return False
            self._ticket = None
            return True

    def __enter__(self):
        self.server = LocalServer((LOOPBACK, self.port), Check)
        self.server.owner = self
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.15,), daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self._ticket = None
