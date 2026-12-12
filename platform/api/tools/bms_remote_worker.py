#!/usr/bin/env python3
"""Durable execution-only worker used through the BMS SSH bridge."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import tempfile
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

STATUS_FILE = "status.json"
ENVELOPE_FILE = "execution-envelope.json"
RESULT_MANIFEST_FILE = "result-manifest.json"
CANCEL_REQUEST_FILE = "cancel-request.json"
SOURCE_VERIFIED_MARKER_FILE = ".bms-source-verified.json"
PRUNE_TARGET_DIRS = (
    "work",
    "results",
    "materialized",
    "pycache",
    "apptainer-cache",
    "msa-cache",
    "data",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise RuntimeError("manifest path escapes the bundle")
    return path


def atomic_json(path: Path, value: Any) -> Any:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name != STATUS_FILE:
        _write_atomic_json(path, value)
        return value
    # Every process publishing attempt status participates, including pollers.
    with path.with_suffix(path.suffix + ".lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if path.name == STATUS_FILE and path.is_file():
            current = load_json(path)
            if any(current.get(key) != value.get(key) for key in ("job_id", "attempt_id")):
                raise RuntimeError("Stale writer attempt identity mismatch")
            if current.get("state") in {"cancelled", "succeeded", "failed", "lost"}:
                return current
            if value.get("state") == "prepared":
                return current
            value = dict(value)
            for key in ("workflow_pid", "workflow_start_ticks", "supervisor_pid", "supervisor_start_ticks", "started_at", "boot_id"):
                if current.get(key) is not None and value.get(key) is None:
                    value[key] = current[key]
            if current.get("state") == "cancelling":
                value["state"] = "cancelled" if value.get("state") in {"succeeded", "failed", "lost", "cancelled"} else "cancelling"
        _write_atomic_json(path, value)
        return value


def _write_atomic_json(path: Path, value: Any) -> None:
    payload = canonical_bytes(value) + b"\n"
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"{path.name} must contain one JSON object")
    return value


def boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def attempt_writers(identity: dict[str, Any]) -> list[int]:
    """Fenced descendants; component markers retain scope across setsid/orphaning."""
    if not identity.get("boot_id"):
        raise RuntimeError("Attempt has no boot identity; quiescence is unknown")
    if identity["boot_id"] != boot_id():
        return []
    owner = identity.get("supervisor_pid")
    ticks = identity.get("supervisor_start_ticks")
    if type(owner) is not int or owner <= 0 or type(ticks) is not int or ticks <= 0:
        raise RuntimeError("Attempt start has no durable process owner")
    scope = identity.get("component_scope")
    if scope is not None and (set(scope) != {"BMS_COMPONENT_CONTEXT", "BMS_COMPONENT_JOB_ID", "BMS_COMPONENT_OUTPUT_DIR"}
                              or any(not isinstance(v, str) or not v for v in scope.values())):
        raise RuntimeError("Invalid component writer scope")
    rows = {}
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rsplit(")", 1)[1].split()
            if fields[0] not in {"Z", "X"}:
                rows[int(path.parent.name)] = (int(fields[1]), int(fields[3]), int(fields[19]))
        except (FileNotFoundError, ProcessLookupError):
            continue
    if owner in rows and rows[owner][2] != ticks:
        raise RuntimeError("Attempt process owner identity changed; refuse stale control")
    if scope is None and owner not in rows:
        raise RuntimeError("Attempt supervisor disappeared; writer quiescence is unknown")
    known = identity.setdefault("known_writers", {})
    owned = {pid for pid, start in known.items() if pid in rows and rows[pid][2] == start}
    if owner in rows:
        owned.add(owner)
    if scope is not None:
        markers = {f"{key}={value}".encode() for key, value in scope.items()}
        for pid, (_, _, start) in rows.items():
            # A task predating this native launch cannot be its descendant.
            if start < ticks:
                continue
            try:
                directory = Path(f"/proc/{pid}")
                if directory.stat().st_uid != os.getuid():
                    continue
                environment = set((directory / "environ").read_bytes().split(b"\0"))
                if markers <= environment and process_matches(pid, start):
                    owned.add(pid)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError:
                # Same UID is not ownership (other user namespaces can deny
                # environ). Proven/recorded descendants remain in owned below.
                continue
    while True:
        found = {pid for pid, (parent, session, _) in rows.items()
                 if parent in owned or (scope is None and session == owner)}
        if found <= owned:
            break
        owned.update(found)
    writers = sorted((owned & rows.keys()) - ({owner} if scope is None else set()))
    known.update({pid: rows[pid][2] for pid in writers})
    return writers


def _pidfd_call(name: str, *args: int) -> int:
    # Some standalone Python builds omit pidfd wrappers despite kernel support.
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    function = getattr(libc, name, None)
    if function is not None:
        result = function(*args)
    else:
        if os.uname().machine not in {"x86_64", "aarch64"}:
            raise RuntimeError("Race-safe writer signaling unavailable on this platform")
        number = {"pidfd_open": 434, "pidfd_send_signal": 424}[name]
        result = libc.syscall(ctypes.c_long(number), *(ctypes.c_long(arg) for arg in args))
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


def quiesce_writers(identity: dict[str, Any], timeout_seconds: float = 30.0) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        writers = attempt_writers(identity)
        if not writers:
            return True
        sig = signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL
        for pid in writers:
            ticks = identity["known_writers"][pid]
            try:
                # Bind the signal to this task, not a PID reusable after the check.
                fd = _pidfd_call("pidfd_open", pid, 0)
            except ProcessLookupError:
                continue
            try:
                if process_matches(pid, ticks):
                    _pidfd_call("pidfd_send_signal", fd, sig, 0, 0)
            except ProcessLookupError:
                pass
            finally:
                os.close(fd)
        if time.monotonic() >= deadline + 10.0:
            return False
        time.sleep(0.2)

def process_start_ticks(pid: int) -> int | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        return int(fields[19]) if fields[0] not in {"Z", "X"} else None
    except (FileNotFoundError, IndexError, OSError, ValueError):
        return None


def process_matches(pid: Any, expected_ticks: Any) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if isinstance(expected_ticks, bool) or not isinstance(expected_ticks, int) or expected_ticks <= 0:
        return False
    return process_start_ticks(pid) == expected_ticks


def envelope_path(attempt_dir: Path) -> Path:
    return attempt_dir / ENVELOPE_FILE


def status_path(attempt_dir: Path) -> Path:
    return attempt_dir / STATUS_FILE


def _load_verified_source_marker(
    bundle_root: Path,
    envelope: dict[str, Any],
) -> tuple[str | None, dict[str, dict[str, Any]] | None]:
    """Return (verified_archive_rel, member_stamps) when bundle/source is a CAS-verified symlink.

    Any missing, writable, mismatched, or corrupt marker degrades cleanly to
    (None, None) so verify_bundle falls back to full SHA-256 hashing of every
    source member without adding a refusal gate.
    """
    source_link = bundle_root / "source"
    if not source_link.is_symlink():
        return None, None
    expected_archive_sha = envelope.get("source_archive_sha256")
    if not isinstance(expected_archive_sha, str) or not expected_archive_sha:
        return None, None
    archive_records = [
        record
        for record in envelope.get("files", [])
        if isinstance(record, dict)
        and record.get("relative_path") in {"source/.bms-source.tar", "source/.bms-source.tar.gz"}
    ]
    if len(archive_records) != 1:
        return None, None
    archive_rec = archive_records[0]
    if archive_rec.get("sha256") != expected_archive_sha:
        return None, None
    try:
        source_dir = source_link.resolve(strict=True)
        if not source_dir.is_dir():
            return None, None
        marker_path = source_dir / SOURCE_VERIFIED_MARKER_FILE
        marker_stat = os.lstat(marker_path)
        if not stat.S_ISREG(marker_stat.st_mode) or (marker_stat.st_mode & 0o222):
            return None, None
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeError):
        return None, None
    if (
        not isinstance(marker, dict)
        or marker.get("schema") != "bms.source-verified.v1"
        or marker.get("archive_sha256") != expected_archive_sha
        or marker.get("archive_size_bytes") != archive_rec.get("size_bytes")
        or not isinstance(marker.get("members"), dict)
    ):
        return None, None
    archive_rel = safe_relative(str(archive_rec.get("relative_path") or ""))
    archive_path = bundle_root.joinpath(*archive_rel.parts)
    try:
        archive_stat = os.lstat(archive_path)
        if stat.S_ISLNK(archive_stat.st_mode) or not stat.S_ISREG(archive_stat.st_mode):
            return None, None
        if archive_stat.st_size != archive_rec.get("size_bytes"):
            return None, None
        if sha256_file(archive_path) != expected_archive_sha:
            return None, None
    except OSError:
        return None, None
    return archive_rel.as_posix(), marker["members"]


def verify_bundle(attempt_dir: Path) -> dict[str, Any]:
    envelope = load_json(envelope_path(attempt_dir))
    if envelope.get("schema") != "bms.remote-execution.v1":
        raise RuntimeError("unsupported execution envelope")
    if not isinstance(envelope.get("command"), list) or not envelope["command"]:
        raise RuntimeError("execution envelope has no command")
    bundle_root = attempt_dir / "bundle"
    verified_archive_rel, verified_source_members = _load_verified_source_marker(bundle_root, envelope)
    for record in envelope.get("files", []):
        if not isinstance(record, dict):
            raise RuntimeError("invalid file record")
        relative = safe_relative(str(record.get("relative_path") or ""))
        path = bundle_root.joinpath(*relative.parts)
        link_target = record.get("link_target")
        if link_target is not None:
            if not isinstance(link_target, str) or not path.is_symlink():
                raise RuntimeError(f"bundle symlink is missing: {relative}")
            actual_target = os.readlink(path)
            payload = actual_target.encode("utf-8")
            if actual_target != link_target or len(payload) != record.get("size_bytes"):
                raise RuntimeError(f"bundle symlink mismatch: {relative}")
            if hashlib.sha256(payload).hexdigest() != str(record.get("sha256") or ""):
                raise RuntimeError(f"bundle symlink hash mismatch: {relative}")
            resolved = path.resolve()
            runtime_root = (bundle_root / "runtime").resolve()
            if resolved != runtime_root and runtime_root not in resolved.parents:
                raise RuntimeError(f"bundle symlink escapes runtime: {relative}")
            continue
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            raise RuntimeError(f"bundle file is missing: {relative}") from None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise RuntimeError(f"bundle file is missing: {relative}")
        # New immutable directory views declare 0444/0555; retained envelopes
        # keep their original modes. Hardlink count is not file byte identity.
        mode = record.get("mode", 0o644)
        if type(mode) is not int or not 0 <= mode <= 0o777 or st.st_mode & 0o7777 != mode:
            raise RuntimeError(f"bundle file mode mismatch: {relative}")
        expected_size = record.get("size_bytes")
        expected_sha = str(record.get("sha256") or "")
        if st.st_size != expected_size:
            raise RuntimeError(f"bundle file hash mismatch: {relative}")
        rel_posix = relative.as_posix()
        if verified_archive_rel is not None and rel_posix == verified_archive_rel:
            continue
        if (
            verified_source_members is not None
            and record.get("role") == "source"
            and len(relative.parts) >= 2
            and relative.parts[0] == "source"
            and rel_posix not in {"source/.bms-source.tar", "source/.bms-source.tar.gz"}
        ):
            sub_rel = PurePosixPath(*relative.parts[1:]).as_posix()
            stamped = verified_source_members.get(sub_rel)
            if (
                isinstance(stamped, dict)
                and stamped.get("sha256") == expected_sha
                and stamped.get("size_bytes") == expected_size
                and stamped.get("mode") == mode
                and stamped.get("dev") == st.st_dev
                and stamped.get("ino") == st.st_ino
                and stamped.get("mtime_ns") == st.st_mtime_ns
                and stamped.get("ctime_ns") == st.st_ctime_ns
            ):
                continue
        if sha256_file(path) != expected_sha:
            raise RuntimeError(f"bundle file hash mismatch: {relative}")
    source_archives = [
        record
        for record in envelope.get("files", [])
        if isinstance(record, dict) and record.get("relative_path") in {"source/.bms-source.tar", "source/.bms-source.tar.gz"}
    ]
    if len(source_archives) != 1 or source_archives[0].get("sha256") != envelope.get("source_archive_sha256"):
        raise RuntimeError("source archive identity does not match the execution envelope")
    working_directory = Path(str(envelope.get("working_directory") or ""))
    output_directory = Path(str(envelope.get("output_directory") or ""))
    if not working_directory.is_absolute() or not output_directory.is_absolute():
        raise RuntimeError("execution paths must be absolute")
    if not working_directory.is_dir():
        raise RuntimeError("working directory is unavailable")
    output_directory.mkdir(parents=True, exist_ok=True)
    return envelope


def base_status(envelope: dict[str, Any], state: str) -> dict[str, Any]:
    return {
        "schema": "bms.remote-attempt-status.v1",
        "attempt_id": str(envelope["attempt_id"]),
        "job_id": str(envelope["job_id"]),
        "state": state,
        "boot_id": boot_id(),
        "quiescent": False,
        "supervisor_pid": None,
        "supervisor_start_ticks": None,
        "workflow_pid": None,
        "workflow_start_ticks": None,
        "exit_code": None,
        "started_at": None,
        "completed_at": None,
        "result_manifest_sha256": None,
        "error": None,
        "generation": 0,
        "native_output_directory": str(envelope["output_directory"]),
        "control_group": None,
    }


def prepare(attempt_dir: Path) -> dict[str, Any]:
    envelope = verify_bundle(attempt_dir)
    status = base_status(envelope, "prepared")
    return atomic_json(status_path(attempt_dir), status)


def start(attempt_dir: Path) -> dict[str, Any]:
    with (attempt_dir / "start.lock").open("a+b") as start_lock:
        fcntl.flock(start_lock.fileno(), fcntl.LOCK_EX)
        just_prepared = False
        if status_path(attempt_dir).is_file():
            current = status(attempt_dir)
        else:
            current = prepare(attempt_dir)
            just_prepared = True
        if current.get("state") in {"cancelled", "succeeded", "failed", "lost"}:
            return current
        if current.get("state") == "running":
            return current
        if current.get("state") != "prepared":
            return status(attempt_dir)
        if (attempt_dir / "launch-claim.json").exists():
            return current  # The previous spawn may have arrived; never replay.
        # A prepared receipt can survive a controller disconnect. Revalidate the
        # package before the idempotent start resumes it (skip redundant second
        # verify only when prepare() just verified it under this same start.lock).
        if not just_prepared:
            verify_bundle(attempt_dir)
        atomic_json(attempt_dir / "launch-claim.json", {
            "attempt_id": current["attempt_id"], "boot_id": boot_id(),
        })
        with (attempt_dir / "supervisor.log").open("ab", buffering=0) as supervisor_log:
            process = subprocess.Popen(
                [sys.executable, os.path.realpath(__file__), "supervise", "--attempt-dir", str(attempt_dir)],
                stdin=subprocess.DEVNULL,
                stdout=supervisor_log,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
            )
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            current = load_json(status_path(attempt_dir))
            if current.get("state") in {"cancelled", "succeeded", "failed", "lost"}:
                return current
            if (
                current.get("state") == "running"
                and current.get("supervisor_pid") == process.pid
                and isinstance(current.get("workflow_pid"), int)
            ):
                return current
            if process.poll() is not None:
                break
            time.sleep(0.1)
        current = load_json(status_path(attempt_dir))
        if current.get("state") in {"cancelled", "succeeded", "failed", "lost"}:
            return current
        raise RuntimeError("remote supervisor did not publish a durable launch receipt")


def build_result_manifest(attempt_dir: Path, envelope: dict[str, Any], exit_code: int,
                          *, generation: int = 0) -> dict[str, Any]:
    if type(generation) is not int or generation < 0:
        raise RuntimeError("Invalid shared root generation")
    output_root = Path(str(envelope["output_directory"]))
    artifacts: list[dict[str, Any]] = []
    existing_directories: set[str] = set()
    declared_directories: set[str] = set()
    for path in sorted(output_root.rglob("*")):
        if path.is_symlink():
            raise RuntimeError(f"result tree contains a symlink: {path.relative_to(output_root)}")
        if path.is_dir():
            existing_directories.add(path.relative_to(output_root).as_posix())
            continue
        if not path.is_file():
            continue
        if path.parent.name == ".bms-stage-receipts":
            # Declarations retain their native directory meaning, including empty
            # outputs. Only existing stage-declared directories enter the wire.
            payload = load_json(path)
            prefix = path.parent.parent.relative_to(output_root)
            for value in payload.get("outputs", []):
                relative = safe_relative(value)
                if value != relative.as_posix() or "\\" in value or "\x00" in value:
                    raise RuntimeError("unsafe declared result directory")
                declared_directories.add((prefix / relative).as_posix())
        if path == output_root / RESULT_MANIFEST_FILE:
            continue
        relative = path.relative_to(output_root).as_posix()
        artifacts.append(
            {
                "relative_path": relative,
                "size_bytes": path.stat().st_size,
                "sha256": sha256_file(path),
                "role": "log" if path.suffix in {".log", ".trace"} else "result",
            }
        )
    return {
        "schema": "bms.remote-result-manifest.v2",
        "directories": sorted(existing_directories & declared_directories),
        "generation": generation,
        "attempt_id": str(envelope["attempt_id"]),
        "job_id": str(envelope["job_id"]),
        "exit_code": int(exit_code),
        "completed_at": utc_now(),
        "artifacts": artifacts,
        "source_revision": str(envelope["source_revision"]),
        "source_tree": str(envelope["source_tree"]),
        "execution_envelope_sha256": sha256_file(envelope_path(attempt_dir)),
    }


def supervise(attempt_dir: Path) -> int:
    # Keep a sole owner through compilation, science, sealing and publication.
    with (attempt_dir / "supervisor.lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _supervise_owned(attempt_dir)


@contextmanager
def _launch_environment(envelope: dict):
    """Compile a continuation under the launch envelope's environment.

    The supervisor starts every generation in that environment (bound Nextflow executable, data and weight
    roots). The control commands run over a plain SSH shell that carries none of it, so a compile there could
    not even resolve the workflow launcher. Values are restored on exit.
    """
    values = dict(envelope.get("environment") or {})
    for key, value in values.items():
        if not isinstance(key, str) or not isinstance(value, str) or "\x00" in key + value:
            raise RuntimeError("execution environment is invalid")
    saved = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _place_paths(value: Any, path_map: dict) -> Any:
    """Rewrite absolute controller paths with the launch path map, exactly as the first launch rewrote its argv."""
    if isinstance(value, str):
        candidate = PurePosixPath(value)
        if not candidate.is_absolute() or ".." in candidate.parts:
            return value
        for local, remote in sorted(path_map.items(), key=lambda item: len(item[0]), reverse=True):
            try:
                relative = candidate.relative_to(PurePosixPath(local))
            except ValueError:
                continue
            return str(PurePosixPath(remote) / relative)
        return value
    if isinstance(value, dict):
        return {key: _place_paths(item, path_map) for key, item in value.items()}
    if isinstance(value, list):
        return [_place_paths(item, path_map) for item in value]
    return value


def _placed_checkpoint_context(envelope: dict, context: dict) -> dict:
    """The controller built this context in its own filesystem; compile the continuation in the worker's.

    Only the parent's native settings carry controller paths. Without placing them the continuation's output
    directory is the controller's, outside this attempt's artifact custody.
    """
    path_map = dict(envelope.get("path_map") or {})
    parent = dict(context["parent"], params=_place_paths(context["parent"].get("params") or {}, path_map))
    return dict(context, parent=parent)


def _component_checkpoint_runtime(envelope: dict):
    """Use only the launch-bound source/context, not SSH shell configuration."""
    value = (envelope.get("environment") or {}).get("BMS_COMPONENT_CONTEXT")
    if value is None:
        return None
    path = Path(value)
    if not path.is_absolute() or path.is_symlink():
        raise RuntimeError("Checkpoint context must be absolute and symlink-free")
    records = [record for record in envelope.get("files", [])
               if record.get("relative_path") == "inputs/component-context.json"]
    if (len(records) != 1 or path.stat().st_size != records[0].get("size_bytes")
            or sha256_file(path) != records[0].get("sha256")):
        raise RuntimeError("Checkpoint context differs from source-bound launch input")
    context = load_json(path)
    if (context.get("attempt_id") != envelope.get("attempt_id")
            or context.get("root_job_id") != envelope.get("job_id")
            or Path(context["artifact_root"]).resolve() != Path(envelope["output_directory"]).resolve()):
        raise RuntimeError("Checkpoint context does not match immutable attempt")
    source = Path(context["working_directory"])
    if not source.is_absolute() or source.resolve() != Path(envelope["working_directory"]).resolve():
        raise RuntimeError("Checkpoint source must match launch-bound source")
    sys.path.insert(0, str(source))
    sys.path.insert(0, str(source / "platform" / "api"))
    from scripts.lib import component_adapter
    if hasattr(component_adapter, "runtime_from_context"):
        return component_adapter.runtime_from_context(context)
    # The launch-bound adapter may predate parsed-context support.
    return component_adapter.runtime_from_environment(path)


def external_service_control(attempt_dir: Path, *, attempt_id: str, expected_boot_id: str,
                             lease_id: str, plan_sha256: str, request_id: str | None = None,
                             manifest_sha256: str | None = None) -> dict:
    """Read/accept declared service data under the original running owner fence."""
    with (attempt_dir / 'start.lock').open('a+b') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        current = status(attempt_dir)
        if (current.get('attempt_id') != attempt_id or current.get('boot_id') != expected_boot_id
                or expected_boot_id != boot_id() or current.get('state') != 'running'
                or (attempt_dir / CANCEL_REQUEST_FILE).exists()):
            raise RuntimeError('External service attempt/boot/running authority conflicts')
        runtime = _component_checkpoint_runtime(load_json(envelope_path(attempt_dir)))
        if runtime is None or runtime.lease_id != lease_id or runtime.plan_sha256 != plan_sha256:
            raise RuntimeError('External service lease/plan authority conflicts')
        if request_id is not None:
            if manifest_sha256 is None:
                runtime.fail_external_service(request_id)
                return dict(request_id=request_id, result=runtime.external_service(request_id)['result'])
            from services.model_msa_handoff import accept_generated_msa
            result = accept_generated_msa(runtime, request_id, manifest_sha256)
            return dict(request_id=request_id, result=result)
        return dict(requests=runtime.pending_external_services(), artifact_root=str(runtime.artifact_root))


def checkpoint_control(attempt_dir: Path, *, attempt_id: str, expected_boot_id: str,
                       lease_id: str, checkpoint_id: str, checkpoint_sha256: str,
                       decision: dict, continuation_lease_id: str, resource_admission: dict | None = None,
                       operation_id: str | None = None, observe_only: bool = False) -> dict:
    """Replay one explicit decision across ledger/status/spawn crash boundaries."""
    if not operation_id:
        raise RuntimeError("Checkpoint durable operation identity required")
    binding = dict(operation_id=operation_id, attempt_id=attempt_id, boot_id=expected_boot_id,
        original_lease_id=lease_id, checkpoint_id=checkpoint_id, checkpoint_sha256=checkpoint_sha256,
        decision=decision, continuation_lease_id=continuation_lease_id, resource_admission=resource_admission)
    with (attempt_dir / "start.lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        envelope = load_json(envelope_path(attempt_dir))
        current = status(attempt_dir, envelope=envelope, include_activity=False)
        if (current.get("attempt_id") != attempt_id or current.get("boot_id") != expected_boot_id
                or expected_boot_id != boot_id()):
            raise RuntimeError("Checkpoint attempt/boot authority conflicts")
        runtime = _component_checkpoint_runtime(envelope)
        if runtime is None or runtime.lease_id != lease_id:
            raise RuntimeError("Checkpoint lease authority conflicts")
        operation = runtime.checkpoint_operation(operation_id)
        if operation is not None and operation['binding'] != binding:
            raise RuntimeError("Checkpoint immutable operation binding conflicts")
        if observe_only or (operation is not None and operation['state'] == 'rejected'):
            return dict(operation=operation, worker_status=current)
        if (attempt_dir / CANCEL_REQUEST_FILE).exists():
            raise RuntimeError("Cancelled attempt cannot continue")
        if operation is None:
            if current.get('state') != 'awaiting_input' or not current.get('quiescent'):
                raise RuntimeError("Checkpoint quiescence authority conflicts")
            checkpoint = runtime.checkpoint_status(checkpoint_id)
            if checkpoint["checkpoint_sha256"] != checkpoint_sha256:
                raise RuntimeError("Checkpoint artifact-set binding conflicts")
            context = runtime.context
            from services.nextflow import (compile_component_checkpoint_continuation,
                component_checkpoint_parent_snapshot, component_checkpoint_resources)
            try:
                with _launch_environment(envelope):
                    invocation = compile_component_checkpoint_continuation(
                        _placed_checkpoint_context(envelope, context), checkpoint, decision)
                runtime.resume_checkpoint(checkpoint_id, checkpoint_sha256=checkpoint_sha256,
                    decision=decision, actor="jobs.resume", boot_id=expected_boot_id,
                    invocation=invocation, continuation_lease_id=continuation_lease_id,
                    parent_snapshot=component_checkpoint_parent_snapshot(invocation, context),
                    resources=component_checkpoint_resources(invocation, context, resource_admission),
                    operation_binding=binding)
            except ValueError as exc:
                operation = runtime.reject_checkpoint_operation(binding, str(exc))
                return dict(operation=operation, worker_status=current)
            operation = runtime.checkpoint_operation(operation_id)
        edge, generation = operation['edge'], operation['generation']
        if current.get('generation', 0) == generation:
            if current.get('continuation_lease_id') != continuation_lease_id:
                raise RuntimeError('Checkpoint continuation generation conflicts')
            if current.get('state') != 'prepared' or current.get('supervisor_pid') is not None:
                return dict(operation=operation, worker_status=current)
        else:
            if (current.get('generation', 0) != generation - 1
                    or current.get('state') != 'awaiting_input' or not current.get('quiescent')):
                raise RuntimeError('Checkpoint predecessor generation conflicts')
            with status_path(attempt_dir).with_suffix(".json.lock").open("a+b") as status_lock:
                fcntl.flock(status_lock.fileno(), fcntl.LOCK_EX)
                latest = load_json(status_path(attempt_dir))
                if latest != current or (attempt_dir / CANCEL_REQUEST_FILE).exists():
                    raise RuntimeError("Checkpoint status changed during continuation authorization")
                latest.update(state="prepared", supervisor_pid=None, supervisor_start_ticks=None,
                    workflow_pid=None, workflow_start_ticks=None, quiescent=False, checkpoints=[],
                    continuation_lease_id=continuation_lease_id, exit_code=None, completed_at=None,
                    started_at=None, result_manifest_sha256=None, error=None, control_group=None,
                    diagnostic_offsets=None, generation=generation, plan_sha256=edge['plan_sha256'],
                    native_output_directory=edge['parent_snapshot']['output_dir'])
                _write_atomic_json(status_path(attempt_dir), latest)
        atomic_json(attempt_dir / ("checkpoint-launch-" + hashlib.sha256(operation_id.encode()).hexdigest() + ".json"), binding)
        # A claimed but not spawned command may be replayed. The existing
        # supervisor.lock plus prepared/no-PID check serializes actual execution;
        # a delayed duplicate supervisor cannot start a second root generation.
        with (attempt_dir / "supervisor.log").open("ab", buffering=0) as log:
            subprocess.Popen([sys.executable, os.path.realpath(__file__), "supervise", "--attempt-dir", str(attempt_dir)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True, start_new_session=True)
        return dict(operation=operation, worker_status=load_json(status_path(attempt_dir)))


def component_retry_control(attempt_dir: Path, *, attempt_id: str, expected_boot_id: str,
                            lease_id: str, component_id: str, operation_id: str,
                            actor: str, failure_code: str | None = None,
                            continuation_lease_id: str | None = None,
                            resource_admission: dict | None = None, observe_only: bool = False) -> dict:
    """Authorize/replay one shared retry edge without replaying an uncertain spawn."""
    with (attempt_dir / "start.lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        current = status(attempt_dir)
        if (current.get("attempt_id") != attempt_id or current.get("boot_id") != expected_boot_id
                or expected_boot_id != boot_id()):
            raise RuntimeError("Retry attempt/boot authority conflicts")
        envelope = load_json(envelope_path(attempt_dir))
        runtime = _component_checkpoint_runtime(envelope)
        if runtime is None or runtime.lease_id != lease_id:
            raise RuntimeError("Retry original lease authority conflicts")
        # A transport replay must observe the original edge before compiling or
        # considering a second reservation. Its generation may already be running.
        edge = runtime.retry_status(operation_id)
        if edge is not None and (edge["component_id"] != component_id or edge["actor"] != actor):
            raise RuntimeError("Retry operation identity conflicts")
        if observe_only:
            return {"retry": edge, "worker_status": current}
        if not isinstance(resource_admission, dict) or not continuation_lease_id or not failure_code:
            raise RuntimeError("Retry requires continuation lease and resource admission")
        if edge is not None and edge["continuation_lease_id"] != continuation_lease_id:
            raise RuntimeError("Retry continuation lease conflicts")
        claim = attempt_dir / ("retry-launch-" + hashlib.sha256(operation_id.encode()).hexdigest() + ".json")
        if claim.exists():
            if edge is None or load_json(claim) != {"operation_id": operation_id,
                    "attempt_id": attempt_id, "boot_id": expected_boot_id,
                    "continuation_lease_id": continuation_lease_id}:
                raise RuntimeError("Retry launch claim conflicts")
            return {**edge, "worker_status": current}
        eligible = (current.get("state") == "failed" or
                    (current.get("state") == "succeeded" and runtime.request(component_id).optional_md_analysis))
        if (not eligible or not current.get("quiescent")) and not (
                edge is not None and current.get("state") == "prepared"
                and current.get("continuation_lease_id") == continuation_lease_id
                and current.get("supervisor_pid") is None):
            raise RuntimeError("Retry requires a quiescent failed predecessor or successful optional MD analysis root")
        if (attempt_dir / CANCEL_REQUEST_FILE).exists():
            raise RuntimeError("Cancelled attempt cannot retry")
        if edge is None:
            verify_bundle(attempt_dir)
        from scripts.lib.component_adapter import retry_component_workflow
        with _launch_environment(envelope):
            edge = retry_component_workflow(Path(envelope["environment"]["BMS_COMPONENT_CONTEXT"]),
                component_id=component_id, operation_id=operation_id, failure_code=failure_code,
                actor=actor, boot_id=expected_boot_id, continuation_lease_id=continuation_lease_id,
                resources=resource_admission)
        output = Path(edge["parent_snapshot"]["output_dir"]).resolve()
        original = Path(envelope["output_directory"]).resolve()
        if output == original or not output.is_relative_to(original):
            raise RuntimeError("Retry output must be a distinct contained generation")
        with status_path(attempt_dir).with_suffix(".json.lock").open("a+b") as status_lock:
            fcntl.flock(status_lock.fileno(), fcntl.LOCK_EX)
            latest = load_json(status_path(attempt_dir))
            if latest != current or (attempt_dir / CANCEL_REQUEST_FILE).exists():
                raise RuntimeError("Retry status changed during authorization")
            latest.update(state="prepared", supervisor_pid=None, supervisor_start_ticks=None,
                workflow_pid=None, workflow_start_ticks=None, quiescent=False, checkpoints=[],
                continuation_lease_id=continuation_lease_id, exit_code=None, completed_at=None,
                started_at=None, result_manifest_sha256=None, error=None, control_group=None,
                diagnostic_offsets=None, generation=edge["generation"], plan_sha256=edge["plan_sha256"],
                native_output_directory=str(output))
            _write_atomic_json(status_path(attempt_dir), latest)
        atomic_json(claim, dict(operation_id=operation_id, attempt_id=attempt_id,
            boot_id=expected_boot_id, continuation_lease_id=continuation_lease_id))
        # Claim precedes spawn: any ambiguity retains ownership; never duplicate science.
        with (attempt_dir / "supervisor.log").open("ab", buffering=0) as log:
            subprocess.Popen([sys.executable, os.path.realpath(__file__), "supervise", "--attempt-dir", str(attempt_dir)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True, start_new_session=True)
        return {**edge, "worker_status": status(attempt_dir)}


def md_production_control(attempt_dir: Path, *, attempt_id: str, expected_boot_id: str,
                          lease_id: str, operation_id: str, resume: bool = False,
                          pause_operation_id: str | None = None,
                          continuation_lease_id: str | None = None,
                          resources: dict | None = None, checkpoints: dict | None = None) -> dict:
    """Existing attempt command receiver for production stop and continuation."""
    with (attempt_dir / 'start.lock').open('a+b') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        envelope = load_json(envelope_path(attempt_dir))
        current = status(attempt_dir, envelope=envelope, include_activity=False)
        if (current['attempt_id'] != attempt_id or current['boot_id'] != expected_boot_id
                or expected_boot_id != boot_id()):
            raise RuntimeError('MD control attempt/boot conflicts')
        runtime = _component_checkpoint_runtime(envelope)
        if runtime is None or runtime.lease_id != lease_id:
            raise RuntimeError('MD control original lease conflicts')
        if not resume:
            runtime.request_md_pause(operation_id, boot_id=expected_boot_id)
            state = runtime.root_state()
            if state.get('state') == 'paused' and state.get('quiescent'):
                projection = runtime.publish_projection()
                raw = projection.read_bytes()
                state = dict(state, component_projection=dict(
                    relative_path=projection.relative_to(runtime.artifact_root).as_posix(),
                    sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw)))
            return state
        claim = attempt_dir / ('md-resume-launch-' + hashlib.sha256(operation_id.encode()).hexdigest() + '.json')
        binding = dict(operation_id=operation_id, attempt_id=attempt_id,
                       boot_id=expected_boot_id, continuation_lease_id=continuation_lease_id)
        if claim.exists():
            state = runtime.root_state()
            edge = state.get('continuation_edge', {})
            if (load_json(claim) != binding or edge.get('pause_operation_id') != pause_operation_id
                    or edge.get('resources') != resources
                    or (checkpoints is not None and edge.get('md_resume') != checkpoints)):
                raise RuntimeError('MD continuation launch identity conflicts')
            return state
        if current.get('state') != 'paused' or not current.get('quiescent'):
            raise RuntimeError('MD continuation requires paused worker ownership')
        if (attempt_dir / CANCEL_REQUEST_FILE).exists():
            raise RuntimeError('Cancelled attempt cannot continue')
        from scripts.lib.component_adapter import resume_md_workflow
        with _launch_environment(envelope):
            state = resume_md_workflow(Path(envelope['environment']['BMS_COMPONENT_CONTEXT']),
                operation_id=operation_id, pause_operation_id=pause_operation_id,
                boot_id=expected_boot_id, continuation_lease_id=continuation_lease_id,
                resources=resources, checkpoints=checkpoints)
        edge = state['continuation_edge']
        with status_path(attempt_dir).with_suffix('.json.lock').open('a+b') as status_lock:
            fcntl.flock(status_lock.fileno(), fcntl.LOCK_EX)
            latest = load_json(status_path(attempt_dir))
            if latest != current or (attempt_dir / CANCEL_REQUEST_FILE).exists():
                raise RuntimeError('MD continuation status changed during authorization')
            latest.update(state='prepared', supervisor_pid=None, supervisor_start_ticks=None,
                workflow_pid=None, workflow_start_ticks=None, quiescent=False,
                continuation_lease_id=continuation_lease_id, exit_code=None, completed_at=None,
                started_at=None, result_manifest_sha256=None, error=None, control_group=None,
                diagnostic_offsets=None, generation=state['generation'], plan_sha256=edge['plan_sha256'],
                native_output_directory=edge['parent_snapshot']['output_dir'])
            _write_atomic_json(status_path(attempt_dir), latest)
        atomic_json(claim, binding)
        with (attempt_dir / 'supervisor.log').open('ab', buffering=0) as log:
            subprocess.Popen([sys.executable, os.path.realpath(__file__), 'supervise', '--attempt-dir', str(attempt_dir)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True, start_new_session=True)
        return state


def _generation_envelope(envelope: dict, runtime: Any) -> dict:
    """Project native output only; transport retains the whole attempt root."""
    root = runtime.root_state() if runtime is not None else None
    edge = (root or {}).get("continuation_edge")
    if not edge:
        return dict(envelope)
    output = Path(edge["parent_snapshot"]["output_dir"]).resolve()
    original = Path(envelope["output_directory"]).resolve()
    if not output.is_relative_to(original):
        raise RuntimeError("Continuation output escapes original artifact custody")
    return {**envelope, "output_directory": str(output)}


def _source_helpers(envelope: dict) -> None:
    source = Path(envelope["working_directory"])
    if not source.is_absolute() or not source.is_dir():
        raise RuntimeError("Launch-bound source is unavailable")
    sys.path.insert(0, str(source))
    sys.path.insert(0, str(source / "platform" / "api"))


def _publish_diagnostic_bytes(attempt_dir: Path, destination: Path, payload: bytes) -> None:
    """Publish a complete inode without replacing sealed bytes; retry-safe."""
    fd, name = tempfile.mkstemp(prefix="diagnostic-", suffix=".tmp", dir=attempt_dir)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if destination.is_symlink() or destination.read_bytes() != payload:
                raise RuntimeError("Previously published diagnostic conflicts")
        directory_fd = os.open(destination.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def _publish_root_diagnostics(attempt_dir: Path, envelope: dict, environment: dict,
                              offsets: dict[str, int], *, recovery: bool = False) -> None:
    from scripts.lib.native_diagnostics import redact_text
    destination = Path(envelope["output_directory"]) / "_remote"
    if recovery:
        destination /= "recovery"
    destination.mkdir(parents=True, exist_ok=True)
    if any(path.is_symlink() for path in (destination, *destination.parents)):
        raise RuntimeError("Diagnostic destination is a symlink")
    for source, name in ((attempt_dir / "nextflow.log", "nextflow.log"),
                         (attempt_dir / "supervisor.log", "supervisor.log"),
                         (Path(envelope["working_directory"]) / ".nextflow.log", "nextflow-internal.log"),
                         (Path(envelope["working_directory"]) / "component-root.log", "component-root.log")):
        if recovery and name not in {"nextflow.log", "supervisor.log"}:
            continue
        if source.is_symlink():
            raise RuntimeError("Named diagnostic source is a symlink")
        if not source.is_file():
            continue
        if name == "nextflow-internal.log" and source.stat().st_mtime_ns == offsets.get("internal_mtime_ns"):
            continue  # No current-generation native launch wrote this file.
        with source.open("rb") as raw:
            raw.seek(offsets.get(name, 0))
            text = redact_text(raw.read().decode("utf-8", errors="replace"), environment=environment)
        # Recovery must survive interruption without retaining a partial final
        # file. Existing normal-supervisor exclusive publication is unchanged.
        if recovery:
            _publish_diagnostic_bytes(attempt_dir, destination / name, text.encode("utf-8"))
        else:
            with (destination / name).open("x", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())


def _supervise_owned(attempt_dir: Path) -> int:
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise RuntimeError("Cannot establish attempt child-subreaper ownership")
    envelope = load_json(envelope_path(attempt_dir))
    current = load_json(status_path(attempt_dir))
    if current.get("state") not in {"prepared", "cancelling"}:
        raise RuntimeError("remote attempt is not prepared for launch")
    if (
        str(current.get("attempt_id")) != str(envelope.get("attempt_id"))
        or str(current.get("job_id")) != str(envelope.get("job_id"))
    ):
        raise RuntimeError("prepared status does not match the execution envelope")
    if current.get("supervisor_pid") is not None:
        raise RuntimeError("Prior supervisor identity exists; launch cannot be replayed")
    if current.get("boot_id") != boot_id():
        raise RuntimeError("Attempt belongs to a prior boot; explicit recovery required")
    current.update(
        {
            "state": "cancelling" if (attempt_dir / CANCEL_REQUEST_FILE).exists() else "running",
            "supervisor_pid": os.getpid(),
            "supervisor_start_ticks": process_start_ticks(os.getpid()),
            "started_at": current.get("started_at") or utc_now(),
        }
    )
    atomic_json(status_path(attempt_dir), current)
    environment = os.environ.copy()
    log_path = attempt_dir / "nextflow.log"
    exit_code = 1
    error: str | None = None
    monitor = None
    diagnostic_offsets: dict[str, int] = {}
    publication_envelope = dict(envelope)
    try:
        if current.get("continuation_lease_id"):
            for source, name in ((attempt_dir / "nextflow.log", "nextflow.log"),
                                 (attempt_dir / "supervisor.log", "supervisor.log"),
                                 (Path(envelope["working_directory"]) / "component-root.log", "component-root.log")):
                if source.is_symlink():
                    raise RuntimeError("Named diagnostic source is a symlink")
                if source.is_file():
                    diagnostic_offsets[name] = source.stat().st_size
        internal_log = Path(envelope["working_directory"]) / ".nextflow.log"
        if internal_log.is_file():
            diagnostic_offsets["internal_mtime_ns"] = internal_log.stat().st_mtime_ns
        _source_helpers(envelope)
        runtime = _component_checkpoint_runtime(envelope)
        publication_envelope = _generation_envelope(envelope, runtime)
        Path(publication_envelope["output_directory"]).mkdir(parents=True, exist_ok=True)
        if (Path(publication_envelope["output_directory"]) / RESULT_MANIFEST_FILE).exists():
            raise RuntimeError("Refuse to relaunch into a sealed result generation")
        latest = load_json(status_path(attempt_dir))
        latest["diagnostic_offsets"] = diagnostic_offsets
        latest["native_output_directory"] = publication_envelope["output_directory"]
        latest["plan_sha256"] = runtime.context['plan_sha256'] if runtime is not None else None
        latest["generation"] = ((runtime.root_state() or {}).get("generation", 0) if runtime is not None else 0)
        if type(latest["generation"]) is not int or latest["generation"] < 0:
            raise RuntimeError("Invalid shared root generation")
        atomic_json(status_path(attempt_dir), latest)
        for key, value in dict(envelope.get("environment") or {}).items():
            if not isinstance(key, str) or not isinstance(value, str) or "\x00" in key + value:
                raise RuntimeError("execution environment is invalid")
            environment[key] = value
        secret_path = attempt_dir / "secret-env.json"
        if secret_path.exists():
            mode = stat.S_IMODE(secret_path.stat().st_mode)
            if mode & 0o077:
                raise RuntimeError("attempt secret environment permissions are unsafe")
            secret_environment = load_json(secret_path)
            if not isinstance(secret_environment, dict):
                raise RuntimeError("attempt secret environment is invalid")
            for key, value in secret_environment.items():
                if not isinstance(key, str) or not isinstance(value, str) or "\x00" in key + value:
                    raise RuntimeError("attempt secret environment is invalid")
                environment[key] = value
            secret_path.unlink()
        # Remote workflow metadata is envelope-owned, never worker-shell or
        # legacy secret-file authority. No BMS callback connectivity is needed.
        environment.update({
            "BMS_REMOTE_EXECUTION": "1",
            "BMS_REMOTE_ATTEMPT_ID": str(envelope["attempt_id"]),
            "BMS_REMOTE_JOB_ID": str(envelope["job_id"]),
            "BMS_REMOTE_OUTPUT_ROOT": str(publication_envelope["output_directory"]),
        })
        trusted_environment = envelope.get("environment") or {}
        resident_env_keys = (
            "BMS_RESIDENT_SERVE_ENABLED",
            "BMS_RESIDENT_SERVE_DIR",
            "BMS_RESIDENT_SERVE_CONTAINER_DIR",
            "BMS_RESIDENT_SERVE_POOL_ROOT",
            "BMS_RESIDENT_SERVE_FAMILY",
            "BMS_RESIDENT_SERVE_BUNDLE",
            "BMS_RESIDENT_SERVE_NO_FP8",
            "BMS_RESIDENT_SERVE_POOL_KEY",
            "BMS_RESIDENT_SERVE_IDLE_TTL_SECONDS",
        )
        forwarded_keys = (
            "BMS_COMPONENT_CONTEXT",
            "APPTAINERENV_BMS_COMPONENT_CONTEXT",
            "BMS_PORTABLE_INPUT_BINDINGS",
            "APPTAINERENV_BMS_PORTABLE_INPUT_BINDINGS",
            *resident_env_keys,
            *(f"APPTAINERENV_{k}" for k in resident_env_keys),
            *(f"SINGULARITYENV_{k}" for k in resident_env_keys),
        )
        for key in forwarded_keys:
            if key in trusted_environment:
                environment[key] = trusted_environment[key]
            else:
                environment.pop(key, None)
        for key in ("API_BASE_URL", "BMS_REMOTE_API_BASE_URL", "BMS_STAGE_REPORT_TOKEN"):
            environment.pop(key, None)
        if runtime is not None:
            environment["BMS_TARGET_RESOURCES"] = json.dumps(runtime.context["resources"], sort_keys=True)
        if (attempt_dir / CANCEL_REQUEST_FILE).exists():
            exit_code = -15
        else:
            observation = envelope.get("resource_monitor")
            edge = (runtime.root_state() or {}).get("continuation_edge") if runtime is not None else None
            if edge is not None:
                observation = (edge.get("resources") or {}).get("resource_monitor")
            try:
                if observation is not None:
                    if not isinstance(observation, dict) or set(observation) != {"params", "execution"}:
                        raise RuntimeError("Resource monitor envelope is invalid")
                    from services.resource_usage_evidence import WorkflowResourceMonitor, remote_resource_execution_owner
                    params = observation["params"]
                    execution = dict(observation["execution"])
                    if set(execution) != {"generation", "attempt", "attempt_id"}:
                        raise RuntimeError("Resource execution must contain parent-issued identities only")
                    handoff = params.get("_global_resource_admission", {})
                    if (execution.get("attempt_id") != envelope["attempt_id"]
                            or any(handoff.get(key) != envelope[key] for key in ("source_revision", "source_tree"))):
                        raise RuntimeError("Resource observation source/attempt conflicts")
                    owner = remote_resource_execution_owner()
                    execution.update(owner)
                    latest = load_json(status_path(attempt_dir))
                    if any(latest.get(key) != owner[key] for key in ("boot_id", "supervisor_pid", "supervisor_start_ticks")):
                        raise RuntimeError("Resource observer differs from durable supervisor")
                    latest["control_group"] = owner["control_group"]
                    atomic_json(status_path(attempt_dir), latest)
                    monitor = WorkflowResourceMonitor.from_remote_execution(job_id=str(envelope["job_id"]),
                        params=params, execution=execution,
                        checkpoint_path=attempt_dir / "resource-observation.json")
                    monitor.start()
            except Exception:
                # Admission and process ownership are independently enforced;
                # invalid/unavailable observations are never accepted as evidence.
                if monitor is not None:
                    with suppress(Exception):
                        monitor.stop_sampling()
                monitor = None
            with log_path.open("ab", buffering=0) as log:
                process = subprocess.Popen(
                    [str(value) for value in envelope["command"]],
                    cwd=str(envelope["working_directory"]),
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    close_fds=True,
                    start_new_session=False,
                )
                latest = load_json(status_path(attempt_dir))
                latest.update(
                    {
                        "workflow_pid": process.pid,
                        "workflow_start_ticks": process_start_ticks(process.pid),
                    }
                )
                if (attempt_dir / CANCEL_REQUEST_FILE).exists():
                    latest["state"] = "cancelling"
                atomic_json(status_path(attempt_dir), latest)
                while process.poll() is None:
                    if (attempt_dir / CANCEL_REQUEST_FILE).exists():
                        if monitor is not None:
                            with suppress(Exception):
                                monitor.stop_sampling()
                        if not quiesce_writers(load_json(status_path(attempt_dir))):
                            raise RuntimeError("Cancellation writers remain active")
                    time.sleep(0.2)
                exit_code = int(process.wait())
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"[:4000]
        exit_code = 1
    # A returned root process does not prove its descendants stopped.
    if monitor is not None:
        with suppress(Exception):
            monitor.stop_sampling()
    if not quiesce_writers(load_json(status_path(attempt_dir))):
        raise RuntimeError("Attempt writers did not quiesce; retain ownership")
    while True:
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                break
        except ChildProcessError:
            break
    resource_receipt = None
    if monitor is not None:
        try:
            resource_receipt = monitor.finish(outcome=("cancelled" if (attempt_dir / CANCEL_REQUEST_FILE).exists()
                else "completed" if exit_code == 0 else "failed"))
            if resource_receipt.get("complete") is not True:
                resource_receipt = None
        except Exception:
            resource_receipt = None
    # Review is durable logical pause, not a successful result package. Keep
    # all existing process/boot and descendant quiescence fences above intact.
    if not (attempt_dir / CANCEL_REQUEST_FILE).exists():
        try:
            runtime = _component_checkpoint_runtime(envelope)
            if runtime is not None:
                from scripts.open_stage_gate import component_checkpoint_projection
                checkpoints = component_checkpoint_projection(runtime)
                root_state = runtime.root_state() or {}
                if root_state.get('state') == 'paused' and root_state.get('md_pause'):
                    latest = load_json(status_path(attempt_dir))
                    latest.update(state='paused', quiescent=True, exit_code=exit_code,
                                  result_manifest_sha256=None, error=None)
                    atomic_json(status_path(attempt_dir), latest)
                    return 0
                if checkpoints:
                    if root_state.get("state") != "paused":
                        raise RuntimeError("Pending checkpoint has no durable paused root")
                    latest = load_json(status_path(attempt_dir))
                    latest.update(state="awaiting_input", quiescent=True, exit_code=exit_code,
                                  checkpoints=checkpoints, result_manifest_sha256=None, error=None)
                    atomic_json(status_path(attempt_dir), latest)
                    return 0
        except Exception as exc:
            error = f"Checkpoint integrity: {type(exc).__name__}: {exc}"[:4000]
            exit_code = 1
    manifest_sha: str | None = None
    try:
        output_manifest = Path(envelope["output_directory"]) / RESULT_MANIFEST_FILE
        # The root manifest is the current transport index, not a native science
        # file. Preserve its exact previous bytes before advancing that pointer.
        if output_manifest.exists():
            if publication_envelope["output_directory"] == envelope["output_directory"]:
                raise RuntimeError("Refuse to rewrite a sealed native generation")
            if output_manifest.is_symlink():
                raise RuntimeError("Current result manifest is a symlink")
            previous = output_manifest.read_bytes()
            archive = output_manifest.parent / "_remote" / "result-manifests"
            if any(path.is_symlink() for path in (archive, *archive.parents)):
                raise RuntimeError("Previous manifest archive contains a symlink")
            archive.mkdir(parents=True, exist_ok=True)
            archived = archive / (hashlib.sha256(previous).hexdigest() + ".json")
            if archived.exists():
                if archived.read_bytes() != previous:
                    raise RuntimeError("Previous manifest archive conflicts")
            else:
                with archived.open("xb") as handle:
                    handle.write(previous)
                    handle.flush()
                    os.fsync(handle.fileno())
        if resource_receipt is not None:
            receipt_path = Path(publication_envelope["output_directory"]) / ".bms-resource-usage.json"
            created = False
            try:
                encoded = canonical_bytes(resource_receipt) + b"\n"
                with receipt_path.open("xb") as handle:
                    created = True
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
            except (OSError, TypeError, ValueError):
                if created:
                    with suppress(OSError):
                        receipt_path.unlink()
        _publish_root_diagnostics(attempt_dir, publication_envelope, environment, diagnostic_offsets)
        manifest = build_result_manifest(attempt_dir, envelope, exit_code,
            generation=load_json(status_path(attempt_dir))["generation"])
        atomic_json(output_manifest, manifest)
        manifest_sha = sha256_file(output_manifest)
    except Exception as exc:
        manifest_error = f"{type(exc).__name__}: {exc}"[:4000]
        error = f"{error}; {manifest_error}"[:4000] if error else manifest_error
        exit_code = 1
    if error is not None:
        try:
            from scripts.lib.native_diagnostics import redact_text
            error = redact_text(error, environment=environment)
        except Exception:
            error = "Worker failed; source-bound diagnostic filtering unavailable"
    latest = load_json(status_path(attempt_dir))
    cancellation_requested = (
        (attempt_dir / CANCEL_REQUEST_FILE).exists()
        or latest.get("state") in {"cancelling", "cancelled"}
    )
    terminal_state = "cancelled" if cancellation_requested else ("succeeded" if exit_code == 0 else "failed")
    latest.update(
        {
            "state": terminal_state,
            "quiescent": True,
            "exit_code": exit_code,
            "completed_at": utc_now(),
            "result_manifest_sha256": manifest_sha,
            "error": error,
        }
    )
    atomic_json(status_path(attempt_dir), latest)
    return exit_code


def workflow_activity(attempt_dir: Path, identity: dict[str, Any], *,
                      envelope: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Bounded advisory stage metadata; never scientific output or completion proof."""
    import re
    import stat
    from datetime import datetime, timezone

    try:
        envelope = envelope if envelope is not None else load_json(envelope_path(attempt_dir))
        declared = envelope.get('output_directory')
        if not isinstance(declared, str) or not Path(declared).is_absolute():
            return None
        transport_root = Path(declared).resolve()
        root = Path(identity.get('native_output_directory') or declared)
        if not root.is_absolute() or not root.resolve().is_relative_to(transport_root):
            return None
    except (OSError, ValueError, TypeError, RuntimeError):
        return None
    directory = root / '.bms-stage-receipts'
    if any(path.is_symlink() for path in (directory, *directory.parents)):
        return None
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    latest = None
    states = {'start': 'started', 'complete': 'completed', 'failed': 'failed'}
    try:
        names = os.listdir(directory_fd)
        if len(names) > 1024:
            return None
        for name in names:
            if not name.endswith('.json'):
                continue
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                        continue
                    payload = json.loads(os.read(fd, 65537))
                finally:
                    os.close(fd)
                if (not isinstance(payload, dict)
                        or set(payload) != {'schema', 'job_id', 'attempt_id', 'stage', 'status', 'outputs'}
                        or payload['schema'] != 'bms.remote-stage-receipt.v1'
                        or payload['job_id'] != identity.get('job_id')
                        or payload['attempt_id'] != identity.get('attempt_id')
                        or not isinstance(payload['stage'], str)
                        or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}', payload['stage'])
                        or payload['status'] not in states
                        or not isinstance(payload['outputs'], list)):
                    continue
                expected = payload['stage'] + ('.start.json' if payload['status'] == 'start' else '.terminal.json')
                if name != expected:
                    continue
                record = {'stage': payload['stage'], 'state': states[payload['status']],
                          'updated_at': datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()}
                key = (info.st_mtime_ns, name)
                if latest is None or key > latest[0]:
                    latest = (key, record)
            except (OSError, ValueError, TypeError):
                continue
    finally:
        os.close(directory_fd)
    return latest[1] if latest else None


