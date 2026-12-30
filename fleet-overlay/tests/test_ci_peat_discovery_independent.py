"""Independent exact kubectl-list and optional/required gate controls."""
from copy import deepcopy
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
import local_tasks


def unrelated():
    return {'apiVersion': 'apiextensions.k8s.io/v1', 'kind': 'CustomResourceDefinition',
            'metadata': {'name': 'widgets.example.test', 'uid': 'synthetic-other-crd', 'generation': 1},
            'spec': {'group': 'example.test', 'names': {'kind': 'Widget', 'plural': 'widgets'}, 'scope': 'Cluster'}}


def inventory(items):
    return {'apiVersion': 'v1', 'kind': 'List', 'metadata': {}, 'items': items}


class IndependentPeatDiscovery(unittest.TestCase):
    def test_only_exact_generic_envelope_and_complete_array_are_accepted(self):
        good = inventory([unrelated()])
        before = deepcopy(good)
        self.assertEqual(subject.crd_inventory(good), good['items'])
        self.assertEqual(good, before)
        for field, value in [('kind', 'CustomResourceDefinitionList'), ('kind', 'SecretList'), ('apiVersion', 'apiextensions.k8s.io/v1'),
                             ('items', None), ('items', False), ('items', {}), ('metadata', None), ('metadata', [])]:
            bad = deepcopy(good)
            bad[field] = value
            with self.subTest(field=field, value=value):
                self.assertRaises(subject.ownership.OwnershipError, subject.crd_inventory, bad)
        for field in ('items', 'metadata', 'apiVersion', 'kind'):
            bad = deepcopy(good)
            del bad[field]
            self.assertRaises(subject.ownership.OwnershipError, subject.crd_inventory, bad)

    def test_unrelated_crds_are_validated_instead_of_silently_ignored(self):
        for field, value in [('apiVersion', 'v1'), ('kind', 'Secret'), ('metadata', None), ('spec', None)]:
            bad = unrelated()
            bad[field] = value
            with self.subTest(field=field):
                self.assertRaises(subject.ownership.OwnershipError, subject.crd_inventory, inventory([bad]))
        for field, value in [('uid', ''), ('generation', True), ('generation', 0), ('generation', '1'),
                             ('name', 'different.example.test'), ('namespace', 'foreign')]:
            bad = unrelated()
            bad['metadata'][field] = value
            with self.subTest(field=field, value=value):
                self.assertRaises(subject.ownership.OwnershipError, subject.crd_inventory, inventory([bad]))

    def test_duplicate_names_or_uids_and_incomplete_pagination_fail(self):
        first = unrelated()
        second = unrelated()
        second['metadata']['uid'] = 'another-uid'
        self.assertRaises(subject.ownership.OwnershipError, subject.crd_inventory, inventory([first, second]))
        second['metadata']['name'] = 'others.example.test'
        second['spec']['names']['plural'] = 'others'
        second['metadata']['uid'] = first['metadata']['uid']
        self.assertRaises(subject.ownership.OwnershipError, subject.crd_inventory, inventory([first, second]))
        for key, values in [('continue', (False, 0, None, [], {}, 'page2')),
                            ('remainingItemCount', (False, True, 0.0, -1, 1, '0', None)),
                            ('resourceVersion', (False, 1, None, []))]:
            for value in values:
                bad = inventory([])
                bad['metadata'][key] = value
                with self.subTest(key=key, value=value):
                    self.assertRaises(subject.ownership.OwnershipError, subject.crd_inventory, bad)

    def test_partial_stdout_from_failed_real_command_never_becomes_absence(self):
        partial = json.dumps(inventory([unrelated()]))
        result = subprocess.CompletedProcess(['kubectl'], 1, partial, 'synthetic-sensitive-error')
        with patch.object(subject, 'guard'), patch.object(subject.subprocess, 'run', return_value=result) as run, \
                patch.object(subject, 'create_absent') as create, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertRaises(subject.ownership.OwnershipError, subject.peat)
        self.assertEqual(run.call_count, 1)
        self.assertIn('customresourcedefinitions', run.call_args.args[0])
        create.assert_not_called()
        self.assertEqual(output.getvalue(), '')

    def test_confirmed_absence_writes_nothing_and_is_explicitly_unqualified(self):
        body = json.dumps(inventory([unrelated()]))
        with patch.object(subject, 'guard') as guard, patch.object(subject, 'kubectl', return_value=body) as read, \
                patch.object(subject, 'create_absent') as create, patch('sys.stdout', new_callable=io.StringIO) as output:
            subject.peat()
        create.assert_not_called()
        self.assertEqual(read.call_count, 1)
        self.assertEqual(guard.call_count, 2)
        self.assertIn('Peat: UNQUALIFIED', output.getvalue())
        self.assertIn('no mesh resources were created', output.getvalue())

    def test_absence_final_guard_error_is_fatal_and_never_prints_acceptance(self):
        with patch.object(subject, 'guard', side_effect=[None, subject.ownership.OwnershipError('context changed')]), \
                patch.object(subject, 'kubectl', return_value=json.dumps(inventory([]))), \
                patch.object(subject, 'create_absent') as create, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertRaises(subject.ownership.OwnershipError, subject.peat)
        create.assert_not_called()
        self.assertEqual(output.getvalue(), '')

    def test_local_full_deploy_still_requires_named_peat_crd_before_any_deploy(self):
        with patch.object(local_tasks, 'checked_build', return_value=Path('/synthetic/archive')), \
                patch.object(local_tasks, 'secret_identity', return_value='synthetic-binding'), \
                patch.object(local_tasks, 'kube', side_effect=subject.ownership.OwnershipError('absent required CRD')) as read, \
                patch.object(local_tasks.demo, 'execute') as deploy:
            self.assertRaises(subject.ownership.OwnershipError, local_tasks.deploy)
        self.assertEqual(read.call_args.args, ('get', 'customresourcedefinition', 'peatnodes.peat.dev', '-o', 'json'))
        deploy.assert_not_called()


if __name__ == '__main__':
    unittest.main()
