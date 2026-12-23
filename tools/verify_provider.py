"""Decode a bounded sample of public playback. Never record a provider URL or key."""
import io
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urljoin, urlsplit

import av
import numpy as np
from station import PRIVATE, ssh, write_evidence, load_json
from relay.security import read_private
from overlay_preview import codes_in


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def allowed(url, route):
    host = urlsplit(url)
    if route not in ("youtube", "zap") or len(url) > 16384 or any(ord(c) < 33 for c in url):
        raise ValueError("Unverified media origin")
    suffix = ".googlevideo.com" if route == "youtube" else ".zap.stream"
    if not (host.scheme == "https" and (host.hostname or "").endswith(suffix)
            and host.username is None and host.password is None and host.port in (443, None)
            and not host.fragment and re.fullmatch(r"[a-z0-9.-]+", host.hostname)):
        raise ValueError("Unverified media origin")
    return url


def fetch(url, provider, limit):
    client = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))
    with client.open(allowed(url, provider), timeout=6) as response:
        chunk = response.read(limit + 1)
        if not 0 < len(chunk) <= limit:
            raise ValueError("Media size")
        return chunk


def youtube():
    tool = PRIVATE / "ref/yt-dlp/yt-dlp"
    if hashlib.sha256(tool.read_bytes()).hexdigest() != "64dc23fcd1838b1c085d20b4e60c63add7d8847f93348f58f28dc91ddf9a07cf":
        raise ValueError("YouTube lookup tool has changed")
    args = [sys.executable, "-I", str(tool), "--no-plugin-dirs", "--ignore-config",
            "--js-runtimes", "node", "--no-warnings", "--skip-download", "--no-playlist", "--socket-timeout", "6",
            "--retries", "0", "-J", "https://www.youtube.com/@lightning-goats/live"]
    proc = subprocess.run(args, capture_output=True, timeout=26, env={"PATH": "/usr/local/bin:/usr/bin:/bin",
                          "HOME": str(PRIVATE), "LANG": "C.UTF-8"})
    if proc.returncode:
        return None
    data = json.loads(proc.stdout)
    if data.get("live_status") != "is_live":
        return None
    formats = sorted((x for x in data.get("formats", []) if x.get("protocol", "").startswith("m3u8")
                      and (x.get("height") or 0) <= 1080), key=lambda x: x.get("height") or 0, reverse=True)
    video = next((f for f in formats if f.get("height")), None)
    if video and video.get("acodec") == "none" and video.get("manifest_url"):
        return video["manifest_url"]
    return video["url"] if video else None


def zap():
    digest = load_json(PRIVATE / "home-release.json")["sha256"]
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid release")
    command = """
import json, sys
from pathlib import Path
from types import SimpleNamespace
folder=Path.home()/'.lightning-goats-shield/staging'/sys.argv[1]
root=Path.home()/'.lightning-goats-shield/private-home'
sys.path.insert(0,str(folder))
from studio import integrity
if integrity()!='home':raise ValueError()
from relay.watcher import load_zap
from relay.security import load_json
zap=load_zap(folder)
s=SimpleNamespace(nak=Path.home()/'.local/bin/nak',public_key=load_json(root/'announcer.json')['public'])
event=zap.find_live_event(zap.read_events(s),s.public_key,zap.API_URL)
if event:print(event['playback'])
"""
    proc = subprocess.run(ssh("home", ["python3", "-I", "-B", "-c", command, "home-"+digest[:16]]),
                          capture_output=True, timeout=18)
    if proc.returncode or not proc.stdout.strip():
        return None
    return allowed(proc.stdout.decode().strip(), "zap")


def segment(url, route, audio=None):
    """Retrieve at most one current unencrypted segment from the bounded HLS tree."""
    for _ in range(3):
        lines = fetch(url, route, 1024 * 1024).decode().splitlines()
        if not lines or lines[0].strip() != "#EXTM3U":
            raise ValueError("Unexpected media")
        variants = []
        init = None
        groups = {}
        chunks = []
        for ix, line in enumerate(lines):
            if line.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:")) and line.split(":", 1)[1] != "METHOD=NONE":
                raise ValueError("Encrypted content excluded")
            if line.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in line:
                uri = re.search(r'URI="([^"]+)"', line)
                group = re.search(r'GROUP-ID="([^"]+)"', line)
                if group and uri and (group[1] not in groups or "DEFAULT=YES" in line):
                    groups[group[1]] = urljoin(url, uri[1])
            if line.startswith("#EXT-X-STREAM-INF:"):
                dim = re.search(r"RESOLUTION=\d+x(\d+)", line)
                group = re.search(r'AUDIO="([^"]+)"', line)
                height = int(dim[1]) if dim else 0
                if height <= 1080:
                    variants.append((height, urljoin(url, lines[ix+1]), group[1] if group else ""))
            if line.startswith("#EXT-X-MAP:"):
                piece = re.search(r'URI="([^"]+)"', line)
                init = urljoin(url, piece[1])
            if line.startswith("#EXTINF:") and not lines[ix+1].startswith("#"):
                chunks.append(urljoin(url, lines[ix+1]))
        if variants:
            _, url, group = max(variants, key=lambda x: x[0])
            if audio is not None and group in groups:
                audio[:] = [groups[group]]
            continue
        if chunks:
            header = fetch(init, route, 2_000_000) if init else b""
            return header + fetch(chunks[-1], route, 12_000_000)
        raise ValueError("Missing media segment")
    raise ValueError("Too many variants")


