"""Independent offline replay of the exact packaged structural CRD defaults.

This is a deterministic model of Kubernetes' pinned defaulting algorithm,
not an API-server or controller execution and not an unknown-field pruning model.
"""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
HELM = os.environ.get("HELM_BIN", "helm")
EXPECTED = {"protocolMappers": [], "enabled": True, "alwaysDisplayInConsole": False,
            "serviceAccountsEnabled": False, "publicClient": False}
sys.path.insert(0, str(ROOT / "scripts"))
import ci_packages as subject


def structural_default(value, schema):
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key, child in properties.items():
            default = child.get("default")
            if default is not None and (key not in value or (value[key] is None and not child.get("nullable", False))):
                value[key] = deepcopy(default)
        for key in value:
            child = properties.get(key, schema.get("additionalProperties"))
            if isinstance(child, dict):
                structural_default(value[key], child)
    elif isinstance(value, list):
        child = schema.get("items", {})
        for index, item in enumerate(value):
            if item is None and not child.get("nullable", False):
                value[index] = deepcopy(child.get("default"))
            structural_default(value[index], child)
    return value


def server_identity(value):
    current = deepcopy(value)
    current["metadata"].update(uid="synthetic-created-uid", generation=1)
    return current


def variants(base=False):
    rows = []
    for family in ("configs/packages", "uds-packages"):
        rows.extend((family + "/" + path.name, yaml.safe_load(path.read_text()))
                    for path in sorted((ROOT / family).glob("*.yaml")))
    for profile in ("default", "dev", "staging", "prod", "custom-domain"):
        args = [HELM, "template", "independent-contract", str(ROOT / "chart")]
        if profile == "custom-domain":
            args += ["--set", "global.domain=contract.example"]
        elif profile != "default":
            args += ["-f", str(ROOT / "chart/values" / (profile + ".yaml"))]
        rendered = subprocess.run(args, check=True, capture_output=True, text=True, timeout=30).stdout
        rows.extend((profile + "/" + d["metadata"]["name"], d) for d in yaml.safe_load_all(rendered)
                    if isinstance(d, dict) and d.get("kind") == "Package")
    if base:
        # Recreate only the historically omitted fields. The independent review
        # separately bound this shape to published tree f3b98fe; shallow CI does
        # not need that Git object or any remote network request.
        for _, document in rows:
            for client in document["spec"].get("sso", []):
                for field in EXPECTED:
                    client.pop(field, None)
    return rows


class PackagedDefaultReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        body = (ROOT / "docs/third-party/uds-core/packages.uds.dev.yaml").read_bytes()
        assert hashlib.sha256(body).hexdigest() == "6d24598cae1ce097909094e0f7ba94a3724dfde24e4db4a63b5bc04bba2149aa"
        assert hashlib.sha1(b"blob " + str(len(body)).encode() + b"\0" + body).hexdigest() == "56667f5496dc15f24c72a6390a66248293ed2155"
        crd = yaml.safe_load(body)
        cls.schema = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
        cls.current = variants()
        cls.baseline = variants(base=True)
        assert len(cls.current) == len(cls.baseline) == 42

    def test_default_model_preserves_explicit_values_and_nullable_null(self):
        schema = self.schema["properties"]["spec"]["properties"]["sso"]["items"]
        explicit = {"enabled": False, "publicClient": True, "protocolMappers": [{"name": "synthetic", "consentRequired": True}]}
        observed = structural_default(deepcopy(explicit), schema)
        for field, value in explicit.items():
            self.assertEqual(observed[field], value)
        self.assertIs(structural_default({"enabled": None}, schema)["enabled"], True)
        nullable = deepcopy(schema)
        nullable["properties"]["enabled"]["nullable"] = True
        self.assertIsNone(structural_default({"enabled": None}, nullable)["enabled"])
        first = structural_default({}, schema)
        first["protocolMappers"].append({"name": "synthetic"})
        self.assertEqual(structural_default({}, schema)["protocolMappers"], [])
        self.assertEqual(structural_default({"spec": {}}, self.schema), {"spec": {}})

    def test_packaged_defaults_and_ready_shape_are_explicit(self):
        client = self.schema["properties"]["spec"]["properties"]["sso"]["items"]["properties"]
        self.assertEqual({key: client[key]["default"] for key in EXPECTED}, EXPECTED)
        self.assertIs(client["standardFlowEnabled"]["default"], True)
        status = self.schema["properties"]["status"]["properties"]
        self.assertEqual(status["observedGeneration"]["type"], "integer")
        self.assertIn("Ready", status["phase"]["enum"])
        condition = status["conditions"]["items"]["properties"]
        self.assertIn("True", condition["status"]["enum"])

    def test_current_42_variants_are_unchanged_by_packaged_defaults(self):
        clients = 0
        for label, expected in self.current:
            with self.subTest(label=label):
                admitted = structural_default(deepcopy(expected), self.schema)
                self.assertEqual(admitted, expected)
                bound = subject.bind(expected, server_identity(admitted))
                self.assertEqual(bound["spec"], expected["spec"])
                for client in expected["spec"].get("sso", []):
                    clients += 1
                    self.assertEqual({key: client[key] for key in EXPECTED}, EXPECTED)
                    for key in EXPECTED:
                        self.assertIs(type(client[key]), type(EXPECTED[key]))
        self.assertEqual(clients, 35)

    def test_omitted_defaults_reproduce_35_strict_bind_failures(self):
        rejected = 0
        for label, expected in self.baseline:
            with self.subTest(label=label):
                admitted = structural_default(deepcopy(expected), self.schema)
                if expected["spec"].get("sso"):
                    changed = set(admitted["spec"]["sso"][0]) - set(expected["spec"]["sso"][0])
                    self.assertEqual(changed, set(EXPECTED))
                    with self.assertRaises(subject.ownership.OwnershipError):
                        subject.bind(expected, server_identity(admitted))
                    rejected += 1
                else:
                    self.assertEqual(admitted, expected)
                    subject.bind(expected, server_identity(admitted))
        self.assertEqual(rejected, 35)

    def test_only_the_five_verified_fields_are_reinstated_across_42_variants(self):
        self.assertEqual([key for key, _ in self.baseline], [key for key, _ in self.current])
        for (label, before), (_, after) in zip(self.baseline, self.current):
            with self.subTest(label=label):
                expected = structural_default(deepcopy(before), self.schema)
                self.assertEqual(after, expected)

    def test_each_partial_fix_still_fails_exact_binding(self):
        cases = 0
        for label, expected in self.current:
            if not expected["spec"].get("sso"):
                continue
            for field in EXPECTED:
                with self.subTest(label=label, omitted=field):
                    partial = deepcopy(expected)
                    del partial["spec"]["sso"][0][field]
                    admitted = structural_default(deepcopy(partial), self.schema)
                    with self.assertRaises(subject.ownership.OwnershipError):
                        subject.bind(partial, server_identity(admitted))
                    cases += 1
        self.assertEqual(cases, 175)

    def test_unexpected_spec_and_bound_identity_changes_still_reject(self):
        expected = self.current[0][1]
        accepted = server_identity(expected)
        recorded = subject.bind(expected, accepted)
        for field, value in (("uid", "replacement"), ("generation", 2), ("generation", True)):
            with self.subTest(field=field, value=value):
                changed = deepcopy(accepted)
                changed["metadata"][field] = value
                with self.assertRaises(subject.ownership.OwnershipError):
                    subject.stable(recorded, changed)
        changed = deepcopy(accepted)
        changed["spec"]["sso"][0]["publicClient"] = True
        with self.assertRaises(subject.ownership.OwnershipError):
            subject.bind(expected, changed)
        changed = deepcopy(accepted)
        changed["spec"]["unexpected"] = "synthetic"
        with self.assertRaises(subject.ownership.OwnershipError):
            subject.bind(expected, changed)


if __name__ == "__main__":
    unittest.main()
