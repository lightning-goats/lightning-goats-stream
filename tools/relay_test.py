"""Disposable dual receivers. There is no option for production addresses or names."""
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

import av
import numpy as np

from build_relay import local_version
from device import ROOT, RunError
from fixture import CACHE, Clip
from receiver import APP, Receiver
from relay.egress import Bridge, Target
from relay.ingress import Gateway, HEADERS, SCENES
from relay.nginx import Instance
from relay.publisher import LOOPBACK, media
from relay.passage import Passage
from relay.rtmp import decode, messages, read, reply, send
from relay.security import client_context, credential_hash, generate_identity, server_context
from relay.status import Detector, PublisherStatus, publisher_signal, IDLE, LIVE, UNKNOWN
from run_g1 import EVIDENCE, save
from wire import ffprobe, marker, packet_summary, packets, read_arrivals, yuv

# Keep offline unit tests and the mock receiver usable without local nginx.
try:
    MODULE = ROOT / f".private/relay-build/nginx-{local_version()}/objs/ngx_rtmp_module.so"
except (OSError, ValueError, subprocess.SubprocessError):
    MODULE = ROOT / ".private/relay-build/unavailable"


class Mock(Receiver):
    def __init__(self, root, name):
        directory = root / name
        directory.mkdir(mode=0o700)
        self.tls = server_context(root)
        self.name = name
        self.secure = None
        self.handshakes = 0
        super().__init__(LOOPBACK, LOOPBACK, directory)
        self.target = Target(name, f"rtmps://{LOOPBACK}:{self.port}/{APP}", self.route, lab=True)

    def accepts_app(self, options):
        return super().accepts_app(options) and options.get("tcUrl") == self.target.endpoint

    def handle(self, conn):
        with self.tls.wrap_socket(conn, server_side=True) as tls:
            self.handshakes += 1
            self.secure = tls
            try:
                super().handle(tls)
            finally:
                self.secure = None

    def interrupt(self, seconds=3):
        super().interrupt(seconds)
        with suppress(OSError):
            if self.secure:
                self.secure.shutdown(socket.SHUT_RDWR)


class Lab:
    def __init__(self, folder, seconds, *, enroll=None, grace=0):
        self.grace = grace
        self.root = Path(folder).resolve()
        self.seconds = seconds
        self.enroll = enroll
        self.stack = ExitStack()

    def __enter__(self):
        if not MODULE.is_file():
            raise RunError("Build the private nginx module first")
        self.identity = generate_identity(self.root, LOOPBACK, lab=True)
        generate_identity(self.root, LOOPBACK, lab=True, observer=True)
        self.token = None if self.enroll else secrets.token_hex(32)
        verifier = (self.enroll(self.root, dict(self.identity, via=LOOPBACK)) if self.enroll
                    else credential_hash(self.token.encode()))
        with self.stack as stack:
            self.mocks = [stack.enter_context(Mock(self.root, name)) for name in ("youtube", "zap")]
            self.bridges = [stack.enter_context(Bridge(m.target, mock_ca=self.root / "gateway.pem")) for m in self.mocks]
            pushes = [bridge.target.push(bridge.port) for bridge in self.bridges]
            self.instance = stack.enter_context(Instance(self.root, MODULE, pushes))
            routes = {b.target.name: b for b in self.bridges}
            self.gateway = stack.enter_context(Gateway(self.root, LOOPBACK, LOOPBACK,
                verifier, self.instance, lab=True, seconds=self.seconds, bridges=routes, grace=self.grace))
            self.passage = stack.enter_context(Passage(LOOPBACK, LOOPBACK, LOOPBACK, LOOPBACK,
                                                       lab=True, destination=self.gateway.port))
            service = stack.enter_context(PublisherStatus(self.root, LOOPBACK, LOOPBACK,
                lambda: publisher_signal(self.instance, self.gateway, routes, notes_armed=True), lab=True))
            self.detector = Detector(self.root, LOOPBACK, LOOPBACK, lab=True, port=service.port)
            if self.detector.read() != IDLE:
                raise RunError("Unexpected initial publisher")
            self.resources = stack.pop_all()
            return self

    def __exit__(self, *args):
        self.resources.close()

    def health(self):
        signal = {LIVE: "live", IDLE: "idle", UNKNOWN: "unknown"}.get(self.detector.read(), "disarmed")
        return {"nginx": self.instance.status(), "home_detection": signal, "gateway_sessions": self.gateway.sessions,
                "gateway_video": self.gateway.video, "gateway_audio": self.gateway.audio,
                "gateway_failures": self.gateway.failures, "failed_stage": self.gateway.failed_stage,
                "outputs": {m.name: {**b.health(), "received_avc": m.video_count, "received_aac": m.audio_count,
                                     "receiver_sessions": m.sessions, "errors": m.errors}
                            for m, b in zip(self.mocks, self.bridges)}}


