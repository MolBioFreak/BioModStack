#!/usr/bin/env python3
"""Explicit userspace execution of trusted, pinned BMS scientific images.

Upstream udocker P1 supplies path translation, not a namespace/security sandbox.
Canonical image bytes stay in the shared image authority. Private reflink rootfs
and input views preserve sources; a modified declared input invalidates the run.
The existing worker owns process quiescence, resources and result publication.
"""
from __future__ import annotations

import ctypes
import fcntl
import hashlib
import json
import selectors
import uuid
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

_HERE = Path(__file__).resolve()
for _path in (_HERE.parent, _HERE.parent.parent / 'runner', _HERE.parent.parent / 'lib', _HERE.parents[3]):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
from scripts.lib import runtime_image_views as views
from scripts.lib import runtime_image_lifecycle as lifecycle
from scripts.lib.shared_runtime_images import _directory, _file, _check_file
import bms_remote_worker as owner

LOOPBACK_HOSTS = '127.0.0.1 localhost\n::1 localhost ip6-localhost ip6-loopback\n'


def hosts_file_content(hostname=None):
    """Name resolution content for one execution container.

    The container's own hostname is mapped too: torch's rendezvous endpoint is
    built from the host name when the supervisor sets no MASTER_ADDR, and a name
    that resolves nowhere fails the run the same way `localhost` did.
    """
    hostname = os.uname().nodename if hostname is None else hostname
    return LOOPBACK_HOSTS + '127.0.0.1 ' + hostname + '\n'


def name_resolution_bindings(private, resolver=None, hostname=None):
    """Give the container working name resolution.

    udocker runs with --nosysdirs, which leaves /etc/hosts and /etc/resolv.conf
    as empty placeholders. Anything that resolves a name inside the container
    then fails: torch's rendezvous on localhost dies with gai error -3 before any
    rank starts, and in-container clients cannot reach a host by name. Bind a
    generated loopback hosts file, and the host resolver only when it actually
    carries configuration. No host hosts/resolver content is copied otherwise.
    """
    hosts = private / 'etc-hosts'
    hosts.write_text(hosts_file_content(hostname))
    hosts.chmod(0o444)
    bindings = [(str(hosts), '/etc/hosts')]
    resolver = Path('/etc/resolv.conf') if resolver is None else Path(resolver)
    if resolver.is_file() and resolver.stat().st_size > 0:
        bindings.append((str(resolver), '/etc/resolv.conf'))
    return bindings


def host_system_bindings(private):
    """Kernel interfaces plus name resolution for every container execution."""
    bindings = [(p, p) for p in ('/proc', '/sys', '/dev') if Path(p).exists()]
    bindings.extend(name_resolution_bindings(private))
    return bindings


@dataclass
class Invocation:
    image: str
    command: list[str]
    binds: list[tuple[str, str, str]] = field(default_factory=list)
    environment: dict[str, str] = field(default_factory=dict)
    gpu: bool = False
    cleanenv: bool = False
    home: str | None = None
    no_home: bool = False
    cwd: str | None = None
    writable: bool = False
    contain: bool = False


def parse_exec(args):
    binds, environment, flags = [], {}, {}
    i = 0
    valued = {'--bind', '-B', '--env', '--pwd', '--home'}
    boolean = {'--nv': 'gpu', '--cleanenv': 'cleanenv', '--no-home': 'no_home',
               '--writable-tmpfs': 'writable', '--contain': 'contain'}
    while i < len(args) and args[i].startswith('-'):
        word = args[i]
        if word == '--':
            i += 1
            break
        key, sep, value = word.partition('=')
        if key in boolean and not sep:
            flags[boolean[key]] = True
        elif key == '--containall' and not sep:
            flags['contain'] = True
            flags['cleanenv'] = True
            flags['no_home'] = True
        elif key in valued:
            if not sep:
                i += 1
                if i >= len(args):
                    raise ValueError('missing container option value: ' + key)
                value = args[i]
            if key in {'--bind', '-B'}:
                for bind in value.split(','):
                    parts = bind.split(':')
                    if len(parts) > 3 or not parts[0]:
                        raise ValueError('invalid container bind')
                    source = os.path.abspath(os.path.expandvars(parts[0]))
                    target = os.path.expandvars(parts[1]) if len(parts) > 1 else source
                    mode = parts[2] if len(parts) > 2 else 'rw'
                    if not PurePosixPath(target).is_absolute() or '..' in PurePosixPath(target).parts or mode not in {'ro', 'rw'}:
                        raise ValueError('invalid container bind target or mode')
                    binds.append((source, target, mode))
            elif key == '--env':
                for assignment in re.split(r',(?=[A-Za-z_][A-Za-z_0-9]*=)', value):
                    name, equal, text = assignment.partition('=')
                    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', name):
                        raise ValueError('invalid container environment key')
                    environment[name] = text if equal else os.environ.get(name, '')
            else:
                flags['cwd' if key == '--pwd' else 'home'] = value
        else:
            raise ValueError('unsupported userspace container option: ' + key)
        i += 1
    if len(args) - i < 2:
        raise ValueError('container exec requires an image and command')
    return Invocation(args[i], args[i + 1:], binds, environment, **flags)


def _managed_runtime_roots():
    """Return explicit allowlisted managed runtime roots for verified .img images."""
    roots = []
    for key in ('BMS_MANAGED_RUNTIME_ROOT', 'BMS_REMOTE_ROOT', 'BMS_CONTAINER_DIR'):
        raw = os.environ.get(key, '').strip()
        if not raw:
            continue
        candidate = Path(raw)
        if not candidate.is_absolute() or '..' in candidate.parts or candidate == Path('/'):
            continue
        try:
            if candidate.is_symlink() or not candidate.is_dir():
                continue
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved != Path('/'):
            roots.append((key, resolved))
    return roots


