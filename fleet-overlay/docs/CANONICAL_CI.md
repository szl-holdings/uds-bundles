# Maintained Fleet source and CI

`szl-holdings/uds-bundles/fleet-overlay` is the maintained Fleet directory.
Consolidation PR120 copied the application sources but intentionally omitted the
historical repository's `.github` directory. The historical Fleet PR24 repairs
therefore did not update this maintained copy or create active checks here.

The repository root now contains two scoped workflows:

| Root workflow | Scope |
| --- | --- |
| `.github/workflows/fleet-overlay-ci.yml` | Source checksums, real Helm rendering, Package schema/substitution contracts and failure-injection tests |
| `.github/workflows/fleet-overlay-smoke.yml` | Owned disposable cluster, network and metrics prerequisites, current Package reconciliation, optional Peat admission classification, and separately gated private DCP proof |

Both run source-consuming shell steps from `fleet-overlay/`, watch the entire Fleet subtree,
and can be dispatched explicitly. Artifact action paths remain relative to the
repository root. Tests load these active root workflows; there are no nested
Fleet workflow copies. The aggregate smoke gate has no checkout and explicitly
runs from the existing workspace root; it reads only dependency result values.
The existing chart lint and repository-wide checks remain
in place. No release workflow or publisher certificate identity is transplanted
from the historical repository.

The smoke jobs install k3d 5.8.3 and UDS CLI 0.32.0 from their official release
assets through `scripts/install_ci_tool.py`. Exact byte sizes and SHA-256 pins
are checked before the first execution. Each tool gets an exclusive directory
under the runner's temporary path; existing directories fail closed and no shared
system binary is replaced. The k3d pin comes from the official v5.8.3
[`checksums.txt`](https://github.com/k3d-io/k3d/releases/download/v5.8.3/checksums.txt).
The UDS pin is the same independently verified release asset recorded in
`CI_METRICS_ZARF_PROVENANCE.json`. These byte bindings do not assert release
signature verification.

The smoke aggregate requires its public and private jobs to succeed. A trusted
event without the dedicated DCP read credential fails private proof; fork events
retain an explicit unavailable classification and never receive that credential.
The public job can continue to produce independent diagnostics when private
access fails. This is a disposable CI exercise, not a production deployment.

Package admission does not prove application connectivity. OIDC gateway routing,
live certificate trust, Peat runtime, approved application images and full
frontend/backend acceptance still need their own evidence. Existing demo
workload manifests and modeled receipts are recipes and fixtures, not runtime
receipts. See the Package, network, metrics and convergence contract documents
for the exact acceptance boundaries.

Historical package-release commands and certificate identities in the demo
runbook refer to the old repository's artifacts. They do not authorize a new
canonical release. This change preserves repository signing, DCO and owner-review
requirements; it neither changes release policy nor claims a signed Core rebuild.
