"""Independent metrics trust fixtures; external cluster interfaces are mocked."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
metrics = importlib.import_module("ci_metrics")


class LiveServiceTrust(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_ci_metrics import RealChartTests
        RealChartTests.setUpClass()
        cls.addClassCleanup(RealChartTests.tmp.cleanup)
        cls.resources = copy.deepcopy(RealChartTests.resources)
        metrics.validate_chart(cls.resources)

    def setUp(self):
        self.service = copy.deepcopy(metrics.only(self.resources, "Service"))
        self.service["metadata"]["uid"] = "service-uid"
        template = copy.deepcopy(metrics.only(self.resources, "Deployment")["spec"]["template"])
        self.pod = {"metadata": {**template["metadata"], "name": "metrics-server-test", "uid": "pod-uid",
                    "namespace": metrics.NAMESPACE}, "spec": template["spec"],
                    "status": {"podIP": "10.42.0.8", "conditions": [{"type": "Ready", "status": "True"}]}}
        self.runtime_image = "127.0.0.1:31999/metrics-server/metrics-server@" + metrics.IMAGE.split("@")[1]
        self.pod["metadata"].setdefault("labels", {})["zarf-agent"] = "patched"
        self.pod["metadata"].setdefault("annotations", {})["zarf.dev/original-image-metrics-server"] = metrics.IMAGE
        self.pod["spec"]["containers"][0]["image"] = self.runtime_image
        self.pod["spec"]["imagePullSecrets"] = [{"name": "private-registry"}]
        self.pod["spec"]["volumes"].append({"name": "kube-api-access-test", "projected": {"defaultMode": 420,
            "sources": [{"serviceAccountToken": {"expirationSeconds": 3607, "path": "token"}},
                        {"configMap": {"name": "kube-root-ca.crt", "items": [{"key": "ca.crt", "path": "ca.crt"}]}},
                        {"downwardAPI": {"items": [{"path": "namespace", "fieldRef": {"apiVersion": "v1", "fieldPath": "metadata.namespace"}}]}}]}})
        self.pod["spec"]["containers"][0]["volumeMounts"].append({"name": "kube-api-access-test", "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount", "readOnly": True})
        # Model the controller interface from the real chart's Service port and
        # named container target; do not invent an incomplete EndpointPort shape.
        service_port, = self.service["spec"]["ports"]
        container_port, = [port for port in self.pod["spec"]["containers"][0]["ports"]
                           if port["name"] == service_port["targetPort"]
                           and port["protocol"] == service_port["protocol"]]
        endpoint_port = {key: service_port[key] for key in ("name", "protocol", "appProtocol")}
        endpoint_port["port"] = container_port["containerPort"]
        self.slices = [{"metadata": {"name": "metrics-server-test", "namespace": metrics.NAMESPACE,
            "ownerReferences": [{"apiVersion": "v1", "kind": "Service", "name": metrics.RELEASE, "uid": "service-uid", "controller": True}]},
            "addressType": "IPv4", "ports": [endpoint_port],
            "endpoints": [{"conditions": {"ready": True}, "addresses": ["10.42.0.8"],
                "targetRef": {"kind": "Pod", "namespace": metrics.NAMESPACE, "name": "metrics-server-test", "uid": "pod-uid"}}]}]

    def read(self, *args, **kwargs):
        self.assertFalse(kwargs.get("mutate"))
        if args[:2] == ("get", "service"):
            return json.dumps(self.service)
        if args[:2] == ("get", "pods"):
            return json.dumps({"items": [self.pod]})
        if args[:2] == ("get", "endpointslices.discovery.k8s.io"):
            return json.dumps({"items": self.slices})
        self.fail(f"Unexpected cluster fixture request: {args}")

    def check(self):
        with patch.object(metrics, "kubectl", side_effect=self.read):
            metrics.verify_service(self.runtime_image)

    def rejected(self):
        with self.assertRaises((metrics.ownership.OwnershipError, KeyError, ValueError, TypeError)):
            self.check()

    def test_live_chart_pod_projection_and_endpoints_are_accepted(self):
        self.assertEqual(self.service["spec"]["ports"][0]["appProtocol"], "https")
        self.assertEqual(self.slices[0]["ports"][0]["appProtocol"], "https")
        self.check()

    def test_missing_or_changed_service_app_protocol_is_rejected(self):
        for value in (None, "", "http", "kubernetes.io/h2c"):
            with self.subTest(appProtocol=value):
                port = self.service["spec"]["ports"][0]
                if value is None:
                    port.pop("appProtocol", None)
                else:
                    port["appProtocol"] = value
                self.rejected()

    def test_missing_or_changed_endpoint_app_protocol_is_rejected(self):
        for value in (None, "", "http", "kubernetes.io/h2c"):
            with self.subTest(appProtocol=value):
                port = self.slices[0]["ports"][0]
                if value is None:
                    port.pop("appProtocol", None)
                else:
                    port["appProtocol"] = value
                self.rejected()

    def test_actual_pod_tls_argument_override_is_rejected(self):
        self.pod["spec"]["containers"][0]["args"].append("--kubelet-certificate-authority=/tmp/untrusted-ca")
        self.rejected()

    def test_actual_pod_executable_override_is_rejected(self):
        self.pod["spec"]["containers"][0]["command"] = ["/bin/sh", "-c", "exit 0"]
        self.rejected()

    def test_secret_projection_cannot_shadow_ca(self):
        self.pod["spec"]["volumes"][-1]["projected"]["sources"].append({"secret": {"name": "other-root", "items": [{"key": "value", "path": "ca.crt"}]}})
        self.rejected()

    def test_downward_projection_cannot_shadow_ca(self):
        self.pod["spec"]["volumes"][-1]["projected"]["sources"][-1]["downwardAPI"]["items"].append({"path": "ca.crt", "fieldRef": {"fieldPath": "metadata.name"}})
        self.rejected()

    def test_nested_mount_cannot_shadow_ca(self):
        self.pod["spec"]["containers"][0]["volumeMounts"].append({"name": "certs", "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt", "subPath": "tls.crt", "readOnly": True})
        self.rejected()

    def test_wrong_configmap_or_mutable_projection_is_rejected(self):
        self.pod["spec"]["volumes"][-1]["projected"]["sources"][1]["configMap"]["name"] = "other-root"
        self.rejected()

    def test_wrong_endpoint_pod_uid_is_rejected(self):
        self.slices[0]["endpoints"][0]["targetRef"]["uid"] = "other-pod"
        self.rejected()

    def test_wrong_endpoint_address_is_rejected(self):
        self.slices[0]["endpoints"][0]["addresses"] = ["10.42.0.9"]
        self.rejected()

    def test_missing_ready_endpoint_is_rejected(self):
        self.slices[0]["endpoints"][0]["conditions"]["ready"] = False
        self.rejected()

    def test_wrong_endpoint_port_is_rejected(self):
        self.slices[0]["ports"][0]["port"] = 10251
        self.rejected()

    def test_extra_endpoint_cannot_qualify_service(self):
        extra = copy.deepcopy(self.slices[0]["endpoints"][0])
        extra["targetRef"]["uid"] = "unselected-pod"
        self.slices[0]["endpoints"].append(extra)
        self.rejected()


class ReceiptFailureInjection(unittest.TestCase):
    def test_initial_guard_prevents_receipt_and_cluster_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "cluster.json"
            with patch.object(metrics.ownership, "config", return_value=("ci-fixture", None, receipt)), \
                 patch.object(metrics.ownership, "guard", side_effect=metrics.ownership.OwnershipError("not owned")), \
                 patch.object(metrics, "kubectl") as kubectl, patch.object(metrics, "get") as get:
                with self.assertRaises(metrics.ownership.OwnershipError):
                    metrics.verify()
                kubectl.assert_not_called(); get.assert_not_called()

    def test_wrong_network_receipt_prevents_installed_object_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "cluster.json"
            target = Path(directory) / "ci-fixture.metrics"
            target.mkdir()
            (target / "installed.json").write_text(json.dumps({"network_id": "wrong-network"}))
            with patch.object(metrics.ownership, "config", return_value=("ci-fixture", None, receipt)), \
                 patch.object(metrics.ownership, "guard", return_value={"network_id": "owned-network"}), \
                 patch.object(metrics, "kubectl") as kubectl, patch.object(metrics, "get") as get:
                with self.assertRaises(metrics.ownership.OwnershipError):
                    metrics.verify()
                kubectl.assert_not_called(); get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
