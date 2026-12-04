"""Shared userspace command boundary, independent of live science/SSH."""
import importlib.util
import os
import stat
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('bms_userspace_driver_tests', ROOT / 'platform/api/tools/bms_container.py')
driver = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = driver
spec.loader.exec_module(driver)


def test_preparation_and_execution_share_the_sif_extractor():
    assert driver.extract_sif is driver.views.extract_sif
    assert driver.sif_partition_offset is driver.views.sif_partition_offset


def test_execution_flags_preserve_scientific_arguments(tmp_path):
    value = driver.parse_exec(['--nv', '--writable-tmpfs', '--cleanenv', '--no-home',
        '--bind', f'{tmp_path}:/bms/input:ro', '--env', 'CUDA_VISIBLE_DEVICES=0,1,OMP_NUM_THREADS=2',
        '--pwd', '/bms/input', '/image.sif', 'python', '-c', 'print(17)'])
    assert value.command == ['python', '-c', 'print(17)']
    assert value.gpu and value.writable and value.cleanenv and value.no_home
    assert value.environment == {'CUDA_VISIBLE_DEVICES': '0,1', 'OMP_NUM_THREADS': '2'}
    assert value.binds == [(str(tmp_path), '/bms/input', 'ro')]
    assert value.cwd == '/bms/input'


@pytest.mark.parametrize('option', ['--pid', '--net', '--network', '--writable', '--no-mount', '--oci', '--userns', '--disable-cache', '--fake'])
def test_removed_or_unknown_contracts_are_not_silently_ignored(option):
    with pytest.raises(ValueError, match='unsupported userspace'):
        driver.parse_exec([option, '/image.sif', 'true'])


def test_containall_maps_to_contain_cleanenv_and_no_home():
    parsed = driver.parse_exec(['--containall', '--bind', '/host/dir:/guest:ro', '/image.sif', 'true'])
    assert parsed.contain is True
    assert parsed.cleanenv is True
    assert parsed.no_home is True
    assert parsed.binds == [('/host/dir', '/guest', 'ro')]
    contain_only = driver.parse_exec(['--contain', '/image.sif', 'true'])
    assert contain_only.contain is True
    assert contain_only.cleanenv is False
    assert contain_only.no_home is False


@pytest.mark.parametrize('binding', ['/host:relative:ro', '/host:/data:bad', '/host:/../data:rw', ':/data'])
def test_unsafe_bind_rejected(binding):
    with pytest.raises(ValueError):
        driver.parse_exec(['--bind', binding, '/image.sif', 'true'])


def test_removed_shell_entrypoint_cannot_run_on_host():
    with pytest.raises(ValueError, match='expected exec'):
        driver.main(['task-shell', 'obsolete', '-ue', '.command.sh'])


def test_nextflow_bridge_restores_environment_and_does_not_shadow_apptainer(tmp_path, monkeypatch):
    path = ROOT/'platform/api/tools/bms_nextflow_singularity.py'
    spec = importlib.util.spec_from_file_location('nextflow_bridge', path)
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    private = tmp_path/'release/nextflow/container-bin'
    monkeypatch.setattr(bridge, '__file__', str(private/'singularity'))
    monkeypatch.setenv('PATH', str(private) + ':/usr/bin:/bin')
    monkeypatch.setenv('SINGULARITYENV_BMS_UDOCKER', '/trusted/udocker')
    monkeypatch.setenv('SINGULARITYENV_PATH', str(private) + ':/usr/bin:/bin')
    monkeypatch.setenv('SINGULARITYENV_LD_LIBRARY_PATH', '/host/libraries')
    monkeypatch.setenv('SINGULARITYENV_EXPLICIT', 'container-override')
    monkeypatch.setenv('SINGULARITYENV_BMS_NEXTFLOW_EXPLICIT_ENV', '["SINGULARITYENV_EXPLICIT"]')
    class Executed(Exception): pass
    def execute(path, argv, env):
        assert path == str(tmp_path/'release/bin/bms-container')
        assert argv == ['bms-container', 'exec', '--no-home', '/image.sif', '/usr/bin/env', 'python3', '.command.sh']
        assert env['PATH'] == '/usr/bin:/bin'
        assert env['BMS_UDOCKER'] == '/trusted/udocker'
        assert env['LD_LIBRARY_PATH'] == '/host/libraries'
        assert 'SINGULARITYENV_LD_LIBRARY_PATH' not in env
        assert 'SINGULARITYENV_PATH' not in env
        assert env['SINGULARITYENV_EXPLICIT'] == 'container-override'
        raise Executed
    monkeypatch.setattr(bridge.os, 'execve', execute)
    with pytest.raises(Executed):
        bridge.main(['exec', '--no-home', '/image.sif', '/usr/bin/env', 'python3', '.command.sh'])
    for command in (['pull', 'image'], ['version'], ['sif', 'list'], ['run', 'image']):
        with pytest.raises(ValueError, match='no image acquisition'):
            bridge.main(command)



