"""Independent source-bound Event tests; entirely synthetic and offline."""
from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
import importlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
REPO = Path(os.environ.get('PACKAGE_EVENTS_REPO', Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(REPO / 'fleet-overlay/scripts'))
events = importlib.import_module('ci_package_events')
ownership = importlib.import_module('ci_cluster')
SENTINEL = 'synthetic-sensitive-message-never-print-6fc7'

class EventControls(unittest.TestCase):

    def setUp(self):
        self.recorded = {'apiVersion': 'uds.dev/v1alpha1', 'kind': 'Package', 'metadata': {'name': 'szl-a11oy', 'namespace': 'szl-a11oy', 'uid': 'e5d9a18f-7b3e-4f1a-858a-111111111111', 'generation': 1}, 'spec': {'sso': [{'clientId': 'uds-szl-a11oy', 'enableAuthserviceSelector': {'app': 'szl-a11oy'}}]}}
        self.event = {'apiVersion': 'v1', 'kind': 'Event', 'metadata': {'name': 'szl-a11oy.fixture', 'namespace': 'szl-a11oy', 'uid': 'e5d9a18f-7b3e-4f1a-858a-222222222222', 'resourceVersion': '3', 'creationTimestamp': '2026-12-30T05:30:00Z'}, 'involvedObject': {k: self.recorded[k] for k in ('apiVersion', 'kind')}, 'type': 'Warning', 'reason': 'ReconciliationFailed', 'reportingComponent': 'uds.dev/operator', 'message': SENTINEL}
        self.event['involvedObject'].update({k: self.recorded['metadata'][k] for k in ('name', 'namespace', 'uid')})

    def raw(self, items=None):
        return json.dumps({'apiVersion': 'v1', 'kind': 'EventList', 'metadata': {}, 'items': [self.event] if items is None else items})

    def classify(self, raw):
        out, err = (io.StringIO(), io.StringIO())
        with redirect_stdout(out), redirect_stderr(err):
            value = events.classify_events(raw, self.recorded)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(err.getvalue(), '')
        self.assertEqual(value, sorted(set(value)))
        self.assertNotIn(SENTINEL, repr(value))
        return value

    def messages(self, messages):
        items = []
        for msg in messages:
            e = deepcopy(self.event)
            e['message'] = msg
            items.append(e)
        return self.classify(self.raw(items))

    def rejects(self, raw):
        out, err = (io.StringIO(), io.StringIO())
        with redirect_stdout(out), redirect_stderr(err), self.assertRaises(ownership.OwnershipError) as caught:
            events.classify_events(raw, self.recorded)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(err.getvalue(), '')
        self.assertNotIn(SENTINEL, str(caught.exception))
        self.assertLessEqual(len(str(caught.exception)), 200)

    def test_source_categories_redact_suffixes_and_deduplicate(self):
        cases = {'IDENTITY_UNAVAILABLE': 'Identity & Authorization is not deployed, but the package has SSO configuration', 'KEYCLOAK_CLIENT_SYNC': "Failed to process Keycloak request for client 'uds-szl-a11oy', package szl-a11oy/szl-a11oy. Error: " + SENTINEL, 'WAYPOINT_CREATE': 'Failed to create waypoint gateway: ' + SENTINEL, 'WAYPOINT_TIMEOUT': 'Timeout waiting for waypoint pod uds-szl-a11oy-waypoint in szl-a11oy after 60001ms', 'AUTHSERVICE_POLICY': 'Failed to update auth policy for uds-szl-a11oy in szl-a11oy: ' + SENTINEL, 'AUTHSERVICE_CONFIG_WRITE': 'Failed to write authservice secret for config', 'SERVICE_MONITOR': 'Failed to process ServiceMonitors for szl-a11oy, cause: ' + SENTINEL}
        for category, message in cases.items():
            with self.subTest(category=category):
                self.assertEqual(self.messages([message]), [category])
        self.assertEqual(self.messages(list(cases.values()) * 2), sorted(cases))

    def test_unknown_empty_and_wrong_message_identity(self):
        self.assertEqual(self.messages([]), [])
        self.assertEqual(self.messages([SENTINEL]), ['UNKNOWN_REDACTED'])
        self.assertEqual(self.classify(self.raw().encode()), ['UNKNOWN_REDACTED'])
        wrong = ["Failed to process Keycloak request for client 'wrong', package szl-a11oy/szl-a11oy. Error: " + SENTINEL, 'Failed to update auth policy for uds-szl-a11oy in wrong: ' + SENTINEL, 'Timeout waiting for waypoint pod wrong in szl-a11oy after 60000ms', 'Timeout waiting for waypoint pod uds-szl-a11oy-waypoint in szl-a11oy after 60000ms ' + SENTINEL, 'Failed to write authservice secret for config ' + SENTINEL]
        for msg in wrong:
            self.assertEqual(self.messages([msg]), ['UNKNOWN_REDACTED'])

    def test_source_backoff_notices_have_their_own_category(self):
        for delay in (3, 9, 27, 81):
            self.assertEqual(self.messages([f'Waiting {delay} seconds before retrying package']), ['RETRY_BACKOFF'])
        for delay in (0, 1, 2, 4, 243):
            self.assertEqual(self.messages([f'Waiting {delay} seconds before retrying package']), ['UNKNOWN_REDACTED'])
        self.assertEqual(self.messages(['Waiting 3 seconds before retrying package ' + SENTINEL]), ['UNKNOWN_REDACTED'])

    def test_foreign_producer_and_every_bound_object_field_rejected(self):
        fields = [('apiVersion',), ('kind',), ('metadata', 'namespace'), ('involvedObject', 'apiVersion'), ('involvedObject', 'kind'), ('involvedObject', 'name'), ('involvedObject', 'namespace'), ('involvedObject', 'uid'), ('reportingComponent',), ('reason',), ('type',)]
        for path in fields:
            for value in (SENTINEL, None, 1, True, [], {}):
                with self.subTest(path=path, type=type(value).__name__):
                    e = deepcopy(self.event)
                    where = e
                    for key in path[:-1]:
                        where = where[key]
                    where[path[-1]] = value
                    self.rejects(self.raw([e]))
            e = deepcopy(self.event)
            where = e
            for key in path[:-1]:
                where = where[key]
            where.pop(path[-1])
            if path[0] not in ('apiVersion', 'kind'):
                self.rejects(self.raw([e]))
        e = deepcopy(self.event)
        e['involvedObject']['uid'] = SENTINEL
        self.rejects(self.raw([self.event, e]))

    def test_malformed_envelope_message_and_input_types(self):
        for value in (None, [], '', 0, True, {}, {'kind': 'EventList', 'apiVersion': 'v1', 'items': {}}, {'kind': 'wrong', 'apiVersion': 'v1', 'items': []}, {'kind': 'EventList', 'apiVersion': 'wrong', 'items': []}):
            self.rejects(json.dumps(value))
        for value in (None, True, 1, [], {}):
            e = deepcopy(self.event)
            e['message'] = value
            self.rejects(self.raw([e]))
        for value in (None, [], 1, True):
            self.rejects(value)

    def test_duplicate_keys_nonfinite_unicode_and_deep_json(self):
        raw = self.raw()
        cases = [raw.replace('"items":', '"items": [], "items":', 1), raw.replace('"message":', '"message": "prior", "message":', 1), raw.replace('"uid":', '"uid": "prior", "uid":', 1), '{"apiVersion":"v1","kind":"EventList","items":[],"extra":NaN}', '{"apiVersion":"v1","kind":"EventList","items":[],"extra":Infinity}', b'\xff', '\ud800', SENTINEL + '{', '[' * 2000 + ']' * 2000]
        for index, value in enumerate(cases):
            with self.subTest(case=index):
                self.rejects(value)

    def test_exact_count_and_utf8_byte_boundaries(self):
        self.assertEqual(self.classify(self.raw([deepcopy(self.event) for _ in range(32)])), ['UNKNOWN_REDACTED'])
        self.rejects(self.raw([deepcopy(self.event) for _ in range(33)]))
        raw = self.raw([]).encode()
        exact = raw + b' ' * (65536 - len(raw))
        self.assertEqual(self.classify(exact), [])
        self.rejects(exact + b' ')
        self.assertEqual(self.messages(['x' * 4096]), ['UNKNOWN_REDACTED'])
        e = deepcopy(self.event)
        e['message'] = 'x' * 4097
        self.rejects(self.raw([e]))
        e['message'] = 'é' * 2048

        def encoded():
            return json.dumps({'apiVersion': 'v1', 'kind': 'EventList', 'items': [e]}, ensure_ascii=False)
        self.assertEqual(self.classify(encoded()), ['UNKNOWN_REDACTED'])
        e['message'] += 'é'
        self.rejects(encoded())

    def test_remaining_item_count_exact_integer_zero_only(self):
        for value in (False, True, 0.0, 1.0, -1, 1, None, '0', [], {}):
            with self.subTest(value_type=type(value).__name__, value_index=(False, True, 0.0, 1.0, -1, 1, None, '0', [], {}).index(value)):
                payload = json.loads(self.raw([]))
                payload['metadata']['remainingItemCount'] = value
                self.rejects(json.dumps(payload))
        payload = json.loads(self.raw([]))
        payload['metadata']['remainingItemCount'] = 0
        self.assertEqual(self.classify(json.dumps(payload)), [])

    def test_waypoint_name_keeps_existing_suffix_and_literal_client_identity(self):
        self.recorded['spec']['sso'][0]['clientId'] = 'fixture-waypoint'
        self.assertEqual(self.messages(['Timeout waiting for waypoint pod fixture-waypoint in szl-a11oy after 60000ms']), ['WAYPOINT_TIMEOUT'])
        self.assertEqual(self.messages(['Timeout waiting for waypoint pod fixture-waypoint-waypoint in szl-a11oy after 60000ms']), ['UNKNOWN_REDACTED'])
        self.recorded['spec']['sso'][0]['clientId'] = 'fixture.name'
        self.assertEqual(self.messages(['Timeout waiting for waypoint pod fixture.name-waypoint in szl-a11oy after 60000ms']), ['WAYPOINT_TIMEOUT'])
        self.assertEqual(self.messages(['Timeout waiting for waypoint pod fixtureXname-waypoint in szl-a11oy after 60000ms']), ['UNKNOWN_REDACTED'])

    def test_typed_event_list_allows_omitted_item_typemeta_only(self):
        for omitted in (('apiVersion',), ('kind',), ('apiVersion', 'kind')):
            e = deepcopy(self.event)
            for key in omitted:
                e.pop(key)
            self.assertEqual(self.classify(self.raw([e])), ['UNKNOWN_REDACTED'])
        for key in ('apiVersion', 'kind'):
            for value in ('', None, False, 0, [], {}, SENTINEL):
                e = deepcopy(self.event)
                e[key] = value
                self.rejects(self.raw([e]))
            payload = json.loads(self.raw())
            payload.pop(key)
            self.rejects(json.dumps(payload))
            e = deepcopy(self.event)
            e['involvedObject'].pop(key)
            self.rejects(self.raw([e]))

    def test_keycloak_http_codes_only_after_exact_outer_prefix(self):
        prefix = "Failed to process Keycloak request for client 'uds-szl-a11oy', package szl-a11oy/szl-a11oy. Error: "
        for code in (400, 401, 403, 404, 409, 429, 500, 502, 503, 504):
            with self.subTest(code=code):
                self.assertEqual(self.messages([prefix + str(code) + ', ' + SENTINEL + ', 401, nested-body']), ['KEYCLOAK_HTTP_' + str(code)])
        for suffix in ('x401, ', '401', '401,', '401x, ', '4010, ', ' 401, ', '+401, ', '0401, ', '418, ', 'error body 401, ', '４０１, ', 'NaN, '):
            self.assertEqual(self.messages([prefix + suffix + SENTINEL]), ['KEYCLOAK_CLIENT_SYNC'])
        wrong = prefix.replace("'uds-szl-a11oy'", "'other-client'")
        self.assertEqual(self.messages([wrong + '401, ' + SENTINEL]), ['UNKNOWN_REDACTED'])
        self.assertEqual(self.messages([prefix + SENTINEL + ' 500, body']), ['KEYCLOAK_CLIENT_SYNC'])
if __name__ == '__main__':
    unittest.main(verbosity=2)
