"""Single-publisher synthetic RTMP sink. Preserve every media tag and its arrival time."""
import io
import secrets
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

from fixture import Endpoint

APP = "g1-laboratory"
MAX_MESSAGE = 2 * 1024 * 1024
MAX_RECORDING = 2_800_000_000
FLV_HEADER = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"


def read(stream, length):
    data = stream.read(length)
    if not data or len(data) != length:
        raise EOFError
    return data


def amf(value):
    if value is None:
        return b"\x05"
    if isinstance(value, str):
        data = value.encode()
        return b"\x02" + len(data).to_bytes(2) + data
    if isinstance(value, dict):
        return b"\x03" + b"".join(amf(k)[1:] + amf(v) for k, v in value.items()) + b"\x00\x00\x09"
    return b"\x00" + struct.pack(">d", value)


def decode(stream, depth=0):
    if depth > 4:
        raise ValueError("AMF depth")
    kind = read(stream, 1)[0]
    if kind == 0:
        return struct.unpack(">d", read(stream, 8))[0]
    if kind == 1:
        return bool(read(stream, 1)[0])
    if kind == 2:
        length = int.from_bytes(read(stream, 2))
        return read(stream, length).decode() if length else ""
    if kind in (5, 6):
        return None
    if kind in (3, 8):
        if kind == 8:
            read(stream, 4)
        result = {}
        for _ in range(128):
            length = int.from_bytes(read(stream, 2))
            if not length and read(stream, 1) == b"\x09":
                return result
            key = read(stream, length).decode()
            result[key] = decode(stream, depth + 1)
    raise ValueError("AMF type")


def send(conn, kind, body, stream_id=0):
    head = b"\x03\x00\x00\x00" + len(body).to_bytes(3) + bytes([kind]) + stream_id.to_bytes(4, "little")
    conn.sendall(head + b"\xc3".join(body[i:i + 128] for i in range(0, len(body), 128)))


def reply(conn, stream_id, *fields):
    send(conn, 20, b"".join(map(amf, fields)), stream_id)


@dataclass
class Header:
    stamp: int = 0
    delta: int = 0
    kind: int = 0
    length: int = 0
    stream: int = 0
    extended: bool = False
    body: bytearray = field(default_factory=bytearray)


def messages(conn, stream):
    chunk = 128
    states = {}
    total = last_ack = 0
    while True:
        initial = read(stream, 1)[0]
        fmt = initial >> 6
        csid = initial & 63
        if csid < 2:
            csid = 64 + int.from_bytes(read(stream, csid + 1), "little")
        if (csid not in states and (fmt or len(states) >= 16)):
            raise ValueError("RTMP chunk stream")
        state = states.setdefault(csid, Header())
        if fmt != 3 and state.body:
            raise ValueError("Incomplete message")
        head = read(stream, (11, 7, 3)[fmt]) if fmt < 3 else b""
        if fmt < 3:
            ts = int.from_bytes(head[:3])
            state.extended = ts == 0xffffff
            if fmt < 2:
                state.length = int.from_bytes(head[3:6])
                state.kind = head[6]
                if not 0 < state.length <= MAX_MESSAGE:
                    raise ValueError("RTMP message length")
            if fmt == 0:
                state.stream = int.from_bytes(head[7:11], "little")
        if state.extended:
            ts = int.from_bytes(read(stream, 4))
        if fmt == 0:
            state.stamp = ts
            state.delta = ts
        elif not state.body:
            if fmt != 3:
                state.delta = ts
            state.stamp = (state.stamp + state.delta) & 0xffffffff
        size = min(chunk, state.length - len(state.body))
        state.body.extend(read(stream, size))
        total += size + 1 + len(head) + (4 if state.extended else 0)
        if total - last_ack > 1_000_000:
            send(conn, 3, (total & 0xffffffff).to_bytes(4))
            last_ack = total
        if len(state.body) == state.length:
            payload = bytes(state.body)
            state.body.clear()
            if state.kind == 1:
                chunk = int.from_bytes(payload)
                if not 64 <= chunk <= 65536:
                    raise ValueError("Invalid chunk size")
            else:
                yield state.kind, state.stream, state.stamp, payload


def flv_tag(kind, stamp, payload):
    header = bytes([kind]) + len(payload).to_bytes(3)
    header += (stamp & 0xffffff).to_bytes(3) + bytes([stamp >> 24, 0, 0, 0])
    return header + payload + (len(payload) + 11).to_bytes(4)


