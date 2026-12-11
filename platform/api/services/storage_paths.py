"""Portable $BMS_DATA_DIR-relative storage path helpers and legacy path rebasing.

Persisted database rows should store POSIX paths relative to the active
$BMS_DATA_DIR (for example ``bms_results/<job>``, ``blobs/sha256/<aa>/<sha>.a3m.gz``)
so relocating the data directory across hosts or disks does not invalidate
historical records. Legacy absolute paths (such as ``/home/dalab/.biomodstack-dev/...``)
are transparently rebased onto the active data directory on read.
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import re
from typing import Sequence

_DEFAULT_LEGACY_ROOTS: tuple[str, ...] = (
    "/home/dalab/.biomodstack-dev",
    "/home/dalab/.biomodstack",
    "/var/lib/biomodstack",
    "/srv/biomodstack-dev",
    "/srv/biomodstack",
)

# Matches any user home .biomodstack or .biomodstack-* prefix, e.g.
# /home/dalab/.biomodstack-dev/bms_results/foo -> group('rel') = 'bms_results/foo'
_HOME_BMS_LEGACY_RE = re.compile(
    r"^/(?:home|Users)/[^/]+/\.biomodstack(?:-[^/]+)?(?:/(?P<rel>.*))?$"
)


def get_data_dir(data_dir: str | Path | None = None) -> Path:
    """Return the active resolved BioModStack data directory ($BMS_DATA_DIR)."""
    if data_dir is not None:
        return Path(os.path.expanduser(str(data_dir))).resolve()
    for env_key in ("BMS_DATA_DIR", "BMS_DATA_ROOT"):
        val = os.getenv(env_key)
        if val and val.strip():
            return Path(os.path.expanduser(val.strip())).resolve()
    try:
        from paths import get_data_root
        return get_data_root().resolve()
    except Exception:
        bms_data = os.getenv("BMS_DATA")
        if bms_data and bms_data.strip():
            return Path(os.path.expanduser(bms_data.strip())).resolve()
        return (Path.home() / ".biomodstack").resolve()


def _collect_legacy_roots(
    data_dir: Path,
    legacy_roots: Sequence[str | Path] | None = None,
) -> list[Path]:
    raw_candidates: list[str | Path] = []
    if legacy_roots:
        raw_candidates.extend(legacy_roots)
    env_legacy = os.getenv("BMS_LEGACY_DATA_DIRS", "").strip()
    if env_legacy:
        raw_candidates.extend(p for p in env_legacy.split(os.pathsep) if p.strip())
    raw_candidates.extend(_DEFAULT_LEGACY_ROOTS)
    try:
        from paths import _candidate_data_roots
        raw_candidates.extend(_candidate_data_roots())
    except Exception:
        pass

    seen: set[str] = {str(data_dir)}
    roots: list[Path] = []
    for item in raw_candidates:
        text = str(item or "").strip()
        if not text:
            continue
        # Keep lexical normalized form (do not follow nonexistent symlinks)
        candidate = Path(os.path.normpath(os.path.expanduser(text)))
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        roots.append(candidate)
    # Longest prefix first so /.biomodstack-dev beats /.biomodstack
    roots.sort(key=lambda p: len(str(p)), reverse=True)
    return roots


def _clean_relative_posix(rel: str) -> str:
    norm = PurePosixPath(rel.replace("\\", "/"))
    parts = [part for part in norm.parts if part not in ("", ".")]
    if not parts:
        return ""
    if any(part == ".." for part in parts):
        raise ValueError(f"Storage path escapes data_dir: {rel!r}")
    return "/".join(parts)


def is_relative_storage_path(path: str | Path | None) -> bool:
    """Return True if ``path`` is a clean non-empty relative path without traversal."""
    if path is None:
        return False
    raw = str(path).strip()
    if not raw or "\x00" in raw:
        return False
    p = Path(raw)
    if p.is_absolute() or raw.startswith("~"):
        return False
    try:
        return bool(_clean_relative_posix(raw))
    except ValueError:
        return False


def _strip_legacy_prefix(
    abs_path: Path,
    *,
    data_dir: Path,
    legacy_roots: Sequence[str | Path] | None = None,
) -> str | None:
    """If ``abs_path`` lies beneath a known legacy data root, return its clean relative subpath."""
    norm_str = os.path.normpath(str(abs_path))
    norm_path = Path(norm_str)

    for root in _collect_legacy_roots(data_dir, legacy_roots=legacy_roots):
        try:
            rel = norm_path.relative_to(root)
        except ValueError:
            continue
        rel_str = rel.as_posix()
        if rel_str in ("", "."):
            return ""
        return _clean_relative_posix(rel_str)

    match = _HOME_BMS_LEGACY_RE.match(norm_str)
    if match is not None:
        rel_raw = (match.group("rel") or "").strip("/")
        if not rel_raw:
            return ""
        return _clean_relative_posix(rel_raw)
    return None


def rebase_legacy_path(
    path: str | Path,
    *,
    data_dir: str | Path | None = None,
    legacy_roots: Sequence[str | Path] | None = None,
) -> Path:
    """Rebase a legacy absolute data-dir path onto the active ``$BMS_DATA_DIR``.

    Examples::

        rebase_legacy_path("/home/dalab/.biomodstack-dev/bms_results/job1", data_dir="/mnt/bms")
        # -> Path("/mnt/bms/bms_results/job1")

    Relative paths are resolved under ``data_dir``. External paths outside any
    recognized legacy data root are returned unchanged.
    """
    raw = str(path).strip()
    if not raw or "\x00" in raw:
        raise ValueError("Empty or invalid storage path")
    base = get_data_dir(data_dir)
    p = Path(os.path.expanduser(raw))

    if not p.is_absolute():
        rel = _clean_relative_posix(raw)
        candidate = (base / rel).resolve() if rel else base
        if candidate != base and not candidate.is_relative_to(base):
            raise ValueError(f"Storage path escapes data_dir: {raw!r}")
        return candidate

    # Already inside active data_dir
    try:
        resolved = p.resolve()
        if resolved == base or resolved.is_relative_to(base):
            return resolved
    except OSError:
        pass

    rel = _strip_legacy_prefix(p, data_dir=base, legacy_roots=legacy_roots)
    if rel is not None:
        candidate = (base / rel).resolve() if rel else base
        if candidate != base and not candidate.is_relative_to(base):
            raise ValueError(f"Rebased storage path escapes data_dir: {raw!r}")
        return candidate

    return p


def to_relative_storage_path(
    path: str | Path,
    *,
    data_dir: str | Path | None = None,
    legacy_roots: Sequence[str | Path] | None = None,
    strict: bool = False,
) -> str:
    """Convert a path under ``$BMS_DATA_DIR`` (or a legacy data root) to a portable relative POSIX path.

    If ``path`` is outside managed storage and ``strict=False`` (default), returns
    ``str(path)`` unchanged so external user paths remain intact. If ``strict=True``,
    raises ``ValueError``.
    """
    raw = str(path).strip()
    if not raw or "\x00" in raw:
        raise ValueError("Empty or invalid storage path")
    base = get_data_dir(data_dir)
    p = Path(os.path.expanduser(raw))

    if not p.is_absolute():
        rel = _clean_relative_posix(raw)
        if not rel:
            if strict:
                raise ValueError("Storage path points to data_dir root itself")
            return raw
        candidate = (base / rel).resolve()
        if not candidate.is_relative_to(base):
            raise ValueError(f"Storage path escapes data_dir: {raw!r}")
        return rel

    # Direct containment under active data_dir (lexical or resolved)
    for candidate_path, candidate_base in ((p.resolve(), base), (Path(os.path.normpath(str(p))), base)):
        try:
            rel_path = candidate_path.relative_to(candidate_base)
        except ValueError:
            continue
        rel_str = rel_path.as_posix()
        if rel_str in ("", "."):
            if strict:
                raise ValueError("Storage path points to data_dir root itself")
            return str(path)
        return _clean_relative_posix(rel_str)

    # Legacy data-dir prefix (e.g. /home/dalab/.biomodstack-dev/...)
    legacy_rel = _strip_legacy_prefix(p, data_dir=base, legacy_roots=legacy_roots)
    if legacy_rel:
        return legacy_rel

    if strict:
        raise ValueError(f"Path is outside managed data_dir ({base}): {path!r}")
    return str(path)


def resolve_storage_path(
    path: str | Path,
    *,
    data_dir: str | Path | None = None,
    legacy_roots: Sequence[str | Path] | None = None,
) -> Path:
    """Resolve a portable relative path, active absolute path, or legacy path to an absolute Path.

    Resolution precedence:
      1. Relative path -> ``$BMS_DATA_DIR / path`` (traversal rejected).
      2. Absolute path already inside ``$BMS_DATA_DIR`` -> resolved path.
      3. Legacy absolute path whose rebased target exists under ``$BMS_DATA_DIR`` -> rebased path
         (takes precedence over stale host paths when data_dir has moved).
      4. Existing external absolute path -> resolved path.
      5. Non-existent legacy absolute path -> rebased target under ``$BMS_DATA_DIR``.
      6. Non-existent external absolute path -> path unchanged.
    """
    raw = str(path).strip()
    if not raw or "\x00" in raw:
        raise ValueError("Empty or invalid storage path")
    base = get_data_dir(data_dir)
    p = Path(os.path.expanduser(raw))

    if not p.is_absolute():
        rel = _clean_relative_posix(raw)
        candidate = (base / rel).resolve() if rel else base
        if candidate != base and not candidate.is_relative_to(base):
            raise ValueError(f"Storage path escapes data_dir: {raw!r}")
        return candidate

    resolved_p = p.resolve()
    if resolved_p == base or resolved_p.is_relative_to(base):
        return resolved_p

    rebased = rebase_legacy_path(p, data_dir=base, legacy_roots=legacy_roots)
    if rebased != p and rebased.exists():
        return rebased

    if p.exists():
        return resolved_p

    if rebased != p:
        return rebased

    return p


def resolve_lexical_storage_path(
    path: str | Path,
    *,
    data_dir: str | Path | None = None,
    legacy_roots: Sequence[str | Path] | None = None,
) -> Path:
    """Anchor a portable relative or legacy path under ``$BMS_DATA_DIR`` without following symlinks.

    Preserves the lexical leaf and intermediate components so callers can enforce
    symlink checks before calling ``.resolve()``. Traversal (``..``) in relative
    paths is rejected.
    """
    raw = str(path).strip()
    if not raw or chr(0) in raw:
        raise ValueError("Empty or invalid storage path")
    base = get_data_dir(data_dir)
    p = Path(os.path.expanduser(raw))

    if not p.is_absolute():
        rel = _clean_relative_posix(raw)
        return (base / rel) if rel else base

    if p.is_symlink() or p.exists():
        return p

    rel = _strip_legacy_prefix(p, data_dir=base, legacy_roots=legacy_roots)
    if rel is not None:
        return (base / rel) if rel else base

    return p


def same_storage_path(
    left: str | Path | None,
    right: str | Path | None,
    *,
    data_dir: str | Path | None = None,
) -> bool:
    """Return True when two storage paths refer to the same resolved runtime path."""
    if left is None or right is None:
        return False
    left_text = str(left).strip()
    right_text = str(right).strip()
    if not left_text or not right_text:
        return False
    if left_text == right_text:
        return True
    try:
        if data_dir is not None:
            left_resolved = resolve_storage_path(left_text, data_dir=data_dir).resolve()
            right_resolved = resolve_storage_path(right_text, data_dir=data_dir).resolve()
        else:
            from paths import resolve_runtime_data_path
            left_resolved = resolve_storage_path(resolve_runtime_data_path(left_text)).resolve()
            right_resolved = resolve_storage_path(resolve_runtime_data_path(right_text)).resolve()
        return left_resolved == right_resolved
    except (OSError, ValueError):
        return False
