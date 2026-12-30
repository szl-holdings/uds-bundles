# Bounded Package Event diagnostics

The public Package gate reads diagnostic Events only after the current object
passes the existing strict UID, API, kind, namespace, name, spec and generation
checks and enters `Retrying`. This does not change any readiness predicate. The
previous hosted run created and bound all six Packages; DCP became Ready while
five SSO Packages retried. That run did not expose the reconciliation cause.

The query uses the recorded namespace and UID, `type=Warning`, and
`reason=ReconciliationFailed`. The returned core/v1 EventList and every Event
are checked locally against the pinned operator producer: namespace, all five
`involvedObject` fields, and `reportingComponent=uds.dev/operator`. Foreign or
malformed evidence invalidates the diagnostic read. Event fields are not used
to discover or adopt a Package. This attribution contract is not a signature
or proof of which Kubernetes principal created the Event.
Raw typed Kubernetes EventList encoding can omit an item's `apiVersion` and
`kind`; absence inherits the verified outer `v1/EventList` type. Explicit wrong,
empty or null values are rejected, and involved-object API/kind remain required.

Collection happens once for each observed retry attempt 1–4, plus at most one
fallback for an absent or invalid attempt counter, per recorded UID. It is not
performed after the readiness deadline. The read command timeout is capped at
five seconds and by the original five-minute budget. Process cleanup has a
bounded grace period; ownership checks and final acceptance still require the
original deadline. The existing process-group runner caps combined stdout/stderr
at 4 MiB and reaps its subprocesses. Before
JSON parsing, the payload is capped at 64 KiB UTF-8; at most 32 Events and a
4096-byte message per Event are accepted. Duplicate JSON keys, nonfinite
numbers, invalid Unicode, malformed types and incomplete pagination fail the
diagnostic. No continuation pages are fetched. Ownership guards run before and
after the read, and deadline expiry or guard failure remains fatal.

Only fixed labels are printed; raw Event bodies, message suffixes, exception
values, conditions, provider errors, reporting instances and Secret data are
never printed or saved. The source-bound mapping is:

| Label | Matching contract |
| --- | --- |
| `KEYCLOAK_CLIENT_SYNC` | Fixed prefix with the recorded client, namespace and Package name |
| `KEYCLOAK_HTTP_400/401/403/404/409/429/500/502/503/504` | After that exact client prefix, only one of these literal status-plus-comma prefixes; all remaining content withheld |
| `WAYPOINT_CREATE` | Fixed waypoint-creation error prefix |
| `WAYPOINT_TIMEOUT` | Entire message with expected waypoint/namespace and a bounded decimal elapsed time |
| `AUTHSERVICE_POLICY` | Fixed policy-update prefix with recorded client and namespace |
| `AUTHSERVICE_CONFIG_WRITE` | Exact outer configuration-write error |
| `SERVICE_MONITOR` | Fixed prefix with the recorded Package name |
| `IDENTITY_UNAVAILABLE` | Exact missing identity-package error |
| `RETRY_BACKOFF` | Exact normal retry notice for 3, 9, 27 or 81 seconds |
| `UNKNOWN_REDACTED` | Valid bound Event with no known message match |

`NO_MATCHING_EVENTS`, `INVALID_EVIDENCE` and `READ_FAILED` distinguish an empty
complete response, rejected evidence and unavailable readback. None makes a
Package Ready. Messages can describe an earlier attempt within the same owned
UID lifetime, so a category is a bounded diagnostic lead, not proof of the
current root cause. In particular, a Keycloak client-sync category does not
imply an external TLS failure. The collector never probes a provider, reads a
Secret, changes trust, changes admission or retries a deployment.
An HTTP category records only a recognized status prefix, not a proven
credential, request, outage or trust diagnosis. No status text or provider data
is exposed, and all other prefixes retain `KEYCLOAK_CLIENT_SYNC`.

The exact Core source paths, immutable commit/blob bindings and literal
classification patterns are recorded in
[CI_PACKAGE_EVENTS_PROVENANCE.json](CI_PACKAGE_EVENTS_PROVENANCE.json).
The operator's generic `Ready=False` reason does not identify its failing
stage. Peat readiness and application HTTPS/login acceptance remain separate
and unqualified by this diagnostic work.
