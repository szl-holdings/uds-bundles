# szl-fleet-overlay: consolidated into uds-bundles/fleet-overlay

> **Restored and consolidated on 2026-12-16.** This directory is the maintained home of the
> content that lived in [szl-holdings/szl-fleet-overlay](https://github.com/szl-holdings/szl-fleet-overlay) (source commit
> [79ec6351daf9](https://github.com/szl-holdings/szl-fleet-overlay/commit/79ec6351daf9cf3acf3505a50d112ee8b0f06a13)). The old repository stays
> available as the historical record; make changes here.
>
> Copied: 48 files. Not copied: repository boilerplate (.github, LICENSE, CODEOWNERS and
> similar, which uds-bundles already has at its root), and on purpose: nothing beyond repository boilerplate.
> Links to the old repository's tree in the Markdown files were rewritten to point here.

The active root Fleet source and disposable smoke workflows are described in
[`docs/CANONICAL_CI.md`](docs/CANONICAL_CI.md). Historical repository CI and release
artifacts do not qualify this maintained copy.

---

# szl-fleet-overlay — SZL Fleet Deployment Overlay

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg?style=flat-square)](LICENSE)

**Doctrine v11 LOCKED 749/14/163** · Λ = Conjecture 1 · SLSA L1+L2 honest (NOT L3) · Kernel `c7c0ba17`

UDS Operator packages, Helm chart, and Zarf bundle for five SZL flagship surfaces plus the Defensive Control Plane.

> **Trademark / non-affiliation notice.** SZL Holdings' use of "UDS" references Defense Unicorns' Unified Defense Stack (USPTO Serial 99831122). SZL Holdings is **not affiliated with Defense Unicorns**. SZL contributions to the UDS ecosystem are made through upstream PRs. The **UDS Core** runtime remains an external deployment dependency. A pinned, licensed Package CRD fixture and scoped companion policy are included for validation; their upstream notices and license are retained under `docs/third-party/uds-core/`. See https://defenseunicorns.com/uds

Layers doctrine-pinned, hash-chained modeled receipt fixtures on top of UDS Fleet. The post-merge release workflow separately emits the signed Zarf artifact and DSSE SBOM attestation.

