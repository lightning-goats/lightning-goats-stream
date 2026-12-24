"""LG1-side dedicated publisher peer. No existing WireGuard configuration is edited."""
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile

SERVICE = "lightning-goats-shield-peer.service"
UNIT = Path("/etc/systemd/system") / SERVICE
WG = "/usr/bin/wg"
FW = "/usr/bin/firewall-cmd"
SYSTEM = "/usr/bin/systemctl"
ROOT = Path.home() / ".lightning-goats-shield/private-lg1"


def run(*args, stdin=None, query=False):
    r = subprocess.run(["sudo", "-n", *args], input=stdin, capture_output=True, text=True, timeout=15)
    if query and (r.returncode, r.stdout.strip()) in ((0, "yes"), (1, "no")):
        return r.returncode == 0
    if r.returncode or query:
        raise RuntimeError("Peer operation failed")
    return r.stdout.strip()


def ensure(value):
    if not value:
        raise ValueError("Unexpected station or peer configuration")


def key(value):
    raw = base64.b64decode(value, validate=True)
    ensure(len(raw) == 32 and any(raw) and base64.b64encode(raw).decode() == value)
    return value


def config(client, server, public, zone):
    client, server = map(ipaddress.IPv4Address, (client, server))
    ensure(server.is_private and not server.is_loopback and client != server and
           client in ipaddress.ip_network(f"{server}/24", strict=False))
    ensure(re.fullmatch(r"[a-zA-Z0-9_-]+", zone) and zone != "trusted")
    # Install only negative direct rules. A packet still requires the precise
    # zone allow rule and the relay's certificate and pairing checks.
    source = f"-s {client}/32"
    drops = [f"ipv4 raw PREROUTING 0 {source} {match} -j DROP" for match in (
        "! -i wg0", f"! -d {server}/32", "! -p tcp", "-p tcp ! --dport 31935")]
    drops.append(f"ipv4 filter FORWARD 0 {source} -j DROP")
    checks = "\n".join(f"ExecStartPre={FW} --direct --query-rule {drop}" for drop in drops)
    rule = (f'rule family="ipv4" source address="{client}/32" destination address="{server}/32" '
            'port port="31935" protocol="tcp" accept')
    unit = f"""[Unit]
Description=Lightning Goats Shield media peer
After=wg-quick@wg0.service firewalld.service
Requires=wg-quick@wg0.service
BindsTo=firewalld.service
PartOf=wg-quick@wg0.service firewalld.service

[Service]
Type=oneshot
RemainAfterExit=yes
{checks}
ExecStart={WG} set wg0 peer {key(public)} allowed-ips {client}/32
ExecStop={WG} set wg0 peer {public} remove
CapabilityBoundingSet=CAP_NET_ADMIN
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes

[Install]
WantedBy=multi-user.target
"""
    return drops, rule, unit


def inspect():
    net = json.loads((ROOT / "network.json").read_text())
    local = ipaddress.IPv4Address(net["local"])
    subnet = ipaddress.ip_network(f"{local}/24", strict=False)
    dev = json.loads(run("ip", "-j", "-d", "addr", "show", "dev", "wg0"))[0]
    ensure(dev["linkinfo"]["info_kind"] == "wireguard" and "UP" in dev["flags"])
    ensure(any(a["local"] == str(local) and a["prefixlen"] == 24 for a in dev["addr_info"]))
    zone = run(FW, "--get-zone-of-interface=wg0")
    ensure(zone == run(FW, "--permanent", "--get-zone-of-interface=wg0"))
    ensure(not UNIT.exists() and not (ROOT / "direct.json").exists())
    peers = run(WG, "show", "wg0", "allowed-ips").splitlines()
    networks = [ipaddress.ip_network(v.rstrip(",")) for line in peers for v in line.split()[1:]]
    disk = run("grep", "-iE", "^[[:space:]]*AllowedIPs[[:space:]]*=", "/etc/wireguard/wg0.conf")
    networks += [ipaddress.ip_network(s.strip()) for line in disk.splitlines()
                 for s in line.split("=", 1)[1].split("#")[0].split(",")]
    client = next(subnet[i] for i in range(240, 199, -1) if subnet[i] != local and
                  str(subnet[i]) != net["peer"] and not any(subnet[i] in n for n in networks))
    route = json.loads(run("ip", "-j", "route", "get", str(client), "from", str(local)))[0]
    ensure(route["dev"] == "wg0" and "gateway" not in route)
    endpoint = socket.gethostbyname(sys.argv[2])
    ensure(ipaddress.IPv4Address(endpoint).is_global and any(a["local"] == endpoint
           for d in json.loads(run("ip", "-j", "addr", "show")) for a in d.get("addr_info", [])))
    profile = dict(client=str(client), server=str(local), endpoint=endpoint,
                   port=int(run(WG, "show", "wg0", "listen-port")),
                   publicKey=key(run(WG, "show", "wg0", "public-key")))
    return profile, zone


