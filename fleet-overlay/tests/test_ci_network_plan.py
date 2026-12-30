"""Exercise network snapshots and the real bounded address-planner subprocess."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_network as network

NAME = "szl-smoke-1234-2"


class NetworkPlanTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {"Id": "owned-network", "IPAM": {"Config": [{"Subnet": "172.18.0.0/16", "Gateway": "172.18.0.1"}]},
            "Containers": {"server": {"Name": f"k3d-{NAME}-server-0", "IPv4Address": "172.18.0.2/16"},
                           "serverlb": {"Name": f"k3d-{NAME}-serverlb", "IPv4Address": "172.18.0.3/16"}}}
        self.node = {"metadata": {"labels": {"kubernetes.io/arch": "amd64"}},
                     "status": {"addresses": [{"type": "InternalIP", "address": "172.18.0.2"}]}}
        self.actual_run = network.run
        self.calls = []

    def external(self, *args, **kwargs):
        self.calls.append(args)
        if args[0] == "docker":
            return json.dumps([self.snapshot])
        if args[0] == sys.executable:
            return self.actual_run(*args, **kwargs)
        raise AssertionError(args)

    def plan(self):
        with patch.object(network.ownership, "guard", return_value={"network_id": "owned-network", "containers": ["server", "serverlb"]}), \
             patch.object(network, "run", side_effect=self.external), \
             patch.object(network, "kubectl", return_value=json.dumps(self.node)):
            return network.network_plan(NAME)

    def test_valid_snapshot_uses_real_planner(self):
        self.assertEqual(self.plan(), {"pool": "172.18.0.200-172.18.0.215", "admin_ip": "172.18.0.200", "tenant_ip": "172.18.0.201"})
        self.assertEqual(len(self.calls), 2)

    def test_snapshots_reject_wrong_network_members_node_architecture_and_overlap(self):
        baseline = copy.deepcopy((self.snapshot, self.node))
        changes = (
            lambda: self.snapshot.update(Id="replacement"),
            lambda: self.snapshot["Containers"].update(extra={"Name": "foreign", "IPv4Address": "172.18.0.4/16"}),
            lambda: self.snapshot["IPAM"]["Config"].append({"Subnet": "172.19.0.0/16", "Gateway": "172.19.0.1"}),
            lambda: self.snapshot["IPAM"]["Config"][0].update(Subnet="8.8.0.0/16"),
            lambda: self.snapshot["IPAM"]["Config"][0].update(Subnet="127.0.0.0/8"),
            lambda: self.snapshot["IPAM"]["Config"][0].update(Subnet="169.254.0.0/16"),
            lambda: self.snapshot["IPAM"]["Config"][0].update(Subnet="172.18.0.0/25"),
            lambda: self.snapshot["Containers"]["serverlb"].update(IPv4Address="172.18.0.200/16"),
            lambda: self.node["metadata"]["labels"].update({"kubernetes.io/arch": "arm64"}),
            lambda: self.node["status"]["addresses"].append({"type": "InternalIP", "address": "172.18.0.3"}),
            lambda: self.node["status"]["addresses"][0].update(address="172.18.0.5"),
        )
        for index, mutate in enumerate(changes):
            with self.subTest(case=index):
                mutate()
                with self.assertRaises((network.ownership.OwnershipError, ValueError)):
                    self.plan()
                self.snapshot, self.node = copy.deepcopy(baseline)


class NetworkWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())
        self.steps = self.workflow["jobs"]["public-smoke"]["steps"]

    def test_runtime_dependency_failures_do_not_export_pythonpath(self):
        setup = next(step for step in self.steps if step["name"] == "Install verified CI Python dependency")
        creation = next(index for index, step in enumerate(self.steps) if step.get("id") == "create-cluster")
        self.assertLess(self.steps.index(setup), creation)
        for existing, failure in ((True, 0), (False, 1), (False, 2), (False, 0)):
            with self.subTest(existing=existing, failure=failure), tempfile.TemporaryDirectory() as directory:
                temp = Path(directory)
                binary = temp / "bin"
                binary.mkdir()
                calls = temp / "calls"
                python = binary / "python3"
                python.write_text("#!/bin/bash\necho called >> \"$CALLS\"\n"
                                  "if [ \"$1\" = -m ]; then exit \"$PIP_FAILURE\"; fi\n"
                                  "exit \"$IMPORT_FAILURE\"\n")
                python.chmod(0o700)
                if existing:
                    (temp / f"{NAME}.python").mkdir()
                environment = temp / "env"
                result = subprocess.run(["bash", "-e", "-c", setup["run"]], cwd=ROOT,
                    env={**os.environ, "PATH": f"{binary}:{os.environ['PATH']}", "RUNNER_TEMP": str(temp),
                         "CLUSTER_NAME": NAME, "GITHUB_ENV": str(environment), "CALLS": str(calls),
                         "PIP_FAILURE": "1" if failure == 1 else "0", "IMPORT_FAILURE": "1" if failure == 2 else "0"},
                    capture_output=True, text=True, timeout=5)
                success = not existing and failure == 0
                self.assertEqual(result.returncode == 0, success)
                self.assertEqual(environment.exists(), success)
                if existing:
                    self.assertFalse(calls.exists())
                elif success:
                    self.assertEqual(environment.read_text(), f"PYTHONPATH={temp}/{NAME}.python\n")

    def test_raw_network_outcome_is_required_even_if_other_stages_report_success(self):
        gate = next(step for step in self.steps if step["name"] == "Require verified in-cluster bootstrap")
        self.assertEqual(gate["env"]["NETWORK_OUTCOME"], "${{ steps.ci-network.outcome }}")
        for outcome in ("failure", "cancelled", "skipped", "", "success"):
            with self.subTest(outcome=outcome):
                result = subprocess.run(["bash", "-e", "-c", gate["run"]], cwd=ROOT,
                    env={**os.environ, "NAMESPACES_OUTCOME": "success", "PACKAGES_OUTCOME": "success", "PEAT_OUTCOME": "success",
                    "METRICS_OUTCOME": "success", "NETWORK_OUTCOME": outcome, **{name: "success" for name in
                        ("CLUSTER_OUTCOME", "STORAGE_OUTCOME", "ZARF_OUTCOME", "CORE_OUTCOME")}},
                    capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode == 0, outcome == "success")

    def test_network_stage_is_in_dependency_chain_and_gateway_verification_is_required(self):
        stages = {step["id"]: step for step in self.steps if "id" in step}
        self.assertEqual(stages["ci-network"]["if"], "steps.create-cluster.outcome == 'success'")
        self.assertEqual(stages["local-storage"]["if"], "steps.ci-network.outcome == 'success'")
        self.assertEqual(stages["zarf-init"]["if"], "steps.local-storage.outcome == 'success'")
        self.assertEqual(stages["uds-core"]["if"], "steps.zarf-init.outcome == 'success'")
        self.assertTrue(stages["uds-core"]["run"].rstrip().endswith("python3 scripts/ci_network.py verify"))


if __name__ == "__main__":
    unittest.main()
