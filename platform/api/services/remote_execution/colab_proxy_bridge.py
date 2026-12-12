"""Colab single-WebSocket SSH ProxyCommand bridge, ControlMaster pool, and loopback keyscan."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import contextvars
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shlex
import signal
import stat
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable, Sequence
import urllib.parse
import uuid

import aiohttp

from .colab import (
    COLAB_CLIENT_AGENT,
    ColabInventoryError,
    _parse_datetime,
    _validate_endpoint,
    _validate_proxy_url,
    _validate_secret_token,
    ensure_fresh_proxy_credentials,
    load_proxy_credentials,
    proxy_state_path,
)

if TYPE_CHECKING:
    from .transport import RemoteConnection

_PUBKEY_PREFIXES = (
    "ssh-ed25519 ",
    "ssh-rsa ",
    "ecdsa-sha2-",
    "sk-ssh-ed25519@",
    "sk-ecdsa-sha2-",
)
_API_ROOT = str(Path(__file__).resolve().parents[2])
_MAX_CONTROL_SOCKET_BYTES = 86  # 86 + 18-byte OpenSSH mux suffix = 104 <= 107 sun_path limit
_SAMPLE_SOCKET_NAME = "cm-" + ("0" * 24) + ".sock"
_DEFAULT_MAX_CONCURRENT_SLOTS = 6
_DEFAULT_429_COOLDOWN_SECONDS = 10.0
_MAX_DRAIN_TAIL_BYTES = 8192
_BRIDGE_HTTP_STATUS_RE = re.compile(r"WebSocket SSH bridge failed \(HTTP (\d{3})\)")

_CURRENT_COLAB_SLOT_PATH: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "_CURRENT_COLAB_SLOT_PATH",
    default=None,
)


class ColabProxyBridgeError(RuntimeError):
    pass


class _BridgeStopped(Exception):
    """Internal sentinel raised when SIGTERM/SIGHUP/SIGINT requests immediate bridge exit."""


def _escape_ssh_option(value: str) -> str:
    """Escape '%' tokens for OpenSSH options that undergo percent-token expansion."""
    return str(value).replace("%", "%%")


def _endpoint_digest(endpoint: str) -> str:
    clean_endpoint = _validate_endpoint(endpoint)
    return hashlib.sha256(clean_endpoint.encode("utf-8")).hexdigest()[:24]


def build_ssh_websocket_url(proxy_url: str, token: str) -> str:
    parsed = _validate_proxy_url(proxy_url)
    clean_token = _validate_secret_token(token, label="proxy token")
    encoded_token = urllib.parse.quote(clean_token, safe="")
    return (
        f"wss://{parsed.netloc}/colab/ssh"
        f"?colab-runtime-proxy-token={encoded_token}"
        f"&colab-client-agent={COLAB_CLIENT_AGENT}"
        f"&colab-client-agent=ssh-mode-proxy"
    )


def read_ssh_public_key(identity: Path) -> str:
    identity_path = Path(identity).expanduser()
    pub_path = Path(f"{identity_path}.pub")
    raw_line = ""
    if pub_path.is_file():
        for line in pub_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                raw_line = stripped
                break
    else:
        if not identity_path.is_file():
            raise ColabProxyBridgeError("Configured SSH identity file is unavailable")
        completed = subprocess.run(
            ["ssh-keygen", "-y", "-f", str(identity_path)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if completed.returncode != 0:
            raise ColabProxyBridgeError("Unable to derive SSH public key from configured identity")
        for line in completed.stdout.splitlines():
            stripped = line.strip()
            if stripped:
                raw_line = stripped
                break
    if (
        not raw_line
        or "\r" in raw_line
        or "\n" in raw_line
        or not raw_line.startswith(_PUBKEY_PREFIXES)
        or len(raw_line.split()) < 2
    ):
        raise ColabProxyBridgeError("Configured SSH public key is malformed")
    return raw_line


def build_ssh_websocket_headers(public_key: str) -> dict[str, str]:
    cleaned = public_key.strip()
    if not cleaned or "\r" in cleaned or "\n" in cleaned:
        raise ColabProxyBridgeError("SSH public key header is invalid")
    return {
        "X-Colab-Ssh-Pubkey": cleaned,
        "X-Colab-Client-Agent": COLAB_CLIENT_AGENT,
    }


async def _await_with_stop(
    coro: Awaitable[Any],
    stop_event: asyncio.Event | None,
) -> Any:
    if stop_event is None:
        return await coro
    if stop_event.is_set():
        if inspect.iscoroutine(coro):
            coro.close()
        raise _BridgeStopped()
    main_task: asyncio.Task[Any] = asyncio.create_task(coro)  # type: ignore[arg-type]
    stop_task: asyncio.Task[Any] = asyncio.create_task(stop_event.wait())
    try:
        done, pending = await asyncio.wait(
            [main_task, stop_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if stop_task in done and not main_task.done():
            raise _BridgeStopped()
        if main_task in done:
            if stop_event.is_set() and main_task.cancelled():
                raise _BridgeStopped()
            return main_task.result()
        raise _BridgeStopped()
    finally:
        for task in (main_task, stop_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(main_task, stop_task, return_exceptions=True)


async def _sleep_with_stop(delay: float, stop_event: asyncio.Event | None) -> None:
    if stop_event is None:
        await asyncio.sleep(delay)
        return
    if stop_event.is_set():
        raise _BridgeStopped()
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
    except asyncio.TimeoutError:
        return
    raise _BridgeStopped()


@asynccontextmanager
async def _open_colab_websocket(
    ws_url: str,
    headers: dict[str, str],
    *,
    connect_timeout: float = 20.0,
    stop_event: asyncio.Event | None = None,
    retry_on_429: bool = True,
) -> AsyncIterator[Any]:
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=connect_timeout)
    retry_delays = (0.8, 1.5, 2.5, 4.0)
    retryable_statuses = {429, 502, 503, 504} if retry_on_429 else {502, 503, 504}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        ws = None
        for attempt in range(len(retry_delays) + 1):
            if stop_event is not None and stop_event.is_set():
                raise _BridgeStopped()
            try:
                ws = await _await_with_stop(
                    session.ws_connect(
                        ws_url,
                        headers=headers,
                        heartbeat=30.0,
                        max_msg_size=0,
                    ),
                    stop_event,
                )
                break
            except aiohttp.WSServerHandshakeError as exc:
                if exc.status not in retryable_statuses or attempt >= len(retry_delays):
                    raise
                await _sleep_with_stop(retry_delays[attempt], stop_event)
        assert ws is not None
        try:
            yield ws
        finally:
            await ws.close()


async def bridge_streams_to_websocket(
    read_chunk: Callable[[], Awaitable[bytes]],
    write_chunk: Callable[[bytes], Awaitable[None]],
    ws: Any,
    *,
    stop_event: asyncio.Event | None = None,
    half_close_grace: float = 2.0,
) -> None:
    async def upstream() -> None:
        while True:
            data = await read_chunk()
            if not data:
                break
            await ws.send_bytes(data)

    async def downstream() -> None:
        while True:
            msg = await ws.receive()
            if msg.type == aiohttp.WSMsgType.BINARY:
                if msg.data:
                    await write_chunk(bytes(msg.data))
            elif msg.type == aiohttp.WSMsgType.TEXT:
                if msg.data:
                    await write_chunk(str(msg.data).encode("utf-8"))
            elif msg.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSING,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.ERROR,
            ):
                break

    upstream_task: asyncio.Task[Any] = asyncio.create_task(upstream())
    downstream_task: asyncio.Task[Any] = asyncio.create_task(downstream())
    stop_task: asyncio.Task[Any] | None = (
        asyncio.create_task(stop_event.wait()) if stop_event is not None else None
    )
    tasks: list[asyncio.Task[Any]] = [upstream_task, downstream_task]
    if stop_task is not None:
        tasks.append(stop_task)
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        # Preserve half-close semantics: if stdin hits EOF cleanly while the peer may still have
        # in-flight WebSocket replies, wait briefly for downstream to drain before closing WS.
        if (
            upstream_task in done
            and not upstream_task.cancelled()
            and upstream_task.exception() is None
            and downstream_task in pending
            and (stop_task is None or stop_task not in done)
            and half_close_grace > 0
        ):
            wait_targets: list[asyncio.Task[Any]] = [downstream_task]
            if stop_task is not None:
                wait_targets.append(stop_task)
            done2, pending = await asyncio.wait(
                wait_targets,
                timeout=half_close_grace,
                return_when=asyncio.FIRST_COMPLETED,
            )
            done = done | done2

        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        for task in (upstream_task, downstream_task):
            if task in done and not task.cancelled():
                exc = task.exception()
                if exc is not None and not isinstance(
                    exc, (BrokenPipeError, ConnectionResetError, EOFError, OSError)
                ):
                    raise exc
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if not getattr(ws, "closed", False):
            try:
                await ws.close()
            except Exception:
                pass


async def _read_fd(loop: asyncio.AbstractEventLoop, fd: int, size: int = 65536) -> bytes:
    while True:
        try:
            return os.read(fd, size)
        except BlockingIOError:
            ready = asyncio.Event()
            loop.add_reader(fd, ready.set)
            try:
                await ready.wait()
            finally:
                loop.remove_reader(fd)


async def _write_all_fd(loop: asyncio.AbstractEventLoop, fd: int, data: bytes) -> None:
    view = memoryview(data)
    offset = 0
    while offset < len(view):
        try:
            written = os.write(fd, view[offset:])
            if written == 0:
                raise BrokenPipeError("stdout closed")
            offset += written
        except BlockingIOError:
            ready = asyncio.Event()
            loop.add_writer(fd, ready.set)
            try:
                await ready.wait()
            finally:
                loop.remove_writer(fd)


async def run_proxy_bridge(
    *,
    endpoint: str,
    state_file: Path,
    identity: Path,
    connect_timeout: float = 20.0,
    stdin_fd: int = 0,
    stdout_fd: int = 1,
    install_signals: bool = True,
    ws_connector: Callable[[str, dict[str, str]], Any] | None = None,
) -> int:
    try:
        clean_endpoint = _validate_endpoint(endpoint)
        creds = await asyncio.to_thread(
            load_proxy_credentials,
            clean_endpoint,
            state_path=state_file,
        )
        if not creds or not creds.get("proxy_url") or not creds.get("token"):
            raise ColabProxyBridgeError("Colab proxy credentials are missing for endpoint")
        public_key = read_ssh_public_key(identity)
        ws_url = build_ssh_websocket_url(str(creds["proxy_url"]), str(creds["token"]))
        headers = build_ssh_websocket_headers(public_key)
    except (ColabInventoryError, ColabProxyBridgeError, OSError) as exc:
        print(f"colab_proxy_bridge: {exc}", file=sys.stderr)
        return 1

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    installed_signals: list[signal.Signals] = []
    if install_signals:
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop_event.set)
                installed_signals.append(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass

    prev_stdin_blocking = os.get_blocking(stdin_fd)
    prev_stdout_blocking = os.get_blocking(stdout_fd)
    os.set_blocking(stdin_fd, False)
    os.set_blocking(stdout_fd, False)
    try:
        if ws_connector is not None:
            connector = ws_connector(ws_url, headers)
            ws = await _await_with_stop(connector.__aenter__(), stop_event)
            exc_info: tuple[Any, Any, Any] = (None, None, None)
            try:
                await bridge_streams_to_websocket(
                    lambda: _read_fd(loop, stdin_fd),
                    lambda data: _write_all_fd(loop, stdout_fd, data),
                    ws,
                    stop_event=stop_event,
                )
            except BaseException:
                exc_info = sys.exc_info()
                raise
            finally:
                await connector.__aexit__(*exc_info)
        else:
            async with _open_colab_websocket(
                ws_url,
                headers,
                connect_timeout=connect_timeout,
                stop_event=stop_event,
            ) as ws:
                await bridge_streams_to_websocket(
                    lambda: _read_fd(loop, stdin_fd),
                    lambda data: _write_all_fd(loop, stdout_fd, data),
                    ws,
                    stop_event=stop_event,
                )
        return 0
    except _BridgeStopped:
        return 0
    except aiohttp.WSServerHandshakeError as exc:
        # Never print ws_url or headers; emit only the numeric HTTP status for upstream handling.
        print(
            f"colab_proxy_bridge: WebSocket SSH bridge failed (HTTP {int(exc.status)})",
            file=sys.stderr,
        )
        return 1
    except Exception:
        print("colab_proxy_bridge: WebSocket SSH bridge failed", file=sys.stderr)
        return 1
    finally:
        for sig in installed_signals:
            try:
                loop.remove_signal_handler(sig)
            except Exception:
                pass
        try:
            os.set_blocking(stdin_fd, prev_stdin_blocking)
        except OSError:
            pass
        try:
            os.set_blocking(stdout_fd, prev_stdout_blocking)
        except OSError:
            pass


def _socket_dir_fits_sun_path(path: Path) -> bool:
    return len(str(path / _SAMPLE_SOCKET_NAME).encode("utf-8")) <= _MAX_CONTROL_SOCKET_BYTES


def _ensure_private_dir(path: Path, *, verify_owned: bool = False) -> Path:
    if verify_owned and path.exists():
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ColabProxyBridgeError("Colab control socket directory is not a regular directory")
        if st.st_uid != os.getuid():
            raise ColabProxyBridgeError("Colab control socket directory is owned by another user")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if verify_owned:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise ColabProxyBridgeError("Colab control socket directory ownership verification failed")
    os.chmod(path, 0o700)
    return path


def _short_runtime_control_dir(*, namespace: str | None = None) -> Path:
    xdg = os.getenv("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        xdg_root = Path(xdg).expanduser()
        try:
            if xdg_root.exists():
                st = os.lstat(xdg_root)
                if (
                    stat.S_ISDIR(st.st_mode)
                    and not stat.S_ISLNK(st.st_mode)
                    and st.st_uid == os.getuid()
                ):
                    root_cand = xdg_root / "bms-colab"
                    cand = root_cand / namespace if namespace else root_cand
                    if _socket_dir_fits_sun_path(cand):
                        _ensure_private_dir(root_cand, verify_owned=True)
                        return _ensure_private_dir(cand, verify_owned=True)
        except OSError:
            pass
    base = Path(f"/tmp/bms-colab-{os.getuid()}")
    _ensure_private_dir(base, verify_owned=True)
    cand = base / namespace if namespace else base
    if not _socket_dir_fits_sun_path(cand):
        cand = base
    return _ensure_private_dir(cand, verify_owned=True)


def control_socket_dir() -> Path:
    configured = os.getenv("BMS_COLAB_CONTROL_DIR", "").strip()
    if configured:
        primary = Path(configured).expanduser()
        if _socket_dir_fits_sun_path(primary):
            return _ensure_private_dir(primary)
        cfg_hash = hashlib.sha256(str(primary).encode("utf-8")).hexdigest()[:8]
        return _short_runtime_control_dir(namespace=cfg_hash)
    primary = Path.home() / ".local" / "state" / "biomodstack" / "colab-ssh"
    if _socket_dir_fits_sun_path(primary):
        return _ensure_private_dir(primary)
    return _short_runtime_control_dir()


def colab_ssh_max_concurrent() -> int:
    raw = os.getenv("BMS_COLAB_SSH_MAX_CONCURRENT", str(_DEFAULT_MAX_CONCURRENT_SLOTS)).strip()
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_MAX_CONCURRENT_SLOTS
    return value if value >= 1 else _DEFAULT_MAX_CONCURRENT_SLOTS


def colab_slot_dir(endpoint: str) -> Path:
    digest = _endpoint_digest(endpoint)
    slots_root = _ensure_private_dir(control_socket_dir() / "slots")
    return _ensure_private_dir(slots_root / digest)


async def _acquire_file_lock_async(
    lock_path: Path,
    *,
    poll_interval: float = 0.05,
) -> int:
    """Cancellation-safe non-blocking exclusive flock loop (never leaks an open FD on cancel)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                await asyncio.sleep(poll_interval)
            except InterruptedError:
                continue
    except BaseException:
        os.close(fd)
        raise


