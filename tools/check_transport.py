"""Independent loopback proof of the fixture and RTMP receiver using stream copy."""
import json
from pathlib import Path
import subprocess
import tempfile

from fixture import Clip, Fixture
from receiver import APP, Receiver


def check(seconds=7):
    clip = Clip()
    with tempfile.TemporaryDirectory() as temp:
        addr = "127.0.0.1"
        with Fixture(addr, addr, clip) as rtsp, Receiver(addr, addr, temp) as sink:
            command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror",
                       "-rtsp_transport", "tcp", "-i", f"rtsp://{addr}:{rtsp.port}/fixture",
                       "-t", str(seconds), "-c", "copy", "-f", "flv", "-flvflags", "no_duration_filesize",
                       f"rtmp://{addr}:{sink.port}/{APP}/{sink.route}"]
            result = subprocess.run(command, capture_output=True, timeout=seconds + 15)
            if result.returncode:
                raise RuntimeError(("stream copy", rtsp.errors, sink.errors,
                                    result.stderr.decode().replace(sink.route, "<redacted>")[:400]))
        if rtsp.errors or sink.errors or sink.sessions != 1 or rtsp.sessions != 1:
            raise RuntimeError((rtsp.errors, sink.errors, rtsp.sessions, sink.sessions))
        media = Path(temp) / "wire-0.flv"
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                "stream=codec_name,width,height,sample_rate,channels,nb_read_frames",
                                "-count_frames", "-of", "json", str(media)],
                               check=True, capture_output=True)
        streams = json.loads(probe.stdout)["streams"]
        if {s["codec_name"] for s in streams} != {"h264", "aac"}:
            raise RuntimeError("Missing video or audio")
        if sink.video_count < seconds * 29 or sink.audio_count < seconds * 41:
            raise RuntimeError("Insufficient packets")
        if not all(sink.captures[0].values()):
            raise RuntimeError("Missing sequence header or keyframe")
        subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(media), "-f", "null", "-"],
                       check=True, capture_output=True)
        return {"transport": "loopback host only", "streams": streams, "capture": sink.captures[0]}


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
