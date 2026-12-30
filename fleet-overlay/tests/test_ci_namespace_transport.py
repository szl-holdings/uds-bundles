"""Independent actual Unix HTTP/process checks; synthetic metadata only."""
import contextlib
from copy import deepcopy
import errno
import http.server
import io
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import ci_namespaces as subject

SENTINEL='synthetic-sensitive-value-never-output'

def unix_capability():
    if not hasattr(socket,'AF_UNIX') or not hasattr(os,'waitid'):
        return False, 'Linux Unix-socket/process interfaces are unavailable on this platform'
    try:
        probe=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);probe.close()
    except OSError as error:
        if error.errno not in (errno.EPERM,errno.EACCES,errno.EAFNOSUPPORT,errno.EPROTONOSUPPORT):
            raise
        return False, 'This environment disallows Unix-socket creation'
    return True, ''

UNIX_SUPPORTED, UNIX_SKIP_REASON=unix_capability()
if os.environ.get('GITHUB_ACTIONS') == 'true' and sys.platform.startswith('linux') and not UNIX_SUPPORTED:
    raise RuntimeError('Hosted Linux qualification requires actual Unix-socket/process support')

def metadata(namespace='szl-a11oy',name='private-registry'):
    return {'apiVersion':'meta.k8s.io/v1','kind':'PartialObjectMetadata',
            'metadata':{'name':name,'namespace':namespace,'uid':'owned-uid',
                        'labels':{'app.kubernetes.io/managed-by':'zarf'},
                        'annotations':{'kubectl.kubernetes.io/last-applied-configuration':SENTINEL}}}

class Server(socketserver.ThreadingMixIn,getattr(socketserver,'UnixStreamServer',socketserver.TCPServer)):
    daemon_threads=True
    block_on_close=False
    def handle_error(self,*args):
        # The deadline control deliberately disconnects during a synthetic reply.
        return None

@contextlib.contextmanager
def serve(body,status=200,ctype='application/json',trickle=False):
    calls=[]
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):
            # Never echo request/response fixtures into test diagnostics.
            return None
        def do_GET(self):
            calls.append({'path':self.path,'accept':self.headers.get('Accept'),'method':self.command})
            if trickle:
                self.wfile.write(b'HTTP/1.1 200 OK\r\nX-Slow: ');self.wfile.flush()
                for _ in range(40):
                    self.wfile.write(b'x');self.wfile.flush();time.sleep(0.1)
                return
            payload=body if isinstance(body,bytes) else json.dumps(body).encode()
            self.send_response(status);self.send_header('Content-Type',ctype)
            self.send_header('Content-Length',str(len(payload)));self.end_headers()
            self.wfile.write(payload)
    with tempfile.TemporaryDirectory(prefix='nsmeta-') as temporary:
        endpoint=Path(temporary)/'proxy.sock'
        server=Server(str(endpoint),Handler)
        thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':0.02},daemon=True);thread.start()
        try:yield endpoint,calls
        finally:server.shutdown();server.server_close();thread.join(timeout=2)

