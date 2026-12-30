"""Exercise storage failures and the workflow's final bootstrap admission."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class BootstrapStorageTests(unittest.TestCase):
    def test_storage_preflight_rejects_unready_or_misconfigured_provisioner(self):
        cases = [
            (0, {"provisioner": "rancher.io/local-path", "metadata": {"annotations": {
                "storageclass.kubernetes.io/is-default-class": "true"}}}, True),
            (1, {}, False),
            (0, {"provisioner": "rancher.io/local-path"}, False),
            (0, {"provisioner": "other", "metadata": {"annotations": {
                "storageclass.kubernetes.io/is-default-class": "true"}}}, False),
            (0, {"provisioner": "rancher.io/local-path", "metadata": {"annotations": {
                "storageclass.kubernetes.io/is-default-class": "false"}}}, False),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            executable = directory / "kubectl"
            executable.write_text('''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CALL_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if "rollout" in sys.argv:
    sys.exit(int(os.environ["ROLLOUT_STATUS"]))
print(os.environ["STORAGE_JSON"])
''')
            executable.chmod(0o755)
            log = directory / "calls"
            for rollout, storage, success in cases:
                with self.subTest(rollout=rollout, storage=storage):
                    log.write_text("")
                    result = subprocess.run(["bash", str(ROOT / "scripts/check-local-storage.sh")],
                        env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}",
                             "CALL_LOG": str(log), "ROLLOUT_STATUS": str(rollout),
                             "STORAGE_JSON": json.dumps(storage)}, capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode == 0, success)
                    calls = [json.loads(line) for line in log.read_text().splitlines()]
                    self.assertEqual(len(calls), 2 if rollout == 0 else 1)
                    self.assertTrue(all("--request-timeout=15s" in call for call in calls))
                    self.assertIn("--timeout=120s", calls[0])

    def test_both_cluster_paths_keep_storage_and_require_readiness(self):
        workflow = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())
        steps = workflow["jobs"]["public-smoke"]["steps"]
        by_id = {step["id"]: step for step in steps if "id" in step}
        self.assertNotIn("--disable=local-storage", by_id["create-cluster"]["run"])
        self.assertEqual(by_id["local-storage"]["run"].splitlines(), [
            "python3 scripts/ci_cluster.py guard", "bash scripts/check-local-storage.sh"])
        self.assertEqual(by_id["zarf-init"]["if"], "steps.local-storage.outcome == 'success'")
        makefile = (ROOT / "Makefile").read_text()
        self.assertNotIn("--disable=local-storage", makefile)
        init = makefile.split("uds-init:", 1)[1].split("\nuds-core-deploy:", 1)[0]
        self.assertIn("$(DEMO) init", init)
        # Real local stage ordering/failure propagation is exercised by test_local_demo.
        source = (ROOT / "scripts/local_demo.py").read_text()
        self.assertLess(source.index('execute(["bash", "scripts/check-local-storage.sh"]'),
                        source.index('execute(["uds", "zarf", "tools", "download-init"'))

    def test_actual_workflow_gate_rejects_tolerated_bootstrap_failure(self):
        workflow = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())
        steps = workflow["jobs"]["public-smoke"]["steps"]
        gate = next(step for step in steps if step["name"] == "Require verified in-cluster bootstrap")
        self.assertEqual(gate["if"], "always()")
        self.assertFalse(gate.get("continue-on-error", False))
        self.assertEqual(gate["env"], {
            "NAMESPACES_OUTCOME": "${{ steps.ci-namespaces.outcome }}",
            "PACKAGES_OUTCOME": "${{ steps.fleet-packages.outcome }}",
            "PEAT_OUTCOME": "${{ steps.peat-structural.outcome }}",
            "METRICS_OUTCOME": "${{ steps.ci-metrics.outcome }}",
            "NETWORK_OUTCOME": "${{ steps.ci-network.outcome }}",
            "CLUSTER_OUTCOME": "${{ steps.create-cluster.outcome }}",
            "STORAGE_OUTCOME": "${{ steps.local-storage.outcome }}",
            "ZARF_OUTCOME": "${{ steps.zarf-init.outcome }}",
            "CORE_OUTCOME": "${{ steps.uds-core.outcome }}",
        })
        names = [step["name"] for step in steps]
        self.assertGreater(names.index(gate["name"]), names.index("Exercise receipt generator without changing committed artifacts"))
        self.assertLess(names.index(gate["name"]), names.index("Tear down cluster"))
        for outcomes, passes in [(("success",) * 4, True),
                                 (("success", "success", "failure", "skipped"), False),
                                 (("failure", "skipped", "skipped", "skipped"), False),
                                 (("success", "failure", "skipped", "skipped"), False)]:
            with self.subTest(outcomes=outcomes):
                result = subprocess.run(["bash", "-e", "-c", gate["run"]], cwd=ROOT,
                    env={**os.environ, "NAMESPACES_OUTCOME": "success", "PACKAGES_OUTCOME": "success", "PEAT_OUTCOME": "success",
                         "NETWORK_OUTCOME": "success", "METRICS_OUTCOME": "success",
                         **dict(zip(("CLUSTER_OUTCOME", "STORAGE_OUTCOME", "ZARF_OUTCOME", "CORE_OUTCOME"), outcomes))},
                    capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode == 0, passes)


if __name__ == "__main__":
    unittest.main()
