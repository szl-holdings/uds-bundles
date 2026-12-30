# Disposable CI cluster ownership

The public smoke job uses a cluster name derived from the GitHub run ID and
attempt, with an exclusive kubeconfig and ownership receipt in `RUNNER_TEMP`.
It refuses creation if that cluster, network, container prefix, image volume or
any k3d volume labeled for the cluster already exists. It does not update the
runner's default kubeconfig.

After successful creation, `scripts/ci_cluster.py` records the Docker context and
daemon identity, relevant Docker environment settings, exact network/container
IDs, image-volume identity and kubeconfig digest. Its checks use the k3d 5.8.3
Docker ownership contract: the network has `app=k3d`; nodes carry cluster and
network labels; the image volume carries `app=k3d` and the cluster label.

Every cluster mutation and failure-diagnostic step checks this receipt, the
current Kubernetes context and the complete network/container/volume membership.
Cleanup checks the same identities and deletes only that recorded cluster.
There is no daemon-wide volume prune. If creation or ownership verification
fails before the receipt is written, cleanup skips deletion. Partial resources
remain on the disposable hosted runner until its normal disposal. A context or
identity mismatch after a receipt exists fails cleanup visibly.

k3d can exit zero even when network or volume deletion only emits a warning.
Cleanup therefore verifies the recorded container IDs/names, network ID/name
and named/labeled volumes are absent on the same Docker daemon before removing
the receipt or reporting success. Any residue or failed readback retains the
receipt and fails cleanup.

The receipt is a local accidental-cross-target guard. It is not signed, does not
reserve resources against a concurrent administrator and is not a security
boundary against an actor who can alter the runner or Docker daemon.

## Bootstrap evidence and network prerequisites

The previous smoke run passed storage readiness and Zarf initialization but
timed out while installing the Core admin gateway. A ready gateway pod alone
does not establish a ready LoadBalancer Service. The workflow now collects
bounded Service, EndpointSlice, Deployment and DaemonSet metadata alongside
existing pod/storage/warning-event diagnostics. It does not read Secrets,
ConfigMaps or pod logs.

The subsequent owned-cluster run confirmed the admin LoadBalancer's external IP
remained pending while its pod, endpoint and deployment were ready. The scoped
network prerequisites are documented in [CI_NETWORK_PREREQUISITES.md](CI_NETWORK_PREREQUISITES.md).
They reuse these lifecycle guards and add Service metadata labels to diagnostics
so pool selection can be checked against the actual upstream Service. Core
bootstrap, TLS route acceptance and private GHCR proof remain required; neither
a source test nor this ownership receipt certifies production readiness.

## Validation

Offline tests inject pre-existing resources, failed creation, changed Docker or
Kubernetes contexts, changed daemon/config, replaced kubeconfig, changed resource
IDs, extra network members, extra labeled volumes and invalid run identifiers.
They prove rejection before cleanup/mutation. Existing bootstrap, package-scope,
private-proof and aggregate-gate tests remain in the suite.

Primary k3d 5.8.3 ownership/deletion definitions:

- https://github.com/k3d-io/k3d/blob/v5.8.3/pkg/client/cluster.go
- https://github.com/k3d-io/k3d/blob/v5.8.3/pkg/runtimes/docker/network.go
- https://github.com/k3d-io/k3d/blob/v5.8.3/pkg/runtimes/docker/volume.go
- https://github.com/k3d-io/k3d/blob/v5.8.3/pkg/types/types.go

## Explicit local allocation

The same resource-identity checks also serve the opt-in local demo. Local state
uses an exclusive private allocation and random name; it never substitutes local
identifiers for a GitHub Actions run. The local path rejects `GITHUB_ACTIONS=true`,
noncanonical paths, symlinked or hard-linked context files, and publicly readable
allocation state. Its lifecycle and limitations are documented in
[LOCAL_DEMO_OWNERSHIP.md](LOCAL_DEMO_OWNERSHIP.md).
