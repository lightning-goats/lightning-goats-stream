"""Offline behavioral checks of the generated HOME watcher with disposable identities."""
from datetime import datetime, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from prepare_watcher import REVISION, SOURCE, notes, watcher
from relay.watcher import load_zap

# No relay or bunker address is passed to an actual network tool. Only a local,
# generated identity may sign in this isolated fixture. Signed publications are
# appended to the upstream tests' temporary journal, never sent.
FAKE_NAK = '''#!/usr/bin/python3
import json, os, sys, subprocess, time
args=sys.argv[1:]
if args==["verify"]:
    sys.exit(subprocess.run([os.environ["REAL_NAK"],"verify"],input=sys.stdin.buffer.read(),
                            capture_output=True).returncode)
if "event" not in args or "--github" in args or "--sec" in args:
    sys.exit(4)
args=args[args.index("event")+1:]
if not os.environ.get("NOSTR_SECRET_KEY","").startswith("bunker://"):
    if len(args)!=1 or not args[0].startswith(("relay.","nostr.","nos.","lnb.")):sys.exit(5)
    event=json.load(sys.stdin)
    relay=args[0]
    failed=os.environ.get("TEST_FAIL_RELAYS","").split(",")
    ok="all" not in failed and relay not in failed
    with open(os.environ["TEST_ATTEMPTS"],"a") as f:
        f.write(json.dumps({"id":event["id"],"relay":relay,"accepted":ok})+"\\n")
    if ok:
        with open(os.environ["TEST_EVENTS"],"a") as f:f.write(json.dumps(event)+"\\n")
    sys.exit(0 if ok and str(event["kind"])!=os.environ.get("TEST_LOST_ACK_KIND") else 1)
if os.environ.get("NOSTR_CLIENT_KEY")!=os.environ["TEST_PRIVATE_KEY"]:sys.exit(6)
if os.environ.get("TEST_ROUTE") and not os.environ["NOSTR_SECRET_KEY"].endswith(os.environ["TEST_ROUTE"]):
    sys.exit(8)
if len(args)%2 or any(a not in ("-k","-t","-c") for a in args[::2]):sys.exit(7)
time.sleep(float(os.environ.get("TEST_SIGN_DELAY","0")))
with open(os.environ["TEST_SIGN_CALLS"],"a") as f:f.write("sign\\n")
env={"HOME":os.environ["HOME"],"PATH":"/usr/bin:/bin","NOSTR_SECRET_KEY":os.environ["TEST_PRIVATE_KEY"]}
result=subprocess.run([os.environ["REAL_NAK"],"event",*args],input="",capture_output=True,text=True,env=env)
if result.returncode==0:print(result.stdout.strip())
sys.exit(result.returncode)
'''


def module(name):
    spec = importlib.util.spec_from_file_location(name, SOURCE / "tests" / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check():
    os.umask(0o077)
    tool = shutil.which("nak")
    if not tool:
        raise RuntimeError("Local nak required for disposable test signatures")
    with tempfile.TemporaryDirectory() as folder:
        stage = Path(folder)
        program = stage / "watch"
        program.mkdir()
        (program / "nostr-stream").write_bytes(notes())
        (program / "nostr-stream-zap").write_bytes(watcher())
        shutil.copyfile(Path(__file__).parent / "relay/check_event.py", program / "check_event.py")
        zap = load_zap(stage)
        prep = module("test_prepare")
        prep.NAK = Path(tool)
        api = module("test_zap_api")
        api.module = lambda *_: zap

        class AdaptedBehavior(prep.PrepareTests):
            def deployment(self, d):
                home, events, env, command = super().deployment(d)
                path = home / "bin/nak"
                path.write_text(FAKE_NAK)
                path.chmod(0o700)
                env.pop("NOSTR_SECRET_KEY", None)
                env.pop("NOSTR_CLIENT_KEY", None)
                command[1] = str(program / "nostr-stream")
                return home, events, env, command

            def test_goal_retirement_reuses_its_outbox_after_lost_ack(self):
                with tempfile.TemporaryDirectory() as d:
                    home, events, env, command = self.deployment(d)
                    run = lambda: subprocess.run(command, env=env, capture_output=True, timeout=25).returncode
                    self.assertEqual(run(), 0)
                    command[2] = "delete-goal"
                    env["TEST_LOST_ACK_KIND"] = "5"
                    self.assertNotEqual(run(), 0)
                    env.pop("TEST_LOST_ACK_KIND")
                    self.assertEqual(run(), 0)
                    recorded = [json.loads(line) for line in events.read_text().splitlines()]
                    for kind in (1, 5, 9041):
                        self.assertEqual(len({e["id"] for e in recorded if e["kind"] == kind}), 1)
                    self.assertFalse(any(e["kind"] == 30311 for e in recorded))

            def test_signer_route_independent_of_publication(self):
                with tempfile.TemporaryDirectory() as d:
                    home, events, env, command = self.deployment(d)
                    env["TEST_ROUTE"] = env["STREAM_SIGNER_RELAYS"] = "signer.example"
                    result = subprocess.run(command, env=env, capture_output=True, timeout=25)
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual({json.loads(line)["kind"] for line in events.read_text().splitlines()},
                                     {1, 9041})
                    self.assertNotIn("signer.example", Path(env["TEST_ATTEMPTS"]).read_text())

            def test_legacy_start_is_disabled(self):
                with tempfile.TemporaryDirectory() as d:
                    home, events, env, command = self.deployment(d)
                    command[2] = "start"
                    self.assertEqual(subprocess.run(command, env=env, capture_output=True, timeout=8).returncode, 2)
                    self.assertFalse(events.exists())

        tests = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls)
                                   for cls in (AdaptedBehavior, api.ApiTests))
        details = io.StringIO()
        result = unittest.TextTestRunner(stream=details).run(tests)
        report = {"tests": result.testsRun, "failed": [case._testMethodName for case, _ in result.failures],
                  "errors": [case._testMethodName for case, _ in result.errors], "passed": result.wasSuccessful(),
                  "disposable_only": True}
        report["upstream"] = REVISION
        from station import write_evidence
        write_evidence(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-watcher"), report)
        print(json.dumps(report))
        return int(not result.wasSuccessful())


if __name__ == "__main__":
    sys.exit(check())
