"""No downloaded byte is executed or placed on PATH before verification."""
import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("install_ci_tool", ROOT / "scripts/install_ci_tool.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class ToolInstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve()
        self.output = self.folder / "github-path"
        self.output.touch()
        self.content = b"independent inert test fixture"
        self.pins = {"k3d": {"version": "5.8.3", "url": "https://example.invalid/tool",
            "size": len(self.content), "sha256": hashlib.sha256(self.content).hexdigest()}}
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {
            "GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "31", "GITHUB_RUN_ATTEMPT": "2",
            "RUNNER_TEMP": str(self.folder), "GITHUB_PATH": str(self.output)}))
        self.stack.enter_context(patch.object(installer.platform, "system", return_value="Linux"))
        self.stack.enter_context(patch.object(installer.platform, "machine", return_value="x86_64"))
        self.stack.enter_context(patch.object(installer, "TOOLS", self.pins))
        self.directory = self.folder / "fleet-tool-31-2-k3d"

    def test_verified_bytes_execute_before_path_registration(self):
        def execute(args, **kwargs):
            target = Path(args[0])
            self.assertEqual(target.read_bytes(), self.content)
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)
            self.assertEqual(args[1:], ["version"])
            self.assertEqual(self.output.read_text(), "")
            self.assertEqual(kwargs, {"check": True, "capture_output": True, "timeout": 15})
        with patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(self.content)) as download, \
             patch.object(installer.subprocess, "run", side_effect=execute) as executed:
            self.assertEqual(installer.install("k3d"), self.directory / "k3d")
        download.assert_called_once_with(self.pins["k3d"]["url"], timeout=60)
        executed.assert_called_once()
        self.assertEqual(self.output.read_text(), str(self.directory) + "\n")

    def test_changed_or_truncated_or_oversized_bytes_never_execute(self):
        for content in (b"X" * len(self.content), self.content[:-1], self.content + b"X"):
            with self.subTest(length=len(content)), tempfile.TemporaryDirectory() as folder, \
                 patch.dict(os.environ, {"RUNNER_TEMP": str(Path(folder).resolve())}), \
                 patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(content)), \
                 patch.object(installer.subprocess, "run") as executed:
                with self.assertRaises(installer.ToolError):
                    installer.install("k3d")
                executed.assert_not_called()
                self.assertEqual(self.output.read_text(), "")

    def test_existing_directory_is_not_adopted(self):
        self.directory.mkdir()
        (self.directory / "owned-by-other").write_text("preserved")
        with patch.object(installer.urllib.request, "urlopen") as download, \
             patch.object(installer.subprocess, "run") as executed, self.assertRaises(FileExistsError):
            installer.install("k3d")
        download.assert_not_called()
        executed.assert_not_called()
        self.assertEqual((self.directory / "owned-by-other").read_text(), "preserved")

    def test_missing_runner_identity_wrong_platform_and_linked_output_fail_before_download(self):
        cases = ({"GITHUB_ACTIONS": "false"}, {"GITHUB_RUN_ID": "../31"},
                 {"GITHUB_RUN_ATTEMPT": "0"}, {"RUNNER_TEMP": "relative"})
        with patch.object(installer.urllib.request, "urlopen") as download:
            for env in cases:
                with self.subTest(env=env), patch.dict(os.environ, env), self.assertRaises(installer.ToolError):
                    installer.install("k3d")
            with patch.object(installer.platform, "machine", return_value="aarch64"), self.assertRaises(installer.ToolError):
                installer.install("k3d")
            link = self.folder / "linked-path"
            link.symlink_to(self.output)
            with patch.dict(os.environ, {"GITHUB_PATH": str(link)}), self.assertRaises(installer.ToolError):
                installer.install("k3d")
        download.assert_not_called()

    def test_download_and_version_failure_do_not_register_path(self):
        with patch.object(installer.urllib.request, "urlopen", side_effect=urllib.error.URLError("synthetic")), \
             patch.object(installer.subprocess, "run") as executed, self.assertRaises(urllib.error.URLError):
            installer.install("k3d")
        executed.assert_not_called()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"RUNNER_TEMP": str(Path(folder).resolve())}), \
             patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(self.content)), \
             patch.object(installer.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "fixture")), \
             self.assertRaises(subprocess.CalledProcessError):
            installer.install("k3d")
        self.assertEqual(self.output.read_text(), "")

    def test_failure_messages_redact_network_payloads(self):
        output = io.StringIO()
        with patch.object(installer, "install", side_effect=urllib.error.URLError("synthetic-private-body")), \
             patch.object(sys, "argv", ["install_ci_tool.py", "k3d"]), contextlib.redirect_stdout(output):
            self.assertEqual(installer.main(), 1)
        self.assertNotIn("synthetic-private-body", output.getvalue())


class ToolWorkflowTests(unittest.TestCase):
    def test_both_jobs_install_pinned_tools_before_use_without_system_writes(self):
        workflow = yaml.safe_load((ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml").read_text())
        self.assertEqual(workflow["env"]["K3D_VERSION"], installer.TOOLS["k3d"]["version"])
        self.assertEqual(workflow["env"]["UDS_VERSION"], installer.TOOLS["uds"]["version"])
        for job_name in ("public-smoke", "private-dcp-proof"):
            steps = workflow["jobs"][job_name]["steps"]
            setup = [s for s in steps if s.get("run", "").startswith("python3 scripts/install_ci_tool.py")]
            tools = [s["run"].split()[-1] for s in setup]
            self.assertEqual(tools, ["k3d", "uds"] if job_name == "public-smoke" else ["uds"])
            for step in setup:
                self.assertEqual(step["timeout-minutes"], 5)
                self.assertFalse(step.get("continue-on-error", False))
            if job_name == "public-smoke":
                create = next(s for s in steps if s.get("id") == "create-cluster")
                self.assertTrue(all(steps.index(s) < steps.index(create) for s in setup))
            else:
                self.assertEqual(setup[0]["if"], "steps.dcp-credentials.outputs.available == 'true'")
            serialized = yaml.safe_dump(steps)
            self.assertNotIn("k3d/main/install.sh", serialized)
            self.assertNotIn("/usr/local/bin/uds", serialized)


if __name__ == "__main__":
    unittest.main()
