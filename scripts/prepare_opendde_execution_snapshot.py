#!/usr/bin/env python3
"""Measure the installed OpenDDE v2 checkpoint and snapshot the private wrapper.

One-copy sealed checkpoint staging: never copies the 2 GB opendde_v2.pt into
task workdirs. checkpoint.snapshot_path stays a logical member of the selected
installed weights root, verified via pinned no-follow reads and inode/size/SHA.
Strictly v2-only: opendde_v1 identifiers and paths fail closed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Mapping


OPENDDE_V2_CHECKPOINT_NAME = "opendde_v2"
OPENDDE_V2_CHECKPOINT_REL = "checkpoint/opendde_v2.pt"
OPENDDE_V2_CHECKPOINT_SHA256 = "7befb64c6007abc3c76bad105e9bb9ab44130eab937e82b85d4f65d4662fe492"


class OpenDDEExecutionSnapshotError(ValueError):
    """OpenDDE v2 execution inputs could not be snapshotted without a race or policy violation."""


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _identity(metadata: os.stat_result, digest: str, size: int) -> dict[str, int | str]:
    return {
        "device": metadata.st_dev,
        "inode": metadata.st_ino,
        "mode": stat.S_IMODE(metadata.st_mode),
        "size": metadata.st_size,
        "mtime_ns": metadata.st_mtime_ns,
        "sha256": digest,
        "bytes": size,
    }


def _open_pinned_file(path: Path) -> tuple[int, int, str, os.stat_result, os.stat_result]:
    """Open a file through no-follow directory descriptors and pin its parent."""

    absolute = Path(os.path.abspath(path))
    parts = absolute.parts
    if len(parts) < 2 or parts[0] != os.sep:
        raise OpenDDEExecutionSnapshotError(f"execution input path is not absolute: {path}")
    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    parent_fd = os.open(os.sep, directory_flags)
    file_fd: int | None = None
    try:
        for component in parts[1:-1]:
            next_fd = os.open(component, directory_flags, dir_fd=parent_fd)
            os.close(parent_fd)
            parent_fd = next_fd
        leaf = parts[-1]
        file_fd = os.open(
            leaf,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_fd,
        )
        opened = os.fstat(file_fd)
        path_before = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        return file_fd, parent_fd, leaf, opened, path_before
    except Exception:
        if file_fd is not None:
            os.close(file_fd)
        os.close(parent_fd)
        raise


def _same_identity(left: os.stat_result, right: os.stat_result, *, immutable: bool = False) -> bool:
    fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns")
    # Concurrent references may change ctime without changing installed bytes.
    # Mutable wrapper/config reads retain that additional change detector.
    if not immutable:
        fields += ("st_ctime_ns",)
    return all(getattr(left, field) == getattr(right, field) for field in fields)


def _read_stable_bytes(path: Path) -> bytes:
    """Read a staged JSON input without allowing a path swap during the read."""

    path = path.resolve(strict=True)
    file_fd, parent_fd, leaf, before, path_before = _open_pinned_file(path)
    try:
        chunks: list[bytes] = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(file_fd)
        path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        visible_after = os.lstat(path)
        if (
            not _same_identity(before, after)
            or not _same_identity(path_before, path_after)
            or not _same_identity(before, visible_after)
        ):
            raise OpenDDEExecutionSnapshotError(f"execution input path changed while reading: {path}")
        return b"".join(chunks)
    finally:
        os.close(file_fd)
        os.close(parent_fd)


def _validate_v2_checkpoint_relative_path(relative_value: object) -> PurePosixPath:
    if not isinstance(relative_value, str) or not relative_value.strip():
        raise OpenDDEExecutionSnapshotError("registry checkpoint_relative_path is missing")
    relative = PurePosixPath(relative_value)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise OpenDDEExecutionSnapshotError("registry checkpoint_relative_path is unsafe")
    normalized = relative.as_posix()
    lowered = normalized.lower()
    if "v1" in lowered or relative.name.lower() in {"opendde.pt", "opendde_abag.pt", "opendde_v1.pt"}:
        raise OpenDDEExecutionSnapshotError(
            f"OpenDDE v1 checkpoint {normalized!r} is forbidden (strict v2-only policy)"
        )
    if normalized != OPENDDE_V2_CHECKPOINT_REL:
        raise OpenDDEExecutionSnapshotError(
            f"CM OpenDDE v2 requires {OPENDDE_V2_CHECKPOINT_REL!r}, got {normalized!r}"
        )
    return relative


def snapshot_opened_file(
    *,
    source: Path,
    destination: Path | None,
    expected_sha256: str | None,
    _resolved_source: bool = False,
) -> dict[str, Any]:
    """Snapshot mutable wrapper, or measure installed checkpoint bytes when destination is None.

    Only the installed read-only opendde_v2.pt checkpoint may use measurement
    without copying. Resolve once so descriptor and visible-path checks inspect
    the same referent.
    """

    if not _resolved_source:
        source = source.resolve(strict=True)
    try:
        source_fd, parent_fd, leaf, opened, path_before = _open_pinned_file(source)
    except OSError as exc:
        raise OpenDDEExecutionSnapshotError(f"cannot open execution input {source}: {exc}") from exc
    temporary: Path | None = None
    try:
        if not stat.S_ISREG(opened.st_mode):
            raise OpenDDEExecutionSnapshotError(f"execution input is not a regular file: {source}")
        destination_fd = None
        if destination is not None:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination_fd, temporary_name = tempfile.mkstemp(
                prefix=f".{destination.name}.", dir=destination.parent
            )
            temporary = Path(temporary_name)
        digest = hashlib.sha256()
        size = 0
        try:
            while True:
                chunk = os.read(source_fd, 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
                view = memoryview(chunk)
                while view and destination_fd is not None:
                    written = os.write(destination_fd, view)
                    if written <= 0:
                        raise OSError("short write while snapshotting execution input")
                    view = view[written:]
            if destination_fd is not None:
                os.fsync(destination_fd)
        finally:
            if destination_fd is not None:
                os.close(destination_fd)
        observed_sha256 = digest.hexdigest()
        if expected_sha256 is not None and observed_sha256 != expected_sha256:
            raise OpenDDEExecutionSnapshotError(
                f"execution input digest mismatch for {source}: "
                f"expected {expected_sha256}, observed {observed_sha256}"
            )
        after_read = os.fstat(source_fd)
        try:
            path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
            visible_path_after = os.lstat(source)
        except OSError as exc:
            raise OpenDDEExecutionSnapshotError(
                f"execution input path changed after open: {source}"
            ) from exc
        immutable = destination is None
        if (
            not _same_identity(opened, after_read, immutable=immutable)
            or not _same_identity(path_before, path_after, immutable=immutable)
            or not _same_identity(opened, visible_path_after, immutable=immutable)
        ):
            raise OpenDDEExecutionSnapshotError(f"execution input path changed after open: {source}")
        if size != opened.st_size:
            raise OpenDDEExecutionSnapshotError(f"execution input size changed while measuring: {source}")
        if destination is not None:
            assert temporary is not None
            os.chmod(temporary, 0o444)
            try:
                os.link(temporary, destination)
            except FileExistsError as exc:
                raise OpenDDEExecutionSnapshotError(f"execution snapshot already exists: {destination}") from exc
            temporary.unlink()
            temporary = None
        return {
            "source_path": str(source),
            "snapshot_path": str(destination if destination is not None else source),
            "expected_sha256": expected_sha256,
            "observed_source": _identity(opened, observed_sha256, size),
            "verified_snapshot": {
                "sha256": observed_sha256,
                "bytes": size,
                "mode": stat.S_IMODE(destination.stat().st_mode if destination is not None else opened.st_mode),
            },
        }
    finally:
        os.close(source_fd)
        os.close(parent_fd)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _checkpoint_source(
    weights_root: Path, relative_value: object, *, sha256: str | None = None
) -> tuple[Path, PurePosixPath]:
    relative = _validate_v2_checkpoint_relative_path(relative_value)
    root = weights_root.resolve(strict=True)
    root_info = os.lstat(root)
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise OpenDDEExecutionSnapshotError("configured OpenDDE weights root is not a real directory")
    source = root.joinpath(*relative.parts).resolve(strict=True)
    try:
        source.relative_to(root)
    except ValueError as exc:
        if sha256 is None:
            raise OpenDDEExecutionSnapshotError("checkpoint escapes configured OpenDDE weights root") from exc
        from lib.portable_inputs import selected_weight_member
        try:
            source = selected_weight_member(weights_root, relative.as_posix(), sha256=sha256)
        except ValueError as authority_error:
            raise OpenDDEExecutionSnapshotError(
                "checkpoint escapes configured OpenDDE weights root or selected object identity"
            ) from authority_error
    return source, relative


def prepare_execution_snapshot(
    *,
    registry_path: Path,
    weights_root: Path,
    wrapper: Path,
    runtime_root: Path,
    receipt_path: Path,
) -> dict[str, Any]:
    registry = json.loads(_read_stable_bytes(registry_path).decode("utf-8"))
    if not isinstance(registry, Mapping):
        raise OpenDDEExecutionSnapshotError("OpenDDE runtime registry must be a JSON object")
    model_id = str(registry.get("model_id") or "").strip().lower()
    if "v1" in model_id or (model_id and model_id not in {"opendde_v2", "opendde"}):
        raise OpenDDEExecutionSnapshotError(
            f"OpenDDE v2-only policy rejected registry model_id {registry.get('model_id')!r}"
        )
    expected_checkpoint = registry.get("checkpoint_sha256")
    if not isinstance(expected_checkpoint, str) or len(expected_checkpoint) != 64:
        raise OpenDDEExecutionSnapshotError("registry checkpoint_sha256 is malformed")
    checkpoint_source, checkpoint_relative = _checkpoint_source(
        weights_root, registry.get("checkpoint_relative_path"), sha256=expected_checkpoint
    )
    root = runtime_root
    if root.exists() or root.is_symlink():
        raise OpenDDEExecutionSnapshotError("runtime snapshot root already exists")
    try:
        root.mkdir(parents=True)
    except FileExistsError as exc:
        raise OpenDDEExecutionSnapshotError("runtime snapshot root already exists") from exc

    wrapper_snapshot = root / "bms-wrapper" / "run_opendde_inference.py"
    checkpoint_receipt = snapshot_opened_file(
        source=checkpoint_source,
        destination=None,
        expected_sha256=expected_checkpoint,
        _resolved_source=True,
    )
    wrapper_receipt = snapshot_opened_file(
        source=wrapper,
        destination=wrapper_snapshot,
        expected_sha256=None,
    )
    checkpoint_receipt["source_path"] = checkpoint_relative.as_posix()
    checkpoint_receipt["snapshot_path"] = checkpoint_relative.as_posix()
    wrapper_receipt["source_path"] = wrapper.name
    wrapper_receipt["snapshot_path"] = "bms-wrapper/run_opendde_inference.py"
    receipt = {
        "schema_name": "cm_opendde_execution_snapshot",
        "schema_version": 1,
        "status": "verified_before_execution",
        "v2_only": True,
        "checkpoint_name": OPENDDE_V2_CHECKPOINT_NAME,
        "checkpoint_sha256": checkpoint_receipt["verified_snapshot"]["sha256"],
        "wrapper_sha256": wrapper_receipt["verified_snapshot"]["sha256"],
        "checkpoint": checkpoint_receipt,
        "wrapper": wrapper_receipt,
    }
    payload = _canonical_bytes(receipt)
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(
        receipt_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o444,
    )
    try:
        view = memoryview(payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short write while recording execution snapshot")
            view = view[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return receipt


def verify_execution_snapshot_receipt(
    receipt_path: Path, checkpoint: Path, wrapper: Path
) -> dict[str, Any]:
    """Verify both checkpoint and wrapper against the sealed pre-execution receipt."""

    raw = _read_stable_bytes(receipt_path)
    try:
        receipt = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OpenDDEExecutionSnapshotError("execution snapshot receipt is invalid JSON") from exc
    required = {
        "schema_name",
        "schema_version",
        "status",
        "v2_only",
        "checkpoint_name",
        "checkpoint_sha256",
        "wrapper_sha256",
        "checkpoint",
        "wrapper",
    }
    if (
        not isinstance(receipt, dict)
        or set(receipt) != required
        or receipt.get("schema_name") != "cm_opendde_execution_snapshot"
        or receipt.get("schema_version") != 1
        or receipt.get("status") != "verified_before_execution"
        or receipt.get("v2_only") is not True
        or receipt.get("checkpoint_name") != OPENDDE_V2_CHECKPOINT_NAME
    ):
        raise OpenDDEExecutionSnapshotError("execution snapshot receipt shape or v2-only status is invalid")
    for label, path, top_key in (
        ("checkpoint", checkpoint, "checkpoint_sha256"),
        ("wrapper", wrapper, "wrapper_sha256"),
    ):
        record = receipt.get(label)
        snapshot = record.get("verified_snapshot") if isinstance(record, Mapping) else None
        if not isinstance(snapshot, Mapping):
            raise OpenDDEExecutionSnapshotError(f"execution {label} receipt is malformed")
        if label == "checkpoint":
            _validate_v2_checkpoint_relative_path(record.get("source_path"))
            _validate_v2_checkpoint_relative_path(record.get("snapshot_path"))
        measured = snapshot_opened_file(
            source=path,
            destination=None,
            expected_sha256=snapshot.get("sha256"),
        )
        if (
            measured["verified_snapshot"]["sha256"] != snapshot.get("sha256")
            or measured["verified_snapshot"]["bytes"] != snapshot.get("bytes")
            or receipt.get(top_key) != snapshot.get("sha256")
        ):
            raise OpenDDEExecutionSnapshotError(
                f"executed {label} bytes differ from the pre-execution snapshot receipt"
            )
    return {
        "receipt": receipt,
        "receipt_sha256": hashlib.sha256(raw).hexdigest(),
        "receipt_bytes": len(raw),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-receipt", action="store_true")
    parser.add_argument("--registry", type=Path, default=None)
    parser.add_argument("--weights-root", type=Path, default=None)
    parser.add_argument("--checkpoint", type=Path, default=None)
    parser.add_argument("--wrapper", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, default=None)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.verify_receipt:
            if args.checkpoint is None:
                raise OpenDDEExecutionSnapshotError("--checkpoint is required with --verify-receipt")
            verify_execution_snapshot_receipt(args.receipt, args.checkpoint, args.wrapper)
            return
        if args.registry is None or args.weights_root is None or args.runtime_root is None:
            raise OpenDDEExecutionSnapshotError(
                "--registry, --weights-root, and --runtime-root are required"
            )
        prepare_execution_snapshot(
            registry_path=args.registry,
            weights_root=args.weights_root,
            wrapper=args.wrapper,
            runtime_root=args.runtime_root,
            receipt_path=args.receipt,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.exit(2, f"OpenDDE execution snapshot failed: {exc}\n")


if __name__ == "__main__":
    main()
