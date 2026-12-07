"""Offline fault injection for weight copies, managed releases, and shared image activation."""
import copy
import errno
import hashlib
import importlib.util
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'


def load(name):
    spec = importlib.util.spec_from_file_location(name, TOOLS / (name + '.py'))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def critical_package(tmp_path, monkeypatch, request):
    """Actual host producer and relocation; fake executable bytes, no science."""
    from services.remote_execution import critical_runtime as cr, bundle
    from services import nextflow
    version = getattr(getattr(request.node, 'callspec', None), 'params', {}).get('version', '25.10.1')
    host = tmp_path / 'host'
    support = host / 'runtime/releases/one'
    files = {'venv/bin/python': '#!/bin/sh\nprintf "BMS_SUPPORT_OK\\n"\n',
             'base/lib/python3.11/encodings/__init__.py': '# stdlib',
             'venv/lib/python3.11/site-packages/example.py': '# library'}
    for name, data in files.items():
        path = support / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        path.chmod(0o755 if name.endswith('/python') else 0o644)
    (support / 'venv/pyvenv.cfg').write_text('home = ' + str(support / 'base') + '\n')
    (host / 'runtime/current').symlink_to(support)
    launcher = host / 'nextflow'
    launcher.write_text('#!/bin/sh\nset -eu\ntest "$NXF_OFFLINE" = true\n'
        'test -s "$NXF_HOME/framework/$NXF_VER/nextflow-$NXF_VER-one.jar"\n'
        'printf "nextflow version %s\\n" "$NXF_VER"\n')
    launcher.chmod(0o755)
    jar = host / f'nxf/framework/{version}/nextflow-{version}-one.jar'
    jar.parent.mkdir(parents=True)
    jar.write_bytes(b'fixture JAR')
    monkeypatch.setenv('BMS_CM_API_RUNTIME_DIR', str(host / 'runtime'))
    monkeypatch.setenv('NXF_HOME', str(host / 'nxf'))
    monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: str(launcher))
    monkeypatch.setattr(nextflow, 'resolve_nextflow_version', lambda: version)
    proot_fixture = host / 'proot-x86_64-4_8_0'
    proot_fixture.write_bytes(b'fixture PRoot binary')
    proot_fixture.chmod(0o755)
    monkeypatch.setattr(cr, 'resolve_proot_binary', lambda *_a, **_kw: proot_fixture)
    monkeypatch.setattr(bundle, 'current_source_identity', lambda root: ('a' * 40, 'b' * 40))
    requirements = dict(system='Linux', machine='x86_64', java='fixture Java',
                        apptainer='fixture Apptainer', driver='fixture driver')
    worker = tmp_path / 'worker'
    staging = tmp_path / 'staging'
    staging.mkdir()
    manifest, artifacts = cr.project_runtime(str(worker), staging)
    return manifest, artifacts, requirements, worker


def install_critical_fixture(package, monkeypatch):
    manifest, artifacts, requirements, worker = package
    cache, managed = load('bms_artifact_cache'), load('bms_managed_runtime')
    storage = cache.Cache(worker / 'cache/artifacts/v1')
    for entry in artifacts:
        incoming = Path(storage.root) / 'incoming' / entry.sha256
        incoming.write_bytes(entry.source.read_bytes())
        storage.ingest(dict(sha256=entry.sha256, size_bytes=entry.size_bytes), incoming)
    monkeypatch.setattr(managed, 'observed_compatibility', lambda: dict(requirements))
    monkeypatch.setattr(managed, 'qualify_container', lambda *args: dict(
        backend='apptainer', cuda='BMS_CUDA_OK', nextflow='BMS_NEXTFLOW_INTERPRETERS_OK'))
    return managed, cache, worker / 'managed-assets/v1'


def production_release_manifest(count=88037):
    """Production-shaped provider release manifest: weights plus the shared images."""
    from test_artifact_cache import production_weight_rows
    rows = [dict(name='weights/' + row['name'], sha256=row['sha256'],
                 size_bytes=row['size_bytes'], mode=row['mode'])
            for row in production_weight_rows(count)]
    rows.append(dict(name='containers/fold-cp.sif', sha256='7' * 64, size_bytes=10446983168,
                     mode=0o444, kind='runtime_image'))
    rows.append(dict(name='containers/pytorch_frustratometer.sif', sha256='8' * 64, size_bytes=10201653248,
                     mode=0o444, kind='runtime_image'))
    return dict(selection=dict(kind='workflow', model_id='a' * 64),
                source_revision='b' * 40, source_tree='c' * 40, artifacts=rows)


