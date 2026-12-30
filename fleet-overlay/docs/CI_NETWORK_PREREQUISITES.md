# Disposable CI network prerequisites

The public smoke job disables k3s ServiceLB. UDS Core 1.5.0's required admin and
tenant gateways use LoadBalancer Services, so pod readiness alone does not
establish those gateways' readiness. This CI-only implementation supplies the
network components of the pinned `uds-k3d` 0.20.0 design without deploying its
cluster-destruction step, MinIO, machine-ID helpers or replacement storage stack.

The existing cluster ownership guard runs before Helm installation, Kubernetes
creation/restart and subsequent gateway checks. Resources belong to the newly
created, run/attempt-specific disposable cluster. Existing release resources,
proxy resources or `coredns-custom` are rejected instead of adopted or patched.
Partial installation remains a failure and is cleaned up only through the owned
cluster lifecycle. No host DNS or production DNS changes are made.

## Supply and address constraints

- PyYAML 6.0.3 is installed from hash-locked Linux amd64 wheels into an exclusive
  run-specific scratch directory before cluster creation. Import version and
  location are checked; the job does not depend on an implicit runner package.
- Helm 3.19.2's official Linux amd64 archive and MetalLB 0.15.3's official chart
  are verified against committed SHA-256 values before execution/installation.
- MetalLB controller/speaker and NGINX 1.30.0 use verified Linux amd64 manifest
  digests. The node must be amd64. L2-only MetalLB explicitly disables FRR and
  FRR-K8s; rendered inventory must contain exactly the two pinned MetalLB images.
- The Docker network must be a single RFC1918 IPv4 subnet. Its exact ID and
  membership must match the creation receipt. Kubernetes InternalIP must match
  the owned Docker server node. The bounded planner rejects malformed data,
  unsupported subnet sizes and occupied addresses throughout `.200`–`.215`.
- Two one-address pools select both the exact namespace and the Service's
  `app.kubernetes.io/name`: admin `.200`, tenant `.201`. A scoped L2Advertisement
  targets only those pools and the owned server node. No gateway Service is
  precreated; the upstream Helm releases retain Service ownership.

The address snapshot is not an IP reservation against a concurrent daemon
administrator. The lifecycle guard rejects unexpected Docker members, and the
installer checks the plan again before allocating. These are constraints for a
fresh disposable runner, not a general shared-cluster installation interface.

## Proxy and cluster DNS

NGINX is a Kubernetes DaemonSet, preserving the lifecycle guard's two Docker
containers (server and server load balancer). Host ports 80/443 map to container
ports 8080/8443. The proxy runs as UID/GID 101, without an API token or added
capabilities, with a read-only root filesystem and bounded scratch storage.
Admin SNI names select the admin IP; other `uds.dev` names select the tenant IP.
Unmatched SNI receives no upstream application route.

The new cluster-local `coredns-custom` ConfigMap uses anchored FQDN rewrites for
bare and nested `admin.uds.dev` and `uds.dev` names, with admin evaluated first.
It does not match unrelated suffixes such as `admin.uds.dev.example`. CoreDNS's
existing deployment identity is verified before its bounded restart. Its
main configuration and other ConfigMaps are not edited.

MetalLB's upstream speaker requires host networking and `NET_RAW`; these
privileges exist only inside the owned disposable CI cluster's `kube-system`
infrastructure. This does not add a production policy exemption. The pinned
upstream UDS design uses the same infrastructure namespace.

## Admission and limits of verification

The raw network-install outcome is explicitly required by the final bootstrap
gate. Storage and Zarf wait for successful network installation. Core base must
succeed before identity, and the Core step must then verify:

1. Both LoadBalancer Services have the exact address selected by their pools.
2. Installed network-object identities remain unchanged.
3. A synthetic, tokenless in-cluster probe resolves four bare/wildcard names to
   the expected gateway Service ClusterIPs.
4. Bounded HTTP requests to the owned loopback port return the exact expected
   HTTPS redirects without following redirects or reading application bodies.

The pinned NGINX binary has been checked for compiled stream/SSL-preread support
and its configuration passes `nginx -t` offline, with all test paths in scratch
and no listeners started. Those checks and HTTP redirects do not certify TLS/SNI
application routing, trust anchors, authentication or production readiness.
TLS route acceptance remains a separate gate. Private GHCR proof is unchanged.

## Why exactly two pools

Core 1.5.0's base package requires admin and tenant gateway components. Its
passthrough gateway is optional with no default; Zarf 0.77.0's noninteractive
selection excludes it when no component override is supplied. The optional
egress gateway uses ClusterIP. Identity imports Keycloak and Authservice;
Authservice and Keycloak's ordinary/headless Services use ClusterIP, and the
Keycloak `istio-waypoint` gateway class defaults to ClusterIP in Istio 1.29.2.
Changing that package/component scope requires revisiting these address pools.

Primary contracts:

- https://github.com/defenseunicorns/uds-k3d/tree/58400618f077bbec75d3dabeb27688e10b8c047d
- https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/packages/base/zarf.yaml
- https://github.com/defenseunicorns/uds-core/blob/ab4d223e98de265643110d5703d326f41275fccf/packages/identity-authorization/zarf.yaml
- https://github.com/zarf-dev/zarf/blob/v0.77.0/src/pkg/packager/filters/deploy.go
- https://github.com/istio/istio/blob/1.29.2/manifests/charts/gateway/templates/service.yaml
- https://github.com/istio/istio/blob/1.29.2/pilot/pkg/config/kube/gateway/deploymentcontroller.go
- https://github.com/coredns/coredns/blob/v1.14.2/plugin/rewrite/name.go
- https://github.com/metallb/metallb/releases/tag/metallb-chart-0.15.3
- https://github.com/helm/helm/releases/tag/v3.19.2
