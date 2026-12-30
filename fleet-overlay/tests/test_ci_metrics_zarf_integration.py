"""Cross-integration gate checks using actual metrics and image-preparation verifiers."""
import contextlib
from copy import deepcopy
import importlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
metrics = importlib.import_module("ci_metrics")
imageprep = metrics.imageprep


class MetricsImageIntegration(unittest.TestCase):
    def setUp(self):
        self.registry = {"metadata": {"name": "zarf-docker-registry", "namespace": "zarf", "uid": "registry-uid"},
                         "spec": {"type": "NodePort", "ports": [{"port": 5000, "targetPort": 5000,
                                   "nodePort": 31999, "protocol": "TCP"}]}}
        self.namespace = {"metadata": {"name": "metrics-server", "uid": "namespace-uid"}}
        self.marker = {"metadata": {"name": imageprep.PACKAGE, "namespace": imageprep.NAMESPACE,
                       "uid": "marker-uid", "labels": {"szl.dev/ci-metrics-image": "true"}},
                       "data": {"image": imageprep.IMAGE}}
        self.state_uid = "seed-state-uid"
        self.pull = "pull-secret-uid\nkubernetes.io/dockerconfigjson\nzarf\n"
        self.api_calls = []
        self.record = {"namespace_uid": "namespace-uid", "marker_uid": "marker-uid",
            "state_uid": self.state_uid, "pull_secrets": {"private-registry": {
                "uid": "pull-secret-uid", "type": "kubernetes.io/dockerconfigjson", "managed_by": "zarf"},
                "private-git-server": None},
            "registry": {"uid": "registry-uid", "spec": deepcopy(self.registry["spec"]),
                "runtime_image": "127.0.0.1:31999/metrics-server/metrics-server@" + imageprep.IMAGE.split("@")[1]},
            "archive_sha256": "a" * 64, "uds_sha256": imageprep.UDS_SHA,
            "package_source_sha256": metrics.ownership.digest(imageprep.PACKAGE_SOURCE.read_bytes()),
            "marker_source_sha256": metrics.ownership.digest(imageprep.MARKER_SOURCE.read_bytes())}

    def api(self, *args, **kwargs):
        self.api_calls.append(args)
        self.assertFalse(kwargs.get("mutate", False))
        if args[:2] == ("get", "namespace"):
            return json.dumps(self.namespace)
        if args[:2] == ("get", "configmap"):
            return json.dumps(self.marker)
        if args[:2] == ("get", "service"):
            return json.dumps(self.registry)
        if args[:2] == ("get", "secret"):
            projection = args[args.index("-o") + 1]
            self.assertTrue(projection.startswith("jsonpath={.metadata.uid}"))
            self.assertNotIn(".data", projection)
            if args[2] == imageprep.STATE_SECRET:
                return self.state_uid
            if args[2] == "private-registry":
                return self.pull
            if args[2] == "private-git-server":
                return ""
        raise self.failureException("Unexpected image evidence read")

    def reach_metrics_inventory(self, image_record):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            installed = folder / "szl-test.metrics" / "installed.json"
            installed.parent.mkdir()
            value = {"network_id": "network-uid", "chart_sha256": metrics.CHART_SHA,
                     "image": metrics.IMAGE, "values_sha256": metrics.ownership.digest(metrics.VALUES.read_bytes()),
                     "policy_sha256": metrics.ownership.digest(metrics.POLICY.read_bytes()),
                     "resources": [{"kind": "Namespace", "metadata": {"name": "metrics-server", "uid": "namespace-uid"}}]}
            if image_record is not None:
                value["image_preparation"] = image_record
            installed.write_text(json.dumps(value))
            with patch.object(metrics.ownership, "config", return_value=("szl-test", folder / "config", folder / "receipt")), \
                 patch.object(metrics.ownership, "guard", return_value={"network_id": "network-uid"}), \
                 patch.object(imageprep, "kubectl", side_effect=self.api), \
                 patch.object(metrics, "get", side_effect=metrics.ownership.OwnershipError("independent downstream sentinel")) as downstream, \
                 patch.object(metrics, "kubectl") as metrics_api, \
                 patch.object(sys, "argv", ["ci_metrics.py", "verify"]), contextlib.redirect_stdout(output):
                self.assertEqual(metrics.main(), 1)
            metrics_api.assert_not_called()
            return downstream.call_count, output.getvalue()

    def test_complete_image_evidence_reaches_metrics_inventory(self):
        reached, output = self.reach_metrics_inventory(self.record)
        self.assertEqual(reached, 1)
        self.assertIn("independent downstream sentinel", output)
        self.assertTrue(any(args[:2] == ("get", "secret") for args in self.api_calls))

    def test_missing_image_receipt_stops_before_metrics_inventory(self):
        reached, output = self.reach_metrics_inventory(None)
        self.assertEqual(reached, 0)
        self.assertEqual(self.api_calls, [])
        self.assertNotIn("Verified metrics", output)

    def test_seed_state_absence_or_replacement_stops_metrics(self):
        for state_uid in ("", "replacement-state"):
            with self.subTest(state_uid=state_uid):
                self.state_uid = state_uid
                reached, output = self.reach_metrics_inventory(self.record)
                self.assertEqual(reached, 0)
                self.assertNotIn("Verified metrics", output)

    def test_pull_credential_absence_type_or_identity_change_stops_metrics(self):
        for metadata in ("", "replacement\nkubernetes.io/dockerconfigjson\nzarf\n",
                         "pull-secret-uid\nOpaque\nzarf\n",
                         "pull-secret-uid\nkubernetes.io/dockerconfigjson\nother\n"):
            with self.subTest(metadata_shape=len(metadata)):
                self.pull = metadata
                reached, output = self.reach_metrics_inventory(self.record)
                self.assertEqual(reached, 0)
                self.assertNotIn("Verified metrics", output)

    def test_registry_identity_spec_or_runtime_image_change_stops_metrics(self):
        original = deepcopy(self.record)
        for change in (lambda r: r["registry"].update(uid="replacement-registry"),
                       lambda r: r["registry"]["spec"]["ports"][0].update(nodePort=32000),
                       lambda r: r["registry"].update(runtime_image="untrusted.invalid/other@sha256:" + "a" * 64)):
            record = deepcopy(original)
            change(record)
            reached, output = self.reach_metrics_inventory(record)
            self.assertEqual(reached, 0)
            self.assertNotIn("Verified metrics", output)

    def test_namespace_marker_or_source_pin_change_stops_metrics(self):
        original = deepcopy(self.record)
        for field in ("namespace_uid", "marker_uid", "uds_sha256", "package_source_sha256", "marker_source_sha256"):
            with self.subTest(field=field):
                record = deepcopy(original)
                record[field] = "changed"
                reached, output = self.reach_metrics_inventory(record)
                self.assertEqual(reached, 0)
                self.assertNotIn("Verified metrics", output)

    def test_preparation_failures_prevent_policy_and_metrics_helm_install(self):
        for failure in ("build", "second-absence", "second-preflight", "namespace", "prepare"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                folder = Path(directory)
                events = []
                counts = {"absence": 0, "preflight": 0}

                def stop(stage):
                    events.append(stage)
                    if failure == stage:
                        raise metrics.ownership.OwnershipError("synthetic " + stage + " failure")

                def absence(*args):
                    counts["absence"] += 1
                    stop("second-absence" if counts["absence"] == 2 else "first-absence")

                def preflight(*args):
                    counts["preflight"] += 1
                    stop("second-preflight" if counts["preflight"] == 2 else "first-preflight")

                def build(*args):
                    stop("build")
                    return {"synthetic": True}

                def prepare(*args):
                    stop("prepare")
                    return {"synthetic": True}

                def command(*args, **kwargs):
                    if "template" in args:
                        return "[]"
                    if "list" in args:
                        return "[]"
                    if "install" in args:
                        events.append("metrics-helm-install")
                        self.fail("Metrics Helm install reached after failed preparation")
                    return ""

                def api(*args, **kwargs):
                    if args[:2] == ("get", "node"):
                        return json.dumps({"metadata": {"labels": {"kubernetes.io/arch": "amd64"}}})
                    if args[:2] == ("create", "namespace"):
                        stop("namespace")
                        return ""
                    if args[:2] == ("get", "namespace"):
                        return json.dumps({"metadata": {"uid": "namespace-uid"}})
                    if args[:2] == ("create", "-f"):
                        events.append("policy-create")
                        self.fail("Metrics policy creation reached after failed preparation")
                    raise self.failureException("Unexpected metrics API call")

                # This test isolates effect order after an already accepted chart
                # render; separate real-Helm suites qualify chart/TLS contents.
                with patch.object(metrics.ownership, "config", return_value=("szl-test", folder / "config", folder / "receipt")), \
                     patch.object(metrics.ownership, "guard", return_value={"network_id": "network-uid"}), \
                     patch.object(metrics, "run", side_effect=command), patch.object(metrics, "kubectl", side_effect=api), \
                     patch.object(metrics, "tools", return_value=(folder / "helm", folder / "chart")), \
                     patch.object(metrics, "validate_chart", return_value=b"accepted chart CA"), \
                     patch.object(metrics, "verify_certificate"), patch.object(metrics.network, "absent", side_effect=absence), \
                     patch.object(imageprep, "preflight", side_effect=preflight), patch.object(imageprep, "build", side_effect=build), \
                     patch.object(imageprep, "prepare", side_effect=prepare):
                    with self.assertRaises(metrics.ownership.OwnershipError):
                        metrics.install()
                self.assertNotIn("policy-create", events)
                self.assertNotIn("metrics-helm-install", events)
                self.assertFalse((folder / "szl-test.metrics/installed.json").exists())


if __name__ == "__main__":
    unittest.main()
