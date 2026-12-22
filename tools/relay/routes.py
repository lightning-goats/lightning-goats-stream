"""Strictly scoped LG1 route changes. Stage while idle, promote only after a verified send."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import tempfile

from .egress import Target, NAMES, YOUTUBE
from .nginx import Instance
from .security import load_json, private_dir, read_private, store_private


def disabled():
    return {"version": 1, "youtube": {"enabled": False, "endpoint": YOUTUBE, "key": ""},
            "zap": {"enabled": False, "endpoint": "", "key": "", "allow_plaintext": False}}


def validate(config):
    if (type(config) is not dict or set(config) != {"version", *NAMES}
            or type(config["version"]) is not int or config["version"] != 1):
        raise ValueError("Invalid route schema")
    result = {}
    for name in NAMES:
        row = config[name]
        if (type(row) is not dict or set(row) != set(disabled()[name]) or type(row["enabled"]) is not bool
                or type(row["key"]) is not str or type(row["endpoint"]) is not str or
                type(row.get("allow_plaintext", False)) is not bool):
            raise ValueError("Unexpected provider fields")
        if row == disabled()[name]:
            continue
        if row["enabled"] and not row["key"]:
            raise ValueError("Enabled destination missing key")
        if not row["endpoint"]:
            raise ValueError("Missing provider endpoint")
        target = Target(name, row["endpoint"], row["key"] or "disabled-placeholder", row.get("allow_plaintext", False))
        if row["enabled"]:
            result[name] = target
    return result


def update(config, name, *, enabled, endpoint="", replacement="", clear=False, allow_plaintext=False):
    validate(config)
    if name not in NAMES or type(clear) is not bool or (clear and (replacement or enabled)):
        raise ValueError("Invalid route change")
    result = dict(config)
    if clear:
        result[name] = disabled()[name]
    else:
        row = {"enabled": enabled, "endpoint": endpoint or config[name]["endpoint"],
               "key": replacement or config[name]["key"]}
        if name == "zap":
            row["allow_plaintext"] = allow_plaintext
        result[name] = row
    validate(result)
    return result


def redacted(config):
    routes = validate(config)
    return {name: {"configured": bool(config[name]["key"]), "enabled": name in routes,
                   "transport": ("TLS" if routes[name].tls else "PLAINTEXT") if name in routes else "off"}
            for name in NAMES}


@contextmanager
def exclusive(root, name="operator"):
    if name not in ("operator", "watcher", "passage"):
        raise ValueError("Unknown lock")
    fd = os.open(private_dir(root) / (name + ".lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class Routes:
    """Caller holds exclusive() across the full operation, including a live run."""
    def __init__(self, root, module):
        self.root = private_dir(root)
        self.module = module
        self.active = root / "accepted.json"
        self.candidate = root / "candidate.json"
        self.backup = root / "previous.json"

    def current(self, pending=True):
        path = self.candidate if pending and self.candidate.is_file() else self.active
        config = load_json(path) if path.is_file() else disabled()
        validate(config)
        return config

    def check(self, config):
        targets = validate(config)
        if targets:
            with tempfile.TemporaryDirectory(dir=self.root) as path:
                # Syntax only, no nginx start, no listening or connecting to providers.
                Instance(path, self.module, [t.push(44000 + i) for i, t in enumerate(targets.values())])
        return targets

    def stage(self, config):
        self.check(config)
        store_private(self.candidate, config)

    def commit(self):
        if not self.candidate.is_file():
            return
        self.check(self.current())
        store_private(self.backup, self.current(pending=False))
        os.replace(self.candidate, self.active)
        self._sync()

    def discard(self):
        self.candidate.unlink(missing_ok=True)
        self._sync()

    def restore(self):
        if not self.backup.is_file():
            raise ValueError("No previous accepted state")
        config = load_json(self.backup)
        self.check(config)
        self.discard()
        store_private(self.active, config)

    def _sync(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
