#!/usr/bin/env python3
"""Provision only the network prerequisites of an owned disposable CI cluster."""
from __future__ import annotations

import hashlib
import http.client
import io
import ipaddress
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import urllib.request

import yaml

import ci_cluster as ownership

ROOT = Path(__file__).resolve().parents[1]
HELM_URL = "https://get.helm.sh/helm-v3.19.2-linux-amd64.tar.gz"
HELM_SHA = "2114c9dea2844dce6d0ee2d792a9aae846be8cf53d5b19dc2988b5a0e8fec26e"
CHART_URL = "https://github.com/metallb/metallb/releases/download/metallb-chart-0.15.3/metallb-0.15.3.tgz"
CHART_SHA = "27db761c5ad2525fd130c92fe2f2d4500f8870e402fefe3c9cb8d34d8a71a70c"
CONTROLLER_DIGEST = "sha256:d3ba4f65898d57a96d3c04d0c601a4af342537ac48b4e9f92275d39eb7d59436"
SPEAKER_DIGEST = "sha256:3993ca11d3f7feec50530aadf8240b1123b3742b4b97d590f47a62f129e92129"
NGINX_IMAGE = "quay.io/nginx/nginx-unprivileged@sha256:55465f646e63d7fb34be8cc17fdedbc89864f0f824d0d1906cdc5d81de093e12"
RELEASE = "szl-ci-metallb"
NAMESPACE = "kube-system"
CLUSTER_KINDS = {"CustomResourceDefinition", "ClusterRole", "ClusterRoleBinding", "ValidatingWebhookConfiguration"}
NAMESPACED_KINDS = {"ServiceAccount", "Secret", "ConfigMap", "Role", "RoleBinding", "Service", "Deployment", "DaemonSet"}
GATEWAYS = {"admin": ("istio-admin-gateway", "admin-ingressgateway"),
            "tenant": ("istio-tenant-gateway", "tenant-ingressgateway")}


def run(*args: str, timeout: int = 30, input_text: str | None = None) -> str:
    result = subprocess.run(args, input=input_text, text=True, capture_output=True, timeout=timeout)
    ownership.require(result.returncode == 0, f"Network command {Path(args[0]).name} failed (exit {result.returncode})")
    return result.stdout


def kubectl(*args: str, timeout: int = 30, mutate: bool = False) -> str:
    if mutate:
        ownership.guard()
    request_timeout = timeout - 5 if args and args[0] in {"wait", "rollout"} else 15
    return run("kubectl", f"--request-timeout={request_timeout}s", *args, timeout=timeout)


def verified_download(url: str, expected: str, limit: int) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read(limit + 1)
    ownership.require(len(data) <= limit and hashlib.sha256(data).hexdigest() == expected,
                      "Network prerequisite download integrity failed")
    return data


def tools(directory: Path) -> tuple[Path, Path]:
    ownership.require(platform.system() == "Linux" and platform.machine() in {"x86_64", "amd64"},
                      "Pinned network tools require Linux amd64")
    archive_bytes = verified_download(HELM_URL, HELM_SHA, 25 * 1024 * 1024)
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        member = archive.getmember("linux-amd64/helm")
        ownership.require(member.isfile() and member.size < 100 * 1024 * 1024, "Invalid Helm archive member")
        binary = archive.extractfile(member).read()
    ownership.require(binary.startswith(b"\x7fELF"), "Invalid Helm executable")
    helm = directory / "helm"
    with helm.open("xb") as handle:
        handle.write(binary)
    helm.chmod(0o700)
    chart = directory / "metallb-0.15.3.tgz"
    chart_bytes = verified_download(CHART_URL, CHART_SHA, 1024 * 1024)
    with chart.open("xb") as handle:
        handle.write(chart_bytes)
    return helm, chart


