#!/usr/bin/env python3
"""Stdlib single-container pipelined `--serve=<dir>` batch driver for colabfold-cuda.

Drives untouched upstream `sokrypton/colabfold-cuda` (`b3b5187e`) binaries
(`cf-af3`, `cf-ef2`, `cf-bioemu2`) in direct two-step `--serve=<dir>` mode
against read-only (`:ro`) pre-decompressed weight mounts:

- Weights load onto the GPU ONCE per container invocation instead of N times.
- CPU featurisation (`af3-featurise` / `ef2-featurise` / `bioemu2-featurise`)
  for item `i+1` overlaps concurrently with GPU folding of item `i`.
- Atomic `.tmp` -> `.job` handoff and `.done` / `.log` completion polling with
  continuous liveness monitoring so crashed servers never hang.
- Guaranteed clean `quit` + process-group `SIGTERM`/`SIGKILL` teardown in
  `finally` so zero stray background processes survive container exit (R16).
- Strictly single-GPU (`--gpus > 1` is incompatible with `--serve` upstream and
  is explicitly rejected here so multi-GPU workloads stay on single-item paths).
"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence

SCHEMA_MANIFEST = "bms.cf_serve_batch.manifest.v1"
SCHEMA_RECEIPT = "bms.cf_serve_batch.receipt.v1"
SUPPORTED_FAMILIES: tuple[str, ...] = (
    "protenix2",
    "boltz2",
    "opendde_v2",
    "ef2",
    "bioemu2",
)

_SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")
_SERVING_MARKER = ": serving "
_MAX_CAPTURED_LINES = 2000


class ServeBatchError(RuntimeError):
    """Base error for colabfold-cuda `--serve` batch execution."""


class ServeServerStartupError(ServeBatchError):
    """Raised when the resident `--serve` server fails to start or become ready."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        server_output: str = "",
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.server_output = server_output


class ServeServerCrashedError(ServeBatchError):
    """Raised when the resident `--serve` server dies before completing a job."""

    def __init__(
        self,
        message: str,
        *,
        job_id: str | None = None,
        returncode: int | None = None,
        server_output: str = "",
    ) -> None:
        super().__init__(message)
        self.job_id = job_id
        self.returncode = returncode
        self.server_output = server_output


class ServeJobTimeoutError(ServeBatchError):
    """Raised when a submitted `--serve` job exceeds its timeout."""

    def __init__(
        self,
        message: str,
        *,
        job_id: str,
        timeout: float,
        server_output: str = "",
        request_id: str | None = None,
        attempt_id: str | None = None,
        job_token: str | None = None,
        pool_key: str | None = None,
        reconcilable: bool = False,
    ) -> None:
        super().__init__(message)
        self.job_id = job_id
        self.timeout = timeout
        self.server_output = server_output
        self.request_id = request_id
        self.attempt_id = attempt_id
        self.job_token = job_token
        self.pool_key = pool_key
        self.reconcilable = bool(reconcilable)


class ServeJobFailedError(ServeBatchError):
    """Raised when a submitted `--serve` job exits with a non-zero exit code."""

    def __init__(
        self,
        message: str,
        *,
        job_id: str,
        exit_code: int,
        log_text: str = "",
        item: Any = None,
    ) -> None:
        super().__init__(message)
        self.job_id = job_id
        self.exit_code = exit_code
        self.log_text = log_text
        self.item = item


@dataclass
class ServeSubJob:
    """One GPU fold submission sharing a featurised directory (e.g. ef2 samples / bioemu2 seeds)."""

    flags: list[str]
    meta: Any = None


@dataclass
class PreparedServeJob:
    """Featurised item payload handed from CPU `featurise_fn` to GPU `--serve` submission."""

    featurised_dir: Path
    flags: list[str] = field(default_factory=list)
    subjobs: list[ServeSubJob] | None = None
    cleanup_dirs: list[Path] = field(default_factory=list)
    context: Any = None
    subjob_results: list[tuple[ServeSubJob, int, str]] = field(default_factory=list)


def validate_single_gpu_serve_args(cmd: Sequence[str], *, gpus: int = 1) -> None:
    """Reject `--gpus > 1` since upstream colabfold-cuda `--serve` is single-GPU only."""
    if isinstance(gpus, bool) or int(gpus) != 1:
        raise ValueError(
            f"colabfold-cuda --serve batching requires single-GPU execution (gpus=1); got gpus={gpus!r}. "
            "Route multi-GPU workloads to the standard single-item adapter."
        )
    cmd_list = [str(tok) for tok in cmd]
    for idx, token in enumerate(cmd_list):
        if token.startswith("--gpus="):
            raw = token.split("=", 1)[1].strip()
            try:
                val = int(raw)
            except ValueError as exc:
                raise ValueError(f"Invalid --gpus value in serve command: {token!r}") from exc
            if val != 1:
                raise ValueError(
                    f"colabfold-cuda --serve mode is incompatible with --gpus={val} (single-GPU only)"
                )
        elif token == "--gpus":
            if idx + 1 >= len(cmd_list):
                raise ValueError("Missing value after --gpus in serve command")
            raw = cmd_list[idx + 1].strip()
            try:
                val = int(raw)
            except ValueError as exc:
                raise ValueError(f"Invalid --gpus value in serve command: {raw!r}") from exc
            if val != 1:
                raise ValueError(
                    f"colabfold-cuda --serve mode is incompatible with --gpus {val} (single-GPU only)"
                )


def _import_resident_pool():
    lib_dir = str(Path(__file__).resolve().parent)
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    try:
        import cf_resident_pool  # type: ignore[import-not-found]
        return cf_resident_pool
    except ImportError:
        return None


_POOL_MOD = _import_resident_pool()
CfNativeInvocation = getattr(_POOL_MOD, "CfNativeInvocation", None)
build_cf_native_invocation = getattr(_POOL_MOD, "build_cf_native_invocation", None)
STAGE_TIMINGS_SCHEMA = getattr(_POOL_MOD, "STAGE_TIMINGS_SCHEMA", "bms.cf_stage_timings.v1")
build_stage_timings = getattr(_POOL_MOD, "build_stage_timings", None)
ResidentAckLostError = getattr(_POOL_MOD, "ResidentAckLostError", None)
reconcile_resident_attempt = getattr(_POOL_MOD, "reconcile_resident_attempt", None)


def resolve_resident_serve_client(
    *,
    family: str | None = None,
    weights_bundle_id: str | Path | None = None,
    no_fp8: bool | None = None,
    container_digest: str | None = None,
    gpu_count: int = 1,
    poll_interval: float = 0.02,
    env: Mapping[str, str] | None = None,
):
    """Return a live compatible `ResidentServeClient` if available, else `None`."""
    pool_mod = _import_resident_pool()
    if pool_mod is None:
        return None
    return pool_mod.resolve_resident_serve_client(
        family=family,
        weights_bundle_id=weights_bundle_id,
        no_fp8=no_fp8,
        container_digest=container_digest,
        gpu_count=gpu_count,
        poll_interval=poll_interval,
        env=env,
    )


def has_compatible_resident_server(
    *,
    family: str | None = None,
    weights_bundle_id: str | Path | None = None,
    no_fp8: bool | None = None,
    container_digest: str | None = None,
    gpu_count: int = 1,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True iff a live resident `--serve` daemon matches the requested model."""
    return (
        resolve_resident_serve_client(
            family=family,
            weights_bundle_id=weights_bundle_id,
            no_fp8=no_fp8,
            container_digest=container_digest,
            gpu_count=gpu_count,
            env=env,
        )
        is not None
    )


def can_use_serve_batch(
    *,
    gpu_count: int = 1,
    item_count: int = 0,
    eligible: bool = True,
    family: str | None = None,
    weights_bundle_id: str | Path | None = None,
    no_fp8: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True iff a batch is eligible for `--serve` execution (per-job or resident pool)."""
    if isinstance(gpu_count, bool):
        return False
    if not bool(eligible) or int(gpu_count) != 1:
        return False
    count = int(item_count)
    if count >= 2:
        return True
    if count == 1:
        return has_compatible_resident_server(
            family=family,
            weights_bundle_id=weights_bundle_id,
            no_fp8=no_fp8,
            gpu_count=1,
            env=env,
        )
    return False


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp") if path.suffix == ".job" else path.parent / f".{path.name}.tmp"
    encoded = text.encode("utf-8")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        view = memoryview(encoded)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"Short write while writing {tmp_path}")
            view = view[written:]
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise
    os.close(fd)
    os.replace(tmp_path, path)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _parse_done_exit_code(done_path: Path, *, wait_grace: float = 0.25) -> int:
    deadline = time.monotonic() + wait_grace
    last_raw = ""
    while True:
        try:
            raw = done_path.read_text(encoding="utf-8", errors="replace").strip()
        except FileNotFoundError:
            raw = ""
        last_raw = raw
        if raw:
            first_token = raw.splitlines()[0].strip().split()[0]
            try:
                return int(first_token)
            except ValueError:
                pass
        if time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    raise ServeBatchError(f"Unparseable exit code in {done_path}: {last_raw!r}")