def check_idle():
    import time
    h = json.loads((ROOT / "health.json").read_text())
    ensure(0 <= time.time() - h["observed_at"] < 6 and h["publisher"] is False and
           h["armed"] is True and h.get("pending") is False and not (ROOT / "hold.json").exists())


def main():
    os.umask(0o077)
    profile, zone = inspect()
    checking = sys.argv[1] == "check"
    payload = {} if checking else json.loads(sys.stdin.buffer.readline(2048))
    public = base64.b64encode(bytes(range(32))).decode() if checking else key(payload["publicKey"])
    ensure(public not in run(WG, "show", "wg0", "peers").splitlines() and public != profile["publicKey"])
    drops, rule, unit = config(profile["client"], profile["server"], public, zone)
    changes = []
    for prefix in ([FW, "--permanent"], [FW]):
        for drop in drops:
            changes.append((prefix + ["--direct"], ["--{}-rule", *drop.split()]))
        changes.append((prefix + ["--zone="+zone], ["--{}-rich-rule="+rule]))

    def apply(operation, item):
        prefix, args = item
        return run(*prefix, args[0].format(operation), *args[1:], query=operation == "query")

    for item in changes:
        ensure(not apply("query", item))
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        here = Path(tmp)
        (here / SERVICE).write_text(unit)
        subprocess.run(["systemd-analyze", "verify", str(here/SERVICE)], capture_output=True, check=True, timeout=15)
        if checking:
            print(json.dumps(profile))
            return
        ensure(sys.argv[1] == "install" and payload["profile"] == profile)
        check_idle()
        added = []
        try:
            for target in (UNIT,):
                ensure(not target.exists())
                run("/usr/bin/install", "-o", "root", "-g", "root", "-m", "0644",
                    str(here/target.name), str(target))
            for item in changes:
                apply("add", item)
                added.append(item)
                ensure(apply("query", item))
            run(SYSTEM, "daemon-reload")
            run(SYSTEM, "enable", "--now", SERVICE)
            ensure(run(SYSTEM, "is-active", SERVICE) == "active")
            ensure(any(line.split() == [public, profile["client"]+"/32"]
                       for line in run(WG, "show", "wg0", "allowed-ips").splitlines()))
            check_idle()
            with (ROOT / "direct.json").open("x") as f:
                json.dump({"client": profile["client"]}, f)
        except Exception:
            if UNIT.exists():
                run(SYSTEM, "disable", "--now", SERVICE)
            if public in run(WG, "show", "wg0", "peers").splitlines():
                run(WG, "set", "wg0", "peer", public, "remove")
            for item in reversed(added):
                apply("remove", item)
            for target in (UNIT,):
                if target.exists() and target.read_bytes() == (here/target.name).read_bytes():
                    run("/usr/bin/unlink", str(target))
            run(SYSTEM, "daemon-reload")
            raise
    print(json.dumps({"installed": True}))


if __name__ == "__main__":
    main()
