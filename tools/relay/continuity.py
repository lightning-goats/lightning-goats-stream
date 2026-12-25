"""Keep one loopback publisher while an authenticated Shield reconnects."""
from contextlib import ExitStack
from pathlib import Path
import threading
import time

from .publisher import LocalPublisher
from .rtmp import amf, MAX_MESSAGE

CAPABILITY = b"LG-SLATE-60/1"
ENABLE = (20, 1, 0, amf("lgContinue"))
BREAK = (20, 1, 0, amf("lgBreak"))
END = (20, 1, 0, amf("lgEnd"))


def slate_frames():
    raw = Path(__file__).with_name("reconnecting.avc").read_bytes()
    frames = []
    for i in range(30):
        size = int.from_bytes(raw[:4], "big")
        frame, raw = raw[4:4+size], raw[4+size:]
        if not 10 <= size <= 65536 or len(frame) != size or frame[:5] != bytes([23 if i == 0 else 39, 1, 0, 0, 0]):
            raise ValueError("Invalid reconnect slate")
        frames.append(frame)
    if raw:
        raise ValueError("Unexpected trailing slate bytes")
    return tuple(frames)


def parameters(header):
    """Reassert the returning encoder's SPS and PPS on its first IDR."""
    if len(header) < 16:
        raise ValueError("Short AVC configuration")
    pos = 11
    result = bytearray()
    for kind in (7, 8):
        count = header[pos-1] & 31 if kind == 7 else header[pos-1]
        if not count:
            raise ValueError("Missing parameter sets")
        for _ in range(count):
            size = int.from_bytes(header[pos:pos+2], "big")
            pos += 2
            if not size or pos + size > len(header) or header[pos] & 31 != kind:
                raise ValueError("Invalid parameter sets")
            result.extend(size.to_bytes(4, "big") + header[pos:pos+size])
            pos += size
        if kind == 7 and pos >= len(header):
            raise ValueError("Missing PPS count")
        pos += 1
    return bytes(result)


class Continuity:
    """Only the ingress worker or the slate worker can own output at one time."""
    def __init__(self, gateway, seconds):
        self.gateway = gateway
        self.seconds = seconds
        self.frames = slate_frames() if seconds else ()
        self.output = None
        self.thread = None
        self.wake = threading.Event()
        self.holding = threading.Event()
        self.resumes = self.holds = 0
        self.deadline = 0

    def take(self):
        # Header validation and a real IDR must precede a handover. The listener
        # serializes clients. Preflights never reach here or renew the deadline.
        if self.thread:
            self.wake.set()
            self.thread.join()
            self.thread = None
        self.holding.clear()
        if self.output and time.monotonic() >= self.deadline:
            self.close()
        return self.output is not None

    def start(self, enabled, headers):
        g = self.gateway
        prefix = parameters(headers[1]) if enabled else b""
        if self.holding.is_set() and (not enabled or headers[2] != self.audio_header):
            raise ValueError("Incompatible handover")
        if self.take():
            self.offset = self.last + 34
            self.prefix = prefix
            self.resumes += 1
            return
        if g.instance.status()["publishers"] != 0:
            raise RuntimeError("Existing publisher")
        self.stack = ExitStack()
        if g.permitted is not None:
            g.permitted.set()
        try:
            self.output = self.stack.enter_context(LocalPublisher(g.instance.ingest,
                g.instance.owner.issue(), production=not g.lab))
            self.offset = self.last = 0
            self.prefix = b""
            self.audio_header = headers[2]
            for kind, payload in zip((18, 9, 8), headers):
                self.output.forward(kind, 0, payload)
            g.sessions += 1
            g.ready.set()
        except BaseException:
            self.close()
            raise

    def forward(self, kind, stamp, payload):
        if kind == 9 and self.prefix:
            payload = payload[:5] + self.prefix + payload[5:]
            self.prefix = b""
            if len(payload) > MAX_MESSAGE:
                raise ValueError("Oversized first IDR")
        timestamp = self.offset + stamp
        self.output.forward(kind, timestamp, payload)
        self.last = max(self.last, timestamp)
        self.gateway.last_packet = time.monotonic()
        return payload

    def hold(self):
        now = time.monotonic()
        self.deadline = min(now + self.seconds, self.gateway.until)
        self.wake.clear()
        self.holding.set()
        self.holds += 1
        self.thread = threading.Thread(target=self._slate, name="reconnecting", daemon=True)
        self.thread.start()

    def _slate(self):
        start = time.monotonic()
        base = self.last + 33
        i = 0
        try:
            while not self.gateway.stop.is_set():
                due = min(self.deadline, start + i / 30)
                if self.wake.wait(max(0, due - time.monotonic())):
                    return
                if time.monotonic() >= self.deadline:
                    break
                stamp = base + (i * 1000 + 15) // 30
                self.output.forward(9, stamp, self.frames[i % 30])
                self.last = stamp
                self.gateway.last_packet = time.monotonic()
                i += 1
                # Do not burst queued slate frames after a local stall.
                start = max(start, self.gateway.last_packet - i / 30)
        except (OSError, ValueError, RuntimeError):
            self.gateway.failures += 1
            self.gateway.failed_stage = "slate"
        self.close()

    def close(self):
        g = self.gateway
        if g.permitted is not None:
            g.permitted.clear()
        g.ready.clear()
        self.holding.clear()
        if self.output:
            self.output = None
            self.stack.close()
