"""Host projection of installed critical bytes into the existing managed actor.

Uses the existing bootstrap/native capability policy, not worker-version equality.
Installed artifact bytes remain hash-pinned. Support relocation delegates to the
bundle's existing authority; acquisition and activation keep their existing owners.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil

from tools.bms_managed_runtime import CRITICAL_REQUIREMENTS


class CriticalRuntimeBlocked(ValueError):
    pass


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _regenerable_bytecode(path):
    if path.suffix != '.pyc':
        return False
    source = (path.parent.parent / (path.name.split('.cpython-', 1)[0] + '.py')
              if path.parent.name == '__pycache__' else path.with_suffix('.py'))
    return source.is_file() and not source.is_symlink()


def selected_support_root():
    """Use the installer's concrete selection; retained current is legacy only."""
    from .bundle import get_data_root
    selected = os.environ.get('BMS_SUPPORT_PAYLOAD_RECEIPT')
    if selected:
        try:
            receipt = json.loads(Path(selected).read_text())
            path = Path(receipt['payload_root'])
            if path.is_dir():
                return path.resolve()
        except (OSError, ValueError, KeyError, TypeError):
            pass  # Optional representation does not create a new launch gate.
    root = Path(os.environ.get('BMS_CM_API_RUNTIME_DIR') or get_data_root() / 'runtime/cm-api-python')
    return (root if (root / 'support-payload.json').is_file() else root / 'current').resolve(strict=True)


def support_receipt(root):
    try:
        receipt = json.loads((Path(root) / 'support-payload.json').read_text())
        members = receipt['members']
        digest = hashlib.sha256(json.dumps(members, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if receipt.get('published_member_manifest_sha256') == digest:
            return receipt
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _member_identity(members, name, path):
    row = members.get(name)
    return (row['sha256'], row['size'], row['mode']) if row else (_digest(path), path.stat().st_size, path.stat().st_mode & 0o777)


def _support_members(root):
    """Walk physical members once; authenticate internal aliases separately."""
    root = root.resolve()
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root).as_posix()
        if relative in {'venv/.venv', 'support-payload.json', 'venv/.bms-support-payload.json'}:
            continue  # Existing host-only source-venv alias, never a worker member.
        if path.is_symlink():
            real = path.resolve(strict=True)
            if not real.is_relative_to(root) or path.is_relative_to(real):
                raise CriticalRuntimeBlocked('Support Python link escapes or cycles')
            target = os.path.relpath(real, path.parent)
            yield relative, path, target
        elif path.is_file():
            if not _regenerable_bytecode(path):
                yield relative, path, None
        elif not path.is_dir():
            raise CriticalRuntimeBlocked('Support Python contains nonregular members')


def _leaves(root):
    return ((name, path) for name, path, target in _support_members(root) if target is None)


def _links(root):
    for name, path, target in _support_members(root):
        if target is not None:
            data = target.encode('utf-8')
            yield dict(name='support-python/' + name, kind='runtime_link', target=target,
                       sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data), mode=0o777)


PROOT_MISSING_ERROR = 'Pinned PRoot binary is unavailable; build it with python3 containers/transport/proot/build.py'
PROOT_CHECKSUM_ERROR = 'Configured BMS_PROOT_BINARY does not match pinned PRoot checksum'


def _proot_pins(code_root: Path) -> tuple[str, int]:
    pins = json.loads((Path(code_root) / 'containers/transport/proot/pins.json').read_text())
    return str(pins['artifact_sha256']), int(pins['artifact_size'])


def _matches_proot_pin(path: Path, expected_sha256: str, expected_size: int, *, allow_symlink: bool = False) -> bool:
    if not allow_symlink and path.is_symlink():
        return False
    if not path.is_file():
        return False
    try:
        return path.stat().st_size == expected_size and _digest(path) == expected_sha256
    except OSError:
        return False