@contextmanager
def synthetic_client(lab, *, token=None, app=SCENES[True], command="publish", trusted=None):
    ctx = client_context(trusted or lab.root / "gateway.pem")
    with socket.create_connection((LOOPBACK, lab.passage.port), timeout=3) as raw, \
            ctx.wrap_socket(raw, server_hostname=LOOPBACK) as conn, conn.makefile("rb") as stream:
        conn.sendall(b"\x03" + bytes(1536))
        hello = read(stream, 3073)
        if not hello.startswith(b"\x03" + bytes(8) + b"STUDIO/1/studio-check"):
            raise RunError("Not a test gateway")
        conn.sendall(hello[1:1537])
        incoming = messages(conn, stream)

        def expect(name):
            for kind, _, _, payload in incoming:
                if kind in (5, 6):
                    continue
                if kind == 20 and b"NetStream.Publish.Denied" in payload:
                    raise EOFError
                if kind == 20 and decode(io.BytesIO(payload)) == name:
                    return
                raise RunError("Unexpected private gateway response")
            raise EOFError

        reply(conn, 0, "connect", 1, {"app": app, "objectEncoding": 0, "tcUrl": f"rtmps://studio/{app}"})
        expect("_result")
        reply(conn, 0, "createStream", 2, None)
        expect("_result")
        reply(conn, 1, command, 0, None, token if token is not None else lab.token, "live")
        expect("onStatus")
        send(conn, 1, (4096).to_bytes(4))
        yield conn


def feed(lab, seconds=10, fault=True, *, path=CACHE, kbps=3000, audio_gap_ms=None, continuity=False, stop=False, update=False, resilient=False, owner=b""):
    """Replay compressed synthetic packets. No camera, platform credentials or watcher."""
    with synthetic_client(lab) as conn, av.open(str(path)) as source:
        if continuity or resilient:
            from relay.continuity import ENABLE, END, BREAK, RECOVER
            send(conn, 20, (RECOVER if resilient else ENABLE)[3] + owner, 1)
        media(conn, 18, 0, HEADERS[kbps])
        media(conn, 9, 0, b"\x17\0\0\0\0" + source.streams.video[0].codec_context.extradata)
        media(conn, 8, 0, b"\xaf\0" + source.streams.audio[0].codec_context.extradata)
        started = time.monotonic()
        before = during = None
        for packet in source.demux():
            if not packet.size or packet.pts is None or packet.pts < 0:
                continue
            stamp = int(1000 * packet.pts * packet.time_base + .5)
            if stamp >= seconds * 1000:
                break
            time.sleep(max(0, started + stamp / 1000 - time.monotonic()))
            if fault and stamp >= 3400 and before is None:
                before = lab.health()
                lab.mocks[1].interrupt(2)
            if fault and stamp >= 5200 and during is None:
                during = lab.health()
            if packet.stream.type == "video":
                media(conn, 9, stamp, bytes([0x17 if packet.is_keyframe else 0x27, 1, 0, 0, 0]) + bytes(packet))
            else:
                if audio_gap_ms and audio_gap_ms[0] <= stamp < audio_gap_ms[1]:
                    continue
                media(conn, 8, stamp, b"\xaf\x01" + bytes(packet))
        if (continuity or resilient) and (stop or update):
            send(conn, 20, (END if stop else BREAK)[3], 1)
        time.sleep(.2)
        return {"before": before, "during": during, "after": lab.health()}


def hashes(file):
    """Compare original RTMP access units. Do not normalize timestamps or remux."""
    result = {8: [], 9: []}
    with file.open("rb") as src:
        read(src, 13)
        while header := src.read(11):
            if len(header) != 11:
                raise ValueError("Truncated FLV")
            kind = header[0]
            payload = read(src, int.from_bytes(header[1:4]))
            read(src, 4)
            if kind in result and payload[1] == 1:
                result[kind].append(hashlib.sha256(payload).digest())
    return result


