"""Exercise the actual Core CI shell without cluster or network effects."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_core_artifacts as artifacts
sys.path.pop(0)
WORKFLOW = ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml"


class CoreArtifactPinTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(WORKFLOW.read_text())
        self.step = next(x for x in self.workflow["jobs"]["public-smoke"]["steps"] if x.get("id") == "uds-core")
        self.artifacts = json.loads((ROOT / "configs/ci/core-artifacts.json").read_text())["packages"]

    def run_shell(self, failure="", architecture="x86_64"):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            trace = folder / "trace.jsonl"
            launcher = """#!/usr/bin/env python3
import json, os, pathlib, sys
name=pathlib.Path(sys.argv[0]).name
with open(os.environ['CORE_TEST_TRACE'],'a') as f: f.write(json.dumps([name,*sys.argv[1:]])+'\\n')
if name=='uname': print(os.environ['CORE_TEST_ARCH']); sys.exit(0)
if name=='python3' and sys.argv[1]=='scripts/ci_core_artifacts.py':
    if os.environ['CORE_TEST_FAILURE']=='inventory': sys.exit(13)
    os.execv(sys.executable,[sys.executable,os.environ['CORE_TEST_READER'],*sys.argv[2:]])
calls=[json.loads(x) for x in pathlib.Path(os.environ['CORE_TEST_TRACE']).read_text().splitlines()]
uds=[x for x in calls if x[0]=='uds']
guards=[x for x in calls if x[:3]==['python3','scripts/ci_cluster.py','guard']]
failure=os.environ['CORE_TEST_FAILURE']
if name=='uds' and failure=='base' and len(uds)==1: sys.exit(17)
if name=='uds' and failure=='identity' and len(uds)==2: sys.exit(19)
if name=='python3' and sys.argv[1:]==['scripts/ci_cluster.py','guard']:
    if failure=='guard-first' and len(guards)==1: sys.exit(23)
    if failure=='guard-second' and len(guards)==2: sys.exit(29)