class ServeBatchServer:
    """Context manager driving one resident `cf-* --serve=<dir>` GPU server subprocess."""

    def __init__(
        self,
        server_cmd: Sequence[str],
        *,
        serve_dir: Path | str,
        startup_timeout: float = 120.0,
        shutdown_timeout: float = 10.0,
        poll_interval: float = 0.02,
        env: Mapping[str, str] | None = None,
        gpus: int = 1,
    ) -> None:
        cmd_list = [str(tok) for tok in server_cmd]
        if not cmd_list:
            raise ValueError("server_cmd must not be empty")
        validate_single_gpu_serve_args(cmd_list, gpus=gpus)

        self.serve_dir = Path(serve_dir).expanduser().resolve()
        self.startup_timeout = float(startup_timeout)
        self.shutdown_timeout = float(shutdown_timeout)
        self.poll_interval = max(0.005, float(poll_interval))
        self.env = dict(env) if env is not None else None

        has_serve_flag = any(tok == "--serve" or tok.startswith("--serve=") for tok in cmd_list)
        if not has_serve_flag:
            cmd_list.append(f"--serve={self.serve_dir}")
        self.server_cmd: list[str] = cmd_list

        self._proc: subprocess.Popen[str] | None = None
        self._reader_thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._output_lock = threading.Lock()
        self._output_lines: deque[str] = deque(maxlen=_MAX_CAPTURED_LINES)
        self._closed = False
        self.start_ticks: int | None = None
        self.startup_ms: float = 0.0
        self.load_ms: float = 0.0
        self.dropped_stale_replies: list[dict[str, Any]] = []
        self.last_submit_timings: dict[str, float] = {}

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def returncode(self) -> int | None:
        return self._proc.poll() if self._proc is not None else None

    @property
    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def captured_output(self) -> str:
        with self._output_lock:
            return "".join(self._output_lines)

    def _drain_stdout(self, proc: subprocess.Popen[str]) -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            for line in stream:
                with self._output_lock:
                    self._output_lines.append(line)
                if _SERVING_MARKER in line:
                    self._ready_event.set()
        except ValueError:
            # Pipe closed during teardown.
            pass

    def start(self) -> ServeBatchServer:
        if self._proc is not None:
            return self
        self._closed = False
        self._ready_event.clear()
        with self._output_lock:
            self._output_lines.clear()

        self.serve_dir.mkdir(parents=True, exist_ok=True)
        proc_env = os.environ.copy()
        if self.env is not None:
            proc_env.update(self.env)
        proc_env.setdefault("PYTHONNOUSERSITE", "1")

        t_spawn0 = time.monotonic()
        try:
            proc = subprocess.Popen(
                self.server_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=proc_env,
                start_new_session=True,
            )
        except OSError as exc:
            raise ServeServerStartupError(
                f"Failed to launch colabfold-cuda --serve server {self.server_cmd[0]!r}: {exc}",
                returncode=None,
                server_output="",
            ) from exc

        t_spawned = time.monotonic()
        self.startup_ms = round(max(0.0, (t_spawned - t_spawn0) * 1000.0), 3)
        pool_mod = _import_resident_pool()
        self.start_ticks = pool_mod.process_start_ticks(proc.pid) if pool_mod is not None else None
        self._proc = proc
        self._reader_thread = threading.Thread(
            target=self._drain_stdout,
            args=(proc,),
            name=f"cf-serve-drain-{proc.pid}",
            daemon=True,
        )
        self._reader_thread.start()

        deadline = time.monotonic() + self.startup_timeout
        while True:
            if self._ready_event.is_set():
                self.load_ms = round(max(0.0, (time.monotonic() - t_spawned) * 1000.0), 3)
                return self
            rc = proc.poll()
            if rc is not None:
                self._join_reader(timeout=1.0)
                output = self.captured_output
                self._cleanup_process_handle()
                raise ServeServerStartupError(
                    f"colabfold-cuda --serve server exited during startup with code {rc}.\n"
                    f"Command: {' '.join(self.server_cmd)}\nOutput:\n{output[-4000:]}",
                    returncode=rc,
                    server_output=output,
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                self._terminate_process_group(grace_seconds=2.0)
                self._join_reader(timeout=1.0)
                output = self.captured_output
                self._cleanup_process_handle()
                raise ServeServerStartupError(
                    f"colabfold-cuda --serve server timed out after {self.startup_timeout:.1f}s "
                    f"waiting for readiness marker {_SERVING_MARKER!r}.\n"
                    f"Command: {' '.join(self.server_cmd)}\nOutput:\n{output[-4000:]}",
                    returncode=proc.poll(),
                    server_output=output,
                )
            self._ready_event.wait(timeout=min(0.05, remaining))

    def submit(
        self,
        job_id: str,
        featurised_dir: Path | str,
        flags: Sequence[str],
        *,
        timeout: float | None = 3600.0,
        request_id: str | None = None,
        attempt_id: str | None = None,
    ) -> tuple[int, str]:
        """Atomically enqueue one featurised job bound to `(request_id, attempt_id)` and wait for `.done`."""
        if not job_id or not _SAFE_JOB_ID_RE.fullmatch(job_id) or job_id in {".", ".."}:
            raise ValueError(f"Unsafe or empty serve job_id: {job_id!r}")
        if self._proc is None:
            raise ServeBatchError("ServeBatchServer has not been started")

        rc = self._proc.poll()
        if rc is not None:
            self._join_reader(timeout=0.5)
            output = self.captured_output
            raise ServeServerCrashedError(
                f"colabfold-cuda --serve server already exited (code {rc}) before submitting job {job_id}.\n"
                f"Server output:\n{output[-4000:]}",
                job_id=job_id,
                returncode=rc,
                server_output=output,
            )

        eff_req = str(request_id).strip() if request_id is not None and str(request_id).strip() else None
        eff_att = str(attempt_id).strip() if attempt_id is not None and str(attempt_id).strip() else None
        if eff_req is not None or eff_att is not None:
            import hashlib
            bind_digest = hashlib.sha256(f"{eff_req or ''}\0{eff_att or ''}".encode("utf-8")).hexdigest()[:12]
            wire_id = f"{job_id}__{bind_digest}"
        else:
            wire_id = job_id

        feat_str = str(Path(featurised_dir).expanduser().resolve())
        if "\n" in feat_str or "\r" in feat_str:
            raise ValueError(f"featurised_dir path must not contain newlines: {feat_str!r}")
        lines = [feat_str]
        for flag in flags:
            flag_str = str(flag).strip()
            if not flag_str:
                continue
            if "\n" in flag_str or "\r" in flag_str:
                raise ValueError(f"Serve job flag must not contain newlines: {flag_str!r}")
            lines.append(flag_str)
        payload = "\n".join(lines) + "\n"

        job_path = self.serve_dir / f"{wire_id}.job"
        done_path = self.serve_dir / f"{wire_id}.done"
        log_path = self.serve_dir / f"{wire_id}.log"

        # Drop stale pre-existing reply control files without touching any completed science outputs.
        if done_path.is_file():
            self.dropped_stale_replies.append({
                "reason": "preexisting_done_before_submit",
                "job_id": job_id,
                "wire_id": wire_id,
                "request_id": eff_req,
                "attempt_id": eff_att,
            })
            done_path.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)

        t_q0 = time.monotonic()
        _atomic_write_text(job_path, payload)
        t_q1 = time.monotonic()
        try:
            job_mtime_ns = job_path.stat().st_mtime_ns
        except OSError:
            job_mtime_ns = None

        pool_mod = _import_resident_pool()
        start_ts = time.monotonic()
        exit_code: int | None = None
        while True:
            if done_path.is_file():
                if pool_mod is not None:
                    ok, parsed_rc, stale_reason, _meta = pool_mod.parse_bound_done_reply(
                        done_path,
                        expected_request_id=eff_req,
                        expected_attempt_id=eff_att,
                        expected_job_token=wire_id,
                        expected_server_pid=self.pid,
                        expected_server_start_ticks=self.start_ticks,
                        min_mtime_ns=job_mtime_ns,
                        job_path=job_path,
                    )
                    if ok and parsed_rc is not None:
                        exit_code = parsed_rc
                        break
                    self.dropped_stale_replies.append({
                        "reason": stale_reason or "stale_reply",
                        "job_id": job_id,
                        "wire_id": wire_id,
                        "request_id": eff_req,
                        "attempt_id": eff_att,
                    })
                    done_path.unlink(missing_ok=True)
                else:
                    exit_code = _parse_done_exit_code(done_path)
                    break
            rc = self._proc.poll()
            if rc is not None:
                # Brief grace in case the server wrote .done immediately before exiting.
                time.sleep(0.05)
                if done_path.is_file():
                    if pool_mod is not None:
                        ok, parsed_rc, _stale_reason, _meta = pool_mod.parse_bound_done_reply(
                            done_path,
                            expected_request_id=eff_req,
                            expected_attempt_id=eff_att,
                            expected_job_token=wire_id,
                            expected_server_pid=self.pid,
                            expected_server_start_ticks=self.start_ticks,
                        )
                        if ok and parsed_rc is not None:
                            exit_code = parsed_rc
                            break
                    else:
                        exit_code = _parse_done_exit_code(done_path)
                        break
                self._join_reader(timeout=1.0)
                output = self.captured_output
                log_tail = ""
                if log_path.is_file():
                    log_tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                raise ServeServerCrashedError(
                    f"colabfold-cuda --serve server died mid-batch (exit code {rc}) while running job {job_id}.\n"
                    f"Job log:\n{log_tail}\nServer output:\n{output[-4000:]}",
                    job_id=job_id,
                    returncode=rc,
                    server_output=output,
                )
            if timeout is not None and (time.monotonic() - start_ts) >= float(timeout):
                output = self.captured_output
                raise ServeJobTimeoutError(
                    f"colabfold-cuda --serve job {job_id} timed out after {float(timeout):.1f}s.\n"
                    f"Server output:\n{output[-4000:]}",
                    job_id=job_id,
                    timeout=float(timeout),
                    server_output=output,
                    request_id=eff_req,
                    attempt_id=eff_att,
                    job_token=wire_id,
                )
            time.sleep(self.poll_interval)

        t_done = time.monotonic()
        assert exit_code is not None
        log_text = ""
        if log_path.is_file():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")

        self.last_submit_timings = {
            "queue_ms": round(max(0.0, (t_q1 - t_q0) * 1000.0), 3),
            "transfer_ms": 0.0,
            "compute_ms": round(max(0.0, (t_done - start_ts) * 1000.0), 3),
        }
        done_path.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)
        job_path.unlink(missing_ok=True)
        return exit_code, log_text

    @staticmethod
    def _reap_process_group(pgid: int) -> None:
        while True:
            try:
                pid, _ = os.waitpid(-pgid, os.WNOHANG)
                if pid <= 0:
                    break
            except ChildProcessError:
                break

    @classmethod
    def _process_group_alive(cls, pgid: int) -> bool:
        cls._reap_process_group(pgid)
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def _terminate_process_group(self, *, grace_seconds: float) -> None:
        proc = self._proc
        if proc is None:
            return
        pgid = proc.pid
        if proc.poll() is not None and not self._process_group_alive(pgid):
            return
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            if proc.poll() is None:
                proc.terminate()
        deadline = time.monotonic() + max(0.2, grace_seconds)
        while time.monotonic() < deadline:
            if proc.poll() is not None and not self._process_group_alive(pgid):
                return
            try:
                proc.wait(timeout=min(0.05, max(0.01, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
            if proc.poll() is not None and not self._process_group_alive(pgid):
                return
            time.sleep(0.02)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            if proc.poll() is None:
                proc.kill()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            pass
        kill_deadline = time.monotonic() + 2.0
        while self._process_group_alive(pgid) and time.monotonic() < kill_deadline:
            time.sleep(0.02)

    def _join_reader(self, *, timeout: float = 2.0) -> None:
        if self._reader_thread is not None and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=timeout)

    def _cleanup_process_handle(self) -> None:
        proc = self._proc
        if proc is not None and proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass

    def close(self) -> None:
        """Send atomic `quit` job and guarantee zero surviving child processes (R16)."""
        if self._closed:
            return
        self._closed = True
        proc = self._proc
        if proc is None:
            return

        quit_job = self.serve_dir / "quit.job"
        quit_tmp = self.serve_dir / "quit.tmp"
        quit_done = self.serve_dir / "quit.done"
        quit_log = self.serve_dir / "quit.log"
        try:
            if proc.poll() is None:
                try:
                    _atomic_write_text(quit_job, "quit\n")
                except OSError:
                    pass
                try:
                    proc.wait(timeout=self.shutdown_timeout)
                except subprocess.TimeoutExpired:
                    self._terminate_process_group(grace_seconds=min(5.0, max(1.0, self.shutdown_timeout / 2.0)))
        finally:
            if proc.poll() is None:
                self._terminate_process_group(grace_seconds=1.0)
            self._join_reader(timeout=2.0)
            self._cleanup_process_handle()
            for p in (quit_tmp, quit_job, quit_done, quit_log):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass

    def __enter__(self) -> ServeBatchServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def _coerce_prepared_job(raw: Any) -> PreparedServeJob:
    if isinstance(raw, PreparedServeJob):
        return raw
    if isinstance(raw, tuple):
        if len(raw) == 2:
            return PreparedServeJob(featurised_dir=Path(raw[0]), flags=list(raw[1]))
        if len(raw) == 3:
            return PreparedServeJob(featurised_dir=Path(raw[0]), flags=list(raw[1]), context=raw[2])
    if isinstance(raw, Mapping) and "featurised_dir" in raw:
        subjobs = raw.get("subjobs")
        cleanup = raw.get("cleanup_dirs") or []
        return PreparedServeJob(
            featurised_dir=Path(raw["featurised_dir"]),
            flags=list(raw.get("flags") or []),
            subjobs=list(subjobs) if subjobs is not None else None,
            cleanup_dirs=[Path(d) for d in cleanup],
            context=raw.get("context"),
        )
    raise TypeError(
        "featurise_fn must return PreparedServeJob, (featurised_dir, flags[, context]), "
        f"or mapping with 'featurised_dir'; got {type(raw).__name__}"
    )


def _cleanup_prepared_dirs(prepared: PreparedServeJob, *, cleanup_featurised: bool) -> None:
    targets: list[Path] = []
    if prepared.cleanup_dirs:
        targets.extend(prepared.cleanup_dirs)
    elif cleanup_featurised:
        targets.append(prepared.featurised_dir)
    for target in targets:
        try:
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.exists():
                target.unlink(missing_ok=True)
        except OSError:
            pass


def _accumulate_submit_timings(server: Any, timing_acc: dict[str, float] | None) -> None:
    if timing_acc is None:
        return
    sub = getattr(server, "last_submit_timings", None)
    if isinstance(sub, Mapping):
        for key in ("queue_ms", "transfer_ms", "compute_ms"):
            timing_acc[key] = timing_acc.get(key, 0.0) + float(sub.get(key) or 0.0)


def _run_pipelined_loop(
    server: Any,
    item_list: list[Any],
    featurise_fn: Callable[[Any], Any],
    finalize_fn: Callable[[Any, PreparedServeJob, int, str], Any],
    *,
    prefetch_depth: int,
    job_timeout: float,
    fail_fast: bool,
    cleanup_featurised: bool,
    results: list[Any],
    start_index: int = 0,
    seq_counter: int = 0,
    request_id: str | None = None,
    attempt_id: str | None = None,
    timing_acc: dict[str, float] | None = None,
) -> int:
    slice_items = item_list[start_index:]
    if not slice_items:
        return seq_counter

    def _timed_featurise(item: Any) -> tuple[Any, float]:
        t0 = time.monotonic()
        out = featurise_fn(item)
        return out, max(0.0, (time.monotonic() - t0) * 1000.0)

    if prefetch_depth == 0:
        for offset, item in enumerate(slice_items):
            idx = start_index + offset
            try:
                raw_prepared, feat_ms = _timed_featurise(item)
                if timing_acc is not None:
                    timing_acc["featurise_ms"] = timing_acc.get("featurise_ms", 0.0) + feat_ms
                prepared = _coerce_prepared_job(raw_prepared)
            except Exception as exc:
                if fail_fast:
                    raise
                results.append({
                    "status": "error",
                    "stage": "featurise",
                    "index": idx,
                    "error": f"{type(exc).__name__}: {exc}",
                })
                continue
            try:
                seq_counter, item_result = _execute_prepared_on_server(
                    server=server,
                    item=item,
                    prepared=prepared,
                    finalize_fn=finalize_fn,
                    seq_counter=seq_counter,
                    job_timeout=job_timeout,
                    fail_fast=fail_fast,
                    item_index=idx,
                    request_id=request_id,
                    attempt_id=attempt_id,
                    timing_acc=timing_acc,
                )
                results.append(item_result)
            finally:
                _cleanup_prepared_dirs(prepared, cleanup_featurised=cleanup_featurised)
        return seq_counter

    pending: dict[int, Future[tuple[Any, float]]] = {}
    next_to_submit = 0
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="cf-featurise") as executor:
        try:
            pending[0] = executor.submit(_timed_featurise, slice_items[0])
            next_to_submit = 1

            for offset, item in enumerate(slice_items):
                idx = start_index + offset
                fut = pending.pop(offset)
                try:
                    raw_prepared, feat_ms = fut.result()
                    if timing_acc is not None:
                        timing_acc["featurise_ms"] = timing_acc.get("featurise_ms", 0.0) + feat_ms
                    prepared = _coerce_prepared_job(raw_prepared)
                except Exception as exc:
                    if fail_fast:
                        raise
                    results.append({
                        "status": "error",
                        "stage": "featurise",
                        "index": idx,
                        "error": f"{type(exc).__name__}: {exc}",
                    })
                    while next_to_submit < len(slice_items) and len(pending) < prefetch_depth:
                        pending[next_to_submit] = executor.submit(_timed_featurise, slice_items[next_to_submit])
                        next_to_submit += 1
                    if (offset + 1) < len(slice_items) and (offset + 1) not in pending:
                        pending[offset + 1] = executor.submit(_timed_featurise, slice_items[offset + 1])
                        next_to_submit = max(next_to_submit, offset + 2)
                    continue

                while next_to_submit < len(slice_items) and len(pending) < prefetch_depth:
                    pending[next_to_submit] = executor.submit(_timed_featurise, slice_items[next_to_submit])
                    next_to_submit += 1

                try:
                    seq_counter, item_result = _execute_prepared_on_server(
                        server=server,
                        item=item,
                        prepared=prepared,
                        finalize_fn=finalize_fn,
                        seq_counter=seq_counter,
                        job_timeout=job_timeout,
                        fail_fast=fail_fast,
                        item_index=idx,
                        request_id=request_id,
                        attempt_id=attempt_id,
                        timing_acc=timing_acc,
                    )
                    results.append(item_result)
                finally:
                    _cleanup_prepared_dirs(prepared, cleanup_featurised=cleanup_featurised)
        finally:
            for leftover in list(pending.values()):
                if not leftover.cancel():
                    try:
                        raw_leftover, _feat_ms = leftover.result()
                        _cleanup_prepared_dirs(
                            _coerce_prepared_job(raw_leftover),
                            cleanup_featurised=cleanup_featurised,
                        )
                    except Exception:
                        pass
    return seq_counter


def run_pipelined_batch(
    server_cmd: Sequence[str],
    items: Sequence[Any],
    featurise_fn: Callable[[Any], Any],
    finalize_fn: Callable[[Any, PreparedServeJob, int, str], Any],
    *,
    serve_dir: Path | str,
    startup_timeout: float = 120.0,
    job_timeout: float = 3600.0,
    shutdown_timeout: float = 10.0,
    prefetch: int = 1,
    fail_fast: bool = True,
    poll_interval: float = 0.02,
    env: Mapping[str, str] | None = None,
    cleanup_featurised: bool = True,
    gpus: int = 1,
    resident_family: str | None = None,
    resident_bundle_id: str | Path | None = None,
    resident_no_fp8: bool | None = None,
    allow_resident: bool = True,
    fallback_to_local_server: bool = True,
    resident_used_out: dict[str, Any] | None = None,
    request_id: str | None = None,
    attempt_id: str | None = None,
) -> list[Any]:
    """Run a deterministic pipelined batch against cross-job resident or batch-local `--serve`.

    Distinguishes cross-job resident reuse (`execution_mode='cross_job_resident'`)
    from one batch-local `--serve` process (`execution_mode='batch_local_serve'`).
    When `fallback_to_local_server=False` and no compatible resident server is
    available (or it dies before completing any item), raises
    `ResidentServerUnavailableError` so single-item callers take direct native execution.
    A lost acknowledgment (`ResidentAckLostError` / `ServeJobTimeoutError`) never
    triggers a blind fallback rerun.
    """
    validate_single_gpu_serve_args(server_cmd, gpus=gpus)
    item_list = list(items)
    if not item_list:
        return []

    prefetch_depth = max(0, int(prefetch))
    results: list[Any] = []
    seq_counter = 0
    t_batch0 = time.monotonic()
    timing_acc: dict[str, float] = {
        "startup_ms": 0.0,
        "load_ms": 0.0,
        "queue_ms": 0.0,
        "transfer_ms": 0.0,
        "compute_ms": 0.0,
        "ingestion_ms": 0.0,
        "featurise_ms": 0.0,
    }
    process_identities: list[dict[str, Any]] = []
    dropped_stale: list[dict[str, Any]] = []
    resident_completed = 0
    resident_pool_key: str | None = None
    resident_fell_back = False

    def _publish_meta(exec_mode: str, reuse_scope: str, *, used: bool, resident_miss: bool = False) -> None:
        if resident_used_out is None:
            return
        pool_mod = _import_resident_pool()
        total_ms = round(max(0.0, (time.monotonic() - t_batch0) * 1000.0), 3)
        stage_timings = (
            pool_mod.build_stage_timings(**timing_acc, total_ms=total_ms)
            if pool_mod is not None
            else {"schema_name": STAGE_TIMINGS_SCHEMA, "schema_version": 1, "storage": "file_receipt_only", **timing_acc, "total_ms": total_ms}
        )
        resident_used_out.update({
            "used": used,
            "pool_key": resident_pool_key,
            "fallback": resident_fell_back,
            "resident_miss": resident_miss,
            "execution_mode": exec_mode,
            "reuse_scope": reuse_scope,
            "process_identities": list(process_identities),
            "dropped_stale_replies": list(dropped_stale),
            "stage_timings": stage_timings,
        })

    if allow_resident and int(gpus) == 1:
        pool_mod = _import_resident_pool()
        resident_client = (
            pool_mod.resolve_resident_serve_client(
                family=resident_family,
                weights_bundle_id=resident_bundle_id,
                no_fp8=resident_no_fp8,
                gpu_count=gpus,
                poll_interval=poll_interval,
                env=env,
            )
            if pool_mod is not None
            else None
        )
        if resident_client is None and not fallback_to_local_server:
            _publish_meta("resident_miss", "none", used=False, resident_miss=True)
            if pool_mod is not None:
                raise pool_mod.ResidentServerUnavailableError(
                    f"No compatible resident --serve server available for family={resident_family!r}, "
                    f"bundle={resident_bundle_id!r}"
                )
            raise ServeBatchError("Resident --serve pool unavailable and local serve fallback disabled")
        if resident_client is not None:
            resident_pool_key = resident_client.pool_key
            unavail_cls = pool_mod.ResidentServerUnavailableError
            try:
                with resident_client as client:
                    process_identities.append({
                        "mode": "cross_job_resident",
                        "pid": client.pid,
                        "start_ticks": client.start_ticks,
                        "pool_key": client.pool_key,
                    })
                    seq_counter = _run_pipelined_loop(
                        client,
                        item_list,
                        featurise_fn,
                        finalize_fn,
                        prefetch_depth=prefetch_depth,
                        job_timeout=job_timeout,
                        fail_fast=fail_fast,
                        cleanup_featurised=cleanup_featurised,
                        results=results,
                        start_index=0,
                        seq_counter=seq_counter,
                        request_id=request_id,
                        attempt_id=attempt_id,
                        timing_acc=timing_acc,
                    )
                    dropped_stale.extend(getattr(client, "dropped_stale_replies", ()))
                _publish_meta("cross_job_resident", "cross_job_resident", used=True)
                return results
            except unavail_cls as exc:
                dropped_stale.extend(getattr(resident_client, "dropped_stale_replies", ()))
                resident_completed = len(results)
                if not fallback_to_local_server and resident_completed == 0:
                    _publish_meta("resident_miss", "none", used=False, resident_miss=True)
                    raise
                resident_fell_back = True
                print(
                    f"[cf-serve-batch] Resident server {resident_client.pool_key} unavailable "
                    f"({exc}); falling back to batch-local --serve for {len(item_list) - resident_completed} remaining item(s)",
                    file=sys.stderr,
                    flush=True,
                )

    with ServeBatchServer(
        server_cmd,
        serve_dir=serve_dir,
        startup_timeout=startup_timeout,
        shutdown_timeout=shutdown_timeout,
        poll_interval=poll_interval,
        env=env,
        gpus=gpus,
    ) as server:
        timing_acc["startup_ms"] += float(getattr(server, "startup_ms", 0.0) or 0.0)
        timing_acc["load_ms"] += float(getattr(server, "load_ms", 0.0) or 0.0)
        process_identities.append({
            "mode": "batch_local_serve",
            "pid": server.pid,
            "start_ticks": server.start_ticks,
            "pool_key": None,
        })
        _run_pipelined_loop(
            server,
            item_list,
            featurise_fn,
            finalize_fn,
            prefetch_depth=prefetch_depth,
            job_timeout=job_timeout,
            fail_fast=fail_fast,
            cleanup_featurised=cleanup_featurised,
            results=results,
            start_index=len(results),
            seq_counter=seq_counter,
            request_id=request_id,
            attempt_id=attempt_id,
            timing_acc=timing_acc,
        )
        dropped_stale.extend(getattr(server, "dropped_stale_replies", ()))

    if resident_completed > 0:
        _publish_meta("cross_job_resident_then_batch_local", "mixed", used=True)
    else:
        _publish_meta("batch_local_serve", "batch_local", used=False)
    return results


def _submit_with_timeout_wrap(
    server: Any,
    job_id: str,
    featurised_dir: Path,
    flags: Sequence[str],
    *,
    timeout: float,
    request_id: str | None = None,
    attempt_id: str | None = None,
    timing_acc: dict[str, float] | None = None,
) -> tuple[int, str]:
    try:
        if request_id is not None or attempt_id is not None:
            res = server.submit(
                job_id,
                featurised_dir,
                flags,
                timeout=timeout,
                request_id=request_id,
                attempt_id=attempt_id,
            )
        else:
            res = server.submit(job_id, featurised_dir, flags, timeout=timeout)
        _accumulate_submit_timings(server, timing_acc)
        return res
    except TimeoutError as exc:
        raise ServeJobTimeoutError(
            str(exc),
            job_id=job_id,
            timeout=float(timeout),
            request_id=getattr(exc, "request_id", request_id),
            attempt_id=getattr(exc, "attempt_id", attempt_id),
            job_token=getattr(exc, "job_token", None),
            pool_key=getattr(exc, "pool_key", None),
            reconcilable=bool(getattr(exc, "reconcilable", False)),
        ) from exc


def _execute_prepared_on_server(
    *,
    server: Any,
    item: Any,
    prepared: PreparedServeJob,
    finalize_fn: Callable[[Any, PreparedServeJob, int, str], Any],
    seq_counter: int,
    job_timeout: float,
    fail_fast: bool,
    item_index: int = 0,
    request_id: str | None = None,
    attempt_id: str | None = None,
    timing_acc: dict[str, float] | None = None,
) -> tuple[int, Any]:
    if prepared.subjobs is not None:
        sub_results: list[tuple[ServeSubJob, int, str]] = []
        logs: list[str] = []
        overall_rc = 0
        for sub_idx, subjob in enumerate(prepared.subjobs):
            seq_counter += 1
            job_id = f"{seq_counter:06d}"
            item_req_id = f"{request_id}:item{item_index}:sub{sub_idx}" if request_id else None
            rc, log_text = _submit_with_timeout_wrap(
                server,
                job_id,
                prepared.featurised_dir,
                subjob.flags,
                timeout=job_timeout,
                request_id=item_req_id,
                attempt_id=attempt_id,
                timing_acc=timing_acc,
            )
            sub_results.append((subjob, rc, log_text))
            if log_text:
                logs.append(log_text)
            if rc != 0:
                overall_rc = rc
                if fail_fast:
                    raise ServeJobFailedError(
                        f"colabfold-cuda --serve job {job_id} failed with exit code {rc}.\n{log_text[-2000:]}",
                        job_id=job_id,
                        exit_code=rc,
                        log_text=log_text,
                        item=item,
                    )
                break
        prepared.subjob_results = sub_results
        t_ing0 = time.monotonic()
        fin = finalize_fn(item, prepared, overall_rc, "\n".join(logs))
        if timing_acc is not None:
            timing_acc["ingestion_ms"] = timing_acc.get("ingestion_ms", 0.0) + max(0.0, (time.monotonic() - t_ing0) * 1000.0)
        return seq_counter, fin

    seq_counter += 1
    job_id = f"{seq_counter:06d}"
    item_req_id = f"{request_id}:item{item_index}" if request_id else None
    rc, log_text = _submit_with_timeout_wrap(
        server,
        job_id,
        prepared.featurised_dir,
        prepared.flags,
        timeout=job_timeout,
        request_id=item_req_id,
        attempt_id=attempt_id,
        timing_acc=timing_acc,
    )
    if rc != 0 and fail_fast:
        raise ServeJobFailedError(
            f"colabfold-cuda --serve job {job_id} failed with exit code {rc}.\n{log_text[-2000:]}",
            job_id=job_id,
            exit_code=rc,
            log_text=log_text,
            item=item,
        )
    t_ing0 = time.monotonic()
    fin = finalize_fn(item, prepared, rc, log_text)
    if timing_acc is not None:
        timing_acc["ingestion_ms"] = timing_acc.get("ingestion_ms", 0.0) + max(0.0, (time.monotonic() - t_ing0) * 1000.0)
    return seq_counter, fin


# ---------------------------------------------------------------------------
# Family-specific manifest runners (reusing exact run_cf_*_adapter helpers!)
# ---------------------------------------------------------------------------

def _ensure_scripts_on_path() -> None:
    lib_dir = Path(__file__).resolve().parent
    scripts_dir = lib_dir.parent
    for p in (str(scripts_dir), str(lib_dir)):
        if p not in sys.path:
            sys.path.insert(0, p)


def _run_af3_family_manifest(
    manifest: Mapping[str, Any],
    *,
    family: str,
    startup_timeout: float,
    job_timeout: float,
    prefetch: int,
    fail_fast: bool,
) -> dict[str, Any]:
    _ensure_scripts_on_path()
    import cf_af3_common as cf_common
    import run_cf_opendde_adapter as opendde_adapter
    import run_cf_protenix_adapter as protenix_adapter

    gpus = int(manifest.get("gpus", 1))
    validate_single_gpu_serve_args([], gpus=gpus)

    if family == "protenix2":
        model_norm = str(manifest.get("model_name") or "protenix-v2").strip().lower()
        if model_norm not in {"protenix-v2", "protenix_v2", "protenix2"}:
            raise ValueError(f"Protenix colabfold-cuda fast path supports protenix-v2 only; got {model_norm!r}")
        default_seed = "42"
        checkpoint = "protenix-v2"
    else:
        checkpoint = opendde_adapter.validate_opendde_cf_checkpoint(manifest.get("checkpoint", "opendde_v2"))
        cp_size = int(manifest.get("cp_size", 1))
        if cp_size != 1:
            raise ValueError(f"OpenDDE v2 colabfold-cuda --serve requires cp_size=1, got {cp_size}")
        if cf_common.parse_bool(manifest.get("use_template"), default=False):
            raise ValueError("OpenDDE v2 colabfold-cuda enforces use_template=false")
        if cf_common.parse_bool(manifest.get("use_rna_msa"), default=False):
            raise ValueError("OpenDDE v2 colabfold-cuda enforces use_rna_msa=false")
        default_seed = "101"

    use_msa = cf_common.parse_bool(manifest.get("use_msa"), default=True)
    raw_seeds = manifest.get("seeds")
    cli_seeds = (
        cf_common.parse_seeds(raw_seeds, default=default_seed)
        if raw_seeds is not None and str(raw_seeds).strip()
        else None
    )
    n_sample = int(manifest.get("sample", 5))
    n_step = int(manifest.get("step", 200))
    n_cycle = int(manifest.get("cycle", 10))
    no_fp8 = bool(manifest.get("no_fp8", False))
    af3_featurise_bin = str(manifest.get("af3_featurise_bin") or "af3-featurise")
    cf_af3_bin = str(manifest.get("cf_af3_bin") or "cf-af3")

    out_dir = Path(manifest["out_dir"]).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cf_weights_dir = Path(manifest.get("cf_weights_dir") or cf_common.DEFAULT_CF_WEIGHTS_DIR)
    bundle_dir = cf_common.resolve_bundle_dir(
        family,
        cf_weights_dir=cf_weights_dir,
        bundle_dir=manifest.get("bundle_dir"),
        verify_exists=True,
    )
    ccd_path = cf_common.resolve_ccd_path(manifest.get("ccd"), family=family, verify_exists=True)

    if manifest.get("input_json"):
        input_path = Path(manifest["input_json"]).expanduser().resolve()
        tasks = cf_common.load_bms_task_list(input_path)
        input_base_dir: Path | None = input_path.parent
    elif isinstance(manifest.get("tasks"), list) and manifest["tasks"]:
        tasks = list(manifest["tasks"])
        input_base_dir = Path(manifest["input_base_dir"]).resolve() if manifest.get("input_base_dir") else None
    else:
        raise ValueError(f"{family} serve manifest requires 'input_json' or non-empty 'tasks'")

    work_dir_raw = manifest.get("work_dir")
    if work_dir_raw:
        work_root = Path(work_dir_raw).expanduser().resolve()
        work_root.mkdir(parents=True, exist_ok=True)
        temp_ctx = None
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix=f"cf-serve-{family}-")
        work_root = Path(temp_ctx.name).resolve()

    serve_dir = work_root / "serve"
    serve_dir.mkdir(parents=True, exist_ok=True)
    server_cmd = cf_common.build_cf_af3_serve_server_cmd(
        cf_af3_bin=cf_af3_bin,
        bundle_dir=bundle_dir,
        family=family,
        serve_dir=serve_dir,
        no_fp8=no_fp8,
    )
    env = os.environ.copy()
    env.setdefault("PYTHONNOUSERSITE", "1")
    started_at = datetime.now(timezone.utc).isoformat()

    def _featurise(task: dict[str, Any]) -> PreparedServeJob:
        task_seeds = cli_seeds if cli_seeds is not None else cf_common.parse_seeds(task.get("modelSeeds"), default=default_seed)
        prep = cf_common.prepare_cf_af3_task_work(
            task=task,
            family=family,
            work_root=work_root / "tasks",
            bundle_dir=bundle_dir,
            ccd_path=ccd_path,
            seeds=task_seeds,
            n_sample=n_sample,
            n_step=n_step,
            n_cycle=n_cycle,
            use_msa=use_msa,
            gpus=1,
            no_fp8=no_fp8,
            featurise_bin=af3_featurise_bin,
            cf_af3_bin=cf_af3_bin,
            input_base_dir=input_base_dir,
        )
        subprocess.run(prep["featurise_cmd"], check=True, env=env, timeout=job_timeout)
        return PreparedServeJob(
            featurised_dir=prep["feat_dir"],
            flags=prep["serve_flags"],
            cleanup_dirs=[prep["feat_dir"]],
            context=prep,
        )

    def _finalize(task: dict[str, Any], prepared: PreparedServeJob, exit_code: int, log_text: str) -> dict[str, Any]:
        prep = prepared.context
        if exit_code != 0:
            return {
                "status": "error",
                "task_name": prep["task_name"],
                "exit_code": exit_code,
                "log_tail": log_text[-2000:],
            }
        staged_files = cf_common.stage_cf_af3_task_outputs(
            stage_dir=prep["stage_dir"],
            task_name=prep["task_name"],
            seeds=prep["seeds"],
            out_dir=out_dir,
            family=family,
        )
        # Clean up staged intermediates once copied verbatim to out_dir.
        shutil.rmtree(prep["stage_dir"], ignore_errors=True)
        plan = dict(prep["plan"])
        plan["staged_files"] = [str(p) for p in staged_files]
        return plan

    resident_info: dict[str, Any] = {}
    fallback_local = bool(manifest.get("fallback_to_local_server", True))
    try:
        item_results = run_pipelined_batch(
            server_cmd,
            tasks,
            _featurise,
            _finalize,
            serve_dir=serve_dir,
            startup_timeout=startup_timeout,
            job_timeout=job_timeout,
            prefetch=prefetch,
            fail_fast=fail_fast,
            env=env,
            gpus=1,
            resident_family=family,
            resident_bundle_id=bundle_dir.name,
            resident_no_fp8=no_fp8,
            fallback_to_local_server=fallback_local,
            resident_used_out=resident_info,
            request_id=manifest.get("request_id"),
            attempt_id=manifest.get("attempt_id"),
        )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    completed_at = datetime.now(timezone.utc).isoformat()
    succeeded = [r for r in item_results if r.get("status") != "error"]
    failed = [r for r in item_results if r.get("status") == "error"]

    manifest_out_raw = manifest.get("manifest_out")
    if family == "protenix2" and manifest_out_raw:
        adapter_manifest = protenix_adapter.build_protenix_cf_manifest(
            task_results=succeeded,
            bundle_dir=bundle_dir,
            ccd_path=ccd_path,
            gpus=1,
            no_fp8=no_fp8,
            cli_seeds=cli_seeds,
            n_sample=n_sample,
            n_step=n_step,
            n_cycle=n_cycle,
            use_msa=use_msa,
            started_at=started_at,
            completed_at=completed_at,
        )
        _atomic_write_json(Path(manifest_out_raw).expanduser().resolve(), adapter_manifest)
    elif family == "opendde_v2":
        manifest_path = (
            Path(manifest_out_raw).expanduser().resolve()
            if manifest_out_raw
            else (out_dir / "opendde_run_manifest.json")
        )
        first_fold_cmd = list(succeeded[0]["fold_cmds"][0]) if succeeded and succeeded[0].get("fold_cmds") else []
        adapter_manifest = opendde_adapter.build_opendde_cf_manifest(
            task_results=succeeded,
            first_fold_cmd=first_fold_cmd,
            checkpoint=checkpoint,
            bundle_dir=bundle_dir,
            ccd_path=ccd_path,
            dtype=str(manifest.get("dtype") or "bf16"),
            no_fp8=no_fp8,
            cli_seeds=cli_seeds,
            n_sample=n_sample,
            n_step=n_step,
            n_cycle=n_cycle,
            use_msa=use_msa,
            started_at=started_at,
            completed_at=completed_at,
        )
        _atomic_write_json(manifest_path, adapter_manifest)

    return {
        "family": family,
        "server_cmd": server_cmd,
        "resident_serve_used": bool(resident_info.get("used", False)),
        "resident_pool_key": resident_info.get("pool_key"),
        "execution_mode": resident_info.get("execution_mode", "batch_local_serve"),
        "reuse_scope": resident_info.get("reuse_scope", "batch_local"),
        "process_identities": resident_info.get("process_identities", []),
        "dropped_stale_replies": resident_info.get("dropped_stale_replies", []),
        "stage_timings": resident_info.get("stage_timings"),
        "item_count": len(tasks),
        "succeeded_count": len(succeeded),
        "failed_count": len(failed),
        "started_at": started_at,
        "completed_at": completed_at,
        "items": item_results,
    }


