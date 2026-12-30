"""Local ownership boundary and real command-process failure controls."""
from copy import deepcopy
import json
import hashlib
import signal
import time
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_cluster as cluster
import local_demo as demo


class LocalAllocationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'state'
        self.path.mkdir(mode=0o700)
        cluster.exclusive_json(self.path / 'context.json', {'version': 1, 'id': 'a' * 32})
        self.environment = patch.dict(os.environ, {'GITHUB_ACTIONS': ''}, clear=True)
        self.environment.start(); self.addCleanup(self.environment.stop)

    def test_exact_local_environment_required(self):
        demo.select_context(self.path)
        name, kubeconfig, receipt = cluster.config()
        self.assertEqual(name, 'demo-' + 'a' * 32)
        self.assertEqual(kubeconfig.parent, self.path)
        self.assertEqual(receipt.parent, self.path)
        os.environ['KUBECONFIG'] = '/tmp/unrelated'
        with self.assertRaises(cluster.OwnershipError): cluster.config()

    def test_ci_never_uses_local_allocation(self):
        os.environ.update(GITHUB_ACTIONS='true', SZL_LOCAL_STATE=str(self.path))
        with self.assertRaises(ValueError): cluster.config()

    def test_local_state_permissions_symlinks_and_hardlinks_fail(self):
        self.path.chmod(0o755)
        with self.assertRaises(cluster.OwnershipError): cluster.local_config(str(self.path))
        self.path.chmod(0o700)
        source = self.path / 'context.json'; source.chmod(0o644)
        with self.assertRaises(cluster.OwnershipError): cluster.local_config(str(self.path))
        source.chmod(0o600)
        link = self.path.parent / 'linked-state'; link.symlink_to(self.path, target_is_directory=True)
        with self.assertRaises(cluster.OwnershipError): cluster.local_config(str(link))
        extra = self.path / 'hardlink'; os.link(source, extra)
        with self.assertRaises(cluster.OwnershipError): cluster.local_config(str(self.path))

    def test_malformed_oversized_or_replaced_allocation_fails(self):
        source = self.path / 'context.json'
        for data in (b' ' * 4097, b'{}', b'\xff'):
            source.write_bytes(data)
            with self.assertRaises(ValueError): cluster.local_config(str(self.path))
        source.unlink(); source.symlink_to(self.path.parent / 'missing')
        with self.assertRaises(cluster.OwnershipError): cluster.local_config(str(self.path))

    def test_create_refuses_existing_state_before_cluster_effects(self):
        with patch.object(demo, 'preflight'), patch.object(cluster, 'create') as create:
            with self.assertRaises(FileExistsError): demo.create(self.path)
        create.assert_not_called()

    def test_partial_creation_retains_allocation_without_authorizing_delete(self):
        new = self.path.parent / 'fresh'
        with patch.object(demo, 'preflight'), patch.object(cluster, 'create', side_effect=cluster.OwnershipError('fixture')):
            with self.assertRaises(cluster.OwnershipError): demo.create(new)
        self.assertTrue((new / 'context.json').exists())
        with patch.object(cluster, 'delete') as delete:
            with self.assertRaises(cluster.OwnershipError): demo.delete(new)
        delete.assert_not_called()

    def test_delete_keeps_private_state_on_failed_cluster_cleanup(self):
        demo.select_context(self.path)
        _, kubeconfig, receipt = cluster.config()
        kubeconfig.write_text('synthetic-only'); receipt.write_text('{}')
        with patch.object(cluster, 'delete', side_effect=cluster.OwnershipError('remaining')):
            with self.assertRaises(cluster.OwnershipError): demo.delete(self.path)
        self.assertTrue(kubeconfig.exists()); self.assertTrue(receipt.exists())

    def test_successful_delete_removes_only_selected_private_state(self):
        demo.select_context(self.path)
        _, kubeconfig, receipt = cluster.config(); kubeconfig.write_text('synthetic-only'); receipt.write_text('{}')
        other = self.path.parent / 'unrelated'; other.write_text('keep')
        with patch.object(cluster, 'delete', side_effect=receipt.unlink): demo.delete(self.path)
        self.assertFalse(self.path.exists()); self.assertEqual(other.read_text(), 'keep')

    def test_state_replacement_is_not_removed_after_cluster_cleanup(self):
        demo.select_context(self.path)
        _, _, receipt = cluster.config(); receipt.write_text('{}')
        def replace():
            receipt.unlink()
            self.path.rename(self.path.parent / 'old-state')
            self.path.mkdir(mode=0o700)
            (self.path / 'unrelated').write_text('keep')
        with patch.object(cluster, 'delete', side_effect=replace):
            with self.assertRaises(cluster.OwnershipError): demo.delete(self.path)
        self.assertEqual((self.path / 'unrelated').read_text(), 'keep')



