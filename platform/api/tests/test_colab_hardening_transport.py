"""Regression tests for Lane 1 Colab transport, proxy bridge, billing safety, and host key pinning hardening."""
from __future__ import annotations

import ast
import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

import aiohttp
import httpx
import pytest

from services.remote_execution import colab as colab_module
from services.remote_execution import colab_proxy_bridge as bridge_module
from services.remote_execution import providers as providers_module
from services.remote_execution import transport as transport_module
from services.remote_execution.transport import (
    CommandResult,
    RemoteConnection,
    RemoteConnectionError,
    RemoteHostKeyUnavailable,
    RemoteTransportError,
)


@pytest.fixture(autouse=True)
def _isolate_lane1_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    colab_module.clear_access_token_cache()
    monkeypatch.delenv("BMS_COLAB_ADC_PATH", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("BMS_COLAB_OAUTH_TOKEN_PATH", raising=False)
    monkeypatch.delenv("BMS_COLAB_AUTH_MODE", raising=False)
    monkeypatch.delenv("BMS_COLAB_DOMAIN", raising=False)
    monkeypatch.delenv("BMS_COLAB_CLIENT_ID", raising=False)
    monkeypatch.delenv("BMS_COLAB_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("BMS_COLAB_REFRESH_TOKEN", raising=False)
    monkeypatch.delenv("BMS_COLAB_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("BMS_COLAB_ALLOW_LOCAL_PROXY", raising=False)
    monkeypatch.delenv("BMS_COLAB_SSH_MAX_CONCURRENT", raising=False)
    monkeypatch.delenv("BMS_COLAB_429_COOLDOWN_SECONDS", raising=False)
    monkeypatch.delenv("BMS_REMOTE_SSH_MAX_CONCURRENT", raising=False)
    monkeypatch.setenv("BMS_COLAB_PROXY_STATE_PATH", str(tmp_path / "state" / "colab-proxy-tokens.json"))
    monkeypatch.setenv("BMS_COLAB_CONTROL_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(tmp_path / "known_hosts"))
    yield
    colab_module.clear_access_token_cache()


def _write_adc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    adc_path = tmp_path / "adc.json"
    adc_path.write_text(
        json.dumps(
            {
                "type": "authorized_user",
                "client_id": "client-id-hardening",
                "client_secret": "HARDENING_SECRET_CLIENT",
                "refresh_token": "HARDENING_SECRET_REFRESH",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(adc_path))
    return adc_path


def _generate_ed25519_keypair(tmp_path: Path, name: str = "id_ed25519") -> Path:
    key_path = tmp_path / name
    completed = subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.returncode == 0
    return key_path


def _open_fd_count() -> int:
    return len(os.listdir("/proc/self/fd"))


class _FakeProc:
    def __init__(
        self,
        pid: int,
        *,
        returncode: int | None = None,
        stdout_bytes: bytes = b"",
        stderr_bytes: bytes = b"",
    ) -> None:
        self.pid = pid
        self.returncode = returncode
        self.stdout: asyncio.StreamReader | None = None
        self.stderr: asyncio.StreamReader | None = None
        if stdout_bytes:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(stdout_bytes)
            self.stdout.feed_eof()
        if stderr_bytes:
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_data(stderr_bytes)
            self.stderr.feed_eof()

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


# ---------------------------------------------------------------------------
# 1. Cancellation-safe flock with zero FD leak
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_flock_acquire_cancellation_leaks_no_fd_and_never_deadlocks(tmp_path: Path) -> None:
    lock_path = tmp_path / "endpoint.sock.lock"
    holder_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(holder_fd, fcntl.LOCK_EX)
        baseline_fds = _open_fd_count()

        waiter = asyncio.create_task(
            bridge_module._acquire_file_lock_async(lock_path, poll_interval=0.01)
        )
        await asyncio.sleep(0.05)
        assert not waiter.done()

        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

        # Cancelled waiter MUST NOT leak an open LOCK_EX descriptor.
        assert _open_fd_count() == baseline_fds
    finally:
        fcntl.flock(holder_fd, fcntl.LOCK_UN)
        os.close(holder_fd)

    # Subsequent acquire succeeds immediately with no deadlock.
    acquired_fd = await asyncio.wait_for(
        bridge_module._acquire_file_lock_async(lock_path, poll_interval=0.01),
        timeout=1.0,
    )
    bridge_module._release_file_lock_sync(acquired_fd)


# ---------------------------------------------------------------------------
# 2. capture_colab_host_key Python 3.12+ wait_closed deadlock & endpoint lock
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capture_colab_host_key_cancels_active_tasks_before_wait_closed_and_holds_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        return {
            "endpoint": endpoint,
            "proxy_url": "https://scan.prod.colab.dev",
            "token": "SCAN_TOK_1",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    events: list[str] = []
    spawned_handler_tasks: list[asyncio.Task[Any]] = []

    class _DummyReader:
        async def read(self, _n: int) -> bytes:
            await asyncio.sleep(60)
            return b""

    class _DummyWriter:
        def __init__(self) -> None:
            self.closed = False

        def write(self, _data: bytes) -> None:
            return None

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return None

    # Simulates Python 3.12+ asyncio.Server.wait_closed(), which waits for all
    # active handle_tcp client tasks to finish before returning.
    class _Py312Server:
        sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 44444))]

        def close(self) -> None:
            events.append("server.close")

        async def wait_closed(self) -> None:
            events.append("server.wait_closed.enter")
            for task in spawned_handler_tasks:
                await asyncio.gather(task, return_exceptions=True)
            events.append("server.wait_closed.exit")

    ws_entered = asyncio.Event()

    @asynccontextmanager
    async def hanging_ws(_ws_url: str, _headers: dict[str, str]):
        ws_entered.set()
        try:
            await asyncio.sleep(60)
            yield None
        except asyncio.CancelledError:
            events.append("handler.cancelled")
            raise

    async def fake_start_server(callback, host=None, port=None):
        task = asyncio.create_task(callback(_DummyReader(), _DummyWriter()))
        spawned_handler_tasks.append(task)
        return _Py312Server()

    lock_held_during_scan = {"locked": False}

    async def fake_run_timeout(_argv, **_kwargs):
        await asyncio.wait_for(ws_entered.wait(), timeout=1.0)
        # Prove endpoint flock is held during ssh-keyscan so Worker ensure_master cannot race.
        sock_path = bridge_module.colab_control_master.socket_path_for("m-s-py312")
        lock_path = sock_path.with_name(f"{sock_path.name}.lock")
        probe_fd = os.open(str(lock_path), os.O_RDWR)
        try:
            try:
                fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(probe_fd, fcntl.LOCK_UN)
                lock_held_during_scan["locked"] = False
            except BlockingIOError:
                lock_held_during_scan["locked"] = True
        finally:
            os.close(probe_fd)
        raise RemoteTransportError("Remote transport timed out")

    monkeypatch.setattr(asyncio, "start_server", fake_start_server)
    monkeypatch.setattr(transport_module, "_run", fake_run_timeout)

    # Must NOT deadlock on wait_closed() when ssh-keyscan times out.
    with pytest.raises(RemoteHostKeyUnavailable):
        await asyncio.wait_for(
            bridge_module.capture_colab_host_key("m-s-py312", ws_connector=hanging_ws),
            timeout=2.0,
        )

    assert lock_held_during_scan["locked"] is True
    assert "handler.cancelled" in events
    assert events.index("handler.cancelled") < events.index("server.close")
    assert events.index("server.close") < events.index("server.wait_closed.enter")

    # Also verify cancellation of capture_colab_host_key itself does not deadlock.
    events.clear()
    spawned_handler_tasks.clear()
    ws_entered.clear()
    scan_started = asyncio.Event()

    async def fake_run_slow(_argv, **_kwargs):
        await asyncio.wait_for(ws_entered.wait(), timeout=1.0)
        scan_started.set()
        await asyncio.sleep(60)
        return CommandResult(0, "", "")

    monkeypatch.setattr(transport_module, "_run", fake_run_slow)
    scan_task = asyncio.create_task(
        bridge_module.capture_colab_host_key("m-s-py312", ws_connector=hanging_ws)
    )
    await asyncio.wait_for(scan_started.wait(), timeout=1.0)
    scan_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(scan_task, timeout=2.0)
    assert "handler.cancelled" in events
    assert events.index("handler.cancelled") < events.index("server.wait_closed.enter")


@pytest.mark.asyncio
async def test_known_hosts_atomic_persist_trailing_newline_and_prune_colab_host_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = tmp_path / "known_hosts"
    # Existing entry intentionally lacks trailing newline.
    known.write_text("[other.test]:2222 ssh-ed25519 YQ==", encoding="utf-8")
    os.chmod(known, 0o600)
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(known))

    key_b64 = base64.b64encode(b"colab-host-key-bytes").decode("ascii")
    fp = hashlib.sha256(b"colab-host-key-bytes").hexdigest()
    await transport_module.persist_host_key(f"colab.m-s-pin1 ssh-ed25519 {key_b64}", fp)

    lines = known.read_text(encoding="utf-8").splitlines()
    assert lines == [
        "[other.test]:2222 ssh-ed25519 YQ==",
        f"colab.m-s-pin1 ssh-ed25519 {key_b64}",
    ]
    assert stat.S_IMODE(known.stat().st_mode) == 0o600
    assert stat.S_IMODE(known.with_name(known.name + ".lock").stat().st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp"))

    # Prune Colab host key cleanly with atomic 0600 temp file.
    assert await transport_module.prune_colab_host_key("m-s-pin1") is True
    assert known.read_text(encoding="utf-8").splitlines() == ["[other.test]:2222 ssh-ed25519 YQ=="]
    assert stat.S_IMODE(known.stat().st_mode) == 0o600
    assert await transport_module.prune_colab_host_key("m-s-pin1") is False

    # Failed atomic replace must clean up temporary file.
    def failing_replace(_src, _dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        await transport_module.persist_host_key(f"colab.m-s-pin2 ssh-ed25519 {key_b64}", fp)
    assert not list(tmp_path.glob("*.tmp"))


# ---------------------------------------------------------------------------
# 3. Non-disruptive token rotation, cross-process meta.json, spawn cancel,
#    bounded drain, half-close, and SIGTERM interruption
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_token_rotation_preserves_active_slot_holders_recycles_when_idle_and_syncs_meta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))

    mgr_api = bridge_module.ColabControlMasterManager()
    mgr_worker = bridge_module.ColabControlMasterManager()
    conn = RemoteConnection(
        target_id="colab:m-s-rot1",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="m-s-rot1",
    )

    cred_state = {
        "token": "TOK_V1",
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
    }
    refresh_calls = 0

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        nonlocal refresh_calls
        refresh_calls += 1
        return {
            "endpoint": endpoint,
            "proxy_url": "https://proxy.prod.colab.dev",
            "token": cred_state["token"],
            "expires_at": cred_state["expires_at"],
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    state = {"alive": False, "spawns": 0, "exits": 0}

    async def fake_spawn(argv, _env):
        state["spawns"] += 1
        sock_arg = next(a for a in argv if a.startswith("ControlPath=")).split("=", 1)[1]
        Path(sock_arg).write_text("sock", encoding="utf-8")
        state["alive"] = True
        return _FakeProc(pid=40000 + state["spawns"])

    async def fake_control_cmd(socket_path: Path, action: str, *, username: str = "root", timeout: float = 5.0) -> int:
        if action == "check":
            return 0 if (state["alive"] and socket_path.exists()) else 255
        if action == "exit":
            state["exits"] += 1
            state["alive"] = False
            return 0
        return 255

    for mgr in (mgr_api, mgr_worker):
        monkeypatch.setattr(mgr, "_spawn_master", fake_spawn)
        monkeypatch.setattr(mgr, "_run_control_command", fake_control_cmd)

    # API spawns initial master; sidecar meta.json is written with mode 0600.
    sock = await mgr_api.ensure_master(conn)
    meta_path = mgr_api._meta_path_for(sock)
    assert meta_path.is_file()
    assert stat.S_IMODE(meta_path.stat().st_mode) == 0o600
    meta_v1 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta_v1["pid"] == 40001
    assert meta_v1["pgid"] == 40001
    assert meta_v1["socket_path"] == str(sock)
    assert state["spawns"] == 1

    # Simulate 60-minute proxy token expiry + fresh token available in store.
    expired_iso = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    meta_v1["token_expires_at"] = expired_iso
    meta_path.write_text(json.dumps(meta_v1), encoding="utf-8")
    mgr_api._masters["m-s-rot1"].token_expires_at = expired_iso
    cred_state["token"] = "TOK_V2"
    cred_state["expires_at"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()

    # While an active rsync/SSH transfer holds a slot, ensure_master MUST NOT kill the live master!
    async with bridge_module.acquire_colab_channel_slot("m-s-rot1"):
        # Second concurrent caller holding its own slot calls ensure_master.
        async with bridge_module.acquire_colab_channel_slot("m-s-rot1"):
            sock_during_transfer = await mgr_worker.ensure_master(conn)
            assert sock_during_transfer == sock
            assert state["spawns"] == 1
            assert state["exits"] == 0

    # Once active transfers finish (zero other active slots), Worker (separate manager with
    # empty self._masters) reads expired meta.json and cleanly recycles the ControlMaster!
    async with bridge_module.acquire_colab_channel_slot("m-s-rot1"):
        sock_after_idle = await mgr_worker.ensure_master(conn)
    assert sock_after_idle == sock
    assert state["exits"] == 1
    assert state["spawns"] == 2
    meta_v2 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta_v2["pid"] == 40002
    assert meta_v2["token_expires_at"] == cred_state["expires_at"]

    # API now sees Worker's newer PID in meta.json, drops its stale local record, and reuses it.
    sock_api_recheck = await mgr_api.ensure_master(conn)
    assert sock_api_recheck == sock
    assert state["spawns"] == 2
    assert refresh_calls >= 4

    await mgr_worker.close_all()
    assert not meta_path.exists()


@pytest.mark.asyncio
async def test_cross_process_meta_pgid_terminates_wedged_master(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = bridge_module.ColabControlMasterManager()
    endpoint = "m-s-wedged"
    sock = mgr.socket_path_for(endpoint)
    sock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    sock.write_text("stale", encoding="utf-8")

    # Spawn a harmless process in its own session whose cmdline tags our socket/colab-runtime.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(60)",
        f"ControlPath={sock}",
        "root@colab-runtime",
        start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stat_info = bridge_module._proc_stat_fields(proc.pid)
        assert stat_info is not None
        meta_path = mgr._meta_path_for(sock)
        bridge_module._write_private_json_atomic(
            meta_path,
            {
                "version": 1,
                "endpoint": endpoint,
                "pid": proc.pid,
                "pgid": proc.pid,
                "starttime": stat_info[1],
                "username": "root",
                "token_expires_at": datetime.now(timezone.utc).isoformat(),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "socket_path": str(sock),
            },
        )

        # Simulate ssh -O exit failing because the master is wedged.
        async def fail_exit(*_args, **_kwargs) -> int:
            return 255

        monkeypatch.setattr(mgr, "_run_control_command", fail_exit)
        await mgr.close_master(endpoint)

        rc = await asyncio.wait_for(proc.wait(), timeout=3.0)
        assert rc != 0
        assert not sock.exists()
        assert not meta_path.exists()
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()


@pytest.mark.asyncio
async def test_spawn_readiness_cancel_kills_process_group_bounded_drain_and_ws_half_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Bounded drain retains only final 8 KiB.
    reader = asyncio.StreamReader()
    chunk_prefix = b"A" * 50000
    chunk_tail = b"B" * 8192
    reader.feed_data(chunk_prefix + chunk_tail)
    reader.feed_eof()
    drained = await bridge_module._drain_stream_bounded(reader, max_tail_bytes=8192)
    assert len(drained) == 8192
    assert drained == chunk_tail

    # 2. Half-close: upstream EOF waits briefly for delayed downstream WS replies.
    class _DelayedWS:
        def __init__(self) -> None:
            self.sent: list[bytes] = []
            self.closed = False
            self._idx = 0

        async def send_bytes(self, data: bytes) -> None:
            self.sent.append(data)

        async def receive(self) -> aiohttp.WSMessage:
            self._idx += 1
            if self._idx == 1:
                await asyncio.sleep(0.06)
                return aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, b"delayed-reply-1", None)
            if self._idx == 2:
                await asyncio.sleep(0.02)
                return aiohttp.WSMessage(aiohttp.WSMsgType.CLOSE, 1000, None)
            return aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)

        async def close(self) -> None:
            self.closed = True

    read_calls = 0

    async def fast_eof_read() -> bytes:
        nonlocal read_calls
        read_calls += 1
        return b"hello" if read_calls == 1 else b""

    written: list[bytes] = []

    async def capture_write(data: bytes) -> None:
        written.append(data)

    delayed_ws = _DelayedWS()
    await bridge_module.bridge_streams_to_websocket(
        fast_eof_read,
        capture_write,
        delayed_ws,
        half_close_grace=1.0,
    )
    assert delayed_ws.sent == [b"hello"]
    assert written == [b"delayed-reply-1"]
    assert delayed_ws.closed is True

    # 3. Cancelling ensure_master during spawn readiness kills spawned process group.
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    mgr = bridge_module.ColabControlMasterManager()
    conn = RemoteConnection(
        target_id="colab:m-s-cancel",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="m-s-cancel",
    )

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        return {
            "endpoint": endpoint,
            "proxy_url": "https://proxy.prod.colab.dev",
            "token": "TOK",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    spawned_procs: list[asyncio.subprocess.Process] = []
    spawned_evt = asyncio.Event()

    async def spawn_real_sleeper(_argv, _env):
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        spawned_procs.append(proc)
        spawned_evt.set()
        return proc

    monkeypatch.setattr(mgr, "_spawn_master", spawn_real_sleeper)
    task = asyncio.create_task(mgr.ensure_master(conn, connect_timeout=30.0))
    await asyncio.wait_for(spawned_evt.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=3.0)

    assert len(spawned_procs) == 1
    assert spawned_procs[0].returncode is not None
    assert "m-s-cancel" not in mgr._masters


@pytest.mark.asyncio
async def test_proxy_bridge_stop_event_interrupts_ws_connect_and_retry_sleep_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Case A: 429 triggers backoff sleep; stop_event interrupts immediately (< 0.5s).
    attempts = 0

    class _Fake429Session:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def ws_connect(self, *_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            req_info = SimpleNamespace(real_url="https://proxy.prod.colab.dev/colab/ssh")
            raise aiohttp.WSServerHandshakeError(
                req_info, (), status=429, message="Too Many Requests"
            )

    monkeypatch.setattr(aiohttp, "ClientSession", _Fake429Session)
    stop_event = asyncio.Event()

    async def trigger_stop() -> None:
        await asyncio.sleep(0.05)
        stop_event.set()

    stopper = asyncio.create_task(trigger_stop())
    started = time.monotonic()
    with pytest.raises(bridge_module._BridgeStopped):
        async with bridge_module._open_colab_websocket(
            "wss://proxy.prod.colab.dev/colab/ssh",
            {},
            stop_event=stop_event,
        ):
            pass
    elapsed = time.monotonic() - started
    await stopper
    assert attempts == 1
    assert elapsed < 0.5

    # Case B: Hung ws_connect interrupted immediately by stop_event.
    class _HangingSession:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def ws_connect(self, *_args, **_kwargs):
            await asyncio.sleep(60)

    monkeypatch.setattr(aiohttp, "ClientSession", _HangingSession)
    stop_event2 = asyncio.Event()

    async def trigger_stop2() -> None:
        await asyncio.sleep(0.05)
        stop_event2.set()

    stopper2 = asyncio.create_task(trigger_stop2())
    started2 = time.monotonic()
    with pytest.raises(bridge_module._BridgeStopped):
        async with bridge_module._open_colab_websocket(
            "wss://proxy.prod.colab.dev/colab/ssh",
            {},
            stop_event=stop_event2,
        ):
            pass
    elapsed2 = time.monotonic() - started2
    await stopper2
    assert elapsed2 < 0.5


# ---------------------------------------------------------------------------
# 4. Cross-process MaxSessions slot cap, 429 cooldown, 401 refresh, retry-once
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_colab_max_sessions_slot_cap_across_ssh_and_rsync_and_cross_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    monkeypatch.setenv("BMS_COLAB_SSH_MAX_CONCURRENT", "2")

    conn = RemoteConnection(
        target_id="colab:m-s-cap1",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="m-s-cap1",
    )
    fake_sock = tmp_path / "c" / "cm-cap.sock"
    active = 0
    max_active = 0
    ensure_active = 0
    max_ensure_active = 0

    async def fake_ensure_master(_conn: RemoteConnection) -> Path:
        nonlocal ensure_active, max_ensure_active
        ensure_active += 1
        max_ensure_active = max(max_ensure_active, ensure_active)
        await asyncio.sleep(0.02)
        ensure_active -= 1
        return fake_sock

    async def fake_run(argv, **_kwargs):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.08)
        active -= 1
        if any("quiesce" in str(p) for p in argv):
            return CommandResult(
                0,
                json.dumps({"schema": "bms.provision-transport.v1", "operation_id": "op-cap", "quiescent": True}),
                "",
            )
        return CommandResult(0, "ok", "")

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", fake_ensure_master)
    monkeypatch.setattr(transport_module, "_run", fake_run)

    upload_file = tmp_path / "f.txt"
    upload_file.write_text("hi", encoding="utf-8")

    # All 5 transport operations share the 2-slot cap (and acquire slot BEFORE ensure_master).
    await asyncio.gather(
        transport_module.run_remote(conn, ["echo", "1"]),
        transport_module.rsync_to_remote(conn, upload_file, "/opt/biomodstack/in"),
        transport_module.rsync_from_remote(conn, "/opt/biomodstack/out", tmp_path / "dl1"),
        transport_module.rsync_selected_from_remote(
            conn, "/opt/biomodstack/out", tmp_path / "dl2", ["a.txt"], max_file_bytes=64
        ),
        transport_module.quiesce_provision(conn, "op-cap"),
    )
    assert max_active == 2
    assert max_ensure_active <= 2

    # Cross-process enforcement: child process holds both slots for 0.25s.
    slot_dir = bridge_module.colab_slot_dir("m-s-cap1")
    ready_file = tmp_path / "slots-locked"
    holder_script = (
        "import fcntl, os, time\n"
        "from pathlib import Path\n"
        f"d = Path({str(slot_dir)!r})\n"
        "fds = []\n"
        "for i in range(2):\n"
        "    fd = os.open(str(d / f'slot-{i}.lock'), os.O_CREAT | os.O_RDWR, 0o600)\n"
        "    fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "    fds.append(fd)\n"
        f"Path({str(ready_file)!r}).write_text('locked')\n"
        "time.sleep(0.25)\n"
        "for fd in fds:\n"
        "    fcntl.flock(fd, fcntl.LOCK_UN)\n"
        "    os.close(fd)\n"
    )
    child = await asyncio.create_subprocess_exec(sys.executable, "-c", holder_script)
    try:
        while not ready_file.exists():
            await asyncio.sleep(0.01)
        t0 = time.monotonic()
        await transport_module.run_remote(conn, ["echo", "after-child"])
        waited = time.monotonic() - t0
        assert waited >= 0.15
    finally:
        await child.wait()


@pytest.mark.asyncio
async def test_ensure_master_429_cooldown_401_refresh_and_transport_retry_on_master_death(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    monkeypatch.setenv("BMS_COLAB_429_COOLDOWN_SECONDS", "30")

    conn = RemoteConnection(
        target_id="colab:m-s-cd1",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="m-s-cd1",
    )

    mgr = bridge_module.ColabControlMasterManager()
    refresh_log: list[bool] = []

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        refresh_log.append(force_refresh)
        return {
            "endpoint": endpoint,
            "proxy_url": "https://proxy.prod.colab.dev",
            "token": f"TOK_{len(refresh_log)}",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    # Case 1: 429 failure activates cooldown so rapid second call fails without spawning.
    spawn_calls = 0

    async def spawn_429(_argv, _env):
        nonlocal spawn_calls
        spawn_calls += 1
        return _FakeProc(
            pid=51000 + spawn_calls,
            returncode=255,
            stderr_bytes=b"colab_proxy_bridge: WebSocket SSH bridge failed (HTTP 429)\n",
        )

    monkeypatch.setattr(mgr, "_spawn_master", spawn_429)
    with pytest.raises(RemoteConnectionError, match="429"):
        await mgr.ensure_master(conn)
    assert spawn_calls == 1

    with pytest.raises(RemoteConnectionError, match="429"):
        await mgr.ensure_master(conn)
    assert spawn_calls == 1  # Cooldown prevented redundant spawn!

    # Clear cooldown via close_master, then test HTTP 401 -> force_refresh=True & retry once.
    await mgr.close_master("m-s-cd1")
    refresh_log.clear()
    spawn_calls = 0
    alive = {"ok": False}

    async def spawn_401_then_ok(argv, _env):
        nonlocal spawn_calls
        spawn_calls += 1
        if spawn_calls == 1:
            return _FakeProc(
                pid=52001,
                returncode=255,
                stderr_bytes=b"colab_proxy_bridge: WebSocket SSH bridge failed (HTTP 401)\n",
            )
        sock_arg = next(a for a in argv if a.startswith("ControlPath=")).split("=", 1)[1]
        Path(sock_arg).write_text("sock", encoding="utf-8")
        alive["ok"] = True
        return _FakeProc(pid=52002)

    async def fake_ctrl(socket_path: Path, action: str, **_kw) -> int:
        if action == "check":
            return 0 if (alive["ok"] and socket_path.exists()) else 255
        if action == "exit":
            alive["ok"] = False
            return 0
        return 255

    monkeypatch.setattr(mgr, "_spawn_master", spawn_401_then_ok)
    monkeypatch.setattr(mgr, "_run_control_command", fake_ctrl)
    sock = await mgr.ensure_master(conn)
    assert sock.exists()
    assert spawn_calls == 2
    assert refresh_log == [False, True]
    await mgr.close_all()

    # Case 2: Transport retries once if ControlMaster dies right after ensure_master before SSH connects.
    ensure_count = 0
    run_argvs: list[list[str]] = []

    async def fake_ensure_retry(_conn: RemoteConnection) -> Path:
        nonlocal ensure_count
        ensure_count += 1
        return tmp_path / "c" / "cm-retry.sock"

    async def fake_run_once_dead(argv, **_kwargs):
        run_argvs.append(list(argv))
        if len(run_argvs) == 1:
            return CommandResult(255, "", "Connection closed by UNKNOWN port 65535\r\n")
        return CommandResult(0, "recovered\n", "")

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", fake_ensure_retry)
    monkeypatch.setattr(transport_module, "_run", fake_run_once_dead)

    res = await transport_module.run_remote(conn, ["echo", "hi"])
    assert res.stdout == "recovered\n"
    assert ensure_count == 2
    assert len(run_argvs) == 2
    assert "ProxyCommand=false" in run_argvs[0]
    assert "ConnectTimeout=30" in run_argvs[0]


# ---------------------------------------------------------------------------
# 5. Long $HOME ControlPath <= 107 bytes & OpenSSH % escaping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_long_home_control_path_within_sun_path_limit_and_percent_escaping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BMS_COLAB_CONTROL_DIR", raising=False)
    long_home = tmp_path / ("very_long_home_segment_" * 4)
    long_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(long_home))

    # With short XDG_RUNTIME_DIR
    short_xdg = Path("/tmp") / f"bms-xdg-{os.getpid()}"
    short_xdg.mkdir(mode=0o700, exist_ok=True)
    try:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_xdg))
        mgr = bridge_module.ColabControlMasterManager()
        sock_xdg = mgr.socket_path_for("m-s-longhome")
        assert str(sock_xdg).startswith(str(short_xdg / "bms-colab"))
        assert len(str(sock_xdg).encode("utf-8")) + 18 <= 104
        assert stat.S_IMODE(sock_xdg.parent.stat().st_mode) == 0o700

        # Without XDG_RUNTIME_DIR -> falls back to /tmp/bms-colab-<uid>
        monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
        sock_tmp = mgr.socket_path_for("m-s-longhome")
        assert str(sock_tmp).startswith(f"/tmp/bms-colab-{os.getuid()}/")
        assert len(str(sock_tmp).encode("utf-8")) + 18 <= 104
        assert stat.S_IMODE(sock_tmp.parent.stat().st_mode) == 0o700
    finally:
        for p in sorted(short_xdg.rglob("*"), reverse=True):
            if p.is_dir():
                p.rmdir()
            else:
                p.unlink(missing_ok=True)
        short_xdg.rmdir()

    # OpenSSH % -> %% escaping + ConnectTimeout=30 in both master and mux client argvs.
    pct_dir = tmp_path / "dir%25pct"
    pct_dir.mkdir(parents=True)
    key_path = _generate_ed25519_keypair(pct_dir)
    kh_path = pct_dir / "known%hosts"
    kh_path.write_text("", encoding="utf-8")
    state_path = pct_dir / "state%1.json"
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(kh_path))

    conn = RemoteConnection(
        target_id="colab:m-s-pct",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="m-s-pct",
    )
    fake_pct_sock = pct_dir / "cm%1.sock"
    master_argv = bridge_module.ColabControlMasterManager().build_master_argv(
        conn,
        socket_path=fake_pct_sock,
        state_file=state_path,
        identity=key_path,
    )
    assert "ConnectTimeout=30" in master_argv
    assert f"ControlPath={str(fake_pct_sock).replace('%', '%%')}" in master_argv
    assert f"UserKnownHostsFile={str(kh_path).replace('%', '%%')}" in master_argv
    proxy_opt = next(a for a in master_argv if a.startswith("ProxyCommand="))
    assert "dir%%25pct" in proxy_opt and "state%%1.json" in proxy_opt

    async def fake_ensure(_c: RemoteConnection) -> Path:
        return fake_pct_sock

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", fake_ensure)
    client_argv = await transport_module._ssh_base_for_connection(conn)
    assert "ConnectTimeout=30" in client_argv
    assert "ProxyCommand=false" in client_argv
    assert f"ControlPath={str(fake_pct_sock).replace('%', '%%')}" in client_argv
    assert f"UserKnownHostsFile={str(kh_path).replace('%', '%%')}" in client_argv


# ---------------------------------------------------------------------------
# 6. Paid-VM leak prevention, external runtime discovery, retries & auth
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_runtime_reconciles_remote_protocol_error_412_no_proxy_info_and_indeterminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    monkeypatch.setattr(colab_module, "_ASSIGN_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(colab_module, "_RECONCILE_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(colab_module, "_ASSIGNMENTS_RETRY_BACKOFF_SECONDS", 0.0)
    prefix = ")]}'\n"

    # Case A: POST raises RemoteProtocolError -> reconcile returns endpoint WITHOUT
    # runtimeProxyInfo -> fetches /tun/m/runtime-proxy-token -> succeeds!
    seen_a: list[tuple[str, str]] = []

    def handler_remote_proto(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok-a", "expires_in": 3600})
        seen_a.append((request.method, request.url.path))
        if request.url.path == "/tun/m/assign":
            if request.method == "GET" and len(seen_a) == 1:
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-a"}))
            if request.method == "POST":
                raise httpx.RemoteProtocolError("server disconnected mid-assign", request=request)
            # Reconcile GET returns endpoint WITHOUT runtimeProxyInfo
            return httpx.Response(
                200,
                text=prefix + json.dumps({"endpoint": "m-s-proto", "accelerator": "T4", "variant": "GPU"}),
            )
        if request.url.path == "/tun/m/runtime-proxy-token":
            assert request.url.params.get("endpoint") == "m-s-proto"
            return httpx.Response(
                200,
                text=prefix
                + json.dumps(
                    {
                        "url": "https://proto.prod.colab.googleusercontent.com",
                        "token": "PROTO_PROXY_TOK",
                        "tokenExpiresInSeconds": 3600,
                    }
                ),
            )
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_remote_proto), follow_redirects=False),
    )
    target_a = await colab_module.create_runtime(gpu="T4")
    assert target_a.provider_instance_id == "m-s-proto"
    assert target_a.host == "proto.prod.colab.googleusercontent.com"
    assert target_a.port == 443
    assert colab_module.load_proxy_credentials("m-s-proto")["token"] == "PROTO_PROXY_TOK"
    assert seen_a == [
        ("GET", "/tun/m/assign"),
        ("POST", "/tun/m/assign"),
        ("GET", "/tun/m/assign"),
        ("GET", "/tun/m/runtime-proxy-token"),
    ]

    # Case B: attempt 0 POST 503 -> reconcile unallocated -> attempt 1 POST 412 ->
    # reconcile BEFORE raising 412 discovers allocated runtime!
    seen_b: list[str] = []

    def handler_412_reconcile(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok-b", "expires_in": 3600})
        seen_b.append(request.method)
        if len(seen_b) == 1:  # preflight GET
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-1"}))
        if len(seen_b) == 2:  # attempt 0 POST -> 503
            return httpx.Response(503, text="err")
        if len(seen_b) == 3:  # attempt 0 reconcile GET -> not visible yet
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-2"}))
        if len(seen_b) == 4:  # attempt 1 POST -> 412
            return httpx.Response(412, text="too many")
        # attempt 1 reconcile GET before raising 412 -> discovers endpoint!
        return httpx.Response(
            200,
            text=prefix
            + json.dumps(
                {
                    "endpoint": "m-s-412-saved",
                    "accelerator": "L4",
                    "variant": "GPU",
                    "runtimeProxyInfo": {
                        "url": "https://saved412.prod.colab.dev",
                        "token": "TOK_412",
                        "tokenExpiresInSeconds": 3600,
                    },
                }
            ),
        )

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_412_reconcile), follow_redirects=False),
    )
    target_b = await colab_module.create_runtime(gpu="L4")
    assert target_b.provider_instance_id == "m-s-412-saved"
    assert seen_b == ["GET", "POST", "GET", "POST", "GET"]

    # Case C: Reconcile GET fails (indeterminate) -> MUST NOT issue a second POST!
    seen_c: list[str] = []

    def handler_indeterminate(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok-c", "expires_in": 3600})
        seen_c.append(request.method)
        if len(seen_c) == 1:
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-c"}))
        if len(seen_c) == 2:
            return httpx.Response(503, text="post err")
        return httpx.Response(503, text="reconcile err")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_indeterminate), follow_redirects=False),
    )
    with pytest.raises(colab_module.ColabInventoryError, match="refusing duplicate allocation"):
        await colab_module.create_runtime(gpu="T4")
    assert seen_c.count("POST") == 1