def write_request_document(root, document):
    payload = json.dumps(document, sort_keys=True, separators=(',', ':')).encode()
    directory = root / 'requests'
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(payload).hexdigest()
    path = directory / (digest + '.json')
    path.write_bytes(payload)
    return {'path': str(path), 'sha256': digest}


@pytest.fixture
def tree(tmp_path):
    cache = load('bms_artifact_cache')
    managed = load('bms_managed_runtime')
    root = tmp_path / 'worker/managed-assets/v1'
    storage = cache.Cache(tmp_path / 'worker/cache/artifacts/v1')

    def manifest(data=b'old image', names=('weights/test.sif',)):
        digest = hashlib.sha256(data).hexdigest()
        source = Path(storage.root) / 'incoming' / digest
        source.write_bytes(data)
        row = dict(sha256=digest, size_bytes=len(data))
        storage.ingest(row, source)
        return dict(selection=dict(kind='model', model_id='test'), source_revision='a' * 40,
                    source_tree='b' * 40,
                    artifacts=[dict(row, name=name, mode=0o644) for name in names])

    prior = manifest()
    managed.install(root, prior, managed.boot_id(), cache)
    marker = root / 'active/model-test.json'
    return managed, cache, root, manifest, prior, marker


def test_workflow_manifest_accepts_only_sanitized_selection():
    managed, cache = load('bms_managed_runtime'), load('bms_artifact_cache')
    manifest = dict(selection=dict(kind='workflow', model_id='a' * 64),
                    source_revision='b' * 40, source_tree='c' * 40,
                    artifacts=[dict(name='weights/model.bin', sha256='d' * 64, size_bytes=1, mode=0o444)])
    assert len(managed.validate_manifest(manifest, cache)) == 64
    for selection in (dict(kind='workflow', model_id='model'),
                      dict(kind='workflow', model_id='a' * 64, workflow_request={'sequence': 'PRIVATE'})):
        with pytest.raises(ValueError, match='invalid_selection'):
            managed.validate_manifest(manifest | {'selection': selection}, cache)


def test_critical_projection_install_and_repeat_readback(critical_package, monkeypatch):
    manifest, artifacts, requirements, _ = critical_package
    m, cache, root = install_critical_fixture(critical_package, monkeypatch)
    assert m.observe(root, manifest, cache)['state'] == 'missing'
    installed = m.install(root, manifest, m.boot_id(), cache)
    assert installed['release']['state'] == 'verified'
    assert installed['release']['critical']['observed'] == requirements | dict(
        backend='apptainer', cuda='BMS_CUDA_OK', nextflow='BMS_NEXTFLOW_INTERPRETERS_OK')
    assert m.install(root, manifest, m.boot_id(), cache)['admission']['additional_copy_bytes'] == 0
    release = m.release_path(root, manifest)
    assert str(release / 'support-python/base') in (release / 'support-python/venv/pyvenv.cfg').read_text()
    assert len(artifacts) == len(manifest['artifacts'])
    assert manifest['critical']['schema'] == 'bms.critical-runtime.v2'
    for name in ('bin/bms-nextflow', 'nextflow/container-bin/singularity', 'nextflow/nextflow'):
        assert (release / name).stat().st_mode & 0o111


def test_critical_reboot_keeps_bytes_but_requires_native_reactivation(critical_package, monkeypatch):
    manifest = critical_package[0]
    m, cache, root = install_critical_fixture(critical_package, monkeypatch)
    m.install(root, manifest, m.boot_id(), cache)
    marker = root / 'active/critical_runtime-worker.json'
    prior = marker.read_bytes()
    monkeypatch.setattr(m, 'boot_id', lambda: '00000000-0000-4000-8000-000000000001')
    observed = m.observe(root, manifest, cache)
    assert observed['state'] == 'unverified'
    assert all(row['state'] == 'verified' for row in observed['artifacts'])
    assert marker.read_bytes() == prior


def test_critical_member_damage_never_ready(critical_package, monkeypatch):
    manifest = critical_package[0]
    m, cache, root = install_critical_fixture(critical_package, monkeypatch)
    m.install(root, manifest, m.boot_id(), cache)
    marker = root / 'active/critical_runtime-worker.json'
    prior = marker.read_bytes()
    path = m.release_path(root, manifest) / manifest['critical']['entrypoints']['python']
    path.chmod(0o600)
    path.write_bytes(b'corrupt')
    assert m.observe(root, manifest, cache)['state'] in {'partial', 'corrupt', 'incompatible'}
    with pytest.raises(ValueError, match='active_generation_damaged'):
        m.install(root, manifest, m.boot_id(), cache)
    assert marker.read_bytes() == prior


