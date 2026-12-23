"""Before sending or caching, check that a signed event matches this outbox slot."""
import json
from pathlib import Path
import re
import subprocess
import sys


def valid(raw, slot):
    if not re.fullmatch("(?:goal|note|retire)-[a-zA-Z0-9_-]{11}", slot):
        return False
    label, video = slot.split("-", 1)
    key = (Path.home() / ".config/nak/bunker.pub").read_text().strip()
    if not re.fullmatch("[a-f0-9]{64}", key):
        return False
    event = json.loads(raw)
    if event["kind"] != {"goal": 9041, "note": 1, "retire": 5}[label] or event["pubkey"] != key:
        return False
    tags = event["tags"]
    url = "https://youtu.be/" + video
    if label == "goal" and not (["amount", "10000000"] in tags and ["r", url] in tags):
        return False
    if label != "goal":
        goal = (Path.home() / ".local/state/lightning-goats-stream/goals" / video).read_text().strip()
        if not re.fullmatch("[a-f0-9]{64}", goal):
            return False
        if label == "note":
            if url not in event["content"] or not any(t[:2] == ["goal", goal] for t in tags):
                return False
        elif ["e", goal] not in tags or ["k", "9041"] not in tags:
            return False
    verified = subprocess.run(["nak", "verify"], input=raw, capture_output=True, timeout=8)
    return verified.returncode == 0


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(65537)
        ok = len(raw) <= 65536 and valid(raw, sys.argv[1])
    except Exception:
        ok = False
    sys.exit(0 if ok else 1)