def reference():
    """Compare against the last verified camera run. Do not store code values or digests."""
    from PIL import Image
    import zxingcpp
    for folder in sorted((PRIVATE.parent / "evidence").glob("*Z-dual"), reverse=True):
        try:
            data = json.loads(read_private(folder / "dual.json", 2_000_000))
            if not (data.get("verified") and data["profile"] == "instar-private" and data["public"] is False):
                continue
            raw = read_private(folder / "private-preview.jpg", 4_000_000)
            with Image.open(io.BytesIO(raw)) as picture:
                if picture.size != (1920, 1080):
                    continue
                area = np.asarray(picture.convert("L"))[:510, 1600:].copy()
            codes = zxingcpp.read_barcodes(area, formats=zxingcpp.BarcodeFormat.QRCode)
            matches = {}
            for code in codes:
                if code.bytes.upper().startswith(b"LNURL"):
                    matches["lightning"] = hashlib.sha256(code.bytes).hexdigest()
                if code.bytes.startswith((b"creqA", b"CREQB1")):
                    matches["cashu"] = hashlib.sha256(code.bytes).hexdigest()
            if len(codes) == len(matches) == 2:
                return matches
        except (OSError, ValueError, KeyError):
            continue
    return {}


def decode(blob, references=None):
    info = {"video": 0, "audio": 0, "sound": False, "max_qr": 0, "qr_checks": 0, "corrupt": 0,
            "reference_available": bool(references), "motion_samples": 0}
    previous = None
    timestamps = []
    for name in references or {}:
        info[name + "_matches"] = 0
    mux = "mp4" if blob[4:8] in (b"ftyp", b"moov", b"styp") else "mpegts"
    with av.open(io.BytesIO(blob), format=mux, options={"protocol_whitelist": "pipe"}) as media:
        for stream in media.streams:
            stream.codec_context.thread_count = 2
        for item in media.decode():
            info["corrupt"] += int(item.is_corrupt)
            if isinstance(item, av.VideoFrame):
                if item.width > 1920 or item.height > 1080:
                    raise ValueError("Unexpected resolution")
                info.update(width=item.width, height=item.height)
                if item.time is not None:
                    timestamps.append(item.time)
                if info["video"] % 20 == 0:
                    gray = item.to_ndarray(format="gray")
                    h, w = gray.shape
                    center = gray[h//4:4*h//5:6, w//4:3*w//4:6].astype(np.int16)
                    if previous is not None and previous.shape == center.shape:
                        info["motion_samples"] += int(np.abs(center - previous).mean() > .5)
                    previous = center
                    codes = codes_in(gray[:h//2, w*4//5:])
                    info["qr_checks"] += 1
                    info["max_qr"] = max(len(codes), info["max_qr"])
                    for name, expected in (references or {}).items():
                        info[name + "_matches"] += int(expected in codes)
                info["video"] += 1
            elif isinstance(item, av.AudioFrame):
                info["sound"] |= bool(np.max(np.abs(item.to_ndarray())) > 0)
                info["audio"] += 1
            if info["video"] >= 150 or info["audio"] >= 350:
                break
    if len(timestamps) >= 4 and timestamps[-1] > timestamps[0]:
        info["fps"] = round((len(timestamps)-1) / (timestamps[-1]-timestamps[0]), 3)
    return info


def watch(name, references=None):
    result = {"seen": False, "provider": name}
    until = time.monotonic() + 120
    for attempt in range(8):
        if time.monotonic() >= until:
            break
        try:
            url = (youtube if name == "youtube" else zap)()
            if url:
                result["seen"] = True
                audio = []
                result.update(decode(segment(url, name, audio), references))
                if result["video"] and not result["audio"] and audio:
                    track = decode(segment(audio[0], name))
                    result.update(audio=track["audio"], sound=track["sound"], separate_audio=True)
                    result["corrupt"] += track["corrupt"]
                if result["video"] and result["audio"]:
                    result.pop("last_issue", None)
                    break
        except Exception as problem:
            result["last_issue"] = type(problem).__name__
        time.sleep(5)
    return result


def main():
    from concurrent.futures import ThreadPoolExecutor, as_completed
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    av.logging.set_level(av.logging.PANIC)
    hashes = reference()
    with ThreadPoolExecutor(max_workers=2) as jobs:
        pending = [jobs.submit(watch, provider, hashes) for provider in ("youtube", "zap")]
        for job in as_completed(pending):
            result = job.result()
            write_evidence("viewer-"+result["provider"], result)
            print(result, flush=True)


if __name__ == "__main__":
    main()
