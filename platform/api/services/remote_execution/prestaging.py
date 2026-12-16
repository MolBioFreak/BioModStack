"""Non-blocking background pre-staging of the next queued job on busy remote targets (R13).

Hard invariants:
- Pre-staging NEVER alters job.status ('queued'), job.queue_status ('queued'),
  job.assigned_gpu (None), job.assigned_gpus (None), job.remote_state,
  job.error_message, or acquires any target lease / VRAM reservation.
- Strictly at most 1 active pre-staging task and at most 1 valid pre-staged
  queued job per remote target at a time.
- Any error during pre-staging is isolated (logged, temp staging cleaned up,
  never fails or blocks the queued job).
- Fast-path handoff verifies exact cryptographic envelope + target identity +
  source + GPU + boot_id match, transparently falling back to fresh staging on
  any drift.
"""
from __future__ import annotations

import asyncio
import contextvars
from dataclasses import replace as _replace_dc
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Sequence
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database import ExecutionTarget, Job, async_session
from paths import get_data_root
from services.execution_ownership import attach_scheduler_gpu_assignment

from .bundle import _canonical_bytes, current_source_identity, prepare_remote_bundle
from .claims import (
    IDENTITY_FIELDS,
    has_target_claims,
    outstanding_claim_clause,
    shared_assignment,
)
from .transport import RemoteConnection, run_remote

logger = logging.getLogger(__name__)

PRESTAGED_ATTEMPT_SCHEMA = "bms.remote-prestaged-attempt.v1"
PRESTAGED_ATTEMPT_PROVENANCE_KEY = "remote_prestaged_attempt"
ENV_REMOTE_PRESTAGE_ENABLED = "BMS_REMOTE_PRESTAGE_ENABLED"

_DISABLED_VALUES = frozenset({"0", "false", "off", "no"})
_HEX_CHARS = frozenset("0123456789abcdef")

# Per-target active background pre-staging task registry:
# target_id -> (job_id, asyncio.Task)
_ACTIVE_PRESTAGE_TASKS: dict[str, tuple[str, asyncio.Task[Any]]] = {}
_FAILED_PRESTAGE_COOLDOWN: dict[tuple[str, str], float] = {}
_PRESTAGE_FAILURE_COOLDOWN_SECONDS = 60.0
_PRESTAGE_CHECK_FENCE: contextvars.ContextVar[Callable[[], Awaitable[None]] | None] = (
    contextvars.ContextVar("bms_prestage_check_fence", default=None)
)


async def _load_compact_target(session: AsyncSession, target_id: str):
    from .targets import ExecutionTargetError, get_compact_target
    try:
        return await get_compact_target(session, str(target_id))
    except ExecutionTargetError:
        return None


class _PrestageSkipped(Exception):
    """Expected non-error reason to skip pre-staging this job."""


class _PrestageAborted(Exception):
    """Job or target state changed mid-prestage; abort without mutating DB."""


def is_remote_prestage_enabled() -> bool:
    """Return True unless BMS_REMOTE_PRESTAGE_ENABLED explicitly disables it."""
    raw = os.environ.get(ENV_REMOTE_PRESTAGE_ENABLED)
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in _DISABLED_VALUES


def active_prestage_tasks() -> dict[str, tuple[str, asyncio.Task[Any]]]:
    """Return a snapshot of currently running per-target pre-staging tasks."""
    result: dict[str, tuple[str, asyncio.Task[Any]]] = {}
    for target_id in list(_ACTIVE_PRESTAGE_TASKS):
        entry = _active_task_for_target(target_id)
        if entry is not None:
            result[target_id] = entry
    return result


def reset_prestage_registry() -> None:
    """Clear the in-memory per-target task registry (for clean test isolation)."""
    _ACTIVE_PRESTAGE_TASKS.clear()


def _active_task_for_target(target_id: str) -> tuple[str, asyncio.Task[Any]] | None:
    entry = _ACTIVE_PRESTAGE_TASKS.get(target_id)
    if entry is None:
        return None
    _, task = entry
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None
    if task.done() or (current_loop is not None and task.get_loop() is not current_loop):
        _ACTIVE_PRESTAGE_TASKS.pop(target_id, None)
        return None
    return entry


def target_identity_dict(target: Any) -> dict[str, Any]:
    """Return the canonical target endpoint identity tuple as a dict."""
    return {key: getattr(target, key, None) for key in IDENTITY_FIELDS}


def _is_sha256_hex(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in _HEX_CHARS for ch in value)
    )


def _is_canonical_uuid(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, TypeError):
        return False


def _has_verified_runner_identity(target: Any) -> bool:
    """Return True when target has complete endpoint identity and runner hashes."""
    if not all(
        isinstance(getattr(target, field, None), str) and str(getattr(target, field)).strip()
        for field in ("host", "username", "remote_root", "host_key_sha256")
    ):
        return False
    capabilities = getattr(target, "capabilities", None)
    if not isinstance(capabilities, dict):
        return False
    binding = capabilities.get("critical_runtime_binding")
    if isinstance(binding, dict):
        sha_map = binding.get("sha256")
        if isinstance(sha_map, dict):
            keys = ("runner", "nextflow") + (("python",) if "python" in sha_map else ())
            if all(_is_sha256_hex(sha_map.get(k)) for k in keys):
                return True
    return _is_sha256_hex(capabilities.get("runner_sha256")) and _is_sha256_hex(
        capabilities.get("nextflow_launcher_sha256")
    )


def _normalize_gpu_id_list(values: Any) -> list[int] | None:
    if not isinstance(values, list):
        return None
    normalized: list[int] = []
    for item in values:
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            return None
        normalized.append(int(item))
    return normalized


def _job_assigned_gpu_ids(job: Any) -> list[int]:
    provenance = getattr(job, "provenance", None)
    if isinstance(provenance, dict):
        assignment = provenance.get("remote_execution_assignment")
        if isinstance(assignment, dict):
            from_assignment = _normalize_gpu_id_list(assignment.get("gpu_indices"))
            if from_assignment is not None:
                return from_assignment
    from_col = _normalize_gpu_id_list(getattr(job, "assigned_gpus", None))
    if from_col is not None:
        return from_col
    assigned_gpu = getattr(job, "assigned_gpu", None)
    if isinstance(assigned_gpu, int) and not isinstance(assigned_gpu, bool) and assigned_gpu >= 0:
        return [int(assigned_gpu)]
    return []