def network_plan(name: str) -> dict:
    recorded = ownership.guard()
    network = json.loads(run("docker", "network", "inspect", f"k3d-{name}"))[0]
    ownership.require(network.get("Id") == recorded["network_id"], "Network changed during planning")
    configurations = network.get("IPAM", {}).get("Config", [])
    ownership.require(len(configurations) == 1, "Single IPv4 network required")
    settings = configurations[0]
    subnet = ipaddress.ip_network(settings["Subnet"], strict=True)
    private_ranges = map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    ownership.require(subnet.version == 4 and any(subnet.subnet_of(item) for item in private_ranges),
                      "Disposable RFC1918 network required")
    node = json.loads(kubectl("get", "node", f"k3d-{name}-server-0", "-o", "json"))
    ownership.require(node["metadata"]["labels"].get("kubernetes.io/arch") == "amd64", "Pinned images require amd64 node")
    addresses = [item["address"] for item in node["status"]["addresses"] if item["type"] == "InternalIP"]
    ownership.require(len(addresses) == 1, "Single node InternalIP required")
    members = network.get("Containers", {})
    ownership.require(set(members) == set(recorded["containers"]), "Network membership changed")
    server = [item for item in members.values() if item.get("Name") == f"k3d-{name}-server-0"]
    ownership.require(len(server) == 1 and server[0]["IPv4Address"].split("/")[0] == addresses[0],
                      "Node address does not match owned Docker container")
    data = {"subnet": settings["Subnet"], "gateway": settings["Gateway"], "node_ip": addresses[0],
            "container_ips": [item["IPv4Address"].split("/")[0] for item in members.values()]}
    output = run(sys.executable, str(ROOT / "scripts/plan_lb_pool.py"), input_text=json.dumps(data), timeout=10)
    plan = json.loads(output)
    ownership.require(set(plan) == {"pool", "admin_ip", "tenant_ip"}, "Invalid pool planner output")
    return plan


