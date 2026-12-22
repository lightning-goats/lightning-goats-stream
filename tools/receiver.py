"""Single-publisher synthetic RTMP sink. Preserve every media tag and its arrival time."""
import io
import secrets
import time
from pathlib import Path

from fixture import Endpoint
from relay.rtmp import amf, decode, messages, read, reply, send

APP = "g1-laboratory"
MAX_RECORDING = 2_800_000_000
FLV_HEADER = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"


def flv_tag(kind, stamp, payload):
    header = bytes([kind]) + len(payload).to_bytes(3)
    header += (stamp & 0xffffff).to_bytes(3) + bytes([stamp >> 24, 0, 0, 0])
    return header + payload + (len(payload) + 11).to_bytes(4)


class Receiver(Endpoint):
    def accepts_app(self, options):
        return options.get("app") == APP

    def __init__(self, bind, peer, directory, port=0):
        self.directory = Path(directory)
        self.route = "poc-" + secrets.token_hex(12)
        self.captures = []
        self.bytes = 0
        self.video_count = self.audio_count = 0
        self.first_video = self.last_video = None
        super().__init__(bind, peer, port)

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
                if name == "connect" and not connected and isinstance(obj, dict) and self.accepts_app(obj):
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
