#!/usr/bin/env python3
"""Prepare one digest-pinned metrics image with ordinary Zarf registry integration."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import time

import yaml

import ci_cluster as ownership
import ci_network as network

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_SOURCE = ROOT / 'configs/ci/metrics-image-zarf.yaml'
MARKER_SOURCE = ROOT / 'configs/ci/metrics-image-marker.yaml'
UDS_SHA = 'ad12917d1bfda029a8db2dace1bb873df6fa331f74b7f1f9edb13db4066e0834'
IMAGE = 'registry.k8s.io/metrics-server/metrics-server:v0.8.1@sha256:6231fb0a1ffab76c92ab880f51a0d11b290f688373647bcedff85af025dfd8a9'
PACKAGE = 'szl-ci-metrics-image'
NAMESPACE = 'metrics-server'
COMPONENT = 'metrics-image'
MANIFEST = 'metrics-image-marker'
# Pinned Zarf raw-manifest chart naming contract (not a security primitive).
RELEASE = 'zarf-' + hashlib.sha1(f'raw-{PACKAGE}-{COMPONENT}-{MANIFEST}'.encode()).hexdigest()
STATE_SECRET = f'zarf-package-{PACKAGE}'
require = ownership.require
run = network.run
kubectl = network.kubectl


def resource(kind: str, name: str, namespace: str) -> dict:
    return {'kind': kind, 'metadata': {'name': name, 'namespace': namespace}}


def source_contract() -> tuple[dict, dict]:
    package = yaml.safe_load(PACKAGE_SOURCE.read_text())
    marker = yaml.safe_load(MARKER_SOURCE.read_text())
    require(package == {'kind': 'ZarfPackageConfig', 'metadata': {'name': PACKAGE, 'version': '0.1.0',
        'architecture': 'amd64', 'description': 'Pinned metrics image and namespace registry preparation for owned disposable CI'},
        'components': [{'name': COMPONENT, 'required': True, 'images': [IMAGE],
                        'manifests': [{'name': MANIFEST, 'namespace': NAMESPACE, 'files': ['marker.yaml']}]}]},
        'Unexpected metrics image package contents')
    require(marker == {'apiVersion': 'v1', 'kind': 'ConfigMap',
        'metadata': {'name': PACKAGE, 'namespace': NAMESPACE, 'labels': {'szl.dev/ci-metrics-image': 'true'}},
        'data': {'image': IMAGE}}, 'Unexpected metrics image marker')
    return package, marker


def secret_uid(name: str, namespace: str, optional: bool = False) -> str:
    # Metadata projection only. Never fetch credential/state/Helm Secret bodies.
    args = ['get', 'secret', name, '-n', namespace, '-o', 'jsonpath={.metadata.uid}']
    if optional:
        args += ['--ignore-not-found']
    return kubectl(*args).strip()


def pull_secret_metadata(name: str) -> dict | None:
    projection = ('jsonpath={.metadata.uid}{"\\n"}{.type}{"\\n"}'
                  '{.metadata.labels.app\\.kubernetes\\.io/managed-by}{"\\n"}{.metadata.deletionTimestamp}')
    args = ['get', 'secret', name, '-n', NAMESPACE, '-o', projection]
    if name == 'private-git-server':
        args += ['--ignore-not-found']
    output = kubectl(*args)
    if not output and name == 'private-git-server':
        return None
    fields = output.split('\n')
    expected_type = 'kubernetes.io/dockerconfigjson' if name == 'private-registry' else 'Opaque'
    require(len(fields) == 4 and bool(fields[0]) and fields[1:] == [expected_type, 'zarf', ''],
            'Unexpected metrics pull Secret metadata')
    return {'uid': fields[0], 'type': fields[1], 'managed_by': fields[2]}


def preflight(helm: Path) -> None:
    source_contract()
    require(not secret_uid(STATE_SECRET, 'zarf', True), 'Existing metrics image package state')
    for name in ('private-registry', 'private-git-server'):
        require(not secret_uid(name, NAMESPACE, True), 'Existing metrics namespace pull credentials')
    network.absent([resource('ConfigMap', PACKAGE, NAMESPACE)])
    require(json.loads(run(str(helm), 'list', '--all', '--namespace', NAMESPACE, '-o', 'json')) == [],
            'Existing metrics namespace Helm release')


def build(directory: Path) -> dict:
    started = time.monotonic()
    source_contract()
    executable = shutil.which('uds')
    require(bool(executable), 'Pinned UDS CLI missing')
    uds = Path(executable)
    require(uds.is_file() and ownership.digest(uds.read_bytes()) == UDS_SHA, 'UDS CLI binary differs from verified pin')
    source = directory / 'image-package'
    source.mkdir(mode=0o700)
    (source / 'zarf.yaml').write_bytes(PACKAGE_SOURCE.read_bytes())
    (source / 'marker.yaml').write_bytes(MARKER_SOURCE.read_bytes())
    for name in ('cache', 'tmp'):
        (source / name).mkdir(mode=0o700)
    # Local package creation downloads only the declared public digest-pinned
    # image. No actions, credentials, connected mode or cluster deployment.
    run(str(uds), 'zarf', 'package', 'create', str(source), '--confirm', '--output', str(source),
        '--zarf-cache', str(source / 'cache'), '--tmpdir', str(source / 'tmp'),
        '--log-level', 'warn', timeout=300)
    archive = source / f'zarf-package-{PACKAGE}-amd64-0.1.0.tar.zst'
    require(archive.is_file() and not archive.is_symlink() and archive.stat().st_size > 0,
            'Expected metrics image package missing')
    return {'uds': str(uds), 'archive': str(archive), 'archive_sha256': ownership.digest(archive.read_bytes()),
            'package_source_sha256': ownership.digest(PACKAGE_SOURCE.read_bytes()),
            'marker_source_sha256': ownership.digest(MARKER_SOURCE.read_bytes()),
            'create_seconds': round(time.monotonic() - started, 3)}


def registry() -> dict:
    value = json.loads(kubectl('get', 'service', 'zarf-docker-registry', '-n', 'zarf', '-o', 'json'))
    metadata, spec = value['metadata'], value['spec']
    ports = [port for port in spec.get('ports', []) if port.get('nodePort') == 31999]
    require(metadata.get('name') == 'zarf-docker-registry' and metadata.get('namespace') == 'zarf'
            and bool(metadata.get('uid')) and spec.get('type') == 'NodePort'
            and len(ports) == 1 and ports[0].get('protocol', 'TCP') == 'TCP',
            'Unexpected owned Zarf registry Service')
    return {'uid': metadata['uid'], 'spec': spec,
            'runtime_image': '127.0.0.1:31999/metrics-server/metrics-server@' + IMAGE.split('@')[1]}


def prepare(built: dict, helm: Path, namespace_uid: str) -> dict:
    ownership.guard()
    preflight(helm)
    archive = Path(built['archive'])
    require(archive.is_file() and not archive.is_symlink()
            and ownership.digest(archive.read_bytes()) == built['archive_sha256'], 'Metrics image package changed')
    require(ownership.digest(Path(built['uds']).read_bytes()) == UDS_SHA, 'Pinned UDS CLI changed')
    require(bool(namespace_uid), 'Missing created metrics namespace identity')
    namespace = json.loads(kubectl('get', 'namespace', NAMESPACE, '-o', 'json'))
    require(namespace['metadata']['uid'] == namespace_uid and not namespace['metadata'].get('deletionTimestamp'),
            'Metrics namespace replaced/deleting before image preparation')
    registry_state = registry()
    ownership.guard()
    run(built['uds'], 'zarf', 'package', 'deploy', str(archive), '--confirm',
        '--zarf-cache', str(archive.parent / 'cache'), '--tmpdir', str(archive.parent / 'tmp'),
        '--log-level', 'warn', timeout=300)
    ownership.guard()
    namespace = json.loads(kubectl('get', 'namespace', NAMESPACE, '-o', 'json'))
    require(namespace['metadata']['uid'] == namespace_uid and not namespace['metadata'].get('deletionTimestamp'),
            'Metrics namespace replaced/deleting during image preparation')
    marker = json.loads(kubectl('get', 'configmap', PACKAGE, '-n', NAMESPACE, '-o', 'json'))
    require(marker.get('data') == {'image': IMAGE} and bool(marker['metadata'].get('uid'))
            and marker['metadata'].get('labels', {}).get('szl.dev/ci-metrics-image') == 'true',
            'Metrics image marker changed')
    releases = json.loads(run(str(helm), 'list', '--all', '--namespace', NAMESPACE, '-o', 'json'))
    require(len(releases) == 1 and releases[0].get('name') == RELEASE
            and releases[0].get('namespace') == NAMESPACE and releases[0].get('status') == 'deployed',
            'Metrics image preparation release differs')
    credentials = {name: pull_secret_metadata(name)
                   for name in ('private-registry', 'private-git-server')}
    require(bool(credentials['private-registry']), 'Zarf did not prepare metrics pull credentials')
    state_uid = secret_uid(STATE_SECRET, 'zarf')
    require(bool(state_uid), 'Zarf did not record metrics image package')
    require(registry() == registry_state, 'Owned Zarf registry changed during preparation')
    return {'namespace_uid': namespace_uid, 'marker_uid': marker['metadata']['uid'],
            'state_uid': state_uid, 'pull_secrets': credentials, 'registry': registry_state,
            'archive_sha256': built['archive_sha256'], 'uds_sha256': UDS_SHA,
            'package_source_sha256': built['package_source_sha256'],
            'marker_source_sha256': built['marker_source_sha256']}


def verify(recorded: dict) -> str:
    ownership.guard()
    source_contract()
    require(recorded['uds_sha256'] == UDS_SHA
            and recorded['package_source_sha256'] == ownership.digest(PACKAGE_SOURCE.read_bytes())
            and recorded['marker_source_sha256'] == ownership.digest(MARKER_SOURCE.read_bytes()),
            'Metrics image preparation receipt/source changed')
    namespace = json.loads(kubectl('get', 'namespace', NAMESPACE, '-o', 'json'))
    marker = json.loads(kubectl('get', 'configmap', PACKAGE, '-n', NAMESPACE, '-o', 'json'))
    require(bool(recorded['namespace_uid']) and bool(recorded['marker_uid']) and bool(recorded['state_uid'])
            and namespace['metadata']['uid'] == recorded['namespace_uid']
            and not namespace['metadata'].get('deletionTimestamp')
            and marker['metadata']['uid'] == recorded['marker_uid'] and marker.get('data') == {'image': IMAGE},
            'Metrics image preparation objects changed')
    require(secret_uid(STATE_SECRET, 'zarf') == recorded['state_uid'], 'Metrics image package state replaced')
    require(set(recorded['pull_secrets']) == {'private-registry', 'private-git-server'}
            and bool(recorded['pull_secrets']['private-registry']), 'Invalid image credential metadata receipt')
    for name, metadata in recorded['pull_secrets'].items():
        require(pull_secret_metadata(name) == metadata, 'Metrics pull credentials replaced')
    require(registry() == recorded['registry'], 'Metrics registry identity/spec changed')
    ownership.guard()
    return recorded['registry']['runtime_image']
