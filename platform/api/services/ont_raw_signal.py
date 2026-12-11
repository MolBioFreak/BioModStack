"""Governed ONT raw-signal representations and capability selection.

Paths remain server-side. Public functions return opaque representation metadata.
Conversion uses the selected native runtime and validates actual input/output fidelity.
"""
from __future__ import annotations

import asyncio
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import platform
import secrets
import re
import shutil
import stat
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Mapping
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import event, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from molbio_ngs_models import MolBioNGSDomainState, MolBioNGSSample

from database import (
    InputFile,
    OntInstrumentRun,
    OntInstrumentRunEvent,
    OntMoveTableSource,
    OntRawSignalDerivationEvent,
    OntRawSignalDerivationJob,
    OntRawSignalLookup,
    OntRawSignalRepresentation,
)
from services.container_cli_environment import container_cli_environment, container_user_namespace_args
from services.file_lease_signals import register_lease_break_listener
from services.ont_local_images import configured_container_runtime, local_image_identity
from services.ont_read_metrics import publish_read_metrics_from_validation


RepresentationPreference = Literal["auto", "pod5", "blow5"]
BLOW5_PROFILE_ID = "bms.blow5.partitioned-zstd-svb-zd.v3"
EXTERNAL_BLOW5_VALIDATION_PROFILE_ID = "bms.blow5.external-validation.v2"
# Lossless SLOW5 (ASCII) -> indexed BLOW5 (binary) with slow5tools from the same pinned runtime.
SLOW5_TO_BLOW5_PROFILE_ID = "bms.blow5.slow5-to-blow5.v1"
BLOW5_CONTAINER_ENV = "BMS_ONT_SLOW5TOOLS_IMAGE"
BLOW5_CONTAINER_RUNTIME_ENV = "BMS_ONT_CONTAINER_RUNTIME"
BLOW5_STAGING_ROOT_ENV = "BMS_ONT_RAW_SIGNAL_STAGING_ROOT"
BLOW5_MIN_FREE_BYTES_ENV = "BMS_ONT_RAW_SIGNAL_MIN_FREE_BYTES"
BLOW5_ACQUISITION_PRESSURE_ENV = "BMS_ONT_RAW_SIGNAL_ACQUISITION_PRESSURE"
EXTERNAL_POD5_ROOT_ENV = "BMS_ONT_EXTERNAL_POD5_ROOT"
LIVE_CONVERSION_ENABLED_ENV = "BMS_ONT_LIVE_CONVERSION_ENABLED"
RAW_SIGNAL_RETENTION_POLICY_ENV = "BMS_ONT_RAW_SIGNAL_RETENTION_POLICY"


def blow5_default_staging_root() -> str:
    """Install default beside the data root; BMS_ONT_RAW_SIGNAL_STAGING_ROOT overrides it."""
    from paths import get_data_root
    return str(get_data_root() / "ont-raw-signal-staging")


BLOW5_DEFAULT_MIN_FREE_BYTES = 20 * 1024 * 1024 * 1024
RAW_SIGNAL_RUNTIME_POLICY_PATH = Path(__file__).resolve().parents[1] / "config/ont_signal_workbench/raw_signal_runtime_policy_v1.json"


class SourceLeaseUnavailable(RuntimeError):
    """A transient source read lease conflict requires a later retry."""


_RENAME_NOREPLACE = 1
_RENAMEAT2_SYSCALLS = {"x86_64": 316, "amd64": 316, "aarch64": 276, "arm64": 276}


def _rename_directory_noreplace(
    source_dir_fd: int, source_name: str, destination_dir_fd: int, destination_name: str
) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    source = os.fsencode(source_name)
    destination = os.fsencode(destination_name)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is not None:
        renameat2.restype = ctypes.c_int
        result = renameat2(
            ctypes.c_int(source_dir_fd),
            ctypes.c_char_p(source),
            ctypes.c_int(destination_dir_fd),
            ctypes.c_char_p(destination),
            ctypes.c_uint(_RENAME_NOREPLACE),
        )
    else:
        syscall_number = _RENAMEAT2_SYSCALLS.get(platform.machine())
        if syscall_number is None:
            raise OSError(errno.ENOSYS, "renameat2 is unavailable on this architecture")
        libc.syscall.restype = ctypes.c_long
        result = libc.syscall(
            ctypes.c_long(syscall_number),
            ctypes.c_int(source_dir_fd),
            ctypes.c_char_p(source),
            ctypes.c_int(destination_dir_fd),
            ctypes.c_char_p(destination),
            ctypes.c_uint(_RENAME_NOREPLACE),
        )
    if result != 0:
        error_number = ctypes.get_errno()
        if error_number == errno.EEXIST:
            raise FileExistsError(error_number, os.strerror(error_number), destination_name)
        raise OSError(error_number, os.strerror(error_number), destination_name)

_SOURCE_LEASE_BREAK = threading.Event()


def _record_source_lease_break() -> None:
    _SOURCE_LEASE_BREAK.set()


if threading.current_thread() is threading.main_thread():
    register_lease_break_listener(_record_source_lease_break)


def source_lease_break_requested() -> bool:
    return _SOURCE_LEASE_BREAK.is_set()


def raw_signal_runtime_identity() -> dict[str, Any]:
    """Tool versions from the checked-in policy, plus the id of the image on this machine."""
    descriptor = os.open(
        RAW_SIGNAL_RUNTIME_POLICY_PATH,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
    )
    try:
        raw = os.read(descriptor, 8193)
        if len(raw) > 8192 or os.read(descriptor, 1):
            raise RuntimeError("raw-signal runtime policy exceeds its bound")
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise RuntimeError("raw-signal runtime policy is not a regular file")
    finally:
        os.close(descriptor)
    policy_sha256 = hashlib.sha256(raw).hexdigest()
    try:
        policy = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("raw-signal runtime policy is invalid") from exc
    tools = policy.get("tools") if isinstance(policy, dict) else None
    if (
        not isinstance(policy, dict)
        or policy.get("schema") != "bms.ont-raw-signal-runtime-policy.v1"
        or policy.get("network") != "none"
        or not isinstance(tools, dict)
        or tools != {"blue_crab": "0.6.0", "slow5tools": "1.5.0", "pyslow5": "1.5.0"}
    ):
        raise RuntimeError("raw-signal runtime policy manifest is invalid")
    image, digest = local_image_identity(
        BLOW5_CONTAINER_ENV, configured_container_runtime()
    )
    return {
        "image": image,
        "digest": digest,
        "tools": dict(tools),
        "network": "none",
        "policy_sha256": policy_sha256,
    }


_RAW_FORMATS = frozenset({"pod5", "slow5", "blow5"})
_TERMINAL_STATES = frozenset({"stopped", "completed", "failed"})
_READY = "ready"
_PREPARABLE = "preparable"
_UNAVAILABLE = "unavailable"
RAW_SIGNAL_MAX_WAVEFORM_SAMPLES = 20_000


def live_conversion_enabled() -> bool:
    return os.getenv(LIVE_CONVERSION_ENABLED_ENV, "1").strip().lower() in {"1", "true", "yes", "on"}


_RETENTION_POLICIES = ("pod5_and_blow5", "blow5_only")


def retention_settings_path() -> Path:
    """Operator choice beside the raw-signal publication tree; the env value is the install default."""
    staging = Path(os.getenv(BLOW5_STAGING_ROOT_ENV) or blow5_default_staging_root()).expanduser()
    return staging.parent / "ont-raw-signal-retention.json"


def raw_signal_retention_policy() -> Literal["pod5_and_blow5", "blow5_only"]:
    try:
        saved = json.loads(retention_settings_path().read_text(encoding="utf-8")).get("policy")
    except (OSError, ValueError, AttributeError):
        saved = None
    policy = str(saved or os.getenv(RAW_SIGNAL_RETENTION_POLICY_ENV, "pod5_and_blow5")).strip().lower()
    if policy not in _RETENTION_POLICIES:
        raise RuntimeError(f"{RAW_SIGNAL_RETENTION_POLICY_ENV} must be pod5_and_blow5 or blow5_only")
    return policy  # type: ignore[return-value]


def save_raw_signal_retention_policy(policy: str) -> dict[str, Any]:
    if policy not in _RETENTION_POLICIES:
        raise ValueError("retention policy must be pod5_and_blow5 or blow5_only")
    path = retention_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"policy": policy, "updated_at": _now().isoformat()}) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return retention_settings()


def retention_settings() -> dict[str, Any]:
    policy = raw_signal_retention_policy()
    return {
        "policy": policy,
        "remove_pod5_after_verified_blow5": policy == "blow5_only",
        "installation_default": os.getenv(RAW_SIGNAL_RETENTION_POLICY_ENV, "pod5_and_blow5").strip().lower(),
    }


def retention_disposition() -> str:
    if raw_signal_retention_policy() == "pod5_and_blow5":
        return "retain_pod5_and_blow5"
    return "remove_pod5_after_verified_blow5"


def retention_deletion_enabled() -> bool:
    return raw_signal_retention_policy() == "blow5_only"


def _unlink_verified_artifact(artifact: Mapping[str, Any]) -> dict[str, Any]:
    """Remove one registered file only if it is still the exact bytes that were converted."""
    path, root_fd, file_fd = _open_descriptor_confined_artifact_fds(artifact, authority="retained POD5")
    parent_fd = -1
    try:
        digest = hashlib.sha256()
        os.lseek(file_fd, 0, os.SEEK_SET)
        while chunk := os.read(file_fd, 1024 * 1024):
            digest.update(chunk)
        if digest.hexdigest() != artifact.get("sha256"):
            raise ValueError("retained POD5 digest diverged")
        relative = Path(str(artifact["governed_relative_path"]))
        parent_fd = os.dup(root_fd)
        for component in relative.parts[:-1]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_fd)
            os.close(parent_fd)
            parent_fd = next_fd
        named = os.stat(relative.parts[-1], dir_fd=parent_fd, follow_symlinks=False)
        opened = os.fstat(file_fd)
        if (named.st_dev, named.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError("retained POD5 name was replaced")
        os.unlink(relative.parts[-1], dir_fd=parent_fd)
        return {"path": str(path), "bytes": int(opened.st_size), "sha256": artifact.get("sha256")}
    finally:
        for descriptor in (parent_fd, file_fd, root_fd):
            if descriptor >= 0:
                os.close(descriptor)


async def apply_source_retention(
    session: AsyncSession,
    source: OntRawSignalRepresentation,
    blow5: OntRawSignalRepresentation,
) -> dict[str, Any] | None:
    """Honour the "remove POD5" choice after a POD5 conversion has published verified BLOW5.

    Failures are recorded on the source and never undo the publication.
    """
    if (
        raw_signal_retention_policy() != "blow5_only"
        or source.format != "pod5"
        or blow5.format != "blow5"
        or blow5.state != _READY
        or source.id not in list(blow5.parent_representation_ids or [])
    ):
        return None
    receipts = dict(source.validation_receipts or {})
    if receipts.get("source_removed"):
        return receipts["source_removed"]
    manifest = source.artifact_manifest if isinstance(source.artifact_manifest, dict) else {}
    removed: list[dict[str, Any]] = []
    errors: list[str] = []
    for artifact in manifest.get("artifacts") or []:
        if not isinstance(artifact, dict) or artifact.get("kind") != "pod5":
            continue
        try:
            removed.append(await asyncio.to_thread(_unlink_verified_artifact, artifact))
        except (OSError, ValueError, KeyError) as exc:
            errors.append(f"{artifact.get('artifact_id') or artifact.get('path')}: {type(exc).__name__}: {exc}")
    outcome = {
        "policy": "blow5_only",
        "blow5_representation_id": blow5.id,
        "removed_files": removed,
        "removed_bytes": sum(item["bytes"] for item in removed),
        "errors": errors,
        "removed_at": _now().isoformat(),
    }
    receipts["source_removed" if removed and not errors else "source_removal_incomplete"] = outcome
    source.validation_receipts = receipts
    if removed and not errors:
        source.reason_code = "pod5_removed_after_verified_blow5"
    await session.flush()
    return outcome


def live_pod5_identity_snapshot(paths: list[str]) -> dict[str, dict[str, int]]:
    """Capture bounded file identity used to recognize a closed MinKNOW POD5 chunk."""
    snapshot: dict[str, dict[str, int]] = {}
    for value in sorted(set(paths)):
        path = Path(value)
        try:
            info = path.lstat()
        except OSError:
            continue
        if path.suffix.lower() != ".pod5" or not stat.S_ISREG(info.st_mode) or path.is_symlink() or info.st_size < 1:
            continue
        snapshot[str(path)] = {
            "device": info.st_dev,
            "inode": info.st_ino,
            "bytes": info.st_size,
            "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns,
        }
    return snapshot


def stable_live_pod5_paths(
    previous: dict[str, Any] | None,
    current: dict[str, Any] | None,
) -> list[Path]:
    previous = previous if isinstance(previous, dict) else {}
    current = current if isinstance(current, dict) else {}
    return [Path(path) for path in sorted(current) if previous.get(path) == current[path]]


def _live_output_roots(run: OntInstrumentRun) -> tuple[Path, ...]:
    configured = run.output_directories if isinstance(run.output_directories, dict) else {}
    roots: list[Path] = []
    for key in ("output", "reads"):
        raw = str(configured.get(key) or "").strip()
        if not raw or len(raw) > 2048 or not os.path.isabs(raw):
            continue
        if any(component in {".", ".."} for component in raw.split(os.sep)):
            continue
        root = Path(os.path.abspath(raw))
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def _open_absolute_directory_nofollow(path: Path) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    current_fd = os.open(os.sep, flags)
    try:
        for component in path.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except BaseException:
        os.close(current_fd)
        raise


def _prepare_confined_directory(root: Path, components: tuple[str, ...]) -> int:
    """Create and open a new leaf below an existing absolute directory without following symlinks."""
    if not root.is_absolute() or not components:
        raise ValueError("confined directory root and components are invalid")
    if any(not component or component in {".", ".."} or os.sep in component for component in components):
        raise ValueError("confined directory component is invalid")
    current_fd = _open_absolute_directory_nofollow(root)
    try:
        for component in components[:-1]:
            try:
                os.mkdir(component, 0o700, dir_fd=current_fd)
            except FileExistsError:
                pass
            next_fd = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=current_fd,
            )
            os.close(current_fd)
            current_fd = next_fd
        leaf = components[-1]
        os.mkdir(leaf, 0o700, dir_fd=current_fd)
        leaf_fd = os.open(
            leaf,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=current_fd,
        )
        return leaf_fd
    finally:
        os.close(current_fd)


def _assert_semantic_output_identity(
    output_identities: Mapping[str, Any],
    fingerprint: str,
    kind: str,
    artifact: Mapping[str, Any],
) -> None:
    expected_group = output_identities.get(fingerprint)
    expected = expected_group.get(kind) if isinstance(expected_group, Mapping) else None
    required = ("sha256", "bytes", "device", "inode", "mtime_ns", "ctime_ns")
    if not isinstance(expected, Mapping) or any(key not in expected for key in required):
        raise ValueError("semantic output identity receipt is incomplete")
    if any(artifact.get(key) != expected.get(key) for key in required):
        raise ValueError(f"semantic output identity diverged for {fingerprint} {kind}")


def _open_live_pod5_candidate(
    path: Path,
    approved_roots: tuple[Path, ...],
    expected: dict[str, int],
    artifact_id: str,
) -> tuple[dict[str, Any], int]:
    """Open and read-lease one live chunk beneath an approved root descriptor."""
    candidate = Path(os.path.abspath(str(path)))
    for root in approved_roots:
        try:
            relative = candidate.relative_to(root)
        except ValueError:
            continue
        if not relative.parts or candidate.suffix.lower() != ".pod5":
            continue
        root_fd = -1
        current_fd = -1
        file_fd = -1
        try:
            root_fd = _open_absolute_directory_nofollow(root)
            current_fd = os.dup(root_fd)
            for component in relative.parts[:-1]:
                next_fd = os.open(
                    component,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=current_fd,
                )
                os.close(current_fd)
                current_fd = next_fd
            file_fd = os.open(
                relative.parts[-1],
                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=current_fd,
            )
            info = os.fstat(file_fd)
            observed = tuple(
                getattr(info, attribute)
                for attribute in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            )
            required = tuple(
                int(expected[field])
                for field in ("device", "inode", "bytes", "mtime_ns", "ctime_ns")
            )
            if not stat.S_ISREG(info.st_mode) or observed != required:
                raise ValueError("live POD5 identity changed before registration")
            try:
                fcntl.fcntl(file_fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
            except OSError as exc:
                raise RuntimeError("live POD5 is still open for writing") from exc
            artifact = _file_artifact(
                candidate,
                artifact_id,
                kind="pod5",
                opened_fd=file_fd,
                governed_root_path=root,
                governed_root_fd=root_fd,
                governed_relative_path=relative.as_posix(),
            )
            return artifact, file_fd
        except BaseException:
            if file_fd >= 0:
                os.close(file_fd)
            raise
        finally:
            if current_fd >= 0:
                os.close(current_fd)
            if root_fd >= 0:
                os.close(root_fd)
    raise ValueError("live POD5 is outside configured MinKNOW output roots")


def _open_external_pod5_root() -> tuple[Path, int]:
    """Open each root component without following filesystem indirection."""
    configured = os.getenv(EXTERNAL_POD5_ROOT_ENV, "").strip()
    if not configured:
        raise RuntimeError(f"{EXTERNAL_POD5_ROOT_ENV} is not configured")
    expanded = Path(configured).expanduser()
    if ".." in expanded.parts:
        raise RuntimeError("external POD5 root must not contain parent traversal")
    root = expanded.absolute()
    current_fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in root.parts[1:]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        return root, current_fd
    except OSError as exc:
        os.close(current_fd)
        raise RuntimeError("external POD5 root could not be opened without symbolic links") from exc
    except BaseException:
        os.close(current_fd)
        raise


def _candidate_identity(relative: str, info: os.stat_result) -> str:
    return _digest({
        "relative_path": relative,
        "device": info.st_dev,
        "inode": info.st_ino,
        "bytes": info.st_size,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
    })


def _descriptor_pod5_candidates(directory_fd: int, prefix: Path = Path()) -> list[tuple[str, os.stat_result]]:
    candidates: list[tuple[str, os.stat_result]] = []
    with os.scandir(directory_fd) as entries:
        for entry in entries:
            relative = prefix / entry.name
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue  # MinKNOW may retire an intermediate file while listing.
            if stat.S_ISDIR(info.st_mode):
                try:
                    child_fd = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
                except (PermissionError, FileNotFoundError):
                    # Shared output roots also contain private vendor state
                    # (e.g. crash dumps). It is outside this reader's authority.
                    continue
                try:
                    candidates.extend(_descriptor_pod5_candidates(child_fd, relative))
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(info.st_mode) and entry.name.lower().endswith(".pod5"):
                candidates.append((relative.as_posix(), info))
    return candidates


def list_external_pod5_candidates() -> list[dict[str, Any]]:
    """Return path-opaque POD5 candidates from one descriptor-pinned server root."""
    _root, root_fd = _open_external_pod5_root()
    try:
        return [
            {
                "candidate_id": _candidate_identity(relative, info),
                "display_name": relative,
                "size_bytes": info.st_size,
                "modified_at_ns": info.st_mtime_ns,
            }
            for relative, info in sorted(_descriptor_pod5_candidates(root_fd), key=lambda item: item[0])
        ]
    finally:
        os.close(root_fd)


def _open_descriptor_candidate(candidate_id: str) -> tuple[Path, int, int, str]:
    if not _is_sha256(candidate_id):
        raise KeyError("external POD5 candidate was not found")
    root, root_fd = _open_external_pod5_root()
    try:
        match = next(
            ((relative, info) for relative, info in _descriptor_pod5_candidates(root_fd) if secrets.compare_digest(_candidate_identity(relative, info), candidate_id)),
            None,
        )
        if match is None:
            raise KeyError("external POD5 candidate was not found")
        relative, expected = match
        parts = Path(relative).parts
        parent_fd = os.dup(root_fd)
        try:
            for part in parts[:-1]:
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
                os.close(parent_fd)
                parent_fd = next_fd
            file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
        finally:
            os.close(parent_fd)
        observed = os.fstat(file_fd)
        if _candidate_identity(relative, observed) != candidate_id or (observed.st_dev, observed.st_ino) != (expected.st_dev, expected.st_ino):
            os.close(file_fd)
            raise ValueError("external POD5 candidate changed before registration")
        return root / relative, file_fd, root_fd, relative
    except BaseException:
        os.close(root_fd)
        raise


def resolve_external_pod5_candidate(candidate_id: str) -> Path:
    path, file_fd, root_fd, _relative = _open_descriptor_candidate(candidate_id)
    os.close(file_fd)
    os.close(root_fd)
    return path


def _now() -> datetime:
    return datetime.utcnow()


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex}"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _public_representation(record: OntRawSignalRepresentation) -> dict[str, Any]:
    manifest = record.artifact_manifest if isinstance(record.artifact_manifest, dict) else {}
    raw_artifacts = manifest.get("artifacts")
    artifacts: list[Any] = raw_artifacts if isinstance(raw_artifacts, list) else []
    return {
        "representation_id": record.id,
        "run_id": record.run_id,
        "observed_generation": record.observed_generation,
        "role": record.role,
        "source_kind": record.source_kind,
        "format": record.format,
        "source_fidelity": record.source_fidelity,
        "state": record.state,
        "reason_code": record.reason_code,
        "manifest_sha256": record.manifest_sha256,
        "artifact_count": len(artifacts),
        "artifacts": [
            {
                key: artifact.get(key)
                for key in (
                    "artifact_id",
                    "kind",
                    "bytes",
                    "sha256",
                    "partition_fingerprint",
                    "read_count",
                )
                if artifact.get(key) is not None
            }
            for artifact in artifacts
            if isinstance(artifact, dict)
        ],
        "read_count": record.read_count,
        "profile_id": record.profile_id,
        "compression": dict(record.compression or {}),
        "parent_representation_ids": list(record.parent_representation_ids or []),
        "parent_manifest_sha256s": list(record.parent_manifest_sha256s or []),
        "runtime_identity": dict(record.runtime_identity or {}),
        "validation_receipts": dict(record.validation_receipts or {}),
        "source_removed": bool((record.validation_receipts or {}).get("source_removed")),
        "validation": {
            "source_identity_closed": bool((record.validation_receipts or {}).get("source_preflight")),
            "adjacent_index_validated": bool((record.validation_receipts or {}).get("adjacent_index")),
            "semantic_contract_validated": bool((record.validation_receipts or {}).get("semantic")),
        },
        "published_at": record.published_at.isoformat() if record.published_at else None,
        "created_at": record.created_at.isoformat(),
    }


async def _exact_generation(session: AsyncSession, run_id: str, observed_generation: int) -> tuple[OntInstrumentRun, OntInstrumentRunEvent]:
    if isinstance(observed_generation, bool) or observed_generation < 1:
        raise ValueError("observed_generation must be a positive integer")
    run = await session.get(OntInstrumentRun, run_id)
    if run is None:
        raise KeyError(run_id)
    event = (
        await session.execute(
            select(OntInstrumentRunEvent).where(
                OntInstrumentRunEvent.run_id == run_id,
                OntInstrumentRunEvent.observed_generation == observed_generation,
            )
        )
    ).scalar_one_or_none()
    if event is None:
        raise KeyError(f"{run_id}/{observed_generation}")
    return run, event


