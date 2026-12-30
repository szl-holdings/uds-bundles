"""Independent Zarf metrics identity/partial-failure controls; no cluster effects."""
from __future__ import annotations

import copy
import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "tests"))
seed = importlib.import_module("ci_metrics_zarf")


class SeedIdentityControls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.archive = self.path / "image.tar.zst"
        self.archive.write_bytes(b"isolated fixture archive")
        self.uds = self.path / "uds"
        self.uds.write_bytes(b"isolated fixture CLI")
        self.cli_digest = seed.ownership.digest(self.uds.read_bytes())
        self.built = {"uds": str(self.uds), "archive": str(self.archive),
            "archive_sha256": seed.ownership.digest(self.archive.read_bytes()),
            "package_source_sha256": seed.ownership.digest(seed.PACKAGE_SOURCE.read_bytes()),
            "marker_source_sha256": seed.ownership.digest(seed.MARKER_SOURCE.read_bytes())}
        self.ns = {"metadata": {"name": seed.NAMESPACE, "uid": "owned-namespace"}}
        self.marker = copy.deepcopy(seed.source_contract()[1])
        self.marker["metadata"]["uid"] = "seed-marker"
        self.service = {"metadata": {"name": "zarf-docker-registry", "namespace": "zarf", "uid": "registry-uid"},
            "spec": {"type": "NodePort", "selector": {"app": "zarf-docker-registry"},
                "ports": [{"name": "registry", "port": 5000, "targetPort": 5000, "nodePort": 31999, "protocol": "TCP"}]}}
        self.secrets = {("zarf", seed.STATE_SECRET): "seed-state", (seed.NAMESPACE, "private-registry"): "pull-secret",
            (seed.NAMESPACE, "private-git-server"): ""}
        self.secret_fields = {"private-registry": ["kubernetes.io/dockerconfigjson", "zarf", ""],
                              "private-git-server": ["Opaque", "zarf", ""]}
        self.releases = [{"name": seed.RELEASE, "namespace": seed.NAMESPACE, "status": "deployed"}]
        self.events = []
        self.deployed = False
        self.collision = None
        self.fail_deploy = False
        self.namespace_reads = 0
        self.replace_namespace_at = None
        self.guard_failure_at = None
        self.guard_calls = 0

    def guard(self):
        self.guard_calls += 1
        self.events.append(("guard", self.guard_calls))
        if self.guard_calls == self.guard_failure_at:
            raise seed.ownership.OwnershipError("injected ownership failure")
        return {"network_id": "owned-network"}

    def read(self, *args, **kwargs):
        self.assertFalse(kwargs.get("mutate"))
        self.events.append(("read", args))
        if args[:2] == ("get", "secret"):
            name, namespace = args[2], args[args.index("-n") + 1]
            projection = args[args.index("-o") + 1]
            self.assertTrue(projection.startswith("jsonpath={.metadata.uid}"))
            self.assertNotIn(".data", projection)
            self.assertNotIn(".stringData", projection)
            if not self.deployed:
                return "preexisting-secret" if self.collision == (namespace, name) else ""
            uid = self.secrets.get((namespace, name), "")
            if projection == "jsonpath={.metadata.uid}": return uid
            self.assertIn(".type", projection)
            self.assertIn("managed-by", projection)
            self.assertIn(".metadata.deletionTimestamp", projection)
            if name == "private-git-server" and not uid: return ""
            return "\n".join([uid, *self.secret_fields[name]])
        if args[:2] == ("get", "namespace"):
            self.namespace_reads += 1
            value = copy.deepcopy(self.ns)
            if self.namespace_reads == self.replace_namespace_at:
                value["metadata"]["uid"] = "replacement-namespace"
            return json.dumps(value)
        if args[:2] == ("get", "configmap"):
            return json.dumps(self.marker)
        if args[:2] == ("get", "service"):
            return json.dumps(self.service)
        raise self.failureException(f"Unexpected read {args}")

    def command(self, *args, **kwargs):
        self.events.append(("run", args))
        if args[1:3] == ("zarf", "package") and args[3] == "deploy":
            self.assertNotIn("--connected", args)
            self.assertNotIn("--adopt-existing-resources", args)
            self.assertNotIn("--insecure-skip-tls-verify", args)
            self.assertEqual(self.events[-2][0], "guard")
            self.deployed = True
            if self.fail_deploy:
                raise seed.ownership.OwnershipError("injected package deployment failure")
            return ""
        if args[1] == "list":
            return json.dumps(self.releases if self.deployed or self.collision == "release" else [])
        raise self.failureException(f"Unexpected command {args}")

    def absent(self, resources):
        self.assertEqual(resources, [seed.resource("ConfigMap", seed.PACKAGE, seed.NAMESPACE)])
        if self.collision == "marker":
            raise seed.ownership.OwnershipError("preexisting marker")

    def contexts(self):
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch.object(seed, "UDS_SHA", self.cli_digest))
        stack.enter_context(patch.object(seed.ownership, "guard", side_effect=self.guard))
        stack.enter_context(patch.object(seed, "kubectl", side_effect=self.read))
        stack.enter_context(patch.object(seed, "run", side_effect=self.command))
        stack.enter_context(patch.object(seed.network, "absent", side_effect=self.absent))
        return stack

    def prepare(self):
        return seed.prepare(self.built, Path("/fixture/helm"), "owned-namespace")

    def receipt(self):
        with self.contexts():
            value = self.prepare()
        self.events.clear()
        return value

    def test_supported_prepare_and_verify_preserve_expected_image_identity(self):
        receipt = self.receipt()
        with self.contexts():
            runtime_image = seed.verify(receipt)
        self.assertEqual(runtime_image, "127.0.0.1:31999/metrics-server/metrics-server@" + seed.IMAGE.split("@")[1])
        self.assertEqual(receipt["namespace_uid"], "owned-namespace")
        self.assertEqual(receipt["state_uid"], "seed-state")
        self.assertEqual(receipt["pull_secrets"]["private-registry"]["uid"], "pull-secret")

    def test_missing_or_tampered_seed_archive_prevents_deploy(self):
        for mode in ("missing", "tampered", "symlink"):
            with self.subTest(mode=mode):
                self.archive.unlink(missing_ok=True)
                if mode == "tampered": self.archive.write_bytes(b"different archive")
                if mode == "symlink": self.archive.symlink_to(self.uds)
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError):
                    self.prepare()
                self.assertFalse(self.deployed)

    def test_changed_cli_prevents_deploy(self):
        self.uds.write_bytes(b"different executable")
        with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
        self.assertFalse(self.deployed)

    def test_preexisting_package_credentials_marker_or_release_prevent_deploy(self):
        for collision in (("zarf", seed.STATE_SECRET), (seed.NAMESPACE, "private-registry"),
                          (seed.NAMESPACE, "private-git-server"), "marker", "release"):
            with self.subTest(collision=collision):
                self.collision = collision
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
                self.assertFalse(self.deployed)

    def test_initial_and_predeploy_guard_failure_prevent_effects(self):
        for call in (1, 2):
            with self.subTest(call=call):
                self.guard_calls = 0
                self.guard_failure_at = call
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
                self.assertFalse(self.deployed)

    def test_postdeploy_guard_failure_never_returns_prepared_receipt(self):
        self.guard_failure_at = 3
        with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
        self.assertTrue(self.deployed)

    def test_namespace_replacement_before_or_during_deploy_rejects(self):
        for call in (1, 2):
            with self.subTest(call=call):
                self.namespace_reads = 0
                self.deployed = False
                self.replace_namespace_at = call
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
                self.assertEqual(self.deployed, call == 2)

    def test_failed_package_deploy_never_returns_prepared_receipt(self):
        self.fail_deploy = True
        with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()

    def test_missing_state_or_pull_credentials_never_returns_prepared_receipt(self):
        for key in (("zarf", seed.STATE_SECRET), (seed.NAMESPACE, "private-registry")):
            with self.subTest(key=key):
                original = self.secrets[key]
                self.secrets[key] = ""
                self.deployed = False
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
                self.secrets[key] = original

    def test_wrong_seed_release_identity_or_status_is_rejected(self):
        for key, value in (("name", "another-release"), ("namespace", "default"), ("status", "failed")):
            with self.subTest(field=key):
                old = self.releases[0][key]
                self.releases[0][key] = value
                self.deployed = False
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
                self.releases[0][key] = old

    def test_verify_rejects_missing_or_replaced_state_and_pull_secret_uids(self):
        receipt = self.receipt()
        for key in (("zarf", seed.STATE_SECRET), (seed.NAMESPACE, "private-registry"),
                    (seed.NAMESPACE, "private-git-server")):
            for value in ("replacement", ""):
                if self.secrets[key] == value: continue
                with self.subTest(key=key, value=value):
                    old = self.secrets[key]
                    self.secrets[key] = value
                    with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): seed.verify(receipt)
                    self.secrets[key] = old

    def test_verify_rejects_replaced_namespace_or_marker(self):
        receipt = self.receipt()
        for resource in (self.ns, self.marker):
            with self.subTest(resource=resource["metadata"]["name"]):
                old = resource["metadata"]["uid"]
                resource["metadata"]["uid"] = "replacement"
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): seed.verify(receipt)
                resource["metadata"]["uid"] = old

    def test_prepare_rejects_terminating_namespace(self):
        self.ns["metadata"]["deletionTimestamp"] = "2026-12-30T03:00:00Z"
        with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
        self.assertFalse(self.deployed)

    def test_verify_rejects_terminating_namespace(self):
        receipt = self.receipt()
        self.ns["metadata"]["deletionTimestamp"] = "2026-12-30T03:00:00Z"
        with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): seed.verify(receipt)

    def test_verify_rejects_registry_uid_spec_or_runtime_image_replacement(self):
        receipt = self.receipt()
        for target, key, value in ((self.service["metadata"], "uid", "replacement"),
                                   (self.service["spec"], "selector", {"app": "foreign"}),
                                   (receipt["registry"], "runtime_image", "elsewhere.invalid/image@" + seed.IMAGE.split("@")[1])):
            with self.subTest(field=key):
                old = target[key]
                target[key] = value
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): seed.verify(receipt)
                target[key] = old

    def test_verify_rejects_empty_recorded_and_live_package_state(self):
        receipt = self.receipt()
        receipt["state_uid"] = ""
        self.secrets[("zarf", seed.STATE_SECRET)] = ""
        with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): seed.verify(receipt)

    def test_prepare_rejects_wrong_type_manager_or_deleting_pull_credentials(self):
        for index, value in ((0, "Opaque"), (1, "foreign-manager"), (2, "2026-12-30T03:00:00Z")):
            with self.subTest(field=index):
                old = self.secret_fields["private-registry"][index]
                self.secret_fields["private-registry"][index] = value
                self.deployed = False
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): self.prepare()
                self.secret_fields["private-registry"][index] = old

    def test_verify_rejects_same_uid_credentials_with_changed_type_manager_or_deletion(self):
        receipt = self.receipt()
        for index, value in ((0, "Opaque"), (1, "foreign-manager"), (2, "2026-12-30T03:00:00Z")):
            with self.subTest(field=index):
                old = self.secret_fields["private-registry"][index]
                self.secret_fields["private-registry"][index] = value
                with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): seed.verify(receipt)
                self.secret_fields["private-registry"][index] = old

    def test_verify_initial_guard_failure_prevents_all_reads(self):
        receipt = self.receipt()
        self.guard_failure_at = self.guard_calls + 1
        with self.contexts(), self.assertRaises(seed.ownership.OwnershipError): seed.verify(receipt)
        self.assertEqual([e for e in self.events if e[0] in {"read", "run"}], [])


class AdmittedPodIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = importlib.import_module("test_ci_metrics_independent")
        cls.metrics = importlib.import_module("ci_metrics")
        cls.fixtures.LiveServiceTrust.setUpClass()
        cls.addClassCleanup(cls.fixtures.LiveServiceTrust.doClassCleanups)

    def setUp(self):
        self.fixture = self.fixtures.LiveServiceTrust()
        self.fixture.setUp()
        self.pod = self.fixture.pod
        self.runtime_image = "127.0.0.1:31999/metrics-server/metrics-server@" + self.metrics.IMAGE.split("@")[1]
        self.pod["spec"]["containers"][0]["image"] = self.runtime_image
        self.pod["spec"]["imagePullSecrets"] = [{"name": "private-registry"}]
        self.pod["metadata"].setdefault("labels", {})["zarf-agent"] = "patched"
        self.pod["metadata"].setdefault("annotations", {})["zarf.dev/original-image-metrics-server"] = self.metrics.IMAGE

    def check(self):
        with patch.object(self.metrics, "kubectl", side_effect=self.fixture.read):
            self.metrics.verify_service(self.runtime_image)

    def rejected(self):
        with self.assertRaises(self.metrics.ownership.OwnershipError): self.check()

    def test_real_chart_pod_with_exact_pinned_zarf_mutation_passes(self):
        self.check()

    def test_changed_registry_path_digest_tag_only_or_unmutated_image_rejects(self):
        original = self.pod["spec"]["containers"][0]["image"]
        alternatives = [original.replace("127.0.0.1:31999", "evil.invalid"),
                        original.replace("metrics-server/metrics-server@", "foreign/metrics-server@"),
                        original[:-1] + ("0" if original[-1] != "0" else "1"),
                        "127.0.0.1:31999/metrics-server/metrics-server:v0.8.1", self.metrics.IMAGE]
        for value in alternatives:
            with self.subTest(image=value):
                self.pod["spec"]["containers"][0]["image"] = value
                self.rejected()

    def test_missing_changed_or_digest_only_original_annotation_rejects(self):
        key = "zarf.dev/original-image-metrics-server"
        for value in (None, "another/image:latest", self.runtime_image, self.metrics.IMAGE.replace(":v0.8.1@", "@")):
            with self.subTest(annotation=value):
                if value is None: self.pod["metadata"]["annotations"].pop(key, None)
                else: self.pod["metadata"]["annotations"][key] = value
                self.rejected()

    def test_missing_or_changed_patched_label_rejects(self):
        for value in (None, "", "ignored", "true"):
            with self.subTest(label=value):
                if value is None: self.pod["metadata"]["labels"].pop("zarf-agent", None)
                else: self.pod["metadata"]["labels"]["zarf-agent"] = value
                self.rejected()

    def test_missing_extra_duplicate_or_wrong_pull_secret_rejects(self):
        for value in (None, [], [{"name": "foreign"}], [{"name": "private-registry"}, {"name": "foreign"}],
                      [{"name": "private-registry"}, {"name": "private-registry"}]):
            with self.subTest(pull_secrets=value):
                if value is None: self.pod["spec"].pop("imagePullSecrets", None)
                else: self.pod["spec"]["imagePullSecrets"] = value
                self.rejected()

    def test_zarf_mutation_does_not_relax_actual_pod_tls_arguments(self):
        self.pod["spec"]["containers"][0]["args"].append("--kubelet-insecure-tls")
        self.rejected()


if __name__ == "__main__":
    unittest.main()
