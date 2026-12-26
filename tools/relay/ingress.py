"""Publish-only private RTMPS. Never relay a client command, path or metadata field."""
import hashlib
import hmac
import io
from itertools import chain, islice
import re
import secrets
import socket
import threading
import time
from contextlib import ExitStack, suppress

from .history import HISTORY, REPORT, report
from .continuity import updated_parameters, Continuity, CAPABILITY, ENABLE, END, BREAK, OUTAGE, RECOVER
from .rtmp import amf, decode, messages, read, reply, send
from .security import PORT, credential_hash, local_address, server_context

UPLOAD = b"UPLOAD-1\n"
PREFLIGHT = b"STUDIO-ROUTES-1\n"
OFFER = b"STUDIO-READY-1\n"
SCENES = {True: "studio-check", False: "studio-live"}
METADATA = {"width": 1920, "height": 1080, "framerate": 30, "videocodecid": 7, "videodatarate": 3000,
            "audiocodecid": 10, "audiosamplerate": 44100, "audiodatarate": 128, "audiochannels": 2}
ENVELOPE = amf("@setDataFrame") + amf("onMetaData")
PROFILES = {rate: {**METADATA, "videodatarate": rate} for rate in (1500, 2000, 2500, 3000, 4000, 5000, 6800)}
HEADERS = {rate: ENVELOPE + amf(profile) for rate, profile in PROFILES.items()}
HEAD = HEADERS[3000]  # Original G1 fixture


def _command(incoming, sid, name, transaction):
    kind, stream, timestamp, payload = next(incoming)
    if (kind, stream, timestamp) != (20, sid, 0) or len(payload) > 2048:
        raise ValueError("A publish command was expected")
    source = io.BytesIO(payload)
    if decode(source) != name or decode(source) != transaction:
        raise ValueError("Unapproved command")
    return source


class EarlyEnd(Exception):
    """Deliberate stop before the first IDR."""


def authorize(conn, stream, lab, verifier, session, remaining, continuity=False):
    first = read(stream, 1)
    if first == UPLOAD[:1]:
        if read(stream, len(UPLOAD) - 1) != UPLOAD[1:] or not hmac.compare_digest(
                credential_hash(read(stream, 64)), verifier):
            raise ValueError("Invalid upload check")
        return UPLOAD
    if first == PREFLIGHT[:1]:
        if read(stream, len(PREFLIGHT) - 1) != PREFLIGHT[1:] or not hmac.compare_digest(
                credential_hash(read(stream, 64)), verifier):
            raise ValueError("Invalid preflight")
        # Only flags and an ephemeral session ID. Never return any provider
        # settings or keys, and never open a connection to nginx here.
        conn.sendall(OFFER + session + max(0, int(remaining())).to_bytes(4))
        return None
    if first != b"\x03":
        raise ValueError("Protocol")
    c1 = read(stream, 1536)
    app = SCENES[lab]
    marker = ("STUDIO/1/" + app).encode("ascii") + session
    if continuity:
        marker += CAPABILITY + HISTORY + OUTAGE + b"LG-STOP/1"
    s1 = bytes(8) + marker + secrets.token_bytes(1528 - len(marker))
    conn.sendall(b"\x03" + s1 + c1)
    if read(stream, 1536) != s1:
        raise ValueError("Handshake")
    incoming = messages(conn, stream)
    data = _command(incoming, 0, "connect", 1)
    options = decode(data)
    if (not isinstance(options, dict) or set(options) != {"app", "objectEncoding", "tcUrl"} or
            options["app"] != app or options["objectEncoding"] != 0 or data.read(1)):
        raise ValueError("Invalid application")
    # tcUrl is purely descriptive and is never resolved, reflected or forwarded.
    if not isinstance(options["tcUrl"], str) or options["tcUrl"] != f"rtmps://studio/{app}":
        raise ValueError("Invalid endpoint")
    send(conn, 5, (1_000_000).to_bytes(4))
    send(conn, 6, (1_000_000).to_bytes(4) + b"\x02")
    reply(conn, 0, "_result", 1, {"capabilities": 31},
          {"level": "status", "code": "NetConnection.Connect.Success", "objectEncoding": 0})
    data = _command(incoming, 0, "createStream", 2)
    if decode(data) is not None or data.read(1):
        raise ValueError("Invalid stream")
    reply(conn, 0, "_result", 2, None, 1)
    data = _command(incoming, 1, "publish", 0)
    if decode(data) is not None:
        raise ValueError("Invalid request")
    value = decode(data)
    if (not isinstance(value, str) or not hmac.compare_digest(credential_hash(value.encode("ascii")), verifier)
            or decode(data) != "live" or data.read(1)):
        reply(conn, 1, "onStatus", 0, None, {"level": "error", "code": "NetStream.Publish.Denied"})
        raise ValueError("Not authorized")
    reply(conn, 1, "onStatus", 0, None, {"level": "status", "code": "NetStream.Publish.Start"})
    return incoming


