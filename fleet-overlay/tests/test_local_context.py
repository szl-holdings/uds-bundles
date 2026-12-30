"""Independent tests for the reviewed generic model draft; no external I/O."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from local_context import derive_local_context


class LocalContextTests(unittest.TestCase):
    def body(self, **changes):
        value = {"version": 1, "id": "0123456789abcdef" * 2}
        value.update(changes)
        return json.dumps(value).encode()

    def call(self, body=None, path="/tmp/demo-state", platform="Linux", machine="amd64", gha=""):
        return derive_local_context(self.body() if body is None else body, path, platform, machine, gha)

    def invalid(self, *args, **kwargs):
        with self.assertRaises(ValueError) as caught:
            self.call(*args, **kwargs)
        self.assertEqual(str(caught.exception), "invalid local context input")

    def test_exact_outputs_and_supported_platforms(self):
        for machine in ("amd64", "x86_64"):
            for gha in ("", "false"):
                value = self.call(machine=machine, gha=gha)
                name = "demo-" + "0123456789abcdef" * 2
                self.assertEqual(value, {"cluster": name, "state_dir": "/tmp/demo-state",
                    "kubeconfig": f"/tmp/demo-state/{name}.yaml", "receipt": f"/tmp/demo-state/{name}.ownership.json"})

    def test_unicode_paths_and_exact_byte_bound(self):
        self.assertEqual(self.call(path="/tmp/démo")['state_dir'], "/tmp/démo")
        self.call(path="/" + "a" * 1023)
        self.invalid(path="/" + "a" * 1024)
        self.invalid(path="/" + "é" * 512)

    def test_invalid_path_forms(self):
        for path in ("", "/", "relative", "//tmp/x", "/tmp//x", "/tmp/./x", "/tmp/../x", "/tmp/x/",
                     "/tmp\\x", "/tmp/\x00x", "/tmp/\nx", "/tmp/\tx", "/tmp/\x7fx", "/tmp/\ud800", 1, None, b"/tmp/x"):
            with self.subTest(path=repr(path)):
                self.invalid(path=path)

    def test_identifier_and_version_types(self):
        for value in (True, False, 1.0, 0, 2, "1", None, []):
            self.invalid(self.body(version=value))
        for value in ("a" * 31, "a" * 33, "A" * 32, "g" * 32, "a" * 31 + "\n", None, True, 123, []):
            self.invalid(self.body(id=value))

    def test_duplicate_keys_and_exact_shape(self):
        for body in (b'{"version":1,"version":1,"id":"' + b'a' * 32 + b'"}', b'{}', b'[]', b'null',
                     b'{"version":1}', self.body(extra=1), b'{"a":{"x":1,"x":2}}'):
            self.invalid(body)

    def test_parser_failure_and_bounds(self):
        for body in (b'\xff', b'{', b'NaN', b'Infinity', b'[' * 1500 + b']' * 1500,
                     b' ' * 4097, "{}", bytearray(b'{}'), 0, False):
            self.invalid(body)
        padded = self.body() + b' ' * (4096 - len(self.body()))
        self.call(padded)

    def test_unsupported_or_ambiguous_execution_contexts(self):
        for platform in ("Darwin", "Windows", "linux", "", 1, None):
            self.invalid(platform=platform)
        for machine in ("aarch64", "AMD64", "", 1, None, []):
            self.invalid(machine=machine)
        for gha in ("true", "TRUE", "1", "False", 1, True, None, []):
            self.invalid(gha=gha)

    def test_nonstrings_cannot_impersonate_supported_values(self):
        class EqualString:
            def __eq__(self, other): return True
        for field in ("platform", "machine", "gha"):
            self.invalid(**{field: EqualString()})

    def test_error_values_and_context_are_redacted(self):
        with self.assertRaises(ValueError) as caught:
            self.call(b'{"private-sentinel":"\xff"}')
        self.assertNotIn("private-sentinel", str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)


if __name__ == "__main__": unittest.main()
