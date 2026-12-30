#!/usr/bin/env python3
"""Own one disposable GitHub Actions cluster; refuse ambiguous cleanup.

The local receipt detects accidental context/resource replacement. It is not a
security boundary against an actor who can rewrite this runner's files or daemon.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import selectors
import signal
import stat
import subprocess
import sys
import time


class OwnershipError(RuntimeError):
    pass


def stop_process(process: subprocess.Popen, grace: float = 1.0) -> None:
    """Stop only an owned, unreaped fresh group; allow bounded nested cleanup."""
    if not 0 <= grace <= 2:
        raise ValueError("Invalid process cleanup grace")
    # WNOWAIT confirms the leader is still our child without releasing its PID.
    # Never signal a PID/group after a previous wait/poll may have reaped it.
    status = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    try:
        if status is None and grace:
            try:
                os.killpg(process.pid, signal.SIGINT)
            except ProcessLookupError:
                # The owned group may exit between observation and signaling.
                pass
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                if os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                    break
                time.sleep(min(0.02, max(0, deadline - time.monotonic())))
    finally:
        # Even if the leader exited, an ignoring descendant may remain in its
        # group. The unreaped leader prevents this group ID from being reused.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            # An already absent group needs no signal; reap our leader below.
            pass
        process.wait(timeout=5)


def bounded_process(args, timeout: float = 30, *, capture: bool = True,
                    cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Run a synchronous owned group, retaining at most 4 MiB of readback.

    Local stage wrappers discard output and allow two seconds for nested Python
    cleanup; their captured daemon-command children allow one second. SIGKILL
    follows the bounded grace and never targets the shared Docker daemon.
    """
    output = bytearray()
    total = 0
    exited = False
    selector = selectors.DefaultSelector()
    process = None
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                   stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
                                   start_new_session=True, cwd=cwd)
        if capture:
            for stream in (process.stdout, process.stderr):
                selector.register(stream, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(args, timeout)
            if not exited and os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                stop_process(process, grace=0)
                exited = True
            if not selector.get_map():
                if exited:
                    break
                time.sleep(min(remaining, 0.02))
                continue
            for key, _ in selector.select(min(remaining, 0.1)):
                data = os.read(key.fd, 65536)
                if not data:
                    selector.unregister(key.fileobj)
                    continue
                total += len(data)
                if total > 4 * 1024 * 1024:
                    raise OwnershipError("Cluster command output exceeds the bounded readback limit")
                if key.fileobj is process.stdout:
                    output.extend(data)
    except BaseException:
        if process is not None and process.returncode is None:
            stop_process(process, grace=1.0 if capture else 2.0)
        raise
    finally:
        selector.close()
        if process is not None:
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
    # Match subprocess text-mode decoding and universal-newline behavior.
    text = io.TextIOWrapper(io.BytesIO(output)).read() if capture else None
    return subprocess.CompletedProcess(args, process.returncode, stdout=text)


def run(*args: str, timeout: int = 30) -> str:
    result = bounded_process(args, timeout=timeout)
    if result.returncode:
        # Do not print daemon inspection payloads, kubeconfig, or command stderr.
        raise OwnershipError(f"{args[0]} {args[1]} failed (exit {result.returncode})")
    return result.stdout


def require(condition: bool, message: str) -> None:
    if not condition:
        raise OwnershipError(message)


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def local_config(state_dir: str) -> tuple[str, Path, Path]:
    """Load explicitly selected private local state; never relax the CI path."""
    from local_context import derive_local_context

    inputs = (state_dir, platform.system(), platform.machine(), os.environ.get("GITHUB_ACTIONS", ""))
    derive_local_context(b'{"version":1,"id":"00000000000000000000000000000000"}', *inputs)
    directory = Path(state_dir)
    require(directory.resolve() == directory and not directory.is_symlink(), "Noncanonical local state directory")
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and info.st_mode & 0o077 == 0, "Local state must be a private owned directory")
    allocation = directory / "context.json"
    info = allocation.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and info.st_mode & 0o077 == 0, "Invalid local allocation file")
    with allocation.open("rb") as handle:
        context = derive_local_context(handle.read(4097), *inputs)
    return context["cluster"], Path(context["kubeconfig"]), Path(context["receipt"])