def test_critical_incompatible_interrupted_preserves_prior(critical_package, monkeypatch):
    manifest, _, requirements, _ = critical_package
    m, cache, root = install_critical_fixture(critical_package, monkeypatch)
    m.install(root, manifest, m.boot_id(), cache)
    marker = root / 'active/critical_runtime-worker.json'
    prior = marker.read_bytes()
    successor = copy.deepcopy(manifest)
    successor['critical']['installation_id'] = 'e' * 64
    monkeypatch.setattr(m, 'observed_compatibility', lambda: requirements | {'machine': 'different'})
    with pytest.raises(ValueError, match='critical_runtime_incompatible'):
        m.install(root, successor, m.boot_id(), cache)
    assert marker.read_bytes() == prior
    monkeypatch.setattr(m, 'observed_compatibility', lambda: dict(requirements))
    publish = m.publish

    def interrupt(path, value, helper):
        if path == marker:
            raise OSError(errno.ENOSPC, 'injected')
        return publish(path, value, helper)

    monkeypatch.setattr(m, 'publish', interrupt)
    with pytest.raises(OSError):
        m.install(root, successor, m.boot_id(), cache)
    assert marker.read_bytes() == prior
    assert m.observe(root, successor, cache)['state'] == 'unverified'
    assert m.observe(root, manifest, cache)['state'] == 'verified'


def test_shared_image_activation_reuses_authoritative_object(tmp_path, monkeypatch):
    cache, m = load('bms_artifact_cache'), load('bms_managed_runtime')
    root = tmp_path / 'worker/managed-assets/v1'
    storage = cache.Cache(tmp_path / 'worker/cache/artifacts/v1')
    data = b'shared SIF'
    row = dict(name='containers/test.sif', sha256=hashlib.sha256(data).hexdigest(),
               size_bytes=len(data), mode=0o644, kind='runtime_image')
    manifest = dict(selection=dict(kind='image', model_id='test'), source_revision='a' * 40,
                    source_tree='b' * 40, artifacts=[row])
    source = Path(storage.root) / 'incoming/image'
    source.write_bytes(data)
    storage.ingest(row, source)
    image = storage.verify_runtime(row)
    before = image.stat()
    monkeypatch.setattr(cache.Cache, '_publish_copy', lambda *a, **kw: pytest.fail('must not copy SIF'))
    for selection in ('image', 'model'):
        result = m.install(root, manifest | {'selection': dict(kind=selection, model_id='test')}, m.boot_id(), cache)
        assert result['release']['state'] == 'verified' and result['admission']['additional_copy_bytes'] == 0
    assert image.stat().st_ino == before.st_ino and list(root.rglob('*.sif')) == []
    legacy = manifest | {'artifacts': [{k: v for k, v in row.items() if k != 'kind'}]}
    with pytest.raises(ValueError, match='legacy_or_invalid_image_storage'):
        m.install(root, legacy, m.boot_id(), cache)
    image.chmod(0o600)
    image.write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='active_generation_damaged'):
        m.install(root, manifest, m.boot_id(), cache)
    assert m.observe(root, manifest, cache)['state'] == 'corrupt'


@pytest.mark.parametrize('failure', ['write', 'active_replace'])
def test_real_syscall_faults_retain_prior_identity(tree, monkeypatch, failure):
    m, cache, root, make, prior, marker = tree
    successor = make(b'new image' * 100)
    for row in successor['artifacts']:
        row['mode'] = 0o555
    before = marker.read_bytes()
    write, replace = os.write, os.replace

    def fail_write(fd, data):
        if not Path('/proc/self/fd/' + str(fd)).resolve().name.startswith('.partial-'):
            return write(fd, data)
        write(fd, data[:3])
        raise OSError(errno.ENOSPC, 'injected')

    def fail_replace(src, dst, **kwargs):
        if dst == marker.name:
            raise OSError(errno.ENOSPC, 'injected')
        return replace(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'write' if failure == 'write' else 'replace',
                      fail_write if failure == 'write' else fail_replace)
        with pytest.raises(OSError) as exc:
            m.install(root, successor, m.boot_id(), cache)
        assert exc.value.errno == errno.ENOSPC
    assert marker.read_bytes() == before
    assert m.observe(root, prior, cache)['state'] == 'verified'
    assert not list(root.rglob('.partial-*')) and not list(root.rglob('.publish-*'))
    assert m.install(root, successor, m.boot_id(), cache)['release']['state'] == 'verified'


