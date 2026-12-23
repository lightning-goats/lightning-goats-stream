"""Private commissioning test. Only synthetic AVC/AAC and loopback mock targets."""
from datetime import datetime, timezone
import hashlib
import inspect
import io
import json
import os
import subprocess
import sys

import av
from fixture import CACHE, Endpoint, nals, tcp_counters
from receiver import Receiver, flv_tag
from relay_test import Mock
from relay.ingress import HEAD
from station import PRIVATE, load_json, ssh, write_evidence, invoke

BASE = """
from pathlib import Path
from contextlib import ExitStack, suppress
import contextlib, hashlib, hmac, io, ipaddress, json, os, secrets, socket, ssl, struct, sys, tempfile, threading, time
os.umask(0o077)
role=sys.argv[1]
bundle=Path.home()/'.lightning-goats-shield/staging'/sys.argv[2]
root=bundle.parent.parent/('private-'+role)
sys.path.insert(0,str(bundle))
from studio import integrity
assert integrity()==role
from relay.security import exclusive, load_json, client_context, server_context, generate_identity, read_private, PORT, LOOPBACK
from relay.link import validate_network
from relay.status import der
from relay.rtmp import amf, decode, messages, read, reply, send
net=validate_network(load_json(root/'network.json'))
local,peer=net['local'],net['peer']
"""


def home():
    ctx = client_context(root / "gateway.pem")
    ctx.load_cert_chain(root / "observer.pem", root / "observer.key")
    with socket.create_connection((peer, PORT), 5, source_address=(local, 0)) as raw, \
            ctx.wrap_socket(raw, server_hostname=peer) as conn:
        assert hmac.compare_digest(conn.getpeercert(binary_form=True), der(root / "gateway.pem"))
        assert conn.recv(32) == b"FIXTURE-ONLY"
        start = time.monotonic()
        while wire := sys.stdin.buffer.read(9):
            kind, stamp, size = struct.unpack(">BII", wire)
            delay = start + stamp/1000 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            conn.sendall(wire + read(sys.stdin.buffer, size))
        conn.sendall(bytes(9))
        assert conn.recv(12) == b"RECEIVED"


def edge():
    from relay.ingress import packets
    from relay.nginx import Instance
    from relay.publisher import LocalPublisher
    ctx = server_context(root)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cadata=read_private(root / "observer.pem").decode("ascii"))
    with exclusive(root), tempfile.TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp)
        if Path("/run/lightning-goats-relay/window.json").exists():
            raise ValueError("Session armed")
        generate_identity(work, LOOPBACK, lab=True)
        with ExitStack() as stack:
            mocks = [stack.enter_context(Mock(work, name)) for name in ("youtube", "zap")]
            bridges = [stack.enter_context(Bridge(m.target, mock_ca=work / "gateway.pem")) for m in mocks]
            instance = stack.enter_context(Instance(work, bundle / "module/ngx_rtmp_module.so",
                                                   [b.target.push(b.port) for b in bridges]))
            listener = stack.enter_context(socket.socket())
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((local, PORT))
            listener.settimeout(18)
            listener.listen(1)
            print("private-ready", flush=True)
            client, remote = listener.accept()
            with client:
                assert remote[0] == peer
                client.settimeout(8)
                with ctx.wrap_socket(client, server_side=True) as conn, conn.makefile("rb") as stream:
                    assert hmac.compare_digest(conn.getpeercert(binary_form=True), der(root / "observer.pem"))
                    conn.sendall(b"FIXTURE-ONLY")
                    def source():
                        for _ in range(1000):
                            kind, stamp, size = struct.unpack(">BII", read(stream, 9))
                            if not kind:
                                return
                            assert size <= 1024*1024 and stamp < 10000
                            yield kind, 1, stamp, read(stream, size)
                    with LocalPublisher(instance.ingest, instance.owner.issue()) as out:
                        for kind, stamp, payload in packets(source()):
                            out.forward(kind, stamp, payload)
                        time.sleep(.5)
                        if not all(b.publishing for b in bridges):
                            stats = [instance.status(), [b.health() for b in bridges],
                                     [[m.sessions,m.video_count,m.handshakes,m.errors] for m in mocks]]
                            print("HEALTH", json.dumps(stats), file=sys.stderr, flush=True)
                            raise RuntimeError("No response")
                    conn.sendall(b"RECEIVED")
            time.sleep(.4)
        for mock in mocks:
            assert mock.sessions == 1 and not mock.errors
            assert all(mock.captures[0][k] for k in ("metadata","headers_before_media","first_idr","avc_config","aac_config"))
            blob = (mock.directory / "wire-0.flv").read_bytes()
            sys.stdout.buffer.write(len(blob).to_bytes(4,"big")+blob)
        sys.stdout.buffer.flush()


