# Copyright 2026 SZL Holdings — SPDX-License-Identifier: Apache-2.0
"""Run the real Bash harness with isolated fake kind/helm/kubectl, never a cluster."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


HARNESS = Path(__file__).resolve().parents[3] / "airgap_test.sh"
HEALTHY = {
    "all_green": True,
    "mesh": {
        name: {"reachable": True, "status": 200}
        for name in ("amaru", "sentra", "killinchu", "rosie")
    },
}

# This bootstrap runs the exact python -c text passed by the real harness.
# Every urllib call is replaced before that text executes; the CLI stubs never
# call real kind, helm or kubectl and fail on unexpected commands.
BOOTSTRAP = """
import io, json, os, socket, urllib.error, urllib.request
case = json.loads(os.environ["A11OY_AIRGAP_CASE"])
def fake_urlopen(url, *, timeout):
    is_mesh = url.endswith("/api/a11oy/v1/mesh")
    if is_mesh:
        if timeout != 12:
            raise RuntimeError("mesh timeout must be explicit")
        error = case.get("mesh_error")
        if error == "timeout":
            raise TimeoutError("timed out")
        if error == "dns":
            raise urllib.error.URLError(socket.gaierror(-2, "name not known"))
        if error == "refusal":
            raise urllib.error.URLError(ConnectionRefusedError(111, "refused"))
        raw = case.get("raw", json.dumps(case.get("payload"))).encode()
        response = io.BytesIO(raw)
        response.status = case.get("http_status", 200)
        return response
    if timeout != 3:
        raise RuntimeError("health timeout must be explicit")
    response = io.BytesIO(b'{"status":"ok"}')
    failed = case.get("health_failure")
    response.status = 503 if failed and ("/" + failed + "/healthz") in url else 200
    return response
urllib.request.urlopen = fake_urlopen
"""

STUB = """
import json, os
from pathlib import Path
import subprocess, sys
name = Path(sys.argv[0]).name
args = sys.argv[1:]
if name in ("kind", "helm"):
    sys.exit(0)
if name != "kubectl" or not args:
    sys.exit(91)
if args[0] == "get":
    print("isolated-test-pod")
    sys.exit(0)
if args[0] in ("apply", "create", "rollout"):
    sys.exit(0)
if args[0] != "exec" or "-c" not in args:
    sys.exit(92)
code = args[args.index("-c") + 1]
case = json.loads(os.environ["A11OY_AIRGAP_CASE"])
if case.get("exec_failure") and "/v1/mesh" in code:
    sys.exit(93)
result = subprocess.run([sys.executable, "-c", BOOTSTRAP + "\\n" + code], timeout=5)
sys.exit(result.returncode)
"""


@pytest.fixture
def run_harness(tmp_path):
    bash = shutil.which("bash")
    assert bash is not None, "Run these focused tests on the Linux cloud host with Bash"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = "#!" + sys.executable + "\nBOOTSTRAP = " + repr(BOOTSTRAP) + "\n" + STUB
    for name in ("kind", "helm", "kubectl"):
        path = bindir / name
        path.write_text(script, encoding="utf-8")
        path.chmod(0o700)

    def run(case):
        # Minimal child environment: no credentials, kubeconfig or user shell configuration.
        env = {
            "PATH": str(bindir) + os.pathsep + os.defpath,
            "A11OY_AIRGAP_CASE": json.dumps(case),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        return subprocess.run(
            [bash, str(HARNESS)], cwd=tmp_path, env=env,
            text=True, capture_output=True, timeout=20,
        )

    return run


def test_harness_accepts_only_complete_healthy_mesh(run_harness):
    result = run_harness({"payload": HEALTHY})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "a11oy mesh: GREEN" in result.stdout
    assert "== RESULTS ==" in result.stdout


@pytest.mark.parametrize("error", ("timeout", "dns", "refusal"))
def test_harness_fails_on_mesh_transport_errors(run_harness, error):
    result = run_harness({"mesh_error": error})
    assert result.returncode != 0
    assert "a11oy mesh: RED" in result.stdout
    assert "mesh smoke FAILED" in result.stderr


@pytest.mark.parametrize(
    "variant",
    (
        "false_aggregate", "missing_peer", "empty_peers", "extra_peer",
        "unreachable", "bad_status", "missing_status", "string_status",
        "truthy_reachable", "truthy_aggregate", "peer_error",
        "null_peer", "null_mesh", "not_object",
    ),
)
def test_harness_rejects_partial_or_inconsistent_payloads(run_harness, variant):
    payload = copy.deepcopy(HEALTHY)
    if variant == "false_aggregate":
        payload["all_green"] = False
    elif variant == "missing_peer":
        del payload["mesh"]["rosie"]
    elif variant == "empty_peers":
        payload["mesh"] = {}
    elif variant == "extra_peer":
        payload["mesh"]["unexpected"] = {"reachable": True, "status": 200}
    elif variant == "unreachable":
        payload["mesh"]["rosie"]["reachable"] = False
    elif variant == "bad_status":
        payload["mesh"]["rosie"]["status"] = 503
    elif variant == "missing_status":
        del payload["mesh"]["rosie"]["status"]
    elif variant == "string_status":
        payload["mesh"]["rosie"]["status"] = "200"
    elif variant == "truthy_reachable":
        payload["mesh"]["rosie"]["reachable"] = 1
    elif variant == "truthy_aggregate":
        payload["all_green"] = "true"
    elif variant == "peer_error":
        payload["mesh"]["rosie"]["error"] = "timed out"
    elif variant == "null_peer":
        payload["mesh"]["rosie"] = None
    elif variant == "null_mesh":
        payload["mesh"] = None
    elif variant == "not_object":
        payload = []
    result = run_harness({"payload": payload})
    assert result.returncode != 0
    assert "a11oy mesh: RED" in result.stdout


@pytest.mark.parametrize(
    "case",
    (
        {"raw": "<html>not JSON</html>"},
        {"raw": "x" * 65537},
        {"http_status": 503, "payload": HEALTHY},
        {"exec_failure": True},
    ),
    ids=("html", "oversize", "http_503", "kubectl_exec_failure"),
)
def test_harness_rejects_invalid_responses_and_exec_failure(run_harness, case):
    result = run_harness(case)
    assert result.returncode != 0
    assert "a11oy mesh: RED" in result.stdout


def test_a_red_health_probe_cannot_be_overwritten_by_green_mesh(run_harness):
    result = run_harness({"payload": HEALTHY, "health_failure": "amaru"})
    assert result.returncode != 0
    assert "amaru: RED" in result.stdout
    assert "a11oy mesh: GREEN" in result.stdout
    assert "== RESULTS ==" in result.stdout