def test_snapshot_detects_content_and_membership_mutation(tmp_path):
    (tmp_path / 'input').write_text('original')
    initial = driver.snapshot(tmp_path)
    (tmp_path / 'input').write_text('modified')
    assert driver.snapshot(tmp_path) != initial
    current = driver.snapshot(tmp_path)
    (tmp_path / 'extra').write_text('new')
    assert driver.snapshot(tmp_path) != current


def test_image_downloads_not_disguised_as_execution(tmp_path):
    with pytest.raises(ValueError, match='published local image'):
        driver.canonical_image('docker://python:latest', tmp_path)


def test_input_projection_preserves_bytes_modes_and_symlinks(tmp_path, monkeypatch):
    source, target = tmp_path / 'source', tmp_path / 'target'
    (source / 'nested').mkdir(parents=True)
    item = source / 'nested' / 'payload'
    item.write_bytes(b'input bytes')
    item.chmod(0o755)
    (source / 'alias').symlink_to('nested/payload')
    source.chmod(0o555)
    (source / 'nested').chmod(0o555)
    before = driver.snapshot(source)
    cloned = []
    def clone(out, operation, fd):
        assert operation == driver.views.FICLONE
        cloned.append(os.fstat(fd).st_ino)
        os.write(out, os.pread(fd, os.fstat(fd).st_size, 0))
    monkeypatch.setattr(driver.fcntl, 'ioctl', clone)
    images = []
    try:
        driver.copy_input(source, target, '/input', images)
        assert cloned == [item.stat().st_ino]
        assert not images
        assert driver.snapshot(source) == before
        assert (target / 'nested/payload').read_bytes() == b'input bytes'
        assert stat.S_IMODE((target / 'nested/payload').stat().st_mode) == 0o755
        assert os.readlink(target / 'alias') == 'nested/payload'
        assert stat.S_IMODE(target.stat().st_mode) == 0o555
        (target / 'nested/payload').write_bytes(b'private edit')
        assert item.read_bytes() == b'input bytes'
    finally:
        for node in [source, source / 'nested', target, target / 'nested']:
            if node.exists():
                node.chmod(0o755)


@pytest.mark.parametrize('mutation', ['replace_file', 'replace_directory', 'write_restore'])
def test_input_projection_rejects_inflight_mutation(tmp_path, monkeypatch, mutation):
    source, target = tmp_path / 'source', tmp_path / 'target'
    source.mkdir()
    item = source / 'payload'
    item.write_bytes(b'input bytes')
    def mutate(out, operation, fd):
        os.write(out, os.pread(fd, os.fstat(fd).st_size, 0))
        if mutation == 'replace_directory':
            source.rename(tmp_path / 'old-source')
            source.symlink_to(tmp_path / 'old-source', target_is_directory=True)
        elif mutation == 'replace_file':
            item.rename(source / 'old-payload')
            item.symlink_to('old-payload')
        else:
            info, content = item.stat(), item.read_bytes()
            item.write_bytes(b'X' * len(content))
            item.write_bytes(content)
            os.utime(item, ns=(info.st_atime_ns, info.st_mtime_ns))
    monkeypatch.setattr(driver.fcntl, 'ioctl', mutate)
    with pytest.raises((OSError, RuntimeError, ValueError)):
        driver.copy_input(source, target, '/input', [])


def test_input_projection_unknown_fault_does_not_fallback(tmp_path, monkeypatch):
    source = tmp_path / 'input'
    source.write_bytes(b'unchanged')
    def fail(*args):
        raise OSError('CoW unsupported')
    monkeypatch.setattr(driver.fcntl, 'ioctl', fail)
    with pytest.raises(OSError, match='CoW unsupported'):
        driver.copy_input(source, tmp_path / 'output', '/input', [])
    assert source.read_bytes() == b'unchanged'


