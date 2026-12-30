"""Local entry-point failure injection; no daemon, credentials or cluster effects."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from copy import deepcopy
import base64
import io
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
import local_tasks as task


class LocalTasks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.build = self.root / ".fleet-build"
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        (self.root / "receipts").mkdir()
        for name in task.EXPORT_NAMES:
            (self.root / "receipts" / name).write_text("fixture " + name + "\n")
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(task, "ROOT", self.root))
        self.stack.enter_context(patch.object(task, "BUILD", self.build))
        self.source = self.stack.enter_context(patch.object(task, "source_identity", return_value="a" * 64))
        self.stack.enter_context(redirect_stdout(io.StringIO()))

    def receipt(self):
        self.build.mkdir(mode=0o700)
        artifact = self.build / task.ARCHIVE; artifact.write_bytes(b"public fixture")
        task.ownership.exclusive_json(self.build / "receipt.json", {
            "version": 1, "artifact": task.ARCHIVE, "artifact_sha256": task.digest(artifact), "source_sha256": "a" * 64})
        return artifact

    def deploy_context(self):
        self.receipt()
        self.stack.enter_context(patch.object(task, "secret_identity", return_value=("secret-uid", "rv-1")))
        self.stack.enter_context(patch.object(task, "kube", return_value="{}"))
        self.stack.enter_context(patch.object(task.packages, "crd_contract"))
        self.stack.enter_context(patch.object(task.ownership, "config", return_value=("demo", self.state / "kube", self.state / "receipt")))
        self.stack.enter_context(patch.object(task.ownership, "guard"))

    def exports(self, *args, **kwargs):
        self.assertEqual(kwargs["cwd"], self.state)
        self.assertEqual(args[0][4], str(self.build / task.ARCHIVE))
        for name in task.EXPORT_NAMES:
            (self.state / task.EXPORT_DIRECTORY / name).write_bytes((self.root / "receipts" / name).read_bytes())
        return 0

    def test_build_binds_root_even_from_foreign_working_directory(self):
        def create(args, **kwargs):
            self.assertEqual(args[4], str(self.root)); self.assertEqual(kwargs["cwd"], self.root)
            self.assertEqual(args[-2:], ["--output", str(self.build)])
            self.assertNotIn("--skip-sbom", args); self.assertEqual(kwargs["timeout"], 1800)
            (self.build / task.ARCHIVE).write_bytes(b"public fixture")
            return subprocess.CompletedProcess(args, 0, stdout="")
        previous = Path.cwd()
        try:
            os.chdir(self.state)
            with patch.object(task.demo, "verify_tools") as tools, patch.object(task.ownership, "bounded_process", side_effect=create):
                task.build()
            tools.assert_called_once_with(("uds",))
        finally:
            os.chdir(previous)
        self.assertEqual(task.checked_build(), self.build / task.ARCHIVE)

    def test_build_failure_or_source_change_never_writes_receipt(self):
        for failure in ("command", "source", "extra"):
            with self.subTest(failure=failure):
                if self.build.exists():
                    for p in self.build.iterdir(): p.unlink()
                    self.build.rmdir()
                self.source.side_effect = ["a" * 64, "b" * 64] if failure == "source" else None
                def create(args, **kwargs):
                    (self.build / task.ARCHIVE).write_bytes(b"fixture")
                    if failure == "extra": (self.build / "unexpected").touch()
                    return subprocess.CompletedProcess(args, 1 if failure == "command" else 0, stdout="sensitive output withheld")
                with patch.object(task.demo, "verify_tools"), patch.object(task.ownership, "bounded_process", side_effect=create):
                    with self.assertRaises(task.ownership.OwnershipError): task.build()
                self.assertFalse((self.build / "receipt.json").exists())

    def test_existing_build_refused_before_process(self):
        self.build.mkdir(mode=0o700)
        with patch.object(task.demo, "verify_tools"), patch.object(task.ownership, "bounded_process") as start:
            with self.assertRaises(FileExistsError): task.build()
        start.assert_not_called()

    def test_artifact_and_current_source_must_match(self):
        artifact = self.receipt()
        self.source.return_value = "b" * 64
        with self.assertRaises(task.ownership.OwnershipError): task.checked_build()
        self.source.return_value = "a" * 64
        artifact.write_bytes(b"changed")
        with self.assertRaises(task.ownership.OwnershipError): task.checked_build()

    def test_receipt_duplicate_keys_modes_and_extra_files_fail(self):
        self.receipt(); receipt = self.build / "receipt.json"; original = receipt.read_bytes()
        receipt.write_text('{"version":1,"version":1}')
        with self.assertRaises(ValueError): task.checked_build()
        receipt.write_bytes(original); receipt.chmod(0o644)
        with self.assertRaises(task.ownership.OwnershipError): task.checked_build()
        receipt.chmod(0o600); (self.build / "foreign").touch()
        with self.assertRaises(task.ownership.OwnershipError): task.checked_build()

    def test_symlink_hardlink_and_public_directory_fail(self):
        artifact = self.receipt(); link = self.root / "link"
        os.link(artifact, link)
        with self.assertRaises(task.ownership.OwnershipError): task.checked_build()
        link.unlink(); artifact.rename(link); artifact.symlink_to(link)
        with self.assertRaises(task.ownership.OwnershipError): task.checked_build()
        artifact.unlink(); link.rename(artifact); self.build.chmod(0o755)
        with self.assertRaises(task.ownership.OwnershipError): task.checked_build()

    def test_clean_build_removes_only_verified_complete_allocation(self):
        self.receipt(); self.source.side_effect = AssertionError("cleanup must permit later source edits")
        foreign = self.root / "retain"; foreign.write_text("keep")
        task.clean_build()
        self.assertFalse(self.build.exists()); self.assertEqual(foreign.read_text(), "keep")
        self.build.mkdir(mode=0o700); (self.build / "partial").touch()
        with self.assertRaises(task.ownership.OwnershipError): task.clean_build()
        self.assertTrue((self.build / "partial").exists())

    def test_kube_uses_bounded_transport_with_guards_and_deadline(self):
        events = []
        def run(args, **kwargs):
            events.append("command"); self.assertIn("--request-timeout=9s", args)
            self.assertEqual(kwargs, {"timeout": 9, "cwd": self.root})
            return subprocess.CompletedProcess(args, 0, stdout="fixture")
        with patch.object(task.ownership, "guard", side_effect=lambda: events.append("guard")), patch.object(task.ownership, "bounded_process", side_effect=run):
            self.assertEqual(task.kube("get", "pods", seconds=9), "fixture")
        self.assertEqual(events, ["guard", "command", "guard"])

    def test_kube_guard_and_command_failures_are_closed(self):
        with patch.object(task.ownership, "guard", side_effect=task.ownership.OwnershipError("fixture")), patch.object(task.ownership, "bounded_process") as run:
            with self.assertRaises(task.ownership.OwnershipError): task.kube("delete", "namespace", "fixture")
        run.assert_not_called()
        with patch.object(task.ownership, "guard"), patch.object(task.ownership, "bounded_process", return_value=subprocess.CompletedProcess([], 1, stdout="must not escape")):
            with self.assertRaisesRegex(task.ownership.OwnershipError, "output withheld"): task.kube("get", "secret")

    @staticmethod
    def secret():
        return {"type": "Opaque", "metadata": {"name": task.DCP + "-signing-keys", "namespace": task.DCP,
                "uid": "secret-uid", "resourceVersion": "rv-1"},
                "data": {"event-root-key-hex": base64.b64encode(b"1" * 64).decode(),
                         "evidence-key-hex": base64.b64encode(b"2" * 64).decode()}}

    def test_secret_identity_records_only_uid_and_resource_version(self):
        with patch.object(task, "kube", return_value=json.dumps(self.secret())):
            self.assertEqual(task.secret_identity(), ("secret-uid", "rv-1"))

    def test_secret_key_shape_identity_and_rotation_metadata_rejected(self):
        for mutate in (lambda v: v["metadata"].pop("resourceVersion"), lambda v: v.update(type="Other"),
                       lambda v: v["metadata"].update(deletionTimestamp="now"),
                       lambda v: v["data"].update({"evidence-key-hex": v["data"]["event-root-key-hex"]}),
                       lambda v: v["data"].update({"evidence-key-hex": "invalid!"})):
            value = self.secret(); mutate(value)
            with patch.object(task, "kube", return_value=json.dumps(value)):
                with self.assertRaises((task.ownership.OwnershipError, ValueError)): task.secret_identity()

    def test_deploy_requires_exact_artifact_private_cwd_and_output_bytes(self):
        self.deploy_context()
        with patch.object(task.demo, "execute", side_effect=self.exports): task.deploy()
        for name in task.EXPORT_NAMES:
            self.assertEqual((self.state / task.EXPORT_DIRECTORY / name).read_bytes(), (self.root / "receipts" / name).read_bytes())

    def test_deploy_refuses_existing_export_before_package_effects(self):
        self.deploy_context(); (self.state / task.EXPORT_DIRECTORY).mkdir(mode=0o700)
        with patch.object(task.demo, "execute") as run:
            with self.assertRaises(FileExistsError): task.deploy()
        run.assert_not_called()

    def test_deploy_missing_peat_or_secret_stops_before_export(self):
        self.deploy_context()
        with patch.object(task.packages, "crd_contract", side_effect=task.ownership.OwnershipError("no Peat")), patch.object(task.demo, "execute") as run:
            with self.assertRaises(task.ownership.OwnershipError): task.deploy()
        self.assertFalse((self.state / task.EXPORT_DIRECTORY).exists()); run.assert_not_called()

    def test_deploy_same_uid_secret_rotation_fails(self):
        self.deploy_context()
        with patch.object(task, "secret_identity", side_effect=[("same", "rv1"), ("same", "rv2")]), patch.object(task.demo, "execute", side_effect=self.exports):
            with self.assertRaises(task.ownership.OwnershipError): task.deploy()

    def test_deploy_missing_changed_or_linked_exports_fail(self):
        self.deploy_context()
        for fault in ("missing", "changed", "symlink"):
            with self.subTest(fault=fault):
                destination = self.state / task.EXPORT_DIRECTORY
                if destination.exists():
                    for p in destination.iterdir(): p.unlink()
                    destination.rmdir()
                def emit(*args, **kwargs):
                    self.exports(*args, **kwargs)
                    path = destination / task.EXPORT_NAMES[0]
                    if fault == "missing": path.unlink()
                    elif fault == "changed": path.write_text("wrong")
                    else:
                        path.unlink(); path.symlink_to(self.root / "receipts" / task.EXPORT_NAMES[0])
                with patch.object(task.demo, "execute", side_effect=emit):
                    with self.assertRaises(task.ownership.OwnershipError): task.deploy()

    def test_clean_has_fixed_five_app_allowlist_and_preserves_dcp(self):
        expected = ("namespace-uid", [("evidence", "pvc-uid")])
        calls = []
        with patch.object(task, "dcp_storage_identity", return_value=expected), patch.object(task.packages, "APPS", ("defensive-control-plane", "other")), patch.object(task, "kube", side_effect=lambda *a, **k: calls.append(a) or "exists"):
            task.clean()
        deletes = [args for args in calls if args[0] == "delete"]
        self.assertEqual({a[2] for a in deletes if a[1] == "namespace"}, {"szl-" + a for a in task.CLEAN_APPS})
        self.assertTrue(all(task.DCP not in args and "szl-system" not in args for args in deletes))

    def test_clean_changed_dcp_pvc_or_command_failure_does_not_pass(self):
        with patch.object(task, "dcp_storage_identity", side_effect=[("uid", [("pvc", "before")]), ("uid", [("pvc", "after")])]), patch.object(task, "kube", return_value=""):
            with self.assertRaises(task.ownership.OwnershipError): task.clean()
        with patch.object(task, "dcp_storage_identity", return_value=None), patch.object(task, "kube", side_effect=["exists", task.ownership.OwnershipError("delete failed")]) as run:
            with self.assertRaises(task.ownership.OwnershipError): task.clean()
        self.assertEqual(run.call_count, 2)

    def test_doctrine_requires_live_bytes_and_stable_pod_no_fallback(self):
        value = {"metadata": {"name": "pod", "uid": "pod-uid"}}
        with patch.object(task, "pod", return_value=value), patch.object(task, "kube", side_effect=task.ownership.OwnershipError("missing live receipt")), patch.object(task.source_checksums, "canonical_bytes") as local:
            with self.assertRaises(task.ownership.OwnershipError): task.doctrine()
        local.assert_not_called()
        body = (self.root / "receipts/doctrine-pin.yaml").read_text()
        with patch.object(task, "pod", return_value=value), patch.object(task, "kube", return_value=body): task.doctrine()
        with patch.object(task, "pod", return_value=value), patch.object(task, "kube", return_value="wrong"):
            with self.assertRaises(task.ownership.OwnershipError): task.doctrine()
        with patch.object(task, "pod", side_effect=[value, {"metadata": {"uid": "replacement"}}]), patch.object(task, "kube", return_value=body):
            with self.assertRaises(task.ownership.OwnershipError): task.doctrine()

    def test_validate_rollout_failure_cannot_proceed_to_runtime(self):
        with patch.object(task.packages, "manifests", return_value=[]), patch.object(task.packages, "wait_packages") as wait, patch.object(task.demo, "execute", side_effect=task.ownership.OwnershipError("rollout")), patch.object(task, "pod") as pod:
            with self.assertRaises(task.ownership.OwnershipError): task.validate()
        wait.assert_called_once(); pod.assert_not_called()

    def test_validate_digest_runtime_command_and_pod_replacement(self):
        value = {"metadata": {"name": "dcp", "uid": "uid"}, "status": {"containerStatuses": [{"name": "defensive-control-plane", "ready": True, "imageID": "image@" + task.DCP_DIGEST}]}}
        with patch.object(task.packages, "manifests", return_value=[]), patch.object(task.packages, "wait_packages"), patch.object(task.demo, "execute"), patch.object(task, "pod", return_value=value), patch.object(task, "kube") as kube:
            task.validate(); args = kube.call_args.args
            self.assertEqual(args[-3:], ("python", "-c", task.DCP_PROBE)); self.assertNotIn("-i", args)
        bad = deepcopy(value); bad["status"]["containerStatuses"][0]["imageID"] = "wrong"
        with patch.object(task.packages, "manifests", return_value=[]), patch.object(task.packages, "wait_packages"), patch.object(task.demo, "execute"), patch.object(task, "pod", return_value=bad), patch.object(task, "kube") as kube:
            with self.assertRaises(task.ownership.OwnershipError): task.validate()
        kube.assert_not_called()

    def test_main_selects_context_and_preflights_every_mutation(self):
        for action in ("bootstrap", "deploy", "clean"):
            events = []
            with patch.object(sys, "argv", ["local_tasks.py", action, "--state-dir", str(self.state)]), patch.object(task.demo, "select_context", side_effect=lambda p: events.append("context")), patch.object(task.demo, "preflight", side_effect=lambda: events.append("preflight")), patch.object(task, action, side_effect=lambda: events.append("action")):
                self.assertEqual(task.main(), 0)
            self.assertEqual(events, ["context", "preflight", "action"])

    def test_main_failure_output_never_includes_secret_body(self):
        stream = io.StringIO()
        with patch.object(sys, "argv", ["local_tasks.py", "validate-secrets"]), patch.object(task.demo, "select_context"), patch.object(task, "secret_identity", side_effect=ValueError("private fixture must remain withheld")), redirect_stderr(stream):
            self.assertEqual(task.main(), 1)
        self.assertNotIn("private fixture", stream.getvalue())


class TaskSourceContract(unittest.TestCase):
    def test_task_graph_uses_guarded_delegates(self):
        definition = yaml.safe_load((ROOT / "tasks.yaml").read_text())
        self.assertNotIn("includes", definition)
        entries = {task["name"]: task for task in definition["tasks"]}
        self.assertEqual(len(entries), len(definition["tasks"]))
        for task in entries.values():
            for action in task["actions"]:
                if "task" in action: self.assertIn(action["task"], entries)
                else:
                    self.assertNotRegex(action["cmd"], r"(?m)^\s*(kubectl|k3d|uds zarf|rm )")
        self.assertEqual(entries["cluster-up"]["actions"], [{"cmd": "python3 scripts/local_demo.py create"}])
        self.assertEqual(entries["clean"]["actions"], [{"cmd": "python3 scripts/local_tasks.py clean"}])
        self.assertEqual(entries["build-with-sbom"]["actions"], [{"task": "build"}])

    def test_client_file_export_contract_is_exact_and_rejects_old_absolute_targets(self):
        with patch.object(task, "ROOT", ROOT): task.export_contract()
        definition = yaml.safe_load((ROOT / "zarf.yaml").read_text())
        for component in definition["components"]:
            for entry in component.get("files", []): entry["target"] = "/var/szl/receipts/" + Path(entry["target"]).name
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / "zarf.yaml").write_text(yaml.safe_dump(definition))
            with patch.object(task, "ROOT", root):
                with self.assertRaises(task.ownership.OwnershipError): task.export_contract()


if __name__ == "__main__":
    unittest.main()
