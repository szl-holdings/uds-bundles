"""Reviewed Nemotron draft: exercise actual inputs and precise errors."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from local_context import derive_local_context


class LocalContextBoundaryTests(unittest.TestCase):
    def body(self):
        return json.dumps({"version": 1, "id": "a" * 32}).encode()

    def call(self, body, path="/tmp/state"):
        return derive_local_context(body, path, "Linux", "amd64", "")

    def test_multibyte_path_exact_boundary(self):
        path = "/" + chr(233) * 511 + "a"
        self.assertEqual(len(path.encode("utf-8")), 1024)
        self.assertEqual(self.call(self.body(), path)["state_dir"], path)
        with self.assertRaises(ValueError):
            self.call(self.body(), path + "b")

    def test_duplicate_key_after_json_escape_decoding(self):
        body = b'{"version":1,"\\u0076ersion":1,"id":"' + b"a" * 32 + b'"}'
        self.assertIn(b"\\u0076", body)
        with self.assertRaises(ValueError):
            self.call(body)

    def test_body_exact_boundary(self):
        body = self.body()
        padded = body + b" " * (4096 - len(body))
        self.assertEqual(len(padded), 4096)
        self.assertEqual(self.call(padded)["cluster"], "demo-" + "a" * 32)
        with self.assertRaises(ValueError):
            self.call(padded + b" ")


if __name__ == "__main__":
    unittest.main()