def _is_managed_runtime_img(path: Path) -> bool:
    """Allow only staged wf-clone-validation .img leaves inside an allowlisted runtime root."""
    if path.suffix != '.img' or not path.name or path.name.startswith('.'):
        return False
    for key, root in _managed_runtime_roots():
        if not path.is_relative_to(root):
            continue
        rel = path.relative_to(root).parts
        if len(rel) < 4 or rel[-2] != 'images':
            continue
        if key == 'BMS_CONTAINER_DIR':
            # <BMS_CONTAINER_DIR>/ngs/wf-clone-validation/[<version>/]images/<name>.img
            if (len(rel) in (4, 5)
                    and rel[:2] == ('ngs', 'wf-clone-validation')
                    and (len(rel) == 4 or (rel[2] and not rel[2].startswith('.')))):
                return True
        else:
            # <root>/.../containers/ngs/wf-clone-validation/[<version>/]images/<name>.img
            if len(rel) >= 5 and rel[-5:-1] == ('containers', 'ngs', 'wf-clone-validation', 'images'):
                return True
            if (len(rel) >= 6
                    and rel[-6:-3] == ('containers', 'ngs', 'wf-clone-validation')
                    and rel[-3] and not rel[-3].startswith('.')
                    and rel[-2] == 'images'):
                return True
    return False


def canonical_image(value, store):
    inherited = None
    if re.fullmatch(r'/proc/self/fd/[0-9]+', value):
        inherited = int(value.rsplit('/', 1)[1])
        path = Path(os.readlink(value))
    else:
        if '://' in value:
            raise ValueError('scientific exec requires a published local image, not an image download')
        raw = Path(value)
        if raw.suffix == '.img' and raw.is_absolute() and '..' not in raw.parts:
            if any(part.is_symlink() for part in (raw, *raw.parents)):
                raise ValueError('managed container image must not traverse a symlink')
            if _is_managed_runtime_img(raw):
                with _file(raw) as (fd, parent, info):
                    if stat.S_IMODE(info.st_mode) & 0o222:
                        raise ValueError('managed container image must be read-only')
                    digest = views._hash(fd)
                    _check_file(raw, fd, parent, info)
                return raw, digest
        path = raw.resolve(strict=True)
    try:
        relative = path.relative_to(store)
    except ValueError as exc:
        raise ValueError('container image is not a canonical published SIF') from exc
    if (len(relative.parts) != 4 or relative.parts[:2] != ('objects', 'sha256')
            or relative.name != 'runtime.sif' or not re.fullmatch('[0-9a-f]{64}', relative.parts[2])):
        raise ValueError('container image is not a canonical published SIF')
    with _file(path) as (fd, _, info):
        if inherited is not None:
            previous = os.fstat(inherited)
            if (previous.st_dev, previous.st_ino, previous.st_size, previous.st_ctime_ns) != (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns):
                raise ValueError('inherited image descriptor identity changed')
    return path, relative.parts[2]


def _recover_managed_img_stages(cache_root, digest):
    prefix = '.derive-' + digest + '-'
    with _directory(cache_root) as fd:
        for name in os.listdir(fd):
            if not name.startswith(prefix):
                continue
            suffix = name[len(prefix):]
            if len(suffix) != 32 or any(c not in '0123456789abcdef' for c in suffix):
                raise ValueError('unknown derivation staging name')
            with _directory(cache_root / name) as stage:
                if set(os.listdir(stage)) - {'rootfs', 'manifest.json'}:
                    raise ValueError('unknown derivation staging contents')
            views._remove(fd, name)
            os.fsync(fd)


