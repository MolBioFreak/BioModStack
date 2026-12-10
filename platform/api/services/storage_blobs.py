"""Unified Tier-2 content-addressed gzipped blob store under $BMS_DATA_DIR/blobs/sha256.

Layout:
    $BMS_DATA_DIR/blobs/sha256/<aa>/<sha256>.<ext>.gz

Invariants:
- SHA-256 is computed over the uncompressed canonical payload bytes.
- Writes are atomic (temp file in target shard directory -> chmod 0o600 -> os.replace).
- Reads refuse symlinks, decompress gzip, and verify SHA-256 (fail closed on tamper/corruption).
- Structured blob references use ``BLOB_REF_KEY = '__bms_blob_ref__'`` so JSON columns
  remain compact and self-describing while supporting transparent hydration.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any
import zlib

from services.storage_paths import get_data_dir

BLOB_REF_KEY = "__bms_blob_ref__"
DEFAULT_COMPACT_THRESHOLD_BYTES = 16_384
DEFAULT_GC_GRACE_SECONDS = 604_800  # 7 days

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EXT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_BLOB_FILENAME_RE = re.compile(r"^([0-9a-f]{64})\.([a-z0-9][a-z0-9._-]{0,31})\.gz$")


def is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def _sanitize_ext(ext: str) -> str:
    cleaned = str(ext or "").strip().lstrip(".").lower()
    if cleaned.endswith(".gz"):
        cleaned = cleaned[:-3]
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned or not _EXT_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid blob extension: {ext!r}")
    return cleaned


def is_blob_ref(value: Any) -> bool:
    """Return True if ``value`` is a valid Tier-2 storage blob reference dict."""
    return (
        isinstance(value, Mapping)
        and value.get(BLOB_REF_KEY) is True
        and is_sha256_hex(value.get("sha256"))
    )


def canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def blob_store_root(data_dir: str | Path | None = None) -> Path:
    return get_data_dir(data_dir) / "blobs" / "sha256"


def blob_rel_path(sha256: str, *, ext: str = "json") -> str:
    if not is_sha256_hex(sha256):
        raise ValueError(f"Invalid content-addressed blob digest: {sha256!r}")
    safe_ext = _sanitize_ext(ext)
    return f"blobs/sha256/{sha256[:2]}/{sha256}.{safe_ext}.gz"


def blob_path(
    sha256: str,
    *,
    ext: str = "json",
    data_dir: str | Path | None = None,
) -> Path:
    if not is_sha256_hex(sha256):
        raise ValueError(f"Invalid content-addressed blob digest: {sha256!r}")
    safe_ext = _sanitize_ext(ext)
    return blob_store_root(data_dir) / sha256[:2] / f"{sha256}.{safe_ext}.gz"


_BLOB_REL_PATH_RE = re.compile(r"^blobs/sha256/([0-9a-f]{2})/([0-9a-f]{64})\.([a-z0-9][a-z0-9._-]{0,31})\.gz$")


def _resolve_ref_args(
    ref_or_sha256: Mapping[str, Any] | str,
    *,
    default_ext: str,
) -> tuple[str, str]:
    if isinstance(ref_or_sha256, Mapping):
        if not is_blob_ref(ref_or_sha256):
            raise ValueError("Invalid blob reference object")
        sha = str(ref_or_sha256["sha256"])
        ext = _sanitize_ext(str(ref_or_sha256.get("ext") or default_ext))
        return sha, ext
    if isinstance(ref_or_sha256, str):
        raw = ref_or_sha256.strip()
        if is_sha256_hex(raw):
            return raw, _sanitize_ext(default_ext)
        rel_match = _BLOB_REL_PATH_RE.fullmatch(raw)
        if rel_match is not None and rel_match.group(1) == rel_match.group(2)[:2]:
            return rel_match.group(2), _sanitize_ext(rel_match.group(3))
    raise ValueError(f"Invalid content-addressed blob digest: {ref_or_sha256!r}")


def store_blob_bytes(
    data: bytes,
    *,
    ext: str = "bin",
    kind: str = "bytes",
    data_dir: str | Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically persist gzipped bytes content-addressed by uncompressed SHA-256."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("store_blob_bytes requires bytes")
    raw = bytes(data)
    safe_ext = _sanitize_ext(ext)
    digest = hashlib.sha256(raw).hexdigest()
    dest = blob_path(digest, ext=safe_ext, data_dir=data_dir)
    rel = blob_rel_path(digest, ext=safe_ext)

    compressed_size: int | None = None
    if dest.is_symlink():
        raise ValueError("Refusing symlink in content-addressed blob store")
    if dest.is_file():
        try:
            st_size = dest.stat().st_size
            if st_size > 0:
                compressed_size = st_size
        except OSError:
            compressed_size = None

    if compressed_size is None:
        compressed = gzip.compress(raw, compresslevel=6, mtime=0)
        compressed_size = len(compressed)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{digest[:12]}-", dir=dest.parent)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(compressed)
                handle.flush()
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, dest)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    ref: dict[str, Any] = {
        BLOB_REF_KEY: True,
        "sha256": digest,
        "ext": safe_ext,
        "encoding": "gzip",
        "kind": kind,
        "size_bytes": len(raw),
        "compressed_bytes": compressed_size,
        "rel_path": rel,
    }
    if summary is not None:
        ref["summary"] = dict(summary)
    return ref


def load_blob_bytes(
    ref_or_sha256: Mapping[str, Any] | str,
    *,
    ext: str = "bin",
    data_dir: str | Path | None = None,
) -> bytes:
    """Load, decompress, and SHA-256-verify a content-addressed blob."""
    digest, safe_ext = _resolve_ref_args(ref_or_sha256, default_ext=ext)
    path = blob_path(digest, ext=safe_ext, data_dir=data_dir)
    if path.is_symlink():
        raise ValueError("Refusing symlink in content-addressed blob store")
    if not path.is_file():
        raise FileNotFoundError(f"Content-addressed blob not found: {digest}.{safe_ext}.gz")
    compressed = path.read_bytes()
    try:
        raw = gzip.decompress(compressed)
    except (gzip.BadGzipFile, OSError, EOFError, zlib.error) as exc:
        raise ValueError("Content-addressed blob digest mismatch (corrupt gzip stream)") from exc
    actual = hashlib.sha256(raw).hexdigest()
    if actual != digest:
        raise ValueError(f"Content-addressed blob digest mismatch: expected {digest}, got {actual}")
    return raw


def store_blob_json(
    payload: Any,
    *,
    ext: str = "json",
    data_dir: str | Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist a JSON-serializable payload as a gzipped content-addressed blob."""
    raw = canonical_json_bytes(payload)
    return store_blob_bytes(raw, ext=ext, kind="json", data_dir=data_dir, summary=summary)


