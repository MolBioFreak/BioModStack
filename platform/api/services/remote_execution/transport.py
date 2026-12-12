"""OpenSSH and rsync transport for an activated execution target."""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import fcntl
import hashlib
import json
import os
import re
import shlex
import signal
import socket
import stat
import tempfile
import sys
import time
import uuid
import weakref

from .result_generation import (
    begin_transfer,
    durable_json,
    end_transfer,
    launch_generation,
    transfer_handoff,
    transfer_marker,
)
from .transfer_supervisor import SCHEMA, process_identity
from dataclasses import dataclass
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import AsyncIterator, Awaitable, Callable, Sequence, TypeVar

from paths import get_data_root
from tools.bms_artifact_cache import REQUEST_CODES as CACHE_REQUEST_CODES
from tools.bms_hf_transfer import SAFE_ERROR_CODES as HF_TRANSFER_CODES
from tools.bms_managed_runtime import REQUEST_CODES as MANAGED_REQUEST_CODES


class RemoteTransportError(RuntimeError):
    pass


MAX_DIAGNOSTIC_BYTES = 512
_HELPER_FAILURE_ADVICE = {
    'request_too_large': 'The helper request exceeds its control-message budget; verify the by-reference producer before retrying.',
    'document_too_large': 'The referenced manifest exceeds the document budget; reduce or revise the dependency closure before retrying.',
    'invalid_reference': 'The controller supplied an invalid document reference; rebuild the preview and verify the producer.',
    'document_unavailable': 'The referenced document is missing; verify staging and obtain a fresh preview before retrying.',
    'document_identity_mismatch': 'Document integrity verification failed; investigate the changed bytes and re-preview before retrying.',
    'invalid_weight_layout_document': 'The weight-layout document is incompatible; verify the source and helper versions.',
    'invalid_request_document': 'The referenced document is invalid; verify the source and helper versions.',
    'hf_source_expired': 'The signed Hugging Face asset URL expired during transfer; retry to issue a fresh URL.',
    'hf_invalid_source': 'The Hugging Face asset URL failed capability validation; verify controller HF configuration.',
    'hf_source_lifetime_exceeded': 'The Hugging Face asset URL exceeded its allowed lifetime; retry to issue a fresh URL.',
    'hf_transfer_timeout': 'The Hugging Face transfer exceeded its inactivity timeout; verify worker egress and retry.',
    'hf_transport_timeout': 'A Hugging Face range request timed out; verify worker egress and retry.',
    'hf_transport_failed': 'The Hugging Face transport failed; verify worker HTTPS egress and retry.',
    'hf_authorization_failed': 'Hugging Face rejected the asset request; verify controller HF credentials and repository access.',
    'hf_range_response_invalid': 'Hugging Face returned an unexpected range response; retry the transfer.',
    'hf_range_length_mismatch': 'Hugging Face returned an unexpected range byte count; retry the transfer.',
    'hf_artifact_too_large': 'The Hugging Face artifact exceeds the permitted transfer size budget.',
    'hf_partial_size_mismatch': 'The partial Hugging Face download size disagreed with the declared artifact size; retry to restart cleanly.',
    'hf_write_failed': 'Writing the downloaded Hugging Face artifact failed on the worker; check free disk space.',
    'hf_identity_mismatch': 'The downloaded Hugging Face artifact digest did not match the declared identity; verify asset publication.',
    'hf_unsafe_incoming_file': 'The worker incoming staging path failed safety validation; inspect worker root permissions.',
    'hf_acquisition_busy': 'Another process on the worker is currently downloading the same Hugging Face artifact; retry shortly.',
    'hf_incoming_identity_changed': 'The worker incoming staging file changed during download; retry cleanly.',
    'hf_acquisition_failed': 'Hugging Face asset acquisition failed on the worker; inspect egress and retry.',
}

# Accepted codes are owned by the independently installed helpers. Advice may
# refine their fixed text but cannot admit an undeclared diagnostic. Newly
# declared codes retain a safe message even before operator advice is added;
# the parity regression requires that advice to be reviewed before integration.
_ALL_HELPER_CODES = {
    **{code: _HELPER_FAILURE_ADVICE.get(code, code) for code in HF_TRANSFER_CODES},
    **CACHE_REQUEST_CODES,
    **MANAGED_REQUEST_CODES,
}
HELPER_FAILURE_MESSAGES = {
    code: _HELPER_FAILURE_ADVICE.get(code, message)
    for code, message in _ALL_HELPER_CODES.items()
}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate diagnostic key')
        result[key] = value
    return result


def helper_failure_code(stderr: str) -> str | None:
    """Decode only the final closed helper envelope; ignore untrusted prose."""
    line = stderr.rstrip('\r\n').rsplit('\n', 1)[-1]
    if not line or len(line.encode('utf-8')) > MAX_DIAGNOSTIC_BYTES:
        return None
    try:
        value = json.loads(line, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(value, dict) or set(value) != {'state', 'error'}
            or value['state'] != 'failed' or not isinstance(value['error'], str)
            or value['error'] not in HELPER_FAILURE_MESSAGES):
        return None
    return value['error']


class RemoteHelperError(RemoteTransportError):
    """A known worker error, safe to persist without retaining remote stderr."""
    def __init__(self, code: str):
        if not isinstance(code, str) or code not in HELPER_FAILURE_MESSAGES:
            raise ValueError('Unknown remote helper failure code')
        self.code = code
        self.user_message = f'Remote helper [{code}]: {HELPER_FAILURE_MESSAGES[code]}'
        super().__init__(self.user_message)


class RemoteExecutionTimeout(RemoteTransportError):
    """An established remote command exceeded its execution budget."""


class RemoteHostKeyUnavailable(RemoteTransportError):
    """No key received; only initial, unpinned discovery may try another route."""


class RemoteConnectionError(RemoteTransportError):
    """SSH could not establish an authenticated command channel."""


