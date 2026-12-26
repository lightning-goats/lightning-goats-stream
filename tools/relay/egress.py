"""One independent, bounded TLS transport per nginx push. No media processing."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
import fcntl
import ipaddress
import re
import socket
import struct
import sys
import threading
import time
from urllib.parse import urlsplit

from .publisher import LOOPBACK
from .security import client_context

YOUTUBE = "rtmps://a.rtmps.youtube.com:443/live2"
NAMES = ("youtube", "zap")


@dataclass(frozen=True, repr=False)
class Target:
    name: str
    endpoint: str
    key: str = field(repr=False)
    allow_plaintext_zap: bool = False
    lab: bool = False

    def __post_init__(self):
        if self.name not in NAMES or not isinstance(self.key, str) or not re.fullmatch("[a-zA-Z0-9_-]{16,256}", self.key):
            raise ValueError("Invalid destination or key format")
        if type(self.lab) is not bool or type(self.allow_plaintext_zap) is not bool:
            raise ValueError("Expected explicit booleans")
        if not isinstance(self.endpoint, str) or not 1 <= len(self.endpoint) <= 320:
            raise ValueError("Invalid destination")
        u = self.url
        if self.lab:
            if (not re.fullmatch(r"rtmps://127\.0\.0\.1:[0-9]{5}/g1-laboratory", self.endpoint)
                    or not 20000 <= u.port <= 65535 or self.allow_plaintext_zap):
                raise ValueError("Loopback mock required")
        elif self.name == "youtube":
            if self.endpoint != YOUTUBE or self.allow_plaintext_zap:
                raise ValueError("Only the approved YouTube RTMPS endpoint is supported")
        else:
            if not re.fullmatch(r"rtmps?://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+zap\.stream"
                                r"(?::(?:443|1935|4433))?(?:/[a-zA-Z0-9_-]{1,64}){1,5}", self.endpoint):
                raise ValueError("Expected an approved zap.stream endpoint")
            if u.scheme == "rtmp":
                if not self.allow_plaintext_zap or u.port not in (None, 1935):
                    raise ValueError("Plaintext zap.stream requires a separate, explicit decision")
            elif self.allow_plaintext_zap or u.port not in (443, 4433):
                raise ValueError("Check the exact advertised RTMPS port")

    @property
    def url(self):
        return urlsplit(self.endpoint)

    @property
    def tls(self):
        return self.url.scheme == "rtmps"

    def push(self, port):
        if type(port) is not int or not 20000 <= port <= 65535:
            raise ValueError("Invalid bridge port")
        return (f"push rtmp://{LOOPBACK}:{port} app={self.url.path[1:]} "
                f"tcUrl={self.endpoint} playPath={self.key};")


def bound_provider_socket(writer):
    """Limit zero-window and unacknowledged stalls on this connection only."""
    sock = writer.get_extra_info("socket")
    if sock is not None and hasattr(socket, "TCP_USER_TIMEOUT"):
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 15000)
            return True
        except OSError:
            pass
    return False


async def close_stream(writer):
    try:
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), .5)
    except (OSError, TimeoutError, RuntimeError, asyncio.CancelledError) as error:
        # close() can leave the transport flushing a peer that never reads.
        writer.transport.abort()
        if isinstance(error, asyncio.CancelledError):
            raise


def unsent_bytes(writer):
    """Linux SIOCOUTQNSD excludes bytes in flight. Include asyncio backlog."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        sock = writer.get_extra_info("socket")
        if sock is None:
            return None
        raw = fcntl.ioctl(sock.fileno(), 0x894B, bytes(4))
        return struct.unpack("=I", raw)[0] + writer.transport.get_write_buffer_size()
    except (OSError, ValueError, RuntimeError):
        return None


def total_retrans(writer):
    """Linux tcp_info.tcpi_total_retrans, cumulative segments for this connection."""
    if not sys.platform.startswith("linux") or not hasattr(socket, "TCP_INFO"):
        return None
    try:
        sock = writer.get_extra_info("socket")
        info = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 104) if sock else b""
        return struct.unpack_from("=I", info, 100)[0] if len(info) >= 104 else None
    except (OSError, ValueError, RuntimeError):
        return None


class Backlog:
    """Private receipt codes: unknown, clear, transient, sustained."""
    def __init__(self):
        self.since = None
        self.level = 0

    def sample(self, size, now):
        if size is None or size <= 65536:
            self.since = None
            self.level = 0 if size is None else 1
        elif size >= 262144:
            if self.since is None:
                self.since = now
            self.level = 3 if now - self.since >= 1 else 2
        elif self.level != 3:
            self.since = None
            self.level = 2
        return self.level


