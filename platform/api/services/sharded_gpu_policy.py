"""Shared multi-GPU sharding count, assignment, and per-GPU VRAM policy.

Single source of truth imported by native_components, gpu_orchestrator,
job_requests, job_submission, queue router, remote_execution, and nextflow.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SHARDED_GPU_MAX = 16
OPENDDE_CP_MAX = 8
BOLTZ_CP_MAX = 64

# Canonical parameter name + bounds per model_id
MODEL_GPU_COUNT_SPEC: dict[str, tuple[str, int, int]] = {
    "protenix": ("protenix_gpu_count", 1, SHARDED_GPU_MAX),
    "boltz2": ("boltz_gpu_count", 1, SHARDED_GPU_MAX),
    "boltz": ("boltz_gpu_count", 1, SHARDED_GPU_MAX),
    "esmfold2": ("esmfold2_gpu_count", 1, SHARDED_GPU_MAX),
    "opendde": ("opendde_cp_size", 1, OPENDDE_CP_MAX),
    "boltz_cp_experimental": ("bcp_size_cp", 1, BOLTZ_CP_MAX),
}

SHARDED_CUDA_PARAM_NAMES: tuple[str, ...] = (
    "protenix_gpu_count",
    "boltz_gpu_count",
    "esmfold2_gpu_count",
)


def parse_strict_gpu_count(
    raw: Any,
    *,
    param_name: str,
    minimum: int = 1,
    maximum: int = SHARDED_GPU_MAX,
    default: int = 1,
) -> int:
    """Strictly parse a GPU count parameter, rejecting booleans/floats/garbage."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if isinstance(raw, bool):
        raise ValueError(f"{param_name} must be an integer between {minimum} and {maximum}, not boolean")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text.isdigit():
            raise ValueError(f"{param_name} must be an integer between {minimum} and {maximum}, got {raw!r}")
        val = int(text)
    else:
        raise ValueError(f"{param_name} must be an integer between {minimum} and {maximum}, got {type(raw).__name__}")
    if val < minimum or val > maximum:
        raise ValueError(f"{param_name} must be between {minimum} and {maximum}, got {val}")
    return val


def _safe_int_gpu_count(raw: Any, *, default: int = 1, minimum: int = 1, maximum: int = 64) -> int:
    try:
        return parse_strict_gpu_count(raw, param_name="gpu_count", minimum=minimum, maximum=maximum, default=default)
    except ValueError:
        return default


