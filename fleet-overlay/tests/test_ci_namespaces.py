import contextlib
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ci_namespaces as ns
import local_demo


class NamespaceLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / 'owned.namespaces'
        self.objects = {}
        self.deployed = False
        self.calls = []
        self.failure = None
        self.saved_sources = ns.sources()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        for name, value in (
            ('paths', lambda: (self.directory,self.directory/'installed.json')),
            ('guard', self.guard), ('verified_uds', lambda:'/verified/uds'),
            ('command', self.command), ('kubectl', self.kubectl),
            ('metadata_proxy', self.proxy), ('secret_metadata', self.metadata)):
            self.stack.enter_context(patch.object(ns,name,side_effect=value))

    def guard(self, deadline):
        ns.remaining(deadline)
        self.calls.append(('guard',))
        if self.failure == 'guard': raise ns.ownership.OwnershipError('fixture guard')

    @contextlib.contextmanager
    def proxy(self, deadline, directory):
        yield directory / 'metadata' / 'proxy.sock'

    def command(self, deadline, *args, **kwargs):
        self.calls.append(tuple(args))
        if 'create' in args and args[:3] == ('/verified/uds','zarf','package'):
            source = Path(args[4])
            (source / f'zarf-package-{ns.PACKAGE}-amd64-0.1.0.tar.zst').write_bytes(b'synthetic-archive')
        if 'deploy' in args:
            if self.failure == 'deploy': raise ns.ownership.OwnershipError('fixture deploy')
            self.deployed = True
        return ''

    def kubectl(self, deadline, *args):
        self.calls.append(tuple(args))
        if args[:2] == ('get','namespace'):
            name = args[2]
            if self.failure == 'namespace-collision' and not self.objects:
                return json.dumps({'metadata':{'name':name}})
            value = copy.deepcopy(self.objects.get(name))
            if value and self.failure == 'replacement': value['metadata']['uid'] = 'foreign'
            return json.dumps(value) if value else ''
        if args[0] == 'create':
            value = json.loads(Path(args[2]).read_text())
            name = value['metadata']['name']
            if self.failure == 'partial-create' and len(self.objects) == 2:
                raise ns.ownership.OwnershipError('fixture partial')
            value['metadata']['uid'] = 'uid-' + name
            value['spec'] = {'finalizers':['kubernetes']}
            self.objects[name] = copy.deepcopy(value)
            if self.failure == 'artifact-drift':
                (self.directory/'package'/f'zarf-package-{ns.PACKAGE}-amd64-0.1.0.tar.zst').write_bytes(b'tampered')
            if self.failure == 'source-drift':
                (self.directory/'package'/'markers.yaml').write_text('kind: Secret\n')
            return json.dumps(value)
        if args[:2] == ('get','configmap'):
            if '--ignore-not-found' in args and self.failure != 'marker-collision': return ''
            name = args[4]
            value = next(copy.deepcopy(m) for m in self.saved_sources[2] if m['metadata']['namespace'] == name)
            value['metadata']['uid'] = 'marker-' + name
            if self.failure == 'marker': value['data'] = {'wrong':'value'}
            return json.dumps(value)
        raise self.failureException('Unexpected synthetic kubectl operation')

    def metadata(self, deadline, endpoint, namespace, name, optional=False):
        self.calls.append(('metadata',namespace,name,optional))
        if name == '@helm':
            if self.failure == 'helm': raise ns.ownership.OwnershipError('fixture helm collision')
            return {'helm_state_absent':True}
        if optional:
            if self.failure == 'state' and name == ns.STATE: return {'uid':'old'}
            if self.failure == 'credentials' and namespace != 'zarf': return {'uid':'old'}
            return None
        result = {'name':name,'namespace':namespace,'uid':name+'-'+namespace,'managed_by':'zarf'}
        if name == ns.HELM_STATE: result['helm_labels'] = {'owner':'helm','name':ns.RELEASE,'status':'deployed','version':'1'}
        if self.failure == 'manager': result['managed_by'] = 'foreign'
        if self.failure == 'metadata-replaced': result['uid'] = 'foreign'
        return result

    def test_install_and_verify_bind_all_six_without_images_or_bypass(self):
        ns.install(); ns.verify()
        receipt = json.loads((self.directory/'installed.json').read_text())
        self.assertEqual([x['name'] for x in receipt['namespaces']],list(ns.NAMES))
        self.assertEqual(len(receipt['registry_metadata']),6)
        package = yaml.safe_load((self.directory/'package/zarf.yaml').read_text())
        self.assertEqual(package,self.saved_sources[1])
        self.assertFalse({'images','actions','scripts'} & package['components'][0].keys())
        self.assertNotIn('yolo',package['metadata'])
        self.assertEqual(sum('deploy' in call for call in self.calls),1)
        self.assertFalse(any('--adopt-existing-resources' in call or '--skip-signature-validation' in call for call in self.calls))

    def test_existing_work_directory_refused_before_build(self):
        self.directory.mkdir()
        with self.assertRaises(FileExistsError): ns.install()
        self.assertFalse(any('create' in call for call in self.calls))

    def test_namespace_or_package_state_collision_prevents_namespace_creation(self):
        for failure in ('state','namespace-collision'):
            with self.subTest(failure=failure):
                self.failure = failure
                with self.assertRaises(ns.ownership.OwnershipError): ns.install()
                self.assertEqual(self.objects,{})
                self.assertFalse(self.deployed)
                import shutil
                shutil.rmtree(self.directory)

    def test_partial_create_retains_evidence_and_never_deploys(self):
        self.failure = 'partial-create'
        with self.assertRaises(ns.ownership.OwnershipError): ns.install()
        self.assertEqual(len(self.objects),2)
        self.assertEqual(len(list(self.directory.glob('*.created.json'))),2)
        self.assertFalse((self.directory/'installed.json').exists())
        self.assertFalse(self.deployed)

    def test_replacement_artifact_source_or_credentials_fail_before_deploy(self):
        for failure in ('replacement','artifact-drift','source-drift','credentials','helm','marker-collision'):
            with self.subTest(failure=failure):
                self.failure = failure
                with self.assertRaises(ns.ownership.OwnershipError): ns.install()
                self.assertFalse(self.deployed)
                self.assertFalse((self.directory/'installed.json').exists())
                import shutil
                shutil.rmtree(self.directory); self.objects.clear()

    def test_deployment_and_readback_failure_never_write_success_receipt(self):
        for failure in ('deploy','manager','marker'):
            with self.subTest(failure=failure):
                self.failure = failure
                with self.assertRaises(ns.ownership.OwnershipError): ns.install()
                self.assertFalse((self.directory/'installed.json').exists())
                import shutil
                shutil.rmtree(self.directory); self.objects.clear(); self.deployed=False

    def test_initial_guard_failure_has_no_filesystem_or_cluster_effect(self):
        self.failure = 'guard'
        with self.assertRaises(ns.ownership.OwnershipError): ns.install()
        self.assertFalse(self.directory.exists())
        self.assertEqual(self.objects,{})

    def test_verification_rejects_changed_artifact_or_metadata(self):
        ns.install()
        self.failure = 'metadata-replaced'
        with self.assertRaises(ns.ownership.OwnershipError): ns.verify()
        self.failure = None
        (self.directory/'package/zarf.yaml').write_text('kind: Secret\n')
        with self.assertRaises(ns.ownership.OwnershipError): ns.verify()


