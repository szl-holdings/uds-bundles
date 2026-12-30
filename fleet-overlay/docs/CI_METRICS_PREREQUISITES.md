# Disposable CI metrics prerequisite

The slim Core base and identity layers do not include metrics-server. The owned
k3d cluster disables the bundled instance, leaving gateway HPAs without resource
metrics. `scripts/ci_metrics.py` installs the official metrics-server Helm chart
3.13.0 with image 0.8.1 pinned to its Linux amd64 manifest digest. The existing
cluster ownership guard runs before each mutation. An existing namespace,
APIService, release, policy or rendered object causes failure; there is no adoption,
upgrade, partial-run retry or global cleanup.

This is an official chart plus reviewed local policies for disposable CI. It is
not a rebuilt or signed UDS Core package. Existing Core/Zarf signing, DCO, review,
private-image and aggregate gates remain applicable and unchanged. DCO-signed contribution and maintainer
merge review remain required. Immutable artifact provenance is
recorded in `CI_METRICS_PROVENANCE.json`; digests prove byte identity, not an upstream
signature or maintainer approval. Official image index and child-manifest bytes
were checked. The subsequent Zarf integration qualification also downloaded the
declared image into a locally built, unsigned package; see `CI_METRICS_ZARF.md`.

Both TLS boundaries are configured before installation. The chart generates a
two-day serving certificate with its Service DNS identities and uses that public
certificate as APIService trust. Certificate verification remains enabled. The
metrics client uses the projected service-account root CA for the kubelet; no
insecure kubelet flags or unauthenticated `/metrics` export are permitted. The
unchanged upstream chart and Core optional ServiceMonitor use certificate bypasses,
so those defaults and the optional monitor are deliberately excluded. No Prometheus,
exporter, cert-manager or other observability package is installed.

The companion Package and PeerAuthentication retain the exact Core 1.5.0
network/service-mesh contract. Port 10250 remains permissive for node-origin Istio
mTLS while the metrics application still verifies and authenticates TLS. The
Package must be Ready with its current generation reconciled. The live probe checks:

- Installed object UIDs, unchanged policies, APIService Service identity and CA hash.
- APIService Available, live Deployment/Pod arguments, exact pinned image and Service
  endpoints belonging to ready metrics Pods. Both the Service and EndpointSlice
  must preserve the official chart's `appProtocol: https`; the EndpointSlice fixture
  derives this field and the resolved named port from the real chart objects.
- An unshadowed, read-only projected service-account CA path and an actual kubelet
  TLS handshake using that CA with the node InternalIP SAN and port 10250.
- Fresh authenticated node and both gateway Pod metrics, including every ready
  gateway container, and active gateway HPAs with numeric current resource metrics.
- Stable HPA UID/spec/resourceVersion and optional generation presence/value across
  readback. Kubernetes 1.35's HPA strategy omits metadata.generation and its controller
  omits observedGeneration. An absent generation is valid; malformed values, presence
  changes, or a supplied observedGeneration without a matching typed generation fail.
  Fresh underlying samples and active conditions remain required; no generation is invented.

Samples must have positive collection windows of at most 90 seconds and timestamps
at most 90 seconds old, with up to five seconds of forward clock tolerance. All
accepted samples are rechecked when the proof finishes. The workflow permits a
bounded sampling/HPA reconciliation delay; exhausted retries fail the existing
final bootstrap gate. It never treats `continue-on-error` as acceptance.

Offline tests exercise the real hash-checked official chart using pinned Helm
3.19.2 and real OpenSSL, including wrong-host/unrelated-CA negative controls and
the insecure default chart. Fixture tests inject ownership collisions, substitutions,
stale/invalid samples and workflow failures. These tests do not create a cluster.
Hosted installation, CA/SAN compatibility, Package readiness, endpoint readback and
HPA acceptance remain required. A successful smoke is not a scaling/load test,
production certificate rotation plan, application login proof or production readiness.
No TLS private keys or Secret data are written into evidence; chart rendering is
captured in memory and runtime Secret inspection requests only the UID or a fixed metadata/type projection;
no credential bodies are requested.

## Upstream source and notices

`configs/ci/metrics-policy.yaml` is derived from Defense Unicorns UDS Core commit
`ab4d223e98de265643110d5703d326f41275fccf`, specifically
`src/metrics-server/chart/templates/uds-package.yaml` and
`src/metrics-server/chart/templates/peerauthentication/metrics-api.yaml`.
The original copyright and dual SPDX license notice are preserved. Verbatim upstream
license files are retained in `docs/third-party/uds-core/`. This repository's
root license does not relicense that copied policy. The upstream license and source
are available at:

- https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/LICENSE.md
- https://github.com/defenseunicorns/uds-core/tree/ab4d223e98de265643110d5703d326f41275fccf/src/metrics-server
- https://github.com/kubernetes-sigs/metrics-server/tree/metrics-server-helm-chart-3.13.0/charts/metrics-server
- https://github.com/kubernetes/kubernetes/blob/v1.35.4/pkg/controller/podautoscaler/horizontal.go
- https://github.com/kubernetes/kubernetes/blob/v1.35.4/staging/src/k8s.io/endpointslice/utils.go

The official chart remains an external pinned download under its own upstream
license. No upstream signing key, approval or commercial-license entitlement is
asserted by this change.

## HPA readback compatibility and failure location

The first Zarf-integrated hosted run completed installation in 38.129 seconds and
showed a ready metrics Pod, then failed all four verification attempts with a
sanitized `KeyError` diagnostic. Its exact thrown field was not captured. Independent
source review and an exact old-verifier negative control established one concrete
defect: a valid HPA with omitted `metadata.generation` raised `KeyError('generation')`.
The fix preserves mandatory UID/spec/resourceVersion, detects deletion and any change
in generation presence/value, and validates matching integer generations when supplied.
It retains all active-condition, numeric/current metric, freshness, TLS and image checks.

Verification now labels failures with fixed local phase names. Unexpected exception
values and API bodies remain redacted; the phase is diagnostic context, not acceptance.
Kubelet endpoint JSON intentionally uses uppercase `Port` in this Kubernetes version;
that access remains unchanged. Pinned source bindings are in
`CI_METRICS_READBACK_PROVENANCE.json`. This delta is intended for the maintained
`uds-bundles/fleet-overlay` lane. Historical PR24 qualification is not canonical delivery.