def test_input_snapshot_no_per_file_ancestor_reopening(tmp_path, monkeypatch):
    (tmp_path / 'nested').mkdir()
    for index in range(30):
        (tmp_path / 'nested' / str(index)).write_text('small file')
    original, calls = os.open, []
    def counted(path, flags, *args, **kwargs):
        if flags & os.O_DIRECTORY:
            calls.append(path)
        return original(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, 'open', counted)
    assert len(driver.snapshot(tmp_path)) == 32
    # Two ancestry checks plus the actual directories, not per-file traversal.
    assert len(calls) <= 2 * len(tmp_path.parts) + 2


def test_remapped_ro_sif_bind_exposes_real_bytes_and_sha256_at_guest_target(tmp_path, monkeypatch):
    import hashlib
    store = tmp_path / 'store'
    payload = b'REAL-CANONICAL-DORADO-SIF-PAYLOAD-' * 64
    digest = hashlib.sha256(payload).hexdigest()
    obj_dir = store / 'objects' / 'sha256' / digest
    obj_dir.mkdir(parents=True)
    sif = obj_dir / 'runtime.sif'
    sif.write_bytes(payload)
    sif.chmod(0o400)
    obj_dir.chmod(0o500)
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(store))

    alias_dir = tmp_path / 'containers'
    alias_dir.mkdir()
    dorado_alias = alias_dir / 'dorado.sif'
    dorado_alias.symlink_to(sif)

    inputs = tmp_path / 'inputs'
    inputs.mkdir()
    direct_images = []
    try:
        volumes, guarded = driver.project_bindings(
            [
                (str(dorado_alias), '/runtime/dorado.sif', 'ro'),
                (str(sif), '/opt/bms-md-engine-runtime.sif', 'ro'),
            ],
            inputs,
            direct_images,
        )
        direct_set = set(direct_images)
        effective = [pair for pair in volumes if pair not in direct_set] + direct_images
        mapped = {guest: Path(host) for host, guest in effective}

        assert mapped['/runtime/dorado.sif'] == sif
        assert mapped['/opt/bms-md-engine-runtime.sif'] == sif
        assert mapped[str(sif)] == sif
        assert mapped['/runtime/dorado.sif'].read_bytes() == payload
        assert hashlib.sha256(mapped['/runtime/dorado.sif'].read_bytes()).hexdigest() == digest
        # No 0-byte stub may be bound to either remapped guest target.
        for host, guest in effective:
            if guest in {'/runtime/dorado.sif', '/opt/bms-md-engine-runtime.sif'}:
                assert Path(host).stat().st_size == len(payload)
                assert hashlib.sha256(Path(host).read_bytes()).hexdigest() == digest
        # Postcheck snapshots must remain valid when the SIF is read-only.
        for source, before, projected, original_view in guarded:
            assert driver.snapshot(source) == before
            if original_view is not None:
                assert driver.snapshot(projected) == original_view
    finally:
        obj_dir.chmod(0o755)
        sif.chmod(0o644)


