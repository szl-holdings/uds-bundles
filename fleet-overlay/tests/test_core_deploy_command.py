"""Exercise the exact workflow/Makefile commands without deploying resources."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class CoreDeployCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        directory = Path(self.tmp.name)
        self.log = directory / "calls"
        fake = directory / "uds"
        fake.write_text(f'#!{sys.executable}\n' + '''import json, os, sys
with open(os.environ["UDS_CALLS"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:4] != ["zarf", "package", "deploy"]:
    sys.exit(91)
if os.environ.get("FAIL_LAYER") and os.environ["FAIL_LAYER"] in sys.argv[4]:
    sys.exit(17)
''')
        fake.chmod(0o755)
        # These command-order tests isolate Core deployment; ownership failures
        # are exercised by test_ci_cluster against the real guard implementation.
        guard = directory / "python3"
        guard.write_text(f'#!{sys.executable}\n' + '''import os, sys
if sys.argv[1:2] == ["scripts/ci_core_artifacts.py"]:
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
sys.exit(0 if sys.argv[1:] in (["scripts/ci_cluster.py", "guard"], ["scripts/ci_network.py", "verify"]) else 1)
''')
        guard.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{directory}:{os.environ['PATH']}",
                    "UDS_CALLS": str(self.log), "UDS_CORE_TAG": "1.5.0-upstream", "FAIL_LAYER": ""}

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def workflow_script(self):
        jobs = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())["jobs"]
        script = next(step["run"] for step in jobs["public-smoke"]["steps"] if step.get("id") == "uds-core")
        return script.replace("${{ env.UDS_CORE_TAG }}", self.env["UDS_CORE_TAG"])

    def test_workflow_deploys_only_pinned_layers_in_dependency_order(self):
        result = subprocess.run(["bash", "-e", "-c", self.workflow_script()], cwd=ROOT,
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        refs = subprocess.check_output([sys.executable, "scripts/ci_core_artifacts.py", "slim", "amd64"], cwd=ROOT, text=True).splitlines()
        self.assertEqual(self.calls(), [["zarf", "package", "deploy", ref,
            "--architecture", "amd64", "--confirm", "--log-level", "warn"] for ref in refs])

    def test_base_failure_stops_before_identity_and_returns_failure(self):
        result = subprocess.run(["bash", "-e", "-c", self.workflow_script()], cwd=ROOT,
            env={**self.env, "FAIL_LAYER": "core-base@"}, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 17)
        self.assertEqual(len(self.calls()), 1)

    def test_makefile_core_target_uses_owned_local_delegation(self):
        result = subprocess.run(["make", "-n", "uds-core-deploy"], cwd=ROOT,
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scripts/local_demo.py", result.stdout)
        self.assertTrue(result.stdout.rstrip().endswith("core"))
        self.assertNotIn("uds zarf", result.stdout)


if __name__ == "__main__":
    unittest.main()
