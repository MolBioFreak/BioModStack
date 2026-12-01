"""Derived rootfs and private execution views under the shared image authority.

Trusted extractors/engines only: this is source preservation, not a sandbox.
Prefer reflinks; unsupported filesystems receive independent byte copies.
No SIF copies, writable donor hardlinks or second reference store.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import json
import os
import stat
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from .shared_runtime_images import (
    SharedRuntimeImageError as Error, _absolute, _digest, _directory, _file,
    _check_file, _check_directory, _hash, _same, _identity, _is_overlayfs_dev, _member,
    _DIRECTORY_FLAGS, _lock,
)
from . import runtime_image_lifecycle as lifecycle


def parallel_workers():
    """Use 80% of this host's cores for cold extraction and explicit audits."""
    return max(1, int((os.cpu_count() or 1) * 0.8))

FICLONE = 0x40049409


class CoWUnavailable(Error):
    """The selected source/workspace filesystem cannot provide reflinks."""


def derived_path(root, digest):
    return lifecycle.object_path(root, digest).parent.parent / (".rootfs-" + _digest(digest))


def _remove(parent, name):
    """Remove only a caller-owned tree, never traverse a symlink."""
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if stat.S_ISDIR(info.st_mode):
        # Engines may leave private directories mode000. Restore traversal
        # without following a substituted symlink, then pin the directory.
        os.chmod(name, 0o700, dir_fd=parent, follow_symlinks=False)
        fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
        try:
            if (os.fstat(fd).st_dev, os.fstat(fd).st_ino) != (info.st_dev, info.st_ino):
                raise Error('cleanup directory replaced')
            os.fchmod(fd, 0o700)
            for child in os.listdir(fd):
                _remove(fd, child)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=parent)
    else:
        os.unlink(name, dir_fd=parent)


def _walk_tree(path, *, excluded=()):
    """Walk once using held no-follow ancestry; reject replacement/mutation.

    Yielded parent FDs are borrowed only until the next iteration. No regular
    bytes are read. A write-and-restore still changes ctime and fails recheck.
    """
    path = _absolute(path)
    def walk(parent, name, relative):
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        kind = stat.S_IFMT(before.st_mode)
        if kind not in {stat.S_IFDIR, stat.S_IFREG, stat.S_IFLNK}:
            raise Error('unsupported input file type')
        if kind == stat.S_IFDIR:
            fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
            try:
                if not _same(before, os.fstat(fd)):
                    raise Error('tree directory changed')
                yield parent, name, relative, before
                for child in sorted(os.listdir(fd)):
                    child_relative = relative + '/' + child
                    if child_relative.removeprefix('./') not in excluded:
                        yield from walk(fd, child, child_relative)
                if not _same(before, os.fstat(fd)):
                    raise Error('tree directory membership changed')
            finally:
                os.close(fd)
        else:
            yield parent, name, relative, before
        if not _same(before, os.stat(name, dir_fd=parent, follow_symlinks=False)):
            raise Error('tree member changed')
    with _directory(path.parent) as parent:
        yield from walk(parent, path.name, '.')
        _check_directory(path.parent, parent)


def snapshot_tree(path, *, excluded=()):
    return {relative: _identity(info) + (
                os.readlink(name, dir_fd=parent) if stat.S_ISLNK(info.st_mode) else None,)
            for parent, name, relative, info in _walk_tree(path, excluded=excluded)}


