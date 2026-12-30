"""Independent bounded Event-runtime controls; no real API or cluster effects."""
import io
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ci_packages as subject

SENTINEL = 'untrusted-message-must-never-escape'
EMPTY = json.dumps({'apiVersion':'v1','kind':'EventList','items':[]})

def resource(phase='Ready', attempt=1):
    return {'apiVersion':'uds.dev/v1alpha1','kind':'Package',
            'metadata':{'name':'szl-a11oy','namespace':'szl-a11oy','uid':'created-uid','generation':1},
            'spec':{'sso':[{'clientId':'szl-a11oy'}]},
            'status':{'phase':phase,'retryAttempt':attempt,'observedGeneration':1,
                      'conditions':[{'type':'Ready','status':'True' if phase=='Ready' else 'False'}]}}

class EventRuntimeIndependentTests(unittest.TestCase):
    def setUp(self):
        current=resource()
        self.recorded=subject.bind(current,current)

    def test_actual_query_uses_owned_uid_and_remaining_budget_with_pre_post_guards(self):
        order=[]
        def guard(deadline):order.append(('guard',deadline))
        def read(args,**kwargs):
            order.append(('read',args,kwargs));return subprocess.CompletedProcess(args,0,EMPTY)
        with patch.object(subject,'guard',side_effect=guard),patch.object(subject.time,'monotonic',return_value=9.25), \
                patch.object(subject.ownership,'bounded_process',side_effect=read),patch('sys.stdout',new_callable=io.StringIO) as output:
            subject.collect_retry_diagnostics(10,self.recorded)
        self.assertEqual([item[0] for item in order],['guard','read','guard'])
        args,kwargs=order[1][1:]
        self.assertEqual(args[:4],['kubectl','--request-timeout=0.750s','get','--raw'])
        url=urlparse(args[4]);self.assertEqual(url.path,'/api/v1/namespaces/szl-a11oy/events')
        self.assertEqual(parse_qs(url.query),{'fieldSelector':['involvedObject.uid=created-uid,type=Warning,reason=ReconciliationFailed'],'limit':['32']})
        self.assertEqual(kwargs,{'timeout':0.75,'cwd':subject.ROOT})
        self.assertEqual(output.getvalue(),'Package szl-a11oy: eventCategories=NO_MATCHING_EVENTS\n')

    def test_pre_guard_failure_never_reads_or_reports_optional_unavailability(self):
        with patch.object(subject,'guard',side_effect=subject.ownership.OwnershipError(SENTINEL)), \
                patch.object(subject.ownership,'bounded_process') as read,patch('sys.stdout',new_callable=io.StringIO) as output:
            with self.assertRaises(subject.ownership.OwnershipError):subject.collect_retry_diagnostics(time.monotonic()+5,self.recorded)
        read.assert_not_called();self.assertEqual(output.getvalue(),'')

    def test_post_guard_failure_remains_fatal_after_success_or_read_failure(self):
        for result in (subprocess.CompletedProcess([],0,EMPTY),subprocess.CompletedProcess([],17,SENTINEL),OSError(SENTINEL)):
            with self.subTest(result=type(result).__name__),patch.object(subject,'guard',side_effect=[None,subject.ownership.OwnershipError(SENTINEL)]), \
                    patch.object(subject.ownership,'bounded_process',side_effect=[result]),patch('sys.stdout',new_callable=io.StringIO) as output:
                with self.assertRaises(subject.ownership.OwnershipError):subject.collect_retry_diagnostics(time.monotonic()+5,self.recorded)
            self.assertEqual(output.getvalue(),'')

    def test_expired_budget_prevents_event_read_even_with_mocked_guard(self):
        with patch.object(subject,'guard'),patch.object(subject.time,'monotonic',return_value=10), \
                patch.object(subject.ownership,'bounded_process') as read,patch('sys.stdout',new_callable=io.StringIO) as output:
            with self.assertRaises(subject.ownership.OwnershipError):subject.collect_retry_diagnostics(10,self.recorded)
        read.assert_not_called();self.assertEqual(output.getvalue(),'')

    def test_late_command_return_and_late_parser_return_remain_fatal(self):
        for where in ('read','parse'):
            clock=[0]
            def read(*args,**kwargs):
                if where=='read':clock[0]=11
                return subprocess.CompletedProcess([],0,EMPTY)
            def parse(*args):
                if where=='parse':clock[0]=11
                return []
            with self.subTest(where=where),patch.object(subject,'guard') as guard,patch.object(subject.time,'monotonic',side_effect=lambda:clock[0]), \
                    patch.object(subject.ownership,'bounded_process',side_effect=read),patch.object(subject.events,'classify_events',side_effect=parse), \
                    patch('sys.stdout',new_callable=io.StringIO) as output:
                with self.assertRaises(subject.ownership.OwnershipError):subject.collect_retry_diagnostics(10,self.recorded)
            self.assertEqual(guard.call_count,2);self.assertEqual(output.getvalue(),'')

    def test_read_errors_only_emit_fixed_label_and_do_not_skip_post_guard(self):
        variants=[subprocess.CompletedProcess([],17,SENTINEL),OSError(SENTINEL),
                  subject.ownership.OwnershipError(SENTINEL),subprocess.TimeoutExpired([SENTINEL],1,output=SENTINEL)]
        for result in variants:
            with self.subTest(result=type(result).__name__),patch.object(subject,'guard') as guard, \
                    patch.object(subject.ownership,'bounded_process',side_effect=[result]),patch('sys.stdout',new_callable=io.StringIO) as output:
                subject.collect_retry_diagnostics(time.monotonic()+5,self.recorded)
            self.assertEqual(guard.call_count,2);self.assertEqual(output.getvalue(),'Package szl-a11oy: eventCategories=READ_FAILED\n')

    def test_malformed_and_parser_oversize_are_invalid_not_read_failures(self):
        for raw in (SENTINEL,json.dumps({'apiVersion':'v1','kind':'EventList','items':[],'padding':'x'*(64*1024)}),json.dumps({'apiVersion':'v1','kind':'EventList','items':[], 'metadata':{'continue':SENTINEL}})):
            with self.subTest(size=len(raw)),patch.object(subject,'guard') as guard, \
                    patch.object(subject.ownership,'bounded_process',return_value=subprocess.CompletedProcess([],0,raw)),patch('sys.stdout',new_callable=io.StringIO) as output:
                subject.collect_retry_diagnostics(time.monotonic()+5,self.recorded)
            self.assertEqual(guard.call_count,2);self.assertEqual(output.getvalue(),'Package szl-a11oy: eventCategories=INVALID_EVIDENCE\n')

    def test_actual_transport_limits_stdout_and_stderr_independently_of_parser_cap(self):
        actual=subject.ownership.bounded_process
        for stream in (1,2,'combined'):
            def read(_args,**kwargs):
                code=('import os; os.write(1, b"x"*(3*1024*1024)); os.write(2, b"x"*(3*1024*1024))'
                      if stream=='combined' else f'import os; os.write({stream}, b"x"*(4*1024*1024+1))')
                return actual([sys.executable,'-c',code],**kwargs)
            with self.subTest(stream=stream),patch.object(subject,'guard') as guard,patch.object(subject.ownership,'bounded_process',side_effect=read), \
                    patch('sys.stdout',new_callable=io.StringIO) as output:
                subject.collect_retry_diagnostics(time.monotonic()+5,self.recorded)
            self.assertEqual(guard.call_count,2);self.assertEqual(output.getvalue(),'Package szl-a11oy: eventCategories=READ_FAILED\n')

    def test_actual_transport_timeout_is_redacted_and_post_guard_runs(self):
        actual=subject.ownership.bounded_process
        def read(_args,**kwargs):
            kwargs['timeout']=0.1
            return actual([sys.executable,'-c','import time; time.sleep(10)'],**kwargs)
        began=time.monotonic()
        with patch.object(subject,'guard') as guard,patch.object(subject.ownership,'bounded_process',side_effect=read),patch('sys.stdout',new_callable=io.StringIO) as output:
            subject.collect_retry_diagnostics(time.monotonic()+5,self.recorded)
        self.assertLess(time.monotonic()-began,3);self.assertEqual(guard.call_count,2)
        self.assertEqual(output.getvalue(),'Package szl-a11oy: eventCategories=READ_FAILED\n')

    def test_pending_after_diagnostic_read_failure_still_exhausts_original_deadline(self):
        clock=[0]
        def sleep(seconds):clock[0]+=seconds
        with patch.object(subject,'guard'),patch.object(subject,'kubectl',return_value=json.dumps(resource('Retrying'))), \
                patch.object(subject.time,'monotonic',side_effect=lambda:clock[0]),patch.object(subject.time,'sleep',side_effect=sleep), \
                patch.object(subject.ownership,'bounded_process',side_effect=OSError(SENTINEL)) as read,patch('sys.stdout',new_callable=io.StringIO) as output:
            with self.assertRaises(subject.ownership.OwnershipError):subject.wait_packages(3,[self.recorded])
        self.assertEqual(read.call_count,1);self.assertIn('accepted=False',output.getvalue());self.assertNotIn('accepted=True',output.getvalue())
        self.assertNotIn(SENTINEL,output.getvalue());self.assertEqual(clock[0],3)

    def test_repeated_and_malformed_retry_attempts_are_bounded_to_five_collections(self):
        attempts=[1,1,2,2,3,4,4,None,False,0,5,10**20,'not-a-counter']
        values=[resource('Retrying',attempt) for attempt in attempts]+[resource()]
        with patch.object(subject,'guard'),patch.object(subject,'kubectl',side_effect=[json.dumps(x) for x in values]), \
                patch.object(subject.time,'monotonic',return_value=0),patch.object(subject.time,'sleep'), \
                patch.object(subject,'collect_retry_diagnostics') as collect,patch('sys.stdout',new_callable=io.StringIO) as output:
            subject.wait_packages(300,[self.recorded])
        self.assertEqual(collect.call_count,5);self.assertIn('accepted=True',output.getvalue())
        self.assertNotIn('not-a-counter',output.getvalue());self.assertNotIn(str(10**20),output.getvalue())

    def test_failed_package_and_identity_replacement_never_collect_or_pass(self):
        replaced=resource('Retrying');replaced['metadata']['uid']='replacement'
        for value in (resource('Failed'),replaced):
            with self.subTest(phase=value['status']['phase']),patch.object(subject,'guard'),patch.object(subject,'kubectl',return_value=json.dumps(value)), \
                    patch.object(subject,'collect_retry_diagnostics') as collect,patch('sys.stdout',new_callable=io.StringIO) as output:
                with self.assertRaises(subject.ownership.OwnershipError):subject.wait_packages(time.monotonic()+5,[self.recorded])
            collect.assert_not_called();self.assertEqual(output.getvalue(),'')

    def test_diagnostic_guard_failure_propagates_through_wait_without_success(self):
        with patch.object(subject,'guard',side_effect=subject.ownership.OwnershipError(SENTINEL)), \
                patch.object(subject,'kubectl',return_value=json.dumps(resource('Retrying'))), \
                patch.object(subject.ownership,'bounded_process') as read,patch('sys.stdout',new_callable=io.StringIO) as output:
            with self.assertRaises(subject.ownership.OwnershipError):subject.wait_packages(time.monotonic()+5,[self.recorded])
        read.assert_not_called();self.assertIn('accepted=False',output.getvalue());self.assertNotIn('eventCategories=',output.getvalue())

if __name__=='__main__':unittest.main()
