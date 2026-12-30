# a11oy lean runtime readiness

This bundle implements local health, identity, gates metadata and peer HTTP
reachability. It does not load models or execute llama/qwen inference.

| Endpoint | Meaning | HTTP status |
| --- | --- | --- |
| /api/a11oy/healthz | Local process health, independent of peers | 200 |
| /api/a11oy/v1/mesh | Fresh reachability diagnostics for amaru, sentra, killinchu and rosie | 200, including degraded observations |
| /api/a11oy/v1/reason | Fresh readiness for the same four mesh dependencies | 200 if all four return 200; otherwise 503 |

The existing chart intentionally keeps both Kubernetes probes on local
/healthz. The airgap script deploys a11oy before its peers, so making those
probes depend on all peers would obstruct the ordered rollout.

The mesh diagnostic retains its existing HTTP 200 contract and JSON fields
mesh and all_green. Consumers must inspect all_green and every peer result.
Timeouts, DNS failures, connection refusals and non-200 peer responses make
all_green false. Each request probes all four peers with a two-second socket
timeout per call; observations are not cached. These are socket timeouts, not
a hard deadline for operating-system DNS resolution.

The reason response preserves router, backends and ready. Its ready boolean
is now computed from those fresh observations. The added readiness_scope is
mesh_reachability, and backend_readiness is unverified even when peers are
reachable: the router/backend names are descriptive metadata and peer health
does not establish model availability, successful inference, authorization,
production readiness or deployment evidence.

The shared airgap harness now exits nonzero for any red health probe or a
failed mesh check. Its mesh check requires literal all_green=true, exactly the
four expected names, reachable=true and integer status=200 for every peer,
and no peer error. Invalid JSON, oversized responses, transport errors,
non-200 HTTP and kubectl exec failure also fail. Its HTTP request has an
explicit 12-second socket timeout, allowing the four sequential peer probes.
No changes to sibling bundles or their fixtures are needed.

Run the focused tests only on the Linux cloud host, from the repository root.
Use an isolated cloud Python environment (Python >=3.11) and the existing
pytest runner:

~~~bash
python -m pip install --disable-pip-version-check \
  "fastapi==0.111.0" "httpx==0.28.1" "pytest==9.0.3"
python -m pytest -q uds-bundles/PER_BUNDLE/a11oy/tests
~~~

FastAPI matches this bundle's Dockerfile; httpx and pytest match the existing
repository development pins. Bash and its standard utilities are also
required. Tests use in-process FastAPI requests and isolated CLI substitutes;
all urllib calls are replaced. They cover healthy complete responses,
partial/total outages, timeout/DNS/refusal, non-200 peers, failure/recovery,
local health isolation and the real Bash harness's exit behavior. They create
no cluster, contact no services and need no Docker, Helm, kubectl, credentials
or model downloads.

Validation is pending a run against the exact candidate commit on
forever-home. No tests, builds or deployments were run while authoring this
change on the laptop. A passing focused run would establish these simulated
contracts, not a live airgap deployment.