def _run_boltz2_manifest(
    manifest: Mapping[str, Any],
    *,
    startup_timeout: float,
    job_timeout: float,
    prefetch: int,
    fail_fast: bool,
) -> dict[str, Any]:
    _ensure_scripts_on_path()
    import run_cf_boltz2_adapter as b2

    gpus = int(manifest.get("gpus", manifest.get("gpu_count", 1)))
    validate_single_gpu_serve_args([], gpus=gpus)

    if manifest.get("yamls"):
        yamls = [Path(p).expanduser().resolve() for p in manifest["yamls"]]
    elif manifest.get("input_dir"):
        yamls = sorted(
            path
            for path in Path(manifest["input_dir"]).expanduser().resolve().iterdir()
            if path.is_file() and path.suffix.lower() in {".yaml", ".yml"}
        )
    else:
        raise ValueError("boltz2 serve manifest requires 'input_dir' or non-empty 'yamls'")
    if not yamls:
        raise ValueError("No Boltz YAML files found for boltz2 serve batch")

    output_dir = Path(manifest.get("output_dir") or "boltz_results_yamls/predictions").expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    flat_output_dir = (
        Path(manifest["flat_output_dir"]).expanduser().resolve()
        if manifest.get("flat_output_dir")
        else None
    )
    if flat_output_dir is not None:
        flat_output_dir.mkdir(parents=True, exist_ok=True)

    output_format = str(manifest.get("output_format") or "pdb").strip().lower()
    if output_format not in {"pdb", "cif"}:
        raise ValueError(f"Unsupported Boltz output_format: {output_format!r}")
    recycling_steps = int(manifest.get("recycling_steps", 3))
    sampling_steps = int(manifest.get("sampling_steps", 50))
    diffusion_samples = int(manifest.get("diffusion_samples", 1))
    seed = int(manifest["seed"]) if manifest.get("seed") is not None else None
    seeds = [int(s) for s in manifest["seeds"]] if manifest.get("seeds") is not None else None
    step_scale = float(manifest["step_scale"]) if manifest.get("step_scale") is not None else None
    no_fp8 = bool(manifest.get("no_fp8", False))
    af3_featurise_bin = str(manifest.get("af3_featurise_bin") or "af3-featurise")
    cf_af3_bin = str(manifest.get("cf_af3_bin") or "cf-af3")

    bundle = b2.resolve_bundle_path(manifest.get("bundle"))
    ccd = b2.resolve_ccd_path(manifest.get("ccd"))

    work_dir_raw = manifest.get("work_dir")
    if work_dir_raw:
        work_root = Path(work_dir_raw).expanduser().resolve()
        work_root.mkdir(parents=True, exist_ok=True)
        temp_ctx = None
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix="cf-serve-boltz2-")
        work_root = Path(temp_ctx.name).resolve()

    serve_dir = work_root / "serve"
    serve_dir.mkdir(parents=True, exist_ok=True)
    server_cmd = b2.build_cf_boltz2_serve_server_cmd(
        cf_af3_bin=cf_af3_bin,
        bundle=bundle,
        serve_dir=serve_dir,
        no_fp8=no_fp8,
    )
    started_at = datetime.now(timezone.utc).isoformat()

    def _featurise(yaml_path: Path) -> PreparedServeJob:
        prep = b2.prepare_boltz2_yaml_work(
            yaml_path,
            output_format=output_format,
            recycling_steps=recycling_steps,
            sampling_steps=sampling_steps,
            diffusion_samples=diffusion_samples,
            seed=seed,
            seeds=seeds,
            step_scale=step_scale,
            ccd=ccd,
            af3_featurise_bin=af3_featurise_bin,
            work_root=work_root / "tasks",
        )
        print(f"[cf-boltz2-serve] Stage 1 ({prep['source']}): {' '.join(prep['feat_cmd'])}", flush=True)
        subprocess.run(prep["feat_cmd"], check=True, timeout=job_timeout)
        return PreparedServeJob(
            featurised_dir=prep["feat_dir"],
            flags=prep["serve_flags"],
            cleanup_dirs=[prep["feat_dir"]],
            context=prep,
        )

    def _finalize(yaml_path: Path, prepared: PreparedServeJob, exit_code: int, log_text: str) -> dict[str, Any]:
        prep = prepared.context
        if exit_code != 0:
            return {
                "status": "error",
                "source_id": prep["source"],
                "exit_code": exit_code,
                "log_tail": log_text[-2000:],
            }
        rows = b2.stage_boltz2_yaml_outputs(
            raw_out=prep["raw_out"],
            source=prep["source"],
            ext=prep["ext"],
            diffusion_samples=diffusion_samples,
            output_dir=output_dir,
            flat_output_dir=flat_output_dir,
            seed=seed,
            seeds=seeds,
        )
        shutil.rmtree(prep["raw_out"], ignore_errors=True)
        return {
            "status": "ok",
            "source_id": prep["source"],
            "samples": rows,
        }

    resident_info: dict[str, Any] = {}
    fallback_local = bool(manifest.get("fallback_to_local_server", True))
    try:
        item_results = run_pipelined_batch(
            server_cmd,
            yamls,
            _featurise,
            _finalize,
            serve_dir=serve_dir,
            startup_timeout=startup_timeout,
            job_timeout=job_timeout,
            prefetch=prefetch,
            fail_fast=fail_fast,
            gpus=1,
            resident_family="boltz2",
            resident_bundle_id=bundle.name,
            resident_no_fp8=no_fp8,
            fallback_to_local_server=fallback_local,
            resident_used_out=resident_info,
            request_id=manifest.get("request_id"),
            attempt_id=manifest.get("attempt_id"),
        )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    if manifest.get("manifest_output"):
        manifest_mode = manifest.get("manifest_mode")
        if not manifest_mode:
            raise ValueError("boltz2 manifest_output requires manifest_mode ('sequence' or 'complex')")
        manifest_dir = flat_output_dir if flat_output_dir is not None else output_dir
        prod_manifest = b2.build_cf_boltz2_producer_manifest(
            predictions_dir=manifest_dir,
            manifest_mode=str(manifest_mode),
            metadata_base64=manifest.get("metadata_base64"),
            producer_sample=manifest.get("producer_sample"),
            protein_science_contract_revision=manifest.get("protein_science_contract_revision"),
        )
        b2._atomic_write_json(Path(manifest["manifest_output"]).expanduser().resolve(), prod_manifest)

    completed_at = datetime.now(timezone.utc).isoformat()
    succeeded = [r for r in item_results if r.get("status") == "ok"]
    failed = [r for r in item_results if r.get("status") != "ok"]
    return {
        "family": "boltz2",
        "server_cmd": server_cmd,
        "resident_serve_used": bool(resident_info.get("used", False)),
        "resident_pool_key": resident_info.get("pool_key"),
        "execution_mode": resident_info.get("execution_mode", "batch_local_serve"),
        "reuse_scope": resident_info.get("reuse_scope", "batch_local"),
        "process_identities": resident_info.get("process_identities", []),
        "dropped_stale_replies": resident_info.get("dropped_stale_replies", []),
        "stage_timings": resident_info.get("stage_timings"),
        "item_count": len(yamls),
        "succeeded_count": len(succeeded),
        "failed_count": len(failed),
        "started_at": started_at,
        "completed_at": completed_at,
        "items": item_results,
    }