def _derive_managed_img(store, digest, image_fd, image, image_parent, before, source_identity, extract, *, verification=None):
    cache_root = store / 'managed-img-views'
    with _directory(cache_root, create=True) as parent:
        _recover_managed_img_stages(cache_root, digest)
        path = cache_root / ('.rootfs-' + digest)
        if path.name in views._listdir(parent):
            return path, views.verify_derivation(path, source_identity, verification=verification, full=False)[1]
        name = '.derive-' + digest + '-' + uuid.uuid4().hex
        os.mkdir(name, 0o700, dir_fd=parent)
        stage = cache_root / name
        try:
            os.lseek(image_fd, 0, os.SEEK_SET)
            extract(image_fd, stage / 'rootfs')
            tree = {}
            original = views._inventory(stage / 'rootfs', freeze=True, identities=tree)
            frozen = {rel: dict(row) for rel, row in original.items()}
            for row in frozen.values():
                if row['kind'] in {'file', 'directory'}:
                    row['mode'] = (row['mode'] & ~0o222) | (0o400 if row['kind'] == 'file' else 0o500)
            _check_file(image, image_fd, image_parent, before)
            if stat.S_IMODE(before.st_mode) & 0o222:
                raise ValueError('managed container image must be read-only')
            manifest = {'schema_version': 1, 'source': source_identity, 'original': original, 'frozen': frozen}
            lifecycle.atomic_write(stage / 'manifest.json', json.dumps(manifest, sort_keys=True))
            with _file(stage / 'manifest.json') as (fd, _, _):
                os.fchmod(fd, 0o400)
                os.fsync(fd)
            with _directory(stage) as fd:
                os.fchmod(fd, 0o500)
                views._sync_filesystem(fd)
            stage_verification = {}
            views.verify_derivation(stage, source_identity, verification=stage_verification, full=False)
            if views.snapshot_tree(stage / 'rootfs') != tree:
                raise ValueError('derived rootfs integrity changed before publication')
            views._check_directory(cache_root, parent)
            if path.name in views._listdir(parent):
                raise ValueError('derivation appeared during publication')
            os.rename(name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
            with _directory(path) as published:
                envelope = views._identity(os.fstat(published))
            if (envelope[:-1] != stage_verification['envelope'][:-1]
                    or envelope[-1] < stage_verification['envelope'][-1]):
                raise ValueError('derived rootfs envelope changed during publication')
            stage_verification.update(path=str(path), envelope=envelope)
            views.verify_derivation(path, source_identity, verification=stage_verification, full=False)
            if views.snapshot_tree(path / 'rootfs') != tree:
                raise ValueError('derived rootfs integrity changed during publication')
        finally:
            if name in views._listdir(parent):
                views._remove(parent, name)
        if verification is not None:
            verification.update(stage_verification)
        return path, manifest


@contextmanager
def _managed_img_view(store, image, digest, workspace, extract, *, shared_files=None):
    """Extract/cache a verified read-only managed .img by SHA-256 and clone a private view."""
    if workspace == store or workspace.is_relative_to(store):
        raise ValueError('private execution workspace must be outside the image store')
    with _file(image) as (image_fd, image_parent, before):
        def check_source():
            _check_file(image, image_fd, image_parent, before)
            if stat.S_IMODE(before.st_mode) & 0o222:
                raise ValueError('managed container image must be read-only')
        check_source()
        if views._hash(image_fd) != digest:
            raise ValueError('managed container image digest changed before extraction')
        check_source()
        source_identity = {'kind': 'managed_img', 'sha256': digest, 'size': before.st_size}
        verification = {}
        with views._lock(store, 'managed-img-' + digest):
            derived, manifest = _derive_managed_img(
                store, digest, image_fd, image, image_parent, before, source_identity, extract,
                verification=verification,
            )
        with _directory(workspace, create=True) as parent:
            name = '.image-view-' + uuid.uuid4().hex
            os.mkdir(name, 0o700, dir_fd=parent)
            private = workspace / name / 'rootfs'
            try:
                if shared_files is None:
                    views._clone(derived / 'rootfs', private, manifest)
                else:
                    views._clone(derived / 'rootfs', private, manifest, shared_files=shared_files)
                views.verify_derivation(derived, source_identity, verification=verification, full=False)
                check_source()
                views._check_directory(workspace, parent)
                os.lseek(image_fd, 0, os.SEEK_SET)
                try:
                    yield {'rootfs': private, 'image': image, 'image_fd': image_fd, 'identity': source_identity}
                finally:
                    check_source()
                    views.verify_derivation(derived, source_identity, verification=verification, full=False)
            finally:
                views._remove(parent, name)


def _image_view(store, image, digest, workspace, *, shared_files=None):
    if image.suffix == '.img' and _is_managed_runtime_img(image):
        return _managed_img_view(store, image, digest, workspace, extract_sif, shared_files=shared_files)
    return views.private_image_view(store, digest, workspace, extract_sif, shared_files=shared_files)


# One extraction/partition implementation serves preload and normal execution.
sif_partition_offset = views.sif_partition_offset
extract_sif = views.extract_sif


# Finite inspection policy, independent of image size and scientific settings.
INSPECT_MAX_FILES = 32
INSPECT_MAX_BYTES = 1024 * 1024 * 1024
INSPECT_TIMEOUT = 120
INSPECT_METADATA_BYTES = 1024 * 1024


def inspect_paths(paths):
    if not paths or len(paths) > INSPECT_MAX_FILES or len(set(paths)) != len(paths):
        raise ValueError('inspection requires a bounded unique file roster')
    for path in paths:
        if (not path.startswith('/') or len(path.encode()) > 4096
                or any(c in path for c in '*?[]\\')
                or any(ord(c) < 32 or ord(c) == 127 for c in path)
                or any(p in {'', '.', '..'} or p.startswith('-') for p in path[1:].split('/'))):
            raise ValueError('inspection requires absolute normalized literal file paths')
    return tuple(paths)


def inspect_stream(command, fd, identity, deadline, consume, limit):
    """Bound both pipes; reap every descendant before returning to the lease owner."""
    process = subprocess.Popen(command, pass_fds=tuple(sorted(set(inherited_fds() + [fd]))),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, 'stdout')
            selector.register(process.stderr, selectors.EVENT_READ, 'stderr')
            sizes = {'stdout': 0, 'stderr': 0}
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('container file inspection timed out')
                for key, _ in selector.select(remaining):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    sizes[key.data] += len(chunk)
                    bound = limit if key.data == 'stdout' else INSPECT_METADATA_BYTES
                    if sizes[key.data] > bound:
                        raise ValueError('container file inspection exceeded byte limit')
                    if key.data == 'stdout':
                        consume(chunk)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('container file inspection timed out')
            if process.wait(timeout=remaining):
                raise ValueError('container file inspection command failed')
    finally:
        # main establishes subreaper ownership and signal cancellation. Never
        # unpin an image while even a reparented inspection child is alive.
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
        try:
            try:
                if not owner.quiesce_writers(identity, timeout_seconds=5):
                    os._exit(125)
            except BaseException:
                os._exit(125)  # Unknown quiescence must retain the durable lease.
            process.wait()
            # Reap adopted descendants too (main is the dedicated subreaper).
            while True:
                try:
                    if os.waitpid(-1, os.WNOHANG) == (0, 0):
                        break
                except ChildProcessError:
                    break
            process.stdout.close()
            process.stderr.close()
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)