def _sealed_manifest(run: OntInstrumentRun, observed_generation: int) -> dict[str, Any]:
    manifest = run.terminal_artifact_manifest
    digest = run.terminal_artifact_manifest_sha256
    if run.state not in _TERMINAL_STATES or not isinstance(manifest, dict) or not _is_sha256(digest):
        raise ValueError("raw-signal representations require a sealed terminal generation")
    if manifest.get("run_id") != run.id or manifest.get("observed_generation") != observed_generation or _digest(manifest) != digest:
        raise ValueError("sealed terminal manifest does not bind the exact requested generation")
    return manifest


def _require_sealed_generation(run: OntInstrumentRun, event: OntInstrumentRunEvent) -> None:
    if event.state not in _TERMINAL_STATES:
        raise ValueError("raw-signal registration requires a sealed terminal generation")
    marker = run.last_minknow_payload if isinstance(run.last_minknow_payload, dict) else {}
    if marker.get("schema") == "bms.ont.external-raw-signal-registration.v1":
        if run.minknow_run_id is not None or event.observed_generation != run.observed_generation:
            raise ValueError("external raw-signal generation identity is invalid")
        return
    _sealed_manifest(run, event.observed_generation)


def _require_derivable_generation(
    run: OntInstrumentRun,
    event: OntInstrumentRunEvent,
    source: OntRawSignalRepresentation,
) -> None:
    if source.source_kind != "minknow_live":
        _require_sealed_generation(run, event)
        return
    receipts = source.validation_receipts if isinstance(source.validation_receipts, dict) else {}
    if (
        event.state != "running"
        or receipts.get("stable_observations") != 2
        or receipts.get("retention_policy") not in {"pod5_and_blow5", "blow5_only"}
    ):
        raise ValueError("live MinKNOW POD5 derivation requires a stable running-generation receipt")