def _run_ef2_manifest(
    manifest: Mapping[str, Any],
    *,
    startup_timeout: float,
    job_timeout: float,
    prefetch: int,
    fail_fast: bool,
) -> dict[str, Any]:
    _ensure_scripts_on_path()
    import run_cf_esmfold2_adapter as ef2

    gpus = int(manifest.get("gpus", manifest.get("gpu_count", 1)))
    validate_single_gpu_serve_args([], gpus=gpus)

    if manifest.get("validation_inputs"):
        val_payload = json.loads(Path(manifest["validation_inputs"]).read_text(encoding="utf-8"))
        raw_root = Path(manifest.get("raw_root") or "raw_predictions").expanduser().resolve()
        requests = ef2.build_ef2_validation_requests(
            val_payload["pdbs"],
            val_payload.get("msa_files") or [],
            val_payload.get("settings") or {},
            raw_root,
        )
    elif isinstance(manifest.get("requests"), list) and manifest["requests"]:
        requests = list(manifest["requests"])
    else:
        raise ValueError("ef2 serve manifest requires 'requests' or 'validation_inputs'")

    parsed_items: list[tuple[dict[str, Any], argparse.Namespace, dict[str, str] | None]] = []
    for req in requests:
        args, expected_hashes = ef2.parse_and_validate_ef2_invocation(
            req["argv"],
            receipt_path=req.get("receipt"),
        )
        parsed_items.append((req, args, expected_hashes))

    first_args = parsed_items[0][1]
    model_variant = str(manifest.get("model_variant") or first_args.model_variant)
    model_id_or_path = str(manifest.get("model_id_or_path") or first_args.model_id_or_path or "")
    for _, item_args, _ in parsed_items:
        if item_args.model_variant != first_args.model_variant or item_args.model_id_or_path != first_args.model_id_or_path:
            raise ValueError("All items in one cf-ef2 --serve batch must share the same model_variant/model_id_or_path")

    if manifest.get("fold_bundle") and manifest.get("esmc_bundle"):
        fold_bundle = Path(manifest["fold_bundle"]).expanduser().resolve()
        esmc_bundle = Path(manifest["esmc_bundle"]).expanduser().resolve()
        resolved_model_id = model_id_or_path or ef2.default_model_for_variant(model_variant)
    else:
        weights_dir = ef2.resolve_weights_dir(manifest.get("weights_dir") or manifest.get("cf_weights_dir"))
        fold_bundle, esmc_bundle, resolved_model_id = ef2.resolve_ef2_bundles(
            weights_dir,
            model_variant=model_variant,
            model_id_or_path=model_id_or_path,
        )
    ccd = ef2.resolve_ccd_path(manifest.get("ccd"))
    output_format = str(manifest.get("output_format") or "pdb").strip().lower()
    if output_format not in {"pdb", "cif"}:
        raise ValueError(f"Unsupported ef2 output_format: {output_format!r}")
    ef2_featurise_bin = str(manifest.get("ef2_featurise_bin") or os.environ.get("BMS_CF_EF2_FEATURISE_BIN", "ef2-featurise"))
    cf_ef2_bin = str(manifest.get("cf_ef2_bin") or os.environ.get("BMS_CF_EF2_BIN", "cf-ef2"))

    work_dir_raw = manifest.get("work_dir")
    if work_dir_raw:
        work_root = Path(work_dir_raw).expanduser().resolve()
        work_root.mkdir(parents=True, exist_ok=True)
        temp_ctx = None
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix="cf-serve-ef2-")
        work_root = Path(temp_ctx.name).resolve()

    explicit_no_fp8 = bool(manifest.get("no_fp8", False))
    gpu_profile = ef2.query_ef2_gpu_profile()

    def _estimate_ef2_item_tokens(item_args: argparse.Namespace, expected_hashes: dict[str, str] | None) -> int:
        try:
            _job, components, _a3ms = ef2.build_ef2_job_and_msas(item_args, expected_hashes=expected_hashes)
            return sum(
                int(c.get("sequence_length") or 0) * len(list(ef2.iter_chain_ids(c["id"])))
                for c in components
                if c.get("type") in {"protein", "dna", "rna"}
            )
        except Exception:
            return len(str(getattr(item_args, "sequence", "") or "").replace(":", "").strip())

    indexed_items = [(i, req, item_args, hashes) for i, (req, item_args, hashes) in enumerate(parsed_items)]
    fp8_items: list[tuple[int, dict[str, Any], argparse.Namespace, dict[str, str] | None]] = []
    no_fp8_items: list[tuple[int, dict[str, Any], argparse.Namespace, dict[str, str] | None]] = []
    for entry in indexed_items:
        _idx, _req, item_args, expected_hashes = entry
        tok_est = _estimate_ef2_item_tokens(item_args, expected_hashes)
        use_no_fp8, _reason = ef2.should_use_ef2_no_fp8(
            gpu_count=1,
            total_tokens=tok_est,
            model_id_or_path=resolved_model_id,
            explicit_no_fp8=explicit_no_fp8,
            gpu_profile=gpu_profile,
        )
        if use_no_fp8:
            no_fp8_items.append(entry)
        else:
            fp8_items.append(entry)

    groups: list[tuple[bool, list[tuple[int, dict[str, Any], argparse.Namespace, dict[str, str] | None]]]] = []
    if fp8_items:
        groups.append((False, fp8_items))
    if no_fp8_items:
        groups.append((True, no_fp8_items))

    started_at = datetime.now(timezone.utc).isoformat()
    server_cmd: list[str] = []

    def _featurise(entry: tuple[int, dict[str, Any], argparse.Namespace, dict[str, str] | None]) -> PreparedServeJob:
        idx, _req, item_args, expected_hashes = entry
        item_tmp = work_root / "tasks" / f"{idx:06d}_{item_args.sequence_name}"
        item_tmp.mkdir(parents=True, exist_ok=True)
        prep = ef2.prepare_ef2_item_work(
            item_args,
            expected_hashes=expected_hashes,
            fold_bundle=fold_bundle,
            model_id_or_path=resolved_model_id,
            ccd=ccd,
            ef2_featurise_bin=ef2_featurise_bin,
            tmp_dir=item_tmp,
            output_format=output_format,
        )
        print(f"[cf-ef2-serve] Stage 1 ({item_args.sequence_name}): {' '.join(prep['feat_cmd'])}", flush=True)
        subprocess.run(prep["feat_cmd"], check=True, timeout=job_timeout)
        subjobs = [ServeSubJob(flags=spec["serve_flags"], meta=spec) for spec in prep["sample_specs"]]
        return PreparedServeJob(
            featurised_dir=prep["feat_dir"],
            subjobs=subjobs,
            cleanup_dirs=[item_tmp],
            context=(idx, prep),
        )

    def _finalize(
        entry: tuple[int, dict[str, Any], argparse.Namespace, dict[str, str] | None],
        prepared: PreparedServeJob,
        exit_code: int,
        log_text: str,
    ) -> dict[str, Any]:
        idx, prep = prepared.context
        item_args = prep["args"]
        if exit_code != 0:
            return {
                "index": idx,
                "status": "error",
                "sequence_name": item_args.sequence_name,
                "exit_code": exit_code,
                "log_tail": log_text[-2000:],
            }
        item_manifest = ef2.finalize_ef2_item_outputs(prep, output_dir=Path(item_args.output_dir))
        return {
            "index": idx,
            "status": "ok",
            "sequence_name": item_args.sequence_name,
            "sample_count": item_manifest["sample_count"],
            "output_dir": str(Path(item_args.output_dir).resolve()),
        }

    item_results: list[dict[str, Any]] = []
    ef2_bundle_id = f"{fold_bundle.name}+{esmc_bundle.name}"
    ef2_resident_used = False
    ef2_resident_key: str | None = None
    ef2_exec_modes: list[str] = []
    ef2_reuse_scopes: list[str] = []
    ef2_procs: list[dict[str, Any]] = []
    ef2_stale: list[dict[str, Any]] = []
    ef2_timing_totals: dict[str, float] = {
        "startup_ms": 0.0, "load_ms": 0.0, "queue_ms": 0.0,
        "transfer_ms": 0.0, "compute_ms": 0.0, "ingestion_ms": 0.0, "featurise_ms": 0.0,
    }
    fallback_local = bool(manifest.get("fallback_to_local_server", True))
    try:
        for grp_idx, (grp_no_fp8, grp_entries) in enumerate(groups):
            serve_dir = work_root / ("serve" if len(groups) == 1 else f"serve_{'nofp8' if grp_no_fp8 else 'fp8'}_{grp_idx}")
            serve_dir.mkdir(parents=True, exist_ok=True)
            grp_server_cmd = ef2.build_cf_ef2_serve_server_cmd(
                cf_ef2_bin=cf_ef2_bin,
                fold_bundle=fold_bundle,
                esmc_bundle=esmc_bundle,
                serve_dir=serve_dir,
                no_fp8=grp_no_fp8,
            )
            server_cmd = grp_server_cmd
            grp_res_info: dict[str, Any] = {}
            grp_results = run_pipelined_batch(
                grp_server_cmd,
                grp_entries,
                _featurise,
                _finalize,
                serve_dir=serve_dir,
                startup_timeout=startup_timeout,
                job_timeout=job_timeout,
                prefetch=prefetch,
                fail_fast=fail_fast,
                gpus=1,
                resident_family="ef2",
                resident_bundle_id=ef2_bundle_id,
                resident_no_fp8=grp_no_fp8,
                fallback_to_local_server=fallback_local,
                resident_used_out=grp_res_info,
                request_id=(f"{manifest['request_id']}:grp{grp_idx}" if manifest.get("request_id") else None),
                attempt_id=manifest.get("attempt_id"),
            )
            if grp_res_info.get("used"):
                ef2_resident_used = True
                ef2_resident_key = grp_res_info.get("pool_key")
            if grp_res_info.get("execution_mode"):
                ef2_exec_modes.append(str(grp_res_info["execution_mode"]))
            if grp_res_info.get("reuse_scope"):
                ef2_reuse_scopes.append(str(grp_res_info["reuse_scope"]))
            ef2_procs.extend(grp_res_info.get("process_identities", ()))
            ef2_stale.extend(grp_res_info.get("dropped_stale_replies", ()))
            grp_timings = grp_res_info.get("stage_timings") or {}
            for k in ef2_timing_totals:
                ef2_timing_totals[k] += float(grp_timings.get(k) or 0.0)
            item_results.extend(grp_results)
        item_results.sort(key=lambda r: int(r.get("index", 0)))
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    if manifest.get("normalize_design_dir") and manifest.get("normalize_output_dir"):
        ef2.normalize_cf_ef2_validation_outputs(
            design_dir=Path(manifest["normalize_design_dir"]).expanduser().resolve(),
            raw_root=Path(manifest.get("raw_root") or "raw_predictions").expanduser().resolve(),
            output_dir=Path(manifest["normalize_output_dir"]).expanduser().resolve(),
        )

    completed_at = datetime.now(timezone.utc).isoformat()
    succeeded = [r for r in item_results if r.get("status") == "ok"]
    failed = [r for r in item_results if r.get("status") != "ok"]
    pool_mod = _import_resident_pool()
    ef2_mode = (
        ef2_exec_modes[0] if len(set(ef2_exec_modes)) == 1 else ("mixed" if ef2_exec_modes else "batch_local_serve")
    )
    ef2_scope = (
        ef2_reuse_scopes[0] if len(set(ef2_reuse_scopes)) == 1 else ("mixed" if ef2_reuse_scopes else "batch_local")
    )
    return {
        "family": "ef2",
        "server_cmd": server_cmd,
        "resident_serve_used": ef2_resident_used,
        "resident_pool_key": ef2_resident_key,
        "execution_mode": ef2_mode,
        "reuse_scope": ef2_scope,
        "process_identities": ef2_procs,
        "dropped_stale_replies": ef2_stale,
        "stage_timings": (pool_mod.build_stage_timings(**ef2_timing_totals) if pool_mod is not None else ef2_timing_totals),
        "item_count": len(indexed_items),
        "succeeded_count": len(succeeded),
        "failed_count": len(failed),
        "started_at": started_at,
        "completed_at": completed_at,
        "items": item_results,
    }