def _host_key_digest(encoded_key: str) -> str:
    try:
        key_bytes = base64.b64decode(encoded_key.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise RemoteTransportError("Remote SSH host key is malformed") from exc
    return hashlib.sha256(key_bytes).hexdigest()


@dataclass(frozen=True, slots=True)
class RemoteConnection:
    target_id: str
    host: str
    port: int
    username: str
    remote_root: str
    runtime_binding: dict | None = None
    provision_operation_id: str | None = None
    provider: str = "vast"
    colab_endpoint: str | None = None
    host_key_sha256: str | None = None

    @classmethod
    def from_target(cls, target: object) -> "RemoteConnection":
        provider = str(getattr(target, "provider", "") or "vast").strip().lower() or "vast"
        host = str(getattr(target, "host", "") or "").strip()
        port = getattr(target, "port", None)
        username = str(getattr(target, "username", "") or "root").strip()
        remote_root = str(getattr(target, "remote_root", "") or "/opt/biomodstack").rstrip("/")
        colab_endpoint: str | None = None
        if provider == "colab":
            raw_endpoint = str(getattr(target, "provider_instance_id", "") or "").strip()
            if not raw_endpoint or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", raw_endpoint):
                raise RemoteTransportError("Execution target has an invalid Colab endpoint")
            colab_endpoint = raw_endpoint
            if not host:
                host = "colab-runtime"
            if port is None:
                port = 443
        if not host or not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise RemoteTransportError("Execution target has no valid SSH endpoint")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", username):
            raise RemoteTransportError("Execution target has an invalid SSH username")
        if not re.fullmatch(r"[A-Za-z0-9:._-]+", host) or host.startswith("-"):
            raise RemoteTransportError("Execution target has an invalid SSH host")
        root_path = PurePosixPath(remote_root)
        if (
            not root_path.is_absolute()
            or root_path == PurePosixPath("/")
            or remote_root != root_path.as_posix()
            or any(not re.fullmatch(r"[A-Za-z0-9._-]+", part) for part in root_path.parts[1:])
        ):
            raise RemoteTransportError("Execution target has an invalid remote root")
        capabilities = getattr(target, "capabilities", None) or {}
        raw_host_key = str(getattr(target, "host_key_sha256", "") or "").strip()
        host_key_sha256 = raw_host_key or None
        return cls(
            str(getattr(target, "id", "")),
            host,
            port,
            username,
            remote_root,
            deepcopy(capabilities.get("critical_runtime_binding")),
            provider=provider,
            colab_endpoint=colab_endpoint,
            host_key_sha256=host_key_sha256,
        )


@dataclass(frozen=True, slots=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    command_started: float | None = None


def known_hosts_path() -> Path:
    path = Path(
        os.getenv(
            "BMS_REMOTE_KNOWN_HOSTS",
            str(Path.home() / ".config" / "biomodstack" / "remote_known_hosts"),
        )
    ).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    os.chmod(path, 0o600)
    return path


def private_key_path() -> Path:
    configured = os.getenv("BMS_REMOTE_SSH_KEY", "").strip()
    if not configured:
        raise RemoteTransportError("BMS_REMOTE_SSH_KEY is not configured")
    path = Path(configured).expanduser()
    if not path.is_file():
        raise RemoteTransportError("Configured remote SSH key is unavailable")
    return path


_SSH_SEMAPHORES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, int, int], asyncio.Semaphore]
] = weakref.WeakKeyDictionary()


def _ssh_semaphore(connection: RemoteConnection) -> asyncio.Semaphore | None:
    host = getattr(connection, "host", None)
    port = getattr(connection, "port", None)
    if not host or not isinstance(port, int):
        return None
    try:
        limit = int(os.getenv("BMS_REMOTE_SSH_MAX_CONCURRENT", "6"))
    except ValueError:
        limit = 6
    if limit <= 0:
        return None
    loop = asyncio.get_running_loop()
    bucket = _SSH_SEMAPHORES.setdefault(loop, {})
    provider_name = str(getattr(connection, "provider", "vast") or "vast").strip().lower()
    colab_ep = str(getattr(connection, "colab_endpoint", "") or "").strip()
    key_host = f"colab:{colab_ep}" if provider_name == "colab" and colab_ep else str(host)
    key = (key_host, int(port), limit)
    sem = bucket.get(key)
    if sem is None:
        sem = asyncio.Semaphore(limit)
        bucket[key] = sem
    return sem


def _escape_ssh_option(value: str) -> str:
    return str(value).replace("%", "%%")


def _rsync_host(host: str) -> str:
    if ":" in host and not (host.startswith("[") and host.endswith("]")):
        return f"[{host}]"
    return host


_SSH_MUX_CONTROL_PERSIST = "120s"
# Linux AF_UNIX sun_path max is 107 bytes; OpenSSH appends a ~17-byte temp suffix
# during muxserver_listen(), so cap the socket path strictly below 90 bytes.
_SSH_MUX_MAX_PATH_BYTES = 90
_STALE_MUX_STDERR_MARKERS = (
    "control socket connect",
    "mux_client_",
    "muxclient",
    "controlpath",
    "connection closed by unknown",
    "client_loop: send disconnect",
)
_AUTH_OR_HOSTKEY_FAILURE_MARKERS = (
    "host key verification failed",
    "remote host identification has changed",
    "permission denied",
    "offending key",
)
DEFAULT_RESULT_CHUNK_MAX_BYTES = 50 * 1024 * 1024
DEFAULT_RESULT_CHUNK_MAX_FILES = 80
DEFAULT_RESULT_RSYNC_MAX_ATTEMPTS = 3
DEFAULT_RESULT_RSYNC_RETRY_BACKOFF_SECONDS = 1.5
RSYNC_RESULT_COMPRESS_LEVEL = 1
RSYNC_RESULT_SKIP_COMPRESS = (
    "gz/bz2/xz/zst/zip/png/jpg/jpeg/webp/mp4/sif/npz/h5/parquet"
)
_RSYNC_TRANSIENT_RETURN_CODES = frozenset({12, 20, 23, 30, 35, 255})
_NON_RETRYABLE_TRANSFER_STDERR_MARKERS = (
    *_AUTH_OR_HOSTKEY_FAILURE_MARKERS,
    "authentication failed",
    "no supported authentication methods",
    "too many authentication failures",
    "no space left on device",
    "disk quota exceeded",
    "enospc",
    "read-only file system",
    "operation not permitted",
    "link_stat",
    "file has vanished",
    "max-size",
)
_TRANSIENT_TRANSPORT_STDERR_MARKERS = (
    *_STALE_MUX_STDERR_MARKERS,
    "mux_client_request_session",
    "could not resolve hostname colab-runtime",
    "connection unexpectedly closed",
    "unexpectedly closed",
    "broken pipe",
    "connection reset by peer",
    "connection reset",
    "connection closed by remote host",
    "connection closed",
    "connection timed out",
    "operation timed out",
    "io timeout",
    "timeout in data send/receive",
    "websocket",
    "colab_proxy_bridge",
    "unexpected end of file",
    "unexpected eof",
    "error in rsync protocol data stream",
    "unexplained error (code 255)",
    "packet_write_wait",
    "kex_exchange_identification",
    "network is unreachable",
    "software caused connection abort",
)
_COLAB_CREDENTIAL_REFRESH_MARKERS = (
    "http 401",
    "http 403",
    "http 429",
    "proxy token",
    "unauthorized",
    "forbidden",
)
_RSYNC_TEMP_NAME_RE = re.compile(r"^\.(.+)\.[A-Za-z0-9]{6}$", re.DOTALL)
_ArtifactT = TypeVar("_ArtifactT")


