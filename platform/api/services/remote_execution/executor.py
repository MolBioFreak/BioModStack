"""Remote attempt staging, durable control, collection, and local finalization."""
from __future__ import annotations
from dataclasses import replace as _replace_dc

import asyncio
import fcntl
import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database import ExecutionTarget, Job, async_session
from paths import get_data_root
from schemas import JobStatus
from services.execution_ownership import release_scheduler_gpu_assignment
from services import stage_reporting
from services.async_runtime import join_mutation as _join_mutation, joined_thread as _joined_thread

from .bundle import (
    PreparedRemoteBundle,
    RemoteBundleError,
    TransferPlan,
    prepare_remote_bundle,
    resolve_job_result_contract,
)
from .contracts import RemoteAttemptStatus, RemoteResultManifest
from .targets import ExecutionTargetError, get_compact_target, get_ready_target


async def _get_compact_target_or_none(session: AsyncSession, execution_target_id: str):
    try:
        return await get_compact_target(session, str(execution_target_id))
    except ExecutionTargetError:
        return None
from .claims import job_has_claim, shared_assignment, target_claim_authority, job_claim_authority
import io
import stat
import tarfile
from . import transport as _transport
from .transport import (
    RemoteConnection,
    RemoteTransportError,
    rsync_selected_from_remote,
    rsync_to_remote,
    run_remote,
)

REMOTE_RUN_PREFIX = "remote:"
TERMINAL_REMOTE_STATES = frozenset({"cancelled", "succeeded", "failed", "lost"})
MAX_RESULT_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_RESULT_ARTIFACTS = 100_000
DEFAULT_MAX_RESULT_BYTES = 1024 * 1024 * 1024 * 1024
RESULT_DISK_RESERVE_BYTES = 10 * 1024 * 1024 * 1024

_logger = logging.getLogger(__name__)
# Controller-side registry of live remote resident `cf-* --serve` daemons keyed by
# `(str(target_id), str(gpu_id))`. Keeps idle/unrelated targets at zero SSH overhead
# while worker-side detached watchdogs guarantee self-eviction even across restarts.
_ACTIVE_REMOTE_RESIDENT_POOLS: dict[tuple[str, str], dict[str, Any]] = {}
_ACTIVE_REMOTE_RESIDENT_SLOTS: dict[tuple[str, str, int], dict[str, Any]] = {}
_MAX_REMOTE_RESIDENT_SLOTS_PER_GPU = 6


def get_tracked_remote_resident_pools() -> dict[tuple[str, str], dict[str, Any]]:
    return {k: dict(v) for k, v in _ACTIVE_REMOTE_RESIDENT_POOLS.items()}


def clear_tracked_remote_resident_pools() -> None:
    _ACTIVE_REMOTE_RESIDENT_POOLS.clear()
    _ACTIVE_REMOTE_RESIDENT_SLOTS.clear()


def _resident_worker_argv(
    connection: RemoteConnection,
    command: str,
    *extra: str,
) -> list[str]:
    return [
        connection.runtime_binding["paths"]["python"] if connection.runtime_binding else "python3",
        "-B",
        _worker_path(connection),
        command,
        *extra,
    ]


def _parse_json_last_line(stdout: str) -> dict[str, Any]:
    lines = [ln for ln in (stdout or "").splitlines() if ln.strip()]
    if not lines:
        return {}
    parsed = json.loads(lines[-1])
    return parsed if isinstance(parsed, dict) else {}


def _import_cf_resident_pool():
    import sys
    from paths import get_code_root
    lib_dir = str((get_code_root() / "scripts" / "lib").resolve())
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    import cf_resident_pool  # type: ignore[import-not-found]
    return cf_resident_pool


async def query_remote_resident_servers(
    connection: RemoteConnection,
    target: Any,
    *,
    source_root: str | None = None,
    prune_dead: bool = False,
) -> list[dict[str, Any]]:
    args = ["--remote-root", connection.remote_root]
    if source_root:
        args.extend(["--source-root", source_root])
    if prune_dead:
        args.append("--prune-dead")
    try:
        response = await run_remote(
            connection,
            _resident_worker_argv(connection, "resident-serve-status", *args),
            timeout=30,
        )
        payload = _parse_json_last_line(response.stdout)
        servers = payload.get("servers")
        return list(servers) if isinstance(servers, list) else []
    except Exception as exc:
        _logger.debug("[RESIDENT-SERVE] Status probe failed on %s: %s", getattr(target, "id", "?"), exc)
        return []


async def ensure_remote_resident_server(
    connection: RemoteConnection,
    target: Any,
    *,
    spec_dict: dict[str, Any],
    container_image: str,
    weights_root: str,
    jit_cache_root: str | None = None,
    protenix_weights_root: str | None = None,
    source_root: str | None = None,
    idle_ttl_seconds: float | None = None,
    startup_timeout: float = 180.0,
) -> dict[str, Any] | None:
    """Best-effort ensure a resident `cf-* --serve` daemon on `target`; returns None on failure."""
    pool_mod = _import_cf_resident_pool()
    if not pool_mod.is_resident_serve_enabled():
        return None
    eff_ttl = pool_mod.default_idle_ttl_seconds() if idle_ttl_seconds is None else float(idle_ttl_seconds)
    gpu_id = str(spec_dict["gpu_id"])
    binding_env = (connection.runtime_binding or {}).get("environment") or {}
    binding_paths = (connection.runtime_binding or {}).get("paths") or {}

    args = [
        "--remote-root", connection.remote_root,
        "--family", str(spec_dict["family"]),
        "--weights-bundle-id", str(spec_dict["weights_bundle_id"]),
        "--container-digest", str(spec_dict["container_digest"]),
        "--gpu-id", gpu_id,
        "--slot-index", str(int(spec_dict.get("slot_index", 0))),
        "--container-image", str(container_image),
        "--weights-root", str(weights_root),
        "--idle-ttl-seconds", f"{eff_ttl:.1f}",
        "--startup-timeout", f"{float(startup_timeout):.1f}",
    ]
    if spec_dict.get("no_fp8"):
        args.append("--no-fp8")
    if jit_cache_root:
        args.extend(["--jit-cache-root", str(jit_cache_root)])
    if protenix_weights_root:
        args.extend(["--protenix-weights-root", str(protenix_weights_root)])
    if source_root:
        args.extend(["--source-root", str(source_root)])
    backend = str(binding_env.get("BMS_CONTAINER_BACKEND") or "").strip()
    if backend:
        args.extend(["--container-backend", backend])
    container_exe = str(binding_env.get("BMS_CONTAINER_EXECUTABLE") or binding_paths.get("container") or "").strip()
    if container_exe:
        args.extend(["--container-executable", container_exe])
    if backend == "udocker":
        args.extend(["--runtime-image-store", f"{connection.remote_root}/cache/runtime-images"])
        args.extend(["--container-work-root", f"{connection.remote_root}/resident-serve/container-work"])
        udocker_bin = str(binding_env.get("BMS_UDOCKER") or "").strip()
        if udocker_bin:
            args.extend(["--udocker-bin", udocker_bin])

    env_vars: dict[str, str] = {}
    for _ek in (
        "BMS_CONTAINER_BACKEND",
        "BMS_SHARED_WEIGHTS_MODE",
        "BMS_RUNTIME_IMAGE_STORE",
        "BMS_CONTAINER_EXECUTABLE",
        "BMS_UDOCKER",
        "UDOCKER_BIN",
        "UDOCKER_LIB",
        "UDOCKER_DIR",
        "UDOCKER_EXECUTION_MODE",
        "PYTHONNOUSERSITE",
    ):
        _ev = str(binding_env.get(_ek) or "").strip()
        if _ev:
            env_vars[_ek] = _ev
    if env_vars:
        env_vars.setdefault("BMS_REMOTE_ROOT", connection.remote_root)
    ensure_argv = _resident_worker_argv(connection, "resident-serve-ensure", *args)
    if env_vars:
        ensure_argv = ["env", *(f"{k}={v}" for k, v in env_vars.items()), *ensure_argv]

    try:
        response = await run_remote(
            connection,
            ensure_argv,
            timeout=max(60, int(startup_timeout) + 30),
        )
        state = _parse_json_last_line(response.stdout)
        if not state or not state.get("pool_key"):
            return None
        tid = str(getattr(target, "id", ""))
        slot_idx = int(spec_dict.get("slot_index", 0))
        tracked_rec = {
            "target_id": tid,
            "gpu_id": gpu_id,
            "slot_index": slot_idx,
            "pool_key": str(state["pool_key"]),
            "spec": dict(state.get("spec") or spec_dict),
            "family": str(spec_dict["family"]),
            "weights_bundle_id": str(spec_dict["weights_bundle_id"]),
            "no_fp8": bool(spec_dict.get("no_fp8", False)),
            "container_digest": str(spec_dict["container_digest"]),
            "spool_dir": str(state.get("spool_dir") or ""),
            "pool_root": str(state.get("pool_root") or f"{connection.remote_root}/resident-serve"),
            "last_activity_epoch": float(state.get("last_activity_epoch") or time.time()),
            "lease_expires_at": float(state.get("lease_expires_at") or (time.time() + eff_ttl)),
            "idle_ttl_seconds": eff_ttl,
            "alive": True,
        }
        _ACTIVE_REMOTE_RESIDENT_SLOTS[(tid, gpu_id, slot_idx)] = tracked_rec
        if slot_idx == 0 or (tid, gpu_id) not in _ACTIVE_REMOTE_RESIDENT_POOLS:
            _ACTIVE_REMOTE_RESIDENT_POOLS[(tid, gpu_id)] = tracked_rec
        _logger.info(
            "[RESIDENT-SERVE] Ready %s slot=%d on %s GPU %s (pool_key=%s reused=%s load_ms=%.0f)",
            spec_dict.get("family"),
            slot_idx,
            tid,
            gpu_id,
            state.get("pool_key"),
            bool(state.get("reused")),
            float(state.get("load_ms") or 0.0),
        )
        return state
    except Exception as exc:
        _logger.warning(
            "[RESIDENT-SERVE] Failed to ensure resident %s on target %s GPU %s (falling back cleanly): %s",
            spec_dict.get("family"),
            getattr(target, "id", "?"),
            gpu_id,
            exc,
        )
        return None


async def evict_remote_resident_servers(
    connection: RemoteConnection,
    target: Any,
    *,
    gpu_id: str | None = None,
    pool_key: str | None = None,
    keep_pool_key: str | None = None,
    idle_only: bool = False,
    idle_seconds: float | None = None,
    evict_all: bool = False,
    reason: str = "evicted",
    source_root: str | None = None,
) -> list[dict[str, Any]]:
    """Best-effort evict resident `cf-* --serve` server(s) on a remote target."""
    args = ["--remote-root", connection.remote_root, "--reason", str(reason)]
    if pool_key:
        args.extend(["--pool-key", str(pool_key)])
    if gpu_id is not None:
        args.extend(["--gpu-id", str(gpu_id)])
    if keep_pool_key is not None:
        args.extend(["--keep-pool-key", str(keep_pool_key)])
    if idle_only:
        args.append("--idle-only")
        if idle_seconds is not None:
            args.extend(["--idle-seconds", f"{float(idle_seconds):.1f}"])
    if evict_all:
        args.append("--all")
    if source_root:
        args.extend(["--source-root", str(source_root)])

    evicted: list[dict[str, Any]] = []
    try:
        response = await run_remote(
            connection,
            _resident_worker_argv(connection, "resident-serve-evict", *args),
            timeout=45,
        )
        payload = _parse_json_last_line(response.stdout)
        raw = payload.get("evicted")
        if isinstance(raw, list):
            evicted = list(raw)
    except Exception as exc:
        _logger.warning(
            "[RESIDENT-SERVE] Eviction warning on target %s (%s): %s",
            getattr(target, "id", "?"),
            reason,
            exc,
        )

    tid = str(getattr(target, "id", ""))
    evicted_keys = {str(item.get("pool_key") or "") for item in evicted if item.get("evicted")}
    for sk, srec in list(_ACTIVE_REMOTE_RESIDENT_SLOTS.items()):
        s_tid, s_gpu, _s_slot = sk
        if s_tid != tid:
            continue
        if pool_key and srec.get("pool_key") == pool_key:
            _ACTIVE_REMOTE_RESIDENT_SLOTS.pop(sk, None)
        elif srec.get("pool_key") in evicted_keys:
            _ACTIVE_REMOTE_RESIDENT_SLOTS.pop(sk, None)
        elif evict_all and (gpu_id is None or s_gpu == str(gpu_id)):
            _ACTIVE_REMOTE_RESIDENT_SLOTS.pop(sk, None)
        elif gpu_id is not None and s_gpu == str(gpu_id) and not idle_only:
            if keep_pool_key is None or srec.get("pool_key") != keep_pool_key:
                _ACTIVE_REMOTE_RESIDENT_SLOTS.pop(sk, None)
    for k, rec in list(_ACTIVE_REMOTE_RESIDENT_POOLS.items()):
        rec_tid, rec_gpu = k
        if rec_tid != tid:
            continue
        if pool_key and rec.get("pool_key") == pool_key:
            _ACTIVE_REMOTE_RESIDENT_POOLS.pop(k, None)
        elif rec.get("pool_key") in evicted_keys:
            _ACTIVE_REMOTE_RESIDENT_POOLS.pop(k, None)
        elif evict_all and (gpu_id is None or rec_gpu == str(gpu_id)):
            _ACTIVE_REMOTE_RESIDENT_POOLS.pop(k, None)
        elif gpu_id is not None and rec_gpu == str(gpu_id) and not idle_only:
            if keep_pool_key is None or rec.get("pool_key") != keep_pool_key:
                _ACTIVE_REMOTE_RESIDENT_POOLS.pop(k, None)
    return evicted


async def evict_target_resident_servers(
    target: Any,
    *,
    gpu_id: str | None = None,
    reason: str = "target_deactivated",
) -> list[dict[str, Any]]:
    """Evict resident servers on a remote target (e.g. target deactivation or shutdown)."""
    try:
        connection = RemoteConnection.from_target(target)
    except Exception:
        tid = str(getattr(target, "id", ""))
        for k in list(_ACTIVE_REMOTE_RESIDENT_POOLS):
            if k[0] == tid and (gpu_id is None or k[1] == str(gpu_id)):
                _ACTIVE_REMOTE_RESIDENT_POOLS.pop(k, None)
        return []
    return await evict_remote_resident_servers(
        connection,
        target,
        gpu_id=gpu_id,
        evict_all=(gpu_id is None),
        reason=reason,
    )


