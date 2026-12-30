#!/usr/bin/env python3
"""Bounded Package convergence and explicit optional Peat scope in owned CI only."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import quote, urlencode

import yaml

import ci_cluster as ownership
import ci_package_events as events

ROOT = Path(__file__).resolve().parents[1]
APPS = ("a11oy", "sentra", "amaru", "rosie", "killinchu", "defensive-control-plane")
PACKAGE_API = "uds.dev/v1alpha1"
BUDGET_SECONDS = 300
require = ownership.require


def remaining(deadline: float, cap: float = 20) -> float:
    available = deadline - time.monotonic()
    require(available > 0, "Package qualification deadline exceeded")
    return min(available, cap)


def command(deadline: float, *args: str, input_text: str | None = None) -> str:
    result = subprocess.run(args, input=input_text, capture_output=True, text=True,
                            timeout=remaining(deadline))
    remaining(deadline)
    # Command stderr and object bodies may include unrelated controller data.
    require(result.returncode == 0, f"CI qualification command {Path(args[0]).name} failed (exit {result.returncode})")
    return result.stdout


def guard(deadline: float) -> None:
    # Bound the entire guard, including all of its daemon/API reads, by this
    # operation's remaining budget. The existing guard implementation is reused.
    command(deadline, sys.executable, str(ROOT / "scripts/ci_cluster.py"), "guard")


def kubectl(deadline: float, *args: str, input_text: str | None = None) -> str:
    guard(deadline)
    timeout = remaining(deadline, 15)
    output = command(deadline, "kubectl", f"--request-timeout={timeout:.3f}s", *args,
                     input_text=input_text)
    guard(deadline)
    return output


def object_args(resource: dict) -> list[str]:
    metadata = resource["metadata"]
    return ["packages.uds.dev" if resource["kind"] == "Package" else "peatnodes.peat.dev",
            metadata["name"], "--namespace", metadata["namespace"]]


def manifests(family: str, kind: str, api: str, apps: tuple[str, ...]) -> list[dict]:
    documents = []
    paths = sorted((ROOT / family).glob("*.yaml"))
    for path in paths:
        objects = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
        require(len(objects) == 1 and isinstance(objects[0], dict), "Unexpected CI manifest document")
        value = objects[0]
        require(value.get("kind") == kind and value.get("apiVersion") == api,
                "Unexpected CI manifest API")
        metadata = value.get("metadata", {})
        require(metadata.get("name") == metadata.get("namespace")
                and metadata.get("name") in {f"szl-{app}" for app in apps}
                and not any(key in metadata for key in ("uid", "resourceVersion", "generation", "deletionTimestamp"))
                and "status" not in value and isinstance(value.get("spec"), dict),
                "Unexpected CI manifest identity or server fields")
        documents.append(value)
    expected = {f"szl-{app}" for app in apps}
    require(len(documents) == len(expected)
            and {item["metadata"]["name"] for item in documents} == expected,
            "Incomplete or duplicate CI manifest inventory")
    return documents


def crd_contract(value: dict, group: str, kind: str, plural: str) -> None:
    require(isinstance(value, dict) and isinstance(value.get("metadata"), dict)
            and isinstance(value.get("spec"), dict), "Malformed CI custom-resource definition")
    metadata, spec = value["metadata"], value["spec"]
    require(isinstance(spec.get("names"), dict) and isinstance(spec.get("versions"), list)
            and all(isinstance(version, dict) for version in spec["versions"]),
            "Malformed CI custom-resource names or versions")
    require(value.get("kind") == "CustomResourceDefinition"
            and metadata.get("name") == f"{plural}.{group}"
            and isinstance(metadata.get("uid"), str) and bool(metadata["uid"])
            and type(metadata.get("generation")) is int and metadata["generation"] > 0
            and not metadata.get("deletionTimestamp") and spec.get("group") == group
            and spec.get("names", {}).get("kind") == kind
            and spec.get("names", {}).get("plural") == plural and spec.get("scope") == "Namespaced",
            "Unexpected CI custom-resource contract")
    served = [version for version in spec.get("versions", []) if version.get("name") == "v1alpha1"]
    require(len(served) == 1 and served[0].get("served") is True,
            "Required CI custom-resource version is not served")
    require(isinstance(value.get("status"), dict), "Missing CI CRD status")
    conditions = value["status"].get("conditions", [])
    require(isinstance(conditions, list) and all(isinstance(item, dict) for item in conditions),
            "Malformed CI CRD conditions")
    for name in ("Established", "NamesAccepted"):
        matches = [condition for condition in conditions if condition.get("type") == name]
        require(len(matches) == 1 and matches[0].get("status") == "True",
                "CI custom-resource definition is not established")


def bind(expected: dict, current: dict) -> dict:
    require(isinstance(current, dict) and isinstance(current.get("metadata"), dict),
            "Malformed admitted CI resource")
    metadata = current["metadata"]
    checks = (("identity", current.get("apiVersion") == expected["apiVersion"]
            and current.get("kind") == expected["kind"]
            and metadata.get("name") == expected["metadata"]["name"]
            and metadata.get("namespace") == expected["metadata"]["namespace"]),
            ("uid", isinstance(metadata.get("uid"), str) and bool(metadata["uid"])),
            ("generation", type(metadata.get("generation")) is int and metadata["generation"] > 0),
            ("deletion", not metadata.get("deletionTimestamp")),
            ("spec", current.get("spec") == expected["spec"]))
    # Only fixed local category labels may enter diagnostics, never API values,
    # object bodies, generated Secret contents or dynamic specification keys.
    failed = [name for name, matches in checks if not matches]
    require(not failed, "Created CI resource differs from the submitted identity/spec: " + ",".join(failed))
    return {"apiVersion": current["apiVersion"], "kind": current["kind"],
            "metadata": {key: metadata[key] for key in ("name", "namespace", "uid", "generation")},
            "spec": current["spec"]}


def stable(recorded: dict, current: dict) -> None:
    bound = bind(recorded, current)
    require(bound == recorded, "CI resource identity, generation or spec changed")


def package_ready(recorded: dict, current: dict) -> bool:
    stable(recorded, current)
    status = current.get("status", {})
    require(isinstance(status, dict), "Malformed Package status")
    phase = status.get("phase")
    require(phase not in ("Failed", "Removing", "RemovalFailed"), "Package reconciliation failed or is removing")
    require(phase in (None, "Pending", "Retrying", "Ready"), "Unknown Package phase")
    conditions = status.get("conditions", [])
    require(isinstance(conditions, list) and all(isinstance(item, dict) for item in conditions),
            "Malformed Package conditions")
    ready = [condition for condition in conditions if condition.get("type") == "Ready"]
    require(len(ready) <= 1, "Ambiguous Package Ready conditions")
    if ready:
        require(ready[0].get("status") in ("True", "False", "Unknown"), "Malformed Package Ready status")
    return (phase == "Ready" and type(status.get("observedGeneration")) is int
            and status["observedGeneration"] == recorded["metadata"]["generation"]
            and len(ready) == 1 and ready[0]["status"] == "True")


def unchanged_crd(deadline: float, recorded: dict) -> None:
    current = json.loads(kubectl(deadline, "get", "customresourcedefinition",
                                 recorded["metadata"]["name"], "-o", "json"))
    spec = recorded["spec"]
    crd_contract(current, spec["group"], spec["names"]["kind"], spec["names"]["plural"])
    require(current["metadata"]["uid"] == recorded["metadata"]["uid"]
            and current["metadata"].get("generation") == recorded["metadata"].get("generation")
            and current["spec"] == spec, "CI CRD identity, generation or spec changed")


def create_absent(deadline: float, resources: list[dict], crd: dict) -> list[dict]:
    # Check the complete inventory before the first write; creation remains
    # atomic per object and refuses a resource appearing after this preflight.
    for value in resources:
        require(not kubectl(deadline, "get", *object_args(value), "--ignore-not-found", "-o", "name").strip(),
                "Existing CI custom resource; refusing adoption")
    recorded = []
    for value in resources:
        unchanged_crd(deadline, crd)
        current = json.loads(kubectl(deadline, "create", "-f", "-", "-o", "json",
                                     input_text=json.dumps(value)))
        recorded.append(bind(value, current))
    return recorded


def collect_retry_diagnostics(deadline: float, recorded: dict) -> None:
    """Observe only this owned Package's Events within the original deadline.

    Diagnostic failures cannot qualify readiness. Ownership/deadline failures
    remain fatal and are deliberately outside the optional evidence handling.
    """
    identity, _clients = events.expected_identity(recorded)
    selector = (f"involvedObject.uid={identity['uid']},"
                "type=Warning,reason=ReconciliationFailed")
    url = (f"/api/v1/namespaces/{quote(identity['namespace'], safe='')}/events?"
           + urlencode({"fieldSelector": selector, "limit": events.MAX_EVENTS}))
    guard(deadline)
    timeout = remaining(deadline, 5)
    diagnostic = "READ_FAILED"
    try:
        result = ownership.bounded_process(
            ["kubectl", f"--request-timeout={timeout:.3f}s", "get", "--raw", url],
            timeout=timeout, cwd=ROOT)
        if result.returncode == 0:
            diagnostic = "INVALID_EVIDENCE"
            categories = events.classify_events(result.stdout, recorded)
            diagnostic = ",".join(categories) if categories else "NO_MATCHING_EVENTS"
    except (ownership.OwnershipError, OSError, ValueError, TypeError,
            RecursionError, subprocess.TimeoutExpired):
        # Do not echo command output, exception values, raw Events or messages.
        # Only the fixed read/validation category chosen above survives.
        pass
    guard(deadline)
    remaining(deadline)
    print(f"Package {recorded['metadata']['name']}: eventCategories={diagnostic}", flush=True)


def wait_packages(deadline: float, recorded: list[dict]) -> None:
    previous = {}
    diagnosed = set()
    while True:
        ready = True
        for value in recorded:
            current = json.loads(kubectl(deadline, "get", *object_args(value), "-o", "json"))
            accepted = package_ready(value, current)
            status = current.get("status", {})
            observed = status.get("observedGeneration")
            if type(observed) is not int:
                observed = "missing-or-invalid"
            name = value["metadata"]["name"]
            state = (status.get("phase") or "Unset", observed, accepted)
            if previous.get(name) != state:
                print(f"Package {name}: phase={state[0]}, generation={value['metadata']['generation']}, "
                      f"observedGeneration={observed}, accepted={accepted}", flush=True)
                previous[name] = state
            if status.get("phase") == "Retrying":
                attempt = status.get("retryAttempt")
                # The producer retries at most four times. An absent/malformed
                # counter gets one diagnostic attempt, without affecting the
                # existing readiness predicates or emitting its raw value.
                attempt = attempt if type(attempt) is int and 1 <= attempt <= 4 else None
                transition = (value["metadata"]["uid"], attempt)
                if transition not in diagnosed:
                    diagnosed.add(transition)
                    collect_retry_diagnostics(deadline, value)
            ready = accepted and ready
        # Final acceptance cannot use a sample that crossed the deadline or a
        # changed context, including when the last API call returned successfully.
        guard(deadline)
        remaining(deadline)
        if ready:
            return
        time.sleep(min(2, remaining(deadline)))


def packages() -> None:
    deadline = time.monotonic() + BUDGET_SECONDS
    guard(deadline)
    resources = manifests("configs/packages", "Package", PACKAGE_API, APPS)
    crd = json.loads(kubectl(deadline, "get", "customresourcedefinition", "packages.uds.dev", "-o", "json"))
    crd_contract(crd, "uds.dev", "Package", "packages")
    recorded = create_absent(deadline, resources, crd)
    wait_packages(deadline, recorded)
    unchanged_crd(deadline, crd)
    guard(deadline)
    remaining(deadline)
    print("All six Fleet Packages are Ready at their unchanged current generation; workload, HTTPS and login acceptance remain separate")


def crd_inventory(inventory: dict) -> list[dict]:
    """Validate kubectl's complete generic List, never an arbitrary list-like body."""
    require(isinstance(inventory, dict) and inventory.get("apiVersion") == "v1"
            and inventory.get("kind") == "List"
            and set(inventory) <= {"apiVersion", "kind", "metadata", "items"}
            and isinstance(inventory.get("items"), list)
            and isinstance(inventory.get("metadata"), dict), "Malformed CRD discovery result")
    metadata = inventory["metadata"]
    require(("resourceVersion" not in metadata or isinstance(metadata["resourceVersion"], str))
            and ("continue" not in metadata or type(metadata["continue"]) is str and metadata["continue"] == "")
            and ("remainingItemCount" not in metadata or type(metadata["remainingItemCount"]) is int
                 and metadata["remainingItemCount"] == 0), "Incomplete or malformed CRD discovery pagination")
    names, uids = set(), set()
    for value in inventory["items"]:
        require(isinstance(value, dict) and value.get("apiVersion") == "apiextensions.k8s.io/v1"
                and value.get("kind") == "CustomResourceDefinition" and isinstance(value.get("metadata"), dict)
                and isinstance(value.get("spec"), dict)
                and isinstance(value["spec"].get("names"), dict), "Malformed discovered CRD")
        meta, spec = value["metadata"], value["spec"]
        require(all(isinstance(field, str) and bool(field) for field in (
                    spec.get("group"), spec["names"].get("kind"), spec["names"].get("plural"),
                    meta.get("name"), meta.get("uid")))
                and meta["name"] == spec["names"]["plural"] + "." + spec["group"]
                and meta.get("namespace", "") == ""
                and type(meta.get("generation")) is int and meta["generation"] > 0
                and spec.get("scope") in ("Namespaced", "Cluster"), "Malformed discovered CRD identity")
        require(meta["name"] not in names and meta["uid"] not in uids, "Duplicate CRD discovery identity")
        names.add(meta["name"]); uids.add(meta["uid"])
    return inventory["items"]