def result_chunk_max_bytes() -> int:
    raw = os.getenv("BMS_REMOTE_RESULT_CHUNK_MAX_BYTES", "").strip()
    if not raw:
        return DEFAULT_RESULT_CHUNK_MAX_BYTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_RESULT_CHUNK_MAX_BYTES
    return value if value > 0 else DEFAULT_RESULT_CHUNK_MAX_BYTES


def result_chunk_max_files() -> int:
    raw = os.getenv("BMS_REMOTE_RESULT_CHUNK_MAX_FILES", "").strip()
    if not raw:
        return DEFAULT_RESULT_CHUNK_MAX_FILES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_RESULT_CHUNK_MAX_FILES
    return value if value > 0 else DEFAULT_RESULT_CHUNK_MAX_FILES


def _result_rsync_max_attempts() -> int:
    raw = os.getenv("BMS_REMOTE_RESULT_RSYNC_MAX_ATTEMPTS", "").strip()
    if not raw:
        return DEFAULT_RESULT_RSYNC_MAX_ATTEMPTS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_RESULT_RSYNC_MAX_ATTEMPTS
    return value if value >= 1 else DEFAULT_RESULT_RSYNC_MAX_ATTEMPTS


def _result_rsync_retry_backoff_seconds() -> float:
    raw = os.getenv("BMS_REMOTE_RESULT_RSYNC_RETRY_BACKOFF_SECONDS", "").strip()
    if not raw:
        return DEFAULT_RESULT_RSYNC_RETRY_BACKOFF_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_RESULT_RSYNC_RETRY_BACKOFF_SECONDS
    return max(0.0, value)


def partition_artifact_chunks(
    artifacts: Sequence[_ArtifactT],
    *,
    size_getter: Callable[[_ArtifactT], int] | None = None,
    max_chunk_bytes: int | None = None,
    max_chunk_files: int | None = None,
) -> list[list[_ArtifactT]]:
    """Partition artifacts into deterministic byte- and count-bounded chunks.

    A single artifact larger than max_chunk_bytes gets its own 1-artifact chunk
    so oversized files are never dropped or bundled with unrelated files.
    """
    if not artifacts:
        return []
    byte_budget = (
        int(max_chunk_bytes)
        if max_chunk_bytes is not None and int(max_chunk_bytes) > 0
        else result_chunk_max_bytes()
    )
    file_budget = (
        int(max_chunk_files)
        if max_chunk_files is not None and int(max_chunk_files) > 0
        else result_chunk_max_files()
    )
    get_size = (
        size_getter
        if size_getter is not None
        else (lambda item: max(0, int(getattr(item, "size_bytes", 0))))
    )
    chunks: list[list[_ArtifactT]] = []
    current: list[_ArtifactT] = []
    current_bytes = 0
    for item in artifacts:
        size = max(0, int(get_size(item)))
        if size > byte_budget:
            if current:
                chunks.append(current)
                current = []
                current_bytes = 0
            chunks.append([item])
            continue
        if current and (len(current) >= file_budget or current_bytes + size > byte_budget):
            chunks.append(current)
            current = []
            current_bytes = 0
        current.append(item)
        current_bytes += size
    if current:
        chunks.append(current)
    return chunks


def _is_non_retryable_transfer_stderr(stderr: str) -> bool:
    lowered = (stderr or "").lower()
    return any(marker in lowered for marker in _NON_RETRYABLE_TRANSFER_STDERR_MARKERS)


def _has_transient_transport_stderr(stderr: str) -> bool:
    lowered = (stderr or "").lower()
    return any(marker in lowered for marker in _TRANSIENT_TRANSPORT_STDERR_MARKERS)


def _cleanup_orphaned_rsync_temps(destination: Path, relative_paths: Sequence[str]) -> None:
    """Remove unrenamed rsync temp files (.name.XXXXXX) for declared targets after quiescence."""
    declared_set = set(relative_paths)
    by_parent: dict[str, set[str]] = {}
    for rel in relative_paths:
        posix = PurePosixPath(rel)
        if posix.is_absolute() or ".." in posix.parts or not posix.parts:
            continue
        parent_rel = posix.parent.as_posix()
        by_parent.setdefault("" if parent_rel == "." else parent_rel, set()).add(posix.name)
    dest_resolved = destination.resolve()
    for parent_rel, names in by_parent.items():
        parent_dir = destination / parent_rel if parent_rel else destination
        try:
            if parent_dir.is_symlink() or not parent_dir.is_dir():
                continue
            resolved_parent = parent_dir.resolve()
            if resolved_parent != dest_resolved and dest_resolved not in resolved_parent.parents:
                continue
            for entry in parent_dir.iterdir():
                if entry.is_symlink() or not entry.is_file():
                    continue
                match = _RSYNC_TEMP_NAME_RE.fullmatch(entry.name)
                if match is None or match.group(1) not in names:
                    continue
                entry_rel = f"{parent_rel}/{entry.name}" if parent_rel else entry.name
                if entry_rel in declared_set:
                    continue
                entry.unlink(missing_ok=True)
        except OSError:
            continue


async def _recover_selected_rsync_transport(
    connection: RemoteConnection,
    *,
    returncode: int,
    stderr: str = "",
    attempt: int = 0,
) -> bool:
    """Classify a failed selected-rsync attempt and reset stale transport if retryable."""
    if returncode not in _RSYNC_TRANSIENT_RETURN_CODES:
        return False
    if _is_non_retryable_transfer_stderr(stderr):
        return False
    has_transient_marker = _has_transient_transport_stderr(stderr)
    if _is_colab_connection(connection):
        from .colab_proxy_bridge import colab_control_master

        master_alive = True
        if not has_transient_marker:
            try:
                master_alive = await colab_control_master.is_connection_master_alive(connection)
            except Exception:
                master_alive = False
        if not has_transient_marker and master_alive:
            return False
        endpoint = _require_colab_endpoint(connection)
        await colab_control_master.close_master(endpoint)
        lowered = (stderr or "").lower()
        force_refresh = attempt >= 1 or any(
            marker in lowered for marker in _COLAB_CREDENTIAL_REFRESH_MARKERS
        )
        try:
            from .colab import ensure_fresh_proxy_credentials

            await ensure_fresh_proxy_credentials(endpoint, force_refresh=force_refresh)
        except Exception:
            # Best-effort pre-refresh; ensure_master() also validates/refreshes
            # credentials and surfaces genuine runtime/auth failures.
            pass
        return True

    if await _recover_stale_mux_socket(connection, stderr=stderr):
        return True
    if not has_transient_marker:
        return False
    if ssh_control_socket_path(connection, create=False) is not None:
        await cleanup_ssh_control_socket(connection, graceful_exit=True)
    return True