# An idle resident slot keeps the device pages of its last fold until it exits.
# Slots holding more than this while queued work waits on the target are recycled.
RESIDENT_RECLAIM_MIN_MB = 6500.0
# Idle in telemetry for this long (two 10 s samples) before reclaiming, so the
# handoff gap between a pipelined batch's folds is never mistaken for idleness.
RESIDENT_RECLAIM_CONFIRM_SECONDS = 15.0
RESIDENT_RECLAIM_MIN_INTERVAL_SECONDS = 20.0
_RESIDENT_RECLAIM_STATE: dict[str, dict[str, Any]] = {}


def idle_resident_slots_to_reclaim(
    telemetry: dict[str, Any],
    seen_idle: dict[str, tuple[Any, float]],
    now_epoch: float,
    *,
    min_mb: float = RESIDENT_RECLAIM_MIN_MB,
    confirm_seconds: float = RESIDENT_RECLAIM_CONFIRM_SECONDS,
) -> tuple[list[str], dict[str, tuple[Any, float]]]:
    """Pool keys of idle slots holding reclaimable VRAM, and the updated first-seen-idle map."""
    reclaim: list[str] = []
    still_idle: dict[str, tuple[Any, float]] = {}
    for row in telemetry.get("resident_gpu_processes") or []:
        if not isinstance(row, dict) or not isinstance(row.get("active_jobs"), int):
            continue
        key, pid = str(row.get("pool_key") or ""), row.get("pid")
        if not key or row["active_jobs"] != 0:
            continue
        previous = seen_idle.get(key)
        first_seen = previous[1] if previous and previous[0] == pid else now_epoch
        still_idle[key] = (pid, first_seen)
        if float(row.get("memory_used_mb") or 0) >= min_mb and now_epoch - first_seen >= confirm_seconds:
            reclaim.append(key)
    return reclaim, still_idle


async def reclaim_idle_resident_vram(
    session: AsyncSession,
    *,
    queued_jobs: list[Any],
    now_epoch: float | None = None,
) -> int:
    """Recycle idle resident slots that hold VRAM while queued jobs wait on that target.

    Reads only cached telemetry; SSH happens only when a slot is reclaimed. Runs
    whether or not this worker started the slots, so a restart cannot strand them.
    """
    from .targets import remote_target_telemetry

    waiting: dict[str, int] = {}
    for row in queued_jobs:
        tid = str((row.get("execution_target_id") if isinstance(row, dict) else getattr(row, "execution_target_id", None)) or "")
        if tid:
            waiting[tid] = waiting.get(tid, 0) + 1
    if not waiting:
        _RESIDENT_RECLAIM_STATE.clear()
        return 0
    targets = (await session.execute(select(ExecutionTarget).where(
        ExecutionTarget.id.in_(sorted(waiting)),
        ExecutionTarget.active.is_(True),
        ExecutionTarget.state == "ready",
    ))).scalars().all()
    await session.commit()  # never hold a read transaction across SSH
    now = time.time() if now_epoch is None else float(now_epoch)
    reclaimed = 0
    for target in targets:
        tid = str(target.id)
        try:
            telemetry = await remote_target_telemetry(target)
        except Exception:
            continue
        if not telemetry.get("available"):
            continue
        state = _RESIDENT_RECLAIM_STATE.setdefault(tid, {"seen_idle": {}, "last_reclaim": 0.0})
        keys, state["seen_idle"] = idle_resident_slots_to_reclaim(telemetry, state["seen_idle"], now)
        if not keys or now - float(state["last_reclaim"]) < RESIDENT_RECLAIM_MIN_INTERVAL_SECONDS:
            continue
        state["last_reclaim"] = now
        held = {str(r.get("pool_key")): int(float(r.get("memory_used_mb") or 0))
                for r in telemetry.get("resident_gpu_processes") or [] if isinstance(r, dict)}
        try:
            conn = RemoteConnection.from_target(target)
        except Exception as exc:
            _logger.warning("[RESIDENT-SERVE] Reclaim skipped on %s: %s", tid, exc)
            continue
        # Only the bloated idle slots: warm empty slots stay up for jobs still in MSA prep.
        evicted: list[dict[str, Any]] = []
        for key in keys:
            result = await evict_remote_resident_servers(conn, target, pool_key=key, reason="reclaim_idle_vram")
            evicted.extend(r for r in result if r.get("evicted"))
        reclaimed += len(evicted)
        _logger.info(
            "[RESIDENT-SERVE] Reclaimed idle VRAM on %s for %d queued job(s): held %s; evicted %s",
            tid, waiting.get(tid, 0), {k: held.get(k) for k in keys},
            [r.get("pool_key") for r in evicted],
        )
    return reclaimed


async def sweep_remote_resident_pools(
    session: AsyncSession,
    *,
    queued_jobs: list[Any] | None = None,
    now_epoch: float | None = None,
) -> int:
    """Queue-aware periodic sweep of tracked remote resident pools (zero SSH when none tracked)."""
    if not _ACTIVE_REMOTE_RESIDENT_POOLS:
        return 0
    pool_mod = _import_cf_resident_pool()
    now = time.time() if now_epoch is None else float(now_epoch)

    if queued_jobs is None:
        queued_jobs = [
            dict(r)
            for r in (
                await session.execute(
                    select(
                        Job.id,
                        Job.model_id,
                        Job.mode,
                        Job.params,
                        Job.execution_target_id,
                        Job.queue_status,
                        Job.status,
                        Job.paused,
                        Job.assigned_gpu,
                        Job.assigned_gpus,
                    ).where(Job.queue_status == "queued", Job.paused.is_(False))
                )
            ).mappings().all()
        ]

    evicted_count = 0
    tracked_snapshot = list(_ACTIVE_REMOTE_RESIDENT_POOLS.items())
    target_ids = sorted({tid for (tid, _gpu), _rec in tracked_snapshot})
    targets_by_id: dict[str, Any] = {}
    for tid in target_ids:
        row = await session.get(ExecutionTarget, tid)
        if row is not None:
            targets_by_id[tid] = row

    active_rows = (
        await session.execute(
            select(
                Job.id,
                Job.execution_target_id,
                Job.assigned_gpu,
                Job.assigned_gpus,
            ).where(
                Job.execution_target_id.in_(target_ids),
                Job.queue_status.in_(("running", "preparing", "cancelling", "canceling")),
            )
        )
    ).mappings().all()
    active_by_target_gpu: dict[tuple[str, str], list[Any]] = {}
    for rj in active_rows:
        rtid = str(rj["execution_target_id"] or "")
        rgpus = list(rj["assigned_gpus"]) if isinstance(rj["assigned_gpus"], (list, tuple)) and rj["assigned_gpus"] else (
            [rj["assigned_gpu"]] if rj["assigned_gpu"] is not None else []
        )
        for g in rgpus:
            active_by_target_gpu.setdefault((rtid, str(g)), []).append(dict(rj))

    # Close any open read transaction before SSH eviction work.
    await session.commit()

    for (tid, gpu_id), rec in tracked_snapshot:
        target_obj = targets_by_id.get(tid)
        if target_obj is None:
            _ACTIVE_REMOTE_RESIDENT_POOLS.pop((tid, gpu_id), None)
            continue
        if not bool(getattr(target_obj, "active", False)) or str(getattr(target_obj, "state", "")) != "ready":
            res = await evict_target_resident_servers(target_obj, gpu_id=gpu_id, reason="target_deactivated")
            evicted_count += sum(1 for r in res if r.get("evicted"))
            _ACTIVE_REMOTE_RESIDENT_POOLS.pop((tid, gpu_id), None)
            continue

        plan = pool_mod.plan_resident_pool_action(
            target_id=tid,
            gpu_id=gpu_id,
            incoming_job=None,
            queued_jobs=queued_jobs,
            active_servers=[rec],
            active_jobs_on_gpu=active_by_target_gpu.get((tid, gpu_id), ()),
            idle_ttl_seconds=float(rec.get("idle_ttl_seconds") or pool_mod.default_idle_ttl_seconds()),
            now_epoch=now,
        )
        if plan["action"] == "evict" and plan["evict_pool_keys"]:
            try:
                conn = RemoteConnection.from_target(target_obj)
            except Exception:
                _ACTIVE_REMOTE_RESIDENT_POOLS.pop((tid, gpu_id), None)
                continue
            res = await evict_remote_resident_servers(
                conn,
                target_obj,
                gpu_id=gpu_id,
                evict_all=True,
                reason=str(plan.get("evict_reason") or "idle_expired"),
            )
            evicted_count += sum(1 for r in res if r.get("evicted"))
    return evicted_count


async def _plan_remote_job_resident_request(
    session: AsyncSession,
    job: Job,
    target: ExecutionTarget,
    connection: RemoteConnection,
) -> dict[str, Any] | None:
    """Evict incompatible tracked servers on assigned GPUs and decide resident-serve request."""
    pool_mod = _import_cf_resident_pool()
    tid = str(target.id)
    raw_gpus = getattr(job, "assigned_gpus", None)
    if isinstance(raw_gpus, (list, tuple)) and raw_gpus:
        assigned_gpu_ids = [str(g) for g in raw_gpus]
    elif getattr(job, "assigned_gpu", None) is not None:
        assigned_gpu_ids = [str(job.assigned_gpu)]
    else:
        assigned_gpu_ids = []

    job_spec = (
        pool_mod.extract_job_resident_model_spec(job, gpu_id=assigned_gpu_ids[0])
        if len(assigned_gpu_ids) == 1
        else None
    )

    # 1. Immediately evict any tracked incompatible resident server on this job's GPU(s)
    # BEFORE resource admission or launch so 100% of VRAM is free for the incoming model.
    for gid in assigned_gpu_ids:
        tracked = _ACTIVE_REMOTE_RESIDENT_POOLS.get((tid, gid))
        if tracked is None:
            continue
        compatible = (
            job_spec is not None
            and pool_mod.is_resident_serve_enabled()
            and tracked.get("family") == job_spec.family
            and tracked.get("weights_bundle_id") == job_spec.weights_bundle_id
            and bool(tracked.get("no_fp8", False)) == bool(job_spec.no_fp8)
        )
        if not compatible:
            await session.commit()
            await evict_remote_resident_servers(
                connection,
                target,
                gpu_id=gid,
                reason="different_model_needs_gpu" if job_spec is None else "model_switch",
            )

    if not pool_mod.is_resident_serve_enabled() or job_spec is None or len(assigned_gpu_ids) != 1:
        return None

    gid = assigned_gpu_ids[0]
    tracked = _ACTIVE_REMOTE_RESIDENT_POOLS.get((tid, gid))
    if (
        tracked is not None
        and tracked.get("family") == job_spec.family
        and tracked.get("weights_bundle_id") == job_spec.weights_bundle_id
        and bool(tracked.get("no_fp8", False)) == bool(job_spec.no_fp8)
    ):
        return {
            "pool_root": f"{connection.remote_root}/resident-serve",
            "family": job_spec.family,
            "weights_bundle_id": job_spec.weights_bundle_id,
            "no_fp8": job_spec.no_fp8,
            "gpu_id": gid,
            "slot_index": 0,
        }

    queued_jobs = [
        dict(r)
        for r in (
            await session.execute(
                select(
                    Job.id,
                    Job.model_id,
                    Job.mode,
                    Job.params,
                    Job.execution_target_id,
                    Job.queue_status,
                    Job.status,
                    Job.paused,
                    Job.assigned_gpu,
                    Job.assigned_gpus,
                ).where(Job.queue_status == "queued", Job.paused.is_(False))
            )
        ).mappings().all()
    ]
    if pool_mod.should_retain_resident_model(
        tid,
        job_spec,
        queued_jobs,
        exclude_job_id=str(job.id),
    ):
        return {
            "pool_root": f"{connection.remote_root}/resident-serve",
            "family": job_spec.family,
            "weights_bundle_id": job_spec.weights_bundle_id,
            "no_fp8": job_spec.no_fp8,
            "gpu_id": gid,
            "slot_index": 0,
        }
    return None


class RemoteExecutionError(RuntimeError):
    pass


class RemoteRunnerIntegrityError(RemoteExecutionError):
    pass


class RemoteCollectionPending(RemoteExecutionError):
    pass


class RemoteStagingIncomplete(RemoteExecutionError):
    pass