def _bundle_gpu_ids(bundle: Any) -> list[int] | None:
    envelope = getattr(bundle, "envelope", None)
    env = getattr(envelope, "environment", None)
    if not isinstance(env, dict):
        return None
    raw_resources = env.get("BMS_TARGET_RESOURCES")
    if not isinstance(raw_resources, str):
        return None
    try:
        parsed = json.loads(raw_resources)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return _normalize_gpu_id_list(parsed.get("gpu_ids"))


def _normalize_bms_target_resources_for_fingerprint(raw: str) -> str:
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return raw
    if not isinstance(parsed, dict):
        return raw
    cleaned = {
        k: v
        for k, v in parsed.items()
        if k not in {"admission", "admission_required"}
    }
    return json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_bundle_launch_fingerprint(bundle: Any) -> str | None:
    """Compute canonical SHA-256 over every execution-significant field of a bundle.

    Covers attempt_id, job_id, target_id, source_revision, source_tree,
    source_archive_sha256, command, working_directory, output_directory,
    environment (including GPU IDs and required resources, excluding volatile
    admission timestamps), resource_monitor, expected_result_contract, path_map,
    and every file record (sha256, size_bytes, mode, role, link_target).
    Excludes only the wall-clock ``created_at`` timestamp.
    """
    envelope = getattr(bundle, "envelope", None)
    if envelope is None or not hasattr(envelope, "model_dump"):
        return None
    payload = envelope.model_dump(mode="json", by_alias=True)
    if not isinstance(payload, dict):
        return None
    payload.pop("created_at", None)
    env = payload.get("environment")
    if isinstance(env, dict):
        env_copy = dict(env)
        if isinstance(env_copy.get("BMS_TARGET_RESOURCES"), str):
            env_copy["BMS_TARGET_RESOURCES"] = _normalize_bms_target_resources_for_fingerprint(
                env_copy["BMS_TARGET_RESOURCES"]
            )
        payload["environment"] = env_copy
    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def is_prestaged_receipt_compatible(
    receipt: Any,
    *,
    job: Any,
    target: Any,
    expected_gpu_ids: list[int] | None = None,
    expected_source: tuple[str, str] | None = None,
) -> bool:
    """Preliminary validation before reusing a persisted remote_prestaged_attempt."""
    if not isinstance(receipt, dict):
        return False
    if receipt.get("schema") != PRESTAGED_ATTEMPT_SCHEMA:
        return False
    attempt_id = receipt.get("attempt_id")
    if not _is_canonical_uuid(attempt_id):
        return False
    if str(receipt.get("execution_target_id") or "") != str(getattr(target, "id", "") or ""):
        return False
    if receipt.get("target_identity") != target_identity_dict(target):
        return False
    remote_root = str(getattr(target, "remote_root", "") or "").rstrip("/")
    expected_attempt_dir = f"{remote_root}/attempts/{attempt_id}"
    if receipt.get("remote_attempt_dir") != expected_attempt_dir:
        return False
    envelope_sha = receipt.get("envelope_sha256")
    if not isinstance(envelope_sha, str) or not envelope_sha.strip():
        return False

    if expected_source is not None:
        exp_rev, exp_tree = expected_source
    else:
        exp_rev = getattr(job, "execution_source_revision", None)
        exp_tree = getattr(job, "execution_source_tree", None)
    if exp_rev and receipt.get("source_revision") != exp_rev:
        return False
    if exp_tree and receipt.get("source_tree") != exp_tree:
        return False

    receipt_boot = receipt.get("boot_id")
    if receipt_boot:
        target_meta = getattr(target, "provider_metadata", None)
        target_boot = target_meta.get("managed_boot_id") if isinstance(target_meta, dict) else None
        if target_boot and str(target_boot) != str(receipt_boot):
            return False
        job_prov = getattr(job, "provenance", None)
        assignment = job_prov.get("remote_execution_assignment") if isinstance(job_prov, dict) else None
        assignment_boot = assignment.get("boot_id") if isinstance(assignment, dict) else None
        if assignment_boot and str(assignment_boot) != str(receipt_boot):
            return False

    receipt_gpus = _normalize_gpu_id_list(receipt.get("gpu_ids"))
    if receipt.get("gpu_ids") is not None and receipt_gpus is None:
        return False
    actual_gpus = (
        list(expected_gpu_ids)
        if expected_gpu_ids is not None
        else _job_assigned_gpu_ids(job)
    )
    if receipt_gpus is not None and receipt_gpus != actual_gpus:
        return False

    return True


def match_prestaged_bundle(receipt: Any, bundle: Any) -> Any | None:
    """Verify exact cryptographic equivalence between a candidate bundle and a pre-staged receipt.

    Returns the bundle to launch (with ``created_at`` aligned to the staged
    remote envelope when the exact SHA-256 matches bit-for-bit), or ``None`` on
    any mismatch so launch transparently falls back to a fresh attempt.
    """
    if not isinstance(receipt, dict) or receipt.get("schema") != PRESTAGED_ATTEMPT_SCHEMA:
        return None
    if str(getattr(bundle, "attempt_id", "")) != str(receipt.get("attempt_id") or ""):
        return None
    if str(getattr(bundle, "remote_attempt_dir", "")) != str(receipt.get("remote_attempt_dir") or ""):
        return None
    envelope = getattr(bundle, "envelope", None)
    if envelope is None:
        return None
    if getattr(envelope, "source_revision", None) != receipt.get("source_revision"):
        return None
    if getattr(envelope, "source_tree", None) != receipt.get("source_tree"):
        return None
    for attr in ("remote_source_dir", "remote_runtime_dir"):
        rec_val = receipt.get(attr)
        bun_val = getattr(bundle, attr, None)
        if rec_val is not None and bun_val is not None and str(bun_val) != str(rec_val):
            return None

    receipt_gpus = _normalize_gpu_id_list(receipt.get("gpu_ids"))
    bundle_gpus = _bundle_gpu_ids(bundle)
    if receipt_gpus is not None and bundle_gpus is not None and bundle_gpus != receipt_gpus:
        return None

    current_fp = compute_bundle_launch_fingerprint(bundle)
    receipt_fp = receipt.get("launch_fingerprint_sha256")
    if receipt_fp is not None and current_fp is not None and current_fp != receipt_fp:
        return None

    expected_sha = receipt.get("envelope_sha256")
    if not isinstance(expected_sha, str) or not expected_sha:
        return None

    # Path 1: direct byte-identical envelope hash match (including deterministic/mocked bundles).
    if getattr(bundle, "envelope_sha256", None) == expected_sha:
        return bundle

    # Path 2: real RemoteExecutionEnvelope where only wall-clock created_at changed.
    # Re-apply the exact pre-staged created_at and prove full SHA-256 equality with
    # the execution-envelope.json already verified by `bms_remote_worker.py prepare`.
    raw_created_at = receipt.get("envelope_created_at")
    if (
        isinstance(raw_created_at, str)
        and raw_created_at.strip()
        and hasattr(envelope, "model_copy")
        and hasattr(envelope, "model_dump")
    ):
        try:
            prestaged_created_at = datetime.fromisoformat(raw_created_at.replace("Z", "+00:00"))
        except ValueError:
            return None
        aligned_envelope = envelope.model_copy(update={"created_at": prestaged_created_at})
        aligned_payload = _canonical_bytes(aligned_envelope.model_dump(mode="json", by_alias=True))
        aligned_sha = hashlib.sha256(aligned_payload).hexdigest()
        if aligned_sha == expected_sha:
            local_attempt_dir = getattr(bundle, "local_attempt_dir", None)
            if isinstance(local_attempt_dir, Path) and local_attempt_dir.is_dir():
                (local_attempt_dir / "execution-envelope.json").write_bytes(aligned_payload)
            return _replace_dc(
                bundle,
                envelope=aligned_envelope,
                envelope_sha256=aligned_sha,
            )

    return None