def _ssh_multiplex_enabled() -> bool:
    return os.getenv("BMS_REMOTE_SSH_MULTIPLEX", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _ensure_private_mux_dir(directory: Path) -> bool:
    try:
        if directory.is_symlink():
            return False
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = os.lstat(directory)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return False
        os.chmod(directory, 0o700)
        return True
    except OSError:
        return False


def ssh_control_socket_path(connection: RemoteConnection, *, create: bool = False) -> Path | None:
    """Return the scoped per-target SSH ControlMaster socket path for Vast/GCP.

    Multiplexing is enabled by default (disable via BMS_REMOTE_SSH_MULTIPLEX=0)
    only for non-Colab connections pinned to a verified host_key_sha256, so a
    reused IP:port with a different host key can never share a prior master.
    """
    if _is_colab_connection(connection) or not _ssh_multiplex_enabled():
        return None
    host_key = str(getattr(connection, "host_key_sha256", "") or "").strip()
    if not host_key:
        return None
    try:
        key_path = str(private_key_path())
    except RemoteTransportError:
        if not create:
            return None
        raise
    provider = str(getattr(connection, "provider", "vast") or "vast").strip().lower() or "vast"
    material = json.dumps(
        [provider, connection.username, connection.host, int(connection.port), host_key, key_path],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    filename = f"m-{hashlib.sha256(material).hexdigest()[:24]}.sock"
    preferred_dir = get_data_root() / "remote-execution" / "ssh-mux"
    candidate = preferred_dir / filename
    if len(str(candidate).encode("utf-8")) >= _SSH_MUX_MAX_PATH_BYTES:
        mux_dir = Path(f"/tmp/bms-ssh-mux-{os.getuid()}")
    else:
        mux_dir = preferred_dir
    if create and not _ensure_private_mux_dir(mux_dir):
        return None
    return mux_dir / filename


def _is_mux_socket_dead(sock: Path) -> bool:
    try:
        info = os.lstat(sock)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if not stat.S_ISSOCK(info.st_mode):
        return True
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.settimeout(1.0)
        client.connect(str(sock))
        return False
    except OSError:
        return True
    finally:
        client.close()


async def cleanup_ssh_control_socket(
    connection: RemoteConnection,
    *,
    graceful_exit: bool = True,
) -> bool:
    """Ask any live Vast/GCP ControlMaster for this target to exit and unlink stale sockets."""
    if _is_colab_connection(connection):
        return False
    sock = ssh_control_socket_path(connection, create=False)
    if sock is None:
        return False
    try:
        info = os.lstat(sock)
    except FileNotFoundError:
        return False
    except OSError:
        return False
    if graceful_exit and stat.S_ISSOCK(info.st_mode):
        try:
            await _run(
                [
                    "ssh",
                    "-F", "/dev/null",
                    "-o", "BatchMode=yes",
                    "-o", f"ControlPath={_escape_ssh_option(str(sock))}",
                    "-O", "exit",
                    f"{connection.username}@{connection.host}",
                ],
                timeout=5,
            )
        except Exception:
            pass
    try:
        if not stat.S_ISDIR(info.st_mode):
            sock.unlink(missing_ok=True)
    except OSError:
        pass
    return True


async def _recover_stale_mux_socket(
    connection: RemoteConnection,
    *,
    stderr: str = "",
) -> bool:
    if _is_colab_connection(connection):
        return False
    sock = ssh_control_socket_path(connection, create=False)
    if sock is None:
        return False
    lowered = (stderr or "").lower()
    if any(marker in lowered for marker in _AUTH_OR_HOSTKEY_FAILURE_MARKERS):
        return False
    stderr_indicates_mux = any(marker in lowered for marker in _STALE_MUX_STDERR_MARKERS)
    socket_dead = await asyncio.to_thread(_is_mux_socket_dead, sock)
    if not (stderr_indicates_mux or socket_dead):
        return False
    await cleanup_ssh_control_socket(connection, graceful_exit=not socket_dead)
    return True


def _can_retry_mux_or_colab(connection: RemoteConnection, *, owned: bool = False) -> bool:
    if owned:
        return False
    if _is_colab_connection(connection):
        return True
    return ssh_control_socket_path(connection, create=False) is not None


async def close_target_connections(target_or_connection: RemoteConnection | object) -> bool:
    """Close any multiplexed SSH ControlMaster socket for a target or connection."""
    if isinstance(target_or_connection, RemoteConnection):
        connection = target_or_connection
    else:
        try:
            connection = RemoteConnection.from_target(target_or_connection)
        except RemoteTransportError:
            return False
    if _is_colab_connection(connection):
        from .colab_proxy_bridge import colab_control_master

        endpoint = str(getattr(connection, "colab_endpoint", "") or "").strip()
        if not endpoint:
            return False
        await colab_control_master.close_master(endpoint)
        return True
    return await cleanup_ssh_control_socket(connection, graceful_exit=True)


async def _should_retry_transport(
    connection: RemoteConnection,
    *,
    stderr: str = "",
) -> bool:
    if _is_colab_connection(connection):
        return await _colab_master_died_before_connect(connection, stderr=stderr)
    return await _recover_stale_mux_socket(connection, stderr=stderr)


def _ssh_base(connection: RemoteConnection) -> list[str]:
    mux_socket = ssh_control_socket_path(connection, create=True)
    if mux_socket is not None:
        control_opts = [
            "-o", "ControlMaster=auto",
            "-o", f"ControlPersist={_SSH_MUX_CONTROL_PERSIST}",
            "-o", f"ControlPath={_escape_ssh_option(str(mux_socket))}",
        ]
    else:
        control_opts = [
            "-o", "ControlMaster=no",
            "-o", "ControlPath=none",
        ]
    return [
        "ssh",
        "-F", "/dev/null",
        "-o", "IdentitiesOnly=yes",
        "-o", "IdentityAgent=none",
        "-o", "PreferredAuthentications=publickey",
        "-o", "GlobalKnownHostsFile=/dev/null",
        *control_opts,
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-i",
        str(private_key_path()),
        "-p",
        str(connection.port),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={_escape_ssh_option(str(known_hosts_path()))}",
        f"{connection.username}@{connection.host}",
    ]


def _is_colab_connection(connection: object) -> bool:
    return str(getattr(connection, "provider", "vast") or "vast").strip().lower() == "colab"


def _require_colab_endpoint(connection: object) -> str:
    endpoint = str(getattr(connection, "colab_endpoint", "") or "").strip()
    if not endpoint or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", endpoint):
        raise RemoteTransportError("Colab execution target has no valid endpoint")
    return endpoint


@asynccontextmanager
async def _connection_channel_slot(connection: RemoteConnection) -> AsyncIterator[Path | None]:
    """Gate all SSH/rsync channels per target (cross-process flock pool for Colab, semaphore for Vast)."""
    if _is_colab_connection(connection):
        from .colab_proxy_bridge import acquire_colab_channel_slot

        endpoint = _require_colab_endpoint(connection)
        async with acquire_colab_channel_slot(endpoint) as slot_path:
            yield slot_path
        return
    sem = _ssh_semaphore(connection)
    if sem is not None:
        async with sem:
            yield None
        return
    yield None


async def _colab_master_died_before_connect(
    connection: RemoteConnection,
    *,
    stderr: str = "",
) -> bool:
    if not _is_colab_connection(connection):
        return False
    lowered = stderr.lower()
    if any(marker in lowered for marker in _AUTH_OR_HOSTKEY_FAILURE_MARKERS):
        return False
    if any(
        marker in lowered
        for marker in (
            "control socket connect",
            "mux_client_request_session",
            "connection closed by unknown",
            "could not resolve hostname colab-runtime",
        )
    ):
        return True
    from .colab_proxy_bridge import colab_control_master

    try:
        return not await colab_control_master.is_connection_master_alive(connection)
    except Exception:
        return True


async def _ssh_base_for_connection(connection: RemoteConnection) -> list[str]:
    if not _is_colab_connection(connection):
        return _ssh_base(connection)
    from .colab_proxy_bridge import colab_control_master

    endpoint = _require_colab_endpoint(connection)
    control_socket = await colab_control_master.ensure_master(connection)
    username = str(getattr(connection, "username", "") or "root").strip() or "root"
    return [
        "ssh",
        "-F", "/dev/null",
        "-o", "IdentitiesOnly=yes",
        "-o", "IdentityAgent=none",
        "-o", "PreferredAuthentications=publickey",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", "ControlMaster=no",
        "-o", f"ControlPath={_escape_ssh_option(str(control_socket))}",
        "-o", "ProxyCommand=false",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=30",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={_escape_ssh_option(str(known_hosts_path()))}",
        "-o", f"HostKeyAlias=colab.{endpoint}",
        f"{username}@colab-runtime",
    ]


async def _run_owned(argv: Sequence[str], destination: Path, *, timeout: float) -> CommandResult:
    """Artifact transfers with a durable, API-death-aware lifecycle."""
    marker = transfer_marker(destination)
    read_fd, write_fd = os.pipe()
    task = None
    try:
        # The inherited lock closes the gap between durable `starting` and
        # child spawn, including controller death inside create_subprocess_exec.
        with transfer_handoff(destination) as handoff_fd:
            generation = launch_generation(destination)
            if not generation or not marker.exists() or json.loads(marker.read_text()) != {
                "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                "handoff": "kernel-lock-v1",
                "generation": generation,
            }:
                raise RemoteTransportError("Result transport requires a freshly prepared ownership fence")
            durable_json(marker, dict(schema=SCHEMA, phase="starting", handoff="kernel-lock-v1",
                                     generation=generation,
                                     destination=str(destination.resolve()),
                                     boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                                     controller=process_identity(os.getpid())))
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(Path(__file__).with_name("transfer_supervisor.py")),
                str(marker), str(read_fd), str(handoff_fd), *argv,
                pass_fds=(read_fd, handoff_fd),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, start_new_session=True,
            )
        os.close(read_fd)
        read_fd = -1
        task = asyncio.create_task(process.communicate())
        try:
            stdout, stderr = await asyncio.wait_for(asyncio.shield(task), timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            # Closing our private pipe asks the still-owned supervisor to stop.
            # Never signal a recovered PID, nor kill the receipt authority.
            os.close(write_fd)
            write_fd = -1
            cleanup = asyncio.create_task(asyncio.wait_for(asyncio.shield(task), 5))
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    continue
                except asyncio.TimeoutError:
                    break
            try:
                cleanup.result()
            except asyncio.TimeoutError:
                pass  # receipt absent => retained fence; no byte reclamation
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise RemoteTransportError("Remote transport timed out") from None
        return CommandResult(int(process.returncode or 0),
                             stdout.decode("utf-8", errors="replace"),
                             stderr.decode("utf-8", errors="replace"))
    finally:
        for fd in (read_fd, write_fd):
            if fd >= 0:
                os.close(fd)


async def cancel_owned_transfer(destination: Path, *, timeout: float = 5.0) -> bool | None:
    """Address the durable destination owner, never signal a PID from disk.

    None means no endpoint was reachable, not proof of writer quiescence. The
    caller must then hold the producer guard and verify the retained fence.
    """
    import socket
    import struct
    from .transfer_supervisor import control_address

    marker = transfer_marker(destination)
    def request():
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
            control.settimeout(timeout)
            try:
                control.connect(control_address(marker))
            except (ConnectionRefusedError, FileNotFoundError):
                return None
            try:
                record = json.loads(marker.read_text())
                pid, uid, _ = struct.unpack('3i', control.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if (uid != os.getuid() or record.get('schema') != SCHEMA
                        or record.get('destination') != str(destination.resolve())
                        or record.get('boot_id') != Path('/proc/sys/kernel/random/boot_id').read_text().strip()
                        or record.get('supervisor') != process_identity(pid)):
                    return False
                control.sendall(b'cancel\n')
                if control.recv(64) != b'quiescent\n':
                    return False
                # ACK follows fsync, but is not itself the quiescence authority.
                # The producer may already have consumed the record; in that
                # case the caller must obtain its guard before accepting absence.
                try:
                    receipt = json.loads(marker.read_text())
                except FileNotFoundError:
                    return None
                from .result_generation import validate_transfer_receipt
                validate_transfer_receipt(receipt, destination)
                if any(receipt.get(key) != record.get(key) for key in
                       ('boot_id', 'controller', 'supervisor', 'destination')):
                    return False
                return True
            except (OSError, ValueError, KeyError):
                return False
    return await asyncio.to_thread(request)


async def _run(argv: Sequence[str], *, input_bytes: bytes | None = None, timeout: float = 60,
               establishment_timeout: float | None = None) -> CommandResult:
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if input_bytes is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    command_started = None
    establishing = establishment_timeout is not None
    # Drain stderr from launch, including while awaiting the authenticated shell.
    # Never parse/log SSH debug output or allow it to fill the pipe.
    stderr_task = asyncio.create_task(process.stderr.read()) if establishing else None
    try:
        if establishing:
            marker = await asyncio.wait_for(process.stdout.readline(), establishment_timeout)
            if marker != b"BMS_COMMAND_READY\n":
                await asyncio.wait_for(process.wait(), timeout=2)
                raise RemoteConnectionError("Remote SSH connection or authentication failed")
            command_started = time.monotonic()
            establishing = False
            async def communicate():
                async def _feed_stdin():
                    if input_bytes is None:
                        return
                    try:
                        process.stdin.write(input_bytes)
                        await process.stdin.drain()
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    finally:
                        try:
                            process.stdin.close()
                        except Exception:
                            pass
                _, stdout = await asyncio.gather(_feed_stdin(), process.stdout.read())
                await process.wait()
                return stdout, await stderr_task
            stdout, stderr = await asyncio.wait_for(communicate(), timeout)
        else:
            stdout, stderr = await asyncio.wait_for(process.communicate(input_bytes), timeout=timeout)
    except BaseException as exc:
        async def stop_group() -> None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
        cleanup = asyncio.create_task(stop_group())
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        cleanup.result()
        if isinstance(exc, asyncio.CancelledError):
            raise
        if not isinstance(exc, asyncio.TimeoutError):
            raise
        if establishment_timeout is not None:
            if establishing:
                raise RemoteConnectionError("Remote SSH establishment timed out") from None
            raise RemoteExecutionTimeout("Remote command execution timed out") from None
        raise RemoteTransportError("Remote transport timed out") from None
    finally:
        if stderr_task is not None:
            if not stderr_task.done():
                stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
    return CommandResult(
        command_started=command_started,
        returncode=int(process.returncode or 0),
        stdout=stdout.decode("utf-8", errors="replace"),
        stderr=stderr.decode("utf-8", errors="replace"),
    )


async def capture_host_key(host: str, port: int) -> tuple[str, str]:
    try:
        scan = await _run(
            ["ssh-keyscan", "-t", "ed25519", "-p", str(port), "-T", "10", host],
            timeout=15,
        )
    except RemoteTransportError as exc:
        if str(exc) != "Remote transport timed out":
            raise
        raise RemoteHostKeyUnavailable("Unable to read the remote SSH host key") from exc
    lines = sorted(
        line.strip()
        for line in scan.stdout.splitlines()
        if line.strip() and not line.startswith("#")
    )
    if not lines:
        raise RemoteHostKeyUnavailable("Unable to read the remote SSH host key")
    if scan.returncode != 0:
        raise RemoteTransportError("Remote SSH host key is malformed")
    line = lines[0]
    parts = line.split()
    if len(parts) < 3:
        raise RemoteTransportError("Remote SSH host key is malformed")
    fingerprint = _host_key_digest(parts[2])
    return line, fingerprint


async def host_key_is_pinned(host: str, port: int) -> bool:
    # Include keys retained after an authentication/root-check failure, before
    # the target's authenticated attachment fingerprint could be committed.
    token = host if port == 22 else f"[{host}]:{port}"
    found = await _run(["ssh-keygen", "-F", token, "-f", str(known_hosts_path())], timeout=5)
    if found.returncode not in (0, 1):
        raise RemoteTransportError("Unable to inspect pinned SSH host keys")
    return found.returncode == 0


async def capture_target_host_key(connection: RemoteConnection) -> tuple[str, str]:
    if _is_colab_connection(connection):
        from .colab_proxy_bridge import capture_colab_host_key

        return await capture_colab_host_key(_require_colab_endpoint(connection))
    return await capture_host_key(connection.host, connection.port)


async def target_host_key_is_pinned(connection: RemoteConnection) -> bool:
    if _is_colab_connection(connection):
        return await host_key_is_pinned(f"colab.{_require_colab_endpoint(connection)}", 22)
    return await host_key_is_pinned(connection.host, connection.port)


def _atomic_write_private_text(path: Path, content: str) -> None:
    """Atomically write 0600 text file via unique temp file, fsync, and os.replace."""
    data = content.encode("utf-8")
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


async def persist_host_key(line: str, fingerprint: str) -> None:
    path = known_hosts_path()
    lock_path = path.with_name(path.name + ".lock")

    def _update() -> None:
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            existing_text = path.read_text(encoding="utf-8") if path.exists() else ""
            existing = existing_text.splitlines()
            host_token = line.split()[0]
            matching = []
            for value in existing:
                stripped = value.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if stripped.split(maxsplit=1)[0] == host_token:
                    matching.append(stripped)
            if matching:
                existing_fingerprints = {
                    _host_key_digest(value.split()[2])
                    for value in matching
                    if len(value.split()) >= 3
                }
                if existing_fingerprints != {fingerprint}:
                    raise RemoteTransportError("Remote SSH host key changed")
                return
            prefix = existing_text
            if prefix and not prefix.endswith("\n"):
                prefix += "\n"
            new_content = prefix + line.rstrip() + "\n"
            _atomic_write_private_text(path, new_content)
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)

    await asyncio.to_thread(_update)


async def prune_host_key(host: str, port: int) -> bool:
    """Remove pinned known_hosts entries for an endpoint whose VM is confirmed gone."""
    path = known_hosts_path()
    lock_path = path.with_name(path.name + ".lock")
    token = host if port == 22 else f"[{host}]:{port}"

    def _prune() -> bool:
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            kept = []
            removed = False
            for line in lines:
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and stripped.split(maxsplit=1)[0] == token:
                    removed = True
                    continue
                kept.append(line)
            if not removed:
                return False
            new_content = ("\n".join(kept) + "\n") if kept else ""
            _atomic_write_private_text(path, new_content)
            return True
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)

    return await asyncio.to_thread(_prune)


async def prune_colab_host_key(endpoint: str) -> bool:
    """Remove pinned known_hosts entries for a Colab runtime endpoint."""
    clean_endpoint = str(endpoint or "").strip()
    if not clean_endpoint or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", clean_endpoint):
        raise RemoteTransportError("Colab execution target has no valid endpoint")
    return await prune_host_key(f"colab.{clean_endpoint}", 22)


# Only fixed messages from our checked-in bootstrap script, never remote logs.
BOOTSTRAP_ERRORS = frozenset(re.findall(r"fail '([^']+)'", Path(__file__).with_name("bootstrap_worker.sh").read_text()))


def _controlled_remote_failure(stdout: str) -> str | None:
    for line in reversed(stdout.splitlines()):
        if line.startswith("BMS_SETUP_ERROR:") and line.removeprefix("BMS_SETUP_ERROR:") in BOOTSTRAP_ERRORS:
            return line.removeprefix("BMS_SETUP_ERROR:")
        missing = re.fullmatch(r"missing:([A-Za-z0-9][A-Za-z0-9._+-]{0,63})", line.strip())
        if missing:
            return f"Remote readiness prerequisite is missing: {missing.group(1)}"
        occupied = re.fullmatch(r"occupied:(/[A-Za-z0-9._/-]{1,499})", line.strip())
        if occupied:
            return f"Remote readiness path is occupied: {occupied.group(1)}"
    return None


def _provision_argv(connection: RemoteConnection, operation_id: str, mode: str,
                    argv: Sequence[str] = ()) -> list[str]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", operation_id):
        raise RemoteTransportError("Invalid provisioning operation identity")
    # No bootstrap upload outside the fence. The exact checked-in stdlib source
    # travels over the already authenticated SSH command channel; caller stdin
    # remains untouched (helper bytes, JSON, or the rsync receiver protocol).
    source = Path(__file__).with_name("_provision_transport.py").read_bytes()
    encoded = base64.b64encode(source).decode("ascii")
    loader = "import base64;exec(compile(base64.b64decode(" + repr(encoded) + "),'<bms-provision-transport>','exec'))"
    return ["python3", "-c", loader, mode, connection.remote_root, operation_id, *map(str, argv)]


async def quiesce_provision(connection: RemoteConnection, operation_id: str) -> bool:
    """Fence late admissions and prove remote provisioning groups have stopped.

    This is intentionally independent of the bound connection's operation so
    restart reconciliation can stop its persisted predecessor. Unknown receipts,
    SSH failure and uncertain process identity retain backend recovery ownership.
    """
    try:
        argv = _provision_argv(connection, operation_id, "quiesce")
        remote_cmd = shlex.join(argv)
        async with _connection_channel_slot(connection):
            ssh_base = await _ssh_base_for_connection(connection)
            result = await _run([*ssh_base, remote_cmd], timeout=60)
            if (
                result.returncode == 255
                and await _should_retry_transport(connection, stderr=result.stderr)
            ):
                ssh_base = await _ssh_base_for_connection(connection)
                result = await _run([*ssh_base, remote_cmd], timeout=60)
        value = json.loads(result.stdout)
        return (result.returncode == 0 and isinstance(value, dict)
                and value.get("schema") == "bms.provision-transport.v1"
                and value.get("operation_id") == operation_id
                and value.get("quiescent") is True)
    except (RemoteTransportError, OSError, ValueError):
        return False


async def run_remote(
    connection: RemoteConnection,
    argv: Sequence[str],
    *,
    timeout: float = 60,
    input_bytes: bytes | None = None,
    establishment_timeout: float | None = None,
) -> CommandResult:
    if not argv or any("\x00" in str(value) for value in argv):
        raise RemoteTransportError("Invalid remote command")
    if connection.provision_operation_id is not None:
        argv = _provision_argv(connection, connection.provision_operation_id, "run", argv)
    remote_command = " ".join(shlex.quote(str(value)) for value in argv)
    options = {}
    if establishment_timeout is not None:
        # The shell marker precedes exec and stdin consumption. Only callers
        # explicitly opting into phased deadlines change their timeout contract.
        remote_command = "printf 'BMS_COMMAND_READY\\n'; exec " + remote_command
        options['establishment_timeout'] = establishment_timeout
    async with _connection_channel_slot(connection):
        for attempt in range(2):
            ssh_base = await _ssh_base_for_connection(connection)
            try:
                result = await _run(
                    [*ssh_base, remote_command],
                    input_bytes=input_bytes,
                    timeout=timeout,
                    **options,
                )
            except RemoteConnectionError:
                if attempt == 0 and await _should_retry_transport(connection):
                    continue
                raise
            if (
                result.returncode == 255
                and attempt == 0
                and await _should_retry_transport(connection, stderr=result.stderr)
            ):
                continue
            break
    if result.returncode == 255:
        raise RemoteConnectionError("Remote SSH connection or authentication failed")
    if result.returncode != 0:
        code = helper_failure_code(result.stderr)
        if code is not None:
            raise RemoteHelperError(code)
        controlled = _controlled_remote_failure(result.stdout)
        detail = result.stderr.strip().splitlines()[-1:] or ["remote command failed"]
        raise RemoteTransportError(controlled or detail[0][:500])
    return result


async def rsync_to_remote(
    connection: RemoteConnection,
    source: Path,
    destination: str,
    *,
    delete: bool = True,
    timeout: float = 3600,
    ownership_directory: Path | None = None,
) -> None:
    source = source.resolve()
    rsync_options = [
        "rsync",
        "--archive",
        "--no-owner",
        "--no-group",
        "--partial",
        "--protect-args",
    ]
    if source.is_dir() and delete:
        rsync_options.append("--delete")
    if connection.provision_operation_id is not None:
        receiver = _provision_argv(connection, connection.provision_operation_id, "run", ["rsync"])
        rsync_options.append("--rsync-path=" + shlex.join(receiver))
    src_arg = str(source) + ("/" if source.is_dir() else "")
    max_attempts = 2 if _can_retry_mux_or_colab(connection, owned=ownership_directory is not None) else 1
    async with _connection_channel_slot(connection):
        for attempt in range(max_attempts):
            ssh_base = await _ssh_base_for_connection(connection)
            ssh_command = " ".join(shlex.quote(value) for value in ssh_base[:-1])
            remote_spec = (
                f"{ssh_base[-1]}:{destination}"
                if _is_colab_connection(connection)
                else f"{connection.username}@{_rsync_host(connection.host)}:{destination}"
            )
            argv = [*rsync_options, "--rsh", ssh_command, src_arg, remote_spec]
            result = (
                await _run_owned(argv, ownership_directory, timeout=timeout)
                if ownership_directory is not None
                else await _run(argv, timeout=timeout)
            )
            if (
                result.returncode in (12, 255)
                and attempt + 1 < max_attempts
                and await _should_retry_transport(connection, stderr=result.stderr)
            ):
                continue
            break
    if result.returncode != 0:
        raise RemoteTransportError((result.stderr.strip() or "rsync upload failed")[-500:])


async def rsync_from_remote(
    connection: RemoteConnection,
    source: str,
    destination: Path,
    *,
    timeout: float = 3600,
) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    dest_arg = str(destination.resolve()) + "/"
    max_attempts = 2 if _can_retry_mux_or_colab(connection) else 1
    async with _connection_channel_slot(connection):
        for attempt in range(max_attempts):
            ssh_base = await _ssh_base_for_connection(connection)
            ssh_command = " ".join(shlex.quote(value) for value in ssh_base[:-1])
            remote_source = (
                f"{ssh_base[-1]}:{source.rstrip('/')}/"
                if _is_colab_connection(connection)
                else f"{connection.username}@{_rsync_host(connection.host)}:{source.rstrip('/')}/"
            )
            result = await _run(
                [
                    "rsync",
                    "--archive",
                    "--no-owner",
                    "--no-group",
                    "--partial",
                    "--protect-args",
                    "--rsh",
                    ssh_command,
                    remote_source,
                    dest_arg,
                ],
                timeout=timeout,
            )
            if (
                result.returncode in (12, 255)
                and attempt + 1 < max_attempts
                and await _should_retry_transport(connection, stderr=result.stderr)
            ):
                continue
            break
    if result.returncode != 0:
        raise RemoteTransportError((result.stderr.strip() or "rsync download failed")[-500:])


async def rsync_selected_from_remote(
    connection: RemoteConnection,
    source: str,
    destination: Path,
    relative_paths: list[str],
    *,
    max_file_bytes: int,
    timeout: float = 3600,
    before_retry: Callable[[], Awaitable[None]] | None = None,
) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    dest_arg = str(destination.resolve()) + "/"
    list_path: Path | None = None
    result: CommandResult | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix="bms-rsync-files-", delete=False) as handle:
            list_path = Path(handle.name)
            for relative_path in relative_paths:
                handle.write(relative_path.encode("utf-8") + b"\0")
        # The result collector has already fenced this generation. Other
        # selected-download users retain their existing transport contract.
        owned_transfer = launch_generation(destination) is not None or transfer_marker(destination).exists()
        max_attempts = _result_rsync_max_attempts()
        backoff_base = _result_rsync_retry_backoff_seconds()

        async def run_selected(argv: list[str]) -> CommandResult:
            if owned_transfer:
                return await _run_owned(argv, destination, timeout=timeout)
            return await _run(argv, timeout=timeout)

        for attempt in range(max_attempts):
            if attempt > 0 and before_retry is not None:
                await before_retry()
            async with _connection_channel_slot(connection):
                ssh_base = await _ssh_base_for_connection(connection)
                if attempt > 0 and owned_transfer:
                    begin_transfer(destination)
                ssh_command = " ".join(shlex.quote(value) for value in ssh_base[:-1])
                remote_source = (
                    f"{ssh_base[-1]}:{source.rstrip('/')}/"
                    if _is_colab_connection(connection)
                    else f"{connection.username}@{_rsync_host(connection.host)}:{source.rstrip('/')}/"
                )
                result = await run_selected(
                    [
                        "rsync",
                        "--archive",
                        "--no-owner",
                        "--no-group",
                        "--partial",
                        "--protect-args",
                        "--compress",
                        f"--compress-level={RSYNC_RESULT_COMPRESS_LEVEL}",
                        f"--skip-compress={RSYNC_RESULT_SKIP_COMPRESS}",
                        "--from0",
                        f"--files-from={list_path}",
                        f"--max-size={int(max_file_bytes)}",
                        "--rsh",
                        ssh_command,
                        remote_source,
                        dest_arg,
                    ],
                )
            if result.returncode == 0:
                break
            if attempt + 1 >= max_attempts:
                break
            can_retry = await _recover_selected_rsync_transport(
                connection,
                returncode=result.returncode,
                stderr=result.stderr,
                attempt=attempt,
            )
            if not can_retry:
                break
            # Prove prior owned writer quiescence before any retry can spawn a
            # new writer; a missing receipt raises GenerationError and retains
            # the ownership fence on disk.
            if owned_transfer:
                end_transfer(destination)
            _cleanup_orphaned_rsync_temps(destination, relative_paths)
            delay = backoff_base * (attempt + 1)
            if delay > 0:
                await asyncio.sleep(delay)
    finally:
        if list_path is not None:
            list_path.unlink(missing_ok=True)
    if result is None or result.returncode != 0:
        detail = result.stderr.strip() if result is not None else ""
        raise RemoteTransportError((detail or "rsync selected download failed")[-500:])


