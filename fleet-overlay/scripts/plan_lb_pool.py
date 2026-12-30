#!/usr/bin/env python3
"""Plan a CI address pool from a supplied snapshot; do not reserve addresses."""
import ipaddress
import json
import sys

MAX_INPUT_BYTES = 16384
READ_LIMIT = MAX_INPUT_BYTES + 1
EXPECTED_KEYS = {"subnet", "gateway", "node_ip", "container_ips"}


class InvalidInput(Exception):
    pass


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInput()
        result[key] = value
    return result


def reject_nonfinite_constant(_value):
    raise InvalidInput()


def parse_ipv4(value):
    if not isinstance(value, str):
        raise InvalidInput()
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise InvalidInput() from exc
    if address.version != 4:
        raise InvalidInput()
    return address


def main():
    try:
        raw = sys.stdin.buffer.read(READ_LIMIT)
        if len(raw) > MAX_INPUT_BYTES:
            raise InvalidInput()
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise InvalidInput() from exc
        try:
            data = json.loads(
                text,
                object_pairs_hook=reject_duplicate_keys,
                parse_constant=reject_nonfinite_constant,
            )
        except InvalidInput:
            raise
        except (json.JSONDecodeError, RecursionError, ValueError) as exc:
            raise InvalidInput() from exc

        if not isinstance(data, dict) or set(data) != EXPECTED_KEYS:
            raise InvalidInput()

        subnet_value = data["subnet"]
        if not isinstance(subnet_value, str):
            raise InvalidInput()
        try:
            subnet = ipaddress.ip_network(subnet_value, strict=True)
        except ValueError as exc:
            raise InvalidInput() from exc
        if (
            subnet.version != 4
            or subnet.prefixlen > 24
            or subnet_value != str(subnet)
        ):
            raise InvalidInput()

        gateway = parse_ipv4(data["gateway"])
        node_ip = parse_ipv4(data["node_ip"])
        container_values = data["container_ips"]
        if not isinstance(container_values, list):
            raise InvalidInput()
        container_ips = [parse_ipv4(value) for value in container_values]

        if gateway not in subnet or node_ip not in subnet:
            raise InvalidInput()
        if any(address not in subnet for address in container_ips):
            raise InvalidInput()

        node_network = ipaddress.ip_network(
            f"{node_ip}/24", strict=False
        )
        pool_addresses = [
            ipaddress.IPv4Address(int(node_network.network_address) + offset)
            for offset in range(200, 216)
        ]
        if any(address not in subnet for address in pool_addresses):
            raise InvalidInput()

        reserved = {gateway, node_ip, *container_ips}
        if any(address in reserved for address in pool_addresses):
            raise InvalidInput()

        base = str(node_network.network_address).rsplit(".", 1)[0]
        output = {
            "pool": f"{base}.200-{base}.215",
            "admin_ip": f"{base}.200",
            "tenant_ip": f"{base}.201",
        }
        sys.stdout.write(json.dumps(output, separators=(",", ":")) + "\n")
        return 0
    except (InvalidInput, OSError):
        try:
            sys.stderr.write("invalid input\n")
        except OSError:
            # Closed stderr must not turn invalid input into a successful result.
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
