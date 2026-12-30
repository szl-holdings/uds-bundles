"""Failure injection for ownership checks; no Docker/Kubernetes calls are made."""
from __future__ import annotations

import copy
import importlib.util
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
SPEC = importlib.util.spec_from_file_location("ci_cluster", ROOT / "scripts/ci_cluster.py")
cluster = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cluster)


class ClusterOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.name = "szl-smoke-1234-2"
        self.network_name = f"k3d-{self.name}"
        self.kubeconfig = self.directory / f"{self.name}.yaml"
        self.receipt = self.directory / f"{self.name}.ownership.json"
        self.environment = {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "1234", "GITHUB_RUN_ATTEMPT": "2",
                            "RUNNER_TEMP": str(self.directory), "CLUSTER_NAME": self.name,
                            "KUBECONFIG": str(self.kubeconfig)}
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, self.environment).start()
        self.calls = []
        self.context = "default"
        self.daemon = "fixture-daemon"
        self.current_context = f"k3d-{self.name}"
        self.existing = None
        self.fail_create = False
        self.created = False
        self.extra_volume = False
        self.cleanup_residue = None
        self.ids = ["a" * 64, "b" * 64]
        self.network = {"Name": self.network_name, "Id": "c" * 64, "Driver": "bridge",
                        "Labels": {"app": "k3d"}, "Containers": {item: {} for item in self.ids}}
        self.volume = {"Name": f"{self.network_name}-images", "Labels": {"app": "k3d", "k3d.cluster": self.name},
                       "CreatedAt": "2026-12-29T00:00:00Z", "Driver": "local", "Mountpoint": "/fixture"}
        self.containers = []
        for identifier, suffix in zip(self.ids, ("server-0", "serverlb")):
            self.containers.append({"Id": identifier, "Name": f"/{self.network_name}-{suffix}",
                "Config": {"Labels": {"app": "k3d", "k3d.cluster": self.name,
                    "k3d.cluster.network": self.network_name, "k3d.cluster.network.id": self.network["Id"],
                    "k3d.cluster.network.external": "false", "k3d.cluster.imageVolume": self.volume["Name"]}},
                "NetworkSettings": {"Networks": {self.network_name: {"NetworkID": self.network["Id"]}}}})
        patch.object(cluster, "run", side_effect=self.fake_run).start()

    def fake_run(self, *args, **kwargs):
        self.calls.append(args)
        if args[:3] == ("k3d", "cluster", "list"):
            return json.dumps([{"name": self.name}] if self.existing == "cluster" else [])
        if args[:3] == ("docker", "network", "ls"):
            if "--no-trunc" in args:
                if self.existing == "network-id":
                    return f"{self.network['Id']} renamed-network"
                if self.existing == "network" or self.created:
                    return f"{self.network['Id']} {self.network_name}"
                return ""
            return self.network_name if self.existing == "network" or self.created else ""
        if args[:3] == ("docker", "volume", "ls"):
            if "--filter" in args:
                volumes = [f"{self.network_name}-images"] if self.created else []
                if self.extra_volume or self.existing == "labeled-volume":
                    volumes.append("unrelated-name-with-cluster-label")
                return "\n".join(volumes)
            return self.volume["Name"] if self.existing == "volume" or self.created else ""
        if args[:3] == ("docker", "ps", "-a"):
            return f"{self.network_name}-server-0" if self.existing == "container" or self.created else ""
        if args == ("docker", "context", "show"):
            return self.context
        if args[:3] == ("docker", "context", "inspect"):
            return '{"Host":"unix:///fixture/docker.sock"}'
        if args[:2] == ("docker", "info"):
            return self.daemon
        if args[:3] == ("k3d", "cluster", "create"):
            if self.fail_create:
                raise cluster.OwnershipError("injected create failure")
            self.created = True
            return "created"
        if args[:3] == ("k3d", "kubeconfig", "get"):
            return "synthetic kubeconfig\n"
        if args == ("kubectl", "config", "current-context"):
            return self.current_context
        if args[:3] == ("docker", "network", "inspect"):
            return json.dumps([self.network])
        if args[:3] == ("docker", "ps", "-aq"):
            return "\n".join(self.ids) if self.created or self.existing == "container-id" else ""
        if args[:3] == ("docker", "container", "inspect"):
            return json.dumps(self.containers)
        if args[:3] == ("docker", "volume", "inspect"):
            return json.dumps([self.volume])
        if args[:3] == ("k3d", "cluster", "delete"):
            self.created = False
            self.existing = self.cleanup_residue
            return "deleted"
        raise AssertionError(f"Unexpected command {args}")

    def mutations(self):
        return [call for call in self.calls if call[:3] in
                (("k3d", "cluster", "create"), ("k3d", "cluster", "delete"))]

    def test_create_uses_verified_linux_amd64_image_digest(self):
        evidence = json.loads((ROOT / "docs/K3S_IMAGE_PROVENANCE.json").read_text())
        self.assertEqual(evidence["platform"], {"architecture": "amd64", "os": "linux"})
        self.assertEqual(evidence["layer_downloads"], 0)
        expected = evidence["repository"] + ":" + evidence["tag"] + "@" + evidence["amd64_manifest_digest"]
        self.assertRegex(evidence["amd64_manifest_digest"], r"^sha256:[0-9a-f]{64}$")
        cluster.create()
        command = next(args for args in self.calls if args[:3] == ("k3d", "cluster", "create"))
        self.assertEqual(command.count("--image"), 1)
        self.assertEqual(command[command.index("--image") + 1], expected)

    def test_success_records_exact_identity_then_guards_and_deletes_only_owned_name(self):
        cluster.create()
        recorded = json.loads(self.receipt.read_text())
        self.assertEqual(recorded["containers"], self.ids)
        self.assertEqual(recorded["network_id"], self.network["Id"])
        self.assertEqual(self.kubeconfig.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        create_call = self.mutations()[0]
        self.assertIn("--kubeconfig-update-default=false", create_call)
        self.assertIn("--kubeconfig-switch-context=false", create_call)
        cluster.guard()
        cluster.delete()
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.mutations()[-1], ("k3d", "cluster", "delete", self.name))
        self.assertFalse(any("prune" in call for call in self.calls))

    def test_existing_cluster_network_container_or_volume_prevents_creation(self):
        for kind in ("cluster", "network", "container", "volume", "labeled-volume"):
            with self.subTest(kind=kind):
                self.existing = kind
                self.calls.clear()
                with self.assertRaises(cluster.OwnershipError):
                    cluster.create()
                self.assertEqual(self.mutations(), [])
                self.assertFalse(self.receipt.exists())

    def test_failed_creation_never_authorizes_cleanup(self):
        self.fail_create = True
        with self.assertRaises(cluster.OwnershipError):
            cluster.create()
        self.assertFalse(self.receipt.exists())
        self.calls.clear()
        cluster.delete()
        self.assertEqual(self.calls, [])

    def test_existing_file_and_dangling_symlink_state_is_never_overwritten(self):
        for path in (self.receipt, self.kubeconfig):
            for symlink in (False, True):
                with self.subTest(path=path.name, symlink=symlink):
                    if symlink:
                        path.symlink_to(self.directory / "missing")
                    else:
                        path.write_text("existing")
                    self.calls.clear()
                    with self.assertRaises(cluster.OwnershipError):
                        cluster.create()
                    self.assertEqual(self.calls, [])
                    path.unlink()

    def test_invalid_run_scope_stops_before_any_command(self):
        for key, value in (("GITHUB_ACTIONS", "false"), ("GITHUB_RUN_ID", "1;touch /tmp/no"),
                           ("GITHUB_RUN_ID", "1" * 21), ("GITHUB_RUN_ATTEMPT", "0"),
                           ("CLUSTER_NAME", "production"), ("KUBECONFIG", "/tmp/shared.yaml"),
                           ("RUNNER_TEMP", "relative")):
            with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}):
                self.calls.clear()
                with self.assertRaises(cluster.OwnershipError):
                    cluster.create()
                self.assertEqual(self.calls, [])

    def test_context_daemon_environment_and_kubeconfig_replacement_block_deletion(self):
        cluster.create()
        for target, value in (("context", "production"), ("daemon", "replacement"),
                              ("current_context", "production")):
            original = getattr(self, target)
            setattr(self, target, value)
            self.calls.clear()
            with self.subTest(target=target), self.assertRaises(cluster.OwnershipError):
                cluster.delete()
            self.assertEqual(self.mutations(), [])
            setattr(self, target, original)
        with patch.dict(os.environ, {"DOCKER_CONFIG": "/another/config"}):
            with self.assertRaises(cluster.OwnershipError):
                cluster.delete()
        self.kubeconfig.write_text("changed endpoint or CA")
        self.calls.clear()
        with self.assertRaises(cluster.OwnershipError):
            cluster.delete()
        self.assertEqual(self.mutations(), [])

    def test_resource_identity_or_membership_change_blocks_guard_and_cleanup(self):
        cluster.create()
        original = copy.deepcopy((self.network, self.containers, self.volume, self.ids))
        changes = (
            lambda: self.network.update(Id="d" * 64),
            lambda: self.network["Containers"].update({"e" * 64: {}}),
            lambda: self.network.update(Labels={}),
            lambda: self.containers[0]["Config"]["Labels"].update({"k3d.cluster": "other"}),
            lambda: self.containers[1]["Config"]["Labels"].update({"k3d.cluster.network.external": "true"}),
            lambda: self.containers[0]["Config"]["Labels"].update({"k3d.cluster.imageVolume": "other"}),
            lambda: self.containers[0]["NetworkSettings"]["Networks"].update({"other": {}}),
            lambda: self.containers[0].update(Id="f" * 64),
            lambda: self.ids.append("f" * 64),
            lambda: self.volume["Labels"].update({"k3d.cluster": "other"}),
            lambda: self.volume.update(CreatedAt="later"),
        )
        for index, mutate in enumerate(changes):
            with self.subTest(case=index):
                mutate()
                self.calls.clear()
                with self.assertRaises(cluster.OwnershipError):
                    cluster.guard()
                with self.assertRaises(cluster.OwnershipError):
                    cluster.delete()
                self.assertEqual(self.mutations(), [])
                self.network, self.containers, self.volume, self.ids = copy.deepcopy(original)

    def test_bad_initial_ownership_never_creates_receipt(self):
        self.network["Containers"]["f" * 64] = {}
        with self.assertRaises(cluster.OwnershipError):
            cluster.create()
        self.assertFalse(self.receipt.exists())
        self.calls.clear()
        cluster.delete()
        self.assertEqual(self.calls, [])

    def test_extra_labeled_volume_is_not_deleted(self):
        cluster.create()
        self.extra_volume = True
        self.calls.clear()
        with self.assertRaises(cluster.OwnershipError):
            cluster.delete()
        self.assertEqual(self.mutations(), [])

    def test_k3d_zero_exit_with_residue_keeps_receipt_and_fails_cleanup(self):
        for residue in ("container", "container-id", "network", "network-id", "volume", "labeled-volume"):
            with self.subTest(residue=residue):
                cluster.create()
                self.cleanup_residue = residue
                with self.assertRaises(cluster.OwnershipError):
                    cluster.delete()
                self.assertTrue(self.receipt.exists())
                self.receipt.unlink()
                self.kubeconfig.unlink()
                self.existing = None
                self.cleanup_residue = None

    def test_missing_or_symlink_receipt_never_allows_mutation(self):
        with self.assertRaises(cluster.OwnershipError):
            cluster.guard()
        self.receipt.symlink_to(self.directory / "missing")
        self.calls.clear()
        with self.assertRaises(cluster.OwnershipError):
            cluster.delete()
        self.assertEqual(self.calls, [])


class WorkflowOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())
        self.steps = self.workflow["jobs"]["public-smoke"]["steps"]

    def test_workflow_uses_unique_name_and_never_prunes_other_clusters(self):
        self.assertEqual(self.workflow["env"]["CLUSTER_NAME"],
                         "szl-smoke-${{ github.run_id }}-${{ github.run_attempt }}")
        cleanup = next(step for step in self.steps if step["name"] == "Tear down cluster")
        self.assertEqual(cleanup["run"], "python3 scripts/ci_cluster.py delete")
        self.assertNotIn("continue-on-error", cleanup)
        self.assertNotIn("volume prune", yaml.safe_dump(self.steps))

    def test_every_cluster_effect_and_diagnostic_requires_ownership_first(self):
        for step in self.steps:
            script = step.get("run", "")
            if any(fragment in script for fragment in ("kubectl ", "uds zarf init", "uds zarf package deploy")):
                with self.subTest(step=step["name"]):
                    if step.get("id") == "uds-core":
                        lines = [line.strip() for line in script.splitlines()]
                        effects = [i for i, line in enumerate(lines) if line.startswith("uds zarf package deploy")]
                        self.assertEqual(len(effects), 1)
                        self.assertEqual(lines[effects[0] - 1], "python3 scripts/ci_cluster.py guard")
                    else:
                        self.assertEqual(script.splitlines()[0], "python3 scripts/ci_cluster.py guard")
        diagnostic = next(step for step in self.steps if step["name"] == "Capture bootstrap failure diagnostics")
        self.assertLessEqual(diagnostic["timeout-minutes"], 3)
        for resource in ("services", "endpointslices.discovery.k8s.io", "deployments,daemonsets"):
            self.assertIn(f"get {resource} -A -o wide", diagnostic["run"])
        self.assertNotIn("get secrets", diagnostic["run"].lower())
        self.assertNotIn("get configmaps", diagnostic["run"].lower())

    def test_actual_step_shell_stops_before_cluster_tool_when_guard_rejects(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            guard = directory / "python3"
            guard.write_text(f'#!{sys.executable}\n' + '''import os, sys
if sys.argv[1:2] == ["scripts/ci_core_artifacts.py"]:
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
sys.exit(42)
''')
            guard.chmod(0o755)
            log = directory / "effects"
            for name in ("kubectl", "uds"):
                tool = directory / name
                tool.write_text('#!/bin/sh\nprintf "effect\\n" >> "$EFFECT_LOG"\n')
                tool.chmod(0o755)
            for step in self.steps:
                script = step.get("run", "")
                if "python3 scripts/ci_cluster.py guard" in script:
                    with self.subTest(step=step["name"]):
                        result = subprocess.run(["bash", "-e", "-c", script], cwd=ROOT,
                            env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}",
                                 "EFFECT_LOG": str(log)}, capture_output=True, text=True, timeout=5)
                        self.assertEqual(result.returncode, 42)
                        self.assertFalse(log.exists())


if __name__ == "__main__":
    unittest.main()