def _run_bioemu2_manifest(
    manifest: Mapping[str, Any],
    *,
    startup_timeout: float,
    job_timeout: float,
    prefetch: int,
    fail_fast: bool,
) -> dict[str, Any]:
    _ensure_scripts_on_path()
    import run_cf_bioemu2_adapter as bio

    gpus = int(manifest.get("gpus", 1))
    validate_single_gpu_serve_args([], gpus=gpus)
    started_at = datetime.now(timezone.utc).isoformat()
    featurise_bin = str(manifest.get("bioemu2_featurise_bin") or "bioemu2-featurise")
    cf_bioemu2_bin = str(manifest.get("cf_bioemu2_bin") or "cf-bioemu2")

    # Mode A: Conformational Mapping preflight directory (exact custody/ledger/attestation parity).
    if manifest.get("preflight_dir"):
        attestation = bio.run_cf_bioemu2_conformational_mapping(
            preflight_dir=Path(manifest["preflight_dir"]).expanduser().resolve(),
            cf_weights_root=Path(manifest.get("cf_weights_root") or "/cf_weights").expanduser().resolve(),
            out_dir=Path(manifest["out_dir"]).expanduser().resolve(),
            ccd_path=Path(manifest["ccd"]).expanduser().resolve() if manifest.get("ccd") else None,
            image_receipt_path=Path(manifest["image_receipt"]).expanduser().resolve() if manifest.get("image_receipt") else None,
            runtime_image_path=Path(manifest["runtime_image"]).expanduser().resolve() if manifest.get("runtime_image") else None,
            provenance_path=Path(manifest["provenance"]).expanduser().resolve() if manifest.get("provenance") else bio.DEFAULT_PROVENANCE_PATH,
            featurise_bin=featurise_bin,
            cf_bioemu2_bin=cf_bioemu2_bin,
            use_serve=True,
            serve_startup_timeout=startup_timeout,
            serve_job_timeout=job_timeout,
            serve_prefetch=prefetch,
        )
        completed_at = datetime.now(timezone.utc).isoformat()
        return {
            "family": "bioemu2",
            "mode": "conformational_mapping",
            "server_cmd": [cf_bioemu2_bin, "-", f"--weights={manifest.get('cf_weights_root') or '/cf_weights'}"],
            "item_count": 1,
            "succeeded_count": 1,
            "failed_count": 0,
            "started_at": started_at,
            "completed_at": completed_at,
            "attestation_sha256": attestation.get("attestation_sha256"),
            "items": [{"status": "ok", "out_dir": str(Path(manifest["out_dir"]).expanduser().resolve())}],
        }

    # Mode B: Direct standalone multi-target BioEmu2 batch items.
    raw_items = manifest.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("bioemu2 serve manifest requires 'preflight_dir' or non-empty 'items'")
    weights_dir = Path(manifest["weights_dir"]).expanduser().resolve()
    ccd_path = Path(manifest["ccd"]).expanduser().resolve() if manifest.get("ccd") else None

    work_dir_raw = manifest.get("work_dir")
    if work_dir_raw:
        work_root = Path(work_dir_raw).expanduser().resolve()
        work_root.mkdir(parents=True, exist_ok=True)
        temp_ctx = None
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix="cf-serve-bioemu2-")
        work_root = Path(temp_ctx.name).resolve()

    serve_dir = work_root / "serve"
    serve_dir.mkdir(parents=True, exist_ok=True)
    ccd_cache = work_root / "ccd_cache"
    ccd_cache.mkdir(parents=True, exist_ok=True)
    server_cmd = bio.build_cf_bioemu2_serve_server_cmd(
        cf_bioemu2_bin=cf_bioemu2_bin,
        weights_model_dir=weights_dir,
        serve_dir=serve_dir,
    )

    def _featurise(entry: tuple[int, dict[str, Any]]) -> PreparedServeJob:
        idx, item = entry
        target_id = str(item.get("target_id") or f"target_{idx:04d}")
        feat_dir = work_root / "tasks" / f"{idx:06d}_{target_id}"
        feat_dir.mkdir(parents=True, exist_ok=True)
        job_json = Path(item["job_json"]).expanduser().resolve()
        feat_cmd = [
            featurise_bin,
            str(feat_dir),
            "--no-weights",
            f"--job={job_json}",
            f"--ccd-dir={ccd_cache}",
        ]
        if item.get("propagate_from"):
            feat_cmd.extend([
                f"--propagate-from={Path(item['propagate_from']).expanduser().resolve()}",
                f"--lag-ns={item.get('lag_ns', 100.0)}",
                f"--propagation-steps={int(item.get('propagation_steps', 1))}",
            ])
        else:
            feat_cmd.append(f"--mode={item.get('mode', 'equilibrium')}")
        if item.get("contacts_json"):
            feat_cmd.append(f"--contacts={Path(item['contacts_json']).expanduser().resolve()}")
        if ccd_path is not None:
            feat_cmd.append(f"--ccd={ccd_path}")
        subprocess.run(feat_cmd, check=True, timeout=job_timeout)

        seeds = item.get("seeds")
        if seeds is None:
            seeds = [int(item.get("seed", 42))]
        seed_list = [int(s) for s in seeds]
        samples = int(item.get("samples", 1))
        steps = int(item.get("steps", 200))
        passes = int(item.get("passes", 4))
        sampler = str(item.get("sampler") or "edm")
        out_root_item = Path(item["out_dir"]).expanduser().resolve()
        out_root_item.mkdir(parents=True, exist_ok=True)

        subjobs: list[ServeSubJob] = []
        for seed in seed_list:
            seed_dir = out_root_item / f"seed_{seed}"
            seed_dir.mkdir(parents=True, exist_ok=True)
            out_pdb = seed_dir / "cf_bioemu2.pdb"
            subjobs.append(
                ServeSubJob(
                    flags=[
                        f"--samples={samples}",
                        f"--steps={steps}",
                        f"--seed={seed}",
                        f"--passes={passes}",
                        f"--sampler={sampler}",
                        f"--out={out_pdb}",
                    ],
                    meta={"seed": seed, "out_pdb": out_pdb, "samples": samples},
                )
            )
        return PreparedServeJob(
            featurised_dir=feat_dir,
            subjobs=subjobs,
            cleanup_dirs=[feat_dir],
            context={"target_id": target_id, "out_dir": out_root_item},
        )

    def _finalize(
        entry: tuple[int, dict[str, Any]],
        prepared: PreparedServeJob,
        exit_code: int,
        log_text: str,
    ) -> dict[str, Any]:
        ctx = prepared.context
        if exit_code != 0:
            return {
                "status": "error",
                "target_id": ctx["target_id"],
                "exit_code": exit_code,
                "log_tail": log_text[-2000:],
            }
        written: list[str] = []
        for subjob, _rc, _log in prepared.subjob_results:
            out_pdb = subjob.meta["out_pdb"]
            for s_idx in range(int(subjob.meta["samples"])):
                p = bio._sample_pdb_path(out_pdb, s_idx)
                if not p.is_file():
                    raise RuntimeError(f"cf-bioemu2 missing expected output {p}")
                written.append(str(p))
        return {
            "status": "ok",
            "target_id": ctx["target_id"],
            "outputs": written,
        }

    indexed_items = list(enumerate(raw_items))
    resident_info: dict[str, Any] = {}
    fallback_local = bool(manifest.get("fallback_to_local_server", True))
    try:
        item_results = run_pipelined_batch(
            server_cmd,
            indexed_items,
            _featurise,
            _finalize,
            serve_dir=serve_dir,
            startup_timeout=startup_timeout,
            job_timeout=job_timeout,
            prefetch=prefetch,
            fail_fast=fail_fast,
            gpus=1,
            resident_family="bioemu2",
            resident_bundle_id=weights_dir.name,
            resident_no_fp8=False,
            fallback_to_local_server=fallback_local,
            resident_used_out=resident_info,
            request_id=manifest.get("request_id"),
            attempt_id=manifest.get("attempt_id"),
        )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    completed_at = datetime.now(timezone.utc).isoformat()
    succeeded = [r for r in item_results if r.get("status") == "ok"]
    failed = [r for r in item_results if r.get("status") != "ok"]
    return {
        "family": "bioemu2",
        "mode": "direct",
        "server_cmd": server_cmd,
        "resident_serve_used": bool(resident_info.get("used", False)),
        "resident_pool_key": resident_info.get("pool_key"),
        "execution_mode": resident_info.get("execution_mode", "batch_local_serve"),
        "reuse_scope": resident_info.get("reuse_scope", "batch_local"),
        "process_identities": resident_info.get("process_identities", []),
        "dropped_stale_replies": resident_info.get("dropped_stale_replies", []),
        "stage_timings": resident_info.get("stage_timings"),
        "item_count": len(indexed_items),
        "succeeded_count": len(succeeded),
        "failed_count": len(failed),
        "started_at": started_at,
        "completed_at": completed_at,
        "items": item_results,
    }


