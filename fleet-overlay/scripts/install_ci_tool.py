#!/usr/bin/env python3
"""Install one byte-pinned tool into this GitHub runner's exclusive directory."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import urllib.error
import urllib.request

TOOLS = {
    "k3d": {
        "version": "5.8.3", "size": 24219800,
        "url": "https://github.com/k3d-io/k3d/releases/download/v5.8.3/k3d-linux-amd64",
        "sha256": "dbaa79a76ace7f4ca230a1ff41dc7d8a5036a8ad0309e9c54f9bf3836dbe853e",
    },
    "uds": {
        "version": "0.32.0", "size": 192417954,
        "url": "https://github.com/defenseunicorns/uds-cli/releases/download/v0.32.0/uds-cli_v0.32.0_Linux_amd64",
        "sha256": "ad12917d1bfda029a8db2dace1bb873df6fa331f74b7f1f9edb13db4066e0834",
    },
}


class ToolError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise ToolError(message)


def install(tool):
    require(tool in TOOLS, "Unknown tool")
    require(os.environ.get("GITHUB_ACTIONS") == "true", "GitHub runner required")
    require(platform.system() == "Linux" and platform.machine() == "x86_64", "Linux amd64 runner required")
    run_id, attempt = os.environ.get("GITHUB_RUN_ID", ""), os.environ.get("GITHUB_RUN_ATTEMPT", "")
    require(all(re.fullmatch(r"[1-9][0-9]{0,19}", v) for v in (run_id, attempt)), "Invalid run identity")
    temporary = Path(os.environ.get("RUNNER_TEMP", ""))
    output = Path(os.environ.get("GITHUB_PATH", ""))
    require(temporary.is_absolute() and temporary.is_dir() and temporary.resolve() == temporary,
            "Absolute regular runner temp directory required")
    require(output.is_absolute() and output.is_file() and not output.is_symlink(), "Regular GitHub path output required")
    directory = temporary / f"fleet-tool-{run_id}-{attempt}-{tool}"
    directory.mkdir(mode=0o700)  # fail closed on preexisting files/directories; never adopt
    partial = directory / "download.partial"
    spec = TOOLS[tool]
    digest = hashlib.sha256()
    size = 0
    # HTTPS uses the platform's verified trust store. No tokens, trust bypass or shell installer.
    with urllib.request.urlopen(spec["url"], timeout=60) as response, partial.open("xb") as destination:
        while block := response.read(1024 * 1024):
            size += len(block)
            require(size <= spec["size"], "Downloaded tool exceeds pinned size")
            digest.update(block)
            destination.write(block)
    require(size == spec["size"] and digest.hexdigest() == spec["sha256"], "Downloaded tool differs from pin")
    target = directory / tool
    partial.rename(target)
    target.chmod(0o700)
    # Bytes are verified before any execution. Do not register a broken executable.
    subprocess.run([str(target), "version"], check=True, capture_output=True, timeout=15)
    with output.open("a", encoding="utf-8") as destination:
        destination.write(str(directory) + "\n")
    print(f"Installed verified {tool} {spec['version']} for this runner")
    return target


def main():
    try:
        require(len(sys.argv) == 2, "Select exactly one pinned tool")
        install(sys.argv[1])
        return 0
    except (ToolError, OSError, ValueError, subprocess.SubprocessError, urllib.error.URLError) as error:
        # Network/process exception payloads can contain environment-specific information.
        print(str(error) if isinstance(error, ToolError) else f"Tool installation failed: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
