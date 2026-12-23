"""Host-local installation for the isolated Stream services. Run as the station owner."""
from pathlib import Path
import os
import pwd
import re
import subprocess
import tempfile
import time

from .access import command, interface, lg1_rules
from .link import BASE, validate_network
from .security import load_json, private_dir

JOBS = {"home": ("passage", "announcer"), "lg1": ("relay",)}


def unit(root, bundle, job, user):
    for part in (str(root), str(bundle), user):
        if not re.fullmatch(r"[/A-Za-z0-9_.-]+", part):
            raise ValueError("Unsafe deployment path")
    extras = ""
    if job == "announcer":
        from .home_job import credential_name
        selected = credential_name(load_json(root / "announcer-job.json")["client"])
        extras = "LoadCredentialEncrypted=nostr-client-key:/etc/credstore.encrypted/" + selected
    if job == "relay":
        extras = "RuntimeDirectory=lightning-goats-relay\nRuntimeDirectoryMode=0700"
    return f"""[Unit]
Description=Lightning Goats Stream {job}
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=180
StartLimitBurst=8

[Service]
Type=exec
User={user}
WorkingDirectory={bundle}
ExecStart=/usr/bin/python3 -E -s -B {bundle}/studio.py service {job}
Restart=on-failure
RestartSec=30
TimeoutStopSec=20
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths={root}
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
LimitCORE=0
{extras}

[Install]
WantedBy=multi-user.target
"""


def firewall(role, net):
    if role == "lg1":
        for check, add, remove in lg1_rules(net, time.time()+1200):
            for opts in (["--permanent"], []):
                def scope(args):
                    return args[:1] + opts + args[1:]
                yield scope(check), scope(add[:-1]), scope(remove)
    else:
        dev = interface(net["lan"], net["shield"])
        args = ["allow", "in", "on", dev, "proto", "tcp", "from", net["shield"],
                "to", net["lan"], "port", "31935"]
        fw = ["/usr/sbin/ufw"]
        if not command(fw+["status"]).startswith("Status: active"):
            raise RuntimeError("HOME firewall unavailable")
        check = ["/usr/sbin/iptables", "-w", "4", "-C", "ufw-user-input", "-i", dev, "-p", "tcp",
                 "-s", net["shield"], "-d", net["lan"], "--dport", "31935", "-j", "ACCEPT"]
        yield check, fw + args, fw + ["--force", "delete", *args]


def install(role):
    if os.getuid() == 0 or role not in JOBS:
        raise ValueError("Use the unprivileged station owner")
    bundle = private_dir(Path(__file__).resolve().parents[1])
    root = private_dir(BASE / ("private-" + role))
    net = validate_network(load_json(root / "network.json"))
    if net["role"] != role or bundle.parent != BASE / "staging":
        raise ValueError("Wrong host")
    user = pwd.getpwuid(os.getuid()).pw_name
    manager = ["/usr/bin/systemctl"]
    installed, undo = [], []
    with tempfile.TemporaryDirectory(dir=root) as folder:
        units = []
        for job in JOBS[role]:
            filename = "lightning-goats-" + job + ".service"
            target = Path("/etc/systemd/system") / filename
            if target.exists() or target.is_symlink() or command(manager + ["show", "-p", "FragmentPath", "--value", filename]):
                raise RuntimeError("Refusing to overwrite an existing unit")
            source = Path(folder) / filename
            source.write_text(unit(root, bundle, job, user))
            subprocess.run(["systemd-analyze", "verify", str(source)], capture_output=True, check=True, timeout=20)
            units.append((source, target))
        try:
            for source, target in units:
                command(["/usr/bin/install", "-m", "0644", "-o", "root", "-g", "root", str(source), str(target)])
                installed.append(target)
            command(manager + ["daemon-reload"])
            for check, add, remove in firewall(role, net):
                if not command(check, query=True):
                    command(add)
                    undo.append(remove)
                    if not command(check, query=True):
                        raise RuntimeError("Firewall verification failed")
            for target in installed:
                command(manager + ["enable", "--now", target.name])
            time.sleep(4)
            for target in installed:
                if command(manager + ["is-active", target.name]) != "active":
                    raise RuntimeError("Service startup failed")
            return {"services": len(installed), "new_rule_entries": len(undo)}
        except BaseException:
            for target in reversed(installed):
                subprocess.run(["sudo", "-n", *manager, "disable", "--now", target.name], capture_output=True)
            for args in reversed(undo):
                command(args)
            for target in installed:
                command(["/usr/bin/unlink", str(target)])
            command(manager + ["daemon-reload"])
            raise
