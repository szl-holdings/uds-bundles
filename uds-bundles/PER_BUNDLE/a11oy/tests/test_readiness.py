# Copyright 2026 SZL Holdings — SPDX-License-Identifier: Apache-2.0
"""In-process HTTP contracts; every outbound peer request is replaced."""
import importlib.util
import io
import socket
import urllib.error
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


PEERS = ("amaru", "sentra", "killinchu", "rosie")
URLS = [
    "http://amaru.amaru.svc.cluster.local:8080/api/amaru/healthz",
    "http://sentra.sentra.svc.cluster.local:8080/api/sentra/healthz",
    "http://killinchu.killinchu.svc.cluster.local:8080/killinchu/healthz",
    "http://rosie.rosie.svc.cluster.local:8080/api/rosie/healthz",
]
ENDPOINTS = ("/api/a11oy/v1/mesh", "/api/a11oy/v1/reason")


@pytest.fixture(scope="module")
def runtime():
    path = Path(__file__).resolve().parents[1] / "serve.py"
    spec = importlib.util.spec_from_file_location("a11oy_bundle_runtime", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def install_probes(monkeypatch, runtime, outcomes):
    calls = []

    def urlopen(url, *, timeout):
        calls.append((url, timeout))
        outcome = outcomes[URLS.index(url)]
        if isinstance(outcome, Exception):
            raise outcome
        return nullcontext(SimpleNamespace(status=outcome))

    monkeypatch.setattr(runtime.urllib.request, "urlopen", urlopen)
    return calls


def failure(kind):
    return {
        "timeout": lambda: TimeoutError("timed out"),
        "wrapped_timeout": lambda: urllib.error.URLError(TimeoutError("timed out")),
        "dns": lambda: urllib.error.URLError(socket.gaierror(-2, "name not known")),
        "refusal": lambda: urllib.error.URLError(ConnectionRefusedError(111, "refused")),
        "http_error": lambda: urllib.error.HTTPError(
            URLS[1], 503, "unavailable", {}, io.BytesIO()
        ),
        "http_503": lambda: 503,
        "http_204": lambda: 204,
        "http_301": lambda: 301,
    }[kind]()


@pytest.mark.parametrize("path", ENDPOINTS)
def test_complete_healthy_mesh_is_ready(runtime, monkeypatch, path):
    calls = install_probes(monkeypatch, runtime, [200] * 4)
    with TestClient(runtime.app) as client:
        response = client.get(path)
    assert response.status_code == 200
    body = response.json()
    assert body["all_green"] is True
    assert set(body["mesh"]) == set(PEERS)
    assert all(peer == {"reachable": True, "status": 200} for peer in body["mesh"].values())
    assert calls == [(url, 2) for url in URLS]
    if path.endswith("/reason"):
        assert body["ready"] is True
        assert body["router"] == "puriq-open-llm"
        assert body["backends"] == ["llama", "qwen"]
        assert body["readiness_scope"] == "mesh_reachability"
        assert body["backend_readiness"] == "unverified"


@pytest.mark.parametrize("path", ENDPOINTS)
@pytest.mark.parametrize(
    "kind", ("timeout", "wrapped_timeout", "dns", "refusal", "http_error", "http_503", "http_204", "http_301")
)
def test_partial_failure_checks_every_peer_and_fails_readiness(runtime, monkeypatch, path, kind):
    calls = install_probes(monkeypatch, runtime, [200, failure(kind), 200, 200])
    with TestClient(runtime.app) as client:
        response = client.get(path)
    assert response.status_code == (503 if path.endswith("/reason") else 200)
    body = response.json()
    assert body["all_green"] is False
    assert set(body["mesh"]) == set(PEERS)
    assert body["mesh"]["sentra"]["reachable"] is False
    assert all(body["mesh"][name]["reachable"] is True for name in ("amaru", "killinchu", "rosie"))
    assert calls == [(url, 2) for url in URLS]
    if kind in {"http_error", "http_503"}:
        assert body["mesh"]["sentra"]["status"] == 503
    if path.endswith("/reason"):
        assert body["ready"] is False
        assert body["backend_readiness"] == "unverified"


@pytest.mark.parametrize("path", ENDPOINTS)
def test_total_outage_is_not_green(runtime, monkeypatch, path):
    calls = install_probes(monkeypatch, runtime, [failure("refusal") for _ in PEERS])
    with TestClient(runtime.app) as client:
        response = client.get(path)
    assert response.status_code == (503 if path.endswith("/reason") else 200)
    body = response.json()
    assert body["all_green"] is False
    assert set(body["mesh"]) == set(PEERS)
    assert all(peer["reachable"] is False for peer in body["mesh"].values())
    assert len(calls) == 4


@pytest.mark.parametrize("path", ENDPOINTS)
def test_fresh_probes_follow_failure_and_recovery(runtime, monkeypatch, path):
    with TestClient(runtime.app) as client:
        for outcomes, expected in (([200] * 4, True), ([failure("dns")] * 4, False), ([200] * 4, True)):
            calls = install_probes(monkeypatch, runtime, outcomes)
            response = client.get(path)
            assert response.json()["all_green"] is expected
            assert response.status_code == (503 if path.endswith("/reason") and not expected else 200)
            assert len(calls) == 4
            if path.endswith("/reason"):
                assert response.json()["ready"] is expected


def test_empty_target_set_cannot_pass_vacuously(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "MESH_TARGETS", {})
    with TestClient(runtime.app) as client:
        response = client.get("/api/a11oy/v1/reason")
    assert response.status_code == 503
    assert response.json()["ready"] is False
    assert response.json()["all_green"] is False


def test_local_health_identity_and_gates_do_not_probe_peers(runtime, monkeypatch):
    def unexpected_probe(*args, **kwargs):
        pytest.fail("local health, identity and gates must not depend on peers")

    monkeypatch.setattr(runtime.urllib.request, "urlopen", unexpected_probe)
    with TestClient(runtime.app) as client:
        response = client.get("/api/a11oy/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "flagship": "a11oy", "version": "uds-v0.3.1"}
        identity = client.get("/api/a11oy/v1/identity").json()
        assert identity["role"] == "orchestration-kernel"
        assert identity["doctrine_v11"]["declarations"] == 749
        gates = client.get("/api/a11oy/v1/gates").json()
        assert gates["strictMode"] is True
        assert gates["failClosed"] is True
        assert len(gates["gates"]) == 5


def test_probe_errors_are_bounded_and_do_not_drop_a_peer(runtime, monkeypatch):
    install_probes(monkeypatch, runtime, [200, urllib.error.URLError("x" * 500), 200, 200])
    with TestClient(runtime.app) as client:
        body = client.get("/api/a11oy/v1/mesh").json()
    assert body["all_green"] is False
    assert len(body["mesh"]["sentra"]["error"]) == 80
    assert set(body["mesh"]) == set(PEERS)