@pytest.mark.asyncio
async def test_create_runtime_post_assign_rollback_cancel_reconcile_and_no_raw_httpx_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    prefix = ")]}'\n"

    # 1. _bounded_request MUST NOT attach raw httpx.HTTPError (which contains auth headers).
    def err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("boom", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as client:
        with pytest.raises(colab_module.ColabTransportError) as exc_info:
            await colab_module._bounded_request(
                client,
                "GET",
                "https://colab.research.google.com/tun/m/assignments",
                headers={"Authorization": "Bearer TOP_SECRET_BEARER"},
            )
    assert exc_info.value.__cause__ is None
    assert "TOP_SECRET_BEARER" not in str(exc_info.value)

    # 2. Post-assign save_proxy_credentials failure triggers best-effort rollback stop_runtime!
    rolled_back: list[str] = []

    async def fake_stop_runtime(ep: str) -> None:
        rolled_back.append(ep)

    def handler_alloc(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.method == "GET":
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-rb"}))
        return httpx.Response(
            200,
            text=prefix
            + json.dumps(
                {
                    "endpoint": "m-s-rollback",
                    "accelerator": "T4",
                    "variant": "GPU",
                    "runtimeProxyInfo": {
                        "url": "https://rb.prod.colab.dev",
                        "token": "RB_TOK",
                        "tokenExpiresInSeconds": 3600,
                    },
                }
            ),
        )

    def failing_save(*_args, **_kwargs) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_alloc), follow_redirects=False),
    )
    monkeypatch.setattr(colab_module, "save_proxy_credentials", failing_save)
    monkeypatch.setattr(colab_module, "stop_runtime", fake_stop_runtime)

    with pytest.raises(OSError, match="disk full"):
        await colab_module.create_runtime(gpu="T4")
    assert rolled_back == ["m-s-rollback"]

    # 3. CancelledError after POST triggers shielded fast reconcile & rollback.
    rolled_back.clear()
    post_started = asyncio.Event()

    async def async_cancel_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.method == "GET" and not post_started.is_set():
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-can"}))
        if request.method == "POST":
            post_started.set()
            await asyncio.sleep(10)
            return httpx.Response(500)
        # Reconcile GET during cancellation discovers the allocated endpoint
        return httpx.Response(
            200,
            text=prefix + json.dumps({"endpoint": "m-s-cancelled-ep", "accelerator": "T4"}),
        )

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(async_cancel_handler), follow_redirects=False),
    )
    task = asyncio.create_task(colab_module.create_runtime(gpu="T4"))
    await asyncio.wait_for(post_started.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=3.0)
    assert rolled_back == ["m-s-cancelled-ep"]


