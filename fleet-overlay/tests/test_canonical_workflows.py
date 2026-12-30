"""Exercise active monorepo workflows and their real Fleet working directory."""
from copy import deepcopy
import fnmatch
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
WORKFLOWS = REPO / ".github/workflows"


def load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def check_layout(workflow, filename):
    if workflow.get("defaults", {}).get("run") != {"shell": "bash", "working-directory": "fleet-overlay"}:
        raise ValueError("Fleet shell steps must run in the maintained subtree")
    events = workflow.get("on", workflow.get(True, {}))
    for event in ("push", "pull_request"):
        config = events[event]
        if config.get("branches") != ["main"]:
            raise ValueError("Unexpected target branch")
        for changed in ("fleet-overlay/tests/new_contract.py", "fleet-overlay/configs/ci/new.yaml",
                        "fleet-overlay/Makefile", "fleet-overlay/uds-packages/a11oy.yaml",
                        ".github/workflows/" + filename):
            if not any(fnmatch.fnmatchcase(changed, p) for p in config.get("paths", [])):
                raise ValueError("Fleet source or its active workflow is uncovered")
    if "workflow_dispatch" not in events:
        raise ValueError("No explicit manual validation path")
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            if "working-directory" in step and step["working-directory"] != "fleet-overlay":
                raise ValueError("Step escapes Fleet subtree")
            if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                if any(not p.startswith("fleet-overlay/") for p in step["with"]["path"].splitlines()):
                    raise ValueError("Artifact action paths resolve at repository root")


class CanonicalWorkflows(unittest.TestCase):
    def test_aggregate_runs_without_checkout_and_preserves_failure_gate(self):
        workflow = load("fleet-overlay-smoke.yml")
        job = workflow["jobs"]["k3d-smoke"]
        self.assertFalse(any("checkout@" in s.get("uses", "") for s in job["steps"]))
        directory = job.get("defaults", {}).get("run", {}).get("working-directory",
                      workflow["defaults"]["run"]["working-directory"])
        with tempfile.TemporaryDirectory() as empty:
            working = Path(empty) / directory
            self.assertTrue(working.is_dir(), "Aggregate working directory must exist without checkout")
            script = job["steps"][0]["run"]
            for results, expected in ((["success"] * 3, 0), (["success", "failure", "success"], 1),
                                      (["success", "success", "skipped"], 1)):
                result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=working,
                    env={**os.environ, **dict(zip(("PREFLIGHT_RESULT", "PUBLIC_RESULT", "PRIVATE_RESULT"), results))},
                    capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, expected)
            self.assertFalse((Path(empty) / workflow["defaults"]["run"]["working-directory"]).exists(),
                             "Negative control must reproduce the inherited missing-directory defect")

    def test_root_workflows_cover_subtree_and_use_its_working_directory(self):
        for name in ("fleet-overlay-ci.yml", "fleet-overlay-smoke.yml"):
            with self.subTest(workflow=name):
                check_layout(load(name), name)
        self.assertFalse((ROOT / ".github").exists(), "Nested workflows must not masquerade as active CI")

    def test_missing_path_wrong_directory_and_artifact_path_are_rejected(self):
        baseline = load("fleet-overlay-smoke.yml")
        for mutate in (
            lambda w: w["defaults"]["run"].update({"working-directory": "."}),
            lambda w: w.get("on", w.get(True))["pull_request"].update({"paths": ["fleet-overlay/chart/**"]}),
            lambda w: next(s for s in w["jobs"]["public-smoke"]["steps"] if "upload-artifact@" in s.get("uses", ""))["with"].update({"path": "receipts/demo-receipts.jsonl"}),
        ):
            candidate = deepcopy(baseline)
            mutate(candidate)
            with self.assertRaises(ValueError):
                check_layout(candidate, "fleet-overlay-smoke.yml")

    def test_source_job_executes_tests_and_checksums_without_credentials(self):
        workflow = load("fleet-overlay-ci.yml")
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertNotIn("secrets.", yaml.safe_dump(workflow))
        job = workflow["jobs"]["contracts"]
        self.assertFalse(job.get("continue-on-error", False))
        steps = job["steps"]
        commands = [s["run"] for s in steps if "run" in s]
        self.assertIn("python3 -B -m unittest discover -s tests -v", commands)
        self.assertIn("python3 scripts/source_checksums.py check", commands)
        self.assertTrue(all(not s.get("continue-on-error", False) for s in steps))
        setup = next(s for s in steps if s.get("uses", "").startswith("azure/setup-helm@"))
        self.assertEqual(setup["with"]["version"], "v3.19.2")

    def test_preflight_checks_real_subtree_files(self):
        steps = load("fleet-overlay-smoke.yml")["jobs"]["preflight"]["steps"]
        command = next(s["run"] for s in steps if s["name"] == "Verify required files")
        result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", command], cwd=ROOT,
            env={**os.environ, "DOCTRINE_PIN": "749/14/163", "DOCTRINE_COMMIT": "c7c0ba17"},
            capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        with tempfile.TemporaryDirectory() as empty:
            result = subprocess.run(["bash", "-e", "-c", command], cwd=empty,
                capture_output=True, text=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)

    def test_yaml_dependency_setup_is_runner_local_for_both_consumers(self):
        for name, job_name in (("fleet-overlay-ci.yml", "contracts"), ("fleet-overlay-smoke.yml", "preflight")):
            steps = load(name)["jobs"][job_name]["steps"]
            setup = next(s for s in steps if "--require-hashes" in s.get("run", ""))
            script = setup["run"]
            self.assertIn('mkdir -m 700 "$dependency_path"', script)
            self.assertIn("--only-binary=:all: --no-deps --no-compile", script)
            self.assertIn('yaml.__version__ == "6.0.3"', script)
            self.assertIn('>> "$GITHUB_ENV"', script)
            self.assertLess(steps.index(setup), next(i for i, s in enumerate(steps)
                if "import yaml" in s.get("run", "") or "unittest discover" in s.get("run", "")))

    def test_receipt_generator_restores_monorepo_fixture_from_correct_directory(self):
        steps = load("fleet-overlay-smoke.yml")["jobs"]["public-smoke"]["steps"]
        script = next(s["run"] for s in steps if s["name"] == "Exercise receipt generator without changing committed artifacts")
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subtree = repo / "fleet-overlay"
            (subtree / "scripts").mkdir(parents=True)
            (subtree / "receipts").mkdir()
            for path in ("scripts/seed-receipts.py", "receipts/demo-receipts.jsonl", "receipts/demo-receipts-summary.md"):
                (subtree / path).write_bytes((ROOT / path).read_bytes())
            subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
            subprocess.run(["git", "add", "fleet-overlay"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"], cwd=repo, check=True, capture_output=True)
            result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=subtree,
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(subprocess.check_output(["git", "status", "--porcelain"], cwd=repo), b"")


if __name__ == "__main__":
    unittest.main()
