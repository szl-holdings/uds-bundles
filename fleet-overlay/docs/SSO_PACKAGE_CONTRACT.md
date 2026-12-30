# UDS Core SSO template contract

Core 1.5.0 requires `spec.sso[].secretConfig.template` to be an object whose
values are strings. Each object key becomes a key in the generated Kubernetes
Secret. A YAML block scalar containing a serialized mapping is rejected by the
Package CRD before reconciliation.

The operator substitutes `clientField(clientId)` and `clientField(secret)` in
those string values. Go-template expressions such as `{{ .clientId }}` are not
operator substitutions and would remain literal text even after fixing the YAML
type. The Fleet templates retain the intended `OIDC_CLIENT_ID`,
`OIDC_CLIENT_SECRET` and `OIDC_ISSUER` keys, existing Secret names and client IDs.
The issuer follows the Helm environment's domain; static manifests use `uds.dev`.

The exact packaged Core 1.5.0 CRD also defaults five omitted SSO fields:
`protocolMappers: []`, `enabled: true`, `alwaysDisplayInConsole: false`,
`serviceAccountsEnabled: false` and `publicClient: false`. Fleet declares these
values explicitly in both static families, the shared Helm template and the two
design examples. This keeps the submitted specification equal to its admitted
form without weakening the strict identity/spec, UID, generation or readiness
checks. Unrelated specification changes remain failures, and the Peat contract
is unchanged. Failed binding reports only fixed identity, UID, generation,
deletion or spec categories; API values and object bodies remain withheld.

The first canonical hosted run passed Core and authenticated metrics checks,
then failed the strict Package identity/spec comparison. The admitted object
body was not logged. Pinned packaged-CRD default replay proves this omitted-field
source mismatch; a subsequent exact-head hosted run must establish actual
Package convergence. This source repair alone is not that runtime evidence.

The regression suite checks both documented static families, `configs/packages/`
and `uds-packages/` (six Package objects each), and real Helm output for default,
dev, staging, prod and a custom domain: 12 app static objects and 42 app variants,
including 35 SSO clients. A YAML-parsed repository inventory requires every static
Package path to belong to those app families or the exact separately validated
`configs/ci/metrics-policy.yaml` path. The dedicated metrics tests cover that
additional Package and PeerAuthentication contract. Unknown Package paths and
invalid static YAML fail the inventory check. The two design-document examples also retain
the same mapping and substitution contract. The Defensive Control Plane
Package remains without an SSO client. The CI test job explicitly installs Helm
3.19.2 before these checks. To run locally, provide Helm on `PATH` (or set
`HELM_BIN` to its path), Python 3.10+ and PyYAML, then run:

```sh
python3 -m unittest discover -s tests -v
python3 scripts/source_checksums.py check
```

This is an admission/template compatibility fix. It does not read generated
Secret contents or demonstrate application credential consumption, browser login,
TLS trust or production readiness. Those remain separate acceptance checks.

Pinned primary contracts:

- [Package schema](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/schemas/package-v1alpha1.schema.json), blob `70958f589da639b3f61e6128fc5bdf1e079cfe1a`.
- [Operator substitution](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/pepr/operator/controllers/keycloak/client-sync.ts), blob `e17de6776dd1abd8ad21a0d0518a6f9473b545c5`.
- [SSO configuration guide](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/docs/how-to-guides/identity-and-authorization/register-and-customize-sso-clients.mdx).
