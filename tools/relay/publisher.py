"""One RTMP publication to a fixed loopback application, never to a provider."""
import io
import secrets
import socket
import struct
import threading
from contextlib import ExitStack, suppress

from .rtmp import MAX_MESSAGE, amf, decode, messages, read, reply, send
from .security import LOOPBACK

LAB_APP = "shield-lab"
LAB_STREAM = "shield-test"
LIVE_APP = "local"
LIVE_STREAM = "lightning-goats"


def media(conn, kind, stamp, data):
    """Write a complete RTMP media message. Support timestamps past 4h39m."""
    if not 0 <= stamp < 2**32 or not 0 < len(data) <= MAX_MESSAGE:
        raise ValueError("RTMP media bounds")
    channel = {18: 5, 9: 6, 8: 4}[kind]
    extended = stamp.to_bytes(4) if stamp >= 0xffffff else b""
    header = bytes([channel]) + min(0xffffff, stamp).to_bytes(3) + len(data).to_bytes(3)
    header += bytes([kind, 1, 0, 0, 0]) + extended
    continuation = bytes([192 | channel]) + extended
    conn.sendall(header + continuation.join(data[i:i+4096] for i in range(0, len(data), 4096)))


class LocalPublisher:
    """Talk only to the dedicated loopback nginx. Drain acks and answer pings."""
    def __init__(self, port, ticket, *, production=False):
        if production and port != 1935 or not production and not 20000 <= port <= 65535:
            raise ValueError("Invalid relay port for mode")
        self.port = port
        self._ticket = ticket
        self.app, self.name = (LIVE_APP, LIVE_STREAM) if production else (LAB_APP, LAB_STREAM)
        self.resources = ExitStack()
        self.lost = threading.Event()
        self.lock = threading.Lock()
        self.reader = None

    def __enter__(self):
        try:
            self.open()
        except BaseException:
            self.resources.close()
            raise
        return self

    def __exit__(self, *args):
        self.lost.set()
        with suppress(OSError):
            self.conn.shutdown(socket.SHUT_RDWR)
        if self.reader:
            self.reader.join(2)
        self.resources.close()

    def open(self):
        self.conn = conn = self.resources.enter_context(socket.create_connection((LOOPBACK, self.port), 4))
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        stream = self.resources.enter_context(conn.makefile("rb"))
        conn.sendall(b"\x03" + bytes(8) + secrets.token_bytes(1528))
        if read(stream, 1) != b"\x03":
            raise ValueError("Handshake version")
        hello = read(stream, 1536)
        read(stream, 1536)
        conn.sendall(hello)
        self.incoming = messages(conn, stream)
        endpoint = f"rtmp://{LOOPBACK}:{self.port}/{self.app}"
        reply(conn, 0, "connect", 1, {"app": self.app, "tcUrl": endpoint, "objectEncoding": 0})
        self.expect("_result", 1, "NetConnection.Connect.Success")
        reply(conn, 0, "createStream", 2, None)
        self.expect("_result", 2, 1)
        reply(conn, 1, "publish", 0, None, self.name + "?ticket=" + self._ticket, "live")
        self._ticket = None
        self.expect("onStatus", 0, "NetStream.Publish.Start")
        send(conn, 1, (4096).to_bytes(4))
        # nginx can be quiet on the return channel while continuously accepting
        # media. An idle reader is not evidence of a failed publisher. Keep a
        # Linux send deadline only. shutdown() in __exit__ wakes the reader.
        conn.settimeout(None)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("@ll", 4, 0))
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 5000)
        self.reader = threading.Thread(target=self.drain, name="relay-replies", daemon=True)
        self.reader.start()

    def control(self, kind, data):
        if kind == 4 and len(data) == 6 and data[:2] == b"\0\x06":
            with self.lock:
                send(self.conn, 4, b"\0\x07" + data[2:])

    def expect(self, command, txn, code):
        for _ in range(16):
            kind, _, _, data = next(self.incoming)
            if kind in (3, 4, 5, 6):
                self.control(kind, data)
                continue
            if kind != 20:
                break
            stream = io.BytesIO(data)
            name, number = decode(stream), decode(stream)
            if name == "onBWDone":
                continue
            if name != command or txn != number:
                break
            decode(stream)
            value = decode(stream)
            if (value.get("code") if isinstance(value, dict) else value) == code:
                return
            break
        raise ValueError("Loopback relay rejected publish")

    def drain(self):
        try:
            for kind, _, _, data in self.incoming:
                if kind not in (3, 4, 5, 6):
                    break
                self.control(kind, data)
        except (OSError, EOFError, ValueError):
            pass
        finally:
            self.lost.set()

    def forward(self, kind, stamp, data):
        if self.lost.is_set():
            raise ConnectionError("Loopback relay disconnected")
        with self.lock:
            media(self.conn, kind, stamp, data)
