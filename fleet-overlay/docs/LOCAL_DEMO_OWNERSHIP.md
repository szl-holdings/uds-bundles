# Owned local structural demo

Run commands from `fleet-overlay/` on a Linux amd64 host with a local Docker
daemon. The default private allocation is `.demo-state/`; choose another absolute,
canonical path with `make STATE_DIR=/absolute/private/path …`. Its parent must
already exist. Windows and macOS execution is not qualified by this path.

Install the tools deliberately before running: k3d 5.8.3 and UDS CLI 0.32.0 must
match the Linux amd64 byte and size pins in `scripts/install_ci_tool.py`; Docker,
kubectl, OpenSSL and Bash must be available. Use the hash-locked Python dependency
in `scripts/requirements-ci-network.txt` in an isolated environment. `make
preflight` verifies these prerequisites without installing tools or restarting a
service. Each mutating invocation rechecks its required pinned tools; cleanup
requires only the k3d pin, Docker and kubectl rather than the installation toolset.

```sh
make preflight
make demo-up
make demo-status
make demo-tear-down
```

`demo-up` allocates a random cluster name and private kubeconfig, installs the
reviewed network prerequisites, verifies local-path storage, downloads the Zarf
seed into the private allocation, initializes Zarf there, deploys the immutable
base and identity Core layers, and requires metrics and current-generation
Package convergence. Optional Peat admission is classified separately and never
establishes mesh operation. The command does not deploy the flagship applications,
seed live receipts, or establish production readiness. Core package byte identity
does not authenticate upstream source equivalence or supply a package signature.

Stages are also available as `cluster-create`, `network-install`, `uds-init`,
`uds-core-deploy`, `metrics-install`, `packages-register`, and `peat-classify`.
They require the same allocation and receipt. An existing allocation is never
adopted by creation. A partial creation retains its state for manual inspection;
without a successful creation receipt, automatic deletion is refused. A failed
mutating stage is not retried automatically. Metrics readback alone has four
bounded attempts after a single installation attempt.

The receipt binds the Docker context and daemon, exact network/container/volume
membership, Kubernetes context and kubeconfig digest. Guards run before and after
stage commands. Commands run in a fresh process session with bounded deadlines;
timeout or cancellation terminates that command's session. Output is withheld to
avoid exposing credentials. Deletion verifies the recorded resources are absent
on the same daemon before removing the allocation. It never prunes global
volumes, switches the default kubeconfig, deletes unrelated state, or treats an
HTTP response from a remote provider as local success.

These guards detect accidental cross-target operations. They do not protect
against an administrator or process that can rewrite the allocation, replace
executables during execution, or control the Docker daemon. Ports 80, 443 and
6550 must be available; collisions fail rather than changing an existing service.

`flagships-deploy` is an explicit legacy workload deployment, separate from the
structural demo. Every rollout failure is fatal; success still requires separate
HTTPS, login, provider and deployment acceptance. `szl-mesh-deploy` refuses an
operational claim until a pinned mesh runtime is selected. `demo-receipts` shows
committed **MODELED** fixtures. `build` creates one private artifact bound to current source checksums. `clean`
removes only that verified build and leaves cluster ownership state intact. See
[LOCAL_TASKS.md](LOCAL_TASKS.md) for build and deployment prerequisites.

The local implementation has offline lifecycle and real synthetic process tests.
No local Docker/Kubernetes execution is claimed from those tests. Hosted CI,
private-image access, TLS discovery, workload acceptance and production deployment
are distinct gates; see [CANONICAL_CI.md](CANONICAL_CI.md).
