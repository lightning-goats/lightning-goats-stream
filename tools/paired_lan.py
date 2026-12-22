"""Optional direct-media diagnostic with the TCP open initiated on Fedora.

Only the G1 app can announce a connection over the paired device's control
socket. No management operation or camera login is sent on these sockets.
"""
import hmac
import ipaddress
import json
import re
import secrets
import socket
import subprocess
import threading

from device import RunError
from lan_rules import PRIVATE, SOURCE_PORT, SINK_PORT


def invitation(host, peer):
    try:
        path = json.loads(subprocess.check_output(
            ["ip", "-j", "route", "get", peer], stderr=subprocess.DEVNULL, timeout=5))[0]
    except (OSError, ValueError, subprocess.SubprocessError, IndexError):
        raise RunError("Could not verify the direct route to the paired device") from None
    local, remote = ipaddress.IPv4Address(host), ipaddress.IPv4Address(peer)
    if (path.get("gateway") or path.get("prefsrc") != host or local == remote
            or not any(local in net and remote in net for net in PRIVATE)):
        raise RunError("The Fedora-initiated test requires the directly attached private LAN")
    return {"acceptOn": peer, "lanSecret": secrets.token_hex(32)}


def proof(secret, port, role, challenge):
    return hmac.digest(secret.encode(), f"G1/{port}/{role}/".encode() + challenge, "sha256")


def authorize(conn, port, secret):
    # A fixed-length exchange precedes the ordinary RTSP or RTMP connection.
    # Do not send even the response until the paired G1 endpoint proves its role.
    message = bytearray()
    while len(message) < 48:
        part = conn.recv(48 - len(message))
        if not part:
            raise RunError("Truncated G1 peer proof")
        message.extend(part)
    challenge = bytes(message[:16])
    if not hmac.compare_digest(message[16:], proof(secret, port, "shield", challenge)):
        raise RunError("G1 media endpoint did not authenticate")
    conn.sendall(proof(secret, port, "fedora", challenge))


class PairedOpen:
    def __init__(self, local, peer, port, request):
        host, device = ipaddress.IPv4Address(local), ipaddress.IPv4Address(peer)
        if (request.get("acceptOn") != peer or not re.fullmatch("[0-9a-f]{64}", request.get("lanSecret", ""))
                or port not in (SOURCE_PORT, SINK_PORT) or host == device
                or not any(host in net and device in net for net in PRIVATE)):
            raise RunError("Refusing an unpaired G1 test connection")
        self.local, self.peer, self.port = local, peer, port
        self.secret = request["lanSecret"]
        self.key = "rtspListening" if port == SOURCE_PORT else "rtmpListening"
        self.generation = 0
        self.ready = threading.Event()

    def signal(self, sample):
        current = sample.get(self.key, 0)
        if type(current) is int and current > self.generation:
            self.generation = current
            self.ready.set()

    def connect(self):
        if not self.ready.is_set():
            raise RunError("G1 did not announce a media socket")
        self.ready.clear()
        conn = socket.socket()
        try:
            conn.settimeout(2)
            conn.bind((self.local, 0))
            conn.connect((self.peer, self.port))
            authorize(conn, self.port, self.secret)
            return conn
        except Exception:
            conn.close()
            raise
