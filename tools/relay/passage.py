"""HOME only. Carry one opaque Shield TLS connection to the fixed LG1 WireGuard IP."""
import asyncio
from contextlib import suppress
import os
import socket
import threading

from .security import local_address, PORT
from .status import wireguard_route


def media_congestion(writer):
    """Only the connected outgoing media socket. Preserve the OS default on failure."""
    if os.environ.get("LG_MEDIA_BBR") != "1":
        return False
    sock = writer.get_extra_info("socket")
    if sock is None or not hasattr(socket, "TCP_CONGESTION"):
        return False
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_CONGESTION, b"bbr")
        return sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_CONGESTION, 32).split(b"\0")[0] == b"bbr"
    except OSError:
        # An absent module or permission must never block a broadcast.
        return False


class Passage:
    def __init__(self, lan, shield, local, edge, *, lab=False, destination=PORT):
        for address in (lan, shield, local, edge):
            local_address(address, lab=lab)
        if not lab:
            if len({lan, shield, local, edge}) != 4 or destination != PORT:
                raise ValueError("Invalid HOME bridge addresses")
            wireguard_route(local, edge)
        elif not 20000 <= destination <= 65535:
            raise ValueError("Invalid loopback test port")
        self.lan, self.shield = lan, shield
        self.local, self.edge, self.destination = local, edge, destination
        self.lab = lab
        self.port = 0 if lab else PORT
        self.active = None
        self.thread = threading.Thread(target=self._run, name="shield-passage", daemon=True)
        self.ready = threading.Event()
        self.stop = None
        self.loop = None
        self.failed = False
        self.accepted = self.rejected = self.failures = 0

    def _run(self):
        try:
            asyncio.run(self.serve())
        except Exception:
            self.failed = True
        finally:
            self.ready.set()

    def __enter__(self):
        self.thread.start()
        if not self.ready.wait(5) or self.failed:
            self.__exit__()
            raise RuntimeError("Unable to start the HOME passage")
        return self

    def __exit__(self, *_):
        if self.stop is not None:
            with suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.stop.set)
        self.thread.join(8)
        if self.thread.is_alive():
            raise RuntimeError("HOME passage failed to stop")

    async def serve(self):
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        async with await asyncio.start_server(self.accept, self.lan, self.port, limit=65536, backlog=2) as server:
            self.port = server.sockets[0].getsockname()[1]
            self.ready.set()
            await self.stop.wait()
            if task := self.active:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def accept(self, reader, writer):
        if self.active or self.stop.is_set() or writer.get_extra_info("peername")[0] != self.shield:
            self.rejected += 1
            writer.close()
            return
        self.active = asyncio.current_task()
        remote = None
        jobs = []
        try:
            if not self.lab:
                await asyncio.to_thread(wireguard_route, self.local, self.edge)
            inbound, remote = await asyncio.wait_for(asyncio.open_connection(self.edge, self.destination,
                                                local_addr=(self.local, 0), limit=65536), 4)
            if not self.lab and os.environ.get("LG_MEDIA_BBR") == "1":
                if not media_congestion(remote):
                    print("Media congestion control unavailable. Using socket default.", flush=True)
            self.accepted += 1
            jobs = [asyncio.create_task(self.pipe(reader, remote, 10)),
                    asyncio.create_task(self.pipe(inbound, writer, 30))]
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except Exception:
            self.failures += 1
        finally:
            for task in jobs:
                task.cancel()
            if jobs:
                await asyncio.gather(*jobs, return_exceptions=True)
            for stream in remote, writer:
                if stream:
                    stream.close()
                    with suppress(OSError, TimeoutError):
                        await asyncio.wait_for(stream.wait_closed(), .5)
            self.active = None

    @staticmethod
    async def pipe(reader, writer, timeout):
        writer.transport.set_write_buffer_limits(high=131072, low=32768)
        while data := await asyncio.wait_for(reader.read(65536), timeout):
            writer.write(data)
            await asyncio.wait_for(writer.drain(), 5)