class Receiver(Endpoint):
    def __init__(self, bind, peer, directory, port=0, *, invite=None):
        self.directory = Path(directory)
        self.route = "poc-" + secrets.token_hex(12)
        self.captures = []
        self.bytes = 0
        self.video_count = self.audio_count = 0
        self.first_video = self.last_video = None
        super().__init__(bind, peer, port, invite=invite)

    def handle(self, conn):
        with conn.makefile("rb") as stream:
            if read(stream, 1) != b"\x03":
                raise ValueError("RTMP version")
            c1 = read(stream, 1536)
            marker = b"G1SINK/" + self.route.encode()
            conn.sendall(b"\x03" + bytes(8) + marker + secrets.token_bytes(1528 - len(marker)) + c1)
            read(stream, 1536)
            connected = created = False
            incoming = messages(conn, stream)
            for kind, sid, stamp, payload in incoming:
                if kind in (3, 4, 5, 6):
                    continue
                if kind != 20 or len(payload) > 8192:
                    raise ValueError("Expected RTMP command")
                msg = io.BytesIO(payload)
                name, txn, obj = decode(msg), decode(msg), decode(msg)
                if name == "connect" and not connected and isinstance(obj, dict) and obj.get("app") == APP:
                    connected = True
                    send(conn, 5, (2_500_000).to_bytes(4))
                    send(conn, 6, (2_500_000).to_bytes(4) + b"\x02")
                    reply(conn, 0, "_result", txn, {"fmsVer": "FMS/3,0,1,123", "capabilities": 31},
                          {"level": "status", "code": "NetConnection.Connect.Success", "objectEncoding": 0})
                elif connected and name in ("releaseStream", "FCPublish"):
                    reply(conn, 0, "_result", txn, None, None)
                elif connected and name == "createStream" and not created:
                    created = True
                    reply(conn, 0, "_result", txn, None, 1)
                elif created and sid == 1 and name == "publish" and decode(msg) == self.route:
                    reply(conn, 1, "onStatus", 0, None,
                          {"level": "status", "code": "NetStream.Publish.Start", "description": "G1"})
                    self.capture(incoming)
                    return
                else:
                    self.rejected += 1
                    return

    def capture(self, incoming):
        if self.sessions >= 12:
            raise ValueError("Retry limit")
        index = self.sessions
        self.sessions += 1
        path = self.directory / f"wire-{index}.flv"
        arrival = self.directory / f"arrival-{index}.csv"
        entry = {"metadata": False, "avc_config": False, "aac_config": False,
                 "first_idr": None, "video": 0, "audio": 0, "headers_before_media": True}
        self.captures.append(entry)
        with path.open("xb") as output, arrival.open("x") as timeline:
            output.write(FLV_HEADER)
            timeline.write("arrival_ns,type,rtmp_ms,bytes,key\n")
            for kind, sid, stamp, data in incoming:
                now = time.monotonic_ns()
                if kind in (3, 4, 5, 6):
                    continue
                if kind == 20:  # one publish per connection
                    command = decode(io.BytesIO(data))
                    if command not in ("deleteStream", "FCUnpublish", "closeStream"):
                        self.rejected += 1
                    break
                if sid != 1 or kind not in (8, 9, 18):
                    raise ValueError("Unexpected RTMP media")
                if kind == 18:
                    envelope = amf("@setDataFrame")
                    entry["metadata"] = data.startswith(envelope + amf("onMetaData"))
                    if data.startswith(envelope):
                        data = data[len(envelope):]  # FLV script-data tag carries onMetaData
                elif kind == 9:
                    if len(data) < 5 or data[0] & 15 != 7:
                        raise ValueError("Expected AVC")
                    if data[1] == 0:
                        entry["avc_config"] = data[5:6] == b"\x01" and len(data) > 14
                    elif data[1] == 1:
                        if not entry["metadata"] or not entry["avc_config"]:
                            entry["headers_before_media"] = False
                        key = data[0] >> 4 == 1
                        if entry["first_idr"] is None:
                            from fixture import nals
                            entry["first_idr"] = key and any(u[0] & 31 == 5 for u in nals(data[5:]))
                        self.video_count += 1
                        entry["video"] += 1
                        self.last_video = now / 1e9
                        if self.first_video is None:
                            self.first_video = self.last_video
                        timeline.write(f"{now},v,{stamp},{len(data)},{int(key)}\n")
                else:
                    if len(data) < 2 or data[0] >> 4 != 10:
                        raise ValueError("Expected AAC")
                    if data[1] == 0:
                        entry["aac_config"] = len(data) >= 4
                    else:
                        if not entry["metadata"] or not entry["aac_config"]:
                            entry["headers_before_media"] = False
                        self.audio_count += 1
                        entry["audio"] += 1
                        timeline.write(f"{now},a,{stamp},{len(data)},0\n")
                tag = flv_tag(kind, stamp, data)
                self.bytes += len(tag)
                if self.bytes > MAX_RECORDING:
                    raise ValueError("Private capture limit")
                output.write(tag)
                if kind == 9 and self.video_count % 30 == 0:
                    timeline.flush()
                    output.flush()
