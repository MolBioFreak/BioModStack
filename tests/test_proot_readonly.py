"""Exercise the shipped transport bytes, not a mock of permission emulation."""
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys

import pytest

import importlib.util

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != 'linux' or platform.machine() != 'x86_64',
                              reason='the pinned worker transport is Linux x86_64')


def _proot() -> Path:
    spec = importlib.util.spec_from_file_location('bms_proot_build', ROOT / 'containers/transport/proot/build.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        return module.resolve_proot_binary()
    except FileNotFoundError as exc:
        pytest.skip(f'PRoot binary not pre-built in local runtime cache: {exc}')


def run_guest(code, *args):
    result = subprocess.run([str(_proot()), '-0', '-r', '/', sys.executable, '-B', '-c', code, *map(str, args)],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def identity(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def test_shipped_proot_pin():
    assert hashlib.sha256(_proot().read_bytes()).hexdigest() == 'ec158d179ad55c8984af063c7660d0e7c164d0efc85ca8c5edbb8341837b8c54'


def test_readonly_access_openat2_exec_and_python_script_preserve_identity(tmp_path):
    script = tmp_path / 'report.py'
    script.write_text('#!/usr/bin/env python3\nprint("ok")\n')
    script.chmod(0o555)
    readonly_file = tmp_path / 'readonly.py'
    readonly_file.write_text('print("ok")\n')
    readonly_file.chmod(0o444)
    ro_dir = tmp_path / 'rodir'
    ro_dir.mkdir()
    ro_dir.chmod(0o555)
    before = identity(script), identity(readonly_file), identity(ro_dir)
    try:
        run_guest(
            '''import ctypes, os, struct, subprocess, sys
libc = ctypes.CDLL(None, use_errno=True)
script, ro_file, ro_dir = sys.argv[1], sys.argv[2], sys.argv[3]
for mode in (os.F_OK, os.R_OK, os.X_OK, os.W_OK):
    os.access(ro_file, mode)
assert libc.syscall(21, ro_file.encode(), os.R_OK) == 0
assert libc.syscall(269, -100, ro_file.encode(), os.R_OK) == 0
assert libc.syscall(439, -100, ro_file.encode(), os.R_OK, 0) == 0
how = struct.pack('<QQQ', os.O_RDONLY, 0, 0)
fd = libc.syscall(437, -100, ro_file.encode(), how, len(how))
assert fd >= 0, ctypes.get_errno()
os.close(fd)
os.chdir(ro_dir)
subprocess.run(['/bin/bash', '-c', f'[[ -r "{ro_file}" ]]'], check=True)
subprocess.run([sys.executable, '-B', ro_file], check=True)
subprocess.run([script], check=True)
''',
            script,
            readonly_file,
            ro_dir,
        )
        # Also test direct PRoot launch of an immutable 0555 script (pre-launch CLI resolution).
        direct = subprocess.run([str(_proot()), '-0', '-r', '/', str(script)], text=True, capture_output=True, timeout=30)
        assert direct.returncode == 0, direct.stdout + direct.stderr
        assert before == (identity(script), identity(readonly_file), identity(ro_dir))
    finally:
        ro_dir.chmod(0o700)


@pytest.mark.parametrize('call', ['open', 'openat'])
def test_readonly_open_and_metadata_preserve_file_and_parent(tmp_path, call):
    parent = tmp_path / 'object'
    parent.mkdir()
    image = parent / 'runtime.sif'
    image.write_bytes(b'canonical bytes')
    image.chmod(0o400)
    parent.chmod(0o500)
    before = identity(image), identity(parent)
    try:
        # libc syscall bypasses Python's openat choice to cover both ABI owners.
        code = '''import ctypes,os,sys
assert os.getuid() == os.geteuid() == 0
libc=ctypes.CDLL(None,use_errno=True)
p=sys.argv[1].encode()
for _ in range(3):
 os.stat(p)
 if sys.argv[2]=='open': fd=libc.syscall(2,p,os.O_RDONLY)
 else: fd=libc.syscall(257,-100,p,os.O_RDONLY)
 assert fd>=0,ctypes.get_errno()
 assert os.read(fd,100)==b'canonical bytes'
 os.close(fd)
'''
        run_guest(code, image, call)
        assert before == (identity(image), identity(parent))
    finally:
        parent.chmod(0o700)


@pytest.mark.parametrize('call', ['open', 'openat'])
@pytest.mark.parametrize('mode', [0o400, 0o644])
@pytest.mark.parametrize('absolute', [False, True])
def test_readonly_symlink_resolution_preserves_target_identity(tmp_path, call, mode, absolute):
    blob = tmp_path / 'blob'
    blob.write_bytes(b'checkpoint')
    blob.chmod(mode)
    snapshot = tmp_path / 'snapshot'
    snapshot.mkdir()
    alias = snapshot / 'model.safetensors'
    alias.symlink_to(blob if absolute else '../blob')
    before = identity(blob), identity(tmp_path), identity(snapshot)
    run_guest('''import ctypes,os,sys
libc=ctypes.CDLL(None,use_errno=True)
p=sys.argv[1].encode()
for _ in range(3):
 os.stat(p)
 if sys.argv[2]=='open': fd=libc.syscall(2,p,os.O_RDONLY)
 else: fd=libc.syscall(257,-100,p,os.O_RDONLY)
 assert fd>=0,ctypes.get_errno()
 assert os.read(fd,100)==b'checkpoint'
 os.close(fd)
''', alias, call)
    assert before == (identity(blob), identity(tmp_path), identity(snapshot))


@pytest.mark.parametrize('flags', ['os.O_WRONLY', 'os.O_RDWR', 'os.O_RDONLY|os.O_TRUNC'])
def test_fake_root_mutating_opens_still_work_and_restore_mode(tmp_path, flags):
    image = tmp_path / 'runtime.sif'
    image.write_bytes(b'canonical bytes')
    image.chmod(0o400)
    before = identity(image)
    run_guest(f'''import os,sys
assert os.getuid()==0
fd=os.open(sys.argv[1],{flags})
if not ({flags}) & os.O_TRUNC: os.write(fd,b'X')
os.close(fd)
''', image)
    assert image.stat().st_mode & 0o777 == 0o400
    assert identity(image) != before
    assert image.read_bytes() == (b'' if 'TRUNC' in flags else b'Xanonical bytes')


def test_fake_root_inaccessible_read_and_identity_emulation(tmp_path):
    image = tmp_path / 'inaccessible'
    image.write_bytes(b'x')
    image.chmod(0)
    try:
        run_guest('''import os,sys
assert os.getuid()==os.geteuid()==0
with open(sys.argv[1],'rb') as f: assert f.read()==b'x'
os.setuid(1234)
assert os.getuid()==os.geteuid()==1234
''', image)
        assert image.stat().st_mode & 0o777 == 0
    finally:
        image.chmod(0o600)


def test_real_canonical_attestation_and_same_bytes_mutation_rejection(tmp_path):
    sys.path.insert(0, str(ROOT / 'scripts'))
    from prepare_runtime_image_attestation import create_verified_image_reference
    source = tmp_path / 'source.sif'
    source.write_bytes(b'bounded inert image fixture')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    store = tmp_path / 'store'
    reference, receipt = tmp_path / 'reference.json', tmp_path / 'receipt.json'
    create_verified_image_reference(image=source, expected_sha256=digest, store_root=store,
                                    reference=reference, receipt=receipt)
    image = store / 'objects/sha256' / digest / 'runtime.sif'
    code = '''import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from prepare_runtime_image_attestation import resolve_verified_image_reference
p=resolve_verified_image_reference(reference=Path(sys.argv[2]),receipt=Path(sys.argv[3]),expected_sha256=sys.argv[4],store_root=Path(sys.argv[5]),executing_image=Path(sys.argv[6]))
assert str(p)==sys.argv[6]
'''
    args = ROOT / 'scripts', reference, receipt, digest, store, image
    before = identity(image), identity(image.parent)
    for _ in range(2):
        run_guest(code, *args)
        assert before == (identity(image), identity(image.parent))
    run_guest('import os,sys; os.chmod(sys.argv[1],0o600); os.chmod(sys.argv[1],0o400)', image)
    assert hashlib.sha256(image.read_bytes()).hexdigest() == digest
    result = subprocess.run([str(_proot()), '-0', '-r', '/', sys.executable, '-B', '-c', code, *map(str,args)],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode != 0
    assert 'identity changed since preflight' in result.stderr


def test_unlink_symlink_does_not_escape_bind_or_mutate_readonly_target(tmp_path):
    """Unlinking a symlink whose raw target matches a bound host path must never
    follow the symlink in fake_id0.override_permissions() or chmod the host target."""
    src = tmp_path / 'host_weights'
    target_dir = src / 'vanilla_model_weights'
    target_dir.mkdir(parents=True)
    blob = target_dir / 'v_48_020.pt'
    blob.write_bytes(b'weights')
    blob.chmod(0o444)
    target_dir.chmod(0o555)
    src.chmod(0o555)

    cow = tmp_path / 'cow_view'
    (cow / 'vanilla_model_weights').mkdir(parents=True)
    (cow / 'vanilla_model_weights' / 'v_48_020.pt').write_bytes(b'weights')
    work = tmp_path / 'work'
    work.mkdir()

    before_dir = identity(target_dir)
    before_blob = identity(blob)
    try:
        snippet = (
            'from pathlib import Path; import sys; '
            'lnk = Path(sys.argv[1]); lnk.symlink_to(sys.argv[2], target_is_directory=True); '
            'lnk.unlink()'
        )
        result = subprocess.run(
            [str(_proot()), '-0', '-r', '/', '-b', f'{cow}:{src}', '-w', str(work),
             sys.executable, '-B', '-c', snippet, str(work / 'link'), str(target_dir)],
            text=True, capture_output=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert identity(target_dir) == before_dir
        assert identity(blob) == before_blob
    finally:
        src.chmod(0o755)
        target_dir.chmod(0o755)
        blob.chmod(0o644)

