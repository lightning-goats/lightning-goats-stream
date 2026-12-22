"""Operator observations while a visible run is still in progress."""
from datetime import datetime, timezone
import json
import time

from device import RunError
from run_g1 import EVIDENCE, save


def record(trial, state, marker):
    # Do not attach a current observation to a finished interval.
    active = []
    for descriptor in EVIDENCE.glob("*/session.json"):
        session = json.loads(descriptor.read_text())
        path = descriptor.parent / trial
        samples = path / "samples.jsonl"
        if not session.get("finished") and not (path / "run.json").exists() and samples.is_file() \
                and time.time() - samples.stat().st_mtime < 8:
            active.append(path)
    if len(active) != 1:
        raise RunError("Select the current visible A, C or D trial")
    path = active[0]
    with (path / "samples.jsonl").open("rb") as f:
        f.seek(max(0, (path / "samples.jsonl").stat().st_size - 65536))
        lines = f.read().splitlines()
    status = json.loads(lines[-1])
    if not status.get("running") or not status.get("swaps"):
        raise RunError("Wait for preview submission to begin")
    filename = path / "observation.json"
    data = {"source": "operator", "observed_at_utc": datetime.now(timezone.utc).isoformat(),
            "visible": state != "absent", "moving_smoothly": state == "smooth",
            "tv_only_strip_visible": {"yes": True, "no": False, "unknown": None}[marker],
            "submitted_at_observation": status["swaps"]}
    if filename.exists():
        previous = json.loads(filename.read_text())
        history = previous.pop("history", [])
        data["history"] = history + [previous]
    save(filename, data)
    return {"trial": trial, "recorded": True}
