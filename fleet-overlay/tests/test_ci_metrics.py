"""Real pinned Helm/OpenSSL interfaces and offline failures; no live cluster effects."""
from __future__ import annotations

import base64
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_metrics as metrics
sys.path.pop(0)

NAME = "szl-smoke-12345-2"


class RealChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.helm = shutil.which("helm")
        if not cls.helm:
            raise RuntimeError("Pinned Helm 3.19.2 required; no skipped interface proof")
        version = metrics.run(cls.helm, "version", "--template", "{{.Version}}")
        if version != "v3.19.2":
            raise RuntimeError("Pinned Helm 3.19.2 required")
        source = os.environ.get("CI_METRICS_CHART_ARCHIVE")
        data = Path(source).read_bytes() if source else metrics.network.verified_download(metrics.CHART_URL, metrics.CHART_SHA, 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != metrics.CHART_SHA:
            raise RuntimeError("Official chart checksum differs")
        cls.chart = Path(cls.tmp.name) / "metrics.tgz"
        cls.chart.write_bytes(data)
        cls.resources = cls.render()

    @classmethod
    def render(cls, secure=True):
        args = [cls.helm, "template", metrics.RELEASE, str(cls.chart), "--namespace", metrics.NAMESPACE]
        if secure:
            args += ["-f", str(metrics.VALUES)]
        return [item for item in yaml.safe_load_all(metrics.run(*args)) if item]

    def test_official_chart_authenticated_tls_and_exact_image(self):
        cert = metrics.validate_chart(copy.deepcopy(self.resources))
        metrics.verify_certificate(cert)
        self.assertNotIn("ServiceMonitor", [item["kind"] for item in self.resources])

    def test_default_official_chart_is_a_negative_control(self):
        with self.assertRaises(metrics.ownership.OwnershipError):
            metrics.validate_chart(self.render(False))

    def test_openssl_rejects_wrong_host_and_unrelated_ca(self):
        cert = metrics.validate_chart(copy.deepcopy(self.resources))
        other = metrics.validate_chart(self.render())
        with tempfile.TemporaryDirectory() as directory:
            leaf = Path(directory) / "cert.pem"
            ca = Path(directory) / "ca.pem"
            leaf.write_bytes(cert)
            for trust, host in ((cert, "other.metrics-server.svc"), (other, metrics.HOSTNAME)):
                ca.write_bytes(trust)
                with self.subTest(host=host), self.assertRaises(metrics.ownership.OwnershipError):
                    metrics.run("openssl", "verify", "-purpose", "sslserver", "-verify_hostname", host,
                                "-CAfile", str(ca), str(leaf))

    def test_chart_generated_key_matches_public_certificate(self):
        resources = copy.deepcopy(self.resources)
        cert = metrics.validate_chart(resources)
        key = base64.b64decode(metrics.only(resources, "Secret")["data"]["tls.key"], validate=True)
        cert_public = metrics.run("openssl", "x509", "-pubkey", "-noout", input_text=cert.decode())
        key_public = metrics.run("openssl", "pkey", "-pubout", input_text=key.decode())
        self.assertEqual(cert_public, key_public)

    def test_tls_flag_overrides_unpinned_image_and_extra_workload_fail(self):
        for argument in ("--kubelet-insecure-tls", "--kubelet-certificate-authority=/untrusted",
                         "--tls-cert-file=/other", "--authorization-always-allow-paths=/metrics"):
            resources = copy.deepcopy(self.resources)
            metrics.only(resources, "Deployment")["spec"]["template"]["spec"]["containers"][0]["args"].append(argument)
            with self.subTest(argument=argument), self.assertRaises(metrics.ownership.OwnershipError):
                metrics.validate_chart(resources)
        for change in (lambda pod: pod["containers"][0].update(image="untrusted:latest"),
                       lambda pod: pod["containers"].append({"name": "nanny", "image": "other"})):
            resources = copy.deepcopy(self.resources)
            change(metrics.only(resources, "Deployment")["spec"]["template"]["spec"])
            with self.assertRaises(metrics.ownership.OwnershipError):
                metrics.validate_chart(resources)

    def test_chart_scope_ca_and_service_replacements_fail(self):
        for mutate in (lambda values: values.append({"kind": "ServiceMonitor", "metadata": {"name": "extra"}}),
                       lambda values: metrics.only(values, "APIService")["spec"].update(caBundle=""),
                       lambda values: metrics.only(values, "APIService")["spec"]["service"].update(namespace="other"),
                       lambda values: metrics.only(values, "Secret")["metadata"].update(namespace="other")):
            resources = copy.deepcopy(self.resources)
            mutate(resources)
            with self.assertRaises(metrics.ownership.OwnershipError):
                metrics.validate_chart(resources)

    def test_install_collision_stops_before_cluster_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            values = {"metadata": {"labels": {"kubernetes.io/arch": "amd64"}}}
            def command(*args, **kwargs):
                if args[:2] == ("openssl", "version"):
                    return "OpenSSL"
                if "template" in args:
                    return yaml.safe_dump_all(self.resources)
                if "verify" in args:
                    return "OK"
                raise AssertionError("Unexpected command/effect")
            with patch.object(metrics.ownership, "config", return_value=(NAME, folder / "config", folder / "receipt")), \
                 patch.object(metrics.ownership, "guard", return_value={"network_id": "a" * 64}), \
                 patch.object(metrics, "tools", return_value=(Path("helm"), self.chart)), \
                 patch.object(metrics, "run", side_effect=command), \
                 patch.object(metrics, "kubectl", return_value=json.dumps(values)) as kube, \
                 patch.object(metrics.network, "absent", side_effect=metrics.ownership.OwnershipError("Existing metrics API")):
                with self.assertRaisesRegex(metrics.ownership.OwnershipError, "Existing"):
                    metrics.install()
                self.assertEqual(kube.call_count, 1)
                self.assertEqual(kube.call_args.args[:2], ("get", "node"))

    def test_guard_failure_and_existing_directory_prevent_install(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.object(metrics.ownership, "config", return_value=(NAME, folder / "config", folder / "receipt")), \
                 patch.object(metrics.ownership, "guard", side_effect=metrics.ownership.OwnershipError("unowned")), \
                 patch.object(metrics, "run") as run, patch.object(metrics, "kubectl") as kube:
                with self.assertRaises(metrics.ownership.OwnershipError):
                    metrics.install()
                run.assert_not_called()
                kube.assert_not_called()
            (folder / f"{NAME}.metrics").mkdir()
            with patch.object(metrics.ownership, "config", return_value=(NAME, folder / "config", folder / "receipt")), \
                 patch.object(metrics.ownership, "guard", return_value={}), patch.object(metrics, "run"), \
                 patch.object(metrics, "kubectl") as kube:
                with self.assertRaises(FileExistsError):
                    metrics.install()
                kube.assert_not_called()


class MetricsReadbackTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.metric = {"timestamp": self.now.isoformat(), "window": "15.006s"}

    def test_dedicated_ci_policy_preserves_the_pinned_core_contract(self):
        # Core commit/blob identities are recorded in CI_METRICS_PROVENANCE.json.
        resources = list(yaml.safe_load_all(metrics.POLICY.read_text()))
        self.assertEqual(len(resources), 2)
        package = metrics.only(resources, "Package")
        peer = metrics.only(resources, "PeerAuthentication")
        selector = {"app.kubernetes.io/name": "metrics-server"}
        self.assertEqual(package["apiVersion"], "uds.dev/v1alpha1")
        self.assertEqual(package["metadata"], {"name": "metrics-server", "namespace": "metrics-server"})
        self.assertEqual(package["spec"], {"network": {"serviceMesh": {"mode": "ambient"}, "allow": [
            {"direction": "Egress", "selector": selector, "remoteGenerated": "Anywhere", "port": 10250},
            {"direction": "Egress", "selector": selector, "remoteGenerated": "KubeAPI"},
            {"direction": "Ingress", "selector": selector, "remoteGenerated": "Anywhere", "port": 10250},
        ]}})
        self.assertEqual(peer["apiVersion"], "security.istio.io/v1")
        self.assertEqual(peer["metadata"], {"name": "metrics-server-api-exception", "namespace": "metrics-server"})
        self.assertEqual(peer["spec"], {"mtls": {"mode": "STRICT"}, "selector": {"matchLabels": selector},
                                      "portLevelMtls": {"10250": {"mode": "PERMISSIVE"}}})

    def test_metrics_freshness_accepts_bounded_window_rejects_stale_future_and_naive(self):
        metrics.fresh(self.metric, self.now)
        for seconds in (-91, 6):
            value = {**self.metric, "timestamp": (self.now + timedelta(seconds=seconds)).isoformat()}
            with self.assertRaises(metrics.ownership.OwnershipError):
                metrics.fresh(value, self.now)
        for window in ("0s", "91s", "NaNs", "-1s"):
            with self.assertRaises(metrics.ownership.OwnershipError):
                metrics.fresh({**self.metric, "window": window}, self.now)
        with self.assertRaises(metrics.ownership.OwnershipError):
            metrics.fresh({**self.metric, "timestamp": "2026-01-01T00:00:00"}, self.now)

    def test_usage_rejects_nonfinite_negative_missing_and_non_numeric(self):
        for usage in ({"cpu": "0", "memory": "0Ki"}, {"cpu": "312n", "memory": "10Mi"}):
            metrics.usage(usage)
        for value in ("NaN", "Infinity", "-1", None, 0, "1.2.3", ""):
            with self.subTest(value=value), self.assertRaises(metrics.ownership.OwnershipError):
                metrics.usage({"cpu": value, "memory": "0"})

    def gateway(self, mutations=None, final_mutation=None):
        namespace, service = "istio-admin-gateway", "admin-ingressgateway"
        hpa = {"metadata": {"name": service, "uid": "hpa-uid", "generation": 1, "resourceVersion": "9"},
               "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": service},
                        "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 80}}}]},
               "status": {"conditions": [{"type": key, "status": "True"} for key in ("AbleToScale", "ScalingActive")],
                          "currentMetrics": [{"type": "Resource", "resource": {"name": "cpu", "current": {"averageUtilization": 0}}}]}}
        pod = {"metadata": {"name": "gateway-pod"}, "spec": {"containers": [{"name": "istio-proxy"}]},
               "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
        metric = {**self.metric, "metadata": {"name": "gateway-pod", "namespace": namespace},
                  "containers": [{"name": "istio-proxy", "usage": {"cpu": "0", "memory": "32Mi"}}]}
        if mutations:
            mutations(hpa, metric, pod)
        def kube(*args, **kwargs):
            if args[:2] == ("get", "service"):
                return json.dumps({"spec": {"selector": {"app": service}}})
            if args[:2] == ("get", "pods"):
                return json.dumps({"items": [pod]})
            if args[:2] == ("get", "--raw"):
                return json.dumps(metric)
            if args[:3] == ("get", "hpa", "-n"):
                return json.dumps({"items": [hpa]})
            if args[:3] == ("get", "hpa", service):
                final = copy.deepcopy(hpa)
                if final_mutation:
                    final_mutation(final)
                return json.dumps(final)
            raise AssertionError(args)
        with patch.object(metrics, "kubectl", side_effect=kube):
            metrics.verify_gateway(namespace, service, self.now)

    def test_gateway_hpa_accepts_zero_and_optional_observed_generation(self):
        self.gateway()
        self.gateway(lambda hpa, metric, pod: hpa["status"].update(observedGeneration=1))

    def test_gateway_hpa_accepts_absent_generation_without_inventing_it(self):
        self.gateway(lambda hpa, metric, pod: hpa["metadata"].pop("generation"))

    def test_gateway_hpa_rejects_invalid_generation_and_observed_values(self):
        for value in (None, True, "1", -1):
            with self.subTest(generation=value), self.assertRaises(metrics.ownership.OwnershipError):
                self.gateway(lambda hpa, metric, pod: hpa["metadata"].update(generation=value))
        for value in (None, True, "1", -1, 0, 2):
            with self.subTest(observed=value), self.assertRaises(metrics.ownership.OwnershipError):
                self.gateway(lambda hpa, metric, pod: hpa["status"].update(observedGeneration=value))
        def contradictory(hpa, metric, pod):
            hpa["metadata"].pop("generation")
            hpa["status"]["observedGeneration"] = 1
        with self.assertRaises(metrics.ownership.OwnershipError):
            self.gateway(contradictory)

    def test_gateway_hpa_readback_binds_identity_spec_and_optional_presence(self):
        changes = [lambda hpa: hpa["metadata"].update(uid="replacement"),
                   lambda hpa: hpa["metadata"].pop("uid"),
                   lambda hpa: hpa["metadata"].update(resourceVersion="10"),
                   lambda hpa: hpa["metadata"].pop("resourceVersion"),
                   lambda hpa: hpa["metadata"].update(deletionTimestamp="fixture-time"),
                   lambda hpa: hpa["spec"].update(minReplicas=99),
                   lambda hpa: hpa["metadata"].pop("generation"),
                   lambda hpa: hpa["metadata"].update(generation=2)]
        for index, change in enumerate(changes):
            with self.subTest(change=index), self.assertRaises(metrics.ownership.OwnershipError):
                self.gateway(final_mutation=change)
        for value in (0, 1):
            with self.subTest(new_generation=value), self.assertRaises(metrics.ownership.OwnershipError):
                self.gateway(lambda hpa, metric, pod: hpa["metadata"].pop("generation"),
                             lambda hpa: hpa["metadata"].update(generation=value))

    def test_readback_phases_redact_exception_values_and_reject_unknown_labels(self):
        def failing_readback(phase, error):
            with metrics.readback_phase(phase):
                raise error

        for phase in metrics.READBACK_PHASES:
            for error in (KeyError("synthetic-private-body"), ValueError("synthetic-private-body"),
                          OSError("synthetic-private-body")):
                with self.subTest(phase=phase, error=type(error).__name__):
                    with self.assertRaises(metrics.ownership.OwnershipError) as caught:
                        failing_readback(phase, error)
                    self.assertEqual(str(caught.exception), f"Metrics readback phase {phase}: {type(error).__name__}")
        with self.assertRaisesRegex(metrics.ownership.OwnershipError, "Unexpected metrics readback phase"):
            with metrics.readback_phase("synthetic-private-body"):
                pass  # assertRaises itself rejects an accepted unknown phase.

    def test_gateway_hpa_missing_stale_inactive_or_nonnumeric_metrics_fail(self):
        mutations = [
            lambda hpa, metric, pod: hpa["status"].update(observedGeneration=0),
            lambda hpa, metric, pod: hpa["status"]["conditions"][0].update(status="False"),
            lambda hpa, metric, pod: hpa["status"].update(currentMetrics=[]),
            lambda hpa, metric, pod: hpa["status"]["currentMetrics"][0]["resource"].update(current={"unexpected": 1}),
            lambda hpa, metric, pod: hpa["status"]["currentMetrics"][0]["resource"].update(current={"averageUtilization": True}),
            lambda hpa, metric, pod: metric.update(timestamp=(self.now-timedelta(seconds=100)).isoformat()),
            lambda hpa, metric, pod: metric.update(containers=[]),
            lambda hpa, metric, pod: pod["status"]["conditions"][0].update(status="False"),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index), self.assertRaises(metrics.ownership.OwnershipError):
                self.gateway(mutate)

    def test_secret_read_is_uid_only(self):
        with patch.object(metrics, "kubectl", return_value="uid") as kube:
            value = metrics.get({"kind": "Secret", "metadata": {"name": "metrics-server", "namespace": "metrics-server"}})
        self.assertEqual(value, {"metadata": {"uid": "uid"}})
        self.assertIn("jsonpath={.metadata.uid}", kube.call_args.args)

    def test_kubelet_handshake_requires_ca_ip_identity_and_completed_verified_tls(self):
        node = {"status": {"addresses": [{"type": "InternalIP", "address": "10.42.0.2"}],
                           "daemonEndpoints": {"kubeletEndpoint": {"Port": 10250}}}}
        ca = "-----BEGIN CERTIFICATE-----\nfixture public CA\n"
        for code, output, success in ((0, "Protocol version: TLSv1.3\nVerification: OK\n", True),
                                      (0, "", False), (0, "Verification: OK\n", False),
                                      (1, "Protocol version: TLSv1.3\nVerification: OK\n", False),
                                      (0, "Protocol version: TLSv1.3\nVerification error\n", False)):
            with self.subTest(code=code, output=output), \
                 patch.object(metrics, "kubectl", side_effect=[json.dumps(node), json.dumps({"data": {"ca.crt": ca}})]), \
                 patch.object(metrics.subprocess, "run", return_value=SimpleNamespace(returncode=code, stderr=output)) as command:
                if success:
                    metrics.verify_kubelet(NAME)
                else:
                    with self.assertRaises(metrics.ownership.OwnershipError):
                        metrics.verify_kubelet(NAME)
                args = command.call_args.args[0]
                self.assertEqual(args[args.index("-connect")+1], "10.42.0.2:10250")
                self.assertEqual(args[args.index("-verify_ip")+1], "10.42.0.2")
                self.assertIn("-verify_return_error", args)
                self.assertIn("-CAfile", args)

    def test_final_proof_rechecks_samples_after_slow_api_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            metrics_dir = folder / f"{NAME}.metrics"
            metrics_dir.mkdir()
            identities = metrics.INVENTORY | {("Namespace", "", metrics.NAMESPACE),
                ("Package", metrics.NAMESPACE, metrics.RELEASE),
                ("PeerAuthentication", metrics.NAMESPACE, "metrics-server-api-exception")}
            objects = [{"kind": kind, "metadata": {"name": name, "uid": kind + name,
                       **({"namespace": namespace} if namespace else {})}} for kind, namespace, name in identities]
            cert = b"-----BEGIN CERTIFICATE-----\npublic fixture\n"
            (metrics_dir / "installed.json").write_text(json.dumps({"network_id": "network", "resources": objects,
                "chart_sha256": metrics.CHART_SHA, "image": metrics.IMAGE,
                "values_sha256": metrics.ownership.digest(metrics.VALUES.read_bytes()),
                "policy_sha256": metrics.ownership.digest(metrics.POLICY.read_bytes()),
                "ca_sha256": metrics.ownership.digest(cert), "image_preparation": {"fixture": True}}))
            def get(resource):
                return {"metadata": {"uid": resource["kind"] + resource["metadata"]["name"], "generation": 1},
                        "spec": resource.get("spec", {}), "status": {"phase": "Ready", "observedGeneration": 1,
                            "conditions": conditions}}
            api = {"metadata": {"name": metrics.API}, "spec": {"group": "metrics.k8s.io", "version": "v1beta1",
                "service": {"name": metrics.RELEASE, "namespace": metrics.NAMESPACE, "port": 443},
                "caBundle": base64.b64encode(cert).decode()}, "status": {"conditions": [{"type": "Available", "status": "True"}]}}
            node = {**self.metric, "metadata": {"name": f"k3d-{NAME}-server-0"}, "usage": {"cpu": "0", "memory": "0"}}
            valid = [{"type": "Ready", "status": "True"}]
            for elapsed, passes, conditions, gateway_error in ((10, True, valid, None), (91, False, valid, None),
                    (10, False, [], None), (10, False, [{"type": "Ready", "status": "False"}], None),
                    (10, False, valid + [{"type": "Ready", "status": "False"}], None),
                    (10, False, valid, KeyError("synthetic-private-body"))):
                with self.subTest(elapsed=elapsed, conditions=conditions, gateway_error=bool(gateway_error)), \
                     patch.object(metrics.ownership, "config", return_value=(NAME, folder / "config", folder / "receipt")), \
                     patch.object(metrics.ownership, "guard", return_value={"network_id": "network"}), \
                     patch.object(metrics, "get", side_effect=get), \
                     patch.object(metrics, "kubectl", side_effect=[json.dumps(api), "{}", json.dumps(node)]), \
                     patch.object(metrics, "verify_certificate"), patch.object(metrics, "validate_deployment"), \
                     patch.object(metrics, "verify_service"), patch.object(metrics, "verify_kubelet"), \
                     patch.object(metrics.imageprep, "verify", return_value="fixture-runtime-image"), \
                     patch.object(metrics, "verify_gateway", return_value=[self.metric], side_effect=gateway_error), \
                     patch.object(metrics, "utcnow", side_effect=[self.now, self.now+timedelta(seconds=elapsed)]), \
                     patch("builtins.print"):
                    if passes:
                        metrics.verify()
                    else:
                        reason = ("phase admin-gateway: KeyError" if gateway_error else
                                  "stale" if elapsed == 91 else "Metrics Package")
                        with self.assertRaisesRegex(metrics.ownership.OwnershipError, reason) as caught:
                            metrics.verify()
                        self.assertNotIn("synthetic-private-body", str(caught.exception))


class MetricsWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.steps = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())["jobs"]["public-smoke"]["steps"]

    def test_actual_final_gate_rejects_all_non_success_metrics_outcomes(self):
        gate = next(step for step in self.steps if step["name"] == "Require verified in-cluster bootstrap")
        env = {**os.environ, **{key: "success" for key in gate["env"]}}
        for outcome in ("success", "failure", "skipped", "cancelled", ""):
            with self.subTest(outcome=outcome):
                result = subprocess.run(["bash", "-e", "-c", gate["run"]], cwd=ROOT,
                    env={**env, "METRICS_OUTCOME": outcome}, capture_output=True, timeout=5)
                self.assertEqual(result.returncode == 0, outcome == "success")

    def test_metrics_step_fails_before_verify_if_install_fails(self):
        step = next(step for step in self.steps if step.get("id") == "ci-metrics")
        self.assertEqual(step["if"], "steps.uds-core.outcome == 'success'")
        self.assertTrue(step["continue-on-error"])
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            log = folder / "calls"
            script = folder / "python3"
            script.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit 17\n')
            script.chmod(0o700)
            result = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=ROOT,
                env={**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"}, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 17)
            self.assertEqual(log.read_text().splitlines(), ["scripts/ci_metrics.py install"])


if __name__ == "__main__":
    unittest.main()