def _is_job_queued_for_prestage(job: Any) -> bool:
    if job is None:
        return False
    if getattr(job, "status", None) != "queued" or getattr(job, "queue_status", None) != "queued":
        return False
    if getattr(job, "paused", False):
        return False
    if getattr(job, "assigned_gpu", None) is not None:
        return False
    assigned_gpus = getattr(job, "assigned_gpus", None)
    if assigned_gpus not in (None, []):
        return False
    if (
        getattr(job, "started_at", None) is not None
        or getattr(job, "nextflow_run_id", None) is not None
        or getattr(job, "remote_attempt_id", None) is not None
    ):
        return False
    if shared_assignment(job):
        return False
    if str(getattr(job, "model_id", "") or "").strip().lower() == "nanopore":
        # Nanopore resource_monitor requires a claim lease_id before envelope sealing.
        return False
    output_dir = getattr(job, "child_output_dir", None) or getattr(job, "output_dir", None)
    if not isinstance(output_dir, str) or not output_dir.strip():
        return False
    return True


def _predict_prestage_gpu_ids(
    job: Any,
    target: Any,
    *,
    requested_gpu_ids: list[int] | None = None,
    required_gpus: int = 1,
    gpu_consuming: bool = True,
    busy_gpu_ids: list[int] | None = None,
) -> list[int]:
    if not gpu_consuming or getattr(job, "vram_estimate_mb", None) == 0:
        return []
    if requested_gpu_ids:
        return sorted(set(int(g) for g in requested_gpu_ids))
    pinned_gpu = getattr(job, "pinned_gpu", None)
    if isinstance(pinned_gpu, int) and not isinstance(pinned_gpu, bool) and pinned_gpu >= 0:
        return [int(pinned_gpu)]
    capabilities = getattr(target, "capabilities", None)
    gpu_count = int(capabilities.get("gpu_count") or 0) if isinstance(capabilities, dict) else 0
    if gpu_count <= 0:
        return []
    req = max(1, int(required_gpus or 1))
    if gpu_count == 1 and req == 1:
        return [0]
    valid_busy = sorted(
        set(int(g) for g in (busy_gpu_ids or []) if isinstance(g, int) and 0 <= g < gpu_count)
    )
    if len(valid_busy) >= req:
        return valid_busy[:req]
    return list(range(min(req, gpu_count)))


def _build_prestage_job_proxy(
    job: Job,
    *,
    target_id: str,
    gpu_ids: list[int],
    source_revision: str,
    source_tree: str,
) -> SimpleNamespace:
    """Create an in-memory read-only Job proxy so DB rows are never mutated."""
    raw_params = dict(job.params) if isinstance(job.params, dict) else {}
    proxy_params = (
        attach_scheduler_gpu_assignment(raw_params, int(gpu_ids[0]))
        if gpu_ids
        else dict(raw_params)
    )
    proxy_provenance = dict(job.provenance) if isinstance(job.provenance, dict) else {}
    proxy_provenance["remote_execution_assignment"] = {
        "gpu_indices": list(gpu_ids),
    }
    return SimpleNamespace(
        id=str(job.id),
        name=job.name,
        model_id=job.model_id,
        mode=job.mode,
        params=proxy_params,
        provenance=proxy_provenance,
        output_dir=job.output_dir,
        child_output_dir=job.child_output_dir,
        parent_job_id=job.parent_job_id,
        lineage_root_job_id=getattr(job, "lineage_root_job_id", None),
        batch_id=getattr(job, "batch_id", None),
        pinned_gpu=job.pinned_gpu,
        assigned_gpu=gpu_ids[0] if gpu_ids else None,
        assigned_gpus=list(gpu_ids) if gpu_ids else None,
        vram_estimate_mb=job.vram_estimate_mb,
        sequence_length=getattr(job, "sequence_length", None),
        execution_target_id=str(target_id),
        execution_source_revision=source_revision,
        execution_source_tree=source_tree,
        status="queued",
        queue_status="queued",
        remote_state=job.remote_state,
        remote_attempt_id=None,
        nextflow_run_id=None,
        retry_count=getattr(job, "retry_count", 0) or 0,
        created_at=getattr(job, "created_at", None),
    )


def _manifest_has_cold_cache_miss(manifest_path: Path) -> bool:
    """Return True when a prepared MSA manifest recorded a cold miss (`cache_hit: false`)."""
    if not manifest_path.is_file():
        return False
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return '"cache_hit": false' in text