def render_network(plan: dict, name: str) -> list[dict]:
    admin, tenant = (str(ipaddress.IPv4Address(plan[f"{kind}_ip"])) for kind in ("admin", "tenant"))
    ownership.require(admin != tenant, "Gateway addresses must differ")
    label = {"app.kubernetes.io/managed-by": "szl-ci-network", "szl.dev/ci-cluster": name}
    def metadata(resource_name: str) -> dict:
        return {"name": resource_name, "namespace": NAMESPACE, "labels": dict(label)}
    resources = []
    for kind, address in (("admin", admin), ("tenant", tenant)):
        namespace, service = GATEWAYS[kind]
        resources.append({"apiVersion": "metallb.io/v1beta1", "kind": "IPAddressPool",
            "metadata": metadata(f"szl-ci-{kind}"), "spec": {"addresses": [f"{address}/32"], "autoAssign": True,
                "serviceAllocation": {"namespaces": [namespace], "serviceSelectors": [
                    {"matchLabels": {"app.kubernetes.io/name": service}}]}}})
    resources.append({"apiVersion": "metallb.io/v1beta1", "kind": "L2Advertisement",
        "metadata": metadata("szl-ci-gateways"), "spec": {"ipAddressPools": ["szl-ci-admin", "szl-ci-tenant"],
            "nodeSelectors": [{"matchLabels": {"kubernetes.io/hostname": f"k3d-{name}-server-0"}}]}})
    nginx = f'''pid /tmp/nginx.pid;
error_log /dev/stderr;
events {{ worker_connections 256; }}
stream {{
  map $ssl_preread_server_name $target {{
    hostnames;
    default 127.0.0.1:9;
    admin.uds.dev {admin}:443;
    *.admin.uds.dev {admin}:443;
    uds.dev {tenant}:443;
    *.uds.dev {tenant}:443;
  }}
  server {{ listen 8443; proxy_pass $target; ssl_preread on; proxy_connect_timeout 5s; }}
}}
http {{
  access_log /dev/stdout;
  client_body_temp_path /tmp/client_temp;
  proxy_temp_path /tmp/proxy_temp;
  fastcgi_temp_path /tmp/fastcgi_temp;
  uwsgi_temp_path /tmp/uwsgi_temp;
  scgi_temp_path /tmp/scgi_temp;
  server {{ listen 8080 default_server; server_name _; return 444; }}
  server {{ listen 8080; server_name uds.dev *.uds.dev; return 301 https://$host$request_uri; }}
}}
'''
    resources.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata("szl-ci-nginx"), "data": {"nginx.conf": nginx}})
    resources.append({"apiVersion": "apps/v1", "kind": "DaemonSet", "metadata": metadata("szl-ci-nginx"),
        "spec": {"selector": {"matchLabels": {"app": "szl-ci-nginx"}}, "template": {
            "metadata": {"labels": {**label, "app": "szl-ci-nginx", "sidecar.istio.io/inject": "false"}},
            "spec": {"automountServiceAccountToken": False, "nodeSelector": {"kubernetes.io/hostname": f"k3d-{name}-server-0"},
                "securityContext": {"runAsNonRoot": True, "runAsUser": 101, "runAsGroup": 101, "fsGroup": 101},
                "containers": [{"name": "nginx", "image": NGINX_IMAGE, "command": ["nginx", "-g", "daemon off;"],
                    "ports": [{"name": "http", "containerPort": 8080, "hostPort": 80}, {"name": "https", "containerPort": 8443, "hostPort": 443}],
                    "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                    "resources": {"requests": {"cpu": "20m", "memory": "32Mi"}, "limits": {"cpu": "200m", "memory": "128Mi"}},
                    "readinessProbe": {"tcpSocket": {"port": 8443}, "periodSeconds": 2},
                    "volumeMounts": [{"name": "config", "mountPath": "/etc/nginx/nginx.conf", "subPath": "nginx.conf", "readOnly": True},
                                     {"name": "tmp", "mountPath": "/tmp"}]}],
                "volumes": [{"name": "config", "configMap": {"name": "szl-ci-nginx"}}, {"name": "tmp", "emptyDir": {"sizeLimit": "32Mi"}}]}}}})
    overrides = """rewrite stop {
  name regex ^([^.]+[.])*admin[.]uds[.]dev[.]$ admin-ingressgateway.istio-admin-gateway.svc.cluster.local. answer auto
}
rewrite stop {
  name regex ^([^.]+[.])*uds[.]dev[.]$ tenant-ingressgateway.istio-tenant-gateway.svc.cluster.local. answer auto
}
"""
    resources.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata("coredns-custom"), "data": {"szl-ci.override": overrides}})
    return resources


def object_args(resource: dict) -> list[str]:
    metadata = resource["metadata"]
    args = [resource["kind"], metadata["name"]]
    if metadata.get("namespace"):
        args += ["-n", metadata["namespace"]]
    return args


def absent(resources: list[dict]) -> None:
    for resource in resources:
        ownership.require(not kubectl("get", *object_args(resource), "--ignore-not-found", "-o", "name").strip(),
                          f"Existing network prerequisite {resource['kind']}/{resource['metadata']['name']}")


def helm_options() -> list[str]:
    return ["--namespace", NAMESPACE, "--set", "speaker.frr.enabled=false", "--set", "frrk8s.enabled=false",
            "--set", f"controller.image.tag=v0.15.3@{CONTROLLER_DIGEST}",
            "--set", f"speaker.image.tag=v0.15.3@{SPEAKER_DIGEST}"]


