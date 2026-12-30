"""Classify bounded, UID-bound public operator Events without disclosing messages.

This is diagnostic evidence only. Categories never qualify Package readiness.
Producer/source contracts are recorded in docs/CI_PACKAGE_EVENTS.md.
"""
from __future__ import annotations

import json
import re

from ci_cluster import OwnershipError, require

MAX_PAYLOAD = 64 * 1024
MAX_EVENTS = 32
MAX_MESSAGE = 4096
INVALID = "INVALID_EVENT_EVIDENCE"


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, INVALID)
        result[key] = value
    return result


def _constant(_value):
    raise OwnershipError(INVALID)


def expected_identity(recorded: dict) -> tuple[dict, list[str]]:
    """Use only the pre-existing strict Package receipt, never Event identifiers."""
    require(isinstance(recorded, dict) and recorded.get("apiVersion") == "uds.dev/v1alpha1"
            and recorded.get("kind") == "Package" and isinstance(recorded.get("metadata"), dict)
            and isinstance(recorded.get("spec"), dict), INVALID)
    metadata = recorded["metadata"]
    for key in ("name", "namespace", "uid"):
        value = metadata.get(key)
        require(isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,253}", value)), INVALID)
    require(type(metadata.get("generation")) is int and metadata["generation"] > 0, INVALID)
    sso = recorded["spec"].get("sso", [])
    require(isinstance(sso, list) and len(sso) <= 32, INVALID)
    clients = []
    for item in sso:
        require(isinstance(item, dict), INVALID)
        client = item.get("clientId")
        require(isinstance(client, str) and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,253}", client)), INVALID)
        require(client not in clients, INVALID)
        clients.append(client)
    return {"apiVersion": recorded["apiVersion"], "kind": recorded["kind"],
            **{key: metadata[key] for key in ("name", "namespace", "uid")}}, clients


def _category(message: str, identity: dict, clients: list[str]) -> str:
    if message == "Identity & Authorization is not deployed, but the package has SSO configuration":
        return "IDENTITY_UNAVAILABLE"
    if message == "Failed to write authservice secret for config":
        return "AUTHSERVICE_CONFIG_WRITE"
    if message in {f"Waiting {delay} seconds before retrying package" for delay in (3, 9, 27, 81)}:
        return "RETRY_BACKOFF"
    if message.startswith("Failed to create waypoint gateway: "):
        return "WAYPOINT_CREATE"
    if message.startswith(f"Failed to process ServiceMonitors for {identity['name']}, cause: "):
        return "SERVICE_MONITOR"
    for client in clients:
        client_prefix = (f"Failed to process Keycloak request for client '{client}', "
                         f"package {identity['namespace']}/{identity['name']}. Error: ")
        if message.startswith(client_prefix):
            suffix = message[len(client_prefix):]
            # Pinned KeycloakHttpError prepends status + comma + space. Match
            # only this literal allowlist, never statusText/provider data.
            for code in ("400", "401", "403", "404", "409", "429", "500", "502", "503", "504"):
                if suffix.startswith(code + ", "):
                    return "KEYCLOAK_HTTP_" + code
            return "KEYCLOAK_CLIENT_SYNC"
        if message.startswith(f"Failed to update auth policy for {client} in {identity['namespace']}: "):
            return "AUTHSERVICE_POLICY"
        waypoint = client if client.endswith("-waypoint") else client + "-waypoint"
        prefix = f"Timeout waiting for waypoint pod {waypoint} in {identity['namespace']} after "
        if re.fullmatch(re.escape(prefix) + r"[0-9]{1,9}ms", message):
            return "WAYPOINT_TIMEOUT"
    return "UNKNOWN_REDACTED"


def classify_events(raw: str | bytes, recorded: dict) -> list[str]:
    """Return sorted fixed labels or a fixed error; never return untrusted data."""
    identity, clients = expected_identity(recorded)
    try:
        require(isinstance(raw, (str, bytes)), INVALID)
        encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
        require(len(encoded) <= MAX_PAYLOAD, INVALID)
        value = json.loads(encoded.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
        # Reject exponent overflow and lone surrogates anywhere, including fields
        # that are not subsequently used by this classifier.
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        require(isinstance(value, dict) and value.get("apiVersion") == "v1"
                and value.get("kind") == "EventList" and isinstance(value.get("items"), list), INVALID)
        metadata = value.get("metadata", {})
        require(isinstance(metadata, dict) and metadata.get("continue", "") == ""
                and type(metadata.get("remainingItemCount", 0)) is int
                and metadata.get("remainingItemCount", 0) == 0, INVALID)
        require(len(value["items"]) <= MAX_EVENTS, INVALID)
        categories = set()
        for event in value["items"]:
            # Raw typed EventList encoding can omit per-item TypeMeta. Only
            # absence inherits the already verified outer type; explicit wrong
            # or null values never do. involvedObject remains fully mandatory.
            require(isinstance(event, dict) and event.get("apiVersion", "v1") == "v1"
                    and event.get("kind", "Event") == "Event" and event.get("type") == "Warning"
                    and event.get("reason") == "ReconciliationFailed"
                    and event.get("reportingComponent") == "uds.dev/operator", INVALID)
            event_metadata = event.get("metadata")
            involved = event.get("involvedObject")
            require(isinstance(event_metadata, dict)
                    and event_metadata.get("namespace") == identity["namespace"]
                    and isinstance(involved, dict)
                    and all(involved.get(key) == expected for key, expected in identity.items()), INVALID)
            message = event.get("message")
            require(isinstance(message, str) and len(message.encode("utf-8")) <= MAX_MESSAGE, INVALID)
            categories.add(_category(message, identity, clients))
        return sorted(categories)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise OwnershipError(INVALID) from None
