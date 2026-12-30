"""Receipt-boundary controls added while reviewing the synthetic worker draft."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_package_events as events
from ci_cluster import OwnershipError


class ExpectedReceiptTests(unittest.TestCase):
    def setUp(self):
        self.recorded = {"apiVersion": "uds.dev/v1alpha1", "kind": "Package",
                         "metadata": {"name": "szl-a11oy", "namespace": "szl-a11oy",
                                      "uid": "owned-uid", "generation": 1},
                         "spec": {"sso": [{"clientId": "uds-szl-a11oy"}]}}
        self.empty = json.dumps({"apiVersion": "v1", "kind": "EventList", "items": []})

    def assert_invalid(self, recorded):
        with self.assertRaises(OwnershipError) as caught:
            events.classify_events(self.empty, recorded)
        self.assertEqual(str(caught.exception), "INVALID_EVENT_EVIDENCE")

    def test_missing_or_non_string_expected_identity_never_matches_null_fields(self):
        for key in ("name", "namespace", "uid"):
            for bad in (None, "", False, 1, {}, [], "untrusted/?selector=value"):
                with self.subTest(field=key, value_type=type(bad).__name__):
                    recorded = deepcopy(self.recorded)
                    recorded["metadata"][key] = bad
                    self.assert_invalid(recorded)
            recorded = deepcopy(self.recorded)
            del recorded["metadata"][key]
            self.assert_invalid(recorded)

    def test_expected_record_api_spec_and_generation_are_validated(self):
        for recorded in (None, [], {}, {**self.recorded, "apiVersion": "foreign/v1"},
                         {**self.recorded, "kind": "Other"}, {**self.recorded, "spec": []}):
            self.assert_invalid(recorded)
        for generation in (None, False, 0, -1, 1.0, "1"):
            recorded = deepcopy(self.recorded)
            recorded["metadata"]["generation"] = generation
            self.assert_invalid(recorded)
        self.assertEqual(events.classify_events(self.empty, self.recorded), [])

    def test_client_match_inputs_are_bounded_typed_and_unique(self):
        for sso in (None, {}, [None], [{}], [{"clientId": None}],
                    [{"clientId": "prefix' injected"}], [{"clientId": "x"}] * 2,
                    [{"clientId": str(index)} for index in range(33)]):
            recorded = deepcopy(self.recorded)
            recorded["spec"]["sso"] = sso
            self.assert_invalid(recorded)
        recorded = deepcopy(self.recorded)
        recorded["spec"] = {}
        self.assertEqual(events.classify_events(self.empty, recorded), [])


if __name__ == "__main__":
    unittest.main()
