"""Source-derived kubectl envelope; strict optional Peat classification only."""
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ci_packages as subject

FIXTURE = ROOT / 'tests/fixtures/kubectl-crd-list-v1.35.4.json'
SENTINEL = 'synthetic-sensitive-discovery-body'


def inventory():
    # Models printGeneric output, not a captured live API response.
    return json.loads(FIXTURE.read_text())


class PeatDiscoveryTests(unittest.TestCase):
    def test_actual_synthetic_client_outputs_preserve_optional_no_write_classification(self):
        record = json.loads((ROOT / 'tests/fixtures/kubectl-crd-list-synthetic-client-v1.36.1.json').read_text())
        self.assertEqual(record['client_version'], 'v1.36.1')
        self.assertEqual(len(record['cases']), 4)
        for case in record['cases']:
            with self.subTest(case=case['case']), patch.object(subject, 'guard'), \
                    patch.object(subject, 'kubectl', return_value=json.dumps(case['synthetic_output'])) as api, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                subject.peat()
                self.assertEqual(api.call_count, 1)
                self.assertIn('UNQUALIFIED', output.getvalue())
                self.assertIn('no mesh resources were created', output.getvalue())

    def test_exact_generic_list_accepts_zero_one_and_many_crds(self):
        for count in (0, 1, 2):
            value = inventory(); value['items'] = value['items'][:count]
            with self.subTest(count=count):
                self.assertIs(subject.crd_inventory(value), value['items'])

    def test_valid_unrelated_crds_classify_absence_without_creating_resources(self):
        value = inventory()
        with patch.object(subject, 'guard') as guard, \
                patch.object(subject, 'kubectl', return_value=json.dumps(value)) as api, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            subject.peat()
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.args[1:], ('get', 'customresourcedefinitions', '-o', 'json'))
        self.assertEqual(guard.call_count, 2)
        self.assertEqual(output.getvalue(), 'Peat: UNQUALIFIED — optional PeatNode CRD is absent; no mesh resources were created\n')

    def test_wrong_list_envelopes_never_classify_absence(self):
        variants = []
        for key, value in [('apiVersion', 'apiextensions.k8s.io/v1'), ('kind', 'CustomResourceDefinitionList'),
                           ('kind', 'SecretList'), ('metadata', None), ('metadata', []), ('items', None),
                           ('items', {}), ('items', False), ('data', SENTINEL)]:
            body = inventory(); body[key] = value; variants.append(body)
        for key in ('apiVersion', 'kind', 'metadata', 'items'):
            body = inventory(); del body[key]; variants.append(body)
        for body in variants:
            with self.subTest(keys=sorted(body)), patch.object(subject, 'guard'), \
                    patch.object(subject, 'kubectl', return_value=json.dumps(body)) as api, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                with self.assertRaises(subject.ownership.OwnershipError): subject.peat()
                self.assertEqual(api.call_count, 1); self.assertEqual(output.getvalue(), '')

    def test_explicit_incomplete_or_malformed_pagination_is_rejected(self):
        for key, values in [('continue', ('next', False, 0, None, [], {})),
                            ('remainingItemCount', (1, -1, False, 0.0, '0', None, [], {})),
                            ('resourceVersion', (None, False, 0, [], {}))]:
            for value in values:
                body = inventory(); body['metadata'][key] = value
                with self.subTest(key=key, value=value):
                    with self.assertRaises(subject.ownership.OwnershipError): subject.crd_inventory(body)
        body = inventory(); body['metadata'].update({'continue': '', 'remainingItemCount': 0})
        self.assertEqual(len(subject.crd_inventory(body)), 2)

    def test_every_unrelated_item_must_be_a_valid_crd_identity(self):
        changes = [lambda x: x.update(apiVersion='v1'), lambda x: x.update(kind='Secret'),
                   lambda x: x.update(metadata=None), lambda x: x.update(spec=[]),
                   lambda x: x['spec'].update(names=None), lambda x: x['spec'].update(group=''),
                   lambda x: x['spec']['names'].update(kind=''), lambda x: x['spec']['names'].update(plural=[]),
                   lambda x: x['spec'].update(scope='Unknown'), lambda x: x['metadata'].update(name='wrong'),
                   lambda x: x['metadata'].update(uid=''), lambda x: x['metadata'].update(uid=[]),
                   lambda x: x['metadata'].update(namespace='foreign'),
                   lambda x: x['metadata'].update(generation=True), lambda x: x['metadata'].update(generation=0),
                   lambda x: x['metadata'].update(generation=1.0)]
        for index, change in enumerate(changes):
            body = inventory(); change(body['items'][-1])
            with self.subTest(change=index):
                with self.assertRaises(subject.ownership.OwnershipError): subject.crd_inventory(body)
        for item in (None, False, 'not-a-crd', []):
            body = inventory(); body['items'].append(item)
            with self.subTest(item=item):
                with self.assertRaises(subject.ownership.OwnershipError): subject.crd_inventory(body)

    def test_duplicate_names_or_uids_fail_even_when_peat_is_absent(self):
        for same_name in (True, False):
            body = inventory()
            if same_name: body['items'].append(copy.deepcopy(body['items'][0]))
            else: body['items'][1]['metadata']['uid'] = body['items'][0]['metadata']['uid']
            with self.subTest(same_name=same_name):
                with self.assertRaises(subject.ownership.OwnershipError): subject.crd_inventory(body)

    def test_partial_stdout_with_nonzero_collection_exit_is_never_absence(self):
        empty = inventory(); empty['items'] = []
        for stdout in (json.dumps(empty), json.dumps(inventory()), 'not-json'):
            completed = subprocess.CompletedProcess(['kubectl'], 1, stdout, SENTINEL)
            with self.subTest(stdout_type='partial-json' if stdout.startswith('{') else 'invalid'), \
                    patch.object(subject, 'guard'), patch.object(subject.subprocess, 'run', return_value=completed) as run, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                with self.assertRaises(subject.ownership.OwnershipError) as caught: subject.peat()
                self.assertEqual(run.call_count, 1)
                self.assertEqual(output.getvalue(), '')
                self.assertNotIn(SENTINEL, str(caught.exception))

    def test_final_guard_and_post_command_deadline_prevent_absence_success(self):
        empty = inventory(); empty['items'] = []
        with patch.object(subject, 'guard', side_effect=[None, subject.ownership.OwnershipError('changed')]), \
                patch.object(subject, 'kubectl', return_value=json.dumps(empty)), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            with self.assertRaises(subject.ownership.OwnershipError): subject.peat()
            self.assertEqual(output.getvalue(), '')
        completed = subprocess.CompletedProcess(['kubectl'], 0, json.dumps(empty), '')
        with patch.object(subject, 'guard'), patch.object(subject.time, 'monotonic', side_effect=[0, 0, 0, 301]), \
                patch.object(subject.subprocess, 'run', return_value=completed) as run, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            with self.assertRaises(subject.ownership.OwnershipError): subject.peat()
            self.assertEqual(run.call_count, 1); self.assertEqual(output.getvalue(), '')


if __name__ == '__main__': unittest.main()
