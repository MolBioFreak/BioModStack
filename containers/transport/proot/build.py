#!/usr/bin/env python3
"""Reproducibly build and resolve the locally cached pinned PRoot binary."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / 'pins.json').read_text())
SOURCE = PINS['source_commit']
UTHASH = PINS['uthash_commit']
PINNED_SHA256 = PINS['artifact_sha256']
PINNED_SIZE = int(PINS['artifact_size'])
BINARY_NAME = 'proot-x86_64-4_8_0'
BUILD_COMMAND = 'python3 containers/transport/proot/build.py'


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def _sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def default_cache_path(pins: dict | None = None) -> Path:
    active_pins = pins if pins is not None else PINS
    xdg = os.environ.get('XDG_DATA_HOME', '').strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / '.local/share')
    return base / 'biomodstack' / 'runtime' / 'proot' / str(active_pins['artifact_sha256']) / BINARY_NAME


def verify_binary(path: Path, pins: dict | None = None, *, allow_symlink: bool = False) -> bool:
    active_pins = pins if pins is not None else PINS
    if not allow_symlink and path.is_symlink():
        return False
    if not path.is_file():
        return False
    try:
        if path.stat().st_size != int(active_pins['artifact_size']):
            return False
        return _sha256(path) == str(active_pins['artifact_sha256'])
    except OSError:
        return False


def resolve_proot_binary(*, data_root: Path | None = None) -> Path:
    override = os.environ.get('BMS_PROOT_BINARY', '').strip()
    if override:
        candidate = Path(override).expanduser()
        if not verify_binary(candidate, allow_symlink=True):
            raise FileNotFoundError(
                f'BMS_PROOT_BINARY does not match pinned PRoot checksum ({PINNED_SHA256}): {candidate}'
            )
        return candidate.resolve(strict=True)
    candidates = [default_cache_path()]
    if data_root is not None:
        candidates.append(Path(data_root) / 'runtime' / 'proot' / PINNED_SHA256 / BINARY_NAME)
    for candidate in candidates:
        if verify_binary(candidate):
            return candidate.resolve(strict=True)
    raise FileNotFoundError(
        f'Pinned PRoot binary is unavailable; build it with {BUILD_COMMAND}'
    )


def build(output: Path | None = None, *, force: bool = False) -> tuple[str, Path]:
    target = output.expanduser() if output is not None else default_cache_path()
    if not force and verify_binary(target):
        try:
            if target.stat().st_mode & 0o111 != 0o111:
                target.chmod(0o755)
        except OSError:
            pass
        return PINNED_SHA256, target
    with tempfile.TemporaryDirectory(prefix='bms-proot-build-') as temporary:
        root = Path(temporary)
        source = root / 'source'
        assert hashlib.sha256((HERE / 'readonly-open.patch').read_bytes()).hexdigest() == PINS['patch_sha256']
        run('git', 'clone', '--no-checkout', PINS['source_repository'], str(source))
        run('git', '-C', str(source), 'checkout', '--detach', SOURCE)
        run('git', '-C', str(source), 'submodule', 'update', '--init', 'lib/uthash')
        assert subprocess.check_output(['git', '-C', str(source / 'lib/uthash'), 'rev-parse', 'HEAD'], text=True).strip() == UTHASH
        run('git', '-C', str(source), 'apply', str(HERE / 'readonly-open.patch'))
        assert hashlib.sha256((HERE / 'lazy-files.patch').read_bytes()).hexdigest() == PINS['lazy_patch_sha256']
        assert hashlib.sha256((HERE / 'cow.c').read_bytes()).hexdigest() == PINS['cow_source_sha256']
        run('git', '-C', str(source), 'apply', str(HERE / 'lazy-files.patch'))
        shutil.copyfile(HERE / 'cow.c', source / 'src/extension/cow.c')
        run('docker', 'build', '-t', 'bms-proot-readonly-builder', str(HERE))
        run('docker', 'run', '--rm', '--network=none', '--user', f'{os.getuid()}:{os.getgid()}',
            '-v', f'{source}:/proot', '-w', '/proot/src', 'bms-proot-readonly-builder',
            'make', '-j4', 'HAS_SWIG=', 'HAS_PYTHON_CONFIG=', 'GIT_VERSION=', 'GIT_COMMIT=',
            'VERSION=udocker-fe64598-bms-lazy-3')
        run('docker', 'run', '--rm', '--network=none', '--user', f'{os.getuid()}:{os.getgid()}',
            '-v', f'{source}:/proot', 'bms-proot-readonly-builder',
            'strip', '--strip-debug', '/proot/src/proot')
        artifact = source / 'src/proot'
        digest = _sha256(artifact)
        if digest != PINNED_SHA256 or artifact.stat().st_size != PINNED_SIZE:
            raise RuntimeError(f'rebuild differs from pinned artifact: {digest}')
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, staged_name = tempfile.mkstemp(prefix='.proot-build-', dir=str(target.parent))
        os.close(fd)
        staged = Path(staged_name)
        try:
            shutil.copyfile(artifact, staged)
            staged.chmod(0o755)
            os.replace(staged, target)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        return digest, target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=None,
                        help='Destination path (default: local BioModStack runtime cache).')
    parser.add_argument('--force', action='store_true',
                        help='Rebuild even if the verified pinned binary already exists at --output.')
    parser.add_argument('--print-path', action='store_true',
                        help='Print the default local cache path and exit without building.')
    args = parser.parse_args()
    if args.print_path:
        print(default_cache_path())
        return
    digest, target = build(args.output, force=args.force)
    print(digest, target)


if __name__ == '__main__':
    main()
