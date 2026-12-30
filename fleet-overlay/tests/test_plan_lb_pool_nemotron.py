import unittest
import subprocess
import sys
import json
from pathlib import Path


class TestPlanLBPool(unittest.TestCase):
    def setUp(self):
        self.script = Path(__file__).resolve().parents[1] / "scripts/plan_lb_pool.py"
        self.python = sys.executable

    def run_cli(self, input_bytes: bytes, timeout=5):
        return subprocess.run(
            [self.python, str(self.script)],
            input=input_bytes,
            capture_output=True,
            timeout=timeout
        )

    def make_input(self, obj: dict) -> bytes:
        return json.dumps(obj, separators=(',', ':')).encode('utf-8')

    def test_valid_basic(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.10", "10.2.3.11"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, b'')
        out = json.loads(res.stdout.decode('utf-8'))
        self.assertEqual(set(out.keys()), {"pool", "admin_ip", "tenant_ip"})
        self.assertEqual(out["pool"], "10.2.3.200-10.2.3.215")
        self.assertEqual(out["admin_ip"], "10.2.3.200")
        self.assertEqual(out["tenant_ip"], "10.2.3.201")

    def test_valid_boundary_199_allowed(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.199"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, b'')
        out = json.loads(res.stdout.decode('utf-8'))
        self.assertEqual(out["pool"], "10.2.3.200-10.2.3.215")

    def test_valid_boundary_216_allowed(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.216"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, b'')
        out = json.loads(res.stdout.decode('utf-8'))
        self.assertEqual(out["pool"], "10.2.3.200-10.2.3.215")

    def test_conflict_gateway_in_pool(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.200",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.10"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_conflict_node_ip_in_pool(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.205",
            "container_ips": ["10.2.3.10"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_conflict_container_ip_in_pool(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.210"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_conflict_container_ip_200(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.200"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_conflict_container_ip_215(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.215"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_wrong_type_bool(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": True,
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.10"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_wrong_type_ipv6(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "::1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.10"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_wrong_type_outside_subnet(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "192.168.1.1",
            "container_ips": ["10.2.3.10"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_missing_key(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2"
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_extra_key(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.10"],
            "extra": "field"
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_duplicate_keys(self):
        raw = b'{"subnet": "10.2.3.0/24", "gateway": "10.2.3.1", "node_ip": "10.2.3.2", "container_ips": ["10.2.3.10"], "subnet": "10.2.3.0/24"}'
        res = self.run_cli(raw)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_invalid_utf8(self):
        raw = b'{"subnet": "10.2.3.0/24", "gateway": "10.2.3.1", "node_ip": "10.2.3.2", "container_ips": ["10.2.3.10"]}'
        raw = raw[:-1] + b'\xff'
        res = self.run_cli(raw)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_over_limit(self):
        obj = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.10"]
        }
        base = json.dumps(obj, separators=(',', ':')).encode('utf-8')
        padding = b' ' * (16385 - len(base))
        raw = base + padding
        self.assertGreater(len(raw), 16384)
        res = self.run_cli(raw)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_malformed_json(self):
        raw = b'{"subnet": "10.2.3.0/24", "gateway": "10.2.3.1", "node_ip": "10.2.3.2", "container_ips": ["10.2.3.10"]'
        res = self.run_cli(raw)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_subnet_prefix_too_long(self):
        inp = {
            "subnet": "10.2.3.0/25",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": ["10.2.3.10"]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_non_finite_numbers(self):
        raw = b'{"subnet": "10.2.3.0/24", "gateway": "10.2.3.1", "node_ip": "10.2.3.2", "container_ips": [NaN]}'
        res = self.run_cli(raw)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')

    def test_nested_container_type_rejected(self):
        inp = {
            "subnet": "10.2.3.0/24",
            "gateway": "10.2.3.1",
            "node_ip": "10.2.3.2",
            "container_ips": [[["10.2.3.10"]]]
        }
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertNotEqual(res.stderr, b'')


    def test_parser_recursion_rejected(self):
        raw = b'{"subnet":"10.2.3.0/24","gateway":"10.2.3.1","node_ip":"10.2.3.2","container_ips":' + b'[' * 2000 + b'0' + b']' * 2000 + b'}'
        res = self.run_cli(raw)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b'')
        self.assertTrue(res.stderr.strip())
        self.assertNotIn(b'Traceback', res.stderr)

    def test_16_network_uses_node_24_and_is_deterministic(self):
        inp = {"subnet": "10.2.0.0/16", "gateway": "10.2.0.1", "node_ip": "10.2.3.2", "container_ips": ["10.2.4.200"]}
        res = self.run_cli(self.make_input(inp))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, b'')
        self.assertEqual(json.loads(res.stdout), {"pool":"10.2.3.200-10.2.3.215","admin_ip":"10.2.3.200","tenant_ip":"10.2.3.201"})
        repeated = self.run_cli(self.make_input(inp))
        self.assertEqual((res.returncode, res.stdout, res.stderr), (repeated.returncode, repeated.stdout, repeated.stderr))

    def test_noncanonical_cidr_rejected(self):
        for subnet in ("10.2.0.1/16", "10.2.0.0/016", "10.2.0.0/255.255.0.0", "10.2.0.0/0.0.255.255"):
            with self.subTest(subnet=subnet):
                inp = {"subnet": subnet, "gateway": "10.2.0.1", "node_ip": "10.2.3.2", "container_ips": []}
                res = self.run_cli(self.make_input(inp))
                self.assertEqual(res.returncode, 1)
                self.assertEqual(res.stdout, b'')
                self.assertTrue(res.stderr.strip())

if __name__ == '__main__':
    unittest.main()