def inspect_files(image_name, paths, identity):
    paths = inspect_paths(paths)
    store = Path(os.environ['BMS_RUNTIME_IMAGE_STORE'])
    if not store.is_absolute():
        raise ValueError('container store must be absolute')
    image, digest = canonical_image(image_name, store)
    lease_owner = 'inspect-files:' + uuid.uuid4().hex
    token, receipts = lifecycle.acquire_lease(store, [digest], owner=lease_owner)
    records = []
    try:
        with _file(image) as (fd, parent, before):
            def generation(info):
                return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            def check_source():
                _check_file(image, fd, parent, before)
                receipt = receipts[digest]
                if (stat.S_IMODE(before.st_mode) != 0o400 or before.st_nlink != 1
                        or stat.S_IMODE(os.fstat(parent).st_mode) != 0o500
                        or generation(before) != tuple(receipt[k] for k in
                            ('device', 'inode', 'size', 'mtime_ns', 'ctime_ns'))):
                    raise ValueError('inspected image generation changed')
                if re.fullmatch(r'/proc/self/fd/[0-9]+', image_name):
                    if generation(os.fstat(int(image_name.rsplit('/', 1)[1]))) != generation(before):
                        raise ValueError('inherited image descriptor identity changed')
            check_source()
            deadline = time.monotonic() + INSPECT_TIMEOUT
            def read_metadata(command):
                data = bytearray()
                inspect_stream(command, fd, identity, deadline, data.extend, INSPECT_METADATA_BYTES)
                return data.decode('utf-8')
            try:
                offset = sif_partition_offset(fd, read_metadata)
                for path in paths:
                    hashed = hashlib.sha256()
                    inspect_stream(['unsquashfs', '-no-progress', '-no-wildcards', '-o', offset,
                                    '-cat', f'/proc/self/fd/{fd}', path[1:]],
                                   fd, identity, deadline, hashed.update, INSPECT_MAX_BYTES)
                    records.append(f'{hashed.hexdigest()}  {path}\n')
            finally:
                check_source()
    finally:
        lifecycle.release_lease(store, token, owner=lease_owner)
    # No partial roster escapes on errors, replacement, cancellation or cleanup.
    sys.stdout.write(''.join(records))
    return 0


def snapshot(path, excluded=()):
    """Stable no-follow identities, excluding explicitly writable submounts."""
    return views.snapshot_tree(path, excluded=excluded)


_LAUNCH_SOURCE_RUNTIME_EXCLUDED = (
    '.nextflow',
    '.nextflow.log',
    *(f'.nextflow.log.{index}' for index in range(1, 10)),
    '.nextflow.pid',
    'component-root.log',
    'component-retries',
    'component-resumes',
)


def _is_launch_source_root(source: Path) -> bool:
    home = os.environ.get('BMS_HOME')
    if not home:
        return False
    try:
        return source == Path(home).resolve(strict=False)
    except OSError:
        return False


def _excluded_for_source(source: Path, writable: set[Path]) -> list[str]:
    excluded = [p.relative_to(source).as_posix() for p in writable if p != source and p.is_relative_to(source)]
    if _is_launch_source_root(source):
        excluded.extend(_LAUNCH_SOURCE_RUNTIME_EXCLUDED)
    return excluded


def _source_snapshot(source: Path, excluded=()):
    snap = snapshot(source, excluded)
    if _is_launch_source_root(source) and '.' in snap:
        # Nextflow and component_adapter run with cwd == BMS_HOME and write/rotate
        # excluded launch logs or runtime state directly under BMS_HOME. Keep every
        # non-excluded source entry and the root directory's inode/mode strictly pinned.
        root = snap['.']
        snap = dict(snap)
        snap['.'] = (root[0], root[1], root[2], root[-1])
    return snap


def _describe_snapshot_diff(before, after, *, limit=8):
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    modified = sorted(key for key in (set(before) & set(after)) if before[key] != after[key])
    parts = []
    for label, items in (('added', added), ('removed', removed), ('modified', modified)):
        if items:
            sample = ', '.join(items[:limit])
            if len(items) > limit:
                sample += f' (+{len(items) - limit} more)'
            parts.append(f'{label}=[{sample}]')
    if modified:
        first = modified[0]
        parts.append(f'first_diff({first}): {before[first]!r} -> {after[first]!r}')
    return ', '.join(parts) if parts else 'unknown'


def _weight_acquisition_object(path):
    # Pinned weight acquisitions share the filename runtime.sif, not the image
    # store or its execution/attestation contract. Declared weight roots only.
    for key in ('BMS_HOST_WEIGHTS', 'BMS_WEIGHTS'):
        root = os.environ.get(key)
        if root:
            objects = Path(root).resolve() / 'objects/sha256'
            if (path.name == 'runtime.sif' and path.parent.parent == objects
                    and len(path.parent.name) == 64
                    and all(c in '0123456789abcdef' for c in path.parent.name)):
                return True
    return False


