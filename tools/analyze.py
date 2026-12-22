"""Generate redacted G1 decisions, keeping raw media private and short-lived."""
import json

from run_g1 import save


def summarize(out, *, final):
    from measurements import analyze_trial
    from reporting import report
    session = json.loads((out / "session.json").read_text())
    trials = []
    for path in sorted(out.glob("*/run.json")):
        directory = path.parent
        result = directory / "measurements.json"
        if not result.exists():
            print("Independently decoding", directory.name, flush=True)
            metrics = analyze_trial(directory)
            save(result, metrics)
            if metrics.get("analyzed_all") is True:
                for raw in directory.glob("wire-*.flv"):
                    raw.unlink()
        trials.append(json.loads(result.read_text()))
    summary, markdown = report(session, trials, final=final)
    save(out / "report.json", summary)
    (out / "report.md").write_text(markdown)
    return {"decision": summary["decision"], "evidence": str(out.name)}