if name=='python3' and sys.argv[1:]==['scripts/ci_network.py','verify'] and failure=='network': sys.exit(31)
"""
            # Use the real interpreter in each stub to avoid PATH recursion.
            import sys
            launcher = launcher.replace("#!/usr/bin/env python3", "#!" + sys.executable, 1)
            for name in ("python3", "uds", "uname"):
                path = folder / name
                path.write_text(launcher)
                path.chmod(0o755)
            env = {**os.environ, **{k: str(v) for k, v in self.workflow["env"].items()},
                   "PATH": str(folder) + os.pathsep + os.environ["PATH"],
                   "CORE_TEST_READER": str(ROOT / "scripts/ci_core_artifacts.py"), "CORE_TEST_TRACE": str(trace), "CORE_TEST_FAILURE": failure, "CORE_TEST_ARCH": architecture}
            result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", self.step["run"]],
                                    cwd=folder, env=env, capture_output=True, text=True, timeout=10)
            return result, [json.loads(x) for x in trace.read_text().splitlines()]

    def test_pins_preserve_slim_and_full_scopes(self):
        for ref, item in zip(artifacts.slim_refs(), self.artifacts[:2]):
            self.assertEqual(ref, "oci://" + item["repository"] + "@" + item["amd64_manifest_digest"])
            self.assertRegex(item["amd64_manifest_digest"], r"^sha256:[0-9a-f]{64}$")
            self.assertEqual(item["package_platform"], {"architecture": "amd64", "os": "multi"})
            self.assertIs(item["package"]["signed"], False)
        bundle = yaml.safe_load((ROOT / "uds-bundle.yaml").read_text())
        core = next(x for x in bundle["packages"] if x["name"] == "core")
        self.assertEqual(core["repository"], self.artifacts[2]["repository"])
        self.assertEqual(core["ref"], "1.5.0-upstream@" + self.artifacts[2]["index_digest"])
        self.assertEqual({x["name"] for x in bundle["packages"]}, {"core", "szl-fleet-overlay"})

    def test_actual_shell_uses_exact_artifacts_and_guard_before_each_effect(self):
        result, calls = self.run_shell()
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = [["uname", "-m"], ["python3", "scripts/ci_core_artifacts.py", "slim", "amd64"]]
        for artifact in self.artifacts[:2]:
            expected += [["python3", "scripts/ci_cluster.py", "guard"],
                         ["uds", "zarf", "package", "deploy", "oci://" + artifact["repository"] + "@" + artifact["amd64_manifest_digest"],
                          "--architecture", "amd64", "--confirm", "--log-level", "warn"]]
        expected += [["python3", "scripts/ci_network.py", "verify"]]
        self.assertEqual(calls, expected)

    def test_unsupported_architecture_stops_before_guard_or_deploy(self):
        result, calls = self.run_shell(architecture="aarch64")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [["uname", "-m"]])

    def test_actual_shell_is_fail_stop_without_retry_or_scope_expansion(self):
        for failure, count, code in (("inventory", 0, 13), ("guard-first", 0, 23), ("base", 1, 17),
                                     ("guard-second", 1, 29), ("identity", 2, 19), ("network", 2, 31)):
            with self.subTest(failure=failure):
                result, calls = self.run_shell(failure=failure)
                self.assertEqual(result.returncode, code)
                self.assertEqual(len([x for x in calls if x[0] == "uds"]), count)
                if failure != "network":
                    self.assertNotIn(["python3", "scripts/ci_network.py", "verify"], calls)

    def test_full_reader_and_unsupported_architectures(self):
        item = self.artifacts[2]
        self.assertEqual(artifacts.full_ref(), "oci://" + item["repository"] + "@" + item["amd64_manifest_digest"])
        for arch in ("arm64", "x86_64", "", None):
            with self.subTest(architecture=arch), self.assertRaises(ValueError):
                artifacts.slim_refs(arch)
            with self.subTest(full_architecture=arch), self.assertRaises(ValueError):
                artifacts.full_ref(arch)

    def test_malformed_or_conflicting_inventory_fails_without_output(self):
        data = json.loads(artifacts.INVENTORY.read_text())
        mutations = [
            lambda x: x["packages"].pop(),
            lambda x: x["packages"].append(copy.deepcopy(x["packages"][0])),
            lambda x: x["packages"].__setitem__(1, copy.deepcopy(x["packages"][0])),
            lambda x: x["packages"][0].update(repository="ghcr.io/unreviewed/core-base"),
            lambda x: x["packages"][0].update(package_platform={"architecture": "arm64", "os": "multi"}),
            lambda x: x["packages"][0]["package"].update(version="latest"),
            lambda x: x["packages"][0]["package"].update(signed=True),
            lambda x: x["packages"][0]["package"].update(signed=0),
            lambda x: x["packages"][0].update(amd64_manifest_digest="1.5.0-upstream"),
            lambda x: x["packages"][0].update(config_digest="sha256:" + "a" * 63),
            lambda x: x["packages"].__setitem__(0, None),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inventory.json"
            for index, mutation in enumerate(mutations):
                changed = copy.deepcopy(data)
                mutation(changed)
                path.write_text(json.dumps(changed))
                with self.subTest(case=index), patch.object(artifacts, "INVENTORY", path), self.assertRaises(ValueError):
                    artifacts.slim_refs()
            for raw in ('{"packages":[],"packages":[]}', '{"x":NaN}', '[]', '{', " " * 65537):
                path.write_text(raw)
                with self.subTest(malformed=raw[:24]), patch.object(artifacts, "INVENTORY", path), self.assertRaises(ValueError):
                    artifacts.slim_refs()

    def test_cli_rejection_does_not_emit_partial_reference(self):
        for args in (("slim", "arm64"), ("other", "amd64"), ("slim",), ("full", "amd64", "extra")):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, str(ROOT / "scripts/ci_core_artifacts.py"), *args],
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "Core artifact inventory rejected\n")


if __name__ == "__main__":
    unittest.main()