def run_batch_manifest(
    manifest: Mapping[str, Any],
    *,
    manifest_path: Path | None = None,
    receipt_out: Path | None = None,
    startup_timeout: float | None = None,
    job_timeout: float | None = None,
    prefetch: int | None = None,
    fail_fast: bool | None = None,
) -> dict[str, Any]:
    """Execute a colabfold-cuda `--serve` batch manifest and emit `batch_receipt.json`."""
    family = str(manifest.get("family") or "").strip().lower()
    if family == "esmfold2":
        family = "ef2"
    if family not in SUPPORTED_FAMILIES:
        raise ValueError(f"Unsupported cf_serve_batch family {family!r}; expected one of {SUPPORTED_FAMILIES}")

    eff_startup = float(startup_timeout if startup_timeout is not None else manifest.get("startup_timeout", 120.0))
    eff_job = float(job_timeout if job_timeout is not None else manifest.get("job_timeout", 3600.0))
    eff_prefetch = int(prefetch if prefetch is not None else manifest.get("prefetch", 1))
    eff_fail_fast = bool(fail_fast if fail_fast is not None else manifest.get("fail_fast", True))

    if family in {"protenix2", "opendde_v2"}:
        body = _run_af3_family_manifest(
            manifest,
            family=family,
            startup_timeout=eff_startup,
            job_timeout=eff_job,
            prefetch=eff_prefetch,
            fail_fast=eff_fail_fast,
        )
    elif family == "boltz2":
        body = _run_boltz2_manifest(
            manifest,
            startup_timeout=eff_startup,
            job_timeout=eff_job,
            prefetch=eff_prefetch,
            fail_fast=eff_fail_fast,
        )
    elif family == "ef2":
        body = _run_ef2_manifest(
            manifest,
            startup_timeout=eff_startup,
            job_timeout=eff_job,
            prefetch=eff_prefetch,
            fail_fast=eff_fail_fast,
        )
    else:
        body = _run_bioemu2_manifest(
            manifest,
            startup_timeout=eff_startup,
            job_timeout=eff_job,
            prefetch=eff_prefetch,
            fail_fast=eff_fail_fast,
        )

    receipt: dict[str, Any] = {
        "schema_name": SCHEMA_RECEIPT,
        "schema_version": 1,
        "runtime_backend": "colabfold_cuda",
        "serve_mode": True,
        "gpus": 1,
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "manifest_path": str(manifest_path.resolve()) if manifest_path is not None else None,
        **body,
    }
    if receipt_out is not None:
        _atomic_write_json(receipt_out.expanduser().resolve(), receipt)
    timings_out_raw = manifest.get("timings_out")
    if timings_out_raw and isinstance(receipt.get("stage_timings"), Mapping):
        _atomic_write_json(
            Path(str(timings_out_raw)).expanduser().resolve(),
            {
                **dict(receipt["stage_timings"]),
                "family": receipt.get("family"),
                "runtime_backend": "colabfold_cuda",
                "execution_mode": receipt.get("execution_mode"),
                "reuse_scope": receipt.get("reuse_scope"),
                "process_identities": receipt.get("process_identities", []),
                "cuda_visible_devices": receipt.get("cuda_visible_devices"),
            },
        )
    return receipt


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a single-container pipelined colabfold-cuda --serve batch manifest."
    )
    parser.add_argument("--manifest", required=True, type=Path, help="Path to batch_manifest.json")
    parser.add_argument("--receipt-out", required=True, type=Path, help="Output path for batch_receipt.json")
    parser.add_argument("--startup-timeout", type=float, default=None)
    parser.add_argument("--job-timeout", type=float, default=None)
    parser.add_argument("--prefetch", type=int, default=None)
    parser.add_argument("--no-fail-fast", action="store_true", default=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    manifest_path = args.manifest.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    receipt = run_batch_manifest(
        manifest,
        manifest_path=manifest_path,
        receipt_out=args.receipt_out,
        startup_timeout=args.startup_timeout,
        job_timeout=args.job_timeout,
        prefetch=args.prefetch,
        fail_fast=(False if args.no_fail_fast else None),
    )
    print(
        json.dumps(
            {
                "schema_name": receipt["schema_name"],
                "family": receipt["family"],
                "item_count": receipt["item_count"],
                "succeeded_count": receipt["succeeded_count"],
                "failed_count": receipt["failed_count"],
                "receipt_out": str(args.receipt_out.expanduser().resolve()),
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return 0 if receipt["failed_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
