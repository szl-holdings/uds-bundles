"""Bounded Active checks reuse the original namespace receipt and transport guards."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ci_namespaces as subject
import test_ci_namespaces as lifecycle

REAL_KUBECTL = subject.kubectl
SENTINEL = 'synthetic-private-status-must-not-be-output'


class NamespaceActiveTests(unittest.TestCase):
    @contextlib.contextmanager
    def installed(self):
        fixture = lifecycle.NamespaceLifecycleTests(methodName='runTest')
        fixture.setUp()
        try:
            with patch('sys.stdout', new_callable=io.StringIO):
                subject.install()
            for value in fixture.objects.values():
                value['status'] = {'phase': 'Active'}
            fixture.calls.clear()
            yield fixture
        finally:
            fixture.doCleanups()

    def cli(self):
        with patch.object(sys, 'argv', ['ci_namespaces.py', 'active']), \
                patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            result = subject.main()
        return result, out.getvalue(), err.getvalue()

    def test_all_six_active_checks_are_read_only_and_keep_receipt_bytes(self):
        with self.installed() as fixture:
            receipt = fixture.directory / 'installed.json'
            before = receipt.read_bytes()
            result, out, err = self.cli()
            self.assertEqual(result, 0)
            self.assertEqual(err, '')
            self.assertIn('All six owned Fleet namespaces are Active', out)
            self.assertEqual(receipt.read_bytes(), before)
            reads = [call[2] for call in fixture.calls if call[:2] == ('get', 'namespace')]
            self.assertEqual(reads, list(subject.NAMES))
            self.assertFalse(any('create' in call or 'deploy' in call for call in fixture.calls))
            self.assertEqual(fixture.calls[-1], ('guard',))

    def test_ordinary_verify_retains_prior_scope_without_active_requirement(self):
        with self.installed() as fixture:
            for value in fixture.objects.values():
                del value['status']
            with patch('sys.stdout', new_callable=io.StringIO) as output:
                subject.verify()
            self.assertIn('Owned namespace prerequisite identities remain bound', output.getvalue())

    def test_each_recorded_namespace_must_be_active(self):
        for name in subject.NAMES:
            with self.subTest(name=name), self.installed() as fixture:
                fixture.objects[name]['status'] = {'phase': 'Terminating'}
                result, out, err = self.cli()
                self.assertEqual(result, 1)
                self.assertEqual(out, '')
                self.assertIn('phase=verify-namespaces;', err)

    def test_missing_malformed_or_unexpected_status_fails_without_echo(self):
        variants = (None, {}, [], {'phase': None}, {'phase': True}, {'phase': 'Pending'}, {'phase': SENTINEL})
        for status in variants:
            with self.subTest(status=status), self.installed() as fixture:
                fixture.objects[subject.NAMES[-1]]['status'] = status
                result, out, err = self.cli()
                self.assertEqual(result, 1)
                self.assertEqual(out, '')
                self.assertNotIn(SENTINEL, err)

    def test_active_status_cannot_hide_replaced_or_changed_identity(self):
        for changed in ('uid', 'spec', 'deletion', 'labels', 'receipt'):
            with self.subTest(changed=changed), self.installed() as fixture:
                current = fixture.objects[subject.NAMES[0]]
                if changed == 'uid':
                    current['metadata']['uid'] = 'replacement-uid'
                elif changed == 'spec':
                    current['spec'] = {'finalizers': []}
                elif changed == 'deletion':
                    current['metadata']['deletionTimestamp'] = 'synthetic-deletion'
                elif changed == 'labels':
                    current['metadata']['labels']['istio.io/dataplane-mode'] = 'sidecar'
                else:
                    receipt = fixture.directory / 'installed.json'
                    data = json.loads(receipt.read_text())
                    data['namespaces'][0]['uid'] = 'stale-receipt'
                    receipt.write_text(json.dumps(data))
                result, out, err = self.cli()
                self.assertEqual(result, 1)
                self.assertEqual(out, '')
                self.assertIn('phase=verify-namespaces;', err)

    def test_active_mode_retains_artifact_marker_and_registry_receipt_checks(self):
        for changed in ('artifact', 'marker', 'metadata-replaced'):
            with self.subTest(changed=changed), self.installed() as fixture:
                if changed == 'artifact':
                    (fixture.directory / 'package' / 'markers.yaml').write_text('changed')
                else:
                    fixture.failure = changed
                result, out, _err = self.cli()
                self.assertEqual(result, 1)
                self.assertEqual(out, '')

    def test_actual_transport_timeout_fails_and_runs_post_guard(self):
        with self.installed() as fixture:
            def timeout(_deadline, *args, **_kwargs):
                self.assertEqual(args[0], 'kubectl')
                self.assertTrue(args[1].startswith('--request-timeout='))
                self.assertLessEqual(float(args[1].split('=')[1][:-1]), 15)
                raise subprocess.TimeoutExpired(SENTINEL, 15, output=SENTINEL, stderr=SENTINEL)
            with patch.object(subject, 'kubectl', REAL_KUBECTL), patch.object(subject, 'command', side_effect=timeout):
                result, out, err = self.cli()
            self.assertEqual(result, 1)
            self.assertEqual(fixture.calls, [('guard',), ('guard',)])
            self.assertEqual(out, '')
            self.assertNotIn(SENTINEL, err)

    def test_actual_transport_context_change_after_read_cannot_pass(self):
        with self.installed() as fixture:
            value = json.dumps(fixture.objects[subject.NAMES[0]])
            with patch.object(subject, 'kubectl', REAL_KUBECTL), patch.object(subject, 'command', return_value=value) as command, \
                    patch.object(subject, 'guard', side_effect=[None, subject.ownership.OwnershipError(SENTINEL)]) as guard:
                result, out, err = self.cli()
            self.assertEqual(result, 1)
            self.assertEqual(command.call_count, 1)
            self.assertEqual(guard.call_count, 2)
            self.assertEqual(out, '')
            self.assertNotIn(SENTINEL, err)

    def test_late_active_response_and_final_guard_failure_cannot_pass(self):
        for changed in ('deadline', 'final-guard'):
            with self.subTest(changed=changed), self.installed() as fixture:
                if changed == 'deadline':
                    clock = [100.0]
                    def late(_deadline, *_args, **_kwargs):
                        clock[0] = 191.0
                        return json.dumps(fixture.objects[subject.NAMES[0]])
                    with patch.object(subject.time, 'monotonic', side_effect=lambda: clock[0]), \
                            patch.object(subject, 'kubectl', REAL_KUBECTL), patch.object(subject, 'command', side_effect=late):
                        result, out, err = self.cli()
                else:
                    with patch.object(subject, 'guard', side_effect=subject.ownership.OwnershipError(SENTINEL)):
                        result, out, err = self.cli()
                self.assertEqual(result, 1)
                self.assertEqual(out, '')
                self.assertNotIn(SENTINEL, err)
                expected = 'verify-namespaces' if changed == 'deadline' else 'verify-final-guard'
                self.assertIn(f'phase={expected};', err)

    def test_actual_workflow_shell_propagates_helper_failure_and_has_step_ceiling(self):
        workflow = yaml.safe_load((ROOT.parent / '.github/workflows/fleet-overlay-smoke.yml').read_text())
        step = next(item for item in workflow['jobs']['public-smoke']['steps'] if item['name'] == 'Validate Package CR namespaces exist')
        self.assertEqual(step['timeout-minutes'], 2)
        self.assertFalse(step.get('continue-on-error', False))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / 'python3'
            executable.write_text(f'#!{sys.executable}\nimport os,sys\nassert sys.argv[1:]==["scripts/ci_namespaces.py","active"]\nraise SystemExit(int(os.environ["SYNTHETIC_EXIT"]))\n')
            executable.chmod(0o700)
            for code in (0, 1, 124):
                result = subprocess.run(['bash', '--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', step['run']],
                    cwd=ROOT, env={**os.environ, 'PATH': str(root) + os.pathsep + os.environ['PATH'], 'SYNTHETIC_EXIT': str(code)},
                    capture_output=True, timeout=5)
                self.assertEqual(result.returncode, code)


if __name__ == '__main__':
    unittest.main()
