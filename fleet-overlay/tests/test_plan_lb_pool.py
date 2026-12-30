"""Black-box failure injection for the pure stdin/stdout CI pool planner."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/plan_lb_pool.py"
BASE = {
    "subnet": "10.2.0.0/16",
    "gateway": "10.2.0.1",
    "node_ip": "10.2.3.2",
    "container_ips": ["10.2.3.3", "10.2.4.200"],
}
EXPECTED = {
    "pool": "10.2.3.200-10.2.3.215",
    "admin_ip": "10.2.3.200",
    "tenant_ip": "10.2.3.201",
}


def encoded(value):
    return json.dumps(value, separators=(",", ":")).encode()


class PlannerTests(unittest.TestCase):
    def run_cli(self, data):
        return subprocess.run(
            [sys.executable, str(SCRIPT)], input=data, capture_output=True, timeout=5
        )

    def assert_valid(self, value, expected=EXPECTED):
        result = self.run_cli(encoded(value))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(json.loads(result.stdout), expected)
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def assert_invalid(self, data):
        result = self.run_cli(data)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr.strip())
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertNotIn(b"PRIVATE_SENTINEL", result.stderr)

    def test_valid_16_uses_nodes_24(self):
        self.assert_valid(BASE)

    def test_valid_24(self):
        self.assert_valid({**BASE, "subnet": "10.2.3.0/24", "gateway": "10.2.3.1", "container_ips": []})

    def test_valid_large_subnet_and_last_octets(self):
        self.assert_valid(
            {"subnet": "0.0.0.0/0", "gateway": "0.0.0.1", "node_ip": "255.255.255.2", "container_ips": []},
            {"pool": "255.255.255.200-255.255.255.215", "admin_ip": "255.255.255.200", "tenant_ip": "255.255.255.201"},
        )

    def test_deterministic(self):
        first = self.run_cli(encoded(BASE))
        second = self.run_cli(encoded(BASE))
        self.assertEqual((first.returncode, first.stdout, first.stderr), (second.returncode, second.stdout, second.stderr))

    def test_reserved_boundaries_outside_pool_accepted(self):
        for field in ("gateway", "node_ip", "container_ips"):
            for octet in (199, 216):
                with self.subTest(field=field, octet=octet):
                    address = "10.2.3." + str(octet)
                    self.assert_valid({**BASE, field: [address] if field == "container_ips" else address})

    def test_every_reserved_pool_address_rejected(self):
        for field in ("gateway", "node_ip", "container_ips"):
            for octet in range(200, 216):
                with self.subTest(field=field, octet=octet):
                    address = "10.2.3." + str(octet)
                    self.assert_invalid(encoded({**BASE, field: [address] if field == "container_ips" else address}))

    def test_other_24_address_does_not_conflict(self):
        self.assert_valid({**BASE, "container_ips": ["10.2.0.200", "10.2.4.215"]})

    def test_repeated_snapshot_addresses_outside_pool_are_accepted(self):
        # A node is itself a Docker container and may appear in both fields.
        # This planner checks proposed-pool intersections, not global uniqueness.
        for changes in (
            {"container_ips": [BASE["node_ip"], BASE["node_ip"]]},
            {"container_ips": ["10.2.3.10", "10.2.3.10"]},
            {"gateway": BASE["node_ip"]},
        ):
            with self.subTest(changes=changes):
                self.assert_valid({**BASE, **changes})

    def test_missing_and_extra_fields(self):
        for field in BASE:
            with self.subTest(field=field):
                self.assert_invalid(encoded({key: val for key, val in BASE.items() if key != field}))
        self.assert_invalid(encoded({**BASE, "PRIVATE_SENTINEL": "extra"}))

    def test_non_object_root(self):
        for value in (None, True, 3, 1.5, "PRIVATE_SENTINEL", [], [BASE]):
            with self.subTest(value=value):
                self.assert_invalid(encoded(value))

    def test_non_string_network_and_addresses(self):
        for field in ("subnet", "gateway", "node_ip"):
            for value in (None, True, False, 169214722, 1.5, [], {}, ["10.2.3.1"]):
                with self.subTest(field=field, value=value):
                    self.assert_invalid(encoded({**BASE, field: value}))

    def test_container_collection_and_entry_types(self):
        for value in (None, True, 3, "10.2.3.4", {}, [["10.2.3.4"]], [True], [None], [169214722], [1.5], [{}]):
            with self.subTest(value=value):
                self.assert_invalid(encoded({**BASE, "container_ips": value}))

    def test_address_validation_and_containment(self):
        for value in ("::1", "::ffff:10.2.3.4", "10.2.3.4%zone", "10.2.003.4", "10.2.3.4/24", "10.2.3.256", " 10.2.3.4", "10.2.3.4 ", "10.3.0.1", "", "PRIVATE_SENTINEL", "\ud800"):
            for field in ("gateway", "node_ip", "container_ips"):
                with self.subTest(field=field, value=repr(value)):
                    self.assert_invalid(encoded({**BASE, field: [value] if field == "container_ips" else value}))

    def test_network_validation(self):
        for value in ("10.2.0.1/16", "10.2.3.0/25", "10.2.3.2/32", "10.2.0.0/016", "10.2.0.0/255.255.0.0", "10.2.0.0/0.0.255.255", "::/0", "10.02.0.0/16", "10.2.0.0", "10.2.0.0/16%zone", " 10.2.0.0/16", "", "PRIVATE_SENTINEL", "\ud800"):
            with self.subTest(value=repr(value)):
                self.assert_invalid(encoded({**BASE, "subnet": value}))

    def test_duplicate_keys_including_escaped_key(self):
        base = encoded(BASE)
        for suffix in (b',"subnet":"10.2.0.0/16"}', b',"sub\\u006eet":"10.2.0.0/16"}'):
            self.assert_invalid(base[:-1] + suffix)
        self.assert_invalid(base[:-1] + b',"extra":{"a":1,"a":1}}')

    def test_nonfinite_constants(self):
        for value in (b"NaN", b"Infinity", b"-Infinity", b"1e9999"):
            self.assert_invalid(encoded(BASE).replace(b'"10.2.3.2"', value))
        self.assert_invalid(encoded(BASE)[:-1] + b',"extra":[NaN]}')

    def test_malformed_json_utf8_and_trailing_objects(self):
        for value in (b"", b" ", b"{", b"null!", b"\xef\xbb\xbf" + encoded(BASE), b"\xff", b'{"subnet":"\xff"}', encoded(BASE) + b"{}", encoded(BASE) + b"PRIVATE_SENTINEL"):
            with self.subTest(value=value[:20]):
                self.assert_invalid(value)

    def test_deep_json_and_large_integer_fail_cleanly(self):
        self.assert_invalid(b"[" * 3000 + b"0" + b"]" * 3000)
        self.assert_invalid(b"9" * 5000)

    def test_exact_input_cap_and_overflow(self):
        data = encoded(BASE)
        exact = data + b" " * (16384 - len(data))
        result = self.run_cli(exact)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), EXPECTED)
        self.assertEqual(result.stderr, b"")
        self.assert_invalid(exact + b" ")
        self.assert_invalid(exact + b"PRIVATE_SENTINEL" * 1000)

    def test_stdin_read_is_bounded_before_parsing(self):
        spec = importlib.util.spec_from_file_location("pool_planner_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        class GuardedStream:
            def __init__(self):
                self.calls = []

            def read(self, size=-1):
                self.calls.append(size)
                if size != 16385:
                    raise AssertionError("unbounded or incorrect read")
                return b" " * size

        stream = GuardedStream()
        stdin = type("Input", (), {"buffer": stream})()
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(module.sys, "stdin", stdin), patch.object(module.sys, "stdout", stdout), patch.object(module.sys, "stderr", stderr):
            self.assertEqual(module.main(), 1)
        self.assertEqual(stream.calls, [16385])
        self.assertEqual(stdout.getvalue(), "")
        self.assertTrue(stderr.getvalue().strip())


if __name__ == "__main__":
    unittest.main()