class NamespaceBoundaryTests(unittest.TestCase):
    def test_deadline_and_command_failure(self):
        with self.assertRaises(ns.ownership.OwnershipError): ns.remaining(time.monotonic()-1)
        with patch.object(ns.ownership,'bounded_process',return_value=subprocess.CompletedProcess([],7,stdout='SENTINEL')):
            with self.assertRaisesRegex(ns.ownership.OwnershipError,'^Namespace prerequisite command failed$'):
                ns.command(time.monotonic()+1,'synthetic')

    def test_source_must_be_exact_six_ambient_declarations(self):
        raw = ns.NAMESPACE_SOURCE.read_text()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)/'namespaces.yaml'
            with patch.object(ns,'NAMESPACE_SOURCE',source):
                for text in (raw.replace('ambient','sidecar',1),raw+raw,raw.replace('szl-a11oy','other',1)):
                    source.write_text(text)
                    with self.assertRaises(ns.ownership.OwnershipError): ns.sources()

    def test_files_reject_symlinks_and_oversize(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'file';p.write_bytes(b'contents'); link=Path(tmp)/'link';link.symlink_to(p)
            for path,cap in ((p,2),(link,20)):
                with self.assertRaises(ns.ownership.OwnershipError): ns.regular(path,cap)

    def test_local_path_stops_before_packages_on_namespace_failure(self):
        with patch.object(local_demo,'helper') as helper:
            local_demo.stage('packages')
        self.assertEqual([c.args[:2] for c in helper.call_args_list],
                         [('ci_namespaces.py','install'),('ci_namespaces.py','verify'),('ci_packages.py','packages')])
        for failure_at in (0,1):
            with patch.object(local_demo,'helper',side_effect=[0]*failure_at+[ns.ownership.OwnershipError('fixture')]) as helper:
                with self.assertRaises(ns.ownership.OwnershipError): local_demo.stage('packages')
            self.assertEqual(helper.call_count,failure_at+1)

    def test_collection_pagination_requires_absent_or_empty_string(self):
        base = {'apiVersion':'meta.k8s.io/v1','kind':'PartialObjectMetadataList','metadata':{},'items':[]}
        for present,value,accepted in [(False,None,True),(True,'',True),(True,False,False),
                                       (True,0,False),(True,[],False),(True,{},False),
                                       (True,None,False),(True,'next',False)]:
            body = copy.deepcopy(base)
            if present: body['metadata']['continue'] = value
            with self.subTest(value=value,present=present), patch.object(ns,'UnixConnection') as factory:
                response = factory.return_value.getresponse.return_value
                response.status = 200
                response.getheader.return_value = 'application/json'
                response.read.return_value = json.dumps(body).encode()
                if accepted:
                    self.assertEqual(ns.metadata_request(Path('/synthetic/proxy.sock'),'szl-a11oy','@helm'),
                                     {'helm_state_absent':True})
                else:
                    with self.assertRaises(ns.ownership.OwnershipError):
                        ns.metadata_request(Path('/synthetic/proxy.sock'),'szl-a11oy','@helm')
                factory.return_value.close.assert_called_once()

    def test_actual_final_shell_gate_requires_namespace_outcome(self):
        workflow=yaml.safe_load((ROOT.parent/'.github/workflows/fleet-overlay-smoke.yml').read_text())
        steps=workflow['jobs']['public-smoke']['steps']
        stage=next(x for x in steps if x.get('id')=='ci-namespaces')
        self.assertIn('ci_namespaces.py install',stage['run'])
        self.assertGreaterEqual(stage['timeout-minutes']*60, 300+90+20)
        packages=next(x for x in steps if x.get('id')=='fleet-packages')
        self.assertIn("steps.ci-namespaces.outcome == 'success'",packages['if'])
        gate=next(x for x in steps if x['name']=='Require verified in-cluster bootstrap')
        env={**os.environ,**{k:'success' for k in gate['env']}}
        for outcome in ('success','failure','cancelled','skipped',''):
            result=subprocess.run(['bash','-euc',gate['run']],cwd=ROOT,env={**env,'NAMESPACES_OUTCOME':outcome},
                                  capture_output=True,timeout=5)
            self.assertEqual(result.returncode==0,outcome=='success')


if __name__ == '__main__':
    unittest.main()
