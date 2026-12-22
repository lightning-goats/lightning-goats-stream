"""Host-only private files, TLS and one-use enrollment. Never log request bodies."""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import stat
import subprocess
import tempfile
import time

LOOPBACK = "127.0.0.1"
PORT = 31935
LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
PAIR = b"STUDIO-ENROLL-1\n"
ENROLLED = b"STUDIO-ENROLLED-1\n"


def local_address(value, *, lab):
    addr = ipaddress.IPv4Address(value)
    valid = value == LOOPBACK if lab else any(addr in net and addr not in (net.network_address, net.broadcast_address)
                                               for net in LAN)
    if not valid or value != str(addr):
        raise ValueError("Expected an exact private address in the selected mode")
    return value


def private_dir(folder):
    path = Path(folder)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or path.absolute() != path.resolve()):
        raise ValueError("Expected an owner-only relay directory, no symlinks")
    return path


@contextmanager
def exclusive(root, name="operator"):
    if name not in ("operator", "watcher", "passage", "access"):
        raise ValueError("Unknown lock")
    fd = os.open(private_dir(root) / (name + ".lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def read_private(path, max_size=16384):
    private_dir(path.parent)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("A private regular file is required")
        data = src.read(max_size + 1)
        if not 0 < len(data) <= max_size:
            raise ValueError("Invalid private file size")
        return data


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated JSON field")
    return result


def load_json(path):
    result = json.loads(read_private(path), object_pairs_hook=_unique)
    if not isinstance(result, dict):
        raise ValueError("Expected a private settings object")
    return result


def store_private(path, data):
    private_dir(path.parent)
    raw = data if isinstance(data, bytes) else json.dumps(data, allow_nan=False, indent=2).encode() + b"\n"
    if len(raw) > 16384:
        raise ValueError("Settings too large")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
            os.replace(temp, path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temp.unlink(missing_ok=True)


def generate_identity(root, address, *, lab=False, observer=False):
    """Generate the gateway's independent certificate. The private key stays here."""
    private_dir(root)
    local_address(address, lab=lab)
    stem = "observer" if observer else "gateway"
    if any((root / name).exists() for name in (stem + ".pem", stem + ".key")):
        raise ValueError("Refusing to overwrite an existing relay identity")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        key, cert = Path(tmp) / "key", Path(tmp) / "cert"
        args = ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                "-sha256", "-nodes", "-days", "1" if lab else "365", "-subj", "/CN=Studio private relay",
                "-addext", f"subjectAltName=IP:{address}", "-addext",
                "extendedKeyUsage=clientAuth" if observer else "extendedKeyUsage=serverAuth",
                "-addext", "basicConstraints=critical,CA:FALSE", "-addext", "keyUsage=critical,digitalSignature",
                "-keyout", str(key), "-out", str(cert)]
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=15)
        if result.returncode:
            raise RuntimeError("Private TLS certificate generation failed")
        store_private(root / (stem + ".key"), key.read_bytes())
        store_private(root / (stem + ".pem"), cert.read_bytes())
    if observer:
        return
    der = ssl.PEM_cert_to_DER_cert(read_private(root / "gateway.pem").decode("ascii"))
    public = {"version": 1, "address": address, "port": PORT, "cert": base64.b64encode(der).decode("ascii")}
    store_private(root / "relay-public.json", public)
    return public


def server_context(root):
    for name in ("gateway.key", "gateway.pem"):
        read_private(root / name)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(root / "gateway.pem", root / "gateway.key")
    return ctx


def client_context(trusted=None):
    # Do not honor SSLKEYLOGFILE or SSL_CERT_FILE from the caller's environment.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if trusted is None:
        locations = ssl.get_default_verify_paths()
        ctx.load_verify_locations(cafile=locations.openssl_cafile if Path(locations.openssl_cafile).is_file()
                                  else None, capath=locations.openssl_capath)
    else:
        ctx.load_verify_locations(cadata=read_private(trusted).decode("ascii"))
    return ctx


def enrollment_code():
    return f"{secrets.randbelow(1_000_000):06d}"


def credential_hash(token):
    if not re.fullmatch(rb"[a-f0-9]{64}", token):
        raise ValueError("Malformed publishing capability")
    return hashlib.sha256(token).hexdigest()


class Enrollment:
    """Single-use, three-attempt enrollment on the same private IP as ingest."""
    def __init__(self, root, code, *, lifetime=120):
        self.path = private_dir(root) / "publisher.json"
        if not re.fullmatch(r"[0-9]{6}", code) or not 1 <= lifetime <= 180:
            raise ValueError("Expected a short-lived enrollment code")
        self._expected = code.encode("ascii")
        self.until = time.monotonic() + lifetime
        self.attempts = 0
        self.completed = False

    @property
    def available(self):
        return self.attempts < 3 and time.monotonic() < self.until and not self.completed

    def accept(self, request):
        # Called by a single serialized handler. Only the non-reversible
        # verifier is sent by the Shield, never the publish capability itself.
        if not self.available:
            return False
        self.attempts += 1
        if (len(request) != len(PAIR) + 70 or not request.startswith(PAIR) or
                not hmac.compare_digest(request[len(PAIR):][:6], self._expected) or
                not re.fullmatch(rb"[a-f0-9]{64}", request[-64:])):
            return False
        store_private(self.path, {"version": 1, "sha256": request[-64:].decode("ascii"),
                                  "paired_at": int(time.time())})
        self.completed = True
        self._expected = b""
        return True


def serve_enrollment(root, address, peer, code, *, lab=False, port=PORT, ready=None, cancelled=None):
    local_address(address, lab=lab)
    local_address(peer, lab=lab)
    if not lab and (address == peer or port != PORT):
        raise ValueError("Invalid enrollment addresses")
    state = Enrollment(root, code)
    context = server_context(root)
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((address, port))
        listener.settimeout(.4)
        listener.listen(2)
        if ready:
            ready(listener.getsockname()[1])
        while state.available and not (cancelled and cancelled.is_set()):
            try:
                incoming, remote = listener.accept()
            except TimeoutError:
                continue
            with incoming:
                if remote[0] != peer:
                    continue
                incoming.settimeout(3)
                try:
                    with context.wrap_socket(incoming, server_side=True) as client:
                        with client.makefile("rb") as stream:
                            if state.accept(stream.read(len(PAIR) + 70)):
                                client.sendall(ENROLLED)
                                return True
                except OSError:
                    continue
    return False