def remote_program(role):
    sources = [BASE]
    if role == "lg1":
        sources += ["from relay.egress import Target, Bridge",
                    "APP='g1-laboratory'\nFLV_HEADER=bytes.fromhex('464c5601050000000900000000')",
                    "MAX_RECORDING=12_000_000", "class RunError(Exception): pass"]
        for part in (tcp_counters, Endpoint, flv_tag, nals, Receiver, Mock, edge):
            sources.append(inspect.getsource(part).replace("from fixture import nals", ""))
        sources.append("edge()")
    else:
        sources += [inspect.getsource(home), "home()"]
    digest = load_json(PRIVATE / (role+"-release.json"))["sha256"]
    return ssh(role, ["python3","-I","-B","-c","\n".join(sources),role,role+"-"+digest[:16]])


def fixture():
    import struct
    stream = io.BytesIO()
    expected = {8: [], 9: []}
    def write(kind, stamp, payload):
        stream.write(struct.pack(">BII", kind, stamp, len(payload))+payload)
        if kind in expected and payload[1] == 1:
            expected[kind].append(hashlib.sha256(payload).digest())
    with av.open(str(CACHE)) as source:
        write(18, 0, HEAD)
        write(9, 0, b"\x17\0\0\0\0" + source.streams.video[0].codec_context.extradata)
        write(8, 0, b"\xaf\0" + source.streams.audio[0].codec_context.extradata)
        for packet in source.demux():
            if not packet.size or packet.pts is None or packet.pts < 0:
                continue
            stamp = int(1000*packet.pts*packet.time_base + .5)
            if stamp >= 8000:
                break
            if packet.stream.type == "video":
                write(9, stamp, bytes([0x17 if packet.is_keyframe else 0x27,1,0,0,0])+bytes(packet))
            else:
                write(8, stamp, b"\xaf\1"+bytes(packet))
    return stream.getvalue(), expected


def inspect_flv(blob, expected):
    from relay.rtmp import read
    hashes = {8: [], 9: []}
    src = io.BytesIO(blob)
    read(src, 13)
    while head := src.read(11):
        payload = read(src, int.from_bytes(head[1:4],"big"))
        read(src,4)
        if head[0] in hashes and payload[1] == 1:
            hashes[head[0]].append(hashlib.sha256(payload).digest())
    result = {"video":0, "audio":0, "corrupt":0, "identical":hashes==expected}
    with av.open(io.BytesIO(blob), format="flv") as media:
        for frame in media.decode():
            if isinstance(frame,av.VideoFrame):
                result.update(width=frame.width, height=frame.height)
                result["video"] += 1
            elif isinstance(frame,av.AudioFrame):
                result["audio"] += 1
            result["corrupt"] += int(frame.is_corrupt)
    return result


def main():
    from relay.rtmp import read
    os.umask(0o077)
    media, expected = fixture()
    status = invoke("lg1", "station-status")
    if status["requested"] or status["armed"] or status["publisher"] or not status["fresh"]:
        raise RuntimeError("Station unavailable")
    with subprocess.Popen(remote_program("lg1"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, bufsize=0) as lg:
        if lg.stdout.readline() != b"private-ready\n":
            raise RuntimeError("Mock initialization failed")
        print("LG1 lab online. Sending synthetic media over private HOME link.", flush=True)
        src = subprocess.run(remote_program("home"), input=media, capture_output=True, timeout=32)
        out, err = lg.communicate(timeout=30)
        if src.returncode or lg.returncode:
            for step, detail in (("home",src.stderr),("lg1",err)):
                import re
                for line in detail.splitlines():
                    if line.startswith(b"HEALTH "):
                        print(line[:750])
                print(step, re.findall(rb'line (\d+), in (\w+)',detail)[-3:])
            raise RuntimeError("Synthetic transfer failed")
    result = {"synthetic":True, "public":False}
    src = io.BytesIO(out)
    for label in ("youtube_mock","zap_mock"):
        result[label] = inspect_flv(read(src,int.from_bytes(read(src,4),"big")), expected)
    result["verified"] = all(row["identical"] and not row["corrupt"] and row["video"]==len(expected[9])==240
                             and row["audio"]==len(expected[8]) and (row["width"],row["height"])==(1920,1080)
                             for row in (result["youtube_mock"],result["zap_mock"]))
    print(result)
    write_evidence(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-station"),result)
    return int(not result["verified"])


if __name__ == "__main__":
    sys.exit(main())