def is_remote_run_id(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(REMOTE_RUN_PREFIX)


def _remote_attempt_id(run_id: str) -> str:
    value = str(run_id or "")
    if not is_remote_run_id(value):
        raise RemoteExecutionError("Run identity is not a remote attempt")
    attempt_id = value[len(REMOTE_RUN_PREFIX) :]
    if not attempt_id or "/" in attempt_id or ".." in attempt_id:
        raise RemoteExecutionError("Remote attempt identity is invalid")
    return attempt_id


def _worker_path(connection: RemoteConnection) -> str:
    if connection.runtime_binding:
        return connection.runtime_binding["paths"]["runner"]
    return f"{connection.remote_root}/runner/bms_remote_worker.py"


def _worker_argv(
    connection: RemoteConnection,
    command: str,
    attempt_dir: str,
    *extra: str,
) -> list[str]:
    # -B: these run over SSH beside live containers that guard the read-only release tree. Without it the
    # worker interpreter writes bytecode into that tree mid-task (for example while delivering a generated
    # MSA) and the container reports "declared scientific input changed during execution".
    return [
        connection.runtime_binding["paths"]["python"] if connection.runtime_binding else "python3",
        "-B",
        _worker_path(connection),
        command,
        "--attempt-dir",
        attempt_dir,
        *extra,
    ]


async def _verify_remote_runner(
    connection: RemoteConnection,
    target: ExecutionTarget,
) -> None:
    capabilities = target.capabilities if isinstance(target.capabilities, dict) else {}
    expected = [
        str(capabilities.get("runner_sha256") or ""),
        str(capabilities.get("nextflow_launcher_sha256") or ""),
    ]
    paths = [f"{connection.remote_root}/runner/bms_remote_worker.py",
             f"{connection.remote_root}/runner/nextflow"]
    if connection.runtime_binding:
        binding = connection.runtime_binding
        keys = ("runner", "nextflow") + (("python",) if "python" in binding["sha256"] else ())
        expected = [binding["sha256"][key] for key in keys]
        paths = [binding["paths"][key] for key in keys]
    if any(
        len(value) != 64 or any(char not in "0123456789abcdef" for char in value)
        for value in expected
    ):
        raise RemoteExecutionError("Execution target has no verified runner identity")
    response = await run_remote(
        connection,
        ["sha256sum", *paths],
        timeout=30,
    )
    observed = [line.split()[0] for line in response.stdout.splitlines() if line.strip()]
    if observed != expected:
        raise RemoteRunnerIntegrityError(
            "Remote runner identity changed after target activation; integrity verification failed; retry Attach"
        )


async def _verify_launch_runner(session, job, connection, target) -> None:
    # Freeze the observed attachment and claim before remote I/O. Inventory
    # refreshes may continue; a newer attachment/lease/claim must never be poisoned.
    generation = [
        ExecutionTarget.id == target.id,
        ExecutionTarget.active.is_(True), ExecutionTarget.state == "ready",
        ExecutionTarget.activated_at == target.activated_at,
        ExecutionTarget.provider_metadata["setup"]["started_at"].as_string() ==
            (target.provider_metadata or {}).get("setup", {}).get("started_at"),
        ExecutionTarget.host == target.host, ExecutionTarget.port == target.port,
        ExecutionTarget.username == target.username, ExecutionTarget.remote_root == target.remote_root,
        ExecutionTarget.capabilities["runner_sha256"].as_string() == (target.capabilities or {}).get("runner_sha256"),
        ExecutionTarget.capabilities["nextflow_launcher_sha256"].as_string() == (target.capabilities or {}).get("nextflow_launcher_sha256"),
        target_claim_authority(job),
    ]
    attached_binding = (target.capabilities or {}).get("critical_runtime_binding")
    if attached_binding:
        generation.append(ExecutionTarget.capabilities["critical_runtime_binding"]["release_sha256"].as_string()
                          == attached_binding["release_sha256"])
    claim = select(Job.id).where(
        Job.id == str(job.id), Job.status == job.status, Job.queue_status == job.queue_status,
        Job.execution_target_id == job.execution_target_id, Job.nextflow_run_id == job.nextflow_run_id,
        Job.remote_attempt_id == job.remote_attempt_id, Job.remote_state == job.remote_state,
        Job.provenance == job.provenance, Job.params == job.params,
    ).exists()
    await session.commit()
    try:
        await _verify_remote_runner(connection, target)
    except RemoteRunnerIntegrityError as exc:
        with session.no_autoflush:
            await session.execute(update(ExecutionTarget).where(*generation, claim).values(
                active=False, state="unavailable", last_error=str(exc), updated_at=datetime.utcnow(),
            ).execution_options(synchronize_session=False))
        await session.commit()
        # Lease release and job terminalization remain with the existing attempt CAS.
        raise


def _parse_status(payload: str) -> RemoteAttemptStatus:
    try:
        raw = json.loads(payload.strip().splitlines()[-1])
        if isinstance(raw, dict):
            raw = {k: v for k, v in raw.items() if k not in {"pruned_at", "reclaimed_bytes"}}
        return RemoteAttemptStatus.model_validate(raw)
    except (IndexError, json.JSONDecodeError, ValueError) as exc:
        raise RemoteExecutionError("Remote worker returned an invalid attempt status") from exc


async def _mkdir_for_transfer(
    connection: RemoteConnection,
    transfer: TransferPlan,
) -> None:
    destination = PurePosixPath(transfer.remote_destination)
    directory = destination if transfer.source.is_dir() else destination.parent
    await run_remote(connection, ["mkdir", "-p", str(directory)])


async def _transfer_plan(
    connection: RemoteConnection,
    transfer: TransferPlan,
) -> None:
    await _mkdir_for_transfer(connection, transfer)
    await rsync_to_remote(connection, transfer.source, transfer.remote_destination)


async def _noop_staging(*args, **kwargs):
    pass


async def _stage_bundle(
    connection: RemoteConnection,
    bundle: PreparedRemoteBundle,
    progress=_noop_staging,
    check_fence=_noop_staging,
) -> None:
    from .cache import stage_cached_bundle

    await stage_cached_bundle(connection=connection, bundle=bundle,
                              progress=progress, check_fence=check_fence)
    await check_fence()
    jit_cache_dir = str(PurePosixPath(bundle.remote_attempt_dir).parent.parent / "cache" / "jit")
    mkdir_dirs = [
        f"{bundle.remote_runtime_dir}/containers",
        f"{bundle.remote_runtime_dir}/weights",
        f"{bundle.remote_runtime_dir}/data/runtime/cm-api-python/releases",
        f"{bundle.remote_attempt_dir}/bundle",
        f"{bundle.remote_attempt_dir}/results",
        f"{bundle.remote_attempt_dir}/work",
        f"{bundle.remote_attempt_dir}/apptainer-cache",
        f"{bundle.remote_attempt_dir}/msa-cache",
        f"{bundle.remote_attempt_dir}/data",
        jit_cache_dir,
        f"{jit_cache_dir}/nv_compute_cache",
    ]
    envelope_obj = getattr(bundle, "envelope", None)
    resident_pool_root = (getattr(envelope_obj, "environment", None) or {}).get("BMS_RESIDENT_SERVE_POOL_ROOT")
    if resident_pool_root:
        mkdir_dirs.append(str(resident_pool_root))
    seen_dirs = set(mkdir_dirs)
    for transfer in bundle.input_transfers:
        destination = PurePosixPath(transfer.remote_destination)
        parent = str(destination if transfer.source.is_dir() else destination.parent)
        if parent not in seen_dirs:
            seen_dirs.add(parent)
            mkdir_dirs.append(parent)
    def _collect_tar_bundle_stream() -> tuple[bytes, list[Any]] | None:
        max_stream_bytes = 32 * 1024 * 1024
        total_bytes = 0
        items: list[tuple[Path, str, int]] = []
        fallback: list[Any] = []
        attempt_posix = PurePosixPath(bundle.remote_attempt_dir)

        def _scan_path(local_src: Path, remote_dst: str) -> tuple[bool, list[tuple[Path, str, int]], int]:
            src = local_src.resolve()
            collected: list[tuple[Path, str, int]] = []
            size_acc = 0
            try:
                st = os.lstat(src)
            except OSError:
                return False, [], 0
            if stat.S_ISLNK(st.st_mode):
                return False, [], 0
            if stat.S_ISREG(st.st_mode):
                if total_bytes + st.st_size > max_stream_bytes:
                    return False, [], 0
                return True, [(src, remote_dst, st.st_mode & 0o777)], st.st_size
            if not stat.S_ISDIR(st.st_mode):
                return False, [], 0
            for root_dir, dirnames, filenames in os.walk(src, followlinks=False):
                dirnames.sort()
                filenames.sort()
                root_path = Path(root_dir)
                for dname in dirnames:
                    if (root_path / dname).is_symlink():
                        return False, [], 0
                for fname in filenames:
                    fpath = root_path / fname
                    fst = os.lstat(fpath)
                    if not stat.S_ISREG(fst.st_mode):
                        return False, [], 0
                    size_acc += fst.st_size
                    if total_bytes + size_acc > max_stream_bytes:
                        return False, [], 0
                    rel = fpath.relative_to(src).as_posix()
                    collected.append((fpath, remote_dst.rstrip('/') + '/' + rel, fst.st_mode & 0o777))
            return True, collected, size_acc

        ok_attempt, attempt_items, attempt_size = _scan_path(bundle.local_attempt_dir, bundle.remote_attempt_dir)
        if not ok_attempt:
            return None
        items.extend(attempt_items)
        total_bytes += attempt_size
        for transfer in bundle.input_transfers:
            dst_posix = PurePosixPath(transfer.remote_destination)
            if not dst_posix.is_absolute() or '..' in dst_posix.parts or not dst_posix.is_relative_to(attempt_posix):
                fallback.append(transfer)
                continue
            ok_t, t_items, t_size = _scan_path(transfer.source, transfer.remote_destination)
            if ok_t:
                items.extend(t_items)
                total_bytes += t_size
            else:
                fallback.append(transfer)

        buf = io.BytesIO()
        mode_str = 'w:gz' if total_bytes >= 64 * 1024 else 'w'
        compress_kw = {'compresslevel': 1} if mode_str == 'w:gz' else {}
        with tarfile.open(fileobj=buf, mode=mode_str, **compress_kw) as tf:
            for local_file, remote_path, fmode in items:
                rel_arc = remote_path.lstrip('/')
                info = tarfile.TarInfo(name=rel_arc)
                data = local_file.read_bytes()
                info.size = len(data)
                info.mode = fmode
                tf.addfile(info, io.BytesIO(data))
        return buf.getvalue(), fallback

    can_stream_inputs = (
        connection is not None
        and getattr(connection, 'provision_operation_id', None) is None
        and run_remote is _transport.run_remote
        and rsync_to_remote is _transport.rsync_to_remote
    )
    streamed = await asyncio.to_thread(_collect_tar_bundle_stream) if can_stream_inputs else None
    if streamed is not None:
        tar_bytes, fallback_transfers = streamed
        extract_script = "import io,json,os,pathlib,sys,tarfile\nmeta=json.loads(sys.argv[1])\nallowed_root=pathlib.Path(meta['attempt_dir'])\nfor d in meta['mkdir_dirs']:\n p=pathlib.Path(d)\n if not p.is_absolute() or '..' in p.parts:\n  raise RuntimeError('unsafe mkdir path')\n p.mkdir(parents=True,exist_ok=True)\nraw=sys.stdin.buffer.read()\nif raw:\n with tarfile.open(fileobj=io.BytesIO(raw),mode='r:*') as tf:\n  for m in tf.getmembers():\n   if not m.isfile():\n    raise RuntimeError('unsafe tar member')\n   dst=pathlib.Path('/'+m.name)\n   if '..' in dst.parts or not dst.is_relative_to(allowed_root):\n    raise RuntimeError('tar member escapes attempt root')\n   dst.parent.mkdir(parents=True,exist_ok=True)\n   tmp=dst.with_name('.stage-'+dst.name+'-'+str(os.getpid()))\n   fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)\n   try:\n    with tf.extractfile(m) as src:\n     while chunk:=src.read(1048576):\n      view=memoryview(chunk)\n      while view:\n       n=os.write(fd,view)\n       view=view[n:]\n    os.fchmod(fd,m.mode&0o777)\n   finally:\n    os.close(fd)\n   os.replace(tmp,dst)\nfor src_link,dst_link in meta['symlinks']:\n lp=pathlib.Path(dst_link)\n if not lp.is_absolute() or '..' in lp.parts or not lp.is_relative_to(allowed_root):\n  raise RuntimeError('unsafe symlink path')\n lp.parent.mkdir(parents=True,exist_ok=True)\n tmp_link=lp.with_name('.lnk-'+lp.name+'-'+str(os.getpid()))\n try:\n  os.unlink(tmp_link)\n except FileNotFoundError:\n  pass\n os.symlink(src_link,tmp_link)\n os.replace(tmp_link,lp)\n"
        meta_json = json.dumps({
            'attempt_dir': bundle.remote_attempt_dir,
            'mkdir_dirs': mkdir_dirs,
            'symlinks': [
                [bundle.remote_source_dir, bundle.remote_attempt_dir + '/bundle/source'],
                [bundle.remote_runtime_dir, bundle.remote_attempt_dir + '/bundle/runtime'],
            ],
        })
        await check_fence()
        await run_remote(connection, ['python3', '-c', extract_script, meta_json], input_bytes=tar_bytes, timeout=300)
        for transfer in fallback_transfers:
            await check_fence()
            await rsync_to_remote(connection, transfer.source, transfer.remote_destination)
        await check_fence()
    else:
        await run_remote(connection, ['mkdir', '-p', *mkdir_dirs])
        await rsync_to_remote(
            connection,
            bundle.local_attempt_dir,
            bundle.remote_attempt_dir,
            delete=False,
        )
        for transfer in bundle.input_transfers:
            await check_fence()
            await rsync_to_remote(connection, transfer.source, transfer.remote_destination)
        await check_fence()
        await asyncio.gather(
            run_remote(
                connection,
                [
                    'ln',
                    '-sfn',
                    bundle.remote_source_dir,
                    bundle.remote_attempt_dir + '/bundle/source',
                ],
            ),
            run_remote(
                connection,
                [
                    'ln',
                    '-sfn',
                    bundle.remote_runtime_dir,
                    bundle.remote_attempt_dir + '/bundle/runtime',
                ],
            ),
        )


async def _cached_ont_work_attempt(session, job):
    """Find the existing native cache owner, not its lease/process authority.

    Cached successors have new attempts but share the original work/cache. Walk
    the existing resume ancestry so repeated resumes do not drift namespaces.
    Legacy rows without ancestry/attempt observations keep the existing default.
    """
    if job.model_id != 'nanopore' or not (job.params or {}).get('resume_work_dir'):
        return None
    seen, attempt = {str(job.id)}, None
    source_id = (job.params or {}).get('resume_job_id')
    while source_id and str(source_id) not in seen:
        seen.add(str(source_id))
        source = await session.get(Job, str(source_id))
        if source is None or source.execution_target_id != job.execution_target_id:
            break
        if source.remote_attempt_id:
            attempt = str(source.remote_attempt_id)
        source_id = ((source.params or {}).get('resume_job_id')
                     if (source.params or {}).get('resume_work_dir') else None)
    return attempt


def _archive_envelope(bundle: PreparedRemoteBundle) -> None:
    envelope_root = get_data_root() / "remote-execution" / "envelopes"
    envelope_root.mkdir(parents=True, exist_ok=True)
    source = bundle.local_attempt_dir / "execution-envelope.json"
    destination = envelope_root / f"{bundle.attempt_id}.json"
    temporary = destination.with_suffix(".json.tmp")
    shutil.copy2(source, temporary)
    os.replace(temporary, destination)


def _cleanup_local_bundle(bundle: PreparedRemoteBundle) -> None:
    shutil.rmtree(bundle.local_attempt_dir.parent, ignore_errors=True)


def _remote_receipt(
    bundle: PreparedRemoteBundle,
    target: ExecutionTarget,
    *,
    state: str,
    started_at: datetime | None = None,
    error: str | None = None,
    job: Job | None = None,
) -> dict[str, Any]:
    capabilities = target.capabilities if isinstance(target.capabilities, dict) else {}
    context_identity = None
    context_destination = bundle.remote_attempt_dir + '/bundle/inputs/component-context.json'
    for transfer in bundle.input_transfers:
        if transfer.remote_destination == context_destination:
            context = json.loads(transfer.source.read_bytes())
            context_identity = {key: context[key] for key in (
                'root_job_id', 'attempt_id', 'target_id', 'lease_id', 'source_identity',
                'plan_sha256', 'artifact_root')}
            context_identity['external_services'] = context['execution_plan']['metadata']['external_services']
    local_roots = [local for local, remote in bundle.envelope.path_map.items()
                   if remote == bundle.envelope.output_directory]
    if len(local_roots) != 1:
        raise RemoteExecutionError('Remote envelope lacks its exact controller result root')
    return {
        "schema": "bms.remote-execution-receipt.v1",
        "local_result_root": local_roots[0],
        "component_context_identity": context_identity,
        "resource_execution": (bundle.envelope.resource_monitor or {}).get('execution'),
        "generation": 0,
        "state": state,
        "attempt_id": bundle.attempt_id,
        "execution_target_id": str(target.id),
        "provider": str(target.provider),
        "provider_instance_id": str(target.provider_instance_id),
        "ssh_host": str(target.host),
        "ssh_port": target.port,
        "ssh_username": str(target.username),
        "lease_acquired_at": (target.lease_acquired_at.isoformat()
            if target.lease_acquired_at and not shared_assignment(job) else None),
        "claim_lease_id": shared_assignment(job).get("lease_id"),
        "remote_root": str(target.remote_root),
        "remote_attempt_dir": bundle.remote_attempt_dir,
        "source_revision": bundle.envelope.source_revision,
        "source_tree": bundle.envelope.source_tree,
        "source_archive_sha256": bundle.envelope.source_archive_sha256,
        "execution_envelope_sha256": bundle.envelope_sha256,
        "runtime_identity_sha256": bundle.runtime_identity_sha256,
        "expected_result_contract_sha256": hashlib.sha256(
            json.dumps(
                bundle.envelope.expected_result_contract,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        "critical_runtime_binding": capabilities.get("critical_runtime_binding"),
        "runner_sha256": capabilities.get("runner_sha256"),
        "nextflow_launcher_sha256": capabilities.get("nextflow_launcher_sha256"),
        "command_sha256": hashlib.sha256(
            json.dumps(
                bundle.envelope.command,
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        "started_at": started_at.isoformat() if started_at else None,
        "error": error[:1500] if error else None,
    }


def _attempt_lease_predicates(job: Job) -> list:
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    raw = receipt.get("lease_acquired_at")
    if raw is None:
        return []  # Retained legacy attempts still use job/attempt CAS.
    try:
        epoch = datetime.fromisoformat(str(raw))
    except ValueError as exc:
        raise RemoteExecutionError("Invalid persisted attempt lease epoch") from exc
    return [ExecutionTarget.lease_acquired_at == epoch]


_UNSET_CHECKPOINT_HISTORY = object()


async def _publish_remote_transition(
    session: AsyncSession, job: Job, values: dict[str, Any], *, release_lease: bool = False, require_lease: bool = True,
    checkpoint_history: Any = _UNSET_CHECKPOINT_HISTORY,
) -> bool:
    """CAS the complete attempt/claim snapshot; never autoflush a stale owner."""
    lease_authority = [job_claim_authority(job)]
    if not require_lease:
        lease_authority = []
    with session.no_autoflush:
        result = await session.execute(
            update(Job).where(
                *lease_authority,
                *([Job.decision_history == checkpoint_history] if checkpoint_history is not _UNSET_CHECKPOINT_HISTORY else []),
                Job.id == str(job.id),
                Job.status == job.status,
                Job.queue_status == job.queue_status,
                Job.execution_target_id == job.execution_target_id,
                Job.nextflow_run_id == job.nextflow_run_id,
                Job.remote_attempt_id == job.remote_attempt_id,
                Job.remote_state == job.remote_state,
                Job.provenance == job.provenance,
                Job.params == job.params,
                Job.execution_source_revision == job.execution_source_revision,
                Job.execution_source_tree == job.execution_source_tree,
                Job.execution_bundle_sha256 == job.execution_bundle_sha256,
                Job.awaiting_payload == job.awaiting_payload,
            ).values(**values).execution_options(synchronize_session=False)
        )
    if result.rowcount != 1:
        await session.rollback()
        return False
    if release_lease:
        await _release_remote_target_lease(session, job, flush=False)
    # Discard the stale ORM projection before commit can flush it.
    session.expire(job)
    await session.commit()
    await session.refresh(job)
    return True


async def fail_remote_prestart(session: AsyncSession, job: Job, error: str) -> bool:
    if (job.status != "queued" or job.queue_status != "preparing"
            or job.remote_state not in {"preparing", "staging"}):
        return False
    return await _publish_remote_transition(session, job, {
        "status": "failed", "queue_status": "failed", "remote_state": "launch_failed",
        "error_message": error[:2000], "completed_at": datetime.utcnow(),
        "assigned_gpu": None, "params": release_scheduler_gpu_assignment(job.params),
    }, release_lease=True)


async def _publish_started_receipt(
    session: AsyncSession, job: Job, status: RemoteAttemptStatus,
    receipt: dict[str, Any] | None = None,
) -> bool:
    identity = (str(job.id), job.execution_target_id, job.remote_attempt_id, job.nextflow_run_id)
    assignment = dict((job.provenance or {}).get("remote_execution_assignment") or {})
    for _ in range(8):
        await session.rollback()
        current = await session.get(Job, identity[0], populate_existing=True)
        if (current is None or
                (str(current.id), current.execution_target_id, current.remote_attempt_id, current.nextflow_run_id) != identity or
                dict((current.provenance or {}).get("remote_execution_assignment") or {}) != assignment or
                (current.status, current.queue_status) not in {("queued", "preparing"), ("running", "running")}):
            return False
        provenance = dict(current.provenance or {})
        merged = dict(provenance.get("remote_execution_receipt") or {})
        merged.update(receipt or {})
        merged.update(state=status.state, boot_id=status.boot_id, quiescent=status.quiescent,
                      generation=status.generation, native_output_directory=status.native_output_directory,
                      started_at=status.started_at.isoformat())
        provenance["remote_execution_receipt"] = merged
        if await _publish_remote_transition(session, current, {
            "status": "running", "queue_status": "running", "started_at": status.started_at,
            "remote_state": status.state, "provenance": provenance,
        }):
            # Supersede the last staging message (e.g. "Materializing ...") now
            # that the attempt is running; activity detail replaces it later.
            # Display-only: a progress write failure must never undo the start receipt.
            try:
                from .progress import publish_job_progress
                await publish_job_progress(session, current, phase="running", artifact=None, message="Running")
            except Exception:
                __import__("logging").getLogger(__name__).warning("Remote job progress supersede unavailable")
            return True
    return False


@contextmanager
def _controller_attempt_guard(job_id: str):
    """Exclude active producers/reconcilers across local controller processes.

    The kernel releases ownership on process death. Keep the lock file in place:
    unlinking it could give competing controllers different lock inodes.
    Cancellation remains on its separate interrupt lane.
    """
    root = get_data_root() / "remote-execution" / "controller-locks"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = hashlib.sha256(str(job_id).encode()).hexdigest()
    fd = os.open(root / f"{key}.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


async def launch_remote_job(
    session: AsyncSession, job: Job, *, command: list[str], native_invocation,
    environment: dict[str, str] | None = None,
    secret_environment: dict[str, str] | None = None,
) -> str:
    with _controller_attempt_guard(str(job.id)) as owned:
        if not owned:
            raise RemoteExecutionError("Remote attempt already has an active controller")
        return await _launch_remote_job_owned(session, job, command=command,
            native_invocation=native_invocation,
            environment=environment, secret_environment=secret_environment)


def _resource_monitor_contract(job, bundle, invocation, admission):
    """Project an existing target reservation into native resource evidence.

    This issues no allocation and claims no hard containment. Only native
    contracts which require a usage receipt request the shared worker observer.
    """
    if job.model_id != 'nanopore':
        return None
    from services.resource_usage_evidence import (
        build_resource_admission_handoff, build_dispatch_materialization_authority,
    )
    resources = json.loads(bundle.envelope.environment['BMS_TARGET_RESOURCES'])
    assignment = (job.provenance or {}).get('remote_execution_assignment') or {}
    devices = admission['devices']
    if not assignment.get('lease_id') or len(devices) > 1:
        raise RemoteExecutionError('Native resource evidence requires its exact single-device or CPU reservation')
    device = devices[0] if devices else {}
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    payload_sha256 = hashlib.sha256(canonical({
        'requested': json.loads(invocation.requested_json),
        'effective': invocation.native_parameters,
        'plan_sha256': invocation.execution_plan.plan_sha256,
        'command': list(invocation.command),
    })).hexdigest()
    handoff = build_resource_admission_handoff(
        admission_id=hashlib.sha256(canonical(admission)).hexdigest(),
        run_attempt_id=bundle.attempt_id, canonical_job_id=str(job.id),
        preparation_id=invocation.execution_plan.plan_sha256,
        cpu_threads=resources['required']['cpus'], dram_bytes=resources['required']['memory_bytes'],
        gpu_index=device.get('gpu_index'), gpu_uuid=device.get('gpu_uuid'),
        policy_source='services.remote_execution.targets.selected_plan_target_resources',
        policy_version=resources['schema'], owner=str(job.execution_target_id),
        lease_token=assignment['lease_id'], source_revision=bundle.envelope.source_revision,
        source_tree=bundle.envelope.source_tree,
    )
    dispatch = build_dispatch_materialization_authority(
        payload_sha256=payload_sha256, handoff=handoff, assign_admitted_gpu=bool(devices),
    )
    # First execution of this newly issued immutable attempt. Owner observations
    # are supplied later by the authenticated supervisor, never by this builder.
    return {'params': {'_global_resource_admission': handoff, '_global_dispatch_authority': dispatch},
            'execution': {'generation': 1, 'attempt': 1, 'attempt_id': bundle.attempt_id}}


async def _launch_remote_job_owned(
    session: AsyncSession,
    job: Job,
    *,
    command: list[str],
    native_invocation,
    environment: dict[str, str] | None = None,
    secret_environment: dict[str, str] | None = None,
) -> str:
    if (not job.execution_target_id or job.status != "queued" or job.queue_status != "preparing"
            or job.remote_state != "preparing" or job.remote_attempt_id or job.nextflow_run_id):
        raise RemoteExecutionError("Remote launch requires a fresh durable preparing claim")
    bundle: PreparedRemoteBundle | None = None
    requested_attempt_id = str(uuid.uuid4())
    start_requested = False
    fenced = False
    try:
        from . import targets as _targets_mod
        _use_compact_target = (
            get_ready_target is _targets_mod._default_get_ready_target
            and _targets_mod.get_ready_target is _targets_mod._default_get_ready_target
        )
        if _use_compact_target:
            target = await _targets_mod.get_ready_target_compact(session, str(job.execution_target_id))
        else:
            target = await get_ready_target(session, str(job.execution_target_id))
        connection = RemoteConnection.from_target(target)
        def target_generation(row):
            return (RemoteConnection.from_target(row), row.host_key_sha256, row.activated_at,
                    *((row.leased_job_id, row.lease_acquired_at) if not shared_assignment(job) else ()),
                    (row.provider_metadata or {}).get("setup", {}).get("started_at"),
                    (row.capabilities or {}).get("runner_sha256"),
                    (row.capabilities or {}).get("nextflow_launcher_sha256"))

        admitted_generation = target_generation(target)

        async def refresh_admission_target():
            nonlocal target, fenced
            # Bundle hashing/transfer can outlive the inventory freshness window.
            # Read its current DB observation, but never adopt another attachment
            # or lease merely because that newer generation is itself ready.
            if _use_compact_target:
                refreshed = await _get_compact_target_or_none(session, str(job.execution_target_id))
                if refreshed is None:
                    fenced = True
                    raise RemoteExecutionError("Remote target attachment or lease changed during preparation")
                target = refreshed
            else:
                await session.refresh(target)
            if target_generation(target) != admitted_generation:
                fenced = True
                raise RemoteExecutionError("Remote target attachment or lease changed during preparation")

        await _verify_launch_runner(session, job, connection, target)
        cached_work_attempt_id = await _cached_ont_work_attempt(session, job)
        resident_serve_request = await _plan_remote_job_resident_request(session, job, target, connection)

        async def _prepare_bundle_shielded(attempt_id: str) -> PreparedRemoteBundle:
            nonlocal bundle
            prep_kwargs: dict[str, Any] = {
                "job": job,
                "target": target,
                "command": command,
                "native_invocation": native_invocation,
                "environment": environment,
                "attempt_id": attempt_id,
                "cached_work_attempt_id": cached_work_attempt_id,
            }
            if resident_serve_request is not None:
                prep_kwargs["resident_serve_info"] = resident_serve_request
            preparation = asyncio.create_task(asyncio.to_thread(
                prepare_remote_bundle, **prep_kwargs,
            ))
            try:
                return await asyncio.shield(preparation)
            except asyncio.CancelledError:
                await _join_mutation(preparation)
                if not preparation.cancelled() and preparation.exception() is None:
                    bundle = preparation.result()
                raise

        from .prestaging import (
            PRESTAGED_ATTEMPT_PROVENANCE_KEY,
            is_prestaged_receipt_compatible,
            match_prestaged_bundle,
        )
        raw_prestaged = (job.provenance or {}).get(PRESTAGED_ATTEMPT_PROVENANCE_KEY)
        prestaged_candidate: dict[str, Any] | None = None
        discard_prestaged = False
        prestaged_hit = False
        if isinstance(raw_prestaged, dict):
            if (
                str(job.model_id or "").strip().lower() != "nanopore"
                and is_prestaged_receipt_compatible(raw_prestaged, job=job, target=target)
            ):
                prestaged_candidate = raw_prestaged
                requested_attempt_id = str(raw_prestaged["attempt_id"])
            else:
                discard_prestaged = True

        bundle = await _prepare_bundle_shielded(requested_attempt_id)
        await refresh_admission_target()

        if prestaged_candidate is not None:
            matched_bundle = await _joined_thread(match_prestaged_bundle, prestaged_candidate, bundle)
            if matched_bundle is not None:
                bundle = matched_bundle
                prestaged_hit = True
            else:
                await _joined_thread(_cleanup_local_bundle, bundle)
                bundle = None
                discard_prestaged = True
                requested_attempt_id = str(uuid.uuid4())
                bundle = await _prepare_bundle_shielded(requested_attempt_id)
                await refresh_admission_target()

        from .targets import admit_target_resources
        from .bundle import bind_resource_admission
        resources = json.loads(bundle.envelope.environment['BMS_TARGET_RESOURCES'])
        required = resources['required']
        if prestaged_hit:
            # Bundle is already materialized on the remote target; verify fresh CPU/RAM/GPU identity.
            admission = await admit_target_resources(
                target,
                required_cpus=required['cpus'],
                required_memory_bytes=required['memory_bytes'],
                required_scratch_bytes=0,
                gpu_ids=resources['gpu_ids'],
                minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0),
            )
            resource_monitor = _resource_monitor_contract(job, bundle, native_invocation, admission)
            if resource_monitor is not None:
                prestaged_hit = False
                await _joined_thread(_cleanup_local_bundle, bundle)
                bundle = None
                discard_prestaged = True
                requested_attempt_id = str(uuid.uuid4())
                bundle = await _prepare_bundle_shielded(requested_attempt_id)
                await refresh_admission_target()
                resources = json.loads(bundle.envelope.environment['BMS_TARGET_RESOURCES'])
                required = resources['required']
                admission = await admit_target_resources(
                    target,
                    required_cpus=required['cpus'],
                    required_memory_bytes=required['memory_bytes'],
                    required_scratch_bytes=required['scratch_bytes'],
                    gpu_ids=resources['gpu_ids'],
                    minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0),
                )
                resource_monitor = _resource_monitor_contract(job, bundle, native_invocation, admission)
        else:
            admission = await admit_target_resources(target, required_cpus=required['cpus'],
                required_memory_bytes=required['memory_bytes'], required_scratch_bytes=required['scratch_bytes'],
                gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
            resource_monitor = _resource_monitor_contract(job, bundle, native_invocation, admission)

        if prestaged_hit:
            run_id = f"{REMOTE_RUN_PREFIX}{bundle.attempt_id}"
            provenance = dict(job.provenance or {})
            provenance['remote_execution_assignment'] = {
                **provenance.get('remote_execution_assignment', {}),
                'resources': {**resources, 'admission': admission, 'admission_required': False},
            }
            launch_receipt = _remote_receipt(bundle, target, state="launch_requested", job=job)
            launch_receipt["prestaged_hit"] = True
            provenance["remote_execution_receipt"] = launch_receipt
            if not await _publish_remote_transition(session, job, {
                "nextflow_run_id": run_id,
                "remote_attempt_id": bundle.attempt_id,
                "remote_state": "launch_requested",
                "execution_source_revision": bundle.envelope.source_revision,
                "execution_source_tree": bundle.envelope.source_tree,
                "execution_bundle_sha256": bundle.envelope_sha256,
                "provenance": provenance,
            }):
                fenced = True
                raise RemoteExecutionError("Remote preparing claim was superseded")
            await _joined_thread(_archive_envelope, bundle)
            await session.commit()
        else:
            bundle = await _joined_thread(bind_resource_admission, bundle, admission, resource_monitor=resource_monitor)
            resources = json.loads(bundle.envelope.environment['BMS_TARGET_RESOURCES'])
            run_id = f"{REMOTE_RUN_PREFIX}{bundle.attempt_id}"
            provenance = dict(job.provenance or {})
            if discard_prestaged:
                provenance.pop(PRESTAGED_ATTEMPT_PROVENANCE_KEY, None)
            provenance['remote_execution_assignment'] = {
                **provenance.get('remote_execution_assignment', {}), 'resources': resources}
            provenance["remote_execution_receipt"] = _remote_receipt(bundle, target, state="staging", job=job)
            if not await _publish_remote_transition(session, job, {
                "nextflow_run_id": run_id, "remote_attempt_id": bundle.attempt_id,
                "remote_state": "staging", "execution_source_revision": bundle.envelope.source_revision,
                "execution_source_tree": bundle.envelope.source_tree,
                "execution_bundle_sha256": bundle.envelope_sha256, "provenance": provenance,
                "params": {**dict(job.params or {}), **(resource_monitor["params"] if resource_monitor else {})},
            }):
                fenced = True
                raise RemoteExecutionError("Remote preparing claim was superseded")
            await _joined_thread(_archive_envelope, bundle)
            job_id, target_id, attempt_id = str(job.id), str(job.execution_target_id), bundle.attempt_id
            lease_epoch = target.lease_acquired_at
            assignment = dict((job.provenance or {}).get("remote_execution_assignment") or {})

            from db_dialect import json_text

            async def check_fence():
                nonlocal fenced
                async with async_session() as authority:
                    job_row = (await authority.execute(
                        select(
                            Job.id,
                            Job.status,
                            Job.queue_status,
                            Job.remote_state,
                            Job.remote_attempt_id,
                            Job.nextflow_run_id,
                            Job.execution_target_id,
                            json_text(Job.provenance, "remote_execution_assignment").label("assignment_json"),
                        ).where(Job.id == job_id)
                    )).mappings().one_or_none()
                    owner = await _get_compact_target_or_none(authority, target_id)
                    if job_row is None or owner is None:
                        valid = False
                    else:
                        raw_assign = job_row["assignment_json"]
                        if isinstance(raw_assign, str):
                            try:
                                current_assign = json.loads(raw_assign)
                            except ValueError:
                                current_assign = {}
                        elif isinstance(raw_assign, dict):
                            current_assign = raw_assign
                        else:
                            current_assign = {}
                        if not isinstance(current_assign, dict):
                            current_assign = {}
                        from types import SimpleNamespace as _NS
                        current_proxy = _NS(
                            id=job_row["id"],
                            execution_target_id=job_row["execution_target_id"],
                            provenance={"remote_execution_assignment": current_assign} if current_assign else {},
                        )
                        valid = (
                            (job_row["status"], job_row["queue_status"], job_row["remote_state"]) == ("queued", "preparing", "staging")
                            and job_row["remote_attempt_id"] == attempt_id
                            and job_row["nextflow_run_id"] == run_id
                            and job_row["execution_target_id"] == target_id
                            and job_has_claim(owner, current_proxy)
                            and (bool(shared_assignment(current_proxy)) or owner.lease_acquired_at == lease_epoch)
                            and target_generation(owner) == admitted_generation
                            and current_assign == assignment
                        )
                if not valid:
                    fenced = True
                    raise RemoteExecutionError("Remote staging attempt or lease was superseded")

            async def progress(event):
                from .progress import publish_job_progress
                await check_fence()
                async with async_session() as authority:
                    current = await authority.get(Job, job_id)
                    if not await publish_job_progress(authority, current, **event):
                        raise RemoteExecutionError("Remote staging progress lost its lease")

            # CAS refresh opens a read transaction; close it before any SSH work.
            await session.commit()
            await check_fence()
            await _stage_bundle(connection, bundle, progress, check_fence)
            await check_fence()
            # File-based remote stage receipts need no workstation callback credential.
            await run_remote(connection, _worker_argv(connection, "prepare", bundle.remote_attempt_dir), timeout=300)
            await check_fence()
            await refresh_admission_target()
            # Declared bundle storage is now materialized, not a second pending copy.
            # Its original capacity receipt remains sealed in the execution envelope.
            fresh_admission = await admit_target_resources(target, required_cpus=required['cpus'],
                required_memory_bytes=required['memory_bytes'], required_scratch_bytes=0,
                gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
            if fresh_admission['devices'] != admission['devices']:
                raise RemoteExecutionError('Target physical devices changed during staging')
            provenance = dict(job.provenance or {})
            provenance['remote_execution_assignment'] = {**assignment,
                'resources': {**resources, 'admission': fresh_admission}}
            # Publish fresh admission and start intent under one attempt/source/lease
            # CAS; no external work needs an intermediate provenance-only commit.
            if not await _publish_remote_transition(session, job, {
                "remote_state": "launch_requested", "provenance": provenance,
            }):
                fenced = True
                raise RemoteExecutionError("Remote start claim was superseded")
            await session.commit()
        start_requested = True
        # Best-effort ensure/sync the target-level resident `--serve` daemon right
        # after staging (SIF & weights guaranteed materialized) and before `run`.
        bundle_env = bundle.envelope.environment or {}
        res_pool_key = bundle_env.get("BMS_RESIDENT_SERVE_POOL_KEY")
        if res_pool_key:
            cf_img_path = (
                bundle_env.get("BMS_COLABFOLD_CUDA_CONTAINER_PATH")
                or bundle_env.get("BMS_SELECTED_IMAGE_COLABFOLD_CUDA_SIF")
            )
            cf_weights_path = bundle_env.get("BMS_COLABFOLD_CUDA_WEIGHTS_DIR")
            cf_digest = next(
                (img.sha256 for img in bundle.runtime_images if img.remote_destination == cf_img_path),
                None,
            )
            if not cf_digest and cf_img_path:
                import re as _re
                _m = _re.search(r"/sha256/([0-9a-f]{64})/", str(cf_img_path))
                if _m:
                    cf_digest = _m.group(1)
            if cf_img_path and cf_weights_path and cf_digest:
                res_gpu = (
                    str(resources["gpu_ids"][0])
                    if isinstance(resources.get("gpu_ids"), list) and resources["gpu_ids"]
                    else str(job.assigned_gpu if job.assigned_gpu is not None else "0")
                )
                res_family = bundle_env.get("BMS_RESIDENT_SERVE_FAMILY", "protenix2")
                res_bundle = bundle_env.get("BMS_RESIDENT_SERVE_BUNDLE", "")
                res_no_fp8 = bundle_env.get("BMS_RESIDENT_SERVE_NO_FP8") == "1"
                desired_slots = 1
                try:
                    pool_mod = _import_cf_resident_pool()
                    active_rows = (
                        await session.execute(
                            select(
                                Job.id,
                                Job.model_id,
                                Job.mode,
                                Job.params,
                                Job.assigned_gpu,
                                Job.assigned_gpus,
                            ).where(
                                Job.execution_target_id == str(target.id),
                                Job.queue_status.in_(("running", "preparing")),
                            )
                        )
                    ).mappings().all()
                    same_model_active = 0
                    for ar in active_rows:
                        agpus = list(ar["assigned_gpus"]) if isinstance(ar["assigned_gpus"], (list, tuple)) and ar["assigned_gpus"] else (
                            [ar["assigned_gpu"]] if ar["assigned_gpu"] is not None else []
                        )
                        if res_gpu not in {str(g) for g in agpus}:
                            continue
                        aspec = pool_mod.extract_job_resident_model_spec(dict(ar), gpu_id=res_gpu)
                        if (
                            aspec is not None
                            and aspec.family == res_family
                            and aspec.weights_bundle_id == res_bundle
                            and bool(aspec.no_fp8) == res_no_fp8
                        ):
                            same_model_active += 1
                    desired_slots = max(1, min(_MAX_REMOTE_RESIDENT_SLOTS_PER_GPU, same_model_active))
                except Exception:
                    desired_slots = 1
                tid_str = str(target.id)
                slots_to_ensure: list[int] = []
                for s_idx in range(desired_slots):
                    tracked_slot = _ACTIVE_REMOTE_RESIDENT_SLOTS.get((tid_str, res_gpu, s_idx))
                    slot_matches = (
                        tracked_slot is not None
                        and tracked_slot.get("family") == res_family
                        and tracked_slot.get("weights_bundle_id") == res_bundle
                        and tracked_slot.get("container_digest") == cf_digest
                        and bool(tracked_slot.get("no_fp8", False)) == res_no_fp8
                    )
                    if not slot_matches:
                        slots_to_ensure.append(s_idx)
                if not slots_to_ensure:
                    slots_to_ensure = [0]
                await asyncio.gather(
                    *(
                        ensure_remote_resident_server(
                            connection,
                            target,
                            spec_dict={
                                "family": res_family,
                                "weights_bundle_id": res_bundle,
                                "container_digest": cf_digest,
                                "gpu_id": res_gpu,
                                "slot_index": s_idx,
                                "no_fp8": res_no_fp8,
                            },
                            container_image=cf_img_path,
                            weights_root=cf_weights_path,
                            jit_cache_root=bundle_env.get("BMS_JIT_CACHE_ROOT"),
                            source_root=bundle.remote_source_dir,
                            idle_ttl_seconds=600.0,
                        )
                        for s_idx in slots_to_ensure
                    ),
                    return_exceptions=True,
                )
        else:
            # If a prestaged or non-resident bundle is about to run on a GPU that still
            # holds a tracked resident server, evict it first so VRAM is 100% free.
            for gid_val in (resources.get("gpu_ids") or []):
                if (str(target.id), str(gid_val)) in _ACTIVE_REMOTE_RESIDENT_POOLS:
                    await evict_remote_resident_servers(
                        connection,
                        target,
                        gpu_id=str(gid_val),
                        reason="non_resident_bundle_launch",
                    )
        try:
            response = await run_remote(connection, _worker_argv(connection, "run", bundle.remote_attempt_dir), timeout=60)
            status = _parse_status(response.stdout)
            if (status.job_id != str(job.id) or status.attempt_id != bundle.attempt_id
                    or status.state not in {"running", *TERMINAL_REMOTE_STATES}
                    or status.started_at is None):
                raise RemoteExecutionError("Remote worker did not publish a valid started receipt")
        except Exception as exc:
            # Start may have arrived. Never release its lease or declare failure.
            await _publish_remote_transition(session, job, {
                "remote_state": "launch_uncertain", "error_message": str(exc)[:1500],
            })
            return run_id
        provenance = dict(job.provenance or {})
        started_receipt = _remote_receipt(
            bundle, target, state=status.state, started_at=status.started_at, job=job,
        )
        if prestaged_hit:
            started_receipt["prestaged_hit"] = True
        provenance["remote_execution_receipt"] = started_receipt
        published = await _publish_started_receipt(
            session, job, status, provenance["remote_execution_receipt"],
        )
        if not published:
            # Only this immutable old attempt is stopped; no successor DB writes.
            await run_remote(connection, _worker_argv(connection, "cancel", bundle.remote_attempt_dir), timeout=60)
        return run_id
    except Exception as exc:
        if not fenced and not start_requested:
            await fail_remote_prestart(session, job, str(exc))
        if isinstance(exc, RemoteExecutionError):
            raise
        raise RemoteExecutionError(str(exc)) from exc
    finally:
        if bundle is not None:
            await _joined_thread(_cleanup_local_bundle, bundle)
        else:
            await _joined_thread(shutil.rmtree,
                get_data_root() / "remote-execution" / "staging" / requested_attempt_id, True)


def _connection_for_attempt(target: ExecutionTarget, job: Job) -> tuple[RemoteConnection, str]:
    connection = RemoteConnection.from_target(target)
    receipt = (
        dict(job.provenance.get("remote_execution_receipt") or {})
        if isinstance(job.provenance, dict)
        else {}
    )
    for key, actual in (("execution_target_id", target.id),
                        ("provider_instance_id", target.provider_instance_id),
                        ("ssh_host", connection.host), ("ssh_port", connection.port),
                        ("ssh_username", connection.username)):
        if receipt.get(key) is not None and str(receipt[key]) != str(actual):
            raise RemoteExecutionError("Existing attempt endpoint identity changed; explicit resolution required")
    receipt_attempt = str(receipt.get("attempt_id") or "")
    if receipt_attempt and receipt_attempt != str(job.remote_attempt_id):
        raise RemoteExecutionError("Persisted receipt belongs to another attempt")
    receipt_root = str(receipt.get("remote_root") or "").rstrip("/")
    receipt_attempt_dir = str(receipt.get("remote_attempt_dir") or "")
    if receipt_attempt == str(job.remote_attempt_id) and receipt_root and receipt_attempt_dir:
        expected_attempt_dir = f"{receipt_root}/attempts/{job.remote_attempt_id}"
        if receipt_attempt_dir != expected_attempt_dir:
            raise RemoteExecutionError("Persisted remote attempt path is invalid")
        binding = receipt.get('critical_runtime_binding')
        if binding is None and receipt.get('runner_sha256') and receipt.get('nextflow_launcher_sha256'):
            # Retained pre-generation attempts still own these pinned legacy
            # bytes; reattachment cannot substitute the current target hashes.
            binding = dict(paths=dict(runner=receipt_root + '/runner/bms_remote_worker.py',
                nextflow=receipt_root + '/runner/nextflow', python='python3'),
                sha256=dict(runner=receipt['runner_sha256'], nextflow=receipt['nextflow_launcher_sha256']))
        # Preserve provider/colab_endpoint/transport metadata while pinning
        # the receipt's remote_root and original runtime binding generation.
        connection = _replace_dc(
            connection,
            remote_root=receipt_root,
            runtime_binding=binding,
        )
        return connection, receipt_attempt_dir
    return connection, f"{connection.remote_root}/attempts/{job.remote_attempt_id}"


async def _acquire_remote_terminal_fence(session: AsyncSession, job: Job) -> bool:
    """Acquire the caller transaction's terminal publication authority."""

    result = await session.execute(
        update(Job)
        .where(
            Job.id == str(job.id),
            Job.status == JobStatus.RUNNING.value,
            Job.queue_status == "running",
            Job.execution_target_id == job.execution_target_id,
            Job.remote_state == job.remote_state,
            job_claim_authority(job),
            Job.nextflow_run_id == job.nextflow_run_id,
            Job.remote_attempt_id == job.remote_attempt_id,
        )
        .values(remote_state="validating_return")
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await session.rollback()
        return False
    job.remote_state = "validating_return"
    return True


async def _release_remote_target_lease(session: AsyncSession, job: Job, *, flush: bool = True) -> bool:
    target_id = str(job.execution_target_id or "").strip()
    if not target_id:
        return False
    assignment = shared_assignment(job)
    if assignment:
        from sqlalchemy import func
        from sqlalchemy.orm.attributes import set_committed_value
        if flush:
            await session.flush()
        with session.no_autoflush:
            current = (await session.execute(select(Job.provenance).where(
                Job.id == str(job.id), Job.execution_target_id == target_id,
                Job.provenance["remote_execution_assignment"]["lease_id"].as_string() == assignment.get("lease_id"),
                Job.provenance["remote_execution_assignment"]["released_at"].as_string().is_(None),
            ))).scalar_one_or_none()
            if current is None:
                return False
            provenance = dict(current)
            provenance["remote_execution_assignment"] = dict(
                current["remote_execution_assignment"], released_at=datetime.utcnow().isoformat() + "Z")
            released = await session.execute(update(Job).where(
                Job.id == str(job.id), Job.provenance == current,
            ).values(provenance=provenance).execution_options(synchronize_session=False))
            if released.rowcount != 1:
                return False
            # Do not replace provider_metadata: a sibling may publish progress.
            await session.execute(update(ExecutionTarget).where(ExecutionTarget.id == target_id).values(
                provider_metadata=func.json_remove(ExecutionTarget.provider_metadata,
                    '$.job_progress.' + json.dumps(str(job.id))),
            ).execution_options(synchronize_session=False))
        set_committed_value(job, "provenance", provenance)
        await session.execute(update(ExecutionTarget).where(
            ExecutionTarget.id == target_id, ExecutionTarget.leased_job_id == str(job.id),
            *_attempt_lease_predicates(job),
        ).values(leased_job_id=None, lease_acquired_at=None,
                 updated_at=datetime.utcnow()).execution_options(synchronize_session=False))
        return True
    released = await session.execute(
        update(ExecutionTarget)
        .where(
            ExecutionTarget.id == target_id,
            ExecutionTarget.leased_job_id == str(job.id),
            *_attempt_lease_predicates(job),
        )
        .values(
            leased_job_id=None,
            lease_acquired_at=None,
            updated_at=datetime.utcnow(),
        )
        .execution_options(synchronize_session=False)
    )

    return released.rowcount == 1


def _preparation_expired(job: Job) -> bool:
    from datetime import timezone as _tz

    assignment = dict((job.provenance or {}).get("remote_execution_assignment") or {})
    raw = assignment.get("claimed_at")
    try:
        origin = datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
    except ValueError:
        origin = None
    # Legacy rows use their persisted age, never a new clock on every poll.
    origin = origin or job.started_at or job.created_at
    if origin is not None and origin.tzinfo is not None:
        origin = origin.astimezone(_tz.utc).replace(tzinfo=None)
    grace = max(0, int(os.environ.get("BMS_REMOTE_STAGING_RECOVERY_GRACE_SECONDS", "900")))
    return origin is None or (datetime.utcnow() - origin).total_seconds() >= grace


# The orchestrator's periodic status check holds the per-job controller lock while it reads the worker (up to its
# 30 s transport timeout). A Continue that lands in that window waits for it instead of being refused at once.
CHECKPOINT_RESUME_LOCK_WAIT_SECONDS = 40.0


_review_row_attempts: dict[str, float] = {}


async def remote_status(
    session: AsyncSession,
    job: Job,
    *,
    recover_staging: bool = True,
    include_activity: bool = True,
    expected_generation: int | None = None,
    expected_continuation_lease_id: str | None = None,
) -> RemoteAttemptStatus:
    if not job.execution_target_id or not job.remote_attempt_id:
        raise RemoteExecutionError("Job has no complete remote attempt identity")
    target = await _get_compact_target_or_none(session, str(job.execution_target_id))
    if target is None:
        raise RemoteExecutionError("Remote execution target record is missing")
    connection, attempt_dir = _connection_for_attempt(target, job)
    await session.commit()
    argv = _worker_argv(connection, "status", attempt_dir)
    if not include_activity:
        # Interpreter hint: pinned workers ignore it and receive unchanged script argv.
        argv.insert(1, "-Xbms_no_activity")
    try:
        response = await run_remote(
            connection,
            argv,
            timeout=30,
        )
    except RemoteTransportError as exc:
        if not recover_staging or str(job.remote_state or "") != "staging":
            raise RemoteExecutionError(str(exc)) from exc
        try:
            response = await run_remote(
                connection,
                _worker_argv(connection, "prepare", attempt_dir),
                timeout=300,
            )
        except RemoteTransportError as prepare_exc:
            if _preparation_expired(job):
                raise RemoteStagingIncomplete(
                    "Remote attempt did not reach a durable prepared receipt"
                ) from prepare_exc
            raise RemoteExecutionError(
                "Remote attempt staging is not ready for restart recovery"
            ) from prepare_exc
    status = _parse_status(response.stdout)
    if status.job_id != str(job.id) or status.attempt_id != str(job.remote_attempt_id):
        raise RemoteExecutionError("Remote attempt status does not match the BMS Job")
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    prior_boot = receipt.get("boot_id")
    cancelling = job.queue_status in {"cancelling", "cancelled"} or job.status == "cancelled"
    # A checkpoint may have advanced while the controller was offline. Its
    # generation cannot authorize science/replay, but stop owns the *entire*
    # attempt and must still reach its newly running writer.
    target_generation = receipt.get("generation", 0) if expected_generation is None else expected_generation
    target_continuation_lease_id = (
        receipt.get("continuation_lease_id")
        if expected_continuation_lease_id is None
        else expected_continuation_lease_id
    )
    if not cancelling and status.generation != target_generation:
        raise RemoteExecutionError("Component generation observation is stale; retain attempt ownership")
    if not cancelling and target_continuation_lease_id and status.continuation_lease_id != target_continuation_lease_id:
        raise RemoteExecutionError("Checkpoint generation observation is stale; retain lease")
    if prior_boot and status.boot_id != prior_boot and status.state not in TERMINAL_REMOTE_STATES:
        raise RemoteExecutionError("Attempt boot epoch changed without lost/terminal reconciliation")
    return status


async def remote_live_logs(session: AsyncSession, job: Job, *, tail: int = 200) -> dict:
    """Observe only the current attempt; never prepare, pull, or publish results."""
    from copy import deepcopy
    from tools import bms_remote_log_reader as reader

    receipt = deepcopy((job.provenance or {}).get('remote_execution_receipt') or {})
    ownership = (job.execution_target_id, job.remote_attempt_id, job.status)
    observed = await remote_status(session, job, recover_staging=False, include_activity=False)
    if observed.state in TERMINAL_REMOTE_STATES:
        raise RemoteExecutionError('Remote attempt is terminal; retained result logs are not yet available')
    target = await _get_compact_target_or_none(session, str(job.execution_target_id))
    if target is None:
        raise RemoteExecutionError('Remote execution target record is missing')
    connection, attempt_dir = _connection_for_attempt(target, job)
    identity = {key: getattr(observed, key) for key in reader.IDENTITY_FIELDS}
    from scripts.lib import native_diagnostics
    import inspect
    from tools import bms_remote_worker as worker
    helpers = "from pathlib import Path\nfrom typing import Any\n" + "\n".join(
        inspect.getsource(fn) for fn in (worker.boot_id, worker.process_start_ticks, worker.process_matches))
    script = helpers + "\nexec(" + repr(Path(native_diagnostics.__file__).read_text()) + ")\n" + Path(reader.__file__).read_text()
    response = await run_remote(connection, [
        connection.runtime_binding['paths']['python'] if connection.runtime_binding else 'python3',
        '-B', '-c', script, attempt_dir,
        json.dumps(identity), str(max(1, min(int(tail), 5000))),
    ], timeout=30)
    # A retry/reattachment while SSH was in flight must not expose predecessor logs.
    await session.refresh(job)
    target = await _get_compact_target_or_none(session, str(job.execution_target_id))
    if (ownership != (job.execution_target_id, job.remote_attempt_id, job.status)
            or receipt != ((job.provenance or {}).get('remote_execution_receipt') or {})
            or target is None or _connection_for_attempt(target, job) != (connection, attempt_dir)):
        raise RemoteExecutionError('Active attempt log ownership changed during read')
    if len(response.stdout) > 16 * reader.MAX_LOG_BYTES:
        raise RemoteExecutionError('Remote logs exceed bounded response size')
    payload = json.loads(response.stdout)
    if (not isinstance(payload, dict) or set(payload) != {'nextflow_log', 'command_log'}
            or any(value is not None and (not isinstance(value, str)
                or len(value) > reader.MAX_LOG_BYTES) for value in payload.values())):
        raise RemoteExecutionError('Remote log response is invalid')
    return dict(payload, nextflow_log_source='remote_live', remote_attempt_identity=identity)


def _target_confirmed_absent_inactive(target: Any) -> bool:
    """Return True only when target is absent or confirmed inactive+absent in complete inventory."""
    if target is None:
        return True
    if bool(getattr(target, "active", False)) or getattr(target, "state", None) != "inactive":
        return False
    meta = getattr(target, "provider_metadata", None) or {}
    inv = meta.get("inventory") if isinstance(meta, dict) else None
    return isinstance(inv, dict) and inv.get("status") == "complete" and inv.get("present") is False


async def _finish_remote_cancellation(
    session: AsyncSession,
    job: Job,
    status=None,
    *,
    allow_absent_target: bool = False,
) -> bool:
    target = (await _get_compact_target_or_none(session, str(job.execution_target_id))
              if job.execution_target_id else None)
    leased = job_has_claim(target, job)
    if (
        not allow_absent_target
        and job.remote_attempt_id
        and leased
        and (status is None or not getattr(status, "quiescent", False))
    ):
        return False
    if not await cancel_local_result_transfer(job, guard_owned=True):
        return False
    provenance = dict(job.provenance or {})
    if status is not None:
        receipt = dict(provenance.get("remote_execution_receipt") or {})
        receipt.update(state=status.state, boot_id=status.boot_id, quiescent=status.quiescent, exit_code=status.exit_code,
            generation=status.generation, plan_sha256=status.plan_sha256,
            native_output_directory=status.native_output_directory, terminal_status=status.model_dump(mode='json'),
            result_manifest_sha256=status.result_manifest_sha256, error=status.error,
            completed_at=status.completed_at.isoformat() if status.completed_at else None)
        provenance["remote_execution_receipt"] = receipt
    params = release_scheduler_gpu_assignment(job.params)
    cancellation_receipt = dict(params.get("cancellation_receipt") or {})
    cancellation_receipt.update(
        {
            "schema": "bms.workflow-cancellation.v1",
            "state": "completed",
            "completed_at": datetime.utcnow().isoformat() + "Z",
            "run_identity": str(job.nextflow_run_id or ""),
            "remote_stop_verified": bool(
                (status is not None and status.state in TERMINAL_REMOTE_STATES and status.quiescent)
                or cancellation_receipt.get("remote_stop_verified") is True
            ),
            **({"target_absent": True} if allow_absent_target else {}),
        }
    )
    params["cancellation_receipt"] = cancellation_receipt
    return await _publish_remote_transition(session, job, {
        "status": "cancelled", "queue_status": "cancelled", "remote_state": "cancelled",
        "params": params, "provenance": provenance, "paused": False, "assigned_gpu": None,
        "completed_at": job.completed_at or datetime.utcnow(),
        "error_message": job.error_message or "Cancelled by user",
        "awaiting_input": False, "awaiting_stage": None, "awaiting_payload": {},
        "current_stage": None, "stage_progress": None, "retry_count": 0,
    }, release_lease=leased, require_lease=leased)


# Retain controller tasks independently of browser/HTTP request lifetime.
_result_return_tasks: set[asyncio.Task] = set()


def automatic_result_return_enabled(job: Job) -> bool:
    """Only the persisted per-job opt-in authorizes successful result retrieval.

    Missing/legacy/invalid settings fail closed to manual. Failure diagnostics
    and interrupted transfers never inherit this authorization.
    """
    params = job.params if isinstance(job.params, dict) else {}
    return params.get("remote_result_policy") == "automatic"


async def reconcile_remote_job(session: AsyncSession, job: Job, *, background_tasks=None) -> bool:
    job_id = str(job.id)
    with _controller_attempt_guard(job_id) as owned:
        if not owned:
            return False
        changed = await _reconcile_remote_job_owned(session, job)
    # Release the observation guard before entering the same reservation lane
    # used by manual pulls. Refresh persisted authority, including revocation.
    job = await session.get(Job, job_id, populate_existing=True)
    if (job is None or job.status == "cancelled"
            or job.remote_state not in {"results_available", "returning"}
            or not automatic_result_return_enabled(job)):
        return changed
    if job.execution_target_id:
        pull_target = await _get_compact_target_or_none(session, str(job.execution_target_id))
        if pull_target is None or not pull_target.active or pull_target.state == "inactive":
            return changed
    from fastapi import BackgroundTasks

    tasks = background_tasks if background_tasks is not None else BackgroundTasks()
    admitted = await request_remote_result_pull(session, job, tasks, automatic=True)
    if admitted and background_tasks is None:
        task = asyncio.create_task(tasks())
        _result_return_tasks.add(task)
        task.add_done_callback(_result_return_tasks.discard)
    return changed or bool(admitted)


async def _service_remote_external_inputs(session, job, status) -> None:
    """Deliver declared external-stage data; scientific execution stays on worker."""
    from biomodstack_msa_api import ClientConfig, PendingMSA
    from datetime import timedelta, timezone
    from .result_generation import checked, prepare_transfer, begin_transfer
    from component_runtime import canonical_bytes
    from services.model_msa_handoff import (prepare_generated_msa_on_controller,
        await_controller_service_operation, generated_msa_service_supported)
    receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
    authority = receipt.get('component_context_identity') or {}
    selected = [row for row in authority.get('external_services', []) if generated_msa_service_supported(row)]
    if not selected or status.state != 'running':
        return
    target = await _get_compact_target_or_none(session, str(job.execution_target_id))
    if target is None:
        raise RemoteExecutionError('External service target is unavailable')
    connection, attempt_dir = _connection_for_attempt(target, job)
    snapshot = canonical_bytes({key: getattr(job, key) for key in
        ('status', 'queue_status', 'remote_attempt_id', 'nextflow_run_id', 'execution_target_id',
         'execution_source_revision', 'execution_source_tree', 'execution_bundle_sha256', 'params')})
    lease_epoch = receipt.get('lease_acquired_at')
    claim_id = shared_assignment(job).get('lease_id')

    async def check_fence():
        await session.refresh(job)
        current_target = (await session.execute(select(ExecutionTarget.id).where(
            target_claim_authority(job)))).scalar_one_or_none()
        current = canonical_bytes({key: getattr(job, key) for key in
            ('status', 'queue_status', 'remote_attempt_id', 'nextflow_run_id', 'execution_target_id',
             'execution_source_revision', 'execution_source_tree', 'execution_bundle_sha256', 'params')})
        current_receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
        if (current != snapshot or (job.status, job.queue_status) != ('running', 'running')
                or current_receipt.get('component_context_identity') != authority
                or current_target is None
                or (claim_id is not None and shared_assignment(job).get('lease_id') != claim_id)
                or (claim_id is None and (not lease_epoch
                    or current_receipt.get('lease_acquired_at') != lease_epoch))):
            raise asyncio.CancelledError('External service owner changed')

    await check_fence()
    args = ['--attempt-id', authority['attempt_id'], '--expected-boot-id', status.boot_id,
            '--lease-id', authority['lease_id'], '--plan-sha256', authority['plan_sha256']]
    response = await run_remote(connection, _worker_argv(connection, 'external-service-status', attempt_dir, *args), timeout=60)
    observed = json.loads(response.stdout.strip().splitlines()[-1])
    await check_fence()
    if observed.get('artifact_root') != authority['artifact_root']:
        raise RemoteExecutionError('External service artifact custody conflicts')
    for request in observed['requests']:
        if request.get('service') not in selected:
            raise RemoteExecutionError('External service provider/settings differ from selected plan')
        if any(request.get(key) != authority.get(key) for key in
               ('attempt_id', 'root_job_id', 'target_id', 'lease_id', 'source_identity', 'plan_sha256')):
            raise RemoteExecutionError('External service request belongs to a foreign attempt')
        # Use the existing attempt staging/transfer fence across controller death.
        # No old source tree is reclaimed until its transport proves quiescence.
        from component_runtime import digest
        if request.get('request_id') != digest({k: v for k, v in request.items() if k != 'request_id'}):
            raise RemoteExecutionError('External service request digest conflicts')
        receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
        pending = dict(receipt.get('generated_msa_pending') or {})
        wait = pending.get(request['request_id'])
        if wait and datetime.now(timezone.utc) < datetime.fromisoformat(wait['retry_at']):
            # Request identity includes the attempt, source, lease and settings.
            # Reloaded durable deadlines survive controller/session restart;
            # ordinary worker observation and cancellation remain unfettered.
            # Keep the existing serial service boundary: later requests must
            # not jump ahead of this provider's pending operation either.
            return
        staging = checked(get_data_root() / 'remote-execution' / 'staging' / ('msa-' + request['request_id']))
        staging.parent.mkdir(parents=True, exist_ok=True)
        prepare_transfer(staging)
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir()
        package = staging / 'prepared'
        try:
            sha = await prepare_generated_msa_on_controller(request, package, check_fence)
        except PendingMSA as exc:
            await check_fence()
            operation = exc.operation or {}
            delay = max(1.0, operation.get('retry_after_seconds', ClientConfig().poll_seconds))
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
            receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
            pending = dict(receipt.get('generated_msa_pending') or {})
            pending[request['request_id']] = {'operation': operation, 'retry_at': retry_at.isoformat()}
            receipt['generated_msa_pending'] = pending
            await _publish_remote_transition(session, job, {
                'provenance': dict(job.provenance or {}, remote_execution_receipt=receipt)})
            return  # Pending service work is not a failed worker stage.
        except Exception:
            await check_fence()
            await run_remote(connection, _worker_argv(connection, 'external-service-deliver', attempt_dir,
                *args, '--request-id', request['request_id'], '--failed'), timeout=60)
            raise
        await check_fence()
        destination = str(PurePosixPath(authority['artifact_root']) / 'external-services' / request['request_id'] / sha)
        await run_remote(connection, ['mkdir', '-p', destination])
        begin_transfer(staging)
        transfer = asyncio.create_task(rsync_to_remote(connection, package, destination, delete=False,
                                                       ownership_directory=staging))
        await await_controller_service_operation(transfer, check_fence)
        await check_fence()
        # Worker rechecks cancellation, request/settings/native identities and
        # every alignment digest before publishing its sole ledger receipt.
        await run_remote(connection, _worker_argv(connection, 'external-service-deliver', attempt_dir,
            *args, '--request-id', request['request_id'], '--manifest-sha256', sha), timeout=60)
        prepare_transfer(staging)
        shutil.rmtree(staging)
        await check_fence()
        receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
        pending = dict(receipt.get('generated_msa_pending') or {})
        if request['request_id'] in pending:
            del pending[request['request_id']]
            receipt['generated_msa_pending'] = pending
            if not await _publish_remote_transition(session, job, {
                    'provenance': dict(job.provenance or {}, remote_execution_receipt=receipt)}):
                return


async def _reconcile_remote_job_owned(session: AsyncSession, job: Job) -> bool:
    """Reconcile one running remote Job. Return true when local state changed."""
    if (job.queue_status not in {'cancelling', 'cancelled'} and job.status != 'cancelled'
            and job.remote_state in {'md_resume_requested', 'md_resume_uncertain'}):
        # Explicit same-operation recovery only; never replay uncertain science.
        return False
    job_id = str(job.id)
    # A cancellation after the output rename but before its DB commit must
    # restore the prior visible result, not leave an uncommitted generation.
    await _recover_result_generation(session, job)
    if job.queue_status not in {"cancelling", "cancelled"} and job.status != "cancelled" and job.remote_state in {'checkpoint_resume_requested', 'checkpoint_resume_uncertain'}:
        return await _recover_remote_checkpoint(session, job)
    pending = (job.provenance or {}).get('component_retry') or {}
    if job.queue_status not in {"cancelling", "cancelled"} and job.status != "cancelled" and job.remote_state in {'component_retry_requested', 'component_retry_uncertain'}:
        # Reconcile the durable operation BEFORE ordinary generation comparison.
        # Never auto-authorize a replacement or repeat a scientific start.
        _, _, _, _, edge, observed = await _observe_component_retry(session, job, pending)
        if edge is None:
            return False
        return await _accept_component_retry(session, job, pending, edge, observed)
    if job.status in {"completed", "failed", "cancelled"}:
        changed = await _recover_diagnostic_return(session, job)
        target = await _get_compact_target_or_none(session, str(job.execution_target_id))
        if job.status == "cancelled" and not job.remote_attempt_id:
            if job.nextflow_run_id and (job.params or {}).get("cancellation_receipt", {}).get("remote_stop_verified") is not True:
                # A run id without an attempt cannot be correlated to an
                # observed remote shutdown; leave its worker excluded.
                return changed
            return await _finish_remote_cancellation(session, job) or changed
        if job.status == "cancelled" and job.remote_attempt_id and (
                not job_has_claim(target, job)):
            # Compute can release its lease before local result return finishes.
            if job.remote_state == "cancelled":
                return changed
            return await _finish_remote_cancellation(session, job) or changed
        if not job_has_claim(target, job) or not job.remote_attempt_id:
            return changed
        if _target_confirmed_absent_inactive(target):
            if job.status == "cancelled":
                return await _finish_remote_cancellation(
                    session, job, allow_absent_target=True
                ) or changed
            released = await _publish_remote_transition(
                session, job, {"remote_state": job.remote_state}, release_lease=True
            )
            return released or changed
        identity = _pull_identity(job)
        try:
            observed = await remote_status(session, job)
        except RemoteStagingIncomplete:
            if job.status != "cancelled":
                raise
            # Cancelled while staging before any remote attempt ever prepared:
            # confirm local transfer quiescence and release the stale claim.
            if not await cancel_local_result_transfer(job, guard_owned=True):
                return changed
            return await _publish_remote_transition(session, job, {
                "status": "cancelled", "queue_status": "cancelled", "remote_state": "cancelled",
                "assigned_gpu": None, "params": release_scheduler_gpu_assignment(job.params),
                "completed_at": job.completed_at or datetime.utcnow(),
                "error_message": job.error_message or "Cancelled by user",
                "awaiting_input": False, "awaiting_stage": None, "awaiting_payload": {},
            }, release_lease=True) or changed
        except RemoteExecutionError:
            if job.status != "cancelled":
                raise
            # Stale status is not shutdown proof; still request the owned stop.
            await cancel_remote_job(job, guard_owned=True)
            return changed
        await session.rollback()
        job = await session.get(Job, job_id, populate_existing=True)
        target = await _get_compact_target_or_none(session, str(identity["execution_target_id"]))
        if (job is None or _pull_identity(job) != identity or
                job.status not in {"completed", "failed", "cancelled"} or
                not job_has_claim(target, job)):
            return changed
        if job.status == "cancelled":
            if observed.state not in TERMINAL_REMOTE_STATES or not observed.quiescent:
                # Retaining a lease is not cleanup: actively request stop.
                await cancel_remote_job(job, guard_owned=True)
                observed = await remote_status(session, job)
            if observed.state in TERMINAL_REMOTE_STATES and observed.quiescent:
                return await _finish_remote_cancellation(session, job, observed) or changed
            return changed
        if observed.state in TERMINAL_REMOTE_STATES and observed.quiescent:
            released = await _publish_remote_transition(session, job,
                {"remote_state": job.remote_state}, release_lease=True)
            return released or changed
        return changed
    if job.queue_status == "cancelling" and not job.remote_attempt_id and not job.nextflow_run_id:
        return await _finish_remote_cancellation(session, job)
    if job.remote_state == "returning" and job.queue_status != "cancelling":
        if not automatic_result_return_enabled(job):
            return await _pull_failure(session, job, "Result pull interrupted; choose Retry pull")
        if (job.provenance or {}).get("remote_result_resume_attempted") == _pull_identity(job):
            return await _pull_failure(session, job, "Automatic result pull recovery interrupted; choose Retry pull")
        # The previous controller may have died mid-transfer. The same attempt
        # guard and transfer journal resume it after the guard becomes free.
        return False
    if job.awaiting_stage == "remote_results" and job.queue_status != "cancelling":
        return False
    expected_run_id = str(job.nextflow_run_id or "")
    expected_attempt_id = str(job.remote_attempt_id or "")
    expected_target_id = str(job.execution_target_id or "")
    expected_authority = (job.execution_source_revision, job.execution_source_tree,
                          job.execution_bundle_sha256, job.provenance)
    if not expected_run_id or not expected_attempt_id:
        if job.queue_status == "cancelling" and not expected_run_id and not expected_attempt_id:
            return await _finish_remote_cancellation(session, job)
        if job.queue_status == "preparing" and _preparation_expired(job):
            return await fail_remote_prestart(session, job, "Remote preparation expired before durable attempt identity")
        return False
    reconcile_target = await _get_compact_target_or_none(session, expected_target_id)
    if job.queue_status == "cancelling" and _target_confirmed_absent_inactive(reconcile_target):
        return await _finish_remote_cancellation(session, job, allow_absent_target=True)
    if (
        job.status == "awaiting_input"
        and job.queue_status == "completed"
        and (reconcile_target is None or not reconcile_target.active or reconcile_target.state == "inactive")
    ):
        return False
    try:
        status = await remote_status(session, job)
    except RemoteStagingIncomplete as exc:
        return await fail_remote_prestart(session, job, str(exc))
    # Remote I/O can outlive a concurrent operator action. End the current read
    # transaction and reload local authority before any resume or publication.
    await session.rollback()
    current_job = await session.get(Job, job_id)
    if current_job is None:
        return False
    job = current_job
    if (
        str(job.nextflow_run_id or "") != expected_run_id
        or str(job.remote_attempt_id or "") != expected_attempt_id
        or str(job.execution_target_id or "") != expected_target_id
        or expected_authority != (job.execution_source_revision, job.execution_source_tree,
                                  job.execution_bundle_sha256, job.provenance)
    ):
        return False
    if job.status in {"cancelled", "completed", "failed"}:
        return False
    if job.queue_status == "cancelling":
        if status.state in TERMINAL_REMOTE_STATES and status.quiescent:
            return await _finish_remote_cancellation(session, job, status)
        # Delivery is not completion. Keep the original attempt/lease until a
        # subsequent owned observation proves all writers stopped.
        if not await _publish_remote_transition(session, job, {'remote_state': 'cancelling'}):
            return False
        await cancel_remote_job(job, guard_owned=True)
        status = await remote_status(session, job)
        if status.state in TERMINAL_REMOTE_STATES and status.quiescent:
            return await _finish_remote_cancellation(session, job, status)
        return False
    if status.state in TERMINAL_REMOTE_STATES and not getattr(status, "quiescent", False):
        return False
    if status.state == "awaiting_input":
        if job.remote_state in {"checkpoint_resume_requested", "checkpoint_resume_uncertain"}:
            return False  # An in-flight control command can still arrive; retain its lease.
        if not status.quiescent or not status.checkpoints:
            return False
        receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
        context = receipt.get('component_context_identity') or (job.provenance or {}).get('assignment_context') or {}
        if not status.boot_id:
            raise RemoteExecutionError('Remote review checkpoint has no observed boot identity')
        for checkpoint in status.checkpoints:
            if (checkpoint.get("attempt_id") != expected_attempt_id
                    or checkpoint.get("target_id") != expected_target_id
                    or not checkpoint.get('lease_id')
                    or (context.get('lease_id') and checkpoint['lease_id'] != context['lease_id'])
                    or not checkpoint.get("checkpoint_sha256") or not checkpoint.get("artifacts")):
                raise RemoteExecutionError("Remote review checkpoint identity is incomplete or foreign")
        if job.remote_state == "awaiting_input" and job.awaiting_input:
            # Rows missing (first attempt failed or predates this publisher): retry, at most once a minute.
            now = time.monotonic()
            if now - _review_row_attempts.get(str(job.id), -60.0) >= 60.0:
                _review_row_attempts[str(job.id)] = now
                await publish_remote_review_rows(session, job)
            return False
        receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
        receipt.update(boot_id=status.boot_id, generation=status.generation,
            continuation_lease_id=status.continuation_lease_id, plan_sha256=status.plan_sha256,
            native_output_directory=status.native_output_directory,
            started_at=status.started_at.isoformat() if status.started_at else None)
        published = await _publish_remote_transition(session, job, {
            "provenance": dict(job.provenance or {}, remote_execution_receipt=receipt),
            "status": "awaiting_input", "queue_status": "completed", "remote_state": "awaiting_input",
            "awaiting_input": True, "awaiting_stage": status.checkpoints[0]["stage"],
            "awaiting_payload": {"component_checkpoint": status.checkpoints[0],
                                 "component_checkpoints": status.checkpoints},
            "assigned_gpu": None,
            "params": release_scheduler_gpu_assignment(job.params),
        }, release_lease=True)
        if published:
            _review_row_attempts[str(job.id)] = time.monotonic()
            await publish_remote_review_rows(session, job)
        return published
    if (job.status, job.queue_status) not in {("running", "running"), ("queued", "preparing")}:
        return False
    if status.state == "prepared":
        if status.continuation_lease_id:
            return False  # Checkpoint command already owns the sole supervisor spawn.
        if job.remote_state in {"launch_requested", "launch_uncertain"}:
            # A prior start effect is ambiguous. Observation/cancellation only;
            # a prepared snapshot is not proof the command never arrived.
            return False
        target = await _get_compact_target_or_none(session, str(job.execution_target_id))
        if target is None:
            raise RemoteExecutionError("Remote execution target record is missing")
        connection, attempt_dir = _connection_for_attempt(target, job)
        await _verify_launch_runner(session, job, connection, target)
        from .targets import admit_target_resources
        resources = (job.provenance or {}).get('remote_execution_assignment', {}).get('resources') or {}
        required = resources.get('required') or {}
        if not required or not resources.get('admission'):
            raise RemoteExecutionError('Prepared recovery lacks retained resource admission')
        admission = await admit_target_resources(target, required_cpus=required['cpus'],
            required_memory_bytes=required['memory_bytes'], required_scratch_bytes=required.get('scratch_bytes', 0),
            gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
        if admission['devices'] != resources['admission'].get('devices'):
            raise RemoteExecutionError('Prepared recovery physical target devices changed')
        if not await _publish_remote_transition(session, job, {"remote_state": "launch_requested"}):
            return False
        await session.commit()
        try:
            response = await run_remote(
                connection,
                _worker_argv(connection, "run", attempt_dir),
                timeout=60,
            )
            status = _parse_status(response.stdout)
            if status.job_id != str(job.id) or status.attempt_id != str(job.remote_attempt_id):
                raise RemoteExecutionError("Resumed remote attempt does not match the BMS Job")
            if status.state not in {"running", *TERMINAL_REMOTE_STATES} or status.started_at is None:
                raise RemoteExecutionError("Resumed remote attempt has no valid started receipt")
        except Exception:
            await _publish_remote_transition(session, job, {"remote_state": "launch_uncertain"})
            raise
        started = await _publish_started_receipt(session, job, status)
        if not started:
            await cancel_remote_job(job, guard_owned=True)
        return started
    if job.queue_status == "preparing":
        if status.state in TERMINAL_REMOTE_STATES and status.quiescent and status.started_at is None:
            return await _publish_remote_transition(session, job, {
                "status": "failed", "queue_status": "failed", "remote_state": "launch_failed",
                "error_message": status.error or "Remote attempt stopped before starting",
                "completed_at": datetime.utcnow(), "assigned_gpu": None,
                "params": release_scheduler_gpu_assignment(job.params),
            }, release_lease=True)
        if status.started_at is None or status.state not in {"running", *TERMINAL_REMOTE_STATES}:
            return False
        return await _publish_started_receipt(session, job, status)
    if status.state not in TERMINAL_REMOTE_STATES:
        await _service_remote_external_inputs(session, job, status)
        if status.activity is not None:
            from .progress import publish_job_progress

            await publish_job_progress(session, job, phase="running", artifact=None,
                message="Running " + status.activity.stage, activity=status.activity)
        if job.remote_state == status.state:
            return False
        return await _publish_remote_transition(session, job, {"remote_state": status.state})
    if not status.result_manifest_sha256:
        if not await _acquire_remote_terminal_fence(session, job):
            return False
        job.status = JobStatus.FAILED.value
        job.queue_status = "failed"
        job.remote_state = "failed_integrity"
        job.error_message = (
            status.error
            or "Remote attempt reached terminal state without a terminal artifact manifest"
        )
        job.assigned_gpu = None
        job.params = release_scheduler_gpu_assignment(job.params)
        job.completed_at = job.completed_at or datetime.utcnow()
        provenance = dict(job.provenance or {})
        receipt = dict(provenance.get("remote_execution_receipt") or {})
        receipt.update(
            {
                "state": status.state,
                "completed_at": status.completed_at.isoformat() if status.completed_at else None,
                "exit_code": status.exit_code,
                "result_manifest_sha256": None,
                "integrity_failure": "missing_terminal_artifact_manifest",
            }
        )
        provenance["remote_execution_receipt"] = receipt
        job.provenance = provenance
        if str(job.model_id or "").lower() == "conformational_mapping":
            from services.conformational_mapping.persistence import terminalize_failed_request_for_job

            await terminalize_failed_request_for_job(session, job_id=str(job.id))
        await _release_remote_target_lease(session, job)
        await session.commit()
        return True
    provenance = dict(job.provenance or {})
    receipt = dict(provenance.get("remote_execution_receipt") or {})
    receipt.update(state=status.state, boot_id=status.boot_id, quiescent=status.quiescent, exit_code=status.exit_code,
        generation=status.generation, plan_sha256=status.plan_sha256,
        native_output_directory=status.native_output_directory,
        terminal_status=status.model_dump(mode='json'),
        completed_at=status.completed_at.isoformat() if status.completed_at else None,
        result_manifest_sha256=status.result_manifest_sha256, error=status.error)
    provenance["remote_execution_receipt"] = receipt
    if status.state != "succeeded" or status.exit_code != 0:
        published = await _publish_remote_transition(session, job, {
            "status": "failed", "queue_status": "failed", "remote_state": "failed",
            "provenance": provenance,
            "error_message": status.error or f"Remote workflow exited with code {status.exit_code}",
            "assigned_gpu": None, "params": release_scheduler_gpu_assignment(job.params),
            "completed_at": datetime.utcnow(),
        }, release_lease=True)
        if published and str(job.model_id or "").lower() == "conformational_mapping":
            from services.conformational_mapping.persistence import terminalize_failed_request_for_job

            await terminalize_failed_request_for_job(session, job_id=str(job.id))
            await session.commit()
        return published
    return await _publish_remote_transition(session, job, {
        "status": "awaiting_input", "queue_status": "completed",
        "awaiting_input": True, "awaiting_stage": "remote_results",
        "awaiting_payload": _pull_identity(job), "remote_state": "results_available",
        "provenance": provenance, "assigned_gpu": None,
        "params": release_scheduler_gpu_assignment(job.params), "error_message": None,
    }, release_lease=True)
    # Lineage only: never invoke native success or finalize_component_projection.


async def cancel_local_result_transfer(job: Job, *, timeout: float = 5.0, guard_owned: bool = False) -> bool:
    """Stop the manifest-addressed controller writer; absence alone is not proof.

    Called after durable cancellation intent. Recovery already holding the
    controller guard passes guard_owned=True. A live producer must either expose
    its supervisor or release that guard before absence can mean quiescence.
    """
    from .result_generation import staging_path, prepare_transfer
    from .transport import cancel_owned_transfer

    receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
    digest = receipt.get('result_manifest_sha256')
    try:
        # Generated-input preparation/uploads own the same controller guard
        # before a terminal result manifest exists. Their lifetime must join too.
        incoming = staging_path(job, digest) if digest else None
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            stopped = (await cancel_owned_transfer(incoming, timeout=max(0.01, deadline - asyncio.get_running_loop().time()))
                       if incoming is not None else None)
            if stopped is True:
                return True
            if guard_owned:
                if incoming is not None:
                    prepare_transfer(incoming)
                return True
            with _controller_attempt_guard(str(job.id)) as owned:
                if owned:
                    if incoming is not None:
                        prepare_transfer(incoming)
                    return True
            if asyncio.get_running_loop().time() >= deadline:
                return False
            # Bounded startup/guard handoff, not polling scientific Job state.
            await asyncio.sleep(0.05)
    except (OSError, ValueError):
        return False


async def cancel_remote_job(job: Job, *, graceful_timeout_seconds: float = 30.0, guard_owned: bool = False) -> bool:
    if not job.execution_target_id or not job.remote_attempt_id:
        return False
    local_quiescent = await cancel_local_result_transfer(job, timeout=min(5.0, graceful_timeout_seconds), guard_owned=guard_owned)
    async with async_session() as session:
        target = await _get_compact_target_or_none(session, str(job.execution_target_id))
        if target is None:
            return False
        try:
            connection, attempt_dir = _connection_for_attempt(target, job)
            response = await run_remote(
                connection,
                _worker_argv(
                    connection,
                    "cancel",
                    attempt_dir,
                    "--timeout-seconds",
                    str(max(1.0, graceful_timeout_seconds)),
                ),
                timeout=max(45.0, graceful_timeout_seconds + 20.0),
            )
        except (RemoteTransportError, RemoteExecutionError):
            return False
        status = _parse_status(response.stdout)
        if status.job_id != str(job.id) or status.attempt_id != str(job.remote_attempt_id):
            return False
        # Terminal state alone is not proof all attempt writers stopped.
        return local_quiescent and status.state in TERMINAL_REMOTE_STATES and getattr(status, "quiescent", False)


async def cancel_remote_run_id(
    nextflow_run_id: str,
    *,
    graceful_timeout_seconds: float = 30.0,
) -> bool:
    attempt_id = _remote_attempt_id(nextflow_run_id)
    async with async_session() as session:
        result = await session.execute(
            select(Job).where(
                Job.remote_attempt_id == attempt_id,
                Job.nextflow_run_id == nextflow_run_id,
            )
        )
        job = result.scalar_one_or_none()
        if job is None:
            return False
    return await cancel_remote_job(job, graceful_timeout_seconds=graceful_timeout_seconds)

# Focused submodule re-exports preserving the executor module facade.
from ._executor_continuations import (  # noqa: E402, F401
    pause_md_production,
    _pause_md_production_unlocked,
    _reacquire_remote_claim,
    resume_md_production,
    _resume_md_production_unlocked,
    _completed_optional_md_retry,
    retry_component_execution,
    _queue_local_component_retry,
    _observe_component_retry,
    _accept_component_retry,
    _retry_remote_component_owned,
    request_remote_checkpoint_resume,
    _request_remote_checkpoint_resume_owned,
    _recover_remote_checkpoint,
    retrieve_remote_checkpoint_review,
    prepare_checkpoint_successor,
    checkpoint_successor_id,
    claim_checkpoint_successor,
    publish_remote_review_rows,
)
from ._executor_results import (  # noqa: E402, F401
    _safe_result_path,
    _sha256_file,
    _verify_result_package,
    _prepare_local_result_staging,
    _fetch_result_manifest,
    collect_remote_results,
    _publish_result_generation,
    _recover_result_generation,
    _pull_identity,
    _pull_failure,
    request_remote_result_pull,
    _prove_pull_endpoint,
    _run_requested_pull,
    _retained_terminal_status,
    _native_result_view,
    _resequence_final_candidate_dir,
    retained_result_view,
    retained_result_file,
    _component_projection_context,
    _record_native_resource_execution,
    _maybe_prune_ingested_remote_attempt,
    _finalize_pulled_results,
)
from ._executor_diagnostics import (  # noqa: E402, F401
    request_remote_diagnostic_pull,
    _diagnostic_authority,
    _diagnostic_destination,
    _diagnostic_write_fence,
    _project_remote_diagnostics,
    _recover_diagnostic_return,
    _run_requested_diagnostics,
)