def peat() -> None:
    deadline = time.monotonic() + BUDGET_SECONDS
    guard(deadline)
    resources = manifests("configs/peat", "PeatNode", "peat.dev/v1alpha1", APPS[:-1])
    # kubectl follows every continuation page and propagates collection errors.
    # command() must succeed before its generic v1/List output is interpreted.
    inventory = crd_inventory(json.loads(kubectl(deadline, "get", "customresourcedefinitions", "-o", "json")))
    matches = []
    for value in inventory:
        if (value["metadata"].get("name") == "peatnodes.peat.dev"
                or (value["spec"].get("group") == "peat.dev"
                    and value["spec"].get("names", {}).get("kind") == "PeatNode")):
            matches.append(value)
    require(len(matches) <= 1, "Ambiguous Peat CRD discovery")
    if not matches:
        guard(deadline)
        remaining(deadline)
        print("Peat: UNQUALIFIED — optional PeatNode CRD is absent; no mesh resources were created")
        return
    crd = matches[0]
    crd_contract(crd, "peat.dev", "PeatNode", "peatnodes")
    recorded = create_absent(deadline, resources, crd)
    for value in recorded:
        current = json.loads(kubectl(deadline, "get", *object_args(value), "-o", "json"))
        stable(value, current)
    unchanged_crd(deadline, crd)
    guard(deadline)
    remaining(deadline)
    print("Peat: UNQUALIFIED — five exact CRs admitted with stable UID/spec; reconciliation and live mesh need a pinned operator contract")


def main() -> None:
    require(len(sys.argv) == 2 and sys.argv[1] in ("packages", "peat"), "Expected packages or peat")
    {"packages": packages, "peat": peat}[sys.argv[1]]()


if __name__ == "__main__":
    try:
        main()
    except ownership.OwnershipError as error:
        # These errors contain only fixed local messages and command exit codes.
        print(f"CI Package/Peat qualification failed: {error}", file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError,
            yaml.YAMLError, subprocess.TimeoutExpired):
        # Never echo a potentially sensitive API body, stderr, input or exception.
        print("CI Package/Peat qualification failed; inspect bounded status diagnostics", file=sys.stderr)
        sys.exit(1)
