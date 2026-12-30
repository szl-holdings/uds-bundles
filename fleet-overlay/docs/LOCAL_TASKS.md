# Guarded local build and deployment tasks

Run `uds run …` from `fleet-overlay/`. These tasks use the same explicit private
allocation as [the local structural demo](LOCAL_DEMO_OWNERSHIP.md). They never
adopt an ambient cluster or a mutable `k3d-core:latest` bundle.

| Task | Result and required evidence |
|---|---|
| `dev` | Create fresh owned state; install network, storage/Zarf, immutable Core layers, metrics and namespaces |
| `build` / `build-with-sbom` | Create one local artifact with the default SBOM and a current-source/artifact receipt |
| `deploy-local` | Deploy that exact recorded artifact to owned state after DCP key and Peat CRD checks |
| `deploy-all` | Deploy, validate current Package generations and the DCP read-only runtime, then print configured URLs |
| `validate-dcp-secrets` | Require two distinct valid signing keys; emit no key values |
| `validate-doctrine` | Require exact doctrine bytes from a ready owned a11oy Pod; never substitute source fixtures |
| `status` / `urls` | Show owned Package metadata or configured routes; neither establishes live HTTPS/login acceptance |
| `logs` | Explicit bounded local a11oy logs; select another application with the Python helper's `--app` argument |
| `clean` | Remove only the five demo application namespaces; verify DCP namespace/PVC identities are retained |
| `clean-build` | Remove only the complete verified private artifact allocation |
| `cluster-down` / `cluster-reset` | Deliberately remove the whole owned local cluster, including its DCP data |

`make build` and `make clean` call the same private build and `clean-build`
operations. The Maru `clean` task is different: it removes the five demo
application namespaces while retaining DCP objects. Read the task name and scope
before cleanup. Cluster teardown is not evidence-preserving; back up any data
that must survive removal of the local cluster.

The build command selects the maintained source directory explicitly, even when
the Python helper is invoked from elsewhere. It verifies the source checksum
manifest before and after creation and records the one exact artifact hash in
`.fleet-build/receipt.json`. Creation refuses an existing or partial allocation.
Deployment checks current source, the exact archive, private directory ownership,
regular files and the complete artifact inventory. A failed build creates no
successful-build receipt. Partial/foreign allocations require inspection;
`clean-build` never removes them by guessing ownership. These receipts establish
local input consistency; they do not supply a production package signature.

Provision the DCP signing Secret through the intended secret manager after
bootstrap. The task requires two distinct 64-character lowercase hexadecimal
values; it neither generates them nor emits their bodies. Deployment binds the
Secret's UID and resourceVersion so replacement or rotation during the operation
cannot be accepted as unchanged input. Private DCP image access is also required
for building the package. No credentials are installed by these tasks.

The package currently defaults its optional Peat component on. Deployment
therefore requires its declared CRD contract; it does not silently disable the
component. A CRD or admitted object alone is not an operational mesh. Selecting,
installing and accepting a pinned Peat runtime remains a separate prerequisite.

The package's two source-receipt exports are **client-side files**. Their fixed
relative targets are `./fleet-source-receipts/checksums.txt` and
`./fleet-source-receipts/doctrine-pin.yaml`. The wrapper selects the owned private
allocation as the deployment working directory, creates an exclusive destination
and verifies both output files against source bytes. It does not write to the
client's `/var/szl/receipts`. These source fixtures are not receipts from running
Pods, signed deployment attestations or proof of live doctrine acceptance.

For a custom allocation, use the direct helper consistently:

```sh
python3 scripts/local_demo.py --state-dir /absolute/private/state create
python3 scripts/local_tasks.py --state-dir /absolute/private/state bootstrap
# Provision the required DCP Secret and selected Peat runtime separately.
python3 scripts/local_tasks.py build
python3 scripts/local_tasks.py --state-dir /absolute/private/state deploy
python3 scripts/local_tasks.py --state-dir /absolute/private/state validate
```

Cluster reads and mutations retain ownership checks and bounded command handling.
Mutation is not retried automatically. Source checks, synthetic failures and the
file-only Zarf interface test do not qualify a real local deployment. Actual
workload health, HTTPS, login/provider integration, private access, package
signatures, runtime mesh behavior and production deployment remain separate
acceptance gates. Local `publish` refuses to impersonate the maintained
repository's owner-reviewed release process.