@pytest.mark.asyncio
async def test_external_runtime_assignments_retry_stop_404_auth_401_usage_null_tpu_and_proxy_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    monkeypatch.setattr(colab_module, "_ASSIGNMENTS_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(colab_module, "_STOP_RETRY_BACKOFF_SECONDS", 0.0)
    prefix = ")]}'\n"

    # 1. GET /assignments retries 503 twice, then resolves external runtime missing runtimeProxyInfo
    #    via /tun/m/runtime-proxy-token so host/port & creds are populated.
    assign_attempts = 0
    oauth_calls = 0

    def handler_inventory(request: httpx.Request) -> httpx.Response:
        nonlocal assign_attempts, oauth_calls
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            oauth_calls += 1
            return httpx.Response(200, json={"access_token": f"access-{oauth_calls}", "expires_in": 3600})
        if request.url.path == "/tun/m/assignments":
            assign_attempts += 1
            if assign_attempts <= 2:
                return httpx.Response(503, text="transient blip")
            return httpx.Response(
                200,
                text=prefix
                + json.dumps(
                    {
                        "assignments": [
                            {"endpoint": "m-s-ext-browser", "accelerator": "L4", "variant": "GPU"},
                            {"endpoint": "m-s-tpu-str2", "accelerator": "V5P1", "variant": "2"},
                            {"endpoint": "m-s-tpu-v4", "accelerator": "V4_8", "variant": "GPU"},
                        ]
                    }
                ),
            )
        if request.url.path == "/tun/m/runtime-proxy-token":
            assert request.url.params.get("endpoint") == "m-s-ext-browser"
            return httpx.Response(
                200,
                text=prefix
                + json.dumps(
                    {
                        "url": "https://ext-browser.prod.colab.googleusercontent.com",
                        "token": "EXT_PROXY_TOKEN",
                        "tokenExpiresInSeconds": 3600,
                    }
                ),
            )
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_inventory), follow_redirects=False),
    )

    inv = await colab_module.list_owned_instances()
    assert assign_attempts == 3
    assert [i.provider_instance_id for i in inv.instances] == ["m-s-ext-browser"]
    ext = inv.instances[0]
    assert ext.host == "ext-browser.prod.colab.googleusercontent.com"
    assert ext.port == 443
    assert len(ext.ssh_endpoints) == 1
    assert colab_module.load_proxy_credentials("m-s-ext-browser")["token"] == "EXT_PROXY_TOKEN"

    # 2. stop_runtime treats POST 404 as already-stopped and removes credentials.
    def handler_stop_404(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tun/m/unassign/m-s-ext-browser":
            if request.method == "GET":
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-stop"}))
            return httpx.Response(404, text="already gone")
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_stop_404), follow_redirects=False),
    )
    await colab_module.stop_runtime("m-s-ext-browser")
    assert colab_module.load_proxy_credentials("m-s-ext-browser") is None

    # 3. stop_runtime POST 503 reconciles against /tun/m/assignments and succeeds when absent.
    colab_module.save_proxy_credentials(
        "m-s-stop503",
        proxy_url="https://stop503.prod.colab.dev",
        token="STOP_TOK",
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
    )

    def handler_stop_503(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tun/m/unassign/m-s-stop503":
            if request.method == "GET":
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-503"}))
            return httpx.Response(503, text="upstream timeout")
        if request.url.path == "/tun/m/assignments":
            return httpx.Response(200, text=prefix + json.dumps({"assignments": []}))
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_stop_503), follow_redirects=False),
    )
    await colab_module.stop_runtime("m-s-stop503")
    assert colab_module.load_proxy_credentials("m-s-stop503") is None

    # 4. HTTP 401 invalidates _ACCESS_TOKEN_CACHE, refreshes OAuth token, and retries once;
    #    get_account_usage falls back when currentBalance/rate/count are explicit JSON null.
    ccu_calls = 0

    def handler_401_and_nulls(request: httpx.Request) -> httpx.Response:
        nonlocal ccu_calls, oauth_calls
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            oauth_calls += 1
            return httpx.Response(200, json={"access_token": f"refreshed-{oauth_calls}", "expires_in": 3600})
        if request.url.path == "/tun/m/ccu-info":
            ccu_calls += 1
            if ccu_calls == 1:
                return httpx.Response(401, text="token expired")
            assert request.headers["authorization"] == f"Bearer refreshed-{oauth_calls}"
            return httpx.Response(
                200,
                text=prefix
                + json.dumps(
                    {
                        "currentBalance": None,
                        "paidComputeUnitsBalance": 73.5,
                        "consumptionRateHourly": None,
                        "consumption_rate_hourly": 2.25,
                        "assignmentsCount": None,
                        "assignments_count": 3,
                    }
                ),
            )
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_401_and_nulls), follow_redirects=False),
    )
    usage = await colab_module.get_account_usage()
    assert ccu_calls == 2
    assert usage.current_balance == pytest.approx(73.5)
    assert usage.consumption_rate_hourly == pytest.approx(2.25)
    assert usage.assignments_count == 3

    # 5. _is_tpu expanded variants & accelerators.
    assert colab_module._is_tpu("2", None) is True
    assert colab_module._is_tpu("GPU", "V5P1") is True
    assert colab_module._is_tpu("GPU", "V2_8") is True
    assert colab_module._is_tpu("GPU", "V3_8") is True
    assert colab_module._is_tpu("GPU", "V4_8") is True
    assert colab_module._is_tpu("GPU", "L4") is False

    # 6. _validate_proxy_url domain allowlist + BMS_COLAB_ALLOW_LOCAL_PROXY=1.
    assert colab_module._validate_proxy_url("https://abc.prod.colab.googleusercontent.com").hostname == "abc.prod.colab.googleusercontent.com"
    assert colab_module._validate_proxy_url("https://colab.research.google.com").hostname == "colab.research.google.com"
    assert colab_module._validate_proxy_url("https://p.prod.colab.dev").hostname == "p.prod.colab.dev"
    for bad_url in (
        "https://evil.example.com",
        "https://colab.dev",
        "https://notcolab.dev",
        "https://127.0.0.1:8443",
        "https://localhost:8443",
    ):
        with pytest.raises(colab_module.ColabInventoryError):
            colab_module._validate_proxy_url(bad_url)
    monkeypatch.setenv("BMS_COLAB_ALLOW_LOCAL_PROXY", "1")
    assert colab_module._validate_proxy_url("https://127.0.0.1:8443").hostname == "127.0.0.1"
    assert colab_module._validate_proxy_url("https://localhost:8443").hostname == "localhost"
    with pytest.raises(colab_module.ColabInventoryError):
        colab_module._validate_proxy_url("https://evil.example.com")