def discard_upload(conn, stream):
    """Fixed-size sink. Report cumulative arrival times without retaining data."""
    conn.sendall(b"U")
    start = time.monotonic()
    for _ in range(12):
        for _ in range(32):
            read(stream, 12500)
        conn.sendall(int((time.monotonic() - start) * 1000).to_bytes(4))


def keyframe(data):
    if len(data) < 10 or data[:5] != b"\x17\x01\x00\x00\x00":
        return False
    offset = 5
    found = False
    while offset < len(data):
        n = int.from_bytes(data[offset:offset+4])
        offset += 4
        if n < 1 or offset + n > len(data):
            return False
        found |= (data[offset] & 31) == 5
        offset += n
    return found


def packets(incoming):
    # An authenticated client that only connects must never start the watcher.
    def first(kind):
        actual, sid, stamp, payload = next(incoming)
        if (actual, sid, stamp) != (kind, 1, 0) or len(payload) > 32768:
            raise ValueError("Header order")
        return payload

    raw = first(18)
    source = io.BytesIO(raw[len(ENVELOPE):])
    if not raw.startswith(ENVELOPE):
        raise ValueError("Invalid envelope")
    metadata = decode(source)
    if metadata not in PROFILES.values() or source.read(1):
        raise ValueError("Invalid metadata")
    video, audio = first(9), first(8)
    if (not video.startswith(b"\x17\0\0\0\0\1") or len(video) < 16 or video[9] != 255 or
            not audio.startswith(b"\xaf\x00\x12\x10") or len(audio) > 16):
        raise ValueError("Unsupported codec headers")
    waiting = []
    last = {8: -1, 9: -1}
    ready = False
    for kind, sid, stamp, data in incoming:
        if kind not in (8, 9) or sid != 1 or stamp <= last[kind] or stamp > 0xffffffff:
            raise ValueError("Only ordered media is accepted")
        if kind == 9:
            if len(data) < 10 or data[0] not in (0x17, 0x27) or data[1:5] != b"\1\0\0\0":
                raise ValueError("Invalid AVC")
            if not ready:
                if stamp or not keyframe(data):
                    raise ValueError("Expected IDR")
                ready = True
                yield 18, 0, HEADERS[metadata["videodatarate"]]
                yield 9, 0, video
                yield 8, 0, audio
                yield from waiting
                waiting.clear()
        elif len(data) < 3 or len(data) > 4096 or not data.startswith(b"\xaf\1"):
            raise ValueError("Invalid audio")
        last[kind] = stamp
        if not ready:
            if len(waiting) >= 2 or stamp > 25:
                raise ValueError("Too much audio preroll")
            waiting.append((kind, stamp, data))
        else:
            yield kind, stamp, data


