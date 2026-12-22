"""Run a distinct unprivileged nginx prefix. Never signal the system service."""
import http.client
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time
import xml.etree.ElementTree as ET

from .publisher import LAB_APP, LAB_STREAM, LIVE_APP, LIVE_STREAM, LOOPBACK
from .ownership import Ownership


def available_port():
    with socket.socket() as sock:
        sock.bind((LOOPBACK, 0))
        return sock.getsockname()[1]


def nginx_text(module, ingest, stat, pushes, *, auth_port, production=False):
    # Only render directives compiled from separately validated routes.
    module = Path(module).resolve(strict=True)
    if not 20000 <= auth_port <= 65535 or auth_port in (ingest, stat):
        raise ValueError("Invalid callback port")
    if not re.fullmatch(r"/[a-zA-Z0-9._/-]+/ngx_rtmp_module\.so", str(module)):
        raise ValueError("Unexpected module path")
    if len(pushes) not in (1, 2) or any(not s.startswith("push rtmp://127.0.0.1:") or
                                         s.count(";") != 1 or not s.endswith(";") or
                                         any(x in s for x in "\n\r{}#'$\"") for s in pushes):
        raise ValueError("Unsafe relay target")
    if production:
        if ingest != 1935 or stat != 8089:
            raise ValueError("Production ports are fixed")
        app = LIVE_APP
    else:
        if ingest == stat or not all(20000 <= p <= 65535 for p in (ingest, stat)):
            raise ValueError("Private ports required")
        app = LAB_APP
    return f"""load_module {module};
worker_processes 1;
daemon off;
pid nginx.pid;
error_log /dev/null crit;
events {{ worker_connections 128; }}
rtmp {{
    access_log off;
    server {{
        listen 127.0.0.1:{ingest};
        chunk_size 4096;
        ping 5s;
        ping_timeout 5s;
        application {app} {{
            live on;
            record off;
            allow publish 127.0.0.1;
            deny publish all;
            deny play all;
            on_publish http://127.0.0.1:{auth_port}/publish;
            meta publish;
            interleave on;
            wait_key on;
            wait_video on;
            idle_streams off;
            push_reconnect 1s;
            {chr(10).join(pushes)}
        }}
    }}
}}
http {{
    access_log off;
    client_body_temp_path client;
    proxy_temp_path proxy;
    fastcgi_temp_path fastcgi;
    uwsgi_temp_path uwsgi;
    scgi_temp_path scgi;
    server {{
        listen 127.0.0.1:{stat};
        location = /stat {{ rtmp_stat all; }}
        location / {{ return 404; }}
    }}
}}
"""


class Instance:
    """Own only our child PID, log-free configuration and private stats socket."""
    def __init__(self, folder, module, pushes, *, production=False):
        self.root = Path(folder).resolve()
        self.binary = shutil.which("nginx")
        self.ingest, self.stat = (1935, 8089) if production else (available_port(), available_port())
        self.app, self.stream = (LIVE_APP, LIVE_STREAM) if production else (LAB_APP, LAB_STREAM)
        self.module, self.production = module, production
        self.process = None
        if not self.binary or self.root.stat().st_uid != os.getuid() or self.root.stat().st_mode & 0o077:
            raise ValueError("Need nginx and a private owned prefix")
        self.config = self.root / "nginx.conf"
        self.owner = Ownership(self.app, self.stream, available_port())
        text = nginx_text(module, self.ingest, self.stat, pushes, auth_port=self.owner.port, production=production)
        with self.config.open("x") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(text)
        self.args = [self.binary, "-e", "/dev/null", "-p", str(self.root) + "/", "-c", str(self.config)]
        self.test()

    def test(self):
        result = subprocess.run([*self.args, "-t"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
        if result.returncode:
            raise ValueError("Private nginx syntax or module compatibility check failed")

    def __enter__(self):
        # Fail if an existing loopback listener would mask this instance's startup.
        for port in (self.ingest, self.stat):
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((LOOPBACK, port))
        self.owner.__enter__()
        try:
            self.process = subprocess.Popen(self.args, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(70):
                if self.process.poll() is not None:
                    break
                try:
                    if self.status()["publishers"] == 0:
                        return self
                except (OSError, http.client.HTTPException):
                    pass
                time.sleep(.05)
            raise RuntimeError("Private relay startup failed")
        except BaseException:
            self.__exit__()
            raise

    def status(self):
        if self.process is None or self.process.poll() is not None:
            raise ConnectionError("Private relay stopped")
        conn = http.client.HTTPConnection(LOOPBACK, self.stat, timeout=1)
        try:
            conn.request("GET", "/stat")
            response = conn.getresponse()
            payload = response.read(256 * 1024)
            if response.status != 200 or len(payload) >= 256 * 1024:
                raise ValueError("Invalid relay status")
            root = ET.fromstring(payload)
            apps = [a for a in root.findall("./server/application") if a.findtext("name") == self.app]
            if len(apps) != 1:
                raise ValueError("Unexpected application")
            streams = [s for s in apps[0].findall("./live/stream") if s.findtext("name") == self.stream]
            return {"publishers": sum(len(s.findall("./client/publishing")) for s in streams),
                    "clients": sum(len(s.findall("./client")) for s in streams),
                    "bytes_in": sum(int(s.findtext("bytes_in", "0")) for s in streams)}
        finally:
            conn.close()

    def __exit__(self, *_):
        try:
            if self.process and self.process.poll() is None:
                self.process.terminate()
                self.process.wait(timeout=8)
        finally:
            self.owner.__exit__()
