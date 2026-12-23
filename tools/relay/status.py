"""One authenticated fixed-width response for HOME. No raw nginx stats leave LG1."""
from contextlib import suppress
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import threading
import time

from .rtmp import read
from .security import client_context, local_address, read_private, server_context

STATUS_PORT = 31936
REQUEST = b"STUDIO-STATUS-v1\n"
LIVE = b"L"
IDLE = b"I"
UNKNOWN = b"?"
DISARMED = b"D"


def wireguard_route(local, peer):
    """Never fall back to a default route or a non-WireGuard interface."""
    local_address(local, lab=False)
    local_address(peer, lab=False)
    if local == peer:
        raise ValueError("Self connection")
    def ip_json(*args):
        data = subprocess.run(["ip", "-j", "-d", *args], capture_output=True, timeout=4, check=True)
        return json.loads(data.stdout)
    devices = {d["ifname"] for d in ip_json("addr", "show")
               if d.get("linkinfo", {}).get("info_kind") == "wireguard" and "UP" in d.get("flags", ())
               and any(x.get("local") == local for x in d.get("addr_info", ()))}
    routes = ip_json("route", "get", peer, "from", local)
    if len(devices) != 1 or len(routes) != 1 or routes[0].get("dev") not in devices:
        raise ValueError("Private WireGuard path unavailable")


def publisher_signal(instance, gateway, bridges, *, notes_armed, clock=time.monotonic):
    """Only dual operation can signal HOME. Failures cannot count as offline."""
    if not notes_armed or set(bridges) != {"youtube", "zap"}:
        return DISARMED
    try:
        publishers = instance.status()["publishers"]
        if publishers == 0 and not gateway.ready.is_set():
            return IDLE
        if publishers != 1 or not gateway.ready.is_set() or clock() - gateway.last_packet > 3:
            return UNKNOWN
        health = [b.health() for b in bridges.values()]
        if not all(h["recent_send"] and h["publish_hint"] for h in health):
            return UNKNOWN
        return LIVE
    except Exception:
        return UNKNOWN


def der(path):
    return ssl.PEM_cert_to_DER_cert(read_private(path).decode("ascii"))


class PublisherStatus:
    def __init__(self, root, address, peer, signal, *, lab=False, route=None):
        self.route = route
        if not lab:
            wireguard_route(address, peer)
        self.address = local_address(address, lab=lab)
        self.peer = local_address(peer, lab=lab)
        self.expected = der(root / "observer.pem")
        self.context = server_context(root)
        self.context.verify_mode = ssl.CERT_REQUIRED
        self.context.load_verify_locations(cadata=read_private(root / "observer.pem").decode("ascii"))
        self.signal = signal
        self.port = 0 if lab else STATUS_PORT
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, name="publisher-status", daemon=True)

    def __enter__(self):
        self.listener = socket.socket()
        try:
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.listener.bind((self.address, self.port))
            self.listener.listen(2)
            self.listener.settimeout(.3)
            self.port = self.listener.getsockname()[1]
            self.thread.start()
        except BaseException:
            self.listener.close()
            raise
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.listener.close()
        self.thread.join(6)
        if self.thread.is_alive():
            raise RuntimeError("Status endpoint did not stop")

    def serve(self):
        while not self.stop.is_set():
            try:
                raw, remote = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with raw:
                if remote[0] != self.peer:
                    continue
                raw.settimeout(2)
                try:
                    with self.context.wrap_socket(raw, server_side=True) as conn, conn.makefile("rb") as stream:
                        if not hmac.compare_digest(conn.getpeercert(binary_form=True), self.expected):
                            continue
                        prefix = read(stream, len(REQUEST))
                        if prefix != REQUEST:
                            if self.route:
                                self.route(prefix, stream, conn)
                            continue
                        nonce = read(stream, 32)
                        state = self.signal()
                        if state in (LIVE, IDLE, DISARMED, UNKNOWN):
                            conn.sendall(nonce + state)
                except (OSError, EOFError, ValueError, RuntimeError):
                    continue


class Detector:
    def __init__(self, root, address, peer, *, lab=False, port=STATUS_PORT):
        if not lab:
            wireguard_route(address, peer)
            if port != STATUS_PORT:
                raise ValueError("Invalid status port")
        self.address = local_address(address, lab=lab)
        self.peer = local_address(peer, lab=lab)
        self.port, self.lab = port, lab
        self.expected = der(root / "gateway.pem")
        self.context = client_context(root / "gateway.pem")
        read_private(root / "observer.key")
        read_private(root / "observer.pem")
        self.context.load_cert_chain(root / "observer.pem", root / "observer.key")

    def read(self):
        if not self.lab:
            wireguard_route(self.address, self.peer)
        nonce = secrets.token_bytes(32)
        with socket.create_connection((self.peer, self.port), 3, source_address=(self.address, 0)) as raw, \
             self.context.wrap_socket(raw, server_hostname=self.peer) as conn, conn.makefile("rb") as stream:
            if not hmac.compare_digest(conn.getpeercert(binary_form=True), self.expected):
                raise ValueError("Unexpected relay identity")
            conn.sendall(REQUEST + nonce)
            if not hmac.compare_digest(read(stream, 32), nonce):
                raise ValueError("Stale status response")
            return read(stream, 1)

    def publishing(self):
        value = self.read()
        if value not in (LIVE, IDLE):
            raise ValueError("No authoritative publisher state")
        return value == LIVE
