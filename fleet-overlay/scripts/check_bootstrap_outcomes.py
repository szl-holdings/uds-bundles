#!/usr/bin/env python3
"""Check four bootstrap stage outcomes without external side effects."""

import json
import sys


STAGE_NAMES = ("cluster", "storage", "zarf", "core")


def main(argv=None):
    values = sys.argv[1:] if argv is None else argv
    if len(values) != 4:
        print("Expected exactly four outcomes: cluster storage zarf core", file=sys.stderr)
        return 2
    outcomes = dict(zip(STAGE_NAMES, values))
    for name in STAGE_NAMES:
        value = outcomes[name]
        display = value if value in {"success", "failure", "cancelled", "skipped"} else "invalid"
        print(f"{name}: {json.dumps(display)}")

    if all(outcomes[name] == "success" for name in STAGE_NAMES):
        print("in-cluster bootstrap verified")
        return 0

    print("bootstrap unavailable")
    return 1


if __name__ == "__main__":
    sys.exit(main())
