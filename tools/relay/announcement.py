"""HOME only. Run inside a short-lived systemd unit with an approved client.

This adapter never accepts signer commands, arbitrary messages or returned
credentials over SSH. Only fixed status flags are printed.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import time
from urllib.parse import urlsplit
import urllib.request

from .security import exclusive, load_json, private_dir, read_private, store_private
from .watcher import load_zap


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


CHANNEL_ID = "UCQD39At16ZBivLzHtkruZxg"
WATCH = "https://www.youtube.com/watch?v="


def channel_video(page, expected=None):
    """Accept only an unambiguous first-party stream card. Missing is unknown."""
    data = json.JSONDecoder().raw_decode(page.split("ytInitialData = ", 1)[1])[0]
    if data["metadata"]["channelMetadataRenderer"]["externalId"] != CHANNEL_ID:
        raise ValueError("Unexpected channel")
    tabs = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]
    tab, = [t["tabRenderer"] for t in tabs if t.get("tabRenderer", {}).get("selected")]
    rows = tab["content"]["richGridRenderer"]["contents"]
    live, ended = [], set()
    for row in rows:
        card = row.get("richItemRenderer", {}).get("content", {}).get("lockupViewModel")
        if not card or card.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
            continue
        video = card["contentId"]
        badges = [b["thumbnailBadgeViewModel"] for overlay in card["contentImage"]["thumbnailViewModel"]["overlays"]
                  for b in overlay.get("thumbnailBottomOverlayViewModel", {}).get("badges", [])]
        active = any(b["badgeStyle"] == "THUMBNAIL_OVERLAY_BADGE_STYLE_LIVE" for b in badges)
        if not active and video != expected:
            continue
        command = card["rendererContext"]["commandContext"]["onTap"]["innertubeCommand"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video) or command["watchEndpoint"]["videoId"] != video:
            raise ValueError("Mismatched watch target")
        if active:
            live.append(video)
        elif any(re.fullmatch(r"(?:[0-9]+:)?[0-9]+:[0-9]{2}", b.get("text", "")) for b in badges):
            meta = card["metadata"]["lockupMetadataViewModel"]["metadata"]["contentMetadataViewModel"]
            if any(p["text"]["content"].startswith("Streamed ") for r in meta["metadataRows"]
                   for p in r.get("metadataParts", [])):
                ended.add(video)
    if len(live) > 1:
        raise ValueError("Multiple live videos")
    if live and (expected is None or live[0] == expected):
        return "is_live", WATCH + live[0]
    if expected and expected in ended and expected not in live:
        return "was_live", WATCH + expected
    raise ValueError("No confirmed public status")


def youtube_lookup(zap, home, *, expected=None, thumbnail=False):
    from .watcher import video_id
    try:
        return zap.youtube_state(home, *([expected] if expected else []), include_thumbnail=thumbnail)
    except (zap.ZapError, subprocess.TimeoutExpired):
        pass
    # No cookies, signer, API key or redirects. Never retire on an empty page.
    url = "https://www.youtube.com/channel/" + CHANNEL_ID + "/streams"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    with opener.open(urllib.request.Request(url, headers={"Accept-Language": "en-US"}), timeout=7) as response:
        page = response.read(4_000_000).decode()
    status, video = channel_video(page, video_id(expected) if expected else None)
    if thumbnail:
        return status, video, "https://i.ytimg.com/vi/" + video_id(video) + "/hqdefault.jpg"
    return status, video


def report(**fields):
    print(json.dumps(fields), flush=True)


def onboard(root, fields):
    """Receive the public signer and client identities, never a credential."""
    if set(fields) != {"public", "approved", "nak", "relays"}:
        raise ValueError("Unexpected operator profile")
    for k in ("public", "approved", "nak"):
        if not re.fullmatch(r"[0-9a-f]{64}", fields[k]):
            raise ValueError("Invalid public identity")
    if fields["public"] == fields["approved"] or not isinstance(fields["relays"], list):
        raise ValueError("A separate client is required")
    file = root / "announcer.json"
    if file.exists() and load_json(file) != fields:
        raise ValueError("Review the prior signer profile")
    store_private(file, fields)
    directory = root / "announcer"
    config = directory / ".config/nak"
    bindir = directory / ".local/bin"
    for d in (directory, directory / ".config", config, directory / ".local", bindir):
        d.mkdir(exist_ok=True, mode=0o700)
        private_dir(d)
    for n, field in (("bunker.pub", "public"), ("authorized-client.pub", "approved")):
        store_private(config/n, (fields[field]+"\n").encode("ascii"))
    path = bindir / "nak"
    verified = Path.home() / ".local/bin/nak"
    if hashlib.sha256(verified.read_bytes()).hexdigest() != fields["nak"]:
        raise ValueError("Unexpected signer tool")
    if not path.exists():
        path.symlink_to(verified)
    if path.resolve() != verified.resolve():
        raise ValueError("Signer tool differs")


def signing_relays(profile):
    # Do not intersect HOME's approved NIP-46 routes with the independent
    # public event discovery list. Only plain WSS hostnames can enter the shell.
    relays = profile["relays"]
    if (not isinstance(relays, list) or not 1 <= len(relays) <= 6
            or not all(isinstance(r, str) and re.fullmatch(
                r"wss://(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}/?", r) for r in relays)):
        raise ValueError("Invalid configured signer relays")
    return tuple(dict.fromkeys(r.rstrip("/") for r in relays))


def prepare(root, bundle):
    """Only the known NIP-46 client may authorize the fixed zap.stream origin."""
    profile = load_json(root / "announcer.json")
    directory = private_dir(root / "announcer")
    runtime = Path(os.environ["CREDENTIALS_DIRECTORY"])
    if (not runtime.is_relative_to("/run/credentials") or not (runtime / "nostr-client-key").is_file()
            or os.getuid() == 0):
        raise ValueError("Missing protected client")
    tool = directory / ".local/bin/nak"
    if hashlib.sha256(tool.read_bytes()).hexdigest() != profile["nak"]:
        raise ValueError("Signer tool changed")
    os.environ.clear()
    os.environ.update({"HOME": str(directory), "PATH": str(tool.parent) + ":/usr/bin:/bin",
                       "CREDENTIALS_DIRECTORY": str(runtime), "LANG": "C.UTF-8",
                       "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": "/tmp"})
    zap = load_zap(bundle)
    if zap.API_URL != "https://api-core.zap.stream/api/v1":
        raise ValueError("Unsupported provider")
    # Do not forward an authenticated API request across an HTTP redirect.
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect))
    approved = signing_relays(profile)
    os.environ["STREAM_SIGNER_RELAYS"] = " ".join(urlsplit(url).hostname for url in approved)
    signer = zap.RemoteSigner(directory)
    signer.signing_relays = approved
    if (signer.public_key != profile["public"] or
            read_private(directory/".config/nak/authorized-client.pub").decode().strip() != profile["approved"]):
        raise ValueError("Unexpected public identity")

    def signed(tags):
        method = dict(tags)["method"]
        allowed = {"GET": "/account", "PATCH": "/event"}
        if method not in allowed or dict(tags)["u"] != zap.API_URL + allowed[method]:
            raise ValueError("Unapproved signing target")
        value = signer.sign(tags)
        checked = subprocess.run([tool, "verify"], input=json.dumps(value).encode(),
                                 capture_output=True, timeout=7)
        if checked.returncode:
            raise ValueError("Provider authentication signature invalid")
        return value

    return zap, signer, zap.ZapApi(zap.API_URL, signed)


def account_info(account):
    rows = [e for e in account.get("endpoints", []) if e.get("name") == "RTMP-Basic"]
    if len(rows) != 1:
        raise ValueError("Expected one Basic endpoint")
    endpoint = rows[0]
    parts = urlsplit(endpoint["url"])
    return {"basic": True, "zap_tls": parts.scheme == "rtmps",
            "plaintext": parts.scheme == "rtmp", "provider": (parts.hostname or "").endswith(".zap.stream"),
            "compatible_port": parts.port in (None, 1935, 443, 4433),
            "simple_key": bool(re.fullmatch(r"[A-Za-z0-9_-]{16,256}", endpoint["key"])),
            "secure_option": any(e.get("url", "").startswith("rtmps://") for e in account.get("endpoints", [])),
            "has_credit": account.get("balance") > 0 if isinstance(account.get("balance"), (int, float)) else None}


def run(root, bundle, action):
    with exclusive(root, "watcher" if action == "watch" else "operator"):
        report(step="preparing")
        zap, signer, api = prepare(root, bundle)
        report(step="client_verified")
        if action == "check":
            return
        if action == "watch":
            return watch_trial(root, bundle, zap, signer, api)
        if action in ("account", "deliver"):
            result = api.request("GET", "account")
            info = account_info(result)
            report(step="account_verified", **info)
            if action == "deliver":
                from .handoff import deliver
                from .link import validate_network
                if not (info["provider"] and info["simple_key"] and info["compatible_port"] and
                        info["has_credit"] is True and (info["zap_tls"] or info["plaintext"])):
                    raise ValueError("Unexpected or unavailable route")
                net = validate_network(load_json(root / "network.json"))
                endpoint = next(row for row in result["endpoints"] if row["name"] == "RTMP-Basic")
                deliver(root, net, endpoint)
                report(step="delivery_confirmed")
            return
        raise ValueError("Unknown service request")


def watch_trial(root, bundle, zap, signer, api, *, continuous=False):
    """Detect a real dual stream. Never write persistent provider defaults."""
    from .watcher import synchronizer
    from .link import validate_network
    from .status import Detector, IDLE, LIVE
    net = validate_network(load_json(root / "network.json"))
    detector = Detector(root, net["local"], net["peer"])
    if not continuous and detector.read() != IDLE:
        raise ValueError("Expected idle before confirmation")
    home = Path.home()
    metadata = root / "trial-metadata.json"
    store_private(metadata, {})  # Only image and goal are added to the live event.
    state_file = home / ".local/state/nostr-stream-zap/state.json"
    state_dir = home / ".local/state/lightning-goats-stream"

    def guard():
        if detector.read() != LIVE:
            raise ValueError("No current dual publisher")

    sync = synchronizer(zap, api, bundle / "watch/nostr-stream", state_file, state_dir/"goals", guard)
    if sync.state and not continuous:
        raise ValueError("Resolve the prior broadcast before another test")
    start = int(time.time())
    seen = set()

    def lookup():
        # On shutdown, require the same ID to be explicitly archived.
        expected = sync.state.get("url") if signal == IDLE else None
        value = youtube_lookup(zap, home, expected=expected, thumbnail=True)
        if value[0] == "is_live":
            if not continuous and seen and value[1] not in seen:
                raise ValueError("A second broadcast cannot be announced")
            seen.clear()
            seen.add(value[1])
        return value

    def provider_events():
        valid = []
        for event in zap.read_events(signer):
            if event.get("kind") != 30311 or not (int(time.time()) - 3600 if continuous else start - 30) <= int(event["created_at"]) <= time.time() + 15:
                continue
            if len(json.dumps(event)) > 65536:
                continue
            if subprocess.run([signer.nak, "verify"], input=json.dumps(event).encode(),
                              capture_output=True, timeout=4).returncode:
                continue
            valid.append(event)
        return valid

    request = api.request
    def scoped(method, path, data=None):
        if (method != "PATCH" or path != "event" or not isinstance(data, dict) or
                set(data) != {"id", "goal", "image"} or not re.fullmatch(r"[0-9a-f]{64}", data["goal"])):
            raise ValueError("This test may update only the current provider event")
        guard()
        return request(method, path, data)
    api.request = scoped

    watcher = zap.Watcher(api, sync, metadata, lambda: False, lookup, provider_events, signer.public_key,
                          api.base_url, youtube_by_url=lambda url: youtube_lookup(zap, home, expected=url))
    watcher.defaults = {"goal": ""}
    previous = None
    until = time.monotonic() + 580
    live = False
    last_live = time.monotonic()
    report(step="monitor_ready")
    while continuous or time.monotonic() < until:
        signal = None
        error = None
        try:
            signal = detector.read()
            if signal not in (LIVE, IDLE):
                raise ValueError("No authoritative status")
            if signal == LIVE:
                live = True
                last_live = time.monotonic()
            if signal == LIVE or sync.state:
                watcher.publishing = lambda: signal == LIVE
                watcher.tick()
        except Exception as e:
            watcher.offline_checks = 0
            watcher.pending_checks.clear()
            error = type(e).__name__
        now = {"step": "monitor", "signal": "live" if signal == LIVE else "idle" if signal == IDLE else "unknown",
               "youtube": bool(seen), "goal": bool(sync.state.get("url") and
                (state_dir / "goals" / sync.state["url"][-11:]).is_file()),
               "notes": bool(sync.prepared_url), "synced": bool(sync.state.get("updated_at")),
               "attempts": watcher.offline_checks}
        if error:
            now["category"] = error
        if previous != now:
            report(**now)
        if continuous:
            store_private(root / "monitor.json", dict(now, observed_at=int(time.time())))
        if previous != now:
            previous = now
        if not continuous and live and signal == IDLE and not sync.state:
            if watcher.offline_checks >= 3 or time.monotonic() - last_live > 20:
                report(step="monitor_finished", retired=watcher.offline_checks >= 3, youtube=bool(seen))
                return
        time.sleep(5 if signal != IDLE or not live else 10)
    report(step="monitor_expired", retired=False)