def validate_chart(resources: list[dict]) -> None:
    identities = set()
    images = []
    for resource in resources:
        kind, metadata = resource["kind"], resource["metadata"]
        key = (kind, metadata.get("namespace"), metadata["name"])
        ownership.require(key not in identities, "Duplicate rendered chart resource")
        identities.add(key)
        ownership.require((kind in CLUSTER_KINDS and not metadata.get("namespace"))
                          or (kind in NAMESPACED_KINDS and metadata.get("namespace") == NAMESPACE),
                          "Unexpected chart resource scope")
        if kind in {"Deployment", "DaemonSet"}:
            pod = resource["spec"]["template"]["spec"]
            images += [item["image"] for item in pod.get("initContainers", []) + pod["containers"]]
    ownership.require(sorted(images) == sorted([f"quay.io/metallb/controller:v0.15.3@{CONTROLLER_DIGEST}",
                                                f"quay.io/metallb/speaker:v0.15.3@{SPEAKER_DIGEST}"]),
                      "Unexpected chart workload image")


def install() -> None:
    name, _, receipt = ownership.config()
    recorded = ownership.guard()
    directory = receipt.parent / f"{name}.network"
    directory.mkdir(mode=0o700)  # no upgrade, adoption or partial-run retry
    plan = network_plan(name)
    resources = render_network(plan, name)
    helm, chart = tools(directory)
    rendered = run(str(helm), "template", RELEASE, str(chart), "--include-crds", *helm_options())
    chart_resources = [item for item in yaml.safe_load_all(rendered) if item]
    validate_chart(chart_resources)
    absent(chart_resources)
    absent([item for item in resources if item["apiVersion"] != "metallb.io/v1beta1"])
    coredns = json.loads(kubectl("get", "deployment", "coredns", "-n", NAMESPACE, "-o", "json"))
    ownership.require(coredns["metadata"]["labels"].get("k8s-app") == "kube-dns", "Unexpected CoreDNS deployment")
    dns_uid = coredns["metadata"]["uid"]
    ownership.require(bool(dns_uid), "Missing CoreDNS identity")
    ownership.guard()
    run(str(helm), "install", RELEASE, str(chart), *helm_options(), "--wait", "--timeout", "180s", timeout=210)
    ownership.require(network_plan(name) == plan, "Address plan changed before allocation")
    absent([item for item in resources if item["apiVersion"] == "metallb.io/v1beta1"])
    manifest = directory / "network.yaml"
    manifest.write_text(yaml.safe_dump_all(resources, sort_keys=False), encoding="utf-8")
    kubectl("create", "-f", str(manifest), mutate=True)
    kubectl("rollout", "status", "daemonset/szl-ci-nginx", "-n", NAMESPACE, "--timeout=120s", timeout=140)
    current_dns = json.loads(kubectl("get", "deployment", "coredns", "-n", NAMESPACE, "-o", "json"))
    ownership.require(current_dns["metadata"]["uid"] == dns_uid, "CoreDNS was replaced")
    kubectl("rollout", "restart", "deployment/coredns", "-n", NAMESPACE, mutate=True)
    kubectl("rollout", "status", "deployment/coredns", "-n", NAMESPACE, "--timeout=120s", timeout=140)
    inventory = []
    for resource in resources:
        current = json.loads(kubectl("get", *object_args(resource), "-o", "json"))
        metadata = current["metadata"]
        ownership.require(metadata["labels"].get("szl.dev/ci-cluster") == name and bool(metadata.get("uid")), "Network object ownership differs")
        inventory.append({"kind": resource["kind"], "metadata": {"name": metadata["name"], "namespace": metadata["namespace"], "uid": metadata["uid"]}})
    ownership.exclusive_json(directory / "installed.json", {"plan": plan, "network_id": recorded["network_id"], "resources": inventory})
    print("Owned CI load-balancer, SNI proxy and cluster DNS prerequisites installed; gateway checks remain required")


