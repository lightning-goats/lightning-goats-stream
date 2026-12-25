"""Bounded AMF0 and RTMP chunk codec shared by the gateway and test sinks."""
import struct
from dataclasses import dataclass, field

MAX_MESSAGE = 2 * 1024 * 1024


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


def send(conn, kind, body, stream_id=0, *, timestamp=0):
    if not 0 <= timestamp < 0xffffff:
        raise ValueError("Expected short control timestamp")
    head = (b"\x03" + timestamp.to_bytes(3) + len(body).to_bytes(3) +
            bytes([kind]) + stream_id.to_bytes(4, "little"))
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