def copy_input(source, target, guest, direct_images, *, writable=False, excluded=(), omitted=(), allocation=None):
    """Return source snapshot from the checked private CoW projection walk."""
    directories = []
    identities, cloned = {}, {}
    for parent, name, relative, info in views._walk_tree(source, excluded=(*excluded, *omitted)):
        link = os.readlink(name, dir_fd=parent) if stat.S_ISLNK(info.st_mode) else None
        identities[relative] = views._identity(info) + (link,)
        destination = target if relative == '.' else target / relative
        if stat.S_ISLNK(info.st_mode):
            assert link is not None
            original = source if relative == "." else source / relative
            resolved = original.resolve(strict=True)
            # Preserve external acquisition referents at their canonical bind;
            # the private view has a different directory depth from the layout.
            os.symlink(link if resolved.is_relative_to(source) else str(resolved), destination)
        elif stat.S_ISDIR(info.st_mode):
            destination.mkdir(mode=0o700)
            directories.append((destination, stat.S_IMODE(info.st_mode) | (0o200 if writable else 0)))
        elif (Path(name).suffix == '.sif' and not _weight_acquisition_object(
                source if relative == '.' else source / relative)):
            # SIFs remain original provenance capabilities, not copied storage.
            original = source if relative == '.' else source / relative
            canonical_image(str(original), Path(os.environ['BMS_RUNTIME_IMAGE_STORE']))
            destination.touch(mode=0o400)
            direct_images.append((str(original), str(PurePosixPath(guest) / relative)))
        else:
            with views._member(parent, name) as (fd, before):
                if not views._same(info, before):
                    raise ValueError('declared input changed during projection')
                key = (before.st_dev, before.st_ino)
                if key in cloned:
                    os.link(cloned[key], destination, follow_symlinks=False)
                    continue
                out = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    method = views.allocate_private_file(fd, out, before)
                    if allocation is not None:
                        counter = method + '_bytes'
                        allocation[counter] = allocation.get(counter, 0) + before.st_size
                    os.fchmod(out, stat.S_IMODE(before.st_mode) | (0o200 if writable else 0))
                    cloned[key] = destination
                finally:
                    os.close(out)
    for name in excluded:
        mountpoint = target / name
        mountpoint.parent.mkdir(parents=True, exist_ok=True)
        if (source / name).is_dir():
            mountpoint.mkdir(exist_ok=True)
        else:
            mountpoint.touch()
    for directory, mode in reversed(directories):
        directory.chmod(mode)
    return identities


def _unused_weight_paths(shared, selected):
    """Prune only unbound layout branches; never expose protected donor inodes."""
    if shared in selected:
        return []
    omitted, pending = [], [shared]
    while pending:
        parent = pending.pop()
        for child in parent.iterdir():
            if child in selected or any(child.is_relative_to(path) for path in selected):
                continue
            if any(path.is_relative_to(child) for path in selected) and child.is_dir() and not child.is_symlink():
                pending.append(child)
            else:
                omitted.append(child)
    return omitted


