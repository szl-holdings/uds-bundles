"""Pinned empty-list wire semantics and fixed, non-sensitive failure phases."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ci_namespaces as ns
import test_ci_namespaces as lifecycle

SENTINEL = 'synthetic-private-provider-body-do-not-output'
FIXTURE = ROOT / 'tests/fixtures/namespace-empty-metadata-list-v1.35.4.json'


class NamespaceCompatibilityTests(unittest.TestCase):
    def request(self, body):
        with patch.object(ns, 'UnixConnection') as factory:
            response = factory.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = 'application/json'
            response.read.return_value = json.dumps(body).encode()
            try:
                return ns.metadata_request(Path('/synthetic/proxy.sock'), 'szl-a11oy', '@helm')
            finally:
                factory.return_value.close.assert_called_once()
                self.assertEqual(factory.return_value.request.call_count, 1)
                self.assertEqual(factory.return_value.request.call_args.kwargs['headers'], {
                    'Accept': 'application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1'})

    def test_source_derived_nil_slice_fixture_is_complete_empty_metadata_list(self):
        # This fixture models the pinned response.go/new nil Items slice, not a captured live response.
        body = json.loads(FIXTURE.read_text())
        self.assertIn('items', body)
        self.assertIsNone(body['items'])
        self.assertEqual(self.request(body), {'helm_state_absent': True})

    def test_explicit_null_and_empty_array_require_complete_pagination(self):
        for items in (None, []):
            for metadata in ({}, {'continue': ''}, {'remainingItemCount': 0},
                             {'continue': '', 'remainingItemCount': 0}):
                with self.subTest(items=items, metadata=metadata):
                    body = json.loads(FIXTURE.read_text())
                    body.update(items=items, metadata=metadata)
                    self.assertEqual(self.request(body), {'helm_state_absent': True})

    def test_missing_nonempty_or_wrong_items_type_is_never_absence(self):
        variants = []
        missing = json.loads(FIXTURE.read_text()); del missing['items']; variants.append(missing)
        for value in (False, True, 0, 0.0, '', 'null', {}, [None], [{}]):
            body = json.loads(FIXTURE.read_text()); body['items'] = value; variants.append(body)
        for body in variants:
            with self.subTest(items_present='items' in body, items=body.get('items')):
                with self.assertRaises(ns.ownership.OwnershipError): self.request(body)

    def test_null_items_do_not_relax_pagination_types_or_completeness(self):
        for items in (None, []):
            for key, values in [('continue', (None, False, 0, [], {}, 'next')),
                                ('remainingItemCount', (None, False, 0.0, -1, 1, '0', [], {}))]:
                for value in values:
                    body = json.loads(FIXTURE.read_text())
                    body['items'] = items; body['metadata'][key] = value
                    with self.subTest(items=items, key=key, value=value):
                        with self.assertRaises(ns.ownership.OwnershipError): self.request(body)

    def test_null_items_do_not_admit_wrong_representation_or_full_secret_data(self):
        for key, value in [('apiVersion', 'v1'), ('kind', 'SecretList'), ('kind', 'Status'),
                           ('metadata', None), ('metadata', []), ('data', {'x': SENTINEL})]:
            body = json.loads(FIXTURE.read_text()); body[key] = value
            with self.subTest(key=key), patch('sys.stdout', new_callable=io.StringIO) as output:
                with self.assertRaises(ns.ownership.OwnershipError): self.request(body)
                self.assertEqual(output.getvalue(), '')

    def test_phase_preserves_original_exception_and_innermost_fixed_label(self):
        for error in (OSError(SENTINEL), ValueError(SENTINEL), KeyError(SENTINEL),
                      ns.ownership.OwnershipError(SENTINEL), subprocess.TimeoutExpired(SENTINEL, 1)):
            with self.subTest(error_type=type(error).__name__):
                def fail_inside_phase():
                    with ns.phase('install-metadata-session'):
                        with ns.phase('install-helm-absence'):
                            raise error
                with self.assertRaises(type(error)) as caught:
                    fail_inside_phase()
                self.assertIs(caught.exception, error)
                self.assertEqual(error._namespace_phase, 'install-helm-absence')
        for label in (SENTINEL, None, [], {}):
            with self.subTest(label_type=type(label).__name__):
                with self.assertRaises(ns.ownership.OwnershipError):
                    with ns.phase(label): pass

    def test_main_emits_only_allowlisted_phase_and_never_exception_text(self):
        for label in (*sorted(ns.PHASES), SENTINEL, [], {}, None):
            error = OSError(SENTINEL); error._namespace_phase = label
            with self.subTest(label=label), patch.object(ns, 'install', side_effect=error), \
                    patch.object(sys, 'argv', ['ci_namespaces.py', 'install']), \
                    patch('sys.stderr', new_callable=io.StringIO) as err, \
                    patch('sys.stdout', new_callable=io.StringIO) as out:
                self.assertEqual(ns.main(), 1)
                suffix = f' at phase={label}' if type(label) is str and label in ns.PHASES else ''
                self.assertEqual(err.getvalue(), f'Namespace prerequisite refused or failed{suffix}; no readiness success claimed\n')
                self.assertEqual(out.getvalue(), '')
                self.assertNotIn(SENTINEL, err.getvalue())

    @contextlib.contextmanager
    def scenario(self):
        fixture = lifecycle.NamespaceLifecycleTests(methodName='runTest')
        fixture.setUp()
        try: yield fixture
        finally: fixture.doCleanups()

    def run_cli(self, action):
        with patch.object(sys, 'argv', ['ci_namespaces.py', action]), \
                patch('sys.stderr', new_callable=io.StringIO) as err, \
                patch('sys.stdout', new_callable=io.StringIO) as out:
            result = ns.main()
        return result, err.getvalue(), out.getvalue()

    def test_actual_install_reports_failure_stage_and_never_writes_success_receipt(self):
        cases = {'guard':'install-prepare', 'state':'install-state-absence',
                 'namespace-collision':'install-namespace-absence', 'partial-create':'install-namespace-create',
                 'credentials':'install-credential-absence', 'helm':'install-helm-absence',
                 'marker-collision':'install-marker-absence', 'source-drift':'install-predeploy',
                 'artifact-drift':'install-predeploy', 'deploy':'install-deploy',
                 'manager':'install-registry-readback', 'marker':'install-marker-readback'}
        for failure, expected in cases.items():
            with self.subTest(failure=failure), self.scenario() as fixture:
                fixture.failure = failure
                result, err, out = self.run_cli('install')
                self.assertEqual(result, 1)
                self.assertIn(f'phase={expected};', err)
                self.assertEqual(out, '')
                self.assertFalse((fixture.directory / 'installed.json').exists())
                if failure not in ('manager', 'marker'):
                    self.assertFalse(fixture.deployed)

    def test_actual_install_timeout_is_not_retried_and_redacts_provider_body(self):
        with self.scenario() as fixture:
            original = fixture.command
            def bounded_failure(deadline, *args, **kwargs):
                if 'deploy' in args:
                    fixture.calls.append(('timed-deploy',))
                    raise subprocess.TimeoutExpired(SENTINEL, 180, output=SENTINEL, stderr=SENTINEL)
                return original(deadline, *args, **kwargs)
            with patch.object(ns, 'command', side_effect=bounded_failure):
                result, err, out = self.run_cli('install')
            self.assertEqual(result, 1); self.assertIn('phase=install-deploy;', err)
            self.assertEqual(fixture.calls.count(('timed-deploy',)), 1)
            self.assertEqual(out, ''); self.assertNotIn(SENTINEL, err)
            self.assertFalse((fixture.directory / 'installed.json').exists())

    def test_actual_verify_reports_bound_artifact_and_identity_failures(self):
        for failed in ('artifact', 'namespaces', 'markers', 'state', 'helm', 'registry', 'final-guard'):
            with self.subTest(failed=failed), self.scenario() as fixture:
                with patch('sys.stdout', new_callable=io.StringIO): ns.install()
                if failed == 'artifact':
                    (fixture.directory/'package'/'markers.yaml').write_text('changed')
                elif failed == 'namespaces': fixture.failure = 'replacement'
                elif failed == 'markers': fixture.failure = 'marker'
                original = fixture.metadata
                def replaced(deadline, endpoint, namespace, name, optional=False):
                    value = original(deadline, endpoint, namespace, name, optional)
                    targets = {'state':ns.STATE, 'helm':ns.HELM_STATE, 'registry':'private-registry'}
                    if name == targets.get(failed): value['uid'] = 'foreign'
                    return value
                with patch.object(ns, 'secret_metadata', side_effect=replaced):
                    if failed == 'final-guard':
                        with patch.object(ns, 'guard', side_effect=ns.ownership.OwnershipError(SENTINEL)):
                            result, err, out = self.run_cli('verify')
                    else: result, err, out = self.run_cli('verify')
                self.assertEqual(result, 1); self.assertIn(f'phase=verify-{failed};', err)
                self.assertEqual(out, ''); self.assertNotIn(SENTINEL, err)

    def test_proxy_cleanup_failure_remains_fatal_with_fixed_session_phase(self):
        with self.scenario() as fixture:
            @contextlib.contextmanager
            def failed_cleanup(deadline, directory):
                try: yield directory/'metadata'/'proxy.sock'
                finally: raise ns.ownership.OwnershipError(SENTINEL)
            with patch.object(ns, 'metadata_proxy', failed_cleanup):
                result, err, out = self.run_cli('install')
            self.assertEqual(result, 1); self.assertIn('phase=install-metadata-session;', err)
            self.assertEqual(out, ''); self.assertNotIn(SENTINEL, err)
            self.assertFalse((fixture.directory/'installed.json').exists())


if __name__ == '__main__': unittest.main()