class Bridge:
    """nginx does the RTMP work. The bridge only carries a fixed TCP stream.

    The nginx listener and the two short local hops stay on loopback.
    Each bridge has independent deadlines and TCP flow control. Reject
    unverified TLS with no automatic downgrade. Never log protocol bytes.
    """
    def __init__(self, target, *, mock_ca=None, operator_armed=False, permitted=None):
        if (not isinstance(target, Target) or target.lab != (mock_ca is not None)
                or target.lab == operator_armed or type(operator_armed) is not bool):
            raise ValueError("Route and arming scope do not agree")
        self.target = target
        self.permitted = permitted
        self.context = client_context(mock_ca) if target.tls else None
        self.port = None
        self.stop = None
        self.ready = threading.Event()
        self.failed = False
        self.connections = self.accepted = self.failures = self.sent = self.received = 0
        self.connected = self.publishing = False
        self.last_end = 0
        self.last_write = 0
        self.retrans = -1
        self.queue = (0, 0, 0)
        self.timeout_enabled = False
        self.active = None
        self.loop = None
        self.thread = threading.Thread(target=self._run, name=f"{target.name}-tls", daemon=True)

    def _run(self):
        try:
            asyncio.run(self.serve())
        except Exception:
            self.failed = True
        finally:
            self.ready.set()

    def __enter__(self):
        self.thread.start()
        if not self.ready.wait(5) or self.failed or self.port is None:
            self.__exit__()
            raise RuntimeError("Unable to start loopback transport")
        return self

    def __exit__(self, *_):
        if self.stop and self.loop:
            with suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.stop.set)
        self.thread.join(8)
        if self.thread.is_alive():
            raise RuntimeError("Transport did not stop")

    async def serve(self):
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        server = await asyncio.start_server(self.connection, LOOPBACK, 0, limit=65536, backlog=2)
        self.port = server.sockets[0].getsockname()[1]
        self.ready.set()
        async with server:
            await self.stop.wait()
            if self.active:
                task = self.active
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def open(self):
        u = self.target.url
        port = u.port or 1935
        host = u.hostname
        if not self.target.lab:
            entries = await self.loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            hosts = [entry[4][0] for entry in entries]
            if not hosts or not all(ipaddress.ip_address(s).is_global and
                                    not ipaddress.ip_address(s).is_multicast for s in hosts):
                raise ValueError("Ingest DNS returned a non-public address")
            host = next((s for s in hosts if ":" not in s), hosts[0])
        options = dict(ssl=self.context, server_hostname=u.hostname, ssl_handshake_timeout=4) if self.context else {}
        return await asyncio.open_connection(host, port, limit=65536, **options)

    async def observe(self, writer):
        backlog = Backlog()
        prior = 0
        while True:
            now = time.monotonic()
            size = unsent_bytes(writer)
            count = total_retrans(writer)
            if count is not None:
                self.retrans = max(0, self.retrans) + max(0, count - prior)
                prior = count
            self.queue = (now, backlog.sample(size, now), size or 0)
            await asyncio.sleep(.25)

    async def connection(self, reader, local):
        if self.active is not None or self.stop.is_set() or (self.permitted and not self.permitted.is_set()):
            local.close()
            return
        self.active = asyncio.current_task()
        upstream = None
        copying = []
        observer = None
        try:
            async with asyncio.timeout(7):
                reply, upstream = await self.open()
            self.timeout_enabled = bound_provider_socket(upstream)
            self.last_write = 0
            self.connections += 1
            self.connected = True
            for writer in (local, upstream):
                writer.transport.set_write_buffer_limits(high=131072, low=32768)
            observer = asyncio.create_task(self.observe(upstream))
            copying = [asyncio.create_task(self.pipe(reader, upstream, True)),
                       asyncio.create_task(self.pipe(reply, local, False))]
            done, _ = await asyncio.wait(copying, return_when=asyncio.FIRST_COMPLETED)
            for job in copying:
                if job in done:
                    job.result()
        except (ValueError, OSError, TimeoutError, RuntimeError):
            self.failures += 1
            if not copying:
                self.last_end = 1  # provider connection setup
        finally:
            self.connected = self.publishing = False
            tasks = copying + ([observer] if observer else [])
            for job in tasks:
                job.cancel()
            try:
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                await asyncio.gather(*(close_stream(w) for w in (upstream, local) if w))
            finally:
                self.queue = (0, 0, 0)
                self.active = None

    async def pipe(self, reader, writer, outbound):
        tail = b""
        while True:
            # 10s digit identifies the direction. Only fixed numeric codes
            # leave this worker, never provider errors, addresses or payloads.
            direction = 10 if outbound else 20
            writing = False
            try:
                data = await asyncio.wait_for(reader.read(65536), 12 if outbound else 70)
                if not data:
                    self.last_end = direction + 1
                    return
                writing = True
                writer.write(data)
                await asyncio.wait_for(writer.drain(), 4)
            except TimeoutError:
                self.last_end = direction + (3 if writing else 2)
                raise
            except (OSError, ValueError, RuntimeError):
                self.last_end = direction + (5 if writing else 4)
                raise
            if outbound:
                self.sent += len(data)
                self.last_write = time.monotonic()
            else:
                self.received += len(data)
                # A non-authoritative response hint. Independent receiver or
                # provider health remains necessary to establish actual delivery.
                if not self.publishing and b"NetStream.Publish.Start" in tail + data:
                    self.publishing = True
                    self.accepted += 1
                tail = data[-24:]

    def health(self):
        sampled, level, size = self.queue
        fresh = self.connected and time.monotonic() - sampled < 1
        return {"retrans": self.retrans, "queue_level": level if fresh else 0, "unsent_bytes": size if fresh else 0,
                "user_timeout": self.timeout_enabled, "tls": self.target.tls,
                "connected": self.connected, "publish_hint": self.publishing,
                "connections": self.connections, "accepted": self.accepted, "failures": self.failures,
                "sent_bytes": self.sent, "received_bytes": self.received,
                "recent_send": self.connected and time.monotonic() - self.last_write < 3}