def normalize_gpu_id_list(raw: Any) -> list[int]:
    """Normalize a GPU index list/csv/scalar into deduplicated non-negative ints preserving order."""
    if raw is None or isinstance(raw, bool):
        return []
    items: list[Any]
    if isinstance(raw, int):
        items = [raw]
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        items = [part.strip() for part in text.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return []
    out: list[int] = []
    for item in items:
        if isinstance(item, bool):
            continue
        try:
            idx = int(str(item).strip())
        except (TypeError, ValueError):
            continue
        if idx >= 0 and idx not in out:
            out.append(idx)
    return out


def resolve_requested_gpu_count(model_id: str | None, params: Mapping[str, Any] | None) -> int:
    """Return the required GPU count (>= 1) for a job's model_id and params."""
    p = params if isinstance(params, Mapping) else {}
    mid = str(model_id or "").strip().lower()

    if mid == "boltz_cp_experimental":
        raw = p.get("bcp_size_cp") if p.get("bcp_size_cp") is not None else p.get("size_cp")
        return _safe_int_gpu_count(raw, default=4, minimum=1, maximum=BOLTZ_CP_MAX)

    if mid == "opendde":
        return _safe_int_gpu_count(p.get("opendde_cp_size"), default=1, minimum=1, maximum=OPENDDE_CP_MAX)

    if mid == "protenix":
        return _safe_int_gpu_count(p.get("protenix_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX)

    if mid in ("boltz2", "boltz"):
        return _safe_int_gpu_count(p.get("boltz_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX)

    if mid == "esmfold2":
        return _safe_int_gpu_count(p.get("esmfold2_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX)

    if mid == "conformational_mapping":
        cm_req = p.get("cm_request")
        if isinstance(cm_req, Mapping):
            opendde_cfg = cm_req.get("opendde")
            if isinstance(opendde_cfg, Mapping) and opendde_cfg.get("cp_size") is not None:
                return _safe_int_gpu_count(opendde_cfg.get("cp_size"), default=1, minimum=1, maximum=OPENDDE_CP_MAX)
            protenix_cfg = cm_req.get("protenix")
            if isinstance(protenix_cfg, Mapping) and protenix_cfg.get("gpu_count") is not None:
                return _safe_int_gpu_count(protenix_cfg.get("gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX)
        # Direct param fallback
        if p.get("opendde_cp_size") is not None:
            return _safe_int_gpu_count(p.get("opendde_cp_size"), default=1, minimum=1, maximum=OPENDDE_CP_MAX)
        if p.get("protenix_gpu_count") is not None:
            return _safe_int_gpu_count(p.get("protenix_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX)
        return 1

    if mid in ("structure_prediction", "complex_prediction"):
        pred_method = str(p.get("pred_method") or "").strip().lower()
        if pred_method == "fold_cp":
            raw = p.get("bcp_size_cp") if p.get("bcp_size_cp") is not None else p.get("size_cp")
            return _safe_int_gpu_count(raw, default=4, minimum=1, maximum=BOLTZ_CP_MAX)
        if pred_method == "opendde":
            return _safe_int_gpu_count(p.get("opendde_cp_size"), default=1, minimum=1, maximum=OPENDDE_CP_MAX)
        if pred_method == "protenix":
            return _safe_int_gpu_count(p.get("protenix_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX)
        if pred_method == "boltz":
            return _safe_int_gpu_count(p.get("boltz_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX)
        if pred_method == "esmfold2":
            return _safe_int_gpu_count(p.get("esmfold2_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX)
        if pred_method == "boltz_protenix":
            return max(
                _safe_int_gpu_count(p.get("boltz_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX),
                _safe_int_gpu_count(p.get("protenix_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX),
            )
        return 1

    # Secondary workflows exposing sharded model controls (e.g. antibody_denovo, protein_modification_experimental)
    counts = [1]
    if p.get("opendde_cp_size") is not None:
        counts.append(_safe_int_gpu_count(p.get("opendde_cp_size"), default=1, minimum=1, maximum=OPENDDE_CP_MAX))
    if p.get("protenix_gpu_count") is not None:
        counts.append(_safe_int_gpu_count(p.get("protenix_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX))
    if p.get("boltz_gpu_count") is not None:
        counts.append(_safe_int_gpu_count(p.get("boltz_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX))
    if p.get("esmfold2_gpu_count") is not None:
        counts.append(_safe_int_gpu_count(p.get("esmfold2_gpu_count"), default=1, minimum=1, maximum=SHARDED_GPU_MAX))
    return max(counts)


def resolve_assigned_gpu_ids(job: Any) -> list[int]:
    """Return authoritative assigned GPU indices for a Job ORM/dict object."""
    assigned_gpus = getattr(job, "assigned_gpus", None)
    if assigned_gpus is None and isinstance(job, Mapping):
        assigned_gpus = job.get("assigned_gpus")
    ids = normalize_gpu_id_list(assigned_gpus)
    if ids:
        return ids

    provenance = getattr(job, "provenance", None)
    if provenance is None and isinstance(job, Mapping):
        provenance = job.get("provenance")
    if isinstance(provenance, Mapping):
        rea = provenance.get("remote_execution_assignment")
        if isinstance(rea, Mapping):
            rea_ids = normalize_gpu_id_list(rea.get("gpu_indices"))
            if rea_ids:
                return rea_ids

    assigned_gpu = getattr(job, "assigned_gpu", None)
    if assigned_gpu is None and isinstance(job, Mapping):
        assigned_gpu = job.get("assigned_gpu")
    if assigned_gpu is not None and not isinstance(assigned_gpu, bool):
        try:
            idx = int(assigned_gpu)
            if idx >= 0:
                return [idx]
        except (TypeError, ValueError):
            pass
    return []


def resolve_sharded_per_gpu_vram_mb(
    base_mb: float,
    activation_mb: float,
    gpu_count: int,
    *,
    comm_overhead_mb: int = 768,
    min_mb: int = 2000,
) -> int:
    """Compute per-GPU VRAM estimate when pair/activation tensors shard across N GPUs.

    Model weights (`base_mb`) remain replicated per GPU rank and are never divided.
    Pair/activation memory (`activation_mb`) shards across `gpu_count`, plus a
    conservative per-rank communication/halo overhead when `gpu_count > 1`.
    """
    n = max(1, int(gpu_count))
    if n == 1:
        return max(min_mb, int(base_mb + activation_mb))
    sharded = base_mb + (activation_mb / float(n)) + float(comm_overhead_mb)
    return max(min_mb, int(sharded))