def test_managed_wf_clone_img_accepted_cached_by_sha256_and_guards_untrusted(tmp_path, monkeypatch):
    import hashlib
    store = tmp_path / 'worker/cache/runtime-images'
    store.mkdir(parents=True)
    workspace = tmp_path / 'worker/container-workspaces'
    remote_root = tmp_path / 'worker'
    img_dir = remote_root / 'attempts/attempt-1/materialized/runtime/containers/ngs/wf-clone-validation/images'
    img_dir.mkdir(parents=True)
    img_bytes = b'WF-CLONE-IMG-FIXTURE-CONTENT'
    digest = hashlib.sha256(img_bytes).hexdigest()
    img = img_dir / 'medaka-2.2.2.img'
    img.write_bytes(img_bytes)
    img.chmod(0o444)

    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(store))
    monkeypatch.setenv('BMS_CONTAINER_WORK_ROOT', str(workspace))
    monkeypatch.setenv('BMS_REMOTE_ROOT', str(remote_root))
    monkeypatch.delenv('BMS_MANAGED_RUNTIME_ROOT', raising=False)
    monkeypatch.delenv('BMS_CONTAINER_DIR', raising=False)

    # 1. Valid read-only managed .img inside BMS_REMOTE_ROOT is accepted and keyed by SHA-256.
    resolved_path, observed_digest = driver.canonical_image(str(img), store)
    assert resolved_path == img
    assert observed_digest == digest

    # 2. Writable .img must be rejected.
    img.chmod(0o644)
    with pytest.raises(ValueError, match='read-only'):
        driver.canonical_image(str(img), store)
    img.chmod(0o444)

    # 3. Symlink .img (leaf or ancestor) must be rejected.
    symlink_leaf = img_dir / 'linked.img'
    symlink_leaf.symlink_to(img)
    with pytest.raises(ValueError, match='symlink'):
        driver.canonical_image(str(symlink_leaf), store)
    symlink_leaf.unlink()

    outside_dir = tmp_path / 'outside'
    outside_dir.mkdir()
    outside_img = outside_dir / 'untrusted.img'
    outside_img.write_bytes(img_bytes)
    outside_img.chmod(0o444)
    with pytest.raises(ValueError, match='canonical published SIF'):
        driver.canonical_image(str(outside_img), store)

    # 4. .img inside remote_root but NOT under containers/ngs/wf-clone-validation/.../images/ must be rejected.
    sneaky = remote_root / 'attempts/attempt-1/work/sneaky.img'
    sneaky.parent.mkdir(parents=True)
    sneaky.write_bytes(img_bytes)
    sneaky.chmod(0o444)
    with pytest.raises(ValueError, match='canonical published SIF'):
        driver.canonical_image(str(sneaky), store)

    # 5. End-to-end execute() extracts once into <store>/managed-img-views/.rootfs-<sha256> and reuses cache.
    extractions = []
    def fake_extract(image_fd, destination):
        extractions.append(os.fstat(image_fd).st_ino)
        (destination / 'bin').mkdir(parents=True)
        (destination / 'etc').mkdir(parents=True)
        (destination / 'bin/bash').write_bytes(b'#!/bin/sh\n')
        (destination / 'bin/bash').chmod(0o755)
        (destination / 'etc/passwd').write_text('root:x:0:0:root:/root:/bin/bash\n')
        (destination / 'etc/group').write_text('root:x:0:\n')

    launcher = tmp_path / 'udocker'
    launcher.write_text('#!/bin/sh\nexit 0\n')
    launcher.chmod(0o755)
    monkeypatch.setenv('BMS_UDOCKER', str(launcher))
    monkeypatch.delenv('BMS_SHARED_WEIGHTS_ROOT', raising=False)
    monkeypatch.setattr(driver, 'extract_sif', fake_extract)
    monkeypatch.setattr(driver, 'host_system_bindings', lambda _: [])
    monkeypatch.chdir(tmp_path)

    launched_commands = []
    def fake_run_owned(command, environment, pass_fds, identity):
        launched_commands.append(command)
        return 0
    monkeypatch.setattr(driver, 'run_owned', fake_run_owned)

    invocation = driver.Invocation(str(img), ['medaka', '--version'])
    assert driver.execute(invocation, {}) == 0
    assert len(extractions) == 1
    assert (store / 'managed-img-views' / ('.rootfs-' + digest) / 'rootfs/bin/bash').is_file()

    # Second attempt staging the same bytes at a new path must hit the SHA-256 rootfs cache without re-extracting.
    img2_dir = remote_root / 'attempts/attempt-2/materialized/runtime/containers/ngs/wf-clone-validation/images'
    img2_dir.mkdir(parents=True)
    img2 = img2_dir / 'medaka-2.2.2.img'
    img2.write_bytes(img_bytes)
    img2.chmod(0o444)
    assert driver.execute(driver.Invocation(str(img2), ['medaka', '--version']), {}) == 0
    assert len(extractions) == 1
    assert len(launched_commands) == 2