def config() -> tuple[str, Path, Path]:
    if "SZL_LOCAL_STATE" in os.environ:
        name, kubeconfig, receipt = local_config(os.environ["SZL_LOCAL_STATE"])
        require(os.environ.get("CLUSTER_NAME") == name and os.environ.get("KUBECONFIG") == str(kubeconfig),
                "Local context environment differs from allocation")
        return name, kubeconfig, receipt
    require(os.environ.get("GITHUB_ACTIONS") == "true", "GitHub Actions runner required")
    run_id, attempt = os.environ.get("GITHUB_RUN_ID", ""), os.environ.get("GITHUB_RUN_ATTEMPT", "")
    require(all(re.fullmatch(r"[1-9][0-9]{0,19}", value) for value in (run_id, attempt)),
            "Invalid run or attempt identifier")
    name = f"szl-smoke-{run_id}-{attempt}"
    require(os.environ.get("CLUSTER_NAME") == name, "Cluster name does not match this run")
    temporary = Path(os.environ.get("RUNNER_TEMP", ""))
    require(temporary.is_absolute() and temporary.is_dir(), "Absolute runner temp directory required")
    kubeconfig = temporary / f"{name}.yaml"
    require(os.environ.get("KUBECONFIG") == str(kubeconfig), "Unexpected kubeconfig path")
    return name, kubeconfig, temporary / f"{name}.ownership.json"


def docker_context() -> str:
    name = run("docker", "context", "show").strip()
    require(bool(name), "Missing Docker context")
    endpoint = run("docker", "context", "inspect", name, "--format", "{{json .Endpoints.docker}}")
    daemon = run("docker", "info", "--format", "{{.ID}}").strip()
    require(bool(daemon), "Missing Docker daemon identifier")
    values = {key: os.environ.get(key) for key in
              ("DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")}
    return digest(json.dumps([name, endpoint, daemon, values], sort_keys=True).encode())


def inspect_one(kind: str, name: str) -> dict:
    objects = json.loads(run("docker", kind, "inspect", name))
    require(isinstance(objects, list) and len(objects) == 1 and isinstance(objects[0], dict),
            f"Ambiguous {kind} inspection")
    return objects[0]


def cluster_volumes(name: str) -> list[str]:
    # k3d deletion selects all of these volumes, not just its named image volume.
    return run("docker", "volume", "ls", "--filter", "label=app=k3d",
               "--filter", f"label=k3d.cluster={name}", "--format", "{{.Name}}").splitlines()


def snapshot(name: str, kubeconfig: Path) -> dict:
    require(kubeconfig.is_file() and not kubeconfig.is_symlink(), "Missing regular kubeconfig")
    require(run("kubectl", "config", "current-context").strip() == f"k3d-{name}",
            "Kubernetes context does not match owned cluster")
    network_name = f"k3d-{name}"
    network = inspect_one("network", network_name)
    require(network.get("Name") == network_name and network.get("Driver") == "bridge"
            and network.get("Labels", {}).get("app") == "k3d", "Unexpected cluster network")
    network_id = network.get("Id", "")
    require(bool(re.fullmatch(r"[0-9a-f]{64}", network_id)), "Invalid network identifier")
    ids = run("docker", "ps", "-aq", "--no-trunc", "--filter", f"label=k3d.cluster={name}").split()
    require(len(ids) == 2 and len(set(ids)) == 2
            and all(re.fullmatch(r"[0-9a-f]{64}", item) for item in ids), "Unexpected cluster containers")
    objects = json.loads(run("docker", "container", "inspect", *ids))
    require(isinstance(objects, list) and len(objects) == 2, "Ambiguous container inspection")
    expected_names = {f"/k3d-{name}-server-0", f"/k3d-{name}-serverlb"}
    require({item.get("Name") for item in objects} == expected_names, "Unexpected container names")
    volume_name = f"k3d-{name}-images"
    for item in objects:
        labels = item.get("Config", {}).get("Labels", {}) or {}
        expected = {"app": "k3d", "k3d.cluster": name, "k3d.cluster.network": network_name,
                    "k3d.cluster.network.id": network_id, "k3d.cluster.network.external": "false",
                    "k3d.cluster.imageVolume": volume_name}
        require(all(labels.get(key) == value for key, value in expected.items()),
                "Container ownership labels differ")
        require(item.get("Id") in ids, "Container identifier differs")
        attached = item.get("NetworkSettings", {}).get("Networks", {})
        require(set(attached) == {network_name}
                and attached[network_name].get("NetworkID") == network_id, "Container network differs")
    require(set(network.get("Containers", {})) == set(ids), "Unowned member on cluster network")
    require(cluster_volumes(name) == [volume_name], "Unexpected cluster volume membership")
    volume = inspect_one("volume", volume_name)
    labels = volume.get("Labels", {}) or {}
    require(volume.get("Name") == volume_name and labels.get("app") == "k3d"
            and labels.get("k3d.cluster") == name, "Image volume ownership differs")
    return {"version": 1, "cluster": name, "docker_context": docker_context(),
            "network_id": network_id, "containers": sorted(ids),
            "volume": volume_name,
            "volume_identity": {key: volume.get(key) for key in ("CreatedAt", "Driver", "Mountpoint")},
            "kubeconfig_sha256": digest(kubeconfig.read_bytes())}