def test_abrupt_process_death_before_publication_and_retry(tree):
    m, cache, root, make, prior, marker = tree
    successor = make(b'new image' * 100)
    for row in successor['artifacts']:
        row['mode'] = 0o555
    before = marker.read_bytes()

    def child():
        original = os.write

        def die(fd, data):
            original(fd, data[:7])
            os._exit(91)

        os.write = die
        m.install(root, successor, m.boot_id(), cache)

    process = multiprocessing.get_context('fork').Process(target=child)
    process.start()
    try:
        process.join(10)
        assert process.exitcode == 91
    finally:
        if process.is_alive():
            process.kill()
            process.join(5)
    assert marker.read_bytes() == before
    orphans = list(root.parent.parent.glob('cache/artifacts/v1/objects/modes/*/.partial-*'))
    assert len(orphans) == 1 and orphans[0].read_bytes() == b'new ima'
    assert m.install(root, successor, m.boot_id(), cache)['release']['state'] == 'verified'
    assert not orphans[0].exists()
    assert (root / 'releases' / m.validate_manifest(prior, cache)).exists()


def test_admission_lock_real_competing_process_and_release(tree):
    m, cache, root, make, _, _ = tree
    successor = make(b'new')
    receiver, sender = multiprocessing.Pipe(duplex=False)

    def child():
        try:
            m.install(root, successor, m.boot_id(), cache)
        except BlockingIOError:
            sender.send('busy')
        else:
            sender.send('unexpected success')

    with m.admission_lock(root, cache):
        process = multiprocessing.get_context('fork').Process(target=child)
        process.start()
        try:
            assert receiver.poll(10) and receiver.recv() == 'busy'
            process.join(10)
            assert process.exitcode == 0
        finally:
            if process.is_alive():
                process.kill()
                process.join(5)
            receiver.close()
            sender.close()
    assert m.install(root, successor, m.boot_id(), cache)['release']['state'] == 'verified'


def test_symlink_parent_cannot_redirect_copy(tree, tmp_path):
    m, cache, root, make, _, marker = tree
    successor = make(b'new')
    before = marker.read_bytes()
    release = root / 'releases' / m.validate_manifest(successor, cache)
    release.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    (release / 'weights').symlink_to(outside)
    with pytest.raises(OSError):
        m.install(root, successor, m.boot_id(), cache)
    assert list(outside.iterdir()) == []
    assert marker.read_bytes() == before


def test_request_budget_is_declared_and_not_truncated(tmp_path):
    managed = load('bms_managed_runtime')
    over = json.dumps(dict(action='install', boot_id='0' * 36,
                           manifest={'artifacts': [], 'padding': 'x' * (managed.MAX_REQUEST_BYTES + 1)})).encode()
    result = subprocess.run([sys.executable, str(TOOLS / 'bms_managed_runtime.py'),
                             '--root', str(tmp_path / 'managed-assets/v1'),
                             '--cache-helper', str(TOOLS / 'bms_artifact_cache.py')],
                            input=over, capture_output=True)
    assert result.returncode == 1
    assert json.loads(result.stderr) == {'state': 'failed', 'error': 'request_too_large'}
    assert b'JSONDecodeError' not in result.stderr


def test_production_manifest_is_resolved_by_reference(tmp_path):
    managed, cache = load('bms_managed_runtime'), load('bms_artifact_cache')
    root = tmp_path / 'managed-assets/v1'
    manifest = production_release_manifest()
    assert len(json.dumps(dict(action='admit', manifest=manifest)).encode()) > managed.MAX_REQUEST_BYTES
    reference = write_request_document(root, manifest)
    request = {'action': 'admit', 'manifest': reference, 'boot_id': '0' * 36}
    assert len(json.dumps(request).encode()) < 1024
    resolved = managed.resolve_manifest(request['manifest'], root, cache)
    assert resolved == manifest
    assert managed.validate_manifest(resolved, cache) == reference['sha256']
    assert managed.resolve_manifest(manifest, root, cache) is manifest