def verify() -> None:
    name, _, receipt = ownership.config()
    recorded = ownership.guard()
    directory = receipt.parent / f"{name}.network"
    installed = json.loads((directory / "installed.json").read_text())
    ownership.require(installed["network_id"] == recorded["network_id"], "Network install receipt changed target")
    for resource in installed["resources"]:
        current = json.loads(kubectl("get", *object_args(resource), "-o", "json"))
        ownership.require(current["metadata"]["uid"] == resource["metadata"]["uid"]
                          and current["metadata"]["labels"].get("szl.dev/ci-cluster") == name, "Installed network object changed")
    cluster_ips = []
    for kind, (namespace, service) in GATEWAYS.items():
        value = json.loads(kubectl("get", "service", service, "-n", namespace, "-o", "json"))
        ingress = value.get("status", {}).get("loadBalancer", {}).get("ingress", [])
        ownership.require(value["spec"]["type"] == "LoadBalancer"
                          and value["metadata"]["labels"].get("app.kubernetes.io/name") == service
                          and len(ingress) == 1 and ingress[0].get("ip") == installed["plan"][f"{kind}_ip"]
                          and ingress[0].get("ipMode", "VIP") == "VIP" and not ingress[0].get("hostname"),
                          "Gateway address assignment differs from scoped pool")
        cluster_ips.append(str(ipaddress.IPv4Address(value["spec"]["clusterIP"])))
    probe_name = f"{name}-dns"
    probe = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": probe_name, "namespace": NAMESPACE,
        "labels": {"szl.dev/ci-cluster": name, "sidecar.istio.io/inject": "false"}}, "spec": {
            "restartPolicy": "Never", "automountServiceAccountToken": False,
            "securityContext": {"runAsNonRoot": True, "runAsUser": 101, "runAsGroup": 101},
            "containers": [{"name": "dns", "image": NGINX_IMAGE,
                "command": ["sh", "-ec", "getent hosts admin.uds.dev; getent hosts ci-probe.admin.uds.dev; getent hosts uds.dev; getent hosts ci-probe.uds.dev"],
                "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}, "limits": {"cpu": "100m", "memory": "64Mi"}},
                "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}}]}}
    absent([probe])
    path = directory / "dns-probe.yaml"
    path.write_text(yaml.safe_dump(probe), encoding="utf-8")
    kubectl("create", "-f", str(path), mutate=True)
    kubectl("wait", "pod", probe_name, "-n", NAMESPACE, "--for=jsonpath={.status.phase}=Succeeded", "--timeout=90s", timeout=110)
    # Only this synthetic, tokenless DNS probe's output is read; no workload logs.
    output = kubectl("logs", probe_name, "-n", NAMESPACE)
    found = [line.split()[0] for line in output.splitlines() if line.strip()]
    ownership.require(found == [cluster_ips[0], cluster_ips[0], cluster_ips[1], cluster_ips[1]],
                      "Cluster DNS did not resolve bare and wildcard gateway Service addresses")
    verify_http_redirects()
    print("Scoped gateway IPs, cluster DNS and local HTTP redirects verified; TLS/SNI route qualification remains separate")



def verify_http_redirects() -> None:
    ownership.guard()
    for host in ("admin.uds.dev", "ci-probe.admin.uds.dev", "uds.dev", "ci-probe.uds.dev"):
        connection = http.client.HTTPConnection("127.0.0.1", 80, timeout=5)
        try:
            connection.request("GET", "/.szl-ci-network-probe", headers={"Host": host})
            response = connection.getresponse()
            ownership.require(response.status == 301 and response.getheader("Location") ==
                              f"https://{host}/.szl-ci-network-probe", "Owned HTTP proxy redirect differs")
        finally:
            connection.close()


def main() -> int:
    try:
        ownership.require(len(sys.argv) == 2 and sys.argv[1] in {"install", "verify"}, "Usage: ci_network.py install|verify")
        {"install": install, "verify": verify}[sys.argv[1]]()
        return 0
    except (ownership.OwnershipError, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired, tarfile.TarError, http.client.HTTPException) as error:
        message = str(error) if isinstance(error, ownership.OwnershipError) else type(error).__name__
        print(f"::error::CI network prerequisite failed: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
