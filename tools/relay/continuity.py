"""Keep one loopback publisher while an authenticated Shield reconnects."""
from contextlib import ExitStack
from pathlib import Path
import threading
import time

from .publisher import LocalPublisher
from .rtmp import amf, MAX_MESSAGE

# One encoded zero PCM block, AAC-LC stereo 44.1 kHz, 1024 samples.
SILENCE = bytes.fromhex("af01211004608c1c")
CAPABILITY = b"LG-SLATE-60/1"
OUTAGE = b"LG-OUTAGE-300/1"
RECOVER = (20, 1, 0, amf("lgRecover"))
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


def updated_parameters(payload, previous):
    # On encoder replacement the Shield prepends one SPS/PPS pair to
    # the IDR. Retain it for the next handover on this same socket.
    if payload[:5] != b"\x17\x01\0\0\0":
        return previous
    pos = 5
    for kind in (7, 8):
        size = int.from_bytes(payload[pos:pos+4], "big")
        if not 0 < size <= 65535 or pos + 4 + size > len(payload) or payload[pos+4] & 31 != kind:
            return previous
        pos += 4 + size
    return payload[5:pos]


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
        self.early = False
        self.last_input = 0
        self.last_video = 0
        self.early_holds = 0

    def take(self):
        # Header validation and a real IDR must precede a handover. The listener
        # serializes clients. Preflights never reach here or renew the deadline.
        if self.thread:
            self.wake.set()
            self.thread.join()
            self.thread = None
        self.holding.clear()
        self.early = False
        if self.output and time.monotonic() >= self.deadline:
            self.close()
        return self.output is not None

    def start(self, enabled, headers):
        g = self.gateway
        prefix = parameters(headers[1]) if enabled else b""
        if self.holding.is_set() and (not enabled or headers[2] != self.audio_header):
            raise ValueError("Incompatible handover")
        self.audio_floor = 0
        self.source_parameters = prefix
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

    def resume_input(self, stamp, now):
        # A stalled TCP sender can deliver an entire old GOP in one burst.
        # Require an IDR near the current source clock. Audio follows the IDR.
        if stamp - self.last_video < (now - self.last_input) * 1000 - 350:
            return False
        if not self.take():
            raise ConnectionError("Slate ended")
        self.audio_floor = stamp
        self.offset = self.last + 34 - stamp
        self.prefix = self.source_parameters
        self.resumes += 1
        return True

    def forward(self, kind, stamp, payload):
        if kind == 9 and self.source_parameters and payload[0] == 23:
            self.source_parameters = updated_parameters(payload, self.source_parameters)
        if kind == 9 and self.prefix:
            payload = payload[:5] + self.prefix + payload[5:]
            self.prefix = b""
            if len(payload) > MAX_MESSAGE:
                raise ValueError("Oversized first IDR")
        timestamp = self.offset + stamp
        self.output.forward(kind, timestamp, payload)
        self.last = max(self.last, timestamp)
        self.gateway.last_packet = time.monotonic()
        if kind == 9:
            self.last_video = stamp
            self.last_input = self.gateway.last_packet
        return payload

    def hold(self, *, outage=False, early=False, silence=False):
        now = time.monotonic()
        # A deliberate app replacement keeps its original one-minute limit.
        seconds = 300 if outage else self.seconds
        until = min(now + seconds, self.gateway.until)
        if self.early:
            # Keep the same writer when the socket watchdog fires. A planned
            # break can shorten, but never extend, an existing deadline.
            self.deadline = min(self.deadline, until)
            self.early = False
            return
        self.deadline = until
        self.early = early
        self.early_holds += int(early)
        self.silence = silence and self.audio_header.startswith(b"\xaf\x00\x12\x10")
        self.wake.clear()
        self.holding.set()
        self.holds += 1
        self.thread = threading.Thread(target=self._slate, name="reconnecting", daemon=True)
        self.thread.start()

    def _slate(self):
        start = time.monotonic()
        base = self.last + 33
        if self.silence:
            # Account for time already spent waiting for the missing input.
            base = max(base, self.last + round((start - self.gateway.last_packet) * 1000))
        i = audio = 0
        try:
            while not self.gateway.stop.is_set():
                due = min(self.deadline, start + i / 30)
                if self.wake.wait(max(0, due - time.monotonic())):
                    return
                if time.monotonic() >= self.deadline:
                    break
                stamp = base + (i * 1000 + 15) // 30
                while self.silence and (at := base + (audio * 1024000 + 22050) // 44100) <= stamp:
                    self.output.forward(8, at, SILENCE)
                    audio += 1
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
        self.early = False
        if self.output:
            self.output = None
            self.stack.close()
