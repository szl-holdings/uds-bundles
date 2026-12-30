# Metrics image preparation in the owned CI cluster

The first hosted metrics install at `c3561f0` reached the ordinary Zarf Pod
webhook, which rewrote the public image to the cluster registry. The direct Helm
install had neither seeded that image nor created namespace registry credentials.
Its Pod therefore failed with `ImagePullBackOff` and missing `private-registry`;
the existing raw metrics outcome correctly prevented bootstrap acceptance.

`scripts/ci_metrics_zarf.py` prepares this dependency through the pinned UDS
v0.32.0 CLI's ordinary Zarf v0.77.0 package interface. The package contains exactly
one digest-pinned public metrics image and one inert ConfigMap explicitly scoped
to `metrics-server`. Zarf pushes the image before rendering that manifest and
prepares its managed namespace pull Secret. This uses the existing registry and
Pod admission behavior; it does not bypass admission, use connected mode, disable
TLS, adopt resources, copy credentials by hand, or install another workload.

The package definition and marker are included in the canonical checksum inventory.
The CLI binary is checked against its exact release digest before creation and
again before deployment. Creation uses exclusive local directories, retains the
default SBOM, and captures command output without publishing it. The generated
archive is hashed and checked again before deployment. A real local create took
21.355 seconds; the pinned CLI subsequently inspected the archive and confirmed
one declared image/component/marker, no extra actions or charts, and Zarf v0.77.0.
This package is **unsigned and disposable**, created locally during CI. It is not
a signed production artifact or evidence of rebuilt Core signing. Archive hashes
vary with build metadata; source/image/CLI pins and the same-run receipt bind the
actual archive. See `CI_METRICS_ZARF_PROVENANCE.json` for immutable source evidence.

Before any cluster write, the helper rejects an existing metrics namespace,
rendered chart object or policy, package state, registry/Git pull Secret, marker,
or Helm release. It repeats collision checks after the local build. Deployment
runs only after the existing cluster ownership guard and into the newly created,
UID-bound namespace. The release is the exact raw-manifest name derived by pinned
Zarf; unexpected releases fail. Neither partial failure nor an existing release is
adopted or upgraded. Cleanup remains whole-cluster deletion under the existing
creation receipt; no registry pruning or shared resource removal is added.

The live acceptance path requires the unchanged namespace, marker, package-state
UID, registry Service UID/spec and pull-secret UID/type/managed-by metadata. A
terminating namespace or pull Secret fails. Only metadata projections reach this
helper; state and Helm Secret contents and registry/Git credentials are never
emitted to diagnostics or evidence. Zarf and kubectl internally access the credentials
needed for their normal operation. The Deployment must retain the original public tag-plus-digest;
ready Pods must carry the exact local-registry digest reference, the original-image
annotation, `zarf-agent=patched`, and only the expected pull-secret reference.
All existing serving/kubelet TLS, projected CA, endpoint, current Package condition,
fresh metrics and HPA checks remain required.

The metrics step has a 25-minute outer limit. Installation has a 900-second process
cap, including 300-second create, 300-second deploy and 210-second Helm command
caps; four verification attempts each have 90 seconds, with three 10-second delays.
Five-second termination grace is bounded. Their maximum process/delay budget is
1,315 seconds, leaving 185 seconds in the step. The public job limit is 75 minutes
to accommodate Core, the existing Package/Peat stages, diagnostics and cleanup.
Any timeout or exhausted verification fails the raw metrics gate. These are failure
bounds, not expected runtime; the local create measurement is not hosted deployment
or TLS acceptance. No claim of application login, scaling/load performance,
production certificate rotation, private image access or production readiness is
made by this repair.

The historical Gitleaks finding in the earlier metrics provenance is a verified
public upstream Git blob identifier. That old-repository fingerprint is not
copied into the maintained repository. The canonical provenance names this value
`peer_policy_blob` to distinguish a public source identifier from authentication
material. The source URL and blob value remain unchanged. The repository's
existing Gitleaks configuration and current-tree scan remain active; no path,
rule, general pattern or new fingerprint is ignored.
