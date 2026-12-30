#!/usr/bin/env python3
"""Explicit, owned Linux demo operations; never select an ambient kubeconfig."""
from __future__ import annotations

import argparse
from collections import Counter
import importlib.metadata
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid

import ci_cluster as ownership
from local_context import derive_local_context

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = ROOT / ".demo-state"
require = ownership.require


def verify_tools(names: tuple[str, ...]) -> None:
    from install_ci_tool import TOOLS
    for name in names:
        path = shutil.which(name)
        require(path is not None, "Required pinned local demo tool is missing")
        spec = TOOLS[name]
        digest = hashlib.sha256()
        with Path(path).open("rb") as source:
            require(os.fstat(source.fileno()).st_size == spec["size"], "Local tool size differs from pin")
            count = 0
            while block := source.read(1024 * 1024):
                count += len(block)
                require(count <= spec["size"], "Local tool exceeds pinned size")
                digest.update(block)
        require(count == spec["size"] and digest.hexdigest() == spec["sha256"],
                "Local tool bytes differ from reviewed Linux amd64 release")


def preflight() -> None:
    derive_local_context(b'{"version":1,"id":"00000000000000000000000000000000"}',
                         str(DEFAULT_STATE), platform.system(), platform.machine(),
                         os.environ.get("GITHUB_ACTIONS", ""))
    for command in ("docker", "k3d", "kubectl", "uds", "openssl", "bash"):
        require(shutil.which(command) is not None, "Required local demo tool is missing")
    require(importlib.metadata.version("PyYAML") == "6.0.3", "Install the hash-locked CI Python requirement in an isolated environment")
    verify_tools(("k3d", "uds"))
    # No download, system installation, service restart or context change occurs.
    require(re.search(r"(?<![0-9.])v5\.8\.3(?![0-9.])", ownership.run("k3d", "version", "--short")) is not None,
            "Pinned k3d 5.8.3 required")
    ownership.docker_context()


def select_context(directory: Path) -> None:
    name, kubeconfig, _ = ownership.local_config(str(directory))
    os.environ.update(SZL_LOCAL_STATE=str(directory), CLUSTER_NAME=name, KUBECONFIG=str(kubeconfig))


def create(directory: Path) -> None:
    preflight()
    body = json.dumps({"version": 1, "id": uuid.uuid4().hex}).encode()
    derive_local_context(body, str(directory), platform.system(), platform.machine(),
                         os.environ.get("GITHUB_ACTIONS", ""))
    require(directory.parent.resolve() == directory.parent, "Local state parent must be canonical")
    directory.mkdir(mode=0o700)  # Existing state, including a partial attempt, is never adopted.
    ownership.exclusive_json(directory / "context.json", json.loads(body))
    select_context(directory)
    ownership.create()


def execute(args: list[str], timeout: int, *, allow_failure: bool = False, cwd: Path = ROOT) -> int:
    ownership.guard()
    try:
        result = ownership.bounded_process(args, timeout=timeout, capture=False, cwd=cwd)
        code = result.returncode
    except subprocess.TimeoutExpired:
        code = 124
    ownership.guard()
    if not allow_failure:
        require(code == 0, "Local demo stage failed; command output is withheld")
    return code


def helper(name: str, action: str, timeout: int, *, allow_failure: bool = False) -> int:
    return execute([sys.executable, str(ROOT / "scripts" / name), action], timeout,
                   allow_failure=allow_failure)