def _release_file_lock_sync(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@asynccontextmanager
async def acquire_colab_channel_slot(
    endpoint: str,
    *,
    poll_interval: float = 0.05,
) -> AsyncIterator[Path]:
    """Acquire one cross-process OpenSSH multiplex session slot for a Colab endpoint."""
    slot_dir = colab_slot_dir(endpoint)
    limit = colab_ssh_max_concurrent()
    fd = -1
    acquired_path: Path | None = None
    ctx_token: contextvars.Token[Path | None] | None = None
    try:
        while True:
            for idx in range(limit):
                slot_path = slot_dir / f"slot-{idx}.lock"
                cand_fd = os.open(str(slot_path), os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    os.fchmod(cand_fd, 0o600)
                    fcntl.flock(cand_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fd = cand_fd
                    acquired_path = slot_path
                    break
                except BlockingIOError:
                    os.close(cand_fd)
                except BaseException:
                    os.close(cand_fd)
                    raise
            if fd >= 0:
                break
            await asyncio.sleep(poll_interval)
        assert acquired_path is not None
        ctx_token = _CURRENT_COLAB_SLOT_PATH.set(acquired_path)
        yield acquired_path
    finally:
        if ctx_token is not None:
            _CURRENT_COLAB_SLOT_PATH.reset(ctx_token)
        if fd >= 0:
            _release_file_lock_sync(fd)


def count_active_colab_slots(
    endpoint: str,
    *,
    exclude_slot_path: Path | None = None,
) -> int:
    """Count active cross-process Colab SSH/rsync slot locks for an endpoint."""
    slot_dir = colab_slot_dir(endpoint)
    if not slot_dir.is_dir():
        return 0
    active = 0
    for slot_path in sorted(slot_dir.glob("slot-*.lock")):
        if exclude_slot_path is not None and slot_path == exclude_slot_path:
            continue
        try:
            probe_fd = os.open(str(slot_path), os.O_RDWR)
        except OSError:
            continue
        try:
            fcntl.flock(probe_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.flock(probe_fd, fcntl.LOCK_UN)
        except BlockingIOError:
            active += 1
        except OSError:
            pass
        finally:
            os.close(probe_fd)
    return active


def _write_private_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(serialized)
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


def _read_private_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return None
        parsed = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _proc_stat_fields(pid: int) -> tuple[int, str] | None:
    """Return (pgrp, starttime) for pid from Linux /proc/<pid>/stat, or None if unavailable."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        rparen = raw.rfind(")")
        if rparen < 0:
            return None
        fields = raw[rparen + 2 :].split()
        # After '(comm) ', field 0 is state, field 1 is ppid, field 2 is pgrp, field 19 is starttime.
        if len(fields) <= 19:
            return None
        return int(fields[2]), str(fields[19])
    except (OSError, ValueError):
        return None


def _proc_cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\x00", b" ").decode("utf-8", errors="replace")


def _proc_owned_by_me(pid: int) -> bool:
    try:
        return os.lstat(f"/proc/{pid}").st_uid == os.getuid()
    except OSError:
        return False


def _pgid_matches_colab_master(
    pid: int | None,
    pgid: int,
    *,
    socket_path: Path,
    endpoint: str,
    expected_starttime: str | None = None,
) -> bool:
    if pgid <= 1 or pgid == os.getpgrp():
        return False
    sock_str = str(socket_path)
    markers = (sock_str, "colab-runtime", "colab_proxy_bridge", endpoint)
    if pid is not None and pid > 1 and _proc_owned_by_me(pid):
        stat_info = _proc_stat_fields(pid)
        if stat_info is not None:
            proc_pgrp, proc_start = stat_info
            if expected_starttime:
                if proc_start == expected_starttime and proc_pgrp == pgid:
                    return True
            else:
                cmdline = _proc_cmdline(pid)
                if proc_pgrp == pgid and any(m and m in cmdline for m in markers):
                    return True
    # Fallback: ssh leader may have exited while child colab_proxy_bridge remains in pgid.
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return False
    try:
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            cand_pid = int(entry.name)
            if cand_pid <= 1 or not _proc_owned_by_me(cand_pid):
                continue
            stat_info = _proc_stat_fields(cand_pid)
            if stat_info is None or stat_info[0] != pgid:
                continue
            cmdline = _proc_cmdline(cand_pid)
            if any(m and m in cmdline for m in markers):
                return True
    except OSError:
        return False
    return False


async def _drain_stream_bounded(
    stream: asyncio.StreamReader,
    *,
    max_tail_bytes: int = _MAX_DRAIN_TAIL_BYTES,
) -> bytes:
    """Drain subprocess stdout/stderr in bounded chunks, retaining at most the final max_tail_bytes."""
    tail = bytearray()
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        tail.extend(chunk)
        if len(tail) > max_tail_bytes:
            del tail[:-max_tail_bytes]
    return bytes(tail)


def _extract_bridge_http_status(stderr_tail: bytes) -> int | None:
    if not stderr_tail:
        return None
    text = stderr_tail.decode("utf-8", errors="replace")
    matches = _BRIDGE_HTTP_STATUS_RE.findall(text)
    if not matches:
        return None
    try:
        return int(matches[-1])
    except ValueError:
        return None


async def _ensure_fresh_creds(endpoint: str, *, force_refresh: bool = False) -> dict[str, Any]:
    if not force_refresh:
        return await ensure_fresh_proxy_credentials(endpoint)
    try:
        return await ensure_fresh_proxy_credentials(endpoint, force_refresh=True)
    except TypeError:
        return await ensure_fresh_proxy_credentials(endpoint)


@dataclass
class _ControlMasterRecord:
    endpoint: str
    socket_path: Path
    process: asyncio.subprocess.Process | None
    username: str
    token_expires_at: str
    drain_tasks: tuple[asyncio.Task[Any], ...] = ()
    pid: int | None = None
    pgid: int | None = None


class ColabControlMasterManager:
    """Maintains one multiplexed OpenSSH ControlMaster per Colab endpoint."""

    def __init__(self) -> None:
        self._masters: dict[str, _ControlMasterRecord] = {}
        self._locks: dict[tuple[int, str], asyncio.Lock] = {}
        self._cooldowns: dict[str, float] = {}

    def _lock_for(self, endpoint: str) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        stale = [key for key in self._locks if key[0] != loop_id]
        for key in stale:
            self._locks.pop(key, None)
        lock_key = (loop_id, endpoint)
        lock = self._locks.get(lock_key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[lock_key] = lock
        return lock

    def socket_path_for(self, endpoint: str) -> Path:
        digest = _endpoint_digest(endpoint)
        return control_socket_dir() / f"cm-{digest}.sock"

    @staticmethod
    def _meta_path_for(socket_path: Path) -> Path:
        return socket_path.with_suffix(".meta.json")

    @staticmethod
    def _cooldown_path_for(socket_path: Path) -> Path:
        return socket_path.with_suffix(".cooldown.json")

    @staticmethod
    def _cooldown_seconds() -> float:
        raw = os.getenv(
            "BMS_COLAB_429_COOLDOWN_SECONDS",
            str(_DEFAULT_429_COOLDOWN_SECONDS),
        ).strip()
        try:
            value = float(raw)
        except ValueError:
            return _DEFAULT_429_COOLDOWN_SECONDS
        return max(0.0, value)

    def _read_meta_unlocked(self, socket_path: Path) -> dict[str, Any] | None:
        return _read_private_json(self._meta_path_for(socket_path))

    def _write_meta_unlocked(
        self,
        *,
        endpoint: str,
        socket_path: Path,
        process: asyncio.subprocess.Process,
        username: str,
        token_expires_at: str,
    ) -> tuple[int, int]:
        pid = int(process.pid)
        try:
            pgid = int(os.getpgid(pid))
        except OSError:
            pgid = pid
        stat_info = _proc_stat_fields(pid)
        starttime = stat_info[1] if stat_info is not None else None
        payload: dict[str, Any] = {
            "version": 1,
            "endpoint": endpoint,
            "pid": pid,
            "pgid": pgid,
            "starttime": starttime,
            "username": username,
            "token_expires_at": token_expires_at,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "socket_path": str(socket_path),
        }
        _write_private_json_atomic(self._meta_path_for(socket_path), payload)
        return pid, pgid

    def _clear_meta_unlocked(self, socket_path: Path) -> None:
        try:
            self._meta_path_for(socket_path).unlink(missing_ok=True)
        except OSError:
            pass

    def _get_cooldown_until_unlocked(self, endpoint: str, socket_path: Path) -> float:
        until = self._cooldowns.get(endpoint, 0.0)
        disk = _read_private_json(self._cooldown_path_for(socket_path))
        if disk is not None:
            try:
                disk_until = float(disk.get("until", 0.0))
                if disk_until > until:
                    until = disk_until
            except (TypeError, ValueError):
                pass
        return until

    def _set_cooldown_unlocked(self, endpoint: str, socket_path: Path, seconds: float) -> None:
        if seconds <= 0:
            self._clear_cooldown_unlocked(endpoint, socket_path)
            return
        until = time.time() + seconds
        self._cooldowns[endpoint] = until
        try:
            _write_private_json_atomic(
                self._cooldown_path_for(socket_path),
                {"endpoint": endpoint, "until": until, "reason": "http_429"},
            )
        except OSError:
            pass

    def _clear_cooldown_unlocked(self, endpoint: str, socket_path: Path) -> None:
        self._cooldowns.pop(endpoint, None)
        try:
            self._cooldown_path_for(socket_path).unlink(missing_ok=True)
        except OSError:
            pass

    @asynccontextmanager
    async def endpoint_lock(self, endpoint: str) -> AsyncIterator[Path]:
        """Acquire both in-process and cross-process cancellation-safe locks for an endpoint."""
        clean_endpoint = _validate_endpoint(endpoint)
        async with self._lock_for(clean_endpoint):
            socket_path = self.socket_path_for(clean_endpoint)
            lock_path = socket_path.with_name(f"{socket_path.name}.lock")
            lock_fd = await _acquire_file_lock_async(lock_path)
            try:
                yield socket_path
            finally:
                _release_file_lock_sync(lock_fd)

    def build_proxy_command(
        self,
        endpoint: str,
        *,
        state_file: Path,
        identity: Path,
    ) -> str:
        clean_endpoint = _validate_endpoint(endpoint)
        return shlex.join(
            [
                sys.executable,
                "-m",
                "services.remote_execution.colab_proxy_bridge",
                "--endpoint",
                clean_endpoint,
                "--state-file",
                str(state_file),
                "--identity",
                str(identity),
            ]
        )

    def build_master_argv(
        self,
        connection: RemoteConnection,
        *,
        socket_path: Path,
        state_file: Path,
        identity: Path,
    ) -> list[str]:
        from .transport import known_hosts_path

        endpoint = _validate_endpoint(str(getattr(connection, "colab_endpoint", "") or ""))
        username = str(getattr(connection, "username", "") or "root").strip() or "root"
        proxy_command = self.build_proxy_command(
            endpoint,
            state_file=state_file,
            identity=identity,
        )
        return [
            "ssh",
            "-F", "/dev/null",
            "-N",
            "-o", "IdentitiesOnly=yes",
            "-o", "IdentityAgent=none",
            "-o", "PreferredAuthentications=publickey",
            "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=30",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={_escape_ssh_option(str(known_hosts_path()))}",
            "-o", f"HostKeyAlias=colab.{endpoint}",
            "-o", "ControlMaster=yes",
            "-o", "ControlPersist=no",
            "-o", f"ControlPath={_escape_ssh_option(str(socket_path))}",
            "-o", "ServerAliveInterval=20",
            "-o", "ServerAliveCountMax=3",
            "-o", "ExitOnForwardFailure=yes",
            "-o", f"ProxyCommand={_escape_ssh_option(proxy_command)}",
            "-i", str(identity),
            f"{username}@colab-runtime",
        ]

    def _master_env(self) -> dict[str, str]:
        env = os.environ.copy()
        existing = env.get("PYTHONPATH", "")
        entries = [part for part in existing.split(os.pathsep) if part]
        if _API_ROOT not in entries:
            entries.insert(0, _API_ROOT)
        env["PYTHONPATH"] = os.pathsep.join(entries)
        return env

    async def _run_control_command(
        self,
        socket_path: Path,
        action: str,
        *,
        username: str = "root",
        timeout: float = 5.0,
    ) -> int:
        from .transport import RemoteTransportError, _run

        try:
            result = await _run(
                [
                    "ssh",
                    "-F", "/dev/null",
                    "-o", "BatchMode=yes",
                    "-S", _escape_ssh_option(str(socket_path)),
                    "-O", action,
                    f"{username}@colab-runtime",
                ],
                timeout=timeout,
            )
            return result.returncode
        except (RemoteTransportError, OSError):
            return 255

    async def _is_master_alive(self, socket_path: Path, username: str = "root") -> bool:
        if not socket_path.exists():
            return False
        return await self._run_control_command(socket_path, "check", username=username) == 0

    async def is_connection_master_alive(self, connection: RemoteConnection) -> bool:
        endpoint = _validate_endpoint(str(getattr(connection, "colab_endpoint", "") or ""))
        username = str(getattr(connection, "username", "") or "root").strip() or "root"
        socket_path = self.socket_path_for(endpoint)
        return await self._is_master_alive(socket_path, username=username)

    async def _spawn_master(
        self,
        argv: Sequence[str],
        env: dict[str, str],
    ) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            env=env,
        )

    async def _stop_cross_process_pgid(
        self,
        meta: dict[str, Any] | None,
        *,
        socket_path: Path,
        endpoint: str,
    ) -> None:
        if not isinstance(meta, dict):
            return
        try:
            pgid = int(meta.get("pgid") or 0)
        except (TypeError, ValueError):
            return
        pid_raw = meta.get("pid")
        try:
            pid = int(pid_raw) if pid_raw is not None else None
        except (TypeError, ValueError):
            pid = None
        starttime_raw = meta.get("starttime")
        expected_starttime = str(starttime_raw) if starttime_raw else None
        if not _pgid_matches_colab_master(
            pid,
            pgid,
            socket_path=socket_path,
            endpoint=endpoint,
            expected_starttime=expected_starttime,
        ):
            return
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                return
            await asyncio.sleep(0.05)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    async def _stop_process_and_socket(
        self,
        socket_path: Path,
        process: asyncio.subprocess.Process | None,
        *,
        username: str = "root",
        drain_tasks: tuple[asyncio.Task[Any], ...] = (),
        meta: dict[str, Any] | None = None,
        endpoint: str = "",
    ) -> None:
        if socket_path.exists():
            await self._run_control_command(socket_path, "exit", username=username, timeout=5.0)
        if process is not None and process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    await asyncio.wait_for(process.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    await process.wait()
        elif process is None and meta is not None and endpoint:
            await self._stop_cross_process_pgid(
                meta,
                socket_path=socket_path,
                endpoint=endpoint,
            )
        for task in drain_tasks:
            if not task.done():
                task.cancel()
        if drain_tasks:
            await asyncio.gather(*drain_tasks, return_exceptions=True)
        try:
            socket_path.unlink(missing_ok=True)
        except OSError:
            pass
        self._clear_meta_unlocked(socket_path)

    async def _shielded_stop_process_and_socket(
        self,
        socket_path: Path,
        process: asyncio.subprocess.Process | None,
        *,
        username: str = "root",
        drain_tasks: tuple[asyncio.Task[Any], ...] = (),
        meta: dict[str, Any] | None = None,
        endpoint: str = "",
    ) -> None:
        cleanup = asyncio.create_task(
            self._stop_process_and_socket(
                socket_path,
                process,
                username=username,
                drain_tasks=drain_tasks,
                meta=meta,
                endpoint=endpoint,
            )
        )
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        await cleanup

    def _token_expired(self, expires_at: str) -> bool:
        parsed = _parse_datetime(expires_at)
        if parsed is None:
            return True
        return parsed <= datetime.now(timezone.utc)

    async def ensure_master(
        self,
        connection: RemoteConnection,
        *,
        connect_timeout: float = 30.0,
    ) -> Path:
        endpoint = _validate_endpoint(str(getattr(connection, "colab_endpoint", "") or ""))
        username = str(getattr(connection, "username", "") or "root").strip() or "root"
        async with self.endpoint_lock(endpoint) as socket_path:
            return await self._ensure_master_locked(
                connection,
                endpoint=endpoint,
                username=username,
                socket_path=socket_path,
                connect_timeout=connect_timeout,
            )

    def _current_exclude_slot_for(self, endpoint: str) -> Path | None:
        slot_path = _CURRENT_COLAB_SLOT_PATH.get()
        if slot_path is None:
            return None
        try:
            if slot_path.parent == colab_slot_dir(endpoint):
                return slot_path
        except Exception:
            return None
        return None

    async def _ensure_master_locked(
        self,
        connection: RemoteConnection,
        *,
        endpoint: str,
        username: str,
        socket_path: Path,
        connect_timeout: float,
    ) -> Path:
        from .transport import RemoteConnectionError, private_key_path

        try:
            creds = await _ensure_fresh_creds(endpoint, force_refresh=False)
        except ColabInventoryError as exc:
            raise RemoteConnectionError(str(exc)) from exc

        record = self._masters.get(endpoint)
        meta = self._read_meta_unlocked(socket_path)
        if record is not None and meta is not None:
            meta_pid = meta.get("pid")
            local_pid = record.pid if record.pid is not None else getattr(record.process, "pid", None)
            if meta_pid is not None and local_pid is not None and int(meta_pid) != int(local_pid):
                # Another process replaced the ControlMaster; drop our stale local record.
                stale = self._masters.pop(endpoint, None)
                if stale is not None:
                    for task in stale.drain_tasks:
                        if not task.done():
                            task.cancel()
                    if stale.drain_tasks:
                        await asyncio.gather(*stale.drain_tasks, return_exceptions=True)
                record = None

        if socket_path.exists() and await self._is_master_alive(socket_path, username):
            self._clear_cooldown_unlocked(endpoint, socket_path)
            effective_expires_at: str | None = None
            if record is not None:
                effective_expires_at = record.token_expires_at
            elif meta is not None and meta.get("token_expires_at"):
                effective_expires_at = str(meta.get("token_expires_at") or "")
            needs_recycle = (
                effective_expires_at is not None
                and self._token_expired(effective_expires_at)
                and effective_expires_at != str(creds.get("expires_at", ""))
            )
            if not needs_recycle:
                return socket_path
            # Never kill active multiplexed SSH/rsync transfers during token TTL rotation;
            # Colab validates proxy tokens at WebSocket handshake, not mid-stream.
            other_active = count_active_colab_slots(
                endpoint,
                exclude_slot_path=self._current_exclude_slot_for(endpoint),
            )
            if other_active > 0:
                return socket_path
        else:
            cooldown_until = self._get_cooldown_until_unlocked(endpoint, socket_path)
            if cooldown_until > time.time():
                raise RemoteConnectionError(
                    "Colab SSH ControlMaster rate-limited (HTTP 429); cooling down before retry"
                )
            if cooldown_until > 0.0:
                # Prior HTTP 429 cooldown has elapsed: force-refresh proxy credentials so we
                # rotate out a throttled cached token instead of reusing it until TTL expiry.
                try:
                    creds = await _ensure_fresh_creds(endpoint, force_refresh=True)
                except ColabInventoryError as exc:
                    raise RemoteConnectionError(str(exc)) from exc

        if record is not None:
            self._masters.pop(endpoint, None)
            await self._stop_process_and_socket(
                record.socket_path,
                record.process,
                username=record.username,
                drain_tasks=record.drain_tasks,
                meta=meta,
                endpoint=endpoint,
            )
        elif socket_path.exists() or meta is not None:
            await self._stop_process_and_socket(
                socket_path,
                None,
                username=str((meta or {}).get("username") or username),
                meta=meta,
                endpoint=endpoint,
            )

        state_file = proxy_state_path()
        identity = private_key_path()
        for spawn_attempt in range(2):
            master_argv = self.build_master_argv(
                connection,
                socket_path=socket_path,
                state_file=state_file,
                identity=identity,
            )
            process = await self._spawn_master(master_argv, self._master_env())
            stdout_task: asyncio.Task[bytes] | None = (
                asyncio.create_task(_drain_stream_bounded(process.stdout))
                if process.stdout is not None
                else None
            )
            stderr_task: asyncio.Task[bytes] | None = (
                asyncio.create_task(_drain_stream_bounded(process.stderr))
                if process.stderr is not None
                else None
            )
            drain_tasks = tuple(t for t in (stdout_task, stderr_task) if t is not None)
            recorded = False
            cleaned_up = False
            try:
                deadline = time.monotonic() + connect_timeout
                while time.monotonic() < deadline:
                    if process.returncode is not None:
                        stderr_tail = b""
                        if stderr_task is not None:
                            try:
                                stderr_tail = await asyncio.wait_for(
                                    asyncio.shield(stderr_task),
                                    timeout=1.0,
                                )
                            except Exception:
                                stderr_tail = b""
                        await self._stop_process_and_socket(
                            socket_path,
                            process,
                            username=username,
                            drain_tasks=drain_tasks,
                        )
                        cleaned_up = True
                        bridge_status = _extract_bridge_http_status(stderr_tail)
                        if bridge_status == 429:
                            self._set_cooldown_unlocked(
                                endpoint,
                                socket_path,
                                self._cooldown_seconds(),
                            )
                            raise RemoteConnectionError(
                                "Colab SSH ControlMaster rate-limited (HTTP 429); cooling down before retry"
                            )
                        if bridge_status in (401, 403) and spawn_attempt == 0:
                            try:
                                creds = await _ensure_fresh_creds(endpoint, force_refresh=True)
                            except ColabInventoryError as exc:
                                raise RemoteConnectionError(str(exc)) from exc
                            break
                        raise RemoteConnectionError("Colab SSH ControlMaster failed to establish")
                    if socket_path.exists() and await self._is_master_alive(socket_path, username):
                        self._clear_cooldown_unlocked(endpoint, socket_path)
                        token_expires_at = str(creds.get("expires_at", ""))
                        pid, pgid = self._write_meta_unlocked(
                            endpoint=endpoint,
                            socket_path=socket_path,
                            process=process,
                            username=username,
                            token_expires_at=token_expires_at,
                        )
                        self._masters[endpoint] = _ControlMasterRecord(
                            endpoint=endpoint,
                            socket_path=socket_path,
                            process=process,
                            username=username,
                            token_expires_at=token_expires_at,
                            drain_tasks=drain_tasks,
                            pid=pid,
                            pgid=pgid,
                        )
                        recorded = True
                        return socket_path
                    await asyncio.sleep(0.05)
                else:
                    await self._stop_process_and_socket(
                        socket_path,
                        process,
                        username=username,
                        drain_tasks=drain_tasks,
                    )
                    cleaned_up = True
                    raise RemoteConnectionError("Colab SSH ControlMaster timed out")
            except BaseException:
                if not recorded and not cleaned_up:
                    await self._shielded_stop_process_and_socket(
                        socket_path,
                        process,
                        username=username,
                        drain_tasks=drain_tasks,
                    )
                raise

        raise RemoteConnectionError("Colab SSH ControlMaster failed to establish")

    async def _close_master_locked(self, clean_endpoint: str, socket_path: Path) -> None:
        meta = self._read_meta_unlocked(socket_path)
        self._clear_cooldown_unlocked(clean_endpoint, socket_path)
        record = self._masters.pop(clean_endpoint, None)
        if record is not None:
            await self._stop_process_and_socket(
                record.socket_path,
                record.process,
                username=record.username,
                drain_tasks=record.drain_tasks,
                meta=meta,
                endpoint=clean_endpoint,
            )
            return
        if socket_path.exists() or meta is not None:
            await self._stop_process_and_socket(
                socket_path,
                None,
                username=str((meta or {}).get("username") or "root"),
                meta=meta,
                endpoint=clean_endpoint,
            )

    async def close_master(self, endpoint: str) -> None:
        if not isinstance(endpoint, str) or not endpoint.strip():
            return
        clean_endpoint = _validate_endpoint(endpoint)
        async with self.endpoint_lock(clean_endpoint) as socket_path:
            await self._close_master_locked(clean_endpoint, socket_path)

    async def close_all(self) -> None:
        for endpoint in list(self._masters.keys()):
            try:
                await self.close_master(endpoint)
            except Exception:
                pass


colab_control_master = ColabControlMasterManager()


async def capture_colab_host_key(
    endpoint: str,
    *,
    identity: Path | None = None,
    connect_timeout: float = 30.0,
    ws_connector: Callable[[str, dict[str, str]], Any] | None = None,
) -> tuple[str, str]:
    from .transport import (
        RemoteHostKeyUnavailable,
        RemoteTransportError,
        _host_key_digest,
        _run,
        private_key_path,
    )

    clean_endpoint = _validate_endpoint(endpoint)
    async with colab_control_master.endpoint_lock(clean_endpoint) as socket_path:
        if ws_connector is None:
            await colab_control_master._close_master_locked(clean_endpoint, socket_path)

        identity_path = identity if identity is not None else private_key_path()
        try:
            public_key = read_ssh_public_key(identity_path)
            headers = build_ssh_websocket_headers(public_key)
        except (ColabInventoryError, ColabProxyBridgeError) as exc:
            raise RemoteTransportError(str(exc)) from exc

        max_attempts = 2 if ws_connector is None else 1
        scan = None
        for attempt in range(max_attempts):
            try:
                creds = await _ensure_fresh_creds(clean_endpoint, force_refresh=(attempt > 0))
            except ColabInventoryError as exc:
                raise RemoteHostKeyUnavailable("Unable to read the remote SSH host key") from exc
            try:
                ws_url = build_ssh_websocket_url(str(creds["proxy_url"]), str(creds["token"]))
            except (ColabInventoryError, ColabProxyBridgeError) as exc:
                raise RemoteTransportError(str(exc)) from exc

            handled = False
            active_tasks: list[asyncio.Task[Any]] = []
            ws_auth_rejected = False

            async def handle_tcp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                nonlocal handled, ws_auth_rejected
                if handled:
                    writer.close()
                    try:
                        await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
                    except (OSError, asyncio.TimeoutError):
                        pass
                    return
                handled = True
                task = asyncio.current_task()
                if task is not None:
                    active_tasks.append(task)
                try:
                    connector = (
                        ws_connector(ws_url, headers)
                        if ws_connector is not None
                        else _open_colab_websocket(
                            ws_url,
                            headers,
                            connect_timeout=connect_timeout,
                            retry_on_429=(attempt > 0),
                        )
                    )
                    async with connector as ws:
                        async def write_tcp(data: bytes) -> None:
                            writer.write(data)
                            await writer.drain()

                        await bridge_streams_to_websocket(
                            lambda: reader.read(65536),
                            write_tcp,
                            ws,
                        )
                except aiohttp.WSServerHandshakeError as exc:
                    if exc.status in (401, 403, 429):
                        ws_auth_rejected = True
                except Exception:
                    pass
                finally:
                    writer.close()
                    try:
                        await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
                    except (OSError, asyncio.TimeoutError):
                        pass

            server = await asyncio.start_server(handle_tcp, host="127.0.0.1", port=0)
            try:
                port = int(server.sockets[0].getsockname()[1])
                try:
                    scan = await _run(
                        ["ssh-keyscan", "-t", "ed25519", "-p", str(port), "-T", "25", "127.0.0.1"],
                        timeout=connect_timeout,
                    )
                except RemoteTransportError as exc:
                    if str(exc) != "Remote transport timed out":
                        raise
                    raise RemoteHostKeyUnavailable("Unable to read the remote SSH host key") from exc
            finally:
                # Python 3.12+: cancel and await active client tasks BEFORE server.wait_closed()
                # so wait_closed() never deadlocks waiting for a hung handle_tcp task.
                for task in list(active_tasks):
                    if not task.done():
                        task.cancel()
                if active_tasks:
                    await asyncio.gather(*active_tasks, return_exceptions=True)
                server.close()
                await server.wait_closed()

            lines = sorted(
                line.strip()
                for line in scan.stdout.splitlines()
                if line.strip() and not line.startswith("#")
            )
            if lines:
                break
            if ws_auth_rejected and attempt + 1 < max_attempts:
                continue
            break

    assert scan is not None
    lines = sorted(
        line.strip()
        for line in scan.stdout.splitlines()
        if line.strip() and not line.startswith("#")
    )
    if not lines:
        raise RemoteHostKeyUnavailable("Unable to read the remote SSH host key")
    if scan.returncode != 0:
        raise RemoteTransportError("Remote SSH host key is malformed")
    parts = lines[0].split()
    if len(parts) < 3:
        raise RemoteTransportError("Remote SSH host key is malformed")
    fingerprint = _host_key_digest(parts[2])
    rewritten_line = f"colab.{clean_endpoint} {parts[1]} {parts[2]}"
    return rewritten_line, fingerprint


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="colab_proxy_bridge",
        description="Bridge OpenSSH ProxyCommand stdin/stdout to a Google Colab SSH WebSocket.",
    )
    parser.add_argument("--endpoint", required=True, help="Colab runtime endpoint identifier")
    parser.add_argument("--state-file", required=True, help="Path to controller-private 0600 proxy state JSON")
    parser.add_argument("--identity", required=True, help="Path to SSH private key identity")
    parser.add_argument("--connect-timeout", type=float, default=20.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return asyncio.run(
        run_proxy_bridge(
            endpoint=args.endpoint,
            state_file=Path(args.state_file),
            identity=Path(args.identity),
            connect_timeout=args.connect_timeout,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
