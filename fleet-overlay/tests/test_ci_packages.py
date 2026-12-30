"""Failure injection against the real CI Package/Peat qualification helper."""
from copy import deepcopy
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
import ci_packages as subject


def package(phase='Ready', generation=1, observed=1):
    return {'apiVersion': 'uds.dev/v1alpha1', 'kind': 'Package',
            'metadata': {'name': 'szl-a11oy', 'namespace': 'szl-a11oy', 'uid': 'created-uid', 'generation': generation},
            'spec': {'network': {'allow': []}},
            'status': {'phase': phase, 'observedGeneration': observed,
                       'conditions': [{'type': 'Ready', 'status': 'True' if phase == 'Ready' else 'False'}]}}


def crd(group='peat.dev', kind='PeatNode', plural='peatnodes'):
    return {'kind': 'CustomResourceDefinition', 'apiVersion': 'apiextensions.k8s.io/v1',
            'metadata': {'name': f'{plural}.{group}', 'uid': 'crd-uid', 'generation': 1},
            'spec': {'group': group, 'names': {'kind': kind, 'plural': plural},
                     'scope': 'Namespaced', 'versions': [{'name': 'v1alpha1', 'served': True}]},
            'status': {'conditions': [{'type': 'Established', 'status': 'True'},
                                      {'type': 'NamesAccepted', 'status': 'True'}]}}


class PackageConvergenceTests(unittest.TestCase):
    def setUp(self):
        self.current = package()
        self.recorded = subject.bind(self.current, self.current)

    def test_current_ready_requires_true_condition_and_generation(self):
        self.assertTrue(subject.package_ready(self.recorded, self.current))
        for phase, observed, conditions in [('Pending', 1, [{'type':'Ready','status':'True'}]),
                ('Ready', 0, [{'type':'Ready','status':'True'}]),
                ('Ready', None, [{'type':'Ready','status':'True'}]),
                ('Ready', True, [{'type':'Ready','status':'True'}]),
                ('Ready', 1, []), ('Ready', 1, [{'type':'Ready','status':'False','reason':'ReconciliationComplete'}])]:
            with self.subTest(phase=phase, observed=observed, conditions=conditions):
                value=deepcopy(self.current);value['status']={'phase':phase,'observedGeneration':observed,'conditions':conditions}
                self.assertFalse(subject.package_ready(self.recorded,value))

    def test_changed_identity_spec_or_deletion_is_rejected(self):
        variants=[]
        for field, value in [('uid','replacement'),('generation',2),('generation',True),('name','other'),('namespace','other'),('deletionTimestamp','now')]:
            current=deepcopy(self.current);current['metadata'][field]=value;variants.append(current)
        changed=deepcopy(self.current);changed['spec']['network']['allow']=[{'direction':'Egress'}];variants.append(changed)
        for current in variants:
            with self.subTest(current=current), self.assertRaises(subject.ownership.OwnershipError):
                subject.package_ready(self.recorded,current)

    def test_ambiguous_and_terminal_statuses_fail(self):
        for status in [{'phase':'Failed'}, {'phase':'Removing'}, {'phase':'Unexpected'},
                       {'phase':'Ready','conditions':[{'type':'Ready','status':'True'},{'type':'Ready','status':'False'}]},
                       {'phase':'Ready','conditions':[{'type':'Ready','status':True}]},
                       {'phase':'Ready','conditions':'invalid'}]:
            with self.subTest(status=status), self.assertRaises(subject.ownership.OwnershipError):
                subject.package_ready(self.recorded,{**self.current,'status':status})

    def test_pending_then_ready_and_stale_then_ready_are_bounded(self):
        for initial in (package('Pending'), package(observed=0)):
            with self.subTest(initial=initial), patch.object(subject,'guard'), \
                    patch.object(subject,'kubectl',side_effect=[json.dumps(initial),json.dumps(self.current)]) as calls, \
                    patch.object(subject.time,'sleep') as sleep, patch.object(subject.time,'monotonic',return_value=0):
                subject.wait_packages(10,[self.recorded]);self.assertEqual(calls.call_count,2);sleep.assert_called_once_with(2)

    def test_deadline_after_final_ready_prevents_acceptance(self):
        clock=[0]
        def read(*args,**kwargs): clock[0]=11;return json.dumps(self.current)
        with patch.object(subject,'guard'),patch.object(subject,'kubectl',side_effect=read), \
                patch.object(subject.time,'monotonic',side_effect=lambda:clock[0]), self.assertRaises(subject.ownership.OwnershipError):
            subject.wait_packages(10,[self.recorded])

    def test_final_context_recheck_and_api_errors_fail(self):
        with patch.object(subject,'kubectl',return_value=json.dumps(self.current)), \
                patch.object(subject,'guard',side_effect=subject.ownership.OwnershipError('changed')), \
                self.assertRaises(subject.ownership.OwnershipError): subject.wait_packages(10,[self.recorded])
        with patch.object(subject,'kubectl',side_effect=subject.ownership.OwnershipError('read failed')), \
                self.assertRaises(subject.ownership.OwnershipError): subject.wait_packages(10,[self.recorded])

    def test_all_resources_must_be_absent_before_first_create(self):
        resources=subject.manifests('configs/packages','Package',subject.PACKAGE_API,subject.APPS)
        with patch.object(subject,'kubectl',side_effect=['','existing']) as calls, self.assertRaises(subject.ownership.OwnershipError):
            subject.create_absent(10,resources,crd('uds.dev','Package','packages'))
        self.assertTrue(all(call.args[1]=='get' for call in calls.call_args_list))

    def test_changed_crd_prevents_first_create(self):
        value=deepcopy(self.current);value.pop('status');value['metadata']={'name':'szl-a11oy','namespace':'szl-a11oy'}
        original=crd('uds.dev','Package','packages');changed=deepcopy(original);changed['metadata']['uid']='new'
        with patch.object(subject,'kubectl',side_effect=['',json.dumps(changed)]) as calls, self.assertRaises(subject.ownership.OwnershipError):
            subject.create_absent(10,[value],original)
        self.assertFalse(any(c.args[1]=='create' for c in calls.call_args_list))

    def test_creation_returns_the_admitted_uid_spec_and_generation(self):
        value=deepcopy(self.current);value.pop('status');value['metadata']={'name':'szl-a11oy','namespace':'szl-a11oy'}
        schema=crd('uds.dev','Package','packages')
        with patch.object(subject,'kubectl',side_effect=['',json.dumps(schema),json.dumps(self.current)]) as calls:
            result=subject.create_absent(10,[value],schema)
        self.assertEqual(result,[self.recorded]);self.assertEqual(json.loads(calls.call_args.kwargs['input_text']),value)

    def test_actual_command_bounds_guard_and_checks_post_deadline(self):
        with patch.object(subject.time,'monotonic',side_effect=[0,11]), \
                patch.object(subject.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'','')) as run, \
                self.assertRaises(subject.ownership.OwnershipError): subject.guard(10)
        self.assertEqual(run.call_args.kwargs['timeout'],10)
        self.assertEqual(run.call_args.args[0][-1],'guard')

    def test_actual_kubectl_has_pre_and_post_ownership_guards(self):
        calls=[]
        def cmd(deadline,*args,**kw): calls.append(args);return '{}'
        with patch.object(subject,'command',side_effect=cmd), patch.object(subject.time,'monotonic',return_value=0):
            subject.kubectl(10,'get','packages.uds.dev','x')
        self.assertEqual([a[0] for a in calls],[sys.executable,'kubectl',sys.executable])
        self.assertEqual(calls[0][-1],'guard');self.assertEqual(calls[-1][-1],'guard')