@pytest.mark.asyncio
async def test_providers_prepare_host_runtime_x86_64_sudo_and_main_lifespan_closes_colab_masters() -> None:
    captured: list[bytes] = []

    async def fake_runner(_conn, _argv, *, input_bytes=None, timeout=30):
        assert input_bytes is not None
        captured.append(input_bytes)

    conn = RemoteConnection(
        target_id="colab:ep-cuda",
        host="h.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="ep-cuda",
    )
    await providers_module.ColabProviderAdapter().prepare_host_runtime(conn, runner=fake_runner)
    assert len(captured) == 1
    script = captured[0]
    assert b"ldconfig -p 2>/dev/null | grep -q 'libcuda\\.so\\.1 (libc6,x86-64)'" in script
    assert b"sudo -n tee /etc/ld.so.conf.d/00-colab-nvidia.conf" in script
    assert b"sudo -n ldconfig" in script

    # Verify FastAPI lifespan shutdown in main.py awaits colab_control_master.close_all().
    main_path = Path(colab_module.__file__).resolve().parents[2] / "main.py"
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    lifespan_fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan"
    )
    found_close_all = False
    for node in ast.walk(lifespan_fn):
        if (
            isinstance(node, ast.Await)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "close_all"
            and isinstance(node.value.func.value, ast.Name)
            and node.value.func.value.id == "colab_control_master"
        ):
            found_close_all = True
    assert found_close_all is True


