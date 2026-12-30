"""Run the actual workflow shell and GNU timeout against isolated synthetic helpers."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class MetricsWorkflowTimeouts(unittest.TestCase):
    def workflow(self):
        jobs = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())["jobs"]
        job = jobs["public-smoke"]
        step = next(step for step in job["steps"] if step.get("id") == "ci-metrics")
        return job, step

    def exercise(self, scenario):
        _, step = self.workflow()
        script = step["run"]
        self.assertEqual(script.count("--kill-after=5s"), 2)
        self.assertEqual(script.count("900s"), 1)
        self.assertEqual(script.count("90s"), 1)
        # Only timeout durations are shortened in the extracted workflow script.
        # The sleep helper records its unchanged 10-second argument without waiting.
        script = script.replace("--kill-after=5s", "--kill-after=0.2s")
        script = script.replace("900s", "1s").replace("90s", "1s")
        self.assertIsNotNone(shutil.which("timeout"))
        with tempfile.TemporaryDirectory(prefix="metrics-timeout-control-") as directory:
            folder = Path(directory)
            events = folder / "events.jsonl"
            helper = folder / "python3"
            helper.write_text("#!" + sys.executable + "\n" + '''
import json, os, pathlib, signal, sys, time
assert sys.argv[1] == "scripts/ci_metrics.py"
mode = sys.argv[2]
assert mode in ("install", "verify")
path = pathlib.Path(os.environ["EVENTS_FILE"])
prior = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
attempt = 1 + sum(item.get("kind") == mode for item in prior)
with path.open("a") as handle:
    handle.write(json.dumps({"kind": mode, "attempt": attempt}) + "\\n")
scenario = os.environ["CONTROL_SCENARIO"]
if scenario == mode + "-error":
    sys.exit(17)
if scenario == mode + "-ignore-term":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(3)
if scenario == mode + "-timeout":
    time.sleep(3)
if scenario == "eventual-success" and mode == "verify":
    if attempt == 1:
        time.sleep(3)
    if attempt == 2:
        sys.exit(17)
sys.exit(0)
''')
            sleep = folder / "sleep"
            sleep.write_text("#!" + sys.executable + "\n" + '''
import json, os, pathlib, sys
assert sys.argv[1:] == ["10"]
with pathlib.Path(os.environ["EVENTS_FILE"]).open("a") as handle:
    handle.write(json.dumps({"kind": "sleep", "seconds": 10}) + "\\n")
''')
            helper.chmod(0o700)
            sleep.chmod(0o700)
            env = dict(os.environ, PATH=str(folder) + os.pathsep + os.environ["PATH"],
                       EVENTS_FILE=str(events), CONTROL_SCENARIO=scenario)
            self.assertEqual(shutil.which("python3", path=env["PATH"]), str(helper))
            self.assertEqual(shutil.which("timeout", path=env["PATH"]), shutil.which("timeout"))
            result = subprocess.run(["/bin/bash", "-e", "-o", "pipefail", "-c", script],
                                    cwd=ROOT, env=env, capture_output=True, text=True, timeout=12)
            data = [json.loads(line) for line in events.read_text().splitlines()]
        counts = {kind: sum(item["kind"] == kind for item in data)
                  for kind in ("install", "verify", "sleep")}
        self.assertEqual(counts["install"], 1, "Installer must never be retried")
        return result.returncode, counts

    def test_declared_bounds_and_raw_failure_gates(self):
        job, step = self.workflow()
        self.assertEqual(job["timeout-minutes"], 75)
        self.assertEqual(step["timeout-minutes"], 25)
        self.assertIn("seq 1 4", step["run"])
        self.assertIn('test "${attempt}" -lt 4', step["run"])
        self.assertTrue(step["continue-on-error"])
        final = next(value for value in job["steps"] if value["name"] == "Require verified in-cluster bootstrap")
        self.assertEqual(final["env"]["METRICS_OUTCOME"], "${{ steps.ci-metrics.outcome }}")
        self.assertIn('test "${METRICS_OUTCOME}" = success', final["run"])

    def test_install_error_timeout_or_ignored_term_prevents_verification(self):
        for scenario in ("install-error", "install-timeout", "install-ignore-term"):
            with self.subTest(scenario=scenario):
                code, counts = self.exercise(scenario)
                self.assertNotEqual(code, 0)
                self.assertEqual(counts, {"install": 1, "verify": 0, "sleep": 0})

    def test_verification_error_timeout_or_ignored_term_exhaustion_fails(self):
        for scenario in ("verify-error", "verify-timeout", "verify-ignore-term"):
            with self.subTest(scenario=scenario):
                code, counts = self.exercise(scenario)
                self.assertNotEqual(code, 0)
                self.assertEqual(counts, {"install": 1, "verify": 4, "sleep": 3})

    def test_eventual_success_after_timeout_and_error_stops_retrying(self):
        code, counts = self.exercise("eventual-success")
        self.assertEqual(code, 0)
        self.assertEqual(counts, {"install": 1, "verify": 3, "sleep": 2})

    def test_first_verify_success_has_no_retry_or_sleep(self):
        code, counts = self.exercise("first-success")
        self.assertEqual(code, 0)
        self.assertEqual(counts, {"install": 1, "verify": 1, "sleep": 0})


if __name__ == "__main__":
    unittest.main()
