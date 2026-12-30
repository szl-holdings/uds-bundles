"""Failure-injection contracts for public work and private-image admission."""
from __future__ import annotations

import itertools
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


class SmokeIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        path = Path(os.environ.get("FLEET_SMOKE_WORKFLOW", ROOT.parent / ".github/workflows/fleet-overlay-smoke.yml"))
        self.jobs = yaml.safe_load(path.read_text())["jobs"]

    def test_public_checks_do_not_depend_on_private_proof(self) -> None:
        public = self.jobs["public-smoke"]
        self.assertEqual(public["needs"], "preflight")
        self.assertNotIn("if", public)
        self.assertNotIn("secrets.", yaml.safe_dump(public))
        names = {step["name"] for step in public["steps"]}
        self.assertLessEqual({"Create k3d cluster", "Validate committed modeled receipt chain",
                              "Exercise receipt generator without changing committed artifacts"}, names)

    def test_existing_required_context_is_an_unconditional_aggregate(self) -> None:
        gate = self.jobs["k3d-smoke"]
        self.assertEqual(gate["name"], "k3d Smoke — public structural cluster")
        self.assertEqual(gate["if"], "always()")
        self.assertEqual(set(gate["needs"]), {"preflight", "public-smoke", "private-dcp-proof"})
        self.assertFalse(gate.get("continue-on-error", False))
        self.assertEqual(gate["steps"][0]["env"], {
            "PREFLIGHT_RESULT": "${{ needs.preflight.result }}",
            "PUBLIC_RESULT": "${{ needs.public-smoke.result }}",
            "PRIVATE_RESULT": "${{ needs.private-dcp-proof.result }}",
        })

    def test_actual_gate_shell_fails_every_non_success_combination(self) -> None:
        gate = self.jobs["k3d-smoke"]
        script = gate["steps"][0]["run"]
        outcomes = ("success", "failure", "cancelled", "skipped")
        for preflight, public, private in itertools.product(outcomes, repeat=3):
            with self.subTest(preflight=preflight, public=public, private=private):
                result = subprocess.run(["bash", "-e", "-c", script], env={
                    **os.environ, "PREFLIGHT_RESULT": preflight,
                    "PUBLIC_RESULT": public, "PRIVATE_RESULT": private,
                }, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode == 0, preflight == public == private == "success")

    def test_private_stages_remain_gating(self) -> None:
        private = self.jobs["private-dcp-proof"]
        self.assertEqual(private["needs"], "preflight")
        self.assertFalse(private.get("continue-on-error", False))
        names = {step["name"]: step for step in private["steps"]}
        for name in ("Detect private DCP pull credentials", "Log in to GHCR for the private DCP image",
                     "Pull and self-smoke the exact DCP image", "Deploy-shape proof — build the fleet Zarf package"):
            self.assertFalse(names[name].get("continue-on-error", False), name)
        self.assertIn("--network none", names["Pull and self-smoke the exact DCP image"]["run"])
        self.assertIn("--read-only", names["Pull and self-smoke the exact DCP image"]["run"])

    def test_actual_credential_check_preserves_trusted_failure_and_fork_unavailability(self) -> None:
        private = self.jobs["private-dcp-proof"]
        check = next(step for step in private["steps"] if step.get("id") == "dcp-credentials")
        self.assertIn("github.actor != 'dependabot[bot]'", check["env"]["TRUSTED_EVENT"])
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", check["env"]["TRUSTED_EVENT"])
        cases = [("true", "", "", False, ""), ("true", "fixture", "", False, ""),
                 ("true", "fixture", "fixture", True, "available=true"),
                 ("false", "", "", True, "available=false")]
        for trusted, username, token, success, output in cases:
            with self.subTest(trusted=trusted, has_username=bool(username), has_token=bool(token)), tempfile.TemporaryDirectory() as tmp:
                destination = Path(tmp) / "output"
                result = subprocess.run(["bash", "-e", "-c", check["run"]], env={
                    **os.environ, "TRUSTED_EVENT": trusted, "DCP_PULL_USERNAME": username,
                    "DCP_PULL_TOKEN": token, "GITHUB_OUTPUT": str(destination),
                }, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode == 0, success)
                self.assertEqual(destination.read_text().strip() if destination.exists() else "", output)


if __name__ == "__main__":
    unittest.main()
