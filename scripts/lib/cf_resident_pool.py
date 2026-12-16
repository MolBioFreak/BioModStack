#!/usr/bin/env python3
"""Target-level queue-aware resident `cf-* --serve` weight residency pool.

Stdlib-only module designed to run identically on the local workstation (BigBoy),
inside remote workers (`bms_remote_worker.py`), and inside `colabfold_cuda.sif`
containers (`cf_serve_batch.py` and `run_cf_*_adapter.py`).

Design invariants:
- Keyed by `(family, weights_bundle_id, container_digest, gpu_id, slot_index, no_fp8)`.
- Strictly single-GPU (`gpus == 1`); multi-GPU jobs never attach to `--serve`.
- Atomic JSON state + `flock` locking + `/proc/<pid>/stat` start-ticks identity
  so PID reuse never confuses liveness or kills unrelated processes.
- Shared spool root (`<pool_root>/<pool_key>/spool/`) with per-job isolated
  staging (`spool/jobs/<job_token>/{feat,out}`) so a long-lived resident server
  container can serve any BMS job attempt without restarting or remounting,
  identically under both Apptainer and udocker (`bms-container`).
- Strict R16 teardown: eviction marks `.evicting`, sends atomic `quit.job`,
  waits briefly, and escalates to process-group `SIGTERM`/`SIGKILL` so zero
  stray GPU processes or VRAM leaks survive eviction, idle expiry, model
  switching, target deactivation, or controller/worker shutdown.
- Built-in detached idle watchdog subprocess ensures automatic eviction after
  `idle_ttl_seconds` even if the controller crashes or disconnects.
- Never acts as an admission/refusal gate: any unavailability or mismatch
  returns cleanly so callers fall back to per-job `ServeBatchServer` / direct
  execution without failing jobs.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import uuid

SCHEMA_STATE = "bms.cf_resident_serve.state.v1"
SCHEMA_ATTEMPT = "bms.cf_serve_attempt.v1"
STAGE_TIMINGS_SCHEMA = "bms.cf_stage_timings.v1"

ENV_RESIDENT_ENABLED = "BMS_RESIDENT_SERVE_ENABLED"
ENV_RESIDENT_DIR = "BMS_RESIDENT_SERVE_DIR"
ENV_RESIDENT_CONTAINER_DIR = "BMS_RESIDENT_SERVE_CONTAINER_DIR"
ENV_RESIDENT_POOL_ROOT = "BMS_RESIDENT_SERVE_POOL_ROOT"
ENV_RESIDENT_FAMILY = "BMS_RESIDENT_SERVE_FAMILY"
ENV_RESIDENT_BUNDLE = "BMS_RESIDENT_SERVE_BUNDLE"
ENV_RESIDENT_NO_FP8 = "BMS_RESIDENT_SERVE_NO_FP8"
ENV_RESIDENT_POOL_KEY = "BMS_RESIDENT_SERVE_POOL_KEY"
ENV_RESIDENT_IDLE_TTL = "BMS_RESIDENT_SERVE_IDLE_TTL_SECONDS"

RESIDENT_ENV_KEYS: tuple[str, ...] = (
    ENV_RESIDENT_ENABLED,
    ENV_RESIDENT_DIR,
    ENV_RESIDENT_CONTAINER_DIR,
    ENV_RESIDENT_POOL_ROOT,
    ENV_RESIDENT_FAMILY,
    ENV_RESIDENT_BUNDLE,
    ENV_RESIDENT_NO_FP8,
    ENV_RESIDENT_POOL_KEY,
    ENV_RESIDENT_IDLE_TTL,
)

DEFAULT_IDLE_TTL_SECONDS = 45.0
DEFAULT_STARTUP_TIMEOUT_SECONDS = 180.0
DEFAULT_EVICT_TIMEOUT_SECONDS = 10.0
_SERVING_MARKER = ": serving "
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")

SUPPORTED_FAMILIES: tuple[str, ...] = (
    "protenix2",
    "boltz2",
    "opendde_v2",
    "ef2",
    "bioemu2",
)

DEFAULT_BUNDLE_BY_FAMILY: dict[str, str] = {
    "protenix2": "af3am-protenix2",
    "boltz2": "af3am-boltz2",
    "opendde_v2": "af3am-opendde_v2",
    "ef2": "af3am-esmfold2_1_fast+af3am-esmc",
    "bioemu2": "af3am-bioemu2",
}


class ResidentPoolError(RuntimeError):
    """Base error for resident `cf-* --serve` pool management."""


class ResidentServerStartupError(ResidentPoolError):
    """Raised when launching a resident `cf-* --serve` daemon fails."""


class ResidentServerUnavailableError(ResidentPoolError):
    """Raised when a resident server is dead, evicted, or unreachable."""


class ResidentAckLostError(ResidentPoolError, TimeoutError):
    """Raised when waiting for an ack from a live resident server times out.

    A lost acknowledgment is not permission to blindly rerun; callers must
    reconcile through the present execution owner.
    """

    def __init__(
        self,
        message: str,
        *,
        request_id: str | None = None,
        attempt_id: str | None = None,
        job_token: str | None = None,
        pool_key: str | None = None,
        reconcilable: bool = True,
    ) -> None:
        super().__init__(message)
        self.request_id = request_id
        self.attempt_id = attempt_id
        self.job_token = job_token
        self.pool_key = pool_key
        self.reconcilable = bool(reconcilable)


def build_stage_timings(
    *,
    startup_ms: float = 0.0,
    load_ms: float = 0.0,
    queue_ms: float = 0.0,
    transfer_ms: float = 0.0,
    compute_ms: float = 0.0,
    ingestion_ms: float = 0.0,
    featurise_ms: float = 0.0,
    total_ms: float | None = None,
) -> dict[str, Any]:
    """Build a file-only (non-SQL) stage timing breakdown record (R1.06/C1.06)."""
    vals = {
        "startup_ms": round(max(0.0, float(startup_ms)), 3),
        "load_ms": round(max(0.0, float(load_ms)), 3),
        "queue_ms": round(max(0.0, float(queue_ms)), 3),
        "transfer_ms": round(max(0.0, float(transfer_ms)), 3),
        "compute_ms": round(max(0.0, float(compute_ms)), 3),
        "ingestion_ms": round(max(0.0, float(ingestion_ms)), 3),
        "featurise_ms": round(max(0.0, float(featurise_ms)), 3),
    }
    eff_total = (
        round(max(0.0, float(total_ms)), 3)
        if total_ms is not None
        else round(sum(vals.values()), 3)
    )
    return {
        "schema_name": STAGE_TIMINGS_SCHEMA,
        "schema_version": 1,
        "storage": "file_receipt_only",
        **vals,
        "total_ms": eff_total,
    }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_bool_env(raw: Any, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    text = str(raw).strip().lower()
    if not text:
        return default
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def is_resident_serve_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True iff target-level resident `--serve` pooling is enabled (default: True)."""
    source = os.environ if env is None else env
    return _parse_bool_env(source.get(ENV_RESIDENT_ENABLED), default=True)


def default_idle_ttl_seconds(env: Mapping[str, str] | None = None) -> float:
    source = os.environ if env is None else env
    raw = source.get(ENV_RESIDENT_IDLE_TTL)
    if raw is None or not str(raw).strip():
        return DEFAULT_IDLE_TTL_SECONDS
    try:
        return max(1.0, float(raw))
    except ValueError:
        return DEFAULT_IDLE_TTL_SECONDS


def normalize_cf_family(family: str | None) -> str:
    """Normalize colabfold-cuda family aliases to canonical pool family names."""
    raw = str(family or "").strip().lower()
    if raw in {"protenix", "protenix2", "protenix-v2", "protenix_v2"}:
        return "protenix2"
    if raw in {"boltz", "boltz2", "boltz-2", "boltz_2"}:
        return "boltz2"
    if raw in {"opendde", "opendde_v2", "opendde-v2", "opendde_v2_co"}:
        return "opendde_v2"
    if raw in {"ef2", "esmfold2", "esmfold2_1", "esmfold2_1_fast", "esmfold"}:
        return "ef2"
    if raw in {"bioemu2", "bioemu-2", "bioemu_2"}:
        return "bioemu2"
    raise ValueError(
        f"Unsupported colabfold-cuda resident family {family!r}; expected one of {SUPPORTED_FAMILIES}"
    )


def normalize_weights_bundle_id(bundle: str | Path | None, *, family: str | None = None) -> str:
    """Normalize a bundle path or logical bundle ID to a canonical identifier."""
    if bundle is None or not str(bundle).strip():
        if family:
            norm_fam = normalize_cf_family(family)
            return DEFAULT_BUNDLE_BY_FAMILY[norm_fam]
        raise ValueError("weights_bundle_id must not be empty")
    raw = str(bundle).strip()
    if "+" in raw:
        parts = [normalize_weights_bundle_id(p) for p in raw.split("+") if p.strip()]
        if not parts:
            raise ValueError(f"Invalid composite weights_bundle_id: {raw!r}")
        return "+".join(parts)
    if "/" in raw or "\\" in raw:
        name = Path(raw).name.strip()
        if name:
            return name
    return raw


def normalize_single_gpu_id(gpu_id: str | int | None) -> str:
    """Validate and normalize a single GPU identifier (rejects multi-GPU lists)."""
    if gpu_id is None or isinstance(gpu_id, bool):
        raise ValueError(f"Resident --serve requires a single GPU id; got {gpu_id!r}")
    text = str(gpu_id).strip()
    if not text or "," in text or " " in text:
        raise ValueError(
            f"Resident --serve supports single-GPU execution only (no multi-GPU lists); got {gpu_id!r}"
        )
    return text


def _safe_slug(value: str, *, max_len: int = 24) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")
    if not cleaned:
        cleaned = "x"
    return cleaned[:max_len]