**Deployment story:** this overlay is the UDS Operator entry point. Bundle manifests live in [uds-bundles](https://github.com/szl-holdings/uds-bundles); air-gap deploy procedures in [szl-uds-deployment](https://github.com/szl-holdings/szl-uds-deployment); the CRDT coordination layer is [szl-mesh](https://github.com/szl-holdings/szl-mesh).

## Prerequisites

- [Zarf](https://docs.zarf.dev/getting-started/install/) v0.77+
- [UDS CLI](https://uds.defenseunicorns.com/docs/getting-started/) v0.32+
- [cosign](https://docs.sigstore.dev/cosign/installation/) v2.2+ (for signature verification)
- A separately qualified UDS Core cluster for the release path below. For a disposable Linux amd64 structural demo, use the owned lifecycle in [LOCAL_DEMO_OWNERSHIP.md](docs/LOCAL_DEMO_OWNERSHIP.md).

## Owned local task entrypoints

Use `uds run dev` for a fresh owned structural bootstrap and explicit `uds run build` /
`uds run deploy-all` for the later artifact and DCP path. See
[LOCAL_TASKS.md](docs/LOCAL_TASKS.md) for required keys/private access, source-bound
builds, client-side receipt export and the distinct cleanup scopes. Historical
release commands below do not qualify the new canonical source or a deployment.

## Quickstart — Register the Fleet and Deploy DCP

```bash
# Pull the v0.2.0 overlay (register five pre-existing flagships; deploy DCP)
zarf package pull oci://ghcr.io/szl-holdings/packages/szl-fleet-overlay:0.2.0 --architecture amd64

# Download the durable verification bundle from the matching GitHub release
gh release download v0.2.0 --repo szl-holdings/szl-fleet-overlay \
  --pattern 'zarf-package-szl-fleet-overlay-amd64-0.2.0.tar.zst.cosign.bundle'

# Verify before deploying
cosign verify-blob \
  --certificate-identity "https://github.com/szl-holdings/szl-fleet-overlay/.github/workflows/zarf-package-sign.yml@refs/tags/v0.2.0" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --bundle zarf-package-szl-fleet-overlay-amd64-0.2.0.tar.zst.cosign.bundle \
  zarf-package-szl-fleet-overlay-amd64-0.2.0.tar.zst

uds zarf package deploy zarf-package-szl-fleet-overlay-amd64-0.2.0.tar.zst --confirm
```

Before full Fleet Zarf deployment, create the declared namespaces with `configs/namespaces.yaml` and create `szl-defensive-control-plane-signing-keys` in `szl-defensive-control-plane` with two different 64-character lowercase hexadecimal values named `event-root-key-hex` and `evidence-key-hex`. Generate them independently through the cluster secret manager; never commit them. Zarf vendors the private DCP image into its seed registry. For direct Helm installs, set `apps.defensiveControlPlane.imagePullSecretName` to an existing `kubernetes.io/dockerconfigjson` Secret.

The full Fleet Zarf package performs normal registry initialization for its application namespaces during deployment. On a Zarf-enabled cluster, direct Helm or manual Package paths require that initialization before creating Package CRs; plain namespace creation is insufficient. For a fresh disposable cluster, use the maintained [owned local demo](docs/LOCAL_DEMO_OWNERSHIP.md) and its [namespace prerequisite](docs/CI_NAMESPACE_PREREQUISITES.md). That helper is limited to fresh owned CI/demo allocations; it is not a production or existing-cluster initialization tool. The guarded `local_tasks` bootstrap followed by full Fleet deployment retains its existing sequence.

The DCP image is private while this overlay repository is public. Do not grant the public repository package-wide Actions access: GitHub warns that forks of a public repository may then be able to access a private package. Credentialed CI and the tag publisher instead require `DCP_PULL_USERNAME` and `DCP_PULL_TOKEN` Actions secrets for a dedicated low-privilege principal whose classic token has `read:packages` only. GitHub withholds those secrets from fork and Dependabot pull requests; those events explicitly report private-image pull, container self-smoke, and full Zarf build as `UNAVAILABLE` while public structural gates continue. Trusted same-repository PRs, pushes, and dispatches fail closed when either secret is absent. The `v0.2.0` publisher also fails closed until both secrets exist.

The DCP Service is cluster-only and default-deny. This release creates no public gateway, ingress, OIDC claim, provider connector, event-ingestion API, approval API, or execution API. Its status routes are `/livez`, `/readyz`, `/api/build-info`, `/api/lanes`, and `/api/v1/lanes`; they continue to report external connectors unavailable and production operation false.

## Runtime demonstration

The two products run live on Hugging Face — same payload, different runtime:
- **a11oy:** [szlholdings-a11oy.hf.space](https://szlholdings-a11oy.hf.space)
- **killinchu:** [szlholdings-killinchu.hf.space](https://szlholdings-killinchu.hf.space)

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|-------------|-----|
| Package CR in `Pending` | Istio not ready | Wait for UDS Core istio-system; `kubectl get pods -n istio-system` |
| SSO redirect loops | Keycloak client not registered | Re-run `uds deploy` to sync SSO CRs |
| `zarf: permission denied` | Registry auth | `zarf tools registry login ghcr.io` |
| Pods not starting | Image pull backoff | Check GHCR token; `kubectl describe pod -n szl-<flagship>` |
| cosign verify fails | Wrong bundle filename | Match exact tag from release assets |
| Bad version deployed | Need to revert to last known-good | See [Rollback](docs/WARHACKER_DEMO_RUNBOOK.md#49-rollback--revert-the-overlay-to-a-known-good-version) (`helm rollback` / redeploy prior OCI tag / git-tag revert) |

---

<!-- Doctrine: v11 LOCKED 749/14/163 at kernel commit c7c0ba17 | Λ = Conjecture 1 | SLSA L1+L2 honest (NOT L3) | Section 889 = 5 vendors -->



`szl-fleet-overlay` registers the SZL applications — the **a11oy** command platform (and its policy, memory and operator capability services) plus **killinchu** (drones & vessels) — as first-class UDS-managed applications running on top of [UDS Core](https://github.com/defenseunicorns/uds-core). The per-service workload names below retain the original internal identifiers.

It provides:

1. **UDS `Package` CRs** for each application — Istio routing, NetworkPolicy, SSO (Keycloak), and portal tiles
2. **Doctrine-pinned evidence**: deterministic source checksums and modeled hash-chain fixtures; the `v0.2.0` tag workflow requires its target on protected main history, then produces the outer cosign bundle and DSSE SBOM attestation
3. **Three deployment variants**: pure Zarf (air-gap canonical), Helm chart (GitOps), peat-mesh-node (CRDT sync)

All variants share the same `Package` CR definitions in `configs/packages/` but differ in how application workloads are delivered.

See [`SZL_FLEET_OVERLAY_DESIGN.md`](https://github.com/szl-holdings/uds-bundles/blob/main/fleet-overlay/SZL_FLEET_OVERLAY_DESIGN.md) for full architecture, Package CR spec, and receipt generation details.

---

The pinned Zarf seed registry uses a persistent volume. Both CI and `make cluster-create`
retain k3s local-path storage; `make uds-init` checks that its provisioner is ready and
its StorageClass is default before initializing Zarf. An existing cluster created with
local storage disabled will fail this check; inspect or deliberately recreate that test
cluster instead of assuming a memory limit caused bootstrap failure.

CI runs modeled receipt diagnostics even after a bootstrap failure, then requires successful
cluster, storage, Zarf and UDS Core outcomes. A skipped or failed bootstrap stage fails the
public job. Forks retain the separate explicitly unavailable private-image policy; passing
public checks does not prove private-image access or production readiness.

Core OCI artifacts are Zarf packages. CI and the explicit local structural demo
deploy the digest-pinned `core-base` layer, then `core-identity-authorization`, using
`uds zarf package deploy`. The separate `uds-bundle.yaml` preserves its full-Core
scope and pins that package's index. The reviewed identities live in
`configs/ci/core-artifacts.json`; byte identity does not establish a Core signature
or authenticated artifact-to-source mapping. Package availability and application
configuration remain live prerequisites; valid command shape alone does not
establish deployment success.

## Fleet Application Inventory

| App / capability        | Namespace      | Port | SSO Client ID       | Peat Node |
|-------------------------|---------------|------|---------------------|-----------|
| a11oy (command)         | `szl-a11oy`   | 8080 | `uds-szl-a11oy`     | Yes       |
| a11oy — policy/gate     | `szl-sentra`  | 8080 | `uds-szl-sentra`    | Yes       |
| a11oy — memory          | `szl-amaru`   | 8080 | `uds-szl-amaru`     | Yes       |
| a11oy — operator        | `szl-rosie`   | 8080 | `uds-szl-rosie`     | Yes       |
| killinchu               | `szl-killinchu`| 8080 | `uds-szl-killinchu` | Yes       |
| defensive control plane | `szl-defensive-control-plane` | 8080 | None | No |

The five flagship surfaces use the UDS tenant gateway and `/szl-operators` SSO gate. The Defensive Control Plane remains cluster-only, has no SSO claim, and is pinned to source `cbb7bddf0b584987830617e68725e36e9ed27434` and image digest `sha256:01f1fa2d3a4eb3cffb873f7393b64050df77f4383fa9d219163fa0be0bd6dce6`.

---

## Three Deployment Variants

### Variant 1 — Pure Zarf (canonical air-gap)

Produces a self-contained `.tar.zst` requiring only `zarf init` and `zarf package deploy`.

```bash
# Build
uds zarf package create . -a amd64 --confirm

# Deploy
uds zarf package deploy zarf-package-szl-fleet-overlay-amd64-0.2.0.tar.zst --confirm
```

Use `tasks.yaml` (Maru) for local build and verification. Canonical publication is tag-workflow-only:

```bash
uds run build
uds run sign-receipts
uds run validate
```

### Variant 2 — Helm Chart (GitOps / ArgoCD / Flux)

Helm does not create the target application namespaces or any Secret values. On Zarf-enabled clusters, initialize each application namespace through the normal Zarf deployment path before this direct Helm install; applying `configs/namespaces.yaml` alone does not initialize registry access for operator-created waypoint Pods. The full Fleet Zarf variant already performs that initialization. Provision the two DCP signing keys and—when pulling directly from private GHCR—precreate a registry Secret and set `apps.defensiveControlPlane.imagePullSecretName` before running the commands below. `--create-namespace` creates only `szl-system`. For fresh disposable clusters, follow the [owned local demo](docs/LOCAL_DEMO_OWNERSHIP.md) and [namespace prerequisite scope](docs/CI_NAMESPACE_PREREQUISITES.md).

The DCP PVC carries `helm.sh/resource-policy: keep`; ordinary Helm uninstall and `uds run clean` preserve its SQLite evidence. Zarf removal is not claimed to preserve evidence. Destructive evidence removal is a separate, explicit operator action after an off-cluster backup and is intentionally not automated here.

```bash
# Install with prod values
helm upgrade --install szl-fleet-overlay ./chart \
  -n szl-system --create-namespace \
  -f chart/values/prod.yaml

# Dev values
helm upgrade --install szl-fleet-overlay ./chart \
  -n szl-system --create-namespace \
  -f chart/values/dev.yaml
```

The chart renders the same Package CRs as the Zarf variant, parameterized via `chart/values.yaml`.

### Variant 3 — Peat Mesh Node (CRDT state sync)

The peat-mesh-node variant wraps the fleet overlay with `peat-node` sidecars, enabling Automerge+Iroh QUIC CRDT-based state sync between SZL applications.

Configs live in `configs/peat/`. Deploy via the Zarf or Helm variant — peat mesh nodes are an optional component (`required: false, default: true` in `zarf.yaml`).

---

## Bootstrap and deployment order

For the owned local structural demo, run `make preflight` then `make demo-up` from
this directory. The wrapper requires storage, Zarf initialization, digest-pinned
Core base/identity packages, authenticated metrics, and Package readiness in that
order. It records local ownership and propagates stage failures. Use `make
demo-tear-down` for scoped cleanup. See
[LOCAL_DEMO_OWNERSHIP.md](docs/LOCAL_DEMO_OWNERSHIP.md) for prerequisites and limits.

Release deployment still requires a separately qualified full-Core environment,
the artifact verification above, private DCP image access, provisioned signing
Secrets, and owner-controlled deployment acceptance. HTTPS checks must validate
the certificate and hostname; the local structural demo supplies no production
TLS, login, provider, or Peat mesh acceptance.

---

## Repository Layout

```
szl-fleet-overlay/
├── zarf.yaml                          # Pure-Zarf variant (canonical source)
├── uds-bundle.yaml                    # UDS Bundle for fleet deployment
├── tasks.yaml                         # Maru build/deploy tasks
│
├── chart/                             # Helm variant
│   ├── Chart.yaml
│   ├── values.yaml
│   ├── values/
│   │   ├── dev.yaml
│   │   ├── staging.yaml
│   │   └── prod.yaml
│   └── templates/
│       ├── _helpers.tpl
│       ├── package-{app}.yaml         # Six UDS Package CR templates
│       └── workload-defensive-control-plane.yaml
│
├── configs/
│   ├── packages/                      # Six Package CR YAMLs
│   ├── workloads/                     # DCP PVC, Deployment, Service, policy
│   └── peat/                          # Five legacy Peat mesh node configs
│
└── receipts/                          # Doctrine-pinned receipts
    ├── checksums.txt                  # deterministic source checksum manifest
    └── doctrine-pin.yaml             # Doctrine version lock record
```

---

## Compliance Posture

| Control              | Status                                    |
|----------------------|-------------------------------------------|
| SLSA Level           | L1+L2 (honest attestation only — NOT L3)  |
| Doctrine             | v11 LOCKED — 749/14/163 — kernel `c7c0ba17` |
| Λ                    | Conjecture 1 (NEVER theorem)              |
| Section 889 vendors  | 5 — Huawei, ZTE, Hytera, Hikvision, Dahua (excluded) |
| Not Iron Bank certified | Not used or required |
| FedRAMP              | NOT claimed                               |
| CMMC                 | NOT claimed                               |
| SWFT                 | NOT used                                  |
| DoD identity         | NOT present                               |

---

## Prerequisites

- [`uds-cli`](https://github.com/defenseunicorns/uds-cli) ≥ 0.16
- [`zarf`](https://github.com/defenseunicorns/zarf) ≥ 0.38
- `helm` ≥ 3.14 (Helm variant only)
- `cosign` ≥ 2.2 (receipt verification)
- `kubectl` with cluster access running UDS Core

---

## License

Apache-2.0. See [LICENSE](LICENSE).

## Contributing

DCO required. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Security

See [SECURITY.md](SECURITY.md) for honest disclosure of our security posture.

---

## UDS Package CRs — `uds-packages/` Directory

> **Gap 2 fix (P0, Warhacker June 9):** Added `uds-packages/` alongside the existing
> `configs/packages/` directory. These are the canonical, stand-alone Package CR YAMLs
> for use when deploying SZL flagships independently of the full fleet overlay chart.

The UDS Operator watches `Package` CRs in each flagship namespace. Without a Package CR,
UDS Core is blind to the workload — no Istio integration, no auto-generated NetworkPolicy,
no Keycloak SSO client, no ServiceMonitor.

### Package CR locations

| File | App / capability | Namespace |
|------|------------------|-----------|
| `uds-packages/a11oy.yaml` | a11oy (command) | `szl-a11oy` |
| `uds-packages/sentra.yaml` | a11oy — policy/gate | `szl-sentra` |
| `uds-packages/amaru.yaml` | a11oy — memory | `szl-amaru` |
| `uds-packages/rosie.yaml` | a11oy — operator | `szl-rosie` |
| `uds-packages/killinchu.yaml` | killinchu | `szl-killinchu` |
| `uds-packages/defensive-control-plane.yaml` | defensive control plane | `szl-defensive-control-plane` |

### Apply stand-alone Package CRs

UDS Core must be running and, on Zarf-enabled clusters, each target namespace must have normal Zarf registry initialization before these commands. Plain namespace creation or reapplying a Package does not supply it. The full Fleet Zarf package initializes its namespaces; fresh disposable users should use the [owned local demo](docs/LOCAL_DEMO_OWNERSHIP.md), whose [namespace helper](docs/CI_NAMESPACE_PREREQUISITES.md) refuses existing allocations and is not a production or general existing-cluster tool.

```bash
# Apply only after UDS Core and normal Zarf namespace initialization
kubectl apply -f uds-packages/a11oy.yaml

# Apply all at once
kubectl apply -f uds-packages/

# Verify operator reconciliation
kubectl get packages -A
kubectl describe package szl-a11oy -n szl-a11oy
```

### Package CR fields

Each Package CR configures:
- **`spec.network.expose`** — Istio VirtualService + tenant gateway ingress
- **`spec.network.allow`** — UDS-managed NetworkPolicy rules (egress to Keycloak, Peat mesh, etc.)
- **`spec.sso`** — Keycloak OIDC client registration (group-gated to `/szl-operators`)
- **`spec.monitor`** — Prometheus ServiceMonitor for the metrics endpoint

These are rendered from the Helm chart `_helpers.tpl` `szl-fleet.package` template when
deploying via the Helm variant, and applied directly via the Zarf `szl-<flagship>-package`
component.