def resolve_proot_binary(code_root: Path, data_root: Path | None = None) -> Path:
    """Resolve the locally built, hash-pinned PRoot binary outside git."""
    expected_sha256, expected_size = _proot_pins(code_root)
    override = os.environ.get('BMS_PROOT_BINARY', '').strip()
    if override:
        candidate = Path(override).expanduser()
        if not _matches_proot_pin(candidate, expected_sha256, expected_size, allow_symlink=True):
            raise CriticalRuntimeBlocked(PROOT_CHECKSUM_ERROR)
        return candidate.resolve(strict=True)
    xdg = os.environ.get('XDG_DATA_HOME', '').strip()
    xdg_base = Path(xdg).expanduser() if xdg else (Path.home() / '.local/share')
    candidates = [xdg_base / 'biomodstack/runtime/proot' / expected_sha256 / 'proot-x86_64-4_8_0']
    if data_root is not None:
        candidates.append(Path(data_root) / 'runtime/proot' / expected_sha256 / 'proot-x86_64-4_8_0')
    for candidate in candidates:
        if _matches_proot_pin(candidate, expected_sha256, expected_size):
            return candidate.resolve(strict=True)
    raise CriticalRuntimeBlocked(PROOT_MISSING_ERROR)


def _normalize_nextflow_launcher(launcher: Path, staging_root: Path) -> Path:
    """Use the thin NXF_PACK=one launcher when host Nextflow is a self-contained dist binary.

    The critical runtime always stages the pinned framework JAR under
    nextflow/home/framework/<ver>/nextflow-<ver>-one.jar. Keeping a dist fat
    binary as nextflow/nextflow would duplicate ~38 MiB and hardcode NXF_BIN=$0,
    preventing nested version-pinned workflows (such as wf_clone_validation on
    25.10.0) from selecting their staged framework JAR via NXF_VER/NXF_DIST.
    """
    data = launcher.read_bytes()
    zip_offset = data.find(b'PK\x03\x04')
    if zip_offset <= 0:
        return launcher
    header = data[:zip_offset]
    if b'\nNXF_PACK=dist\n' not in header:
        return launcher
    thin = header.replace(b'\nNXF_PACK=dist\n', b'\nNXF_PACK=one\n', 1)
    staging_root.mkdir(parents=True, exist_ok=True)
    staged = staging_root / 'nextflow-launcher'
    staged.write_bytes(thin)
    staged.chmod(0o755)
    return staged