@dataclass(frozen=True)
class ResidentServerSpec:
    """Canonical identity key for one resident `cf-* --serve` GPU daemon."""

    family: str
    weights_bundle_id: str
    container_digest: str
    gpu_id: str
    slot_index: int = 0
    no_fp8: bool = False

    def __post_init__(self) -> None:
        norm_family = normalize_cf_family(self.family)
        norm_bundle = normalize_weights_bundle_id(self.weights_bundle_id, family=norm_family)
        norm_digest = str(self.container_digest or "").strip()
        if not norm_digest:
            raise ValueError("container_digest must not be empty")
        norm_gpu = normalize_single_gpu_id(self.gpu_id)
        if isinstance(self.slot_index, bool) or int(self.slot_index) < 0:
            raise ValueError(f"slot_index must be a non-negative integer; got {self.slot_index!r}")
        object.__setattr__(self, "family", norm_family)
        object.__setattr__(self, "weights_bundle_id", norm_bundle)
        object.__setattr__(self, "container_digest", norm_digest)
        object.__setattr__(self, "gpu_id", norm_gpu)
        object.__setattr__(self, "slot_index", int(self.slot_index))
        object.__setattr__(self, "no_fp8", bool(self.no_fp8))

    def identity_tuple(self) -> tuple[str, str, str, str, int, bool]:
        return (
            self.family,
            self.weights_bundle_id,
            self.container_digest,
            self.gpu_id,
            self.slot_index,
            self.no_fp8,
        )

    def pool_key(self) -> str:
        canonical = json.dumps(
            {
                "family": self.family,
                "weights_bundle_id": self.weights_bundle_id,
                "container_digest": self.container_digest,
                "gpu_id": self.gpu_id,
                "slot_index": self.slot_index,
                "no_fp8": self.no_fp8,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()[:16]
        gpu_slug = _safe_slug(self.gpu_id, max_len=16)
        return f"{self.family}__gpu{gpu_slug}__s{self.slot_index}__{digest}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "family": self.family,
            "weights_bundle_id": self.weights_bundle_id,
            "container_digest": self.container_digest,
            "gpu_id": self.gpu_id,
            "slot_index": self.slot_index,
            "no_fp8": self.no_fp8,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ResidentServerSpec:
        return cls(
            family=str(data["family"]),
            weights_bundle_id=str(data["weights_bundle_id"]),
            container_digest=str(data["container_digest"]),
            gpu_id=str(data["gpu_id"]),
            slot_index=int(data.get("slot_index", 0)),
            no_fp8=bool(data.get("no_fp8", False)),
        )

    def matches_client(
        self,
        *,
        family: str | None = None,
        weights_bundle_id: str | Path | None = None,
        no_fp8: bool | None = None,
        container_digest: str | None = None,
        gpu_id: str | int | None = None,
    ) -> bool:
        if family is not None:
            try:
                if normalize_cf_family(family) != self.family:
                    return False
            except ValueError:
                return False
        if weights_bundle_id is not None and str(weights_bundle_id).strip():
            try:
                if normalize_weights_bundle_id(weights_bundle_id, family=self.family) != self.weights_bundle_id:
                    return False
            except ValueError:
                return False
        if no_fp8 is not None and bool(no_fp8) != self.no_fp8:
            return False
        if container_digest is not None and str(container_digest).strip():
            if str(container_digest).strip() != self.container_digest:
                return False
        if gpu_id is not None and str(gpu_id).strip():
            try:
                if normalize_single_gpu_id(gpu_id) != self.gpu_id:
                    return False
            except ValueError:
                return False
        return True


# ---------------------------------------------------------------------------
# Process identity, liveness, locking, and atomic JSON helpers
# ---------------------------------------------------------------------------

def current_pid_namespace() -> str | None:
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return None


def process_start_ticks(pid: int) -> int | None:
    """Read Linux `/proc/<pid>/stat` starttime (field 22) for PID-reuse safety."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        after_comm = raw.rsplit(")", 1)[1].split()
        state = after_comm[0]
        if state in {"Z", "X"}:
            return None
        return int(after_comm[19])
    except (FileNotFoundError, ProcessLookupError, IndexError, OSError, ValueError):
        return None


def is_process_alive(pid: Any, expected_start_ticks: Any = None) -> bool:
    """Return True iff `pid` is live (non-zombie) and matches `expected_start_ticks`."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    ticks = process_start_ticks(pid)
    if ticks is not None:
        if expected_start_ticks is not None:
            try:
                return ticks == int(expected_start_ticks)
            except (TypeError, ValueError):
                return False
        return True
    # Fallback when /proc is absent (non-Linux): check kill(pid, 0) only if no ticks expected.
    if expected_start_ticks is not None:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _reap_process_group(pgid: int) -> None:
    while True:
        try:
            reaped, _ = os.waitpid(-pgid, os.WNOHANG)
            if reaped <= 0:
                break
        except ChildProcessError:
            break
        except OSError:
            break


def process_group_alive(pgid: int) -> bool:
    if not isinstance(pgid, int) or isinstance(pgid, bool) or pgid <= 0:
        return False
    _reap_process_group(pgid)
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate_process_group(
    pgid: int,
    *,
    pid: int | None = None,
    expected_start_ticks: int | None = None,
    grace_seconds: float = 3.0,
) -> bool:
    """R16 clean process-group SIGTERM -> SIGKILL termination with PID-reuse guard."""
    if not isinstance(pgid, int) or isinstance(pgid, bool) or pgid <= 0:
        return True
    if pid is not None and expected_start_ticks is not None:
        if not is_process_alive(pid, expected_start_ticks):
            # Leader already exited; reap/check if any group members remain only if pgid == pid
            # and we can safely verify we are not signalling a reused pgid.
            if pgid == pid:
                _reap_process_group(pgid)
                return True
    if not process_group_alive(pgid):
        return True
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        if pid is not None and is_process_alive(pid, expected_start_ticks):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    deadline = time.monotonic() + max(0.2, float(grace_seconds))
    while time.monotonic() < deadline:
        leader_gone = pid is None or not is_process_alive(pid, expected_start_ticks)
        if leader_gone and not process_group_alive(pgid):
            return True
        time.sleep(0.02)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except PermissionError:
        if pid is not None and is_process_alive(pid, expected_start_ticks):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    kill_deadline = time.monotonic() + 2.0
    while time.monotonic() < kill_deadline:
        leader_gone = pid is None or not is_process_alive(pid, expected_start_ticks)
        if leader_gone and not process_group_alive(pgid):
            return True
        time.sleep(0.02)
    return not process_group_alive(pgid)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".job":
        tmp_path = path.with_suffix(".tmp")
    else:
        tmp_path = path.parent / f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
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


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError):
        return None


@contextmanager
def _flock_file(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _pool_lock(pool_root: Path):
    return _flock_file(pool_root / "pool.lock")


def _server_lock(server_dir: Path):
    return _flock_file(server_dir / "server.lock")


def _validate_no_multigpu_cmd(cmd: Sequence[str]) -> None:
    cmd_list = [str(tok) for tok in cmd]
    for idx, tok in enumerate(cmd_list):
        if tok.startswith("--gpus="):
            raw = tok.split("=", 1)[1].strip()
            try:
                val = int(raw)
            except ValueError as exc:
                raise ValueError(f"Invalid --gpus value in resident server command: {tok!r}") from exc
            if val != 1:
                raise ValueError(f"Resident --serve requires single GPU (--gpus=1); got {tok!r}")
        elif tok == "--gpus" and idx + 1 < len(cmd_list):
            raw = cmd_list[idx + 1].strip()
            try:
                val = int(raw)
            except ValueError as exc:
                raise ValueError(f"Invalid --gpus value in resident server command: {raw!r}") from exc
            if val != 1:
                raise ValueError(f"Resident --serve requires single GPU (--gpus 1); got {raw!r}")


def _state_path(server_dir: Path) -> Path:
    return server_dir / "state.json"


def _evicting_marker(spool_dir: Path) -> Path:
    return spool_dir / ".evicting"


def _activity_marker(spool_dir: Path) -> Path:
    return spool_dir / ".last_activity"


def _read_last_activity_epoch(state: Mapping[str, Any], spool_dir: Path) -> float:
    base = float(state.get("last_activity_epoch") or 0.0)
    marker = _activity_marker(spool_dir)
    try:
        raw = marker.read_text(encoding="utf-8").strip()
        if raw:
            base = max(base, float(raw))
        else:
            base = max(base, marker.stat().st_mtime)
    except (FileNotFoundError, OSError, ValueError):
        pass
    return base


def _write_activity_marker(spool_dir: Path, now_epoch: float | None = None) -> None:
    ts = time.time() if now_epoch is None else float(now_epoch)
    try:
        _atomic_write_text(_activity_marker(spool_dir), f"{ts:.6f}\n")
    except OSError:
        pass


def count_active_spool_jobs(spool_dir: Path) -> int:
    """Count in-flight client jobs holding active locks or pending `.job` files."""
    if not spool_dir.is_dir():
        return 0
    active = 0
    # 1. Any non-quit .job file waiting in spool_dir
    try:
        for entry in spool_dir.iterdir():
            if entry.is_file() and entry.suffix == ".job" and entry.name != "quit.job":
                active += 1
    except OSError:
        pass
    # 2. Any client currently holding jobs/<token>/.active.lock
    jobs_dir = spool_dir / "jobs"
    if jobs_dir.is_dir():
        try:
            for child in jobs_dir.iterdir():
                if not child.is_dir():
                    continue
                lock_file = child / ".active.lock"
                if not lock_file.is_file():
                    continue
                try:
                    with lock_file.open("r+b") as handle:
                        try:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except OSError as exc:
                            if exc.errno in (errno.EACCES, errno.EAGAIN):
                                active += 1
                                continue
                        else:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        except OSError:
            pass
    return active


def _resolve_visible_spool_dir(state: Mapping[str, Any], *, server_dir: Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if server_dir is not None:
        candidates.append(server_dir / "spool")
    for key in ("spool_dir", "container_spool_dir"):
        raw = state.get(key)
        if raw:
            candidates.append(Path(str(raw)))
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def _state_is_alive(state: Mapping[str, Any] | None, *, server_dir: Path | None = None) -> bool:
    if not isinstance(state, Mapping):
        return False
    if state.get("status") != "ready":
        return False
    spool_dir = _resolve_visible_spool_dir(state, server_dir=server_dir)
    if spool_dir is None or _evicting_marker(spool_dir).exists():
        return False
    pid = state.get("pid")
    start_ticks = state.get("start_ticks")
    recorded_ns = state.get("pid_namespace")
    cur_ns = current_pid_namespace()
    if recorded_ns and cur_ns and recorded_ns != cur_ns:
        # Running inside an isolated PID namespace where host /proc/<pid> is
        # invisible; trust durable state.json + absence of .evicting marker.
        return isinstance(pid, int) and pid > 0
    return is_process_alive(pid, start_ticks)


def _stop_watchdog(state: Mapping[str, Any]) -> None:
    wd_pid = state.get("watchdog_pid")
    wd_ticks = state.get("watchdog_start_ticks")
    if isinstance(wd_pid, int) and wd_pid > 0 and wd_pid != os.getpid():
        if is_process_alive(wd_pid, wd_ticks):
            try:
                os.kill(wd_pid, signal.SIGTERM)
            except OSError:
                pass


def _spawn_watchdog(
    pool_root: Path,
    pool_key: str,
    *,
    poll_interval: float = 2.0,
) -> tuple[int | None, int | None]:
    script_path = Path(__file__).resolve()
    if not script_path.is_file():
        return None, None
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(script_path),
                "--watchdog",
                "--pool-root",
                str(pool_root),
                "--pool-key",
                str(pool_key),
                "--poll-interval",
                f"{max(0.2, float(poll_interval)):.3f}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
        return proc.pid, process_start_ticks(proc.pid)
    except OSError:
        return None, None


# ---------------------------------------------------------------------------
# Pool daemon lifecycle API
# ---------------------------------------------------------------------------

def list_servers(
    pool_root: Path | str,
    *,
    prune_dead: bool = False,
    now_epoch: float | None = None,
) -> list[dict[str, Any]]:
    """List resident servers under `pool_root` with live health and idle metadata."""
    root = Path(pool_root).expanduser().resolve()
    if not root.is_dir():
        return []
    now = time.time() if now_epoch is None else float(now_epoch)
    servers: list[dict[str, Any]] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        sp = _state_path(child)
        state = _read_json(sp)
        if not state:
            continue
        spool_dir = _resolve_visible_spool_dir(state, server_dir=child) or (child / "spool")
        alive = _state_is_alive(state, server_dir=child)
        if not alive and prune_dead:
            evict_server(root, str(state.get("pool_key") or child.name), timeout_seconds=2.0, reason="prune_dead")
            continue
        last_act = _read_last_activity_epoch(state, spool_dir)
        lease_exp = float(state.get("lease_expires_at") or 0.0)
        idle_ttl = float(state.get("idle_ttl_seconds") or DEFAULT_IDLE_TTL_SECONDS)
        effective_exp = max(lease_exp, last_act + idle_ttl) if last_act > 0 else lease_exp
        active_jobs = count_active_spool_jobs(spool_dir) if alive else 0
        record = dict(state)
        record["visible_spool_dir"] = str(spool_dir)
        record["alive"] = alive
        record["active_jobs"] = active_jobs
        record["last_activity_epoch"] = last_act
        record["idle_seconds"] = max(0.0, now - last_act) if last_act > 0 else 0.0
        record["lease_remaining_seconds"] = max(0.0, effective_exp - now)
        servers.append(record)
    return servers


def touch_lease(
    pool_root: Path | str,
    pool_key: str,
    *,
    ttl_seconds: float | None = None,
    increment_jobs: int = 0,
    now_epoch: float | None = None,
) -> dict[str, Any] | None:
    """Refresh activity timestamp and lease expiry on an active resident server."""
    root = Path(pool_root).expanduser().resolve()
    server_dir = root / pool_key
    if not server_dir.is_dir():
        return None
    with _server_lock(server_dir):
        sp = _state_path(server_dir)
        state = _read_json(sp)
        if not state or not _state_is_alive(state, server_dir=server_dir):
            return None
        now = time.time() if now_epoch is None else float(now_epoch)
        eff_ttl = float(ttl_seconds if ttl_seconds is not None else state.get("idle_ttl_seconds", DEFAULT_IDLE_TTL_SECONDS))
        state["last_activity_at"] = _utc_now_iso()
        state["last_activity_epoch"] = now
        state["idle_ttl_seconds"] = eff_ttl
        state["lease_expires_at"] = now + eff_ttl
        if increment_jobs:
            state["jobs_served"] = int(state.get("jobs_served") or 0) + int(increment_jobs)
        _atomic_write_json(sp, state)
        visible_spool = _resolve_visible_spool_dir(state, server_dir=server_dir) or (server_dir / "spool")
        _write_activity_marker(visible_spool, now)
        return dict(state)


def evict_server(
    pool_root: Path | str,
    pool_key: str,
    *,
    timeout_seconds: float = DEFAULT_EVICT_TIMEOUT_SECONDS,
    reason: str = "evicted",
) -> dict[str, Any]:
    """Cleanly evict one resident server (quit.job -> SIGTERM -> SIGKILL, R16)."""
    root = Path(pool_root).expanduser().resolve()
    server_dir = root / pool_key
    if not server_dir.is_dir():
        return {
            "evicted": False,
            "pool_key": pool_key,
            "was_alive": False,
            "graceful": True,
            "reason": "not_found",
        }
    with _server_lock(server_dir):
        sp = _state_path(server_dir)
        state = _read_json(sp)
        spool_dir = Path(str((state or {}).get("spool_dir") or (server_dir / "spool")))
        pid = (state or {}).get("pid")
        pgid = (state or {}).get("pgid") or pid
        start_ticks = (state or {}).get("start_ticks")
        was_alive = is_process_alive(pid, start_ticks)
        graceful = True

        # Signal clients immediately not to attach while eviction is underway.
        if spool_dir.is_dir():
            try:
                _atomic_write_text(_evicting_marker(spool_dir), f"{reason}\n")
            except OSError:
                pass

        if was_alive:
            quit_job = spool_dir / "quit.job"
            try:
                _atomic_write_text(quit_job, "quit\n")
            except OSError:
                pass
            graceful_deadline = time.monotonic() + min(max(0.25, float(timeout_seconds)), 5.0)
            while time.monotonic() < graceful_deadline:
                if not is_process_alive(pid, start_ticks):
                    break
                time.sleep(0.02)
            if is_process_alive(pid, start_ticks) or (isinstance(pgid, int) and pgid > 0 and process_group_alive(pgid)):
                if is_process_alive(pid, start_ticks):
                    graceful = False
                terminate_process_group(
                    int(pgid),
                    pid=int(pid) if isinstance(pid, int) else None,
                    expected_start_ticks=int(start_ticks) if isinstance(start_ticks, int) else None,
                    grace_seconds=max(0.5, float(timeout_seconds) / 2.0),
                )

        if state:
            _stop_watchdog(state)

        # Clean up quit/transient spool artifacts and remove state.json so VRAM & slot are cleanly released.
        for name in ("quit.tmp", "quit.job", "quit.done", "quit.log", ".evicting", ".last_activity"):
            try:
                (spool_dir / name).unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(spool_dir / "jobs", ignore_errors=True)
        shutil.rmtree(spool_dir / "attempts", ignore_errors=True)
        try:
            sp.unlink(missing_ok=True)
        except OSError:
            pass

        return {
            "evicted": True,
            "pool_key": pool_key,
            "pid": pid,
            "was_alive": was_alive,
            "graceful": graceful,
            "reason": reason,
        }


def evict_incompatible(
    pool_root: Path | str,
    desired_spec_or_key: ResidentServerSpec | str | None,
    gpu_id: str | int | None = None,
    *,
    timeout_seconds: float = DEFAULT_EVICT_TIMEOUT_SECONDS,
    reason: str = "model_switch",
) -> list[dict[str, Any]]:
    """Evict all resident servers on `gpu_id` whose pool_key != `desired_spec_or_key`."""
    root = Path(pool_root).expanduser().resolve()
    if not root.is_dir():
        return []
    if isinstance(desired_spec_or_key, ResidentServerSpec):
        desired_key: str | None = desired_spec_or_key.pool_key()
        target_gpu: str | None = normalize_single_gpu_id(gpu_id) if gpu_id is not None else desired_spec_or_key.gpu_id
    else:
        desired_key = str(desired_spec_or_key) if desired_spec_or_key else None
        target_gpu = normalize_single_gpu_id(gpu_id) if gpu_id is not None else None

    results: list[dict[str, Any]] = []
    desired_model_tuple: tuple[str, str, str, str, bool] | None = None
    if isinstance(desired_spec_or_key, ResidentServerSpec):
        desired_model_tuple = (
            desired_spec_or_key.family,
            desired_spec_or_key.weights_bundle_id,
            desired_spec_or_key.container_digest,
            desired_spec_or_key.gpu_id,
            bool(desired_spec_or_key.no_fp8),
        )

    with _pool_lock(root):
        for entry in list_servers(root, prune_dead=False):
            key = str(entry.get("pool_key") or "")
            entry_spec_dict = entry.get("spec") or {}
            entry_gpu = str(entry_spec_dict.get("gpu_id") or "")
            if target_gpu is not None and entry_gpu != target_gpu:
                continue
            if desired_key is not None and key == desired_key:
                continue
            if desired_model_tuple is not None:
                try:
                    entry_spec = ResidentServerSpec.from_dict(entry_spec_dict)
                    if (
                        entry_spec.family,
                        entry_spec.weights_bundle_id,
                        entry_spec.container_digest,
                        entry_spec.gpu_id,
                        bool(entry_spec.no_fp8),
                    ) == desired_model_tuple:
                        continue
                except Exception:
                    pass
            results.append(evict_server(root, key, timeout_seconds=timeout_seconds, reason=reason))
    return results


def evict_idle(
    pool_root: Path | str,
    *,
    idle_seconds: float | None = None,
    now_epoch: float | None = None,
    timeout_seconds: float = DEFAULT_EVICT_TIMEOUT_SECONDS,
    reason: str = "idle_expired",
) -> list[dict[str, Any]]:
    """Evict dead servers and idle servers past their lease/idle grace window."""
    root = Path(pool_root).expanduser().resolve()
    if not root.is_dir():
        return []
    now = time.time() if now_epoch is None else float(now_epoch)
    evicted: list[dict[str, Any]] = []
    for entry in list_servers(root, prune_dead=False, now_epoch=now):
        key = str(entry.get("pool_key") or "")
        if not entry.get("alive"):
            evicted.append(evict_server(root, key, timeout_seconds=min(2.0, timeout_seconds), reason="dead_cleanup"))
            continue
        if int(entry.get("active_jobs") or 0) > 0:
            # Active job in flight — refresh activity and never evict mid-inference.
            touch_lease(root, key, now_epoch=now)
            continue
        expired = False
        if idle_seconds is not None:
            expired = float(entry.get("idle_seconds") or 0.0) >= float(idle_seconds)
        else:
            expired = float(entry.get("lease_remaining_seconds") or 0.0) <= 0.0
        if expired:
            evicted.append(evict_server(root, key, timeout_seconds=timeout_seconds, reason=reason))
    return evicted


def evict_all(
    pool_root: Path | str,
    *,
    gpu_id: str | int | None = None,
    timeout_seconds: float = DEFAULT_EVICT_TIMEOUT_SECONDS,
    reason: str = "evict_all",
) -> list[dict[str, Any]]:
    """Evict every resident server under `pool_root` (optionally filtered to `gpu_id`)."""
    return evict_incompatible(
        pool_root,
        desired_spec_or_key=None,
        gpu_id=gpu_id,
        timeout_seconds=timeout_seconds,
        reason=reason,
    )


def ensure_resident_server(
    pool_root: Path | str,
    spec: ResidentServerSpec,
    server_cmd: Sequence[str] | Callable[[str], Sequence[str]],
    *,
    env: Mapping[str, str] | None = None,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
    idle_ttl_seconds: float | None = None,
    evict_incompatible_on_gpu: bool = True,
    container_spool_dir: Path | str | None = None,
    start_watchdog: bool = True,
    watchdog_poll_interval: float = 2.0,
) -> dict[str, Any]:
    """Start or reuse a live resident `cf-* --serve` daemon matching `spec`.

    Returns the durable state dictionary with `"reused": bool` indicating whether
    an existing warm daemon was reused vs newly started.
    """
    root = Path(pool_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    key = spec.pool_key()
    eff_ttl = default_idle_ttl_seconds(env) if idle_ttl_seconds is None else max(1.0, float(idle_ttl_seconds))

    if evict_incompatible_on_gpu:
        evict_incompatible(root, spec, gpu_id=spec.gpu_id, reason="model_switch")

    server_dir = root / key
    server_dir.mkdir(parents=True, exist_ok=True)
    spool_dir = server_dir / "spool"
    jobs_dir = spool_dir / "jobs"
    log_path = server_dir / "server.log"

    with _server_lock(server_dir):
        sp = _state_path(server_dir)
        existing = _read_json(sp)
        if existing and _state_is_alive(existing, server_dir=server_dir):
            try:
                existing_spec = ResidentServerSpec.from_dict(existing["spec"])
            except Exception:
                existing_spec = None
            if existing_spec == spec:
                now = time.time()
                existing["last_activity_at"] = _utc_now_iso()
                existing["last_activity_epoch"] = now
                existing["idle_ttl_seconds"] = eff_ttl
                existing["lease_expires_at"] = now + eff_ttl
                _atomic_write_json(sp, existing)
                _write_activity_marker(spool_dir, now)
                result = dict(existing)
                result["reused"] = True
                result["startup_ms"] = 0.0
                result["load_ms"] = 0.0
                return result

        # Clean any stale leftovers from a prior dead server.
        if existing:
            _stop_watchdog(existing)
            sp.unlink(missing_ok=True)
        spool_dir.mkdir(parents=True, exist_ok=True)
        jobs_dir.mkdir(parents=True, exist_ok=True)
        for stale in ("quit.tmp", "quit.job", "quit.done", "quit.log", ".evicting"):
            (spool_dir / stale).unlink(missing_ok=True)

        eff_container_spool = str(container_spool_dir) if container_spool_dir else str(spool_dir)
        if callable(server_cmd):
            raw_cmd = [str(tok) for tok in server_cmd(eff_container_spool)]
        else:
            raw_cmd = [str(tok).replace("{serve_dir}", eff_container_spool) for tok in server_cmd]
        if not raw_cmd:
            raise ValueError("server_cmd must not be empty")
        _validate_no_multigpu_cmd(raw_cmd)
        if not any(tok == "--serve" or tok.startswith("--serve=") for tok in raw_cmd):
            raw_cmd.append(f"--serve={eff_container_spool}")

        proc_env = os.environ.copy()
        if env is not None:
            proc_env.update({str(k): str(v) for k, v in env.items()})
        proc_env.setdefault("PYTHONNOUSERSITE", "1")
        proc_env.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")
        proc_env["CUDA_VISIBLE_DEVICES"] = spec.gpu_id

        # Truncate fresh server.log before launch so readiness scan never sees old lines.
        log_path.write_text("", encoding="utf-8")
        t_spawn0 = time.monotonic()
        try:
            with log_path.open("ab", buffering=0) as log_sink:
                proc = subprocess.Popen(
                    raw_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=log_sink,
                    stderr=subprocess.STDOUT,
                    env=proc_env,
                    close_fds=True,
                    start_new_session=True,
                )
        except OSError as exc:
            raise ResidentServerStartupError(
                f"Failed to launch resident --serve server {raw_cmd[0]!r}: {exc}"
            ) from exc

        t_spawned = time.monotonic()
        start_ticks = process_start_ticks(proc.pid)
        deadline = time.monotonic() + float(startup_timeout)
        ready = False
        while True:
            try:
                log_text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                log_text = ""
            if _SERVING_MARKER in log_text:
                ready = True
                break
            rc = proc.poll()
            if rc is not None:
                # Re-check log one last time in case marker flushed immediately before exit.
                try:
                    log_text = log_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    pass
                terminate_process_group(proc.pid, pid=proc.pid, expected_start_ticks=start_ticks, grace_seconds=1.0)
                raise ResidentServerStartupError(
                    f"Resident --serve server exited during startup with code {rc}.\n"
                    f"Command: {' '.join(raw_cmd)}\nOutput:\n{log_text[-4000:]}"
                )
            if time.monotonic() >= deadline:
                terminate_process_group(proc.pid, pid=proc.pid, expected_start_ticks=start_ticks, grace_seconds=2.0)
                raise ResidentServerStartupError(
                    f"Resident --serve server timed out after {float(startup_timeout):.1f}s "
                    f"waiting for {_SERVING_MARKER!r}.\nCommand: {' '.join(raw_cmd)}\nOutput:\n{log_text[-4000:]}"
                )
            time.sleep(0.02)

        assert ready
        t_ready = time.monotonic()
        startup_ms = round(max(0.0, (t_spawned - t_spawn0) * 1000.0), 3)
        load_ms = round(max(0.0, (t_ready - t_spawned) * 1000.0), 3)
        now = time.time()
        state: dict[str, Any] = {
            "schema_name": SCHEMA_STATE,
            "schema_version": 1,
            "pool_key": key,
            "spec": spec.to_dict(),
            "status": "ready",
            "pid": proc.pid,
            "pgid": proc.pid,
            "start_ticks": start_ticks,
            "pid_namespace": current_pid_namespace(),
            "pool_root": str(root),
            "server_dir": str(server_dir),
            "spool_dir": str(spool_dir),
            "container_spool_dir": eff_container_spool,
            "log_path": str(log_path),
            "server_cmd": raw_cmd,
            "started_at": _utc_now_iso(),
            "last_activity_at": _utc_now_iso(),
            "last_activity_epoch": now,
            "idle_ttl_seconds": eff_ttl,
            "lease_expires_at": now + eff_ttl,
            "jobs_served": 0,
            "watchdog_pid": None,
            "watchdog_start_ticks": None,
            "startup_ms": startup_ms,
            "load_ms": load_ms,
        }
        _atomic_write_json(sp, state)
        _write_activity_marker(spool_dir, now)

        if start_watchdog and eff_ttl > 0:
            wd_pid, wd_ticks = _spawn_watchdog(root, key, poll_interval=watchdog_poll_interval)
            if wd_pid is not None:
                state["watchdog_pid"] = wd_pid
                state["watchdog_start_ticks"] = wd_ticks
                _atomic_write_json(sp, state)

        result = dict(state)
        result["reused"] = False
        return result


# ---------------------------------------------------------------------------
# Concurrency-safe client submission & staging (host or inside container)
# ---------------------------------------------------------------------------

def _stage_tree(src_dir: Path, dst_dir: Path) -> None:
    """Hardlink (with copy2 fallback) a featurised directory into isolated spool staging."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src_dir):
        rel_root = Path(root).relative_to(src_dir)
        target_root = dst_dir / rel_root
        target_root.mkdir(parents=True, exist_ok=True)
        for d in dirs:
            (target_root / d).mkdir(parents=True, exist_ok=True)
        for fname in files:
            src_file = Path(root) / fname
            dst_file = target_root / fname
            if dst_file.exists():
                dst_file.unlink()
            try:
                os.link(src_file, dst_file)
            except OSError:
                shutil.copy2(src_file, dst_file)


def _copy_outputs_back(src_dir: Path, dst_dir: Path) -> None:
    """Copy every generated output file verbatim back into the client job's output dir."""
    if not src_dir.is_dir():
        return
    dst_dir.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src_dir):
        rel_root = Path(root).relative_to(src_dir)
        target_root = dst_dir / rel_root
        target_root.mkdir(parents=True, exist_ok=True)
        for d in dirs:
            (target_root / d).mkdir(parents=True, exist_ok=True)
        for fname in files:
            src_file = Path(root) / fname
            dst_file = target_root / fname
            shutil.copy2(src_file, dst_file)


def _path_is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _rewrite_out_flags(
    flags: Sequence[str],
    *,
    client_spool_dir: Path,
    server_spool_dir: Path,
    job_root_rel: Path,
) -> tuple[list[str], list[tuple[Path, Path]]]:
    """Rewrite `--out=...` flags into `spool/jobs/<token>/out/` for cross-container visibility.

    Returns `(rewritten_flags, copyback_pairs)` where each pair is
    `(client_visible_spool_out_dir, original_client_out_parent_dir)`.
    """
    rewritten: list[str] = []
    copybacks: list[tuple[Path, Path]] = []
    out_idx = 0
    flag_list = [str(f).strip() for f in flags if str(f).strip()]
    i = 0
    while i < len(flag_list):
        tok = flag_list[i]
        orig_raw: str | None = None
        separate_arg = False
        if tok.startswith("--out="):
            orig_raw = tok.split("=", 1)[1]
        elif tok == "--out" and i + 1 < len(flag_list):
            orig_raw = flag_list[i + 1]
            separate_arg = True

        if orig_raw is not None:
            orig_path = Path(orig_raw).expanduser()
            if not orig_path.is_absolute():
                orig_path = orig_path.resolve()
            if _path_is_within(orig_path, client_spool_dir):
                rel = orig_path.resolve().relative_to(client_spool_dir.resolve())
                server_out = server_spool_dir / rel
                rewritten.append(f"--out={server_out}")
            else:
                sub_name = "out" if out_idx == 0 else f"out_{out_idx}"
                out_idx += 1
                client_out_dir = client_spool_dir / job_root_rel / sub_name
                client_out_dir.mkdir(parents=True, exist_ok=True)
                server_out_file = server_spool_dir / job_root_rel / sub_name / orig_path.name
                rewritten.append(f"--out={server_out_file}")
                copybacks.append((client_out_dir, orig_path.parent))
            i += 2 if separate_arg else 1
            continue

        rewritten.append(tok)
        i += 1
    return rewritten, copybacks


def parse_bound_done_reply(
    done_path: Path,
    *,
    expected_request_id: str | None = None,
    expected_attempt_id: str | None = None,
    expected_job_token: str | None = None,
    expected_server_pid: int | None = None,
    expected_server_start_ticks: int | None = None,
    min_mtime_ns: int | None = None,
    job_path: Path | None = None,
    wait_grace: float = 0.25,
) -> tuple[bool, int | None, str | None, dict[str, str]]:
    """Parse and validate a `.done` reply against the current request and attempt.

    Compatible with untouched upstream `cf-* --serve` (`0\n` / `1\n`) as well as
    bound replies carrying `key=value` tokens (`request_id=...`, `attempt_id=...`,
    `job_token=...`, `server_pid=...`, `server_start_ticks=...`).

    Returns `(is_valid, exit_code, stale_reason, reply_meta)`.
    """
    if min_mtime_ns is not None and job_path is not None and job_path.is_file():
        try:
            done_st = done_path.stat()
            if done_st.st_mtime_ns < int(min_mtime_ns):
                return False, None, "stale_mtime_before_submission", {}
        except OSError:
            return False, None, "done_disappeared", {}

    deadline = time.monotonic() + max(0.0, float(wait_grace))
    last_raw = ""
    while True:
        try:
            raw = done_path.read_text(encoding="utf-8", errors="replace").strip()
        except FileNotFoundError:
            return False, None, "done_missing", {}
        last_raw = raw
        if raw:
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            first_tokens = lines[0].split()
            try:
                exit_code = int(first_tokens[0])
            except ValueError:
                exit_code = None
            if exit_code is not None:
                meta: dict[str, str] = {}
                for tok in first_tokens[1:]:
                    if "=" in tok:
                        k, v = tok.split("=", 1)
                        meta[k.strip()] = v.strip()
                for ln in lines[1:]:
                    for tok in ln.split():
                        if "=" in tok:
                            k, v = tok.split("=", 1)
                            meta[k.strip()] = v.strip()
                if expected_request_id and meta.get("request_id") and meta["request_id"] != str(expected_request_id):
                    return False, None, "request_id_mismatch", meta
                if expected_attempt_id and meta.get("attempt_id") and meta["attempt_id"] != str(expected_attempt_id):
                    return False, None, "attempt_id_mismatch", meta
                if expected_job_token and meta.get("job_token") and meta["job_token"] != str(expected_job_token):
                    return False, None, "job_token_mismatch", meta
                if expected_server_pid is not None and meta.get("server_pid") and meta["server_pid"] != str(expected_server_pid):
                    return False, None, "server_pid_mismatch", meta
                if (
                    expected_server_start_ticks is not None
                    and meta.get("server_start_ticks")
                    and meta["server_start_ticks"] != str(expected_server_start_ticks)
                ):
                    return False, None, "server_start_ticks_mismatch", meta
                return True, exit_code, None, meta
        if time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    raise ResidentPoolError(f"Unparseable exit code in {done_path}: {last_raw!r}")


def _parse_done_exit_code(done_path: Path, *, wait_grace: float = 0.25) -> int:
    ok, exit_code, reason, _meta = parse_bound_done_reply(done_path, wait_grace=wait_grace)
    if not ok or exit_code is None:
        raise ResidentPoolError(f"Invalid or stale done reply in {done_path}: {reason}")
    return exit_code


def _attempt_record_key(request_id: str, attempt_id: str | None) -> str:
    raw = f"{request_id}\0{attempt_id or ''}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


class ResidentServeClient:
    """Concurrency-safe client that submits jobs to an already-running resident `--serve` daemon.

    Duck-type compatible with `ServeBatchServer` (`submit(...)`, context manager)
    except it stages featurised inputs and `--out` outputs inside the shared spool
    root, binds every submission to `(request_id, attempt_id)`, drops stale replies
    without ever deleting completed science, reconciles lost acknowledgments through
    the present execution owner without blind reruns, touches the server lease, and
    NEVER sends `quit` on exit!
    """

    def __init__(
        self,
        spool_dir: Path | str,
        *,
        container_spool_dir: Path | str | None = None,
        state: Mapping[str, Any] | None = None,
        poll_interval: float = 0.02,
    ) -> None:
        raw_dir = Path(spool_dir).expanduser().resolve()
        # Accept either <server_dir>/spool or <server_dir> directly.
        if (raw_dir / "spool").is_dir() and (raw_dir / "state.json").is_file():
            raw_dir = (raw_dir / "spool").resolve()
        self.serve_dir = raw_dir
        self.server_dir = self.serve_dir.parent
        self.state_path = self.server_dir / "state.json"
        self.attempts_dir = self.serve_dir / "attempts"
        loaded_state = dict(state) if state is not None else (_read_json(self.state_path) or {})
        self.state = loaded_state
        server_view = container_spool_dir or loaded_state.get("container_spool_dir") or str(self.serve_dir)
        self.container_spool_dir = Path(str(server_view))
        self.poll_interval = max(0.005, float(poll_interval))
        self.pool_key = str(loaded_state.get("pool_key") or self.server_dir.name)
        self.server_pid: int | None = (
            int(loaded_state["pid"]) if isinstance(loaded_state.get("pid"), int) else None
        )
        self.server_start_ticks: int | None = (
            int(loaded_state["start_ticks"]) if isinstance(loaded_state.get("start_ticks"), int) else None
        )
        self.dropped_stale_replies: list[dict[str, Any]] = []
        self.last_submit_timings: dict[str, float] = {}
        self.last_attempt_record: dict[str, Any] | None = None
        self.spec: ResidentServerSpec | None = None
        if isinstance(loaded_state.get("spec"), Mapping):
            try:
                self.spec = ResidentServerSpec.from_dict(loaded_state["spec"])
            except Exception:
                self.spec = None

    @property
    def pid(self) -> int | None:
        return self.server_pid

    @property
    def start_ticks(self) -> int | None:
        return self.server_start_ticks

    @property
    def is_alive(self) -> bool:
        return self._check_alive()

    def _current_server_identity(self) -> tuple[int | None, int | None]:
        latest = _read_json(self.state_path) or self.state
        pid = int(latest["pid"]) if isinstance(latest.get("pid"), int) else self.server_pid
        ticks = int(latest["start_ticks"]) if isinstance(latest.get("start_ticks"), int) else self.server_start_ticks
        return pid, ticks

    def _check_alive(self, *, expected_pid: int | None = None, expected_ticks: int | None = None) -> bool:
        latest = _read_json(self.state_path)
        if not latest:
            return False
        if latest.get("status") != "ready":
            return False
        if not self.serve_dir.is_dir() or _evicting_marker(self.serve_dir).exists():
            return False
        pid = latest.get("pid")
        ticks = latest.get("start_ticks")
        if expected_pid is not None and pid != expected_pid:
            return False
        if expected_ticks is not None and ticks != expected_ticks:
            return False
        recorded_ns = latest.get("pid_namespace")
        cur_ns = current_pid_namespace()
        if recorded_ns and cur_ns and recorded_ns != cur_ns:
            return isinstance(pid, int) and pid > 0
        return is_process_alive(pid, ticks)

    def _touch_activity(self, *, increment_jobs: int = 0) -> None:
        _write_activity_marker(self.serve_dir)
        pool_root = self.server_dir.parent
        try:
            touch_lease(pool_root, self.pool_key, increment_jobs=increment_jobs)
        except OSError:
            pass

    def _attempt_path(self, request_id: str, attempt_id: str | None) -> Path:
        return self.attempts_dir / f"{_attempt_record_key(request_id, attempt_id)}.json"

    def _find_attempt_record(self, request_id: str, attempt_id: str | None = None) -> tuple[Path | None, dict[str, Any] | None]:
        if attempt_id is not None:
            p = self._attempt_path(request_id, attempt_id)
            rec = _read_json(p)
            return (p, rec) if rec is not None else (None, None)
        if not self.attempts_dir.is_dir():
            return None, None
        best_path: Path | None = None
        best_rec: dict[str, Any] | None = None
        best_ts = -1.0
        for cand in sorted(self.attempts_dir.glob("*.json")):
            rec = _read_json(cand)
            if not rec or rec.get("request_id") != str(request_id):
                continue
            ts = float(rec.get("submitted_epoch") or 0.0)
            if ts >= best_ts:
                best_ts = ts
                best_path = cand
                best_rec = rec
        return best_path, best_rec

    def _drop_superseded_stale_replies(self, request_id: str, current_attempt_id: str) -> None:
        """Drop stale `.done`/`.log` replies from superseded attempts; never delete completed science."""
        if not self.attempts_dir.is_dir():
            return
        for cand in sorted(self.attempts_dir.glob("*.json")):
            rec = _read_json(cand)
            if not rec or rec.get("request_id") != str(request_id):
                continue
            old_attempt = str(rec.get("attempt_id") or "")
            if old_attempt == str(current_attempt_id):
                continue
            old_token = str(rec.get("job_token") or "")
            if not old_token:
                continue
            old_done = self.serve_dir / f"{old_token}.done"
            old_log = self.serve_dir / f"{old_token}.log"
            if old_done.is_file():
                self.dropped_stale_replies.append({
                    "reason": "superseded_attempt_reply",
                    "request_id": str(request_id),
                    "stale_attempt_id": old_attempt,
                    "current_attempt_id": str(current_attempt_id),
                    "job_token": old_token,
                })
                old_done.unlink(missing_ok=True)
                old_log.unlink(missing_ok=True)
                rec["state"] = "superseded"
                try:
                    _atomic_write_json(cand, rec)
                except OSError:
                    pass

    def reconcile_attempt(
        self,
        request_id: str,
        attempt_id: str | None = None,
        *,
        wait_timeout: float = 0.0,
    ) -> dict[str, Any]:
        """Reconcile an existing `(request_id, attempt_id)` through the present execution owner.

        Never triggers a blind rerun: recovers late-returning completed science if the
        bound `.done` reply arrived or arrives within `wait_timeout`, reports `in_flight`
        while the same live server still owns the execution, and reports `orphaned` only
        after verifying the owning server incarnation is dead without completing.
        """
        att_path, rec = self._find_attempt_record(str(request_id), attempt_id)
        if att_path is None or rec is None:
            return {
                "status": "not_found",
                "reconciled": False,
                "rerun_avoided": False,
                "request_id": str(request_id),
                "attempt_id": attempt_id,
                "exit_code": None,
                "log_text": "",
                "job_token": None,
                "server_pid": None,
                "server_start_ticks": None,
                "outputs_copied": False,
            }

        token = str(rec.get("job_token") or "")
        eff_att = str(rec.get("attempt_id") or "")
        rec_pid = rec.get("server_pid")
        rec_ticks = rec.get("server_start_ticks")
        job_root = self.serve_dir / "jobs" / token
        job_path = self.serve_dir / f"{token}.job"
        tmp_path = self.serve_dir / f"{token}.tmp"
        done_path = self.serve_dir / f"{token}.done"
        log_path = self.serve_dir / f"{token}.log"
        copybacks = [(Path(src), Path(dst)) for src, dst in (rec.get("copybacks") or [])]

        if rec.get("state") in {"completed", "failed"} and (
            rec.get("state") == "failed" or bool(rec.get("outputs_copied"))
        ):
            return {
                "status": str(rec["state"]),
                "reconciled": True,
                "rerun_avoided": True,
                "request_id": str(request_id),
                "attempt_id": eff_att,
                "exit_code": rec.get("exit_code"),
                "log_text": str(rec.get("log_text") or ""),
                "job_token": token,
                "server_pid": rec_pid,
                "server_start_ticks": rec_ticks,
                "outputs_copied": bool(rec.get("outputs_copied")),
            }

        deadline = time.monotonic() + max(0.0, float(wait_timeout))
        t_wait0 = time.monotonic()
        valid_exit: int | None = None
        while True:
            if done_path.is_file():
                ok, parsed_rc, stale_reason, _meta = parse_bound_done_reply(
                    done_path,
                    expected_request_id=str(request_id),
                    expected_attempt_id=eff_att,
                    expected_job_token=token,
                    expected_server_pid=rec_pid if isinstance(rec_pid, int) else None,
                    expected_server_start_ticks=rec_ticks if isinstance(rec_ticks, int) else None,
                    min_mtime_ns=rec.get("job_mtime_ns"),
                    job_path=job_path,
                )
                if ok and parsed_rc is not None:
                    valid_exit = parsed_rc
                    break
                self.dropped_stale_replies.append({
                    "reason": stale_reason or "stale_reply",
                    "request_id": str(request_id),
                    "attempt_id": eff_att,
                    "job_token": token,
                })
                done_path.unlink(missing_ok=True)
            same_alive = self._check_alive(
                expected_pid=rec_pid if isinstance(rec_pid, int) else None,
                expected_ticks=rec_ticks if isinstance(rec_ticks, int) else None,
            )
            if not same_alive:
                time.sleep(0.05)
                if done_path.is_file():
                    ok, parsed_rc, _stale_reason, _meta = parse_bound_done_reply(
                        done_path,
                        expected_request_id=str(request_id),
                        expected_attempt_id=eff_att,
                        expected_job_token=token,
                        expected_server_pid=rec_pid if isinstance(rec_pid, int) else None,
                        expected_server_start_ticks=rec_ticks if isinstance(rec_ticks, int) else None,
                    )
                    if ok and parsed_rc is not None:
                        valid_exit = parsed_rc
                        break
                rec["state"] = "orphaned"
                rec["updated_at"] = _utc_now_iso()
                try:
                    _atomic_write_json(att_path, rec)
                except OSError:
                    pass
                for p in (tmp_path, job_path, done_path, log_path):
                    p.unlink(missing_ok=True)
                shutil.rmtree(job_root, ignore_errors=True)
                return {
                    "status": "orphaned",
                    "reconciled": False,
                    "rerun_avoided": False,
                    "request_id": str(request_id),
                    "attempt_id": eff_att,
                    "exit_code": None,
                    "log_text": "",
                    "job_token": token,
                    "server_pid": rec_pid,
                    "server_start_ticks": rec_ticks,
                    "outputs_copied": False,
                }
            if time.monotonic() >= deadline:
                return {
                    "status": "in_flight",
                    "reconciled": False,
                    "rerun_avoided": True,
                    "request_id": str(request_id),
                    "attempt_id": eff_att,
                    "exit_code": None,
                    "log_text": "",
                    "job_token": token,
                    "server_pid": rec_pid,
                    "server_start_ticks": rec_ticks,
                    "outputs_copied": False,
                }
            time.sleep(self.poll_interval)

        t_compute_done = time.monotonic()
        log_text = ""
        if log_path.is_file():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
        t_copy0 = time.monotonic()
        outputs_copied = False
        if valid_exit == 0:
            for spool_out_dir, orig_out_parent in copybacks:
                _copy_outputs_back(spool_out_dir, orig_out_parent)
            outputs_copied = True
        t_copy1 = time.monotonic()
        rec["state"] = "completed" if valid_exit == 0 else "failed"
        rec["exit_code"] = int(valid_exit)
        rec["log_text"] = log_text[-4000:]
        rec["outputs_copied"] = outputs_copied
        rec["reconciled_at"] = _utc_now_iso()
        rec["updated_at"] = rec["reconciled_at"]
        try:
            _atomic_write_json(att_path, rec)
        except OSError:
            pass
        for p in (tmp_path, job_path, done_path, log_path):
            p.unlink(missing_ok=True)
        shutil.rmtree(job_root, ignore_errors=True)
        self._touch_activity(increment_jobs=1)
        self.last_submit_timings = {
            "queue_ms": 0.0,
            "transfer_ms": round(max(0.0, (t_copy1 - t_copy0) * 1000.0), 3),
            "compute_ms": round(max(0.0, (t_compute_done - t_wait0) * 1000.0), 3),
        }
        result = {
            "status": rec["state"],
            "reconciled": True,
            "rerun_avoided": True,
            "request_id": str(request_id),
            "attempt_id": eff_att,
            "exit_code": int(valid_exit),
            "log_text": log_text,
            "job_token": token,
            "server_pid": rec_pid,
            "server_start_ticks": rec_ticks,
            "outputs_copied": outputs_copied,
        }
        self.last_attempt_record = result
        return result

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
        """Stage inputs, bind request+attempt, submit `.job`, and reconcile or copy outputs back."""
        eff_request_id = str(request_id).strip() if request_id is not None and str(request_id).strip() else None
        eff_attempt_id = str(attempt_id).strip() if attempt_id is not None and str(attempt_id).strip() else None

        # 1. Reconcile an existing bound attempt on this execution owner instead of blindly rerunning.
        if eff_request_id is not None:
            existing_path, existing_rec = self._find_attempt_record(eff_request_id, eff_attempt_id)
            if existing_path is not None and existing_rec is not None:
                rec = self.reconcile_attempt(
                    eff_request_id,
                    str(existing_rec.get("attempt_id") or eff_attempt_id or ""),
                    wait_timeout=float(timeout) if timeout is not None else 3600.0,
                )
                if rec["status"] in {"completed", "failed"}:
                    return int(rec["exit_code"]), str(rec.get("log_text") or "")
                if rec["status"] == "in_flight":
                    raise ResidentAckLostError(
                        f"Resident --serve job {rec.get('job_token')} still in flight on owner {self.pool_key} "
                        f"(reconcile rather than rerun)",
                        request_id=eff_request_id,
                        attempt_id=rec.get("attempt_id"),
                        job_token=rec.get("job_token"),
                        pool_key=self.pool_key,
                    )
                # status == 'orphaned': old owner died before completing; continue only if live server exists.

        if not self._check_alive():
            raise ResidentServerUnavailableError(
                f"Resident --serve server {self.pool_key} at {self.serve_dir} is not alive"
            )

        srv_pid, srv_ticks = self._current_server_identity()
        self.server_pid = srv_pid
        self.server_start_ticks = srv_ticks

        bound_request_id = eff_request_id or f"job:{job_id}"
        bound_attempt_id = eff_attempt_id or uuid.uuid4().hex[:12]
        if eff_request_id is not None:
            self._drop_superseded_stale_replies(eff_request_id, bound_attempt_id)

        safe_hint = _safe_slug(str(job_id or "job"), max_len=24)
        bind_tag = _attempt_record_key(bound_request_id, bound_attempt_id)[:10]
        job_token = f"j_{int(time.time() * 1000)}_{os.getpid()}_{safe_hint}_{bind_tag}_{uuid.uuid4().hex[:6]}"
        if not _SAFE_TOKEN_RE.fullmatch(job_token):
            job_token = f"j_{int(time.time() * 1000)}_{os.getpid()}_{bind_tag}_{uuid.uuid4().hex[:8]}"

        job_root_rel = Path("jobs") / job_token
        job_root = self.serve_dir / job_root_rel
        job_root.mkdir(parents=True, exist_ok=True)
        self.attempts_dir.mkdir(parents=True, exist_ok=True)
        active_lock_path = job_root / ".active.lock"
        att_path = self._attempt_path(bound_request_id, bound_attempt_id)

        job_path = self.serve_dir / f"{job_token}.job"
        tmp_path = self.serve_dir / f"{job_token}.tmp"
        done_path = self.serve_dir / f"{job_token}.done"
        log_path = self.serve_dir / f"{job_token}.log"

        preserve_for_reconciliation = False
        t_lock0 = time.monotonic()
        with active_lock_path.open("a+b") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            t_lock1 = time.monotonic()
            try:
                self._touch_activity()
                t_stage0 = time.monotonic()
                src_feat = Path(featurised_dir).expanduser().resolve()
                if _path_is_within(src_feat, self.serve_dir):
                    rel_feat = src_feat.relative_to(self.serve_dir.resolve())
                    server_feat_path = self.container_spool_dir / rel_feat
                else:
                    staged_feat = job_root / "feat"
                    _stage_tree(src_feat, staged_feat)
                    server_feat_path = self.container_spool_dir / job_root_rel / "feat"

                rewritten_flags, copybacks = _rewrite_out_flags(
                    flags,
                    client_spool_dir=self.serve_dir,
                    server_spool_dir=self.container_spool_dir,
                    job_root_rel=job_root_rel,
                )
                t_stage1 = time.monotonic()

                feat_str = str(server_feat_path)
                if "\n" in feat_str or "\r" in feat_str:
                    raise ValueError(f"featurised_dir path must not contain newlines: {feat_str!r}")
                lines = [feat_str]
                for flag in rewritten_flags:
                    if "\n" in flag or "\r" in flag:
                        raise ValueError(f"Serve job flag must not contain newlines: {flag!r}")
                    lines.append(flag)
                payload = "\n".join(lines) + "\n"

                if done_path.is_file():
                    self.dropped_stale_replies.append({
                        "reason": "preexisting_done_before_submit",
                        "request_id": bound_request_id,
                        "attempt_id": bound_attempt_id,
                        "job_token": job_token,
                    })
                    done_path.unlink(missing_ok=True)
                log_path.unlink(missing_ok=True)

                attempt_record: dict[str, Any] = {
                    "schema_name": SCHEMA_ATTEMPT,
                    "schema_version": 1,
                    "request_id": bound_request_id,
                    "attempt_id": bound_attempt_id,
                    "job_id": str(job_id),
                    "job_token": job_token,
                    "pool_key": self.pool_key,
                    "server_pid": srv_pid,
                    "server_start_ticks": srv_ticks,
                    "submitted_at": _utc_now_iso(),
                    "submitted_epoch": time.time(),
                    "copybacks": [[str(s), str(d)] for s, d in copybacks],
                    "state": "in_flight",
                    "exit_code": None,
                    "outputs_copied": False,
                }
                _atomic_write_json(att_path, attempt_record)

                t_enqueue0 = time.monotonic()
                _atomic_write_text(job_path, payload)
                t_enqueue1 = time.monotonic()
                try:
                    job_mtime_ns = job_path.stat().st_mtime_ns
                except OSError:
                    job_mtime_ns = None
                if job_mtime_ns is not None:
                    attempt_record["job_mtime_ns"] = job_mtime_ns
                    try:
                        _atomic_write_json(att_path, attempt_record)
                    except OSError:
                        pass

                start_ts = time.monotonic()
                exit_code: int | None = None
                while True:
                    if done_path.is_file():
                        ok, parsed_rc, stale_reason, _meta = parse_bound_done_reply(
                            done_path,
                            expected_request_id=bound_request_id,
                            expected_attempt_id=bound_attempt_id,
                            expected_job_token=job_token,
                            expected_server_pid=srv_pid,
                            expected_server_start_ticks=srv_ticks,
                            min_mtime_ns=job_mtime_ns,
                            job_path=job_path,
                        )
                        if ok and parsed_rc is not None:
                            exit_code = parsed_rc
                            break
                        self.dropped_stale_replies.append({
                            "reason": stale_reason or "stale_reply",
                            "request_id": bound_request_id,
                            "attempt_id": bound_attempt_id,
                            "job_token": job_token,
                        })
                        done_path.unlink(missing_ok=True)
                    if not self._check_alive(expected_pid=srv_pid, expected_ticks=srv_ticks):
                        time.sleep(0.05)
                        if done_path.is_file():
                            ok, parsed_rc, _stale_reason, _meta = parse_bound_done_reply(
                                done_path,
                                expected_request_id=bound_request_id,
                                expected_attempt_id=bound_attempt_id,
                                expected_job_token=job_token,
                                expected_server_pid=srv_pid,
                                expected_server_start_ticks=srv_ticks,
                            )
                            if ok and parsed_rc is not None:
                                exit_code = parsed_rc
                                break
                        attempt_record["state"] = "orphaned"
                        attempt_record["updated_at"] = _utc_now_iso()
                        try:
                            _atomic_write_json(att_path, attempt_record)
                        except OSError:
                            pass
                        raise ResidentServerUnavailableError(
                            f"Resident --serve server {self.pool_key} died or was evicted while running job {job_token}"
                        )
                    if timeout is not None and (time.monotonic() - start_ts) >= float(timeout):
                        attempt_record["state"] = "ack_lost"
                        attempt_record["updated_at"] = _utc_now_iso()
                        try:
                            _atomic_write_json(att_path, attempt_record)
                        except OSError:
                            pass
                        preserve_for_reconciliation = True
                        raise ResidentAckLostError(
                            f"Resident --serve job {job_token} timed out after {float(timeout):.1f}s "
                            f"(ack lost; reconcile via present owner {self.pool_key})",
                            request_id=bound_request_id,
                            attempt_id=bound_attempt_id,
                            job_token=job_token,
                            pool_key=self.pool_key,
                        )
                    time.sleep(self.poll_interval)

                t_compute_done = time.monotonic()
                assert exit_code is not None
                log_text = ""
                if log_path.is_file():
                    log_text = log_path.read_text(encoding="utf-8", errors="replace")

                t_copy0 = time.monotonic()
                outputs_copied = False
                if exit_code == 0:
                    for spool_out_dir, orig_out_parent in copybacks:
                        _copy_outputs_back(spool_out_dir, orig_out_parent)
                    outputs_copied = True
                t_copy1 = time.monotonic()

                attempt_record["state"] = "completed" if exit_code == 0 else "failed"
                attempt_record["exit_code"] = int(exit_code)
                attempt_record["log_text"] = log_text[-4000:]
                attempt_record["outputs_copied"] = outputs_copied
                attempt_record["completed_at"] = _utc_now_iso()
                attempt_record["updated_at"] = attempt_record["completed_at"]
                try:
                    _atomic_write_json(att_path, attempt_record)
                except OSError:
                    pass

                self.last_submit_timings = {
                    "queue_ms": round(max(0.0, ((t_lock1 - t_lock0) + (t_enqueue1 - t_enqueue0)) * 1000.0), 3),
                    "transfer_ms": round(max(0.0, ((t_stage1 - t_stage0) + (t_copy1 - t_copy0)) * 1000.0), 3),
                    "compute_ms": round(max(0.0, (t_compute_done - start_ts) * 1000.0), 3),
                }
                self.last_attempt_record = dict(attempt_record)
                self._touch_activity(increment_jobs=1)
                return exit_code, log_text
            finally:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                if not preserve_for_reconciliation:
                    for p in (tmp_path, job_path, done_path, log_path):
                        try:
                            p.unlink(missing_ok=True)
                        except OSError:
                            pass
                    shutil.rmtree(job_root, ignore_errors=True)

    def close(self) -> None:
        """Detach cleanly WITHOUT sending `quit` (server remains resident)."""
        return None

    def __enter__(self) -> ResidentServeClient:
        if not self._check_alive():
            raise ResidentServerUnavailableError(
                f"Resident --serve server {self.pool_key} at {self.serve_dir} is not alive"
            )
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def reconcile_resident_attempt(
    spool_dir: Path | str,
    request_id: str,
    attempt_id: str | None = None,
    *,
    wait_timeout: float = 0.0,
    poll_interval: float = 0.02,
) -> dict[str, Any]:
    """Reconcile a resident attempt through the present execution owner without rerunning."""
    client = ResidentServeClient(spool_dir, poll_interval=poll_interval)
    return client.reconcile_attempt(request_id, attempt_id, wait_timeout=wait_timeout)


def resolve_resident_serve_client(
    *,
    family: str | None = None,
    weights_bundle_id: str | Path | None = None,
    no_fp8: bool | None = None,
    container_digest: str | None = None,
    gpu_count: int = 1,
    poll_interval: float = 0.02,
    env: Mapping[str, str] | None = None,
) -> ResidentServeClient | None:
    """Resolve a live, compatible `ResidentServeClient` from environment or pool root.

    Returns `None` cleanly (never raising) when resident serving is disabled,
    multi-GPU (`gpu_count != 1`), unconfigured, dead, or incompatible with the
    requested `(family, weights_bundle_id, no_fp8, container_digest)`.
    """
    if isinstance(gpu_count, bool) or int(gpu_count) != 1:
        return None
    source = os.environ if env is None else env
    if not is_resident_serve_enabled(source):
        return None

    eff_digest = container_digest or source.get("BMS_EXECUTING_IMAGE_SHA256") or None

    # 1. Explicit BMS_RESIDENT_SERVE_DIR (remote worker bundles, explicit local, tests)
    explicit_dir = str(source.get(ENV_RESIDENT_DIR) or "").strip()
    explicit_pool_root_env = str(source.get(ENV_RESIDENT_POOL_ROOT) or "").strip()
    if explicit_dir:
        cand = Path(explicit_dir).expanduser()
        if (cand / "spool").is_dir() and (cand / "state.json").is_file():
            cand = cand / "spool"
        state = _read_json(cand.parent / "state.json")
        if not state or not _state_is_alive(state, server_dir=cand.parent):
            if not explicit_pool_root_env:
                return None
            explicit_dir = ""
    if explicit_dir:
        try:
            spec = ResidentServerSpec.from_dict(state["spec"])
        except Exception:
            return None
        if not spec.matches_client(
            family=family,
            weights_bundle_id=weights_bundle_id,
            no_fp8=no_fp8,
            container_digest=eff_digest if spec.container_digest not in {"host", "direct", "mock"} else None,
        ):
            return None
        env_family = str(source.get(ENV_RESIDENT_FAMILY) or "").strip()
        if env_family and not spec.matches_client(family=env_family):
            return None
        env_bundle = str(source.get(ENV_RESIDENT_BUNDLE) or "").strip()
        if env_bundle and not spec.matches_client(weights_bundle_id=env_bundle):
            return None
        container_view = str(source.get(ENV_RESIDENT_CONTAINER_DIR) or "").strip() or None
        # Multi-slot load balancing: if sibling resident slots of the exact same
        # model exist under BMS_RESIDENT_SERVE_POOL_ROOT, pick the least-loaded
        # live slot (preferring active_jobs == 0) so concurrent jobs run in parallel
        # instead of serializing onto slot 0.
        explicit_pool_root_str = str(source.get(ENV_RESIDENT_POOL_ROOT) or "").strip()
        if explicit_pool_root_str:
            pool_root_path = Path(explicit_pool_root_str).expanduser()
            if pool_root_path.is_dir():
                cur_active = count_active_spool_jobs(cand)
                best_choice: tuple[int, int, Path, str | None, dict[str, Any]] = (
                    cur_active,
                    int(spec.slot_index),
                    cand,
                    container_view,
                    state,
                )
                for entry in list_servers(pool_root_path, prune_dead=False):
                    if not entry.get("alive"):
                        continue
                    try:
                        cand_spec = ResidentServerSpec.from_dict(entry["spec"])
                    except Exception:
                        continue
                    if (
                        cand_spec.family,
                        cand_spec.weights_bundle_id,
                        cand_spec.container_digest,
                        cand_spec.gpu_id,
                        bool(cand_spec.no_fp8),
                    ) != (
                        spec.family,
                        spec.weights_bundle_id,
                        spec.container_digest,
                        spec.gpu_id,
                        bool(spec.no_fp8),
                    ):
                        continue
                    sib_spool = Path(str(entry.get("visible_spool_dir") or entry.get("spool_dir") or ""))
                    if not sib_spool.is_dir():
                        sib_container = Path(str(entry.get("container_spool_dir") or ""))
                        if sib_container.is_dir():
                            sib_spool = sib_container
                        else:
                            continue
                    sib_active = count_active_spool_jobs(sib_spool)
                    sib_tuple = (
                        sib_active,
                        int(cand_spec.slot_index),
                        sib_spool,
                        entry.get("container_spool_dir") or str(sib_spool),
                        entry,
                    )
                    if (sib_tuple[0], sib_tuple[1]) < (best_choice[0], best_choice[1]):
                        best_choice = sib_tuple
                _, _, chosen_spool, chosen_container, chosen_state = best_choice
                return ResidentServeClient(
                    chosen_spool,
                    container_spool_dir=chosen_container,
                    state=chosen_state,
                    poll_interval=poll_interval,
                )
        return ResidentServeClient(
            cand,
            container_spool_dir=container_view,
            state=state,
            poll_interval=poll_interval,
        )

    # 2. Pool-root discovery (local container via /cache/jit/resident-serve or explicit BMS_RESIDENT_SERVE_POOL_ROOT)
    pool_root_candidates: list[Path] = []
    explicit_pool_root = str(source.get(ENV_RESIDENT_POOL_ROOT) or "").strip()
    if explicit_pool_root:
        pool_root_candidates.append(Path(explicit_pool_root).expanduser())
    else:
        jit_root = str(source.get("BMS_JIT_CACHE_ROOT") or "").strip()
        if jit_root:
            pool_root_candidates.append(Path(jit_root).expanduser() / "resident-serve")

    raw_gpu = str(source.get("CUDA_VISIBLE_DEVICES") or "").strip()
    if "," in raw_gpu:
        # Multi-GPU visibility -> never attach to single-GPU resident server.
        return None
    target_gpu = raw_gpu or None

    best_pool_choice: tuple[int, int, Path, str | None, dict[str, Any]] | None = None
    for root in pool_root_candidates:
        if not root.is_dir():
            continue
        for entry in list_servers(root, prune_dead=False):
            if not entry.get("alive"):
                continue
            try:
                spec = ResidentServerSpec.from_dict(entry["spec"])
            except Exception:
                continue
            if not spec.matches_client(
                family=family,
                weights_bundle_id=weights_bundle_id,
                no_fp8=no_fp8,
                container_digest=eff_digest if spec.container_digest not in {"host", "direct", "mock"} else None,
                gpu_id=target_gpu,
            ):
                continue
            spool_path = Path(str(entry.get("visible_spool_dir") or entry["spool_dir"]))
            if not spool_path.is_dir():
                container_path = Path(str(entry.get("container_spool_dir") or ""))
                if container_path.is_dir():
                    spool_path = container_path
                else:
                    continue
            cand_tuple = (
                count_active_spool_jobs(spool_path),
                int(spec.slot_index),
                spool_path,
                entry.get("container_spool_dir") or str(spool_path),
                entry,
            )
            if best_pool_choice is None or (cand_tuple[0], cand_tuple[1]) < (best_pool_choice[0], best_pool_choice[1]):
                best_pool_choice = cand_tuple
    if best_pool_choice is not None:
        _, _, chosen_spool, chosen_container, chosen_entry = best_pool_choice
        return ResidentServeClient(
            chosen_spool,
            container_spool_dir=chosen_container,
            state=chosen_entry,
            poll_interval=poll_interval,
        )
    return None


# ---------------------------------------------------------------------------
# Pure, unit-testable queue-aware residency policy
# ---------------------------------------------------------------------------

def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _normalize_params_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _job_requested_gpus(model_id: str, params: Mapping[str, Any], job: Any) -> int:
    assigned_gpus = _get_field(job, "assigned_gpus")
    if isinstance(assigned_gpus, (list, tuple)) and len(assigned_gpus) > 1:
        return len(assigned_gpus)
    for key in ("protenix_gpu_count", "boltz_gpu_count", "esmfold2_gpu_count", "opendde_cp_size", "gpus", "gpu_count"):
        raw = params.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            val = int(raw)
            if val > 1:
                return val
        except (TypeError, ValueError):
            pass
    for key in ("gpu_ids", "pinned_gpus", "opendde_gpu_ids", "bcp_gpu_ids"):
        raw = params.get(key)
        if isinstance(raw, (list, tuple)) and len(raw) > 1:
            return len(raw)
        if isinstance(raw, str) and "," in raw:
            parts = [p.strip() for p in raw.split(",") if p.strip()]
            if len(parts) > 1:
                return len(parts)
    return 1


def extract_job_resident_model_spec(
    job: Any,
    *,
    gpu_id: str | int | None = None,
    container_digest: str = "colabfold_cuda",
    slot_index: int = 0,
) -> ResidentServerSpec | None:
    """Extract a single-GPU colabfold-cuda `ResidentServerSpec` from a BMS Job (or dict).

    Returns `None` for non-colabfold-cuda jobs, PyTorch opt-outs, unsupported
    feature flags, or multi-GPU jobs (`gpus > 1`).
    """
    if job is None:
        return None
    model_id = str(_get_field(job, "model_id") or "").strip().lower()
    mode = str(_get_field(job, "mode") or "").strip().lower()
    params = _normalize_params_dict(_get_field(job, "params"))

    if _job_requested_gpus(model_id, params, job) > 1:
        return None

    # Explicit global PyTorch opt-out
    if str(params.get("runtime_backend") or "").strip().lower() == "pytorch":
        return None
    if params.get("use_colabfold_cuda") is False or str(params.get("use_colabfold_cuda") or "").strip().lower() in {"0", "false", "no", "off"}:
        return None

    family: str | None = None
    bundle_id: str | None = None
    model_flag_key: str | None = None

    if model_id in {"protenix", "protenix2", "protenix_v2", "protenix-v2"} or (
        model_id in {"structure_prediction", "complex_prediction"}
        and str(params.get("model") or params.get("predictor") or params.get("structure_model") or "").strip().lower() in {"protenix", "protenix2", "protenix-v2", "protenix_v2"}
    ):
        if _parse_bool_env(params.get("protenix_use_template"), default=False):
            return None
        if _parse_bool_env(params.get("protenix_anchor_target"), default=False):
            return None
        if str(params.get("protenix_msa_backend") or "").strip().lower() == "esm":
            return None
        mver = str(params.get("protenix_model_weights") or params.get("model_name") or "protenix-v2").strip().lower()
        if mver not in {"protenix-v2", "protenix_v2", "protenix2"}:
            return None
        family = "protenix2"
        bundle_id = "af3am-protenix2"
        model_flag_key = "use_colabfold_cuda_protenix"

    elif model_id in {"boltz2", "boltz", "predict_target_complex"} or (
        model_id in {"structure_prediction", "complex_prediction"}
        and str(params.get("model") or params.get("predictor") or params.get("structure_model") or "").strip().lower() in {"boltz", "boltz2"}
    ):
        if _parse_bool_env(params.get("boltz_predict_affinity") or params.get("predict_affinity"), default=False):
            return None
        if _parse_bool_env(params.get("use_potentials") or params.get("boltz_use_potentials"), default=False):
            return None
        if params.get("constraints") or params.get("pocket_constraints") or params.get("contact_constraints"):
            return None
        family = "boltz2"
        bundle_id = "af3am-boltz2"
        model_flag_key = "use_colabfold_cuda_boltz2"

    elif model_id in {"esmfold2", "ef2"} or (
        model_id in {"structure_prediction", "complex_prediction"}
        and str(params.get("model") or params.get("predictor") or params.get("structure_model") or "").strip().lower() in {"esmfold2", "ef2"}
    ):
        variant = str(params.get("esmfold2_model_variant") or params.get("model_variant") or "fast").strip().lower()
        model_path = str(params.get("esmfold2_model_id_or_path") or params.get("model_id_or_path") or "").strip().lower()
        if variant == "full" or model_path in {"biohub/esmfold2.1", "ef2.1"}:
            bundle_id = "af3am-esmfold2_1+af3am-esmc"
        else:
            bundle_id = "af3am-esmfold2_1_fast+af3am-esmc"
        family = "ef2"
        model_flag_key = "use_colabfold_cuda_esmfold2"

    elif model_id in {"bioemu2"} or (
        model_id == "conformational_mapping"
        and str(params.get("model") or params.get("cm_model") or mode or "").strip().lower() in {"bioemu2", "bioemu-2", "equilibrium", "propagation", ""}
        and str(params.get("model") or params.get("cm_model") or "").strip().lower() not in {"confornets", "protenix", "opendde"}
    ):
        if model_id == "conformational_mapping":
            cm_model = str(params.get("model") or params.get("cm_model") or params.get("conformational_model") or "").strip().lower()
            if cm_model and "bioemu" not in cm_model:
                return None
        family = "bioemu2"
        bundle_id = "af3am-bioemu2"
        model_flag_key = "use_colabfold_cuda_bioemu2"

    elif model_id in {"opendde", "opendde_v2"}:
        ckpt = str(params.get("opendde_checkpoint") or params.get("checkpoint") or "opendde_v2").strip().lower()
        if "v1" in ckpt or "abag" in ckpt:
            return None
        if _parse_bool_env(params.get("opendde_use_template") or params.get("use_template"), default=False):
            return None
        if _parse_bool_env(params.get("opendde_use_rna_msa") or params.get("use_rna_msa"), default=False):
            return None
        family = "opendde_v2"
        bundle_id = "af3am-opendde_v2"
        model_flag_key = "use_colabfold_cuda_opendde"

    else:
        return None

    if model_flag_key and model_flag_key in params:
        if not _parse_bool_env(params.get(model_flag_key), default=True):
            return None

    no_fp8 = _parse_bool_env(params.get("no_fp8") or params.get("cf_no_fp8"), default=False)
    eff_gpu = gpu_id if gpu_id is not None else _get_field(job, "assigned_gpu")
    if eff_gpu is None:
        eff_gpu = "0"
    try:
        return ResidentServerSpec(
            family=family,
            weights_bundle_id=bundle_id,
            container_digest=container_digest,
            gpu_id=str(eff_gpu),
            slot_index=slot_index,
            no_fp8=no_fp8,
        )
    except ValueError:
        return None


def _coerce_model_identity(
    model_spec: ResidentServerSpec | Mapping[str, Any] | tuple[str, str] | tuple[str, str, bool],
) -> tuple[str, str, bool | None]:
    if isinstance(model_spec, ResidentServerSpec):
        return (model_spec.family, model_spec.weights_bundle_id, model_spec.no_fp8)
    if isinstance(model_spec, tuple):
        if len(model_spec) == 2:
            fam = normalize_cf_family(model_spec[0])
            return (fam, normalize_weights_bundle_id(model_spec[1], family=fam), None)
        if len(model_spec) >= 3:
            fam = normalize_cf_family(model_spec[0])
            return (fam, normalize_weights_bundle_id(model_spec[1], family=fam), bool(model_spec[2]))
    if isinstance(model_spec, Mapping):
        fam = normalize_cf_family(model_spec.get("family"))
        bundle = normalize_weights_bundle_id(
            model_spec.get("weights_bundle_id") or model_spec.get("bundle_id") or model_spec.get("bundle"),
            family=fam,
        )
        no_fp8_val = model_spec.get("no_fp8")
        return (fam, bundle, bool(no_fp8_val) if no_fp8_val is not None else None)
    raise TypeError(f"Unsupported model_spec type: {type(model_spec).__name__}")


def _job_eligible_for_target(job: Any, target_id: str | None) -> bool:
    norm_target = str(target_id or "").strip()
    is_local = norm_target in {"", "local"}
    job_tid = str(_get_field(job, "execution_target_id") or "").strip()
    if is_local:
        return job_tid in {"", "local", "pool:any_worker"}
    return job_tid in {norm_target, "pool:any_remote", "pool:any_worker"}


def _job_is_queued_ready(job: Any) -> bool:
    if bool(_get_field(job, "paused", False)):
        return False
    qstatus = str(_get_field(job, "queue_status") or "queued").strip().lower()
    if qstatus not in {"queued", "ready", "pending"}:
        return False
    status = str(_get_field(job, "status") or "queued").strip().lower()
    if status in {"cancelled", "canceled", "failed", "completed", "succeeded"}:
        return False
    return True


def should_retain_resident_model(
    target_id: str | None,
    model_spec: ResidentServerSpec | Mapping[str, Any] | tuple[str, str] | tuple[str, str, bool],
    queued_jobs: Sequence[Any],
    *,
    exclude_job_id: str | None = None,
) -> bool:
    """Return True iff >= 1 other queued/ready job on `target_id` requests the same model & weights."""
    try:
        want_family, want_bundle, want_no_fp8 = _coerce_model_identity(model_spec)
    except (ValueError, TypeError):
        return False

    excl = str(exclude_job_id) if exclude_job_id is not None else None
    for qjob in queued_jobs:
        qid = _get_field(qjob, "id")
        if excl is not None and qid is not None and str(qid) == excl:
            continue
        if not _job_is_queued_ready(qjob):
            continue
        if not _job_eligible_for_target(qjob, target_id):
            continue
        qspec = extract_job_resident_model_spec(qjob)
        if qspec is None:
            continue
        if qspec.family != want_family:
            continue
        if qspec.weights_bundle_id != want_bundle:
            continue
        if want_no_fp8 is not None and qspec.no_fp8 != want_no_fp8:
            continue
        return True
    return False


def plan_resident_pool_action(
    *,
    target_id: str | None,
    gpu_id: str | int,
    incoming_job: Any | None,
    queued_jobs: Sequence[Any],
    active_servers: Sequence[Mapping[str, Any]],
    active_jobs_on_gpu: Sequence[Any] = (),
    container_digest: str = "colabfold_cuda",
    idle_ttl_seconds: float = DEFAULT_IDLE_TTL_SECONDS,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Pure queue-aware decision planner for one `(target_id, gpu_id)` slot.

    Returns a structured dict:
      - `action`: `"reuse" | "ensure" | "evict" | "keep" | "none"`
      - `use_resident`: bool (whether `incoming_job` should attach to a resident server)
      - `desired_spec`: `ResidentServerSpec | None`
      - `evict_pool_keys`: list[str] (pool keys to evict IMMEDIATELY)
      - `evict_reason`: str | None
      - `retain_after`: bool
    """
    norm_gpu = normalize_single_gpu_id(gpu_id)
    now = time.time() if now_epoch is None else float(now_epoch)

    gpu_servers: list[dict[str, Any]] = []
    for srv in active_servers:
        if not srv.get("alive", True):
            continue
        spec_dict = srv.get("spec") if isinstance(srv.get("spec"), Mapping) else {}
        if str(spec_dict.get("gpu_id") or "") == norm_gpu:
            gpu_servers.append(dict(srv))

    if incoming_job is not None:
        incoming_id = _get_field(incoming_job, "id")
        incoming_spec = extract_job_resident_model_spec(
            incoming_job,
            gpu_id=norm_gpu,
            container_digest=container_digest,
        )
        if incoming_spec is None:
            # Non-CF model or multi-GPU job needs this GPU -> evict all resident servers on this GPU immediately!
            evict_keys = [str(s["pool_key"]) for s in gpu_servers if s.get("pool_key")]
            return {
                "action": "evict" if evict_keys else "none",
                "use_resident": False,
                "desired_spec": None,
                "evict_pool_keys": evict_keys,
                "evict_reason": "different_model_needs_gpu" if evict_keys else None,
                "retain_after": False,
            }

        desired_key = incoming_spec.pool_key()
        matching = [s for s in gpu_servers if str(s.get("pool_key") or "") == desired_key]
        incompatible = [str(s["pool_key"]) for s in gpu_servers if str(s.get("pool_key") or "") != desired_key]
        more_same_queued = should_retain_resident_model(
            target_id,
            incoming_spec,
            queued_jobs,
            exclude_job_id=str(incoming_id) if incoming_id is not None else None,
        )
        if matching:
            return {
                "action": "reuse",
                "use_resident": True,
                "desired_spec": incoming_spec,
                "evict_pool_keys": incompatible,
                "evict_reason": "model_switch" if incompatible else None,
                "retain_after": more_same_queued,
            }
        if more_same_queued:
            return {
                "action": "ensure",
                "use_resident": True,
                "desired_spec": incoming_spec,
                "evict_pool_keys": incompatible,
                "evict_reason": "model_switch" if incompatible else None,
                "retain_after": True,
            }
        return {
            "action": "evict" if incompatible else "none",
            "use_resident": False,
            "desired_spec": None,
            "evict_pool_keys": incompatible,
            "evict_reason": "model_switch" if incompatible else None,
            "retain_after": False,
        }

    # Periodic / idle sweep mode (no incoming launch)
    if not gpu_servers:
        return {
            "action": "none",
            "use_resident": False,
            "desired_spec": None,
            "evict_pool_keys": [],
            "evict_reason": None,
            "retain_after": False,
        }

    if active_jobs_on_gpu:
        return {
            "action": "keep",
            "use_resident": False,
            "desired_spec": None,
            "evict_pool_keys": [],
            "evict_reason": None,
            "retain_after": True,
        }

    eligible_queued = [q for q in queued_jobs if _job_is_queued_ready(q) and _job_eligible_for_target(q, target_id)]
    evict_keys: list[str] = []
    evict_reason: str | None = None
    for srv in gpu_servers:
        key = str(srv.get("pool_key") or "")
        if int(srv.get("active_jobs") or 0) > 0:
            continue
        spec_dict = srv.get("spec") if isinstance(srv.get("spec"), Mapping) else {}
        if should_retain_resident_model(target_id, spec_dict, eligible_queued):
            continue
        if eligible_queued:
            # Another model is queued for this target while no same-model jobs remain -> evict immediately!
            evict_keys.append(key)
            evict_reason = evict_reason or "different_model_queued"
            continue
        # Queue is empty -> respect short idle grace window.
        last_act = float(srv.get("last_activity_epoch") or 0.0)
        lease_exp = float(srv.get("lease_expires_at") or 0.0)
        srv_ttl = float(srv.get("idle_ttl_seconds") or idle_ttl_seconds)
        effective_exp = max(lease_exp, last_act + srv_ttl) if last_act > 0 else lease_exp
        if now >= effective_exp or (last_act > 0 and (now - last_act) >= idle_ttl_seconds):
            evict_keys.append(key)
            evict_reason = evict_reason or "idle_grace_expired"

    return {
        "action": "evict" if evict_keys else "keep",
        "use_resident": False,
        "desired_spec": None,
        "evict_pool_keys": evict_keys,
        "evict_reason": evict_reason,
        "retain_after": not bool(evict_keys),
    }


# ---------------------------------------------------------------------------
# Server command builder for colabfold-cuda containers (Apptainer & udocker)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CfNativeInvocation:
    """Unified invocation specification shared across direct, batch-local serve, and resident paths (R1.06)."""

    family: str
    binary: str
    server_base_args: tuple[str, ...]
    item_flags: tuple[str, ...] = ()
    gpu_count: int = 1
    no_fp8: bool = False
    weights_bundle_id: str = ""
    sharding_flags: tuple[str, ...] = ()

    def build_direct_cmd(self, featurised_dir: Path | str) -> list[str]:
        """Build direct single-process native CLI command (supports 1 GPU or multi-GPU sharding)."""
        base_set = set(self.server_base_args)
        dedup_item = [f for f in self.item_flags if f not in base_set]
        return [self.binary, str(featurised_dir), *self.server_base_args, *self.sharding_flags, *dedup_item]

    def build_serve_server_cmd(self, serve_dir: Path | str) -> list[str]:
        """Build single-GPU `--serve=<serve_dir>` command shared by batch-local and cross-job resident servers."""
        if isinstance(self.gpu_count, bool) or int(self.gpu_count) != 1 or self.sharding_flags:
            raise ValueError(
                f"colabfold-cuda --serve mode requires single-GPU execution (gpu_count=1); got {self.gpu_count!r}"
            )
        return [self.binary, "-", *self.server_base_args, f"--serve={serve_dir}"]

    def build_serve_job_flags(self) -> list[str]:
        """Build per-item flag lines for a `--serve` `.job` file."""
        return list(self.item_flags)

    def to_dict(self) -> dict[str, Any]:
        return {
            "family": self.family,
            "binary": self.binary,
            "server_base_args": list(self.server_base_args),
            "item_flags": list(self.item_flags),
            "gpu_count": self.gpu_count,
            "no_fp8": self.no_fp8,
            "weights_bundle_id": self.weights_bundle_id,
            "sharding_flags": list(self.sharding_flags),
        }


def build_cf_native_invocation(
    *,
    family: str,
    binary: str | None = None,
    bundle: Path | str | None = None,
    fold_bundle: Path | str | None = None,
    esmc_bundle: Path | str | None = None,
    weights_dir: Path | str | None = None,
    weights_mount: str | None = None,
    weights_bundle_id: str | None = None,
    no_fp8: bool = False,
    gpu_count: int = 1,
    item_flags: Sequence[str] = (),
    update: str = "exponential",
    schedule: str = "geometric",
) -> CfNativeInvocation:
    """Single authoritative invocation builder for direct native, batch-local serve, and cross-job resident paths."""
    norm_fam = normalize_cf_family(family)
    if isinstance(gpu_count, bool) or int(gpu_count) < 1:
        raise ValueError(f"gpu_count must be >= 1; got {gpu_count!r}")
    gpus = int(gpu_count)
    if norm_fam == "opendde_v2" and gpus > 1:
        raise ValueError("opendde_v2 on colabfold-cuda is single-GPU only; multi-GPU CP routes to opendde.sif")

    wroot = weights_mount.rstrip("/") if weights_mount else None
    norm_bundle = normalize_weights_bundle_id(
        weights_bundle_id if weights_bundle_id is not None else (bundle or fold_bundle or weights_dir),
        family=norm_fam,
    )
    sharding = (f"--gpus={gpus}",) if gpus > 1 else ()
    clean_item_flags = tuple(str(tok).strip() for tok in item_flags if str(tok).strip())

    if norm_fam in {"protenix2", "opendde_v2"}:
        eff_bin = str(binary or "cf-af3")
        bundle_arg = str(bundle) if bundle is not None else f"{wroot or '/cf_weights'}/{norm_bundle}"
        base_args = [
            f"--bundle={bundle_arg}",
            f"--family={norm_fam}",
            "--fold",
            "--fast",
            f"--update={update}",
            f"--schedule={schedule}",
        ]
        if no_fp8:
            base_args.append("--no-fp8")
        return CfNativeInvocation(
            family=norm_fam,
            binary=eff_bin,
            server_base_args=tuple(base_args),
            item_flags=clean_item_flags,
            gpu_count=gpus,
            no_fp8=bool(no_fp8),
            weights_bundle_id=norm_bundle,
            sharding_flags=sharding,
        )

    if norm_fam == "boltz2":
        eff_bin = str(binary or "cf-af3")
        bundle_arg = str(bundle) if bundle is not None else f"{wroot or '/cf_weights'}/{norm_bundle}"
        base_args = [
            f"--bundle={bundle_arg}",
            "--family=boltz2",
            "--fold",
            "--fast",
            "--msa-draw=pass",
        ]
        if no_fp8:
            base_args.append("--no-fp8")
        return CfNativeInvocation(
            family=norm_fam,
            binary=eff_bin,
            server_base_args=tuple(base_args),
            item_flags=clean_item_flags,
            gpu_count=gpus,
            no_fp8=bool(no_fp8),
            weights_bundle_id=norm_bundle,
            sharding_flags=sharding,
        )

    if norm_fam == "ef2":
        eff_bin = str(binary or "cf-ef2")
        if fold_bundle is not None and esmc_bundle is not None:
            fold_arg = str(fold_bundle)
            esmc_arg = str(esmc_bundle)
            eff_bundle_id = f"{Path(fold_arg).name}+{Path(esmc_arg).name}"
        else:
            if "+" in norm_bundle:
                fold_name, esmc_name = norm_bundle.split("+", 1)
            else:
                fold_name, esmc_name = norm_bundle, "af3am-esmc"
            mount_base = wroot or "/cf_weights"
            fold_arg = f"{mount_base}/{fold_name}"
            esmc_arg = f"{mount_base}/{esmc_name}"
            eff_bundle_id = f"{fold_name}+{esmc_name}"
        base_args = [
            f"--fold-bundle={fold_arg}",
            f"--esmc-bundle={esmc_arg}",
        ]
        if no_fp8:
            base_args.append("--no-fp8")
        return CfNativeInvocation(
            family=norm_fam,
            binary=eff_bin,
            server_base_args=tuple(base_args),
            item_flags=clean_item_flags,
            gpu_count=gpus,
            no_fp8=bool(no_fp8),
            weights_bundle_id=eff_bundle_id,
            sharding_flags=sharding,
        )

    if norm_fam == "bioemu2":
        eff_bin = str(binary or "cf-bioemu2")
        weights_arg = str(weights_dir) if weights_dir is not None else f"{wroot or '/cf_weights'}/{norm_bundle}"
        return CfNativeInvocation(
            family=norm_fam,
            binary=eff_bin,
            server_base_args=(f"--weights={weights_arg}",),
            item_flags=clean_item_flags,
            gpu_count=gpus,
            no_fp8=False,
            weights_bundle_id=norm_bundle,
            sharding_flags=sharding,
        )

    raise ValueError(f"Unsupported family: {norm_fam!r}")


def build_cf_serve_inner_cmd(
    *,
    family: str,
    weights_bundle_id: str,
    serve_dir: str,
    weights_mount: str = "/cf_weights",
    no_fp8: bool = False,
) -> list[str]:
    """Build the untouched in-container `cf-* --serve=<serve_dir>` command via the unified builder."""
    return build_cf_native_invocation(
        family=family,
        weights_mount=weights_mount,
        weights_bundle_id=weights_bundle_id,
        no_fp8=no_fp8,
        gpu_count=1,
    ).build_serve_server_cmd(serve_dir)


def build_container_resident_server_cmd(
    *,
    container_executable: str,
    container_image: str | Path,
    family: str,
    weights_bundle_id: str,
    weights_root: str | Path,
    pool_root: str | Path,
    container_pool_root: str | Path | None = None,
    serve_dir: str,
    gpu_id: str | int,
    no_fp8: bool = False,
    jit_cache_root: str | Path | None = None,
    protenix_weights_root: str | Path | None = None,
) -> list[str]:
    """Wrap `cf-* --serve` in `apptainer exec` or `bms-container exec` with `:ro` weights."""
    norm_gpu = normalize_single_gpu_id(gpu_id)
    host_pool = str(Path(pool_root).expanduser().resolve())
    guest_pool = str(container_pool_root) if container_pool_root else host_pool
    binds = [
        f"{host_pool}:{guest_pool}:rw",
        f"{Path(weights_root).expanduser().resolve()}:/cf_weights:ro",
    ]
    if jit_cache_root and Path(jit_cache_root).exists():
        binds.append(f"{Path(jit_cache_root).expanduser().resolve()}:/cache/jit:rw")
    if protenix_weights_root and Path(protenix_weights_root).exists():
        binds.append(f"{Path(protenix_weights_root).expanduser().resolve()}:/protenix_weights:ro")

    inner = build_cf_serve_inner_cmd(
        family=family,
        weights_bundle_id=weights_bundle_id,
        serve_dir=serve_dir,
        weights_mount="/cf_weights",
        no_fp8=no_fp8,
    )
    cmd = [
        str(container_executable),
        "exec",
        "--nv",
        "--env",
        "CUDA_DEVICE_ORDER=PCI_BUS_ID",
        "--env",
        f"CUDA_VISIBLE_DEVICES={norm_gpu}",
        "--env",
        "CUDA_MODULE_LOADING=LAZY",
    ]
    if jit_cache_root and Path(jit_cache_root).exists():
        cmd.extend(["--env", "CUDA_CACHE_PATH=/cache/jit/nv_compute_cache"])
    for b in binds:
        cmd.extend(["--bind", b])
    cmd.append(str(container_image))
    cmd.extend(inner)
    return cmd


# ---------------------------------------------------------------------------
# Detached idle watchdog entrypoint
# ---------------------------------------------------------------------------

def _run_watchdog(pool_root: Path, pool_key: str, *, poll_interval: float = 2.0) -> int:
    root = pool_root.expanduser().resolve()
    server_dir = root / pool_key
    sp = _state_path(server_dir)
    step = max(0.2, float(poll_interval))

    while True:
        state = _read_json(sp)
        if not state:
            return 0
        # If another watchdog superseded us, exit quietly.
        wd_pid = state.get("watchdog_pid")
        if isinstance(wd_pid, int) and wd_pid > 0 and wd_pid != os.getpid():
            return 0
        if not _state_is_alive(state, server_dir=server_dir):
            evict_server(root, pool_key, timeout_seconds=2.0, reason="watchdog_dead_cleanup")
            return 0
        spool_dir = Path(str(state.get("spool_dir") or (server_dir / "spool")))
        now = time.time()
        if count_active_spool_jobs(spool_dir) > 0:
            _write_activity_marker(spool_dir, now)
        else:
            last_act = _read_last_activity_epoch(state, spool_dir)
            lease_exp = float(state.get("lease_expires_at") or 0.0)
            idle_ttl = float(state.get("idle_ttl_seconds") or DEFAULT_IDLE_TTL_SECONDS)
            effective_exp = max(lease_exp, last_act + idle_ttl) if last_act > 0 else lease_exp
            if now >= effective_exp:
                evict_server(root, pool_key, timeout_seconds=DEFAULT_EVICT_TIMEOUT_SECONDS, reason="watchdog_idle_expired")
                return 0
        time.sleep(step)


def _cli_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resident colabfold-cuda --serve pool helper.")
    parser.add_argument("--watchdog", action="store_true", help="Run detached idle watchdog for one server.")
    parser.add_argument("--pool-root", type=Path, required=True)
    parser.add_argument("--pool-key", type=str, default=None)
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--evict-idle", action="store_true")
    parser.add_argument("--evict-all", action="store_true")
    args = parser.parse_args(argv)

    if args.watchdog:
        if not args.pool_key:
            raise SystemExit("--watchdog requires --pool-key")
        return _run_watchdog(args.pool_root, args.pool_key, poll_interval=args.poll_interval)
    if args.list:
        print(json.dumps(list_servers(args.pool_root), indent=2, sort_keys=True))
        return 0
    if args.evict_idle:
        print(json.dumps(evict_idle(args.pool_root), indent=2, sort_keys=True))
        return 0
    if args.evict_all:
        print(json.dumps(evict_all(args.pool_root), indent=2, sort_keys=True))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
