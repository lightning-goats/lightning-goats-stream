"""Private, numeric-only, bounded LG1 broadcast history. Never store raw messages."""
import json
import struct
import time

from .rtmp import amf
from .security import load_json, store_private

HISTORY = b"LG-STATS/1"
REPORT = amf("lgStats")
FIELDS = ("target_kbps", "encoded_kbps", "sender_kbps", "camera_holds", "held_frames",
          "missed_slots", "discarded_video", "overflows", "retries", "ack_ms", "queue_ms")
WIRE = struct.Struct(">11I")
PROVIDERS = ("youtube", "zap")
COLUMNS = ("minute_utc", *FIELDS, "relay_holds", "resumes", "watchdogs", "slate_seconds",
           *(name + "_" + key for name in PROVIDERS for key in
             ("kbps", "peak_unsent", "retrans", "connections", "failures")))
MAX = 2**31 - 1


def report(data):
    if len(data) != len(REPORT) + WIRE.size or not data.startswith(REPORT):
        raise ValueError("Invalid performance report")
    values = WIRE.unpack_from(data, len(REPORT))
    if max(values) > MAX or max(values[:3]) > 100000:
        raise ValueError("Out of range counters")
    return values


def valid(row):
    return type(row) is list and len(row) == len(COLUMNS) and all(
        type(v) is int and -1 <= v <= MAX for v in row)


def path(root, slot):
    return root / f"performance-v1-{slot:02d}.json"


def rows(root, slot, minute):
    try:
        records = load_json(path(root, slot)).get("rows")
    except FileNotFoundError:
        return []
    if type(records) is not list or len(records) > 30 or not all(map(valid, records)):
        raise ValueError("Malformed performance history")
    return [r for r in records if minute - 1440 < r[0] <= minute and r[0] // 30 % 49 == slot]


def save(target, records):
    store_private(target, json.dumps({"rows": records}, separators=(",", ":")).encode())


def recent(root):
    minute = int(time.time() // 60)
    return sorted(row for slot in range(49) for row in rows(root, slot, minute))


class History:
    """Sample off the media thread. Coalesce one minute per row, 30 rows per file."""
    def __init__(self, root):
        self.root = root
        self.minute = self.previous = self.last_write = None
        self.active = False
        self.reset()

    def reset(self):
        self.peak = [0, 0]
        self.shield = [-1] * len(FIELDS)
        self.slate = 0

    def sample(self, gateway, outputs, now, wall):
        minute = int(wall // 60)
        active = gateway.ready.is_set()
        if minute != self.minute:
            # Sweep after downtime. Otherwise only one bucket crosses the age limit.
            sweep = self.minute is None or minute != self.minute + 1
            self.minute = minute
            self.reset()
            for index in (range(49) if sweep else [(minute // 30 + 1) % 49]):
                target = path(self.root, index)
                if target.exists():
                    kept = rows(self.root, index, minute)
                    if not kept:
                        target.unlink(missing_ok=True)
                    elif len(kept) != len(load_json(target)["rows"]):
                        save(target, kept)
        if not active and not self.active:
            self.previous = None
            return
        finishing = not active
        self.active = active
        c = gateway.continuity
        self.slate += int(c.holding.is_set())
        stamp, values = gateway.performance
        if values and 0 <= now - stamp < 12:
            self.shield[:-2] = values[:-2]
            for i in (-2, -1):
                self.shield[i] = max(self.shield[i], values[i])
        streams = [outputs[name] for name in PROVIDERS]
        for i, stream in enumerate(streams):
            self.peak[i] = max(self.peak[i], stream["unsent_bytes"])
        if not finishing and self.last_write is not None and now - self.last_write < 10:
            return
        row = [minute, *self.shield, c.holds, c.resumes, gateway.watchdogs, self.slate]
        sent = [s["sent_bytes"] for s in streams]
        for i, s in enumerate(streams):
            rate = -1
            if self.previous and now > self.previous[0]:
                rate = int((sent[i] - self.previous[1][i]) * .008 / (now - self.previous[0]))
            row.extend((rate, self.peak[i], s["retrans"], s["connections"], s["failures"]))
        self.previous = (now, sent) if active else None
        self.last_write = now if active else None
        if not valid(row):
            return
        slot = minute // 30 % 49
        prior = [r for r in rows(self.root, slot, minute) if r[0] != minute]
        save(path(self.root, slot), prior + [row])