@pytest.mark.parametrize('damage, code', [
    ('content', 'document_identity_mismatch'),
    ('outside_root', 'invalid_reference'),
])
def test_request_document_damage_is_refused_by_name(tmp_path, damage, code):
    managed, cache = load('bms_managed_runtime'), load('bms_artifact_cache')
    root = tmp_path / 'managed-assets/v1'
    manifest = production_release_manifest(count=4)
    reference = write_request_document(root, manifest)
    if damage == 'content':
        Path(reference['path']).write_bytes(b'{}')
    else:
        reference = write_request_document(tmp_path / 'elsewhere', manifest)
    with pytest.raises(managed.RequestBudgetError) as error:
        managed.resolve_manifest(reference, root, cache)
    assert error.value.code == code
    assert error.value.code in managed.REQUEST_CODES


def test_normalize_nextflow_launcher_strips_dist_payload(tmp_path):
    from services.remote_execution.critical_runtime import _normalize_nextflow_launcher

    thin_src = tmp_path / 'thin_nf'
    thin_src.write_bytes(b'#!/usr/bin/env bash\nNXF_PACK=one\necho "$NXF_VER"\n')
    assert _normalize_nextflow_launcher(thin_src, tmp_path / 'stage1') == thin_src

    dist_src = tmp_path / 'dist_nf'
    header = b'#!/usr/bin/env bash\nNXF_VER=${NXF_VER:-25.10.1}\nNXF_PACK=dist\necho "$NXF_VER"\n'
    dist_src.write_bytes(header + b'PK\x03\x04FAKE_EMBEDDED_JAR_PAYLOAD')
    normalized = _normalize_nextflow_launcher(dist_src, tmp_path / 'stage2')
    assert normalized != dist_src
    content = normalized.read_bytes()
    assert b'PK\x03\x04' not in content
    assert b'\nNXF_PACK=one\n' in content
    assert b'\nNXF_PACK=dist\n' not in content
    assert normalized.stat().st_mode & 0o111 == 0o111


def test_resolve_proot_binary_cache_and_pin_enforcement(tmp_path, monkeypatch):
    from services.remote_execution import critical_runtime as cr

    repo_root = Path(__file__).resolve().parents[3]
    assert not (repo_root / 'containers/transport/proot/proot-x86_64-4_8_0').exists()

    # Synthetic repo with pinned bytes verifies XDG cache, data_root cache, BMS_PROOT_BINARY, and rejections.
    payload = b'pinned-proot-test-payload'
    digest = hashlib.sha256(payload).hexdigest()
    fake_repo = tmp_path / 'repo'
    pins_dir = fake_repo / 'containers/transport/proot'
    pins_dir.mkdir(parents=True)
    (pins_dir / 'pins.json').write_text(json.dumps({'artifact_sha256': digest, 'artifact_size': len(payload)}))

    xdg = tmp_path / 'xdg'
    data_root = tmp_path / 'data'
    monkeypatch.delenv('BMS_PROOT_BINARY', raising=False)
    monkeypatch.setenv('XDG_DATA_HOME', str(xdg))

    with pytest.raises(cr.CriticalRuntimeBlocked, match='build it with python3 containers/transport/proot/build.py'):
        cr.resolve_proot_binary(fake_repo, data_root)

    data_cached = data_root / 'runtime/proot' / digest / 'proot-x86_64-4_8_0'
    data_cached.parent.mkdir(parents=True)
    data_cached.write_bytes(b'wrong bytes')
    with pytest.raises(cr.CriticalRuntimeBlocked, match='Pinned PRoot binary is unavailable'):
        cr.resolve_proot_binary(fake_repo, data_root)

    data_cached.write_bytes(payload)
    assert cr.resolve_proot_binary(fake_repo, data_root) == data_cached.resolve()

    xdg_cached = xdg / 'biomodstack/runtime/proot' / digest / 'proot-x86_64-4_8_0'
    xdg_cached.parent.mkdir(parents=True)
    xdg_cached.write_bytes(payload)
    assert cr.resolve_proot_binary(fake_repo, data_root) == xdg_cached.resolve()

    override = tmp_path / 'override-proot'
    override.write_bytes(b'corrupted')
    monkeypatch.setenv('BMS_PROOT_BINARY', str(override))
    with pytest.raises(cr.CriticalRuntimeBlocked, match='does not match pinned PRoot checksum'):
        cr.resolve_proot_binary(fake_repo, data_root)

    override.write_bytes(payload)
    assert cr.resolve_proot_binary(fake_repo, data_root) == override.resolve()