def _recover_terminal_manifest(attempt_dir: Path, envelope: dict, value: dict) -> None:
    """Status-lock owner only: seal/adopt diagnostics, never restart science.

    A caller must retain positive durable quiescence, not infer it from PID
    absence. The supervisor lock also excludes a publisher finishing its exit.
    Failures propagate so controllers cannot consume a premature unsealed terminal.
    """
    with (attempt_dir / "supervisor.lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if envelope.get("schema") != "bms.remote-execution.v1":
            raise RuntimeError("Diagnostic recovery requires a valid execution envelope")
        for key in ("job_id", "attempt_id", "source_revision", "source_tree"):
            if not isinstance(envelope.get(key), str) or not envelope[key]:
                raise RuntimeError("Diagnostic recovery identity is incomplete")
        generation = value.get("generation", 0)
        if type(generation) is not int or generation < 0:
            raise RuntimeError("Invalid shared root generation")
        output = Path(envelope["output_directory"])
        native = Path(value.get("native_output_directory") or output)
        if (not output.is_absolute() or not native.is_absolute()
                or not native.resolve().is_relative_to(output.resolve())
                or any(p.is_symlink() for p in (native, *native.parents))):
            raise RuntimeError("Diagnostic recovery output escapes artifact custody")
        exit_code = value.get("exit_code")
        if exit_code is None:
            exit_code = -15 if value["state"] == "cancelled" else 1
        if type(exit_code) is not int:
            raise RuntimeError("Invalid terminal exit code")
        expected = {key: envelope[key] for key in ("job_id", "attempt_id", "source_revision", "source_tree")}
        expected.update(execution_envelope_sha256=sha256_file(envelope_path(attempt_dir)))
        manifest_path = output / RESULT_MANIFEST_FILE
        if manifest_path.is_symlink():
            raise RuntimeError("Current result manifest is a symlink")
        manifest = load_json(manifest_path) if manifest_path.exists() else None
        if manifest is not None:
            if any(manifest.get(k) != v for k, v in expected.items()):
                raise RuntimeError("Diagnostic manifest identity mismatch")
            if manifest.get("generation") == generation:
                if manifest.get("exit_code") != exit_code:
                    raise RuntimeError("Diagnostic manifest terminal identity mismatch")
                # Publication can outlive its status write. Verify before adopting;
                # never rebuild or silently bless changed sealed artifact bytes.
                actual = build_result_manifest(attempt_dir, envelope, exit_code, generation=generation)
                if (set(manifest) != set(actual) or manifest.get("schema") != actual["schema"]
                        or manifest.get("artifacts") != actual["artifacts"]):
                    raise RuntimeError("Recovered diagnostic artifact integrity mismatch")
                value.update(exit_code=exit_code, result_manifest_sha256=sha256_file(manifest_path))
                return
            if (type(manifest.get("generation")) is not int
                    or manifest["generation"] >= generation or native == output):
                raise RuntimeError("Refuse to replace a sealed native generation")
            archive = output / "_remote" / "result-manifests"
            if any(p.is_symlink() for p in (archive, *archive.parents)):
                raise RuntimeError("Previous manifest archive contains a symlink")
            archive.mkdir(parents=True, exist_ok=True)
            _publish_diagnostic_bytes(attempt_dir, archive / (sha256_file(manifest_path) + ".json"),
                                      manifest_path.read_bytes())
        _source_helpers(envelope)
        # Only attempt-owned named logs: shared working-directory logs have no
        # surviving generation offset after owner loss and must not be swept.
        _publish_root_diagnostics(attempt_dir, {**envelope, "output_directory": str(native)},
                                  {**os.environ, **dict(envelope.get("environment") or {})}, {}, recovery=True)
        manifest = build_result_manifest(attempt_dir, envelope, exit_code, generation=generation)
        atomic_json(manifest_path, manifest)
        value.update(exit_code=exit_code, result_manifest_sha256=sha256_file(manifest_path))


def status(attempt_dir: Path, *, include_activity: bool = True, envelope: dict | None = None) -> dict[str, Any]:
    # The start command can die after claiming but before spawning. If neither
    # the command nor a supervisor owns its kernel lock, no future spawn can
    # arrive: fail the attempt instead of retaining its lease indefinitely.
    if (attempt_dir / "launch-claim.json").is_file():
        snapshot = load_json(status_path(attempt_dir))
        if (snapshot.get("state") == "prepared" and not snapshot.get("continuation_lease_id")
                and snapshot.get("boot_id") == boot_id()):
            with (attempt_dir / "start.lock").open("a+b") as start_lock:
                try:
                    fcntl.flock(start_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    with (attempt_dir / "supervisor.lock").open("a+b") as supervisor_lock:
                        try:
                            fcntl.flock(supervisor_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            pass
                        else:
                            with status_path(attempt_dir).with_suffix(".json.lock").open("a+b") as status_lock:
                                fcntl.flock(status_lock.fileno(), fcntl.LOCK_EX)
                                current = load_json(status_path(attempt_dir))
                                if (current.get("state") == "prepared" and not current.get("continuation_lease_id")
                                        and current.get("boot_id") == boot_id()):
                                    cancelled = (attempt_dir / CANCEL_REQUEST_FILE).exists()
                                    current.update(state="cancelled" if cancelled else "failed", quiescent=True,
                                        completed_at=utc_now(), exit_code=-15 if cancelled else 1,
                                        error=None if cancelled else "Start command died before supervisor ownership")
                                    _write_atomic_json(status_path(attempt_dir), current)
    with status_path(attempt_dir).with_suffix(".json.lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        value = load_json(status_path(attempt_dir))
        previous = dict(value)
        if envelope is None:
            envelope = load_json(envelope_path(attempt_dir))
        if any(value.get(key) != envelope.get(key) for key in ("job_id", "attempt_id")):
            raise RuntimeError("Attempt status identity mismatch")
        if value.get("boot_id") is not None and (not isinstance(value["boot_id"], str) or not value["boot_id"]):
            raise RuntimeError("Attempt boot identity is invalid")
        rebooted = bool(value.get("boot_id") and value["boot_id"] != boot_id())
        cancellation_requested = (attempt_dir / CANCEL_REQUEST_FILE).exists()
        supervisor_alive = (not rebooted and process_matches(
            value.get("supervisor_pid"), value.get("supervisor_start_ticks")))
        if value.get("state") not in {"cancelled", "succeeded", "failed", "lost"}:
            if rebooted:
                value.update(state="lost", quiescent=True, completed_at=utc_now(),
                             error="Worker rebooted; explicit supported recovery required")
            elif cancellation_requested and value.get("state") in {"awaiting_input", "paused"}:
                # The former subreaper sealed the pause after joining every writer.
                # Keep that proof; absence of a supervisor alone is insufficient.
                runtime = _component_checkpoint_runtime(envelope)
                root = runtime.root_state() if runtime is not None else None
                if (runtime is not None and value.get("quiescent") and not supervisor_alive
                        and not process_matches(value.get("workflow_pid"), value.get("workflow_start_ticks"))
                        and root and root["state"] in {"paused", "resume_ready"} and root.get("quiescent")
                        and root.get("boot_id") == value.get("boot_id")):
                    runtime.request_cancel()
                    value.update(state="cancelled", quiescent=True, completed_at=utc_now(), exit_code=-15)
                else:
                    value.update(quiescent=False, error="Paused cancellation awaits durable writer quiescence")
            elif cancellation_requested and value.get('state') == 'prepared' and value.get('continuation_lease_id'):
                runtime = _component_checkpoint_runtime(envelope)
                root = runtime.root_state() if runtime is not None else None
                edge = (root or {}).get('continuation_edge') or {}
                if (root and root['state'] == 'resume_ready' and root.get('quiescent')
                        and root.get('boot_id') == value.get('boot_id')
                        and root.get('generation') == value.get('generation')
                        and edge.get('continuation_lease_id') == value['continuation_lease_id']
                        and value.get('supervisor_pid') is None and value.get('workflow_pid') is None):
                    runtime.request_cancel()
                    value.update(state='cancelled', quiescent=True, completed_at=utc_now(), exit_code=-15)
            elif cancellation_requested and value.get("state") == "prepared" and not (attempt_dir / "launch-claim.json").exists():
                value.update(state="cancelled", quiescent=True, completed_at=utc_now(), exit_code=-15)
            elif value.get("state") in {"running", "cancelling"} and not supervisor_alive:
                # Orphans may have escaped their session before owner death.
                # No same-boot absence inference grants release authority.
                value.update(state="lost", quiescent=False, completed_at=utc_now(),
                             error="Attempt supervisor disappeared; writer quiescence is unknown")
            elif cancellation_requested:
                value["state"] = "cancelling"
        elif rebooted and not value.get("quiescent"):
            value["quiescent"] = True
        if value != previous:
            _write_atomic_json(status_path(attempt_dir), value)
        if (value.get("state") in {"failed", "lost", "cancelled"}
                and value.get("quiescent") is True and not supervisor_alive
                and not value.get("result_manifest_sha256")):
            try:
                _recover_terminal_manifest(attempt_dir, envelope, value)
            except Exception:
                if value.get("started_at") is not None:
                    raise  # Never hide missing or damaged results after science starts.
                # No run or result writers existed; a diagnostic failure must not
                # retain the worker lease for a dead prestart attempt.
            else:
                _write_atomic_json(status_path(attempt_dir), value)
        # Even terminal publication is not permission to race the publisher.
        if supervisor_alive:
            value["quiescent"] = False
        value.pop('activity', None)
        if include_activity and value.get('state') in {'running', 'cancelling'}:
            activity = workflow_activity(attempt_dir, value, envelope=envelope)
            if activity is not None:
                value['activity'] = activity
        return value


def cancel(attempt_dir: Path, timeout_seconds: float) -> dict[str, Any]:
    # Serialize durable intent with the entire start handoff, not just status.
    with (attempt_dir / "start.lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        value = status(attempt_dir)
        if value.get("state") in {"cancelled", "succeeded", "failed", "lost"} and value.get("quiescent"):
            return value
        atomic_json(attempt_dir / CANCEL_REQUEST_FILE, {
            "requested_at": utc_now(), "attempt_id": value["attempt_id"],
            "boot_id": value.get("boot_id"),
        })
    # The subreaper is the sole stop/join/seal authority. Never kill its process
    # group from an SSH poller: doing so kills the diagnostic publisher too.
    deadline = time.monotonic() + max(1.0, timeout_seconds) + 10.0
    while time.monotonic() < deadline:
        current = status(attempt_dir)
        if current.get("state") in {"cancelled", "succeeded", "failed", "lost"}:
            if current.get("quiescent") or current.get("state") == "lost":
                return current
        time.sleep(0.2)
    return status(attempt_dir)



def _live_attempt_env_writers(
    *,
    attempt_id: str,
    job_id: str,
    min_start_ticks: int | None = None,
    component_context: str | None = None,
) -> list[int]:
    """Scan same-UID live processes for any lingering attempt environment markers."""
    self_pid = os.getpid()
    uid = os.getuid()
    required = {f"BMS_REMOTE_ATTEMPT_ID={attempt_id}".encode("utf-8")}
    if job_id:
        required.add(f"BMS_REMOTE_JOB_ID={job_id}".encode("utf-8"))
    component_marker = (
        f"BMS_COMPONENT_CONTEXT={component_context}".encode("utf-8")
        if component_context
        else None
    )
    found: list[int] = []
    for stat_file in Path("/proc").glob("[0-9]*/stat"):
        try:
            pid = int(stat_file.parent.name)
            if pid == self_pid:
                continue
            fields = stat_file.read_text(encoding="utf-8").rsplit(")", 1)[1].split()
            if fields[0] in {"Z", "X"}:
                continue
            start = int(fields[19])
            if isinstance(min_start_ticks, int) and min_start_ticks > 0 and start < min_start_ticks:
                continue
            proc_dir = stat_file.parent
            if proc_dir.stat().st_uid != uid:
                continue
            env_entries = set((proc_dir / "environ").read_bytes().split(b"\0"))
            matched = (required <= env_entries) or (
                component_marker is not None and component_marker in env_entries
            )
            if matched and process_matches(pid, start):
                found.append(pid)
        except (FileNotFoundError, IndexError, OSError, ProcessLookupError, ValueError):
            continue
    return sorted(found)


def _write_atomic_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def _measure_and_remove_target(entry: Path, seen_inodes: set[tuple[int, int]]) -> int:
    """Measure regular-file bytes and remove one direct child without following symlinks."""
    if entry.is_symlink():
        entry.unlink()
        return 0
    if not entry.is_dir():
        st = os.lstat(entry)
        reclaimed = 0
        if stat.S_ISREG(st.st_mode):
            inode_key = (st.st_dev, st.st_ino)
            if inode_key not in seen_inodes:
                seen_inodes.add(inode_key)
                reclaimed = st.st_size
        entry.unlink()
        return reclaimed
    with suppress(OSError):
        os.chmod(entry, stat.S_IMODE(os.lstat(entry).st_mode) | 0o700)
    reclaimed = 0
    for dirpath, dirnames, filenames in os.walk(entry, topdown=True, followlinks=False):
        if os.path.islink(dirpath):
            continue
        with suppress(OSError):
            os.chmod(dirpath, stat.S_IMODE(os.lstat(dirpath).st_mode) | 0o700)
        for dirname in dirnames:
            sub = os.path.join(dirpath, dirname)
            if not os.path.islink(sub):
                with suppress(OSError):
                    os.chmod(sub, stat.S_IMODE(os.lstat(sub).st_mode) | 0o700)
        for filename in filenames:
            fpath = os.path.join(dirpath, filename)
            try:
                st = os.lstat(fpath)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                inode_key = (st.st_dev, st.st_ino)
                if inode_key not in seen_inodes:
                    seen_inodes.add(inode_key)
                    reclaimed += st.st_size
    shutil.rmtree(entry)
    return reclaimed


def prune_attempt(
    attempt_dir: Path,
    *,
    attempt_id: str,
    expected_manifest_sha256: str,
) -> dict[str, Any]:
    """Fenced post-ingestion pruning of heavy attempt subdirectories only."""
    if (
        not isinstance(attempt_id, str)
        or not attempt_id
        or "/" in attempt_id
        or "\x00" in attempt_id
        or attempt_id in {".", ".."}
    ):
        return {"pruned": False, "reason": "invalid_attempt_id"}
    if not isinstance(expected_manifest_sha256, str) or not expected_manifest_sha256.strip():
        return {"pruned": False, "reason": "missing_expected_manifest_sha256"}
    expected_sha = expected_manifest_sha256.strip()

    raw_dir = Path(attempt_dir)
    if any(part == ".." for part in raw_dir.parts):
        return {"pruned": False, "reason": "path_traversal"}
    if raw_dir.is_symlink():
        return {"pruned": False, "reason": "attempt_dir_is_symlink"}
    if raw_dir.parent.is_symlink():
        return {"pruned": False, "reason": "attempt_parent_is_symlink"}
    if not raw_dir.is_dir():
        return {"pruned": False, "reason": "attempt_dir_unavailable"}
    resolved = raw_dir.resolve()
    if raw_dir.name != attempt_id or resolved.name != attempt_id:
        return {"pruned": False, "reason": "attempt_id_path_mismatch"}
    if raw_dir.parent.name != "attempts" or resolved.parent.name != "attempts":
        return {"pruned": False, "reason": "invalid_attempt_parent"}

    s_path = status_path(resolved)
    e_path = envelope_path(resolved)
    if s_path.is_symlink() or not s_path.is_file() or e_path.is_symlink() or not e_path.is_file():
        return {"pruned": False, "reason": "missing_control_files"}

    with (resolved / "supervisor.lock").open("a+b") as supervisor_lock:
        try:
            fcntl.flock(supervisor_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"pruned": False, "reason": "active_writers"}
        with s_path.with_suffix(".json.lock").open("a+b") as status_lock:
            fcntl.flock(status_lock.fileno(), fcntl.LOCK_EX)
            try:
                current = load_json(s_path)
                envelope = load_json(e_path)
            except (OSError, ValueError, RuntimeError):
                return {"pruned": False, "reason": "invalid_control_files"}

            if envelope.get("attempt_id") != attempt_id or current.get("attempt_id") != attempt_id:
                return {"pruned": False, "reason": "attempt_id_mismatch"}
            if not envelope.get("job_id") or current.get("job_id") != envelope.get("job_id"):
                return {"pruned": False, "reason": "job_id_mismatch"}
            if current.get("state") != "succeeded" or current.get("exit_code") != 0:
                return {"pruned": False, "reason": "attempt_not_succeeded"}
            if current.get("quiescent") is not True:
                return {"pruned": False, "reason": "attempt_not_quiescent"}
            actual_manifest_sha = current.get("result_manifest_sha256")
            if (
                not isinstance(actual_manifest_sha, str)
                or not actual_manifest_sha
                or actual_manifest_sha != expected_sha
            ):
                return {"pruned": False, "reason": "manifest_sha256_mismatch"}

            existing_targets = [
                name
                for name in PRUNE_TARGET_DIRS
                if (resolved / name).exists() or (resolved / name).is_symlink()
            ]
            if current.get("pruned_at") and not existing_targets:
                return {
                    "pruned": False,
                    "already_pruned": True,
                    "attempt_id": attempt_id,
                    "reclaimed_bytes": 0,
                    "pruned_at": current["pruned_at"],
                }

            current_boot_id = current.get("boot_id")
            if not isinstance(current_boot_id, str) or not current_boot_id:
                return {"pruned": False, "reason": "missing_boot_id"}
            rebooted = current_boot_id != boot_id()
            if not rebooted:
                if process_matches(current.get("supervisor_pid"), current.get("supervisor_start_ticks")):
                    return {"pruned": False, "reason": "active_writers"}
                if process_matches(current.get("workflow_pid"), current.get("workflow_start_ticks")):
                    return {"pruned": False, "reason": "active_writers"}

            identity = {
                "boot_id": current_boot_id,
                "supervisor_pid": current.get("supervisor_pid"),
                "supervisor_start_ticks": current.get("supervisor_start_ticks"),
                "control_group": current.get("control_group"),
                "attempt_id": attempt_id,
            }
            try:
                writers = attempt_writers(identity)
            except RuntimeError as exc:
                if str(exc) in {
                    "Attempt supervisor disappeared; writer quiescence is unknown",
                    "Attempt process owner identity changed; refuse stale control",
                }:
                    env_map = envelope.get("environment")
                    env_dict = env_map if isinstance(env_map, dict) else {}
                    ticks = current.get("supervisor_start_ticks")
                    ctx = env_dict.get("BMS_COMPONENT_CONTEXT")
                    writers = _live_attempt_env_writers(
                        attempt_id=attempt_id,
                        job_id=str(envelope.get("job_id") or ""),
                        min_start_ticks=ticks if isinstance(ticks, int) else None,
                        component_context=ctx if isinstance(ctx, str) else None,
                    )
                else:
                    return {"pruned": False, "reason": "quiescence_unknown"}
            if writers:
                return {"pruned": False, "reason": "active_writers"}

            # Retain a verified copy of result-manifest.json at attempt root before deleting results/.
            root_manifest = resolved / RESULT_MANIFEST_FILE
            results_dir = resolved / "results"
            results_manifest = results_dir / RESULT_MANIFEST_FILE
            if (
                not root_manifest.exists()
                and not root_manifest.is_symlink()
                and not results_dir.is_symlink()
                and not results_manifest.is_symlink()
                and results_manifest.is_file()
            ):
                try:
                    raw_manifest = results_manifest.read_bytes()
                    if (
                        len(raw_manifest) <= 4 * 1024 * 1024
                        and hashlib.sha256(raw_manifest).hexdigest() == expected_sha
                    ):
                        _write_atomic_bytes(root_manifest, raw_manifest)
                except OSError:
                    pass

            reclaimed_bytes = 0
            removed: list[str] = []
            seen_inodes: set[tuple[int, int]] = set()
            for name in PRUNE_TARGET_DIRS:
                target_path = resolved / name
                if not target_path.exists() and not target_path.is_symlink():
                    continue
                reclaimed_bytes += _measure_and_remove_target(target_path, seen_inodes)
                removed.append(name)

            pruned_at = utc_now()
            updated = dict(current)
            updated["pruned_at"] = pruned_at
            prior_reclaimed = current.get("reclaimed_bytes")
            prior_int = prior_reclaimed if isinstance(prior_reclaimed, int) and not isinstance(prior_reclaimed, bool) else 0
            updated["reclaimed_bytes"] = prior_int + reclaimed_bytes
            _write_atomic_json(s_path, updated)
            return {
                "pruned": True,
                "attempt_id": attempt_id,
                "reclaimed_bytes": reclaimed_bytes,
                "pruned_at": pruned_at,
                "removed": removed,
            }


def _resolve_resident_pool_root(pool_root: str | Path | None, remote_root: str | Path | None = None) -> Path:
    if pool_root:
        return Path(pool_root).expanduser().resolve()
    base = remote_root or os.environ.get("BMS_REMOTE_ROOT")
    if base:
        return (Path(base).expanduser().resolve() / "resident-serve").resolve()
    raise RuntimeError("Either --pool-root or --remote-root is required for resident-serve commands")


def _load_resident_pool_module(source_root: str | Path | None = None):
    import importlib.util

    candidates: list[Path] = []
    if source_root:
        candidates.append(Path(source_root).expanduser().resolve() / "scripts" / "lib" / "cf_resident_pool.py")
    env_home = os.environ.get("BMS_HOME")
    if env_home:
        candidates.append(Path(env_home).expanduser().resolve() / "scripts" / "lib" / "cf_resident_pool.py")
    here = Path(__file__).resolve()
    # Repo checkout: platform/api/tools/bms_remote_worker.py -> parents[3]
    if len(here.parents) >= 4:
        candidates.append(here.parents[3] / "scripts" / "lib" / "cf_resident_pool.py")
    # Critical runtime layout: <release>/runner/bms_remote_worker.py -> <release>/lib/scripts/lib
    if len(here.parents) >= 2:
        candidates.append(here.parent.parent / "lib" / "scripts" / "lib" / "cf_resident_pool.py")

    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("_bms_cf_resident_pool", str(cand))
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
                return mod
    return None


def _fallback_list_resident_servers(pool_root: Path) -> list[dict[str, Any]]:
    if not pool_root.is_dir():
        return []
    now = time.time()
    rows: list[dict[str, Any]] = []
    for child in sorted(pool_root.iterdir()):
        if not child.is_dir():
            continue
        sp = child / "state.json"
        if not sp.is_file():
            continue
        try:
            state = load_json(sp)
        except Exception:
            continue
        pid = state.get("pid")
        ticks = state.get("start_ticks")
        spool_dir = Path(str(state.get("spool_dir") or (child / "spool")))
        alive = (
            state.get("status") == "ready"
            and spool_dir.is_dir()
            and not (spool_dir / ".evicting").exists()
            and process_matches(pid, ticks)
        )
        last_act = float(state.get("last_activity_epoch") or 0.0)
        lease_exp = float(state.get("lease_expires_at") or 0.0)
        idle_ttl = float(state.get("idle_ttl_seconds") or 45.0)
        eff_exp = max(lease_exp, last_act + idle_ttl) if last_act > 0 else lease_exp
        rec = dict(state)
        rec["alive"] = alive
        rec["idle_seconds"] = max(0.0, now - last_act) if last_act > 0 else 0.0
        rec["lease_remaining_seconds"] = max(0.0, eff_exp - now)
        rows.append(rec)
    return rows


def _fallback_evict_one_server(
    pool_root: Path,
    pool_key: str,
    *,
    timeout_seconds: float = 10.0,
    reason: str = "evicted",
) -> dict[str, Any]:
    server_dir = pool_root / pool_key
    if not server_dir.is_dir():
        return {"evicted": False, "pool_key": pool_key, "was_alive": False, "graceful": True, "reason": "not_found"}
    with (server_dir / "server.lock").open("a+b") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        sp = server_dir / "state.json"
        state = load_json(sp) if sp.is_file() else {}
        spool_dir = Path(str(state.get("spool_dir") or (server_dir / "spool")))
        pid = state.get("pid")
        pgid = state.get("pgid") or pid
        ticks = state.get("start_ticks")
        was_alive = process_matches(pid, ticks)
        graceful = True
        if spool_dir.is_dir():
            with suppress(OSError):
                _write_atomic_bytes(spool_dir / ".evicting", f"{reason}\n".encode("utf-8"))
        if was_alive:
            with suppress(OSError):
                _write_atomic_bytes(spool_dir / "quit.job", b"quit\n")
            deadline = time.monotonic() + min(max(0.25, float(timeout_seconds)), 5.0)
            while time.monotonic() < deadline and process_matches(pid, ticks):
                time.sleep(0.02)
            if process_matches(pid, ticks):
                graceful = False
                for sig, wait_s in ((signal.SIGTERM, max(0.5, float(timeout_seconds) / 2.0)), (signal.SIGKILL, 2.0)):
                    if isinstance(pgid, int) and pgid > 0:
                        with suppress(OSError):
                            os.killpg(pgid, sig)
                    sig_deadline = time.monotonic() + wait_s
                    while time.monotonic() < sig_deadline and process_matches(pid, ticks):
                        time.sleep(0.02)
                    if not process_matches(pid, ticks):
                        break
        wd_pid = state.get("watchdog_pid")
        wd_ticks = state.get("watchdog_start_ticks")
        if isinstance(wd_pid, int) and wd_pid > 0 and process_matches(wd_pid, wd_ticks):
            with suppress(OSError):
                os.kill(wd_pid, signal.SIGTERM)
        for name in ("quit.tmp", "quit.job", "quit.done", "quit.log", ".evicting", ".last_activity"):
            with suppress(OSError):
                (spool_dir / name).unlink(missing_ok=True)
        shutil.rmtree(spool_dir / "jobs", ignore_errors=True)
        with suppress(OSError):
            sp.unlink(missing_ok=True)
        return {
            "evicted": True,
            "pool_key": pool_key,
            "pid": pid,
            "was_alive": was_alive,
            "graceful": graceful,
            "reason": reason,
        }


def resident_serve_status(
    pool_root: Path,
    *,
    source_root: str | Path | None = None,
    prune_dead: bool = False,
) -> dict[str, Any]:
    root = pool_root.expanduser().resolve()
    mod = _load_resident_pool_module(source_root)
    if mod is not None:
        servers = mod.list_servers(root, prune_dead=prune_dead)
    else:
        servers = _fallback_list_resident_servers(root)
        if prune_dead:
            for row in list(servers):
                if not row.get("alive"):
                    _fallback_evict_one_server(root, str(row.get("pool_key") or ""), timeout_seconds=2.0, reason="prune_dead")
            servers = _fallback_list_resident_servers(root)
    return {"pool_root": str(root), "servers": servers}


def resident_serve_ensure(
    pool_root: Path,
    *,
    family: str,
    weights_bundle_id: str,
    container_digest: str,
    gpu_id: str,
    slot_index: int = 0,
    no_fp8: bool = False,
    container_image: str | None = None,
    weights_root: str | None = None,
    protenix_weights_root: str | None = None,
    jit_cache_root: str | None = None,
    container_backend: str | None = None,
    container_executable: str | None = None,
    runtime_image_store: str | None = None,
    container_work_root: str | None = None,
    udocker_bin: str | None = None,
    idle_ttl_seconds: float = 45.0,
    startup_timeout: float = 180.0,
    source_root: str | Path | None = None,
    server_cmd: list[str] | None = None,
    start_watchdog: bool = True,
) -> dict[str, Any]:
    root = pool_root.expanduser().resolve()
    mod = _load_resident_pool_module(source_root)
    if mod is None:
        raise RuntimeError("cf_resident_pool module unavailable on worker; pass --source-root")
    spec = mod.ResidentServerSpec(
        family=family,
        weights_bundle_id=weights_bundle_id,
        container_digest=container_digest,
        gpu_id=gpu_id,
        slot_index=slot_index,
        no_fp8=no_fp8,
    )
    proc_env = os.environ.copy()
    if runtime_image_store:
        proc_env["BMS_RUNTIME_IMAGE_STORE"] = str(runtime_image_store)
    if container_work_root:
        proc_env["BMS_CONTAINER_WORK_ROOT"] = str(container_work_root)
    if udocker_bin:
        proc_env["BMS_UDOCKER"] = str(udocker_bin)
    if weights_root:
        proc_env.setdefault("BMS_SHARED_WEIGHTS_ROOT", str(Path(weights_root).parent))

    if server_cmd is not None:
        cmd_arg: Any = list(server_cmd)
    else:
        if not container_image or not weights_root:
            raise RuntimeError("resident-serve-ensure requires --container-image and --weights-root (or --server-cmd-json)")
        exe = container_executable
        if not exe:
            backend = (container_backend or os.environ.get("BMS_CONTAINER_BACKEND") or "").strip().lower()
            if backend == "udocker":
                here_bin = Path(__file__).resolve().parent.parent / "bin" / "bms-container"
                exe = str(here_bin) if here_bin.is_file() else (shutil.which("bms-container") or "bms-container")
            else:
                exe = shutil.which("apptainer") or shutil.which("singularity") or "apptainer"

        def _make_cmd(serve_dir: str) -> list[str]:
            return mod.build_container_resident_server_cmd(
                container_executable=str(exe),
                container_image=container_image,
                family=spec.family,
                weights_bundle_id=spec.weights_bundle_id,
                weights_root=weights_root,
                pool_root=root,
                serve_dir=serve_dir,
                gpu_id=spec.gpu_id,
                no_fp8=spec.no_fp8,
                jit_cache_root=jit_cache_root,
                protenix_weights_root=protenix_weights_root,
            )

        cmd_arg = _make_cmd

    return mod.ensure_resident_server(
        root,
        spec,
        cmd_arg,
        env=proc_env,
        startup_timeout=float(startup_timeout),
        idle_ttl_seconds=float(idle_ttl_seconds),
        evict_incompatible_on_gpu=True,
        start_watchdog=bool(start_watchdog),
    )


def resident_serve_evict(
    pool_root: Path,
    *,
    pool_key: str | None = None,
    gpu_id: str | None = None,
    keep_pool_key: str | None = None,
    idle_only: bool = False,
    idle_seconds: float | None = None,
    evict_all_flag: bool = False,
    reason: str = "evicted",
    timeout_seconds: float = 10.0,
    source_root: str | Path | None = None,
) -> dict[str, Any]:
    root = pool_root.expanduser().resolve()
    mod = _load_resident_pool_module(source_root)
    evicted: list[dict[str, Any]]
    if mod is not None:
        if pool_key:
            evicted = [mod.evict_server(root, pool_key, timeout_seconds=timeout_seconds, reason=reason)]
        elif idle_only:
            evicted = mod.evict_idle(root, idle_seconds=idle_seconds, timeout_seconds=timeout_seconds, reason=reason)
        elif keep_pool_key is not None:
            evicted = mod.evict_incompatible(
                root,
                keep_pool_key,
                gpu_id=gpu_id,
                timeout_seconds=timeout_seconds,
                reason=reason,
            )
        elif evict_all_flag or gpu_id is not None:
            evicted = mod.evict_all(root, gpu_id=gpu_id, timeout_seconds=timeout_seconds, reason=reason)
        else:
            evicted = mod.evict_idle(root, idle_seconds=idle_seconds, timeout_seconds=timeout_seconds, reason=reason)
    else:
        evicted = []
        if pool_key:
            evicted.append(_fallback_evict_one_server(root, pool_key, timeout_seconds=timeout_seconds, reason=reason))
        else:
            for row in _fallback_list_resident_servers(root):
                key = str(row.get("pool_key") or "")
                row_gpu = str((row.get("spec") or {}).get("gpu_id") or "")
                if gpu_id is not None and row_gpu != str(gpu_id):
                    continue
                if keep_pool_key is not None and key == keep_pool_key:
                    continue
                if idle_only:
                    if row.get("alive"):
                        expired = (
                            float(row.get("idle_seconds") or 0.0) >= float(idle_seconds)
                            if idle_seconds is not None
                            else float(row.get("lease_remaining_seconds") or 0.0) <= 0.0
                        )
                        if not expired:
                            continue
                evicted.append(_fallback_evict_one_server(root, key, timeout_seconds=timeout_seconds, reason=reason))
    return {"pool_root": str(root), "evicted": evicted}


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser()
    sub = value.add_subparsers(dest="command", required=True)
    for name in ("prepare", "run", "prepare-and-run", "status", "collect", "supervise"):
        command = sub.add_parser(name)
        command.add_argument("--attempt-dir", required=True)
        if name == "run":
            command.add_argument("--prepare", action="store_true")
    cancel_command = sub.add_parser("cancel")
    cancel_command.add_argument("--attempt-dir", required=True)
    cancel_command.add_argument("--timeout-seconds", type=float, default=30.0)
    for name in ('md-pause', 'md-resume'):
        control = sub.add_parser(name)
        for field in ('attempt-dir', 'attempt-id', 'expected-boot-id', 'lease-id', 'operation-id'):
            control.add_argument('--' + field, required=True)
        if name == 'md-resume':
            for field in ('pause-operation-id', 'continuation-lease-id', 'resources-json'):
                control.add_argument('--' + field, required=True)
            control.add_argument('--checkpoints-json')
    for name in ("checkpoint-resume", "checkpoint-status"):
        checkpoint = sub.add_parser(name)
        for field in ("attempt-dir", "attempt-id", "expected-boot-id", "lease-id", "checkpoint-id",
                      "checkpoint-sha256", "operation-id", "resource-admission-json", "decision-json", "continuation-lease-id"):
            checkpoint.add_argument("--" + field, required=True)
    for name in ("component-retry", "component-retry-status"):
        retry = sub.add_parser(name)
        for field in ("attempt-dir", "attempt-id", "expected-boot-id", "lease-id", "component-id", "operation-id", "actor"):
            retry.add_argument("--" + field, required=True)
        if name == "component-retry":
            for field in ("failure-code", "continuation-lease-id", "resource-admission-json"):
                retry.add_argument("--" + field, required=True)
    for name in ('external-service-status', 'external-service-deliver'):
        service = sub.add_parser(name)
        for field in ('attempt-dir', 'attempt-id', 'expected-boot-id', 'lease-id', 'plan-sha256'):
            service.add_argument('--' + field, required=True)
        if name == 'external-service-deliver':
            service.add_argument('--request-id', required=True)
            outcome = service.add_mutually_exclusive_group(required=True)
            outcome.add_argument('--manifest-sha256')
            outcome.add_argument('--failed', action='store_true')
    prune_command = sub.add_parser("prune-attempt")
    prune_command.add_argument("--attempt-dir", required=True)
    prune_command.add_argument("--attempt-id", required=True)
    prune_command.add_argument("--expected-manifest-sha256", required=True)

    rs_status = sub.add_parser("resident-serve-status")
    rs_status.add_argument("--pool-root")
    rs_status.add_argument("--remote-root")
    rs_status.add_argument("--source-root")
    rs_status.add_argument("--prune-dead", action="store_true", default=False)

    rs_ensure = sub.add_parser("resident-serve-ensure")
    rs_ensure.add_argument("--pool-root")
    rs_ensure.add_argument("--remote-root")
    rs_ensure.add_argument("--source-root")
    rs_ensure.add_argument("--family", required=True)
    rs_ensure.add_argument("--weights-bundle-id", required=True)
    rs_ensure.add_argument("--container-digest", required=True)
    rs_ensure.add_argument("--gpu-id", required=True)
    rs_ensure.add_argument("--slot-index", type=int, default=0)
    rs_ensure.add_argument("--no-fp8", action="store_true", default=False)
    rs_ensure.add_argument("--container-image")
    rs_ensure.add_argument("--weights-root")
    rs_ensure.add_argument("--protenix-weights-root")
    rs_ensure.add_argument("--jit-cache-root")
    rs_ensure.add_argument("--container-backend")
    rs_ensure.add_argument("--container-executable")
    rs_ensure.add_argument("--runtime-image-store")
    rs_ensure.add_argument("--container-work-root")
    rs_ensure.add_argument("--udocker-bin")
    rs_ensure.add_argument("--idle-ttl-seconds", type=float, default=45.0)
    rs_ensure.add_argument("--startup-timeout", type=float, default=180.0)
    rs_ensure.add_argument("--server-cmd-json")
    rs_ensure.add_argument("--no-watchdog", action="store_true", default=False)

    rs_evict = sub.add_parser("resident-serve-evict")
    rs_evict.add_argument("--pool-root")
    rs_evict.add_argument("--remote-root")
    rs_evict.add_argument("--source-root")
    rs_evict.add_argument("--pool-key")
    rs_evict.add_argument("--gpu-id")
    rs_evict.add_argument("--keep-pool-key")
    rs_evict.add_argument("--idle-only", action="store_true", default=False)
    rs_evict.add_argument("--idle-seconds", type=float, default=None)
    rs_evict.add_argument("--all", dest="evict_all", action="store_true", default=False)
    rs_evict.add_argument("--reason", default="evicted")
    rs_evict.add_argument("--timeout-seconds", type=float, default=10.0)
    return value


def main() -> int:
    args = parser().parse_args()
    if args.command == "prune-attempt":
        result = prune_attempt(
            Path(args.attempt_dir),
            attempt_id=args.attempt_id,
            expected_manifest_sha256=args.expected_manifest_sha256,
        )
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    if args.command == "resident-serve-status":
        root = _resolve_resident_pool_root(args.pool_root, args.remote_root)
        result = resident_serve_status(root, source_root=args.source_root, prune_dead=bool(args.prune_dead))
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    if args.command == "resident-serve-ensure":
        root = _resolve_resident_pool_root(args.pool_root, args.remote_root)
        server_cmd = json.loads(args.server_cmd_json) if args.server_cmd_json else None
        result = resident_serve_ensure(
            root,
            family=args.family,
            weights_bundle_id=args.weights_bundle_id,
            container_digest=args.container_digest,
            gpu_id=args.gpu_id,
            slot_index=int(args.slot_index),
            no_fp8=bool(args.no_fp8),
            container_image=args.container_image,
            weights_root=args.weights_root,
            protenix_weights_root=args.protenix_weights_root,
            jit_cache_root=args.jit_cache_root,
            container_backend=args.container_backend,
            container_executable=args.container_executable,
            runtime_image_store=args.runtime_image_store,
            container_work_root=args.container_work_root,
            udocker_bin=args.udocker_bin,
            idle_ttl_seconds=float(args.idle_ttl_seconds),
            startup_timeout=float(args.startup_timeout),
            source_root=args.source_root,
            server_cmd=server_cmd,
            start_watchdog=not bool(args.no_watchdog),
        )
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    if args.command == "resident-serve-evict":
        root = _resolve_resident_pool_root(args.pool_root, args.remote_root)
        result = resident_serve_evict(
            root,
            pool_key=args.pool_key,
            gpu_id=args.gpu_id,
            keep_pool_key=args.keep_pool_key,
            idle_only=bool(args.idle_only),
            idle_seconds=args.idle_seconds,
            evict_all_flag=bool(args.evict_all),
            reason=str(args.reason),
            timeout_seconds=float(args.timeout_seconds),
            source_root=args.source_root,
        )
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    attempt_dir = Path(args.attempt_dir).resolve()
    if not attempt_dir.is_dir():
        raise RuntimeError("attempt directory is unavailable")
    if args.command == "prepare":
        result = prepare(attempt_dir)
    elif args.command in {"run", "prepare-and-run"}:
        result = start(attempt_dir)
    elif args.command == "status":
        result = status(attempt_dir, include_activity="bms_no_activity" not in sys._xoptions)
    elif args.command == "cancel":
        result = cancel(attempt_dir, args.timeout_seconds)
    elif args.command in {'md-pause', 'md-resume'}:
        resume = args.command == 'md-resume'
        result = md_production_control(attempt_dir, attempt_id=args.attempt_id,
            expected_boot_id=args.expected_boot_id, lease_id=args.lease_id, operation_id=args.operation_id,
            resume=resume, pause_operation_id=args.pause_operation_id if resume else None,
            continuation_lease_id=args.continuation_lease_id if resume else None,
            resources=json.loads(args.resources_json) if resume else None,
            checkpoints=json.loads(args.checkpoints_json) if resume and args.checkpoints_json else None)
    elif args.command in {"checkpoint-resume", "checkpoint-status"}:
        result = checkpoint_control(attempt_dir, attempt_id=args.attempt_id,
            expected_boot_id=args.expected_boot_id, lease_id=args.lease_id,
            checkpoint_id=args.checkpoint_id, checkpoint_sha256=args.checkpoint_sha256,
            decision=json.loads(args.decision_json), continuation_lease_id=args.continuation_lease_id,
            resource_admission=json.loads(args.resource_admission_json), operation_id=args.operation_id,
            observe_only=args.command == 'checkpoint-status')
    elif args.command in {"component-retry", "component-retry-status"}:
        observe = args.command == "component-retry-status"
        result = component_retry_control(attempt_dir, attempt_id=args.attempt_id,
            expected_boot_id=args.expected_boot_id, lease_id=args.lease_id,
            component_id=args.component_id, operation_id=args.operation_id, actor=args.actor,
            observe_only=observe, failure_code=None if observe else args.failure_code,
            continuation_lease_id=None if observe else args.continuation_lease_id,
            resource_admission=None if observe else json.loads(args.resource_admission_json))
    elif args.command in {'external-service-status', 'external-service-deliver'}:
        result = external_service_control(attempt_dir, attempt_id=args.attempt_id,
            expected_boot_id=args.expected_boot_id, lease_id=args.lease_id, plan_sha256=args.plan_sha256,
            request_id=getattr(args, 'request_id', None), manifest_sha256=getattr(args, 'manifest_sha256', None))
    elif args.command == "collect":
        result = load_json(Path(load_json(envelope_path(attempt_dir))["output_directory"]) / RESULT_MANIFEST_FILE)
    elif args.command == "supervise":
        return supervise(attempt_dir)
    else:
        raise RuntimeError("unsupported command")
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"[:4000]}), file=sys.stderr)
        raise SystemExit(1)
