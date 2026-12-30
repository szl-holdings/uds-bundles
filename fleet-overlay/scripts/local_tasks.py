#!/usr/bin/env python3
"""Guarded local task entry points; no ambient cluster or production assertion."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import yaml

import ci_cluster as ownership
import ci_packages as packages
import local_demo as demo
import source_checksums

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".fleet-build"
ARCHIVE = "zarf-package-szl-fleet-overlay-amd64-0.2.0.tar.zst"
DCP = "szl-defensive-control-plane"
CLEAN_APPS = ("a11oy", "amaru", "killinchu", "rosie", "sentra")
DCP_DIGEST = "sha256:01f1fa2d3a4eb3cffb873f7393b64050df77f4383fa9d219163fa0be0bd6dce6"
EXPORT_DIRECTORY = "fleet-source-receipts"
EXPORT_NAMES = ("checksums.txt", "doctrine-pin.yaml")
require = ownership.require


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            value.update(block)
    return value.hexdigest()


def private_directory(path: Path) -> None:
    require(path.is_absolute() and path.resolve() == path and not path.is_symlink(), "Noncanonical build directory")
    value = path.lstat()
    require(stat.S_ISDIR(value.st_mode) and value.st_uid == os.getuid() and value.st_mode & 0o077 == 0,
            "Build directory is not privately owned")


def regular_file(path: Path, private=False) -> None:
    value = path.lstat()
    require(stat.S_ISREG(value.st_mode) and value.st_uid == os.getuid() and value.st_nlink == 1,
            "Unexpected build file ownership or type")
    require(not private or value.st_mode & 0o077 == 0, "Build receipt is not private")


def export_contract() -> None:
    definition = yaml.safe_load((ROOT / "zarf.yaml").read_text())
    files = [(component["name"], entry) for component in definition["components"] for entry in component.get("files", [])]
    expected = [("szl-doctrine-receipts", {"source": "receipts/" + name,
                 "target": "./" + EXPORT_DIRECTORY + "/" + name}) for name in EXPORT_NAMES]
    require(files == expected, "Unexpected client-side Zarf file export contract")


def source_identity() -> str:
    export_contract()
    try:
        source_checksums.verify_manifest()
    except SystemExit:
        raise ownership.OwnershipError("Current source checksum verification failed") from None
    return digest(ROOT / "receipts/checksums.txt")


def build() -> None:
    demo.verify_tools(("uds",))
    source = source_identity()
    require(BUILD.parent.resolve() == BUILD.parent, "Noncanonical build parent")
    BUILD.mkdir(mode=0o700)  # A previous/partial build is never silently adopted.
    result = ownership.bounded_process(["uds", "zarf", "package", "create", str(ROOT), "--architecture", "amd64",
                  "--confirm", "--no-color", "--log-level", "warn", "--output", str(BUILD)], timeout=1800, cwd=ROOT)
    require(result.returncode == 0, "Local package build failed; command output withheld")
    private_directory(BUILD)
    require({p.name for p in BUILD.iterdir()} == {ARCHIVE}, "Build produced an ambiguous artifact inventory")
    artifact = BUILD / ARCHIVE
    regular_file(artifact)
    require(source_identity() == source, "Source changed during build")
    ownership.exclusive_json(BUILD / "receipt.json", {
        "version": 1, "artifact": ARCHIVE, "artifact_sha256": digest(artifact), "source_sha256": source,
    })
    print("Recorded one local artifact with default SBOM; production signature qualification remains separate")


def checked_build(require_current_source=True) -> Path:
    private_directory(BUILD)
    require({p.name for p in BUILD.iterdir()} == {ARCHIVE, "receipt.json"}, "Incomplete or unexpected build inventory")
    artifact, receipt = BUILD / ARCHIVE, BUILD / "receipt.json"
    regular_file(artifact)
    regular_file(receipt, private=True)
    require(receipt.stat().st_size <= 4096, "Oversized build receipt")
    from ci_core_artifacts import unique_object, reject_constant
    value = json.loads(receipt.read_bytes(), object_pairs_hook=unique_object, parse_constant=reject_constant)
    require(isinstance(value, dict) and set(value) == {"version", "artifact", "artifact_sha256", "source_sha256"}
            and type(value["version"]) is int and value["version"] == 1 and value["artifact"] == ARCHIVE,
            "Malformed build receipt")
    require(all(isinstance(value[k], str) and re.fullmatch(r"[0-9a-f]{64}", value[k])
                for k in ("artifact_sha256", "source_sha256")), "Malformed build identities")
    require(digest(artifact) == value["artifact_sha256"], "Artifact changed since local build")
    if require_current_source:
        require(source_identity() == value["source_sha256"], "Current source differs from local build")
    return artifact


def clean_build() -> None:
    checked_build(require_current_source=False)
    # Only the two verified regular files in this private allocation are removed.
    (BUILD / ARCHIVE).unlink()
    (BUILD / "receipt.json").unlink()
    BUILD.rmdir()
    print("Removed the verified local build; incomplete/foreign directories require inspection")


def kube(*args, seconds=60) -> str:
    ownership.guard()
    result = ownership.bounded_process(["kubectl", "--request-timeout=" + str(seconds) + "s", *args],
                                       timeout=seconds, cwd=ROOT)
    require(result.returncode == 0, "Owned Kubernetes command failed; output withheld")
    ownership.guard()
    return result.stdout


def secret_identity() -> tuple[str, str]:
    value = json.loads(kube("get", "secret", DCP + "-signing-keys", "-n", DCP, "-o", "json"))
    metadata = value.get("metadata", {})
    require(value.get("type") == "Opaque" and metadata.get("name") == DCP + "-signing-keys"
            and metadata.get("namespace") == DCP and isinstance(metadata.get("uid"), str)
            and bool(metadata["uid"]) and isinstance(metadata.get("resourceVersion"), str)
            and bool(metadata["resourceVersion"]) and not metadata.get("deletionTimestamp"), "DCP signing Secret identity is invalid")
    data = value.get("data", {})
    keys = [base64.b64decode(data[name], validate=True).decode("ascii")
            for name in ("event-root-key-hex", "evidence-key-hex")]
    require(all(re.fullmatch(r"[0-9a-f]{64}", key) for key in keys) and keys[0] != keys[1],
            "DCP requires two valid distinct signing keys")
    return metadata["uid"], metadata["resourceVersion"]  # Key values never enter output or a receipt.


def bootstrap() -> None:
    for name in ("network", "init", "core", "metrics"):
        demo.stage(name)
    demo.execute(["kubectl", "--request-timeout=15s", "create", "-f", "configs/namespaces.yaml"], 60)
    print("Owned structural bootstrap complete. Provision the DCP signing Secret and selected Peat runtime before deploy-all.")


def deploy() -> None:
    artifact = checked_build()
    secret = secret_identity()
    # The current package defaults its optional Peat component on. Do not silently skip it.
    crd = json.loads(kube("get", "customresourcedefinition", "peatnodes.peat.dev", "-o", "json"))
    packages.crd_contract(crd, "peat.dev", "PeatNode", "peatnodes")
    _, _, ownership_receipt = ownership.config()
    state = ownership_receipt.parent
    ownership.guard()
    private_directory(state)
    expected = {name: (ROOT / "receipts" / name).read_bytes() for name in EXPORT_NAMES}
    destination = state / EXPORT_DIRECTORY
    destination.mkdir(mode=0o700)  # Existing exports, including partial attempts, are not adopted.
    demo.execute(["uds", "zarf", "package", "deploy", str(artifact), "--architecture", "amd64",
                  "--confirm", "--no-color", "--log-level", "warn"], 1800, cwd=state)
    require(checked_build() == artifact and secret_identity() == secret, "Deploy inputs changed")
    private_directory(destination)
    require({p.name for p in destination.iterdir()} == set(EXPORT_NAMES), "Incomplete client-side receipt export")
    for name, body in expected.items():
        regular_file(destination / name)
        require((destination / name).read_bytes() == body, "Client-side receipt export differs from source")
    print("Owned local package command completed; run validate for Package and DCP evidence")


def pod(app: str) -> dict:
    require(app in packages.APPS, "Unknown local application")
    namespace = "szl-" + app
    values = json.loads(kube("get", "pods", "-n", namespace, "-l", "app=" + namespace, "-o", "json"))["items"]
    require(isinstance(values, list) and all(isinstance(p, dict) and isinstance(p.get("metadata"), dict)
            and p["metadata"].get("namespace") == namespace and p["metadata"].get("labels", {}).get("app") == namespace
            and isinstance(p["metadata"].get("name"), str) and bool(p["metadata"]["name"])
            and isinstance(p["metadata"].get("uid"), str) and bool(p["metadata"]["uid"]) for p in values),
            "Unexpected application Pod identity")
    ready = [p for p in values if not p["metadata"].get("deletionTimestamp")
             and p["status"].get("phase") == "Running"
             and [c.get("status") for c in p["status"].get("conditions", []) if c.get("type") == "Ready"] == ["True"]]
    require(len(ready) == 1 and bool(ready[0]["metadata"].get("uid")), "Application requires one unambiguous ready Pod")
    return ready[0]


DCP_PROBE = '''import json, urllib.request
def get(path):
    request = urllib.request.Request("http://127.0.0.1:8080" + path, headers={"Host": "szl-defensive-control-plane"})
    with urllib.request.urlopen(request, timeout=3) as response:
        assert response.status == 200
        return json.load(response)
ready, build, lanes = get("/readyz"), get("/api/build-info"), get("/api/lanes")
assert ready["productionReady"] is False and ready["externalConnectors"] == "UNAVAILABLE"
assert build["version"] == "0.4.0" and build["sourceRevision"] == "cbb7bddf0b584987830617e68725e36e9ed27434"
assert build["deploymentVerified"] is False and lanes["productionOperational"] is False
'''


def validate() -> None:
    deadline = time.monotonic() + 300
    recorded = []
    for expected in packages.manifests("configs/packages", "Package", packages.PACKAGE_API, packages.APPS):
        current = json.loads(kube("get", *packages.object_args(expected), "-o", "json",
                                  seconds=max(1, int(deadline - time.monotonic()))))
        recorded.append(packages.bind(expected, current))
    packages.wait_packages(deadline, recorded)
    demo.execute(["kubectl", "--request-timeout=305s", "rollout", "status", "deployment/" + DCP,
                  "-n", DCP, "--timeout=300s"], 330)
    value = pod("defensive-control-plane")
    statuses = [c for c in value["status"].get("containerStatuses", []) if c.get("name") == "defensive-control-plane"]
    require(len(statuses) == 1 and statuses[0].get("ready") is True
            and re.fullmatch(r"(?:docker-pullable://|containerd://)?(?:[^@\s]+@)?" + DCP_DIGEST,
                             statuses[0].get("imageID", "")), "DCP image digest/readiness differs")
    kube("exec", "-n", DCP, value["metadata"]["name"], "-c", "defensive-control-plane",
         "--", "python", "-c", DCP_PROBE)
    require(pod("defensive-control-plane")["metadata"]["uid"] == value["metadata"]["uid"], "DCP Pod replaced during proof")
    print("Current Fleet Package generations and DCP read-only runtime verified; production and five-app acceptance remain separate")


def doctrine() -> None:
    value = pod("a11oy")
    body = kube("exec", "-n", "szl-a11oy", value["metadata"]["name"], "--", "cat", "/var/szl/receipts/doctrine-pin.yaml")
    expected = source_checksums.canonical_bytes(ROOT / "receipts/doctrine-pin.yaml")
    require(body.encode().replace(b"\r\n", b"\n").replace(b"\r", b"\n") == expected,
            "Live doctrine receipt differs from source")
    require(pod("a11oy")["metadata"]["uid"] == value["metadata"]["uid"], "Doctrine Pod replaced during readback")
    print("Exact live doctrine receipt read from owned local Pod; no source fallback")


def dcp_storage_identity():
    raw = kube("get", "namespace", DCP, "--ignore-not-found", "-o", "json")
    if not raw.strip():
        return None
    namespace = json.loads(raw)["metadata"]
    require(namespace.get("name") == DCP and isinstance(namespace.get("uid"), str)
            and bool(namespace["uid"]) and not namespace.get("deletionTimestamp"), "DCP namespace is not stable")
    items = json.loads(kube("get", "persistentvolumeclaims", "-n", DCP, "-o", "json"))["items"]
    require(isinstance(items, list) and all(isinstance(v["metadata"].get("uid"), str) and bool(v["metadata"]["uid"])
            and isinstance(v["metadata"].get("name"), str) and bool(v["metadata"]["name"])
            and v["metadata"].get("namespace") == DCP and not v["metadata"].get("deletionTimestamp") for v in items),
            "DCP storage is not stable")
    return namespace["uid"], sorted((v["metadata"]["name"], v["metadata"]["uid"]) for v in items)


def clean() -> None:
    before = dcp_storage_identity()
    for app in CLEAN_APPS:
        namespace = "szl-" + app
        if kube("get", "namespace", namespace, "--ignore-not-found", "-o", "name").strip():
            kube("delete", "packages.uds.dev", namespace, "-n", namespace, "--ignore-not-found", "--timeout=60s", seconds=90)
            kube("delete", "namespace", namespace, "--timeout=60s", seconds=90)
    require(dcp_storage_identity() == before, "DCP namespace or storage identity changed during clean")
    print("Five local demo namespaces removed; DCP namespace/PVC identities retained. This is not backup validation.")


def urls() -> None:
    ownership.guard()
    print("Configured routes only; live HTTPS/login/provider acceptance is unqualified")
    for app in CLEAN_APPS:
        print(f"https://{app}.uds.dev")
    print(f"cluster-only: http://{DCP}.{DCP}.svc.cluster.local:8080/readyz")


def logs(app: str) -> None:
    value = pod(app)
    # Explicit user-invoked local logs only; bounded, no background followers.
    output = kube("logs", "-n", "szl-" + app, value["metadata"]["name"], "--tail=50", "--limit-bytes=65536", "--since=5m")
    print(output, end="")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "clean-build", "bootstrap", "deploy", "validate-secrets",
                                           "validate", "validate-doctrine", "clean", "urls", "logs"))
    parser.add_argument("--state-dir", type=Path, default=demo.DEFAULT_STATE)
    parser.add_argument("--app", choices=packages.APPS, default="a11oy")
    args = parser.parse_args()
    try:
        if args.action in ("build", "clean-build"):
            (build if args.action == "build" else clean_build)()
        else:
            demo.select_context(args.state_dir)
            if args.action in ("bootstrap", "deploy", "clean"):
                demo.preflight()
            actions = {"bootstrap": bootstrap, "deploy": deploy, "validate-secrets": secret_identity,
                       "validate": validate, "validate-doctrine": doctrine, "clean": clean, "urls": urls}
            if args.action == "logs":
                logs(args.app)
            else:
                actions[args.action]()
        return 0
    except (ownership.OwnershipError, OSError, ValueError, KeyError, TypeError, yaml.YAMLError,
            subprocess.TimeoutExpired):
        print("Owned local task refused or failed; command/Secret bodies are withheld", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
