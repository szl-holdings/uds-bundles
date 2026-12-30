# Copyright 2026 SZL Holdings
# SPDX-License-Identifier: Apache-2.0
#
# a11oy lean UDS runtime — serves canonical health/identity/mesh-reachability
# endpoints so the a11oy->amaru->sentra->killinchu->rosie Istio smoke test is REAL.
# ADDITIVE: mirrors the live HF Space contract; does not replace it.
import urllib.error
import urllib.request
from fastapi import FastAPI
from fastapi.responses import JSONResponse

# Doctrine v11 LOCKED — preserved verbatim.
DOCTRINE_V11 = {
    "declarations": 749,
    "unique_axioms": 14,
    "sorries": 163,
    "yuyay": "13-axis yuyay_v3",
    "replay_hash": "bacf54434f1a3bf2d758b27a62d5fd580ca4c8d3b180693573eeebcaea631fc5",
    "A2": "IsHomogeneous",
    "A4": "IsBounded",
    "slsa": "L1",
    "lambda": "Conjecture 1",
}
ANCHOR_GATES = ["LiuHuiPi", "MadhavaBound", "FalsePosition",
                "SummationInvariant", "AdversarialRobustness"]

app = FastAPI(title="a11oy-runtime", version="uds-v0.3.1")

@app.get("/api/a11oy/healthz")
def healthz():
    return {"status": "ok", "flagship": "a11oy", "version": "uds-v0.3.1"}

@app.get("/api/a11oy/v1/identity")
def identity():
    return {"flagship": "a11oy", "role": "orchestration-kernel",
            "doctrine_v11": DOCTRINE_V11, "anchor_gates": ANCHOR_GATES}

@app.get("/api/a11oy/v1/gates")
def gates():
    return {"gates": ANCHOR_GATES, "strictMode": True, "failClosed": True}

# Fixed peer health endpoints already used by the airgap mesh smoke.
MESH_TARGETS = {
    "amaru": "http://amaru.amaru.svc.cluster.local:8080/api/amaru/healthz",
    "sentra": "http://sentra.sentra.svc.cluster.local:8080/api/sentra/healthz",
    "killinchu": "http://killinchu.killinchu.svc.cluster.local:8080/killinchu/healthz",
    "rosie": "http://rosie.rosie.svc.cluster.local:8080/api/rosie/healthz",
}
MESH_TIMEOUT_SECONDS = 2


def probe_mesh():
    """Measure every peer on each request; never reuse an earlier green result."""
    out = {}
    for name, url in MESH_TARGETS.items():
        try:
            with urllib.request.urlopen(url, timeout=MESH_TIMEOUT_SECONDS) as response:
                out[name] = {"reachable": response.status == 200, "status": response.status}
        except urllib.error.HTTPError as exc:
            out[name] = {"reachable": False, "status": exc.code, "error": str(exc)[:80]}
            exc.close()
        except Exception as exc:
            # Timeout, DNS and refusal are failed observations, not missing peers.
            out[name] = {"reachable": False, "error": str(exc)[:80]}
    green = bool(MESH_TARGETS) and set(out) == set(MESH_TARGETS) and all(
        peer.get("reachable") is True and peer.get("status") == 200
        for peer in out.values()
    )
    return {"mesh": out, "all_green": green}


@app.get("/api/a11oy/v1/reason")
def reason():
    """Readiness of this lean runtime's mesh dependencies, not model inference."""
    observed = probe_mesh()
    return JSONResponse(
        {
            "router": "puriq-open-llm",
            "backends": ["llama", "qwen"],
            "ready": observed["all_green"],
            "readiness_scope": "mesh_reachability",
            "backend_readiness": "unverified",
            **observed,
        },
        status_code=200 if observed["all_green"] else 503,
    )


@app.get("/api/a11oy/v1/mesh")
def mesh():
    """Diagnostic contract: HTTP 200 means the probe ran; inspect all_green."""
    return JSONResponse(probe_mesh())
