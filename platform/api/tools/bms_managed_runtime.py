#!/usr/bin/env python3
"""Managed image/weight activation and readback, not scientific readiness.

Uses the independently hash-installed cache helper's descriptor-relative I/O.
Critical activation alone acquires the fixed digest-pinned compatibility probe
and qualifies the real selected backend. Inventory reads never execute it.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import sys
import uuid
from typing import Any

# Declared budgets. The stdin request document must stay small: manifests larger
# than the request budget are published as digest-verified worker-side documents
# and passed by reference, never inlined.
MAX_REQUEST_BYTES = 8 * 1024 * 1024
# Declared budget for one referenced worker-side document. validate_manifest
# bounds a release manifest at 100,000 rows, so the declared closure is inside
# this bound; oversized documents are refused by name, never truncated.
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024

# Closed diagnostic code set for these budgets. Each code is a fixed safe string,
# never constructed from request contents, paths or external prose.
REQUEST_CODES = {
    'request_too_large': 'helper request exceeds the declared request byte budget',
    'document_too_large': 'referenced document exceeds the declared document byte budget',
    'invalid_reference': 'referenced document declaration is invalid',
    'document_unavailable': 'referenced document is unavailable',
    'document_identity_mismatch': 'referenced document identity does not match its digest',
    'invalid_request_document': 'referenced request document is invalid',
}


class RequestBudgetError(ValueError):
    """Typed helper failure carrying one closed-set diagnostic code."""

    def __init__(self, code):
        if code not in REQUEST_CODES:
            raise ValueError('unknown_request_code')
        super().__init__(REQUEST_CODES[code])
        self.code = code


# Same capability contract as bootstrap_worker.sh and the native smoke checks.
# Tool/driver version output is evidence, not an exact-match release prerequisite.
CRITICAL_REQUIREMENTS = dict(policy='bms.native-worker.v1', system='Linux', machine='x86_64',
                             java='nextflow-executable', apptainer='cuda-container', driver='cuda-container')


def critical_compatible(requirements, observed):
    return (requirements == CRITICAL_REQUIREMENTS
            and all(observed.get(k) == requirements[k] for k in ('system', 'machine'))
            and all(bool(observed.get(k)) for k in ('java', 'apptainer', 'driver')))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def boot_id():
    return str(uuid.UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip()))


def release_path(root, manifest):
    # Relocation embeds final paths: bind the pre-relocation identity separately
    # from the digest of final bytes. A collision must never overwrite a manifest.
    return root / 'releases' / (manifest['critical']['installation_id'] if 'critical' in manifest
                                else hashlib.sha256(canonical(manifest)).hexdigest())


def observed_compatibility():
    import platform
    import subprocess
    def version(argv):
        result = subprocess.run(argv, capture_output=True, text=True, check=True, timeout=30)
        return (result.stdout + result.stderr).strip()
    return dict(system=platform.system(), machine=platform.machine(),
                java=version(['java', '-version']), apptainer=version(['apptainer', '--version']),
                driver=version(['nvidia-smi', '--query-gpu=driver_version', '--format=csv,noheader']))


def link_referent(row):
    target = row['target']
    if not isinstance(target, str) or not target or PurePosixPath(target).is_absolute():
        raise ValueError('invalid_runtime_link')
    path = PurePosixPath(posixpath.normpath(str(PurePosixPath(row['name']).parent / target)))
    namespace = PurePosixPath(row['name']).parts[0]
    if (namespace not in {'support-python', 'weights'} or not path.is_relative_to(namespace)
            or path == PurePosixPath(namespace)
            or PurePosixPath(row['name']).is_relative_to(path)):
        raise ValueError('invalid_runtime_link')
    return str(path)


def link_artifact(row):
    return {key: row[key] for key in ('sha256', 'size_bytes')}


def validate_manifest(value, cache):
    critical = value.get('critical')
    if set(value) != {'selection', 'source_revision', 'source_tree', 'artifacts'} | ({'critical'} if critical is not None else set()):
        raise ValueError('invalid_manifest')
    selection = value['selection']
    if (not isinstance(selection, dict) or set(selection) != {'kind', 'model_id'}
            or selection['kind'] not in ({'critical_runtime'} if critical is not None else {'model', 'image', 'workflow'})
            or not isinstance(selection['model_id'], str)
            or not re.fullmatch('[0-9a-f]{64}' if selection['kind'] == 'workflow' else '[a-z0-9_]{1,64}', selection['model_id'])):
        raise ValueError('invalid_selection')
    for key in ('source_revision', 'source_tree'):
        if not re.fullmatch('[0-9a-f]{40}', value[key]):
            raise ValueError('invalid_source')
    rows = value['artifacts']
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100000:
        raise ValueError('invalid_artifacts')
    names = set()
    for row in rows:
        fields = {'name', 'sha256', 'size_bytes', 'mode'}
        if row.get('kind') == 'runtime_image':
            fields.add('kind')
        elif row.get('kind') == 'runtime_link':
            fields.update(('kind', 'target'))
        if set(row) != fields:
            raise ValueError('invalid_artifact')
        cache.artifact(link_artifact(row) if row.get('kind') == 'runtime_link' else row)
        name = row['name']
        path = PurePosixPath(name)
        if (str(path) != name or path.is_absolute() or '..' in path.parts
                or len(path.parts) < 2 or path.parts[0] not in ({'runner', 'nextflow', 'support-python', 'bin', 'lib'} if critical is not None else {'containers', 'weights'})
                or name in names or type(row['mode']) is not int or not 0 <= row['mode'] <= 0o777):
            raise ValueError('invalid_artifact_path')
        if (path.parts[0] == 'containers') != (row.get('kind') == 'runtime_image'):
            raise ValueError('legacy_or_invalid_image_storage')
        names.add(name)
    if any(str(parent) in names for name in names for parent in PurePosixPath(name).parents):
        raise ValueError('conflicting_artifact_paths')
    by_name = {row['name']: row for row in rows}
    directories = {str(p) for name in names for p in PurePosixPath(name).parents}
    for row in rows:
        if row.get('kind') == 'runtime_link':
            referent = link_referent(row)
            data = row['target'].encode('utf-8')
            prefix = 'support-python/' if critical is not None else 'weights/'
            if (not row['name'].startswith(prefix) or not referent.startswith(prefix) or row['mode'] != 0o777
                    or row['size_bytes'] != len(data) or row['sha256'] != hashlib.sha256(data).hexdigest()
                    or referent not in names | directories
                    or by_name.get(referent, {}).get('kind') == 'runtime_link'):
                raise ValueError('invalid_runtime_link')
    if critical is not None:
        if (selection != {'kind': 'critical_runtime', 'model_id': 'worker'}
                or set(critical) != {'schema', 'installation_id', 'nextflow_version', 'requirements', 'entrypoints'}
                or critical['schema'] not in {'bms.critical-runtime.v1', 'bms.critical-runtime.v2'}
                or not re.fullmatch('[0-9a-f]{64}', critical['installation_id'])
                or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', critical['nextflow_version'])):
            raise ValueError('invalid_critical_identity')
        required = critical['requirements']
        if required != CRITICAL_REQUIREMENTS:
            raise ValueError('unsupported_critical_compatibility_policy')
        version = critical['nextflow_version']
        expected = dict(runner='runner/bms_remote_worker.py', nextflow='nextflow/nextflow',
                        jar=f'nextflow/home/framework/{version}/nextflow-{version}-one.jar',
                        python='support-python/venv/bin/python', container='bin/bms-container')
        if critical['schema'] == 'bms.critical-runtime.v2':
            expected.update(nextflow='bin/bms-nextflow', nextflow_container='nextflow/container-bin/singularity')
        if critical['entrypoints'] != expected or not set(expected.values()) <= names:
            raise ValueError('incomplete_critical_manifest')
        python = by_name[expected['python']]
        if python.get('kind') == 'runtime_link':
            python = by_name.get(link_referent(python), {})
            if not python.get('size_bytes') or not python.get('mode', 0) & 0o111:
                raise ValueError('nonexecutable_critical_entrypoint')
        helpers = {'lib/bootstrap_worker.sh', 'lib/scripts/__init__.py', 'lib/scripts/lib/__init__.py',
                   'lib/scripts/lib/shared_runtime_images.py',
                   'lib/scripts/lib/runtime_image_lifecycle.py',
                   'lib/scripts/lib/runtime_image_views.py'}
        if critical['schema'] == 'bms.critical-runtime.v2':
            helpers.update({'nextflow/nextflow', 'lib/scripts/lib/container_runtime.py'})
        if not helpers <= names:
            raise ValueError('incomplete_container_runtime')
        # The complete support release is enumerated by the host, not just venv's
        # interpreter shortcut. Require stdlib and site-packages declarations.
        if not any('/encodings/__init__.py' in n for n in names) or not any('/site-packages/' in n for n in names):
            raise ValueError('incomplete_support_python')
        if any(row['size_bytes'] == 0 for row in rows if row['name'] in expected.values()):
            raise ValueError('empty_critical_entrypoint')
        executable_names = {expected['nextflow'], expected['python'], expected['container']}
        if critical['schema'] == 'bms.critical-runtime.v2':
            executable_names.update({'nextflow/nextflow', expected['nextflow_container']})
            if any(not by_name[name]['size_bytes'] for name in helpers):
                raise ValueError('empty_critical_helper')
        if any(not row['mode'] & 0o111 for row in rows if row['name'] in executable_names):
            raise ValueError('nonexecutable_critical_entrypoint')
    return hashlib.sha256(canonical(value)).hexdigest()


def read_bytes(path, cache, limit=MAX_DOCUMENT_BYTES):
    with cache.directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        cache.regular(fd)
        if os.fstat(fd).st_size > limit:
            raise RequestBudgetError('document_too_large')
        data = bytearray()
        while chunk := os.read(fd, min(1024 * 1024, limit + 1 - len(data))):
            data.extend(chunk)
            if len(data) > limit:
                raise RequestBudgetError('document_too_large')
        return bytes(data)
    finally:
        os.close(fd)


def resolve_manifest(value, root, cache):
    """Resolve one declared request document: inline manifest or by reference.

    A reference is the closed shape {'path', 'sha256'}: a worker-side document the
    controller published under this helper's own root. Content, digest and, by the
    caller, the manifest identity are verified before use; nothing is truncated.
    """
    if not isinstance(value, dict) or set(value) != {'path', 'sha256'}:
        return value
    digest = value['sha256']
    if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise RequestBudgetError('invalid_reference')
    path = PurePosixPath(str(value['path']))
    if (not path.is_absolute() or '..' in path.parts or path.name != digest + '.json'
            or not path.is_relative_to(root)):
        raise RequestBudgetError('invalid_reference')
    try:
        payload = read_bytes(path, cache)
    except FileNotFoundError:
        raise RequestBudgetError('document_unavailable') from None
    if hashlib.sha256(payload).hexdigest() != digest:
        raise RequestBudgetError('document_identity_mismatch')
    try:
        document = json.loads(payload)
    except ValueError:
        raise RequestBudgetError('invalid_request_document') from None
    if not isinstance(document, dict):
        raise RequestBudgetError('invalid_request_document')
    return document


def publish(path, value, cache):
    data = canonical(value)
    with cache.directory(path.parent, create=True) as parent:
        name = '.publish-' + uuid.uuid4().hex
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), 0o400)
                os.fsync(stream.fileno())
            os.replace(name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
        finally:
            try:
                os.unlink(name, dir_fd=parent)
            except FileNotFoundError:
                pass


def image_storage(root, cache):
    # Reuse Cache's authoritative path/verification methods without its writing
    # constructor: inventory must not create absent cache directories.
    class Reader(cache.Cache):
        def __init__(self):
            self.root = PurePosixPath(root.parent.parent / 'cache/artifacts/v1')
    return Reader()


def retain_managed_image_releases(root, manifest, cache):
    """Pin complete retained generations, including pre-integration manifests.

    Only the existing managed releases directory is read. Partial installations
    without a committed manifest are not retained releases. Distinct releases
    share one verification per digest under the image lifecycle fence.
    """
    manifests = [manifest]
    try:
        with cache.directory(root / 'releases') as parent:
            for name in sorted(os.listdir(parent)):
                if not re.fullmatch('[0-9a-f]{64}', name):
                    raise ValueError('unknown_managed_release')
                try:
                    value = json.loads(read_bytes(root / 'releases' / name / 'manifest.json', cache))
                except FileNotFoundError:
                    continue
                validate_manifest(value, cache)
                if release_path(root, value).name != name:
                    raise ValueError('managed_generation_identity_collision')
                manifests.append(value)
    except FileNotFoundError:
        pass
    selections, sizes = {}, {}
    for value in manifests:
        digests = {r['sha256'] for r in value['artifacts'] if r.get('kind') == 'runtime_image'}
        for row in value['artifacts']:
            if row.get('kind') == 'runtime_image':
                if sizes.setdefault(row['sha256'], row['size_bytes']) != row['size_bytes']:
                    raise ValueError('managed_image_size_conflict')
        if digests:
            selections['managed-release:' + hashlib.sha256(canonical(value)).hexdigest()] = digests
    if not selections:
        return None
    storage = image_storage(root, cache)
    lifecycle = cache.runtime_lifecycle()
    with lifecycle.transaction(storage.image_store) as store:
        state = lifecycle.load_state(store)
        identities = {digest: cache.runtime_images().verify_image(lifecycle.object_path(store, digest), digest)
                      for digest in set().union(*selections.values())}
        if any(identity['size'] != sizes[digest] for digest, identity in identities.items()):
            raise ValueError('runtime_image_size_mismatch')
        current_owner = 'managed-release:' + hashlib.sha256(canonical(manifest)).hexdigest()
        current_reference = None
        for owner, digests in sorted(selections.items()):
            token, pinned = lifecycle._ensure_lease_locked(store, state, digests, owner,
                identities={digest: identities[digest] for digest in digests})
            if owner == current_owner:
                current_reference = dict(store_root=str(store), owner=owner, lease_token=token, identities=pinned)
        return current_reference


def retained_image_reference(root, manifest, cache) -> dict[str, Any] | None:
    """The manifest's durable image set is pinned in the existing lease authority.

    Old managed generations stay retained; activation never releases their lease.
    Observation is read-only and cannot silently repair an unpinned generation.
    """
    digests = {r['sha256'] for r in manifest['artifacts'] if r.get('kind') == 'runtime_image'}
    if not digests:
        return None
    storage = image_storage(root, cache)
    lifecycle = cache.runtime_lifecycle()
    owner = 'managed-release:' + hashlib.sha256(canonical(manifest)).hexdigest()
    state = lifecycle.load_state(storage.image_store)
    matches = [(token, row) for token, row in state['leases'].items() if row['owner'] == owner]
    if len(matches) != 1 or set(matches[0][1]['identities']) != digests:
        raise ValueError('managed_image_reference_missing_or_changed')
    token, row = matches[0]
    identities = row['identities']
    for digest, identity in identities.items():
        if cache.runtime_images().verify_image(lifecycle.object_path(storage.image_store, digest), digest) != identity:
            raise ValueError('managed_image_reference_identity_changed')
    return dict(store_root=str(storage.image_store), owner=owner, lease_token=token, identities=identities)


def observe(root, manifest, cache) -> dict[str, Any]:
    digest = validate_manifest(manifest, cache)
    release = release_path(root, manifest)
    selection = manifest['selection']
    active = root / 'active' / (selection['kind'] + '-' + selection['model_id'] + '.json')
    activated = False
    qualification = None
    try:
        marker = {'release_sha256': digest}
        if 'critical' in manifest:
            marker['boot_id'] = boot_id()
        recorded = json.loads(read_bytes(active, cache))
        if not isinstance(recorded, dict):
            raise ValueError('invalid_activation_record')
        qualification = recorded.pop('qualification', None) if 'critical' in manifest else None
        if 'critical' in manifest and (not isinstance(qualification, dict)
                or qualification.get('cuda') != 'BMS_CUDA_OK'
                or qualification.get('backend') not in {'apptainer', 'udocker'}
                or (manifest['critical']['schema'] == 'bms.critical-runtime.v2'
                    and qualification.get('nextflow') != 'BMS_NEXTFLOW_INTERPRETERS_OK')):
            raise ValueError('critical_execution_not_qualified')
        activated = (recorded == marker
                     and read_bytes(release / 'manifest.json', cache) == canonical(manifest))
    except (OSError, ValueError):
        pass
    # Reuse this observation's full hash/inode receipt, not a second image scan.
    image_reference = None
    if activated:
        try:
            image_reference = retained_image_reference(root, manifest, cache)
        except (OSError, ValueError, RuntimeError):
            activated = False
    rows = []
    for row in manifest['artifacts']:
        if row.get('kind') == 'runtime_image':
            try:
                if image_reference is None:
                    image_storage(root, cache).verify_runtime(row)
                elif image_reference['identities'][row['sha256']]['size'] != row['size_bytes']:
                    raise ValueError('runtime_image_size_mismatch')
                state = 'verified'
            except FileNotFoundError:
                state = 'missing'
            except (OSError, ValueError, RuntimeError):
                state = 'corrupt'
            rows.append({k: row[k] for k in ('name', 'sha256', 'size_bytes')} | {'state': state})
            continue
        path = release / row['name']
        state = 'missing'
        try:
            with cache.directory(path.parent) as parent:
                if row.get('kind') == 'runtime_link':
                    info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                    state = ('verified' if stat.S_ISLNK(info.st_mode)
                             and os.readlink(path.name, dir_fd=parent) == row['target'] else 'corrupt')
                    rows.append({k: row[k] for k in ('name', 'sha256', 'size_bytes')} | {'state': state})
                    continue
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            try:
                state = 'verified' if cache.verified(fd, row) else 'corrupt'
                if state == 'verified' and os.fstat(fd).st_mode & 0o777 != row['mode'] & 0o555:
                    state = 'incompatible'
            finally:
                os.close(fd)
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            state = 'corrupt'
        rows.append({k: row[k] for k in ('name', 'sha256', 'size_bytes')} | {'state': state})
    states = {r['state'] for r in rows}
    state = ('corrupt' if 'corrupt' in states else 'incompatible' if 'incompatible' in states
             else 'missing' if states == {'missing'} else 'partial' if 'missing' in states
             else 'verified' if activated else 'unverified')
    compatibility = None
    if 'critical' in manifest:
        try:
            actual = observed_compatibility()
            if activated:
                actual.update(qualification)
            compatible = critical_compatible(manifest['critical']['requirements'], actual)
        except Exception:
            actual, compatible = {}, False
        compatibility = dict(requirements=manifest['critical']['requirements'], observed=actual,
                             compatible=compatible)
        if not compatible:
            state = 'incompatible'
    return dict(**({'critical': compatibility} if compatibility is not None else {}),
                image_reference=image_reference,
                selection=selection, release_sha256=digest, source_revision=manifest['source_revision'],
                source_tree=manifest['source_tree'], state=state, artifacts=rows)


# Headroom is an admission floor, NOT allocated space or a reservation. Other
# writers, quotas, thin provisioning and filesystem metadata can still cause ENOSPC.
MIN_HEADROOM = 1024 * 1024 * 1024


@contextmanager
def admission_lock(root, cache):
    """Serialize this helper's managed writers, never hold an idle reservation.

    Fail rather than wait: a queued SSH request must not activate after its host
    operation lost authority. The lock inode is permanent (never unlink it).
    """
    with cache.directory(root, create=True) as parent:
        fd = os.open('.admission.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=parent)
        try:
            cache.regular(fd)
            if os.fstat(fd).st_nlink != 1:
                raise ValueError('unsafe_admission_lock')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            identity = os.fstat(parent)
            def fence():
                with cache.directory(root) as current:
                    now = os.fstat(current)
                    if (now.st_dev, now.st_ino) != (identity.st_dev, identity.st_ino):
                        raise ValueError('managed_root_changed')
                linked = os.stat('.admission.lock', dir_fd=parent, follow_symlinks=False)
                if (linked.st_dev, linked.st_ino) != (os.fstat(fd).st_dev, os.fstat(fd).st_ino):
                    raise ValueError('admission_lock_changed')
            fence()
            yield parent, fence
        finally:
            os.close(fd)


@contextmanager
def durable_directory(path, cache):
    """Fsync directory links, including new intermediate generation directories."""
    with cache.directory('/') as initial:
        fd = os.dup(initial)
    try:
        for part in path.parts[1:]:
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.fsync(fd)
            os.close(fd)
            fd = child
        yield fd
        os.fsync(fd)
    finally:
        os.close(fd)


def check_space(parent, manifest, rows, *, metadata_allowance_bytes=None):
    fs = os.fstatvfs(parent)
    block = fs.f_frsize or fs.f_bsize
    rounded = lambda n: ((n + block - 1) // block) * block
    # Rows represent absent CAS bodies or unique permission projections; directory
    # views add metadata only. Completed bodies remain retained on failure.
    payload = sum(rounded(row['size_bytes']) for row in rows)
    metadata = metadata_allowance_bytes
    if metadata is None:
        directories = {str(PurePosixPath(r['name']).parent) for r in manifest['artifacts']}
        metadata = rounded(len(canonical(manifest))) + block * (8 + sum(len(PurePosixPath(d).parts) for d in directories))
    required = payload + metadata + MIN_HEADROOM
    available = fs.f_bavail * block
    if available < required:
        raise OSError(errno.ENOSPC, 'managed_space_admission_failed')
    return {'additional_copy_bytes': payload, 'metadata_allowance_bytes': metadata,
            'headroom_bytes': MIN_HEADROOM, 'available_bytes': available,
            'required_available_bytes': required, 'reservation': False}


def incremental_admission_rows(manifest, observed, storage):
    """Additional bytes for the actual cache-upload/install path, not cold totals.

    Existing bytes already reduce f_bavail. Each uncached content object needs
    one upload plus one atomic CAS publication; immutable destinations are
    hardlinks, plus at most one body per non-default mode. Links are metadata, not
    uploads. The caller owns the admission lock and validates the manifest.
    Cache.probe and observe must verify bytes before any reuse is credited.
    This is a point-in-time estimate, never a reservation or permission to skip
    install's boot, identity, corruption, filesystem or free-space checks.
    """
    if len(observed['artifacts']) != len(manifest['artifacts']):
        raise ValueError('admission_observation_mismatch')
    objects, additional, projections = {}, [], set()
    for row, seen in zip(manifest['artifacts'], observed['artifacts'], strict=True):
        if any(seen.get(key) != row[key] for key in ('name', 'sha256', 'size_bytes')):
            raise ValueError('admission_observation_mismatch')
        if seen.get('state') not in {'verified', 'missing', 'corrupt', 'incompatible'}:
            raise ValueError('admission_observation_mismatch')
        kind = row.get('kind')
        mode = row.get('mode', 0o644) & 0o555
        projection = (row['sha256'], mode)
        if (kind not in {'runtime_image', 'runtime_link'} and mode != 0o444 and projection not in projections
                and not storage.projection_present(row, mode)):
            additional.append(row)
            projections.add(projection)
        if kind == 'runtime_link':
            continue
        key = (kind == 'runtime_image', row['sha256'])
        previous = objects.setdefault(key, row)
        if previous['size_bytes'] != row['size_bytes']:
            raise ValueError('conflicting_cache_object_sizes')
    for row in objects.values():
        item = {key: row[key] for key in ('sha256', 'size_bytes')}
        if row.get('kind') == 'runtime_image':
            item['kind'] = 'runtime_image'
        probe = storage.probe(item)
        if (any(probe.get(key) != value for key, value in item.items())
                or probe.get('state') not in {'cache_hit', 'missing', 'corrupt'}):
            raise ValueError('admission_cache_identity_mismatch')
        # Corrupt published images are never repairable by ordinary admission.
        if item.get('kind') == 'runtime_image' and probe['state'] == 'corrupt':
            raise ValueError('corrupt_shared_image')
        if probe['state'] != 'cache_hit':
            additional.extend((row, row))
    return additional


def admit(root, manifest, expected_boot, cache):
    validate_manifest(manifest, cache)
    with admission_lock(root, cache) as (parent, fence):
        if boot_id() != expected_boot:
            raise ValueError('worker_boot_changed')
        # The conservative peak assumes uploads and installed copies share a
        # filesystem. Reject split/mounted cache layouts rather than account on
        # the wrong device. This is still only a point-in-time preflight.
        cache_root = root.parent.parent / 'cache/artifacts/v1'
        paths = {cache_root / 'incoming', cache_root / 'locks'}
        paths.update(cache_root / 'objects/sha256' / r['sha256'][:2]
                     for r in manifest['artifacts'] if r.get('kind') not in {'runtime_image', 'runtime_link'})
        if any(r.get('kind') == 'runtime_image' for r in manifest['artifacts']):
            paths.add(image_storage(root, cache).image_store)
        for path in paths:
            with cache.directory(path, create=True) as current:
                if os.fstat(current).st_dev != os.fstat(parent).st_dev:
                    raise ValueError('managed_filesystem_changed')
        # Credit only verified bytes, not directory existence or cache markers.
        # The controller still probes/transfers the full selected object set;
        # even an installed destination cannot stand in for a missing CAS object.
        storage = cache.Cache(cache_root)
        observed = observe(root, manifest, cache)
        peak = incremental_admission_rows(manifest, observed, storage)
        fence()
        if boot_id() != expected_boot:
            raise ValueError('worker_boot_changed')
        result = {'admission': check_space(parent, manifest, peak)}
        fence()
        return result


def install(root, manifest, expected_boot, cache):
    """Own admission, weight copies and activation of shared image references."""
    digest = validate_manifest(manifest, cache)
    # Immutable for this validated operation; resolving per member rehashes the
    # entire noncritical manifest and turns installation into quadratic work.
    release = release_path(root, manifest)
    with admission_lock(root, cache) as (parent, fence):
        if boot_id() != expected_boot:
            raise ValueError('worker_boot_changed')
        observed = observe(root, manifest, cache)
        if 'critical' in manifest:
            if not observed['critical']['compatible']:
                raise ValueError('critical_runtime_incompatible')
            try:
                prior_manifest = read_bytes(release / 'manifest.json', cache)
            except FileNotFoundError:
                prior_manifest = None
            if prior_manifest is not None and prior_manifest != canonical(manifest):
                raise ValueError('critical_generation_identity_collision')
        missing = [r for r, seen in zip(manifest['artifacts'], observed['artifacts'])
                   if seen['state'] != 'verified']
        # Never repair an activated generation in place. It may have consumers.
        active = root / 'active' / (manifest['selection']['kind'] + '-' + manifest['selection']['model_id'] + '.json')
        try:
            current = json.loads(read_bytes(active, cache))
        except FileNotFoundError:
            current = None
        if missing and isinstance(current, dict) and current.get('release_sha256') == digest:
            raise ValueError('active_generation_damaged')
        if any(r.get('kind') == 'runtime_image' for r in missing):
            raise ValueError('incomplete_shared_image')
        storage = cache.Cache(root.parent.parent / 'cache/artifacts/v1')
        projections = {}
        for row in missing:
            if row.get('kind') not in {'runtime_image', 'runtime_link'}:
                mode = row['mode'] & 0o555
                if not storage.projection_present(row, mode):
                    projections[(row['sha256'], mode)] = row
        budget = check_space(parent, manifest, list(projections.values()))
        def copy_progress(event):
            if event.get('state') == 'transferring':
                # Check between chunks as well as before a whole-file copy.
                # At most one helper chunk can cross this floor before abort.
                fs = os.fstatvfs(parent)
                if fs.f_bavail * (fs.f_frsize or fs.f_bsize) < MIN_HEADROOM + budget['metadata_allowance_bytes']:
                    raise OSError(errno.ENOSPC, 'managed_space_floor_reached')
        storage = cache.Cache(root.parent.parent / 'cache/artifacts/v1', events=copy_progress)
        directories = {}
        def tree_fence():
            fence()
            for path, identity in directories.items():
                with cache.directory(path) as current:
                    now = os.fstat(current)
                    if (now.st_dev, now.st_ino) != identity:
                        raise ValueError('managed_directory_changed')
        for row in sorted(missing, key=lambda row: row.get('kind') == 'runtime_link'):
            fence()
            if boot_id() != expected_boot:
                raise ValueError('worker_boot_changed')
            destination = release / row['name']
            with durable_directory(destination.parent, cache) as out:
                # A nested mount must not evade the filesystem admission budget.
                info = os.fstat(out)
                if info.st_dev != os.fstat(parent).st_dev:
                    raise ValueError('managed_filesystem_changed')
                directories[destination.parent] = (info.st_dev, info.st_ino)
                if row.get('kind') == 'runtime_link':
                    # Reuse authenticated link publication; targets are declared
                    # physical members and all regular leaves precede aliases.
                    storage.materialize_link(link_artifact(row), destination,
                                             release, row['target'])
                    continue
                # Recheck actual remaining free space before each large copy.
                check_space(out, manifest, [] if storage.projection_present(row, row["mode"] & 0o555) else [row],
                            metadata_allowance_bytes=budget["metadata_allowance_bytes"])
                with storage.locked(row), storage.objects(row) as objects:
                    source = os.open(row['sha256'], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                     dir_fd=objects)
                    try:
                        cache.regular(source)
                        # Copy through the already-open destination descriptor.
                        # The complete directory map is checked once before activation.
                        fence()
                        if boot_id() != expected_boot:
                            raise ValueError('worker_boot_changed')
                        # Use the SAME descriptor whose filesystem was admitted;
                        # do not reopen the destination through mutable pathnames.
                        storage._publish_immutable(source, objects, out, destination.name, row, row['mode'] & 0o555)
                    finally:
                        os.close(source)
        tree_fence()
        with durable_directory(root / 'active', cache) as active_parent:
            info = os.fstat(active_parent)
            if info.st_dev != os.fstat(parent).st_dev:
                raise ValueError('managed_filesystem_changed')
            directories[root / 'active'] = (info.st_dev, info.st_ino)
        result = activate(root, manifest, expected_boot, cache, fence=tree_fence)
        return {'release': result, 'admission': budget}


def container_environment(worker_root, release, backend):
    if backend not in {'apptainer', 'udocker'}:
        raise ValueError('unsupported_container_backend')
    tools = worker_root / 'tools/udocker-1.3.17-bms4'
    env = dict(BMS_CONTAINER_BACKEND=backend,
               BMS_SHARED_WEIGHTS_MODE='cow' if backend == 'udocker' else 'ro',
               BMS_RUNTIME_IMAGE_STORE=str(worker_root / 'cache/runtime-images'),
               BMS_CONTAINER_WORK_ROOT=str(worker_root / 'container-workspaces'))
    if backend == 'udocker':
        env.update(BMS_CONTAINER_EXECUTABLE=str(release / 'bin/bms-container'),
                   BMS_NEXTFLOW_EXECUTABLE=str(release / 'bin/bms-nextflow'),
                   BMS_UDOCKER=str(tools / 'bin/udocker'),
                   UDOCKER_BIN=str(tools / 'engines/bin'), UDOCKER_LIB=str(tools / 'engines/lib'),
                   UDOCKER_DIR=str(worker_root / 'container-workspaces/udocker'),
                   UDOCKER_EXECUTION_MODE='P1')
    return env


PROBE_OCI = 'docker://python@sha256:97983fa8cc88343512862c62307159a82261c3528dc025f79e5a3f7af43e50b4'
CUDA_MIN_DRIVER_VERSION = 13000
CUDA_PROBE = (
    "import ctypes; c=ctypes.CDLL('libcuda.so.1'); assert c.cuInit(0)==0; "
    "n=ctypes.c_int(); assert c.cuDeviceGetCount(ctypes.byref(n))==0 and n.value>0; "
    "v=ctypes.c_int(); rc=c.cuDriverGetVersion(ctypes.byref(v)); "
    "print(f'BMS_CUDA_DRIVER_VERSION={v.value}' if rc==0 and v.value>0 else 'BMS_CUDA_DRIVER_VERSION=0'); "
    "print('BMS_CUDA_OK')"
)


def _parse_cuda_driver_version(stdout: str) -> int | None:
    for line in str(stdout or '').splitlines():
        if line.startswith('BMS_CUDA_DRIVER_VERSION='):
            raw = line.partition('=')[2].strip()
            if raw.isdigit():
                value = int(raw)
                return value if value > 0 else None
    return None


def canonical_probe_image(root, release):
    """Acquire once, publish/retain through the existing image authority."""
    import subprocess
    import tempfile
    root, release = Path(root), Path(release)
    sys.path.insert(0, str(release / 'lib'))
    from scripts.lib.runtime_image_lifecycle import (publish_leased_image, ensure_lease, object_path,
                                                     transaction, load_state, atomic_write)
    store = root.parent.parent / 'cache/runtime-images'
    record = root / 'probe-image.json'
    owner = 'critical-runtime-probe:' + hashlib.sha256(PROBE_OCI.encode()).hexdigest()
    # Recover a completed publication if interrupted before the acquisition
    # receipt was committed; do not pull a second timestamp-distinct SIF.
    if not record.exists() and store.exists():
        with transaction(store) as store:
            leases = [row for row in load_state(store)['leases'].values() if row['owner'] == owner]
        if leases:
            if len(leases) != 1 or len(leases[0]['identities']) != 1:
                raise ValueError('critical_probe_identity_mismatch')
            digest = next(iter(leases[0]['identities']))
            ensure_lease(store, [digest], owner=owner)
            atomic_write(record, json.dumps(dict(oci=PROBE_OCI, sha256=digest)))
    if record.exists():
        value = json.loads(record.read_text())
        if value['oci'] != PROBE_OCI:
            raise ValueError('critical_probe_identity_mismatch')
        ensure_lease(store, [value['sha256']], owner=owner)
        return object_path(store, value['sha256'])
    with tempfile.TemporaryDirectory(prefix='.probe-', dir=root) as temp:
        source = Path(temp) / 'probe.sif'
        subprocess.run(['apptainer', 'pull', '--disable-cache', str(source), PROBE_OCI],
                       capture_output=True, text=True, check=True, timeout=1800)
        with source.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        path, token, identities = publish_leased_image(source, store, digest, owner=owner)
        # Existing installation admission lock serializes acquisition. The
        # canonical image's durable lease survives retries and generation swaps.
        atomic_write(record, json.dumps(dict(oci=PROBE_OCI, sha256=digest)))
        return path


def verify_critical_execution(root, manifest):
    """Execute the selected real backend before atomically publishing readiness."""
    import subprocess
    release = release_path(root, manifest)
    critical = manifest['critical']
    if critical['schema'] != 'bms.critical-runtime.v2':
        raise ValueError('historical_critical_runtime_requires_v2_publication')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('NXF_', 'PYTHON', 'BMS_CONTAINER', 'UDOCKER'))}
    env.update(NXF_OFFLINE='true', NXF_VER=critical['nextflow_version'],
               NXF_HOME=str(release / 'nextflow/home'), PYTHONNOUSERSITE='1')
    version = subprocess.run([str(release / critical['entrypoints']['nextflow']), '-version'],
                             env=env, capture_output=True, text=True, check=True, timeout=120)
    if f"version {critical['nextflow_version']}" not in version.stdout:
        raise ValueError('critical_nextflow_version_mismatch')
    subprocess.run([str(release / critical['entrypoints']['python']), '-I', '-c',
                    'import encodings,ssl,json,ctypes; print("BMS_SUPPORT_OK")'],
                   env=env, capture_output=True, text=True, check=True, timeout=120)
    return qualify_container(root, release, env)


def qualify_container(root, release, env):
    import subprocess
    image = canonical_probe_image(root, release)
    for backend in ('apptainer', 'udocker'):
        if backend == 'udocker':
            # Reuse the byte-verified current installer owner, not a second
            # acquisition implementation or an executable masquerading as Apptainer.
            subprocess.run(['bash', str(release / 'lib/bootstrap_worker.sh'),
                            'udocker', str(root.parent.parent)], env=env,
                           capture_output=True, text=True, check=True, timeout=1800)
        selected_env = dict(env, **container_environment(root.parent.parent, release, backend))
        executable = selected_env.get('BMS_CONTAINER_EXECUTABLE', 'apptainer')
        try:
            result = subprocess.run([executable, 'exec', '--nv', str(image), 'python', '-c', CUDA_PROBE],
                                    env=selected_env, capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            if backend == 'apptainer':
                continue
            raise ValueError('CUDA container verification failed')
        if result.returncode == 0 and 'BMS_CUDA_OK' in result.stdout.splitlines():
            nextflow = qualify_nextflow(root, release, image, selected_env)
            if canonical_probe_image(root, release) != image:
                raise ValueError('critical_probe_identity_mismatch')
            qualification = dict(backend=backend, cuda='BMS_CUDA_OK', probe_image=str(image), nextflow=nextflow)
            driver_ver = _parse_cuda_driver_version(result.stdout)
            if driver_ver is not None:
                major, minor = driver_ver // 1000, (driver_ver % 1000) // 10
                formatted = f'{major}.{minor}'
                qualification['driver_version'] = formatted
                qualification['cuda_driver_version'] = str(driver_ver)
                if driver_ver < CUDA_MIN_DRIVER_VERSION:
                    warning = (
                        f'Host CUDA driver reports CUDA {formatted} ({driver_ver}) < 13.0 ({CUDA_MIN_DRIVER_VERSION}); '
                        'CUDA 13.x container images may require a newer host driver'
                    )
                    qualification['cuda_driver_warning'] = warning
                    print('BMS_CUDA_DRIVER_WARNING: ' + warning, file=sys.stderr)
            return qualification
    raise ValueError('CUDA container verification failed')


def qualify_nextflow(root, release, image, env):
    """Qualify native interpreter wrapping, not just a direct container exec.

    Disposable DSL, logs and work stay outside the immutable generation. This
    intentionally uses the published normal launcher (including its JVM flags),
    the authenticated shared config helper and the already leased probe image.
    """
    import shlex
    import subprocess
    import tempfile
    import shutil
    # The standalone CLI carries validated PurePosixPath identities; filesystem
    # reads need concrete Paths, without resolving or changing those identities.
    root, release = Path(root), Path(release)
    if __package__:
        from . import bms_remote_worker as owner
    else:
        # The standalone activation helper is outside the release. Load its
        # authenticated writer owner without caching inside immutable storage.
        owner_path = release / 'runner/bms_remote_worker.py'
        owner_spec = importlib.util.spec_from_file_location('_bms_probe_writer_owner', owner_path)
        if owner_spec is None or owner_spec.loader is None:
            raise ValueError('critical_nextflow_writer_owner_missing')
        owner = importlib.util.module_from_spec(owner_spec)
        exec(compile(owner_path.read_bytes(), str(owner_path), 'exec'), owner.__dict__)
    spec = importlib.util.spec_from_file_location(
        '_bms_probe_container_runtime', release / 'lib/scripts/lib/container_runtime.py')
    if spec is None or spec.loader is None:
        raise ValueError('critical_nextflow_config_helper_missing')
    helper = importlib.util.module_from_spec(spec)
    # SourceFileLoader.exec_module would cache bytecode inside the immutable
    # release. Execute the authenticated source without creating cache members.
    helper_path = release / 'lib/scripts/lib/container_runtime.py'
    exec(compile(helper_path.read_bytes(), str(helper_path), 'exec'), helper.__dict__)
    backend = env['BMS_CONTAINER_BACKEND']
    config = helper.nextflow_container_config(container_runtime={
        'backend': backend, 'executable': env.get('BMS_CONTAINER_EXECUTABLE', '')})

    def groovy(value):
        return "'" + value.replace('\\', '\\\\').replace("'", "\\'").replace('\n', '\\n') + "'"

    # Never manufacture the container identity on the host: native Apptainer or
    # bms-container must supply it inside each interpreted task.
    marker = ("os.environ.get('BMS_EXECUTING_IMAGE')" if backend == 'udocker' else
              "(os.environ.get('APPTAINER_CONTAINER') or os.environ.get('SINGULARITY_CONTAINER'))")
    processes = []
    for name, header in [('bash', '#!/bin/bash\n'), ('python', '#!/usr/bin/env python\n'),
                         ('headerless', '')]:
        body = ("import os, contextlib\n"
                "with open('result.txt', 'w') as out, contextlib.redirect_stdout(out):\n"
                f"    marker = {marker}\n"
                f"    assert marker == {str(image)!r}, ('not the selected container', marker)\n"
                f"    {CUDA_PROBE}\n"
                f"    print('BMS_NEXTFLOW_{name.upper()}_OK')\n"
                "    print(marker)\n")
        script = header + (body if name == 'python' else 'python -c ' + shlex.quote(body) + '\n')
        processes.append(f"process PROBE_{name.upper()} {{\n"
                         "  output: path 'result.txt'\n  script:\n"
                         f"  {groovy(script)}\n}}\n")
    pipeline = '\n'.join(processes) + '\nworkflow {\n' + ''.join(
        f'  PROBE_{name.upper()}()\n' for name in ('bash', 'python', 'headerless')) + '}\n'
    config += (f"\nprocess.container = {groovy(str(image))}\n"
               "process.containerOptions = '--nv'\nprocess.executor = 'local'\n"
               "process.cpus = 1\nprocess.maxForks = 1\nprocess.time = '1 min'\n"
               "executor.queueSize = 1\n")
    if backend == 'apptainer':
        config += 'apptainer.enabled = true\nsingularity.enabled = false\ndocker.enabled = false\n'
    # No TemporaryDirectory finalizer: unknown writer ownership must retain work.
    temp = Path(tempfile.mkdtemp(prefix='.nextflow-probe-', dir=root))
    process = None
    safe_to_remove = True
    scope = {
        'BMS_COMPONENT_CONTEXT': 'critical-nextflow-probe',
        'BMS_COMPONENT_JOB_ID': str(uuid.uuid4()),
        'BMS_COMPONENT_OUTPUT_DIR': str(temp),
    }
    identity = dict(boot_id=owner.boot_id(), component_scope=scope)

    def diagnostic(value):
        if isinstance(value, bytes):
            value = value.decode('utf-8', errors='replace')
        return str(value or '')[-4096:]

    try:
        (temp / 'main.nf').write_text(pipeline)
        (temp / 'nextflow.config').write_text(config)
        # This fixed Python/CUDA probe image has no procps. Qualify execution,
        # not optional resource metrics; scientific workflow tracing is unchanged
        # and covered separately against its own selected image/tool contract.
        command = [str(release / 'bin/bms-nextflow'), '-log', str(temp / 'nextflow.log'),
                   '-C', str(temp / 'nextflow.config'), 'run', str(temp / 'main.nf'),
                   '-work-dir', str(temp / 'work')]
        try:
            process = subprocess.Popen(command, cwd=temp, env=dict(env, **scope),
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       start_new_session=True)
            safe_to_remove = False
            identity.update(supervisor_pid=process.pid,
                            supervisor_start_ticks=owner.process_start_ticks(process.pid))
            owner.attempt_writers(identity)
            output, _ = process.communicate(timeout=300)
            if process.returncode:
                raise ValueError(f'critical_nextflow_failed: exit {process.returncode}; {diagnostic(output)}')
        except subprocess.TimeoutExpired as exc:
            raise ValueError(f'critical_nextflow_timeout: 300s; {diagnostic(exc.output)}') from exc
        except OSError as exc:
            raise ValueError(f'critical_nextflow_execution_error: {diagnostic(exc)}') from exc
        finally:
            if process is not None:
                try:
                    # Reuse the shared PID/start/boot-fenced owner, including
                    # scoped orphans, on success as well as exceptional exits.
                    if not owner.quiesce_writers(identity, timeout_seconds=5):
                        raise RuntimeError('writers remain active')
                    process.wait(timeout=5)
                    safe_to_remove = True
                except BaseException as exc:
                    raise ValueError(f'critical_nextflow_quiescence_unknown: retained {temp}; '
                                     f'{diagnostic(exc)}') from exc
                finally:
                    if process.stdout is not None:
                        process.stdout.close()
        wrappers = sorted((temp / 'work').glob('*/*/.command.run'))
        expected = {f'BMS_NEXTFLOW_{name}_OK' for name in ('BASH', 'PYTHON', 'HEADERLESS')}
        witnessed = set()
        engine = 'singularity' if backend == 'udocker' else 'apptainer'
        if len(wrappers) != 3:
            raise ValueError('critical_nextflow_missing_tasks')
        for wrapper in wrappers:
            command = wrapper.read_text()
            if not re.search(r'\b' + engine + r'\s+exec\b', command) or '.command.sh' not in command:
                raise ValueError('critical_nextflow_host_interpreter')
            output = (wrapper.parent / 'result.txt').read_text().splitlines()
            if 'BMS_CUDA_OK' not in output or str(image) not in output:
                raise ValueError('critical_nextflow_container_witness_missing')
            witnessed.update(expected.intersection(output))
        if witnessed != expected:
            raise ValueError('critical_nextflow_interpreter_witness_missing')
    finally:
        if safe_to_remove:
            shutil.rmtree(temp)
    return 'BMS_NEXTFLOW_INTERPRETERS_OK'


def activate(root, manifest, expected_boot, cache, fence=lambda: None):
    if boot_id() != expected_boot:
        raise ValueError('worker_boot_changed')
    digest = validate_manifest(manifest, cache)
    qualification = None
    result = observe(root, manifest, cache)
    if 'critical' in manifest and not result['critical']['compatible']:
        raise ValueError('critical_runtime_incompatible')
    if any(row['state'] != 'verified' for row in result['artifacts']):
        raise ValueError('incomplete_release')
    if 'critical' in manifest:
        try:
            existing = read_bytes(release_path(root, manifest) / 'manifest.json', cache)
        except FileNotFoundError:
            existing = None
        if existing is not None and existing != canonical(manifest):
            raise ValueError('critical_generation_identity_collision')
        qualification = verify_critical_execution(root, manifest)
        result["critical"]["observed"].update(qualification)
    # Weight copies and prepublished shared images are verified before activation.
    # The manifest records image identity, never another full managed SIF.
    # Prior content-addressed generations remain intact for explicit recovery.
    # Keep directory-entry durability ordered before active publication as well
    # as file fsyncs. No pre-activation failure may replace the prior identity.
    result['image_reference'] = (retain_managed_image_releases(root, manifest, cache)
        if any(row.get('kind') == 'runtime_image' for row in manifest['artifacts']) else None)
    with durable_directory(release_path(root, manifest), cache):
        pass
    publish(release_path(root, manifest) / 'manifest.json', manifest, cache)
    if boot_id() != expected_boot:
        raise ValueError('worker_boot_changed')
    fence()
    selection = manifest['selection']
    marker = {'release_sha256': digest}
    if 'critical' in manifest:
        marker['boot_id'] = expected_boot
        marker['qualification'] = qualification
    publish(root / 'active' / (selection['kind'] + '-' + selection['model_id'] + '.json'),
            marker, cache)
    # This process just verified the release and atomically published its marker.
    # Do not hash the entire Python release and spawn version probes again here.
    result['state'] = 'verified'
    return result


def bounded_native_check(release):
    """Project native-check coverage, never substitute installed bytes for a probe.

    Input is the existing observe/activation result, not a command descriptor.
    Native launch preflights are not yet bound to this sanitized manifest's
    selected immutable image and resources. In particular RFantibody's native
    check executes CUDA/DGL operations; it is not a file-presence check.
    """
    kind = release['selection']['kind']
    blockers = [] if release['state'] == 'verified' else ['managed_assets_not_verified']
    missing = ([] if kind == 'critical_runtime' else
               ['selected_image_native_preflight_binding'])
    if any(a.get('name') == 'containers/rfantibody.sif' for a in release.get('artifacts', [])):
        missing = ['scripts/check_rfantibody_runtime.py:operation_owned_gpu_probe_not_recorded']
    if kind == 'image':
        missing.append('complete_model_dependency_selection')
    if kind == 'workflow':
        missing.append('selected_native_component_probe_binding')
    return dict(state=('not_applicable' if kind == 'critical_runtime' else
                       'blocked' if blockers else 'unverified'),
                scope='native_runtime_preflight_only',
                authority='platform/api/tools/bms_managed_runtime.py:observe',
                missing_authorities=missing, blockers=blockers)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--cache-helper', required=True)
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location('cache_helper', args.cache_helper)
    if spec is None or spec.loader is None:
        raise ValueError('invalid_cache_helper')
    cache = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cache)
    root = PurePosixPath(args.root)
    if not root.is_absolute() or '..' in root.parts or root == PurePosixPath('/'):
        raise ValueError('invalid_root')
    payload = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(payload) > MAX_REQUEST_BYTES:
        raise RequestBudgetError('request_too_large')
    request = json.loads(payload)
    before = boot_id()
    if request['action'] == 'boot':
        result = {}
    elif request['action'] == 'observe':
        result = {'releases': [observe(root, resolve_manifest(m, root, cache), cache)
                               for m in request['manifests']]}
    elif request['action'] == 'bounded_check':
        releases = [observe(root, resolve_manifest(m, root, cache), cache)
                    for m in request['manifests']]
        for release in releases:
            release['native_readiness'] = bounded_native_check(release)
        result = {'releases': releases}
    elif request['action'] == 'install':
        result = install(root, resolve_manifest(request['manifest'], root, cache),
                         request['boot_id'], cache)
    elif request['action'] == 'admit':
        # Incoming + cache object (+ managed copy for weights), even for hits.
        # This short conservative preflight reserves nothing.
        result = admit(root, resolve_manifest(request['manifest'], root, cache),
                       request['boot_id'], cache)
    elif request['action'] == 'activate':
        with admission_lock(root, cache) as (_, fence):
            result = {'release': activate(root, resolve_manifest(request['manifest'], root, cache),
                                          request['boot_id'], cache, fence=fence)}
    else:
        raise ValueError('unsupported_action')
    if boot_id() != before:
        raise ValueError('worker_boot_changed')
    print(json.dumps(result | {'boot_id': before}))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Paths, request contents and transport URLs never enter diagnostic output.
        # Declared-budget failures report their closed-set code, never a bare type.
        error = exc.code if isinstance(exc, RequestBudgetError) else type(exc).__name__
        print(json.dumps({'state': 'failed', 'error': error}), file=sys.stderr)
        raise SystemExit(1)
