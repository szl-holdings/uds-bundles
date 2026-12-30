#!/usr/bin/env python3
"""Read reviewed Core content identities; no network, cluster, or signature claims."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

INVENTORY = Path(__file__).resolve().parents[1] / "configs/ci/core-artifacts.json"
NAMES = ("core-base", "core-identity-authorization", "core")
REGISTRY = "ghcr.io/defenseunicorns/packages/uds/"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate Core inventory key")
        value[key] = item
    return value


def reject_constant(_):
    raise ValueError("Nonfinite Core inventory value")


def inventory() -> dict[str, dict]:
    with INVENTORY.open("rb") as source:
        raw = source.read(65537)
    if len(raw) > 65536:
        raise ValueError("Core inventory exceeds metadata bound")
    data = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
    items = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != len(NAMES):
        raise ValueError("Unexpected Core inventory count")
    found = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("package"), dict):
            raise ValueError("Malformed Core inventory record")
        package = item["package"]
        name = package.get("name")
        if not isinstance(name, str) or name not in NAMES or name in found:
            raise ValueError("Unexpected or duplicate Core package role")
        if item.get("repository") != REGISTRY + name:
            raise ValueError("Unexpected Core repository")
        if item.get("package_platform") != {"architecture": "amd64", "os": "multi"}:
            raise ValueError("Unexpected Core package platform")
        if (package.get("version") != "1.5.0" or package.get("architecture") != "amd64"
                or package.get("flavor") != "upstream" or package.get("signed") is not False):
            raise ValueError("Core metadata differs from reviewed release evidence")
        for key in ("index_digest", "amd64_manifest_digest", "config_digest"):
            if not isinstance(item.get(key), str) or not DIGEST.fullmatch(item[key]):
                raise ValueError("Malformed immutable Core digest")
        found[name] = item
    return found


def artifact_ref(name: str, architecture: str = "amd64") -> str:
    if architecture != "amd64" or name not in NAMES:
        raise ValueError("Unsupported Core artifact scope or architecture")
    item = inventory()[name]
    return "oci://" + item["repository"] + "@" + item["amd64_manifest_digest"]


def slim_refs(architecture: str = "amd64") -> list[str]:
    if architecture != "amd64":
        raise ValueError("Unsupported Core artifact architecture")
    items = inventory()
    return ["oci://" + items[name]["repository"] + "@" + items[name]["amd64_manifest_digest"]
            for name in NAMES[:2]]


def full_ref(architecture: str = "amd64") -> str:
    return artifact_ref("core", architecture)


def main() -> int:
    try:
        if len(sys.argv) != 3 or sys.argv[1] not in ("slim", "full"):
            raise ValueError("Usage: ci_core_artifacts.py slim|full amd64")
        refs = slim_refs(sys.argv[2]) if sys.argv[1] == "slim" else [full_ref(sys.argv[2])]
        print("\n".join(refs))
        return 0
    except (OSError, ValueError, TypeError, RecursionError):
        # Neither malformed source content nor arbitrary exception text reaches CI logs.
        print("Core artifact inventory rejected", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