def test_execute_remapped_ro_sif_binds_real_file_not_zero_byte_stub(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import hashlib

    store = tmp_path / 'store'
    payload = b'DORADO-MD-CANONICAL-SIF-BYTES' * 128
    digest = hashlib.sha256(payload).hexdigest()
    obj_dir = store / 'objects' / 'sha256' / digest
    obj_dir.mkdir(parents=True)
    sif = obj_dir / 'runtime.sif'
    sif.write_bytes(payload)
    sif.chmod(0o400)
    obj_dir.chmod(0o500)

    rootfs = tmp_path / 'private/rootfs'
    rootfs.mkdir(parents=True)
    launcher = tmp_path / 'udocker'
    launcher.write_text('#!/bin/sh\nexit 0\n')
    launcher.chmod(0o755)

    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(store))
    monkeypatch.setenv('BMS_CONTAINER_WORK_ROOT', str(tmp_path / 'work'))
    monkeypatch.setenv('BMS_UDOCKER', str(launcher))
    monkeypatch.delenv('BMS_SHARED_WEIGHTS_ROOT', raising=False)
    monkeypatch.chdir(tmp_path)

    @contextmanager
    def fake_view(*args, shared_files=None):
        yield {'rootfs': rootfs, 'image_fd': 0}

    monkeypatch.setattr(driver.views, 'private_image_view', fake_view)
    monkeypatch.setattr(driver, 'host_system_bindings', lambda _: [])

    captured_commands = []
    monkeypatch.setattr(driver, 'run_owned', lambda cmd, *_: (captured_commands.append(list(cmd)), 0)[1])

    try:
        invocation = driver.Invocation(
            str(sif),
            ['sha256sum', '/runtime/dorado.sif', '/opt/bms-md-engine-runtime.sif'],
            binds=[
                (str(sif), '/runtime/dorado.sif', 'ro'),
                (str(sif), '/opt/bms-md-engine-runtime.sif', 'ro'),
            ],
        )
        assert driver.execute(invocation, {}) == 0
        assert len(captured_commands) == 1
        volumes = [
            token.removeprefix('--volume=')
            for token in captured_commands[0]
            if token.startswith('--volume=')
        ]
        by_guest = {entry.rsplit(':', 1)[1]: entry.rsplit(':', 1)[0] for entry in volumes}
        assert by_guest['/runtime/dorado.sif'] == str(sif)
        assert by_guest['/opt/bms-md-engine-runtime.sif'] == str(sif)
        assert Path(by_guest['/runtime/dorado.sif']).stat().st_size == len(payload)
        assert hashlib.sha256(Path(by_guest['/runtime/dorado.sif']).read_bytes()).hexdigest() == digest
        for entry in volumes:
            host, guest = entry.rsplit(':', 1)
            if guest in ('/runtime/dorado.sif', '/opt/bms-md-engine-runtime.sif'):
                assert host == str(sif)
    finally:
        obj_dir.chmod(0o755)
        sif.chmod(0o644)


def test_managed_img_accepted_under_bms_container_dir_and_managed_runtime_root(tmp_path, monkeypatch):
    import hashlib

    store = tmp_path / 'store'
    store.mkdir()
    img_bytes = b'WF-CLONE-VALIDATION-IMG-BYTES'
    digest = hashlib.sha256(img_bytes).hexdigest()

    container_dir = tmp_path / 'containers'
    img_a = container_dir / 'ngs/wf-clone-validation/v1.8.4-bms.3/images/plannotate.img'
    img_a.parent.mkdir(parents=True)
    img_a.write_bytes(img_bytes)
    img_a.chmod(0o444)

    monkeypatch.delenv('BMS_REMOTE_ROOT', raising=False)
    monkeypatch.delenv('BMS_MANAGED_RUNTIME_ROOT', raising=False)
    monkeypatch.setenv('BMS_CONTAINER_DIR', str(container_dir))
    assert driver.canonical_image(str(img_a), store) == (img_a, digest)

    managed_root = tmp_path / 'managed-runtime'
    img_b = managed_root / 'containers/ngs/wf-clone-validation/images/wf-common.img'
    img_b.parent.mkdir(parents=True)
    img_b.write_bytes(img_bytes)
    img_b.chmod(0o444)

    monkeypatch.delenv('BMS_CONTAINER_DIR', raising=False)
    monkeypatch.setenv('BMS_MANAGED_RUNTIME_ROOT', str(managed_root))
    assert driver.canonical_image(str(img_b), store) == (img_b, digest)

    real_dir = tmp_path / 'real-images'
    real_dir.mkdir()
    real_img = real_dir / 'evil.img'
    real_img.write_bytes(img_bytes)
    real_img.chmod(0o444)
    linked_root = tmp_path / 'managed-symlink'
    linked_parent = linked_root / 'containers/ngs/wf-clone-validation'
    linked_parent.mkdir(parents=True)
    (linked_parent / 'images').symlink_to(real_dir)
    monkeypatch.setenv('BMS_MANAGED_RUNTIME_ROOT', str(linked_root))
    with pytest.raises(ValueError, match='symlink'):
        driver.canonical_image(str(linked_parent / 'images/evil.img'), store)


