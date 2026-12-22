"""Local, owner-only INSTAR setup. All fields are entered in a private terminal."""
import getpass
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from device import ROOT, RunError

CONFIG = ROOT / ".private/instar-private.json"


def validate(config):
    if not isinstance(config, dict) or set(config) != {"host", "port", "user", "password", "paths"}:
        raise RunError("Invalid private profile structure")
    try:
        host = ipaddress.IPv4Address(config["host"])
    except (ValueError, TypeError):
        raise RunError("A private camera IPv4 address is required") from None
    if str(host) != config["host"] or not any(host in ipaddress.ip_network(s) for s in
                                              ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise RunError("Camera must be on a private IPv4 network")
    if type(config["port"]) is not int or not 1 <= config["port"] <= 65535:
        raise RunError("Invalid RTSP port")
    for key in ("user", "password"):
        value = config[key]
        if not isinstance(value, str) or not 1 <= len(value.encode()) <= 256 or not value.isprintable():
            raise RunError("Missing or invalid credential field")
    if ":" in config["user"]:
        raise RunError("A colon in the RTSP username is unsupported")
    paths = config["paths"]
    if not isinstance(paths, dict) or set(paths) != {"11", "12", "13"}:
        raise RunError("Three RTSP paths required")
    for path in paths.values():
        if not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9_/-]{1,96}", path) or "//" in path:
            raise RunError("Invalid camera path")
    return config


def load(path=CONFIG):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as src:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > 4096):
                raise RunError("Use a regular, owner-only mode 0600 camera profile")
            return validate(json.load(src))
    except (OSError, ValueError):
        raise RunError("Provision read-only INSTAR access locally with ./tools/shield-poc configure") from None


def configure(path=CONFIG):
    if not sys.stdin.isatty():
        raise RunError("Use an interactive local terminal")
    if path.exists() and input("Replace the local INSTAR test profile? [y/N] ").lower() != "y":
        return
    print("Use the camera's existing read-only account for the private G1 tests.")
    host = getpass.getpass("Camera LAN IPv4 (hidden): ").strip()
    port = input("RTSP port [554]: ").strip() or "554"
    if not port.isdecimal():
        raise RunError("Expected a numeric port")
    user = getpass.getpass("Read-only user (hidden): ")
    password = getpass.getpass("Camera password (hidden): ")
    paths = {}
    for track in ("12", "11", "13"):
        default = "/livestream/" + track
        paths[track] = input(f"Stream {track} path [{default}]: ").strip() or default
    data = validate({"host": host, "port": int(port), "user": user, "password": password, "paths": paths})
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.parent.stat().st_mode & 0o077 or path.parent.stat().st_uid != os.getuid():
        raise RunError("The private directory must belong to you and have mode 0700")
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as dst:
        temp = Path(dst.name)
        json.dump(data, dst)
        dst.flush()
        os.fsync(dst.fileno())
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    print("Saved the owner-only camera profile. No camera connection was opened.")
