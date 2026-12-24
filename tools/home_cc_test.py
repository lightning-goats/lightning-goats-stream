"""Off-air HOME → LG1 TCP comparison using an existing host-key-pinned SSH path.

Run after approval to load tcp_bbr. No listener, agent forwarding, saved
server changes, production credentials, media or provider actions.
"""
from pathlib import Path
import json
import os
import shlex
import subprocess
import time

from station import ssh, state
from device import RunError

# SSH ProxyCommand transports the operator's encrypted LG1 connection across
# HOME. No login key is forwarded. Restrict the peer to the existing WG link.
PROXY = """
import ipaddress, json, os, socket, subprocess, sys, threading, signal
from pathlib import Path
signal.alarm(90)
mode = sys.argv[1]
if mode not in ('cubic','bbr'):raise ValueError()
s = socket.socket()
s.setsockopt(socket.IPPROTO_TCP, socket.TCP_CONGESTION, mode.encode())
if os.geteuid() == 0:raise ValueError()
import pwd
folder = Path(pwd.getpwuid(os.getuid()).pw_dir)/'.lightning-goats-shield/private-home'
net = json.loads((folder/'network.json').read_text())
local, peer = [str(ipaddress.IPv4Address(net[k])) for k in ('local','peer')]
route = json.loads(subprocess.check_output(['/usr/sbin/ip','-j','route','get',peer,'from',local]))[0]
if route['dev'] != 'wg0':raise ValueError()
s.settimeout(35)
s.bind((local,0))
s.connect((peer,22))
if s.getsockopt(socket.IPPROTO_TCP,socket.TCP_CONGESTION,32).split(bytes(1))[0] != mode.encode():raise ValueError()
def outbound():
    try:
        while data:=os.read(0,32768):
            s.sendall(data)
    finally:
        s.shutdown(socket.SHUT_WR)
threading.Thread(target=outbound,daemon=True).start()
while data:=s.recv(32768):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
"""

SINK = """
import hashlib,json,sys,time,signal
signal.alarm(80)
count=int(sys.argv[1])
start=None
times=[]
digest=hashlib.sha256()
print('ready',flush=True)
for i in range(count):
    block=sys.stdin.buffer.read(12500)
    if len(block)!=12500:raise EOFError()
    digest.update(block)
    now=time.monotonic()
    if start is None:start=now
    times.append(now-start)
print(json.dumps([digest.hexdigest(),times]),flush=True)
"""


def idle():
    edge, home = state()
    if (not edge["fresh"] or edge["publisher"] or edge["pending"] or not home["fresh"]
            or home["live"] or not home["authoritative"]):
        raise RunError("Requires a verified idle station")


def transfer(mode, kbps, seconds):
    import hashlib
    if mode not in ("cubic", "bbr") or kbps not in (4200, 5600, 7000) or not 5 <= seconds <= 45:
        raise ValueError("Unsupported comparison")
    count = seconds * kbps // 100
    command = ["python3", "-IB", "-c", PROXY, mode]
    proxy = shlex.join(ssh("home", command))
    args = ssh("lg1", ["python3", "-IB", "-c", SINK, str(count)])
    args[1:1] = ["-o", "ControlPath=none", "-o", "Compression=no", "-o", "ProxyCommand="+proxy]
    digest = hashlib.sha256()
    block = os.urandom(12500)
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            if proc.stdout.readline().strip() != b'ready':
                raise RunError("Private transfer unavailable")
            start = time.monotonic()
            for i in range(count):
                time.sleep(max(0, start + i * 100 / kbps - time.monotonic()))
                proc.stdin.write(block)
                proc.stdin.flush()
                digest.update(block)
            result = proc.stdout.readline()
            if not result:
                raise RunError("Missing delivery confirmation")
            received, times = json.loads(result)
            if received != digest.hexdigest() or len(times) != count:
                raise RunError("Comparison payload mismatch")
        finally:
            proc.stdin.close()
            proc.wait(timeout=12)
    delay = sorted((t-i*100/kbps)*1000 for i,t in enumerate(times))
    return dict(mode=mode, target=kbps, seconds=seconds, achieved=round((count-1)*100/times[-1]),
                p95_lag_ms=round(delay[int(.95*count)]), peak_lag_ms=round(delay[-1]),
                max_gap_ms=round(1000*max(b-a for a,b in zip(times,times[1:]))))


if __name__ == '__main__':
    results = []
    os.umask(0o077)
    for rate in (5600, 7000):
        for algorithm in ("cubic","bbr","bbr","cubic"):
            idle()
            row=transfer(algorithm,rate,25)
            print(row,flush=True)
            results.append(row)
            Path("evidence/home-cc.json").write_text(json.dumps(results,indent=2))