class LocalCommandTests(unittest.TestCase):
    def test_guard_failures_stop_effects_or_acceptance(self):
        with patch.object(cluster, 'guard', side_effect=cluster.OwnershipError('wrong')), patch.object(demo.subprocess, 'Popen') as start:
            with self.assertRaises(cluster.OwnershipError): demo.execute(['unused'], 1)
        start.assert_not_called()
        with patch.object(cluster, 'guard', side_effect=[{}, cluster.OwnershipError('changed')]):
            with self.assertRaises(cluster.OwnershipError): demo.execute([sys.executable, '-c', 'pass'], 1)

    def test_real_command_failure_is_not_swallowed(self):
        with patch.object(cluster, 'guard'):
            with self.assertRaises(cluster.OwnershipError): demo.execute([sys.executable, '-c', 'raise SystemExit(7)'], 1)
            self.assertEqual(demo.execute([sys.executable, '-c', 'raise SystemExit(7)'], 1, allow_failure=True), 7)

    def test_real_timeout_returns_failure_and_reaps_process(self):
        with patch.object(cluster, 'guard') as guard:
            self.assertEqual(demo.execute([sys.executable, '-c', 'import time; time.sleep(30)'], 0.1, allow_failure=True), 124)
        self.assertEqual(guard.call_count, 2)


    def test_timeout_stops_descendant_effects(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cluster, 'guard'):
            marker = Path(tmp) / 'must-not-exist'
            child = "import time; from pathlib import Path; time.sleep(0.7); Path(" + repr(str(marker)) + ").write_text('escaped')"
            parent = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); time.sleep(30)"
            self.assertEqual(demo.execute([sys.executable, '-c', parent], 0.25, allow_failure=True), 124)
            time.sleep(0.8)
            self.assertFalse(marker.exists())

    def test_cancellation_stops_owned_process_and_descendants(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / 'must-not-exist'
            child = "import time; from pathlib import Path; time.sleep(1); Path(" + repr(str(marker)) + ").write_text('escaped')"
            parent = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); time.sleep(30)"
            wrapper = ("import sys; sys.path.insert(0," + repr(str(ROOT / 'scripts')) + "); "
                       "import local_demo as d; d.ownership.guard=lambda:None; "
                       "d.execute([sys.executable,'-c'," + repr(parent) + "], 30)")
            process = subprocess.Popen([sys.executable, '-c', wrapper], stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                time.sleep(0.35)
                process.send_signal(signal.SIGINT)
                self.assertNotEqual(process.wait(timeout=5), 0)
                time.sleep(1)
                self.assertFalse(marker.exists())
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL); process.wait(timeout=5)

    def test_init_downloads_seed_into_owned_state_and_failure_stops_init(self):
        with patch.dict(os.environ, {'SZL_LOCAL_STATE': '/synthetic/private-state'}):
            with patch.object(demo, 'execute', return_value=0) as run: demo.stage('init')
            self.assertEqual([call.args[0][:3] for call in run.call_args_list],
                             [['bash', 'scripts/check-local-storage.sh'], ['uds', 'zarf', 'tools'], ['uds', 'zarf', 'init']])
            self.assertEqual(run.call_args_list[1].args[0][-2:], ['--output-directory', '/synthetic/private-state'])
            self.assertEqual(run.call_args_list[2].kwargs['cwd'], Path('/synthetic/private-state'))
            with patch.object(demo, 'execute', side_effect=[0, cluster.OwnershipError('seed')]) as failed:
                with self.assertRaises(cluster.OwnershipError): demo.stage('init')
            self.assertEqual(failed.call_count, 2)

    def test_local_core_uses_pinned_layers_and_stops_on_first_failure(self):
        from ci_core_artifacts import slim_refs
        with patch.object(demo, 'execute', return_value=0) as run, patch.object(demo, 'helper') as helper:
            demo.stage('core')
        self.assertEqual([call.args[0][4] for call in run.call_args_list], slim_refs('amd64'))
        helper.assert_called_once_with('ci_network.py', 'verify', 120)
        with patch.object(demo, 'execute', side_effect=cluster.OwnershipError('base')) as run, patch.object(demo, 'helper') as helper:
            with self.assertRaises(cluster.OwnershipError): demo.stage('core')
        self.assertEqual(run.call_count, 1); helper.assert_not_called()

    def test_tool_pin_rejects_tampering_and_wrong_size(self):
        import install_ci_tool
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / 'k3d'; tool.write_bytes(b'good')
            spec = {'size': 4, 'sha256': hashlib.sha256(b'good').hexdigest()}
            with patch.dict(install_ci_tool.TOOLS, {'k3d': spec}), patch.object(demo.shutil, 'which', return_value=str(tool)):
                demo.verify_tools(('k3d',))
                for value in (b'evil', b'shorter-and-longer'):
                    tool.write_bytes(value)
                    with self.assertRaises(cluster.OwnershipError): demo.verify_tools(('k3d',))

    def test_delete_checks_only_required_pin_and_core_checks_preflight(self):
        with patch.object(sys, 'argv', ['local_demo.py', 'delete']), patch.object(demo, 'select_context'), \
                patch.object(demo, 'verify_tools', side_effect=cluster.OwnershipError('changed')) as pins, \
                patch.object(demo, 'delete') as delete, patch.object(demo, 'preflight') as preflight:
            self.assertEqual(demo.main(), 1)
        pins.assert_called_once_with(('k3d',)); delete.assert_not_called(); preflight.assert_not_called()
        with patch.object(sys, 'argv', ['local_demo.py', 'core']), patch.object(demo, 'select_context'), \
                patch.object(demo, 'preflight', side_effect=cluster.OwnershipError('changed')) as preflight, \
                patch.object(demo, 'stage') as stage:
            self.assertEqual(demo.main(), 1)
        preflight.assert_called_once(); stage.assert_not_called()

    def test_metrics_installer_runs_once_and_exhaustion_fails(self):
        with patch.object(demo, 'helper', side_effect=[0, 1, 1, 1, 1]) as helper, patch.object(demo.time, 'sleep') as sleep:
            with self.assertRaises(cluster.OwnershipError): demo.stage('metrics')
        self.assertEqual([call.args[1] for call in helper.call_args_list], ['install'] + ['verify'] * 4)
        self.assertEqual(sleep.call_count, 3)

    def test_installer_failure_stops_before_any_verification(self):
        with patch.object(demo, 'helper', side_effect=cluster.OwnershipError('install')) as helper:
            with self.assertRaises(cluster.OwnershipError): demo.stage('metrics')
        self.assertEqual(helper.call_count, 1)

    def test_rollout_failure_propagates_without_remote_health_fallback(self):
        with patch.object(demo, 'execute', side_effect=[0, cluster.OwnershipError('rollout')]) as run:
            with self.assertRaises(cluster.OwnershipError): demo.stage('flagships')
        self.assertEqual(run.call_count, 2)
        self.assertTrue(all('curl' not in call.args[0] for call in run.call_args_list))

    def test_make_uses_owned_helper_and_never_global_prune_or_shared_kubeconfig(self):
        text = (ROOT / 'Makefile').read_text()
        for forbidden in ('volume prune', '/tmp/szl-demo-kubeconfig', 'k3d cluster delete', '--skip-sbom'):
            self.assertNotIn(forbidden, text)
        for target, action in (('build', 'build'), ('clean', 'clean-build')):
            result = subprocess.run(['make', '-n', target], cwd=ROOT, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0)
            self.assertIn('scripts/local_tasks.py ' + action, result.stdout)
            self.assertNotIn('rm -f', result.stdout)
        for target, action in (('cluster-create', 'create'), ('demo-tear-down', 'delete'), ('uds-init', 'init'), ('demo-up', 'up')):
            result = subprocess.run(['make', '-n', target], cwd=ROOT, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0)
            self.assertIn('scripts/local_demo.py', result.stdout); self.assertIn(action, result.stdout)


if __name__ == '__main__': unittest.main()