def project_bindings(requested, inputs, direct_images, *, shared=None, writable_overrides=(), weight_paths=None, allocation=None):
    """Shadow protected descendants of broad binds, preserving writable siblings.

    PRoot cannot enforce a kernel read-only bind. One private reflink projection
    is reused at every alias in this invocation; unsupported reflinks allocate
    independent private bytes through the shared image-view owner.
    Broad rw directories remain native and only protected descendants are shadowed.
    """
    requested = [(Path(source).resolve(strict=True), target, mode)
                 for source, target, mode in requested]
    roots = {source for source, _, mode in requested if mode == 'ro'}
    omitted = []
    if shared is not None:
        # Automatic cwd/home mounts are aliases, not requests to consume the
        # entire job union. Keep an empty shadow for unused branches so broad
        # writable binds still cannot reach immutable layout donors.
        explicit = writable_overrides if writable_overrides else requested
        selected = {Path(source).resolve(strict=True) for source, _, _ in explicit
                    if Path(source).resolve(strict=True).is_relative_to(shared)}
        if any(shared.is_relative_to(Path(source).resolve(strict=True)) and mode == 'ro'
               for source, _, mode in explicit):
            selected.add(shared)
        if weight_paths is not None:
            declared = {shared / member for member in weight_paths}
            # Narrow broad ancestor weight binds (such as shared itself or
            # shared/colabfold_cuda when only shared/colabfold_cuda/<bundle> is
            # declared) so unrelated sibling weight directories are never copied
            # in userspace CoW mode.
            narrowed_explicit = {
                path
                for path in selected
                if path != shared
                and not any(member != path and member.is_relative_to(path) for member in declared)
            }
            selected = declared | narrowed_explicit
        omitted = _unused_weight_paths(shared, selected)
        roots.add(shared)
    # Project each maximal protected root only once, including nested ro aliases.
    roots = sorted((root for root in roots if not any(root != other and root.is_relative_to(other)
                    for other in roots)), key=str)
    projected, guarded, strict_views, root_direct_images = {}, [], {}, {}
    writable = {Path(s).resolve(strict=True) for s, _, mode in writable_overrides if mode == "rw"}
    writable -= {source for source, _, mode in requested if mode == "ro"}
    def _record_direct(host_path, guest_path):
        pair = (str(host_path), str(guest_path))
        if pair not in direct_images:
            direct_images.append(pair)
    for index, source in enumerate(roots):
        view = inputs / str(index)
        writable_excluded = [p.relative_to(source).as_posix() for p in writable if p != source and p.is_relative_to(source)]
        runtime_omitted = list(_LAUNCH_SOURCE_RUNTIME_EXCLUDED) if _is_launch_source_root(source) else []
        excluded = [*writable_excluded, *runtime_omitted]
        # Guard the original layout, including omitted aliases, but allocate
        # private bytes only for this task's bindings.
        before = _source_snapshot(source, excluded)
        root_direct = []
        copy_input(source, view, str(source), root_direct, excluded=writable_excluded,
                   omitted=[*(p.relative_to(source).as_posix() for p in omitted if p.is_relative_to(source)),
                            *runtime_omitted],
                   writable=shared is not None and source.is_relative_to(shared), allocation=allocation)
        root_direct_images[source] = [Path(orig) for orig, _ in root_direct]
        for orig, host_guest in root_direct:
            _record_direct(orig, host_guest)
        after_projection = _source_snapshot(source, excluded)
        if after_projection != before:
            diff = _describe_snapshot_diff(before, after_projection)
            raise ValueError(f'declared input changed during projection (source={source}, {diff})')
        strict = any(mode == 'ro' and source == path for path, _, mode in requested)
        # The strict view snapshot is taken below, after the object mirrors hardlink into the view.
        guarded.append((source, before, view, snapshot(view, excluded) if strict else None))
        strict_views[source] = (strict, excluded)
        projected[source] = view
    # The selected weight layout already records its CAS identities. Reuse that
    # authority to shadow direct object aliases too, without copying/scanning the
    # cache or inventing an alias registry. Legacy local roots have no marker.
    aliases = dict(projected)
    if shared is not None and (shared / '.bms-weights.json').is_file():
        donor = next(root for root in roots if shared.is_relative_to(root))
        view = projected[donor] / shared.relative_to(donor)
        # One bind per object directory, not per object: a Boltz-2/ESMFold2 layout holds ~45,000 files, and a
        # volume per file overflowed ARG_MAX (udocker, then PRoot) and made PRoot's bind list unusable.
        # Each mirror hardlinks the same private view inodes, so a write through any CAS alias still lands
        # in the private projection and the existing postcheck sees it.
        members = {}
        for row in json.loads((shared / '.bms-weights.json').read_bytes()):
            if 'target' in row:
                continue
            digest = row['sha256']
            objects = shared.parent.parent / 'objects'
            candidates = [objects / 'sha256' / digest[:2] / digest,
                          objects / 'modes' / digest[:2] / (digest + '-' + format(row['mode'], '03o'))]
            for candidate in candidates:
                if candidate.is_file():
                    names = members.setdefault(candidate.parent, {})
                    private = view / row['name']
                    if private.is_file():
                        names[candidate.name] = private
        for number, (directory, names) in enumerate(sorted(members.items(), key=lambda item: str(item[0]))):
            mirror = inputs / ('objects-' + str(number))
            mirror.mkdir(mode=0o700)
            for name, private in names.items():
                os.link(private, mirror / name, follow_symlinks=False)
            aliases[directory] = mirror
        # The mirrors' hardlinks changed link count and ctime of the view's files; the strict postcheck
        # must compare against the view as the container will see it.
        guarded = [(source, before, view, snapshot(view, strict_views[source][1]) if strict_views[source][0] else None)
                   for source, before, view, _ in guarded]
    volumes, shadows = [], []
    for source, target, mode in requested:
        donor = next((root for root in roots if source.is_relative_to(root)), None)
        if donor is not None:
            donor_direct = root_direct_images.get(donor, ())
            if source in donor_direct:
                # Remapped or direct :ro SIF bind: expose the real canonical SIF
                # directly at target rather than the 0-byte placeholder stub.
                volumes.append((str(source), target))
                _record_direct(source, target)
            else:
                volumes.append((str(projected[donor] / source.relative_to(donor)), target))
                for orig in donor_direct:
                    if orig.is_relative_to(source):
                        _record_direct(orig, PurePosixPath(target) / orig.relative_to(source))
        else:
            volumes.append((str(source), target))
            for protected, view in aliases.items():
                if protected.is_relative_to(source):
                    shadow_target = str(PurePosixPath(target) / protected.relative_to(source))
                    protected_direct = root_direct_images.get(protected, ())
                    if protected in protected_direct:
                        shadows.append((str(protected), shadow_target))
                        _record_direct(protected, shadow_target)
                    else:
                        shadows.append((str(view), shadow_target))
                        for orig in protected_direct:
                            if orig.is_relative_to(protected):
                                _record_direct(orig, PurePosixPath(shadow_target) / orig.relative_to(protected))
    # Later nested binds must override *every* broad alias, including auto-mounts/home.
    volumes.extend(shadows)
    # Absolute scientific paths/symlink referents must see the same private view,
    # even when the declared guest target is different from the host path.
    volumes.extend((str(source) if source in root_direct_images.get(source, ()) else str(view),
                    str(source)) for source, view in aliases.items())
    # Explicit native cache/output binds remain writable through every alias of
    # a protected ancestor. Automatic cwd/home mounts are not override authority.
    for source, target, mode in writable_overrides:
        if mode != 'rw':
            continue
        source = Path(source).resolve(strict=True)
        if source not in writable or not any(source.is_relative_to(root) for root in roots):
            continue
        volumes.append((str(source), target))
        volumes.append((str(source), str(source)))
        for ancestor, guest, _ in requested:
            if source != ancestor and source.is_relative_to(ancestor):
                volumes.append((str(source), str(PurePosixPath(guest) / source.relative_to(ancestor))))
    # Keep explicit writable cache/output submounts more specific than a broad
    # protected alias. Equal guest targets retain last-writer projection order.
    volumes.sort(key=lambda volume: len(PurePosixPath(volume[1]).parts))
    for source, target, mode in requested:
        if mode == 'ro' and source not in projected:
            donor = next(root for root in roots if source.is_relative_to(root))
            view = projected[donor] / source.relative_to(donor)
            excluded = _excluded_for_source(source, writable)
            guarded.append((source, _source_snapshot(source, excluded), view, snapshot(view, excluded)))
    guarded = [(source, _without_writable(before, source, writable), view,
                _without_writable(original, source, writable) if original is not None else None)
               for source, before, view, original in guarded]
    return volumes, guarded


