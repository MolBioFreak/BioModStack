"""Shared container execution, off-event-loop image inspection, policy loading, and path confinement for ONT signal services."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import signal
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from services.container_cli_environment import container_cli_environment
from services.ont_local_images import configured_container_runtime, local_image_identity

HEX64 = re.compile(r"^[0-9a-f]{64}$")
_REPO_SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"

_IMAGE_CACHE_LOCK = threading.Lock()
_IMAGE_CACHE: dict[tuple[str, str, str, str], tuple[float, tuple[str, str]]] = {}
_DEFAULT_IMAGE_CACHE_TTL_SECONDS = 15.0

_HASH_CACHE_LOCK = threading.Lock()
_VERIFIED_FILE_HASHES: dict[tuple[str, int, int], str] = {}
_VERIFIED_FILE_HASH_LIMIT = 512


def clear_image_identity_cache() -> None:
    with _IMAGE_CACHE_LOCK:
        _IMAGE_CACHE.clear()


def clear_hash_cache() -> None:
    with _HASH_CACHE_LOCK:
        _VERIFIED_FILE_HASHES.clear()


def is_sha256(value: Any) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def load_runtime_policy(
    policy_path: Path,
    *,
    expected_schema: str,
    max_bytes: int = 8192,
) -> tuple[dict[str, Any], str]:
    """Load and validate a bounded JSON runtime policy file."""
    if policy_path.is_symlink() or not policy_path.is_file():
        raise RuntimeError(f"runtime policy is not a regular file: {policy_path.name}")
    raw = policy_path.read_bytes()
    if len(raw) > max_bytes:
        raise RuntimeError(f"runtime policy exceeds bound: {policy_path.name}")
    policy_sha256 = hashlib.sha256(raw).hexdigest()
    try:
        policy = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("runtime policy JSON is invalid") from exc
    if (
        not isinstance(policy, dict)
        or policy.get("schema") != expected_schema
        or policy.get("network") != "none"
    ):
        raise RuntimeError("runtime policy manifest is invalid")
    return policy, policy_sha256


def cached_local_image_identity(
    env_name: str,
    runtime: str | None = None,
    *,
    ttl_seconds: float = _DEFAULT_IMAGE_CACHE_TTL_SECONDS,
    resolver: Any = None,
) -> tuple[str, str]:
    """Resolve local image identity with a short TTL cache to avoid repeated inspect calls."""
    chosen_runtime = runtime or configured_container_runtime()
    if resolver is not None and resolver is not local_image_identity:
        return resolver(env_name, chosen_runtime)
    configured = os.environ.get(env_name, "").strip()
    tag = os.environ.get(f"{env_name}_TAG", "").strip()
    key = (env_name, chosen_runtime, configured, tag)
    now = time.monotonic()
    if ttl_seconds > 0:
        with _IMAGE_CACHE_LOCK:
            cached = _IMAGE_CACHE.get(key)
            if cached is not None and cached[0] > now:
                return cached[1]
    identity = local_image_identity(env_name, chosen_runtime)
    if ttl_seconds > 0:
        with _IMAGE_CACHE_LOCK:
            _IMAGE_CACHE[key] = (now + ttl_seconds, identity)
    return identity


async def async_local_image_identity(
    env_name: str,
    runtime: str | None = None,
    *,
    ttl_seconds: float = _DEFAULT_IMAGE_CACHE_TTL_SECONDS,
) -> tuple[str, str]:
    """Offload docker/podman image inspect off the FastAPI asyncio event loop."""
    return await asyncio.to_thread(
        cached_local_image_identity, env_name, runtime, ttl_seconds=ttl_seconds
    )


def resolve_confined_path(
    path: Path,
    root: Path,
    *,
    label: str = "artifact",
    must_exist: bool = True,
    require_file: bool = True,
) -> Path:
    """Verify ``path`` resolves strictly beneath ``root`` without symlink escape."""
    if root.is_symlink():
        raise ValueError(f"{label} governed root must resolve without following symbolic links")
    if path.is_symlink():
        raise ValueError(f"{label} must resolve without following symbolic links")
    try:
        rel_lexical = path.relative_to(root)
    except ValueError:
        rel_lexical = None
    if rel_lexical is not None:
        cursor = root
        for part in rel_lexical.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError(f"{label} must resolve without following symbolic links")
    try:
        resolved_root = root.resolve(strict=True)
        resolved_path = path.resolve(strict=must_exist)
    except OSError as exc:
        raise ValueError(f"{label} is unavailable") from exc
    if not resolved_path.is_relative_to(resolved_root):
        raise ValueError(f"{label} escaped governed root boundary")
    if must_exist and require_file and not resolved_path.is_file():
        raise ValueError(f"{label} is not a regular file")
    return resolved_path


def _compute_file_sha256(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def sha256_file_cached(path: Path) -> tuple[str, int]:
    """Return ``(sha256, size_bytes)`` for a regular file, avoiding redundant full scans."""
    resolved = path.resolve(strict=True)
    if path.is_symlink() or not resolved.is_file():
        raise ValueError(f"path is not a regular file: {path.name}")
    before = resolved.stat()
    key = (str(resolved), int(before.st_size), int(before.st_mtime_ns))
    with _HASH_CACHE_LOCK:
        known = _VERIFIED_FILE_HASHES.get(key)
    if known is not None:
        return known, int(before.st_size)
    value, size = _compute_file_sha256(resolved)
    after = resolved.stat()
    if (int(before.st_size), int(before.st_mtime_ns)) == (int(after.st_size), int(after.st_mtime_ns)) and size == int(after.st_size):
        with _HASH_CACHE_LOCK:
            if len(_VERIFIED_FILE_HASHES) >= _VERIFIED_FILE_HASH_LIMIT:
                _VERIFIED_FILE_HASHES.pop(next(iter(_VERIFIED_FILE_HASHES)))
            _VERIFIED_FILE_HASHES[key] = value
    return value, size


def verify_file_content_identity(
    path: Path,
    *,
    expected_sha256: str,
    expected_size: int | None = None,
    root: Path | None = None,
    label: str = "artifact",
) -> tuple[Path, str, int]:
    """Validate path confinement (if ``root`` supplied) and content ``(size, sha256)``."""
    if root is not None:
        resolved = resolve_confined_path(path, root, label=label, must_exist=True, require_file=True)
    else:
        if path.is_symlink():
            raise ValueError(f"{label} cannot be a symbolic link")
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise ValueError(f"{label} is unavailable") from exc
        if not resolved.is_file():
            raise ValueError(f"{label} is not a regular file")
    size = int(resolved.stat().st_size)
    if expected_size is not None and size != int(expected_size):
        raise ValueError(f"{label} size diverged from manifest")
    actual_sha256, hashed_size = sha256_file_cached(resolved)
    if hashed_size != size or actual_sha256 != expected_sha256:
        raise ValueError(f"{label} digest diverged from manifest")
    return resolved, actual_sha256, size


def build_script_overlay_mounts(script_name: str) -> list[str]:
    """Read-only bind mounts for the repo runtime script and shared ont_runtime_common helper."""
    mounts: list[str] = []
    script_path = _REPO_SCRIPTS_DIR / script_name
    common_path = _REPO_SCRIPTS_DIR / "lib" / "ont_runtime_common.py"
    if script_path.is_file():
        mounts.extend(["--mount", f"type=bind,src={script_path},dst=/opt/bms/{script_name},readonly"])
    if common_path.is_file():
        mounts.extend(["--mount", f"type=bind,src={common_path},dst=/opt/bms/lib/ont_runtime_common.py,readonly"])
    return mounts


def make_container_name(prefix: str, job_id: str) -> str:
    safe_prefix = re.sub(r"[^a-zA-Z0-9_.-]+", "-", prefix).strip("-")[:24] or "bms-ont"
    safe_job = re.sub(r"[^a-zA-Z0-9_.-]+", "-", job_id).strip("-")[:24] or "job"
    return f"{safe_prefix}-{safe_job}-{uuid.uuid4().hex[:8]}"


def inject_container_name(command: list[str], prefix: str, job_id: str) -> tuple[list[str], str, str]:
    """Ensure a ``docker/podman run`` command has an explicit ``--name`` for deterministic cleanup."""
    if len(command) < 2 or command[1] != "run":
        return list(command), "", ""
    runtime = command[0]
    for idx, arg in enumerate(command):
        if arg == "--name" and idx + 1 < len(command):
            return list(command), runtime, command[idx + 1]
        if arg.startswith("--name="):
            return list(command), runtime, arg.split("=", 1)[1]
    name = make_container_name(prefix, job_id)
    return [command[0], command[1], "--name", name, *command[2:]], runtime, name


def is_missing_container_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return any(
        token in lowered
        for token in (
            "no such container",
            "no container with name or id",
            "not found",
            "unable to find container",
        )
    )


async def force_remove_container(runtime: str, name: str, *, timeout: float = 30.0) -> tuple[bool, str]:
    """Force-remove a named container, treating an already-gone container as clean removal."""
    if not runtime or not name:
        return True, ""
    try:
        proc = await asyncio.create_subprocess_exec(
            runtime,
            "rm",
            "-f",
            name,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=container_cli_environment(),
        )
    except OSError as exc:
        return False, str(exc)
    try:
        _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except OSError:
            pass
        return False, "container rm -f timed out"
    err_text = stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode == 0 or is_missing_container_error(err_text):
        return True, ""
    return False, err_text


async def terminate_subprocess_group(
    child: asyncio.subprocess.Process | None,
    *,
    grace_seconds: float = 5.0,
) -> None:
    if child is None or child.returncode is not None:
        return
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            child.terminate()
        except ProcessLookupError:
            return
    try:
        await asyncio.wait_for(child.wait(), timeout=grace_seconds)
        return
    except asyncio.TimeoutError:
        pass
    if child.returncode is None:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                child.kill()
            except ProcessLookupError:
                return
        try:
            await asyncio.wait_for(child.wait(), timeout=grace_seconds)
        except asyncio.TimeoutError:
            pass
