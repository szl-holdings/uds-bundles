#!/usr/bin/env bash
# Verify the storage prerequisite used by the pinned Zarf seed registry.
set -euo pipefail

kubectl --request-timeout=15s -n kube-system rollout status \
  deployment/local-path-provisioner --timeout=120s
kubectl --request-timeout=15s get storageclass local-path -o json | python3 -c '
import json, sys
storage = json.load(sys.stdin)
annotations = storage.get("metadata", {}).get("annotations", {})
if storage.get("provisioner") != "rancher.io/local-path":
    raise SystemExit("local-path has an unexpected provisioner")
if annotations.get("storageclass.kubernetes.io/is-default-class") != "true":
    raise SystemExit("local-path is not the default storage class")
print("Local-path provisioner ready; default storage class present")
'