def _without_writable(records, source, writable):
    prefixes = ['./' + path.relative_to(source).as_posix() for path in writable
                if path != source and path.is_relative_to(source)]
    return {name: row for name, row in records.items()
            if not any(name == prefix or name.startswith(prefix + '/') for prefix in prefixes)}


def inherited_fds():
    result = []
    for name in os.listdir('/proc/self/fd'):
        fd = int(name)
        try:
            if fd > 2 and not fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC:
                result.append(fd)
        except OSError:
            pass
    return result


def nvidia_libraries():
    result = {}
    for line in subprocess.check_output(['ldconfig', '-p'], text=True).splitlines():
        if '=>' not in line or 'x86-64' not in line:
            continue
        name = line.split()[0]
        if name.startswith(('libcuda.', 'libnvidia-')):
            result[name] = str(Path(line.split('=>', 1)[1].strip()).resolve(strict=True))
    if 'libcuda.so.1' not in result:
        raise ValueError('NVIDIA driver library unavailable')
    return result


def nvidia_bindings(rootfs):
    """Expose the host driver and its optional telemetry CLI together.

    The image need not ship nvidia-smi. Its absence on the host remains an
    observation limitation, not a new execution requirement.
    """
    directory = rootfs / '.bms-nvidia'
    directory.mkdir(exist_ok=True)
    files = nvidia_libraries()
    executable = shutil.which('nvidia-smi')
    if executable:
        files['nvidia-smi'] = str(Path(executable).resolve(strict=True))
    bindings = []
    for name, source in files.items():
        (directory / name).touch(exist_ok=True)
        bindings.append((source, '/.bms-nvidia/' + name))
    return bindings


def run_owned(command, environment, pass_fds, identity):
    process = subprocess.Popen(command, env=environment, pass_fds=tuple(sorted(set(pass_fds))))
    try:
        result = process.wait()
        if not owner.quiesce_writers(identity, timeout_seconds=5):
            os.write(2, b'Container writers remain active; retaining execution storage\n')
            os._exit(125)  # Do not release image lease/storage under a live writer.
        return result
    finally:
        if process.poll() is None:
            if not owner.quiesce_writers(identity, timeout_seconds=5):
                os._exit(125)
            process.wait()


def task_weight_paths(directory):
    """Optional compiler placement hint; old/opaque callers retain bind scope."""
    try:
        value = json.loads((directory / '.bms-task-weights').read_text())
        if isinstance(value, list) and all(isinstance(p, str) and p and
                not PurePosixPath(p).is_absolute() and '..' not in PurePosixPath(p).parts for p in value):
            return value
    except (OSError, ValueError):
        pass
    return None


