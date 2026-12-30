"""Validate the Core 1.5.0 SSO contract on static and real Helm-rendered Packages."""
import copy
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
APPS = {"a11oy", "amaru", "killinchu", "rosie", "sentra"}
EXPECTED_PACKAGES = {f"szl-{app}" for app in APPS} | {"szl-defensive-control-plane"}
STATIC_FAMILIES = ("configs/packages", "uds-packages")
METRICS_POLICY = Path("configs/ci/metrics-policy.yaml")


def static_package_paths(root):
    def contains_package(document):
        if not isinstance(document, dict):
            return False
        if document.get("kind") == "Package":
            return True
        return document.get("kind") == "List" and any(contains_package(item) for item in document.get("items", []))
    found = set()
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if (path.suffix not in (".yaml", ".yml") or not path.is_file()
                or relative.is_relative_to("chart/templates")):
            continue
        # Parse every static document, including comments, indented maps and Lists.
        # Invalid YAML raises; it must not silently disappear from the inventory.
        documents = list(yaml.safe_load_all(path.read_text()))
        if any(contains_package(document) for document in documents):
            found.add(relative)
    return found


class SsoPackageContractTests(unittest.TestCase):
    def assert_oidc_route(self, rules):
        self.assertFalse(any(rule.get("remoteNamespace") == "keycloak" for rule in rules))
        gateway = [rule for rule in rules
                   if rule.get("remoteNamespace") == "istio-tenant-gateway"]
        # The immutable Core package renders HTTPS Service443 -> Pod443.
        # This exact L4 route does not by itself qualify application TLS.
        self.assertEqual(gateway, [{
            "direction": "Egress", "description": "HTTPS OIDC issuer via tenant gateway",
            "remoteNamespace": "istio-tenant-gateway",
            "remoteSelector": {"app.kubernetes.io/name": "tenant-ingressgateway"},
            "port": 443, "remoteProtocol": "TCP",
        }])

    def assert_packages(self, documents, domain):
        packages = [doc for doc in documents if doc and doc.get("kind") == "Package"]
        self.assertEqual(len(packages), len(EXPECTED_PACKAGES))
        self.assertEqual({doc["metadata"]["name"] for doc in packages}, EXPECTED_PACKAGES)
        for package in packages:
            name = package["metadata"]["name"]
            with self.subTest(package=name):
                rules = package["spec"]["network"]["allow"]
                for rule in rules:
                    if "remoteNamespace" in rule or "remoteSelector" in rule:
                        self.assertTrue({"remoteGenerated", "remoteCidr", "remoteHost"}.isdisjoint(rule))
                        self.assertIn(rule.get("remoteProtocol", "TCP"), ("TCP", "UDP"))
                if name == "szl-defensive-control-plane":
                    self.assertNotIn("sso", package["spec"])
                    continue
                self.assert_oidc_route(rules)
                self.assertEqual(len(package["spec"]["sso"]), 1)
                client = package["spec"]["sso"][0]
                self.assertEqual(client["clientId"], f"uds-{name}")
                self.assertEqual(client["secretConfig"]["name"], f"{name}-oidc-secret")
                template = client["secretConfig"]["template"]
                self.assertIsInstance(template, dict)
                self.assertEqual(template, {
                    "OIDC_CLIENT_ID": "clientField(clientId)",
                    "OIDC_CLIENT_SECRET": "clientField(secret)",
                    "OIDC_ISSUER": f"https://sso.{domain}/realms/uds",
                })

    def test_static_packages_use_the_operator_template_contract(self):
        for family in STATIC_FAMILIES:
            with self.subTest(family=family):
                documents = [yaml.safe_load(path.read_text()) for path in
                             sorted((ROOT / family).glob("*.yaml"))]
                self.assert_packages(documents, "uds.dev")

    def test_all_static_package_paths_are_covered(self):
        covered = {path.relative_to(ROOT) for family in STATIC_FAMILIES
                   for path in (ROOT / family).glob("*.yaml")}
        self.assertEqual(len(covered), 12)
        # This exact auxiliary path is covered by the dedicated metrics contract tests.
        auxiliary = [doc for doc in yaml.safe_load_all((ROOT / METRICS_POLICY).read_text())
                     if isinstance(doc, dict) and doc.get("kind") == "Package"]
        self.assertEqual(len(auxiliary), 1)
        self.assertEqual(auxiliary[0]["metadata"], {"name": "metrics-server", "namespace": "metrics-server"})
        self.assertNotIn("sso", auxiliary[0]["spec"])
        self.assertEqual(static_package_paths(ROOT), covered | {METRICS_POLICY})

    def test_static_inventory_parses_valid_forms_and_fails_on_invalid_yaml(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            forms = {
                "comment.yaml": "kind: Package # valid inline comment\n",
                "indented.yaml": "  apiVersion: uds.dev/v1alpha1\n  kind: Package\n",
                "multi.yaml": "kind: ConfigMap\n---\nkind: Package\n",
                "list.yaml": "kind: List\nitems:\n  - kind: Package\n",
            }
            for name, content in forms.items():
                (root / name).write_text(content)
            self.assertEqual(static_package_paths(root), {Path(name) for name in forms})
            (root / "broken.yaml").write_text("kind: [unterminated\n")
            with self.assertRaises(yaml.YAMLError):
                static_package_paths(root)

    def test_design_examples_preserve_the_operator_contract(self):
        # Check the copied contract fragments in both the generic YAML and the
        # illustrative Helm helper. Real chart rendering is tested separately.
        fences = re.findall(r"(?ms)^```[^\n]*\n(.*?)^```\s*$",
                            (ROOT / "SZL_FLEET_OVERLAY_DESIGN.md").read_text())
        examples = [block for block in fences if "secretConfig:" in block]
        self.assertEqual(len(examples), 2)
        for index, example in enumerate(examples):
            with self.subTest(example=index):
                template = re.search(r"(?m)^        template:\s*\n"
                                     r"((?:          .+\n){3})", example)
                self.assertIsNotNone(template)
                values = yaml.safe_load(template.group(1))
                domain = "uds.dev" if index == 0 else "{{ .global.domain }}"
                self.assertEqual(values, {
                    "OIDC_CLIENT_ID": "clientField(clientId)",
                    "OIDC_CLIENT_SECRET": "clientField(secret)",
                    "OIDC_ISSUER": f"https://sso.{domain}/realms/uds",
                })
                self.assertIn("remoteNamespace: istio-tenant-gateway\n"
                              "        remoteSelector:\n"
                              "          app.kubernetes.io/name: tenant-ingressgateway\n"
                              "        port: 443\n"
                              "        remoteProtocol: TCP", example)

    def test_oidc_route_rejects_the_previous_keycloak_destination(self):
        documents = [yaml.safe_load(path.read_text()) for path in
                     sorted((ROOT / "configs/packages").glob("*.yaml"))]
        package = next(doc for doc in documents if doc["metadata"]["name"] == "szl-a11oy")
        rule = next(rule for rule in package["spec"]["network"]["allow"]
                    if rule.get("remoteNamespace") == "istio-tenant-gateway")
        rule.update(remoteNamespace="keycloak",
                    remoteSelector={"app.kubernetes.io/name": "keycloak"}, port=8443)
        with self.assertRaises(AssertionError):
            self.assert_oidc_route(package["spec"]["network"]["allow"])

    def test_oidc_route_rejects_broadening_wrong_ports_and_transport(self):
        original = [yaml.safe_load(path.read_text()) for path in
                    sorted((ROOT / "configs/packages").glob("*.yaml"))]
        changes = (
            ("remoteNamespace", None),
            ("remoteNamespace", "istio-admin-gateway"),
            ("remoteSelector", None),
            ("remoteSelector", {}),
            ("remoteSelector", {"app.kubernetes.io/name": "keycloak"}),
            ("port", 8443), ("port", 8080), ("port", None),
            ("remoteProtocol", "TLS"), ("remoteProtocol", "UDP"),
            ("remoteHost", "sso.uds.dev"), ("remoteGenerated", "Anywhere"),
            ("direction", "Ingress"),
        )
        for key, value in changes:
            with self.subTest(key=key, value=value):
                documents = copy.deepcopy(original)
                package = next(doc for doc in documents if doc["metadata"]["name"] == "szl-a11oy")
                rule = next(rule for rule in package["spec"]["network"]["allow"]
                            if rule.get("remoteNamespace") == "istio-tenant-gateway")
                if value is None:
                    del rule[key]
                else:
                    rule[key] = value
                with self.assertRaises(AssertionError):
                    self.assert_oidc_route(package["spec"]["network"]["allow"])

    def test_actual_helm_outputs_preserve_credentials_and_environment_issuer(self):
        helm = os.environ.get("HELM_BIN", "helm")
        profiles = ((None, "uds.dev"), ("dev", "uds.dev"),
                    ("staging", "staging.uds.dev"), ("prod", "uds.dev"),
                    ("custom-domain", "contract.example"))
        for profile, domain in profiles:
            with self.subTest(profile=profile or "default"):
                command = [helm, "template", "szl-contract", str(ROOT / "chart")]
                if profile == "custom-domain":
                    command += ["--set", f"global.domain={domain}"]
                elif profile:
                    command += ["-f", str(ROOT / "chart/values" / f"{profile}.yaml")]
                result = subprocess.run(command, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_packages(list(yaml.safe_load_all(result.stdout)), domain)


if __name__ == "__main__":
    unittest.main()
