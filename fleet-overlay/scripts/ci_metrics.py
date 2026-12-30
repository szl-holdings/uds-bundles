#!/usr/bin/env python3
"""Verified-TLS metrics prerequisite for one owned disposable CI cluster.

This is an official chart plus reviewed local policy, not a rebuilt Core package.
No release adoption, certificate bypass, optional monitoring, or production use.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import io
import ipaddress
import json
from pathlib import Path
import platform
import posixpath
import re
import subprocess
import sys
import tarfile
import tempfile

import yaml

import ci_cluster as ownership
import ci_network as network
import ci_metrics_zarf as imageprep

ROOT = Path(__file__).resolve().parents[1]
VALUES = ROOT / "configs/ci/metrics-values.yaml"
POLICY = ROOT / "configs/ci/metrics-policy.yaml"
CHART_URL = "https://github.com/kubernetes-sigs/metrics-server/releases/download/metrics-server-helm-chart-3.13.0/metrics-server-3.13.0.tgz"
CHART_SHA = "fb929902e3b7565663cdd1734f31d63735c932be1541a7228b5aeef6d2348a1f"
IMAGE = "registry.k8s.io/metrics-server/metrics-server:v0.8.1@sha256:6231fb0a1ffab76c92ab880f51a0d11b290f688373647bcedff85af025dfd8a9"
NAMESPACE = RELEASE = "metrics-server"
API = "v1beta1.metrics.k8s.io"
HOSTNAME = "metrics-server.metrics-server.svc"
INVENTORY = {
    ("ServiceAccount", NAMESPACE, RELEASE), ("Secret", NAMESPACE, RELEASE),
    ("ClusterRole", "", "system:metrics-server-aggregated-reader"),
    ("ClusterRole", "", "system:metrics-server"),
    ("ClusterRoleBinding", "", "metrics-server:system:auth-delegator"),
    ("ClusterRoleBinding", "", "system:metrics-server"),
    ("RoleBinding", "kube-system", "metrics-server-auth-reader"),
    ("Service", NAMESPACE, RELEASE), ("Deployment", NAMESPACE, RELEASE),
    ("APIService", "", API),
}
require = ownership.require
run = network.run
kubectl = network.kubectl


READBACK_PHASES = {"ownership-receipt", "image-preparation", "installed-identities", "metrics-policy",
                   "aggregation-trust", "workload-route", "kubelet-trust", "node-metrics",
                   "admin-gateway", "tenant-gateway", "sample-freshness"}


@contextmanager
def readback_phase(name: str):
    # Only fixed local phase names and sanitized exception types reach logs.
    require(name in READBACK_PHASES, "Unexpected metrics readback phase")
    try:
        yield
    except (ownership.OwnershipError, OSError, ValueError, KeyError, TypeError, AttributeError,
            subprocess.TimeoutExpired, yaml.YAMLError) as error:
        detail = str(error) if isinstance(error, ownership.OwnershipError) else type(error).__name__
        raise ownership.OwnershipError(f"Metrics readback phase {name}: {detail}") from None


def hpa_identity(value: dict) -> tuple:
    metadata = value["metadata"]
    require(all(isinstance(metadata.get(key), str) and bool(metadata[key])
                for key in ("uid", "resourceVersion")) and not metadata.get("deletionTimestamp"),
            "Missing or terminating gateway HPA identity")
    present = "generation" in metadata
    generation = metadata.get("generation")
    require(not present or (type(generation) is int and generation >= 0),
            "Invalid gateway HPA generation")
    require(isinstance(value.get("spec"), dict) and bool(value["spec"]), "Missing gateway HPA spec")
    # Preserve optional-field presence: missing and explicit zero are not conflated.
    return metadata["uid"], metadata["resourceVersion"], (present, generation), value["spec"]


def only(resources: list[dict], kind: str) -> dict:
    matches = [value for value in resources if value["kind"] == kind]
    require(len(matches) == 1, f"Unexpected metrics {kind} count")
    return matches[0]


def validate_api(api: dict) -> bytes:
    spec = api["spec"]
    require(api["metadata"]["name"] == API and spec["group"] == "metrics.k8s.io"
            and spec["version"] == "v1beta1", "Wrong metrics API identity")
    require(spec.get("insecureSkipTLSVerify", False) is False, "Aggregation TLS bypass")
    require(spec["service"] == {"name": RELEASE, "namespace": NAMESPACE, "port": 443},
            "Wrong aggregation Service")
    cert = base64.b64decode(spec["caBundle"], validate=True)
    require(cert.startswith(b"-----BEGIN CERTIFICATE-----"), "Missing aggregation CA")
    return cert


def validate_deployment(deployment: dict, expected_image: str = IMAGE) -> None:
    pod = deployment["spec"]["template"]["spec"]
    require(not pod.get("initContainers") and len(pod["containers"]) == 1, "Unexpected metrics workload")
    container = pod["containers"][0]
    require(container["name"] == RELEASE and container["image"] == expected_image, "Metrics image differs from pin")
    require(not container.get("command"), "Metrics command override")
    args = container["args"]
    required = {"--secure-port=10250", "--tls-cert-file=/tmp/tls-certs/tls.crt",
                "--tls-private-key-file=/tmp/tls-certs/tls.key",
                "--kubelet-certificate-authority=/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"}
    required |= {"--cert-dir=/tmp", "--kubelet-preferred-address-types=InternalIP,ExternalIP,Hostname",
                 "--kubelet-use-node-status-port", "--metric-resolution=15s"}
    require(set(args) == required and len(args) == len(required), "Unexpected/missing/duplicate metrics arguments")
    forbidden = ("--kubelet-insecure-tls", "--deprecated-kubelet-completely-insecure",
                 "--authorization-always-allow-paths", "--anonymous-auth", "--kubelet-client-")
    require(not any(arg.startswith(flag) for arg in args for flag in forbidden), "Metrics authentication/TLS bypass")
    require(not pod.get("hostNetwork") and pod.get("automountServiceAccountToken", True)
            and pod["serviceAccountName"] == RELEASE, "Unexpected metrics identity/network")
    cert_volumes = [volume for volume in pod["volumes"] if volume["name"] == "certs"]
    require(len(cert_volumes) == 1 and set(cert_volumes[0]) == {"name", "secret"}
            and cert_volumes[0]["secret"].get("secretName") == RELEASE
            and set(cert_volumes[0]["secret"]).issubset({"secretName", "defaultMode"}), "Wrong serving TLS Secret")
    require({"mountPath": "/tmp/tls-certs", "name": "certs", "readOnly": True} in container["volumeMounts"],
            "TLS Secret not mounted read-only")


def validate_chart(resources: list[dict]) -> bytes:
    identities = []
    for resource in resources:
        metadata = resource["metadata"]
        # Upstream omits namespace on its generated Secret. Helm assigns the release namespace.
        if resource["kind"] == "Secret" and "namespace" not in metadata:
            metadata["namespace"] = NAMESPACE
        identities.append((resource["kind"], metadata.get("namespace", ""), metadata["name"]))
    require(len(identities) == len(INVENTORY) and set(identities) == INVENTORY,
            "Unexpected metrics chart inventory")
    cert = validate_api(only(resources, "APIService"))
    require(base64.b64decode(only(resources, "Secret")["data"]["tls.crt"], validate=True) == cert,
            "Serving certificate and API trust differ")
    validate_deployment(only(resources, "Deployment"))
    return cert


def verify_certificate(cert: bytes) -> None:
    # Public certificate only; no private keys are persisted or printed.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "ca.pem"
        path.write_bytes(cert)
        run("openssl", "verify", "-purpose", "sslserver", "-verify_hostname", HOSTNAME,
            "-CAfile", str(path), str(path), timeout=10)


def tools(directory: Path) -> tuple[Path, Path]:
    require(platform.system() == "Linux" and platform.machine() in {"x86_64", "amd64"},
            "Pinned metrics tools require Linux amd64")
    archive_bytes = network.verified_download(network.HELM_URL, network.HELM_SHA, 25 * 1024 * 1024)
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        member = archive.getmember("linux-amd64/helm")
        require(member.isfile() and member.size < 100 * 1024 * 1024, "Invalid Helm archive")
        binary = archive.extractfile(member).read()
    require(binary.startswith(b"\x7fELF"), "Invalid Helm executable")
    helm = directory / "helm"
    with helm.open("xb") as handle:
        handle.write(binary)
    helm.chmod(0o700)
    chart = directory / "metrics-server-3.13.0.tgz"
    data = network.verified_download(CHART_URL, CHART_SHA, 1024 * 1024)
    with chart.open("xb") as handle:
        handle.write(data)
    return helm, chart


def get(resource: dict) -> dict:
    # Never fetch Secret data, even into captured output.
    if resource["kind"] == "Secret":
        uid = kubectl("get", *network.object_args(resource), "-o", "jsonpath={.metadata.uid}").strip()
        require(bool(uid), "Missing metrics Secret identity")
        return {"metadata": {"uid": uid}}
    return json.loads(kubectl("get", *network.object_args(resource), "-o", "json"))


def install() -> None:
    name, _, receipt = ownership.config()
    recorded = ownership.guard()
    run("openssl", "version")
    directory = receipt.parent / f"{name}.metrics"
    directory.mkdir(mode=0o700)  # exclusive: no adoption or partial-run retry
    node = json.loads(kubectl("get", "node", f"k3d-{name}-server-0", "-o", "json"))
    require(node["metadata"]["labels"].get("kubernetes.io/arch") == "amd64", "Pinned metrics image requires amd64")
    helm, chart = tools(directory)
    options = ["--namespace", NAMESPACE, "-f", str(VALUES)]
    rendered = run(str(helm), "template", RELEASE, str(chart), *options)
    resources = [item for item in yaml.safe_load_all(rendered) if item]
    verify_certificate(validate_chart(resources))
    namespace = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}}
    policies = [item for item in yaml.safe_load_all(POLICY.read_text()) if item]
    network.absent([namespace, *resources, *policies])
    require(json.loads(run(str(helm), "list", "--all", "--namespace", NAMESPACE, "-o", "json")) == [],
            "Existing metrics Helm release")
    imageprep.preflight(helm)
    built = imageprep.build(directory)
    # Package creation is local and can take time; repeat the entire collision
    # preflight immediately before creating the new namespace.
    network.absent([namespace, *resources, *policies])
    imageprep.preflight(helm)
    # All collision, dependency, render and TLS checks precede any cluster write.
    kubectl("create", "namespace", NAMESPACE, mutate=True)
    namespace_uid = json.loads(kubectl("get", "namespace", NAMESPACE, "-o", "json"))["metadata"]["uid"]
    prepared_image = imageprep.prepare(built, helm, namespace_uid)
    kubectl("create", "-f", str(POLICY), mutate=True)
    ownership.guard()
    run(str(helm), "install", RELEASE, str(chart), *options, "--wait", "--timeout", "180s", timeout=210)
    inventory = []
    for resource in [namespace, *resources, *policies]:
        current = get(resource)
        require(bool(current["metadata"].get("uid")), "Missing installed metrics object identity")
        inventory.append({"kind": resource["kind"], "metadata": {
            **{key: resource["metadata"][key] for key in ("name", "namespace") if key in resource["metadata"]},
            "uid": current["metadata"]["uid"]}})
    api = json.loads(kubectl("get", "apiservice", API, "-o", "json"))
    cert = validate_api(api)
    verify_certificate(cert)
    ownership.exclusive_json(directory / "installed.json", {
        "network_id": recorded["network_id"], "resources": inventory,
        "chart_sha256": CHART_SHA, "image": IMAGE, "values_sha256": ownership.digest(VALUES.read_bytes()),
        "policy_sha256": ownership.digest(POLICY.read_bytes()), "ca_sha256": ownership.digest(cert),
        "image_preparation": prepared_image})
    print("Owned CI metrics prerequisite installed; authenticated live readback remains required")


def fresh(value: dict, now: datetime) -> None:
    timestamp = datetime.fromisoformat(value["timestamp"].replace("Z", "+00:00"))
    require(timestamp.tzinfo is not None and -5 <= (now - timestamp).total_seconds() <= 90,
            "Missing, future or stale metrics timestamp")
    window = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)s", value["window"])
    require(window is not None and 0 < Decimal(window[1]) <= 90, "Invalid metrics collection window")


def usage(value: dict) -> None:
    for resource in ("cpu", "memory"):
        quantity = value[resource]
        require(isinstance(quantity, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[numkKMGTPE]|[KMGTPE]i)?", quantity)
                is not None, "Invalid nonnegative metrics quantity")


def true_condition(value: dict, name: str) -> bool:
    matches = [item for item in value.get("status", {}).get("conditions", []) if item.get("type") == name]
    return len(matches) == 1 and matches[0].get("status") == "True"


def verify_kubelet(name: str) -> None:
    node = json.loads(kubectl("get", "node", f"k3d-{name}-server-0", "-o", "json"))
    addresses = [item["address"] for item in node["status"]["addresses"] if item["type"] == "InternalIP"]
    require(len(addresses) == 1, "Ambiguous kubelet InternalIP")
    address = str(ipaddress.IPv4Address(addresses[0]))
    require(node["status"]["daemonEndpoints"]["kubeletEndpoint"]["Port"] == 10250, "Unexpected kubelet port")
    ca = json.loads(kubectl("get", "configmap", "kube-root-ca.crt", "-n", NAMESPACE, "-o", "json"))["data"]["ca.crt"]
    require(ca.startswith("-----BEGIN CERTIFICATE-----"), "Missing service-account root CA")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "root-ca.pem"
        path.write_text(ca)
        # Actual kubelet handshake verifies both projected CA and selected node IP SAN.
        result = subprocess.run(["openssl", "s_client", "-connect", f"{address}:10250", "-verify_return_error",
            "-verify_ip", address, "-CAfile", str(path), "-brief", "-no_ign_eof"],
            input="", capture_output=True, text=True, timeout=15)
        require(result.returncode == 0 and "Verification: OK" in result.stderr
                and re.search(r"Protocol version: TLSv1\.[23](?:\s|$)", result.stderr) is not None,
                "Kubelet CA/IP SAN TLS handshake failed")


def verify_service(runtime_image: str) -> None:
    service = json.loads(kubectl("get", "service", RELEASE, "-n", NAMESPACE, "-o", "json"))
    selector = {"app.kubernetes.io/name": RELEASE, "app.kubernetes.io/instance": RELEASE}
    require(service["spec"]["type"] == "ClusterIP" and service["spec"]["selector"] == selector
            and len(service["spec"]["ports"]) == 1, "Metrics Service routing changed")
    port = service["spec"]["ports"][0]
    require(port["name"] == "https" and port["port"] == 443 and port["targetPort"] == "https"
            and port["protocol"] == "TCP" and port.get("appProtocol") == "https", "Metrics Service port changed")
    query = ",".join(f"{key}={value}" for key, value in sorted(selector.items()))
    pods = json.loads(kubectl("get", "pods", "-n", NAMESPACE, "-l", query, "-o", "json"))["items"]
    ready = [pod for pod in pods if true_condition(pod, "Ready") and not pod["metadata"].get("deletionTimestamp")]
    require(bool(ready), "No ready metrics pod")
    expected = {}
    for pod in ready:
        spec = pod["spec"]
        validate_deployment({"spec": {"template": {"spec": spec}}}, expected_image=runtime_image)
        require(spec["serviceAccountName"] == RELEASE and len(spec["containers"]) == 1,
                "Metrics Pod identity differs")
        require(spec["containers"][0]["image"] == runtime_image
                and pod["metadata"].get("labels", {}).get("zarf-agent") == "patched"
                and pod["metadata"].get("annotations", {}).get("zarf.dev/original-image-metrics-server") == IMAGE
                and spec.get("imagePullSecrets") == [{"name": "private-registry"}],
                "Metrics Pod Zarf image provenance differs")
        mounts = [mount for mount in spec["containers"][0]["volumeMounts"]
                  if mount["mountPath"] == "/var/run/secrets/kubernetes.io/serviceaccount"]
        require(len(mounts) == 1 and mounts[0].get("readOnly") is True
                and set(mounts[0]) == {"name", "readOnly", "mountPath"}, "Missing/unexpected projected service-account CA mount")
        ca_mount = mounts[0]["mountPath"]
        for mount in spec["containers"][0]["volumeMounts"]:
            path = posixpath.normpath(mount["mountPath"])
            require(path == mount["mountPath"], "Noncanonical metrics mount path")
            if mount is not mounts[0]:
                require(not (path.startswith(ca_mount + "/") or ca_mount.startswith(path.rstrip("/") + "/")),
                        "Overlapping service-account CA mount")
        volumes = [volume for volume in spec["volumes"] if volume["name"] == mounts[0]["name"]]
        require(len(volumes) == 1, "Ambiguous service-account volume")
        sources = volumes[0]["projected"]["sources"]
        require(len(sources) == 3 and all(len(source) == 1 for source in sources)
                and {next(iter(source)) for source in sources} == {"serviceAccountToken", "configMap", "downwardAPI"},
                "Unexpected service-account projection sources")
        roots = [source["configMap"] for source in sources if "configMap" in source]
        require(roots == [{"name": "kube-root-ca.crt", "items": [{"key": "ca.crt", "path": "ca.crt"}]}],
                "Projected service-account CA differs")
        token = next(source["serviceAccountToken"] for source in sources if "serviceAccountToken" in source)
        require(set(token) == {"expirationSeconds", "path"} and token["path"] == "token"
                and type(token["expirationSeconds"]) is int and 3600 <= token["expirationSeconds"] <= 7200,
                "Unexpected projected metrics token")
        downward = next(source["downwardAPI"] for source in sources if "downwardAPI" in source)
        require(downward == {"items": [{"path": "namespace", "fieldRef": {"apiVersion": "v1", "fieldPath": "metadata.namespace"}}]},
                "Unexpected service-account downward projection")
        expected[pod["metadata"]["uid"]] = pod["status"]["podIP"]
    slices = json.loads(kubectl("get", "endpointslices.discovery.k8s.io", "-n", NAMESPACE,
                              "-l", f"kubernetes.io/service-name={RELEASE}", "-o", "json"))["items"]
    observed = {}
    for item in slices:
        require(item["ports"] == [{"name": "https", "protocol": "TCP", "port": 10250, "appProtocol": "https"}],
                "Metrics endpoint port differs")
        for endpoint in item["endpoints"]:
            if endpoint.get("conditions", {}).get("ready") is not True:
                continue
            target = endpoint["targetRef"]
            require(target["kind"] == "Pod" and target["namespace"] == NAMESPACE
                    and target["uid"] in expected and endpoint["addresses"] == [expected[target["uid"]]],
                    "Metrics endpoint is not an owned ready metrics Pod")
            observed[target["uid"]] = endpoint["addresses"][0]
    require(observed == expected, "Metrics Service lacks ready Pod endpoints")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def verify_gateway(namespace: str, service: str, now: datetime | None = None) -> list[dict]:
    svc = json.loads(kubectl("get", "service", service, "-n", namespace, "-o", "json"))
    selector = svc["spec"]["selector"]
    require(bool(selector), "Missing gateway selector")
    query = ",".join(f"{key}={value}" for key, value in sorted(selector.items()))
    pods = json.loads(kubectl("get", "pods", "-n", namespace, "-l", query, "-o", "json"))["items"]
    ready = [pod for pod in pods if true_condition(pod, "Ready") and not pod["metadata"].get("deletionTimestamp")]
    require(bool(ready), "No ready gateway pods")
    samples = []
    for pod in ready:
        pod_name = pod["metadata"]["name"]
        metric = json.loads(kubectl("get", "--raw", f"/apis/metrics.k8s.io/v1beta1/namespaces/{namespace}/pods/{pod_name}"))
        require(metric["metadata"]["name"] == pod_name and metric["metadata"]["namespace"] == namespace,
                "Wrong gateway metric identity")
        fresh(metric, now or utcnow())
        samples.append({"timestamp": metric["timestamp"], "window": metric["window"]})
        containers = metric["containers"]
        require({item["name"] for item in containers} == {item["name"] for item in pod["spec"]["containers"]}
                and len(containers) == len(pod["spec"]["containers"]), "Incomplete gateway container metrics")
        for container in containers:
            usage(container["usage"])
    hpas = json.loads(kubectl("get", "hpa", "-n", namespace, "-o", "json"))["items"]
    selected = [hpa for hpa in hpas if hpa["spec"]["scaleTargetRef"] ==
                {"apiVersion": "apps/v1", "kind": "Deployment", "name": service}]
    require(len(selected) == 1, "Missing or ambiguous gateway HPA")
    hpa = selected[0]
    # Kubernetes 1.35 HPA strategy/controller omit generation/observedGeneration.
    # If supplied, require typed matching values; never invent a generation.
    identity = hpa_identity(hpa)
    observed_present = "observedGeneration" in hpa["status"]
    observed_generation = hpa["status"].get("observedGeneration")
    require((not observed_present or (type(observed_generation) is int
            and "generation" in hpa["metadata"] and observed_generation == hpa["metadata"]["generation"]))
            and true_condition(hpa, "AbleToScale") and true_condition(hpa, "ScalingActive"), "Gateway HPA not active")
    wanted = hpa["spec"]["metrics"]
    actual = hpa["status"].get("currentMetrics", [])
    require(bool(wanted) and len(wanted) == len(actual), "Missing HPA metrics")
    for requirement in wanted:
        require(requirement["type"] == "Resource", "Unexpected gateway HPA metric type")
        matches = [item for item in actual if item.get("type") == "Resource"
                   and item["resource"]["name"] == requirement["resource"]["name"]]
        require(len(matches) == 1 and bool(matches[0]["resource"].get("current")), "Missing current HPA resource metric")
        current = matches[0]["resource"]["current"]
        target_type = requirement["resource"]["target"]["type"]
        if target_type == "Utilization":
            value = current.get("averageUtilization")
            require(type(value) is int and value >= 0, "Invalid current HPA utilization")
        else:
            require(target_type == "AverageValue", "Unexpected HPA target type")
            usage({"cpu": current.get("averageValue"), "memory": "0"})
    current_hpa = json.loads(kubectl("get", "hpa", hpa["metadata"]["name"], "-n", namespace, "-o", "json"))
    require(hpa_identity(current_hpa) == identity, "Gateway HPA changed during readback")
    return samples


def verify() -> None:
    with readback_phase("ownership-receipt"):
        name, _, receipt = ownership.config()
        recorded = ownership.guard()
        installed = json.loads((receipt.parent / f"{name}.metrics" / "installed.json").read_text())
        require(installed["network_id"] == recorded["network_id"] and installed["chart_sha256"] == CHART_SHA
                and installed["image"] == IMAGE and installed["values_sha256"] == ownership.digest(VALUES.read_bytes())
                and installed["policy_sha256"] == ownership.digest(POLICY.read_bytes()), "Metrics receipt/source changed")
    with readback_phase("image-preparation"):
        runtime_image = imageprep.verify(installed["image_preparation"])
    with readback_phase("installed-identities"):
        for resource in installed["resources"]:
            require(get(resource)["metadata"]["uid"] == resource["metadata"]["uid"], "Installed metrics object replaced")
        expected = INVENTORY | {("Namespace", "", NAMESPACE), ("Package", NAMESPACE, RELEASE),
                                ("PeerAuthentication", NAMESPACE, "metrics-server-api-exception")}
        observed = [(item["kind"], item["metadata"].get("namespace", ""), item["metadata"]["name"])
                    for item in installed["resources"]]
        require(len(observed) == len(expected) and set(observed) == expected, "Incomplete installed metrics inventory")
    with readback_phase("metrics-policy"):
        for policy in yaml.safe_load_all(POLICY.read_text()):
            current = get(policy)
            require(current["spec"] == policy["spec"], "Installed metrics policy changed")
            if policy["kind"] == "Package":
                require(current.get("status", {}).get("phase") == "Ready"
                        and type(current["status"].get("observedGeneration")) is int
                        and current["status"]["observedGeneration"] == current["metadata"]["generation"]
                        and true_condition(current, "Ready"),
                        "Metrics Package has not reconciled its current generation")
    with readback_phase("aggregation-trust"):
        api = json.loads(kubectl("get", "apiservice", API, "-o", "json"))
        cert = validate_api(api)
        require(ownership.digest(cert) == installed["ca_sha256"] and true_condition(api, "Available"),
                "Metrics API trust changed or API unavailable")
        verify_certificate(cert)
    with readback_phase("workload-route"):
        validate_deployment(json.loads(kubectl("get", "deployment", RELEASE, "-n", NAMESPACE, "-o", "json")))
        verify_service(runtime_image)
    with readback_phase("kubelet-trust"):
        verify_kubelet(name)
    with readback_phase("node-metrics"):
        node_name = f"k3d-{name}-server-0"
        node = json.loads(kubectl("get", "--raw", f"/apis/metrics.k8s.io/v1beta1/nodes/{node_name}"))
        require(node["metadata"]["name"] == node_name, "Wrong node metric identity")
        fresh(node, utcnow())
        usage(node["usage"])
        samples = [{"timestamp": node["timestamp"], "window": node["window"]}]
    for label in ("admin", "tenant"):
        with readback_phase(f"{label}-gateway"):
            namespace, service = network.GATEWAYS[label]
            samples.extend(verify_gateway(namespace, service))
    with readback_phase("sample-freshness"):
        # Slow reads must not turn an earlier fresh sample into a false final pass.
        finished = utcnow()
        for sample in samples:
            fresh(sample, finished)
    print("Verified metrics API TLS, kubelet CA/IP SAN, fresh node/gateway metrics and active gateway HPAs; no production or load-test claim")


def main() -> int:
    try:
        require(len(sys.argv) == 2 and sys.argv[1] in {"install", "verify"}, "Usage: ci_metrics.py install|verify")
        {"install": install, "verify": verify}[sys.argv[1]]()
        return 0
    except (ownership.OwnershipError, OSError, ValueError, KeyError, TypeError, AttributeError,
            subprocess.TimeoutExpired, tarfile.TarError, yaml.YAMLError) as error:
        print(f"::error::CI metrics prerequisite failed: {str(error) if isinstance(error, ownership.OwnershipError) else type(error).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
