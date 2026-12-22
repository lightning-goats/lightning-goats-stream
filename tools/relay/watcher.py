"""HOME watcher wrapper. Only the pinned zap-mode logic can issue publication requests."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from .security import read_private
from .status import Detector, LIVE, IDLE


def load_zap(bundle):
    source = bundle / "watch" / "nostr-stream-zap"
    loader = SourceFileLoader("shield_zap", str(source))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


def video_id(url):
    match = re.fullmatch(r"https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})", url)
    if not match:
        raise ValueError("Invalid stored broadcast URL")
    return match[1]


def checked_state(state):
    if not isinstance(state, dict):
        raise ValueError("Review the existing outbox")
    urls = state.get("pending_goals", [])
    if (not isinstance(urls, list) or len(urls) > 100 or
            any(not isinstance(url, str) for url in urls) or len(set(urls)) != len(urls)):
        raise ValueError("Invalid pending broadcasts")
    for url in urls + ([state["url"]] if "url" in state else []):
        video_id(url)
    return state


def synchronizer(zap, api, program, state_file, goals, guard=None):
    """Remember the broadcast even if preparation or a later PATCH is interrupted."""
    if state_file.exists():
        checked_state(json.loads(read_private(state_file)))

    class Durable(zap.Synchronizer):
        def save_state(self, state):
            super().save_state(checked_state(state))

        def prepare(self, url):
            video_id(url)
            if guard:
                guard()
            if url != self.state.get("url"):
                pending = [old for old in self.state.get("pending_goals", []) if old != url]
                old = self.state.get("url")
                if old and old not in pending:
                    pending.append(old)
                self.save_state({"url": url, "pending_goals": pending})
            return super().prepare(url)

    return Durable(api, program, state_file, goals)


def evaluate(detector, watcher):
    """Check the signal before defaults, any note, or offline retirement logic."""
    try:
        signal = detector.read()
        if signal not in (LIVE, IDLE):
            raise ValueError("Status unknown or watcher disarmed")
        watcher.publishing = lambda: signal == LIVE
        # Avoid a defaults PATCH on a never-started broadcaster.
        if signal == IDLE and not watcher.sync.state:
            return "idle"
        watcher.tick()
        return "live" if signal == LIVE else "offline check"
    except Exception:
        watcher.offline_checks = 0
        watcher.pending_checks.clear()
        return "unknown"


def run_watcher(root, bundle, local, edge, seconds):
    if not 60 <= seconds <= 43200:
        raise ValueError("Invalid watcher window")
    # Local authorization is separate from the relay's notes gate.
    detector = Detector(root, local, edge)
    zap = load_zap(bundle)
    home = Path.home()
    nak = home / ".local" / "bin" / "nak"
    if not os.access(nak, os.X_OK):
        raise ValueError("HOME signer client unavailable")
    # Avoid inheriting another operator's client, identity, proxies or key logs.
    for name in ("NOSTR_SECRET_KEY", "NOSTR_CLIENT_KEY", "SSLKEYLOGFILE", "HTTP_PROXY", "HTTPS_PROXY",
                 "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(name, None)
    os.environ["PATH"] = str(nak.parent) + ":/usr/local/bin:/usr/bin:/bin"
    if Path(shutil.which("nak") or "") != nak:
        raise ValueError("Unexpected signer executable")
    metadata = root / "metadata.json"
    zap.validate_metadata(json.loads(read_private(metadata)))
    signer = zap.RemoteSigner(home)
    api = zap.ZapApi(zap.API_URL, signer.sign)
    state = home / ".local/state/nostr-stream-zap/state.json"
    sync = synchronizer(zap, api, bundle / "watch/nostr-stream", state,
                        home / ".local/state/lightning-goats-stream/goals")
    watcher = zap.Watcher(api, sync, metadata, lambda: False,
                          lambda: zap.youtube_state(home, include_thumbnail=True), lambda: zap.read_events(signer),
                          signer.public_key, api.base_url, youtube_by_url=lambda url: zap.youtube_state(home, url))
    now = time.monotonic
    until = now() + seconds
    previous = None
    while now() < until:
        status = evaluate(detector, watcher)
        if status != previous:
            print("HOME stream detection", status, flush=True)
            previous = status
        time.sleep(10)
