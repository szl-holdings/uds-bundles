# CI Package convergence and optional Peat scope

The public smoke cluster now distinguishes API admission from operator
reconciliation. Its fixed six Fleet Package manifests are created only when all
six identities are absent. Creation is atomic per object; a collision after the
preflight fails instead of adopting or updating the resource.

The helper binds the API-accepted UID, exact spec and positive generation. It
requires every Package to retain that identity/spec/generation, have phase
`Ready`, exactly one `Ready=True` condition, and an `observedGeneration` equal to
its current generation. Pending, retrying, missing/stale observations or a false
condition cannot pass. Terminal failure, deletion, replacement, malformed status,
API errors and changed CRD identity/spec also fail. A single monotonic five-minute
deadline bounds commands, the ownership guard itself, polling and final acceptance.
The owned-cluster guard runs before and after every API command. No Secret data,
controller logs, external credentials or new workloads are read or installed.

These requirements follow pinned Core 1.5.0 source. The successful reconciler sets
Ready, a true readiness condition and the current generation; its failure helper
retries and then marks Failed. `ReconciliationComplete` alone proves nothing:
Core uses that reason with false conditions too. The actual packaged CRD applies
SSO defaults; the manifests now declare those defaults explicitly so strict
admission binding is preserved. The pinned CRD replay is documented in
[SSO_PACKAGE_CONTRACT.md](SSO_PACKAGE_CONTRACT.md).
The metrics prerequisite's existing current-generation Package check now also
requires exactly one `Ready=True` condition; its TLS, freshness and HPA checks
remain intact.

On a distinct observed retry, [bounded Event diagnostics](CI_PACKAGE_EVENTS.md)
can emit a fixed source-backed failure category for the already bound Package.
They retain the same deadline and ownership guards; raw messages and provider
details are never emitted. Diagnostic absence or failure cannot qualify readiness.

Peat remains an optional repository component requiring a separately installed
operator. The CI helper reads CRD discovery explicitly. `kubectl get
customresourcedefinitions -o json` normalizes its collected results to a generic
`apiVersion: v1`, `kind: List`; the helper validates that exact envelope and every
contained CRD's API/kind and identity. It rejects malformed/duplicate items and
explicit incomplete pagination. Kubectl follows continuation pages, and any
collection error returns a failing exit even when partial JSON was printed.
That exit is checked before parsing, so partial stdout cannot become absence.
The empty generic list uses `items: []`, unlike the separately reviewed typed
metadata-list null representation. The source and actual synthetic-client
evidence are recorded in `CI_PEAT_DISCOVERY_PROVENANCE.json`.

A confirmed missing
PeatNode CRD performs no write and reports **UNQUALIFIED**. Discovery/access errors,
malformed or ambiguous definitions, an unserved API version, or an unestablished
CRD fail. With a compatible established CRD, only the five exact repository
PeatNode resources may be created, after rejecting existing identities. CRD
identity/spec and admitted resource UID/spec/generation are rechecked. Admission
errors propagate. The successful admission path still reports **UNQUALIFIED**:
no pinned Peat reconciliation/status contract or live mesh acceptance exists.
No operator is installed and no invented status interpretation is used.
This optional classifier does not alter `local_tasks.py deploy`: the complete
Fleet package still requires an established compatible Peat CRD before deploy.

Both helper results are copied to the GitHub job summary. Shell pipeline failure
propagates, and raw Package/Peat outcomes gate the final public result. A successful
Peat step means its optional admission scope was classified, never that the mesh
is operational. Private DCP and the existing aggregate gate remain unchanged.

Current Package readiness proves operator convergence only. Application workload
execution, credential consumption, live OIDC routing, TLS/SNI trust, browser
login, Peat operation and production deployment require
separate acceptance. The existing namespace check and external HF health advisory
do not replace those checks.

Pinned primary sources at `ab4d223e98de265643110d5703d326f41275fccf`:

- [Package reconciler](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/pepr/operator/reconcilers/package-reconciler.ts), blob `2184f874befc21eb10728eefb0ee2960cef4098a`.
- [Readiness and failure helpers](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/pepr/operator/reconcilers/index.ts), blob `ef72346a3faeaffa080f24a3d70fad81be17ebc9`.
- [Package registration](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/pepr/operator/index.ts), blob `4d8cee12996498448d6e80e74d7f70fa4e677e48`.

The public and local demo paths first require the owned namespace prerequisite in
[CI_NAMESPACE_PREREQUISITES.md](CI_NAMESPACE_PREREQUISITES.md). Its registry
metadata checks do not replace the strict Package convergence contract above.