def _inventory(path, *, freeze=False, identities=None):
    """No-follow content/mode inventory; optionally freeze extracted inodes.

    Original modes are retained separately and restored only on private views.
    Hardlinks are allowed only when every link is contained in this rootfs.
    """
    entries, links, original_modes, hashes = {}, {}, {}, {}
    stamps, pending, members = {}, {}, {}

    def record(relative, info, target=None):
        members['.' if relative == '.' else './' + relative] = _identity(info) + (target,)

    def readable(parent, name, bits):
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        key = (info.st_dev, info.st_ino) if stat.S_ISREG(info.st_mode) else ("dir", parent, name)
        original_modes.setdefault(key, stat.S_IMODE(info.st_mode))
        if freeze and stat.S_IMODE(info.st_mode) & bits != bits:
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise Error('unreadable extracted hardlink requires extractor normalization')
            os.chmod(name, stat.S_IMODE(info.st_mode) | bits,
                     dir_fd=parent, follow_symlinks=False)
        return original_modes[key]

    def walk(parent, name, prefix):
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            raise Error('derived rootfs directory is not a directory')
        mode = readable(parent, name, 0o500)
        fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
        try:
            before = os.fstat(fd)
            if info.st_dev != before.st_dev or (not _is_overlayfs_dev(before.st_dev) and info.st_ino != before.st_ino):
                raise Error('derived rootfs directory changed')
            record(prefix, before)
            names = sorted(os.listdir(fd))
            entries[prefix] = {"kind": "directory", "mode": mode}
            for child in names:
                rel = child if prefix == "." else prefix + "/" + child
                info = os.stat(child, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    walk(fd, child, rel)
                elif stat.S_ISLNK(info.st_mode):
                    target = os.readlink(child, dir_fd=fd)
                    entries[rel] = {"kind": "symlink", "target": target}
                    record(rel, info, target)
                    if not _same(info, os.stat(child, dir_fd=fd, follow_symlinks=False)):
                        raise Error("derived symlink changed")
                elif stat.S_ISREG(info.st_mode):
                    mode = readable(fd, child, 0o400)
                    with _member(fd, child) as (source, observed):
                        stamp = _identity(observed)
                        row = {"kind": "file", "mode": mode, "size": observed.st_size}
                        record(rel, observed)
                        key = (observed.st_dev, observed.st_ino)
                        links.setdefault(key, []).append((rel, observed.st_nlink))
                        entries[rel] = row
                        stamps[rel] = stamp
                        pending.setdefault(stamp, rel)
                else:
                    raise Error("unsupported special entry in extracted rootfs: " + rel)
            if not _same(before, os.fstat(fd)) or not _same(
                    before, os.stat(name, dir_fd=parent, follow_symlinks=False)):
                raise Error("derived directory membership changed")
        finally:
            os.close(fd)
    with _directory(path.parent) as parent:
        walk(parent, path.name, '.')
        _check_directory(path.parent, parent)
    if pending:
        # One hash per unique inode, in parallel, each re-checked against the
        # identity observed during the walk so a swap cannot be hashed as if it
        # were the frozen member.
        def digest_member(item):
            stamp, rel = item
            with _file(path / rel) as (fd, parent, before):
                if _identity(before) != stamp:
                    raise Error('derived rootfs member changed before hashing')
                digest = _hash(fd)
                _check_file(path / rel, fd, parent, before)
                return stamp, digest

        with ThreadPoolExecutor(max_workers=parallel_workers()) as pool:
            for stamp, digest in pool.map(digest_member, sorted(pending.items())):
                hashes[stamp] = digest
    for rel, stamp in stamps.items():
        entries[rel]['sha256'] = hashes[stamp]
    for group in links.values():
        if any(count != len(group) for _, count in group):
            raise Error("derived rootfs has an external hardlink")
        for rel, _ in group[1:]:
            entries[rel]["hardlink"] = group[0][0]
    if freeze:
        frozen_inodes = {}
        for rel, row in sorted(entries.items(), reverse=True):
            target = path if rel == "." else path / rel
            member = '.' if rel == '.' else './' + rel
            expected = members[member][:-1]
            if row["kind"] == "symlink":
                continue
            with (_file(target) if row["kind"] == "file" else
                  _directory(target)) as opened:
                fd = opened[0] if row["kind"] == "file" else opened
                before = os.fstat(fd)
                key = (before.st_dev, before.st_ino) if row["kind"] == "file" else ("dir", rel)
                expected = frozen_inodes.get(key, expected)
                actual = _identity(before)
                if actual != expected:
                    raise Error(
                        f'derived rootfs integrity changed before freezing '
                        f'(member={rel}, kind={row["kind"]}, expected={expected}, actual={actual})'
                    )
                mode = (row["mode"] & ~0o222) | (
                    0o400 if row["kind"] == "file" else 0o500)
                if key not in frozen_inodes:
                    os.fchmod(fd, mode)
                after = os.fstat(fd)
                # chmod changes mode and ctime only. Byte identity, link count
                # and reachable no-follow inode must survive the actual freeze.
                stamp = _identity(after)
                if (stamp[:2] != expected[:2] or stamp[3:6] != expected[3:6]
                        or after.st_mode != stat.S_IFMT(before.st_mode) | mode
                        or stamp[-1] < expected[-1]
                        or not _same(after, os.stat(target, follow_symlinks=False))):
                    raise Error('derived rootfs integrity changed while freezing')
                if row["kind"] == "file":
                    _check_file(target, fd, opened[1], after)
                else:
                    _check_directory(target, fd)
                frozen_inodes[key] = stamp
                members[member] = stamp + (None,)
    if identities is not None:
        identities.update(members)
    return entries


def verify_derivation(path, identity, *, verification=None, full=True):
    """Explicit byte audit by default; routine use only reads publication metadata.

    full=False retains the existing manifest/source generation and envelope. It
    does not seek silent later leaf corruption or take standalone tree snapshots;
    private cloning checks the required source members at the actual operations.
    """
    try:
        return _verify_derivation(path, identity, verification=verification, full=full)
    except (ValueError, TypeError, KeyError) as exc:
        raise Error('invalid derived rootfs metadata') from exc


def _verify_derivation(path, identity, *, verification=None, full=True):
    with _directory(path) as fd:
        envelope = _identity(os.fstat(fd))
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o500 or set(os.listdir(fd)) != {"rootfs", "manifest.json"}:
            raise Error("invalid derived rootfs envelope")
        with _directory(path / 'rootfs') as tree_fd:
            root_identity = _identity(os.fstat(tree_fd))
            if stat.S_IMODE(os.fstat(tree_fd).st_mode) & 0o222:
                raise Error('derived rootfs integrity changed')
        with _file(path / "manifest.json") as (meta, parent, before):
            if stat.S_IMODE(before.st_mode) != 0o400 or before.st_nlink != 1:
                raise Error("invalid derived rootfs metadata")
            if verification:
                if (verification['path'] != str(path) or verification['source'] != identity
                        or verification['envelope'] != envelope
                        or verification['metadata'] != _identity(before)
                        or (full and snapshot_tree(path / 'rootfs') != verification['tree'])
                        or (not full and root_identity != verification['root'])):
                    raise Error('derived rootfs integrity changed')
                _check_file(path / 'manifest.json', meta, parent, before)
                _check_directory(path, fd)
                if envelope != _identity(os.fstat(fd)):
                    raise Error('derived rootfs envelope changed')
                return verification['receipt'], verification['manifest']
            metadata_hash = _hash(meta) if full else None
            os.lseek(meta, 0, os.SEEK_SET)
            with os.fdopen(os.dup(meta)) as stream:
                manifest = json.load(stream, object_pairs_hook=lifecycle._unique_keys)
            _check_file(path / "manifest.json", meta, parent, before)
        if set(manifest) != {"schema_version", "source", "original", "frozen"} or manifest["schema_version"] != 1 or manifest["source"] != identity:
            raise Error("derived rootfs source identity mismatch")
        tree = {} if verification is not None else None
        if full and _inventory(path / "rootfs", identities=tree) != manifest["frozen"]:
            raise Error("derived rootfs integrity mismatch")
        # Original modes are the only differences permitted in the restoration map.
        original = manifest["original"]
        expected = {name: dict(row) for name, row in original.items()}
        for row in expected.values():
            if row["kind"] in {"file", "directory"}:
                row["mode"] = (row["mode"] & ~0o222) | (0o400 if row["kind"] == "file" else 0o500)
        if expected != manifest["frozen"]:
            raise Error("invalid derived mode restoration metadata")
        _check_directory(path, fd)
        if envelope != _identity(os.fstat(fd)):
            raise Error('derived rootfs envelope changed')
        receipt = {"metadata_sha256": metadata_hash, "device": os.fstat(fd).st_dev,
                   "inode": os.fstat(fd).st_ino}
        if verification is not None:
            verification.update(path=str(path), source=identity, envelope=envelope,
                                metadata=_identity(before), tree=tree, root=root_identity,
                                receipt=receipt, manifest=manifest)
        return receipt, manifest


def _recover_stages(root, digest):
    objects = derived_path(root, digest).parent
    prefix = ".derive-" + digest + "-"
    with _directory(objects) as fd:
        for name in os.listdir(fd):
            if not name.startswith(prefix):
                continue
            suffix = name[len(prefix):]
            if len(suffix) != 32 or any(c not in "0123456789abcdef" for c in suffix):
                raise Error("unknown derivation staging name")
            with _directory(objects / name) as stage:
                if set(os.listdir(stage)) - {"rootfs", "manifest.json"}:
                    raise Error("unknown derivation staging contents")
            _remove(fd, name)
            os.fsync(fd)


def _sync_filesystem(fd):
    """Flush extracted bytes and frozen modes together before publication.

    Linux syncfs waits for data AND metadata on the staging filesystem; fsync
    on the envelope alone does not flush its descendants. Batching avoids a
    separate journal commit wait after every chmod in a large extracted image.
    This may also wait for unrelated dirty data on that same filesystem.
    """
    syncfs = ctypes.CDLL(None, use_errno=True).syncfs
    syncfs.argtypes = [ctypes.c_int]
    syncfs.restype = ctypes.c_int
    if syncfs(fd) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _listdir(fd: int) -> list[str]:
    """Rewind a held directory FD before listing; Python os.listdir(fd) leaves EOF on Linux/btrfs."""
    os.lseek(fd, 0, os.SEEK_SET)
    return os.listdir(fd)


def _derive(root, digest, image_fd, identity, extract, *, verification=None):
    path = derived_path(root, digest)
    _recover_stages(root, digest)
    with _directory(path.parent) as parent:
        if path.name in _listdir(parent):
            return path, verify_derivation(path, identity, verification=verification, full=False)[1]
        name = ".derive-" + digest + "-" + uuid.uuid4().hex
        os.mkdir(name, 0o700, dir_fd=parent)
        stage = path.parent / name
        try:
            os.lseek(image_fd, 0, os.SEEK_SET)
            extract(image_fd, stage / "rootfs")
            tree = {}
            original = _inventory(stage / "rootfs", freeze=True, identities=tree)
            # Inventory hashes each extracted inode once and records the
            # identities checked by the actual freeze. Publication compares
            # those stamps, not a second inventory of member bodies.
            frozen = {rel: dict(row) for rel, row in original.items()}
            for row in frozen.values():
                if row["kind"] in {"file", "directory"}:
                    row["mode"] = (row["mode"] & ~0o222) | (
                        0o400 if row["kind"] == "file" else 0o500)
            # The lifecycle caller already pinned this publication. The
            # retained FD and full no-follow inode/ctime check reject changes
            # during extraction without a second whole-SIF read.
            image = lifecycle.object_path(root, digest)
            with _file(image) as (_, image_parent, before):
                _check_leased_source(image, image_fd, image_parent, before, identity)
            manifest = {"schema_version": 1, "source": identity, "original": original, "frozen": frozen}
            lifecycle.atomic_write(stage / "manifest.json", json.dumps(manifest, sort_keys=True))
            with _file(stage / "manifest.json") as (fd, _, _):
                os.fchmod(fd, 0o400)
                os.fsync(fd)
            with _directory(stage) as fd:
                os.fchmod(fd, 0o500)
                _sync_filesystem(fd)
            stage_verification = {}
            verify_derivation(stage, identity, verification=stage_verification, full=False)
            if snapshot_tree(stage / 'rootfs') != tree:
                raise Error('derived rootfs integrity changed before publication')
            _check_directory(path.parent, parent)
            if path.name in _listdir(parent):
                raise Error("derivation appeared during publication")
            os.rename(name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
            # The rename moves the same inode and contents. Recheck its full
            # no-follow identity tree after publication, without rereading
            # member bytes. Warm launches reuse the manifest.
            with _directory(path) as published:
                envelope = _identity(os.fstat(published))
            # Linux rename updates the moved directory's ctime. Only that
            # field may differ; all contents retain their frozen identities.
            if (envelope[:-1] != stage_verification['envelope'][:-1]
                    or envelope[-1] < stage_verification['envelope'][-1]):
                raise Error('derived rootfs envelope changed during publication')
            stage_verification.update(path=str(path), envelope=envelope)
            verify_derivation(path, identity, verification=stage_verification, full=False)
            if snapshot_tree(path / 'rootfs') != tree:
                raise Error('derived rootfs integrity changed during publication')
        finally:
            if name in _listdir(parent):
                _remove(parent, name)
        if verification is not None:
            verification.update(stage_verification)
        return path, manifest


def allocate_private_file(source_fd, destination_fd, before):
    """Populate an exclusive private inode from a checked no-follow donor.

    Callers own opening, modes and cleanup. Only unsupported reflink features
    allow byte allocation; operational faults are propagated unchanged.
    """
    target = os.fstat(destination_fd)
    if (not stat.S_ISREG(target.st_mode) or target.st_nlink != 1
            or (target.st_dev, target.st_ino) == (before.st_dev, before.st_ino)):
        raise Error('private allocation requires an independent exclusive inode')
    if not _same(before, os.fstat(source_fd)):
        raise Error('private allocation source changed')
    method = 'reflink'
    try:
        fcntl.ioctl(destination_fd, FICLONE, source_fd)
    except OSError as exc:
        if exc.errno not in {errno.EXDEV, errno.EOPNOTSUPP, errno.ENOTTY, errno.EINVAL, errno.ENOSYS}:
            raise
        method = 'copy'
        os.ftruncate(destination_fd, 0)
        offset = 0
        while offset < before.st_size:
            chunk = os.pread(source_fd, min(1024 * 1024, before.st_size - offset), offset)
            if not chunk:
                raise Error('private allocation source changed')
            written = 0
            while written < len(chunk):
                count = os.pwrite(destination_fd, chunk[written:], offset + written)
                if count <= 0:
                    raise OSError(errno.EIO, 'private allocation made no progress')
                written += count
            offset += len(chunk)
        os.ftruncate(destination_fd, before.st_size)
    if os.fstat(destination_fd).st_size != before.st_size:
        raise Error('private allocation size mismatch')
    if not _same(before, os.fstat(source_fd)):
        raise Error('private allocation source changed')
    return method


def _bootstrap_members(rows):
    """udocker reads auth, shell ELF and OS identification before PRoot starts.

    Resolve those guest paths through the manifest, never host absolute links.
    The rest of the image stays lazy, including unused architecture probes.
    """
    import posixpath
    names = ['etc/passwd', 'etc/group', 'bin/bash']
    names += [name for name in rows if name.startswith('etc/') and name.endswith('-release')]
    result = set()
    for name in names:
        for _ in range(40):  # Linux's symlink traversal limit
            parts = name.split('/')
            for i in range(len(parts)):
                prefix = '/'.join(parts[:i + 1])
                row = rows.get(prefix, {})
                if row.get('kind') == 'symlink':
                    target = row['target']
                    name = posixpath.normpath(posixpath.join(
                        '/' if target.startswith('/') else '/' + '/'.join(parts[:i]),
                        target, *parts[i + 1:])).lstrip('/')
                    break
            else:
                row = rows.get(name, {})
                if row.get('kind') == 'file':
                    result.add(row.get('hardlink', name))
                break
    return result


def _clone(source, destination, manifest, *, shared_files=None):
    rows = manifest["original"]
    bootstrap = _bootstrap_members(rows) if shared_files is not None else set()
    seen, inodes = set(), {}
    link_counts = {}
    for rel, row in rows.items():
        if rel != '.' and (not rel or Path(rel).is_absolute() or '..' in Path(rel).parts):
            raise Error('invalid derived rootfs path')
        if 'hardlink' in row:
            origin = rows.get(row['hardlink'])
            if origin is None or origin['kind'] != 'file' or 'hardlink' in origin:
                raise Error('invalid derived hardlink target')
        if row['kind'] == 'file':
            origin = row.get('hardlink', rel)
            link_counts[origin] = link_counts.get(origin, 0) + 1
    destination.mkdir(mode=0o700)
    for parent, name, relative, info in _walk_tree(source):
        rel = '.' if relative == '.' else relative[2:]
        row = rows.get(rel)
        frozen = manifest['frozen'].get(rel)
        kinds = {'directory': stat.S_IFDIR, 'file': stat.S_IFREG, 'symlink': stat.S_IFLNK}
        if (row is None or frozen is None or kinds.get(row['kind']) != stat.S_IFMT(info.st_mode)
                or (row['kind'] != 'symlink' and stat.S_IMODE(info.st_mode) != frozen['mode'])
                or (row['kind'] == 'file' and info.st_size != row['size'])
                or (row['kind'] == 'symlink' and os.readlink(name, dir_fd=parent) != row['target'])):
            raise Error('derived rootfs integrity changed during cloning')
        seen.add(rel)
        if row['kind'] == 'file':
            origin = row.get('hardlink', rel)
            inode = (info.st_dev, info.st_ino)
            if info.st_nlink != link_counts[origin] or inode != inodes.setdefault(origin, inode):
                raise Error('derived rootfs hardlink integrity changed during cloning')
        if relative == '.':
            continue
        target = destination / rel
        if row["kind"] == "directory":
            target.mkdir(mode=0o700)
        elif row["kind"] == "symlink":
            target.symlink_to(row["target"])
        elif "hardlink" not in row:
            with _member(parent, name) as (src, before):
                if not _same(info, before):
                    raise Error('derived rootfs changed during cloning')
                out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    if shared_files is None or rel in bootstrap:
                        allocate_private_file(src, out, before)
                    else:
                        # The transport materializes this stable private inode
                        # before its first descriptor/content access.
                        os.ftruncate(out, before.st_size)
                        if not _same(before, os.fstat(src)):
                            raise Error('derived rootfs changed during projection')
                        shared_files.append((target, source / rel))
                finally:
                    os.close(out)
    if seen != set(rows):
        raise Error('derived rootfs membership changed during cloning')
    for rel, row in rows.items():
        if "hardlink" in row:
            os.link(destination / row["hardlink"], destination / rel, follow_symlinks=False)
    for rel, row in sorted(rows.items(), reverse=True):
        if row["kind"] != "symlink":
            os.chmod(destination if rel == "." else destination / rel, row["mode"], follow_symlinks=False)


_SIF_HEADER_STRUCT = '<32s10s3s3s16sqqqqqqqq'
_SIF_HEADER_SIZE = 128
_SIF_MAGIC = b'SIF_MAGIC\x00'
_SIF_DESCRIPTOR_STRUCT = '<i?IIIqqqqqqq128s384s'
_SIF_DESCRIPTOR_SIZE = 585
_SIF_PARTITION_EXTRA_STRUCT = '<ii3s'
_SIF_DATA_PARTITION = 0x4004
_SIF_FS_SQUASH = 1
_SIF_PART_PRIM_SYS = 2
_SIF_ARCH_AMD64 = b'02\x00'
_SQUASHFS_MAGIC_LE = b'hsqs'


def _parse_sif_partition_offset_fd(fd):
    """Parse Sylabs SIF v1/v2 header directly via pread (no apptainer binary needed).

    Returns the decimal byte offset string for the unique amd64 Squashfs primary
    system partition when ``fd`` starts with ``SIF_MAGIC``, or ``None`` if ``fd``
    is not a binary SIF file (allowing explicit test/legacy readers to handle
    synthetic fixtures). Raises ``ValueError`` for malformed/ambiguous real SIFs.
    """
    import struct

    try:
        header = os.pread(fd, _SIF_HEADER_SIZE, 0)
    except OSError:
        return None
    if len(header) < _SIF_HEADER_SIZE or header[32:42] != _SIF_MAGIC:
        return None
    _, magic, _, _, _, _, _, _, dtotal, descroff, descrlen, _, _ = struct.unpack(
        _SIF_HEADER_STRUCT, header
    )
    if (
        magic != _SIF_MAGIC
        or dtotal <= 0
        or dtotal > 4096
        or descroff < _SIF_HEADER_SIZE
        or descrlen != dtotal * _SIF_DESCRIPTOR_SIZE
    ):
        raise ValueError('invalid SIF descriptor table header')
    table = os.pread(fd, descrlen, descroff)
    if len(table) != descrlen:
        raise ValueError('truncated SIF descriptor table')
    offsets = []
    for index in range(dtotal):
        dt, used, _, _, _, fileoff, filelen, _, _, _, _, _, _, extra = struct.unpack_from(
            _SIF_DESCRIPTOR_STRUCT, table, index * _SIF_DESCRIPTOR_SIZE
        )
        if not used or dt != _SIF_DATA_PARTITION:
            continue
        fstype, parttype, arch = struct.unpack_from(_SIF_PARTITION_EXTRA_STRUCT, extra, 0)
        if fstype == _SIF_FS_SQUASH and parttype == _SIF_PART_PRIM_SYS and arch == _SIF_ARCH_AMD64:
            if fileoff <= 0 or filelen <= 0:
                raise ValueError('invalid SIF system partition offset')
            offsets.append(fileoff)
    if len(offsets) != 1:
        raise ValueError('image has no unique x86_64 Squashfs system partition')
    offset = offsets[0]
    if os.pread(fd, 4, offset) != _SQUASHFS_MAGIC_LE:
        raise ValueError('SIF system partition does not start with Squashfs superblock')
    return str(offset)


def sif_partition_offset(fd, read=None):
    """Shared SIF metadata reader for preparation, execution and inspection."""
    parsed = _parse_sif_partition_offset_fd(fd)
    if parsed is not None:
        return parsed
    import subprocess
    command = ['apptainer', 'sif', 'list', f'/proc/self/fd/{fd}']
    listing = (read(command) if read is not None else
               subprocess.check_output(command, text=True, pass_fds=(fd,)))
    rows = [line.split('|') for line in listing.splitlines()
            if 'FS (Squashfs/*System/amd64)' in line]
    if len(rows) != 1 or len(rows[0]) < 4:
        raise ValueError('image has no unique x86_64 Squashfs system partition')
    offset = rows[0][3].strip().split('-')[0].strip()
    if not offset.isdigit():
        raise ValueError('invalid SIF system partition offset')
    return offset


def extract_sif(image_fd, destination):
    """Extract data only; shared by preload and the execution-view owner.

    No engine or image program is started. Children are synchronously reaped by
    subprocess before the preparation lease can be released.
    """
    import subprocess
    import sys
    source = f'/proc/self/fd/{image_fd}'
    offset = sif_partition_offset(image_fd)
    subprocess.run(['unsquashfs', '-no-progress', '-processors', str(parallel_workers()),
                    '-d', str(destination), '-o', offset, source],
                   check=True, pass_fds=(image_fd,), stdout=sys.stderr)


def _check_leased_source(image, image_fd, image_parent, before, identity):
    _check_file(image, image_fd, image_parent, before)
    # The lifecycle owner pinned this immutable publication generation. Recheck
    # exact inode/mode/ctime rather than rereading it within the same operation.
    if (stat.S_IMODE(before.st_mode) != 0o400 or before.st_nlink != 1
            or stat.S_IMODE(os.fstat(image_parent).st_mode) != 0o500
            or (before.st_dev, before.st_ino, before.st_size,
                before.st_mtime_ns, before.st_ctime_ns) !=
               (identity['device'], identity['inode'], identity['size'],
                identity['mtime_ns'], identity['ctime_ns'])):
        raise Error('executing image identity changed')


def prepare_image(store_root, digest, extract=None, *, owner=None, expected_size=None):
    """Prepare the reusable rootfs only; no workspace, CoW clone or execution.

    Return {rootfs: Path, image: Path, identity: dict}. The caller owns process
    cancellation/quiescence as for other cache operations. Abrupt process death
    retains the durable lease for explicit recovery, never time-based release.
    """
    root, digest = _absolute(store_root), _digest(digest)
    owner = owner or 'prepare-image:' + uuid.uuid4().hex
    image = lifecycle.object_path(root, digest)
    token, identities = lifecycle.acquire_lease(root, [digest], owner=owner)
    identity = identities[digest]
    try:
        if expected_size is not None and identity['size'] != expected_size:
            raise Error('runtime_image_size_mismatch')
        with _file(image) as (image_fd, image_parent, before):
            _check_leased_source(image, image_fd, image_parent, before, identity)
            with _lock(root, digest):
                derived, _ = _derive(root, digest, image_fd, identity,
                                     extract if extract is not None else extract_sif)
            _check_leased_source(image, image_fd, image_parent, before, identity)
            return {'rootfs': derived / 'rootfs', 'image': image, 'identity': identity}
    finally:
        lifecycle.release_lease(root, token, owner=owner)


@contextmanager
def private_image_view(store_root, digest, workspace_root, extract, *, shared_files=None):
    """Yield {rootfs, image, image_fd, identity}; retain source FD and lease.

    The callback creates destination and must reap its children before returning.
    The engine must likewise exit/reap before leaving this context. SIGKILL leaves
    the ordinary durable lease pinned for explicit recovery, never time-based GC.
    """
    root, digest, workspace = _absolute(store_root), _digest(digest), _absolute(workspace_root)
    if workspace == root or workspace.is_relative_to(root):
        raise Error("private execution workspace must be outside the image store")
    image = lifecycle.object_path(root, digest)
    owner = "private-image-view:" + uuid.uuid4().hex
    token, identities = lifecycle.acquire_lease(root, [digest], owner=owner)
    identity = identities[digest]
    try:
        with _file(image) as (image_fd, image_parent, before):
            def check_source():
                _check_leased_source(image, image_fd, image_parent, before, identity)
            check_source()
            verification = {}
            with _lock(root, digest):
                derived, manifest = _derive(root, digest, image_fd, identity, extract,
                                            verification=verification)
            with _directory(workspace, create=True) as parent:
                name = ".image-view-" + uuid.uuid4().hex
                os.mkdir(name, 0o700, dir_fd=parent)
                private = workspace / name / "rootfs"
                try:
                    if shared_files is None:
                        _clone(derived / "rootfs", private, manifest)
                    else:
                        _clone(derived / "rootfs", private, manifest, shared_files=shared_files)
                    verify_derivation(derived, identity, verification=verification, full=False)
                    check_source()
                    _check_directory(workspace, parent)
                    os.lseek(image_fd, 0, os.SEEK_SET)
                    try:
                        yield {"rootfs": private, "image": image, "image_fd": image_fd, "identity": identity}
                    finally:
                        check_source()
                        verify_derivation(derived, identity, verification=verification, full=False)
                finally:
                    _remove(parent, name)
    finally:
        lifecycle.release_lease(root, token, owner=owner)
