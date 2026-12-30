# Package OIDC network route

The five application Packages select the tenant ingress gateway on TCP 443 for
their HTTPS OIDC issuer. Both static families (`configs/packages/` and
`uds-packages/`), the shared Helm helper and the two design examples use:

```yaml
direction: Egress
remoteNamespace: istio-tenant-gateway
remoteSelector:
  app.kubernetes.io/name: tenant-ingressgateway
port: 443
remoteProtocol: TCP
```

The issuer remains `https://sso.<domain>/realms/uds`. This replaces the previous
Keycloak pod selector on port 8443. The pinned Keycloak Service exposes HTTP
8080; its Package routes `sso` through the tenant gateway to that internal
Service. Selecting Keycloak port 8080 directly would change the intended HTTPS
boundary. The rule adds no host, CIDR, wildcard destination or namespace-wide
exception. Existing ingress, Peat, workload selectors and credentials remain
unchanged.

## Source and packaged interface evidence

The immutable AMD64 Core base package contains gateway chart 1.29.2 and the
packaged `base-gateway.yaml`. Rendering that exact chart with those exact values
produces `istio-tenant-gateway/tenant-ingressgateway` with HTTPS Service port 443,
TCP target port 443, and gateway Pods labeled
`app.kubernetes.io/name: tenant-ingressgateway`. The packaged values match the
audited Core source blob. This establishes the selected Pod port without
assuming that Service and Pod ports coincide.

The [provenance record](OIDC_ROUTE_PROVENANCE.json) binds the package manifest,
small component layer, chart and values digests. Only the relevant chart and
nonsecret base values were inspected. This is not a claim that the entire
unsigned package is equivalent to the audited source revision.

Core 1.5.0 treats `remoteProtocol: TLS` and `HTTP` as external ServiceEntry modes;
its webhook rejects those modes with a namespace or pod selector. TCP expresses
the Kubernetes transport rule while the application issuer stays HTTPS. The
regression suite checks the exact destination across 12 static and 30 real Helm
Package variants (35 SSO clients), plus both design examples. Negative controls
reject the previous Keycloak route, missing or changed selectors, wrong ports,
external protocol modes and broader destinations. The manual family's additional
Peat gRPC rule and annotations remain intact.

## Runtime acceptance remains open

Source routing and Package admission do not prove a successful HTTPS request,
certificate trust, OIDC discovery, application credential consumption or login.
A tokenless request from an owned application-selected Pod must eventually verify
the actual gateway certificate with the intended CA and check the exact OIDC
issuer. That request has not run, and no application workload is installed by
this policy correction.

The pinned source's default tenant certificate expired on 2026-12-04. This is a
source certificate finding; the live gateway certificate has not been inspected.
A fresh disposable-CI certificate requires qualified deployment-time overrides
and trust configuration. The documented UDS bundle override path verifies
upstream package signatures by default, while the immutable package metadata
reports unsigned packages. That signing prerequisite is unresolved. A bounded
`uds create` metadata probe timed out before a classified result, so neither its
digest-reference handling nor a runtime signature rejection is claimed. No
verification bypass, re-signing path, live Secret patch, production DNS change,
host trust change or private key material is added here.

Pinned primary contracts (Core commit
`ab4d223e98de265643110d5703d326f41275fccf`):

- [Webhook validator](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/pepr/operator/crd/validators/package-validator.ts)
- [NetworkPolicy generator](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/pepr/operator/controllers/network/generate.ts)
- [Keycloak Service](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/keycloak/chart/templates/service-http.yaml)
- [Keycloak Package](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/keycloak/chart/templates/uds-package.yaml)
- [Gateway values](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/src/istio/values/base-gateway.yaml)
- [TLS overrides](https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/docs/how-to-guides/networking/configure-tls-certificates.mdx)