class PeatClassificationTests(unittest.TestCase):
    def fake_api(self, inventory=None, fail_create=False):
        schema=crd();created={};calls=[]
        def api(deadline,*args,**kw):
            calls.append(args)
            if args[:2]==('get','customresourcedefinitions'):
                return json.dumps(inventory if inventory is not None else {'apiVersion':'v1','kind':'List','metadata':{},'items':[schema]})
            if args[:2]==('get','customresourcedefinition'):return json.dumps(schema)
            if '--ignore-not-found' in args:return ''
            if args[0]=='create':
                if fail_create:raise subject.ownership.OwnershipError('admission denied')
                value=json.loads(kw['input_text']);value['metadata'].update(uid='uid-'+value['metadata']['name'],generation=1)
                created[value['metadata']['name']]=value;return json.dumps(value)
            return json.dumps(created[args[2]])
        return api,calls

    def test_confirmed_missing_crd_is_explicitly_unqualified_without_writes(self):
        api,calls=self.fake_api({'apiVersion':'v1','kind':'List','metadata':{},'items':[]})
        with patch.object(subject,'guard'),patch.object(subject,'kubectl',side_effect=api),patch('sys.stdout',new_callable=io.StringIO) as output:
            subject.peat()
        self.assertIn('UNQUALIFIED',output.getvalue());self.assertIn('absent',output.getvalue())
        self.assertFalse(any(call[0]=='create' for call in calls))

    def test_present_crd_admission_and_readback_is_still_unqualified(self):
        api,calls=self.fake_api()
        with patch.object(subject,'guard'),patch.object(subject,'kubectl',side_effect=api),patch('sys.stdout',new_callable=io.StringIO) as output:
            subject.peat()
        self.assertEqual(sum(call[0]=='create' for call in calls),5)
        self.assertIn('UNQUALIFIED',output.getvalue());self.assertIn('five exact CRs admitted',output.getvalue())

    def test_discovery_access_error_and_admission_error_are_not_absence(self):
        for api in [lambda *a,**k:(_ for _ in ()).throw(subject.ownership.OwnershipError('access denied')),self.fake_api(fail_create=True)[0]]:
            with patch.object(subject,'guard'),patch.object(subject,'kubectl',side_effect=api), \
                    patch('sys.stdout',new_callable=io.StringIO) as output,self.assertRaises(subject.ownership.OwnershipError): subject.peat()
            self.assertNotIn('absent',output.getvalue())

    def test_unserved_unestablished_ambiguous_and_malformed_crds_fail(self):
        unserved=crd();unserved['spec']['versions'][0]['served']=False
        pending=crd();pending['status']['conditions'][0]['status']='False'
        for inventory in [{}, {'apiVersion':'v1','kind':'List','metadata':{},'items':{}},
                          {'apiVersion':'v1','kind':'List','metadata':{},'items':[unserved]},
                          {'apiVersion':'v1','kind':'List','metadata':{},'items':[pending]},
                          {'apiVersion':'v1','kind':'List','metadata':{},'items':[crd(),crd()]}]:
            with self.subTest(inventory=inventory),patch.object(subject,'guard'), \
                    patch.object(subject,'kubectl',side_effect=self.fake_api(inventory)[0]), \
                    self.assertRaises(subject.ownership.OwnershipError): subject.peat()

    def test_workflow_propagates_failures_and_reports_optional_scope(self):
        jobs=yaml.safe_load((ROOT.parent/'.github/workflows/fleet-overlay-smoke.yml').read_text())['jobs']
        steps={step.get('id'):step for step in jobs['public-smoke']['steps'] if step.get('id')}
        for name in ('fleet-packages','peat-structural'):
            self.assertFalse(steps[name].get('continue-on-error',False))
            self.assertIn('set -euo pipefail',steps[name]['run'])
            self.assertIn('GITHUB_STEP_SUMMARY',steps[name]['run'])
        self.assertIn("steps.fleet-packages.outcome == 'success'",steps['peat-structural']['if'])
        final=next(step for step in jobs['public-smoke']['steps'] if step['name']=='Require verified in-cluster bootstrap')
        with tempfile.TemporaryDirectory() as directory:
            exe=Path(directory)/'python3';exe.write_text('#!/bin/sh\nexit 0\n');exe.chmod(0o755)
            for field in ('PACKAGES_OUTCOME','PEAT_OUTCOME'):
                for outcome in ('failure','skipped','cancelled',''):
                    env={key:'success' for key in final['env']};env.update(PATH=directory,**{field:outcome})
                    result=subprocess.run(['/bin/bash','-e','-c',final['run']],env=env,capture_output=True,text=True,timeout=5)
                    self.assertNotEqual(result.returncode,0)

    def test_actual_summary_pipeline_preserves_helper_failure(self):
        steps=yaml.safe_load((ROOT.parent/'.github/workflows/fleet-overlay-smoke.yml').read_text())['jobs']['public-smoke']['steps']
        scripts=[step['run'] for step in steps if step.get('id') in ('fleet-packages','peat-structural')]
        self.assertEqual(len(scripts),2)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);exe=path/'python3'
            exe.write_text('#!/bin/sh\nif [ "$HELPER_EXIT" = 0 ]; then echo "fixture qualification summary"; fi\nexit "$HELPER_EXIT"\n')
            exe.chmod(0o755)
            for index,script in enumerate(scripts):
                for code in ('0','17'):
                    with self.subTest(step=index,code=code):
                        summary=path/f'summary-{index}-{code}'
                        env={**os.environ,'PATH':f'{path}:/usr/bin:/bin','HELPER_EXIT':code,'GITHUB_STEP_SUMMARY':str(summary)}
                        result=subprocess.run(['/bin/bash','-e','-c',script],env=env,capture_output=True,text=True,timeout=5)
                        self.assertEqual(result.returncode,int(code))
                        self.assertEqual(summary.read_text(),'fixture qualification summary\n' if code=='0' else '')


if __name__=='__main__':unittest.main()
