"""Independent topology contracts and failure injection; no live cluster calls."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    SPEC = importlib.util.spec_from_file_location("ci_network_independent", ROOT / "scripts/ci_network.py")
    network = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(network)
finally:
    sys.path.pop(0)

PLAN = {"pool": "10.2.3.200-10.2.3.215", "admin_ip": "10.2.3.200", "tenant_ip": "10.2.3.201"}
NAME = "szl-smoke-12345-2"


def chart_fixture():
    return [
        {"apiVersion": "apps/v1", "kind": kind,
         "metadata": {"name": f"szl-ci-metallb-{role}", "namespace": "kube-system"},
         "spec": {"template": {"spec": {"containers": [{
             "name": role, "image": f"quay.io/metallb/{role}:v0.15.3@{digest}"}]}}}}
        for kind, role, digest in (("Deployment", "controller", network.CONTROLLER_DIGEST),
                                   ("DaemonSet", "speaker", network.SPEAKER_DIGEST))
    ]


class ManifestContracts(unittest.TestCase):
    def setUp(self):
        self.resources = network.render_network(PLAN, NAME)

    def test_exact_scoped_pool_allocations_and_advertisement(self):
        pools = [item for item in self.resources if item["kind"] == "IPAddressPool"]
        self.assertEqual(len(pools), 2)
        for kind, namespace, service in (("admin", "istio-admin-gateway", "admin-ingressgateway"),
                                          ("tenant", "istio-tenant-gateway", "tenant-ingressgateway")):
            pool = next(item for item in pools if item["metadata"]["name"] == "szl-ci-" + kind)
            self.assertEqual(pool["metadata"]["namespace"], "kube-system")
            self.assertEqual(pool["spec"]["addresses"], [PLAN[kind + "_ip"] + "/32"])
            self.assertIs(pool["spec"]["autoAssign"], True)
            self.assertEqual(pool["spec"]["serviceAllocation"], {
                "namespaces": [namespace],
                "serviceSelectors": [{"matchLabels": {"app.kubernetes.io/name": service}}],
            })
        advertisement = next(item for item in self.resources if item["kind"] == "L2Advertisement")
        self.assertEqual(set(advertisement["spec"]["ipAddressPools"]), {"szl-ci-admin", "szl-ci-tenant"})
        self.assertEqual(advertisement["spec"]["nodeSelectors"], [{"matchLabels": {"kubernetes.io/hostname": f"k3d-{NAME}-server-0"}}])

    def test_render_never_precreates_gateway_services_or_unrelated_components(self):
        self.assertEqual(sorted(item["kind"] for item in self.resources),
                         ["ConfigMap", "ConfigMap", "DaemonSet", "IPAddressPool", "IPAddressPool", "L2Advertisement"])
        self.assertEqual(self.resources, network.render_network(copy.deepcopy(PLAN), NAME))
        for item in self.resources:
            self.assertEqual(item["metadata"]["namespace"], "kube-system")
            self.assertEqual(item["metadata"]["labels"]["szl.dev/ci-cluster"], NAME)
        with self.assertRaises(network.ownership.OwnershipError):
            network.render_network({**PLAN, "tenant_ip": PLAN["admin_ip"]}, NAME)

    def test_proxy_host_ports_config_and_digest_match(self):
        daemonset = next(item for item in self.resources if item["kind"] == "DaemonSet")
        spec = daemonset["spec"]["template"]["spec"]
        self.assertNotIn("hostNetwork", spec)
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(spec["nodeSelector"], {"kubernetes.io/hostname": f"k3d-{NAME}-server-0"})
        container, = spec["containers"]
        self.assertEqual(container["image"], "quay.io/nginx/nginx-unprivileged@sha256:55465f646e63d7fb34be8cc17fdedbc89864f0f824d0d1906cdc5d81de093e12")
        self.assertEqual({(port["hostPort"], port["containerPort"]) for port in container["ports"]}, {(80, 8080), (443, 8443)})
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertEqual(container["securityContext"]["capabilities"]["drop"], ["ALL"])
        self.assertTrue(any(mount["mountPath"] == "/tmp" for mount in container["volumeMounts"]))
        config = next(item["data"]["nginx.conf"] for item in self.resources if item["metadata"]["name"] == "szl-ci-nginx" and item["kind"] == "ConfigMap")
        for fragment in ("listen 8080", "listen 8443", "ssl_preread on", "admin.uds.dev 10.2.3.200:443", "*.admin.uds.dev 10.2.3.200:443", "uds.dev 10.2.3.201:443", "*.uds.dev 10.2.3.201:443", "default 127.0.0.1:9"):
            self.assertIn(fragment, config)

    def test_cluster_dns_only_owns_its_override_key(self):
        config = next(item for item in self.resources if item["metadata"]["name"] == "coredns-custom")
        self.assertEqual(set(config["data"]), {"szl-ci.override"})
        text = config["data"]["szl-ci.override"]
        self.assertLess(text.index("admin-ingressgateway.istio-admin-gateway.svc.cluster.local"),
                        text.index("tenant-ingressgateway.istio-tenant-gateway.svc.cluster.local"))

    def test_declared_dns_routes_cover_bare_wildcard_and_reject_unrelated_suffixes(self):
        # CoreDNS regex matching receives normalized, dot-terminated DNS names.
        # This tests declared routing, not execution of the CoreDNS plugin parser.
        config = next(item for item in self.resources if item["metadata"]["name"] == "coredns-custom")
        text = config["data"]["szl-ci.override"]
        rules = re.findall(r"^\s*name regex (\S+) (\S+)", text, flags=re.MULTILINE)
        self.assertEqual(len(rules), 2)
        admin = "admin-ingressgateway.istio-admin-gateway.svc.cluster.local."
        tenant = "tenant-ingressgateway.istio-tenant-gateway.svc.cluster.local."
        cases = {
            "admin.uds.dev": admin, "admin.uds.dev.": admin,
            "ci-probe.admin.uds.dev": admin, "a.b.admin.uds.dev.": admin,
            "uds.dev": tenant, "uds.dev.": tenant,
            "ci-probe.uds.dev": tenant, "a.b.uds.dev.": tenant,
            "admin.uds.dev.evil.invalid": None, "uds.dev.evil.invalid.": None,
            "ci-probe.uds.dev.evil.invalid": None,
            "notuds.dev": None, "adminuds.dev": None, "other.invalid": None,
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                normalized = query.lower().rstrip(".") + "."
                result = next((target for pattern, target in rules if re.search(pattern, normalized)), None)
                self.assertEqual(result, expected)
        self.assertEqual(text.count("answer auto"), 2)

    def test_chart_inventory_rejects_wrong_scope_extra_or_mutable_images(self):
        network.validate_chart(chart_fixture())
        variants = []
        bad = chart_fixture(); bad[0]["metadata"]["namespace"] = "production"; variants.append(bad)
        bad = chart_fixture(); bad.append(copy.deepcopy(bad[0])); variants.append(bad)
        bad = chart_fixture(); bad[1]["spec"]["template"]["spec"]["containers"][0]["image"] = "quay.io/metallb/speaker:latest"; variants.append(bad)
        bad = chart_fixture(); bad[1]["spec"]["template"]["spec"]["initContainers"] = [{"name": "extra", "image": "quay.io/frrouting/frr:latest"}]; variants.append(bad)
        bad = chart_fixture(); bad.append({"kind": "Namespace", "metadata": {"name": "unexpected"}}); variants.append(bad)
        for index, resources in enumerate(variants):
            with self.subTest(index=index), self.assertRaises(network.ownership.OwnershipError):
                network.validate_chart(resources)
        options = network.helm_options()
        self.assertIn("speaker.frr.enabled=false", options)
        self.assertIn("frrk8s.enabled=false", options)

    def test_download_checksum_and_size_fail_closed(self):
        data = b"offline synthetic artifact"
        digest = hashlib.sha256(data).hexdigest()
        for body, expected, limit, valid in ((data, digest, len(data), True), (data, "0" * 64, len(data), False), (data, digest, len(data) - 1, False)):
            with self.subTest(valid=valid, limit=limit), patch.object(network.urllib.request, "urlopen", return_value=io.BytesIO(body)) as fetch:
                if valid:
                    self.assertEqual(network.verified_download("https://example.invalid/fixture", expected, limit), data)
                else:
                    with self.assertRaises(network.ownership.OwnershipError):
                        network.verified_download("https://example.invalid/fixture", expected, limit)
                fetch.assert_called_once_with("https://example.invalid/fixture", timeout=30)


class NetworkSnapshotContracts(unittest.TestCase):
    def setUp(self):
        self.ids = ["b" * 64, "c" * 64]
        self.recorded = {"network_id": "a" * 64, "containers": self.ids}
        self.snapshot = {"Id": "a" * 64,
            "IPAM": {"Config": [{"Subnet": "10.2.0.0/16", "Gateway": "10.2.0.1"}]},
            "Containers": {
                self.ids[0]: {"Name": f"k3d-{NAME}-server-0", "IPv4Address": "10.2.3.2/16"},
                self.ids[1]: {"Name": f"k3d-{NAME}-serverlb", "IPv4Address": "10.2.3.3/16"},
            }}
        self.node = {"metadata": {"labels": {"kubernetes.io/arch": "amd64"}},
                     "status": {"addresses": [{"type": "InternalIP", "address": "10.2.3.2"}]}}
        self.events = []
        self.real_run = network.run
        self.addCleanup(patch.stopall)
        self.guard = patch.object(network.ownership, "guard", side_effect=self.guard_call).start()
        patch.object(network, "run", side_effect=self.fake_read).start()

    def guard_call(self):
        self.events.append("guard")
        return self.recorded

    def fake_read(self, *args, **kwargs):
        self.events.append(args)
        if args == ("docker", "network", "inspect", f"k3d-{NAME}"):
            return json.dumps([self.snapshot])
        if args[0] == "kubectl":
            self.assertEqual(args[2:], ("get", "node", f"k3d-{NAME}-server-0", "-o", "json"))
            return json.dumps(self.node)
        self.assertEqual(args, (sys.executable, str(ROOT / "scripts/plan_lb_pool.py")))
        # Execute only the already reviewed pure stdin/stdout planner, not Docker
        # or kubectl. This verifies the actual snapshot-to-planner interface.
        return self.real_run(*args, **kwargs)

    def test_owned_snapshot_includes_node_container_and_selects_its_24(self):
        self.assertEqual(network.network_plan(NAME), PLAN)
        self.assertEqual(self.events[0], "guard")
        self.guard.assert_called_once_with()

    def test_guard_failure_prevents_even_snapshot_reads(self):
        self.guard.side_effect = network.ownership.OwnershipError("unowned")
        with self.assertRaises(network.ownership.OwnershipError):
            network.network_plan(NAME)
        self.assertEqual(self.events, [])

    def test_changed_network_member_node_or_architecture_refuses_plan(self):
        original_snapshot, original_node = copy.deepcopy((self.snapshot, self.node))
        changes = (
            lambda: self.snapshot.update(Id="d" * 64),
            lambda: self.snapshot["Containers"].update({"e" * 64: {"Name": "other", "IPv4Address": "10.2.3.4/16"}}),
            lambda: self.snapshot["Containers"][self.ids[0]].update(IPv4Address="10.2.3.4/16"),
            lambda: self.node["metadata"]["labels"].update({"kubernetes.io/arch": "arm64"}),
            lambda: self.node["status"]["addresses"].append({"type": "InternalIP", "address": "10.2.3.4"}),
            lambda: self.snapshot["IPAM"]["Config"].append({"Subnet": "2001:db8::/64", "Gateway": "2001:db8::1"}),
        )
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                change()
                with self.assertRaises(network.ownership.OwnershipError):
                    network.network_plan(NAME)
                self.snapshot, self.node = copy.deepcopy((original_snapshot, original_node))

    def test_public_subnet_and_proposed_pool_conflict_fail_closed(self):
        self.snapshot["IPAM"]["Config"][0]["Subnet"] = "203.0.113.0/24"
        with self.assertRaises(network.ownership.OwnershipError):
            network.network_plan(NAME)
        self.snapshot["IPAM"]["Config"][0]["Subnet"] = "10.2.0.0/16"
        self.snapshot["Containers"][self.ids[1]]["IPv4Address"] = "10.2.3.200/16"
        with self.assertRaises(network.ownership.OwnershipError):
            network.network_plan(NAME)


class InstallFailureInjection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.receipt = self.directory / "ownership.json"
        self.events = []
        self.inject_failure = None
        self.existing = False
        self.chart = chart_fixture()
        self.created = {}
        self.guard_count = 0
        self.plan_calls = 0
        self.recorded = {"network_id": "a" * 64}
        self.addCleanup(patch.stopall)
        patch.object(network.ownership, "config", return_value=(NAME, self.directory / "config", self.receipt)).start()
        patch.object(network.ownership, "guard", side_effect=self.guard).start()
        patch.object(network, "network_plan", side_effect=self.plan).start()
        patch.object(network, "tools", side_effect=self.tools).start()
        patch.object(network, "run", side_effect=self.fake_run).start()

    def guard(self):
        self.guard_count += 1
        self.events.append(("guard",))
        if self.inject_failure == "first_guard" or (self.inject_failure == "create_guard" and self.guard_count == 3):
            raise network.ownership.OwnershipError("injected guard refusal")
        return self.recorded

    def plan(self, name):
        self.plan_calls += 1
        return {**PLAN, "admin_ip": "10.2.3.202"} if self.inject_failure == "replan" and self.plan_calls > 1 else dict(PLAN)

    def tools(self, directory):
        if self.inject_failure == "download":
            raise network.ownership.OwnershipError("injected artifact failure")
        return directory / "helm", directory / "chart.tgz"

    def fake_run(self, *args, **kwargs):
        self.events.append(("run", args))
        if Path(args[0]).name == "helm":
            if args[1] == "template":
                return yaml.safe_dump_all(self.chart)
            self.assertEqual(args[1], "install")
            if self.inject_failure == "helm":
                raise network.ownership.OwnershipError("injected chart failure")
            return "installed"
        self.assertEqual(args[0], "kubectl")
        self.assertRegex(args[1], r"^--request-timeout=[1-9][0-9]*s$")
        self.assertLessEqual(int(args[1].split("=")[1][:-1]), kwargs.get("timeout", 30))
        parts = args[2:]
        if "--ignore-not-found" in parts:
            return "pre-existing" if self.existing else ""
        if parts[:3] == ("get", "deployment", "coredns"):
            return json.dumps({"metadata": {"labels": {"k8s-app": "kube-dns"}, "uid": "dns-uid"}})
        if parts[:2] == ("create", "-f"):
            if self.inject_failure == "create":
                raise network.ownership.OwnershipError("injected resource creation failure")
            for resource in yaml.safe_load_all(Path(parts[2]).read_text()):
                resource["metadata"]["uid"] = "uid-" + resource["kind"] + "-" + resource["metadata"]["name"]
                self.created[(resource["kind"], resource["metadata"]["name"])] = resource
            return "created"
        if parts[:2] == ("rollout", "status"):
            if self.inject_failure == "proxy" and parts[2] == "daemonset/szl-ci-nginx":
                raise network.ownership.OwnershipError("injected proxy readiness failure")
            return "ready"
        if parts[:2] == ("rollout", "restart"):
            if self.inject_failure == "dns_restart":
                raise network.ownership.OwnershipError("injected DNS restart failure")
            return "restarted"
        if parts[0] == "get":
            return json.dumps(self.created[(parts[1], parts[2])])
        raise AssertionError("Unexpected command: " + repr(args))

    def mutation_calls(self):
        return [event[1] for event in self.events if event[0] == "run" and
                ((Path(event[1][0]).name == "helm" and event[1][1] == "install") or
                 (event[1][0] == "kubectl" and event[1][2] in {"create", "apply", "patch", "delete"}) or
                 (event[1][0] == "kubectl" and event[1][2:4] == ("rollout", "restart")))]

    def assert_stopped(self):
        with self.assertRaises(network.ownership.OwnershipError):
            network.install()
        self.assertFalse((self.directory / f"{NAME}.network" / "installed.json").exists())

    def test_initial_guard_prevents_downloads_and_effects(self):
        self.inject_failure = "first_guard"
        self.assert_stopped()
        self.assertFalse((self.directory / f"{NAME}.network").exists())
        self.assertEqual(self.mutation_calls(), [])

    def test_download_failure_prevents_cluster_effects(self):
        self.inject_failure = "download"
        self.assert_stopped()
        self.assertEqual(self.mutation_calls(), [])

    def test_bad_rendered_inventory_prevents_cluster_effects(self):
        self.chart[0]["metadata"]["namespace"] = "shared"
        self.assert_stopped()
        self.assertEqual(self.mutation_calls(), [])

    def test_existing_objects_are_not_adopted_or_overwritten(self):
        self.existing = True
        self.assert_stopped()
        self.assertEqual(self.mutation_calls(), [])

    def test_chart_failure_prevents_proxy_pool_and_dns_creation(self):
        self.inject_failure = "helm"
        self.assert_stopped()
        self.assertEqual(len(self.mutation_calls()), 1)
        self.assertEqual(self.mutation_calls()[0][1], "install")

    def test_replanning_conflict_prevents_pool_and_dns_creation(self):
        self.inject_failure = "replan"
        self.assert_stopped()
        self.assertEqual(len(self.mutation_calls()), 1)

    def test_creation_guard_failure_prevents_kubernetes_write(self):
        self.inject_failure = "create_guard"
        self.assert_stopped()
        self.assertEqual(len(self.mutation_calls()), 1)

    def test_resource_creation_failure_stops_before_proxy_wait_or_dns_restart(self):
        self.inject_failure = "create"
        self.assert_stopped()
        self.assertEqual(len(self.mutation_calls()), 2)
        self.assertFalse(any(event[0] == "run" and "rollout" in event[1] for event in self.events))

    def test_proxy_readiness_failure_stops_before_dns_restart(self):
        self.inject_failure = "proxy"
        self.assert_stopped()
        self.assertEqual(len(self.mutation_calls()), 2)

    def test_dns_restart_failure_prevents_installed_receipt(self):
        self.inject_failure = "dns_restart"
        self.assert_stopped()
        self.assertEqual(len(self.mutation_calls()), 3)

    def test_success_guards_every_effect_and_records_exact_object_identities(self):
        network.install()
        record = json.loads((self.directory / f"{NAME}.network" / "installed.json").read_text())
        self.assertEqual(record["plan"], PLAN)
        self.assertEqual(record["network_id"], "a" * 64)
        self.assertEqual(len(record["resources"]), 6)
        for resource in record["resources"]:
            self.assertTrue(resource["metadata"]["uid"].startswith("uid-"))
        mutations = self.mutation_calls()
        self.assertEqual(len(mutations), 3)
        for index, event in enumerate(self.events):
            if event[0] == "run" and event[1] in mutations:
                self.assertEqual(self.events[index - 1], ("guard",))
        self.assertFalse(any("docker" == call[0] or "upgrade" in call or "--create-namespace" in call for call in mutations))


class VerifyFailureInjection(unittest.TestCase):
    def setUp(self):
        self.fixture = InstallFailureInjection()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        network.install()
        self.fixture.events.clear()
        self.dns_output = "10.43.0.10 admin.uds.dev\n10.43.0.10 ci-probe.admin.uds.dev\n10.43.0.11 uds.dev\n10.43.0.11 ci-probe.uds.dev\n"
        self.wait_failure = False
        self.services = {
            service: {"metadata": {"labels": {"app.kubernetes.io/name": service}},
                      "spec": {"type": "LoadBalancer", "clusterIP": f"10.43.0.{10 + index}"},
                      "status": {"loadBalancer": {"ingress": [{"ip": PLAN[kind + "_ip"], "ipMode": "VIP"}]}}}
            for index, (kind, (_, service)) in enumerate(network.GATEWAYS.items())
        }
        patch.object(network, "run", side_effect=self.fake_run).start()
        self.http = patch.object(network, "verify_http_redirects").start()

    def fake_run(self, *args, **kwargs):
        parts = args[2:] if args[0] == "kubectl" else ()
        if parts[:2] == ("get", "service"):
            self.fixture.events.append(("run", args))
            return json.dumps(self.services[parts[2]])
        if parts and parts[0] == "wait":
            self.fixture.events.append(("run", args))
            if self.wait_failure:
                raise network.ownership.OwnershipError("injected DNS pod timeout")
            return "succeeded"
        if parts and parts[0] == "logs":
            self.fixture.events.append(("run", args))
            return self.dns_output
        return self.fixture.fake_run(*args, **kwargs)

    def test_success_accepts_vip_addresses_and_reads_only_its_tokenless_probe(self):
        network.verify()
        self.http.assert_called_once_with()
        probe = self.fixture.created[("Pod", NAME + "-dns")]
        self.assertFalse(probe["spec"]["automountServiceAccountToken"])
        self.assertEqual(probe["spec"]["containers"][0]["image"], network.NGINX_IMAGE)
        self.assertEqual(probe["spec"]["restartPolicy"], "Never")
        log_calls = [event[1] for event in self.fixture.events if event[0] == "run" and "logs" in event[1]]
        self.assertEqual(len(log_calls), 1)
        self.assertEqual(log_calls[0][2:], ("logs", NAME + "-dns", "-n", "kube-system"))

    def test_wrong_assignment_or_proxy_mode_prevents_probe_creation(self):
        service = self.services["admin-ingressgateway"]
        for ingress in ([{"ip": PLAN["tenant_ip"]}], [{"ip": PLAN["admin_ip"], "ipMode": "Proxy"}],
                        [{"ip": PLAN["admin_ip"], "hostname": "external.invalid"}],
                        [{"ip": PLAN["admin_ip"]}, {"ip": PLAN["tenant_ip"]}], []):
            with self.subTest(ingress=ingress):
                service["status"]["loadBalancer"]["ingress"] = ingress
                with self.assertRaises(network.ownership.OwnershipError):
                    network.verify()
                self.assertEqual(self.fixture.mutation_calls(), [])
                self.http.assert_not_called()

    def test_installed_object_replacement_prevents_probe_creation(self):
        self.fixture.created[("IPAddressPool", "szl-ci-admin")]["metadata"]["uid"] = "replacement"
        with self.assertRaises(network.ownership.OwnershipError):
            network.verify()
        self.assertEqual(self.fixture.mutation_calls(), [])
        self.http.assert_not_called()

    def test_dns_wrong_or_extra_address_prevents_http_acceptance(self):
        self.dns_output += "203.0.113.10 unexpected.invalid\n"
        with self.assertRaises(network.ownership.OwnershipError):
            network.verify()
        self.http.assert_not_called()

    def test_dns_pod_timeout_stops_before_log_read_or_http_acceptance(self):
        self.wait_failure = True
        with self.assertRaises(network.ownership.OwnershipError):
            network.verify()
        self.assertFalse(any(event[0] == "run" and "logs" in event[1] for event in self.fixture.events))
        self.http.assert_not_called()


class HttpRedirectContracts(unittest.TestCase):
    def setUp(self):
        self.connections = []
        self.bad_status = False
        self.bad_location = False
        self.request_error = False
        self.guard = patch.object(network.ownership, "guard", return_value={}).start()
        self.addCleanup(patch.stopall)
        self.factory = patch.object(network.http.client, "HTTPConnection", side_effect=self.connection).start()

    def connection(self, host, port, timeout):
        self.assertEqual((host, port, timeout), ("127.0.0.1", 80, 5))
        state = {"closed": False}
        self.connections.append(state)

        def request(method, path, headers):
            self.assertEqual((method, path), ("GET", "/.szl-ci-network-probe"))
            state["host"] = headers["Host"]
            if self.request_error:
                raise OSError("injected local socket error")

        def response():
            return SimpleNamespace(status=200 if self.bad_status else 301,
                getheader=lambda key: "https://other.invalid/" if self.bad_location else
                f"https://{state['host']}/.szl-ci-network-probe")

        return SimpleNamespace(request=request, getresponse=response,
                               close=lambda: state.update(closed=True))

    def test_four_local_exact_redirects_close_connections(self):
        network.verify_http_redirects()
        self.guard.assert_called_once_with()
        self.assertEqual([item["host"] for item in self.connections],
                         ["admin.uds.dev", "ci-probe.admin.uds.dev", "uds.dev", "ci-probe.uds.dev"])
        self.assertTrue(all(item["closed"] for item in self.connections))

    def test_unowned_target_prevents_http_request(self):
        self.guard.side_effect = network.ownership.OwnershipError("guard refused")
        with self.assertRaises(network.ownership.OwnershipError):
            network.verify_http_redirects()
        self.factory.assert_not_called()

    def test_wrong_status_redirect_or_socket_error_fails_and_closes(self):
        for field, exception in (("bad_status", network.ownership.OwnershipError),
                                 ("bad_location", network.ownership.OwnershipError),
                                 ("request_error", OSError)):
            with self.subTest(field=field):
                self.connections.clear()
                setattr(self, field, True)
                with self.assertRaises(exception):
                    network.verify_http_redirects()
                self.assertEqual(len(self.connections), 1)
                self.assertTrue(self.connections[0]["closed"])
                setattr(self, field, False)


class WorkflowNetworkGates(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())
        self.steps = self.workflow["jobs"]["public-smoke"]["steps"]
        self.by_id = {step["id"]: step for step in self.steps if "id" in step}

    def test_network_is_required_before_storage_zarf_and_core(self):
        self.assertEqual(self.by_id["ci-network"]["if"], "steps.create-cluster.outcome == 'success'")
        self.assertEqual(self.by_id["local-storage"]["if"], "steps.ci-network.outcome == 'success'")
        self.assertEqual(self.by_id["zarf-init"]["if"], "steps.local-storage.outcome == 'success'")
        self.assertEqual(self.by_id["uds-core"]["if"], "steps.zarf-init.outcome == 'success'")
        self.assertEqual(self.by_id["ci-network"]["run"], "python3 scripts/ci_network.py install")
        self.assertTrue(self.by_id["uds-core"]["run"].rstrip().endswith("python3 scripts/ci_network.py verify"))

    def test_actual_gate_rejects_every_non_success_raw_network_outcome(self):
        step = next(item for item in self.steps if item["name"] == "Require verified in-cluster bootstrap")
        self.assertEqual(step["env"]["NETWORK_OUTCOME"], "${{ steps.ci-network.outcome }}")
        for outcome in ("success", "failure", "cancelled", "skipped", "", "unknown"):
            with self.subTest(outcome=outcome):
                environment = {**os.environ, "NAMESPACES_OUTCOME": "success", "PACKAGES_OUTCOME": "success", "PEAT_OUTCOME": "success",
                    "METRICS_OUTCOME": "success", "NETWORK_OUTCOME": outcome, "CLUSTER_OUTCOME": "success",
                               "STORAGE_OUTCOME": "success", "ZARF_OUTCOME": "success", "CORE_OUTCOME": "success"}
                result = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=ROOT,
                                        env=environment, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0 if outcome == "success" else 1)
                if outcome != "success":
                    self.assertNotIn("VERIFIED", result.stdout)

    def test_actual_core_shell_propagates_network_verification_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            log = directory / "calls"
            uds = directory / "uds"
            uds.write_text('#!/bin/sh\nprintf "uds %s\\n" "$*" >> "$CALLS"\n')
            uds.chmod(0o755)
            python = directory / "python3"
            python.write_text(f'#!{sys.executable}\n' + '''import os, sys
with open(os.environ["CALLS"], "a") as log:
    log.write("python " + " ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:2] == ["scripts/ci_core_artifacts.py"]:
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
sys.exit(42 if sys.argv[1:] == ["scripts/ci_network.py", "verify"] else 0)
''')
            python.chmod(0o755)
            result = subprocess.run(["bash", "-e", "-c", self.by_id["uds-core"]["run"]], cwd=ROOT,
                env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}", "CALLS": str(log), "UDS_CORE_TAG": "1.5.0-upstream"},
                capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 42)
            calls = log.read_text().splitlines()
            self.assertEqual(calls[0], "python scripts/ci_core_artifacts.py slim amd64")
            for index, line in enumerate(calls):
                if line.startswith("uds "):
                    self.assertEqual(calls[index - 1], "python scripts/ci_cluster.py guard")
            self.assertEqual(calls[-1], "python scripts/ci_network.py verify")
            self.assertEqual(sum(line.startswith("uds ") for line in calls), 2)


if __name__ == "__main__":
    unittest.main()