def route_flags(bridges, notes):
    if not bridges or set(bridges) - {"youtube", "zap"} or (notes and len(bridges) != 2):
        raise ValueError("Inconsistent routes")
    return (int("youtube" in bridges) | (2 if "zap" in bridges else 0) | (4 if notes else 0) |
            (8 if "zap" in bridges and not bridges["zap"].target.tls else 0))


def delivery_hint(bridge):
    return _hint(bridge.health() if bridge else {})


def _hint(health):
    if not health:
        return 0
    if health["recent_send"]:
        return 3 if health["publish_hint"] else 2
    return 1 if health["connected"] or not health["connections"] and not health["failures"] else 4


def send_receipt(conn, bridges):
    # The v27 reader ignores the control timestamp. Keep the same 16 bytes,
    # kind, stream ID and two route hints for rolling upgrades.
    states = [bridges[name].health() if name in bridges else {} for name in ("youtube", "zap")]
    youtube, zap = (s.get("queue_level", 0) for s in states)
    tag = 0x4c4700 | (youtube << 2) | zap
    send(conn, 4, b"LG" + bytes(map(_hint, states)), timestamp=tag)


class Gateway:
    """One authenticated publisher and no queue of deferred sessions."""
    def __init__(self, root, address, peer, verifier, instance, *, lab, seconds, bridges, notes=False, port=None,
                 media_cap=None, permitted=None, direct=None, grace=0):
        self.address = local_address(address, lab=lab)
        self.peer = local_address(peer, lab=lab)
        self.direct_preflights = 0
        self.direct = None
        if direct is not None:
            if lab or seconds is not None or not notes or direct in (address, peer):
                raise ValueError("Direct path is only for a separate station peer")
            self.direct = local_address(direct, lab=False)
        self.lab = lab
        if (not re.fullmatch("[0-9a-f]{64}", verifier) or instance.production == lab or
                (seconds is None and (lab or not notes or media_cap is not None)) or
                (seconds is not None and not 1 <= seconds <= (600 if lab else 43200)) or not lab and address == peer):
            raise ValueError("Invalid receiver scope")
        self.port = (0 if lab else PORT) if port is None else port
        if (not lab and self.port != PORT) or (lab and self.port and not 20000 <= self.port <= 65535):
            raise ValueError("Invalid private port")
        self.instance = instance
        self.bridges = dict(bridges)
        flags = route_flags(bridges, notes)
        if (type(notes) is not bool or (lab and flags != 3) or
                any(b.target.lab != lab or b.target.name != name for name, b in bridges.items())):
            raise ValueError("Unexpected route scope")
        self.session = bytes([flags]) + secrets.token_bytes(16)
        self._verifier = verifier
        self.context = server_context(root)
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.listener = None
        self._client = None
        self._guard = threading.Lock()
        self._video_at = None
        self._media = threading.Lock()
        self._stall_seconds = 2
        self.watchdogs = 0
        self.performance = (0, None)
        self._worker = None
        self._server = threading.Thread(target=self.listen, name="private-ingress", daemon=True)
        self.seconds = seconds
        if media_cap is not None and (type(media_cap) is not int or not 6 <= media_cap <= 120):
            raise ValueError("Invalid test broadcast limit")
        if grace and (not 1 <= grace <= 60 or media_cap is not None or not lab and seconds is not None):
            raise ValueError("Continuity is for permanent stations or local tests only")
        self.continuity = Continuity(self, grace)
        self.last_end = 0
        self.hold_owner = None
        self.media_cap = media_cap
        self.permitted = permitted
        self.first_publish = None
        self.accepted = self.rejected = self.sessions = self.ended = self.preflights = 0
        self.video = self.audio = self.last_packet = self.failures = 0
        self.failed_stage = None
        self.video_tags = [] if lab else None
        self.audio_tags = [] if lab else None

    def __enter__(self):
        self.listener = socket.socket()
        try:
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.listener.settimeout(.25)
            self.listener.bind((self.address, self.port))
            self.port = self.listener.getsockname()[1]
            self.listener.listen(4)
            self.until = float("inf") if self.seconds is None else time.monotonic() + self.seconds
            self._server.start()
        except BaseException:
            self.listener.close()
            raise
        return self

    def interrupt(self):
        with self._guard:
            if self._client is not None:
                with suppress(OSError):
                    self._client.shutdown(socket.SHUT_RDWR)

    def remaining(self):
        # Reserved signed -1 on the wire. An expired finite grant stays zero.
        if self.seconds is None:
            return 0xffffffff
        return min(self.media_cap or self.seconds, self.until - time.monotonic())

    def limit_publication(self):
        if self.first_publish is None:
            self.first_publish = time.monotonic()
            if self.media_cap is not None:
                # A reconnect can never extend a test or get another budget.
                self.until = min(self.until, self.first_publish + self.media_cap)

    def __exit__(self, *_):
        self.stop.set()
        self.listener.close()
        self._server.join(2)
        self.interrupt()
        if self._worker:
            self._worker.join(7)
            if self._worker.is_alive():
                raise RuntimeError("Gateway did not stop")

        self.continuity.take()
        self.continuity.close()

    def accepts(self, source):
        return source == self.peer or self.direct is not None and source == self.direct

    def check_video(self, now):
        # Only negotiated live senders, after a validated IDR. Audio and status
        # messages must not keep a stalled camera transport alive indefinitely.
        if not self._media.acquire(blocking=False):
            return
        try:
            if self._video_at is None:
                return
            age = now - self._video_at
            if age >= self._stall_seconds:
                self.watchdogs += 1
                self._video_at = None
                self.interrupt()
            elif self._stall_seconds == 4 and age >= .75 and not self.continuity.early:
                self.continuity.hold(outage=True, early=True, silence=True)
        finally:
            self._media.release()

    def listen(self):
        while not self.stop.is_set() and time.monotonic() < self.until:
            self.check_video(time.monotonic())
            try:
                raw, remote = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            if not self.accepts(remote[0]) or self._worker and self._worker.is_alive():
                self.rejected += 1
                raw.close()
                continue
            self._worker = threading.Thread(target=self.serve, args=(raw,), name="private-publisher", daemon=True)
            self._worker.start()
        self.interrupt()

    def serve(self, raw):
        stage = "handshake"
        authorized = False
        attached = enabled = lost = sent_video = resilient = planned = False
        relay = self.continuity
        # Bound total handshake time even if a peer trickles individual bytes.
        deadline = threading.Timer(7, self.interrupt)
        try:
            with raw, ExitStack() as resources:
                raw.settimeout(4)
                raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                conn = resources.enter_context(self.context.wrap_socket(raw, server_side=True, do_handshake_on_connect=False))
                with self._guard:
                    self._client = conn
                deadline.start()
                conn.do_handshake()
                stage = "authentication"
                stream = resources.enter_context(conn.makefile("rb"))
                incoming = authorize(conn, stream, self.lab, self._verifier, self.session, self.remaining, bool(relay.seconds))
                if incoming is UPLOAD:
                    deadline.cancel()
                    deadline = threading.Timer(28, self.interrupt)
                    deadline.start()
                    discard_upload(conn, stream)
                    return
                if incoming is None:
                    if self.direct and conn.getpeername()[0] == self.direct:
                        self.direct_preflights += 1
                    self.preflights += 1
                    return
                self.limit_publication()
                stage = "headers"
                authorized = True
                self.accepted += 1
                first = next(incoming)
                # Scope delayed cancellation to the original publisher. Only an
                # authenticated, IDR-validated handover can replace the owner.
                owner = None
                if relay.seconds and first[:3] == RECOVER[:3]:
                    body = first[3]
                    if len(body) == len(amf("lgCancel")) + 16 and body.startswith(amf("lgCancel")):
                        if self.hold_owner == body[-16:]:
                            self.last_end = 1
                            relay.take()
                            relay.close()
                        conn.sendall(b"C")
                        return
                    if len(body) == len(RECOVER[3]) + 16 and body.startswith(RECOVER[3]):
                        owner = body[-16:]
                        first = RECOVER
                resilient = bool(relay.seconds) and first == RECOVER
                enabled = resilient or bool(relay.seconds) and first == ENABLE
                source = incoming if enabled else chain((first,), incoming)

                def media_only():
                    nonlocal lost, planned
                    for message in source:
                        if enabled and message in (END, BREAK):
                            if not attached and message == END:
                                if self.hold_owner == owner:
                                    self.last_end = 1
                                    relay.take()
                                    relay.close()
                                raise EarlyEnd
                            planned = lost = message == BREAK
                            self.last_end = 2 if planned else 1
                            return
                        if (enabled and sent_video and message[:3] == (20, 1, 0) and
                                message[3].startswith(REPORT)):
                            self.performance = (time.monotonic(), report(message[3]))
                            continue
                        yield message

                validated = packets(media_only())
                # packets() emits headers only after it validates the opening IDR.
                headers = [data for _, _, data in islice(validated, 3)]
                if len(headers) != 3 or self.stop.is_set() or time.monotonic() >= self.until:
                    return
                deadline.cancel()
                stage = "relay"
                relay.start(enabled, headers)
                self.hold_owner = owner
                self.performance = (0, None)
                attached = True
                stage = "media"
                next_update = 0
                for kind, stamp, payload in validated:
                    if self.stop.is_set() or time.monotonic() >= self.until:
                        break
                    stage = "forward"
                    with self._media:
                        if relay.early and kind == 9:
                            # A discarded, delayed IDR can carry a format change.
                            relay.source_parameters = updated_parameters(payload, relay.source_parameters)
                        if relay.early and not (kind == 9 and keyframe(payload) and
                                                relay.resume_input(stamp, time.monotonic())):
                            stage = "media"
                            continue
                        # A delayed pre-IDR audio sample cannot follow the silent track.
                        if kind == 8 and stamp < relay.audio_floor:
                            stage = "media"
                            continue
                        payload = relay.forward(kind, stamp, payload)
                        if kind == 9:
                            sent_video = True
                            if enabled:
                                self._stall_seconds = 4 if resilient else 2
                                self._video_at = self.last_packet
                    stage = "media"
                    if self.last_packet >= next_update:
                        # Authenticated receipt and two one-byte status hints.
                        # No delivery or playback claim. Never sent downstream.
                        send_receipt(conn, self.bridges)
                        next_update = self.last_packet + 1
                    if kind in (8, 9) and payload[1] == 1:
                        if kind == 9:
                            self.video += 1
                        else:
                            self.audio += 1
                        if self.lab:
                            bucket = self.video_tags if kind == 9 else self.audio_tags
                            if len(bucket) >= 30000:
                                raise ValueError("Private comparison limit")
                            bucket.append(hashlib.sha256(payload).digest())
        except EarlyEnd:
            pass
        except (ConnectionError, EOFError, TimeoutError, OSError, ValueError, RuntimeError, StopIteration) as exc:
            lost = stage == "media" and isinstance(exc, (OSError, EOFError))
            if attached:
                self.last_end = (3 if isinstance(exc, TimeoutError) else 4 if lost else
                                 5 if stage == "forward" else 6)
            if not authorized:
                self.rejected += 1
            elif not self.stop.is_set() and stage != "media":
                self.failed_stage = stage
                self.failures += 1
        finally:
            with self._media:
                self._video_at = None
            deadline.cancel()
            if deadline.is_alive():
                deadline.join(1)
            if attached:
                if enabled and sent_video and lost and not self.stop.is_set() and time.monotonic() < self.until:
                    relay.hold(outage=resilient and not planned, silence=resilient)
                else:
                    if relay.early:
                        relay.take()
                    relay.close()
            with self._guard:
                self._client = None
            if authorized:
                self.ended += 1