def project_runtime(remote_root, staging_root):
    """Return (manifest, existing CacheTransferArtifact tuple), without networking.

    Compatibility is the versioned existing native capability policy. It is not
    browser input and does not require a separate operator-supplied profile.
    """
    requirements = dict(CRITICAL_REQUIREMENTS)
    from services.nextflow import resolve_nextflow_executable, resolve_nextflow_version
    from .bundle import (CacheTransferArtifact, _relocate_python_runtime,
                         current_source_identity, get_code_root, get_data_root)
    version = resolve_nextflow_version()
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise CriticalRuntimeBlocked('Pinned Nextflow version is invalid')
    try:
        launcher = Path(resolve_nextflow_executable()).resolve(strict=True)
    except (RuntimeError, OSError) as exc:
        raise CriticalRuntimeBlocked(str(exc) or 'Pinned Nextflow launcher is unavailable') from exc
    jar_name = f'nextflow/home/framework/{version}/nextflow-{version}-one.jar'
    nxf_home = Path(os.environ.get('NXF_HOME') or Path.home() / '.nextflow').expanduser()
    jar = nxf_home / 'framework' / version / f'nextflow-{version}-one.jar'
    if not jar.is_file():
        raise CriticalRuntimeBlocked('Pinned Nextflow framework JAR is unavailable')
    staging_root = Path(staging_root)
    launcher = _normalize_nextflow_launcher(launcher, staging_root)
    support = selected_support_root()
    runner = Path(__file__).resolve().parents[2] / 'tools/bms_remote_worker.py'
    sources = [('runner/bms_remote_worker.py', runner), ('nextflow/nextflow', launcher), (jar_name, jar)]
    code_root = get_code_root().resolve()
    sources.append(('bin/bms-container', code_root / 'platform/api/tools/bms_container.py'))
    sources.append(('bin/bms-nextflow', code_root / 'platform/api/tools/bms_nextflow.sh'))
    sources.append(('nextflow/container-bin/singularity', code_root / 'platform/api/tools/bms_nextflow_singularity.py'))
    sources.append(('lib/bootstrap_worker.sh', Path(__file__).with_name('bootstrap_worker.sh')))
    sources.append(('lib/proot-x86_64-4_8_0', resolve_proot_binary(code_root, get_data_root())))
    for name in ('scripts/__init__.py', 'scripts/lib/__init__.py',
                 'scripts/lib/shared_runtime_images.py', 'scripts/lib/runtime_image_lifecycle.py',
                 'scripts/lib/runtime_image_views.py', 'scripts/lib/container_runtime.py'):
        # scripts is a source namespace package. Project its existing library
        # package initializer at both levels for standalone installed imports.
        sources.append(('lib/' + name, code_root / (
            'scripts/lib/__init__.py' if name == 'scripts/__init__.py' else name)))
    support_leaves = list(_leaves(support))
    receipt = support_receipt(support)
    members = {r['path']: r for r in receipt['members'] if r['kind'] == 'file'} if receipt else {}
    source = current_source_identity(get_code_root().resolve())
    identity = dict(source=source, remote_root=remote_root, requirements=requirements, version=version,
                    links=list(_links(support)),
                    members=[(n, _digest(p), p.stat().st_size, p.stat().st_mode & 0o777) for n, p in sources]
                        + [('support-python/' + n, *_member_identity(members, n, p)) for n, p in support_leaves])
    installation_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    generation = f'{remote_root}/managed-assets/v1/releases/{installation_id}'
    staging_root = Path(staging_root)
    relocated = _relocate_python_runtime(support, staging_root / 'relocated', generation + '/support-python')
    # Preserve aliases with the existing authenticated-link installer. Each
    # physical file enters the shared cache once, without another staging copy.
    for name, path in _leaves(relocated):
        sources.append(('support-python/' + name, path))
    receipt = support_receipt(relocated)
    members = {r['path']: r for r in receipt['members'] if r['kind'] == 'file'} if receipt else {}
    rows, transfers = [], []
    for name, path in sources:
        digest, size, mode = (_member_identity(members, name.removeprefix('support-python/'), path)
                              if name.startswith('support-python/')
                              else (_digest(path), path.stat().st_size, path.stat().st_mode & 0o777))
        row = dict(name=name, sha256=digest, size_bytes=size,
                   mode=0o755 if name in {'bin/bms-container', 'bin/bms-nextflow',
                                         'nextflow/container-bin/singularity'} else mode)
        rows.append(row)
        transfers.append(CacheTransferArtifact(source=path, remote_destination=name,
                         sha256=str(row['sha256']), size_bytes=int(row['size_bytes']), mode=int(row['mode']), role='runtime'))
    rows.extend(_links(relocated))
    manifest = dict(selection=dict(kind='critical_runtime', model_id='worker'),
                    source_revision=source[0], source_tree=source[1], artifacts=rows,
                    critical=dict(schema='bms.critical-runtime.v2', installation_id=installation_id,
                        nextflow_version=version, requirements=dict(requirements),
                        entrypoints=dict(runner='runner/bms_remote_worker.py', nextflow='bin/bms-nextflow',
                                         nextflow_container='nextflow/container-bin/singularity',
                                         jar=jar_name, python='support-python/venv/bin/python', container='bin/bms-container')))
    return manifest, tuple(transfers)


def runtime_binding(remote_root, manifest, backend="apptainer"):
    critical = manifest['critical']
    generation = f"{remote_root}/managed-assets/v1/releases/{critical['installation_id']}"
    paths = {key: generation + '/' + value for key, value in critical['entrypoints'].items()}
    rows = {r['name']: r for r in manifest['artifacts']}
    from tools.bms_managed_runtime import link_referent
    hashes = {key: rows[link_referent(rows[value]) if rows[value].get('kind') == 'runtime_link'
                        else value]['sha256'] for key, value in critical['entrypoints'].items()}
    from .managed_inventory import release_digest
    from tools.bms_managed_runtime import container_environment
    return dict(paths=paths, sha256=hashes, release_sha256=release_digest(manifest),
                environment=dict(**container_environment(Path(remote_root), Path(generation), backend), NXF_OFFLINE='true', NXF_VER=critical['nextflow_version'],
                NXF_HOME=generation + '/nextflow/home', PYTHONNOUSERSITE='1'))
