"""Build or receive sealed, role-specific offline bundles. No service installation."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

COMMON = "__init__ rtmp security status link access handoff station_service install_station"
ROLES = {"home": "watcher passage announcement home_job",
         "lg1": "publisher ownership nginx egress routes continuity history ingress edge trial"}
IDENTIFIER = "6c7719d0ba32e00b563ec70bd43dad11960fa9c4"
NGINX = "1.30.9"
LIMIT = 12 * 1024 * 1024


def sums(data):
    return hashlib.sha256(data).hexdigest()


def allowed(role):
    result = {"relay/" + name + ".py" for name in (COMMON + " " + ROLES[role]).split()}
    result.update(("studio.py", "licenses/nostr-stream.txt"))
    if role == "home":
        result.update(("watch/nostr-stream", "watch/check_event.py", "watch/nostr-stream-zap",
                       "watch/yt-dlp", "licenses/yt-dlp.txt"))
    else:
        result.update(("relay/reconnecting.avc", "module/ngx_rtmp_module.so", "licenses/nginx.txt", "licenses/rtmp.txt"))
    return result


def build(role):
    import prepare_watcher as prepared
    source = Path(__file__).resolve().parent
    private = source.parent / ".private"
    dest = private / "bundles"
    dest.mkdir(mode=0o700, exist_ok=True)
    files = {name: (source/name).read_bytes() for name in allowed(role) if name.startswith("relay/")}
    files["studio.py"] = (source / "relay_entry.py").read_bytes()
    files["licenses/nostr-stream.txt"] = prepared.source_file("LICENSE")
    if role == "home":
        files["watch/nostr-stream-zap"] = prepared.watcher()
        files["watch/nostr-stream"] = prepared.notes()
        files["watch/check_event.py"] = (source / "relay/check_event.py").read_bytes()
        yt = private / "ref/yt-dlp"
        files["watch/yt-dlp"] = (yt / "yt-dlp").read_bytes()
        files["licenses/yt-dlp.txt"] = (yt / "LICENSE").read_bytes()
        if sums(files["watch/yt-dlp"]) != "64dc23fcd1838b1c085d20b4e60c63add7d8847f93348f58f28dc91ddf9a07cf":
            raise ValueError("Unexpected YouTube lookup utility")
    else:
        root = private / "relay-build"
        nginx = root / ("nginx-" + NGINX)
        files["module/ngx_rtmp_module.so"] = (nginx / "objs/ngx_rtmp_module.so").read_bytes()
        files["licenses/nginx.txt"] = (nginx / "LICENSE").read_bytes()
        files["licenses/rtmp.txt"] = (root / ("nginx-rtmp-module-" + IDENTIFIER) / "LICENSE").read_bytes()
    if set(files) != allowed(role):
        raise ValueError("Invalid package content")
    meta = {"version": 1, "role": role, "upstream": prepared.REVISION,
            "sha256": {name: sums(data) for name, data in sorted(files.items())}}
    files["manifest.json"] = json.dumps(meta, indent=2, sort_keys=True).encode() + b"\n"
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o700 if name in ("studio.py", "watch/nostr-stream", "watch/yt-dlp") else 0o600
            tar.addfile(info, io.BytesIO(data))
    payload = stream.getvalue()
    digest = sums(payload)
    if len(payload) > LIMIT:
        raise ValueError("Bundle oversized")
    (dest / (role + "-" + digest + ".tar")).write_bytes(payload)
    return digest


def ensure_private(path):
    path.mkdir(exist_ok=True, mode=0o700)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or path.resolve() != path.absolute()):
        raise ValueError("Unsafe staging directory")
    return path


def unpack(role, digest, payload, root):
    if len(payload) > LIMIT or not re.fullmatch("[0-9a-f]{64}", digest) or sums(payload) != digest:
        raise ValueError("Bundle checksum mismatch")
    staging = ensure_private(ensure_private(root) / "staging")
    destination = staging / (role + "-" + digest[:16])
    expected = allowed(role) | {"manifest.json"}
    with tempfile.TemporaryDirectory(dir=staging) as temporary:
        work = Path(temporary) / "candidate"
        work.mkdir(mode=0o700)
        seen = set()
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as tar:
            for part in tar:
                if (not part.isfile() or part.name not in expected or part.name in seen
                        or part.mode not in (0o600, 0o700) or part.size > LIMIT):
                    raise ValueError("Unexpected member")
                seen.add(part.name)
                path = work / part.name
                path.parent.mkdir(mode=0o700, exist_ok=True)
                with path.open("xb") as dest:
                    dest.write(tar.extractfile(part).read())
                path.chmod(part.mode)
        if seen != expected:
            raise ValueError("Incomplete package")
        if destination.exists() or destination.is_symlink():
            ensure_private(destination)
            for name in expected:
                if ((destination/name).is_symlink() or not (destination/name).resolve().is_relative_to(destination)
                        or (destination/name).read_bytes() != (work/name).read_bytes()):
                    raise ValueError("Existing release differs")
        else:
            work.rename(destination)
    return destination


def receive(role, digest):
    place = unpack(role, digest, sys.stdin.buffer.read(LIMIT + 1), Path.home() / ".lightning-goats-shield")
    print(json.dumps({"staged": place.name, "sha256": digest}), flush=True)
    result = subprocess.run([sys.executable, "-B", place / "studio.py", "check"], cwd=place,
                            capture_output=True, timeout=25, stdin=subprocess.DEVNULL)
    if result.returncode:
        kind = re.search(rb"\(([a-zA-Z]{1,42})\)", result.stderr)
        print("Offline check failed", kind.group(1).decode("ascii") if kind else "unknown")
        return 1
    print(json.dumps(json.loads(result.stdout)))
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=tuple(ROLES))
    parser.add_argument("--receive")
    args = parser.parse_args()
    if args.receive:
        raise SystemExit(receive(args.role, args.receive))
    print(build(args.role))