class NamespaceTransportIndependent(unittest.TestCase):
    @unittest.skipUnless(UNIX_SUPPORTED,UNIX_SKIP_REASON)
    def test_actual_metadata_request_uses_exact_accept_and_only_allowlisted_receipt_fields(self):
        with serve(metadata()) as (endpoint,calls),patch('sys.stdout',new_callable=io.StringIO) as output:
            result=subject.metadata_request(endpoint,'szl-a11oy','private-registry')
        self.assertEqual(calls,[{'path':'/api/v1/namespaces/szl-a11oy/secrets/private-registry',
                                'accept':subject.METADATA_ACCEPT,'method':'GET'}])
        self.assertEqual(result,{'namespace':'szl-a11oy','name':'private-registry','uid':'owned-uid','managed_by':'zarf'})
        self.assertNotIn(SENTINEL,json.dumps(result));self.assertEqual(output.getvalue(),'')

    @unittest.skipUnless(UNIX_SUPPORTED,UNIX_SKIP_REASON)
    def test_actual_collection_uses_supported_list_negotiation_and_bounded_selector(self):
        for items in (None,[]):
            body={'apiVersion':'meta.k8s.io/v1','kind':'PartialObjectMetadataList','metadata':{},'items':items}
            with self.subTest(items=items),serve(body) as (endpoint,calls):
                result=subject.metadata_request(endpoint,'szl-a11oy','@helm')
            self.assertEqual(result,{'helm_state_absent':True})
            self.assertEqual(calls,[{'path':'/api/v1/namespaces/szl-a11oy/secrets?labelSelector=owner%3Dhelm&limit=1',
                'accept':'application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1','method':'GET'}])

    @unittest.skipUnless(UNIX_SUPPORTED,UNIX_SKIP_REASON)
    def test_wrong_full_secret_representation_and_identity_are_rejected_without_fallback(self):
        variants=[]
        for key,value in [('apiVersion','v1'),('kind','Secret')]:
            obj=metadata();obj[key]=value;variants.append(obj)
        obj=metadata();obj['data']={'arbitrary':SENTINEL};variants.append(obj)
        for key,value in [('uid',''),('name','foreign'),('namespace','foreign'),('deletionTimestamp','now')]:
            obj=metadata();obj['metadata'][key]=value;variants.append(obj)
        for obj in variants:
            with self.subTest(kind=obj['kind']),serve(obj) as (endpoint,calls),patch('sys.stdout',new_callable=io.StringIO) as output:
                with self.assertRaises(subject.ownership.OwnershipError):subject.metadata_request(endpoint,'szl-a11oy','private-registry')
            self.assertEqual(len(calls),1);self.assertEqual(output.getvalue(),'')

    @unittest.skipUnless(UNIX_SUPPORTED,UNIX_SKIP_REASON)
    def test_actual_notfound_is_optional_only_and_redirects_denials_do_not_fallback(self):
        status={'apiVersion':'v1','kind':'Status','code':404,'reason':'NotFound'}
        with serve(status,404) as (endpoint,calls):self.assertIsNone(subject.metadata_request(endpoint,'szl-a11oy','private-registry',True))
        for code,optional,body in [(404,False,status),(404,True,metadata()),(403,True,status),(301,True,status),(406,False,status)]:
            with self.subTest(code=code,optional=optional),serve(body,code) as (endpoint,calls):
                with self.assertRaises(subject.ownership.OwnershipError):subject.metadata_request(endpoint,'szl-a11oy','private-registry',optional)
            self.assertEqual(len(calls),1)

    @unittest.skipUnless(UNIX_SUPPORTED,UNIX_SKIP_REASON)
    def test_actual_invalid_json_duplicate_keys_and_oversize_metadata_fail(self):
        variants=[b'{',b'{"kind":"PartialObjectMetadata","kind":"Secret"}',
                  json.dumps({'apiVersion':'meta.k8s.io/v1','kind':'PartialObjectMetadata',**{'metadata':metadata()['metadata']},'padding':'x'*65536}).encode()]
        for body in variants:
            with self.subTest(size=len(body)),serve(body) as (endpoint,_):
                with self.assertRaises((subject.ownership.OwnershipError,ValueError)):subject.metadata_request(endpoint,'szl-a11oy','private-registry')

    @unittest.skipUnless(UNIX_SUPPORTED,UNIX_SKIP_REASON)
    def test_actual_nonempty_or_truncated_collection_is_not_absence(self):
        base={'apiVersion':'meta.k8s.io/v1','kind':'PartialObjectMetadataList','metadata':{},'items':[]}
        variants=[]
        obj=deepcopy(base);obj['items']=[metadata()];variants.append(obj)
        for key,value in [('continue','next'),('continue',False),('continue',0),('continue',[]),
                          ('continue',{}),('continue',None),('remainingItemCount',1),('remainingItemCount',True)]:
            obj=deepcopy(base);obj['metadata'][key]=value;variants.append(obj)
        for body in variants:
            with serve(body) as (endpoint,_),self.assertRaises(subject.ownership.OwnershipError):subject.metadata_request(endpoint,'szl-a11oy','@helm')

    @unittest.skipUnless(UNIX_SUPPORTED,UNIX_SKIP_REASON)
    def test_parent_child_real_http_projection_and_complete_header_deadline(self):
        with serve(metadata()) as (endpoint,calls),patch.object(subject,'guard') as guard:
            result=subject.secret_metadata(time.monotonic()+5,endpoint,'szl-a11oy','private-registry')
        self.assertEqual(result['managed_by'],'zarf');self.assertEqual(guard.call_count,2);self.assertEqual(len(calls),1)
        started=time.monotonic()
        with serve(metadata(),trickle=True) as (endpoint,calls),patch.object(subject,'guard') as guard,patch('sys.stdout',new_callable=io.StringIO) as output:
            with self.assertRaises(subprocess.TimeoutExpired):subject.secret_metadata(time.monotonic()+1.2,endpoint,'szl-a11oy','private-registry')
        self.assertLess(time.monotonic()-started,3.5);self.assertEqual(len(calls),1);self.assertEqual(guard.call_count,2);self.assertEqual(output.getvalue(),'')

    def test_pre_and_post_metadata_guard_failures_remain_fatal(self):
        for failures in ([subject.ownership.OwnershipError('pre')],[None,subject.ownership.OwnershipError('post')]):
            with patch.object(subject,'guard',side_effect=failures),patch.object(subject,'command',return_value='{}') as command:
                with self.assertRaises(subject.ownership.OwnershipError):subject.secret_metadata(time.monotonic()+5,Path('/tmp/proxy.sock'),'szl-a11oy','private-registry')
            self.assertEqual(command.call_count,0 if len(failures)==1 else 1)

    def test_proxy_collision_and_pre_guard_refusal_never_start_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'metadata').mkdir(mode=0o700)
            with patch.object(subject,'guard'),patch.object(subject.subprocess,'Popen') as start:
                with self.assertRaises(FileExistsError):
                    with subject.metadata_proxy(time.monotonic()+5,root):
                        # Entering normally would itself fail assertRaises.
                        pass
            start.assert_not_called();self.assertTrue((root/'metadata').is_dir())
        with tempfile.TemporaryDirectory() as directory,patch.object(subject,'guard',side_effect=subject.ownership.OwnershipError('guard')),patch.object(subject.subprocess,'Popen') as start:
            with self.assertRaises(subject.ownership.OwnershipError):
                with subject.metadata_proxy(time.monotonic()+5,Path(directory)):
                    # Entering normally would itself fail assertRaises.
                    pass
            start.assert_not_called()

    @unittest.skipUnless(UNIX_SUPPORTED,UNIX_SKIP_REASON)
    def test_actual_owned_proxy_process_is_reaped_and_filters_allow_only_intended_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);binary=root/'kubectl'
            binary.write_text('#!'+sys.executable+'\nimport json,os,socket,sys,time\nfrom pathlib import Path\nPath("args.json").write_text(json.dumps(sys.argv[1:]))\ns=socket.socket(socket.AF_UNIX);s.bind("proxy.sock");s.listen(1)\ntime.sleep(30)\n')
            binary.chmod(0o755);pids=[];actual=subject.subprocess.Popen
            def start(*args,**kwargs):
                value=actual(*args,**kwargs);pids.append(value);return value
            def fail_inside_owned_proxy():
                with subject.metadata_proxy(time.monotonic()+5,root) as endpoint:
                    self.assertTrue(endpoint.is_socket());self.assertEqual(endpoint.parent.stat().st_mode&0o777,0o700)
                    args=json.loads((endpoint.parent/'args.json').read_text());(endpoint.parent/'args.json').unlink()
                    pattern=next(x.split('=',1)[1] for x in args if x.startswith('--accept-paths='))
                    for path in subject.SECRET_PATHS:self.assertIsNotNone(re.fullmatch(pattern,path))
                    for ns in subject.NAMES:self.assertIsNotNone(re.fullmatch(pattern,f'/api/v1/namespaces/{ns}/secrets'))
                    self.assertIsNone(re.fullmatch(pattern,'/api/v1/namespaces/other/secrets'))
                    self.assertIsNone(re.fullmatch(pattern,'/api/v1/namespaces/szl-a11oy/secrets/other'))
                    raise ValueError('synthetic-body-failure')
            with patch.dict(os.environ,{'PATH':str(root)+':'+os.environ['PATH']}),patch.object(subject,'guard') as guard,patch.object(subject.subprocess,'Popen',side_effect=start):
                with self.assertRaisesRegex(ValueError,'^synthetic-body-failure$'):
                    fail_inside_owned_proxy()
            self.assertEqual(len(pids),1);self.assertIsNotNone(pids[0].returncode)
            with self.assertRaises(ChildProcessError):os.waitpid(pids[0].pid,os.WNOHANG)
            self.assertFalse((root/'metadata').exists());self.assertEqual(guard.call_count,2)

if __name__=='__main__':unittest.main()
