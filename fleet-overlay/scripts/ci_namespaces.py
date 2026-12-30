#!/usr/bin/env python3
"""Initialize six owned disposable namespaces through ordinary pinned Zarf."""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import time

import yaml
import ci_cluster as ownership

ROOT = Path(__file__).resolve().parents[1]
NAMESPACE_SOURCE = ROOT / 'configs/namespaces.yaml'
APPS = ('a11oy', 'sentra', 'amaru', 'rosie', 'killinchu', 'defensive-control-plane')
NAMES = tuple('szl-' + app for app in APPS)
PACKAGE = 'szl-ci-namespaces'
COMPONENT = 'namespace-registry'
MANIFEST = 'namespace-markers'
RELEASE = 'zarf-' + hashlib.sha1(f'raw-{PACKAGE}-{COMPONENT}-{MANIFEST}'.encode(), usedforsecurity=False).hexdigest()
STATE = 'zarf-package-' + PACKAGE
HELM_STATE = f'sh.helm.release.v1.{RELEASE}.v1'
UDS_SHA = 'ad12917d1bfda029a8db2dace1bb873df6fa331f74b7f1f9edb13db4066e0834'
METADATA_ACCEPT = 'application/json;as=PartialObjectMetadata;g=meta.k8s.io;v=v1'
SECRET_PATHS = frozenset(['/api/v1/namespaces/zarf/secrets/' + STATE,
                         f'/api/v1/namespaces/{NAMES[0]}/secrets/{HELM_STATE}'] +
                        [f'/api/v1/namespaces/{name}/secrets/{secret}' for name in NAMES
                         for secret in ('private-registry', 'private-git-server')])
require = ownership.require

NAMESPACE_ERRORS = (ownership.OwnershipError, OSError, ValueError, KeyError, TypeError, RecursionError,
                    subprocess.TimeoutExpired, http.client.HTTPException, yaml.YAMLError)
PHASES = frozenset({
    'install-build',
    'install-credential-absence',
    'install-deploy',
    'install-helm-absence',
    'install-helm-readback',
    'install-marker-absence',
    'install-marker-readback',
    'install-metadata-session',
    'install-namespace-absence',
    'install-namespace-create',
    'install-predeploy',
    'install-prepare',
    'install-receipt',
    'install-registry-readback',
    'install-state-absence',
    'install-state-readback',
    'verify-artifact',
    'verify-final-guard',
    'verify-helm',
    'verify-markers',
    'verify-metadata-session',
    'verify-namespaces',
    'verify-prepare',
    'verify-registry',
    'verify-state',
})


@contextlib.contextmanager
def phase(label: str):
    """Attach only a fixed phase label; preserve exception types and fail-stop behavior."""
    require(type(label) is str and label in PHASES, 'Unknown namespace prerequisite phase')
    try:
        yield
    except NAMESPACE_ERRORS as error:
        previous = getattr(error, '_namespace_phase', None)
        if type(previous) is not str or previous not in PHASES:
            error._namespace_phase = label
        raise


def remaining(deadline: float, cap: float = 30) -> float:
    value = deadline - time.monotonic()
    require(value > 0, 'Namespace prerequisite deadline exceeded')
    return min(value, cap)


def command(deadline: float, *args: str, cap: float = 30, cwd: Path | None = None) -> str:
    result = ownership.bounded_process(args, timeout=remaining(deadline, cap), cwd=cwd)
    remaining(deadline)
    require(result.returncode == 0, 'Namespace prerequisite command failed')
    return result.stdout


def guard(deadline: float) -> None:
    command(deadline, sys.executable, str(ROOT / 'scripts/ci_cluster.py'), 'guard')


def kubectl(deadline: float, *args: str) -> str:
    guard(deadline)
    try:
        return command(deadline, 'kubectl', f'--request-timeout={remaining(deadline, 15):.3f}s', *args)
    finally:
        guard(deadline)


def strict_json(raw: bytes | str):
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, 'Duplicate namespace evidence key')
            value[key] = item
        return value
    def invalid(_):
        raise ownership.OwnershipError('Nonfinite namespace evidence')
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


