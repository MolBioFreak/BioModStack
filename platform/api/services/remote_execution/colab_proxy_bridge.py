"""Colab single-WebSocket SSH ProxyCommand bridge, ControlMaster pool, and loopback keyscan."""
from __future__ import annotations

import argparse
import asyncio
import fcntl
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable, Sequence
import urllib.parse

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


class ColabProxyBridgeError(RuntimeError):
    pass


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


@asynccontextmanager
async def _open_colab_websocket(
    ws_url: str,
    headers: dict[str, str],
    *,
    connect_timeout: float = 20.0,
) -> AsyncIterator[Any]:
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=connect_timeout)
    retry_delays = (0.8, 1.5, 2.5, 4.0)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        ws = None
        for attempt in range(len(retry_delays) + 1):
            try:
                ws = await session.ws_connect(
                    ws_url,
                    headers=headers,
                    heartbeat=30.0,
                    max_msg_size=0,
                )
                break
            except aiohttp.WSServerHandshakeError as exc:
                if exc.status not in {429, 502, 503, 504} or attempt >= len(retry_delays):
                    raise
                await asyncio.sleep(retry_delays[attempt])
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

    tasks: list[asyncio.Task[Any]] = [
        asyncio.create_task(upstream()),
        asyncio.create_task(downstream()),
    ]
    if stop_event is not None:
        tasks.append(asyncio.create_task(stop_event.wait()))
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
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
        creds = load_proxy_credentials(clean_endpoint, state_path=state_file)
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
        connector = (
            ws_connector(ws_url, headers)
            if ws_connector is not None
            else _open_colab_websocket(ws_url, headers, connect_timeout=connect_timeout)
        )
        async with connector as ws:
            await bridge_streams_to_websocket(
                lambda: _read_fd(loop, stdin_fd),
                lambda data: _write_all_fd(loop, stdout_fd, data),
                ws,
                stop_event=stop_event,
            )
        return 0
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


def control_socket_dir() -> Path:
    configured = os.getenv("BMS_COLAB_CONTROL_DIR", "").strip()
    path = (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".local" / "state" / "biomodstack" / "colab-ssh"
    )
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


@dataclass
class _ControlMasterRecord:
    endpoint: str
    socket_path: Path
    process: asyncio.subprocess.Process | None
    username: str
    token_expires_at: str
    drain_tasks: tuple[asyncio.Task[Any], ...] = ()