async def _prepare_prestage_msa_on_controller(
    model_id: str,
    params: dict[str, Any],
    destination: Path,
    *,
    native_invocation: Any = None,
    check_fence: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Prepare controller-owned hosted MSA during background pre-staging without DB writes.

    Mirrors nextflow._prepare_launch_msa_on_controller while polling check_fence()
    so cancellation, claim acquisition, or target changes abort promptly. After a
    cold provider fetch populates the persistent MSA cache, re-packages once from
    the warm cache (0 HTTP calls) so prepared-msa/msa-inputs.json records
    `cache_hit: true` and matches launch-time bundle hashes bit-for-bit.
    """
    from biomodstack_msa_api import ClientConfig, PendingMSA, preparation_stop_scope
    from services.model_msa_handoff import prepare_launch_msa

    bindings = {"native_invocation": native_invocation} if native_invocation is not None else {}

    async def _run_prepare_once() -> dict[str, Any]:
        if check_fence is not None:
            await check_fence()
        stop = threading.Event()
        with preparation_stop_scope(stop):
            task = asyncio.create_task(
                asyncio.to_thread(prepare_launch_msa, model_id, params, destination, **bindings)
            )
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=1.0)
                if not done and check_fence is not None:
                    await check_fence()
            return await asyncio.shield(task)
        except BaseException:
            stop.set()
            if not task.done():
                try:
                    await asyncio.shield(task)
                except BaseException:
                    pass
            raise

    while True:
        try:
            prepared = await _run_prepare_once()
            break
        except PendingMSA as exc:
            raw_delay = (exc.operation or {}).get("retry_after_seconds", ClientConfig().poll_seconds)
            try:
                delay = float(raw_delay)
            except (TypeError, ValueError):
                delay = float(ClientConfig().poll_seconds)
            delay = min(15.0, max(0.5, delay))
            remaining = delay
            while remaining > 0:
                step = min(1.0, remaining)
                await asyncio.sleep(step)
                remaining -= step
                if check_fence is not None:
                    await check_fence()

    # If this pre-stage just populated the cache (cold fetch -> cache_hit: false),
    # re-seal prepared-msa once immediately from the warm persistent cache so
    # prepared-msa/msa-inputs.json is bit-identical to launch-time cache replay.
    if _manifest_has_cold_cache_miss(destination / "msa-inputs.json"):
        try:
            prepared = await _run_prepare_once()
        except PendingMSA:
            pass
    return prepared


async def _compile_prestage_invocation(
    job_proxy: Any,
) -> tuple[list[str], Any, dict[str, str]]:
    """Compile the native Nextflow invocation matching nextflow.launch_job."""
    from component_runtime import canonical_bytes
    from paths import get_container_dir, get_weights_root
    from services.boltz_launch_authority import build_authority as build_boltz_authority, transport as boltz_transport
    from services.colabfold_cuda_policy import (
        compute_policy_input_fingerprint,
        resolve_workflow_colabfold_cuda_flags,
    )
    from services.core_protein_scientific_contract import workflow_params
    from services.nextflow import (
        _apply_protenix_preflight,
        _bind_protenix_msa_transport,
        _is_opendde_job,
        _is_protenix_job,
        _resolve_launch_gpu_id,
        compile_job_nextflow_invocation,
        needs_component_runtime,
    )

    check_fence = _PRESTAGE_CHECK_FENCE.get()
    model_id = str(job_proxy.model_id or "")
    mode = str(getattr(job_proxy, "mode", None) or "")
    from services.storage_paths import resolve_storage_path
    output_dir = str(resolve_storage_path(str(job_proxy.child_output_dir or job_proxy.output_dir), data_dir=get_data_root()))
    launch_params = workflow_params(job_proxy, dict(job_proxy.params or {}))
    prov = job_proxy.provenance if isinstance(job_proxy.provenance, dict) else {}
    checkpoint_resume = bool(
        prov.get("component_md_resume")
        or prov.get("component_checkpoint_resume")
        or prov.get("component_retry")
    )
    is_protenix = _is_protenix_job(model_id, launch_params)
    is_opendde = _is_opendde_job(model_id, launch_params)
    if is_protenix:
        launch_params, _notes = _apply_protenix_preflight(launch_params)

    cf_target_id = str(getattr(job_proxy, "execution_target_id", None) or "").strip() or None
    cf_target_kind = "remote" if cf_target_id else "local"
    cf_res = resolve_workflow_colabfold_cuda_flags(
        model_id,
        launch_params,
        mode=mode,
        container_root=None if cf_target_id else get_container_dir(),
        weights_root=None if cf_target_id else get_weights_root(),
        require_installed=not bool(cf_target_id),
        target_kind=cf_target_kind,
        target_id=cf_target_id,
    )
    if cf_res.get("params_updates"):
        launch_params = {**launch_params, **cf_res["params_updates"]}
    cf_cache_key = (
        f"{getattr(job_proxy, 'id', '')}:"
        f"{compute_policy_input_fingerprint(model_id, launch_params, mode=mode, target_kind=cf_target_kind, target_id=cf_target_id)}"
    )
    cf_frozen = {**cf_res, "_policy_cache_key": cf_cache_key}

    gpu_id = _resolve_launch_gpu_id(job_proxy, launch_params, model_id)
    if gpu_id is not None:
        launch_params["gpu_id"] = gpu_id

    prepared_invocation = None
    msa_params = launch_params
    is_opendde_co_launch = (
        model_id == "protein_modification_experimental"
        and str(launch_params.get("pcad_backend") or launch_params.get("generator") or "").strip().lower() == "opendde_co"
    )
    if not checkpoint_resume and (
        model_id in {"protenix", "opendde", "boltz2", "boltz_cp_experimental"} or is_opendde_co_launch
    ):
        prepared_invocation = await asyncio.to_thread(
            compile_job_nextflow_invocation,
            job_proxy,
            launch_params,
            output_dir,
            cf_policy_decision=cf_frozen,
        )
        if needs_component_runtime(prepared_invocation):
            raise _PrestageSkipped("Component-runtime workflows require an admitted lease_id")
        await asyncio.to_thread(prepared_invocation.materialize_inputs, Path(output_dir))
        msa_params = {**launch_params, **prepared_invocation.native_parameters}

    if not checkpoint_resume and model_id not in {"family_msa_protein", "family_msa_nucleic"}:
        prepared_params = await _prepare_prestage_msa_on_controller(
            model_id,
            msa_params,
            Path(output_dir) / "prepared-msa",
            native_invocation=prepared_invocation,
            check_fence=check_fence,
        )
        if model_id == "esmfold2" and "esmf_msa_preparation" in prepared_params:
            prepared_params = {k: v for k, v in prepared_params.items() if k != "esmf_msa_preparation"}
        if prepared_invocation is None:
            launch_params = prepared_params
        else:
            launch_params = {
                **launch_params,
                **{
                    key: prepared_params[key]
                    for key in (
                        "protenix_prepared_msa_dir",
                        "protenix_prepared_msa_sha256",
                        "opendde_prepared_msa_dir",
                        "opendde_prepared_msa_sha256",
                        "boltz_prepared_msa_dir",
                        "boltz_prepared_msa_sha256",
                        "bcp_input_path",
                    )
                    if key in prepared_params
                },
            }

    if prepared_invocation is None:
        invocation = await asyncio.to_thread(
            compile_job_nextflow_invocation,
            job_proxy,
            launch_params,
            output_dir,
            cf_policy_decision=cf_frozen,
        )
        if needs_component_runtime(invocation):
            raise _PrestageSkipped("Component-runtime workflows require an admitted lease_id")
        await asyncio.to_thread(invocation.materialize_inputs, Path(output_dir))
    else:
        invocation = _bind_protenix_msa_transport(prepared_invocation, launch_params)

    # Mirror nextflow._compile_launch_nextflow_invocation read-only Boltz authority transport.
    boltz_authority = await asyncio.to_thread(build_boltz_authority, job_proxy, list(invocation.command))
    if boltz_authority is not None:
        authority_transport = await asyncio.to_thread(boltz_transport, boltz_authority)
        compiled_transport = {
            "protein_science_contract_revision": 1,
            **{
                flag.removeprefix("--"): value
                for flag, value in zip(authority_transport[::2], authority_transport[1::2])
            },
        }
        final_command = list(invocation.command) + ["--protein_science_contract_revision", "1"] + authority_transport
        invocation = _replace_dc(
            invocation,
            command=tuple(final_command),
            native_parameters_json=canonical_bytes({**invocation.native_parameters, **compiled_transport}),
        )

    remote_environment: dict[str, str] = {"NXF_ANSI_LOG": "false"}
    if is_protenix or is_opendde:
        remote_environment["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
    return list(invocation.command), invocation, remote_environment


def _extract_boot_id_from_prepare_output(stdout: str, target: Any) -> str | None:
    text = (stdout or "").strip()
    if text:
        try:
            raw = json.loads(text.splitlines()[-1])
            if isinstance(raw, dict):
                boot = raw.get("boot_id")
                if isinstance(boot, str) and boot.strip():
                    return boot.strip()
        except (ValueError, IndexError, TypeError):
            pass
    meta = getattr(target, "provider_metadata", None)
    if isinstance(meta, dict):
        managed = meta.get("managed_boot_id")
        if isinstance(managed, str) and managed.strip():
            return managed.strip()
    return None


def _safe_cleanup_local_bundle(bundle: Any, attempt_id: str | None) -> None:
    if bundle is not None:
        local_dir = getattr(bundle, "local_attempt_dir", None)
        if local_dir is not None:
            try:
                shutil.rmtree(Path(local_dir).parent, ignore_errors=True)
                return
            except Exception:
                pass
    if attempt_id and _is_canonical_uuid(attempt_id):
        shutil.rmtree(
            get_data_root() / "remote-execution" / "staging" / attempt_id,
            ignore_errors=True,
        )


async def best_effort_prune_remote_prestaged_dir(
    connection: RemoteConnection,
    *,
    attempt_id: str,
    remote_attempt_dir: str,
    session_factory: Any = None,
) -> bool:
    """Safely remove an unlaunched/stale pre-staged remote attempt directory.

    Never raises and never removes a directory referenced by any Job's active
    ``remote_attempt_id``.
    """
    if not _is_canonical_uuid(attempt_id):
        return False
    expected_dir = f"{connection.remote_root.rstrip('/')}/attempts/{attempt_id}"
    if remote_attempt_dir != expected_dir:
        return False
    try:
        if session_factory is not None:
            async with session_factory() as session:
                referenced = (
                    await session.execute(
                        select(Job.id).where(Job.remote_attempt_id == attempt_id).limit(1)
                    )
                ).first()
                if referenced is not None:
                    return False
        await run_remote(connection, ["rm", "-rf", "--", expected_dir], timeout=30)
        return True
    except Exception as exc:
        logger.debug(
            "[REMOTE PRESTAGE] Best-effort remote cleanup skipped for %s: %s",
            expected_dir,
            exc,
        )
        return False


async def clear_prestaged_attempt(
    session: AsyncSession,
    job: Job,
    *,
    best_effort_prune_remote: bool = False,
    target: ExecutionTarget | None = None,
    session_factory: Any = None,
) -> bool:
    """Optimistically remove a stale remote_prestaged_attempt receipt from a Job."""
    if not isinstance(job.provenance, dict) or PRESTAGED_ATTEMPT_PROVENANCE_KEY not in job.provenance:
        return False
    original_provenance = dict(job.provenance)
    receipt = original_provenance.get(PRESTAGED_ATTEMPT_PROVENANCE_KEY)
    new_provenance = {
        k: v for k, v in original_provenance.items() if k != PRESTAGED_ATTEMPT_PROVENANCE_KEY
    }
    with session.no_autoflush:
        result = await session.execute(
            update(Job)
            .where(
                Job.id == str(job.id),
                Job.provenance == original_provenance,
            )
            .values(provenance=new_provenance)
            .execution_options(synchronize_session=False)
        )
    if int(result.rowcount or 0) != 1:
        await session.rollback()
        return False
    await session.commit()
    job.provenance = new_provenance
    if best_effort_prune_remote and isinstance(receipt, dict):
        attempt_id = str(receipt.get("attempt_id") or "")
        remote_attempt_dir = str(receipt.get("remote_attempt_dir") or "")
        if attempt_id and remote_attempt_dir and job.remote_attempt_id != attempt_id:
            prune_target = target
            if prune_target is None and receipt.get("execution_target_id"):
                prune_target = await session.get(
                    ExecutionTarget,
                    str(receipt["execution_target_id"]),
                )
            if (
                prune_target is not None
                and prune_target.active
                and prune_target.state == "ready"
                and receipt.get("target_identity") == target_identity_dict(prune_target)
            ):
                try:
                    connection = RemoteConnection.from_target(prune_target)
                    await best_effort_prune_remote_prestaged_dir(
                        connection,
                        attempt_id=attempt_id,
                        remote_attempt_dir=remote_attempt_dir,
                        session_factory=session_factory,
                    )
                except Exception:
                    pass
    return True


async def prestage_remote_job(
    session_factory: Any,
    *,
    job_id: str,
    target_id: str,
    gpu_ids: list[int] | None = None,
    current_source: tuple[str, str] | None = None,
) -> dict[str, Any] | None:
    """Stage and prepare a queued Job onto a busy ready remote target without claiming it."""
    if not is_remote_prestage_enabled():
        return None

    from .executor import (
        _cached_ont_work_attempt,
        _stage_bundle,
        _verify_remote_runner,
        _worker_argv,
    )
    from .targets import is_execution_target_pool

    factory = session_factory or async_session
    bundle: Any = None
    attempt_id: str | None = None
    connection: RemoteConnection | None = None
    remote_staged = False
    committed = False

    try:
        async with factory() as session:
            job = await session.get(Job, str(job_id), populate_existing=True)
            target = await _load_compact_target(session, str(target_id))
            if not _is_job_queued_for_prestage(job):
                return None
            if (
                target is None
                or not target.active
                or target.state != "ready"
                or not _has_verified_runner_identity(target)
            ):
                return None
            job_target_id = str(job.execution_target_id or "").strip()
            if job_target_id != str(target.id) and not is_execution_target_pool(job_target_id):
                return None

            can_rebind_source = (
                job.parent_job_id is None
                and job.remote_attempt_id is None
                and job.execution_bundle_sha256 is None
            )
            if can_rebind_source or not (job.execution_source_revision and job.execution_source_tree):
                if current_source is not None:
                    source_revision, source_tree = current_source
                else:
                    source_revision, source_tree = await asyncio.to_thread(current_source_identity)
            else:
                source_revision = str(job.execution_source_revision)
                source_tree = str(job.execution_source_tree)

            predicted_gpu_ids = (
                list(gpu_ids)
                if gpu_ids is not None
                else _predict_prestage_gpu_ids(job, target)
            )
            existing_receipt = (
                job.provenance.get(PRESTAGED_ATTEMPT_PROVENANCE_KEY)
                if isinstance(job.provenance, dict)
                else None
            )
            if is_prestaged_receipt_compatible(
                existing_receipt,
                job=job,
                target=target,
                expected_gpu_ids=predicted_gpu_ids,
                expected_source=(source_revision, source_tree),
            ):
                return dict(existing_receipt)

            original_execution_target_id = job.execution_target_id
            original_params = dict(job.params) if isinstance(job.params, dict) else job.params
            original_provenance = (
                dict(job.provenance) if isinstance(job.provenance, dict) else job.provenance
            )
            original_identity = target_identity_dict(target)
            original_caps = target.capabilities if isinstance(target.capabilities, dict) else {}
            original_runner_pair = (
                original_caps.get("runner_sha256"),
                original_caps.get("nextflow_launcher_sha256"),
            )
            connection = RemoteConnection.from_target(target)
            cached_work_attempt_id = await _cached_ont_work_attempt(session, job)
            job_proxy = _build_prestage_job_proxy(
                job,
                target_id=str(target.id),
                gpu_ids=predicted_gpu_ids,
                source_revision=source_revision,
                source_tree=source_tree,
            )
            prestage_resident_info: dict[str, Any] | None = None
            if len(predicted_gpu_ids) == 1:
                try:
                    from .executor import (
                        _ACTIVE_REMOTE_RESIDENT_POOLS,
                        _import_cf_resident_pool,
                    )
                    pool_mod = _import_cf_resident_pool()
                    if pool_mod.is_resident_serve_enabled():
                        gid = str(predicted_gpu_ids[0])
                        job_spec = pool_mod.extract_job_resident_model_spec(job_proxy, gpu_id=gid)
                        if job_spec is not None:
                            tracked = _ACTIVE_REMOTE_RESIDENT_POOLS.get((str(target.id), gid))
                            same_tracked = (
                                tracked is not None
                                and tracked.get("family") == job_spec.family
                                and tracked.get("weights_bundle_id") == job_spec.weights_bundle_id
                                and bool(tracked.get("no_fp8", False)) == bool(job_spec.no_fp8)
                            )
                            retain = same_tracked
                            if not retain:
                                q_rows = [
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
                                retain = bool(
                                    pool_mod.should_retain_resident_model(
                                        str(target.id),
                                        job_spec,
                                        q_rows,
                                        exclude_job_id=str(job_proxy.id),
                                    )
                                )
                            if retain:
                                prestage_resident_info = {
                                    "pool_root": f"{connection.remote_root}/resident-serve",
                                    "family": job_spec.family,
                                    "weights_bundle_id": job_spec.weights_bundle_id,
                                    "no_fp8": job_spec.no_fp8,
                                    "gpu_id": gid,
                                    "slot_index": 0,
                                }
                except Exception:
                    prestage_resident_info = None
            # Release read transaction before compilation / SSH work.
            await session.commit()

        async def check_fence() -> None:
            async with factory() as authority:
                cur_job = await authority.get(Job, str(job_id), populate_existing=True)
                cur_target = await _load_compact_target(authority, str(target_id))
                cur_caps = (
                    cur_target.capabilities
                    if cur_target is not None and isinstance(cur_target.capabilities, dict)
                    else {}
                )
                valid = (
                    _is_job_queued_for_prestage(cur_job)
                    and cur_job.execution_target_id == original_execution_target_id
                    and (
                        (cur_job.params is None and original_params is None)
                        or (dict(cur_job.params or {}) == dict(original_params or {}))
                    )
                    and cur_target is not None
                    and cur_target.active is True
                    and cur_target.state == "ready"
                    and target_identity_dict(cur_target) == original_identity
                    and (
                        cur_caps.get("runner_sha256"),
                        cur_caps.get("nextflow_launcher_sha256"),
                    )
                    == original_runner_pair
                )
            if not valid:
                raise _PrestageAborted("Queued job or remote target state changed during pre-staging")

        await check_fence()
        fence_token = _PRESTAGE_CHECK_FENCE.set(check_fence)
        try:
            command, native_invocation, remote_environment = await _compile_prestage_invocation(
                job_proxy
            )
        finally:
            _PRESTAGE_CHECK_FENCE.reset(fence_token)
        await check_fence()
        await _verify_remote_runner(connection, target)
        await check_fence()

        attempt_id = str(uuid.uuid4())
        prestage_bundle_kwargs: dict[str, Any] = {
            "job": job_proxy,
            "target": target,
            "command": command,
            "native_invocation": native_invocation,
            "environment": remote_environment,
            "attempt_id": attempt_id,
            "cached_work_attempt_id": cached_work_attempt_id,
        }
        if prestage_resident_info is not None:
            import inspect as _inspect
            try:
                _sig = _inspect.signature(prepare_remote_bundle)
                if "resident_serve_info" in _sig.parameters:
                    prestage_bundle_kwargs["resident_serve_info"] = prestage_resident_info
            except (TypeError, ValueError):
                pass
        bundle = await asyncio.to_thread(
            prepare_remote_bundle,
            **prestage_bundle_kwargs,
        )
        await check_fence()
        await _stage_bundle(connection, bundle, check_fence=check_fence)
        remote_staged = True
        await check_fence()

        prep_response = await run_remote(
            connection,
            _worker_argv(connection, "prepare", bundle.remote_attempt_dir),
            timeout=300,
        )
        observed_boot_id = _extract_boot_id_from_prepare_output(
            getattr(prep_response, "stdout", ""),
            target,
        )

        receipt: dict[str, Any] = {
            "schema": PRESTAGED_ATTEMPT_SCHEMA,
            "attempt_id": str(bundle.attempt_id),
            "execution_target_id": str(target.id),
            "target_identity": original_identity,
            "boot_id": observed_boot_id,
            "envelope_sha256": str(bundle.envelope_sha256),
            "source_revision": str(bundle.envelope.source_revision),
            "source_tree": str(bundle.envelope.source_tree),
            "remote_attempt_dir": str(bundle.remote_attempt_dir),
            "remote_source_dir": str(getattr(bundle, "remote_source_dir", "") or ""),
            "remote_runtime_dir": str(getattr(bundle, "remote_runtime_dir", "") or ""),
            "gpu_ids": list(predicted_gpu_ids),
            "prepared_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        fingerprint = compute_bundle_launch_fingerprint(bundle)
        if fingerprint is not None:
            receipt["launch_fingerprint_sha256"] = fingerprint
        env_created_at = getattr(bundle.envelope, "created_at", None)
        if isinstance(env_created_at, datetime):
            receipt["envelope_created_at"] = env_created_at.isoformat()
        elif isinstance(env_created_at, str) and env_created_at:
            receipt["envelope_created_at"] = env_created_at

        new_provenance = dict(original_provenance or {})
        new_provenance[PRESTAGED_ATTEMPT_PROVENANCE_KEY] = receipt

        async with factory() as session:
            cur_target = await _load_compact_target(session, str(target_id))
            if (
                cur_target is None
                or not cur_target.active
                or cur_target.state != "ready"
                or target_identity_dict(cur_target) != original_identity
            ):
                raise _PrestageAborted("Target identity changed before pre-stage commit")
            params_clause = (
                Job.params.is_(None)
                if original_params is None
                else (Job.params == original_params)
            )
            prov_clause = (
                Job.provenance.is_(None)
                if original_provenance is None
                else (Job.provenance == original_provenance)
            )
            with session.no_autoflush:
                result = await session.execute(
                    update(Job)
                    .where(
                        Job.id == str(job_id),
                        Job.status == "queued",
                        Job.queue_status == "queued",
                        Job.paused.is_(False),
                        Job.assigned_gpu.is_(None),
                        Job.started_at.is_(None),
                        Job.nextflow_run_id.is_(None),
                        Job.remote_attempt_id.is_(None),
                        Job.execution_target_id == original_execution_target_id,
                        params_clause,
                        prov_clause,
                        ~outstanding_claim_clause(),
                    )
                    .values(provenance=new_provenance)
                    .execution_options(synchronize_session=False)
                )
            if int(result.rowcount or 0) != 1:
                await session.rollback()
                raise _PrestageAborted("Queued job changed before pre-stage CAS commit")
            await session.commit()

        committed = True
        logger.info(
            "[REMOTE PRESTAGE] Prepared queued job %s on %s as attempt %s (gpus=%s)",
            job_id,
            target_id,
            receipt["attempt_id"],
            predicted_gpu_ids,
        )
        return receipt
    except (_PrestageSkipped, _PrestageAborted) as exc:
        logger.debug("[REMOTE PRESTAGE] Skipped/aborted job %s on %s: %s", job_id, target_id, exc)
        return None
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        import time
        _FAILED_PRESTAGE_COOLDOWN[(str(target_id), str(job_id))] = time.monotonic() + _PRESTAGE_FAILURE_COOLDOWN_SECONDS
        logger.warning(
            "[REMOTE PRESTAGE] Best-effort pre-staging failed for job %s on %s (leaving queued untouched): %s",
            job_id,
            target_id,
            exc,
        )
        return None
    finally:
        await asyncio.to_thread(_safe_cleanup_local_bundle, bundle, attempt_id)
        if remote_staged and not committed and connection is not None and bundle is not None:
            await best_effort_prune_remote_prestaged_dir(
                connection,
                attempt_id=str(bundle.attempt_id),
                remote_attempt_dir=str(bundle.remote_attempt_dir),
                session_factory=factory,
            )


async def _find_target_prestaged_jobs(
    session: AsyncSession,
    target: ExecutionTarget,
    *,
    current_source: tuple[str, str] | None = None,
) -> tuple[str | None, list[Job]]:
    """Return (valid_prestaged_queued_job_id, stale_jobs_to_clear) for target."""
    from db_dialect import json_text
    from .targets import is_execution_target_pool

    rows = (
        await session.execute(
            select(Job).where(
                json_text(Job.provenance, PRESTAGED_ATTEMPT_PROVENANCE_KEY, "execution_target_id")
                == str(target.id)
            )
        )
    ).scalars().all()
    valid_job_id: str | None = None
    stale_jobs: list[Job] = []
    for row in rows:
        prov = row.provenance if isinstance(row.provenance, dict) else {}
        receipt = prov.get(PRESTAGED_ATTEMPT_PROVENANCE_KEY)
        if not isinstance(receipt, dict):
            continue
        if (
            _is_job_queued_for_prestage(row)
            and (
                str(row.execution_target_id or "") == str(target.id)
                or is_execution_target_pool(row.execution_target_id)
            )
        ):
            expected_source = current_source
            if expected_source is None and row.execution_source_revision and row.execution_source_tree:
                expected_source = (row.execution_source_revision, row.execution_source_tree)
            receipt_gpus = _normalize_gpu_id_list(receipt.get("gpu_ids"))
            if is_prestaged_receipt_compatible(
                receipt,
                job=row,
                target=target,
                expected_gpu_ids=receipt_gpus,
                expected_source=expected_source,
            ):
                if valid_job_id is None:
                    valid_job_id = str(row.id)
                continue
        elif row.status in {"cancelled", "failed", "completed"} or (
            row.status == "queued"
            and row.queue_status == "queued"
            and str(row.execution_target_id or "") != str(target.id)
            and not is_execution_target_pool(row.execution_target_id)
        ):
            if row.remote_attempt_id != receipt.get("attempt_id"):
                stale_jobs.append(row)
    return valid_job_id, stale_jobs


async def _busy_gpu_ids_for_target(session: AsyncSession, target_id: str) -> list[int]:
    rows = (
        await session.execute(
            select(Job.assigned_gpu, Job.assigned_gpus, Job.provenance).where(
                Job.execution_target_id == str(target_id),
                outstanding_claim_clause(),
            )
        )
    ).all()
    gpus: set[int] = set()
    for assigned_gpu, assigned_gpus, prov in rows:
        if isinstance(prov, dict):
            assignment = prov.get("remote_execution_assignment")
            if isinstance(assignment, dict):
                from_a = _normalize_gpu_id_list(assignment.get("gpu_indices"))
                if from_a:
                    gpus.update(from_a)
                    continue
        from_c = _normalize_gpu_id_list(assigned_gpus)
        if from_c:
            gpus.update(from_c)
        elif isinstance(assigned_gpu, int) and not isinstance(assigned_gpu, bool) and assigned_gpu >= 0:
            gpus.add(int(assigned_gpu))
    return sorted(gpus)


async def maybe_schedule_remote_prestage(
    session: AsyncSession,
    *,
    target: ExecutionTarget,
    job: Job,
    session_factory: Any = None,
    gpu_ids: list[int] | None = None,
    requested_gpu_ids: list[int] | None = None,
    required_gpus: int = 1,
    gpu_consuming: bool = True,
    current_source: tuple[str, str] | None = None,
) -> asyncio.Task[Any] | None:
    """Schedule non-blocking background pre-staging of one queued job on a busy target.

    Enforces:
    - BMS_REMOTE_PRESTAGE_ENABLED kill-switch
    - target active, ready, verified runner identity, and currently busy (has active claims)
    - strictly at most 1 in-flight pre-staging task and 1 valid pre-staged queued job per target
    """
    if not is_remote_prestage_enabled():
        return None
    if (
        target is None
        or not getattr(target, "active", False)
        or getattr(target, "state", None) != "ready"
        or not _has_verified_runner_identity(target)
    ):
        return None
    if not _is_job_queued_for_prestage(job):
        return None

    target_id = str(target.id)
    if _active_task_for_target(target_id) is not None:
        return None

    if not await has_target_claims(session, target_id):
        return None

    valid_job_id, stale_jobs = await _find_target_prestaged_jobs(
        session,
        target,
        current_source=current_source,
    )
    factory = session_factory or async_session
    for stale_job in stale_jobs:
        try:
            await clear_prestaged_attempt(
                session,
                stale_job,
                best_effort_prune_remote=False,
                target=target,
                session_factory=factory,
            )
        except Exception:
            pass
    if valid_job_id is not None:
        return None

    if gpu_ids is not None:
        predicted_gpu_ids = list(gpu_ids)
    else:
        busy_gpus = await _busy_gpu_ids_for_target(session, target_id)
        predicted_gpu_ids = _predict_prestage_gpu_ids(
            job,
            target,
            requested_gpu_ids=requested_gpu_ids,
            required_gpus=required_gpus,
            gpu_consuming=gpu_consuming,
            busy_gpu_ids=busy_gpus,
        )

    # Re-check registry immediately before spawning (no awaits after this point).
    if _active_task_for_target(target_id) is not None:
        return None

    job_id = str(job.id)
    task: asyncio.Task[Any] = asyncio.create_task(
        prestage_remote_job(
            factory,
            job_id=job_id,
            target_id=target_id,
            gpu_ids=predicted_gpu_ids,
            current_source=current_source,
        ),
        name=f"remote-prestage:{target_id}:{job_id}",
    )
    entry = (job_id, task)
    _ACTIVE_PRESTAGE_TASKS[target_id] = entry

    def _on_done(done_task: asyncio.Task[Any]) -> None:
        if _ACTIVE_PRESTAGE_TASKS.get(target_id) == entry:
            _ACTIVE_PRESTAGE_TASKS.pop(target_id, None)
        if not done_task.cancelled():
            exc = done_task.exception()
            if exc is not None:
                logger.warning(
                    "[REMOTE PRESTAGE] Background task error for %s on %s: %s",
                    job_id,
                    target_id,
                    exc,
                )

    task.add_done_callback(_on_done)
    return task


async def maybe_schedule_remote_prestaging(
    session: AsyncSession,
    candidates: Sequence[dict[str, Any]],
    *,
    session_factory: Any = None,
    current_source: tuple[str, str] | None = None,
) -> dict[str, asyncio.Task[Any]]:
    """Orchestrator dispatch hook: schedule at most one pre-staging task per busy target."""
    if not is_remote_prestage_enabled() or not candidates:
        return {}

    scheduled: dict[str, asyncio.Task[Any]] = {}
    checked_targets: set[str] = set()
    scheduled_jobs: set[str] = set()
    for item in candidates:
        target = item.get("target")
        job = item.get("job")
        if target is None or job is None:
            continue
        if not _is_job_queued_for_prestage(job):
            continue
        target_id = str(getattr(target, "id", "") or "")
        job_id = str(getattr(job, "id", "") or "")
        if not target_id or not job_id or target_id in checked_targets or job_id in scheduled_jobs:
            continue
        import time
        cooldown_until = _FAILED_PRESTAGE_COOLDOWN.get((target_id, job_id), 0.0)
        if cooldown_until > time.monotonic():
            continue
        checked_targets.add(target_id)
        task = await maybe_schedule_remote_prestage(
            session,
            target=target,
            job=job,
            session_factory=session_factory,
            requested_gpu_ids=item.get("requested_gpu_ids"),
            required_gpus=int(item.get("required_gpus", 1) or 1),
            gpu_consuming=bool(item.get("gpu_consuming", True)),
            current_source=current_source,
        )
        if task is not None:
            scheduled[target_id] = task
            scheduled_jobs.add(job_id)
    return scheduled

maybe_prestage_next_remote_job = maybe_schedule_remote_prestage