def sources() -> tuple[list[dict], dict, list[dict]]:
    namespaces = list(yaml.safe_load_all(NAMESPACE_SOURCE.read_text()))
    expected = [{'apiVersion':'v1', 'kind':'Namespace', 'metadata':{'name':name, 'labels':{
        'istio.io/dataplane-mode':'ambient', 'szl.io/doctrine-version':'v11'}}} for name in NAMES]
    require(namespaces == expected, 'Namespace declarations differ from reviewed source')
    package = {'kind':'ZarfPackageConfig', 'metadata':{'name':PACKAGE, 'version':'0.1.0',
        'architecture':'amd64', 'description':'Ordinary registry initialization for owned disposable Fleet namespaces'},
        'components':[{'name':COMPONENT, 'required':True, 'manifests':[{'name':MANIFEST,
            'namespace':NAMES[0], 'files':['markers.yaml']}]}]}
    markers = [{'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':PACKAGE,'namespace':name,
        'labels':{'szl.dev/ci-namespaces':'true'}},'data':{'scope':'owned-disposable-ci'}} for name in NAMES]
    return namespaces, package, markers


def regular(path: Path, limit: int) -> bytes:
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit,
            'Invalid namespace prerequisite file')
    data = path.read_bytes()
    require(len(data) == info.st_size, 'Namespace prerequisite file changed')
    return data


def paths() -> tuple[Path, Path]:
    name, _, cluster_receipt = ownership.config()
    directory = cluster_receipt.parent / f'{name}.namespaces'
    return directory, directory / 'installed.json'


def namespace_record(value: dict, name: str) -> dict:
    meta = value.get('metadata', {})
    labels = meta.get('labels', {})
    require(value.get('apiVersion') == 'v1' and value.get('kind') == 'Namespace'
            and meta.get('name') == name and isinstance(meta.get('uid'), str) and bool(meta['uid'])
            and not meta.get('deletionTimestamp') and labels.get('istio.io/dataplane-mode') == 'ambient'
            and labels.get('szl.io/doctrine-version') == 'v11' and isinstance(value.get('spec'), dict),
            'Namespace identity or declared labels differ')
    return {'name':name,'uid':meta['uid'],'spec':value['spec']}