def test_containall_execute_skips_host_cwd_automount_and_uses_root_workdir(tmp_path, monkeypatch):
    from contextlib import contextmanager

    rootfs = tmp_path / 'private/rootfs'
    rootfs.mkdir(parents=True)
    launcher = tmp_path / 'udocker'
    launcher.write_text('#!/bin/sh\nexit 0\n')
    launcher.chmod(0o755)
    bind_dir = tmp_path / 'bundle'
    bind_dir.mkdir()
    (bind_dir / 'tool').write_text('ok')

    host_cwd = tmp_path / 'host-cwd'
    host_cwd.mkdir()
    monkeypatch.chdir(host_cwd)
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(tmp_path / 'store'))
    monkeypatch.setenv('BMS_CONTAINER_WORK_ROOT', str(tmp_path / 'work'))
    monkeypatch.setenv('BMS_UDOCKER', str(launcher))
    monkeypatch.delenv('BMS_SHARED_WEIGHTS_ROOT', raising=False)
    monkeypatch.setattr(driver, 'canonical_image', lambda *_: (tmp_path / 'image', 'a' * 64))

    @contextmanager
    def fake_view(*args, shared_files=None):
        yield {'rootfs': rootfs, 'image_fd': 0}

    monkeypatch.setattr(driver.views, 'private_image_view', fake_view)
    monkeypatch.setattr(driver, 'host_system_bindings', lambda _: [])

    commands = []
    monkeypatch.setattr(driver, 'run_owned', lambda cmd, *_: (commands.append(list(cmd)), 0)[1])

    inv = driver.parse_exec(['--cleanenv', '--containall', '--bind', f'{bind_dir}:/bms-geometry:ro', '/img.sif', '/bms-geometry/tool'])
    assert driver.execute(inv, {}) == 0
    cmd = commands[0]
    assert '--workdir=/' in cmd
    assert '--hostenv' not in cmd
    assert not any(tok.endswith(':' + str(host_cwd)) for tok in cmd if tok.startswith('--volume='))


def test_execute_skips_dangling_cwd_sentinel_symlinks_and_mounts_live_targets(tmp_path, monkeypatch):
    from contextlib import contextmanager

    rootfs = tmp_path / 'private/rootfs'
    rootfs.mkdir(parents=True)
    launcher = tmp_path / 'udocker'
    launcher.write_text('#!/bin/sh\nexit 0\n')
    launcher.chmod(0o755)

    staged_inputs = tmp_path / 'bundle/inputs/item'
    staged_inputs.mkdir(parents=True)
    live_pdb = staged_inputs / 'complex.pdb'
    live_pdb.write_text('ATOM\n')

    existing_sentinel_dir = tmp_path / 'existing-lib'
    existing_sentinel_dir.mkdir()
    missing_sentinel_dir = tmp_path / 'missing-lib'

    host_cwd = tmp_path / 'task-work'
    host_cwd.mkdir()
    (host_cwd / 'complex.pdb').symlink_to(live_pdb)
    (host_cwd / 'NO_MSA').symlink_to(missing_sentinel_dir / 'NO_MSA')
    (host_cwd / 'NO_TARGET_PDB').symlink_to(existing_sentinel_dir / 'NO_TARGET_PDB')

    monkeypatch.chdir(host_cwd)
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(tmp_path / 'store'))
    monkeypatch.setenv('BMS_CONTAINER_WORK_ROOT', str(tmp_path / 'work'))
    monkeypatch.setenv('BMS_UDOCKER', str(launcher))
    monkeypatch.delenv('BMS_SHARED_WEIGHTS_ROOT', raising=False)
    monkeypatch.setattr(driver, 'canonical_image', lambda *_: (tmp_path / 'image', 'a' * 64))

    @contextmanager
    def fake_view(*args, shared_files=None):
        yield {'rootfs': rootfs, 'image_fd': 0}

    monkeypatch.setattr(driver.views, 'private_image_view', fake_view)
    monkeypatch.setattr(driver, 'host_system_bindings', lambda _: [])

    commands = []
    monkeypatch.setattr(driver, 'run_owned', lambda cmd, *_: (commands.append(list(cmd)), 0)[1])

    inv = driver.parse_exec(['/img.sif', '/bin/true'])
    assert driver.execute(inv, {}) == 0
    cmd = commands[0]
    volumes = [tok for tok in cmd if tok.startswith('--volume=')]
    assert f'--volume={host_cwd}:{host_cwd}' in volumes
    assert f'--volume={staged_inputs}:{staged_inputs}' in volumes
    assert not any(str(existing_sentinel_dir) in tok for tok in volumes)
    assert not any(str(missing_sentinel_dir) in tok for tok in volumes)