def execute(invocation, identity):
    store = Path(os.environ['BMS_RUNTIME_IMAGE_STORE'])
    workspace = Path(os.environ['BMS_CONTAINER_WORK_ROOT'])
    if not store.is_absolute() or not workspace.is_absolute():
        raise ValueError('container stores must be absolute')
    image, digest = canonical_image(invocation.image, store)
    original_fds = inherited_fds()
    shared_files = []
    with _image_view(store, image, digest, workspace, shared_files=shared_files) as view:
        rootfs = view['rootfs']
        private = rootfs.parent
        inputs = private / 'inputs'
        inputs.mkdir(mode=0o700)
        guarded, volumes, direct_images = [], [], []
        cwd = Path.cwd()
        if not invocation.contain:
            volumes.append((str(cwd), str(cwd)))
            # Nextflow normally auto-mounts absolute targets of staged symlinks.
            for node in cwd.iterdir():
                if node.is_symlink():
                    try:
                        resolved = node.resolve(strict=True)
                    except FileNotFoundError:
                        # Nextflow stages optional-input sentinels (for example
                        # NO_MSA or NO_TARGET_PDB) as dangling symlinks; leave
                        # the link visible in cwd without auto-mounting a target.
                        continue
                    mount = resolved if resolved.is_dir() else resolved.parent
                    volumes.append((str(mount), str(mount)))
        volumes.extend(host_system_bindings(private))
        if invocation.home is not None:
            home_parts = invocation.home.split(':')
            if len(home_parts) > 2:
                raise ValueError('invalid home mapping')
            home_source = str(Path(home_parts[0]).resolve(strict=True))
            home_guest = home_parts[1] if len(home_parts) == 2 else '/root'
            volumes.append((home_source, home_guest))
        else:
            home_guest = '/root'
        shared = os.environ.get('BMS_SHARED_WEIGHTS_ROOT')
        shared = Path(shared).resolve(strict=True) if shared else None
        requested = [(source, target, 'rw') for source, target in volumes] + invocation.binds
        allocation = {'reflink_bytes': 0, 'copy_bytes': 0}
        volumes, guarded = project_bindings(requested, inputs, direct_images, shared=shared,
                                            writable_overrides=invocation.binds, weight_paths=task_weight_paths(cwd),
                                            allocation=allocation)
        # Logical reflink bytes are shared extents, not newly allocated bytes.
        # Full-copy bytes are per-task transient scratch, not persistent CAS.
        os.write(2, ('BMS_PRIVATE_INPUT_ALLOCATION ' + json.dumps(allocation, sort_keys=True) + '\n').encode())
        direct_set = set(direct_images)
        volumes = [pair for pair in volumes if pair not in direct_set]
        volumes.extend(direct_images)
        # Bind the canonical object directory, not only the SIF: attestation
        # verifies its real 0500 parent as well as the file's inode and ctime.
        # This is one CAS object, not the store or derived-rootfs authority.
        volumes.append((str(image.parent), str(image.parent)))
        extra = dict(invocation.environment)
        for prefix in ('SINGULARITYENV_', 'APPTAINERENV_'):
            for name, value in os.environ.items():
                if name.startswith(prefix):
                    extra.setdefault(name[len(prefix):], value)
        extra.update(BMS_EXECUTING_IMAGE=str(image), BMS_EXECUTING_IMAGE_SHA256=digest,
                     BMS_EXECUTING_IMAGE_FD=str(view['image_fd']), PYTHONDONTWRITEBYTECODE='1')
        if invocation.home is not None or invocation.no_home:
            extra['HOME'] = home_guest
        # SIF environment first, caller's explicit environment second, as in
        # Apptainer. External-rootfs udocker does not load SIF metadata itself.
        script = ['#!/bin/bash', 'set -e',
                  'for f in /.singularity.d/env/*.sh; do [ ! -f "$f" ] || source "$f"; done']
        script += ['export ' + key + '=' + shlex.quote(value) for key, value in extra.items()]
        if invocation.gpu:
            volumes.extend(nvidia_bindings(rootfs))
            script.append('export LD_LIBRARY_PATH="/.bms-nvidia${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"')
            script.append('export PATH="/.bms-nvidia${PATH:+:$PATH}"')
        script.append('exec "$@"')
        entry = rootfs / '.bms-exec.sh'
        entry.write_text('\n'.join(script) + '\n')
        entry.chmod(0o700)
        mapping = private / 'lazy-files.map'
        mapping.write_bytes(b''.join(os.fsencode(upper) + b'\0' + os.fsencode(lower) + b'\0'
                                     for upper, lower in shared_files))
        mapping.chmod(0o600)
        environment = dict(os.environ)
        environment['BMS_PROOT_COW_MAP'] = str(mapping)
        environment.update(UDOCKER_DIR=str(private / 'udocker'), UDOCKER_TMP=str(private / 'tmp'),
                           UDOCKER_DEFAULT_EXECUTION_MODE='P1', UDOCKER_LOGLEVEL='0',
                           UDOCKER_TARBALL='file:///nonexistent/no-runtime-downloads')
        Path(environment['UDOCKER_TMP']).mkdir(mode=0o700)
        launcher = Path(environment['BMS_UDOCKER'])
        if not launcher.is_absolute() or not launcher.is_file():
            raise ValueError('pinned udocker launcher unavailable')
        cwd_bound = any(
            str(cwd) == target or PurePosixPath(str(cwd)).is_relative_to(PurePosixPath(target))
            for _, target, _ in invocation.binds
        )
        workdir = invocation.cwd or (str(cwd) if (not invocation.contain or cwd_bound) else '/')
        command = [str(launcher), '--allow-root', 'run', '--nobanner', '--nosysdirs', '--containerauth',
                   '--location=' + str(rootfs), '--workdir=' + workdir]
        if not invocation.cleanenv:
            command.append('--hostenv')
        else:
            command.extend('--env=' + k + '=' + v for k, v in environment.items() if k.startswith('BMS_'))
        # Preserve order: explicit nested mappings override their wider parents.
        command.extend('--volume=' + source + ':' + target for source, target in volumes)
        command += ['bms-pinned-image', '/bin/bash', '/.bms-exec.sh', *invocation.command]
        result = run_owned(command, environment, original_fds + [view['image_fd']], identity)
        writable = {Path(s).resolve(strict=True) for s, _, mode in invocation.binds if mode == "rw"}
        writable -= {Path(s).resolve(strict=True) for s, _, mode in invocation.binds if mode == "ro"}
        for source, before, projected, original_view in guarded:
            excluded = _excluded_for_source(source, writable)
            after_source = _source_snapshot(source, excluded)
            if after_source != before:
                diff = _describe_snapshot_diff(before, after_source)
                raise ValueError(f'declared scientific input changed during execution (source={source}, {diff})')
            if original_view is not None:
                after_view = snapshot(projected, excluded)
                if after_view != original_view:
                    diff = _describe_snapshot_diff(original_view, after_view)
                    raise ValueError(
                        f'declared scientific input changed during execution (projected={projected} from {source}, {diff})'
                    )
        return result


class Cancelled(BaseException):
    def __init__(self, signum):
        self.signum = signum


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ['--version']:
        print('bms-container 1 (udocker P1; private-copy-on-write inputs)')
        return 0
    if args and args[0] == 'exec':
        invocation = parse_exec(args[1:])
    elif args and args[0] == 'inspect-files' and len(args) >= 3:
        inspect_paths(args[2:])
        invocation = None
    else:
        raise ValueError('expected exec or inspect-files IMAGE ABSOLUTE_PATH...')
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise RuntimeError('cannot establish container child ownership')
    identity = dict(boot_id=owner.boot_id(), supervisor_pid=os.getpid(),
                    supervisor_start_ticks=owner.process_start_ticks(os.getpid()))
    stopping = []
    def stop(signum, frame):
        if stopping:
            return
        stopping.append(signum)
        if not owner.quiesce_writers(identity, timeout_seconds=5):
            os._exit(125)
        raise Cancelled(signum)
    previous = {number: signal.signal(number, stop) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        if invocation is None:
            return inspect_files(args[1], args[2:], identity)
        return execute(invocation, identity)
    except Cancelled as exc:
        return 128 + exc.signum
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print('BMS container execution failed: ' + str(exc), file=sys.stderr)
        sys.exit(125)