def compare(lab, *, references=None, sample=None):
    from overlay_preview import codes_in, continuous_aac
    from wire import TEST_CODES
    dummy = {hashlib.sha256(value.encode()).hexdigest() for value in TEST_CODES}
    result = {}
    reference = {8: lab.gateway.audio_tags, 9: lab.gateway.video_tags}
    # Every recovered segment must be a contiguous subsequence of the original.
    for mock in lab.mocks:
        state = {"metadata": True, "same_bytes": True, "decoded_video": 0, "decoded_audio": 0,
                 "packet_mismatches": 0, "marker_hits": 0, "corrupt": 0, "segments": len(mock.captures),
                 "transport_errors": len(mock.errors), "tls_handshakes": mock.handshakes, "valid_format": True,
                 "non_silent_audio": 0, "aac_continuous": True, "samples": 0, "test_codes": 0,
                 "lightning_matches": 0, "cashu_matches": 0, "center_changes": 0, "segment_info": []}
        for i, header in enumerate(mock.captures):
            path = mock.directory / f"wire-{i}.flv"
            arrivals = read_arrivals(mock.directory / f"arrival-{i}.csv")
            state["aac_continuous"] &= continuous_aac(arrivals["a"])
            previous = None
            state["segment_info"].append({**header, "continuous_aac": continuous_aac(arrivals["a"]),
                                          "video_timing": packet_summary(arrivals["v"]),
                                          "audio_timing": packet_summary(arrivals["a"])})
            if not header["video"] or not header["audio"]:
                state["metadata"] = False
                state["valid_format"] = False
                continue
            state["metadata"] &= all(header.get(k) is True for k in
                                      ("metadata", "avc_config", "aac_config", "first_idr", "headers_before_media"))
            for kind, data in hashes(path).items():
                state["same_bytes"] &= bool(data) and b"".join(data) in b"".join(reference[kind])
            streams = ffprobe(path)
            state["packet_mismatches"] += packets(path, arrivals, streams)
            state["valid_format"] &= (
                any(s.get("codec_name") == "h264" and s.get("width") == 1920 and s.get("height") == 1080 for s in streams)
                and any(s.get("codec_name") == "aac" and s.get("channels") == 2 and s.get("sample_rate") == "44100"
                        for s in streams))
            video = audio = 0
            with av.open(str(path)) as container:
                for stream in container.streams:
                    stream.codec_context.options = {"err_detect": "explode"}
                    stream.codec_context.thread_count = 3 if stream.type == "video" else 1
                for frame in container.decode():
                    state["corrupt"] += int(frame.is_corrupt)
                    if isinstance(frame, av.AudioFrame):
                        audio += 1
                        state["non_silent_audio"] += int(np.max(np.abs(frame.to_ndarray())) > .00001)
                    else:
                        video += 1
                        y, _, v = yuv(frame)
                        state["marker_hits"] += int(marker(v))
                        if video % 30 or references is None:
                            continue
                        state["samples"] += 1
                        center = y[235:900:6, 425:1450:6].astype(np.int16)
                        if previous is not None and np.mean(np.abs(center - previous)) > .5:
                            state["center_changes"] += 1
                        previous = center
                        codes = codes_in(y[:510, 1600:])
                        state["lightning_matches"] += int(bool(codes & references["lightning"]))
                        state["cashu_matches"] += int(bool(codes & references["cashu"]))
                        state["test_codes"] += int(bool(codes_in(y[670:1000, 1540:1870]) & dummy))
                        if sample is not None and (codes & references["lightning"] or video >= 240):
                            frame.to_image().save(sample, quality=94)
                            sample = None
            state["decoded_audio"] += audio
            state["decoded_video"] += video
            state["packet_mismatches"] += abs(video - header["video"]) + abs(audio - header["audio"])
        state["verified"] = bool(state["metadata"] and state["same_bytes"] and state["valid_format"]
                                 and state["decoded_video"] and state["decoded_audio"] and state["non_silent_audio"]
                                 and not any(state[k] for k in ("packet_mismatches", "marker_hits", "corrupt",
                                                                 "transport_errors")))
        if references is not None:
            state["verified"] &= (state["test_codes"] == 0 and state["lightning_matches"] >= 3 and
                                  (not references["cashu"] or state["cashu_matches"] >= 3) and
                                  state["center_changes"] > 0)
        result[mock.name] = state
    return result


def check_camera_gap():
    """Verify the relay can keep one video session through an AAC interruption."""
    from wire import read_arrivals
    with tempfile.TemporaryDirectory(dir=ROOT / ".private") as temp:
        with Lab(temp, 35) as lab:
            feed(lab, fault=False, audio_gap_ms=(3000, 9000))
        results = compare(lab)
        if lab.gateway.sessions != 1:
            raise RuntimeError("Publisher did not stay connected")
        for mock in lab.mocks:
            result = results[mock.name]
            if not result["verified"] or result["segments"] != 1:
                raise RuntimeError("Receiver did not keep a valid media session")
            rows = read_arrivals(mock.directory / "arrival-0.csv")
            for kind, packets_in in rows.items():
                stamps = [row[1] for row in packets_in]
                if not stamps or stamps[0] >= 3000 or stamps[-1] < 9000:
                    raise RuntimeError("Capture does not span camera gap")
                gaps = [b - a for a, b in zip(stamps, stamps[1:])]
                if min(gaps) <= 0 or (kind == "v" and max(gaps) > 34) or (
                        kind == "a" and not 6000 <= max(gaps) <= 6050):
                    raise RuntimeError("Unexpected media timing during camera gap")
        return results


def isolated_check():
    os.umask(0o077)
    Clip()
    EVIDENCE.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".private") as temp:
        with Lab(temp, 30) as lab:
            data = feed(lab)
        data["receivers"] = compare(lab)
        good = (all(r["verified"] for r in data["receivers"].values()) and
                data["after"]["nginx"]["publishers"] == 1 and lab.gateway.sessions == 1 and
                data["before"]["home_detection"] == data["after"]["home_detection"] == "live" and
                data["during"]["home_detection"] == "unknown" and
                data["receivers"]["youtube"]["segments"] == 1 and data["receivers"]["zap"]["segments"] == 2 and
                data["during"]["outputs"]["youtube"]["received_avc"] >
                data["before"]["outputs"]["youtube"]["received_avc"] + 35)
        data.update(verified=good, public=False, source="synthetic local fixture only")
        path = EVIDENCE / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-relay-isolated.json")
        save(path, data)
        print(path.name, data["receivers"], "verified", good)
        return int(not good)


if __name__ == "__main__":
    raise SystemExit(isolated_check())