def load_blob_json(
    ref_or_sha256: Mapping[str, Any] | str,
    *,
    ext: str = "json",
    data_dir: str | Path | None = None,
) -> Any:
    """Load and SHA-256-verify a JSON blob."""
    raw = load_blob_bytes(ref_or_sha256, ext=ext, data_dir=data_dir)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Content-addressed JSON blob is malformed") from exc


def store_blob_text(
    text: str,
    *,
    ext: str = "txt",
    data_dir: str | Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist UTF-8 text (e.g. A3M alignments) as a gzipped content-addressed blob."""
    if not isinstance(text, str):
        raise TypeError("store_blob_text requires str")
    raw = text.encode("utf-8")
    return store_blob_bytes(raw, ext=ext, kind="text", data_dir=data_dir, summary=summary)


def load_blob_text(
    ref_or_sha256: Mapping[str, Any] | str,
    *,
    ext: str = "txt",
    data_dir: str | Path | None = None,
) -> str:
    """Load and SHA-256-verify a UTF-8 text blob."""
    raw = load_blob_bytes(ref_or_sha256, ext=ext, data_dir=data_dir)
    return raw.decode("utf-8")


def compact_large_value(
    value: Any,
    threshold_bytes: int = DEFAULT_COMPACT_THRESHOLD_BYTES,
    *,
    ext: str | None = None,
    data_dir: str | Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> Any:
    """Externalize ``value`` to a Tier-2 blob ref if its serialized size exceeds ``threshold_bytes``.

    Small values, ``None``, and existing blob references are returned unchanged.
    """
    if value is None or is_blob_ref(value):
        return value
    if isinstance(value, str):
        raw = value.encode("utf-8")
        if len(raw) <= threshold_bytes:
            return value
        return store_blob_text(value, ext=ext or "txt", data_dir=data_dir, summary=summary)
    raw = canonical_json_bytes(value)
    if len(raw) <= threshold_bytes:
        return value
    return store_blob_json(value, ext=ext or "json", data_dir=data_dir, summary=summary)


def hydrate_if_blob_ref(
    value: Any,
    *,
    data_dir: str | Path | None = None,
) -> Any:
    """Transparently hydrate ``value`` if it is a Tier-2 blob ref; otherwise return unchanged."""
    if not is_blob_ref(value):
        return value
    kind = value.get("kind")
    ext = str(value.get("ext") or "json")
    if kind == "text" or (kind is None and ext != "json"):
        return load_blob_text(value, ext=ext, data_dir=data_dir)
    if kind == "bytes":
        return load_blob_bytes(value, ext=ext, data_dir=data_dir)
    return load_blob_json(value, ext=ext, data_dir=data_dir)


def gc_unreferenced_blobs(
    referenced_sha256s: Iterable[str],
    grace_seconds: int = DEFAULT_GC_GRACE_SECONDS,
    dry_run: bool = True,
    *,
    data_dir: str | Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Identify (and when ``dry_run=False``, delete) unreferenced blobs older than ``grace_seconds``.

    Blobs modified within ``grace_seconds`` of ``now`` are always protected so
    in-flight job submissions cannot have newly written blobs reaped before commit.
    """
    root = blob_store_root(data_dir)
    referenced = {
        str(item).strip().lower()
        for item in referenced_sha256s
        if isinstance(item, str) and is_sha256_hex(item.strip().lower())
    }
    current_time = time.time() if now is None else float(now)
    cutoff = current_time - max(0, int(grace_seconds))

    scanned_files = 0
    scanned_bytes = 0
    referenced_files = 0
    grace_protected_files = 0
    candidate_files = 0
    candidate_bytes = 0
    deleted_files = 0
    deleted_bytes = 0
    candidates: list[str] = []

    if root.is_dir():
        for shard_dir in sorted(root.iterdir()):
            if shard_dir.is_symlink() or not shard_dir.is_dir():
                continue
            for entry in sorted(shard_dir.iterdir()):
                if entry.name.startswith(".") or entry.is_symlink() or not entry.is_file():
                    continue
                match = _BLOB_FILENAME_RE.fullmatch(entry.name)
                if match is None:
                    continue
                digest = match.group(1)
                try:
                    st = entry.stat()
                except OSError:
                    continue
                scanned_files += 1
                scanned_bytes += st.st_size
                if digest in referenced:
                    referenced_files += 1
                    continue
                if st.st_mtime > cutoff:
                    grace_protected_files += 1
                    continue
                candidate_files += 1
                candidate_bytes += st.st_size
                rel = f"blobs/sha256/{shard_dir.name}/{entry.name}"
                candidates.append(rel)
                if not dry_run:
                    try:
                        entry.unlink()
                        deleted_files += 1
                        deleted_bytes += st.st_size
                    except OSError:
                        pass
            if not dry_run:
                try:
                    if not any(shard_dir.iterdir()):
                        shard_dir.rmdir()
                except OSError:
                    pass

    return {
        "dry_run": bool(dry_run),
        "grace_seconds": int(grace_seconds),
        "scanned_files": scanned_files,
        "scanned_bytes": scanned_bytes,
        "referenced_files": referenced_files,
        "grace_protected_files": grace_protected_files,
        "candidate_files": candidate_files,
        "candidate_bytes": candidate_bytes,
        "deleted_files": deleted_files,
        "deleted_bytes": deleted_bytes,
        "candidates": candidates,
    }
