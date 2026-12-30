# Disposable Fleet namespace prerequisites

The public smoke and `local_demo.py packages` initialize the six declared Fleet
namespaces with `ci_namespaces.py install`, then verify the resulting receipt
before the existing Package convergence gate. The namespace YAML and the strict
300-second Package Ready/current-generation contract are unchanged.

The previous paths created namespaces directly. The pinned Core base package
configures waypoint proxy images in the Zarf registry; its packaged Istio
waypoint template has no agent skip/ignore override. Zarf Pod admission adds a
`private-registry` reference but does not create credentials. Ordinary Zarf
manifest post-rendering initializes registry credentials in each explicit
resource namespace. Direct namespace creation skipped that prerequisite. The
full Fleet Zarf package already includes namespace initialization and remains
unchanged.

The exact earlier run reported five UID-bound `WAYPOINT_TIMEOUT` categories,
with DCP Ready and owned teardown successful. It did not expose the Pod cause.
Cached images can start without another authenticated pull. This repair closes
the demonstrated initialization gap; it does not prove that gap was the sole
cause of the earlier timeout.

The helper reserves a private directory and source/build/receipt paths, verifies
the pinned UDS CLI bytes, and builds a local definition-only package containing
six namespaced ConfigMap markers. It includes no images, actions, scripts or
application workloads. It creates the six unchanged namespaces exclusively and
binds their UIDs/specs and required labels. Existing namespace, package state,
registry/Git credential metadata, Helm release state or marker collisions fail
closed. Source and archive bytes are rechecked before ordinary Zarf deployment.
There is no connected/yolo/adopt mode, agent bypass, credential copying,
signature-verification bypass or change to Core artifacts.

Secret reads in this helper request only the API server's
`PartialObjectMetadata` or `PartialObjectMetadataList` representations, without
a full-object fallback. A short-lived, owned Unix-socket kubectl proxy is confined
to a private directory and fixed GET routes. Each HTTP request runs in a bounded
child process; the proxy group is stopped and reaped on exit. The helper retains
only fixed identity and manager fields, plus fixed Helm release labels. It drops
all annotations, including possible last-applied content. Unsupported metadata
negotiation, malformed/oversized responses and identity changes fail closed.

The pinned Kubernetes 1.35.4 metadata-list transform creates a new nil item
slice for an empty list. Both its ordinary and streaming JSON encoders can emit
`items: null`. The helper requires an explicit `items` field and accepts only
`null` or `[]` as empty, with complete, strictly typed pagination metadata.
Missing items, nonempty lists, wrong types, continuation tokens and nonzero
remaining counts still fail. The earlier published helper accepted only `[]`;
an offline source-derived fixture reproduces that incompatibility. It is not a
captured API response and does not establish which predicate failed in the
earlier hosted run.

Install and verification failures now emit one fixed, allowlisted phase label,
such as `install-helm-absence` or `verify-registry`. Nested operations retain the
innermost recorded phase. Exception types, guards, deadlines and acceptance
predicates remain unchanged; exception messages, command output, API bodies,
credentials and dynamic object fields are never included in these diagnostics.

Registry and package state UIDs and the expected Zarf manager are bound, as is
the exact deployed Helm v1 state. PartialObjectMetadata does **not** expose Secret
type or credential data, so this helper makes no assertion about either or about
successful image pulls. Existing metrics/local-task helpers still use their
previous client-side projections; the stronger server-side representation claim
is specific to this new helper.

The later smoke namespace check uses `ci_namespaces.py active`. It repeats the
same receipt, source/artifact, UID/spec/label, marker and registry-state checks
within the existing 90-second verification deadline, and additionally requires
all six recorded namespaces to report `status.phase: Active`. Each API operation
retains the existing pre/post ownership guard and request/process bounds; a final
guard precedes acceptance. The workflow gives this read-only step a two-minute
ceiling. A missing, replaced, terminating or non-Active namespace, timed-out read,
or ownership change fails the step. This does not establish workload health.

Install has a 300-second deadline, verification 90 seconds, with bounded process
cleanup after expiry. The workflow provides seven minutes for both operations;
its raw namespace outcome is required by the final public gate. Local demo uses
the same helper. Neither installation nor a failed partial attempt is retried or
adopted; creation records remain for inspection until owned cluster teardown.
The receipt is an accidental-replacement check, not a security boundary against
an actor able to modify the same user's files or administer the cluster between
observations.

The package is a locally built, unsigned disposable prerequisite, not a signed
production release or rebuilt Core artifact. Existing release signing/review
gates remain. Hosted Linux must still qualify the actual metadata/proxy API and
namespace preparation, then waypoint/Package readiness. External HTTPS/login,
application workloads, Peat operation and production readiness remain separate.

Exact public source, packaged-layer and offline package-creation bindings are
recorded in `CI_NAMESPACE_PROVENANCE.json`.
The empty-list compatibility proof and its limits are in
`CI_NAMESPACE_COMPATIBILITY_PROVENANCE.json`.