def stage(name: str) -> None:
    if name == "network":
        helper("ci_network.py", "install", 600)
    elif name == "init":
        execute(["bash", "scripts/check-local-storage.sh"], 180)
        state = Path(os.environ["SZL_LOCAL_STATE"])
        execute(["uds", "zarf", "tools", "download-init", "--output-directory", str(state)], 300, cwd=state)
        execute(["uds", "zarf", "init", "--confirm", "--log-level", "warn"], 900, cwd=state)
    elif name == "core":
        from ci_core_artifacts import slim_refs
        for reference in slim_refs("amd64"):
            execute(["uds", "zarf", "package", "deploy", reference, "--architecture", "amd64",
                     "--confirm", "--log-level", "warn"], 1800)
        helper("ci_network.py", "verify", 120)
    elif name == "metrics":
        helper("ci_metrics.py", "install", 900)
        for attempt in range(4):
            if helper("ci_metrics.py", "verify", 90, allow_failure=True) == 0:
                break
            require(attempt < 3, "Local metrics qualification exhausted its bounded attempts")
            time.sleep(10)
    elif name == "packages":
        execute(["kubectl", "--request-timeout=15s", "create", "-f", "configs/namespaces.yaml"], 60)
        helper("ci_packages.py", "packages", 330)
    elif name == "peat":
        helper("ci_packages.py", "peat", 330)
        print("Peat remains UNQUALIFIED for mesh operation; absence/admission is classification only")
    elif name == "flagships":
        # An explicit legacy target; never silently substitute remote HF health.
        execute(["kubectl", "--request-timeout=15s", "create", "-f", "deploy/flagships/"], 60)
        for app in ("a11oy", "sentra", "amaru", "rosie", "killinchu"):
            execute(["kubectl", "--request-timeout=305s", "rollout", "status",
                     f"deployment/szl-{app}", "-n", f"szl-{app}", "--timeout=300s"], 330)
        print("Legacy workload rollouts completed; HTTPS/login/provider and production acceptance remain separate")
    else:
        raise ownership.OwnershipError("Unknown local demo stage")


def delete(directory: Path) -> None:
    identity = directory.stat()
    _, _, receipt = ownership.config()
    require(receipt.is_file() and not receipt.is_symlink(),
            "No successful owned creation; partial resources require manual inspection")
    ownership.delete()  # Includes complete same-daemon absence readback.
    require(not receipt.exists(), "Owned cleanup is not complete")
    # Remove only this exclusive allocation, including its private kubeconfig.
    require(directory.resolve() == directory and not directory.is_symlink(), "Local state directory changed")
    current = directory.stat()
    require((current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino), "Local state identity changed")
    shutil.rmtree(directory)
    print("Owned cluster and its private local state removed; no global volume prune")


def status() -> None:
    ownership.guard()
    result = subprocess.run(["kubectl", "--request-timeout=15s", "get", "packages.uds.dev", "-A", "-o", "json"],
                            capture_output=True, text=True, timeout=20)
    require(result.returncode == 0, "Local Package status read failed")
    data = json.loads(result.stdout)
    require(isinstance(data.get("items"), list), "Malformed Package status list")
    allowed = {"Pending", "Ready", "Failed", "Retrying", "Removing", "RemovalFailed", "Unset"}
    phases = [item.get("status", {}).get("phase", "Unset") for item in data["items"]]
    counts = Counter(phase if isinstance(phase, str) and phase in allowed else "Unknown" for phase in phases)
    ownership.guard()
    print(json.dumps({"package_phases": dict(counts), "production_ready": False,
                      "scope": "owned local cluster status; no remote fallback or workload acceptance"}, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "create", "guard", "delete", "status", "up",
                                           "network", "init", "core", "metrics", "packages", "peat", "flagships"))
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    args = parser.parse_args()
    try:
        if args.action == "preflight":
            preflight()
        elif args.action in ("create", "up"):
            create(args.state_dir)
            if args.action == "up":
                for name in ("network", "init", "core", "metrics", "packages", "peat"):
                    stage(name)
                print("Structural local prerequisites qualified; workload, Peat mesh and production readiness are not established")
        else:
            select_context(args.state_dir)
            if args.action == "delete":
                verify_tools(("k3d",))
            elif args.action not in ("guard", "status"):
                preflight()
            if args.action == "guard":
                ownership.guard()
            elif args.action == "delete":
                delete(args.state_dir)
            elif args.action == "status":
                status()
            else:
                stage(args.action)
        return 0
    except KeyboardInterrupt:
        print("Local demo cancelled; no operational success is claimed", file=sys.stderr)
        return 130
    except (ownership.OwnershipError, OSError, ValueError, KeyError, TypeError,
            subprocess.TimeoutExpired, importlib.metadata.PackageNotFoundError):
        print("Local demo operation refused or failed; no operational success is claimed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