def exclusive_json(path: Path, value: dict) -> None:
    # O_EXCL rejects pre-existing files and symlinks; no shared receipt is replaced.
    with path.open("x", encoding="utf-8") as handle:
        os.chmod(path, 0o600)
        json.dump(value, handle, sort_keys=True)
        handle.write("\n")


def create() -> None:
    name, kubeconfig, receipt = config()
    require(not kubeconfig.exists() and not kubeconfig.is_symlink()
            and not receipt.exists() and not receipt.is_symlink(), "Existing local cluster state")
    clusters = json.loads(run("k3d", "cluster", "list", "-o", "json"))
    require(isinstance(clusters, list) and all(item.get("name") != name for item in clusters),
            "Cluster already exists")
    require(f"k3d-{name}" not in run("docker", "network", "ls", "--format", "{{.Name}}").splitlines(),
            "Cluster network already exists")
    require(not any(value.startswith(f"k3d-{name}-") for value in
                    run("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()),
            "Cluster container already exists")
    require(f"k3d-{name}-images" not in run("docker", "volume", "ls", "--format", "{{.Name}}").splitlines(),
            "Cluster volume already exists")
    require(not cluster_volumes(name), "Pre-existing labeled cluster volume")
    before_context = docker_context()
    run("k3d", "cluster", "create", name, "-p", "80:80@server:*", "-p", "443:443@server:*",
        "--api-port", "6550", "--runtime-ulimit", "nofile=1048576:1048576",
        "--k3s-arg", "--disable=traefik@server:*",
        "--k3s-arg", "--disable=metrics-server@server:*",
        "--k3s-arg", "--disable=servicelb@server:*",
        "--image", "ghcr.io/defenseunicorns/uds-k3d/k3s:v1.35.4-k3s1@sha256:3b01485c12678569c25e91c19ab9af5c5469ab94eddb8e118ee728d46ef6bd24",
        "--kubeconfig-update-default=false", "--kubeconfig-switch-context=false",
        "--wait", "--timeout", "5m", timeout=330)
    require(docker_context() == before_context, "Docker context changed during creation")
    contents = run("k3d", "kubeconfig", "get", name)
    with kubeconfig.open("x", encoding="utf-8") as handle:
        os.chmod(kubeconfig, 0o600)
        handle.write(contents)
    state = snapshot(name, kubeconfig)
    require(state["docker_context"] == before_context, "Docker context changed during inspection")
    exclusive_json(receipt, state)
    print("Created and recorded this run's disposable cluster")


def guard() -> dict:
    name, kubeconfig, receipt = config()
    require(receipt.is_file() and not receipt.is_symlink(), "No owned creation receipt")
    recorded = json.loads(receipt.read_text(encoding="utf-8"))
    require(snapshot(name, kubeconfig) == recorded, "Cluster ownership or context changed")
    return recorded


def delete() -> None:
    name, _, receipt = config()
    if not receipt.exists() and not receipt.is_symlink():
        print("No successful owned creation; cleanup skipped")
        return
    recorded = guard()
    run("k3d", "cluster", "delete", name, timeout=120)
    # k3d 5.8.3 can return zero while network/volume removal only logs a warning.
    # Keep the receipt until readbacks establish removal on the same daemon.
    require(docker_context() == recorded["docker_context"], "Docker context changed during cleanup")
    remaining_ids = set(run("docker", "ps", "-aq", "--no-trunc").split())
    require(not remaining_ids.intersection(recorded["containers"]), "Owned containers remain")
    require(not any(value.startswith(f"k3d-{name}-") for value in
                    run("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()),
            "Cluster containers remain")
    networks = run("docker", "network", "ls", "--no-trunc", "--format", "{{.ID}} {{.Name}}").split()
    require(recorded["network_id"] not in networks and f"k3d-{name}" not in networks,
            "Cluster network remains")
    require(recorded["volume"] not in run("docker", "volume", "ls", "--format", "{{.Name}}").splitlines()
            and not cluster_volumes(name), "Cluster volumes remain")
    require(docker_context() == recorded["docker_context"], "Docker context changed during readback")
    receipt.unlink()
    print("Deleted only this run's recorded cluster; no volume prune")


def main() -> int:
    try:
        require(len(sys.argv) == 2 and sys.argv[1] in {"create", "guard", "delete"},
                "Usage: ci_cluster.py create|guard|delete")
        {"create": create, "guard": guard, "delete": delete}[sys.argv[1]]()
        return 0
    except (OwnershipError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        # Do not display malformed external JSON or subprocess payloads.
        message = str(error) if isinstance(error, OwnershipError) else type(error).__name__
        print(f"::error::Disposable cluster operation refused: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
