"""Fixed-category admission diagnostics retain strict binding and redact values."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_packages as subject


class PackageDiagnostics(unittest.TestCase):
    def setUp(self):
        self.expected = {"apiVersion": "uds.dev/v1alpha1", "kind": "Package",
                         "metadata": {"name": "fixture", "namespace": "fixture"},
                         "spec": {"network": {"allow": []}}}
        self.current = deepcopy(self.expected)
        self.current["metadata"].update(uid="created-uid", generation=1)

    def test_fixed_categories_never_include_api_values(self):
        cases = (
            ("identity", lambda value: value.update(kind="withheld-api-value")),
            ("uid", lambda value: value["metadata"].update(uid={"withheld-api-key": "value"})),
            ("generation", lambda value: value["metadata"].update(generation="withheld-api-value")),
            ("deletion", lambda value: value["metadata"].update(deletionTimestamp="withheld-api-value")),
            ("spec", lambda value: value["spec"].update({"withheld-api-key": "withheld-api-value"})),
        )
        for label, mutate in cases:
            with self.subTest(label=label):
                current = deepcopy(self.current); mutate(current)
                with self.assertRaises(subject.ownership.OwnershipError) as raised:
                    subject.bind(self.expected, current)
                self.assertEqual(str(raised.exception),
                    "Created CI resource differs from the submitted identity/spec: " + label)
                self.assertNotIn("withheld-api", str(raised.exception))

    def test_combined_failures_are_fixed_and_boolean_generation_stays_invalid(self):
        current = deepcopy(self.current)
        current["metadata"].update(name="withheld", uid="", generation=True, deletionTimestamp="withheld")
        current["spec"]["unknown-withheld-field"] = "withheld"
        with self.assertRaises(subject.ownership.OwnershipError) as raised:
            subject.bind(self.expected, current)
        self.assertEqual(str(raised.exception),
            "Created CI resource differs from the submitted identity/spec: identity,uid,generation,deletion,spec")

    def test_acceptance_and_recorded_identity_semantics_are_unchanged(self):
        bound = subject.bind(self.expected, self.current)
        self.assertEqual(bound, self.current)
        subject.stable(bound, self.current)
        for field, value in (("uid", "replacement"), ("generation", 2)):
            current = deepcopy(self.current); current["metadata"][field] = value
            with self.assertRaises(subject.ownership.OwnershipError): subject.stable(bound, current)
        for malformed in (None, [], {"metadata": []}):
            with self.assertRaisesRegex(subject.ownership.OwnershipError, "Malformed admitted CI resource"):
                subject.bind(self.expected, malformed)


if __name__ == "__main__":
    unittest.main()
