"""Independent null-list and fixed-phase controls; no API or credential access."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ci_namespaces as subject

SENTINEL = 'synthetic-sensitive-value-must-never-be-emitted'


class Connection:
    payload = b''
    calls = []

    def __init__(self, *_args):
        self.status = 200

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))

    def getresponse(self):
        return self

    def getheader(self, *_args):
        return 'application/json'

    def read(self, limit):
        return self.payload[:limit]

    def close(self):
        # The synthetic transport owns no socket or external resource.
        return None


def query(value):
    Connection.payload = json.dumps(value).encode()
    Connection.calls = []
    with patch.object(subject, 'UnixConnection', Connection):
        return subject.metadata_request(Path('proxy.sock'), 'szl-a11oy', '@helm')


def document(items):
    return {'apiVersion': 'meta.k8s.io/v1', 'kind': 'PartialObjectMetadataList',
            'metadata': {'resourceVersion': 'synthetic-123'}, 'items': items}


class IndependentNamespaceCompatibility(unittest.TestCase):
    def test_null_and_empty_only_have_identical_absence_receipt_and_negotiation(self):
        for value in (None, []):
            with self.subTest(items=value):
                self.assertEqual(query(document(value)), {'helm_state_absent': True})
                self.assertEqual(Connection.calls, [(('GET', '/api/v1/namespaces/szl-a11oy/secrets?labelSelector=owner%3Dhelm&limit=1'),
                    {'headers': {'Accept': 'application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1'}})])

    def test_missing_nonempty_and_other_item_types_fail(self):
        values = [document(value) for value in (False, True, 0, 1, '', 'null', {}, [None], [{}])]
        missing = document(None)
        del missing['items']
        values.append(missing)
        for value in values:
            with self.subTest(value=value):
                self.assertRaises(subject.ownership.OwnershipError, query, value)

    def test_null_does_not_hide_wrong_representation_or_incomplete_page(self):
        for items in (None, []):
            for value in (False, 0, [], {}, None, 'opaque-next-page'):
                bad = document(items)
                bad['metadata']['continue'] = value
                with self.subTest(items=items, continuation=value):
                    self.assertRaises(subject.ownership.OwnershipError, query, bad)
            for value in (False, True, '0', None, -1, 1, [], {}):
                bad = document(items)
                bad['metadata']['remainingItemCount'] = value
                with self.subTest(items=items, remaining=value):
                    self.assertRaises(subject.ownership.OwnershipError, query, bad)
            for key, value in (('apiVersion', 'v1'), ('kind', 'SecretList'), ('data', {'sensitive': SENTINEL})):
                bad = document(items)
                bad[key] = value
                with self.subTest(items=items, field=key):
                    self.assertRaises(subject.ownership.OwnershipError, query, bad)

    def test_phase_preserves_exception_identity_type_and_nested_fixed_label(self):
        for label in subject.PHASES:
            for error in (subject.ownership.OwnershipError(SENTINEL), OSError(SENTINEL),
                          subprocess.TimeoutExpired(SENTINEL, 1, output=SENTINEL, stderr=SENTINEL)):
                def fail():
                    with subject.phase('install-metadata-session'):
                        with subject.phase(label):
                            raise error
                caught = None
                try:
                    fail()
                except subject.NAMESPACE_ERRORS as actual:
                    caught = actual
                self.assertIs(caught, error)
                self.assertEqual(caught._namespace_phase, label)

    def test_main_emits_only_fixed_phase_and_never_exception_or_command_content(self):
        for label in [*subject.PHASES, SENTINEL, None, [], {}]:
            error = subprocess.TimeoutExpired(SENTINEL, 1, output=SENTINEL, stderr=SENTINEL)
            error._namespace_phase = label
            out, err = io.StringIO(), io.StringIO()
            with patch.object(sys, 'argv', ['ci_namespaces.py', 'install']), patch.object(subject, 'install', side_effect=error), redirect_stdout(out), redirect_stderr(err):
                result = subject.main()
            suffix = f' at phase={label}' if type(label) is str and label in subject.PHASES else ''
            self.assertEqual(result, 1)
            self.assertEqual(out.getvalue(), '')
            self.assertEqual(err.getvalue(), f'Namespace prerequisite refused or failed{suffix}; no readiness success claimed\n')
            self.assertNotIn(SENTINEL, out.getvalue() + err.getvalue())

    def test_metadata_guard_failures_remain_fatal_inside_phase(self):
        for failures in ([subject.ownership.OwnershipError(SENTINEL)], [None, subject.ownership.OwnershipError(SENTINEL)]):
            def invoke():
                with subject.phase('install-helm-absence'):
                    subject.secret_metadata(time.monotonic() + 5, Path('/tmp/proxy.sock'), 'szl-a11oy', '@helm')
            with patch.object(subject, 'guard', side_effect=failures), patch.object(subject, 'command', return_value='{"helm_state_absent":true}') as command:
                self.assertRaises(subject.ownership.OwnershipError, invoke)
            self.assertEqual(command.call_count, 0 if len(failures) == 1 else 1)

    def test_expired_deadline_does_not_execute_command(self):
        def invoke():
            with subject.phase('install-build'):
                subject.command(time.monotonic() - 1, SENTINEL)
        with patch.object(subject.ownership, 'bounded_process') as run:
            self.assertRaises(subject.ownership.OwnershipError, invoke)
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