@pytest.mark.asyncio
async def test_run_proxy_bridge_sigterm_exits_immediately_during_ws_connect(
    tmp_path: Path,
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    state_path = colab_module.proxy_state_path()
    colab_module.save_proxy_credentials(
        "m-s-sigterm",
        proxy_url="https://sigterm.prod.colab.dev",
        token="SIGTERM_SECRET_TOK",
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        state_path=state_path,
    )

    entered = asyncio.Event()

    @asynccontextmanager
    async def hanging_connector(_ws_url: str, _headers: dict[str, str]):
        entered.set()
        await asyncio.sleep(60)
        yield None

    r_fd, w_fd = os.pipe()
    try:
        bridge_task = asyncio.create_task(
            bridge_module.run_proxy_bridge(
                endpoint="m-s-sigterm",
                state_file=state_path,
                identity=key_path,
                stdin_fd=r_fd,
                stdout_fd=w_fd,
                install_signals=True,
                ws_connector=hanging_connector,
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        t0 = time.monotonic()
        os.kill(os.getpid(), signal.SIGTERM)
        rc = await asyncio.wait_for(bridge_task, timeout=1.5)
        elapsed = time.monotonic() - t0
        assert rc == 0
        assert elapsed < 0.5
    finally:
        os.close(r_fd)
        os.close(w_fd)


@pytest.mark.asyncio
async def test_ensure_fresh_proxy_credentials_force_refresh_and_create_runtime_refetches_oauth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    monkeypatch.setattr(colab_module, "_ASSIGN_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(colab_module, "_RECONCILE_RETRY_BACKOFF_SECONDS", 0.0)
    prefix = ")]}'\n"

    # 1. force_refresh=True bypasses unexpired cached token and fetches fresh token via runtime-proxy-token.
    future_exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    colab_module.save_proxy_credentials(
        "m-s-force",
        proxy_url="https://force.prod.colab.dev",
        token="REJECTED_401_TOK",
        expires_at=future_exp,
    )

    def handler_force(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "oauth-1", "expires_in": 3600})
        if request.url.path == "/tun/m/assignments":
            return httpx.Response(
                200,
                text=prefix
                + json.dumps(
                    {
                        "assignments": [
                            {
                                "endpoint": "m-s-force",
                                "accelerator": "T4",
                                "variant": "GPU",
                                "runtimeProxyInfo": {
                                    "url": "https://force.prod.colab.dev",
                                    "token": "REJECTED_401_TOK",
                                    "tokenExpiresInSeconds": 3600,
                                },
                            }
                        ]
                    }
                ),
            )
        if request.url.path == "/tun/m/runtime-proxy-token":
            return httpx.Response(
                200,
                text=prefix
                + json.dumps(
                    {
                        "url": "https://force.prod.colab.dev",
                        "token": "BRAND_NEW_TOK",
                        "tokenExpiresInSeconds": 3600,
                    }
                ),
            )
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_force), follow_redirects=False),
    )
    refreshed = await colab_module.ensure_fresh_proxy_credentials("m-s-force", force_refresh=True)
    assert refreshed["token"] == "BRAND_NEW_TOK"

    # 2. create_runtime re-fetches OAuth access token inside each retry iteration if expired mid-loop.
    colab_module.clear_access_token_cache()
    oauth_count = 0
    seen_post_auths: list[str] = []

    def handler_oauth_mid_loop(request: httpx.Request) -> httpx.Response:
        nonlocal oauth_count
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            oauth_count += 1
            return httpx.Response(
                200,
                # expires_in=1 -> cached TTL max(0, 1-60) = 0 so next iteration MUST refresh!
                json={"access_token": f"iter-token-{oauth_count}", "expires_in": 1},
            )
        if request.url.path == "/tun/m/assign":
            if request.method == "GET":
                return httpx.Response(200, text=prefix + json.dumps({"token": f"xsrf-{oauth_count}"}))
            seen_post_auths.append(request.headers["authorization"])
            if len(seen_post_auths) == 1:
                return httpx.Response(503, text="retry")
            return httpx.Response(
                200,
                text=prefix
                + json.dumps(
                    {
                        "endpoint": "m-s-reauth",
                        "accelerator": "T4",
                        "variant": "GPU",
                        "runtimeProxyInfo": {
                            "url": "https://reauth.prod.colab.dev",
                            "token": "REAUTH_PROXY",
                            "tokenExpiresInSeconds": 3600,
                        },
                    }
                ),
            )
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_oauth_mid_loop), follow_redirects=False),
    )
    target = await colab_module.create_runtime(gpu="T4")
    assert target.provider_instance_id == "m-s-reauth"
    assert len(seen_post_auths) == 2
    assert seen_post_auths[0] != seen_post_auths[1]


@pytest.mark.asyncio
async def test_vast_rsync_and_quiesce_also_respect_ssh_semaphore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    monkeypatch.setenv("BMS_REMOTE_SSH_MAX_CONCURRENT", "1")

    vast_conn = RemoteConnection(
        target_id="vast:77",
        host="203.0.113.77",
        port=2222,
        username="root",
        remote_root="/opt/biomodstack",
    )
    active = 0
    max_active = 0

    async def fake_run(argv, **_kwargs):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.05)
        active -= 1
        if any("quiesce" in str(p) for p in argv):
            return CommandResult(
                0,
                json.dumps({"schema": "bms.provision-transport.v1", "operation_id": "op-v", "quiescent": True}),
                "",
            )
        return CommandResult(0, "ok", "")

    monkeypatch.setattr(transport_module, "_run", fake_run)
    src = tmp_path / "src.txt"
    src.write_text("abc", encoding="utf-8")

    await asyncio.gather(
        transport_module.rsync_to_remote(vast_conn, src, "/opt/biomodstack/x"),
        transport_module.rsync_from_remote(vast_conn, "/opt/biomodstack/x", tmp_path / "out"),
        transport_module.quiesce_provision(vast_conn, "op-v"),
    )
    assert max_active == 1

