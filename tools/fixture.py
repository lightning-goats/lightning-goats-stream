"""Private, read-only RTP over RTSP/TCP fixture. No publisher or forwarding interfaces."""
import base64
import collections
import contextlib
import ipaddress
import json
import os
import re
import secrets
import select
import socket
import struct
import subprocess
import threading
import time
from urllib.parse import urlsplit

from device import ROOT, RunError
from paired_lan import PairedOpen

CACHE = ROOT / ".private/fixture-v1.mp4"
PERIOD = 512 / 30  # exactly 735 AAC access units at 44100 Hz
HEADER = struct.Struct(">BBHII")


def generate(path=CACHE, *, bad=False, program=False, hevc=False):
    """Source ID and flash are embedded before encoding, independent of the Android overlay."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    filters = [
        "drawbox=96:244:440:64:black:t=fill",
        "drawbox=112:346:200:144:black:t=fill",
        "drawbox=112:346:200:144:white:t=fill:enable='lt(mod(n+98,128),3)'",
        "drawtext=font=monospace:text='RTSP   %{pts\\:hms}   %{n}':x=105:y=162:"
        "fontsize=44:fontcolor=white:box=1:boxcolor=black@0.8:boxborderw=10",
    ]
    for bit in range(9):
        filters.append(f"drawbox={112+bit*46}:252:38:48:white:t=fill:"
                       f"enable='mod(floor(n/{1 << bit}),2)'")
    if program:
        filters += [
            "drawbox=0:0:720:52:black:t=fill",
            "drawbox=0:1048:1920:32:black:t=fill",
            "drawbox=0:1048:450:32:yellow:t=fill",
            "drawbox=780:80:260:60:green:t=fill:enable='lt(mod(n,150),60)'",
        ]
        for bit in range(20):
            filters.append(f"drawbox={bit*36}:0:36:52:white:t=fill:enable='mod(floor(n/{1<<bit}),2)'")
    if bad:
        filters += ["drawbox=0:0:64:64:magenta:t=fill", "drawbox=64:0:64:64:cyan:t=fill",
                    "drawbox=128:0:64:64:magenta:t=fill", "drawbox=192:0:64:64:cyan:t=fill",
                    "select='not(between(n,60,100))'"]
    if hevc:
        filters.append("scale=2560:1440")
    tone_sample = 44100 + (22050 if bad else 0)
    audio = (f"aevalsrc=if(lt(mod(n+{188160-tone_sample}\\,188160)\\,4410)\\,"
             "0.62*sin(2*PI*1000*t)\\,0):s=44100")
    video = ["-c:v", "libx264", "-threads", "4", "-preset", "veryfast", "-b:v", "5M",
             "-maxrate", "5M", "-bufsize", "5M", "-x264-params", "scenecut=0:threads=4"]
    if hevc:
        video = ["-c:v", "libx265", "-preset", "ultrafast", "-b:v", "5M",
                 "-x265-params", "pools=4:log-level=error:scenecut=0"]
    temp = path.with_suffix(".tmp.mp4")
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
            "testsrc2=size=1920x1080:rate=30", "-f", "lavfi", "-i", audio,
            "-vf", ",".join(filters), "-fps_mode", "passthrough", *video,
            "-g", "60", "-bf", "0", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
            "-color_trc", "bt709", "-color_primaries", "bt709", "-color_range", "tv",
            "-c:a", "aac", "-profile:a", "aac_low", "-ac", "2", "-ar", "44100",
            "-b:a", "128k", "-t", str(PERIOD), "-movflags", "+faststart", str(temp)]
    try:
        subprocess.run(args, check=True, timeout=180)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


class Endpoint:
    """Allow a single active TCP connection from a known peer. No wildcard listeners."""
    def __init__(self, bind, peer, port=0, *, invite=None):
        local = ipaddress.IPv4Address(bind)
        remote = ipaddress.IPv4Address(peer)
        networks = ["192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12"]
        for ip in (local, remote):
            if ip != ipaddress.IPv4Address("127.0.0.1") and not any(ip in ipaddress.ip_network(s) for s in networks):
                raise RunError("Only LAN or loopback sockets are permitted")
        if local.is_loopback != remote.is_loopback or port in (1935, 8089, 554):
            raise RunError("Invalid test route")
        self.peer = peer
        self.stop = threading.Event()
        self.active = None
        self.errors = []
        self.rejected = self.sessions = 0
        self.pause_until = 0
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.outbound = None
        if invite is not None:
            self.outbound = PairedOpen(bind, peer, port, invite)
            self.listener = None
            self.port = port
            return
        self.listener = socket.socket()
        self.listener.settimeout(0.2)
        try:
            # Sequential LAN trials use the same approved ports. Do not set
            # SO_REUSEPORT or share a live listener with a different process.
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.listener.bind((bind, port))
            self.port = self.listener.getsockname()[1]
            self.listener.listen(1)
        except OSError:
            self.listener.close()
            raise

    def signal(self, sample):
        if self.outbound:
            self.outbound.signal(sample)

    def __enter__(self):
        self.thread.start()
        return self

    def interrupt(self, seconds=3):
        self.pause_until = time.monotonic() + seconds
        conn = self.active
        if conn:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)

    def __exit__(self, *_):
        self.stop.set()
        self.interrupt()
        if self.listener is not None:
            self.listener.close()
        self.thread.join(5)
        if self.thread.is_alive():
            raise RunError("Test listener did not stop")

    def serve(self):
        while not self.stop.is_set():
            if self.outbound:
                if not self.outbound.ready.wait(.2):
                    continue
                if self.stop.wait(max(0, self.pause_until - time.monotonic())):
                    return
                try:
                    conn = self.outbound.connect()
                    address = conn.getpeername()
                except (OSError, RunError) as exc:
                    if not self.stop.is_set():
                        self.errors.append(type(exc).__name__)
                    return
            else:
                try:
                    conn, address = self.listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    return
            with conn:
                if address[0] != self.peer or time.monotonic() < self.pause_until:
                    self.rejected += 1
                    continue
                self.active = conn
                conn.settimeout(6)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                try:
                    self.handle(conn)
                except (EOFError, ConnectionError, TimeoutError):
                    pass
                except Exception as exc:
                    if not self.stop.is_set() and time.monotonic() >= self.pause_until:
                        self.errors.append(type(exc).__name__)
                finally:
                    self.active = None


def parameter_sets(extra, hevc):
    if hevc:
        pos = 23
        units = {}
        for _ in range(extra[22]):
            kind = extra[pos] & 63
            count = int.from_bytes(extra[pos + 1:pos + 3])
            pos += 3
            for _ in range(count):
                size = int.from_bytes(extra[pos:pos + 2])
                pos += 2
                units[kind] = extra[pos:pos + size]
                pos += size
        return [units[n] for n in (32, 33, 34)]
    size = int.from_bytes(extra[6:8])
    pos = 8 + size + 1
    return [extra[8:8 + size], extra[pos + 2:pos + 2 + int.from_bytes(extra[pos:pos + 2])]]


def nals(data):
    offset = 0
    while offset < len(data):
        size = int.from_bytes(data[offset:offset + 4])
        offset += 4
        if size == 0 or offset + size > len(data):
            raise ValueError("Invalid length-prefixed NAL")
        yield data[offset:offset + size]
        offset += size


def fragments(unit, hevc=False):
    if len(unit) <= 1300:
        yield unit
        return
    if hevc:
        header = bytes([(unit[0] & 129) | (49 << 1), unit[1]])
        kind = (unit[0] >> 1) & 63
        body = unit[2:]
    else:
        header = bytes([(unit[0] & 224) | 28])
        kind = unit[0] & 31
        body = unit[1:]
    for start in range(0, len(body), 1280):
        flags = (128 if start == 0 else 0) | (64 if start + 1280 >= len(body) else 0)
        yield header + bytes([kind | flags]) + body[start:start + 1280]


def nested_adts(payload):
    """Match the observed INSTAR packet layout using our synthetic LC 44.1 kHz stereo AUs."""
    raw = payload[4:]
    length = len(raw) + 7
    if len(raw) == 0 or length >= 8192 or payload[:4] != struct.pack(">HH", 16, len(raw) << 3):
        raise RunError("Unexpected fixture AAC size")
    header = bytes((255, 241, 0x50, 0x80 | (length >> 11), (length >> 3) & 255,
                    (length & 7) << 5 | 31, 252))
    return struct.pack(">HH", 16, length << 3) + header + raw


class Clip:
    def __init__(self, path=CACHE):
        import av
        if not path.exists():
            generate(path)
        self.events = []
        with av.open(str(path)) as container:
            stream = container.streams.video[0]
            self.hevc = stream.codec_context.name == "hevc"
            data = stream.codec_context.extradata
            params = [base64.b64encode(b).decode() for b in parameter_sets(data, self.hevc)]
            if self.hevc:
                video = "H265"
                fmtp = ";".join(f"sprop-{name}={value}" for name, value in zip(("vps", "sps", "pps"), params))
            else:
                video = "H264"
                fmtp = f"packetization-mode=1;profile-level-id={data[1:4].hex()};sprop-parameter-sets={','.join(params)}"
            asc = container.streams.audio[0].codec_context.extradata[:2].hex()
            self.sdp = "\r\n".join([
                "v=0", "o=- 10 1 IN IP4 127.0.0.1", "s=G1", "c=IN IP4 0.0.0.0",
                "t=0 0", "a=control:*", "a=range:npt=0-", "m=video 0 RTP/AVP 96",
                f"a=rtpmap:96 {video}/90000", "a=framerate:30", f"a=fmtp:96 {fmtp}", "a=control:trackID=0",
                "m=audio 0 RTP/AVP 97", "a=rtpmap:97 MPEG4-GENERIC/44100/2",
                "a=fmtp:97 streamtype=5;profile-level-id=1;mode=AAC-hbr;"
                f"config={asc};sizelength=13;indexlength=3;indexdeltalength=3",
                "a=control:trackID=1", "",
            ]).encode()
            for packet in container.demux():
                if packet.pts is None or packet.pts < 0:
                    continue
                at = float(packet.pts * packet.time_base)
                if packet.stream.type == "audio":
                    payloads = [struct.pack(">HH", 16, packet.size << 3) + bytes(packet)]
                    self.events.append((at, 1, payloads))
                else:
                    payloads = [frag for unit in nals(bytes(packet)) for frag in fragments(unit, self.hevc)]
                    self.events.append((at, 0, payloads))
        self.events.sort(key=lambda event: event[:2])
        if collections.Counter(e[1] for e in self.events) != {0: 512, 1: 735}:
            raise RunError("Expected 512 video and 735 audio frames in fixture")


class Fixture(Endpoint):
    def __init__(self, bind, peer, clip, port=0, *, auth=None, invite=None):
        self.clip = clip
        self.auth = auth
        self.epochs = []
        super().__init__(bind, peer, port, invite=invite)

    def handle(self, conn):
        channels = {}
        session = secrets.token_hex(6)
        incoming = bytearray()
        seq = [100, 200]
        base = [0xffff0000, 0xffff8000]  # exercise 32-bit timestamp rollover immediately
        rates = [90000, 44100]
        ssrc = [secrets.randbits(32), secrets.randbits(32)]
        epoch = None
        index = loop = 0
        while not self.stop.is_set():
            wait = 3
            if epoch:
                at, track, payloads = self.clip.events[index]
                pts = loop * PERIOD + at
                wait = max(0, epoch + pts - time.monotonic())
            if select.select([conn], [], [], wait)[0]:
                chunk = conn.recv(8192)
                if not chunk:
                    return
                incoming.extend(chunk)
                if len(incoming) > 65536:
                    raise ValueError("Oversized RTSP request")
                while incoming:
                    if incoming[0] == 36:  # interleaved RTCP receiver reports
                        if len(incoming) < 4 or len(incoming) < 4 + int.from_bytes(incoming[2:4]):
                            break
                        del incoming[:4 + int.from_bytes(incoming[2:4])]
                        continue
                    end = incoming.find(b"\r\n\r\n")
                    if end < 0:
                        break
                    request = bytes(incoming[:end]).decode("ascii")
                    del incoming[:end + 4]
                    line, *fields = request.split("\r\n")
                    method, url, version = line.split(" ")
                    headers = {f.partition(":")[0].lower(): f.partition(":")[2].strip() for f in fields}
                    cseq = int(headers["cseq"])
                    path = urlsplit(url).path
                    if version != "RTSP/1.0" or path not in ("/fixture", "/fixture/", "/fixture/trackID=0", "/fixture/trackID=1", "*"):
                        raise ValueError("Unexpected RTSP route")
                    response = "200 OK"
                    extra = []
                    body = b""
                    if self.auth and headers.get("authorization") != self.auth and method != "OPTIONS":
                        response = "401 Unauthorized"
                        extra.append('WWW-Authenticate: Basic realm="G1"')
                    elif method == "OPTIONS":
                        extra.append("Public: OPTIONS, DESCRIBE, SETUP, PLAY, GET_PARAMETER, TEARDOWN")
                    elif method == "DESCRIBE":
                        extra += ["Content-Type: application/sdp", "Content-Base: " + url.rstrip("/") + "/"]
                        body = self.clip.sdp
                    elif method == "SETUP":
                        match = re.search(r"interleaved=(\d+)-(\d+)", headers.get("transport", ""))
                        if not match:
                            response = "461 Unsupported Transport"
                        else:
                            t = int(path[-1])
                            channels[t] = int(match[1])
                            extra += [f"Session: {session};timeout=30",
                                      f"Transport: RTP/AVP/TCP;unicast;interleaved={match[1]}-{match[2]};ssrc={ssrc[t]:08X}"]
                    elif method == "PLAY" and channels and epoch is None:
                        self.sessions += 1
                        epoch = time.monotonic() + .12
                        self.epochs.append(epoch)
                        tracks = [f"url={url.rstrip('/')}/trackID={i};seq={seq[i]};rtptime={base[i]}" for i in channels]
                        extra += ["Session: " + session, "Range: npt=0.000-", "RTP-Info: " + ",".join(tracks)]
                    elif method in ("GET_PARAMETER", "TEARDOWN"):
                        extra.append("Session: " + session)
                    else:
                        response = "405 Method Not Allowed"
                    head = [f"RTSP/1.0 {response}", f"CSeq: {cseq}", *extra, f"Content-Length: {len(body)}", "", ""]
                    conn.sendall("\r\n".join(head).encode() + body)
                    if method == "TEARDOWN":
                        return
            elif epoch:
                if track in channels:
                    stamp = (base[track] + round(pts * rates[track])) & 0xffffffff
                    message = bytearray()
                    for j, payload in enumerate(payloads):
                        if self.auth and track == 1:
                            payload = nested_adts(payload)
                        marker = 128 if j + 1 == len(payloads) else 0
                        message.extend(struct.pack(">BBH", 36, channels[track], 12 + len(payload)))
                        message.extend(HEADER.pack(128, marker | (96 + track), seq[track], stamp, ssrc[track]))
                        message.extend(payload)
                        seq[track] = (seq[track] + 1) & 65535
                    conn.sendall(message)
                index += 1
                if index == len(self.clip.events):
                    index = 0
                    loop += 1
            else:
                return


if __name__ == "__main__":
    os.umask(0o077)
    clip = Clip()
    print(json.dumps({"packets": len(clip.events), "period": PERIOD, "hevc": clip.hevc}))
