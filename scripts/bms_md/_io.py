from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

HASH_CHUNK_BYTES = 1024 * 1024


def canonical_digest(payload: Any) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def assert_finite_json(value: Any, *, path: str = "$") -> None:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite JSON float at {path}")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            assert_finite_json(item, path=f"{path}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            assert_finite_json(item, path=f"{path}[{index}]")


def sha256_file(path: Path, *, maximum: int | None = None, reject_symlink: bool = True) -> str:
    path = Path(path)
    if reject_symlink and path.is_symlink():
        raise ValueError(f"symlink is not permitted: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) if reject_symlink else os.O_RDONLY
    fd = os.open(path, flags)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f"regular file required: {path}")
        if maximum is not None and metadata.st_size > maximum:
            raise ValueError(f"file exceeds bounded size ({maximum} bytes): {path}")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            if maximum is None and hasattr(hashlib, "file_digest"):
                return hashlib.file_digest(handle, "sha256").hexdigest()
            digest = hashlib.sha256()
            consumed = 0
            for chunk in iter(lambda: handle.read(HASH_CHUNK_BYTES), b""):
                consumed += len(chunk)
                if maximum is not None and consumed > maximum:
                    raise ValueError(f"file exceeds bounded size ({maximum} bytes): {path}")
                digest.update(chunk)
            return digest.hexdigest()
    finally:
        os.close(fd)


def fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_json_atomic(path: Path, payload: Any, *, sort_keys: bool = True, indent: int | None = None) -> str:
    assert_finite_json(payload)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if indent is None:
        encoded = json.dumps(payload, sort_keys=sort_keys, separators=(",", ":"), allow_nan=False) + "\n"
    else:
        encoded = json.dumps(payload, sort_keys=sort_keys, indent=indent, allow_nan=False) + "\n"
    raw = encoded.encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        fsync_directory(path.parent)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return hashlib.sha256(raw).hexdigest()


def open_contained_regular_file(root: Path, relative: str | Path) -> tuple[int, os.stat_result]:
    """Open a regular file strictly contained under root using O_NOFOLLOW at every path segment."""
    rel = Path(relative)
    if rel.is_absolute() or not rel.parts or any(part in {"", ".", ".."} for part in rel.parts):
        raise ValueError(f"invalid relative path: {relative}")
    root_resolved = Path(root).expanduser().resolve()
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    dir_fd = os.open(root_resolved, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for segment in rel.parts[:-1]:
            next_fd = os.open(segment, dir_flags, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = next_fd
        file_fd = os.open(rel.parts[-1], file_flags, dir_fd=dir_fd)
        try:
            meta = os.fstat(file_fd)
            if not stat.S_ISREG(meta.st_mode):
                raise ValueError(f"path is not a regular file: {relative}")
            return file_fd, meta
        except Exception:
            os.close(file_fd)
            raise
    finally:
        os.close(dir_fd)