class ColabControlMasterManager:
    """Maintains one multiplexed OpenSSH ControlMaster per Colab endpoint."""

    def __init__(self) -> None:
        self._masters: dict[str, _ControlMasterRecord] = {}
        self._locks: dict[tuple[int, str], asyncio.Lock] = {}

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
        clean_endpoint = _validate_endpoint(endpoint)
        digest = hashlib.sha256(clean_endpoint.encode("utf-8")).hexdigest()[:24]
        return control_socket_dir() / f"cm-{digest}.sock"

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
            "-o", "ConnectTimeout=15",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={known_hosts_path()}",
            "-o", f"HostKeyAlias=colab.{endpoint}",
            "-o", "ControlMaster=yes",
            "-o", "ControlPersist=no",
            "-o", f"ControlPath={socket_path}",
            "-o", "ServerAliveInterval=20",
            "-o", "ServerAliveCountMax=3",
            "-o", "ExitOnForwardFailure=yes",
            "-o", f"ProxyCommand={proxy_command}",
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
        from .transport import _run, RemoteTransportError

        try:
            result = await _run(
                [
                    "ssh",
                    "-F", "/dev/null",
                    "-o", "BatchMode=yes",
                    "-S", str(socket_path),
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

    async def _stop_process_and_socket(
        self,
        socket_path: Path,
        process: asyncio.subprocess.Process | None,
        *,
        username: str = "root",
        drain_tasks: tuple[asyncio.Task[Any], ...] = (),
    ) -> None:
        if socket_path.exists():
            await self._run_control_command(socket_path, "exit", username=username, timeout=5.0)
        if process is not None and process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(process.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await process.wait()
        for task in drain_tasks:
            if not task.done():
                task.cancel()
        if drain_tasks:
            await asyncio.gather(*drain_tasks, return_exceptions=True)
        try:
            socket_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _token_expired(self, expires_at: str) -> bool:
        parsed = _parse_datetime(expires_at)
        if parsed is None:
            return True
        return parsed <= datetime.now(timezone.utc)

    @staticmethod
    def _acquire_file_lock(lock_path: Path) -> int:
        lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            return fd
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _release_file_lock(fd: int) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    async def ensure_master(
        self,
        connection: RemoteConnection,
        *,
        connect_timeout: float = 30.0,
    ) -> Path:
        from .transport import RemoteConnectionError, private_key_path

        endpoint = _validate_endpoint(str(getattr(connection, "colab_endpoint", "") or ""))
        username = str(getattr(connection, "username", "") or "root").strip() or "root"
        async with self._lock_for(endpoint):
            socket_path = self.socket_path_for(endpoint)
            lock_path = socket_path.with_name(f"{socket_path.name}.lock")
            lock_fd = await asyncio.to_thread(self._acquire_file_lock, lock_path)
            try:
                return await self._ensure_master_locked(
                    connection,
                    endpoint=endpoint,
                    username=username,
                    socket_path=socket_path,
                    connect_timeout=connect_timeout,
                )
            finally:
                await asyncio.to_thread(self._release_file_lock, lock_fd)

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
        if True:
            try:
                creds = await ensure_fresh_proxy_credentials(endpoint)
            except ColabInventoryError as exc:
                raise RemoteConnectionError(str(exc)) from exc

            record = self._masters.get(endpoint)
            if socket_path.exists() and await self._is_master_alive(socket_path, username):
                needs_recycle = (
                    record is not None
                    and self._token_expired(record.token_expires_at)
                    and record.token_expires_at != str(creds.get("expires_at", ""))
                )
                if not needs_recycle:
                    return socket_path

            if record is not None:
                self._masters.pop(endpoint, None)
                await self._stop_process_and_socket(
                    record.socket_path,
                    record.process,
                    username=record.username,
                    drain_tasks=record.drain_tasks,
                )
            elif socket_path.exists():
                await self._stop_process_and_socket(socket_path, None, username=username)

            state_file = proxy_state_path()
            identity = private_key_path()
            master_argv = self.build_master_argv(
                connection,
                socket_path=socket_path,
                state_file=state_file,
                identity=identity,
            )
            process = await self._spawn_master(master_argv, self._master_env())
            deadline = time.monotonic() + connect_timeout
            while time.monotonic() < deadline:
                if process.returncode is not None:
                    await self._stop_process_and_socket(socket_path, process, username=username)
                    raise RemoteConnectionError("Colab SSH ControlMaster failed to establish")
                if socket_path.exists() and await self._is_master_alive(socket_path, username):
                    drain_tasks: list[asyncio.Task[Any]] = []
                    if process.stdout is not None:
                        drain_tasks.append(asyncio.create_task(process.stdout.read()))
                    if process.stderr is not None:
                        drain_tasks.append(asyncio.create_task(process.stderr.read()))
                    self._masters[endpoint] = _ControlMasterRecord(
                        endpoint=endpoint,
                        socket_path=socket_path,
                        process=process,
                        username=username,
                        token_expires_at=str(creds.get("expires_at", "")),
                        drain_tasks=tuple(drain_tasks),
                    )
                    return socket_path
                await asyncio.sleep(0.05)

            await self._stop_process_and_socket(socket_path, process, username=username)
            raise RemoteConnectionError("Colab SSH ControlMaster timed out")

    async def close_master(self, endpoint: str) -> None:
        if not isinstance(endpoint, str) or not endpoint.strip():
            return
        clean_endpoint = _validate_endpoint(endpoint)
        async with self._lock_for(clean_endpoint):
            socket_path = self.socket_path_for(clean_endpoint)
            lock_path = socket_path.with_name(f"{socket_path.name}.lock")
            lock_fd = await asyncio.to_thread(self._acquire_file_lock, lock_path)
            try:
                record = self._masters.pop(clean_endpoint, None)
                if record is not None:
                    await self._stop_process_and_socket(
                        record.socket_path,
                        record.process,
                        username=record.username,
                        drain_tasks=record.drain_tasks,
                    )
                    return
                if socket_path.exists():
                    await self._stop_process_and_socket(socket_path, None)
            finally:
                await asyncio.to_thread(self._release_file_lock, lock_fd)

    async def close_all(self) -> None:
        for endpoint in list(self._masters.keys()):
            await self.close_master(endpoint)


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
    if ws_connector is None:
        await colab_control_master.close_master(clean_endpoint)
    try:
        creds = await ensure_fresh_proxy_credentials(clean_endpoint)
    except ColabInventoryError as exc:
        raise RemoteHostKeyUnavailable("Unable to read the remote SSH host key") from exc
    identity_path = identity if identity is not None else private_key_path()
    try:
        public_key = read_ssh_public_key(identity_path)
        ws_url = build_ssh_websocket_url(str(creds["proxy_url"]), str(creds["token"]))
        headers = build_ssh_websocket_headers(public_key)
    except (ColabInventoryError, ColabProxyBridgeError) as exc:
        raise RemoteTransportError(str(exc)) from exc

    handled = False
    active_tasks: list[asyncio.Task[Any]] = []

    async def handle_tcp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal handled
        if handled:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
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
                else _open_colab_websocket(ws_url, headers, connect_timeout=connect_timeout)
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
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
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
        server.close()
        await server.wait_closed()
        for task in active_tasks:
            if not task.done():
                task.cancel()
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)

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