def _seal_native_pod5_artifacts(terminal_artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    for position, terminal_artifact in enumerate(terminal_artifacts):
        path = Path(str(terminal_artifact.get("path", "")))
        sealed = _file_artifact(
            path,
            str(terminal_artifact.get("artifact_id") or f"native-pod5-{position}"),
            kind="pod5",
        )
        if sealed["bytes"] != terminal_artifact.get("bytes") or sealed["sha256"] != terminal_artifact.get("sha256"):
            raise ValueError("native POD5 differs from the sealed terminal manifest")
        artifacts.append(sealed)
    return artifacts


async def retained_pod5_launch_binding(session: AsyncSession, root: Path) -> dict[str, Any] | None:
    """Select an existing closed, retention-pinned native POD5 generation.

    External uploads/live chunks remain mutable and retain the task snapshot.
    This is a reuse observation, never a new submission admission condition.
    """
    root = root.resolve()
    records = (await session.execute(select(OntRawSignalRepresentation).where(
        OntRawSignalRepresentation.format == 'pod5',
        OntRawSignalRepresentation.role == 'source',
        OntRawSignalRepresentation.source_kind == 'minknow_native',
        OntRawSignalRepresentation.retention_pinned_at.is_not(None),
        # Every eligible manifest must be wholly under this selected root.
        # Restrict the existing JSON path before loading unrelated manifests.
        OntRawSignalRepresentation.artifact_manifest['artifacts'][0]['path'].as_string().startswith(
            root.as_posix().rstrip('/') + '/', autoescape=True),
    ))).scalars().all()
    for record in records:
        manifest = record.artifact_manifest or {}
        if not manifest.get('source_terminal_manifest_sha256') or _digest(manifest) != record.manifest_sha256:
            continue
        artifacts = manifest.get('artifacts') or []
        if not artifacts or any(not Path(item['path']).is_relative_to(root) for item in artifacts):
            continue
        files = {}
        try:
            for item in artifacts:
                path = _revalidate_descriptor_artifact(item, authority='retained POD5 generation')
                # The version lets preflight see this is the file hashed at acquisition, without hashing it again.
                files[path.relative_to(root).as_posix()] = {'sha256': item['sha256'], 'bytes': item['bytes'],
                                                            'mtime_ns': item.get('mtime_ns'), 'ctime_ns': item.get('ctime_ns')}
        except (OSError, ValueError):
            continue
        return {'representation_id': record.id, 'manifest_sha256': record.manifest_sha256, 'files': files}
    return None


async def register_native_pod5_generation(session: AsyncSession, *, run_id: str, observed_generation: int) -> list[dict[str, Any]]:
    """Register immutable MinKNOW POD5 shards from the sealed acquisition manifest."""
    run, _event = await _exact_generation(session, run_id, observed_generation)
    manifest = _sealed_manifest(run, observed_generation)
    terminal_artifacts = [dict(item) for item in manifest.get("artifacts", []) if isinstance(item, dict) and item.get("kind") == "pod5"]
    if not terminal_artifacts:
        return []
    artifacts = _seal_native_pod5_artifacts(terminal_artifacts)
    source_manifest = {
        "schema": "bms.ont.raw-signal-artifacts.v1",
        "run_id": run_id,
        "observed_generation": observed_generation,
        "format": "pod5",
        "source_terminal_manifest_sha256": run.terminal_artifact_manifest_sha256,
        "artifacts": artifacts,
    }
    manifest_sha256 = _digest(source_manifest)
    existing = (
        await session.execute(
            select(OntRawSignalRepresentation).where(
                OntRawSignalRepresentation.run_id == run_id,
                OntRawSignalRepresentation.observed_generation == observed_generation,
                OntRawSignalRepresentation.manifest_sha256 == manifest_sha256,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        existing = OntRawSignalRepresentation(
            id=_id("ont-raw-rep"),
            run_id=run_id,
            observed_generation=observed_generation,
            role="source",
            source_kind="minknow_native",
            format="pod5",
            source_fidelity="native_acquisition_evidence",
            state=_UNAVAILABLE,
            reason_code="pod5_acquisition_identity_validation_required",
            artifact_manifest=source_manifest,
            manifest_sha256=manifest_sha256,
            parent_representation_ids=[],
            parent_manifest_sha256s=[],
            compression={},
            runtime_identity={},
            validation_receipts={"terminal_manifest_sha256": run.terminal_artifact_manifest_sha256},
            acquisition_id=(run.last_minknow_payload or {}).get("acquisition_id") if isinstance(run.last_minknow_payload, dict) else None,
            retention_pinned_at=_now(),
            created_at=_now(),
        )
        session.add(existing)
        await session.flush()
    if existing.acquisition_id:
        await request_blow5_derivation(
            session,
            run_id=run_id,
            observed_generation=observed_generation,
            source_representation_id=existing.id,
            consumer_id="ont-terminal-reconciliation",
            preference="auto",
            automatic=True,
        )
    return [_public_representation(existing)]


async def register_live_pod5_chunks(
    session: AsyncSession,
    *,
    run_id: str,
    observed_generation: int,
    stable_paths: list[Path],
    identity_snapshot: dict[str, dict[str, int]],
) -> list[dict[str, Any]]:
    """Register and queue newly closed MinKNOW POD5 chunks while acquisition continues."""
    if not live_conversion_enabled() or not stable_paths:
        return []
    run, event = await _exact_generation(session, run_id, observed_generation)
    if event.state != "running" or event.observed_generation != run.observed_generation:
        return []
    acquisition_id = (run.last_minknow_payload or {}).get("acquisition_id") if isinstance(run.last_minknow_payload, dict) else None
    if not acquisition_id:
        return []
    prior = (
        await session.execute(
            select(OntRawSignalRepresentation).where(
                OntRawSignalRepresentation.run_id == run_id,
                OntRawSignalRepresentation.source_kind == "minknow_live",
            )
        )
    ).scalars().all()
    prior_by_identity = {
        tuple(item.get(field) for field in ("device", "inode", "bytes", "mtime_ns", "ctime_ns")): representation
        for representation in prior
        for item in (representation.artifact_manifest or {}).get("artifacts", [])
        if isinstance(item, dict)
    }
    registered: list[dict[str, Any]] = []
    policy = raw_signal_retention_policy()
    approved_roots = _live_output_roots(run)
    for position, path in enumerate(stable_paths):
        expected = identity_snapshot.get(str(path))
        if not isinstance(expected, dict):
            continue
        try:
            artifact, file_fd = _open_live_pod5_candidate(
                path,
                approved_roots,
                expected,
                f"live-pod5-{observed_generation}-{position}",
            )
        except (OSError, RuntimeError, ValueError):
            continue
        if any(artifact.get(field) != expected.get(field) for field in ("device", "inode", "bytes", "mtime_ns", "ctime_ns")):
            os.close(file_fd)
            continue
        identity = tuple(artifact.get(field) for field in ("device", "inode", "bytes", "mtime_ns", "ctime_ns"))
        existing_representation = prior_by_identity.get(identity)
        if existing_representation is not None:
            try:
                await request_blow5_derivation(
                    session,
                    run_id=run_id,
                    observed_generation=existing_representation.observed_generation,
                    source_representation_id=existing_representation.id,
                    consumer_id="ont-live-minknow-conversion",
                    preference="auto",
                    automatic=True,
                )
            finally:
                os.close(file_fd)
            continue
        _hold_source_descriptors_through_transaction(session, [file_fd])
        manifest = {
            "schema": "bms.ont.raw-signal-live-chunk.v1",
            "run_id": run_id,
            "observed_generation": observed_generation,
            "format": "pod5",
            "acquisition_id": acquisition_id,
            "artifacts": [artifact],
        }
        representation = OntRawSignalRepresentation(
            id=_id("ont-raw-rep"),
            run_id=run_id,
            observed_generation=observed_generation,
            role="source",
            source_kind="minknow_live",
            format="pod5",
            source_fidelity="native_acquisition_live_chunk",
            state=_UNAVAILABLE,
            reason_code="live_pod5_chunk_queued",
            artifact_manifest=manifest,
            manifest_sha256=_digest(manifest),
            parent_representation_ids=[],
            parent_manifest_sha256s=[],
            compression={},
            runtime_identity={},
            validation_receipts={
                "stable_observations": 2,
                "retention_policy": policy,
                "retention_disposition": retention_disposition(),
                "source_deletion_enabled": retention_deletion_enabled(),
            },
            acquisition_id=acquisition_id,
            retention_pinned_at=_now(),
            created_at=_now(),
        )
        session.add(representation)
        await session.flush()
        await request_blow5_derivation(
            session,
            run_id=run_id,
            observed_generation=observed_generation,
            source_representation_id=representation.id,
            consumer_id="ont-live-minknow-conversion",
            preference="auto",
            automatic=True,
        )
        prior_by_identity[identity] = representation
        registered.append(_public_representation(representation))
    return registered


def _resolve_input_file(record: InputFile, expected_format: str) -> Path:
    suffixes = {"pod5": (".pod5",), "slow5": (".slow5",), "blow5": (".blow5",)}[expected_format]
    candidate = (Path(record.directory) / record.filename).expanduser().resolve(strict=True)
    if not candidate.name.lower().endswith(suffixes) or not candidate.is_file() or candidate.is_symlink():
        raise ValueError(f"input file is not a regular {expected_format.upper()} artifact")
    return candidate


def _file_artifact(
    path: Path,
    artifact_id: str,
    *,
    kind: str,
    opened_fd: int | None = None,
    governed_root_path: Path | None = None,
    governed_root_fd: int | None = None,
    governed_relative_path: str | None = None,
) -> dict[str, Any]:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open(path, flags) if opened_fd is None else opened_fd
    close_fd = opened_fd is None
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("raw-signal artifact must be a regular file")
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1024 * 1024):
            digest.update(chunk)
        after = os.fstat(fd)
        before_identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        after_identity = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
        if before_identity != after_identity:
            raise ValueError("raw-signal source changed while it was being registered")
        if governed_root_path is not None and governed_root_fd is not None and governed_relative_path is not None:
            parent_info = os.fstat(governed_root_fd)
            root_path = governed_root_path
            relative_path = governed_relative_path
        else:
            visible = path.lstat()
            visible_identity = (visible.st_dev, visible.st_ino, visible.st_size, visible.st_mtime_ns, visible.st_ctime_ns)
            if visible_identity != after_identity:
                raise ValueError("raw-signal source path changed while it was being registered")
            parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                parent_info = os.fstat(parent_fd)
            finally:
                os.close(parent_fd)
            root_path = path.parent
            relative_path = path.name
        return {
            "artifact_id": artifact_id,
            "kind": kind,
            "bytes": info.st_size,
            "sha256": digest.hexdigest(),
            "path": str(path),
            "device": info.st_dev,
            "inode": info.st_ino,
            "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns,
            "governed_root_path": str(root_path),
            "governed_root_device": parent_info.st_dev,
            "governed_root_inode": parent_info.st_ino,
            "governed_relative_path": relative_path,
        }
    finally:
        if close_fd:
            os.close(fd)


def _hold_source_descriptors_through_transaction(session: AsyncSession, fds: list[int]) -> None:
    """Close governed source descriptors only after outer commit or rollback."""
    state = {"fds": list(fds)}

    def close_descriptors(_session: Any, transaction: Any) -> None:
        if transaction.parent is not None:
            return
        held = state.pop("fds", [])
        for fd in held:
            os.close(fd)

    event.listen(session.sync_session, "after_transaction_end", close_descriptors)


def _retain_external_indexed_pair(
    artifacts: list[dict[str, Any]], *, run_id: str, observed_generation: int,
) -> list[dict[str, Any]]:
    """Acquire a mutable external pair once in the representation publication owner."""
    import tempfile

    configured = Path(os.getenv(BLOW5_STAGING_ROOT_ENV) or blow5_default_staging_root()).expanduser()
    root = configured.parent / "ont-raw-signal" / _publication_component(run_id, authority="run ID") / str(observed_generation)
    parent_fd = _open_absolute_directory_nofollow(configured.parent)
    try:
        root_fd = _open_relative_directory(parent_fd, ("ont-raw-signal", run_id, str(observed_generation)), create=True)
    finally:
        os.close(parent_fd)
    destination = root / ("external-" + _digest(artifacts))
    final_fd = -1
    try:
        try:
            final_fd = _open_relative_directory(root_fd, (destination.name,))
        except FileNotFoundError:
            stage = Path(tempfile.mkdtemp(prefix=".external-pair-", dir=f"/proc/self/fd/{root_fd}"))
            try:
                for record, name in zip(artifacts, ("source.blow5", "source.blow5.idx"), strict=True):
                    _, descriptor = _open_descriptor_confined_artifact(record, authority="external indexed pair")
                    try:
                        digest = hashlib.sha256()
                        size = 0
                        with (stage / name).open("xb") as target:
                            while chunk := os.read(descriptor, 1024 * 1024):
                                target.write(chunk)
                                digest.update(chunk)
                                size += len(chunk)
                            target.flush()
                            os.fchmod(target.fileno(), 0o400)
                            os.fsync(target.fileno())
                        if size != record["bytes"] or digest.hexdigest() != record["sha256"]:
                            raise ValueError("external indexed pair changed during custody")
                    finally:
                        os.close(descriptor)
                try:
                    os.rename(stage.name, destination.name, src_dir_fd=root_fd, dst_dir_fd=root_fd)
                    os.fsync(root_fd)
                except OSError as exc:
                    if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY}:
                        raise
            finally:
                shutil.rmtree(stage, ignore_errors=True)
            final_fd = _open_relative_directory(root_fd, (destination.name,))
        retained = []
        for record, name in zip(artifacts, ("source.blow5", "source.blow5.idx"), strict=True):
            descriptor = _open_publication_regular(final_fd, name)
            try:
                item = _file_artifact(destination / name, record["artifact_id"], kind=record["kind"],
                    opened_fd=descriptor, governed_root_path=destination,
                    governed_root_fd=final_fd, governed_relative_path=name)
            finally:
                os.close(descriptor)
            if item["sha256"] != record["sha256"] or item["bytes"] != record["bytes"]:
                raise ValueError("retained indexed pair identity diverged")
            retained.append(item)
        _assert_publication_directory_identity(destination, final_fd, authority="external pair")
        return retained
    finally:
        if final_fd >= 0:
            os.close(final_fd)
        os.close(root_fd)


async def register_external_source(
    session: AsyncSession,
    *,
    run_id: str,
    observed_generation: int,
    format: str,
    input_file_id: str,
    index_input_file_id: str | None,
    source_fidelity: str,
    source_path_override: Path | None = None,
    source_artifact_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Register format-native external evidence using opaque tracked input IDs."""
    normalized_format = str(format).lower()
    if normalized_format not in _RAW_FORMATS:
        raise ValueError("format must be pod5, slow5, or blow5")
    if source_fidelity not in {"unknown", "native", "known_degraded", "verified_exact_samples"}:
        raise ValueError("unsupported source_fidelity")
    run, event = await _exact_generation(session, run_id, observed_generation)
    _require_sealed_generation(run, event)
    source = await session.get(InputFile, input_file_id)
    if source is None:
        raise KeyError(input_file_id)
    source_path = source_path_override or _resolve_input_file(source, normalized_format)
    artifacts = [
        dict(source_artifact_override)
        if source_artifact_override is not None
        else _file_artifact(source_path, source.id, kind=normalized_format)
    ]
    validation_receipts: dict[str, Any] = {}
    state = _UNAVAILABLE
    reason = "source_validation_required"
    if normalized_format == "blow5":
        if not index_input_file_id:
            raise ValueError("BLOW5 registration requires an adjacent tracked .idx input")
        index_record = await session.get(InputFile, index_input_file_id)
        if index_record is None:
            raise KeyError(index_input_file_id)
        index_path = (Path(index_record.directory) / index_record.filename).expanduser().resolve(strict=True)
        if index_path != Path(f"{source_path}.idx") or not index_path.is_file() or index_path.is_symlink():
            raise ValueError("BLOW5 index must be the adjacent <artifact>.blow5.idx tracked input")
        artifacts.append(_file_artifact(index_path, index_record.id, kind="blow5_index"))
        validation_receipts["adjacent_index"] = True
        reason = "blow5_index_semantic_validation_required"
    original_artifacts = artifacts
    if normalized_format == "blow5":
        artifacts = _retain_external_indexed_pair(
            artifacts, run_id=run_id, observed_generation=observed_generation,
        )
    manifest = {
        "schema": "bms.ont.raw-signal-artifacts.v1",
        "run_id": run_id,
        "observed_generation": observed_generation,
        "format": normalized_format,
        "external_native": True,
        "artifacts": artifacts,
    }
    if normalized_format == "blow5":
        manifest["retained_indexed_pair"] = True
        manifest["source_artifacts"] = original_artifacts
    manifest_sha256 = _digest(manifest)
    existing = (
        await session.execute(
            select(OntRawSignalRepresentation).where(
                OntRawSignalRepresentation.run_id == run_id,
                OntRawSignalRepresentation.observed_generation == observed_generation,
                OntRawSignalRepresentation.manifest_sha256 == manifest_sha256,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        existing = OntRawSignalRepresentation(
            id=_id("ont-raw-rep"), run_id=run_id, observed_generation=observed_generation,
            role="source", source_kind="external_native", format=normalized_format,
            source_fidelity=source_fidelity, state=state, reason_code=reason,
            artifact_manifest=manifest, manifest_sha256=manifest_sha256,
            parent_representation_ids=[], parent_manifest_sha256s=[], compression={},
            runtime_identity={}, validation_receipts=validation_receipts,
            acquisition_id=None, retention_pinned_at=_now(), created_at=_now(),
        )
        session.add(existing)
        await session.flush()
    return _public_representation(existing)


async def create_external_run_registration(
    session: AsyncSession,
    *,
    domain_session: AsyncSession,
    format: str,
    input_file_id: str,
    index_input_file_id: str | None,
    source_fidelity: str,
    sample_id: str | None,
    experiment_group: str | None,
    external_registration_key: str | None = None,
    candidate_id: str | None = None,
    source_sha256: str | None = None,
    source_path_override: Path | None = None,
    source_artifact_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create one sealed external generation without MinKNOW or POD5 ancestry."""
    if not experiment_group:
        raise ValueError("exact active Domain Experiment is required")
    domain_context = await _validate_external_registration_context(
        domain_session,
        experiment_group=experiment_group,
        sample_id=sample_id,
    )
    now = _now()
    run_id = (
        f"ont-external-run-{external_registration_key[:32]}"
        if external_registration_key
        else _id("ont-external-run")
    )
    marker = {
        "schema": "bms.ont.external-raw-signal-registration.v1",
        "format": format,
        "input_file_id": input_file_id,
        "index_input_file_id": index_input_file_id,
        "candidate_id": candidate_id,
        "source_sha256": source_sha256,
        "sample_id": sample_id,
        "domain_context": domain_context,
    }
    input_record = await session.get(InputFile, input_file_id)
    if input_record is None:
        raise KeyError(input_file_id)
    source_path = source_path_override or _resolve_input_file(input_record, format)
    source_artifact = (
        dict(source_artifact_override)
        if source_artifact_override is not None
        else _file_artifact(source_path, f"{run_id}:source", kind=format)
    )
    run = OntInstrumentRun(
        id=run_id,
        position_id="external",
        minknow_run_id=None,
        state="completed",
        observed_at=now,
        observed_generation=1,
        sample_id=sample_id,
        experiment_group=experiment_group,
        external_registration_key=external_registration_key,
        external_source_device=source_artifact.get("device"),
        external_source_inode=source_artifact.get("inode"),
        external_source_bytes=source_artifact.get("bytes"),
        external_source_mtime_ns=source_artifact.get("mtime_ns"),
        external_source_ctime_ns=source_artifact.get("ctime_ns"),
        external_source_root_device=source_artifact.get("governed_root_device"),
        external_source_root_inode=source_artifact.get("governed_root_inode"),
        external_source_relative_path=source_artifact.get("governed_relative_path"),
        kit=None,
        output_directories={},
        output_files={"fastq": [], "pod5": [], "bam": []},
        handoff_ready=False,
        last_minknow_payload=marker,
        # External source custody is sealed by its registration and representation
        # manifests. It is not a MinKNOW terminal acquisition receipt.
        created_at=now,
    )
    event = OntInstrumentRunEvent(
        id=_id("ont-event"),
        run_id=run_id,
        event_type="external_raw_signal_registered",
        state="completed",
        observed_at=now,
        observed_generation=1,
        minknow_payload=marker,
        output_files={"fastq": [], "pod5": [], "bam": []},
    )
    session.add_all((run, event))
    await session.flush()
    representation = await register_external_source(
        session,
        run_id=run_id,
        observed_generation=1,
        format=format,
        input_file_id=input_file_id,
        index_input_file_id=index_input_file_id,
        source_fidelity=source_fidelity,
        source_path_override=source_path,
        source_artifact_override=source_artifact,
    )
    return {"run_id": run_id, "observed_generation": 1, "representation": representation}


async def import_uploaded_raw_signal(
    session: AsyncSession, domain_session: AsyncSession, *, file_path: str,
    format: str, index_file_path: str | None, experiment_group: str,
    sample_id: str | None,
) -> dict[str, Any]:
    """Register uploaded native bytes through the existing run/source authority."""
    from paths import get_inputs_dir, resolve_allowed_path

    await _validate_external_registration_context(
        domain_session, experiment_group=experiment_group, sample_id=sample_id,
    )
    if format not in _RAW_FORMATS:
        raise ValueError("format must be pod5, slow5, or blow5")
    pattern = r"inputs/ont-raw-signal/[0-9a-f-]{36}/[A-Za-z0-9_.-]{1,200}"
    if re.fullmatch(pattern, file_path) is None or not file_path.endswith(f".{format}"):
        raise ValueError("select a native raw-signal upload")
    if (format == "blow5" and index_file_path != file_path + ".idx") or (format != "blow5" and index_file_path is not None):
        raise ValueError("indexed BLOW5 requires its adjacent uploaded .blow5.idx")

    records = []
    artifacts = []
    for relative, kind in [(file_path, format), *([(index_file_path, "blow5_index")] if index_file_path else [])]:
        path = resolve_allowed_path(relative)
        lexical = get_inputs_dir() / Path(relative).relative_to("inputs")
        if path != Path(os.path.abspath(lexical)):
            raise ValueError("raw-signal uploads must not traverse symlinks")
        artifact = await asyncio.to_thread(_file_artifact, path, "upload", kind=kind)
        identity = str(uuid5(NAMESPACE_URL, f"bms:raw-signal-upload:{relative}:{artifact['sha256']}"))
        artifact["artifact_id"] = identity
        await session.execute(sqlite_insert(InputFile.__table__).values(
            id=identity, filename=path.name, file_type=kind, directory=str(path.parent),
            size_bytes=artifact["bytes"],
        ).on_conflict_do_nothing(index_elements=["id"]))
        records.append(identity)
        artifacts.append(artifact)

    candidate_id = _digest({"upload": file_path, "artifacts": [a["sha256"] for a in artifacts]})
    registration_key = _digest({"candidate_id": candidate_id, "experiment_group": experiment_group, "sample_id": sample_id})
    replay = await _external_registration_replay(
        session, registration_key=registration_key, candidate_id=candidate_id,
        source_sha256=artifacts[0]["sha256"], sample_id=sample_id, experiment_group=experiment_group,
    )
    if replay is not None:
        return replay
    result = await create_external_run_registration(
        session, domain_session=domain_session, format=format, input_file_id=records[0],
        index_input_file_id=records[1] if len(records) == 2 else None,
        source_fidelity="unknown", sample_id=sample_id, experiment_group=experiment_group,
        external_registration_key=registration_key, candidate_id=candidate_id,
        source_sha256=artifacts[0]["sha256"], source_artifact_override=artifacts[0],
    )
    return {**result, "already_registered": False}


async def _validate_external_registration_context(
    domain_session: AsyncSession,
    *,
    experiment_group: str,
    sample_id: str | None,
) -> dict[str, Any]:
    domain = await domain_session.get(MolBioNGSDomainState, experiment_group)
    if domain is None or domain.current_state_revision_id is None:
        raise ValueError("exact active Domain Experiment is required")
    context: dict[str, Any] = {
        "experiment_group": experiment_group,
        "state_revision_id": domain.current_state_revision_id,
        "binding_revision_id": domain.binding_receipt_id,
        "head_generation": domain.head_generation,
        "sample_revision_id": None,
    }
    if sample_id is None:
        return context
    sample = await domain_session.get(MolBioNGSSample, sample_id)
    if (
        sample is None
        or sample.global_domain_experiment_id != experiment_group
        or sample.archived_at is not None
    ):
        raise ValueError("sample is not an active member of the exact Domain Experiment")
    context["sample_revision_id"] = sample.current_revision_id
    return context


async def _external_registration_replay(
    session: AsyncSession,
    *,
    registration_key: str,
    candidate_id: str,
    source_sha256: str | None,
    sample_id: str | None,
    experiment_group: str,
) -> dict[str, Any] | None:
    run = (
        await session.execute(
            select(OntInstrumentRun).where(
                OntInstrumentRun.external_registration_key == registration_key
            )
        )
    ).scalar_one_or_none()
    if run is None:
        return None
    marker = run.last_minknow_payload if isinstance(run.last_minknow_payload, dict) else {}
    expected = {
        "candidate_id": candidate_id,
        "sample_id": sample_id,
    }
    if source_sha256 is not None:
        expected["source_sha256"] = source_sha256
    if (
        run.experiment_group != experiment_group
        or run.sample_id != sample_id
        or any(marker.get(key) != value for key, value in expected.items())
    ):
        raise ValueError("external POD5 registration identity conflicts with existing authority")
    representations = await list_representations(
        session,
        run_id=run.id,
        observed_generation=run.observed_generation,
    )
    source = next((item for item in representations if item["role"] == "source"), None)
    if source is None or source["manifest_sha256"] is None:
        raise ValueError("external POD5 registration is incomplete")
    return {
        "run_id": run.id,
        "observed_generation": run.observed_generation,
        "representation": source,
        "already_registered": True,
    }


async def _adopt_legacy_external_registration(
    session: AsyncSession,
    *,
    registration_key: str,
    candidate_id: str,
    source_path: Path,
    source_artifact: dict[str, Any],
    sample_id: str | None,
    experiment_group: str,
) -> dict[str, Any] | None:
    """Upgrade one exact pre-key registration without creating a duplicate run."""
    sample_clause = (
        OntInstrumentRun.sample_id.is_(None)
        if sample_id is None
        else OntInstrumentRun.sample_id == sample_id
    )
    runs = (
        await session.execute(
            select(OntInstrumentRun).where(
                OntInstrumentRun.external_registration_key.is_(None),
                OntInstrumentRun.experiment_group == experiment_group,
                sample_clause,
            )
        )
    ).scalars().all()
    identity_values = {
        "external_source_device": source_artifact["device"],
        "external_source_inode": source_artifact["inode"],
        "external_source_bytes": source_artifact["bytes"],
        "external_source_mtime_ns": source_artifact["mtime_ns"],
        "external_source_ctime_ns": source_artifact["ctime_ns"],
        "external_source_root_device": source_artifact["governed_root_device"],
        "external_source_root_inode": source_artifact["governed_root_inode"],
        "external_source_relative_path": source_artifact["governed_relative_path"],
    }
    matches: list[tuple[OntInstrumentRun, dict[str, Any]]] = []
    for run in runs:
        marker = run.last_minknow_payload if isinstance(run.last_minknow_payload, dict) else {}
        if marker.get("schema") != "bms.ont.external-raw-signal-registration.v1":
            continue
        source = (
            await session.execute(
                select(OntRawSignalRepresentation).where(
                    OntRawSignalRepresentation.run_id == run.id,
                    OntRawSignalRepresentation.observed_generation == run.observed_generation,
                    OntRawSignalRepresentation.role == "source",
                )
            )
        ).scalar_one_or_none()
        artifacts = (
            source.artifact_manifest.get("artifacts", [])
            if source is not None and isinstance(source.artifact_manifest, dict)
            else []
        )
        exact = [
            item
            for item in artifacts
            if isinstance(item, dict)
            and item.get("kind") == "pod5"
            and item.get("path") == str(source_path)
            and item.get("bytes") == source_artifact["bytes"]
            and item.get("sha256") == source_artifact["sha256"]
            and all(
                item.get(key) == source_artifact[key]
                for key in (
                    "device", "inode", "mtime_ns", "ctime_ns",
                    "governed_root_device", "governed_root_inode", "governed_relative_path",
                )
            )
        ]
        if len(exact) != 1:
            continue
        matches.append((run, marker))
    if len(matches) > 1:
        raise ValueError("ambiguous legacy external POD5 registration authority")
    if not matches:
        return None
    run, marker = matches[0]
    upgraded_marker = {
        **marker,
        "candidate_id": candidate_id,
        "source_sha256": source_artifact["sha256"],
        "sample_id": sample_id,
    }
    for attempt in range(3):
        try:
            async with session.begin_nested():
                adoption = await session.execute(
                    update(OntInstrumentRun)
                    .where(
                        OntInstrumentRun.id == run.id,
                        OntInstrumentRun.external_registration_key.is_(None),
                    )
                    .values(
                        external_registration_key=registration_key,
                        last_minknow_payload=upgraded_marker,
                        **identity_values,
                    )
                    .execution_options(synchronize_session=False)
                )
        except (IntegrityError, OperationalError):
            adoption = None
        session.expire_all()
        replay = await _external_registration_replay(
            session,
            registration_key=registration_key,
            candidate_id=candidate_id,
            source_sha256=source_artifact["sha256"],
            sample_id=sample_id,
            experiment_group=experiment_group,
        )
        if replay is not None:
            return replay
        if adoption is not None and adoption.rowcount == 1:
            raise ValueError("legacy external POD5 adoption was not durably replayable")
        if attempt < 2:
            await asyncio.sleep(0.05 * (attempt + 1))
    raise ValueError("legacy external POD5 registration conflicted with concurrent authority")


async def _backfill_keyed_external_source_identity(
    session: AsyncSession,
    *,
    registration_key: str,
    source_path: Path,
    source_artifact: dict[str, Any],
) -> None:
    run = (
        await session.execute(
            select(OntInstrumentRun).where(
                OntInstrumentRun.external_registration_key == registration_key
            )
        )
    ).scalar_one_or_none()
    if run is None or run.external_source_device is not None:
        return
    source = (
        await session.execute(
            select(OntRawSignalRepresentation).where(
                OntRawSignalRepresentation.run_id == run.id,
                OntRawSignalRepresentation.observed_generation == run.observed_generation,
                OntRawSignalRepresentation.role == "source",
            )
        )
    ).scalar_one_or_none()
    artifacts = (
        source.artifact_manifest.get("artifacts", [])
        if source is not None and isinstance(source.artifact_manifest, dict)
        else []
    )
    exact = [
        item
        for item in artifacts
        if isinstance(item, dict)
        and item.get("kind") == "pod5"
        and item.get("path") == str(source_path)
        and item.get("bytes") == source_artifact["bytes"]
        and item.get("sha256") == source_artifact["sha256"]
        and all(
            item.get(key) == source_artifact[key]
            for key in (
                "device", "inode", "mtime_ns", "ctime_ns",
                "governed_root_device", "governed_root_inode", "governed_relative_path",
            )
        )
    ]
    if len(exact) != 1:
        raise ValueError("legacy external POD5 authority does not match the selected source")
    await session.execute(
        update(OntInstrumentRun)
        .where(
            OntInstrumentRun.id == run.id,
            OntInstrumentRun.external_source_device.is_(None),
        )
        .values(
            external_source_device=source_artifact["device"],
            external_source_inode=source_artifact["inode"],
            external_source_bytes=source_artifact["bytes"],
            external_source_mtime_ns=source_artifact["mtime_ns"],
            external_source_ctime_ns=source_artifact["ctime_ns"],
            external_source_root_device=source_artifact["governed_root_device"],
            external_source_root_inode=source_artifact["governed_root_inode"],
            external_source_relative_path=source_artifact["governed_relative_path"],
        )
        .execution_options(synchronize_session=False)
    )
    session.expire_all()


async def register_external_pod5_candidate(
    session: AsyncSession,
    domain_session: AsyncSession,
    *,
    candidate_id: str,
    sample_id: str | None,
    experiment_group: str,
) -> dict[str, Any]:
    """Immutably register one server-governed POD5 candidate as a sealed run."""
    experiment_group = experiment_group.strip()
    if not experiment_group:
        raise ValueError("exact Domain Experiment ID is required")
    registration_key = _digest({
        "candidate_id": candidate_id,
        "experiment_group": experiment_group,
        "sample_id": sample_id,
    })
    replay = await _external_registration_replay(
        session,
        registration_key=registration_key,
        candidate_id=candidate_id,
        source_sha256=None,
        sample_id=sample_id,
        experiment_group=experiment_group,
    )
    if replay is not None:
        return replay
    # Release the read snapshot before taking serialized SQLite adoption authority.
    await session.rollback()
    await _validate_external_registration_context(
        domain_session,
        experiment_group=experiment_group,
        sample_id=sample_id,
    )
    source_path, source_fd, root_fd, relative_path = _open_descriptor_candidate(candidate_id)
    try:
        probe = _file_artifact(source_path, "candidate", kind="pod5", opened_fd=source_fd)
        root_info = os.fstat(root_fd)
        root_path = source_path
        for _part in Path(relative_path).parts:
            root_path = root_path.parent
        probe.update({
            "governed_root_path": str(root_path),
            "governed_root_device": root_info.st_dev,
            "governed_root_inode": root_info.st_ino,
            "governed_relative_path": relative_path,
        })
    except BaseException:
        os.close(source_fd)
        os.close(root_fd)
        raise
    try:
        if session.bind is not None and session.bind.dialect.name == "sqlite":
            await session.execute(text("BEGIN IMMEDIATE"))
    except BaseException:
        os.close(source_fd)
        os.close(root_fd)
        raise
    _hold_source_descriptors_through_transaction(session, [source_fd, root_fd])

    await _backfill_keyed_external_source_identity(
        session,
        registration_key=registration_key,
        source_path=source_path,
        source_artifact=probe,
    )
    replay = await _external_registration_replay(
        session,
        registration_key=registration_key,
        candidate_id=candidate_id,
        source_sha256=probe["sha256"],
        sample_id=sample_id,
        experiment_group=experiment_group,
    )
    if replay is not None:
        return replay

    adopted = await _adopt_legacy_external_registration(
        session,
        registration_key=registration_key,
        candidate_id=candidate_id,
        source_path=source_path,
        source_artifact=probe,
        sample_id=sample_id,
        experiment_group=experiment_group,
    )
    if adopted is not None:
        return adopted

    replay = await _external_registration_replay(
        session,
        registration_key=registration_key,
        candidate_id=candidate_id,
        source_sha256=probe["sha256"],
        sample_id=sample_id,
        experiment_group=experiment_group,
    )
    if replay is not None:
        return replay

    input_file_id = str(uuid5(
        NAMESPACE_URL,
        f"bms:external-pod5:{candidate_id}:{probe['sha256']}",
    ))
    probe["artifact_id"] = input_file_id
    await session.execute(
        sqlite_insert(InputFile.__table__).values(
            id=input_file_id,
            filename=source_path.name,
            file_type="pod5",
            directory=str(source_path.parent),
            size_bytes=probe["bytes"],
        ).on_conflict_do_nothing(index_elements=["id"])
    )
    tracked = await session.get(InputFile, input_file_id)
    if (
        tracked is None
        or tracked.filename != source_path.name
        or tracked.directory != str(source_path.parent)
        or tracked.size_bytes != probe["bytes"]
    ):
        raise ValueError("tracked POD5 identity conflicts with existing authority")

    try:
        async with session.begin_nested():
            result = await create_external_run_registration(
                session,
                domain_session=domain_session,
                format="pod5",
                input_file_id=input_file_id,
                index_input_file_id=None,
                source_fidelity="native",
                sample_id=sample_id,
                experiment_group=experiment_group,
                external_registration_key=registration_key,
                candidate_id=candidate_id,
                source_sha256=probe["sha256"],
                source_path_override=source_path,
                source_artifact_override=probe,
            )
    except IntegrityError:
        replay = await _external_registration_replay(
            session,
            registration_key=registration_key,
            candidate_id=candidate_id,
            source_sha256=probe["sha256"],
            sample_id=sample_id,
            experiment_group=experiment_group,
        )
        if replay is None:
            raise ValueError("external POD5 registration conflicted with concurrent authority")
        return replay

    representation = await session.get(
        OntRawSignalRepresentation,
        result["representation"]["representation_id"],
    )
    manifest = representation.artifact_manifest if representation is not None else {}
    artifacts = manifest.get("artifacts", []) if isinstance(manifest, dict) else []
    if not artifacts or artifacts[0].get("sha256") != probe["sha256"]:
        raise ValueError("raw-signal source changed between intake validation steps")
    result["already_registered"] = False
    return result


async def list_representations(session: AsyncSession, *, run_id: str, observed_generation: int) -> list[dict[str, Any]]:
    await _exact_generation(session, run_id, observed_generation)
    records = list((await session.execute(
        select(OntRawSignalRepresentation).where(
            OntRawSignalRepresentation.run_id == run_id,
            OntRawSignalRepresentation.observed_generation == observed_generation,
        ).order_by(OntRawSignalRepresentation.created_at, OntRawSignalRepresentation.id)
    )).scalars())
    return [_public_representation(record) for record in records]


def _mode(state: str, reason: str, representation_id: str | None = None) -> dict[str, Any]:
    return {"state": state, "reason_code": reason, "representation_id": representation_id}


async def capabilities(session: AsyncSession, *, run_id: str, observed_generation: int, preference: RepresentationPreference = "auto") -> dict[str, Any]:
    if preference not in {"auto", "pod5", "blow5"}:
        raise ValueError("representation_preference must be auto, pod5, or blow5")
    reps = await list_representations(session, run_id=run_id, observed_generation=observed_generation)
    ready_pod5 = next((item for item in reps if item["format"] == "pod5" and item["state"] == _READY), None)
    ready_blow5 = next((item for item in reps if item["format"] == "blow5" and item["state"] == _READY and item["validation"]["adjacent_index_validated"]), None)
    any_pod5 = next((item for item in reps if item["format"] == "pod5" and not item["source_removed"]), None)
    any_convertible = any_pod5 or next((item for item in reps if item["format"] == "slow5"), None)
    blow5_state = _mode(_READY, "indexed_blow5_ready", ready_blow5["representation_id"]) if ready_blow5 else (
        _mode(_PREPARABLE, "qualified_conversion_required", any_convertible["representation_id"]) if any_convertible else _mode(_UNAVAILABLE, "no_pod5_slow5_or_indexed_blow5")
    )
    pod5_state = _mode(_READY, "qualified_pod5_ready", ready_pod5["representation_id"]) if ready_pod5 else (
        _mode(_PREPARABLE, "pod5_identity_validation_required", any_pod5["representation_id"]) if any_pod5 else _mode(_UNAVAILABLE, "no_pod5_representation")
    )
    selected = ready_pod5 if preference in {"auto", "pod5"} and ready_pod5 else ready_blow5 if preference in {"auto", "blow5"} else None
    from services.ont_signal_workbench import workbench_capabilities

    signal_capabilities = await workbench_capabilities(
        session, run_id=run_id, observed_generation=observed_generation
    )
    signal_modes = {
        name: {
            **signal_capabilities["modes"][name],
            "representation_id": ready_blow5["representation_id"] if ready_blow5 else None,
        }
        for name in ("signal_to_read", "signal_to_reference", "signal_pileup")
    }
    selection_reason = "ready_source_preferred" if selected and selected["role"] == "source" else "ready_requested_representation" if selected else "requested_representation_not_ready"
    return {
        "run_id": run_id,
        "observed_generation": observed_generation,
        "representation_preference": preference,
        "selected_representation_id": selected["representation_id"] if selected else None,
        "selected_format": selected["format"] if selected else None,
        "selection_reason_code": selection_reason,
        "modes": {
            "pod5_direct": pod5_state,
            "blow5_indexed": blow5_state,
            "raw_waveform": _mode(_READY, "indexed_blow5_lookup_ready", ready_blow5["representation_id"]) if ready_blow5 else blow5_state,
            **signal_modes,
            "igv": _mode(_UNAVAILABLE, "alignment_readiness_is_independent_and_reported_by_alignment_session"),
        },
        "representations": reps,
    }


def _source_bytes(source: OntRawSignalRepresentation) -> int:
    manifest = source.artifact_manifest if isinstance(source.artifact_manifest, dict) else {}
    return sum(
        int(item.get("bytes") or 0)
        for item in manifest.get("artifacts", [])
        if isinstance(item, dict) and item.get("kind") in {"pod5", "slow5"}
    )


def _derivation_resource_snapshot(
    run: OntInstrumentRun,
    source: OntRawSignalRepresentation,
) -> dict[str, Any]:
    snapshot = _resource_snapshot(_source_bytes(source))
    marker = run.last_minknow_payload if isinstance(run.last_minknow_payload, dict) else {}
    if marker.get("schema") == "bms.ont.external-raw-signal-registration.v1":
        snapshot["active_acquisition_pressure"] = "clear"
        snapshot["acquisition_pressure_source"] = "sealed_external_registration"
    elif source.source_kind == "minknow_live":
        snapshot["conversion_mode"] = "live_minknow_pod5_chunk"
        snapshot["active_acquisition_pressure"] = "active"
        snapshot["acquisition_pressure_source"] = "live_minknow_acquisition"
        snapshot["retention_policy"] = raw_signal_retention_policy()
    return snapshot


def _resource_snapshot(source_bytes: int) -> dict[str, Any]:
    root = Path(os.getenv(BLOW5_STAGING_ROOT_ENV) or blow5_default_staging_root()).expanduser()
    probe = root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    configured_floor = int(os.getenv(BLOW5_MIN_FREE_BYTES_ENV, str(BLOW5_DEFAULT_MIN_FREE_BYTES)))
    required_free = max(configured_floor, int(source_bytes * 2.5) + 10 * 1024 * 1024 * 1024)
    container_runtime = configured_container_runtime()
    try:
        image, image_digest = local_image_identity(BLOW5_CONTAINER_ENV, container_runtime)
    except RuntimeError:
        image, image_digest = "", ""
    return {
        "schema": "bms.ont.raw-signal-resource-snapshot.v1",
        "staging_root": str(root),
        "source_bytes": source_bytes,
        "disk_free_bytes": usage.free,
        "disk_total_bytes": usage.total,
        "required_free_bytes": required_free,
        "load_average_1m": os.getloadavg()[0],
        "active_acquisition_pressure": os.getenv(BLOW5_ACQUISITION_PRESSURE_ENV, "unknown").strip().lower(),
        "container_image": image,
        "container_digest": image_digest,
        "container_runtime": container_runtime,
        "worker_uid": os.getuid(),
        "worker_gid": os.getgid(),
    }


def _container_image_ref(snapshot: dict[str, Any]) -> str:
    image = str(snapshot["container_image"])
    digest = str(snapshot["container_digest"])
    if image.startswith("sha256:"):
        if image != f"sha256:{digest}":
            raise ValueError("local raw-signal image ID does not match its pinned digest")
        return image
    return f"{image}@sha256:{digest}"


def _qualification_gate(snapshot: dict[str, Any]) -> str | None:
    if not snapshot["container_image"] or not _is_sha256(snapshot["container_digest"]):
        return "converter_runtime_identity_not_pinned"
    if snapshot["container_runtime"] not in {"docker", "podman"} or shutil.which(snapshot["container_runtime"]) is None:
        return "converter_container_runtime_unavailable"
    if snapshot["disk_free_bytes"] < snapshot["required_free_bytes"]:
        return "conversion_capacity_gate_failed"
    live_chunk = snapshot.get("conversion_mode") == "live_minknow_pod5_chunk"
    if snapshot["active_acquisition_pressure"] != "clear" and not (
        live_chunk and snapshot["active_acquisition_pressure"] == "active" and live_conversion_enabled()
    ):
        return "acquisition_pressure_not_proven_clear"
    return None


def _runtime_gate(snapshot: dict[str, Any]) -> str | None:
    if not snapshot["container_image"] or not _is_sha256(snapshot["container_digest"]):
        return "validator_runtime_identity_not_pinned"
    if snapshot["container_runtime"] not in {"docker", "podman"} or shutil.which(snapshot["container_runtime"]) is None:
        return "validator_container_runtime_unavailable"
    if snapshot["disk_free_bytes"] < snapshot["required_free_bytes"]:
        return "validation_capacity_gate_failed"
    return None


def _external_source_identity(run: OntInstrumentRun | None) -> dict[str, Any] | None:
    if run is None:
        return None
    values = {
        "device": run.external_source_device,
        "inode": run.external_source_inode,
        "bytes": run.external_source_bytes,
        "mtime_ns": run.external_source_mtime_ns,
        "ctime_ns": run.external_source_ctime_ns,
        "governed_root_device": run.external_source_root_device,
        "governed_root_inode": run.external_source_root_inode,
        "governed_relative_path": run.external_source_relative_path,
    }
    if any(value is None for value in values.values()):
        return None
    return {
        **{key: int(values[key]) for key in (
            "device", "inode", "bytes", "mtime_ns", "ctime_ns",
            "governed_root_device", "governed_root_inode",
        )},
        "governed_relative_path": str(values["governed_relative_path"]),
    }


def _source_paths(
    source: OntRawSignalRepresentation,
    source_identity: dict[str, Any] | None = None,
) -> list[Path]:
    manifest = source.artifact_manifest if isinstance(source.artifact_manifest, dict) else {}
    artifacts = [
        item
        for item in manifest.get("artifacts", [])
        if isinstance(item, dict) and item.get("kind") == "pod5" and item.get("path")
    ]
    identity_fields = ("device", "inode", "mtime_ns", "ctime_ns")
    if any(
        not _is_sha256(item.get("sha256"))
        or int(item.get("bytes") or 0) < 1
        or (
            source_identity is None
            and any(not isinstance(item.get(field), int) for field in identity_fields)
        )
        for item in artifacts
    ):
        raise ValueError(
            "POD5 source manifest lacks immutable size, digest, and filesystem identity authority"
        )
    paths = [Path(str(item["path"])) for item in artifacts]
    if not paths:
        raise ValueError("POD5 source has no governed artifact paths")
    return paths


def _conversion_commands(
    job: OntRawSignalDerivationJob,
    source: OntRawSignalRepresentation,
    snapshot: dict[str, Any],
    run: OntInstrumentRun | None = None,
) -> dict[str, Any]:
    stage = Path(snapshot["staging_root"]) / job.id / f"attempt-{job.attempt}"
    partitions = stage / "partitions"
    outputs = stage / "outputs"
    source_identity = _external_source_identity(run)
    inputs = _source_paths(source, source_identity)
    source_manifest = source.artifact_manifest if isinstance(source.artifact_manifest, dict) else {}
    artifact_by_path = {
        str(Path(str(item["path"]))): {
            **item,
            **(source_identity or {}),
        }
        for item in source_manifest.get("artifacts", [])
        if isinstance(item, dict) and item.get("kind") == "pod5" and item.get("path")
    }
    image_ref = _container_image_ref(snapshot)
    source_authorities: list[dict[str, Any]] = []
    input_args: list[str] = []
    for position, path in enumerate(inputs):
        artifact = artifact_by_path[str(path)]
        relative = Path(str(artifact.get("governed_relative_path") or ""))
        if not relative.parts or relative.is_absolute() or ".." in relative.parts:
            raise ValueError("POD5 source lacks valid governed-root relative-path authority")
        root_path = path
        for _part in relative.parts:
            root_path = root_path.parent
        if root_path / relative != path:
            raise ValueError("POD5 source path conflicts with governed-root authority")
        for field in ("governed_root_device", "governed_root_inode"):
            if not isinstance(artifact.get(field), int):
                raise ValueError("POD5 source lacks governed-root inode authority")
        input_args.append(f"/proc/self/fd/unbound-source-{position}")
        source_authorities.append({
            "path": str(path),
            "root_path": str(root_path),
            "relative_path": relative.as_posix(),
            "root_device": artifact["governed_root_device"],
            "root_inode": artifact["governed_root_inode"],
            "device": artifact["device"],
            "inode": artifact["inode"],
            "bytes": artifact["bytes"],
            "mtime_ns": artifact["mtime_ns"],
            "ctime_ns": artifact["ctime_ns"],
        })
    validator_input_args: list[str] = []
    for position, (path, mounted_path) in enumerate(zip(inputs, input_args, strict=True)):
        artifact = artifact_by_path[str(path)]
        validator_input_args.extend((
            "--pod5", mounted_path,
            "--governed-root", f"/proc/self/fd/unbound-root-{position}",
            "--expected-root-device", str(artifact["governed_root_device"]),
            "--expected-root-inode", str(artifact["governed_root_inode"]),
            "--expected-sha256", str(artifact["sha256"]),
            "--expected-size", str(artifact["bytes"]),
            "--expected-device", str(artifact["device"]),
            "--expected-inode", str(artifact["inode"]),
            "--expected-mtime-ns", str(artifact["mtime_ns"]),
            "--expected-ctime-ns", str(artifact["ctime_ns"]),
        ))
    validator_input_args.extend(("--fd-socket", "/stage/source-fd.sock"))
    base = [
        snapshot["container_runtime"], "run", *container_user_namespace_args(snapshot["container_runtime"]),
        "--rm", "--pull=never", "--network=none", "--read-only",
        f"--user={snapshot['worker_uid']}:{snapshot['worker_gid']}",
        "--cpus=4", "--memory=16g", "--pids-limit=256", "--ulimit", "nofile=512:512",
        "--workdir", "/stage",
        "--mount", f"type=bind,src={stage},dst=/stage",
    ]
    common = base + [image_ref]
    return {
        "stage": str(stage), "partitions": str(partitions), "outputs": str(outputs),
        "routing": str(stage / "routing.json"),
        "source_receipt": str(stage / "source-preflight-receipt.json"),
        "fd_socket": str(stage / "source-fd.sock"),
        "partition_map": str(stage / "partition-map.csv"),
        "common": common,
        "source_authorities": source_authorities,
        "validator_input_args": validator_input_args,
        "source_preflight": common + [
            "python3", "/opt/bms/ont_raw_signal_validate.py", "source-preflight", *validator_input_args,
            "--expected-acquisition-id", source.acquisition_id or "external-native",
            "--partition-map", "/stage/partition-map.csv",
            "--receipt", "/stage/source-preflight-receipt.json",
        ],
        "partition": common + [
            "python3", "/opt/bms/ont_raw_signal_validate.py", "partition-pod5",
            *validator_input_args, "--table", "/stage/partition-map.csv",
            "--read-id-column", "read_id", "--columns", "group",
            "--output", "/stage/partitions", "--template", "{group}.pod5",
            "--threads", "4", "--missing-ok",
            "--receipt", "/stage/partition-receipt.json",
        ],
    }


def pin_conversion_source_descriptors(commands: dict[str, Any]) -> list[int]:
    """Open exact governed root/source descriptors for the full conversion."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("raw-signal source leases require the main service thread")
    register_lease_break_listener(_record_source_lease_break)
    _SOURCE_LEASE_BREAK.clear()
    pinned: list[int] = []
    try:
        for authority in commands.get("source_authorities", []):
            root_fd = _open_absolute_directory_nofollow(Path(str(authority["root_path"])))
            pinned.append(root_fd)
            root_info = os.fstat(root_fd)
            if (root_info.st_dev, root_info.st_ino) != (
                int(authority["root_device"]),
                int(authority["root_inode"]),
            ):
                raise ValueError("governed raw-signal root identity changed before conversion")
            current_fd = os.dup(root_fd)
            try:
                parts = Path(str(authority["relative_path"])).parts
                for part in parts[:-1]:
                    next_fd = os.open(
                        part,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                        dir_fd=current_fd,
                    )
                    os.close(current_fd)
                    current_fd = next_fd
                file_fd = os.open(
                    parts[-1],
                    os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW,
                    dir_fd=current_fd,
                )
            finally:
                os.close(current_fd)
            pinned.append(file_fd)
            info = os.fstat(file_fd)
            observed = (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )
            expected = tuple(
                int(authority[field])
                for field in ("device", "inode", "bytes", "mtime_ns", "ctime_ns")
            )
            if not stat.S_ISREG(info.st_mode) or observed != expected:
                raise ValueError("raw-signal source filesystem identity changed before conversion")
            try:
                fcntl.fcntl(file_fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
            except OSError as exc:
                if exc.errno in {errno.EAGAIN, errno.EWOULDBLOCK}:
                    raise SourceLeaseUnavailable(
                        "raw-signal source read lease is temporarily unavailable"
                    ) from exc
                raise RuntimeError("raw-signal source read lease is unavailable") from exc
        return pinned
    except BaseException:
        for descriptor in pinned:
            try:
                os.close(descriptor)
            except OSError:
                pass
        raise


def conversion_partition_groups(commands: dict[str, Any]) -> list[str]:
    receipt = json.loads(Path(commands["source_receipt"]).read_text(encoding="utf-8"))
    raw_groups = receipt.get("groups")
    if receipt.get("status") != "passed" or not isinstance(raw_groups, list) or not raw_groups:
        raise ValueError("source preflight did not produce a partition authority")
    groups: list[str] = []
    for item in raw_groups:
        fingerprint = item.get("fingerprint") if isinstance(item, dict) else None
        if not isinstance(fingerprint, str) or not _is_sha256(fingerprint) or int(item.get("read_count") or 0) < 1:
            raise ValueError("source preflight produced an invalid run-info partition")
        groups.append(fingerprint)
    if len(groups) != len(set(groups)):
        raise ValueError("source preflight produced duplicate run-info partitions")
    return sorted(groups)


def conversion_unit_commands(commands: dict[str, Any], fingerprint: str) -> dict[str, list[str]]:
    if not _is_sha256(fingerprint):
        raise ValueError("conversion unit requires a run-info fingerprint")
    common = list(commands["common"])
    partition = f"/stage/partitions/{fingerprint}.pod5"
    output = f"/stage/outputs/{fingerprint}.blow5"
    return {
        "convert": common + [
            "blue-crab", "p2s", "-c", "zstd", "-s", "svb-zd", "--iop", "1",
            "--threads", "4", "--batchsize", "1000", partition, "-o", output,
        ],
        "quickcheck": common + ["slow5tools", "quickcheck", output],
        "index_create": common + ["slow5tools", "index", output],
    }


def conversion_semantic_command(commands: dict[str, Any], groups: list[str]) -> list[str]:
    outputs = [
        argument
        for fingerprint in groups
        for argument in (
            "--blow5", f"/stage/outputs/{fingerprint}.blow5",
            "--index", f"/stage/outputs/{fingerprint}.blow5.idx",
        )
    ]
    return list(commands["common"]) + [
        "python3", "/opt/bms/ont_raw_signal_validate.py", "semantic-dataset",
        *list(commands["validator_input_args"]), *outputs,
        "--routing", "/stage/routing.json", "--metrics", "/stage/read-metrics.jsonl",
        "--receipt", "/stage/semantic-receipt.json",
    ]


def _slow5_source_artifact(source: OntRawSignalRepresentation) -> dict[str, Any]:
    manifest = source.artifact_manifest if isinstance(source.artifact_manifest, dict) else {}
    artifacts = manifest.get("artifacts")
    records = [
        item for item in (artifacts if isinstance(artifacts, list) else [])
        if isinstance(item, dict) and item.get("kind") == "slow5" and item.get("path")
    ]
    if len(records) != 1 or not _is_sha256(records[0].get("sha256")) or int(records[0].get("bytes") or 0) < 1:
        raise ValueError("SLOW5 conversion requires one registered SLOW5 artifact with digest authority")
    return records[0]


def _slow5_conversion_commands(
    job: OntRawSignalDerivationJob,
    source: OntRawSignalRepresentation,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Build lossless slow5tools SLOW5 -> indexed BLOW5 commands for one registered file.

    The output is named by the source digest so the publication keeps the
    single-partition layout used by POD5-derived BLOW5.
    """
    artifact = _slow5_source_artifact(source)
    fingerprint = str(artifact["sha256"])
    stage = Path(snapshot["staging_root"]) / job.id / f"attempt-{job.attempt}"
    image_ref = _container_image_ref(snapshot)
    common = [
        snapshot["container_runtime"], "run", *container_user_namespace_args(snapshot["container_runtime"]),
        "--rm", "--pull=never", "--network=none", "--read-only",
        f"--user={snapshot['worker_uid']}:{snapshot['worker_gid']}",
        "--cpus=4", "--memory=16g", "--pids-limit=256", "--ulimit", "nofile=512:512",
        "--workdir", "/stage",
        "--mount", f"type=bind,src={stage},dst=/stage",
        image_ref,
    ]
    source_in_stage = "/stage/source/source.slow5"
    output = f"/stage/outputs/{fingerprint}.blow5"
    return {
        "stage": str(stage), "outputs": str(stage / "outputs"),
        "routing": str(stage / "routing.json"),
        "fingerprint": fingerprint,
        "source_artifact": dict(artifact),
        "common": common,
        "convert": common + [
            "slow5tools", "view", "--to", "blow5", "-c", "zstd", "-s", "svb-zd",
            "-t", "4", source_in_stage, "-o", output,
        ],
        "quickcheck": common + ["slow5tools", "quickcheck", output],
        "index_create": common + ["slow5tools", "index", output],
        "canonical_source": common + [
            "slow5tools", "view", "--to", "slow5", source_in_stage, "-o", "/stage/check/source.slow5",
        ],
        "canonical_output": common + [
            "slow5tools", "view", "--to", "slow5", output, "-o", "/stage/check/output.slow5",
        ],
    }


def stage_slow5_source(commands: Mapping[str, Any]) -> dict[str, Any]:
    """Copy the registered SLOW5 into the private stage, verifying its sealed digest."""
    artifact = commands["source_artifact"]
    _path, root_fd, file_fd = _open_descriptor_confined_artifact_fds(
        artifact, authority="registered SLOW5 artifact"
    )
    destination = Path(commands["stage"]) / "source" / "source.slow5"
    destination_fd = -1
    try:
        destination_fd = os.open(
            destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o644
        )
        digest = hashlib.sha256()
        size = 0
        os.lseek(file_fd, 0, os.SEEK_SET)
        while chunk := os.read(file_fd, 1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
            view = memoryview(chunk)
            while view:
                view = view[os.write(destination_fd, view):]
        os.fsync(destination_fd)
        if digest.hexdigest() != artifact.get("sha256") or size != artifact.get("bytes"):
            raise ValueError("registered SLOW5 bytes diverged from its registration manifest")
        return {"sha256": digest.hexdigest(), "bytes": size}
    finally:
        for descriptor in (destination_fd, file_fd, root_fd):
            if descriptor >= 0:
                os.close(descriptor)


def slow5_canonical_roundtrip(commands: Mapping[str, Any]) -> dict[str, Any]:
    """Compare slow5tools' canonical SLOW5 rendering of the source and the produced BLOW5."""
    check = Path(commands["stage"]) / "check"
    digests = {}
    for name in ("source", "output"):
        digests[name] = hashlib.sha256((check / f"{name}.slow5").read_bytes()).hexdigest()
    if digests["source"] != digests["output"]:
        raise ValueError("BLOW5 does not round-trip to the source SLOW5 records")
    return {"source_canonical_sha256": digests["source"], "output_canonical_sha256": digests["output"]}


def slow5_output_validation_command(commands: Mapping[str, Any]) -> list[str]:
    """Seal output modes and bind their identities into the pinned BLOW5 validator."""
    outputs = Path(commands["outputs"])
    fingerprint = str(commands["fingerprint"])
    root_info = os.stat(outputs)
    arguments: list[str] = []
    for prefix, name in (("blow5", f"{fingerprint}.blow5"), ("index", f"{fingerprint}.blow5.idx")):
        descriptor = os.open(outputs / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fchmod(descriptor, 0o444)
            info = os.fstat(descriptor)
            digest = hashlib.sha256()
            while chunk := os.read(descriptor, 1024 * 1024):
                digest.update(chunk)
        finally:
            os.close(descriptor)
        arguments += [
            f"--expected-{prefix}-sha256", digest.hexdigest(),
            f"--expected-{prefix}-size", str(info.st_size),
            f"--expected-{prefix}-device", str(info.st_dev),
            f"--expected-{prefix}-inode", str(info.st_ino),
            f"--expected-{prefix}-mtime-ns", str(info.st_mtime_ns),
            f"--expected-{prefix}-ctime-ns", str(info.st_ctime_ns),
            f"--expected-{prefix}-root-device", str(root_info.st_dev),
            f"--expected-{prefix}-root-inode", str(root_info.st_ino),
        ]
    return list(commands["common"]) + [
        "python3", "/opt/bms/ont_raw_signal_validate.py", "external-blow5",
        "--blow5", f"/stage/outputs/{fingerprint}.blow5",
        "--index", f"/stage/outputs/{fingerprint}.blow5.idx",
        *arguments,
        "--metrics", "/stage/read-metrics.jsonl",
        "--receipt", "/stage/validation-receipt.json",
    ]


def finalize_slow5_conversion(commands: Mapping[str, Any], roundtrip: Mapping[str, Any]) -> dict[str, Any]:
    """Write the routing and semantic receipts publish_derivation consumes, then drop scratch copies."""
    stage = Path(commands["stage"])
    fingerprint = str(commands["fingerprint"])
    validation = json.loads((stage / "validation-receipt.json").read_text(encoding="utf-8"))
    if validation.get("status") != "passed" or validation.get("duplicate_read_ids") not in (0, False):
        raise ValueError("produced BLOW5 did not pass validation")
    read_ids: list[str] = []
    samples = 0
    with (stage / "read-metrics.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            read_ids.append(str(row["read_id"]))
            samples += int(row["sample_count"])
    read_count = int(validation["read_count"])
    if len(read_ids) != read_count or len(set(read_ids)) != read_count or read_count < 1:
        raise ValueError("produced BLOW5 read inventory is inconsistent")
    routing = {
        "schema": "bms.ont.raw-signal-routing.v1",
        "partition_contract": "single_slow5_source_sha256",
        "groups": {fingerprint: {
            "blow5": f"{fingerprint}.blow5", "index": f"{fingerprint}.blow5.idx", "read_count": read_count,
        }},
        "read_to_group": {read_id: fingerprint for read_id in read_ids},
    }
    routing_bytes = json.dumps(routing, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
    (stage / "routing.json").write_bytes(routing_bytes)
    semantic = {
        "schema": "bms.ont.slow5-to-blow5-validation.v1",
        "status": "passed",
        "read_count": read_count,
        "duplicate_read_ids": 0,
        "partition_count": 1,
        "partition_counts": {fingerprint: read_count},
        "output_identities": {fingerprint: {
            "blow5": validation["blow5_identity"], "index": validation["blow5_index_identity"],
        }},
        "retained_indexed_pair": True,
        "total_signal_samples_compared": samples,
        "signal_samples": "lossless_slow5tools_roundtrip",
        "mapping_contract": "slow5tools_canonical_slow5_byte_identical",
        "source_only_authority": "immutable_parent_slow5_manifest",
        "source_sha256": fingerprint,
        "roundtrip": dict(roundtrip),
        "index_opened": True,
        "indexed_lookup_count": int(validation.get("indexed_lookup_count") or 0),
        "routing_sha256": hashlib.sha256(routing_bytes).hexdigest(),
        "read_metrics": validation.get("read_metrics"),
    }
    (stage / "semantic-receipt.json").write_text(
        json.dumps(semantic, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    for scratch in ("source", "check"):
        shutil.rmtree(stage / scratch, ignore_errors=True)
    return semantic


def _external_blow5_artifact_records(source: OntRawSignalRepresentation) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = source.artifact_manifest if isinstance(source.artifact_manifest, dict) else {}
    artifacts = manifest.get("artifacts")
    records = [item for item in artifacts if isinstance(item, dict)] if isinstance(artifacts, list) else []
    blow5_records = [item for item in records if item.get("kind") == "blow5" and item.get("path")]
    index_records = [item for item in records if item.get("kind") == "blow5_index" and item.get("path")]
    if len(blow5_records) != 1 or len(index_records) != 1:
        raise ValueError("external BLOW5 validation requires one registered BLOW5 and one index artifact")
    blow5, index = blow5_records[0], index_records[0]
    if index.get("path") != f"{blow5.get('path')}.idx":
        raise ValueError("external BLOW5 index must remain adjacent to the registered artifact")
    return blow5, index


# A file version (device, inode, size, mtime, ctime) whose bytes were hashed once in
# this process is not hashed again: the same version has the same bytes. A changed
# file is a different version and is read in full.
_VERIFIED_FILE_VERSIONS: dict[tuple[int, int, int, int, int], str] = {}
_VERIFIED_FILE_VERSION_LIMIT = 512


def _descriptor_sha256(descriptor: int) -> str:
    """SHA-256 of an open regular file, read through once per file version."""
    before = os.fstat(descriptor)
    key = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    known = _VERIFIED_FILE_VERSIONS.get(key)
    if known is not None:
        return known
    digest = hashlib.sha256()
    os.lseek(descriptor, 0, os.SEEK_SET)
    while chunk := os.read(descriptor, 1024 * 1024):
        digest.update(chunk)
    after = os.fstat(descriptor)
    value = digest.hexdigest()
    if key == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        if len(_VERIFIED_FILE_VERSIONS) >= _VERIFIED_FILE_VERSION_LIMIT:
            _VERIFIED_FILE_VERSIONS.pop(next(iter(_VERIFIED_FILE_VERSIONS)))
        _VERIFIED_FILE_VERSIONS[key] = value
    return value


def _representation_files_view(representation: Any) -> Any:
    """The fields the file checks read, so those checks can run off the event loop."""
    from types import SimpleNamespace
    return SimpleNamespace(
        format=representation.format, state=representation.state,
        validation_receipts=representation.validation_receipts,
        artifact_manifest=representation.artifact_manifest, manifest_sha256=representation.manifest_sha256,
    )


def _assert_external_blow5_artifact_identity(artifact: Mapping[str, Any], *, authority: str) -> dict[str, Any]:
    path, descriptor = _open_descriptor_confined_artifact(artifact, authority=authority)
    try:
        info = os.fstat(descriptor)
        observed_sha256 = _descriptor_sha256(descriptor)
        if observed_sha256 != artifact.get("sha256") or info.st_size != artifact.get("bytes"):
            raise ValueError(f"{authority} bytes diverged from registration manifest")
        return {
            "device": info.st_dev,
            "inode": info.st_ino,
            "bytes": info.st_size,
            "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns,
            "root_device": artifact.get("governed_root_device"),
            "root_inode": artifact.get("governed_root_inode"),
            "sha256": observed_sha256,
        }
    finally:
        os.close(descriptor)


def _verified_external_descriptor_identity(
    file_descriptor: int,
    root_descriptor: int,
    *,
    expected: Mapping[str, Any],
    authority: str,
) -> dict[str, Any]:
    root_info = os.fstat(root_descriptor)
    before = os.fstat(file_descriptor)
    if (
        not stat.S_ISREG(before.st_mode)
        or (root_info.st_dev, root_info.st_ino)
        != (expected["root_device"], expected["root_inode"])
        or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        != (
            expected["device"],
            expected["inode"],
            expected["bytes"],
            expected["mtime_ns"],
            expected["ctime_ns"],
        )
    ):
        raise ValueError(f"{authority} descriptor identity diverged")
    observed_sha256 = _descriptor_sha256(file_descriptor)
    after = os.fstat(file_descriptor)
    identity = {
        "sha256": observed_sha256,
        "bytes": after.st_size,
        "device": after.st_dev,
        "inode": after.st_ino,
        "mtime_ns": after.st_mtime_ns,
        "ctime_ns": after.st_ctime_ns,
        "root_device": root_info.st_dev,
        "root_inode": root_info.st_ino,
    }
    if identity != dict(expected) or (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    ) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    ):
        raise ValueError(f"{authority} bytes diverged from registration manifest")
    return identity


def pin_external_blow5_descriptors(commands: Mapping[str, Any]) -> list[int]:
    """Hold descriptor authority for external BLOW5/index container consumption."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("external BLOW5 source leases require the main service thread")
    register_lease_break_listener(_record_source_lease_break)
    _SOURCE_LEASE_BREAK.clear()
    authorities = commands.get("source_authorities")
    if not isinstance(authorities, list) or len(authorities) != 2 or commands.get("source_fd_count") != 4:
        raise ValueError("external BLOW5 descriptor authority is incomplete")
    pinned: list[int] = []
    try:
        for authority in authorities:
            if not isinstance(authority, dict):
                raise ValueError("external BLOW5 descriptor authority is malformed")
            artifact = authority.get("artifact")
            expected = authority.get("identity")
            if not isinstance(artifact, dict) or not isinstance(expected, dict):
                raise ValueError("external BLOW5 descriptor authority is incomplete")
            _path, root_fd, file_fd = _open_descriptor_confined_artifact_fds(
                artifact, authority=f"external {authority.get('kind', 'source')}"
            )
            try:
                _verified_external_descriptor_identity(
                    file_fd, root_fd, expected=expected,
                    authority=f"external {authority.get('kind', 'source')}",
                )
                try:
                    fcntl.fcntl(file_fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
                except OSError as exc:
                    if exc.errno in {errno.EAGAIN, errno.EWOULDBLOCK}:
                        raise SourceLeaseUnavailable(
                            "external BLOW5 source read lease is temporarily unavailable"
                        ) from exc
                    raise RuntimeError("external BLOW5 source read lease is unavailable") from exc
            except BaseException:
                os.close(file_fd)
                os.close(root_fd)
                raise
            pinned.extend((root_fd, file_fd))
        return pinned
    except BaseException:
        for descriptor in pinned:
            try:
                os.close(descriptor)
            except OSError:
                pass
        raise


def _external_blow5_validation_commands(job: OntRawSignalDerivationJob, source: OntRawSignalRepresentation, snapshot: dict[str, Any]) -> dict[str, Any]:
    blow5_artifact, index_artifact = _external_blow5_artifact_records(source)
    blow5 = Path(str(blow5_artifact["path"]))
    index = Path(str(index_artifact["path"]))
    blow5_identity = _assert_external_blow5_artifact_identity(blow5_artifact, authority="registered external BLOW5 artifact")
    index_identity = _assert_external_blow5_artifact_identity(index_artifact, authority="registered external BLOW5 index")
    stage = Path(snapshot["staging_root"]) / job.id / f"attempt-{job.attempt + 1}"
    image_ref = _container_image_ref(snapshot)
    common = [
        snapshot["container_runtime"], "run", *container_user_namespace_args(snapshot["container_runtime"]),
        "--rm", "--pull=never", "--network=none", "--read-only",
        f"--user={snapshot['worker_uid']}:{snapshot['worker_gid']}",
        "--cpus=1", "--memory=2g", "--pids-limit=64", "--ulimit", "nofile=128:128",
        "--workdir", "/stage",
        "--mount", f"type=bind,src={stage},dst=/stage",
        image_ref,
    ]
    expected_args = [
        "--expected-blow5-sha256", str(blow5_identity["sha256"]),
        "--expected-blow5-size", str(blow5_identity["bytes"]),
        "--expected-blow5-device", str(blow5_identity["device"]),
        "--expected-blow5-inode", str(blow5_identity["inode"]),
        "--expected-blow5-mtime-ns", str(blow5_identity["mtime_ns"]),
        "--expected-blow5-ctime-ns", str(blow5_identity["ctime_ns"]),
        "--expected-blow5-root-device", str(blow5_identity["root_device"]),
        "--expected-blow5-root-inode", str(blow5_identity["root_inode"]),
        "--expected-index-sha256", str(index_identity["sha256"]),
        "--expected-index-size", str(index_identity["bytes"]),
        "--expected-index-device", str(index_identity["device"]),
        "--expected-index-inode", str(index_identity["inode"]),
        "--expected-index-mtime-ns", str(index_identity["mtime_ns"]),
        "--expected-index-ctime-ns", str(index_identity["ctime_ns"]),
        "--expected-index-root-device", str(index_identity["root_device"]),
        "--expected-index-root-inode", str(index_identity["root_inode"]),
    ]
    validator_args = [
        "python3", "/opt/bms/ont_raw_signal_validate.py", "external-blow5",
        "--blow5", "/proc/self/fd/unbound-external-blow5",
        "--index", "/proc/self/fd/unbound-external-index",
        *expected_args,
        "--fd-socket", "/stage/source-fd.sock",
        *(["--retained-pair"] if source.artifact_manifest.get("retained_indexed_pair") is True else []),
    ]
    return {
        "stage": str(stage), "output": str(blow5), "index": str(index),
        "fd_socket": str(stage / "source-fd.sock"), "source_fd_count": 4,
        "source_authorities": [
            {"kind": "blow5", "artifact": dict(blow5_artifact), "identity": blow5_identity},
            {"kind": "index", "artifact": dict(index_artifact), "identity": index_identity},
        ],
        "quickcheck": common + validator_args + ["--receipt", "/stage/quickcheck-receipt.json"],
        "semantic_validate": common + validator_args + [
            "--metrics", "/stage/read-metrics.jsonl",
            "--receipt", "/stage/semantic-receipt.json",
        ],
    }


def _external_blow5_paths(source: OntRawSignalRepresentation) -> tuple[Path, Path]:
    blow5, index = _external_blow5_artifact_records(source)
    return Path(str(blow5["path"])).expanduser().resolve(), Path(str(index["path"])).expanduser().resolve()


async def complete_external_blow5_validation(
    session: AsyncSession,
    job: OntRawSignalDerivationJob,
    source: OntRawSignalRepresentation,
    commands: dict[str, Any],
) -> OntRawSignalRepresentation:
    receipt_path = Path(commands["stage"]) / "semantic-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if receipt.get("status") != "passed" or receipt.get("duplicate_read_ids") not in (0, False):
        raise ValueError("external BLOW5 validation receipt did not pass")
    blow5_artifact, index_artifact = _external_blow5_artifact_records(source)
    current_blow5 = _assert_external_blow5_artifact_identity(blow5_artifact, authority="registered external BLOW5 artifact")
    current_index = _assert_external_blow5_artifact_identity(index_artifact, authority="registered external BLOW5 index")
    if receipt.get("blow5_identity") != current_blow5 or receipt.get("blow5_index_identity") != current_index:
        raise ValueError("external BLOW5 validation receipt identity diverged from registration")
    job = await _fence_active_derivation_claim(session, job.id, str(job.claim_token or ""))
    receipts = dict(source.validation_receipts or {})
    receipts.update({"adjacent_index": True, "semantic": receipt})
    source.validation_receipts = receipts
    source.state = "ready"
    source.reason_code = "external_indexed_blow5_validated"
    source.profile_id = EXTERNAL_BLOW5_VALIDATION_PROFILE_ID
    source.published_at = _now()
    job.output_representation_id = source.id
    await publish_read_metrics_from_validation(
        session,
        representation=source,
        metrics_path=Path(commands["stage"]) / "read-metrics.jsonl",
        semantic_receipt=receipt,
        validation_runtime_identity=commands.get("runtime_identity") if isinstance(commands.get("runtime_identity"), dict) else {},
    )
    await session.flush()
    return source


async def request_blow5_derivation(
    session: AsyncSession,
    *,
    run_id: str,
    observed_generation: int,
    source_representation_id: str,
    consumer_id: str,
    preference: RepresentationPreference,
    automatic: bool = False,
) -> dict[str, Any]:
    if preference not in {"auto", "blow5"}:
        raise ValueError("BLOW5 derivation accepts auto or blow5 preference")
    if not consumer_id or len(consumer_id) > 128:
        raise ValueError("consumer_id must be 1-128 characters")
    run, event = await _exact_generation(session, run_id, observed_generation)
    source = await session.get(OntRawSignalRepresentation, source_representation_id)
    if source is None or source.run_id != run_id or source.observed_generation != observed_generation or source.format not in {"pod5", "slow5", "blow5"}:
        raise ValueError("source representation is not POD5, SLOW5, or external BLOW5 for the exact dataset generation")
    _require_derivable_generation(run, event, source)
    validation_only = source.format == "blow5"
    slow5_conversion = source.format == "slow5"
    if validation_only and source.source_kind != "external_native":
        raise ValueError("validation-only admission is limited to external BLOW5")
    if slow5_conversion and source.source_kind != "external_native":
        raise ValueError("SLOW5 conversion is limited to registered external SLOW5")
    profile_id = (
        EXTERNAL_BLOW5_VALIDATION_PROFILE_ID if validation_only
        else SLOW5_TO_BLOW5_PROFILE_ID if slow5_conversion
        else BLOW5_PROFILE_ID
    )
    operation = (
        "external_validation" if validation_only
        else "slow5_to_blow5_conversion" if slow5_conversion
        else "pod5_to_blow5_conversion"
    )
    if source.source_kind == "minknow_native" and not source.acquisition_id:
        raise ValueError("native POD5 acquisition identity is absent from the sealed MinKNOW observation")
    existing = (
        await session.execute(select(OntRawSignalDerivationJob).where(
            OntRawSignalDerivationJob.run_id == run_id,
            OntRawSignalDerivationJob.observed_generation == observed_generation,
            OntRawSignalDerivationJob.source_representation_id == source.id,
            OntRawSignalDerivationJob.profile_id == profile_id,
        ))
    ).scalar_one_or_none()
    if existing is None:
        snapshot = _derivation_resource_snapshot(run, source)
        gate = _runtime_gate(snapshot) if validation_only else _qualification_gate(snapshot)
        state = "deferred" if gate else "requested"
        existing = OntRawSignalDerivationJob(
            id=_id("ont-raw-job"), run_id=run_id, observed_generation=observed_generation,
            source_representation_id=source.id, requested_preference=preference,
            consumer_id=consumer_id, profile_id=profile_id,
            state=state, reason_code=gate or ("external_blow5_validation_requested" if validation_only else "qualified_conversion_requested"),
            resource_snapshot=snapshot, attempt=0, claim_token=None,
            lease_expires_at=None, stage_receipts={}, created_at=_now(), updated_at=_now(), completed_at=_now() if gate else None,
        )
        event = OntRawSignalDerivationEvent(
            id=_id("ont-raw-event"), job_id=existing.id, state=state,
            reason_code=existing.reason_code,
            receipt={
                "automatic_whole_run_conversion": automatic,
                "operation": operation,
                "profile_id": existing.profile_id,
                "resource_snapshot": snapshot,
            }, created_at=_now(),
        )
        session.add(existing)
        await session.flush()
        session.add(event)
        await session.flush()
    elif existing.state in {"deferred", "failed"}:
        snapshot = _derivation_resource_snapshot(run, source)
        gate = _runtime_gate(snapshot) if validation_only else _qualification_gate(snapshot)
        existing.resource_snapshot = snapshot
        existing.updated_at = _now()
        existing.reason_code = gate or ("external_blow5_validation_requested" if validation_only else "qualified_conversion_requested")
        if gate is None:
            existing.state = "requested"
            existing.completed_at = None
            existing.claim_token = None
            existing.lease_expires_at = None
        else:
            existing.state = "deferred"
        session.add(OntRawSignalDerivationEvent(
            id=_id("ont-raw-event"), job_id=existing.id, state=existing.state,
            reason_code=existing.reason_code, receipt={"explicit_reassessment": True, "resource_snapshot": snapshot}, created_at=_now(),
        ))
        await session.flush()
    return {
        "job_id": existing.id, "run_id": existing.run_id,
        "observed_generation": existing.observed_generation, "state": existing.state,
        "reason_code": existing.reason_code, "profile_id": existing.profile_id,
        "resource_snapshot": dict(existing.resource_snapshot or {}),
    }


async def cancel_derivation(session: AsyncSession, job_id: str) -> dict[str, Any]:
    job = await session.get(OntRawSignalDerivationJob, job_id)
    if job is None:
        raise KeyError(job_id)
    if job.state in {"ready", "failed", "cancelled"}:
        return {"job_id": job.id, "state": job.state, "reason_code": job.reason_code}
    now = _now()
    prior_state = job.state
    prior_claim_token = job.claim_token
    prior_lease_expires_at = job.lease_expires_at
    claim_predicate = (
        OntRawSignalDerivationJob.claim_token.is_(None)
        if prior_claim_token is None
        else OntRawSignalDerivationJob.claim_token == prior_claim_token
    )
    predicates = [
        OntRawSignalDerivationJob.id == job.id,
        OntRawSignalDerivationJob.state == prior_state,
        claim_predicate,
        OntRawSignalDerivationJob.cancel_requested_at.is_(None),
    ]
    values: dict[str, Any] = {"cancel_requested_at": now, "updated_at": now}
    if prior_state in {"requested", "deferred"}:
        predicates.append(OntRawSignalDerivationJob.lease_expires_at.is_(None))
        values.update(
            state="cancelled",
            reason_code="cancelled_before_execution",
            completed_at=now,
            claim_token=None,
            lease_expires_at=None,
        )
    else:
        predicates.extend(
            [
                OntRawSignalDerivationJob.lease_expires_at == prior_lease_expires_at,
                OntRawSignalDerivationJob.lease_expires_at > now,
            ]
        )
    result = await session.execute(
        update(OntRawSignalDerivationJob).where(*predicates).values(**values)
    )
    if result.rowcount != 1:
        await session.rollback()
        live = await session.get(OntRawSignalDerivationJob, job_id)
        if live is None:
            raise KeyError(job_id)
        return {"job_id": live.id, "state": live.state, "reason_code": live.reason_code}
    job.cancel_requested_at = now
    job.updated_at = now
    if prior_state in {"requested", "deferred"}:
        job.state = "cancelled"
        job.reason_code = "cancelled_before_execution"
        job.completed_at = now
        job.claim_token = None
        job.lease_expires_at = None
        session.add(OntRawSignalDerivationEvent(
            id=_id("ont-raw-event"), job_id=job.id, state="cancelled",
            reason_code="cancelled_before_execution", receipt={"child_started": False}, created_at=now,
        ))
    await session.commit()
    return {
        "job_id": job.id,
        "state": job.state,
        "reason_code": job.reason_code,
        "cancel_requested": True,
    }


def _open_descriptor_confined_artifact_fds(
    artifact: Mapping[str, Any], *, authority: str
) -> tuple[Path, int, int]:
    root_raw = artifact.get("governed_root_path")
    relative_raw = artifact.get("governed_relative_path")
    if not isinstance(root_raw, str) or not os.path.isabs(root_raw):
        raise ValueError(f"{authority} lacks governed descriptor authority")
    if not isinstance(relative_raw, str):
        raise ValueError(f"{authority} lacks governed relative authority")
    relative = Path(relative_raw)
    if (
        relative.is_absolute()
        or not relative.parts
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise ValueError(f"{authority} lacks governed relative authority")
    root = Path(os.path.abspath(root_raw))
    root_fd = current_fd = file_fd = -1
    try:
        root_fd = _open_absolute_directory_nofollow(root)
        root_info = os.fstat(root_fd)
        if (
            root_info.st_dev != artifact.get("governed_root_device")
            or root_info.st_ino != artifact.get("governed_root_inode")
        ):
            raise ValueError(f"{authority} governed root identity diverged")
        current_fd = os.dup(root_fd)
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        for component in relative.parts[:-1]:
            next_fd = os.open(component, directory_flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        file_fd = os.open(
            relative.parts[-1],
            os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=current_fd,
        )
        info = os.fstat(file_fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_dev != artifact.get("device")
            or info.st_ino != artifact.get("inode")
            or info.st_size != artifact.get("bytes")
            or info.st_mtime_ns != artifact.get("mtime_ns")
            or info.st_ctime_ns != artifact.get("ctime_ns")
        ):
            raise ValueError(f"{authority} descriptor identity diverged")
        expected_path = root.joinpath(*relative.parts)
        if artifact.get("path") != str(expected_path):
            raise ValueError(f"{authority} path diverged from governed descriptor")
        result_root_fd, result_file_fd = root_fd, file_fd
        root_fd = file_fd = -1
        return expected_path, result_root_fd, result_file_fd
    except OSError as exc:
        raise ValueError(
            f"{authority} left governed descriptor boundary or used symbolic links"
        ) from exc
    finally:
        for descriptor in (file_fd, current_fd, root_fd):
            if descriptor >= 0:
                os.close(descriptor)


def _open_descriptor_confined_artifact(
    artifact: Mapping[str, Any], *, authority: str
) -> tuple[Path, int]:
    path, root_fd, file_fd = _open_descriptor_confined_artifact_fds(artifact, authority=authority)
    try:
        return path, file_fd
    finally:
        os.close(root_fd)


def _revalidate_descriptor_artifact(artifact: Mapping[str, Any], *, authority: str) -> Path:
    path, descriptor = _open_descriptor_confined_artifact(artifact, authority=authority)
    try:
        if _descriptor_sha256(descriptor) != artifact.get("sha256"):
            raise ValueError(f"{authority} digest diverged")
        return path
    finally:
        os.close(descriptor)


def _validated_blow5_paths(
    representation: OntRawSignalRepresentation,
    read_id: str | None = None,
) -> tuple[Path, Path]:
    if representation.format != "blow5" or representation.state != "ready":
        raise ValueError("raw waveform requires a ready BLOW5 representation")
    receipts = representation.validation_receipts if isinstance(representation.validation_receipts, dict) else {}
    if not receipts.get("adjacent_index"):
        raise ValueError("raw waveform requires a validated adjacent BLOW5 index")
    manifest = representation.artifact_manifest if isinstance(representation.artifact_manifest, dict) else {}
    if not _is_sha256(representation.manifest_sha256) or _digest(manifest) != representation.manifest_sha256:
        raise ValueError("raw waveform representation manifest authority is invalid")
    raw_artifacts = manifest.get("artifacts")
    artifacts: list[Any] = raw_artifacts if isinstance(raw_artifacts, list) else []
    blow5_artifacts = [item for item in artifacts if isinstance(item, dict) and item.get("kind") == "blow5" and item.get("path")]
    index_artifacts = [item for item in artifacts if isinstance(item, dict) and item.get("kind") == "blow5_index" and item.get("path")]
    if len(blow5_artifacts) == 1 and len(index_artifacts) == 1:
        blow5 = _revalidate_descriptor_artifact(
            blow5_artifacts[0], authority="single-file BLOW5 artifact"
        )
        index = _revalidate_descriptor_artifact(
            index_artifacts[0], authority="single-file BLOW5 index artifact"
        )
    else:
        if read_id is None:
            raise ValueError("partitioned BLOW5 lookup requires a read ID")
        routing_artifact = next(
            (item for item in artifacts if isinstance(item, dict) and item.get("kind") == "read_routing" and item.get("path")),
            None,
        )
        if routing_artifact is None:
            raise ValueError("partitioned BLOW5 representation lacks a routing artifact")
        routing_path, routing_fd = _open_descriptor_confined_artifact(
            routing_artifact, authority="routing artifact"
        )
        try:
            if int(routing_artifact.get("bytes", 0)) > 16 * 1024 * 1024:
                raise ValueError("routing artifact exceeds bounded policy")
            routing_bytes = b""
            while chunk := os.read(routing_fd, 1024 * 1024):
                routing_bytes += chunk
            if hashlib.sha256(routing_bytes).hexdigest() != routing_artifact.get("sha256"):
                raise ValueError("routing artifact digest diverged")
            routing = json.loads(routing_bytes.decode("utf-8"))
        finally:
            os.close(routing_fd)
        fingerprint = (routing.get("read_to_group") or {}).get(read_id)
        group = (routing.get("groups") or {}).get(fingerprint) if isinstance(fingerprint, str) else None
        if (
            not isinstance(group, dict)
            or not _is_sha256(fingerprint)
            or group.get("blow5") != f"{fingerprint}.blow5"
            or group.get("index") != f"{fingerprint}.blow5.idx"
        ):
            raise KeyError(read_id)
        blow5_artifact = next(
            (
                item
                for item in blow5_artifacts
                if item.get("partition_fingerprint") == fingerprint
            ),
            None,
        )
        index_artifact = next(
            (
                item
                for item in index_artifacts
                if item.get("partition_fingerprint") == fingerprint
            ),
            None,
        )
        if blow5_artifact is None or index_artifact is None:
            raise ValueError("routing selection is not confined to published partition descriptors")
        blow5 = _revalidate_descriptor_artifact(
            blow5_artifact, authority="partition BLOW5 artifact"
        )
        index = _revalidate_descriptor_artifact(
            index_artifact, authority="partition index artifact"
        )
    if blow5 is None or index is None or index != Path(f"{blow5}.idx"):
        raise ValueError("raw waveform representation lacks an adjacent index")
    if not blow5.is_file() or not index.is_file():
        raise ValueError("raw waveform representation artifacts are unavailable")
    return blow5, index


def _artifact_for_resolved_path(
    representation: OntRawSignalRepresentation, path: Path, kind: str
) -> dict[str, Any]:
    manifest = representation.artifact_manifest if isinstance(representation.artifact_manifest, dict) else {}
    artifacts = manifest.get("artifacts")
    candidates = artifacts if isinstance(artifacts, list) else []
    for artifact in candidates:
        if not isinstance(artifact, dict) or artifact.get("kind") != kind:
            continue
        raw_path = artifact.get("path")
        if isinstance(raw_path, str) and Path(raw_path).expanduser().resolve() == path:
            return artifact
    raise ValueError(f"raw waveform {kind} descriptor authority is unavailable")


def _waveform_identity_args(artifact: Mapping[str, Any], prefix: str) -> list[str]:
    return [
        f"--expected-{prefix}-sha256", str(artifact["sha256"]),
        f"--expected-{prefix}-size", str(artifact["bytes"]),
        f"--expected-{prefix}-device", str(artifact["device"]),
        f"--expected-{prefix}-inode", str(artifact["inode"]),
        f"--expected-{prefix}-mtime-ns", str(artifact["mtime_ns"]),
        f"--expected-{prefix}-ctime-ns", str(artifact["ctime_ns"]),
    ]


async def request_waveform_lookup(
    session: AsyncSession,
    *,
    run_id: str,
    observed_generation: int,
    representation_id: str,
    read_id: str,
) -> dict[str, Any]:
    if not read_id or len(read_id) > 128 or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_." for character in read_id):
        raise ValueError("read_id must be a bounded ONT identifier")
    representation = await session.get(OntRawSignalRepresentation, representation_id)
    if representation is None or representation.run_id != run_id or representation.observed_generation != observed_generation:
        raise ValueError("representation does not belong to the exact run generation")
    # File checks read from disk, so they run off the event loop.
    await asyncio.to_thread(_validated_blow5_paths, _representation_files_view(representation), read_id)
    from sqlalchemy.exc import IntegrityError
    query = select(OntRawSignalLookup).where(
        OntRawSignalLookup.representation_id == representation_id,
        OntRawSignalLookup.read_id == read_id,
    )
    existing = (await session.execute(query)).scalar_one_or_none()
    if existing is None:
        existing = OntRawSignalLookup(
            id=_id("ont-waveform"), run_id=run_id, observed_generation=observed_generation,
            representation_id=representation_id, read_id=read_id,
            state="requested", reason_code="requested", receipt={}, created_at=_now(), updated_at=_now(),
        )
        session.add(existing)
        try:
            await session.commit()
        except IntegrityError:
            # A request made at the same moment created the row; both share it.
            await session.rollback()
            existing = (await session.execute(query)).scalar_one()
    elif existing.state == "failed":
        # Asking again after a failure runs the same row again. A row that is
        # waiting, running or ready is returned as it is, so there is one worker per read.
        await session.execute(
            update(OntRawSignalLookup)
            .where(OntRawSignalLookup.id == existing.id, OntRawSignalLookup.state == "failed")
            .values(state="requested", reason_code="retry_requested", claim_token=None, lease_expires_at=None,
                    completed_at=None, sample_count=None, samples=None, updated_at=_now())
        )
        await session.commit()
        await session.refresh(existing)
    return _public_lookup(existing)


# The lookup writes at most RAW_SIGNAL_MAX_WAVEFORM_SAMPLES values as JSON.
_WAVEFORM_LOOKUP_OUTPUT_BYTES = 16 * 1024 * 1024


def _waveform_lookup_required_bytes(
    representation: OntRawSignalRepresentation,
    blow5_identity: Mapping[str, Any],
    index_identity: Mapping[str, Any],
) -> int:
    """Free space one indexed read lookup uses: its result, plus a private copy of the pair when it is not read in place."""
    manifest = representation.artifact_manifest if isinstance(representation.artifact_manifest, dict) else {}
    if manifest.get("retained_indexed_pair") is True:
        return _WAVEFORM_LOOKUP_OUTPUT_BYTES
    return _WAVEFORM_LOOKUP_OUTPUT_BYTES + int(blow5_identity.get("bytes") or 0) + int(index_identity.get("bytes") or 0)


def _public_lookup(lookup: OntRawSignalLookup) -> dict[str, Any]:
    return {
        "lookup_id": lookup.id, "run_id": lookup.run_id,
        "observed_generation": lookup.observed_generation,
        "representation_id": lookup.representation_id, "read_id": lookup.read_id,
        "state": lookup.state, "reason_code": lookup.reason_code,
        "sample_count": lookup.sample_count,
        "samples": list(lookup.samples or []) if lookup.state == "ready" else None,
    }


async def get_waveform_lookup(session: AsyncSession, lookup_id: str) -> dict[str, Any]:
    lookup = await session.get(OntRawSignalLookup, lookup_id)
    if lookup is None:
        raise KeyError(lookup_id)
    return _public_lookup(lookup)


def _create_waveform_output_placeholder(
    output: Path, *, directory_fd: int | None = None
) -> dict[str, int | str]:
    authority_path = output.with_name(f"{output.name}.authority")
    if directory_fd is None:
        descriptor = os.open(
            output,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    else:
        descriptor = os.open(
            output.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )
    try:
        info = os.fstat(descriptor)
        if directory_fd is None:
            os.link(output, authority_path, follow_symlinks=False)
            parent_descriptor = _open_absolute_directory_nofollow(output.parent)
            try:
                parent_info = os.fstat(parent_descriptor)
            finally:
                os.close(parent_descriptor)
        else:
            os.link(
                output.name,
                authority_path.name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
            parent_info = os.fstat(directory_fd)
    except BaseException:
        try:
            if directory_fd is None:
                output.unlink()
            else:
                os.unlink(output.name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        raise
    finally:
        os.close(descriptor)
    return {
        "device": info.st_dev,
        "inode": info.st_ino,
        "uid": info.st_uid,
        "gid": info.st_gid,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
        "root_device": parent_info.st_dev,
        "root_inode": parent_info.st_ino,
        "authority_path": str(authority_path),
    }


def _validate_waveform_payload(payload: Mapping[str, Any], expected_read_id: str) -> None:
    if payload.get("schema") != "bms.ont.raw-waveform.v1":
        raise ValueError("waveform receipt schema is invalid")
    if payload.get("read_id") != expected_read_id:
        raise ValueError("waveform receipt read ID is not authoritative")
    sample_count = payload.get("sample_count")
    returned_sample_count = payload.get("returned_sample_count")
    stride = payload.get("stride")
    samples = payload.get("samples")
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value < 1
        for value in (sample_count, returned_sample_count, stride)
    ):
        raise ValueError("waveform receipt counts are invalid")
    assert isinstance(sample_count, int) and not isinstance(sample_count, bool)
    assert isinstance(returned_sample_count, int) and not isinstance(returned_sample_count, bool)
    assert isinstance(stride, int) and not isinstance(stride, bool)
    sample_count_value = int(sample_count)
    returned_sample_count_value = int(returned_sample_count)
    stride_value = int(stride)
    if not isinstance(samples, list) or returned_sample_count_value != len(samples):
        raise ValueError("waveform receipt sample count is inconsistent")
    if returned_sample_count_value > sample_count_value or returned_sample_count_value > RAW_SIGNAL_MAX_WAVEFORM_SAMPLES:
        raise ValueError("waveform receipt sample count is inconsistent")
    expected_returned = min(
        RAW_SIGNAL_MAX_WAVEFORM_SAMPLES,
        (sample_count_value + stride_value - 1) // stride_value,
    )
    if returned_sample_count_value != expected_returned:
        raise ValueError("waveform receipt sample count is inconsistent")
    source_identity = payload.get("source_identity")
    if not isinstance(source_identity, dict) or not all(
        isinstance(source_identity.get(key), dict) for key in ("blow5", "index")
    ):
        raise ValueError("waveform receipt source identity is invalid")


def _deterministic_publication_artifact_id(
    run_id: str, observed_generation: int, relative_path: str, sha256: str
) -> str:
    return "ont-artifact-" + hashlib.sha256(
        f"{run_id}\0{observed_generation}\0{relative_path}\0{sha256}".encode("utf-8")
    ).hexdigest()


def _read_waveform_output_descriptor(
    output: Path, expected: Mapping[str, Any]
) -> tuple[bytes, dict[str, int | str]]:
    authority_value = expected.get("authority_path")
    authority_path = Path(authority_value) if isinstance(authority_value, str) else None
    if (
        authority_path is None
        or authority_path.parent != output.parent
        or authority_path.name != f"{output.name}.authority"
    ):
        raise ValueError("waveform output descriptor authority is invalid")
    parent_descriptor = _open_absolute_directory_nofollow(output.parent)
    descriptor = authority_descriptor = -1
    try:
        parent_info = os.fstat(parent_descriptor)
        if (
            parent_info.st_dev != expected.get("root_device")
            or parent_info.st_ino != expected.get("root_inode")
        ):
            raise ValueError("waveform output parent directory identity diverged")
        descriptor = os.open(
            output.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_descriptor
        )
        authority_descriptor = os.open(
            authority_path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=parent_descriptor,
        )
        before = os.fstat(descriptor)
        authority_info = os.fstat(authority_descriptor)
        if (before.st_dev, before.st_ino) != (authority_info.st_dev, authority_info.st_ino):
            raise ValueError("waveform output descriptor identity diverged")
        if any(
            before_value != before_expected
            for before_value, before_expected in (
                (before.st_dev, expected.get("device")),
                (before.st_ino, expected.get("inode")),
                (before.st_uid, expected.get("uid")),
                (before.st_gid, expected.get("gid")),
            )
        ):
            raise ValueError("waveform output descriptor identity diverged")
        digest = hashlib.sha256()
        chunks: list[bytes] = []
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
            chunks.append(chunk)
        after = os.fstat(descriptor)
        if (
            (before.st_dev, before.st_ino, before.st_uid, before.st_gid)
            != (after.st_dev, after.st_ino, after.st_uid, after.st_gid)
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
        ):
            raise ValueError("waveform output changed while reading")
        return b"".join(chunks), {
            "sha256": digest.hexdigest(),
            "bytes": after.st_size,
            "device": after.st_dev,
            "inode": after.st_ino,
            "uid": after.st_uid,
            "gid": after.st_gid,
            "mtime_ns": after.st_mtime_ns,
            "ctime_ns": after.st_ctime_ns,
            "root_device": parent_info.st_dev,
            "root_inode": parent_info.st_ino,
        }
    finally:
        for descriptor_value in (descriptor, authority_descriptor, parent_descriptor):
            if descriptor_value >= 0:
                os.close(descriptor_value)


async def claim_next_waveform_lookup(
    session: AsyncSession, *, lease_seconds: int = 120
) -> tuple[OntRawSignalLookup, list[str], Path, dict[str, Any]] | None:
    now = _now()
    active = (await session.execute(select(OntRawSignalLookup).where(
        OntRawSignalLookup.state == "running",
        OntRawSignalLookup.lease_expires_at > now,
    ))).scalars().first()
    if active is not None:
        return None
    lookup = (await session.execute(select(OntRawSignalLookup).where(OntRawSignalLookup.state == "requested").order_by(OntRawSignalLookup.created_at.asc()).limit(1))).scalar_one_or_none()
    if lookup is None:
        return None
    representation = await session.get(OntRawSignalRepresentation, lookup.representation_id)
    if representation is None:
        lookup.state = "failed"
        lookup.reason_code = "representation_missing"
        lookup.completed_at = _now()
        await session.commit()
        return None
    blow5, index = await asyncio.to_thread(
        _validated_blow5_paths, _representation_files_view(representation), lookup.read_id)
    blow5_artifact = _artifact_for_resolved_path(representation, blow5, "blow5")
    index_artifact = _artifact_for_resolved_path(representation, index, "blow5_index")
    blow5_identity = _assert_external_blow5_artifact_identity(
        blow5_artifact, authority="waveform BLOW5 artifact"
    )
    index_identity = _assert_external_blow5_artifact_identity(
        index_artifact, authority="waveform BLOW5 index"
    )
    snapshot = _resource_snapshot(0)
    # One read through the index, not a conversion of the run.
    snapshot["required_free_bytes"] = _waveform_lookup_required_bytes(representation, blow5_identity, index_identity)
    try:
        runtime_identity = raw_signal_runtime_identity()
    except RuntimeError as exc:
        lookup.state = "failed"
        lookup.reason_code = f"raw_signal_runtime_not_admitted:{type(exc).__name__}"
        lookup.completed_at = _now()
        lookup.updated_at = _now()
        await session.commit()
        return None
    snapshot.update(
        {
            "container_image": runtime_identity["image"],
            "container_digest": runtime_identity["digest"],
            "runtime_policy_sha256": runtime_identity["policy_sha256"],
        }
    )
    gate = _runtime_gate(snapshot)
    if gate:
        lookup.state = "failed"
        lookup.reason_code = gate
        lookup.completed_at = _now()
        await session.commit()
        return None
    claim_token = secrets.token_hex(24)
    output_root = Path(snapshot["staging_root"]) / "waveforms" / lookup.id
    output_root_fd = _prepare_confined_directory(
        Path(snapshot["staging_root"]), ("waveforms", lookup.id)
    )
    try:
        output_name = f"waveform-{claim_token}.json"
        output = output_root / output_name
        output_identity = _create_waveform_output_placeholder(
            output, directory_fd=output_root_fd
        )
    finally:
        os.close(output_root_fd)
    image_ref = _container_image_ref(snapshot)
    fd_socket = output_root / "source-fd.sock"
    source_authority = {
        "source_fd_count": 4,
        "source_authorities": [
            {"kind": "blow5", "artifact": dict(blow5_artifact), "identity": blow5_identity},
            {"kind": "index", "artifact": dict(index_artifact), "identity": index_identity},
        ],
    }
    command = [
        snapshot["container_runtime"], "run", *container_user_namespace_args(snapshot["container_runtime"]),
        "--rm", "--pull=never", "--network=none", "--read-only",
        f"--user={snapshot['worker_uid']}:{snapshot['worker_gid']}",
        "--cpus=1", "--memory=1g", "--pids-limit=64", "--ulimit", "nofile=128:128",
        "--mount", f"type=bind,src={output_root},dst=/output",
        image_ref, "python", "/opt/bms/ont_raw_signal_lookup.py",
        "--blow5", "/proc/self/fd/unbound-waveform-blow5",
        "--index", "/proc/self/fd/unbound-waveform-index",
        "--fd-socket", "/output/source-fd.sock",
        *(["--retained-pair"] if representation.artifact_manifest.get("retained_indexed_pair") is True else []),
        "--read-id", lookup.read_id,
        "--max-samples", str(RAW_SIGNAL_MAX_WAVEFORM_SAMPLES), "--output", f"/output/{output_name}",
        *_waveform_identity_args(blow5_identity, "blow5"),
        "--expected-blow5-root-device", str(blow5_identity["root_device"]),
        "--expected-blow5-root-inode", str(blow5_identity["root_inode"]),
        *_waveform_identity_args(index_identity, "index"),
        "--expected-index-root-device", str(index_identity["root_device"]),
        "--expected-index-root-inode", str(index_identity["root_inode"]),
    ]
    source_fds = pin_external_blow5_descriptors(source_authority)
    lease_expires_at = now + timedelta(seconds=lease_seconds)
    try:
        result = await session.execute(
            update(OntRawSignalLookup)
            .where(
                OntRawSignalLookup.id == lookup.id,
                OntRawSignalLookup.state == "requested",
                OntRawSignalLookup.claim_token.is_(None),
                OntRawSignalLookup.lease_expires_at.is_(None),
            )
            .values(
                state="running",
                reason_code="leased",
                claim_token=claim_token,
                lease_expires_at=lease_expires_at,
                receipt={
                    "schema": "bms.ont.waveform-output-authority.v1",
                    "output_identity": output_identity,
                    "runtime_identity": {
                        "image_digest": runtime_identity["digest"],
                        "runtime_policy_sha256": runtime_identity["policy_sha256"],
                    },
                },
                updated_at=now,
            )
        )
    except BaseException:
        for descriptor in source_fds:
            os.close(descriptor)
        output.unlink(missing_ok=True)
        output.with_name(f"{output.name}.authority").unlink(missing_ok=True)
        raise
    if result.rowcount != 1:
        await session.rollback()
        for descriptor in source_fds:
            os.close(descriptor)
        output.unlink(missing_ok=True)
        authority_path = output.with_name(f"{output.name}.authority")
        authority_path.unlink(missing_ok=True)
        return None
    lookup.state = "running"
    lookup.reason_code = "leased"
    lookup.claim_token = claim_token
    lookup.lease_expires_at = lease_expires_at
    lookup.receipt = {
        "schema": "bms.ont.waveform-output-authority.v1",
        "output_identity": output_identity,
        "runtime_identity": {
            "image_digest": runtime_identity["digest"],
            "runtime_policy_sha256": runtime_identity["policy_sha256"],
        },
    }
    lookup.updated_at = now
    try:
        await session.commit()
    except BaseException:
        for descriptor in source_fds:
            os.close(descriptor)
        raise
    return lookup, command, output, {
        "fd_socket": str(fd_socket),
        "source_fds": source_fds,
    }


def _waveform_terminal_receipt(
    output_authority: Mapping[str, Any],
    command_receipt: Mapping[str, Any],
    payload: Mapping[str, Any],
    source_identity: Mapping[str, Any],
    output_identity: Mapping[str, Any],
) -> dict[str, Any]:
    runtime_identity = output_authority.get("runtime_identity")
    if (
        not isinstance(runtime_identity, dict)
        or not _is_sha256(runtime_identity.get("image_digest"))
        or not _is_sha256(runtime_identity.get("runtime_policy_sha256"))
    ):
        raise ValueError("waveform runtime authority receipt is missing")
    return {
        **dict(command_receipt),
        "runtime_identity": dict(runtime_identity),
        "waveform_schema": payload["schema"],
        "read_id": payload["read_id"],
        "sample_count": payload["sample_count"],
        "returned_sample_count": payload["returned_sample_count"],
        "stride": payload["stride"],
        "source_identity": dict(source_identity),
        "output_identity": dict(output_identity),
    }


async def finish_waveform_lookup(session: AsyncSession, lookup_id: str, claim_token: str, output: Path, receipt: dict[str, Any]) -> None:
    lookup = await session.get(OntRawSignalLookup, lookup_id)
    now = _now()
    if (
        lookup is None
        or lookup.claim_token != claim_token
        or lookup.state != "running"
        or lookup.lease_expires_at is None
        or lookup.lease_expires_at <= now
    ):
        raise ValueError("waveform lookup lease ownership lost or expired")
    output_authority = lookup.receipt if isinstance(lookup.receipt, dict) else {}
    expected_output_identity = output_authority.get("output_identity")
    if not isinstance(expected_output_identity, dict):
        raise ValueError("waveform output authority receipt is missing")
    output_bytes, output_identity = _read_waveform_output_descriptor(
        output, expected_output_identity
    )
    payload = json.loads(output_bytes.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("waveform receipt is invalid")
    _validate_waveform_payload(payload, lookup.read_id)
    samples = payload["samples"]
    source_identity = payload.get("source_identity")
    if not isinstance(source_identity, dict):
        raise ValueError("waveform output lacks source identity receipt")
    representation = await session.get(OntRawSignalRepresentation, lookup.representation_id)
    if representation is None:
        raise ValueError("waveform representation authority disappeared")
    blow5, index = await asyncio.to_thread(
        _validated_blow5_paths, _representation_files_view(representation), lookup.read_id)
    expected_source_identity = {
        "blow5": {
            key: _artifact_for_resolved_path(representation, blow5, "blow5")[key]
            for key in ("sha256", "bytes", "device", "inode", "mtime_ns", "ctime_ns")
        },
        "index": {
            key: _artifact_for_resolved_path(representation, index, "blow5_index")[key]
            for key in ("sha256", "bytes", "device", "inode", "mtime_ns", "ctime_ns")
        },
    }
    if source_identity != expected_source_identity:
        raise ValueError("waveform source identity receipt diverged")
    completed_at = _now()
    result = await session.execute(
        update(OntRawSignalLookup)
        .where(
            OntRawSignalLookup.id == lookup_id,
            OntRawSignalLookup.claim_token == claim_token,
            OntRawSignalLookup.state == "running",
            OntRawSignalLookup.lease_expires_at > completed_at,
        )
        .values(
            state="ready",
            reason_code="indexed_blow5_lookup_ready",
            sample_count=payload["sample_count"],
            samples=samples,
            receipt=_waveform_terminal_receipt(
                output_authority,
                receipt,
                payload,
                source_identity,
                output_identity,
            ),
            claim_token=None,
            lease_expires_at=None,
            completed_at=completed_at,
            updated_at=completed_at,
        )
    )
    if result.rowcount != 1:
        await session.rollback()
        raise ValueError("waveform lookup lease ownership lost or expired")
    await session.commit()


async def fail_waveform_lookup(session: AsyncSession, lookup_id: str, claim_token: str, reason_code: str) -> None:
    now = _now()
    result = await session.execute(
        update(OntRawSignalLookup)
        .where(
            OntRawSignalLookup.id == lookup_id,
            OntRawSignalLookup.claim_token == claim_token,
            OntRawSignalLookup.state == "running",
            OntRawSignalLookup.lease_expires_at > now,
        )
        .values(
            state="failed",
            reason_code=reason_code,
            claim_token=None,
            lease_expires_at=None,
            completed_at=now,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        await session.rollback()
        return
    await session.commit()


async def renew_waveform_lookup_lease(session: AsyncSession, lookup_id: str, claim_token: str, *, lease_seconds: int = 120) -> None:
    now = _now()
    renewed_until = now + timedelta(seconds=lease_seconds)
    result = await session.execute(
        update(OntRawSignalLookup)
        .where(
            OntRawSignalLookup.id == lookup_id,
            OntRawSignalLookup.claim_token == claim_token,
            OntRawSignalLookup.state == "running",
            OntRawSignalLookup.lease_expires_at > now,
        )
        .values(lease_expires_at=renewed_until, updated_at=now)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise ValueError("waveform lookup lease ownership lost or expired")
    await session.commit()


async def claim_next_derivation(session: AsyncSession, *, lease_seconds: int = 300) -> tuple[OntRawSignalDerivationJob, OntRawSignalRepresentation, dict[str, Any]] | None:
    """Claim one request. SQLite write serialization keeps the one-job policy."""
    now = _now()
    active = (await session.execute(select(OntRawSignalDerivationJob).where(
        OntRawSignalDerivationJob.state.in_(("admitted", "partitioning", "converting", "structural_check", "indexing", "index_validation", "semantic_validation", "publishing")),
        OntRawSignalDerivationJob.lease_expires_at > now,
    ))).scalars().first()
    if active is not None:
        return None
    job = (await session.execute(select(OntRawSignalDerivationJob).where(
        OntRawSignalDerivationJob.state == "requested"
    ).order_by(OntRawSignalDerivationJob.created_at, OntRawSignalDerivationJob.id).limit(1))).scalar_one_or_none()
    if job is None:
        job = (await session.execute(select(OntRawSignalDerivationJob).where(
            OntRawSignalDerivationJob.state == "deferred",
            OntRawSignalDerivationJob.updated_at < now - timedelta(seconds=60),
        ).order_by(OntRawSignalDerivationJob.updated_at, OntRawSignalDerivationJob.id).limit(1))).scalar_one_or_none()
    if job is None:
        return None
    source = await session.get(OntRawSignalRepresentation, job.source_representation_id)
    run = await session.get(OntInstrumentRun, job.run_id)
    if source is None or run is None:
        reason_code = "source_representation_missing" if source is None else "source_run_missing"
        result = await session.execute(
            update(OntRawSignalDerivationJob)
            .where(
                OntRawSignalDerivationJob.id == job.id,
                OntRawSignalDerivationJob.state == job.state,
                OntRawSignalDerivationJob.claim_token.is_(None),
                OntRawSignalDerivationJob.cancel_requested_at.is_(None),
            )
            .values(
                state="failed",
                reason_code=reason_code,
                completed_at=now,
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            await session.rollback()
            return None
        await session.commit()
        return None
    snapshot = _derivation_resource_snapshot(run, source)
    try:
        runtime_identity = raw_signal_runtime_identity()
    except RuntimeError as exc:
        result = await session.execute(
            update(OntRawSignalDerivationJob)
            .where(
                OntRawSignalDerivationJob.id == job.id,
                OntRawSignalDerivationJob.state == job.state,
                OntRawSignalDerivationJob.claim_token.is_(None),
                OntRawSignalDerivationJob.cancel_requested_at.is_(None),
            )
            .values(
                state="deferred",
                reason_code=f"raw_signal_runtime_not_admitted:{type(exc).__name__}",
                resource_snapshot=snapshot,
                completed_at=now,
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            await session.rollback()
            return None
        await session.commit()
        return None
    snapshot.update(
        {
            "container_image": runtime_identity["image"],
            "container_digest": runtime_identity["digest"],
            "runtime_policy_sha256": runtime_identity["policy_sha256"],
        }
    )
    gate = _runtime_gate(snapshot) if job.profile_id == EXTERNAL_BLOW5_VALIDATION_PROFILE_ID else _qualification_gate(snapshot)
    if gate:
        result = await session.execute(
            update(OntRawSignalDerivationJob)
            .where(
                OntRawSignalDerivationJob.id == job.id,
                OntRawSignalDerivationJob.state == job.state,
                OntRawSignalDerivationJob.claim_token.is_(None),
                OntRawSignalDerivationJob.cancel_requested_at.is_(None),
            )
            .values(
                state="deferred",
                reason_code=gate,
                resource_snapshot=snapshot,
                completed_at=now,
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            await session.rollback()
            return None
        await session.commit()
        return None
    claim_token = _id("ont-raw-claim")
    lease_expires_at = now + timedelta(seconds=lease_seconds)
    result = await session.execute(
        update(OntRawSignalDerivationJob)
        .where(
            OntRawSignalDerivationJob.id == job.id,
            OntRawSignalDerivationJob.state == job.state,
            OntRawSignalDerivationJob.claim_token.is_(None),
            OntRawSignalDerivationJob.cancel_requested_at.is_(None),
            OntRawSignalDerivationJob.lease_expires_at.is_(None),
        )
        .values(
            state="admitted",
            reason_code="qualified_conversion_admitted",
            claim_token=claim_token,
            lease_expires_at=lease_expires_at,
            resource_snapshot=snapshot,
            attempt=OntRawSignalDerivationJob.attempt + 1,
            completed_at=None,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        await session.rollback()
        return None
    job.state = "admitted"
    job.reason_code = "qualified_conversion_admitted"
    job.claim_token = claim_token
    job.lease_expires_at = lease_expires_at
    job.resource_snapshot = snapshot
    job.attempt += 1
    job.completed_at = None
    job.updated_at = now
    session.add(OntRawSignalDerivationEvent(
        id=_id("ont-raw-event"), job_id=job.id, state=job.state,
        reason_code=job.reason_code, receipt={"claim_token": job.claim_token, "resource_snapshot": snapshot}, created_at=_now(),
    ))
    await session.commit()
    commands = (
        _external_blow5_validation_commands(job, source, snapshot)
        if job.profile_id == EXTERNAL_BLOW5_VALIDATION_PROFILE_ID
        else _slow5_conversion_commands(job, source, snapshot)
        if job.profile_id == SLOW5_TO_BLOW5_PROFILE_ID
        else _conversion_commands(job, source, snapshot, run)
    )
    return job, source, commands


async def defer_derivation(
    session: AsyncSession,
    job_id: str,
    claim_token: str,
    reason_code: str,
    receipt: dict[str, Any],
) -> OntRawSignalDerivationJob:
    """Release a live claim for a bounded retry without creating a terminal failure."""
    job = await session.get(OntRawSignalDerivationJob, job_id)
    now = _now()
    if (
        job is None
        or job.claim_token != claim_token
        or job.cancel_requested_at is not None
        or job.lease_expires_at is None
        or job.lease_expires_at <= now
    ):
        raise ValueError("raw-signal derivation retry lease ownership is unavailable")
    stage_receipts = {**dict(job.stage_receipts or {}), "deferred": receipt}
    result = await session.execute(
        update(OntRawSignalDerivationJob)
        .where(
            OntRawSignalDerivationJob.id == job_id,
            OntRawSignalDerivationJob.claim_token == claim_token,
            OntRawSignalDerivationJob.state.notin_(("ready", "failed", "cancelled")),
            OntRawSignalDerivationJob.cancel_requested_at.is_(None),
            OntRawSignalDerivationJob.lease_expires_at > now,
        )
        .values(
            state="deferred",
            reason_code=reason_code,
            stage_receipts=stage_receipts,
            claim_token=None,
            lease_expires_at=None,
            completed_at=None,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        await session.rollback()
        raise ValueError("raw-signal derivation retry ownership was lost")
    job.state = "deferred"
    job.reason_code = reason_code
    job.stage_receipts = stage_receipts
    job.claim_token = None
    job.lease_expires_at = None
    job.completed_at = None
    job.updated_at = now
    session.add(OntRawSignalDerivationEvent(
        id=_id("ont-raw-event"), job_id=job.id, state="deferred",
        reason_code=reason_code, receipt=receipt, created_at=now,
    ))
    await session.commit()
    return job


async def transition_derivation(session: AsyncSession, job_id: str, claim_token: str, state: str, reason_code: str, receipt: dict[str, Any]) -> OntRawSignalDerivationJob:
    allowed = {"partitioning", "converting", "structural_check", "indexing", "index_validation", "semantic_validation", "publishing", "ready", "failed", "cancelled"}
    if state not in allowed:
        raise ValueError("invalid raw-signal derivation state")
    job = await session.get(OntRawSignalDerivationJob, job_id)
    now = _now()
    if job is None or job.claim_token != claim_token:
        raise ValueError("raw-signal derivation lease ownership lost")
    prior_state = job.state
    if job.cancel_requested_at is not None and state != "cancelled":
        raise ValueError("raw-signal derivation cancellation requested")
    if job.lease_expires_at is None or job.lease_expires_at <= now:
        raise ValueError("raw-signal derivation lease expired")
    stage_receipts = {**dict(job.stage_receipts or {}), state: receipt}
    terminal = state in {"ready", "failed", "cancelled"}
    values: dict[str, Any] = {
        "state": state,
        "reason_code": reason_code,
        "updated_at": now,
        "stage_receipts": stage_receipts,
    }
    if terminal:
        values.update(
            completed_at=now,
            lease_expires_at=None,
            claim_token=None,
        )
    else:
        values["lease_expires_at"] = now + timedelta(seconds=300)
    predicates = [
        OntRawSignalDerivationJob.id == job_id,
        OntRawSignalDerivationJob.claim_token == claim_token,
        OntRawSignalDerivationJob.state == prior_state,
        OntRawSignalDerivationJob.lease_expires_at > now,
    ]
    if state != "cancelled":
        predicates.append(OntRawSignalDerivationJob.cancel_requested_at.is_(None))
    result = await session.execute(
        update(OntRawSignalDerivationJob).where(*predicates).values(**values)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise ValueError("raw-signal derivation lease ownership lost or expired")
    job.state = state
    job.reason_code = reason_code
    job.updated_at = now
    job.stage_receipts = stage_receipts
    if terminal:
        job.completed_at = now
        job.lease_expires_at = None
        job.claim_token = None
    else:
        job.lease_expires_at = values["lease_expires_at"]
    session.add(OntRawSignalDerivationEvent(
        id=_id("ont-raw-event"), job_id=job.id, state=state,
        reason_code=reason_code, receipt=receipt, created_at=now,
    ))
    await session.commit()
    return job


async def derivation_cancellation_requested(
    session: AsyncSession,
    job_id: str,
    claim_token: str,
) -> bool:
    job = await session.get(OntRawSignalDerivationJob, job_id)
    return bool(job is not None and job.claim_token == claim_token and job.cancel_requested_at is not None)


async def derivation_spawn_admission_lost(
    session: AsyncSession, job_id: str, claim_token: str
) -> bool:
    job = await session.get(OntRawSignalDerivationJob, job_id)
    return bool(
        job is None
        or job.claim_token != claim_token
        or job.cancel_requested_at is not None
        or job.state in {"ready", "failed", "cancelled"}
        or job.lease_expires_at is None
        or job.lease_expires_at <= _now()
    )


async def waveform_spawn_admission_lost(
    session: AsyncSession, lookup_id: str, claim_token: str
) -> bool:
    lookup = await session.get(OntRawSignalLookup, lookup_id)
    return bool(
        lookup is None
        or lookup.claim_token != claim_token
        or lookup.state != "running"
        or lookup.lease_expires_at is None
        or lookup.lease_expires_at <= _now()
    )


async def renew_derivation_lease(
    session: AsyncSession,
    job_id: str,
    claim_token: str,
    *,
    lease_seconds: int = 300,
) -> None:
    now = _now()
    renewed_until = now + timedelta(seconds=lease_seconds)
    result = await session.execute(
        update(OntRawSignalDerivationJob)
        .where(
            OntRawSignalDerivationJob.id == job_id,
            OntRawSignalDerivationJob.claim_token == claim_token,
            OntRawSignalDerivationJob.state.notin_(("ready", "failed", "cancelled")),
            OntRawSignalDerivationJob.cancel_requested_at.is_(None),
            OntRawSignalDerivationJob.lease_expires_at > now,
        )
        .values(lease_expires_at=renewed_until, updated_at=now)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise ValueError("raw-signal derivation lease ownership lost or expired")
    await session.commit()


async def close_source_identity(
    session: AsyncSession,
    source_id: str,
    job_id: str,
    claim_token: str,
    receipt_path: str,
) -> OntRawSignalRepresentation:
    job = await session.get(OntRawSignalDerivationJob, job_id)
    source = await session.get(OntRawSignalRepresentation, source_id)
    if job is None or source is None or job.claim_token != claim_token:
        raise ValueError("source preflight lease ownership lost")
    receipt = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
    if receipt.get("status") != "passed" or receipt.get("duplicate_read_ids") not in (0, False):
        raise ValueError("POD5 source preflight did not pass")
    acquisition_ids = receipt.get("acquisition_ids")
    if source.acquisition_id and (
        not isinstance(acquisition_ids, list) or source.acquisition_id not in acquisition_ids
    ):
        raise ValueError("POD5 acquisition identity does not match MinKNOW authority")
    if not isinstance(receipt.get("read_count"), int) or receipt["read_count"] < 1:
        raise ValueError("POD5 source preflight did not establish a non-empty read scope")
    return source


def _publication_component(value: str, *, authority: str) -> str:
    if not value or value in {".", ".."} or "/" in value or "\x00" in value:
        raise ValueError(f"raw-signal publication {authority} is invalid")
    return value


async def _fence_active_derivation_claim(
    session: AsyncSession,
    job_id: str,
    claim_token: str,
) -> OntRawSignalDerivationJob:
    """Acquire the final conditional write fence before any ready publication."""
    live_job = await session.get(OntRawSignalDerivationJob, job_id)
    if live_job is not None and hasattr(session, "refresh"):
        await session.refresh(live_job)
    now = _now()
    if (
        live_job is None
        or not claim_token
        or live_job.claim_token != claim_token
        or live_job.cancel_requested_at is not None
        or live_job.lease_expires_at is None
        or live_job.lease_expires_at <= now
        or live_job.state in {"ready", "failed", "cancelled"}
    ):
        reason = "cancellation requested" if live_job is not None and live_job.cancel_requested_at is not None else "lease expired or ownership lost"
        raise ValueError(f"raw-signal publication {reason}")
    if hasattr(session, "execute"):
        result = await session.execute(
            update(OntRawSignalDerivationJob)
            .where(
                OntRawSignalDerivationJob.id == job_id,
                OntRawSignalDerivationJob.claim_token == claim_token,
                OntRawSignalDerivationJob.cancel_requested_at.is_(None),
                OntRawSignalDerivationJob.lease_expires_at > now,
                OntRawSignalDerivationJob.state.not_in(("ready", "failed", "cancelled")),
            )
            .values(updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise ValueError("raw-signal publication lease fence was lost")
    return live_job


def _open_relative_directory(
    root_fd: int,
    components: tuple[str, ...],
    *,
    create: bool = False,
) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    current_fd = os.dup(root_fd)
    try:
        for raw_component in components:
            component = _publication_component(
                raw_component, authority="directory component"
            )
            if create:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=current_fd)
                except FileExistsError:
                    pass
            next_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except BaseException:
        os.close(current_fd)
        raise


def _open_publication_regular(directory_fd: int, name: str) -> int:
    component = _publication_component(name, authority="file component")
    fd = os.open(
        component,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
        dir_fd=directory_fd,
    )
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise ValueError("raw-signal publication member is not a regular file")
    return fd


def _read_publication_bytes(fd: int, *, maximum: int) -> bytes:
    before = os.fstat(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    size = 0
    while chunk := os.read(fd, min(1024 * 1024, maximum + 1 - size)):
        chunks.append(chunk)
        size += len(chunk)
        if size > maximum:
            raise ValueError("raw-signal publication member exceeds bounded policy")
    after = os.fstat(fd)
    identity_fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    if tuple(getattr(before, field) for field in identity_fields) != tuple(
        getattr(after, field) for field in identity_fields
    ):
        raise ValueError("raw-signal publication member changed while being read")
    return b"".join(chunks)


def _assert_publication_directory_identity(
    path: Path,
    retained_fd: int,
    *,
    authority: str,
) -> None:
    expected = os.fstat(retained_fd)
    reopened_fd = -1
    try:
        reopened_fd = _open_absolute_directory_nofollow(path)
        observed = os.fstat(reopened_fd)
    except OSError as exc:
        raise ValueError(
            f"raw-signal publication {authority} left descriptor confinement"
        ) from exc
    finally:
        if reopened_fd >= 0:
            os.close(reopened_fd)
    if (observed.st_dev, observed.st_ino) != (expected.st_dev, expected.st_ino):
        raise ValueError(f"raw-signal publication {authority} identity changed")


async def publish_derivation(session: AsyncSession, job: OntRawSignalDerivationJob, source: OntRawSignalRepresentation, commands: dict[str, Any]) -> OntRawSignalRepresentation:
    job = await _fence_active_derivation_claim(session, job.id, str(job.claim_token or ""))
    configured_value = os.getenv(
        BLOW5_STAGING_ROOT_ENV
    ) or blow5_default_staging_root()
    configured_root = Path(configured_value).expanduser()
    if not configured_root.is_absolute() or ".." in configured_root.parts:
        raise ValueError("raw-signal publication staging root must be absolute and lexical")
    configured_root = Path(os.path.abspath(configured_root))
    snapshot = job.resource_snapshot if isinstance(job.resource_snapshot, dict) else {}
    expected_stage = configured_root / _publication_component(
        str(job.id), authority="job ID"
    ) / f"attempt-{int(job.attempt)}"
    expected_outputs = expected_stage / "outputs"
    expected_routing = expected_stage / "routing.json"
    if (
        snapshot.get("staging_root") != str(configured_root)
        or commands.get("stage") != str(expected_stage)
        or commands.get("outputs") != str(expected_outputs)
        or commands.get("routing") != str(expected_routing)
    ):
        raise ValueError("raw-signal publication path authority diverged")

    configured_parent = configured_root.parent
    publish_base = configured_parent / "ont-raw-signal"
    publish_root = publish_base / _publication_component(
        str(job.run_id), authority="run ID"
    ) / str(int(job.observed_generation))
    final_directory = publish_root / str(job.id)
    parent_fd = staging_root_fd = stage_parent_fd = stage_fd = -1
    publish_base_fd = publish_root_fd = final_fd = outputs_fd = -1
    recovering_atomic_publication = False
    renamed = False
    try:
        parent_fd = _open_absolute_directory_nofollow(configured_parent)
        staging_root_fd = _open_relative_directory(
            parent_fd, (configured_root.name,)
        )
        stage_parent_fd = _open_relative_directory(
            staging_root_fd, (str(job.id),)
        )
        try:
            stage_fd = _open_relative_directory(
                stage_parent_fd, (f"attempt-{int(job.attempt)}",)
            )
        except FileNotFoundError:
            stage_fd = -1

        publish_base_fd = _open_relative_directory(
            parent_fd, ("ont-raw-signal",), create=True
        )
        publish_root_fd = _open_relative_directory(
            publish_base_fd,
            (str(job.run_id), str(int(job.observed_generation))),
            create=True,
        )
        try:
            final_fd = _open_relative_directory(publish_root_fd, (str(job.id),))
        except FileNotFoundError:
            final_fd = -1

        if stage_fd < 0:
            if final_fd < 0:
                raise ValueError("validated BLOW5 publication unit is incomplete")
            recovering_atomic_publication = True
            unit_fd = final_fd
        else:
            if final_fd >= 0:
                raise ValueError("raw-signal publication destination already exists")
            unit_fd = stage_fd

        outputs_fd = _open_relative_directory(unit_fd, ("outputs",))
        routing_fd = semantic_fd = -1
        try:
            routing_fd = _open_publication_regular(unit_fd, "routing.json")
            semantic_fd = _open_publication_regular(
                unit_fd, "semantic-receipt.json"
            )
            routing_bytes = _read_publication_bytes(
                routing_fd, maximum=16 * 1024 * 1024
            )
            semantic_bytes = _read_publication_bytes(
                semantic_fd, maximum=16 * 1024 * 1024
            )
            semantic = json.loads(semantic_bytes.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("validated BLOW5 publication unit is incomplete") from exc
        finally:
            for descriptor in (semantic_fd, routing_fd):
                if descriptor >= 0:
                    os.close(descriptor)

        partition_counts = semantic.get("partition_counts")
        output_identities = semantic.get("output_identities")
        if (
            semantic.get("status") != "passed"
            or semantic.get("duplicate_read_ids") not in (0, False)
            or not isinstance(partition_counts, dict)
            or not partition_counts
            or not isinstance(output_identities, dict)
            or semantic.get("routing_sha256")
            != hashlib.sha256(routing_bytes).hexdigest()
        ):
            raise ValueError("exhaustive semantic validation receipt did not pass")
        for fingerprint, read_count in partition_counts.items():
            if not _is_sha256(fingerprint) or int(read_count) < 1:
                raise ValueError("semantic receipt contains an invalid conversion partition")
            for suffix in (".blow5", ".blow5.idx"):
                descriptor = -1
                try:
                    descriptor = _open_publication_regular(
                        outputs_fd, f"{fingerprint}{suffix}"
                    )
                except OSError as exc:
                    raise ValueError(
                        "semantic receipt names an incomplete conversion partition"
                    ) from exc
                finally:
                    if descriptor >= 0:
                        os.close(descriptor)

        if not recovering_atomic_publication:
            with os.scandir(outputs_fd) as entries:
                output_names = [entry.name for entry in entries]
            for name in output_names:
                descriptor = _open_publication_regular(outputs_fd, name)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            for name in ("routing.json", "semantic-receipt.json", "read-metrics.jsonl"):
                descriptor = _open_publication_regular(stage_fd, name)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            os.fsync(outputs_fd)
            os.fsync(stage_fd)
            if os.fstat(stage_parent_fd).st_dev != os.fstat(publish_root_fd).st_dev:
                raise ValueError("raw-signal publication is not on one atomic filesystem")
            _assert_publication_directory_identity(
                configured_parent, parent_fd, authority="configured parent"
            )
            _assert_publication_directory_identity(
                configured_root, staging_root_fd, authority="staging root"
            )
            _assert_publication_directory_identity(
                publish_base, publish_base_fd, authority="publication root"
            )
            _assert_publication_directory_identity(
                publish_root, publish_root_fd, authority="publication generation"
            )
            try:
                _rename_directory_noreplace(
                    stage_parent_fd,
                    f"attempt-{int(job.attempt)}",
                    publish_root_fd,
                    str(job.id),
                )
                renamed = True
                os.fsync(stage_parent_fd)
                os.fsync(publish_root_fd)
                _assert_publication_directory_identity(
                    configured_parent, parent_fd, authority="configured parent"
                )
                _assert_publication_directory_identity(
                    configured_root, staging_root_fd, authority="staging root"
                )
                _assert_publication_directory_identity(
                    publish_base, publish_base_fd, authority="publication root"
                )
                _assert_publication_directory_identity(
                    publish_root, publish_root_fd, authority="publication generation"
                )
            except BaseException:
                if renamed:
                    try:
                        os.rename(
                            str(job.id),
                            f"attempt-{int(job.attempt)}",
                            src_dir_fd=publish_root_fd,
                            dst_dir_fd=stage_parent_fd,
                        )
                        os.fsync(stage_parent_fd)
                        os.fsync(publish_root_fd)
                    except OSError:
                        pass
                raise
        else:
            _assert_publication_directory_identity(
                configured_parent, parent_fd, authority="configured parent"
            )
            _assert_publication_directory_identity(
                configured_root, staging_root_fd, authority="staging root"
            )
            _assert_publication_directory_identity(
                publish_base, publish_base_fd, authority="publication root"
            )
            _assert_publication_directory_identity(
                publish_root, publish_root_fd, authority="publication generation"
            )

        governed_fd = unit_fd
        artifacts: list[dict[str, Any]] = []
        for fingerprint, read_count in sorted(partition_counts.items()):
            blow5_name = f"{fingerprint}.blow5"
            index_name = f"{fingerprint}.blow5.idx"
            blow5_fd = _open_publication_regular(outputs_fd, blow5_name)
            try:
                blow5_artifact = _file_artifact(
                    final_directory / "outputs" / blow5_name,
                    _id("ont-artifact"),
                    kind="blow5",
                    opened_fd=blow5_fd,
                    governed_root_path=final_directory,
                    governed_root_fd=governed_fd,
                    governed_relative_path=f"outputs/{blow5_name}",
                )
            finally:
                os.close(blow5_fd)
            _assert_semantic_output_identity(
                output_identities, fingerprint, "blow5", blow5_artifact
            )
            index_fd = _open_publication_regular(outputs_fd, index_name)
            try:
                index_artifact = _file_artifact(
                    final_directory / "outputs" / index_name,
                    _id("ont-artifact"),
                    kind="blow5_index",
                    opened_fd=index_fd,
                    governed_root_path=final_directory,
                    governed_root_fd=governed_fd,
                    governed_relative_path=f"outputs/{index_name}",
                )
            finally:
                os.close(index_fd)
            _assert_semantic_output_identity(
                output_identities, fingerprint, "index", index_artifact
            )
            blow5_artifact.update({"partition_fingerprint": fingerprint, "read_count": int(read_count)})
            blow5_artifact["id"] = _deterministic_publication_artifact_id(
                job.run_id,
                int(job.observed_generation),
                str(blow5_artifact["governed_relative_path"]),
                str(blow5_artifact["sha256"]),
            )
            index_artifact.update({"partition_fingerprint": fingerprint})
            index_artifact["id"] = _deterministic_publication_artifact_id(
                job.run_id,
                int(job.observed_generation),
                str(index_artifact["governed_relative_path"]),
                str(index_artifact["sha256"]),
            )
            artifacts.extend((blow5_artifact, index_artifact))
        routing_fd = _open_publication_regular(governed_fd, "routing.json")
        try:
            routing_artifact = _file_artifact(
                final_directory / "routing.json",
                _id("ont-artifact"),
                kind="read_routing",
                opened_fd=routing_fd,
                governed_root_path=final_directory,
                governed_root_fd=governed_fd,
                governed_relative_path="routing.json",
            )
            routing_artifact["id"] = _deterministic_publication_artifact_id(
                job.run_id,
                int(job.observed_generation),
                str(routing_artifact["governed_relative_path"]),
                str(routing_artifact["sha256"]),
            )
            artifacts.append(routing_artifact)
        finally:
            os.close(routing_fd)
    except OSError as exc:
        raise ValueError(
            "raw-signal publication left descriptor confinement or used symbolic links"
        ) from exc
    finally:
        for descriptor in (
            outputs_fd,
            final_fd,
            stage_fd,
            publish_root_fd,
            publish_base_fd,
            stage_parent_fd,
            staging_root_fd,
            parent_fd,
        ):
            if descriptor >= 0:
                os.close(descriptor)

    manifest = {"schema": "bms.ont.raw-signal-artifacts.v1", "run_id": job.run_id, "observed_generation": job.observed_generation, "format": "blow5", "artifacts": artifacts}
    # Old/baked validators have no retention observation; preserve their existing
    # snapshot path rather than changing the meaning of historical receipts.
    if semantic.get("retained_indexed_pair") is True:
        manifest["retained_indexed_pair"] = True
    manifest_sha256 = _digest(manifest)
    existing = (
        await session.execute(
            select(OntRawSignalRepresentation).where(
                OntRawSignalRepresentation.run_id == job.run_id,
                OntRawSignalRepresentation.observed_generation == job.observed_generation,
                OntRawSignalRepresentation.manifest_sha256 == manifest_sha256,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.artifact_manifest != manifest or existing.state != "ready":
            raise ValueError("raw-signal publication representation authority diverged")
        await publish_read_metrics_from_validation(
            session,
            representation=existing,
            metrics_path=final_directory / "read-metrics.jsonl",
            semantic_receipt=semantic,
        )
        return existing
    from_slow5 = job.profile_id == SLOW5_TO_BLOW5_PROFILE_ID
    publication_profile_id = SLOW5_TO_BLOW5_PROFILE_ID if from_slow5 else BLOW5_PROFILE_ID
    representation = OntRawSignalRepresentation(
        id=_id("ont-raw-rep"), run_id=job.run_id, observed_generation=job.observed_generation,
        role="derived", source_kind="slow5_to_blow5" if from_slow5 else "pod5_to_blow5", format="blow5",
        source_fidelity="verified_lossless_slow5_roundtrip" if from_slow5 else "verified_signal_and_full_common_field_contract_exact",
        state="ready",
        reason_code="indexed_blow5_ready_native_slow5_retained" if from_slow5 else "partitioned_indexed_blow5_ready_native_pod5_retained",
        artifact_manifest=manifest, manifest_sha256=manifest_sha256,
        parent_representation_ids=[source.id], parent_manifest_sha256s=[source.manifest_sha256],
        compression={"record": "zstd", "signal": "svb-zd"},
        runtime_identity={"profile_id": publication_profile_id, "container_digest": job.resource_snapshot.get("container_digest")},
        validation_receipts={"semantic": semantic, "adjacent_index": True}, profile_id=publication_profile_id,
        read_count=int(semantic["read_count"]),
        published_at=_now(), created_at=_now(),
    )
    session.add(representation)
    await session.flush()
    await publish_read_metrics_from_validation(
        session,
        representation=representation,
        metrics_path=final_directory / "read-metrics.jsonl",
        semantic_receipt=semantic,
    )
    job.output_representation_id = representation.id
    await session.flush()
    await _fence_active_derivation_claim(session, job.id, str(job.claim_token or ""))
    return representation


async def recover_expired_derivations(session: AsyncSession) -> int:
    """Fail closed on expired work. Partial output is never resumed or published."""
    now = _now()
    recovered_count = 0
    expired_lookups = list((await session.execute(select(OntRawSignalLookup).where(
        OntRawSignalLookup.state == "running",
        OntRawSignalLookup.lease_expires_at <= now,
    ))).scalars())
    for lookup in expired_lookups:
        result = await session.execute(
            update(OntRawSignalLookup)
            .where(
                OntRawSignalLookup.id == lookup.id,
                OntRawSignalLookup.state == "running",
                OntRawSignalLookup.claim_token == lookup.claim_token,
                OntRawSignalLookup.lease_expires_at == lookup.lease_expires_at,
                OntRawSignalLookup.lease_expires_at <= now,
            )
            .values(
                state="failed",
                reason_code="lease_expired",
                claim_token=None,
                lease_expires_at=None,
                completed_at=now,
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            await session.rollback()
            continue
        recovered_count += 1
    rows = list((await session.execute(select(OntRawSignalDerivationJob).where(
        OntRawSignalDerivationJob.state.in_(("admitted", "partitioning", "converting", "structural_check", "indexing", "index_validation", "semantic_validation", "publishing")),
        OntRawSignalDerivationJob.lease_expires_at <= now,
    ))).scalars())
    for row in rows:
        prior_state = row.state
        prior_claim_token = row.claim_token
        prior_lease_expires_at = row.lease_expires_at
        if row.cancel_requested_at is not None:
            cancel_result = await session.execute(
                update(OntRawSignalDerivationJob)
                .where(
                    OntRawSignalDerivationJob.id == row.id,
                    OntRawSignalDerivationJob.state == prior_state,
                    OntRawSignalDerivationJob.claim_token == prior_claim_token,
                    OntRawSignalDerivationJob.lease_expires_at == prior_lease_expires_at,
                    OntRawSignalDerivationJob.lease_expires_at <= now,
                    OntRawSignalDerivationJob.cancel_requested_at.is_not(None),
                )
                .values(
                    state="cancelled",
                    reason_code="cancelled_after_lease_expiry",
                    claim_token=None,
                    lease_expires_at=None,
                    completed_at=now,
                    updated_at=now,
                )
            )
            if cancel_result.rowcount != 1:
                await session.rollback()
                continue
            recovered_count += 1
            session.add(OntRawSignalDerivationEvent(
                id=_id("ont-raw-event"), job_id=row.id, state="cancelled",
                reason_code="cancelled_after_lease_expiry",
                receipt={"cancel_requested": True}, created_at=now,
            ))
            continue
        recovery_token = _id("ont-recovery")
        recovery_lease_expires_at = now + timedelta(seconds=300)
        claim_result = await session.execute(
            update(OntRawSignalDerivationJob)
            .where(
                OntRawSignalDerivationJob.id == row.id,
                OntRawSignalDerivationJob.state == prior_state,
                OntRawSignalDerivationJob.claim_token == prior_claim_token,
                OntRawSignalDerivationJob.lease_expires_at == prior_lease_expires_at,
                OntRawSignalDerivationJob.lease_expires_at <= now,
                OntRawSignalDerivationJob.cancel_requested_at.is_(None),
            )
            .values(
                claim_token=recovery_token,
                lease_expires_at=recovery_lease_expires_at,
                reason_code="lease_recovery_claimed",
                updated_at=now,
            )
        )
        if claim_result.rowcount != 1:
            await session.rollback()
            continue
        row.claim_token = recovery_token
        row.lease_expires_at = recovery_lease_expires_at
        row.reason_code = "lease_recovery_claimed"
        recovered_count += 1
        source = await session.get(OntRawSignalRepresentation, row.source_representation_id)
        live_row = await session.get(OntRawSignalDerivationJob, row.id)
        if live_row is None or live_row.claim_token != recovery_token:
            await session.rollback()
            continue
        row = live_row
        if row.state == "publishing" and source is not None:
            representation = await session.get(OntRawSignalRepresentation, row.output_representation_id) if row.output_representation_id else None
            if row.cancel_requested_at is not None:
                cancel_result = await session.execute(
                    update(OntRawSignalDerivationJob)
                    .where(
                        OntRawSignalDerivationJob.id == row.id,
                        OntRawSignalDerivationJob.state == "publishing",
                        OntRawSignalDerivationJob.claim_token == recovery_token,
                        OntRawSignalDerivationJob.lease_expires_at > now,
                        OntRawSignalDerivationJob.cancel_requested_at.is_not(None),
                    )
                    .values(
                        state="cancelled",
                        reason_code="cancelled_after_publication_before_recovery",
                        claim_token=None,
                        lease_expires_at=None,
                        completed_at=now,
                        updated_at=now,
                    )
                )
                if cancel_result.rowcount != 1:
                    await session.rollback()
                    continue
                session.add(OntRawSignalDerivationEvent(
                    id=_id("ont-raw-event"), job_id=row.id, state="cancelled",
                    reason_code="cancelled_after_publication_before_recovery",
                    receipt={
                        "representation_id": getattr(representation, "id", None),
                        "recovered_after_db_commit": representation is not None,
                        "cancel_requested": True,
                    },
                    created_at=now,
                ))
                continue
            if representation is not None and representation.state == "ready":
                ready_result = await session.execute(
                    update(OntRawSignalDerivationJob)
                    .where(
                        OntRawSignalDerivationJob.id == row.id,
                        OntRawSignalDerivationJob.state == "publishing",
                        OntRawSignalDerivationJob.claim_token == recovery_token,
                        OntRawSignalDerivationJob.lease_expires_at > now,
                        OntRawSignalDerivationJob.cancel_requested_at.is_(None),
                    )
                    .values(
                        state="ready",
                        reason_code="publication_commit_recovered",
                        claim_token=None,
                        lease_expires_at=None,
                        completed_at=now,
                        updated_at=now,
                    )
                )
                if ready_result.rowcount != 1:
                    await session.rollback()
                    continue
                session.add(OntRawSignalDerivationEvent(
                    id=_id("ont-raw-event"), job_id=row.id, state="ready",
                    reason_code="publication_commit_recovered",
                    receipt={"representation_id": representation.id, "recovered_after_db_commit": True},
                    created_at=now,
                ))
                continue
            run = await session.get(OntInstrumentRun, row.run_id)
            commands = (
                _external_blow5_validation_commands(row, source, dict(row.resource_snapshot or {}))
                if row.profile_id == EXTERNAL_BLOW5_VALIDATION_PROFILE_ID
                else _slow5_conversion_commands(row, source, dict(row.resource_snapshot or {}))
                if row.profile_id == SLOW5_TO_BLOW5_PROFILE_ID
                else _conversion_commands(
                    row,
                    source,
                    dict(row.resource_snapshot or {}),
                    run,
                )
            )
            final_directory = Path(os.getenv(BLOW5_STAGING_ROOT_ENV) or blow5_default_staging_root()).parent / "ont-raw-signal" / row.run_id / str(row.observed_generation) / row.id
            if final_directory.is_dir():
                try:
                    representation = await publish_derivation(session, row, source, commands)
                    ready_result = await session.execute(
                        update(OntRawSignalDerivationJob)
                        .where(
                            OntRawSignalDerivationJob.id == row.id,
                            OntRawSignalDerivationJob.state == "publishing",
                            OntRawSignalDerivationJob.claim_token == recovery_token,
                            OntRawSignalDerivationJob.lease_expires_at > now,
                            OntRawSignalDerivationJob.cancel_requested_at.is_(None),
                        )
                        .values(
                            state="ready",
                            reason_code="atomic_publication_recovered",
                            claim_token=None,
                            lease_expires_at=None,
                            completed_at=now,
                            updated_at=now,
                        )
                    )
                    if ready_result.rowcount != 1:
                        await session.rollback()
                        continue
                    session.add(OntRawSignalDerivationEvent(
                        id=_id("ont-raw-event"), job_id=row.id, state="ready",
                        reason_code="atomic_publication_recovered",
                        receipt={"representation_id": representation.id, "recovered_after_rename": True},
                        created_at=now,
                    ))
                    continue
                except Exception:
                    pass
        failed_result = await session.execute(
            update(OntRawSignalDerivationJob)
            .where(
                OntRawSignalDerivationJob.id == row.id,
                OntRawSignalDerivationJob.state == row.state,
                OntRawSignalDerivationJob.claim_token == recovery_token,
                OntRawSignalDerivationJob.lease_expires_at > now,
                OntRawSignalDerivationJob.cancel_requested_at.is_(None),
            )
            .values(
                state="failed",
                reason_code="lease_expired_partial_attempt_discarded",
                failure_code="lease_expired_partial_attempt_discarded",
                claim_token=None,
                lease_expires_at=None,
                completed_at=now,
                updated_at=now,
            )
        )
        if failed_result.rowcount != 1:
            await session.rollback()
            continue
        session.add(OntRawSignalDerivationEvent(
            id=_id("ont-raw-event"), job_id=row.id, state="failed",
            reason_code="lease_expired_partial_attempt_discarded",
            receipt={"attempt": row.attempt}, created_at=now,
        ))
    if recovered_count:
        await session.commit()
    return recovered_count


# --- Raw signal tab: what a Project holds, which reads a file has, and which were opened ---

_READ_ID_CACHE: dict[tuple[str, str], tuple[str, ...]] = {}
_BLOW5_INDEX_MAX_BYTES = 512 * 1024 * 1024


def _read_confined_bytes(artifact: Mapping[str, Any], *, authority: str, maximum: int) -> bytes:
    if int(artifact.get("bytes", 0) or 0) > maximum:
        raise ValueError(f"{authority} exceeds bounded policy")
    _path, descriptor = _open_descriptor_confined_artifact(artifact, authority=authority)
    try:
        data = b""
        while chunk := os.read(descriptor, 1024 * 1024):
            data += chunk
    finally:
        os.close(descriptor)
    if hashlib.sha256(data).hexdigest() != artifact.get("sha256"):
        raise ValueError(f"{authority} digest diverged")
    return data


def _blow5_index_read_ids(data: bytes) -> list[str]:
    """Read IDs from a slow5tools index: 64-byte header, then (length, id, offset, size) records, then a trailer."""
    if data[:8] != b"SLOW5IDX" or data[-8:] != b"XDI5WOLS":
        raise ValueError("BLOW5 index could not be read")
    ids: list[str] = []
    offset, end = 64, len(data) - 8
    while offset < end:
        length = int.from_bytes(data[offset:offset + 2], "little")
        offset += 2
        ids.append(data[offset:offset + length].decode("ascii"))
        offset += length + 16
    if offset != end:
        raise ValueError("BLOW5 index could not be read")
    return ids


def _representation_read_ids(representation: Any) -> tuple[str, ...]:
    """Every read ID in one ready indexed BLOW5, sorted. Reads the routing table or the index, never the signal."""
    if representation.format != "blow5" or representation.state != _READY:
        raise ValueError("reads can be listed once the indexed BLOW5 is ready")
    manifest = representation.artifact_manifest if isinstance(representation.artifact_manifest, dict) else {}
    if _digest(manifest) != representation.manifest_sha256:
        raise ValueError("raw-signal representation manifest authority is invalid")
    key = (str(representation.manifest_sha256), str(representation.format))
    if key in _READ_ID_CACHE:
        return _READ_ID_CACHE[key]
    artifacts = [item for item in manifest.get("artifacts") or [] if isinstance(item, dict) and item.get("path")]
    routing = next((item for item in artifacts if item.get("kind") == "read_routing"), None)
    if routing is not None:
        table = json.loads(_read_confined_bytes(routing, authority="routing artifact", maximum=_BLOW5_INDEX_MAX_BYTES))
        ids = [str(read_id) for read_id in (table.get("read_to_group") or {})]
    else:
        ids = []
        for index in (item for item in artifacts if item.get("kind") == "blow5_index"):
            ids.extend(_blow5_index_read_ids(
                _read_confined_bytes(index, authority="BLOW5 index artifact", maximum=_BLOW5_INDEX_MAX_BYTES)))
    if len(_READ_ID_CACHE) >= 4:
        _READ_ID_CACHE.pop(next(iter(_READ_ID_CACHE)))
    _READ_ID_CACHE[key] = tuple(sorted(ids))
    return _READ_ID_CACHE[key]


async def list_representation_reads(
    session: AsyncSession, *, run_id: str, observed_generation: int, representation_id: str,
    offset: int = 0, limit: int = 50, query: str | None = None,
) -> dict[str, Any]:
    representation = await session.get(OntRawSignalRepresentation, representation_id)
    if representation is None or representation.run_id != run_id or representation.observed_generation != observed_generation:
        raise KeyError(representation_id)
    ids = await asyncio.to_thread(_representation_read_ids, _representation_files_view(representation))
    needle = (query or "").strip().lower()
    matched = [read_id for read_id in ids if needle in read_id.lower()] if needle else ids
    return {"representation_id": representation_id, "total": len(ids), "matched": len(matched),
            "offset": offset, "read_ids": list(matched[offset:offset + limit])}


async def list_waveform_lookups(session: AsyncSession, *, run_id: str, observed_generation: int, limit: int = 50) -> list[dict[str, Any]]:
    """Reads already opened for this file, newest first, without their samples."""
    records = (await session.execute(
        select(OntRawSignalLookup).where(
            OntRawSignalLookup.run_id == run_id, OntRawSignalLookup.observed_generation == observed_generation,
        ).order_by(OntRawSignalLookup.updated_at.desc(), OntRawSignalLookup.id).limit(limit)
    )).scalars()
    return [{"lookup_id": item.id, "representation_id": item.representation_id, "read_id": item.read_id,
             "state": item.state, "sample_count": item.sample_count} for item in records]


def _blow5_files_match_record(manifest: Mapping[str, Any]) -> bool:
    """Whether the BLOW5 files are still where and what BMS recorded. Compares file identity only; reads no signal."""
    artifacts = [item for item in manifest.get("artifacts") or [] if isinstance(item, dict) and item.get("path")]
    checked = [item for item in artifacts if item.get("kind") in {"read_routing", "blow5_index"}]
    try:
        for artifact in checked:
            _path, descriptor = _open_descriptor_confined_artifact(artifact, authority="BLOW5 artifact")
            os.close(descriptor)
    except ValueError:
        return False
    return bool(checked)


def _source_display_name(run: OntInstrumentRun, source: OntRawSignalRepresentation | None) -> str:
    if run.external_source_relative_path:
        return Path(run.external_source_relative_path).name
    manifest = source.artifact_manifest if source is not None and isinstance(source.artifact_manifest, dict) else {}
    files = [item for item in manifest.get("artifacts") or [] if isinstance(item, dict) and item.get("path")]
    if run.minknow_run_id is None and len(files) >= 1:
        return Path(str(files[0]["path"])).name
    return run.sample_id or run.id


async def list_signal_sources(session: AsyncSession, *, experiment_group: str) -> list[dict[str, Any]]:
    """Every run and imported file of one Project that holds raw signal, with its POD5, BLOW5 and results."""
    from sqlalchemy import func  # noqa: PLC0415
    from database import Job  # noqa: PLC0415

    runs = list((await session.execute(
        select(OntInstrumentRun).where(OntInstrumentRun.experiment_group == experiment_group)
        .order_by(OntInstrumentRun.created_at.desc(), OntInstrumentRun.id)
    )).scalars())
    if not runs:
        return []
    run_ids = [run.id for run in runs]
    representations: dict[str, list[OntRawSignalRepresentation]] = {}
    for record in (await session.execute(
        select(OntRawSignalRepresentation).where(OntRawSignalRepresentation.run_id.in_(run_ids))
        .order_by(OntRawSignalRepresentation.created_at, OntRawSignalRepresentation.id)
    )).scalars():
        representations.setdefault(record.run_id, []).append(record)
    conversions: dict[tuple[str, int], OntRawSignalDerivationJob] = {}
    for job in (await session.execute(
        select(OntRawSignalDerivationJob).where(OntRawSignalDerivationJob.run_id.in_(run_ids))
        .order_by(OntRawSignalDerivationJob.created_at, OntRawSignalDerivationJob.id)
    )).scalars():
        conversions[(job.run_id, job.observed_generation)] = job
    moves: dict[tuple[str, int], OntMoveTableSource] = {}
    for move in (await session.execute(
        select(OntMoveTableSource).where(OntMoveTableSource.run_id.in_(run_ids))
        .order_by(OntMoveTableSource.created_at, OntMoveTableSource.id)
    )).scalars():
        moves[(move.run_id, move.observed_generation)] = move
    from db_dialect import json_text
    source_run = json_text(Job.params, "source_instrument_run_id")
    results: dict[str, list[dict[str, Any]]] = {}
    for job_id, name, params, created_at in (await session.execute(
        select(Job.id, Job.name, Job.params, Job.created_at)
        .where(Job.status == "completed", source_run.in_(run_ids)).order_by(Job.created_at.desc())
    )).all():
        params = params if isinstance(params, dict) else {}
        results.setdefault(str(params.get("source_instrument_run_id")), []).append({
            "job_id": job_id, "name": name, "created_at": created_at.isoformat() if created_at else None,
            "signal_workbench": bool(params.get("dataset_id")) and bool(params.get("source_instrument_observed_generation")),
        })
    sources = []
    for run in runs:
        held = representations.get(run.id, [])
        if not held and run.minknow_run_id is None:
            continue
        generation = max((item.observed_generation for item in held), default=run.observed_generation)
        held = [item for item in held if item.observed_generation == generation]
        source = next((item for item in held if item.role == "source"), None)
        blow5 = next((item for item in held if item.format == "blow5" and item.state == _READY
                      and (item.validation_receipts or {}).get("adjacent_index")), None)
        conversion = conversions.get((run.id, generation))
        move = moves.get((run.id, generation))
        source_manifest = source.artifact_manifest if source is not None and isinstance(source.artifact_manifest, dict) else {}
        sources.append({
            "run_id": run.id,
            "observed_generation": generation,
            "origin": "sequenced" if run.minknow_run_id is not None else "imported",
            "name": _source_display_name(run, source),
            "status": run.state,
            "created_at": run.created_at.isoformat(),
            "source": {
                "representation_id": source.id, "format": source.format,
                "bytes": sum(int(item.get("bytes") or 0) for item in source_manifest.get("artifacts") or []
                             if isinstance(item, dict) and item.get("kind") in {"pod5", "slow5", "blow5"}),
                "removed": bool((source.validation_receipts or {}).get("source_removed")),
            } if source is not None else None,
            "blow5": {"representation_id": blow5.id, "read_count": blow5.read_count,
                      "readable": await asyncio.to_thread(_blow5_files_match_record, dict(blow5.artifact_manifest or {}))}
            if blow5 is not None else None,
            "conversion": {"job_id": conversion.id, "state": conversion.state,
                           "reason_code": conversion.failure_code or conversion.reason_code} if conversion is not None else None,
            # The newest basecalls (move-tagged BAM) registered against this signal, if any.
            "basecalls": {
                "move_source_id": move.id, "state": move.validation_state, "reason_code": move.reason_code,
                "basecall_model_id": move.basecall_model_id, "read_count": move.unique_read_count,
                "external": move.external_registration_receipt_id is not None,
            } if move is not None else None,
            "results": results.get(run.id, []),
        })
    return sources