async def probe_readiness(connection: RemoteConnection) -> dict[str, object]:
    root = connection.remote_root
    script = (
        "set -eu; "
        f"mkdir -p {shlex.quote(root)}/{{revisions,runtimes,attempts,incoming,cache}}; "
        f"test -w {shlex.quote(root)}; "
        "for c in python3 bash rsync tar sha256sum java unsquashfs nvidia-smi; do command -v \"$c\" >/dev/null || { echo \"missing:$c\"; exit 20; }; done; "
        f"command -v apptainer >/dev/null || command -v udocker >/dev/null || test -x {shlex.quote(root)}/tools/udocker-1.3.17-bms5/bin/udocker || {{ echo \"missing:apptainer\"; exit 20; }}; "
        "python3 -c 'import json,platform,shutil,subprocess,sys; "
        "g=subprocess.run([\"nvidia-smi\",\"--query-gpu=index,uuid,name,memory.total\",\"--format=csv,noheader,nounits\"],capture_output=True,text=True,check=True); "
        f"print(json.dumps({{\"architecture\":platform.machine(),\"free_bytes\":shutil.disk_usage(sys.argv[1]).free,\"gpus\":[x.strip() for x in g.stdout.splitlines() if x.strip()]}}))' {shlex.quote(root)}"
    )
    result = await run_remote(connection, ["bash", "-c", script], timeout=45)
    try:
        payload = json.loads(result.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise RemoteTransportError("Remote readiness probe returned invalid output") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("gpus"), list):
        raise RemoteTransportError("Remote readiness probe is incomplete")
    return payload