def stable_namespaces(deadline: float, records: list[dict], require_active: bool = False) -> None:
    require(len(records) == len(NAMES) and [r.get('name') for r in records] == list(NAMES),
            'Namespace receipt inventory differs')
    for record in records:
        actual = strict_json(kubectl(deadline, 'get', 'namespace', record['name'], '-o', 'json'))
        require(namespace_record(actual, record['name']) == record, 'Namespace replaced or changed')
        if require_active:
            require(isinstance(actual.get('status'), dict) and actual['status'].get('phase') == 'Active',
                    'Owned namespace is not Active')


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float):
        super().__init__('localhost', timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


@contextlib.contextmanager
def metadata_proxy(deadline: float, directory: Path):
    """Use only server-side PartialObjectMetadata; never request Secret bodies."""
    guard(deadline)
    private = directory / 'metadata'
    private.mkdir(mode=0o700)
    endpoint = private / 'proxy.sock'
    process = None
    try:
        process = subprocess.Popen(['kubectl','proxy','--unix-socket=proxy.sock',
            '--accept-hosts=^localhost$', '--accept-paths=^(' + '|'.join(re.escape(path) for path in sorted(SECRET_PATHS | {f'/api/v1/namespaces/{n}/secrets' for n in NAMES})) + ')$',
            '--reject-methods=^(POST|PUT|PATCH|DELETE|CONNECT|TRACE|HEAD|OPTIONS)$'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, cwd=private)
        startup = min(deadline, time.monotonic() + 5)
        while not endpoint.exists():
            remaining(startup)
            require(os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None,
                    'Namespace metadata proxy failed')
            time.sleep(min(0.02, remaining(startup)))
        require(stat.S_ISSOCK(endpoint.lstat().st_mode), 'Namespace metadata endpoint is not a socket')
        yield endpoint
    finally:
        if process is not None:
            ownership.stop_process(process)
        if endpoint.exists():
            endpoint.unlink()
        private.rmdir()
        guard(deadline)


def metadata_request(endpoint: Path, namespace: str, name: str, optional: bool = False) -> dict | None:
    """Child-only HTTP operation; the parent bounds all HTTP parsing with a process deadline."""
    listing = name == '@helm'
    path = (f'/api/v1/namespaces/{namespace}/secrets?labelSelector=owner%3Dhelm&limit=1'
            if listing else f'/api/v1/namespaces/{namespace}/secrets/{name}')
    require((listing and namespace in NAMES) or path in SECRET_PATHS, 'Unexpected namespace metadata path')
    connection = UnixConnection(endpoint, 5)
    try:
        accept = METADATA_ACCEPT.replace('PartialObjectMetadata;', 'PartialObjectMetadataList;') if listing else METADATA_ACCEPT
        connection.request('GET', path, headers={'Accept':accept})
        response = connection.getresponse()
        require(response.status in ((200,404) if optional and not listing else (200,)), 'Namespace metadata request failed')
        require(response.getheader('Content-Type','').split(';')[0] == 'application/json',
                'Namespace metadata content type differs')
        raw = response.read(65537)
        require(len(raw) <= 65536, 'Namespace metadata exceeds bound')
        value = strict_json(raw)
        require(isinstance(value,dict), 'Malformed namespace metadata')
        if response.status == 404:
            require(value.get('kind') == 'Status' and type(value.get('code')) is int and value['code'] == 404
                    and value.get('reason') == 'NotFound', 'Malformed metadata absence response')
            return None
        if listing:
            meta = value.get('metadata',{})
            require(value.get('apiVersion') == 'meta.k8s.io/v1' and value.get('kind') == 'PartialObjectMetadataList'
                    and set(value) <= {'apiVersion','kind','metadata','items'} and 'items' in value and (value['items'] is None or value['items'] == [])
                    and isinstance(meta,dict) and ('continue' not in meta or type(meta['continue']) is str and meta['continue'] == '')
                    and ('remainingItemCount' not in meta or type(meta['remainingItemCount']) is int and meta['remainingItemCount'] == 0),
                    'Existing or unqualified namespace Helm state')
            return {'helm_state_absent':True}
        meta = value.get('metadata', {})
        require(value.get('apiVersion') == 'meta.k8s.io/v1' and value.get('kind') == 'PartialObjectMetadata'
                and set(value) <= {'apiVersion','kind','metadata'} and isinstance(meta,dict)
                and meta.get('namespace') == namespace and meta.get('name') == name
                and isinstance(meta.get('uid'),str) and bool(meta['uid']) and not meta.get('deletionTimestamp')
                and isinstance(meta.get('labels',{}),dict), 'Namespace metadata identity or representation differs')
        # Do not return annotations: even metadata can carry sensitive serialized values.
        return {'name':name,'namespace':namespace,'uid':meta['uid'],
                'managed_by':meta.get('labels',{}).get('app.kubernetes.io/managed-by'),
                **({'helm_labels':{key:meta.get('labels',{}).get(key) for key in ('owner','name','status','version')}}
                   if name == HELM_STATE else {})}
    finally:
        connection.close()


def secret_metadata(deadline: float, endpoint: Path, namespace: str, name: str,
                    optional: bool = False) -> dict | None:
    guard(deadline)
    try:
        result = command(deadline, sys.executable, str(Path(__file__).resolve()), '_metadata',
                         endpoint.name, namespace, name, 'optional' if optional else 'required',
                         cap=5, cwd=endpoint.parent)
        return strict_json(result)
    finally:
        guard(deadline)


def verified_uds() -> str:
    value = shutil.which('uds')
    require(value is not None and ownership.digest(regular(Path(value), 300*1024*1024)) == UDS_SHA,
            'Namespace prerequisite UDS CLI differs from pin')
    return value


def marker_record(deadline: float, marker: dict) -> dict:
    name = marker['metadata']['namespace']
    value = strict_json(kubectl(deadline,'get','configmap',PACKAGE,'-n',name,'-o','json'))
    meta = value.get('metadata', {})
    require(value.get('apiVersion') == 'v1' and value.get('kind') == 'ConfigMap'
            and meta.get('name') == PACKAGE and meta.get('namespace') == name
            and isinstance(meta.get('uid'),str) and bool(meta['uid']) and not meta.get('deletionTimestamp')
            and value.get('data') == marker['data'] and meta.get('labels',{}).get('szl.dev/ci-namespaces') == 'true',
            'Namespace marker differs')
    return {'name':PACKAGE,'namespace':name,'uid':meta['uid'],'data':value['data']}


def verify_artifacts(directory: Path, record: dict) -> None:
    _, package, markers = sources()
    source = directory / 'package'
    require(yaml.safe_load(regular(source/'zarf.yaml',65536)) == package
            and list(yaml.safe_load_all(regular(source/'markers.yaml',65536))) == markers
            and record['namespace_source_sha256'] == ownership.digest(NAMESPACE_SOURCE.read_bytes())
            and all(ownership.digest(regular(source/name,65536)) == record['artifact_sources'][name]
                    for name in ('zarf.yaml','markers.yaml'))
            and ownership.digest(regular(source/f'zarf-package-{PACKAGE}-amd64-0.1.0.tar.zst',4*1024*1024)) == record['archive_sha256'],
            'Namespace prerequisite source or artifact changed')


def install() -> None:
    deadline = time.monotonic() + 300
    with phase('install-prepare'):
        namespaces, package, markers = sources()
        directory, receipt = paths()
        guard(deadline)
        directory.mkdir(mode=0o700)
        source_sha = ownership.digest(NAMESPACE_SOURCE.read_bytes())
        ownership.exclusive_json(directory / 'started.json', {'namespace_source_sha256':source_sha})
        uds = verified_uds()
        source = directory / 'package'
        source.mkdir(mode=0o700)
        for name in ('cache','tmp'):
            (source / name).mkdir(mode=0o700)
        (source / 'zarf.yaml').write_text(yaml.safe_dump(package, sort_keys=False))
        (source / 'markers.yaml').write_text(yaml.safe_dump_all(markers, sort_keys=False))
        artifact_sources = {name:ownership.digest(regular(source / name, 65536)) for name in ('zarf.yaml','markers.yaml')}
    # Offline definition-only creation: no images, actions, secrets, signing bypass or connected mode.
    with phase('install-build'):
        command(deadline, uds, 'zarf','package','create',str(source),'--confirm','--output',str(source),
                '--zarf-cache',str(source/'cache'),'--tmpdir',str(source/'tmp'),'--log-level','warn',cap=60)
        archive = source / f'zarf-package-{PACKAGE}-amd64-0.1.0.tar.zst'
        archive_sha = ownership.digest(regular(archive, 4*1024*1024))
    records = []
    with phase('install-metadata-session'):
        with metadata_proxy(deadline, directory) as endpoint:
            with phase('install-state-absence'):
                require(secret_metadata(deadline, endpoint, 'zarf', STATE, True) is None,
                        'Existing namespace prerequisite package state')
            with phase('install-namespace-absence'):
                for namespace in namespaces:
                    name = namespace['metadata']['name']
                    require(not kubectl(deadline,'get','namespace',name,'--ignore-not-found','-o','json').strip(),
                            'Existing Fleet namespace cannot be adopted')
            # Create exclusively so a raced existing namespace is rejected by the API.
            with phase('install-namespace-create'):
                for namespace in namespaces:
                    name = namespace['metadata']['name']
                    document = directory / f'{name}.json'
                    ownership.exclusive_json(document, namespace)
                    value = strict_json(kubectl(deadline,'create','-f',str(document),'-o','json'))
                    record = namespace_record(value, name)
                    ownership.exclusive_json(directory / f'{name}.created.json', record)
                    records.append(record)
                stable_namespaces(deadline, records)
            with phase('install-credential-absence'):
                for name in NAMES:
                    for secret in ('private-registry','private-git-server'):
                        require(secret_metadata(deadline, endpoint, name, secret, True) is None,
                                'Existing Fleet namespace credentials cannot be adopted')
            with phase('install-helm-absence'):
                for name in NAMES:
                    secret_metadata(deadline, endpoint, name, '@helm')
            with phase('install-marker-absence'):
                for name in NAMES:
                    require(not kubectl(deadline,'get','configmap',PACKAGE,'-n',name,'--ignore-not-found','-o','json').strip(),
                            'Existing namespace marker cannot be adopted')
            with phase('install-predeploy'):
                require(secret_metadata(deadline, endpoint, 'zarf', STATE, True) is None,
                        'Namespace prerequisite package state appeared before deployment')
                sources()
                require(source_sha == ownership.digest(NAMESPACE_SOURCE.read_bytes())
                        and all(ownership.digest(regular(source/name,65536)) == value for name,value in artifact_sources.items())
                        and ownership.digest(regular(archive,4*1024*1024)) == archive_sha
                        and verified_uds() == uds, 'Namespace prerequisite source or artifact changed')
                stable_namespaces(deadline, records)
                guard(deadline)
            with phase('install-deploy'):
                try:
                    command(deadline, uds,'zarf','package','deploy',str(archive),'--confirm','--log-level','warn',cap=180)
                finally:
                    guard(deadline)
            with phase('install-registry-readback'):
                stable_namespaces(deadline, records)
                credentials = []
                for name in NAMES:
                    value = secret_metadata(deadline, endpoint, name, 'private-registry')
                    require(value['managed_by'] == 'zarf', 'Namespace registry metadata is not Zarf managed')
                    credentials.append(value)
            with phase('install-state-readback'):
                state = secret_metadata(deadline, endpoint, 'zarf', STATE)
                require(state['managed_by'] == 'zarf', 'Namespace package state is not Zarf managed')
            with phase('install-helm-readback'):
                helm_state = secret_metadata(deadline, endpoint, NAMES[0], HELM_STATE)
                require(helm_state['helm_labels'] == {'owner':'helm','name':RELEASE,'status':'deployed','version':'1'},
                        'Namespace Helm release state differs')
    with phase('install-marker-readback'):
        marker_records = [marker_record(deadline, marker) for marker in markers]
    with phase('install-receipt'):
        guard(deadline)
        ownership.exclusive_json(receipt, {'version':1,'namespace_source_sha256':source_sha,'archive_sha256':archive_sha,
            'artifact_sources':artifact_sources,'namespaces':records,'registry_metadata':credentials,
            'package_metadata':state,'helm_metadata':helm_state,'markers':marker_records})
        guard(deadline)
    print('Fleet namespaces initialized; registry metadata bound, Pod pulls and Package readiness remain separately required')


def verify(require_active: bool = False) -> None:
    deadline = time.monotonic() + 90
    with phase('verify-prepare'):
        sources()
        directory, receipt = paths()
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
                'Namespace prerequisite directory identity differs')
        record = strict_json(regular(receipt,65536))
        require(record.get('version') == 1 and record.get('namespace_source_sha256') == ownership.digest(NAMESPACE_SOURCE.read_bytes()),
                'Namespace prerequisite source receipt differs')
    with phase('verify-artifact'):
        verify_artifacts(directory, record)
    with phase('verify-namespaces'):
        stable_namespaces(deadline, record['namespaces'], require_active=require_active)
    with phase('verify-markers'):
        require([marker_record(deadline, marker) for marker in sources()[2]] == record['markers'], 'Namespace marker replaced')
    with phase('verify-metadata-session'):
        with metadata_proxy(deadline, directory) as endpoint:
            with phase('verify-state'):
                require(secret_metadata(deadline,endpoint,'zarf',STATE) == record['package_metadata'], 'Namespace package state replaced')
            with phase('verify-helm'):
                require(secret_metadata(deadline,endpoint,NAMES[0],HELM_STATE) == record['helm_metadata'], 'Namespace Helm state replaced')
            with phase('verify-registry'):
                require([secret_metadata(deadline,endpoint,name,'private-registry') for name in NAMES] == record['registry_metadata'],
                        'Namespace registry metadata changed')
    with phase('verify-final-guard'):
        guard(deadline)
    if require_active:
        print('All six owned Fleet namespaces are Active with unchanged receipt identities; workload health remains separate')
    else:
        print('Owned namespace prerequisite identities remain bound; no credential contents read')


def active() -> None:
    """Recheck the original namespace receipt and all six Active phases within 90 seconds."""
    verify(require_active=True)


def main() -> int:
    try:
        if len(sys.argv) == 6 and sys.argv[1] == '_metadata':
            require(sys.argv[2] == 'proxy.sock' and sys.argv[5] in ('optional','required'), 'Unexpected metadata arguments')
            print(json.dumps(metadata_request(Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5] == 'optional')))
            return 0
        require(len(sys.argv) == 2 and sys.argv[1] in ('install','verify','active'), 'Unknown namespace prerequisite action')
        globals()[sys.argv[1]]()
        return 0
    except NAMESPACE_ERRORS as error:
        label = getattr(error, '_namespace_phase', None)
        suffix = f' at phase={label}' if type(label) is str and label in PHASES else ''
        print(f'Namespace prerequisite refused or failed{suffix}; no readiness success claimed', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
