"""Pure derivation of local demo context values.

This module performs no I/O and does not validate actual ownership, symlinks,
or filesystem state. The caller performs any required I/O checks separately.
"""

import json
import re


_ERROR = "invalid local context input"
_ID_RE = re.compile(r"[0-9a-f]{32}\Z")


def _reject_constant(_value):
    raise ValueError(_ERROR) from None


def _object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_ERROR) from None
        result[key] = value
    return result


def _valid_state_dir(value):
    if not isinstance(value, str):
        return False
    try:
        encoded = value.encode("utf-8")
    except UnicodeError:
        return False
    if not 1 <= len(encoded) <= 1024:
        return False
    if not value.startswith("/") or value.startswith("//"):
        return False
    if value == "/" or value.endswith("/"):
        return False
    if "\\" in value or "\x00" in value:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    components = value.split("/")
    if any(component == "" for component in components[1:]):
        return False
    if any(component in (".", "..") for component in components[1:]):
        return False
    return True


def derive_local_context(body, state_dir, platform_name, machine, github_actions):
    """Derive context strings without accessing external process state."""
    try:
        if not isinstance(body, bytes) or len(body) > 4096:
            raise ValueError(_ERROR) from None
        try:
            text = body.decode("utf-8", errors="strict")
        except UnicodeError:
            raise ValueError(_ERROR) from None
        try:
            document = json.loads(
                text,
                object_pairs_hook=_object_without_duplicates,
                parse_constant=_reject_constant,
            )
        except (ValueError, RecursionError):
            raise ValueError(_ERROR) from None
        if not isinstance(document, dict) or set(document) != {"version", "id"}:
            raise ValueError(_ERROR) from None
        version = document["version"]
        identifier = document["id"]
        if isinstance(version, bool) or not isinstance(version, int) or version != 1:
            raise ValueError(_ERROR) from None
        if not isinstance(identifier, str) or _ID_RE.fullmatch(identifier) is None:
            raise ValueError(_ERROR) from None
        if not _valid_state_dir(state_dir):
            raise ValueError(_ERROR) from None
        if not isinstance(platform_name, str) or platform_name != "Linux":
            raise ValueError(_ERROR) from None
        if not isinstance(machine, str) or machine not in ("x86_64", "amd64"):
            raise ValueError(_ERROR) from None
        if not isinstance(github_actions, str) or github_actions not in ("", "false"):
            raise ValueError(_ERROR) from None
        cluster = "demo-" + identifier
        return {
            "cluster": cluster,
            "kubeconfig": state_dir + "/" + cluster + ".yaml",
            "receipt": state_dir + "/" + cluster + ".ownership.json",
            "state_dir": state_dir,
        }
    except ValueError:
        raise ValueError(_ERROR) from None
