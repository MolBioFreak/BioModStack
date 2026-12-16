"""
GPU Orchestrator Service

A background service that manages GPU job scheduling using bin-packing.
Runs alongside the FastAPI server and polls for pending jobs.

Key Features:
- VRAM-aware bin-packing (First Fit Decreasing)
- Multi-job per GPU (packs until target fill reached)
- User-configurable target VRAM fill via slider
- GPU enable/disable support
- OOM detection and retry handling
"""

import asyncio
import json
import logging
import math
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import List, Dict, Tuple, Optional, Any, Sequence
from dataclasses import dataclass, replace

# Will be imported when integrated with FastAPI
# from database import Job, async_session
# from services.nextflow import launch_nextflow_job

logger = logging.getLogger(__name__)

CODE_ROOT = Path(__file__).resolve().parents[3]


from antibody_pipeline_contract import is_antibody_pipeline_mode
from database import (
    LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY,
    LAUNCH_CONTEXT_BINDING_PROVENANCE_SCHEMA,
)
from services.sharded_gpu_policy import (
    resolve_assigned_gpu_ids,
    resolve_requested_gpu_count,
    resolve_sharded_per_gpu_vram_mb,
)
from services.execution_ownership import (
    ExecutionOwnershipError,
    cancellation_intent_requested,
    latest_started_execution_attempt,
    parse_unit_identity,
    release_scheduler_gpu_assignment,
    show_unit_properties,
    unit_has_empty_cgroup,
)
from services.gpu_config import read_scheduler_config, mutate_scheduler_config
from services.gpu_metadata import GPU_CAPABILITIES
from services.gpu_stage_activity import job_uses_assigned_gpu
from services.resource_usage_evidence import (
    GLOBAL_DISPATCH_AUTHORITY_PARAM,
    GLOBAL_RESOURCE_ADMISSION_PARAM,
    ResourceUsageEvidenceError,
    attach_pre_spawn_nonexecution_receipt,
    materialize_scheduler_dispatch_authority,
)
from services.stage_review import (
    has_stage_gate,
    nextflow_history_status,
    nextflow_history_status_for_run_dir,
    refresh_gate_payload,
    resolve_nextflow_run_dir,
)
from services.workflow_adapter import workflow_adapter_enabled, workflow_adapter_lane


def _publish_pre_spawn_launch_failure(
    job: Any,
    *,
    error: Exception,
    completed_at: datetime | str,
) -> bool:
    """Publish terminal zero-use evidence before releasing a scheduler claim."""

    if cancellation_intent_requested(job):
        return False
    params = _normalize_job_params(getattr(job, "params", None))
    if params.get("execution_attempts") not in (None, []):
        return False
    if str(getattr(job, "nextflow_run_id", "") or "").strip():
        return False
    current_status = str(getattr(job, "status", "") or "").strip().lower()
    if current_status in {"completed", "awaiting_input"}:
        return False
    terminal_statuses = {"cancelled", "canceled", "completed", "failed", "awaiting_input"}
    evidence_completed_at: datetime | str = completed_at
    if current_status not in terminal_statuses:
        job.status = "failed"
        job.queue_status = "failed"
        job.completed_at = completed_at
        job.error_message = str(error)
    else:
        persisted_completed_at = getattr(job, "completed_at", None)
        if not (
            isinstance(persisted_completed_at, datetime)
            or isinstance(persisted_completed_at, str) and persisted_completed_at
        ):
            return False
        evidence_completed_at = persisted_completed_at
    finished_at = (
        evidence_completed_at.isoformat(timespec="microseconds") + "Z"
        if isinstance(evidence_completed_at, datetime)
        else str(evidence_completed_at)
    )
    published = False
    try:
        job.params = attach_pre_spawn_nonexecution_receipt(
            job,
            finished_at=finished_at,
        )
        published = True
    except ResourceUsageEvidenceError as exc:
        logger.debug(
            "[LAUNCH FAILED] No pre-spawn resource receipt for %s: %s",
            getattr(job, "id", ""),
            exc,
        )
    job.assigned_gpu = None
    job.assigned_gpus = None
    job.params = release_scheduler_gpu_assignment(job.params)
    return published


async def _persist_pre_spawn_launch_failure(
    session: Any,
    job: Any,
    *,
    error: Exception,
    completed_at: datetime | str,
) -> bool | None:
    """CAS one exact pre-spawn terminal projection against the observed Job."""
    from sqlalchemy import update, literal_column
    from database import Job

    original_params = _normalize_job_params(getattr(job, "params", None))
    original = {
        "status": getattr(job, "status", None),
        "queue_status": getattr(job, "queue_status", None),
        "completed_at": getattr(job, "completed_at", None),
        "error_message": getattr(job, "error_message", None),
        "nextflow_run_id": getattr(job, "nextflow_run_id", None),
        "assigned_gpu": getattr(job, "assigned_gpu", None),
        "pinned_gpu": getattr(job, "pinned_gpu", None),
    }
    candidate = SimpleNamespace(
        id=str(job.id),
        params=original_params,
        **original,
    )
    published = _publish_pre_spawn_launch_failure(
        candidate,
        error=error,
        completed_at=completed_at,
    )
    candidate_changed = (
        candidate.status != original["status"]
        or candidate.queue_status != original["queue_status"]
        or candidate.completed_at != original["completed_at"]
        or candidate.error_message != original["error_message"]
        or candidate.assigned_gpu != original["assigned_gpu"]
        or candidate.params != original_params
    )
    if not candidate_changed:
        return None
    transition = await session.execute(
        update(Job)
        .where(
            Job.id == str(job.id),
            Job.started_at == getattr(job, "started_at", None),
            Job.status == original["status"],
            Job.queue_status == original["queue_status"],
            Job.completed_at == original["completed_at"],
            Job.error_message == original["error_message"],
            Job.nextflow_run_id == original["nextflow_run_id"],
            Job.assigned_gpu == original["assigned_gpu"],
            Job.pinned_gpu == original["pinned_gpu"],
            Job.params == original_params,
        )
        .values(
            status=candidate.status,
            queue_status=candidate.queue_status,
            completed_at=candidate.completed_at,
            error_message=candidate.error_message,
            assigned_gpu=candidate.assigned_gpu,
            params=candidate.params,
        )
        .execution_options(synchronize_session=False)
    )
    if int(transition.rowcount or 0) != 1:
        await session.commit()
        return None
    await session.commit()
    await session.refresh(job)
    return published


@dataclass
class GPUState:
    """Snapshot of a single GPU's state."""
    index: int
    name: str
    memory_used_mb: int
    memory_total_mb: int
    memory_free_mb: int
    utilization: int
    temperature: int
    power_draw_w: Optional[float] = None
    power_limit_w: Optional[float] = None


def _optional_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _gpu_power_utilization_ratio(gpu: GPUState) -> Optional[float]:
    """Return power_draw_w / power_limit_w when valid wattage telemetry is reported."""
    draw = _optional_float(getattr(gpu, "power_draw_w", None))
    limit = _optional_float(getattr(gpu, "power_limit_w", None))
    if draw is None or limit is None or limit <= 0.0 or draw < 0.0:
        return None
    return draw / limit


@dataclass
class JobInfo:
    """Minimal job info for packing algorithm."""
    id: str
    name: str
    model_type: str
    vram_estimate_mb: int
    sequence_length: int
    priority: int
    pinned_gpu: Optional[int]
    created_at: datetime
    batch_id: Optional[str] = None  # For GPU locking - all jobs in a batch share exclusive GPU access
    pinned_gpus: Optional[List[int]] = None  # Multi-GPU allowlist for parallel distribution
    scheduler_reservation_mb: Optional[int] = None
    minimum_gpu_memory_mb: int = 0
    gpu_memory_mb: int = 0  # Native minimum reservation, not physical capacity.
    cpu_threads: int = 1
    dram_bytes: int = 1024 ** 3
    required_gpus: int = 1
    raw_model_id: Optional[str] = None
    params: Optional[Dict[str, Any]] = None
    mode: Optional[str] = None
    operator_vram_override_mb: Optional[int] = None


def _operator_vram_override_mb(job: Any) -> Optional[int]:
    """Return explicit operator VRAM reservation override (MiB) if set on job or JobInfo."""
    raw = getattr(job, "operator_vram_override_mb", None)
    if raw is None:
        prov = getattr(job, "provenance", None)
        if isinstance(prov, str):
            try:
                prov = json.loads(prov)
            except (ValueError, TypeError):
                prov = None
        if isinstance(prov, dict):
            raw = prov.get("operator_vram_override_mb")
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        val = int(raw)
    except (ValueError, TypeError):
        return None
    return val if val > 0 else None


# ═══════════════════════════════════════════════════════════════════════════════
# VRAM ESTIMATION PROFILES
# ═══════════════════════════════════════════════════════════════════════════════

# Base VRAM + scaling factor per model
# Formula: base + scale * (sequence_length / 100)^2
# NOTE: These estimates are tuned for actual observed VRAM usage.
# Boltz-2 typically uses 6-8GB even for larger proteins.
VRAM_PROFILES = {
    'boltz': {'base': 5000, 'scale': 20},       # Boltz-2 structure prediction (~6-8GB observed)
    'boltz2': {'base': 5000, 'scale': 20},      # Canonical Boltz-2 model_id (matches 'boltz')
    'boltz_batch': {'base': 6000, 'scale': 25}, # Boltz-2 batch mode
    'boltz_cp_experimental': {'base': 6000, 'scale': 25},  # Boltz-2 Context-Parallel multi-GPU
    'boltzgen': {'base': 5000, 'scale': 20},    # BoltzGen design
    'boltzgen_child': {'base': 5000, 'scale': 20},  # BoltzGen child worker
    'rfantibody': {'base': 6000, 'scale': 25},  # RFantibody antibody generation
    'rfantibody_child': {'base': 6000, 'scale': 25},  # RFantibody child (same as parent)
    # ──────────────────────────────────────────────────────────────────────────
    # MPNN & SEQUENCE DESIGN VARIANTS - Lightweight architecture (~2-5GB)
    # ──────────────────────────────────────────────────────────────────────────
    'fampnn': {'base': 3000, 'scale': 10},      # FAMPNN sequence design (CDR-focused)
    'fampnn_child': {'base': 3000, 'scale': 10},# FAMPNN child jobs
    'proteinmpnn': {'base': 2000, 'scale': 5},  # ProteinMPNN (vanilla)
    'mpnn': {'base': 2000, 'scale': 5},         # Alias for ProteinMPNN
    'protonpottsmpnn': {'base': 2000, 'scale': 5},  # CUDA preparation estimate, not measured VRAM.
    'ligandmpnn': {'base': 2500, 'scale': 8},   # LigandMPNN (ligand-aware sequence design)
    'caliby': {'base': 4500, 'scale': 18},      # Caliby ensemble sequence design
    'caliby_binder': {'base': 4500, 'scale': 18},  # Caliby binder sequence design
    'caliby_experimental': {'base': 4500, 'scale': 18},  # Caliby experimental ensemble/pack
    'pytorch_frustratometer': {'base': 600, 'scale': 12},  # Measured RTX 5060 Ti: 506 MiB @ 76 res (1UBQ), 1502 MiB @ 1014 res (1HTY)
    # ──────────────────────────────────────────────────────────────────────────
    # FOLDING & CONFORMATIONAL MAPPING (PyTorch fallbacks)
    # PROTENIX VARIANTS (PyTorch) - calibrated to live empirical measurements
    # with sequential recycles/samples (default runtime multiplier = 1.0):
    #   RTX 5060 Ti 540 tok -> 12.1 GiB (est 12.65 GiB, +4.5%)
    #   Colab A100 1,263 tok -> 22.5-23.3 GiB (est 23.34 GiB, +0.2-3.7%)
    #   Colab A100 1,760 tok -> 32.8 GiB (est 35.66 GiB, +8.7%)
    # ──────────────────────────────────────────────────────────────────────────
    'protenix': {'base': 10500, 'scale': 84},          # Protenix PyTorch base (MSA mode)
    'protenix_esm': {'base': 11800, 'scale': 88},      # Protenix PyTorch ESM2-3B (no-MSA, heavier)
    'protenix_mini_esm': {'base': 10800, 'scale': 76}, # Protenix PyTorch mini ESM (lighter no-MSA)
    'opendde': {'base': 11500, 'scale': 85},           # OpenDDE v2 PyTorch fallback
    'esmfold2': {'base': 8000, 'scale': 50},           # Measured RTX 5060 Ti (ESMFold2.1 fp8+bf16): 7.8-7.9 GiB @ 76 res, 8.6 GiB @ 400 res
    'bioemu2': {'base': 7500, 'scale': 35},            # BioEmu2 PyTorch fallback
    'confornets': {'base': 6500, 'scale': 30},         # ConforNets canonical conformational mapping
    # ──────────────────────────────────────────────────────────────────────────
    # DE NOVO BACKBONE DESIGN (PyTorch fallbacks)
    # ──────────────────────────────────────────────────────────────────────────
    'rfd4_proteina': {'base': 12000, 'scale': 45},     # RFD4-Proteina PyTorch fallback (colabfold_cuda uses 3500/18)
    'disco': {'base': 10000, 'scale': 40},             # DISCO de novo backbone generation
    'laproteina': {'base': 10000, 'scale': 40},        # La-Proteina de novo backbone generation / evaluation
    'complexa': {'base': 12000, 'scale': 45},          # Complexa de novo binder/backbone generation
    # ──────────────────────────────────────────────────────────────────────────
    # DE NOVO BINDERS, ANTIBODY & REDESIGN PIPELINES (PyTorch fallbacks)
    # ──────────────────────────────────────────────────────────────────────────
    'bindcraft2': {'base': 11000, 'scale': 55},        # BindCraft2 AF2/hallucination campaign
    'ppiflow': {'base': 18500, 'scale': 25},           # PPIFlow binder generation
    'binder_refinement': {'base': 18500, 'scale': 25}, # PPIFlow binder refinement
    'maturation_child': {'base': 18500, 'scale': 25},  # PPIFlow child jobs need one-per-24/32GB GPU, not startup VRAM
    'antibody_child': {'base': 6000, 'scale': 25},     # Antibody validation (Boltz + scoring) ~6-8GB
    'antibody_denovo': {'base': 6500, 'scale': 25},    # Antibody de novo pipeline (PyTorch fallback)
    'protein_design': {'base': 6500, 'scale': 25},     # De novo binder design pipeline (PyTorch fallback)
    'region_redesign': {'base': 6500, 'scale': 25},    # Local region redesign pipeline (PyTorch fallback)
    'binder_blind_pose': {'base': 8000, 'scale': 50},  # Binder blind pose ESMFold2 PyTorch fallback

    'nanopore': {'base': 12288, 'scale': 0},        # Display estimate; packing books nanopore_vram_fraction of the card
    'default': {'base': 6000, 'scale': 25},     # Conservative fallback
}

# Calibrated wide-card (ordinary-path, !shortPair) VRAM profiles for untouched
# sokrypton/colabfold-cuda fast paths.
#
# Ground-truth measurements across 16 GiB RTX 5060 Ti, 40 GiB A100 (dev/af3.md),
# and 96 GiB Colab G4 (RTX PRO 6000 Blackwell):
#   protenix (C=256):
#     - ordinary path single-seq: 437 tok -> 7.1 GiB, 740 tok -> 9.65 GiB,
#       1,345 tok (A100) -> 23.2 GB (22.1 GiB)
#     - ordinary path + Neurosnap deep MSA (3,607-7,636 rows, af3/src/trunk.cuh:619,1910):
#       1,407 tok (7,635 MSA) -> 31,078 MiB, 1,411 tok SOLO (7,635 MSA) -> 34,936 MiB,
#       1,439 tok (7,636 MSA) -> 34,582 MiB, 1,746 tok (4,235 MSA) -> 33,218 MiB
#     - shortPair path (16 GiB RTX 5060 Ti): 1,442 tok -> 14.8 GiB, 1,760 tok -> 14.9 GiB
#   boltz2 (C=128):
#     - ordinary path: 393 aa -> 5.2 GiB, 786 aa -> 6.84 GiB,
#       1,905 tok (A100) -> 30.3 GB (28.9 GiB), 2,000 tok (A100) -> 32.7 GB (31.2 GiB)
#     - shortPair path: 1,905 tok -> 11.3 GB, 2,000 tok -> 11.8 GB
#   opendde (C=512, ~2x structural tokens):
#     - ordinary path: 393 aa -> 10.83 GiB, 512 aa -> 13.3 GiB, 765 aa -> 16.3 GB
#     - shortPair path: 702 aa (16 GiB) -> 13.58 GiB, 1,080 aa -> 23.3 GB, 1,450 aa -> 30.8 GB
#   esmfold2 (C=256, ESM-C 6B resident):
#     - ordinary path: 393 aa -> 9.46 GiB, 585 aa -> 10.75 GiB, 1,750 tok -> ~31-33 GB
#     - shortPair path: 1,750 tok -> <=14.6 GiB (T4)
#   bioemu2:
#     - floor: 393 aa -> 11.75 GiB (16 GiB), 786 aa -> 11.0+ GiB (16 GiB);
#       wide cards greedily precompute condBatch up to steps (sampler.cuh:386)
#   rfd4_proteina (no shortPair):
#     - 256 aa -> 3.80 GiB, 400 aa -> 5.49 GiB, 512 aa -> 7.29 GiB
COLABFOLD_CUDA_VRAM_PROFILES: Dict[str, Dict[str, int]] = {
    'protenix': {'base': 5800, 'scale': 92},
    'boltz': {'base': 4500, 'scale': 68},
    'boltz2': {'base': 4500, 'scale': 68},
    'opendde': {'base': 9800, 'scale': 135},
    'esmfold2': {'base': 8600, 'scale': 80},
    'bioemu2': {'base': 9500, 'scale': 60},
    'rfd4_proteina': {'base': 2850, 'scale': 178},
}

# Tight-card (shortPair == True) VRAM profiles when cf-af3 / cf-ef2 automatically
# engages SCRATCH_DIRECT, bf16 pair storage, chunked confidence head, and host
# parking (af3/src/common.cuh:1604-1613, ef2/src/ef2.cu:509).
COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES: Dict[str, Dict[str, int]] = {
    'protenix': {'base': 4300, 'scale': 16},
    'boltz': {'base': 5000, 'scale': 20},
    'boltz2': {'base': 5000, 'scale': 20},
    'opendde': {'base': 9800, 'scale': 100},
    'esmfold2': {'base': 6500, 'scale': 28},
}

# Exact shortPair trigger specs: (pair_channels, short_pair_times, min_resident_mb)
# Matches shortPairRoomHere() in af3/src/common.cuh:1585-1613 & ef2/src/ef2.cu:509:
#   room <= 0.95 * gpu_capacity_mb - min_resident_mb
#   shortPair == True iff (N^2 / gpu_count) * C * 4 * SHORT_PAIR_TIMES > room
COLABFOLD_CUDA_SHORT_PAIR_SPECS: Dict[str, tuple[int, int, int]] = {
    'protenix': (256, 18, 2200),
    'boltz': (128, 18, 2200),
    'boltz2': (128, 18, 2200),
    'opendde': (512, 18, 4500),
    'esmfold2': (256, 18, 6800),
}

# Models that need heavy GPUs (exclude 5060 Ti)
HEAVY_MODELS = {
    'maturation_child',
}
PROTENIX_MODELS = {'protenix', 'protenix_esm', 'protenix_mini_esm'}

# Scheduler-side packing should follow observed live VRAM plus a modest surge
# allowance, not reserve worst-case peak estimates for every running job.
#
# Keys:
# - startup_reserve_mb: provisional reservation for a just-launched or queued job
#   before live attribution settles
# - live_surge_mb: extra headroom to add on top of live VRAM for a running job
# - startup_grace_seconds: time window after launch before remote live packing
#   releases static admission_floor
# - peak_reserve_fraction: formulaic floor as a fraction of peak estimate once
#   live VRAM is attributed (or observed for same-model local packing)
# - pending_peak_reserve_fraction: optional fraction for cold-start / unattributed
#   admission (1.0 keeps conservative full-estimate admission until live VRAM settles)
SCHEDULER_RESERVATION_PROFILES: Dict[str, Dict[str, Any]] = {
    'rfantibody': {
        'startup_reserve_mb': 2200,
        'live_surge_mb': 1800,
        'startup_grace_seconds': 45,
    },
    'rfantibody_child': {
        'startup_reserve_mb': 2200,
        'live_surge_mb': 1800,
        'startup_grace_seconds': 45,
    },
    'fampnn': {
        'startup_reserve_mb': 1200,
        'live_surge_mb': 900,
        'startup_grace_seconds': 30,
    },
    'fampnn_child': {
        'startup_reserve_mb': 1200,
        'live_surge_mb': 900,
        'startup_grace_seconds': 30,
    },
    'antibody_child': {
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2500,
        'startup_grace_seconds': 60,
    },
    'maturation_child': {
        # PPIFlow children can sit at low VRAM before RunPartialFlow, then jump.
        # Use a formulaic reserve below peak instead of the tiny startup reserve;
        # this keeps packing adaptive while preventing four x8 children from
        # landing on one 5090 just because their startup footprint is small.
        'peak_reserve_fraction': 0.75,
        'startup_reserve_mb': 3200,
        'live_surge_mb': 3500,
        'startup_grace_seconds': 75,
    },
    'protenix': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 4000,
        'live_surge_mb': 2500,
        'startup_grace_seconds': 90,
    },
    'protenix_esm': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 4000,
        'live_surge_mb': 2500,
        'startup_grace_seconds': 90,
    },
    'protenix_mini_esm': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 4000,
        'live_surge_mb': 2500,
        'startup_grace_seconds': 90,
    },
    'boltz': {
        'peak_reserve_fraction': 0.70,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2000,
        'startup_grace_seconds': 60,
    },
    'boltz2': {
        'peak_reserve_fraction': 0.70,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2000,
        'startup_grace_seconds': 60,
    },
    'boltz_batch': {
        'peak_reserve_fraction': 0.70,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2000,
        'startup_grace_seconds': 60,
    },
    'opendde': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 10500,
        'live_surge_mb': 2500,
        'startup_grace_seconds': 90,
    },
    'esmfold2': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 8500,
        'live_surge_mb': 1500,
        'startup_grace_seconds': 60,
    },
    'bioemu2': {
        'peak_reserve_fraction': 0.70,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 9500,
        'live_surge_mb': 1500,
        'startup_grace_seconds': 60,
    },
    'pytorch_frustratometer': {
        'peak_reserve_fraction': 0.80,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 600,
        'live_surge_mb': 500,
        'startup_grace_seconds': 30,
    },
    'boltz_cp_experimental': {
        'peak_reserve_fraction': 0.70,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2000,
        'startup_grace_seconds': 60,
    },
    # Lightweight sequence & backbone designers
    'ligandmpnn': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 1200,
        'live_surge_mb': 900,
        'startup_grace_seconds': 30,
    },
    'proteinmpnn': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 1200,
        'live_surge_mb': 900,
        'startup_grace_seconds': 30,
    },
    'mpnn': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 1200,
        'live_surge_mb': 900,
        'startup_grace_seconds': 30,
    },
    'protonpottsmpnn': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 1200,
        'live_surge_mb': 900,
        'startup_grace_seconds': 30,
    },
    'caliby': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 1800,
        'live_surge_mb': 1200,
        'startup_grace_seconds': 45,
    },
    'caliby_binder': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 1800,
        'live_surge_mb': 1200,
        'startup_grace_seconds': 45,
    },
    'caliby_experimental': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 1800,
        'live_surge_mb': 1200,
        'startup_grace_seconds': 45,
    },
    'rfd4_proteina': {
        'peak_reserve_fraction': 0.70,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 2850,
        'live_surge_mb': 1800,
        'startup_grace_seconds': 45,
    },
    # Medium generators / validators
    'boltzgen': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3200,
        'live_surge_mb': 2200,
        'startup_grace_seconds': 60,
    },
    'boltzgen_child': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3200,
        'live_surge_mb': 2200,
        'startup_grace_seconds': 60,
    },
    'confornets': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 2800,
        'live_surge_mb': 1800,
        'startup_grace_seconds': 60,
    },
    'antibody_denovo': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2200,
        'startup_grace_seconds': 60,
    },
    'protein_design': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2200,
        'startup_grace_seconds': 60,
    },
    'region_redesign': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2200,
        'startup_grace_seconds': 60,
    },
    'binder_blind_pose': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3500,
        'live_surge_mb': 2200,
        'startup_grace_seconds': 60,
    },
    # Heavy diffusion / AF2 / flow generators
    'bindcraft2': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 4000,
        'live_surge_mb': 2800,
        'startup_grace_seconds': 90,
    },
    'disco': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 4000,
        'live_surge_mb': 2800,
        'startup_grace_seconds': 90,
    },
    'laproteina': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 4000,
        'live_surge_mb': 2800,
        'startup_grace_seconds': 90,
    },
    'complexa': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 4000,
        'live_surge_mb': 2800,
        'startup_grace_seconds': 90,
    },
    'ppiflow': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3200,
        'live_surge_mb': 3500,
        'startup_grace_seconds': 75,
    },
    'binder_refinement': {
        'peak_reserve_fraction': 0.75,
        'pending_peak_reserve_fraction': 1.0,
        'startup_reserve_mb': 3200,
        'live_surge_mb': 3500,
        'startup_grace_seconds': 75,
    },
}


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _coerce_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _read_successful_child_wait_result(work_dir: Optional[str]) -> Optional[Dict[str, Any]]:
    """
    Detect a successful wait-for-children task from a Nextflow work directory.

    This is used during reconciliation when the parent launcher/API lost the
    live Nextflow process but the wait task itself already completed and wrote a
    child_outputs.json file.
    """
    if not work_dir:
        return None

    task_dir = Path(work_dir)
    if not task_dir.exists():
        return None

    exitcode_path = task_dir / ".exitcode"
    child_outputs_path = task_dir / "child_outputs.json"
    if not exitcode_path.exists() or not child_outputs_path.exists():
        return None

    try:
        if exitcode_path.read_text(errors="ignore").strip() != "0":
            return None
        payload = json.loads(child_outputs_path.read_text())
    except Exception:
        return None

    if not isinstance(payload, dict):
        return None

    status = str(payload.get("status", "")).strip().lower()
    total = _coerce_int(payload.get("total"), 0)
    completed = _coerce_int(payload.get("completed"), 0)
    failed = _coerce_int(payload.get("failed"), 0)
    cancelled = _coerce_int(payload.get("cancelled"), 0)
    if status != "complete":
        return None
    if completed <= 0:
        return None
    if failed != 0 or cancelled != 0:
        return None
    if total > 0 and completed < total:
        return None

    output_dirs = payload.get("child_output_dirs")
    if not isinstance(output_dirs, list):
        output_dirs = []

    return {
        "total": total,
        "completed": completed,
        "output_dirs": output_dirs,
        "mtime": child_outputs_path.stat().st_mtime,
    }


def _write_recovered_gate_snapshot(job: Any) -> None:
    from services.stage_review import write_gate_snapshot
    write_gate_snapshot(job)


def _is_post_rfantibody_gate_requested(job: Any) -> bool:
    params = getattr(job, "params", None)
    if not isinstance(params, dict):
        return False
    if not (params.get("interactive_gating") or params.get("interactive_swa")):
        return False
    if bool(params.get("interactive_gate_continue")):
        return False
    stage = str(params.get("interactive_gate_stage") or "post_fampnn").strip().lower()
    return stage == "post_rfantibody"


def _should_screen_rfantibody_for_recovery(job: Any) -> bool:
    params = getattr(job, "params", None)
    if not isinstance(params, dict):
        return False
    if params.get("fampnn_collected_pdbs"):
        return False
    if _is_post_rfantibody_gate_requested(job):
        return True
    if params.get("enable_rfantibody_filter") is True:
        return True
    for key in (
        "rfantibody_min_epitope_contacts",
        "rfantibody_max_epitope_distance",
        "rfantibody_min_target_contacts",
        "rfantibody_max_target_distance",
        "rfantibody_max_epitope_centroid_distance",
    ):
        if params.get(key) is not None:
            return True
    return False


def _resolve_job_output_dir(raw_output_dir: Optional[str]) -> Optional[str]:
    if not raw_output_dir:
        return None
    from services.storage_paths import resolve_storage_path
    try:
        return str(resolve_storage_path(raw_output_dir))
    except ValueError:
        return str(raw_output_dir)


def _hydrate_job_requested_params(job: Any) -> Any:
    from services.storage_blobs import hydrate_if_blob_ref
    prov = getattr(job, "provenance", None)
    if not isinstance(prov, dict):
        return None
    return hydrate_if_blob_ref(prov.get("core_protein_requested_params"))


def _compact_child_provenance(provenance: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Ensure child provenance never copies a parent selection_manifest.designs array."""
    if not isinstance(provenance, dict):
        return {}
    out = dict(provenance)
    sel = out.get("selection_manifest")
    if isinstance(sel, dict) and "designs" in sel:
        compact = {k: v for k, v in sel.items() if k != "designs"}
        if isinstance(sel.get("designs"), list):
            compact["design_count"] = len(sel["designs"])
        out["selection_manifest"] = compact
    return out


def _recover_rfantibody_screening_outputs(job: Any, raw_dir: Path) -> Optional[Path]:
    params = getattr(job, "params", None)
    output_dir = _resolve_job_output_dir(getattr(job, "output_dir", None))
    if not isinstance(params, dict) or not output_dir:
        return None
    if not _should_screen_rfantibody_for_recovery(job):
        return None

    target_pdb = str(params.get("target_pdb") or "").strip()
    if not target_pdb:
        return None

    parent_output = Path(output_dir)
    run_dir = parent_output / "run" / "rfantibody_screen"
    filtered_dir = parent_output / "collected" / "rfantibody_filtered"
    run_dir.mkdir(parents=True, exist_ok=True)
    filtered_dir.mkdir(parents=True, exist_ok=True)

    summary_path = run_dir / "screening_summary.json"
    log_path = run_dir / "screen_recovery.log"
    cmd = [
        "python3",
        str(CODE_ROOT / "scripts" / "screen_rfantibody_backbones.py"),
        "--pdb-dir",
        str(raw_dir),
        "--output-dir",
        str(filtered_dir),
        "--summary-json",
        str(summary_path),
        "--epitope-residues",
        str(params.get("epitope_residues") or ""),
        "--antibody-chains",
        str(params.get("antibody_chains") or ""),
        "--reference-target-pdb",
        target_pdb,
        "--screen-reference-scope",
        str(params.get("rfantibody_screen_reference_scope") or "cdr_loops"),
    ]

    target_chain = str(params.get("antigen_chains") or "").strip()
    if target_chain:
        cmd.extend(["--target-chain", target_chain])

    for flag, param_key in (
        ("--min-epitope-contacts", "rfantibody_min_epitope_contacts"),
        ("--max-epitope-distance", "rfantibody_max_epitope_distance"),
        ("--contact-distance-threshold", "rfantibody_contact_distance_threshold"),
        ("--min-target-contacts", "rfantibody_min_target_contacts"),
        ("--max-target-distance", "rfantibody_max_target_distance"),
        ("--max-epitope-centroid-distance", "rfantibody_max_epitope_centroid_distance"),
        ("--target-contact-distance-threshold", "rfantibody_target_contact_distance_threshold"),
    ):
        value = params.get(param_key)
        if value is not None:
            cmd.extend([flag, str(value)])

    try:
        completed = subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        log_path.write_text(completed.stdout or "")
    except Exception as exc:
        logger.warning("RFantibody screen recovery failed for %s: %s", getattr(job, "name", "job"), exc)
        return None

    if completed.returncode != 0:
        logger.warning(
            "RFantibody screen recovery failed for %s with exit %s",
            getattr(job, "name", "job"),
            completed.returncode,
        )
        return None

    summary_json = None
    try:
        if summary_path.exists():
            summary_json = json.loads(summary_path.read_text())
    except Exception:
        summary_json = None

    summary_csv = run_dir / "rfantibody_screening_summary.csv"
    if summary_json and summary_json.get("summary_csv"):
        try:
            source_csv = Path(str(summary_json["summary_csv"]))
            if source_csv.exists() and source_csv.resolve() != summary_csv.resolve():
                shutil.copy2(source_csv, summary_csv)
        except Exception:
            pass

    return filtered_dir


def _recover_rfantibody_parent_after_child_wait(job: Any, child_wait_success: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Recover a parent antibody run that successfully finished WaitForChildren but
    lost the launcher/API before CollectChildOutputs and the post-RF gate ran.
    """
    params = getattr(job, "params", None)
    output_dir = _resolve_job_output_dir(getattr(job, "output_dir", None))
    if not isinstance(params, dict) or not output_dir:
        return None
    if not is_antibody_pipeline_mode(getattr(job, "mode", "")):
        return None
    if "rfantibody" in [str(stage) for stage in (getattr(job, "completed_stages", None) or [])]:
        return None

    parent_output = Path(output_dir)
    collected_dir = parent_output / "collected" / "rfantibody"
    raw_dir = parent_output / "collected" / "rfantibody_raw"
    traj_dir = collected_dir / "traj"
    for directory in (collected_dir, raw_dir, traj_dir):
        directory.mkdir(parents=True, exist_ok=True)

    from scripts.child_job_utils import collect_rfantibody_outputs

    output_dirs = child_wait_success.get("output_dirs") or []
    collect_rfantibody_outputs(output_dirs, collected_dir, raw_destination=raw_dir)

    # Make the recovery idempotent by re-listing final files from disk.
    collected_pdbs = sorted(str(path) for path in collected_dir.glob("*.pdb"))
    collected_trbs = sorted(str(path) for path in collected_dir.glob("*.trb"))
    collected_trajs = sorted(str(path) for path in traj_dir.glob("*.pdb"))
    raw_pdbs = sorted(str(path) for path in raw_dir.glob("*.pdb"))

    if not collected_pdbs or not raw_pdbs:
        return None

    (collected_dir / "collection_manifest.json").write_text(
        json.dumps(
            {
                "stage": "rfantibody",
                "source_dirs": [str(path) for path in output_dirs],
                "collected_pdbs": collected_pdbs,
                "collected_trbs": collected_trbs,
                "collected_trajectories": collected_trajs,
                "count": len(collected_pdbs),
                "recovered_after_child_wait": True,
            },
            indent=2,
        )
    )
    (raw_dir / "rfantibody_stage_summary.json").write_text(
        json.dumps(
            {
                "total_designs": len(raw_pdbs),
                "recovered_after_child_wait": True,
            },
            indent=2,
        )
    )

    completed = list(getattr(job, "completed_stages", None) or [])
    if "rfantibody" not in completed:
        completed.append("rfantibody")
    job.completed_stages = completed

    stage_outputs = dict(getattr(job, "stage_outputs", None) or {})
    stage_outputs["rfantibody"] = [str(raw_dir)]
    job.stage_outputs = stage_outputs

    filtered_dir = _recover_rfantibody_screening_outputs(job, raw_dir)

    opened_gate = False
    if _is_post_rfantibody_gate_requested(job):
        filtered_dir_text = str(filtered_dir) if filtered_dir and filtered_dir.exists() else str(parent_output / "collected" / "rfantibody_filtered")
        payload = refresh_gate_payload(
            {
                "stage": "post_rfantibody",
                "candidate_dir": filtered_dir_text if filtered_dir and filtered_dir.exists() else str(raw_dir),
                "raw_dir": str(raw_dir),
                "filtered_dir": filtered_dir_text,
                "framework_type": str(params.get("framework_type") or ""),
                "antibody_chains": str(params.get("antibody_chains") or ""),
                "structure_validator": str(params.get("structure_validator") or ""),
            },
            job.output_dir,
        )
        job.awaiting_input = True
        job.awaiting_stage = "post_rfantibody"
        job.awaiting_payload = payload
        job.status = "awaiting_input"
        job.queue_status = "completed"
        job.current_stage = "post_rfantibody"
        job.stage_progress = None
        job.error_message = None
        job.completed_at = None
        job.assigned_gpu = None
        job.assigned_gpus = None
        _write_recovered_gate_snapshot(job)
        opened_gate = True

    return {
        "raw_dir": str(raw_dir),
        "collected_dir": str(collected_dir),
        "filtered_dir": str(filtered_dir) if filtered_dir else None,
        "count": len(raw_pdbs),
        "opened_gate": opened_gate,
    }


async def _commit_reconciled_job_mutations(session: Any) -> int:
    """Publish worker recovery mutations only if the observed running attempt is unchanged.

    Completion polling works on ORM snapshots that can be stale while an operator
    cancels a job or opens a review gate.  Expunge those snapshots and replay their
    changed columns as guarded SQL updates so terminal worker recovery cannot undo
    a concurrent operator decision.
    """
    from sqlalchemy import inspect, update
    from database import Job, MdRun

    pending: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for candidate in list(session.dirty):
        if not isinstance(candidate, Job):
            continue
        if (
            candidate.model_id == "molecular_dynamics"
            and candidate.mode == "simulate"
        ):
            # The durable MD state machine owns top-level parent projection while
            # active. Once its phase is terminal, generic scheduler reconciliation
            # may publish the matching terminal status onto Job.
            with session.no_autoflush:
                md_run = await session.get(MdRun, str(candidate.id), populate_existing=True)
            lifecycle_owned_phases = {
                "validating", "preparing", "replicas_queued", "replicas_running", "checkpointing", "paused",
                "cancelling", "reconciling", "finalizing",
            }
            if md_run is not None and str(md_run.phase) in lifecycle_owned_phases:
                session.expunge(candidate)
                continue
        state = inspect(candidate)
        values = {
            attribute.key: attribute.value
            for attribute in state.attrs
            if attribute.history.has_changes()
        }
        if str(getattr(candidate, "status", "") or "").lower() in {"completed", "failed", "cancelled", "awaiting_input"} or str(
            getattr(candidate, "queue_status", "") or ""
        ).lower() in {"completed", "failed", "cancelled"}:
            values["params"] = release_scheduler_gpu_assignment(getattr(candidate, "params", {}))
            values["assigned_gpu"] = None
        if values:
            observed = {}
            for key in (
                "params", "assigned_gpu", "started_at", "nextflow_run_id",
                "remote_attempt_id", "retry_count", "execution_target_id",
            ):
                attribute = state.attrs[key]
                observed[key] = (
                    attribute.history.deleted[0]
                    if attribute.history.deleted else attribute.value
                )
            pending.append((str(candidate.id), values, observed))
        session.expunge(candidate)

    applied = 0
    for job_id, values, observed in pending:
        transition = await session.execute(
            update(Job)
            .where(
                Job.id == job_id,
                Job.status == "running",
                Job.queue_status == "running",
                Job.awaiting_input.is_(False),
                *(getattr(Job, key) == value for key, value in observed.items()),
            )
            .values(**values)
        )
        applied += int(transition.rowcount or 0)
    if pending:
        await session.commit()
    return applied


def _has_terminal_nextflow_history(history_entry: Any) -> bool:
    """Return whether persisted Nextflow history is already authoritative.

    GPU activity is only a liveness hint. After an API/reloader restart, an
    unrelated process can keep the assigned GPU busy after this job's detached
    Nextflow run has already written a terminal OK/ERR row.
    """
    if not history_entry:
        return False
    status = history_entry[0] if isinstance(history_entry, (tuple, list)) else history_entry
    return str(status or "").strip().upper() in {"OK", "ERR"}


def _job_requires_result_output_for_terminal_history(job: Any) -> bool:
    from services.result_state_integrity import job_expects_design_results

    return job_expects_design_results(job)


def _reconcile_terminal_history_without_process(
    job: Any,
    *,
    history_status: str,
    gate_present: bool,
    age_seconds: float,
    stale_fail_after_seconds: float,
) -> bool:
    raw_stage = str(getattr(job, "awaiting_stage", None) or "").strip() or None
    has_checkpoint = bool((getattr(job, "awaiting_payload", None) or {}).get("component_checkpoint"))
    valid_gate = bool(gate_present or getattr(job, "awaiting_input", False)) and bool(raw_stage or has_checkpoint)
    if history_status == "OK" and not valid_gate:
        job.status = "completed"
        job.queue_status = "completed"
        job.awaiting_input = False
        job.awaiting_stage = None
        job.paused = False
        job.assigned_gpu = None
        job.assigned_gpus = None
        job.current_stage = "Complete"
        job.stage_progress = None
        job.error_message = None
        if getattr(job, "completed_at", None) is None:
            job.completed_at = datetime.utcnow()
        logger.info(
            f"[COMPLETION] {job.name} reconciled as completed "
            f"(no process found, age: {age_seconds:.0f}s, history_status=OK)"
        )
        return True

    if valid_gate:
        job.status = "awaiting_input"
        job.queue_status = "completed"
        job.awaiting_input = True
        job.paused = False
        job.assigned_gpu = None
        job.assigned_gpus = None
        job.error_message = None
        if raw_stage:
            job.current_stage = raw_stage
        logger.info(
            f"[COMPLETION] {job.name} reconciled as awaiting input "
            f"(no process found, age: {age_seconds:.0f}s, "
            f"history_status={history_status or 'n/a'}, gate={gate_present})"
        )
        return True

    if history_status == "ERR":
        existing_error = str(getattr(job, "error_message", "") or "").strip()
        unresolved_reason = existing_error
        if not unresolved_reason or unresolved_reason.startswith(
            "Reconciled as failed: no active process and no terminal .nextflow/history status"
        ):
            unresolved_reason = "Reconciled as failed: terminal .nextflow/history status ERR"
        if job.status == "running":
            job.status = "failed"
        job.queue_status = "failed"
        job.error_message = unresolved_reason
        if getattr(job, "completed_at", None) is None:
            job.completed_at = datetime.utcnow()
        logger.warning(
            f"[COMPLETION] {job.name} reconciled as failed "
            f"(no process found, age: {age_seconds:.0f}s, history_status=ERR): {unresolved_reason}"
        )
        return True

    if age_seconds < stale_fail_after_seconds:
        logger.info(
            f"[COMPLETION] {job.name} remains running while waiting "
            f"for terminal .nextflow/history state "
            f"(age: {age_seconds:.0f}s, threshold: {stale_fail_after_seconds}s)"
        )
        return False

    bootstrap_artifacts_present = False
    output_dir = _resolve_job_output_dir(getattr(job, "child_output_dir", None) or getattr(job, "output_dir", None))
    if output_dir:
        try:
            out_dir = Path(output_dir)
            bootstrap_artifacts_present = any(
                (out_dir / candidate).exists()
                for candidate in ("nextflow.log", ".nextflow.log")
            )
        except Exception:
            bootstrap_artifacts_present = False

    launch_never_bootstrapped = (
        not history_status
        and not gate_present
        and not getattr(job, "awaiting_input", False)
        and not getattr(job, "nextflow_run_id", None)
        and not getattr(job, "stage_work_dir", None)
        and not bootstrap_artifacts_present
    )

    if job.status == "running" and launch_never_bootstrapped:
        job.status = "queued"
        job.queue_status = "queued"
        job.error_message = None
        job.completed_at = None
        job.started_at = None
        job.assigned_gpu = None
        job.assigned_gpus = None
        job.current_stage = None
        job.stage_progress = None
        logger.warning(
            f"[COMPLETION] {job.name} never completed launcher bootstrap "
            f"(no process/log/history, age: {age_seconds:.0f}s); re-queued"
        )
    elif job.status == "running":
        unresolved_reason = (
            "Reconciled as failed: no active process and no terminal "
            ".nextflow/history status (expected OK/ERR)"
        )
        job.status = "failed"
        job.queue_status = "failed"
        job.error_message = unresolved_reason
        job.completed_at = datetime.utcnow()
        logger.warning(
            f"[COMPLETION] {job.name} reconciled as failed "
            f"(no process found, age: {age_seconds:.0f}s): {unresolved_reason}"
        )

    return True


async def _finalize_recovered_success(
    job: Any,
    session: Any,
    result_output_dir: Optional[str],
    *,
    snapshot_history: bool,
    gate_present: bool,
    age_seconds: float,
    stale_fail_after_seconds: float,
) -> bool:
    """Complete a recovered run whose Nextflow history is OK; return whether it completed.

    finalize_successful_job commits the terminal state itself: its result is used and
    nothing is stamped here. A run with no finalizer (a review gate, or no result
    directory and no required results) is stamped here, once.

    ``snapshot_history`` is True for the per-cycle history snapshot caller and False
    for the run-directory history reread. The two route MD jobs and report MD rejection
    differently, and only the snapshot caller publishes at once and runs the MD-analysis
    and refinement hooks.
    """
    model_id = str(getattr(job, "model_id", "") or "").strip().lower()
    mode = str(getattr(job, "mode", "") or "").strip().lower()
    is_md = model_id == "molecular_dynamics"
    md_parent = is_md and mode == "simulate" and getattr(job, "parent_job_id", None) is None

    def fail(stage: str, message: str) -> None:
        job.status = "failed"
        job.queue_status = "failed"
        job.current_stage = stage
        job.stage_progress = None
        job.error_message = message
        job.completed_at = datetime.utcnow()

    if snapshot_history:
        # A top-level MD run always meets its barrier; MD children need a result directory.
        md_finalizer = md_parent or (is_md and mode in {"simulate", "analyze"} and bool(result_output_dir))
    else:
        md_finalizer = is_md and mode == "simulate"
        if md_finalizer and not result_output_dir:
            fail("MD Completion Blocked", "MD completion barrier requires a job-owned result directory")
            return False
    if not md_finalizer and not result_output_dir and _job_requires_result_output_for_terminal_history(job):
        found = "workflow completed" if snapshot_history else "terminal workflow history found"
        fail(
            "Result Ingestion Failed",
            f"{found} but no job-specific output directory was available "
            "for required result ingestion and validation",
        )
        return False

    finalization = None
    stamp = gate_present or getattr(job, "awaiting_input", False) or not (md_finalizer or result_output_dir)
    if stamp:
        pass
    elif md_finalizer:
        from services.nextflow import finalize_local_md_job

        try:
            await finalize_local_md_job(job, session, result_output_dir)
        except Exception as exc:
            if not snapshot_history:
                raise
            if md_parent:
                fail("MD Completion Blocked", f"{getattr(exc, 'code', 'md_completion_invalid')}: {exc}")
                logger.warning("[COMPLETION] MD barrier rejected %s: %s", job.name, exc)
                # Transition MdRun to terminal 'failed' first so _commit_reconciled_job_mutations
                # does not expunge the parent Job's failed projection as lifecycle-owned.
                from database import MdRun
                from services.md.state import TERMINAL_PHASES, append_event_cas
                with session.no_autoflush:
                    md_run = await session.get(MdRun, str(job.id), populate_existing=True)
                if md_run is not None and str(md_run.phase) not in TERMINAL_PHASES:
                    try:
                        await append_event_cas(
                            session,
                            job_id=str(job.id),
                            idempotency_key=f"completion-barrier-failed:{job.id}:{md_run.state_version}",
                            event_type="completion_barrier_failed",
                            expected_version=md_run.state_version,
                            next_phase="failed",
                            block_controls=False,
                            payload={"code": str(getattr(exc, "code", "md_completion_invalid")), "message": str(exc)[:500]},
                        )
                    except Exception:
                        logger.warning("[COMPLETION] Could not transition MdRun %s to failed", job.id, exc_info=True)
            else:
                fail("MD Result Validation Failed", f"MD history completion validation failed: {exc}")
            await _commit_reconciled_job_mutations(session)
            return False
        # The MD finalizer leaves completion uncommitted in this session.
        if snapshot_history and md_parent:
            job.completed_at = datetime.utcnow()
        stamp = not snapshot_history
    else:
        from services.result_state_integrity import finalize_successful_job

        finalization = await finalize_successful_job(job, result_output_dir, session)
        if not finalization.completed:
            logger.warning(
                f"[COMPLETION] Reconciled workflow {job.name} finished, "
                "but result ingestion/validation failed"
            )
            return False

    if stamp and snapshot_history:
        job.queue_status = "completed"
        if job.status == "running":
            job.status = "completed"
        job.current_stage = "Complete"
        job.stage_progress = None
        job.error_message = None
        job.completed_at = datetime.utcnow()
    elif stamp:
        _reconcile_terminal_history_without_process(
            job,
            history_status="OK",
            gate_present=gate_present,
            age_seconds=age_seconds,
            stale_fail_after_seconds=stale_fail_after_seconds,
        )
        if job.status != "completed":
            return False

    if snapshot_history:
        # Publish uncommitted completion before hooks that can issue queries/commits in this session.
        if session.dirty:
            await _commit_reconciled_job_mutations(session)
        if is_md and mode == "analyze" and getattr(job, "parent_job_id", None):
            from services.nextflow import reconcile_md_analysis_parent_if_current

            await reconcile_md_analysis_parent_if_current(str(job.parent_job_id), session, child=job)
            await session.commit()
    try:
        if finalization is not None:
            logger.info(
                f"[COMPLETION] Ingested and validated {finalization.design_count} designs "
                f"for reconciled job {job.name}"
            )
        from services.analysis_autorun import schedule_viewer_minimum_analyses_for_job

        schedule_viewer_minimum_analyses_for_job(str(job.id))
        if snapshot_history:
            from services.nextflow import maybe_trigger_mutation_seed_refinement

            await maybe_trigger_mutation_seed_refinement(job, session)
    except Exception as hook_err:
        logger.warning(f"[COMPLETION] Post-ingestion completion hook failed for {job.name}: {hook_err}")
    return True


def _normalize_protenix_profile(params: Dict[str, Any]) -> str:
    """Map Protenix params to the closest VRAM profile."""
    use_msa = _coerce_bool(params.get("protenix_use_msa", True), default=True)
    model_name = str(params.get("protenix_model_weights", "")).strip().lower()

    if "mini" in model_name and ("esm" in model_name or "ism" in model_name):
        return "protenix_mini_esm"
    if "esm" in model_name or "ism" in model_name:
        return "protenix_esm"
    if not use_msa:
        # Pipeline auto-switches to mini ESM when MSA is disabled on a base model.
        return "protenix_mini_esm"
    return "protenix"


def _normalize_msa_preset(value: Any) -> str:
    preset = str(value).strip().lower() if value is not None else "fast"
    if preset in {"maximum", "max"}:
        return "maximum"
    if preset in {"balanced", "balance", "medium"}:
        return "balanced"
    return "fast"


_CCD_HEAVY_ATOM_COUNTS: Dict[str, int] = {
    # Monoatomic ions
    "MG": 1, "CA": 1, "ZN": 1, "FE": 1, "FE2": 1, "MN": 1, "CU": 1, "CU1": 1,
    "NA": 1, "K": 1, "CL": 1, "CO": 1, "NI": 1, "CD": 1, "HG": 1, "BA": 1,
    "SR": 1, "CS": 1, "BR": 1, "IOD": 1, "F": 1, "LI": 1, "RB": 1, "PB": 1,
    "AU": 1, "AG": 1, "PT": 1, "AL": 1, "NH4": 1, "OH": 1, "HOH": 1,
    # Common inorganic ions / buffers / small molecules
    "SO4": 5, "PO4": 5, "NO3": 4, "CO3": 4, "ACT": 4, "GOL": 6, "EDO": 4,
    "DMS": 4, "PEG": 7, "MES": 12, "TRS": 8, "EPE": 15, "CIT": 13, "IMD": 5,
    # Nucleotides & analogs (each heavy atom is one token in AF3/Protenix/Boltz-2)
    "ATP": 31, "ADP": 27, "AMP": 23, "ANP": 31, "ACP": 31, "AGS": 31, "APC": 31,
    "GTP": 32, "GDP": 28, "GMP": 24, "GNP": 32, "GCP": 32, "GSP": 32,
    "CTP": 29, "CDP": 25, "CMP": 21, "UTP": 29, "UDP": 25, "UMP": 21,
    "TTP": 30, "TDP": 26, "TMP": 22, "DATP": 30, "DGTP": 31, "DCTP": 28,
    "DTTP": 30, "CAMP": 22, "CGMP": 23,
    # Cofactors / coenzymes / prosthetic groups
    "NAD": 44, "NAI": 44, "NAP": 48, "NDP": 48, "FAD": 53, "FMN": 31,
    "COA": 48, "ACO": 51, "HEM": 43, "HEC": 43, "HEA": 60, "SAM": 27,
    "SAH": 26, "PLP": 15, "TPP": 26, "BTN": 16, "THF": 32, "FES": 4,
    "SF4": 8, "F3S": 7, "B12": 93, "PQQ": 24,
    # Common glycans / sugars / lipids
    "NAG": 15, "BMA": 12, "MAN": 12, "GAL": 12, "GLC": 12, "FUC": 11,
    "SIA": 21, "SUC": 23, "TRE": 23, "PLM": 18, "STE": 20, "OLA": 20,
    "CLR": 28, "PC1": 52, "BOG": 20, "LMT": 35,
}
_DEFAULT_UNKNOWN_CCD_LIGAND_ATOMS = 25


def _estimate_ccd_heavy_atom_count(raw_ccd: Any, comp_type: str) -> int:
    """Return heavy-atom token count for a CCD code (AF3/Protenix/Boltz-2 tokenize ligands per heavy atom)."""
    code = str(raw_ccd or "").strip().upper()
    if code.startswith("CCD_"):
        code = code[4:]
    if code in _CCD_HEAVY_ATOM_COUNTS:
        return _CCD_HEAVY_ATOM_COUNTS[code]
    if comp_type == "ion":
        return 1
    return _DEFAULT_UNKNOWN_CCD_LIGAND_ATOMS if code else 1


def estimate_protenix_tokens(params: Any, fallback_length: int = 300) -> int:
    """
    Estimate Protenix total-token load from input payload.

    Protenix memory scales with total tokens across all entities in the complex.
    """
    payload: Dict[str, Any] = {}
    if isinstance(params, dict):
        payload = params
    elif isinstance(params, str):
        try:
            import json
            loaded = json.loads(params)
            if isinstance(loaded, dict):
                payload = loaded
        except Exception:
            payload = {}

    total_tokens = 0
    components = payload.get("complex_components")
    if isinstance(components, list):
        for comp in components:
            if not isinstance(comp, dict):
                continue
            comp_type = str(comp.get("type", "")).strip().lower()
            count = max(1, _coerce_int(comp.get("count", 1), 1))

            if comp_type in {"protein", "peptide", "dna", "rna"}:
                sequence = comp.get("sequence")
                if isinstance(sequence, str) and sequence:
                    total_tokens += len(sequence) * count
                continue

            # AF3/Protenix/Boltz-2 tokenize every heavy atom of a ligand/ion separately.
            if comp_type in {"ligand", "ion"}:
                atom_count = _coerce_int(comp.get("atom_count"), 0)
                if atom_count <= 0:
                    smiles = comp.get("smiles")
                    if isinstance(smiles, str) and smiles:
                        atom_count = max(1, len(re.findall(r"[A-Z][a-z]?", smiles)))
                    elif comp.get("ccd"):
                        atom_count = _estimate_ccd_heavy_atom_count(comp.get("ccd"), comp_type)
                    elif comp.get("ion") or comp.get("element"):
                        atom_count = 1
                if atom_count > 0:
                    total_tokens += atom_count * count

    if total_tokens > 0:
        return total_tokens

    for key in ("sequence_input", "sequence"):
        sequence = payload.get(key)
        if isinstance(sequence, str) and sequence:
            return len(sequence)

    return max(1, _coerce_int(fallback_length, 300))


def _protenix_runtime_multiplier(params: Dict[str, Any]) -> float:
    """
    Apply conservative multipliers for Protenix runtime knobs that genuinely
    increase peak VRAM (MSA depth and templates).

    Trunk recycles (`protenix_n_cycle`), diffusion samples (`protenix_n_sample`),
    and denoising steps (`protenix_n_step`) execute sequentially in PyTorch
    Protenix and do not accumulate simultaneously in VRAM.
    """
    use_msa = _coerce_bool(params.get("protenix_use_msa", True), default=True)
    msa_preset = _normalize_msa_preset(params.get("msa_preset", "fast"))
    msa_max_seqs = _coerce_int(params.get("msa_max_seqs"), 0)
    use_template = _coerce_bool(params.get("protenix_use_template", False), default=False)

    multiplier = 1.0
    if use_msa:
        if msa_preset == "balanced":
            multiplier += 0.10
        elif msa_preset == "maximum":
            multiplier += 0.20
        if msa_max_seqs > 8000:
            multiplier += 0.12
        elif msa_max_seqs > 4000:
            multiplier += 0.06
    if use_template:
        multiplier += 0.08

    return max(1.0, min(1.45, multiplier))


def _resolve_de_novo_design_backend(params: Dict[str, Any]) -> str:
    """Resolve the active de novo design backend for protein_modification_experimental."""
    raw = str(
        params.get("generator")
        or params.get("pcad_backend")
        or params.get("de_novo_backend")
        or params.get("backend")
        or ""
    ).strip().lower()
    if raw in {"rfd4_proteina", "rfd4p"}:
        return "rfd4_proteina"
    if raw in {"laproteina", "la_proteina", "la-proteina"}:
        return "laproteina"
    if raw == "complexa":
        return "complexa"
    if raw in {"opendde", "opendde_co", "opendde_v2", "opendde_v2_co"}:
        return "opendde"
    if raw == "disco":
        return "disco"
    return "disco"


def _resolve_conformational_mapping_model(params: Dict[str, Any]) -> str:
    """Resolve the active conformational_mapping engine to a calibrated profile key."""
    cm_req: Dict[str, Any] = {}
    raw_cm = params.get("cm_request")
    if isinstance(raw_cm, dict):
        cm_req = raw_cm
    else:
        req_path = params.get("cm_request_path")
        if isinstance(req_path, (str, Path)) and str(req_path).strip():
            try:
                loaded = json.loads(Path(str(req_path)).read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cm_req = loaded
            except Exception:
                cm_req = {}

    engine = str(
        cm_req.get("engine")
        or cm_req.get("backend")
        or cm_req.get("method")
        or params.get("cm_engine")
        or params.get("cm_backend")
        or params.get("engine")
        or params.get("backend")
        or params.get("method")
        or ""
    ).strip().lower()

    if "confornet" in engine:
        return "confornets"
    if "bioemu" in engine:
        return "bioemu2"
    if "opendde" in engine:
        return "opendde"
    if "protenix" in engine:
        return "protenix"
    for key, resolved in (
        ("confornets", "confornets"),
        ("bioemu2", "bioemu2"),
        ("opendde", "opendde"),
        ("protenix", "protenix"),
    ):
        if isinstance(cm_req.get(key), dict) and cm_req.get(key):
            return resolved
    for key, resolved in (
        ("bioemu2", "bioemu2"),
        ("opendde", "opendde"),
        ("protenix", "protenix"),
        ("confornets", "confornets"),
    ):
        if isinstance(cm_req.get(key), dict):
            return resolved
    return "confornets"


def _resolve_structure_prediction_model(params: Dict[str, Any]) -> str:
    """Resolve structure_prediction / complex_prediction pred_method to a calibrated profile key."""
    raw_pm = str(params.get("pred_method") or "boltz2").strip().lower()
    if raw_pm in {"protenix", "protenix_v2", "protenix-v2", "protenix2", "boltz_protenix"}:
        return "protenix"
    if raw_pm in {"opendde", "opendde_v2", "opendde-v2", "opendde_v2_co"}:
        return "opendde"
    if raw_pm == "esmfold2":
        return "esmfold2"
    if raw_pm in {"fold_cp", "boltz_cp_experimental"}:
        return "boltz_cp_experimental"
    return "boltz2"


def _normalize_scheduler_model_type(
    model_type: Optional[str],
    params: Optional[Any] = None,
    *,
    mode: Optional[str] = None,
) -> str:
    """Normalize a BMS model_id + mode + params to its canonical scheduler/VRAM profile key."""
    parsed_params = _normalize_job_params(params)
    normalized_model = str(model_type or "default").strip().lower() or "default"
    effective_mode = str(
        mode
        if mode is not None
        else (
            parsed_params.get("mode")
            or parsed_params.get("modification_mode")
            or ""
        )
    ).strip().lower()

    if effective_mode == "maturation_child":
        return "maturation_child"

    if normalized_model == "template_antibody_denovo":
        return "antibody_denovo"

    if normalized_model == "protein_local_redesign":
        return "region_redesign"

    if normalized_model == "esmfold2" and effective_mode == "blind_pose":
        return "binder_blind_pose"

    if normalized_model == "conformational_mapping":
        return _resolve_conformational_mapping_model(parsed_params)

    if normalized_model in {"structure_prediction", "complex_prediction"}:
        return _resolve_structure_prediction_model(parsed_params)

    if normalized_model == "protein_modification_experimental":
        if (
            effective_mode == "region_redesign"
            or str(parsed_params.get("rfd_mode") or "").strip().lower() == "protein_local_redesign"
        ):
            return "region_redesign"
        if effective_mode == "de_novo_design":
            return _resolve_de_novo_design_backend(parsed_params)
        if any(
            parsed_params.get(k) not in (None, "", [], {})
            for k in (
                "plr_structure_validators",
                "structure_validators",
                "validators",
                "validation_methods",
                "plr_backbone_input_pdbs",
                "plr_sequence_input_pdbs",
                "plr_validation_input_pdbs",
                "plr_design_chains",
            )
        ) or _coerce_bool(parsed_params.get("run_boltz_validation"), default=False):
            return "region_redesign"
        if any(
            str(parsed_params.get(k) or "").strip()
            for k in ("pcad_backend", "de_novo_backend", "backend", "generator")
        ):
            return _resolve_de_novo_design_backend(parsed_params)
        return "region_redesign"

    return normalized_model


def _normalize_model_for_vram(
    model_type: Optional[str],
    params: Optional[Any] = None,
    *,
    mode: Optional[str] = None,
) -> str:
    """Normalize a BMS model_id + mode + params to its PyTorch VRAM_PROFILES key."""
    parsed_params = _normalize_job_params(params)
    canonical = _normalize_scheduler_model_type(model_type, parsed_params, mode=mode)
    if canonical == "protenix":
        return _normalize_protenix_profile(parsed_params)
    return canonical


def _resolve_colabfold_cuda_vram_model(
    model_type: str,
    params: Dict[str, Any],
    *,
    sequence_length: int = 300,
    mode: Optional[str] = None,
) -> Optional[str]:
    """Return the colabfold_cuda VRAM profile key iff all active scoped models use colabfold_cuda.

    Delegates workflow scoping, fallback predicates, and installation checks to
    colabfold_cuda_policy as the single source of truth. For multi-validator
    workflows (e.g. region_redesign, antibody_denovo, protein_design), returns
    the COLABFOLD_CUDA_VRAM_PROFILES key with the highest estimated VRAM when
    every active scoped model qualifies; if any active model falls back to
    PyTorch, conservatively returns None so estimate_vram uses the PyTorch
    workflow profile.
    """
    from services.colabfold_cuda_policy import (
        COLABFOLD_CUDA_MODEL_FLAG_KEYS,
        _has_bioemu2_scientific_context,
        resolve_workflow_colabfold_cuda_flags,
    )

    parsed_params = _normalize_job_params(params)
    raw_model = str(model_type or "").strip().lower()
    effective_mode = (
        mode
        if mode is not None
        else (
            parsed_params.get("mode")
            or parsed_params.get("modification_mode")
        )
    )
    mode_norm = str(effective_mode or "").strip().lower()

    policy_params = parsed_params
    if raw_model == "protein_modification_experimental" and mode_norm == "de_novo_design":
        if not str(parsed_params.get("generator") or "").strip() and not str(parsed_params.get("pcad_backend") or "").strip():
            explicit_dn = str(
                parsed_params.get("de_novo_backend") or parsed_params.get("backend") or ""
            ).strip().lower()
            if explicit_dn:
                policy_params = {**parsed_params, "generator": explicit_dn}
    elif raw_model == "conformational_mapping":
        if (
            not isinstance(parsed_params.get("cm_request"), dict)
            and not str(parsed_params.get("cm_request_path") or "").strip()
            and not str(parsed_params.get("cm_backend") or "").strip()
            and not str(parsed_params.get("backend") or "").strip()
        ):
            explicit_cm = str(
                parsed_params.get("cm_engine")
                or parsed_params.get("engine")
                or parsed_params.get("method")
                or ""
            ).strip().lower()
            if explicit_cm:
                policy_params = {**parsed_params, "cm_backend": explicit_cm}

    cm_req = policy_params.get("cm_request") if isinstance(policy_params.get("cm_request"), dict) else {}
    target_id = str(policy_params.get("execution_target_id") or "").strip() or None
    explicit_backend = str(
        policy_params.get("runtime_backend") or cm_req.get("runtime_backend") or ""
    ).strip().lower()
    explicit_cf = (
        explicit_backend == "colabfold_cuda"
        or _coerce_bool(policy_params.get("use_colabfold_cuda"), default=False)
        or _coerce_bool(policy_params.get("colabfold_cuda_enabled"), default=False)
        or _coerce_bool(cm_req.get("use_colabfold_cuda"), default=False)
        or any(
            _coerce_bool(policy_params.get(flag_key), default=False)
            for flag_key in COLABFOLD_CUDA_MODEL_FLAG_KEYS.values()
        )
    )
    check_local = (target_id is None) and (not explicit_cf)
    try:
        container_root = None
        weights_root = None
        if check_local:
            from paths import get_container_dir, get_weights_root
            container_root = get_container_dir()
            weights_root = get_weights_root()
        flags = resolve_workflow_colabfold_cuda_flags(
            raw_model,
            policy_params,
            mode=effective_mode,
            container_root=container_root,
            weights_root=weights_root,
            require_installed=check_local,
            target_kind="remote" if target_id else "local",
            target_id=target_id,
        )
    except Exception:
        return None

    if (
        raw_model == "bioemu2"
        and explicit_cf
        and explicit_backend != "pytorch"
        and _coerce_bool(policy_params.get("use_colabfold_cuda_bioemu2"), default=True)
        and not _has_bioemu2_scientific_context(policy_params)
    ):
        return "bioemu2"

    stage_decisions = flags.get("stage_decisions") or {}
    if not stage_decisions:
        return None
    if any(
        dec.get("backend") != "colabfold_cuda" or dec.get("model_key") not in COLABFOLD_CUDA_VRAM_PROFILES
        for dec in stage_decisions.values()
    ):
        return None
    active_models = list(dict.fromkeys(dec["model_key"] for dec in stage_decisions.values()))
    eff_len = max(1, _coerce_int(sequence_length, 300))
    return max(
        active_models,
        key=lambda m: sum(
            _colabfold_cuda_vram_components(m, eff_len, policy_params)
        ),
    )


def _is_colabfold_cuda_short_pair(
    cf_model_key: str,
    effective_length: int,
    gpu_capacity_mb: Optional[int],
    *,
    gpu_count: int = 1,
) -> bool:
    """Return True when cf-af3 / cf-ef2 is guaranteed to enter shortPair on this GPU.

    Matches shortPairRoomHere() in af3/src/common.cuh:1585-1613 & ef2/src/ef2.cu:509:
      room <= 0.95 * gpu_capacity_mb - min_resident_mb
      shortPair == True iff (N^2 / gpu_count) * C * 4 * SHORT_PAIR_TIMES > room
    """
    if gpu_capacity_mb is None or gpu_capacity_mb <= 0:
        return False
    spec = COLABFOLD_CUDA_SHORT_PAIR_SPECS.get(cf_model_key)
    if spec is None:
        return False
    pair_channels, short_pair_times, min_resident_mb = spec
    max_room_mb = max(0.0, 0.95 * float(gpu_capacity_mb) - float(min_resident_mb))
    per_gpu_pairs = (float(effective_length) * float(effective_length)) / float(max(1, int(gpu_count)))
    pair_budget_mb = (float(short_pair_times) * per_gpu_pairs * float(pair_channels) * 4.0) / (1024.0 * 1024.0)
    return pair_budget_mb > max_room_mb


def _bioemu2_sampling_steps(params: Dict[str, Any]) -> int:
    cm_req = params.get("cm_request") if isinstance(params.get("cm_request"), dict) else {}
    bio_cfg = cm_req.get("bioemu2") if isinstance(cm_req.get("bioemu2"), dict) else params
    for key in ("num_steps", "n_steps", "steps", "bioemu2_num_steps"):
        raw = bio_cfg.get(key) if isinstance(bio_cfg, dict) else None
        if raw is None:
            raw = params.get(key)
        parsed = _coerce_int(raw, 0)
        if parsed > 0:
            return parsed
    return 200


def _colabfold_cuda_vram_components(
    cf_model_key: str,
    effective_length: int,
    parsed_params: Dict[str, Any],
    *,
    gpu_capacity_mb: Optional[int] = None,
    gpu_count: int = 1,
) -> tuple[float, float]:
    """Return (base_mb, activation_mb) for a colabfold_cuda model on an optional card size.

    When gpu_capacity_mb is None (submission / unconstrained), returns the wide-card
    ordinary-path footprint so large GPUs (40-96 GiB) never over-pack on 16 GiB
    shortPair-clipped numbers. When gpu_capacity_mb is provided, adapts cleanly to:
      - shortPair mode on tight cards (preserving 16 GiB RTX 5060 Ti compatibility),
      - Protenix-2 native deep-MSA draws (af3/src/trunk.cuh:619,1910-1917) with
        roomFor(wholeBytes) fallback to row-blocked MSA on mid-sized cards,
      - BioEmu2 greedy condBatch precomputation (bioemu2/src/sampler.cuh:385-386).
    """
    eff_len = max(1, int(effective_length))
    length_factor = (eff_len / 100.0) ** 2
    n_gpus = max(1, int(gpu_count))

    if _is_colabfold_cuda_short_pair(cf_model_key, eff_len, gpu_capacity_mb, gpu_count=n_gpus):
        short_profile = COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES[cf_model_key]
        short_base = float(short_profile["base"])
        short_act = float(short_profile["scale"]) * length_factor
        if cf_model_key == "protenix":
            use_msa = _coerce_bool(parsed_params.get("protenix_use_msa", True), default=True)
            if use_msa:
                # Separate linear MSA memory (~480 B/tok/row in trunk.cuh:472, capped at
                # ~3.45 MiB/tok for uncapped ~7,600-row Neurosnap MSAs) from the true V3
                # shortPair quadratic floor (~16 MiB/(100 tok)^2 vs foldFits 12.2 MiB/(100 tok)^2).
                msa_cap = _coerce_int(
                    parsed_params.get("msa_neurosnap_max_sequences")
                    or parsed_params.get("protenix_max_msa_seqs")
                    or parsed_params.get("max_msa_seqs"),
                    0,
                )
                comps = parsed_params.get("complex_components")
                if isinstance(comps, list):
                    unique_proteins = max(
                        1,
                        len({
                            str(c.get("sequence") or "").strip().upper()
                            for c in comps
                            if isinstance(c, dict)
                            and str(c.get("type") or "").strip().lower() == "protein"
                            and str(c.get("sequence") or "").strip()
                        }),
                    )
                else:
                    unique_proteins = 1
                if 0 < msa_cap < 10000:
                    est_rows = min(7600, max(256, msa_cap * unique_proteins))
                    msa_per_tok = min(3.45, max(0.50, float(est_rows) * 0.00055))
                else:
                    msa_per_tok = 3.45
                short_base += msa_per_tok * float(eff_len)
                if n_gpus == 1 and gpu_capacity_mb is not None and gpu_capacity_mb > 0:
                    # On >=24-96 GiB cards in shortPair with spare headroom, roomFor optional
                    # whole levers still claim ~4500 + 23*lf + 3.8*N until free room tightens,
                    # whereas near the card limit roomFor declines them and stays at the floor above.
                    short_msa_total = 4500.0 + 23.0 * length_factor + 3.8 * float(eff_len)
                    if short_msa_total <= (0.80 * float(gpu_capacity_mb) - 1500.0) and short_msa_total > (short_base + short_act):
                        return 4500.0, 23.0 * length_factor + 3.8 * float(eff_len)
        return short_base, short_act

    wide_profile = COLABFOLD_CUDA_VRAM_PROFILES[cf_model_key]
    base = float(wide_profile["base"])
    pair_act = float(wide_profile["scale"]) * length_factor

    if cf_model_key == "protenix":
        use_msa = _coerce_bool(parsed_params.get("protenix_use_msa", True), default=True)
        if not use_msa:
            return base, pair_act
        # Protenix-2 sets trunk.dialect.msaNativeSample -> t.S = t.P (full Neurosnap pool,
        # up to ~7,636 rows) drawn afresh per recycle inside a non-shrinking cudaMemPool_t:
        #   - permanent t.msa + msaFeat (~480 B/tok/row -> ~3.8 MiB/tok at ~7,600 rows)
        #   - unblocked msaatt.vg/ln + opm (~17.5 MiB/tok) when !shortPair && roomFor(wholeBytes)
        #   - shares pool pages with pairformer / confidence head -> max(pair_act, msa_scratch)
        t_msa_mb = 3.8 * float(eff_len)
        msa_scratch_mb = 17.5 * float(eff_len)
        unblocked_act = t_msa_mb + max(pair_act, msa_scratch_mb)
        if (
            gpu_capacity_mb is not None
            and gpu_capacity_mb > 0
            and n_gpus == 1
            and (base + unblocked_act) > 0.85 * float(gpu_capacity_mb)
        ):
            # roomFor(wholeBytes) returns False -> cf-af3 switches to row-blocked MSA attention
            # (trunk.cuh:1911), dropping unblocked msaatt.vg while retaining t.msa + pair_act.
            blocked_total = max(base + pair_act, 4500.0 + 3.5 * float(eff_len) + pair_act)
            return base, max(0.0, min(unblocked_act, blocked_total - base))
        return base, unblocked_act

    if cf_model_key == "bioemu2":
        if gpu_capacity_mb is not None and gpu_capacity_mb > 0:
            # bioemu2/src/sampler.cuh:385-386 greedily halves condBatch from steps until
            # condBatch * perStepCondBytes + 1 GiB fits in free room. Cap at 75% of the
            # card so a single elastic job is never refused on 16 GiB while preventing
            # concurrent wide-card co-packing races.
            steps = _bioemu2_sampling_steps(parsed_params)
            per_step_mb = (16.0 * 9856.0 * float(eff_len + 1) * 4.0) / (1024.0 * 1024.0)
            resident_mb = 6100.0
            free_room_mb = max(0.0, 0.95 * float(gpu_capacity_mb) - resident_mb)
            cond_batch = max(1, int(steps))
            while cond_batch > 1 and (float(cond_batch) * per_step_mb + 1024.0) > free_room_mb:
                cond_batch = max(1, cond_batch // 2)
            greedy_total = min(resident_mb + float(cond_batch) * per_step_mb, 0.75 * float(gpu_capacity_mb))
            if greedy_total > (base + pair_act):
                return base, greedy_total - base
        return base, pair_act

    return base, pair_act


def _colabfold_cuda_late_spike_mb(
    job: Any,
    model_type: Optional[str] = None,
    *,
    gpu_capacity_mb: Optional[int] = None,
) -> int:
    """Return late-stage (post-startup-grace) VRAM spike in MiB for wide-card colabfold_cuda jobs.

    On wide cards (!shortPair), cf-af3 / cf-ef2 hold their non-shrinking cudaMemPool_t
    through the trunk and allocate unchunked confidence-head tensors (conf.pair/ln/sym/logits),
    OpenDDE structural-token tensors (~2x N), random deep-MSA recycle draws (Protenix-2), or
    greedy condBatch sampler caches (BioEmu2) long after startup_grace_seconds.
    """
    raw_model = str(
        getattr(job, "raw_model_id", None)
        or getattr(job, "model_id", None)
        or model_type
        or ""
    ).strip().lower()
    if not raw_model:
        return 0
    parsed_params = _normalize_job_params(getattr(job, "params", None))
    job_mode = getattr(job, "mode", None)
    effective_length = max(1, _coerce_int(getattr(job, "sequence_length", None), 300))
    canonical_model = _normalize_scheduler_model_type(raw_model, parsed_params, mode=job_mode)
    if canonical_model == "protenix" or (
        canonical_model in {"boltz", "boltz2", "boltz_batch", "opendde"}
        and parsed_params.get("complex_components")
    ):
        effective_length = estimate_protenix_tokens(parsed_params, effective_length)

    cf_model_key = _resolve_colabfold_cuda_vram_model(
        raw_model,
        parsed_params,
        sequence_length=effective_length,
        mode=job_mode,
    )
    if cf_model_key is None:
        return 0

    req_gpus = resolve_requested_gpu_count(raw_model, parsed_params)
    if req_gpus <= 1 and canonical_model != raw_model:
        req_gpus = resolve_requested_gpu_count(canonical_model, parsed_params)
    short_pair = _is_colabfold_cuda_short_pair(
        cf_model_key, effective_length, gpu_capacity_mb, gpu_count=req_gpus
    )
    n_sq = float(effective_length) * float(effective_length)

    if cf_model_key == "protenix":
        if short_pair:
            return 0
        # Unchunked f32 confidence head: conf.pair + conf.ln + conf.sym + conf.logits = 3.25*N^2 KiB
        conf_spike = (3.25 * n_sq) / 1024.0
        # Random per-recycle native MSA draw can jump sharply late in recycles when use_msa=True
        use_msa = _coerce_bool(parsed_params.get("protenix_use_msa", True), default=True)
        msa_draw_spike = (5.0 * float(effective_length)) if use_msa else 0.0
        return int(max(conf_spike, msa_draw_spike))

    if cf_model_key in {"boltz", "boltz2"}:
        if short_pair:
            return 0
        # Unchunked f32 confidence head at C=128: 3.25 * 128 * 4 * N^2 / 1 MiB
        return int((1.625 * n_sq) / 1024.0)

    if cf_model_key == "esmfold2":
        if short_pair:
            return 0
        # Unchunked confidence head at C=256 (ef2/src/confidence.cuh:352)
        return int((2.5 * n_sq) / 1024.0)

    if cf_model_key == "opendde":
        # OpenDDE structural-token expander/refiner (~2x N, C=512) always executes AFTER trunk
        return int((10.74 * n_sq) / 1024.0)

    if cf_model_key == "bioemu2" and gpu_capacity_mb is not None and gpu_capacity_mb > 0:
        base_mb, wide_act = _colabfold_cuda_vram_components(
            "bioemu2", effective_length, parsed_params, gpu_capacity_mb=gpu_capacity_mb
        )
        floor_mb = float(COLABFOLD_CUDA_VRAM_PROFILES["bioemu2"]["base"]) + (
            float(COLABFOLD_CUDA_VRAM_PROFILES["bioemu2"]["scale"]) * ((effective_length / 100.0) ** 2)
        )
        return max(0, int((base_mb + wide_act) - floor_mb))

    return 0


def estimate_vram(
    model_type: str,
    sequence_length: int,
    params: Optional[Any] = None,
    *,
    mode: Optional[str] = None,
    gpu_capacity_mb: Optional[int] = None,
) -> int:
    """
    Estimate VRAM required for a job.

    Uses quadratic scaling: base + scale * (length/100)^2, plus card-regime and
    MSA-aware estimation for adaptive colabfold_cuda models when gpu_capacity_mb
    is supplied.
    """
    raw_model = (model_type or "default").strip().lower()
    effective_length = max(1, _coerce_int(sequence_length, 300))
    if raw_model in {'family_msa_protein', 'family_msa_nucleic'}:
        return 0  # Family alignment is CPU-only, including new attempts.
    parsed_params = _normalize_job_params(params)
    effective_mode = (
        mode
        if mode is not None
        else (
            parsed_params.get("mode")
            or parsed_params.get("modification_mode")
        )
    )
    canonical_model = _normalize_scheduler_model_type(
        raw_model, parsed_params, mode=effective_mode
    )
    if canonical_model == 'protonpottsmpnn':
        from services.protonpottsmpnn_design import execution_device
        if not str(execution_device(parsed_params if parsed_params else None)).startswith('cuda'):
            return 0  # Preserve the CPU fast path; CUDA uses the existing allocator.

    runtime_multiplier = 1.0
    profile_key = _normalize_model_for_vram(
        raw_model, parsed_params, mode=effective_mode
    )

    if canonical_model == "protenix" or (
        canonical_model in {"boltz", "boltz2", "boltz_batch", "opendde"}
        and parsed_params.get("complex_components")
    ):
        effective_length = estimate_protenix_tokens(parsed_params, effective_length)

    req_gpus = resolve_requested_gpu_count(raw_model, parsed_params)
    if req_gpus <= 1 and canonical_model != raw_model:
        req_gpus = resolve_requested_gpu_count(canonical_model, parsed_params)

    cf_model_key = _resolve_colabfold_cuda_vram_model(
        raw_model,
        parsed_params,
        sequence_length=effective_length,
        mode=effective_mode,
    )
    if cf_model_key is not None:
        if cf_model_key == "protenix":
            runtime_multiplier = _protenix_runtime_multiplier(parsed_params)
        base, activation_mb = _colabfold_cuda_vram_components(
            cf_model_key,
            effective_length,
            parsed_params,
            gpu_capacity_mb=gpu_capacity_mb,
            gpu_count=req_gpus,
        )
        if req_gpus > 1:
            return resolve_sharded_per_gpu_vram_mb(
                base * runtime_multiplier,
                activation_mb * runtime_multiplier,
                req_gpus,
            )
        return int((base + activation_mb) * runtime_multiplier)

    if canonical_model == "protenix":
        runtime_multiplier = _protenix_runtime_multiplier(parsed_params)
    profile = VRAM_PROFILES.get(profile_key, VRAM_PROFILES['default'])

    base = profile['base']
    scale = profile['scale']

    # Quadratic scaling for attention-based models
    length_factor = (effective_length / 100) ** 2
    if req_gpus > 1:
        return resolve_sharded_per_gpu_vram_mb(
            base * runtime_multiplier,
            scale * length_factor * runtime_multiplier,
            req_gpus,
        )
    estimated = int((base + scale * length_factor) * runtime_multiplier)

    return estimated


def md_root_vram_estimate(params, estimate, *, selected_plan=None):
    """Reserve the selected MD descendants on their single scheduler root.

    The native coordinator is CPU-only, not the attempt it owns. Reuse the
    selected metadata owner (or retained approved plan), without recompiling
    commands, probing devices, or changing the scientific request.
    """
    if selected_plan is None:
        from model_registry import selected_execution_metadata
        from services.nextflow import native_plan_metadata_settings, MODEL_MODE_WORKFLOW_ENTRYPOINTS
        metadata = selected_execution_metadata('molecular_dynamics', 'simulate',
            native_plan_metadata_settings('molecular_dynamics', params),
            MODEL_MODE_WORKFLOW_ENTRYPOINTS[('molecular_dynamics', 'simulate')])
        declarations = [json.loads(row.resources_json) for row in
                        (*metadata.static_components, *metadata.dynamic_templates)]
    else:
        metadata = selected_plan['metadata']
        declarations = [row['resources_json'] for key in ('static_components', 'dynamic_templates')
                        for row in metadata[key]]
    gpu_policies = [row['gpu'] for row in declarations if (row.get('gpu') or {}).get('count', 0)]
    if not gpu_policies:
        return 0
    return max(1, int(estimate or 0), *(int(row.get('gpu_memory_mb', 0)) for row in gpu_policies))


def _scheduler_profile(
    model_type: str,
    params: Optional[Any] = None,
    *,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    normalized_model = _normalize_scheduler_model_type(model_type, params, mode=mode)
    return SCHEDULER_RESERVATION_PROFILES.get(normalized_model, {})


def _profile_startup_reserve(
    profile: Dict[str, Any],
    peak_estimate: int,
    *,
    for_pending: bool = False,
) -> int:
    startup_reserve = int(profile.get("startup_reserve_mb", peak_estimate))
    fraction_key = (
        "pending_peak_reserve_fraction"
        if for_pending and "pending_peak_reserve_fraction" in profile
        else "peak_reserve_fraction"
    )
    try:
        peak_fraction = float(profile.get(fraction_key, 0) or 0)
    except (TypeError, ValueError):
        peak_fraction = 0.0
    peak_fraction = max(0.0, min(1.0, peak_fraction))
    if peak_fraction > 0:
        fraction_reserve = int(math.ceil(peak_estimate * peak_fraction))
        startup_reserve = max(startup_reserve, fraction_reserve)
    return max(1, min(peak_estimate, startup_reserve))


def _naive_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _effective_job_model_type(job: Any) -> str:
    return _normalize_scheduler_model_type(
        getattr(job, "model_id", None),
        getattr(job, "params", None),
        mode=getattr(job, "mode", None),
    )


def _pending_job_reservation_mb(job: "JobInfo", observed_live_by_model: Dict[str, List[int]]) -> int:
    """
    Return the scheduler packing reservation for a queued job.

    This uses live observations when available plus a model-specific surge buffer,
    falling back to the profile's pending startup reserve rather than overpacking
    cold-starting GPUs.
    """
    override_mb = _operator_vram_override_mb(job)
    if override_mb is not None:
        return override_mb
    profile = _scheduler_profile(job.model_type)
    peak_estimate = max(1, int(job.vram_estimate_mb or 1))
    pending_startup = _profile_startup_reserve(profile, peak_estimate, for_pending=True)
    if job.gpu_memory_mb:
        return max(job.gpu_memory_mb, pending_startup)
    live_surge = int(profile.get("live_surge_mb", 0))
    observed = observed_live_by_model.get(job.model_type, [])
    if observed:
        adaptive_startup = _profile_startup_reserve(profile, peak_estimate, for_pending=False)
        median_live = _median(observed) or 0
        upper_live = _upper_quantile(observed, 0.75) or median_live
        observed_live = max(median_live, upper_live)
        return max(1, min(peak_estimate, max(adaptive_startup, observed_live + live_surge)))
    return max(1, min(peak_estimate, pending_startup))


def _running_job_gpu_floor_mb(job: Any) -> int:
    from native_components import job_gpu_capacity_requirements
    try:
        declared = job_gpu_capacity_requirements(getattr(job, "model_id", None), _normalize_job_params(getattr(job, "params", None)))
    except (ValueError, OSError):
        # An unavailable authority cannot release an already-running reservation.
        return max(1, int(getattr(job, "vram_estimate_mb", 0) or 1))
    return declared.get("gpu_memory_mb", 0)


def _colabfold_cuda_card_adjusted_mb(
    job: Any,
    gpu_capacity_mb: Optional[int],
    base_mb: int,
) -> int:
    """Adjust a colabfold_cuda job's VRAM requirement for a specific GPU's capacity.

    - Tight cards (e.g. 16 GiB RTX 5060 Ti): lowers an unconstrained wide-card estimate
      to the card's shortPair / row-blocked MSA footprint so valid jobs still fit.
    - Wide cards (e.g. 40-96 GiB): raises an adaptive estimate (e.g. BioEmu2 greedy
      condBatch) when the card will allocate more than the unconstrained floor.
    - Preserves synthetic test overrides when card_est == unconstrained_est.
    """
    override_mb = _operator_vram_override_mb(job)
    if override_mb is not None:
        return override_mb
    if gpu_capacity_mb is None or gpu_capacity_mb <= 0:
        return base_mb
    raw_model = getattr(job, "raw_model_id", None) or getattr(job, "model_id", None)
    if not raw_model:
        return base_mb
    parsed_params = _normalize_job_params(getattr(job, "params", None))
    job_mode = getattr(job, "mode", None)
    seq_len = max(1, _coerce_int(getattr(job, "sequence_length", None), 300))
    canonical = _normalize_scheduler_model_type(str(raw_model), parsed_params, mode=job_mode)
    effective_len = seq_len
    if canonical == "protenix" or (
        canonical in {"boltz", "boltz2", "boltz_batch", "opendde"}
        and parsed_params.get("complex_components")
    ):
        effective_len = estimate_protenix_tokens(parsed_params, effective_len)
    cf_key = _resolve_colabfold_cuda_vram_model(
        str(raw_model),
        parsed_params,
        sequence_length=effective_len,
        mode=job_mode,
    )
    if cf_key is None:
        return base_mb
    unconstrained_est = estimate_vram(str(raw_model), seq_len, parsed_params, mode=job_mode)
    card_est = estimate_vram(
        str(raw_model),
        seq_len,
        parsed_params,
        mode=job_mode,
        gpu_capacity_mb=int(gpu_capacity_mb),
    )
    if card_est == unconstrained_est:
        return base_mb
    gpu_floor = max(0, _coerce_int(getattr(job, "gpu_memory_mb", 0), 0))
    if card_est > unconstrained_est:
        return max(base_mb, card_est, gpu_floor)
    job_vram = max(1, _coerce_int(getattr(job, "vram_estimate_mb", base_mb), base_mb))
    if job_vram >= unconstrained_est:
        if base_mb < job_vram:
            return max(1, gpu_floor, min(base_mb, card_est))
        return max(1, gpu_floor, card_est)
    return base_mb


def _running_job_reservation_mb(
    job: Any,
    live_vram_mb: Optional[int],
    *,
    gpu_floor_mb: int | None = None,
    gpu_capacity_mb: Optional[int] = None,
) -> int:
    """
    Return the scheduler reservation to account for an already-running job.

    Prefer live attribution plus a surge buffer. Only use the conservative
    pending/startup reserve while the job has no live attribution yet.
    When observed live VRAM already exceeds the static peak estimate, preserve
    the full live_surge headroom above live VRAM rather than clamping shortfall
    to zero.
    """
    override_mb = _operator_vram_override_mb(job)
    peak_estimate = override_mb if override_mb is not None else max(1, int(getattr(job, "vram_estimate_mb", 0) or 1))
    if override_mb is None and gpu_capacity_mb is not None and gpu_capacity_mb > 0:
        peak_estimate = _colabfold_cuda_card_adjusted_mb(job, gpu_capacity_mb, peak_estimate)
    profile = _scheduler_profile(_effective_job_model_type(job))
    if gpu_floor_mb is None:
        gpu_floor_mb = _running_job_gpu_floor_mb(job)
    if gpu_floor_mb:
        return max(peak_estimate, gpu_floor_mb)
    live_surge = int(profile.get("live_surge_mb", 0))
    startup_grace = int(profile.get("startup_grace_seconds", 30))

    started_at = _to_naive_utc(getattr(job, "started_at", None))
    if live_vram_mb is not None and live_vram_mb > 0:
        settled_floor = _profile_startup_reserve(profile, peak_estimate, for_pending=False)
        live_reserve = int(live_vram_mb) + live_surge
        if int(live_vram_mb) > peak_estimate:
            return max(1, live_reserve)
        return max(1, min(peak_estimate, max(settled_floor, live_reserve)))

    startup_reserve = _profile_startup_reserve(profile, peak_estimate, for_pending=True)
    if started_at is not None:
        try:
            naive_started = _naive_utc(started_at)
            age_seconds = max(0.0, (datetime.utcnow() - naive_started).total_seconds()) if naive_started is not None else 0.0
        except Exception:
            age_seconds = 0.0
        if age_seconds <= startup_grace:
            return max(1, min(peak_estimate, startup_reserve))

    return max(1, min(peak_estimate, startup_reserve))


def collect_live_vram_by_job(running_jobs: List[Any], gpu_stats: List[Any]) -> Dict[str, int]:
    """
    Attribute live GPU memory to running jobs.

    Exact process attribution is preferred. When multiple jobs share a GPU and
    only some processes can be matched exactly, the remaining GPU memory is
    distributed across the unmatched jobs proportionally to their current
    scheduler reservation. This keeps queue display and live-aware packing from
    falling back to peak estimates whenever same-model jobs share a device.
    """
    runnable = [
        job for job in running_jobs
        if getattr(job, "queue_status", None) == "running"
        and not getattr(job, "execution_target_id", None) and job_uses_assigned_gpu(job)
    ]
    if not runnable:
        return {}

    processes_by_gpu = {gpu.index: getattr(gpu, "processes", []) for gpu in gpu_stats}
    ancestor_cache: Dict[int, set[int]] = {}
    cmdline_cache: Dict[int, str] = {}
    live_vram_by_job: Dict[str, int] = {}
    jobs_by_gpu: Dict[int, List[Any]] = {}

    for job in runnable:
        gids = resolve_assigned_gpu_ids(job)
        if not gids and job.assigned_gpu is not None:
            gids = [int(job.assigned_gpu)]
        for gid in gids:
            jobs_by_gpu.setdefault(gid, []).append(job)

    for gpu_idx, gpu_jobs in jobs_by_gpu.items():
        gpu_processes = processes_by_gpu.get(gpu_idx, [])
        if not gpu_processes:
            continue
        matched_by_job: Dict[str, int] = {}

        for job in gpu_jobs:
            launcher_pid = None
            try:
                launcher_pid = int(str(getattr(job, "nextflow_run_id", "")).strip())
            except (TypeError, ValueError):
                launcher_pid = None

            matched_vram = 0
            for proc in gpu_processes:
                matched = False
                proc_pid = getattr(proc, "pid", None)

                if launcher_pid is not None and proc_pid is not None:
                    if proc_pid in ancestor_cache:
                        ancestors = ancestor_cache[proc_pid]
                    else:
                        ancestors = set()
                        try:
                            import psutil
                            ps_proc = psutil.Process(proc_pid)
                            while ps_proc is not None:
                                ancestors.add(ps_proc.pid)
                                ps_proc = ps_proc.parent()
                        except Exception:
                            pass
                        ancestor_cache[proc_pid] = ancestors
                    if launcher_pid in ancestors:
                        matched = True

                if not matched and proc_pid is not None:
                    if proc_pid in cmdline_cache:
                        cmdline = cmdline_cache[proc_pid]
                    else:
                        cmdline = ""
                        try:
                            import psutil
                            cmdline = " ".join(psutil.Process(proc_pid).cmdline()).lower()
                        except Exception:
                            cmdline = ""
                        cmdline_cache[proc_pid] = cmdline

                    candidate_tokens = [str(job.id).lower()]
                    if getattr(job, "name", None):
                        candidate_tokens.extend([
                            str(job.name).lower(),
                            str(job.name).lower().replace(" ", "."),
                        ])
                    if any(token and token in cmdline for token in candidate_tokens):
                        matched = True

                if matched:
                    matched_vram += max(getattr(proc, "memory_mb", 0), 0)

            if matched_vram > 0:
                matched_by_job[job.id] = matched_vram

        total_gpu_vram = sum(max(getattr(proc, "memory_mb", 0), 0) for proc in gpu_processes)
        matched_total = sum(matched_by_job.values())
        unmatched_jobs = [job for job in gpu_jobs if matched_by_job.get(job.id, 0) <= 0]

        if not unmatched_jobs:
            for job_id, matched_vram in matched_by_job.items():
                live_vram_by_job[job_id] = matched_vram
            continue

        if len(gpu_jobs) == 1 and matched_total <= 0:
            live_vram_by_job[gpu_jobs[0].id] = total_gpu_vram
            continue

        remaining_vram = max(0, total_gpu_vram - matched_total)
        if remaining_vram > 0:
            weighted_jobs: List[Tuple[Any, int]] = []
            for job in unmatched_jobs:
                weight = _running_job_reservation_mb(job, None)
                weighted_jobs.append((job, max(1, weight)))

            total_weight = sum(weight for _job, weight in weighted_jobs) or len(weighted_jobs)
            remaining_assignments: Dict[str, int] = {}
            fractional: List[Tuple[float, str]] = []
            allocated = 0
            for job, weight in weighted_jobs:
                raw_share = (remaining_vram * weight) / total_weight
                share = int(math.floor(raw_share))
                if share > 0:
                    remaining_assignments[job.id] = share
                    allocated += share
                fractional.append((raw_share - share, job.id))

            remainder = remaining_vram - allocated
            for _fraction, job_id in sorted(fractional, reverse=True):
                if remainder <= 0:
                    break
                remaining_assignments[job_id] = remaining_assignments.get(job_id, 0) + 1
                remainder -= 1

            for job_id, matched_vram in matched_by_job.items():
                live_vram_by_job[job_id] = matched_vram
            for job_id, shared_vram in remaining_assignments.items():
                live_vram_by_job[job_id] = live_vram_by_job.get(job_id, 0) + shared_vram
            continue

        for job_id, matched_vram in matched_by_job.items():
            live_vram_by_job[job_id] = matched_vram

    return live_vram_by_job


def _collect_live_vram_by_job_for_scheduler(running_jobs: List[Any], gpu_stats: List[Any]) -> Dict[str, int]:
    return collect_live_vram_by_job(running_jobs, gpu_stats)


def _normalize_job_params(raw_params: Any) -> Dict[str, Any]:
    """Ensure job params are a copied dict, handling JSON-encoded strings."""
    if raw_params is None:
        return {}
    if isinstance(raw_params, dict):
        return dict(raw_params)
    if isinstance(raw_params, str):
        try:
            import json
            loaded = json.loads(raw_params)
            return dict(loaded) if isinstance(loaded, dict) else {}
        except Exception:
            return {}
    return {}


def _scheduler_gpu_uuid(gpu_id: int) -> str | None:
    """Resolve scheduler index to the current physical GPU UUID."""

    from services.gpu_metadata import query_smi_gpu_map

    metadata = query_smi_gpu_map().get(int(gpu_id))
    if not isinstance(metadata, dict):
        return None
    gpu_uuid = metadata.get("uuid")
    return gpu_uuid if isinstance(gpu_uuid, str) and gpu_uuid else None


async def _claim_job_for_gpu(
    session: Any,
    job: Any,
    gpu_id: int | List[int],
    vram_estimate_mb: int,
    *,
    gpu_uuid: str | None = None,
    gpu_uuids: List[str] | None = None,
) -> Dict[str, Any] | None:
    """Atomically claim a queued job before crossing into the launch boundary."""
    from services.execution_ownership import attach_scheduler_gpu_assignment

    gpu_ids = [int(g) for g in gpu_id] if isinstance(gpu_id, (list, tuple)) else [int(gpu_id)]
    primary_gpu = gpu_ids[0]
    original = _normalize_job_params(getattr(job, "params", None))
    try:
        scheduler_params = attach_scheduler_gpu_assignment(
            original, gpu_ids if len(gpu_ids) > 1 else primary_gpu
        )
        handoff = original.get(GLOBAL_RESOURCE_ADMISSION_PARAM)
        raw_dispatch = original.get(GLOBAL_DISPATCH_AUTHORITY_PARAM)
        if (handoff is None) != (raw_dispatch is None):
            raise ResourceUsageEvidenceError(
                "resource admission and dispatch authority must be paired"
            )
        if handoff is not None:
            resolved_uuids = [u for u in (gpu_uuids or ([] if not gpu_uuid else [gpu_uuid])) if isinstance(u, str) and u]
            if len(resolved_uuids) < len(gpu_ids):
                raise ResourceUsageEvidenceError(
                    "live scheduler GPU UUID is unavailable"
                )
            dispatch_mat = materialize_scheduler_dispatch_authority(
                raw_dispatch,
                handoff=handoff,
                gpu_index=primary_gpu,
                gpu_uuid=resolved_uuids[0],
            )
            if len(gpu_ids) > 1:
                dispatch_mat = dict(dispatch_mat)
                dispatch_mat["gpu_indices"] = list(gpu_ids)
                dispatch_mat["gpu_uuids"] = list(resolved_uuids[: len(gpu_ids)])
            scheduler_params[GLOBAL_DISPATCH_AUTHORITY_PARAM] = dispatch_mat
    except (ExecutionOwnershipError, ResourceUsageEvidenceError) as exc:
        logger.warning("[CLAIM SKIPPED] %s: %s", getattr(job, "id", ""), exc)
        return None
    return await _claim_local_job(session, job, primary_gpu, vram_estimate_mb, scheduler_params, assigned_gpus=gpu_ids)


_UNSET_CURRENT_SOURCE = object()
_QUEUED_SOURCE_REBIND_BLOCKED_PARAMS = frozenset({
    "resume_work_dir",
    "resume_source_dir",
    "resume_from_job_id",
    "mutation_seed_refinement_trigger",
})
_QUEUED_SOURCE_REBIND_BLOCKED_PROVENANCE = frozenset({
    "component_retry",
    "component_checkpoint_resume",
    "component_md_resume",
    "declared_job_expansion",
    "remote_execution_receipt",
    "reorchestrated_from_job_id",
})


def _can_rebind_queued_remote_source(job: Any) -> bool:
    """Return True when a never-started queued standalone root remote Job may
    advance its stamped source identity to the current clean committed checkout
    at dispatch claim time.

    Child jobs, retained/legacy resumes, component continuations, declared
    expansions, and already-started/bundled jobs retain their pinned source.
    """
    if getattr(job, "status", None) != "queued" or getattr(job, "queue_status", None) != "queued":
        return False
    if (
        getattr(job, "started_at", None) is not None
        or getattr(job, "remote_attempt_id", None) is not None
        or getattr(job, "nextflow_run_id", None) is not None
        or getattr(job, "execution_bundle_sha256", None) is not None
        or getattr(job, "parent_job_id", None) is not None
    ):
        return False
    revision = str(getattr(job, "execution_source_revision", "") or "").strip()
    tree = str(getattr(job, "execution_source_tree", "") or "").strip()
    if not revision or not tree:
        return False
    params = _normalize_job_params(getattr(job, "params", None))
    if any(params.get(key) for key in _QUEUED_SOURCE_REBIND_BLOCKED_PARAMS):
        return False
    provenance = getattr(job, "provenance", None)
    if isinstance(provenance, dict):
        if any(provenance.get(key) for key in _QUEUED_SOURCE_REBIND_BLOCKED_PROVENANCE):
            return False
        from services.storage_blobs import hydrate_if_blob_ref, is_blob_ref

        approval = provenance.get("execution_plan_approval")
        if is_blob_ref(approval):
            try:
                approval = hydrate_if_blob_ref(approval)
            except (OSError, ValueError):
                approval = None
        if isinstance(approval, dict) and approval.get("declared_expansions"):
            return False
    return True


async def _claim_local_job(session, job, gpu_id, vram_estimate_mb, scheduler_params, *, assigned_gpus=None):
    """Publish the exclusive Job owner before either local handoff."""
    from sqlalchemy import or_, update
    from database import Job
    from db_dialect import json_type
    from services.remote_execution.targets import is_any_worker_pool

    if cancellation_intent_requested(job):
        return None
    expected_target_id = getattr(job, "execution_target_id", None)
    from_any_worker_pool = is_any_worker_pool(expected_target_id)
    if expected_target_id is not None and not from_any_worker_pool:
        return None
    original = _normalize_job_params(job.params)
    started_at = datetime.utcnow()
    provenance = dict(getattr(job, 'provenance', None) or {})
    next_provenance = dict(provenance)
    provenance_changed = False
    pending = next_provenance.get('component_checkpoint_resume')
    if pending:
        import uuid
        next_provenance['component_checkpoint_resume'] = {
            **pending, 'continuation_lease_id': uuid.uuid4().hex}
        provenance_changed = True
    extra_values: Dict[str, Any] = {}
    extra_where: list[Any] = []
    if from_any_worker_pool:
        next_provenance.setdefault('requested_execution_target_id', str(expected_target_id))
        next_provenance['resolved_execution_target'] = 'local'
        provenance_changed = True
        extra_values['execution_target_id'] = None
        extra_values['remote_state'] = None
        extra_values['error_message'] = None
        if _can_rebind_queued_remote_source(job):
            expected_rev = getattr(job, "execution_source_revision", None)
            expected_tree = getattr(job, "execution_source_tree", None)
            next_provenance.setdefault(
                'submitted_execution_source',
                {'revision': expected_rev, 'tree': expected_tree},
            )
            extra_values['execution_source_revision'] = None
            extra_values['execution_source_tree'] = None
            extra_where.extend([
                Job.execution_source_revision == expected_rev,
                Job.execution_source_tree == expected_tree,
                Job.remote_attempt_id.is_(None),
                Job.execution_bundle_sha256.is_(None),
            ])
    if provenance_changed:
        extra_values['provenance'] = next_provenance
    target_clause = (
        Job.execution_target_id == str(expected_target_id)
        if from_any_worker_pool
        else Job.execution_target_id.is_(None)
    )
    transition = await session.execute(
        update(Job)
        .where(
            (Job.provenance == provenance if getattr(job, "provenance", None) is not None
             else or_(Job.provenance.is_(None), json_type(Job.provenance) == "null")),
            target_clause,
            *extra_where,
            Job.model_id == getattr(job, "model_id", None),
            Job.mode == getattr(job, "mode", None),
            Job.batch_id == getattr(job, "batch_id", None),
            Job.sequence_length == getattr(job, "sequence_length", None),
            Job.vram_estimate_mb == getattr(job, 'vram_estimate_mb', None),
            Job.id == str(job.id),
            Job.status == "queued",
            Job.queue_status == "queued",
            Job.paused.is_(False),
            Job.assigned_gpu.is_(None),
            Job.pinned_gpu == getattr(job, "pinned_gpu", None),
            Job.params == original,
            Job.started_at.is_(None),
            Job.nextflow_run_id.is_(None),
        )
        .values(
            status="running",
            queue_status="running",
            started_at=started_at,
            assigned_gpu=gpu_id,
            assigned_gpus=list(assigned_gpus) if assigned_gpus else ([int(gpu_id)] if gpu_id is not None else None),
            vram_estimate_mb=int(vram_estimate_mb),
            params=scheduler_params,
            **extra_values,
        )
        .execution_options(synchronize_session="fetch")
    )
    if int(transition.rowcount or 0) != 1:
        return None
    if from_any_worker_pool:
        job.execution_target_id = None
        job.remote_state = None
        job.error_message = None
        if 'execution_source_revision' in extra_values:
            job.execution_source_revision = None
            job.execution_source_tree = None
        job.provenance = next_provenance
    return scheduler_params


def _reservation_shortfall_mb(
    job: Any,
    live_vram_mb: Optional[int],
    *,
    gpu_floor_mb: int | None = None,
    gpu_capacity_mb: Optional[int] = None,
) -> int:
    """Measured device use already includes only *attributed* live bytes."""
    reservation = _running_job_reservation_mb(
        job,
        live_vram_mb,
        gpu_floor_mb=gpu_floor_mb,
        gpu_capacity_mb=gpu_capacity_mb,
    )
    return max(0, reservation - (live_vram_mb or 0))


def _remote_owner_settled_for_live_packing(
    owner: Any,
    owner_model_type: str,
    live: Optional[int],
    *,
    gpu_floor_mb: int,
    now: datetime,
    gpu_capacity_mb: Optional[int] = None,
) -> bool:
    """Return True iff a running remote claim may release static admission_floor
    and pack using settled live VRAM + surge reservation.

    Preserves conservative admission_floor whenever:
    - owner is nanopore (handled via nanopore fractional floor),
    - owner is not in running state (e.g. preparing),
    - live VRAM is unattributed (None) or non-positive,
    - owner declares an explicit hardware gpu_floor_mb > 0,
    - owner_model_type has no SCHEDULER_RESERVATION_PROFILES entry,
    - owner.started_at is missing or still inside startup_grace_seconds,
    - owner is a wide-card colabfold_cuda job whose late-stage spike (confidence
      head, OpenDDE structural expansion, random deep-MSA recycle draw, or greedy
      BioEmu2 condBatch) exceeds live_surge_mb.
    """
    raw_owner_model = str(owner_model_type or "").strip().lower()
    if raw_owner_model == "nanopore":
        return False
    normalized_owner_model = _normalize_scheduler_model_type(
        raw_owner_model,
        getattr(owner, "params", None),
        mode=getattr(owner, "mode", None),
    )
    if normalized_owner_model == "nanopore":
        return False
    if getattr(owner, "queue_status", None) != "running":
        return False
    if live is None or live <= 0:
        return False
    if gpu_floor_mb > 0:
        return False
    profile = _scheduler_profile(normalized_owner_model)
    if not profile:
        return False
    live_surge = int(profile.get("live_surge_mb", 0))
    late_spike = _colabfold_cuda_late_spike_mb(
        owner,
        owner_model_type,
        gpu_capacity_mb=gpu_capacity_mb,
    )
    if late_spike > live_surge:
        return False
    started_at = _to_naive_utc(getattr(owner, "started_at", None))
    if started_at is None:
        return False
    startup_grace = max(0, int(profile.get("startup_grace_seconds", 30)))
    elapsed = (now - started_at).total_seconds()
    return elapsed >= startup_grace


# One warm resident slot's footprint an incoming fold may reuse instead of allocating.
REUSABLE_WARM_SLOT_MB = 6500


def _resident_excess_mb(resident_procs: List[Dict[str, Any]], bms_obs_mb: int, shortfall_mb: int,
                        n_gpu_claims: int) -> int:
    """Resident `--serve` VRAM on one GPU that running reservations do not already cover.

    An idle slot (no fold handed off) keeps the pages of its last fold until it
    is evicted; those pages belong to no running job, so a reservation that has
    not materialised yet must not absorb them. Only memory of slots that are
    folding counts against the running jobs' reservations. One idle slot's warm
    footprint (weights) is credited back, because the next fold may land on it.
    Rows without `active_jobs` (older telemetry probes) keep the aggregate rule.
    """
    resident_obs = int(sum(float(p.get("memory_used_mb") or 0) for p in resident_procs))
    if not resident_procs or any(not isinstance(p.get("active_jobs"), int) for p in resident_procs):
        warm = REUSABLE_WARM_SLOT_MB if len(resident_procs) > n_gpu_claims else 0
        return max(0, resident_obs - (bms_obs_mb + shortfall_mb) - warm)
    idle = [float(p.get("memory_used_mb") or 0) for p in resident_procs if p["active_jobs"] == 0]
    active_obs = sum(float(p.get("memory_used_mb") or 0) for p in resident_procs if p["active_jobs"] > 0)
    warm_credit = min(float(REUSABLE_WARM_SLOT_MB), max(idle)) if idle else 0.0
    return int(max(0.0, sum(idle) - warm_credit) + max(0.0, active_obs - (bms_obs_mb + shortfall_mb)))


def _remote_attributed_vram_mb(job, target, telemetry, index):
    """Credit only same-sample process bytes bound to this target/attempt generation."""
    receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
    if job.queue_status == 'preparing' or not job.remote_attempt_id or not receipt.get('boot_id'):
        return None
    gpu = next((row for row in telemetry.get('gpus', []) if row.get('index') == index), {})
    rows = [row for row in telemetry.get('gpu_processes', []) if row.get('gpu_uuid') == gpu.get('uuid')]
    # Inconsistent device/process samples receive no credit, never aggregate subtraction.
    if any(type(row.get('memory_used_mb')) not in (int, float) or not 0 <= row['memory_used_mb'] < float('inf') for row in rows):
        return None
    if sum(row['memory_used_mb'] for row in rows) > (gpu.get('memory_used_mb') or 0):
        return None
    matching = [row for row in rows if row.get('job_id') == str(job.id)
        and row.get('attempt_id') == job.remote_attempt_id and row.get('execution_target_id') == str(target.id)
        and row.get('boot_id') == receipt['boot_id'] and row.get('generation') == receipt.get('generation', 0)
        and row.get('continuation_lease_id') == receipt.get('continuation_lease_id')]
    return int(sum(row['memory_used_mb'] for row in matching)) if matching else None


def _to_naive_utc(value: Any) -> Optional[datetime]:
    """Normalize an ISO-8601 string or aware/naive datetime to naive UTC."""
    if value is None:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    elif isinstance(value, datetime):
        dt = value
    else:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def extract_partition_policy(provider_metadata: dict | None) -> dict[str, Any]:
    """Normalize optional target.provider_metadata['partition'] policy."""
    defaults: dict[str, Any] = {
        "max_vram_mb": None,
        "reserved_vram_mb": 0,
        "max_concurrent_jobs": None,
        "target_vram_fill": None,
    }
    if not isinstance(provider_metadata, dict):
        return defaults
    raw = provider_metadata.get("partition")
    if not isinstance(raw, dict):
        return defaults

    def _parse_int(val: Any) -> int | None:
        if val is None or isinstance(val, bool):
            return None
        if isinstance(val, float) and not math.isfinite(val):
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    max_vram = _parse_int(raw.get("max_vram_mb"))
    reserved_vram = _parse_int(raw.get("reserved_vram_mb"))
    max_concurrent = _parse_int(raw.get("max_concurrent_jobs"))

    raw_fill = raw.get("target_vram_fill")
    target_fill: float | None = None
    if raw_fill is not None and not isinstance(raw_fill, bool):
        try:
            parsed_fill = float(raw_fill)
            if math.isfinite(parsed_fill) and parsed_fill > 0:
                target_fill = max(0.05, min(0.99, parsed_fill))
        except (TypeError, ValueError):
            target_fill = None

    return {
        "max_vram_mb": max_vram if max_vram is not None and max_vram > 0 else None,
        "reserved_vram_mb": max(0, reserved_vram) if reserved_vram is not None else 0,
        "max_concurrent_jobs": max_concurrent if max_concurrent is not None and max_concurrent > 0 else None,
        "target_vram_fill": target_fill,
    }


async def _begin_immediate_if_sqlite(session: Any, *, release_clean_read_tx: bool = False) -> bool:
    """Acquire SQLite BEGIN IMMEDIATE when starting a fresh write transaction.

    Never disturbs an active nested savepoint or uncommitted ORM writes, and
    never expires loaded objects on sessions with expire_on_commit=True.
    """
    if not hasattr(session, "in_transaction"):
        return False
    try:
        bind = session.get_bind()
    except Exception:
        bind = getattr(session, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) != "sqlite":
        return False
    if hasattr(session, "in_nested_transaction") and session.in_nested_transaction():
        return False
    if session.in_transaction():
        if not release_clean_read_tx:
            return False
        sync_session = getattr(session, "sync_session", None)
        if getattr(sync_session, "expire_on_commit", True):
            return False
        if session.new or session.dirty or session.deleted:
            return False
        await session.commit()
    if not session.in_transaction():
        from sqlalchemy import text
        await session.execute(text("BEGIN IMMEDIATE"))
        return True
    return False


def _remote_job_cpu_ram_requirements(job: Any) -> tuple[int, int]:
    """Derive a remote Job's CPU core and RAM byte reservation without I/O."""
    prov = getattr(job, "provenance", None) or {}
    assignment = prov.get("remote_execution_assignment") or {}
    resources = assignment.get("resources") if isinstance(assignment, dict) else None
    if isinstance(resources, dict):
        req = resources.get("required") if isinstance(resources.get("required"), dict) else None
        if isinstance(req, dict):
            cpus = req.get("cpus")
            mem = req.get("memory_bytes")
            if isinstance(cpus, int) and cpus > 0 and isinstance(mem, int) and mem > 0:
                return cpus, mem
    snap = assignment.get("admission_snapshot") if isinstance(assignment, dict) else None
    if isinstance(snap, dict):
        cpus = snap.get("required_cpus")
        mem = snap.get("required_memory_bytes")
        if isinstance(cpus, int) and cpus > 0 and isinstance(mem, int) and mem > 0:
            return cpus, mem
    from services.remote_execution.targets import selected_plan_cpu_ram_requirements
    from services.storage_blobs import hydrate_if_blob_ref
    approval = hydrate_if_blob_ref(prov.get("execution_plan_approval")) if isinstance(prov, dict) else None
    if isinstance(approval, dict) and isinstance(approval.get("plan"), dict):
        parsed = selected_plan_cpu_ram_requirements(approval["plan"])
        if parsed["cpus"] > 0 or parsed["memory_bytes"] > 0:
            return int(parsed["cpus"]), int(parsed["memory_bytes"])
    model_id = str(getattr(job, "model_id", "") or "").strip().lower()
    mode = str(getattr(job, "mode", "") or "").strip()
    try:
        from model_registry import selected_execution_metadata
        from services.nextflow import MODEL_MODE_WORKFLOW_ENTRYPOINTS, native_plan_metadata_settings
        if (model_id, mode) in MODEL_MODE_WORKFLOW_ENTRYPOINTS:
            params = _normalize_job_params(getattr(job, "params", None))
            metadata = selected_execution_metadata(
                model_id,
                mode,
                native_plan_metadata_settings(model_id, params),
                MODEL_MODE_WORKFLOW_ENTRYPOINTS[(model_id, mode)],
            )
            parsed = selected_plan_cpu_ram_requirements(metadata)
            if parsed["cpus"] > 0 or parsed["memory_bytes"] > 0:
                return int(parsed["cpus"]), int(parsed["memory_bytes"])
    except Exception:
        pass
    return 0, 0


def _target_has_model_affinity(target: Any, model_id: str | None) -> bool:
    normalized = str(model_id or "").strip().lower()
    if not normalized:
        return False
    meta = getattr(target, "provider_metadata", None) or {}
    if not isinstance(meta, dict):
        return False
    art_inv = meta.get("artifact_inventory")
    if isinstance(art_inv, dict):
        sel = art_inv.get("selection")
        if isinstance(sel, dict) and str(sel.get("model_id") or "").strip().lower() == normalized:
            return True
    rt_inv = meta.get("runtime_inventory")
    if isinstance(rt_inv, dict):
        for rel in (rt_inv.get("releases") or []):
            if not isinstance(rel, dict):
                continue
            sel = rel.get("selection")
            if isinstance(sel, dict) and str(sel.get("model_id") or "").strip().lower() == normalized:
                if rel.get("state") in {"verified", "current"}:
                    return True
    return False


async def _reserve_remote_capacity(
    session: Any, job: Any, target: Any, *, vram_estimate_mb: int,
    gpu_ids: List[int], admission_snapshot: Dict[str, Any] | None = None,
    required_gpus: int | None = None,
) -> Dict[str, Any] | None:
    """Revalidate the existing packer under the target-row writer lock.

    Caller owns the savepoint/Job CAS and commit. The target is only a mutex:
    neither its legacy lease pointer nor epoch is changed. Continuations use
    this same admission owner before their existing complete Job transition.
    """
    import uuid
    from sqlalchemy import func, literal_column, select, update, or_
    from database import ExecutionTarget, Job
    from services.remote_execution.claims import POLICY, IDENTITY_FIELDS, outstanding_claim_clause
    from services.remote_execution.targets import INVENTORY_MAX_AGE_SECONDS, remote_target_telemetry
    from native_components import job_gpu_capacity_requirements

    snapshot = dict(admission_snapshot or {})
    identity = {key: getattr(target, key) for key in IDENTITY_FIELDS}
    if snapshot.get("target_identity", identity) != identity:
        return None
    # Obtain telemetry before the write lock, never hold SQLite across SSH.
    telemetry = snapshot.pop("telemetry", None)
    if telemetry is None:
        try:
            telemetry = await remote_target_telemetry(target)
        except Exception:
            telemetry = None
    await _begin_immediate_if_sqlite(session, release_clean_read_tx=False)
    now = datetime.utcnow()
    target_where = (
        ExecutionTarget.id == str(target.id),
        *(getattr(ExecutionTarget, key) == value for key, value in identity.items()),
        ExecutionTarget.active.is_(True), ExecutionTarget.state == "ready",
        ExecutionTarget.provider_metadata["inventory"]["status"].as_string() == "complete",
        ExecutionTarget.provider_metadata["inventory"]["present"].as_boolean().is_(True),
        ExecutionTarget.provider_metadata["inventory"]["running"].as_boolean().is_(True),
        ExecutionTarget.provider_metadata["inventory"]["checked_at"].as_string() >=
            (now - timedelta(seconds=INVENTORY_MAX_AGE_SECONDS)).isoformat(),
        ExecutionTarget.provider_metadata["inventory"]["checked_at"].as_string() <= now.isoformat(),
    )
    bind = getattr(session, "bind", None)
    if bind is None and hasattr(session, "get_bind"):
        try:
            bind = session.get_bind()
        except Exception:
            bind = None
    is_sqlite = getattr(getattr(bind, "dialect", None), "name", None) == "sqlite"
    from db_dialect import json_text

    if is_sqlite:
        # BEGIN IMMEDIATE already holds the SQLite writer lock. Verify target
        # eligibility and read only partition/boot keys without rewriting the
        # multi-MB ExecutionTarget row into the WAL on rejected capacity checks.
        meta_row = (await session.execute(
            select(
                json_text(ExecutionTarget.provider_metadata, "partition"),
                json_text(ExecutionTarget.provider_metadata, "managed_boot_id"),
            ).where(*target_where)
        )).first()
        if meta_row is None:
            return None
    else:
        locked = await session.execute(update(ExecutionTarget).where(
            *target_where
        ).values(updated_at=now).execution_options(synchronize_session=False))
        if locked.rowcount != 1:
            return None
        meta_row = (await session.execute(
            select(
                json_text(ExecutionTarget.provider_metadata, "partition"),
                json_text(ExecutionTarget.provider_metadata, "managed_boot_id"),
            ).where(ExecutionTarget.id == str(target.id))
        )).first()
    raw_partition = meta_row[0] if meta_row is not None else None
    raw_boot_id = meta_row[1] if meta_row is not None else None
    if isinstance(raw_partition, str):
        try:
            raw_partition = json.loads(raw_partition)
        except (ValueError, TypeError):
            raw_partition = None
    fresh_metadata = {
        "partition": raw_partition,
        "managed_boot_id": raw_boot_id,
    }
    if raw_partition is None and raw_boot_id is None:
        fallback_meta = getattr(target, "provider_metadata", None)
        if isinstance(fallback_meta, dict):
            fresh_metadata = fallback_meta
    partition = extract_partition_policy(fresh_metadata)

    selected = list(gpu_ids)
    if vram_estimate_mb and (not telemetry or not telemetry.get("available")):
        return None
    has_host_telemetry = bool(
        isinstance(telemetry, dict)
        and telemetry.get("available")
        and (isinstance(telemetry.get("cpu"), dict) or isinstance(telemetry.get("ram"), dict))
    )
    claims: List[Any] = []
    if vram_estimate_mb or partition["max_concurrent_jobs"] is not None or has_host_telemetry:
        from services.remote_execution.claims import shared_claim_clause as _shared_claim_clause
        _shared_ids = list((await session.execute(select(Job.id).where(
            Job.execution_target_id == str(target.id),
            Job.id != str(job.id),
            _shared_claim_clause(),
        ))).scalars().all())
        _leased_id = (await session.execute(select(ExecutionTarget.leased_job_id).where(
            ExecutionTarget.id == str(target.id),
            ExecutionTarget.leased_job_id.is_not(None),
            ExecutionTarget.leased_job_id != str(job.id),
        ))).scalar_one_or_none()
        _claim_ids = list(dict.fromkeys(_shared_ids + ([str(_leased_id)] if _leased_id else [])))
        if _claim_ids:
            claims = (await session.execute(select(Job).where(
                Job.id.in_(_claim_ids),
                Job.execution_target_id == str(target.id),
            ).execution_options(populate_existing=True))).scalars().all()
        if partition["max_concurrent_jobs"] is not None and len(claims) >= partition["max_concurrent_jobs"]:
            return None

    # Enforce cumulative remote CPU and RAM budgets across outstanding claims
    # whenever telemetry reports container/host capacity.
    req_cpus, req_ram_bytes = _remote_job_cpu_ram_requirements(job)
    if has_host_telemetry and (req_cpus > 0 or req_ram_bytes > 0):
        cpu_info = telemetry.get("cpu") if isinstance(telemetry.get("cpu"), dict) else {}
        ram_info = telemetry.get("ram") if isinstance(telemetry.get("ram"), dict) else {}
        alloc_cores = cpu_info.get("allocated_cores")
        ram_limit_bytes = ram_info.get("limit_bytes")
        observed_ram_used = ram_info.get("used_bytes")
        reserved_cpus = 0
        reserved_ram_bytes = 0
        preparing_ram_bytes = 0
        for owner in claims:
            o_cpus, o_ram = _remote_job_cpu_ram_requirements(owner)
            reserved_cpus += o_cpus
            reserved_ram_bytes += o_ram
            if getattr(owner, "queue_status", None) == "preparing":
                preparing_ram_bytes += o_ram
        if req_cpus > 0 and isinstance(alloc_cores, (int, float)) and not isinstance(alloc_cores, bool) and alloc_cores > 0:
            if reserved_cpus + req_cpus > float(alloc_cores) + 1e-6:
                return None
        if req_ram_bytes > 0 and isinstance(ram_limit_bytes, (int, float)) and not isinstance(ram_limit_bytes, bool) and ram_limit_bytes > 0:
            if reserved_ram_bytes + req_ram_bytes > float(ram_limit_bytes):
                return None
            obs_ram = float(observed_ram_used) if isinstance(observed_ram_used, (int, float)) and not isinstance(observed_ram_used, bool) and observed_ram_used >= 0 else 0.0
            if obs_ram + preparing_ram_bytes + req_ram_bytes > float(ram_limit_bytes):
                return None
        snapshot["required_cpus"] = req_cpus
        snapshot["required_memory_bytes"] = req_ram_bytes
        snapshot["reserved_cpus"] = reserved_cpus
        snapshot["reserved_memory_bytes"] = reserved_ram_bytes
        if isinstance(alloc_cores, (int, float)) and not isinstance(alloc_cores, bool):
            snapshot["allocated_cores"] = float(alloc_cores)
        if isinstance(ram_limit_bytes, (int, float)) and not isinstance(ram_limit_bytes, bool):
            snapshot["ram_limit_bytes"] = int(ram_limit_bytes)

    if vram_estimate_mb:
        # Only target-qualified device overrides apply here; numeric keys,
        # workflow pins and batch locks still belong to the controller GPUs.
        policy = read_scheduler_config()
        global_policy = policy.get("global", {})
        config = {"global": {key: global_policy[key] for key in (
            "target_vram_fill", "vram_safety_margin_mb", "capacity_weight", "emptiness_weight",
            "busy_threshold", "cooldown_ms", "nanopore_vram_fraction") if key in global_policy}}
        config["global"].setdefault("target_vram_fill", 0.75)
        if partition["target_vram_fill"] is not None:
            config["global"]["target_vram_fill"] = partition["target_vram_fill"]
        max_vram_mb = partition["max_vram_mb"]
        reserved_vram_mb = partition["reserved_vram_mb"]
        if max_vram_mb is not None:
            config["global"]["_partition_max_vram_mb"] = max_vram_mb

        gpu_count = int((target.capabilities or {}).get("gpu_count") or 0)
        rows = [row for row in telemetry.get("gpus", []) if isinstance(row, dict)
                and isinstance(row.get("index"), int) and 0 <= row["index"] < gpu_count and row.get("uuid")]
        rows_by_index = {row["index"]: row for row in rows}
        config["overrides"] = {str(row["index"]): dict(
            policy.get("overrides", {}).get(f'{target.id}:gpu:{row["index"]}', {}),
            **policy.get("overrides", {}).get(f'{target.id}:gpu:{row["uuid"]}', {})) for row in rows}

        shortfall: Dict[int, int] = {}
        counts: Dict[int, int] = {}
        bms_observed: Dict[int, int] = {}
        unattributed_floor: Dict[int, int] = {}
        for owner in claims:
            assignment = (owner.provenance or {}).get("remote_execution_assignment") or {}
            indices = assignment.get("gpu_indices")
            if indices is None:
                indices = _normalize_pinned_gpus((owner.params or {}).get("pinned_gpus")
                    or (owner.params or {}).get("bcp_gpu_ids")) or (
                    [owner.assigned_gpu] if owner.assigned_gpu is not None else [])
            if owner.vram_estimate_mb == 0 or not indices:
                continue
            owner_model_type = _effective_job_model_type(owner)
            gpu_floor_mb = _running_job_gpu_floor_mb(owner)
            admission_devices = {
                device.get("gpu_index"): device
                for device in (assignment.get("admission_snapshot") or {}).get("devices", [])
                if isinstance(device, dict) and isinstance(device.get("gpu_index"), int)
            }
            for index in set(indices):
                counts[index] = counts.get(index, 0) + 1
                live = _remote_attributed_vram_mb(owner, target, telemetry, index)
                if live is not None and live > 0:
                    bms_observed[index] = bms_observed.get(index, 0) + live
                row = rows_by_index.get(index)
                card_total_mb = int(row.get("memory_total_mb") or 0) if row else int(
                    (admission_devices.get(index) or {}).get("memory_total_mb") or 0
                )
                owner_card_cap = card_total_mb if card_total_mb > 0 else None
                admission_floor = int((assignment.get("admission_snapshot") or {}).get("required_per_gpu_mb") or 0)
                nanopore_floor = 0
                if owner_model_type == "nanopore":
                    if card_total_mb > 0:
                        effective_card_mb = min(card_total_mb, max_vram_mb) if max_vram_mb is not None else card_total_mb
                        nanopore_floor = max(1, int(effective_card_mb * _nanopore_vram_fraction(config)))
                floor = max(admission_floor, nanopore_floor)
                if owner_model_type == "nanopore" and nanopore_floor > 0:
                    reserve = max(0, floor - (live or 0))
                elif _remote_owner_settled_for_live_packing(
                    owner,
                    owner_model_type,
                    live,
                    gpu_floor_mb=gpu_floor_mb,
                    now=now,
                    gpu_capacity_mb=owner_card_cap,
                ):
                    reserve = _reservation_shortfall_mb(
                        owner, live, gpu_floor_mb=0, gpu_capacity_mb=owner_card_cap
                    )
                else:
                    reserve = max(
                        _reservation_shortfall_mb(
                            owner, live, gpu_floor_mb=gpu_floor_mb, gpu_capacity_mb=owner_card_cap
                        ),
                        max(0, floor - (live or 0)),
                    )
                if card_total_mb >= 65536 and owner_model_type == "protenix":
                    _op = {**_normalize_job_params(getattr(owner, "params", None)), "execution_target_id": str(target.id)}
                    _om = str(getattr(owner, "model_id", None) or "").strip().lower()
                    _et = estimate_protenix_tokens(_op, max(1, _coerce_int(getattr(owner, "sequence_length", None), 300)))
                    if (
                        _et <= 1050
                        and _resolve_colabfold_cuda_vram_model(_om, _op, sequence_length=_et, mode=getattr(owner, "mode", None)) == "protenix"
                        and _coerce_bool(_op.get("protenix_use_msa", True), default=True)
                    ):
                        _copack_cap = int(5800.0 + 3.8 * float(_et) + max(92.0 * ((_et / 100.0) ** 2), 10.5 * float(_et)))
                        reserve = min(reserve, max(0, _copack_cap - (live or 0)))
                shortfall[index] = shortfall.get(index, 0) + reserve
                if live is None and getattr(owner, "queue_status", None) != "preparing":
                    unattributed_floor[index] = unattributed_floor.get(index, 0) + reserve

        job_params_norm = _normalize_job_params(job.params)
        requirements = job_gpu_capacity_requirements(job.model_id, job_params_norm)
        req_gpus = int(required_gpus) if required_gpus is not None else resolve_requested_gpu_count(
            getattr(job, "model_id", None), job_params_norm
        )
        req_gpus = max(1, req_gpus)
        override_mb = _operator_vram_override_mb(job)
        effective_vram_mb = override_mb if override_mb is not None else int(vram_estimate_mb)
        info = JobInfo(id=str(job.id), name=job.name or str(job.id),
            model_type=_effective_job_model_type(job), vram_estimate_mb=effective_vram_mb,
            sequence_length=job.sequence_length or 300, priority=job.priority or 0,
            pinned_gpu=None, created_at=_to_naive_utc(job.created_at) or now,
            minimum_gpu_memory_mb=requirements["minimum_gpu_memory_mb"],
            gpu_memory_mb=requirements.get("gpu_memory_mb", 0),
            required_gpus=req_gpus,
            raw_model_id=getattr(job, "model_id", None),
            params={**job_params_norm, "execution_target_id": str(target.id)},
            mode=getattr(job, "mode", None),
            operator_vram_override_mb=override_mb)
        info.scheduler_reservation_mb = _pending_job_reservation_mb(info, {})
        def _medium_protenix_copack_cap_mb(jobj: Any, card_mb: int) -> Optional[int]:
            if card_mb < 65536:
                return None
            jparams = {**_normalize_job_params(getattr(jobj, "params", None)), "execution_target_id": str(target.id)}
            raw_mid = str(getattr(jobj, "raw_model_id", None) or getattr(jobj, "model_id", None) or "").strip().lower()
            jmode = getattr(jobj, "mode", None)
            if _normalize_scheduler_model_type(raw_mid, jparams, mode=jmode) != "protenix":
                return None
            eff_tok = estimate_protenix_tokens(jparams, max(1, _coerce_int(getattr(jobj, "sequence_length", None), 300)))
            if eff_tok > 1050:
                return None
            if _resolve_colabfold_cuda_vram_model(raw_mid, jparams, sequence_length=eff_tok, mode=jmode) != "protenix":
                return None
            if not _coerce_bool(jparams.get("protenix_use_msa", True), default=True):
                return None
            # Row-blocked MSA floor + 4.5 GiB headroom (~14.5 GiB at 600 tok -> packs 6x on 96 GiB safely)
            pair_mb = 92.0 * ((eff_tok / 100.0) ** 2)
            return int(5800.0 + 3.8 * float(eff_tok) + max(pair_mb, 10.5 * float(eff_tok)))

        # Released claims still contribute their last launch during cooldown.
        cooldown_ms = max(0, int(global_policy.get("cooldown_ms", 0) or 0))
        cutoff = now - timedelta(milliseconds=cooldown_ms)
        recent: List[Any] = []
        if cooldown_ms:
            from types import SimpleNamespace as _CooldownNS
            _cutoff_iso = cutoff.isoformat()
            _recent_by_id: Dict[str, Any] = {}
            for _stmt in (
                select(
                    Job.id, Job.started_at, Job.assigned_gpu,
                    json_text(Job.provenance, "remote_execution_assignment").label("assign_json"),
                ).where(
                    Job.execution_target_id == str(target.id),
                    Job.id != str(job.id),
                    Job.started_at >= cutoff,
                ),
                select(
                    Job.id, Job.started_at, Job.assigned_gpu,
                    json_text(Job.provenance, "remote_execution_assignment").label("assign_json"),
                ).where(
                    Job.execution_target_id == str(target.id),
                    Job.id != str(job.id),
                    json_text(Job.provenance, "remote_execution_assignment", "claimed_at").is_not(None),
                    json_text(Job.provenance, "remote_execution_assignment", "claimed_at") >= _cutoff_iso,
                ),
            ):
                for _rid, _rsa, _rag, _rassign in (await session.execute(_stmt)).all():
                    if str(_rid) in _recent_by_id:
                        continue
                    _parsed_assign = json.loads(_rassign) if isinstance(_rassign, str) else (_rassign if isinstance(_rassign, dict) else {})
                    _recent_by_id[str(_rid)] = _CooldownNS(
                        id=_rid,
                        started_at=_rsa,
                        assigned_gpu=_rag,
                        provenance={"remote_execution_assignment": _parsed_assign} if _parsed_assign else {},
                    )
            recent = list(_recent_by_id.values())
        last_launch: Dict[int, datetime] = {}
        for owner in {str(owner.id): owner for owner in [*recent, *claims]}.values():
            assignment = (owner.provenance or {}).get("remote_execution_assignment") or {}
            claimed_dt = _to_naive_utc(assignment.get("claimed_at"))
            started_dt = _to_naive_utc(owner.started_at)
            stamps = [dt for dt in (claimed_dt, started_dt) if dt is not None]
            stamp = max(stamps) if stamps else None
            devices = (assignment.get("admission_snapshot") or {}).get("devices", [])
            for row in rows:
                matches = any(device.get("gpu_uuid") == row["uuid"] for device in devices) if devices else (
                    row["index"] in (assignment.get("gpu_indices") or [owner.assigned_gpu]))
                if matches and stamp is not None:
                    last_launch[row["index"]] = max(last_launch.get(row["index"], stamp), stamp)

        states: List[GPUState] = []
        eligible_states: List[GPUState] = []
        use_unattributed_floor = (
            reserved_vram_mb > 0
            or max_vram_mb is not None
            or str(getattr(target, "provider", "") or "").strip().lower() == "colab"
        )
        for row in rows:
            idx = row["index"]
            raw_total_mb = int(row.get("memory_total_mb") or 0)
            observed_used_mb = int(row.get("memory_used_mb") or 0)
            bms_obs = bms_observed.get(idx, 0)
            estimated_bms_used = (
                bms_obs + unattributed_floor.get(idx, 0)
                if use_unattributed_floor
                else bms_obs
            )
            resident_procs_gpu = [
                p for p in (telemetry.get("resident_gpu_processes") or [])
                if isinstance(p, dict) and p.get("gpu_uuid") == row.get("uuid")
            ]
            resident_obs = int(sum(float(p.get("memory_used_mb") or 0) for p in resident_procs_gpu))
            n_gpu_claims = sum(
                1 for owner in claims
                if idx in (
                    ((owner.provenance or {}).get("remote_execution_assignment") or {}).get("gpu_indices")
                    or ([owner.assigned_gpu] if owner.assigned_gpu is not None else [])
                )
            )
            resident_excess_mb = _resident_excess_mb(
                resident_procs_gpu, bms_obs, shortfall.get(idx, 0), n_gpu_claims)
            non_bms_obs = max(0, observed_used_mb - estimated_bms_used - resident_obs)
            effective_non_bms = max(non_bms_obs, reserved_vram_mb)
            effective_used_mb = bms_obs + effective_non_bms + shortfall.get(idx, 0) + resident_excess_mb
            bms_projected_mb = bms_obs + shortfall.get(idx, 0)
            state = GPUState(
                index=idx,
                name=str(row.get("name") or "remote"),
                memory_used_mb=effective_used_mb,
                memory_total_mb=raw_total_mb,
                memory_free_mb=max(0, raw_total_mb - effective_used_mb),
                utilization=int(row.get("utilization") or 0),
                temperature=0,
                power_draw_w=_optional_float(row.get("power_draw_w")),
                power_limit_w=_optional_float(row.get("power_limit_w")),
            )
            states.append(state)
            _med_cap = _medium_protenix_copack_cap_mb(info, raw_total_mb)
            if _med_cap is not None and override_mb is None:
                info = replace(
                    info,
                    vram_estimate_mb=min(info.vram_estimate_mb, _med_cap),
                    scheduler_reservation_mb=min(
                        info.scheduler_reservation_mb if info.scheduler_reservation_mb is not None else _med_cap,
                        _med_cap,
                    ),
                )
            effective_card_mb = min(raw_total_mb, max_vram_mb) if max_vram_mb is not None else raw_total_mb
            incoming_req = (
                max(1, int(effective_card_mb * _nanopore_vram_fraction(config)))
                if info.model_type == "nanopore"
                else _job_required_mb(info, raw_total_mb, config)
            )
            if info.model_type == "nanopore":
                safety_margin = _gpu_safety_margin_mb(idx, config)
                base_req = (
                    info.scheduler_reservation_mb
                    if info.scheduler_reservation_mb is not None
                    else info.vram_estimate_mb
                )
                physical_floor_req = max(incoming_req, base_req)
                if effective_used_mb + physical_floor_req + safety_margin > raw_total_mb:
                    continue
                if non_bms_obs > 0 and max_vram_mb is not None:
                    gpu_fill = _gpu_target_fill(idx, config)
                    if effective_used_mb + physical_floor_req + safety_margin > int(raw_total_mb * gpu_fill):
                        continue
            elif effective_used_mb + incoming_req > raw_total_mb:
                continue
            if max_vram_mb is not None and bms_projected_mb + incoming_req > max_vram_mb:
                continue
            eligible_states.append(state)

        limit = policy.get("concurrency_limits", {}).get(info.model_type)
        if isinstance(limit, str) and limit.lower() == "auto":
            limit = _compute_auto_limit(info.model_type, [info], states, config,
                running_jobs_per_gpu=counts, gpu_capabilities={})
        if limit is not None and not isinstance(limit, str):
            if sum(_effective_job_model_type(owner) == info.model_type for owner in claims) >= limit:
                return None
        fill = config["global"]["target_vram_fill"]
        if len(rows) < req_gpus:
            return None
        if selected:
            if len(selected) < req_gpus:
                return None
            # Remote requested sets (not local allowlists) reserve every member.
            if any(not pack_jobs_to_gpus([replace(info, pinned_gpu=index, required_gpus=1)], eligible_states, fill,
                                        config, running_jobs_per_gpu=counts, gpu_last_launch_at=last_launch,
                                        gpu_capabilities={}) for index in selected):
                return None
        else:
            packed_sets = pack_jobs_to_gpu_sets([replace(info, required_gpus=req_gpus)], eligible_states, fill, config,
                running_jobs_per_gpu=counts, gpu_last_launch_at=last_launch, gpu_capabilities={})
            if not packed_sets:
                return None
            selected = list(packed_sets[0][1])
        selected_rows = [row for row in rows if row["index"] in selected]
        required_per_gpu_mb = info.scheduler_reservation_mb
        selected_reqs = [
            _job_required_mb(info, int(row.get("memory_total_mb") or 0), config)
            for row in selected_rows
            if int(row.get("memory_total_mb") or 0) > 0
        ]
        if selected_reqs:
            required_per_gpu_mb = max(selected_reqs)
        snapshot.update(schema="bms.remote-gpu-admission.v1", observed_at=telemetry.get("observed_at"),
            required_per_gpu_mb=required_per_gpu_mb,
            minimum_gpu_memory_mb=info.minimum_gpu_memory_mb,
            devices=[dict(gpu_index=row["index"], gpu_uuid=row["uuid"],
                          memory_total_mb=row.get("memory_total_mb"), memory_used_mb=row.get("memory_used_mb"))
                     for row in selected_rows])
    if is_sqlite:
        locked = await session.execute(update(ExecutionTarget).where(
            *target_where
        ).values(updated_at=now).execution_options(synchronize_session=False))
        if locked.rowcount != 1:
            return None
    snapshot["target_identity"] = identity
    return dict(schema="bms.remote-execution-assignment.v1", execution_target_id=str(target.id),
        root_job_id=str(job.id), lease_id=uuid.uuid4().hex, target_identity=identity,
        boot_id=(fresh_metadata or {}).get("managed_boot_id"), policy=POLICY,
        gpu_index=selected[0] if selected else None, gpu_indices=selected,
        admission_snapshot=snapshot, claimed_at=now.isoformat() + "Z")


async def _claim_remote_job(
    session: Any,
    job: Any,
    *,
    gpu_id: int | None,
    vram_estimate_mb: int,
    gpu_ids: List[int] | None = None,
    admission_snapshot: Dict[str, Any] | None = None,
    target_id_override: str | None = None,
    current_source: Any = _UNSET_CURRENT_SOURCE,
    target: Any | None = None,
) -> Dict[str, Any] | None:
    """Atomically claim one Job for its persisted or pooled remote execution target."""
    from sqlalchemy import update
    from database import ExecutionTarget, Job
    from services.execution_ownership import attach_scheduler_gpu_assignment
    from services.remote_execution.claims import outstanding_claim_clause
    from services.remote_execution import targets as targets_mod
    from services.remote_execution.targets import (
        ExecutionTargetError,
        is_execution_target_pool,
    )

    expected_target_id = str(getattr(job, "execution_target_id", "") or "").strip()
    if not expected_target_id:
        return None
    from_pool = is_execution_target_pool(expected_target_id)
    resolved_target_id = str(target_id_override or ("" if from_pool else expected_target_id)).strip()
    if not resolved_target_id or is_execution_target_pool(resolved_target_id):
        return None
    if target is None or str(getattr(target, "id", "")) != resolved_target_id:
        try:
            if targets_mod.get_ready_target is targets_mod._default_get_ready_target:
                target = await targets_mod.get_ready_target_compact(session, resolved_target_id)
            else:
                target = await targets_mod.get_ready_target(session, resolved_target_id)
        except ExecutionTargetError:
            return None
    snapshot = dict(admission_snapshot or {})
    if "telemetry" not in snapshot:
        from services.remote_execution.targets import remote_target_telemetry
        try:
            snapshot["telemetry"] = await remote_target_telemetry(target)
        except Exception:
            if vram_estimate_mb:
                return None
    expected_source_revision = getattr(job, "execution_source_revision", None)
    expected_source_tree = getattr(job, "execution_source_tree", None)
    rebound_source: tuple[str, str] | None = None
    if _can_rebind_queued_remote_source(job):
        if current_source is _UNSET_CURRENT_SOURCE:
            from services.remote_execution.bundle import RemoteBundleError, current_source_identity
            try:
                resolved_source = await asyncio.to_thread(current_source_identity)
            except (RemoteBundleError, OSError, subprocess.SubprocessError, ValueError) as exc:
                logger.warning(
                    "[REMOTE CLAIM] Deferring queued job %s while committed source identity is unavailable: %s",
                    getattr(job, "id", ""),
                    exc,
                )
                return None
        elif current_source is None:
            return None
        else:
            resolved_source = current_source
        if resolved_source != (expected_source_revision, expected_source_tree):
            rebound_source = resolved_source
    started_immediate = await _begin_immediate_if_sqlite(session, release_clean_read_tx=True)
    claimed = False
    try:
        async with session.begin_nested() as claim:
            assignment = await _reserve_remote_capacity(
                session, job, target, vram_estimate_mb=vram_estimate_mb,
                gpu_ids=list(gpu_ids or ([] if gpu_id is None else [gpu_id])),
                admission_snapshot=snapshot,
            )
            if assignment is None:
                await claim.rollback()
                return None
            gpu_ids = assignment["gpu_indices"]
            gpu_id = gpu_ids[0] if gpu_ids else None
            original = _normalize_job_params(getattr(job, "params", None))
            scheduler_params = (
                attach_scheduler_gpu_assignment(original, int(gpu_id))
                if gpu_id is not None
                else original
            )
            provenance = dict(getattr(job, "provenance", None) or {})
            if from_pool:
                provenance.setdefault("requested_execution_target_id", expected_target_id)
                provenance["resolved_execution_target_id"] = resolved_target_id
            provenance["remote_execution_assignment"] = assignment
            source_where: list[Any] = []
            source_values: Dict[str, Any] = {}
            if rebound_source is not None:
                provenance.setdefault(
                    "submitted_execution_source",
                    {"revision": expected_source_revision, "tree": expected_source_tree},
                )
                provenance["queued_source_rebind"] = {
                    "from_revision": expected_source_revision,
                    "from_tree": expected_source_tree,
                    "to_revision": rebound_source[0],
                    "to_tree": rebound_source[1],
                }
                source_where.extend([
                    Job.execution_source_revision == expected_source_revision,
                    Job.execution_source_tree == expected_source_tree,
                    Job.remote_attempt_id.is_(None),
                    Job.execution_bundle_sha256.is_(None),
                ])
                source_values["execution_source_revision"] = rebound_source[0]
                source_values["execution_source_tree"] = rebound_source[1]
            transition = await session.execute(
                update(Job)
                .where(
                    Job.id == str(job.id),
                    Job.status == "queued",
                    Job.queue_status == "queued",
                    Job.paused.is_(False),
                    Job.assigned_gpu.is_(None),
                    Job.execution_target_id == expected_target_id,
                    ~outstanding_claim_clause(),
                    Job.params == original,
                    Job.started_at.is_(None),
                    Job.nextflow_run_id.is_(None),
                    *source_where,
                )
                .values(
                    status="queued",
                    queue_status="preparing",
                    started_at=None,
                    execution_target_id=resolved_target_id,
                    assigned_gpu=gpu_id,
                    assigned_gpus=list(gpu_ids) if gpu_ids else None,
                    vram_estimate_mb=int(vram_estimate_mb),
                    params=scheduler_params,
                    provenance=provenance,
                    remote_state="preparing",
                    error_message=None,
                    **source_values,
                )
                .execution_options(synchronize_session=False)
            )
            if int(transition.rowcount or 0) != 1:
                await claim.rollback()
                return None
        claimed = True
    except BaseException:
        if started_immediate and session.in_transaction():
            await session.rollback()
        raise
    finally:
        if started_immediate and not claimed and session.in_transaction():
            await session.commit()
    job.status = "queued"
    job.queue_status = "preparing"
    job.started_at = None
    job.execution_target_id = resolved_target_id
    job.assigned_gpu = gpu_id
    job.assigned_gpus = list(gpu_ids) if gpu_ids else None
    job.vram_estimate_mb = int(vram_estimate_mb)
    job.params = scheduler_params
    job.provenance = provenance
    job.remote_state = "preparing"
    job.error_message = None
    if rebound_source is not None:
        job.execution_source_revision = rebound_source[0]
        job.execution_source_tree = rebound_source[1]
        logger.info(
            "[REMOTE CLAIM] Rebound queued job %s source %s -> %s",
            job.id,
            str(expected_source_revision)[:8],
            rebound_source[0][:8],
        )
    await session.commit()
    return scheduler_params


def _md_analysis_has_gpu_assignment(job: Any) -> bool:
    if str(getattr(job, "model_id", "") or "").strip().lower() != "molecular_dynamics":
        return False
    if str(getattr(job, "mode", "") or "").strip().lower() != "analyze":
        return False
    params = _normalize_job_params(getattr(job, "params", None))
    return (
        (getattr(job, "vram_estimate_mb", 0) or 0) != 0
        or getattr(job, "pinned_gpu", None) is not None
        or getattr(job, "assigned_gpu", None) is not None
        or params.get("gpu_id") not in (None, "")
        or params.get("pinned_gpus") not in (None, "", [])
    )


def _normalize_pinned_gpus(raw_value: Any) -> Optional[List[int]]:
    """Normalize pinned_gpus to a list of ints, or None if invalid."""
    if raw_value is None:
        return None
    values = []
    if isinstance(raw_value, list):
        values = raw_value
    elif isinstance(raw_value, str):
        values = [v.strip() for v in raw_value.split(",") if v.strip()]
    else:
        return None

    normalized = []
    for value in values:
        try:
            normalized.append(int(value))
        except (TypeError, ValueError):
            continue
    return normalized or None


def _normalize_gpu_id_list(raw_value: Any) -> Optional[List[int]]:
    """Normalize scheduler-config GPU list (list or comma string) to sorted ints."""
    if raw_value is None:
        return None
    values = []
    if isinstance(raw_value, list):
        values = raw_value
    elif isinstance(raw_value, str):
        values = [v.strip() for v in raw_value.split(",") if v.strip()]
    else:
        return None

    normalized = []
    for value in values:
        try:
            normalized.append(int(value))
        except (TypeError, ValueError):
            continue
    return sorted(set(normalized)) or None


def _median(values: List[int]) -> Optional[int]:
    if not values:
        return None
    sorted_vals = sorted(values)
    mid = len(sorted_vals) // 2
    if len(sorted_vals) % 2 == 1:
        return sorted_vals[mid]
    return int((sorted_vals[mid - 1] + sorted_vals[mid]) / 2)


def _upper_quantile(values: List[int], quantile: float = 0.75) -> Optional[int]:
    if not values:
        return None
    sorted_vals = sorted(values)
    quantile = max(0.0, min(1.0, quantile))
    index = int(math.ceil((len(sorted_vals) - 1) * quantile))
    return sorted_vals[index]


def _read_nextflow_history_statuses(job_ids: List[str]) -> Dict[str, Tuple[str, str]]:
    """
    Return latest Nextflow history status for each requested job id.

    Output map: {job_id: (status_token, duration)} where status_token is typically
    "OK", "ERR", or "-".
    """
    if not job_ids:
        return {}

    try:
        from paths import get_code_root
        history_path = get_code_root() / ".nextflow" / "history"
    except Exception:
        return {}

    if not history_path.exists():
        return {}

    target_ids = {str(jid) for jid in job_ids}
    found: Dict[str, Tuple[str, str]] = {}
    job_id_pattern = re.compile(r"--job_id\s+([0-9a-fA-F-]{36})")

    try:
        lines = history_path.read_text(errors="ignore").splitlines()
    except Exception as history_err:
        logger.debug(f"[COMPLETION] Could not read Nextflow history: {history_err}")
        return {}

    # Scan newest-first so we capture the latest status for each job.
    for line in reversed(lines):
        if len(found) >= len(target_ids):
            break
        if "--job_id" not in line:
            continue

        match = job_id_pattern.search(line)
        if not match:
            continue

        job_id = match.group(1)
        if job_id not in target_ids or job_id in found:
            continue

        parts = line.split("\t")
        status_token = parts[3].strip().upper() if len(parts) > 3 else ""
        duration = parts[1].strip() if len(parts) > 1 else ""
        found[job_id] = (status_token, duration)

    return found


class _AdapterTransientOwnerLiveness(str, Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    UNKNOWN = "unknown"


async def _adapter_transient_owner_liveness(
    job: Any,
    *,
    lane: str,
) -> _AdapterTransientOwnerLiveness:
    """Resolve lane-owned systemd liveness without guessing on query failure."""
    try:
        receipt = latest_started_execution_attempt(getattr(job, "params", None))
    except ExecutionOwnershipError as exc:
        logger.critical(
            "[COMPLETION] Holding job %s because its newest transient ownership receipt "
            "is malformed or not in the started state: %s",
            job.id,
            exc,
        )
        return _AdapterTransientOwnerLiveness.UNKNOWN
    if receipt is None:
        logger.critical(
            "[COMPLETION] Holding job %s because no transient ownership receipt exists",
            job.id,
        )
        return _AdapterTransientOwnerLiveness.UNKNOWN
    receipt_lane = str(receipt.get("lane", "")).strip().lower()
    if receipt_lane != lane:
        logger.critical(
            "[COMPLETION] Holding job %s because its latest transient receipt belongs "
            "to lane %r instead of %r",
            job.id,
            receipt_lane or "<missing>",
            lane,
        )
        return _AdapterTransientOwnerLiveness.UNKNOWN

    unit_name = str(receipt.get("unit", "")).strip()
    expected_invocation_id = str(receipt.get("invocation_id", "")).strip()
    try:
        identity = parse_unit_identity(unit_name)
        if identity.job_id != str(job.id):
            raise ExecutionOwnershipError(
                f"Receipt unit belongs to job {identity.job_id!r}, not {str(job.id)!r}"
            )
    except ExecutionOwnershipError as exc:
        logger.critical(
            "[COMPLETION] Holding job %s because its transient ownership receipt is invalid: %s",
            job.id,
            exc,
        )
        return _AdapterTransientOwnerLiveness.UNKNOWN

    try:
        properties = await asyncio.to_thread(show_unit_properties, unit_name, lane)
        cgroup_nonempty = not unit_has_empty_cgroup(properties)
    except ExecutionOwnershipError as exc:
        logger.critical(
            "[COMPLETION] Holding job %s because transient owner liveness is unavailable: %s",
            job.id,
            exc,
        )
        return _AdapterTransientOwnerLiveness.UNKNOWN

    actual_invocation_id = properties.invocation_id.strip()
    if not expected_invocation_id or actual_invocation_id != expected_invocation_id:
        logger.critical(
            "[COMPLETION] Holding job %s because unit %s is active with an "
            "ownership conflict (receipt InvocationID=%r, systemd InvocationID=%r)",
            job.id,
            unit_name,
            expected_invocation_id,
            actual_invocation_id,
        )
        return _AdapterTransientOwnerLiveness.UNKNOWN

    owner_state = properties.active_state.strip().lower()
    if owner_state in {"active", "activating", "deactivating"}:
        logger.debug(
            "[COMPLETION] Job %s remains owned by active transient unit %s",
            job.id,
            unit_name,
        )
        return _AdapterTransientOwnerLiveness.ACTIVE

    # systemd reports "failed" for a unit whose main process was killed (for
    # example by the cgroup OOM killer). With an empty cgroup it is as terminal
    # as "inactive"; holding it left killed jobs "running" indefinitely.
    if owner_state in {"inactive", "failed"} and not cgroup_nonempty:
        return _AdapterTransientOwnerLiveness.INACTIVE

    logger.critical(
        "[COMPLETION] Holding job %s because unit %s has unresolved systemd state %r "
        "or a nonempty cgroup",
        job.id,
        unit_name,
        properties.active_state,
    )
    return _AdapterTransientOwnerLiveness.UNKNOWN


def _compute_auto_limit(
    model_id: str,
    job_infos: List["JobInfo"],
    gpu_stats: List[Any],
    config: Dict[str, Any],
    running_jobs_per_gpu: Optional[Dict[int, int]] = None,
    *, gpu_capabilities: Optional[Dict[int, Dict[str, Any]]] = None,
) -> int:
    """Compute a VRAM-based concurrency cap for a model."""
    capabilities = GPU_CAPABILITIES if gpu_capabilities is None else gpu_capabilities
    reservations = [
        (j.scheduler_reservation_mb if j.scheduler_reservation_mb is not None else j.vram_estimate_mb)
        for j in job_infos if j.model_type == model_id
    ]
    reservation_estimate = _median([max(1, int(v)) for v in reservations if v is not None])
    if reservation_estimate is None:
        fallback_estimate = estimate_vram(model_id, 300)
        probe_job = JobInfo(
            id="auto-limit-probe",
            name="auto-limit-probe",
            model_type=model_id,
            vram_estimate_mb=fallback_estimate,
            sequence_length=300,
            priority=0,
            pinned_gpu=None,
            created_at=datetime.utcnow(),
            scheduler_reservation_mb=fallback_estimate,
        )
        reservation_estimate = _pending_job_reservation_mb(probe_job, {})
    reservation_estimate = max(1, int(reservation_estimate))

    running_jobs_per_gpu = running_jobs_per_gpu or {}
    limit = 0
    for gpu in gpu_stats:
        if is_gpu_disabled(gpu.index, config) and not _gpu_force_available(gpu.index, config):
            continue
        if model_id in HEAVY_MODELS:
            gpu_caps = capabilities.get(gpu.index, {'supports_heavy': True})
            if not gpu_caps.get('supports_heavy', True):
                continue

        safety_margin = _gpu_safety_margin_mb(gpu.index, config)
        target_fill = _gpu_target_fill(gpu.index, config)
        available = (gpu.memory_total_mb * target_fill) - gpu.memory_used_mb - safety_margin
        if available <= 0:
            continue

        card_reservations = [
            _job_required_mb(j, gpu.memory_total_mb, config)
            for j in job_infos if j.model_type == model_id
        ]
        gpu_reservation_estimate = _median([max(1, int(v)) for v in card_reservations if v is not None]) or reservation_estimate
        slot_limit = math.floor(available / max(1, int(gpu_reservation_estimate)))
        gpu_slot_cap = _gpu_max_concurrent_jobs(gpu.index, config)
        if gpu_slot_cap is not None:
            remaining_slots = max(0, gpu_slot_cap - running_jobs_per_gpu.get(gpu.index, 0))
            slot_limit = min(slot_limit, remaining_slots)

        limit += max(0, slot_limit)

    return max(0, limit)


def is_gpu_disabled(gpu_index: int, config: Dict[str, Any]) -> bool:
    """Check if a GPU is disabled in config."""
    overrides = config.get("overrides", {})
    gpu_override = overrides.get(str(gpu_index), {})
    return gpu_override.get("disabled", False)


def _gpu_override(gpu_index: int, config: Dict[str, Any]) -> Dict[str, Any]:
    return config.get("overrides", {}).get(str(gpu_index), {})


def _gpu_target_fill(gpu_index: int, config: Dict[str, Any]) -> float:
    global_fill = float(config.get("global", {}).get("target_vram_fill", 0.85))
    override_fill = _gpu_override(gpu_index, config).get("threshold")
    try:
        fill = float(override_fill if override_fill is not None else global_fill)
    except (TypeError, ValueError):
        fill = global_fill
    return max(0.05, min(0.99, fill))


def _nanopore_vram_fraction(config: Dict[str, Any]) -> float:
    try:
        value = float(config.get("global", {}).get("nanopore_vram_fraction", 0.75))
    except (TypeError, ValueError):
        value = 0.75
    return max(0.25, min(0.95, value))


def _job_required_mb(job: Any, gpu_capacity_mb: int, config: Dict[str, Any]) -> int:
    """Packing reservation for one job on one card.

    Dorado sizes its batches to the card, so CUDA basecalling books a share of
    the host card's VRAM (operator slider, default 75%) instead of a fixed floor.
    """
    if getattr(job, "model_type", None) == "nanopore":
        effective_capacity_mb = gpu_capacity_mb
        partition_max_vram = config.get("global", {}).get("_partition_max_vram_mb")
        if isinstance(partition_max_vram, int) and partition_max_vram > 0:
            effective_capacity_mb = min(gpu_capacity_mb, partition_max_vram)
        return max(1, int(effective_capacity_mb * _nanopore_vram_fraction(config)))
    override_mb = _operator_vram_override_mb(job)
    if override_mb is not None:
        return override_mb
    base_req = job.scheduler_reservation_mb if job.scheduler_reservation_mb is not None else job.vram_estimate_mb
    if gpu_capacity_mb > 0:
        return _colabfold_cuda_card_adjusted_mb(job, gpu_capacity_mb, int(base_req))
    return base_req


def _job_fits(job: Any, gpu_index: int, capacity: Dict[int, int], projected: Dict[int, int], config: Dict[str, Any]) -> bool:
    required = _job_required_mb(job, capacity[gpu_index], config)
    if getattr(job, "model_type", None) == "nanopore":
        # The slider already is the allotment; only the card's free memory bounds it.
        return required <= capacity[gpu_index] - projected[gpu_index]
    available = (capacity[gpu_index] * _gpu_target_fill(gpu_index, config)) - projected[gpu_index] - _gpu_safety_margin_mb(gpu_index, config)
    return required <= available


def _gpu_safety_margin_mb(gpu_index: int, config: Dict[str, Any]) -> int:
    global_margin = config.get("global", {}).get("vram_safety_margin_mb", 2048)
    try:
        return max(
            0,
            int(_gpu_override(gpu_index, config).get("vram_safety_margin_mb", global_margin)),
        )
    except (TypeError, ValueError):
        try:
            return max(0, int(global_margin))
        except (TypeError, ValueError):
            return 2048


def _gpu_max_concurrent_jobs(gpu_index: int, config: Dict[str, Any]) -> Optional[int]:
    raw_value = _gpu_override(gpu_index, config).get("max_concurrent_jobs")
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _gpu_force_available(gpu_index: int, config: Dict[str, Any]) -> bool:
    return bool(_gpu_override(gpu_index, config).get("force_available", False))


def _gpu_quick_enable(gpu_index: int, config: Dict[str, Any]) -> bool:
    return bool(_gpu_override(gpu_index, config).get("quick_enable", False))


def get_workflow_pin(job_model_type: str, config: Dict[str, Any]) -> Optional[int]:
    """
    Check if a workflow type has a workflow-level GPU pin.
    
    Workflow pins are set via the API to route all jobs of a specific model_type
    (e.g., 'boltz', 'fampnn', 'rfantibody') to a specific GPU.
    
    Returns the pinned GPU index, or None if no workflow pin exists.
    """
    workflow_pins = config.get("workflow_pins", {})
    if job_model_type in workflow_pins:
        return workflow_pins[job_model_type]
    return None


def is_gpu_locked(gpu_index: int, batch_id: Optional[str], config: Dict[str, Any]) -> bool:
    """
    Check if a GPU is locked for exclusive use by a different batch.
    
    GPU locks are used when a user pins all child jobs in a batch to a single GPU
    AND locks that GPU from other workflows.
    
    Returns True if the GPU is locked by a DIFFERENT batch, False otherwise.
    """
    gpu_locks = config.get("gpu_locks", {})
    for locked_batch, locked_gpu in gpu_locks.items():
        if locked_gpu == gpu_index:
            # GPU is locked - only allow if this job is from the same batch
            if batch_id and batch_id == locked_batch:
                return False  # Same batch, allowed
            return True  # Different batch, blocked
    return False


def get_batch_lock_gpu(batch_id: Optional[str], config: Dict[str, Any]) -> Optional[int]:
    """
    Get the GPU that a batch has locked for exclusive use.
    
    Returns the locked GPU index, or None if no lock exists.
    """
    if not batch_id:
        return None
    gpu_locks = config.get("gpu_locks", {})
    return gpu_locks.get(batch_id)


# ═══════════════════════════════════════════════════════════════════════════════
# BIN-PACKING ALGORITHM
# ═══════════════════════════════════════════════════════════════════════════════

def pack_jobs_to_gpu_sets(
    jobs: List[JobInfo],
    gpus: List[GPUState],
    target_fill: float,
    config: Dict[str, Any],
    running_jobs_per_gpu: Optional[Dict[int, int]] = None,
    gpu_last_launch_at: Optional[Dict[int, datetime]] = None,
    *,
    gpu_capabilities: Optional[Dict[int, Dict[str, Any]]] = None,
    local_resource_used: Optional[Any] = None,
) -> List[Tuple[JobInfo, List[int]]]:
    """
    First Fit Decreasing bin-packing for single- or multi-GPU job assignment.
    
    Returns list of (job, gpu_indices) tuples for jobs that can launch now.
    """
    if not jobs or not gpus:
        return []
    
    # ═══════════════════════════════════════════════════════════════════════
    # 1. FILTER GPUS - Exclude disabled GPUs
    # ═══════════════════════════════════════════════════════════════════════
    capabilities = GPU_CAPABILITIES if gpu_capabilities is None else gpu_capabilities
    active_gpus = [
        g for g in gpus
        if (not is_gpu_disabled(g.index, config)) or _gpu_force_available(g.index, config) or _gpu_quick_enable(g.index, config)
    ]
    active_gpu_ids = {g.index for g in active_gpus}
    global_config = config.get("global", {})
    busy_threshold = max(0.0, min(1.0, float(global_config.get("busy_threshold", 0.5) or 0.0)))
    cooldown_ms = max(0, int(global_config.get("cooldown_ms", 0) or 0))
    cooldown_delta = timedelta(milliseconds=cooldown_ms)
    running_jobs_per_gpu = running_jobs_per_gpu or {}
    gpu_last_launch_at = gpu_last_launch_at or {}
    quick_enable_tokens: Dict[int, int] = {
        g.index: (1 if _gpu_quick_enable(g.index, config) else 0)
        for g in active_gpus
    }
    
    if not active_gpus:
        logger.warning("[PACK] No active GPUs available (all disabled)")
        return []
    
    # ═══════════════════════════════════════════════════════════════════════
    # 2. SORT JOBS - Priority first, then VRAM descending, then age
    # ═══════════════════════════════════════════════════════════════════════
    sorted_jobs = sorted(
        jobs,
        key=lambda j: (
            -j.priority,
            -(j.scheduler_reservation_mb if j.scheduler_reservation_mb is not None else j.vram_estimate_mb),
            -j.vram_estimate_mb,
            j.created_at,
        )
    )
    
    # ═══════════════════════════════════════════════════════════════════════
    # 3. BUILD GPU STATE - Track projected VRAM usage
    # ═══════════════════════════════════════════════════════════════════════
    projected = {g.index: g.memory_used_mb for g in active_gpus}
    capacity = {g.index: g.memory_total_mb for g in active_gpus}
    projected_jobs_per_gpu = {g.index: running_jobs_per_gpu.get(g.index, 0) for g in active_gpus}
    
    # ═══════════════════════════════════════════════════════════════════════
    # 4. THE PACKING LOOP
    # ═══════════════════════════════════════════════════════════════════════
    assignments = []
    current_local_used = local_resource_used
    if current_local_used is not None:
        from services.local_resource_placement import (
            LocalResourceRequest,
            fits_local_resource_budget,
        )
    
    for job in sorted_jobs:
        if current_local_used is not None:
            req_local = LocalResourceRequest(job.cpu_threads, job.dram_bytes)
            if not fits_local_resource_budget(current_local_used, req_local):
                continue
        best_gpu = None
        best_score = -float('inf')

        if job.model_type in PROTENIX_MODELS:
            has_protenix_gpu = any(
                capabilities.get(g.index, {'supports_protenix': True}).get('supports_protenix', True)
                for g in active_gpus
            )
            if not has_protenix_gpu:
                logger.warning(f"[PACK] {job.name}: No Protenix-compatible GPU available")
                continue
        
        # Log if this job has a multi-GPU allowlist
        if job.pinned_gpus is not None and len(job.pinned_gpus) > 0:
            filtered_allowlist = [g for g in job.pinned_gpus if g in active_gpu_ids]
            if not filtered_allowlist:
                logger.warning(f"[PACK] {job.name}: GPU allowlist has no active GPUs; skipping")
                continue
            if filtered_allowlist != job.pinned_gpus:
                logger.info(f"[PACK] {job.name}: GPU allowlist filtered to active GPUs {filtered_allowlist}")
            job = replace(job, pinned_gpus=filtered_allowlist)
        
        # ═══════════════════════════════════════════════════════════════════
        # PRE-CHECK: Determine forced GPU assignment from pins/locks
        # Priority: batch_lock > job.pinned_gpu > workflow_pin
        # ═══════════════════════════════════════════════════════════════════
        forced_gpu = None
        
        # Check 0a: Batch lock (highest priority - exclusive GPU for batch)
        batch_lock_gpu = get_batch_lock_gpu(getattr(job, 'batch_id', None), config)
        if batch_lock_gpu is not None:
            if batch_lock_gpu in active_gpu_ids:
                forced_gpu = batch_lock_gpu
                logger.debug(f"[PACK] {job.name}: Batch lock forces GPU {forced_gpu}")
            else:
                logger.warning(f"[PACK] {job.name}: Batch lock targets inactive GPU {batch_lock_gpu}")
                continue
        
        # Check 0b: Job-level pinning (user explicitly chose GPU for this job)
        elif job.pinned_gpu is not None:
            if job.pinned_gpu in active_gpu_ids:
                forced_gpu = job.pinned_gpu
                logger.debug(f"[PACK] {job.name}: Job pin forces GPU {forced_gpu}")
            else:
                logger.warning(f"[PACK] {job.name}: Job pin targets inactive GPU {job.pinned_gpu}")
                continue
        
        # Check 0c: Workflow-level pin (all jobs of this model_type go to specific GPU)
        else:
            workflow_pin = get_workflow_pin(job.model_type, config)
            if workflow_pin is not None:
                if workflow_pin in active_gpu_ids:
                    forced_gpu = workflow_pin
                    logger.debug(f"[PACK] {job.name}: Workflow pin ({job.model_type}) forces GPU {forced_gpu}")
                else:
                    logger.warning(f"[PACK] {job.name}: Workflow pin targets inactive GPU {workflow_pin}")
                    continue
        
        req_gpus = max(1, int(getattr(job, 'required_gpus', 1) or 1))
        if req_gpus > 1 and forced_gpu is not None:
            continue  # A single pinned/locked GPU cannot satisfy a multi-GPU request
        if req_gpus > 1 and len(active_gpus) < req_gpus:
            continue

        scored_candidates: List[Tuple[float, int]] = []
        for gpu in active_gpus:
            if gpu.memory_total_mb < job.minimum_gpu_memory_mb:
                continue
            gpu_caps = capabilities.get(gpu.index, {'supports_heavy': True})
            force_available = _gpu_force_available(gpu.index, config)
            quick_available = quick_enable_tokens.get(gpu.index, 0) > 0
            availability_override = force_available or quick_available
            
            # Check 1: Respect forced GPU assignment (pins/locks)
            if forced_gpu is not None:
                if forced_gpu != gpu.index:
                    continue
            
            # Check 1b: Multi-GPU allowlist (if specified, only use these GPUs)
            if job.pinned_gpus is not None and len(job.pinned_gpus) > 0:
                if gpu.index not in job.pinned_gpus:
                    continue  # This GPU is not in the allowlist

            # Check 2: GPU lock exclusion (skip GPUs locked by other batches)
            job_batch_id = getattr(job, 'batch_id', None)
            if is_gpu_locked(gpu.index, job_batch_id, config):
                continue  # GPU is locked by a different batch

            # Check 2b: Disabled / busy / cooldown / per-GPU concurrent caps
            if is_gpu_disabled(gpu.index, config) and not availability_override:
                continue

            max_jobs = _gpu_max_concurrent_jobs(gpu.index, config)
            if max_jobs is not None and projected_jobs_per_gpu.get(gpu.index, 0) >= max_jobs and not availability_override:
                continue

            power_ratio = _gpu_power_utilization_ratio(gpu)
            if 0.0 < busy_threshold < 1.0 and power_ratio is not None and power_ratio >= busy_threshold and not availability_override:
                continue

            last_launch_at = gpu_last_launch_at.get(gpu.index)
            if cooldown_ms > 0 and last_launch_at is not None and not availability_override:
                try:
                    naive_launch = _naive_utc(last_launch_at)
                    if naive_launch is not None and datetime.utcnow() - naive_launch < cooldown_delta:
                        continue
                except Exception:
                    pass
            
            # Check 3: Model compatibility (heavy models skip 5060 Ti)
            if job.model_type in HEAVY_MODELS:
                if not gpu_caps.get('supports_heavy', True):
                    continue

            # Check 3b: Protenix compatibility (skip unsupported GPUs, e.g. Blackwell until stack update)
            if job.model_type in PROTENIX_MODELS:
                if not gpu_caps.get('supports_protenix', True):
                    continue
            
            # Check 4: VRAM availability (with per-GPU safety margin)
            gpu_override = _gpu_override(gpu.index, config)
            if not _job_fits(job, gpu.index, capacity, projected, config):
                continue  # Doesn't fit
            
            capacity_weight = global_config.get("capacity_weight", 3.0)
            emptiness_weight = global_config.get("emptiness_weight", 5.0)
            priority_tier = gpu_override.get("priority_tier")
            current_utilization = projected[gpu.index] / capacity[gpu.index]
            if priority_tier is not None:
                base_tier = priority_tier * 10
            else:
                base_tier = (capacity[gpu.index] / 10000) * capacity_weight
            emptiness_bonus = (1.0 - current_utilization) * emptiness_weight
            score = (
                base_tier
                + emptiness_bonus
                - gpu.index * 0.001  # Tie-breaker: prefer GPU 0
            )
            scored_candidates.append((score, gpu.index))

        if len(scored_candidates) >= req_gpus:
            scored_candidates.sort(key=lambda item: (-item[0], item[1]))
            chosen_gpus = sorted(idx for _, idx in scored_candidates[:req_gpus])
            assignments.append((job, chosen_gpus))
            for chosen in chosen_gpus:
                projected[chosen] += _job_required_mb(job, capacity[chosen], config)
                projected_jobs_per_gpu[chosen] = projected_jobs_per_gpu.get(chosen, 0) + 1
                if quick_enable_tokens.get(chosen, 0) > 0:
                    quick_enable_tokens[chosen] = 0
            if current_local_used is not None:
                current_local_used = LocalResourceRequest(
                    current_local_used.cpu_threads + job.cpu_threads,
                    current_local_used.dram_bytes + job.dram_bytes,
                )
            gpu_label = ",".join(str(g) for g in chosen_gpus)
            primary = chosen_gpus[0]
            logger.info(
                f"[PACK] {job.name} → GPU {gpu_label} | "
                f"reserve={job.scheduler_reservation_mb if job.scheduler_reservation_mb is not None else job.vram_estimate_mb}MB "
                f"(peak_est={job.vram_estimate_mb}MB) | "
                f"Projected: {projected[primary]}/{capacity[primary]}MB "
                f"({projected[primary]/capacity[primary]*100:.1f}%)"
            )
    
    if assignments:
        logger.info(f"[PACK COMPLETE] Assigned {len(assignments)} jobs this cycle")
        for gpu in active_gpus:
            util = projected[gpu.index] / capacity[gpu.index] * 100
            logger.info(f"  GPU {gpu.index}: {util:.1f}% projected")
    
    return assignments


def pack_jobs_to_gpus(
    jobs: List[JobInfo],
    gpus: List[GPUState],
    target_fill: float,
    config: Dict[str, Any],
    running_jobs_per_gpu: Optional[Dict[int, int]] = None,
    gpu_last_launch_at: Optional[Dict[int, datetime]] = None,
    *,
    gpu_capabilities: Optional[Dict[int, Dict[str, Any]]] = None,
    local_resource_used: Optional[Any] = None,
) -> List[Tuple[JobInfo, int]]:
    """Backward-compatible single-GPU wrapper around pack_jobs_to_gpu_sets."""
    return [
        (job, gpu_ids[0])
        for job, gpu_ids in pack_jobs_to_gpu_sets(
            jobs,
            gpus,
            target_fill,
            config,
            running_jobs_per_gpu=running_jobs_per_gpu,
            gpu_last_launch_at=gpu_last_launch_at,
            gpu_capabilities=gpu_capabilities,
            local_resource_used=local_resource_used,
        )
        if gpu_ids
    ]


def _summarize_queue_blockers(reason_buckets: Dict[str, List[int]]) -> List[str]:
    messages: List[str] = []
    for reason, gpu_ids in reason_buckets.items():
        unique_gpu_ids = sorted(set(gpu_ids))
        if unique_gpu_ids:
            gpu_list = ",".join(str(gpu_id) for gpu_id in unique_gpu_ids)
            messages.append(f"{reason} on GPU {gpu_list}")
        else:
            messages.append(reason)
    return messages


def build_queue_scheduler_diagnostics(
    queued_jobs: List[Any],
    running_jobs: List[Any],
    gpu_stats: List[Any],
    config: Dict[str, Any],
) -> Dict[str, Dict[str, Any]]:
    """
    Replay scheduler packing logic for queued jobs and explain blockers.

    Returns per-job diagnostics:
    - scheduler_required_mb
    - scheduler_candidate_gpus
    - scheduler_ready
    - scheduler_blockers
    """
    diagnostics: Dict[str, Dict[str, Any]] = {}
    queued_jobs = [job for job in queued_jobs if not getattr(job, "execution_target_id", None)]
    running_jobs = [job for job in running_jobs if not getattr(job, "execution_target_id", None)]
    if not queued_jobs or not gpu_stats:
        return diagnostics

    job_infos: List[JobInfo] = []
    for job in queued_jobs:
        job_params = _normalize_job_params(getattr(job, "params", None))
        from native_components import job_gpu_capacity_requirements
        try:
            capacity_requirements = job_gpu_capacity_requirements(job.model_id, job_params)
        except (ValueError, OSError) as exc:
            diagnostics[job.id] = {"scheduler_required_mb": None, "scheduler_candidate_gpus": [],
                "scheduler_ready": False, "scheduler_blockers": [f"Native GPU requirements unavailable: {exc}"]}
            continue
        vram = (max(job.vram_estimate_mb, capacity_requirements.get("gpu_memory_mb", 0))
                if getattr(job, "vram_estimate_mb", None) is not None else capacity_requirements.get("gpu_memory_mb") or None)
        if vram is None:
            seq_len = getattr(job, "sequence_length", None) or 300
            vram = estimate_vram(getattr(job, "model_id", None) or "default", seq_len, job_params)
        job_infos.append(
            JobInfo(
                id=job.id,
                name=job.name,
                model_type=_effective_job_model_type(job),
                vram_estimate_mb=vram,
                sequence_length=getattr(job, "sequence_length", None) or 300,
                priority=getattr(job, "priority", None) or 0,
                pinned_gpu=job.pinned_gpu if isinstance(getattr(job, "pinned_gpu", None), int) else None,
                created_at=getattr(job, "created_at", None) or datetime.utcnow(),
                batch_id=getattr(job, "batch_id", None),
                pinned_gpus=_normalize_pinned_gpus(job_params.get("pinned_gpus")),
                scheduler_reservation_mb=vram,
                minimum_gpu_memory_mb=capacity_requirements["minimum_gpu_memory_mb"],
                gpu_memory_mb=capacity_requirements.get("gpu_memory_mb", 0),
                required_gpus=resolve_requested_gpu_count(getattr(job, "model_id", None), job_params),
                raw_model_id=getattr(job, "model_id", None),
                params=job_params,
                mode=getattr(job, "mode", None),
                operator_vram_override_mb=_operator_vram_override_mb(job),
            )
        )

    live_vram_by_job = collect_live_vram_by_job(running_jobs, gpu_stats)
    observed_live_by_model: Dict[str, List[int]] = {}
    running_jobs_per_gpu: Dict[int, int] = {}
    running_by_model: Dict[str, int] = {}
    gpu_last_launch_at: Dict[int, datetime] = {}
    for running_job in running_jobs:
        effective_model = _effective_job_model_type(running_job)
        running_by_model[effective_model] = running_by_model.get(effective_model, 0) + 1
        assigned_gids = resolve_assigned_gpu_ids(running_job)
        if assigned_gids and job_uses_assigned_gpu(running_job):
            started_at = getattr(running_job, "started_at", None)
            for assigned_gpu in assigned_gids:
                running_jobs_per_gpu[assigned_gpu] = running_jobs_per_gpu.get(assigned_gpu, 0) + 1
                if isinstance(started_at, datetime):
                    previous = gpu_last_launch_at.get(assigned_gpu)
                    if previous is None or started_at > previous:
                        gpu_last_launch_at[assigned_gpu] = started_at
        live_vram = live_vram_by_job.get(running_job.id)
        if live_vram and live_vram > 0:
            observed_live_by_model.setdefault(effective_model, []).append(live_vram)

    for job_info in job_infos:
        job_info.scheduler_reservation_mb = _pending_job_reservation_mb(job_info, observed_live_by_model)
        diagnostics[job_info.id] = {
            "scheduler_required_mb": job_info.scheduler_reservation_mb,
            "scheduler_candidate_gpus": [],
            "scheduler_ready": False,
            "scheduler_blockers": [],
        }

    gpu_totals_by_index = {gpu.index: gpu.memory_total_mb for gpu in gpu_stats}
    reservation_shortfall_by_gpu: Dict[int, int] = {}
    for running_job in running_jobs:
        assigned_gids = resolve_assigned_gpu_ids(running_job)
        if not assigned_gids or not job_uses_assigned_gpu(running_job):
            continue
        live_vram = live_vram_by_job.get(running_job.id)
        for gpu_idx in assigned_gids:
            reservation = _running_job_reservation_mb(
                running_job, live_vram, gpu_capacity_mb=gpu_totals_by_index.get(gpu_idx)
            )
            shortfall = reservation if not live_vram else max(0, reservation - live_vram)
            if shortfall > 0:
                reservation_shortfall_by_gpu[gpu_idx] = reservation_shortfall_by_gpu.get(gpu_idx, 0) + shortfall

    gpu_states = []
    for gpu in gpu_stats:
        effective_used = gpu.memory_used_mb + reservation_shortfall_by_gpu.get(gpu.index, 0)
        gpu_states.append(
            GPUState(
                index=gpu.index,
                name=gpu.name,
                memory_used_mb=effective_used,
                memory_total_mb=gpu.memory_total_mb,
                memory_free_mb=gpu.memory_total_mb - effective_used,
                utilization=gpu.utilization,
                temperature=gpu.temperature,
                power_draw_w=_optional_float(getattr(gpu, "power_draw_w", None)),
                power_limit_w=_optional_float(getattr(gpu, "power_limit_w", None)),
            )
        )

    global_config = config.get("global", {})
    active_gpus = [
        g for g in gpu_states
        if (not is_gpu_disabled(g.index, config)) or _gpu_force_available(g.index, config) or _gpu_quick_enable(g.index, config)
    ]
    active_gpu_ids = {g.index for g in active_gpus}
    busy_threshold = max(0.0, min(1.0, float(global_config.get("busy_threshold", 0.5) or 0.0)))
    cooldown_ms = max(0, int(global_config.get("cooldown_ms", 0) or 0))
    cooldown_delta = timedelta(milliseconds=cooldown_ms)
    quick_enable_tokens: Dict[int, int] = {
        g.index: (1 if _gpu_quick_enable(g.index, config) else 0)
        for g in active_gpus
    }
    projected = {g.index: g.memory_used_mb for g in active_gpus}
    capacity = {g.index: g.memory_total_mb for g in active_gpus}
    projected_jobs_per_gpu = {g.index: running_jobs_per_gpu.get(g.index, 0) for g in active_gpus}

    concurrency_limits = config.get("concurrency_limits", {})
    auto_limits: Dict[str, int] = {}
    for model_id, limit in concurrency_limits.items():
        if isinstance(limit, str) and limit.lower() == "auto":
            auto_limits[model_id] = _compute_auto_limit(
                model_id,
                job_infos,
                gpu_states,
                config,
                running_jobs_per_gpu=running_jobs_per_gpu,
            )

    sorted_jobs = sorted(
        job_infos,
        key=lambda j: (
            -j.priority,
            -(j.scheduler_reservation_mb if j.scheduler_reservation_mb is not None else j.vram_estimate_mb),
            -j.vram_estimate_mb,
            j.created_at,
        )
    )

    projected_by_model: Dict[str, int] = {}
    assignments: List[Tuple[JobInfo, int]] = []

    if not active_gpus:
        for job in sorted_jobs:
            diagnostics[job.id]["scheduler_blockers"] = ["no active GPUs available"]
        return diagnostics

    for job in sorted_jobs:
        job_diag = diagnostics[job.id]
        reason_buckets: Dict[str, List[int]] = {}
        candidate_gpu_scores: List[Tuple[float, int]] = []

        limit = concurrency_limits.get(job.model_type)
        if isinstance(limit, str) and limit.lower() == "auto":
            limit = auto_limits.get(job.model_type)
        if isinstance(limit, str):
            limit = None
        if limit is not None:
            current_for_model = running_by_model.get(job.model_type, 0) + projected_by_model.get(job.model_type, 0)
            if current_for_model >= limit:
                job_diag["scheduler_blockers"] = [f"model concurrency limit reached ({current_for_model}/{limit})"]
                continue

        if job.model_type in PROTENIX_MODELS:
            has_protenix_gpu = any(
                GPU_CAPABILITIES.get(g.index, {'supports_protenix': True}).get('supports_protenix', True)
                for g in active_gpus
            )
            if not has_protenix_gpu:
                job_diag["scheduler_blockers"] = ["no Protenix-compatible GPU available"]
                continue

        if job.pinned_gpus is not None and len(job.pinned_gpus) > 0:
            filtered_allowlist = [gpu_id for gpu_id in job.pinned_gpus if gpu_id in active_gpu_ids]
            if not filtered_allowlist:
                job_diag["scheduler_blockers"] = ["GPU allowlist has no active GPUs"]
                continue
            if filtered_allowlist != job.pinned_gpus:
                job = replace(job, pinned_gpus=filtered_allowlist)

        forced_gpu = None
        batch_lock_gpu = get_batch_lock_gpu(getattr(job, 'batch_id', None), config)
        if batch_lock_gpu is not None:
            if batch_lock_gpu in active_gpu_ids:
                forced_gpu = batch_lock_gpu
            else:
                job_diag["scheduler_blockers"] = [f"batch lock targets inactive GPU {batch_lock_gpu}"]
                continue
        elif job.pinned_gpu is not None:
            if job.pinned_gpu in active_gpu_ids:
                forced_gpu = job.pinned_gpu
            else:
                job_diag["scheduler_blockers"] = [f"pinned GPU {job.pinned_gpu} is inactive"]
                continue
        else:
            workflow_pin = get_workflow_pin(job.model_type, config)
            if workflow_pin is not None:
                if workflow_pin in active_gpu_ids:
                    forced_gpu = workflow_pin
                else:
                    job_diag["scheduler_blockers"] = [f"workflow pin targets inactive GPU {workflow_pin}"]
                    continue

        for gpu in active_gpus:
            if gpu.memory_total_mb < job.minimum_gpu_memory_mb:
                reason_buckets.setdefault(f"requires {job.minimum_gpu_memory_mb} MB physical GPU capacity", []).append(gpu.index)
                continue
            gpu_caps = GPU_CAPABILITIES.get(gpu.index, {'supports_heavy': True, 'supports_protenix': True})
            force_available = _gpu_force_available(gpu.index, config)
            quick_available = quick_enable_tokens.get(gpu.index, 0) > 0
            availability_override = force_available or quick_available

            if forced_gpu is not None and forced_gpu != gpu.index:
                continue

            if job.pinned_gpus is not None and len(job.pinned_gpus) > 0 and gpu.index not in job.pinned_gpus:
                continue

            if is_gpu_locked(gpu.index, getattr(job, 'batch_id', None), config):
                reason_buckets.setdefault("locked by another batch", []).append(gpu.index)
                continue

            if is_gpu_disabled(gpu.index, config) and not availability_override:
                reason_buckets.setdefault("disabled", []).append(gpu.index)
                continue

            max_jobs = _gpu_max_concurrent_jobs(gpu.index, config)
            if max_jobs is not None and projected_jobs_per_gpu.get(gpu.index, 0) >= max_jobs and not availability_override:
                reason_buckets.setdefault("max concurrent jobs reached", []).append(gpu.index)
                continue

            power_ratio = _gpu_power_utilization_ratio(gpu)
            if 0.0 < busy_threshold < 1.0 and power_ratio is not None and power_ratio >= busy_threshold and not availability_override:
                reason_buckets.setdefault("busy threshold reached", []).append(gpu.index)
                continue

            last_launch_at = gpu_last_launch_at.get(gpu.index)
            if cooldown_ms > 0 and last_launch_at is not None and not availability_override:
                try:
                    if datetime.utcnow() - last_launch_at < cooldown_delta:
                        reason_buckets.setdefault("launch cooldown active", []).append(gpu.index)
                        continue
                except Exception:
                    pass

            if job.model_type in HEAVY_MODELS and not gpu_caps.get('supports_heavy', True):
                reason_buckets.setdefault("requires heavy-capable GPU", []).append(gpu.index)
                continue

            if job.model_type in PROTENIX_MODELS and not gpu_caps.get('supports_protenix', True):
                reason_buckets.setdefault("requires Protenix-compatible GPU", []).append(gpu.index)
                continue

            if not _job_fits(job, gpu.index, capacity, projected, config):
                reason_buckets.setdefault("VRAM fill cap reached", []).append(gpu.index)
                continue

            gpu_override = _gpu_override(gpu.index, config)
            capacity_weight = global_config.get("capacity_weight", 3.0)
            emptiness_weight = global_config.get("emptiness_weight", 5.0)
            priority_tier = gpu_override.get("priority_tier")
            current_utilization = projected[gpu.index] / capacity[gpu.index]
            if priority_tier is not None:
                base_tier = priority_tier * 10
            else:
                base_tier = (capacity[gpu.index] / 10000) * capacity_weight
            emptiness_bonus = (1.0 - current_utilization) * emptiness_weight
            score = base_tier + emptiness_bonus - gpu.index * 0.001
            candidate_gpu_scores.append((score, gpu.index))

        if not candidate_gpu_scores:
            job_diag["scheduler_blockers"] = _summarize_queue_blockers(reason_buckets) or ["no eligible GPU at current packing state"]
            continue

        candidate_gpu_scores.sort(reverse=True)
        best_gpu = candidate_gpu_scores[0][1]
        candidate_gpu_ids = [gpu_id for _score, gpu_id in candidate_gpu_scores]
        job_diag["scheduler_candidate_gpus"] = candidate_gpu_ids

        assignments.append((job, best_gpu))
        projected[best_gpu] += _job_required_mb(job, capacity[best_gpu], config)
        projected_jobs_per_gpu[best_gpu] = projected_jobs_per_gpu.get(best_gpu, 0) + 1
        projected_by_model[job.model_type] = projected_by_model.get(job.model_type, 0) + 1
        if quick_enable_tokens.get(best_gpu, 0) > 0:
            quick_enable_tokens[best_gpu] = 0

    max_launches_per_cycle = int(global_config.get("max_launches_per_cycle", 3) or 3)
    for assignment_index, (job, gpu_id) in enumerate(assignments):
        job_diag = diagnostics[job.id]
        if assignment_index < max_launches_per_cycle:
            job_diag["scheduler_ready"] = True
            job_diag["scheduler_blockers"] = []
        else:
            job_diag["scheduler_ready"] = False
            job_diag["scheduler_blockers"] = [f"waiting for launch burst limit ({max_launches_per_cycle}/cycle)"]
        if gpu_id not in job_diag["scheduler_candidate_gpus"]:
            job_diag["scheduler_candidate_gpus"] = [gpu_id] + list(job_diag["scheduler_candidate_gpus"])

    return diagnostics


# ═══════════════════════════════════════════════════════════════════════════════
# TARGET-LEVEL RESIDENT `cf-* --serve` POOL HOOKS
# ═══════════════════════════════════════════════════════════════════════════════

def _load_cf_resident_pool():
    import sys as _sys
    from paths import get_code_root
    lib_dir = str((get_code_root() / "scripts" / "lib").resolve())
    if lib_dir not in _sys.path:
        _sys.path.insert(0, lib_dir)
    import cf_resident_pool  # type: ignore[import-not-found]
    return cf_resident_pool


def should_retain_resident_model(
    target_id: Optional[str],
    model_spec: Any,
    queued_jobs: Sequence[Any],
    *,
    exclude_job_id: Optional[str] = None,
) -> bool:
    """Queue-aware retention predicate: True iff >=1 other queued job requests the same model."""
    return _load_cf_resident_pool().should_retain_resident_model(
        target_id,
        model_spec,
        queued_jobs,
        exclude_job_id=exclude_job_id,
    )


def local_resident_pool_root() -> Tuple[Path, str]:
    """Return `(host_pool_root, container_pool_root)` matching nextflow.config `/cache/jit` bind."""
    explicit = str(os.environ.get("BMS_RESIDENT_SERVE_POOL_ROOT") or "").strip()
    if explicit:
        resolved = Path(explicit).expanduser().resolve()
        return resolved, str(resolved)
    jit_raw = str(os.environ.get("BMS_JIT_CACHE_ROOT") or "").strip()
    if not jit_raw:
        xdg = str(os.environ.get("XDG_CACHE_HOME") or "").strip()
        bms_data = str(os.environ.get("BMS_DATA") or "").strip()
        cache_root = xdg or (f"{bms_data}/cache" if bms_data else str(Path.home() / ".cache"))
        jit_raw = f"{cache_root}/jit"
    host_root = Path(jit_raw).expanduser().resolve() / "resident-serve"
    return host_root, "/cache/jit/resident-serve"


def _local_resident_autospawn_allowed() -> bool:
    pool_mod = _load_cf_resident_pool()
    if not pool_mod.is_resident_serve_enabled():
        return False
    # Never spawn real host containers during unrelated pytest unit tests unless
    # the test explicitly opted in by configuring BMS_RESIDENT_SERVE_POOL_ROOT.
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("BMS_RESIDENT_SERVE_POOL_ROOT"):
        return False
    return True


def _local_cf_container_digest(sif_path: Path) -> str:
    try:
        st = sif_path.stat()
        return f"local:{sif_path.resolve()}:{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return f"local:{sif_path}"


def _ensure_local_resident_server_sync(
    job: Any,
    gpu_id: int,
    queued_jobs: Sequence[Any],
    *,
    pool_root: Optional[Path] = None,
    container_pool_root: Optional[str] = None,
    server_cmd_factory: Any = None,
) -> Optional[Dict[str, Any]]:
    """Best-effort local resident pool planner/launcher (never fails jobs)."""
    pool_mod = _load_cf_resident_pool()
    host_root, guest_root = (
        (Path(pool_root).expanduser().resolve(), str(container_pool_root or Path(pool_root).expanduser().resolve()))
        if pool_root is not None
        else local_resident_pool_root()
    )
    active = pool_mod.list_servers(host_root, prune_dead=True) if host_root.is_dir() else []

    container_digest = "colabfold_cuda"
    sif_path: Optional[Path] = None
    cf_weights_dir: Optional[Path] = None
    protenix_weights_dir: Optional[Path] = None
    if server_cmd_factory is None:
        try:
            from paths import get_container_dir, get_weights_root
            from services.colabfold_cuda_policy import resolve_colabfold_cuda_container
            sif_path = resolve_colabfold_cuda_container(get_container_dir())
            weights_root = get_weights_root()
            cf_weights_dir = weights_root / "colabfold_cuda"
            protenix_weights_dir = weights_root / "protenix"
            if sif_path is not None:
                container_digest = _local_cf_container_digest(sif_path)
        except Exception:
            sif_path = None

    plan = pool_mod.plan_resident_pool_action(
        target_id="local",
        gpu_id=gpu_id,
        incoming_job=job,
        queued_jobs=queued_jobs,
        active_servers=active,
        container_digest=container_digest,
    )
    for evict_key in plan.get("evict_pool_keys") or ():
        try:
            pool_mod.evict_server(host_root, evict_key, reason=str(plan.get("evict_reason") or "model_switch"))
        except Exception as exc:
            logger.warning("[RESIDENT-SERVE] Local eviction warning for %s: %s", evict_key, exc)

    if not plan.get("use_resident") or plan.get("desired_spec") is None:
        return None
    if not _local_resident_autospawn_allowed() and server_cmd_factory is None:
        return None

    spec = plan["desired_spec"]
    if server_cmd_factory is not None:
        cmd_arg = server_cmd_factory
        guest_spool = str(Path(guest_root) / spec.pool_key() / "spool")
    else:
        if sif_path is None or cf_weights_dir is None or not cf_weights_dir.is_dir():
            return None
        exe = shutil.which("apptainer") or shutil.which("singularity")
        if not exe:
            return None
        guest_spool = f"{guest_root.rstrip('/')}/{spec.pool_key()}/spool"
        jit_host = host_root.parent if guest_root.startswith("/cache/jit") else None

        def _make_local_cmd(serve_dir: str) -> List[str]:
            return pool_mod.build_container_resident_server_cmd(
                container_executable=str(exe),
                container_image=sif_path,
                family=spec.family,
                weights_bundle_id=spec.weights_bundle_id,
                weights_root=cf_weights_dir,
                pool_root=host_root,
                container_pool_root=guest_root,
                serve_dir=serve_dir,
                gpu_id=spec.gpu_id,
                no_fp8=spec.no_fp8,
                jit_cache_root=jit_host,
                protenix_weights_root=protenix_weights_dir,
            )

        cmd_arg = _make_local_cmd

    try:
        return pool_mod.ensure_resident_server(
            host_root,
            spec,
            cmd_arg,
            container_spool_dir=guest_spool,
            evict_incompatible_on_gpu=True,
        )
    except Exception as exc:
        logger.warning(
            "[RESIDENT-SERVE] Local ensure skipped for %s on GPU %s (falling back cleanly): %s",
            spec.family,
            gpu_id,
            exc,
        )
        return None


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN ORCHESTRATOR LOOP
# ═══════════════════════════════════════════════════════════════════════════════

# Binder-round recovery reconciles completed child Jobs and can schedule their
# follow-on analyses. It scans completed Jobs with JSON predicates over the
# provenance column; at the 3 s scheduling cadence that read the whole Jobs table
# several times a minute for no benefit. One minute bounds the recovery delay.
BINDER_RECOVERY_INTERVAL_SECONDS = 60.0

class GPUOrchestrator:
    """
    Background service that manages GPU job scheduling.
    
    Usage:
        orchestrator = GPUOrchestrator(db_session_factory, get_gpu_stats_fn, launch_job_fn)
        await orchestrator.start()
    """
    
    def __init__(
        self,
        db_session_factory,
        get_gpu_stats_fn,
        launch_nextflow_job_fn,
        poll_interval: float = 3.0
    ):
        self.db_session_factory = db_session_factory
        self.get_gpu_stats = get_gpu_stats_fn
        self.launch_nextflow_job = launch_nextflow_job_fn
        self.poll_interval = poll_interval
        self._running = False
        self._task = None
        self._remote_reconciliation_tasks: dict[str, asyncio.Task] = {}
        self._next_binder_recovery_at = 0.0
    
    async def start(self):
        """Start the orchestrator loop."""
        if self._running:
            logger.warning("Orchestrator already running")
            return
        
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("[ORCHESTRATOR] Started")
    
    async def stop(self):
        """Stop the orchestrator loop."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        tasks = list(self._remote_reconciliation_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._remote_reconciliation_tasks.clear()
        await self._evict_all_resident_pools(reason="orchestrator_shutdown")
        logger.info("[ORCHESTRATOR] Stopped")
    
    async def _run_loop(self):
        """Main orchestrator loop."""
        while self._running:
            try:
                await self._process_cycle()
                # Poll progress for running jobs (updates stage_progress in DB)
                await self.update_running_job_progress()
                # Check for completed/failed jobs and update their status
                await self.check_job_completions()
                # Sweep idle or target-deactivated resident `cf-* --serve` daemons (R16)
                await self._sweep_idle_resident_pools()
            except Exception as e:
                logger.error(f"[ORCHESTRATOR] Error in cycle: {e}", exc_info=True)
            
            await asyncio.sleep(self.poll_interval)

    async def _evict_blocking_local_resident_servers(self, session, pending_jobs: List[Any]) -> int:
        """Before GPU packing, evict idle local resident servers that conflict with queued models."""
        host_root, _guest_root = local_resident_pool_root()
        if not host_root.is_dir():
            return 0
        pool_mod = _load_cf_resident_pool()
        servers = await asyncio.to_thread(pool_mod.list_servers, host_root, prune_dead=True)
        if not servers:
            return 0
        from sqlalchemy import select
        from database import Job
        running_rows = (
            await session.execute(
                select(Job.id, Job.assigned_gpu, Job.assigned_gpus).where(
                    Job.execution_target_id.is_(None),
                    Job.queue_status.in_(("running", "cancelling", "canceling")),
                )
            )
        ).mappings().all()
        running_by_gpu: Dict[str, List[Any]] = {}
        for row in running_rows:
            gids = list(row["assigned_gpus"]) if isinstance(row["assigned_gpus"], (list, tuple)) and row["assigned_gpus"] else (
                [row["assigned_gpu"]] if row["assigned_gpu"] is not None else []
            )
            for g in gids:
                running_by_gpu.setdefault(str(g), []).append(dict(row))
        evicted = 0
        for srv in servers:
            if not srv.get("alive"):
                continue
            gid = str((srv.get("spec") or {}).get("gpu_id") or "")
            plan = pool_mod.plan_resident_pool_action(
                target_id="local",
                gpu_id=gid,
                incoming_job=None,
                queued_jobs=pending_jobs,
                active_servers=[srv],
                active_jobs_on_gpu=running_by_gpu.get(gid, ()),
            )
            if plan["action"] == "evict":
                for key in plan["evict_pool_keys"]:
                    res = await asyncio.to_thread(
                        pool_mod.evict_server,
                        host_root,
                        key,
                        reason=str(plan.get("evict_reason") or "different_model_queued"),
                    )
                    if res.get("evicted"):
                        evicted += 1
        return evicted

    async def _prepare_local_resident_for_launch(
        self,
        job: Any,
        assigned_gpu_ids: List[int],
        remaining_queued_jobs: List[Any],
    ) -> Optional[Dict[str, Any]]:
        """Ensure or evict local resident `cf-* --serve` server for a freshly claimed local GPU job."""
        host_root, guest_root = local_resident_pool_root()
        pool_mod = _load_cf_resident_pool()
        if len(assigned_gpu_ids) != 1:
            if host_root.is_dir():
                for gid in assigned_gpu_ids:
                    await asyncio.to_thread(
                        pool_mod.evict_all,
                        host_root,
                        gpu_id=str(gid),
                        reason="multigpu_needs_gpu",
                    )
            return None
        gpu_id = int(assigned_gpu_ids[0])
        if not _local_resident_autospawn_allowed():
            if host_root.is_dir():
                spec = pool_mod.extract_job_resident_model_spec(job, gpu_id=gpu_id)
                if spec is None:
                    await asyncio.to_thread(
                        pool_mod.evict_all,
                        host_root,
                        gpu_id=str(gpu_id),
                        reason="different_model_needs_gpu",
                    )
            return None
        return await asyncio.to_thread(
            _ensure_local_resident_server_sync,
            job,
            gpu_id,
            remaining_queued_jobs,
            pool_root=host_root,
            container_pool_root=guest_root,
        )

    async def _sweep_idle_resident_pools(self) -> None:
        """Periodic queue-aware sweep for local and tracked remote resident servers."""
        try:
            host_root, _ = local_resident_pool_root()
            has_local = host_root.is_dir()
            from services.remote_execution.executor import (
                get_tracked_remote_resident_pools,
                reclaim_idle_resident_vram,
                sweep_remote_resident_pools,
            )
            has_remote = bool(get_tracked_remote_resident_pools())
            async with self.db_session_factory() as session:
                from sqlalchemy import select
                from database import Job
                queued_rows = [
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
                if has_local:
                    await self._evict_blocking_local_resident_servers(session, queued_rows)
                    pool_mod = _load_cf_resident_pool()
                    await asyncio.to_thread(pool_mod.evict_idle, host_root)
                if has_remote:
                    await sweep_remote_resident_pools(session, queued_jobs=queued_rows)
                # Idle slots keep their last fold's pages; recycle them while work waits,
                # including slots this worker did not start (e.g. after a restart).
                await reclaim_idle_resident_vram(session, queued_jobs=queued_rows)
        except Exception as exc:
            logger.debug("[RESIDENT-SERVE] Periodic sweep skipped: %s", exc)

    async def _evict_all_resident_pools(self, *, reason: str = "orchestrator_shutdown") -> None:
        """Cleanly evict all local and tracked remote resident servers (R16 shutdown guarantee)."""
        try:
            host_root, _ = local_resident_pool_root()
            if host_root.is_dir():
                pool_mod = _load_cf_resident_pool()
                await asyncio.to_thread(pool_mod.evict_all, host_root, reason=reason)
        except Exception as exc:
            logger.debug("[RESIDENT-SERVE] Local shutdown eviction warning: %s", exc)
        try:
            from services.remote_execution.executor import (
                clear_tracked_remote_resident_pools,
                evict_target_resident_servers,
                get_tracked_remote_resident_pools,
            )
            tracked = get_tracked_remote_resident_pools()
            if tracked:
                from database import ExecutionTarget
                target_ids = sorted({tid for tid, _gpu in tracked})
                async with self.db_session_factory() as session:
                    targets = [await session.get(ExecutionTarget, tid) for tid in target_ids]
                for target_obj in targets:
                    if target_obj is not None:
                        await evict_target_resident_servers(target_obj, reason=reason)
                clear_tracked_remote_resident_pools()
        except Exception as exc:
            logger.debug("[RESIDENT-SERVE] Remote shutdown eviction warning: %s", exc)
    
    async def _process_cycle(self):
        """Single orchestrator cycle: check queue, pack jobs, launch."""
        # 1. Read config
        config = read_scheduler_config()
        
        if not config.get("global", {}).get("enabled", True):
            return  # Orchestrator disabled
        
        target_fill = config.get("global", {}).get("target_vram_fill", 0.75)
        
        # 2. Get pending jobs from database
        async with self.db_session_factory() as session:
            from sqlalchemy import select, and_, or_, func
            from database import Job
            
            # Build the base query for queued jobs. A typed launch-context Job
            # stays fenced until its source binding receipt is committed and
            # projected back into the canonical core record.
            from db_dialect import json_text

            launch_context_binding_ready = or_(
                json_text(Job.provenance, "launch_context_id").is_(None),
                and_(
                    json_text(Job.provenance, LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY, "schema")
                    == LAUNCH_CONTEXT_BINDING_PROVENANCE_SCHEMA,
                    json_text(Job.provenance, LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY, "launch_context_id")
                    == json_text(Job.provenance, "launch_context_id"),
                    json_text(Job.provenance, LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY, "canonical_job_id") == Job.id,
                    func.length(json_text(Job.provenance, LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY, "run_attempt_id")) > 0,
                    func.length(
                        json_text(Job.provenance, LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY, "binding_receipt_sha256")
                    )
                    == 64,
                ),
            )
            base_conditions = [
                Job.queue_status == "queued",
                Job.paused == False,
                launch_context_binding_ready,
                # CRITICAL: Exclude jobs waiting for parent MSA job to complete
                # Jobs with parent_job_id are linked to an MSA batch job
                # They get their queue_status changed from pending_msa -> queued only after MSA completes
                or_(Job.parent_job_id.is_(None), Job.queue_status != "pending_msa")
            ]
            
            from services.remote_execution import targets as _pending_targets_mod
            _can_prefilter_pending = (
                _pending_targets_mod.list_ready_targets is _pending_targets_mod._default_list_ready_targets
                and _pending_targets_mod.get_ready_target is _pending_targets_mod._default_get_ready_target
            )
            if _can_prefilter_pending:
                _light_rows = (await session.execute(
                    select(
                        Job.id,
                        Job.execution_target_id,
                        Job.parent_job_id,
                        Job.remote_state,
                        Job.model_id,
                    ).where(
                        and_(*base_conditions)
                    ).order_by(
                        Job.priority.desc(),
                        Job.created_at,
                    )
                )).all()
                _has_explicit_remote = any(
                    bool(r[1]) and not _pending_targets_mod.is_execution_target_pool(r[1])
                    for r in _light_rows
                )
                _ready_target_ids: set[str] = set()
                if _has_explicit_remote:
                    _ready_target_ids = {
                        str(t.id) for t in await _pending_targets_mod.list_ready_targets_compact(session)
                    }
                _selected_ids: list[str] = []
                _waiting_cap_per_target: dict[str, int] = {}
                _MAX_WAITING_HYDRATE_PER_TARGET = 32
                for _jid, _tid, _pid, _rstate, _mid in _light_rows:
                    if not _tid or _pid is not None or _mid == "molecular_dynamics":
                        _selected_ids.append(str(_jid))
                        continue
                    _tid_str = str(_tid)
                    if _pending_targets_mod.is_execution_target_pool(_tid_str):
                        if _rstate in ("waiting_target", "waiting_remote_capacity"):
                            _cnt = _waiting_cap_per_target.get(_tid_str, 0)
                            if _cnt >= _MAX_WAITING_HYDRATE_PER_TARGET:
                                continue
                            _waiting_cap_per_target[_tid_str] = _cnt + 1
                        _selected_ids.append(str(_jid))
                        continue
                    if _tid_str not in _ready_target_ids:
                        if _rstate == "waiting_target":
                            continue
                        _selected_ids.append(str(_jid))
                        continue
                    if _rstate == "waiting_remote_capacity":
                        _cnt = _waiting_cap_per_target.get(_tid_str, 0)
                        if _cnt >= _MAX_WAITING_HYDRATE_PER_TARGET:
                            continue
                        _waiting_cap_per_target[_tid_str] = _cnt + 1
                    _selected_ids.append(str(_jid))
                if _selected_ids:
                    _hydrated = {
                        str(j.id): j
                        for j in (await session.execute(select(Job).where(Job.id.in_(_selected_ids)))).scalars().all()
                    }
                    pending_jobs = [_hydrated[jid] for jid in _selected_ids if jid in _hydrated]
                else:
                    pending_jobs = []
            else:
                result = await session.execute(
                    select(Job).where(
                        and_(*base_conditions)
                    ).order_by(
                        Job.priority.desc(),
                        Job.created_at
                    )
                )
                pending_jobs = result.scalars().all()

            inherited_remote_jobs = []
            rejected_target_drift_jobs = []
            for pending_job in pending_jobs:
                if not pending_job.parent_job_id:
                    continue
                parent_job = await session.get(Job, str(pending_job.parent_job_id))
                if parent_job is None:
                    continue
                parent_target_id = str(parent_job.execution_target_id or "").strip() or None
                child_target_id = str(pending_job.execution_target_id or "").strip() or None
                if child_target_id is not None and child_target_id != parent_target_id:
                    pending_job.status = "failed"
                    pending_job.queue_status = "failed"
                    pending_job.error_message = "REMOTE_EXECUTION_TARGET_LINEAGE_DRIFT"
                    pending_job.completed_at = datetime.utcnow()
                    rejected_target_drift_jobs.append(pending_job)
                    continue
                if parent_target_id and child_target_id is None:
                    pending_job.execution_target_id = parent_target_id
                    child_target_id = parent_target_id
                    inherited_remote_jobs.append(pending_job)
                if parent_target_id and child_target_id == parent_target_id:
                    parent_revision = str(parent_job.execution_source_revision or "").strip()
                    parent_tree = str(parent_job.execution_source_tree or "").strip()
                    child_revision = str(pending_job.execution_source_revision or "").strip()
                    child_tree = str(pending_job.execution_source_tree or "").strip()
                    if (
                        not parent_revision
                        or not parent_tree
                        or (child_revision and child_revision != parent_revision)
                        or (child_tree and child_tree != parent_tree)
                    ):
                        pending_job.status = "failed"
                        pending_job.queue_status = "failed"
                        pending_job.error_message = "REMOTE_EXECUTION_SOURCE_LINEAGE_DRIFT"
                        pending_job.completed_at = datetime.utcnow()
                        rejected_target_drift_jobs.append(pending_job)
                        continue
                    if not child_revision or not child_tree:
                        pending_job.execution_source_revision = parent_revision
                        pending_job.execution_source_tree = parent_tree
                        if pending_job not in inherited_remote_jobs:
                            inherited_remote_jobs.append(pending_job)
            if inherited_remote_jobs or rejected_target_drift_jobs:
                await session.commit()
                rejected_ids = {job.id for job in rejected_target_drift_jobs}
                pending_jobs = [job for job in pending_jobs if job.id not in rejected_ids]

            rejected_analysis_jobs = [job for job in pending_jobs if _md_analysis_has_gpu_assignment(job)]
            for job in rejected_analysis_jobs:
                job.status = "failed"
                job.queue_status = "failed"
                job.assigned_gpu = None
                job.assigned_gpus = None
                job.error_message = "MD_ANALYSIS_GPU_FORBIDDEN"
                job.completed_at = datetime.utcnow()
                logger.error("[LAUNCH REJECTED] %s: MD analysis is CPU-only", job.name)
            if rejected_analysis_jobs:
                await session.commit()
                rejected_ids = {job.id for job in rejected_analysis_jobs}
                pending_jobs = [job for job in pending_jobs if job.id not in rejected_ids]

            # Reopen queued roots with their selected descendant resources too;
            # older persisted roots may still carry the former CPU-only estimate.
            for job in pending_jobs:
                if (job.model_id == 'molecular_dynamics' and job.mode == 'simulate'
                        and job.vram_estimate_mb in (None, 0)):
                    from services.storage_blobs import hydrate_if_blob_ref
                    params = _normalize_job_params(job.params)
                    approval = hydrate_if_blob_ref((job.provenance or {}).get('execution_plan_approval')) or {}
                    estimate = job.vram_estimate_mb or estimate_vram(
                        job.model_id, job.sequence_length or 300, params)
                    job.vram_estimate_mb = md_root_vram_estimate(params, estimate,
                        selected_plan=approval.get('plan') if isinstance(approval, dict) else None)
            if session.new or session.dirty or session.deleted:
                await session.commit()

            # Hold jobs that explicitly opted into pre-GPU MSA prefetch until
            # their canonical MSA cache entries exist (never blocks normal jobs).
            from services.msa_prefetch import is_job_held_for_msa_prefetch
            pending_jobs = [
                job for job in pending_jobs
                if not is_job_held_for_msa_prefetch(job)[0]
            ]

            # Remote Jobs (explicit target or worker pool) retain the canonical
            # queue and launch authority. Pool jobs bind atomically at claim time:
            # pool:any_remote never falls back to Local; pool:any_worker overflows
            # to the local scheduler in this same cycle if no remote worker fits.
            remote_jobs = [job for job in pending_jobs if job.execution_target_id]
            if remote_jobs:
                from sqlalchemy import update
                from services.remote_execution.claims import outstanding_claim_clause
                from services.remote_execution import targets as targets_mod
                from services.remote_execution.targets import (
                    is_any_worker_pool,
                    is_execution_target_pool,
                    remote_target_telemetry,
                )

                async def _load_ready_targets() -> list[Any]:
                    if targets_mod.list_ready_targets is targets_mod._default_list_ready_targets:
                        return await targets_mod.list_ready_targets_compact(session)
                    return await targets_mod.list_ready_targets(session)

                async def _load_ready_target(target_id: str) -> Any:
                    if targets_mod.get_ready_target is targets_mod._default_get_ready_target:
                        return await targets_mod.get_ready_target_compact(session, target_id)
                    return await targets_mod.get_ready_target(session, target_id)

                remote_telemetry_cache: dict[str, dict[str, Any]] = {}
                cached_ready_targets: list[Any] | None = None
                cached_explicit_targets: dict[str, Any] = {}
                cached_explicit_target_errors: dict[str, Exception] = {}
                pool_claim_counts: dict[str, int] | None = None
                remote_active_job_counts: dict[str, int] | None = None
                exhausted_capacity_sigs: set[tuple[Any, ...]] = set()
                prestage_target_ids: set[str] = set()
                prestage_target_counts: dict[str, int] = {}
                handled_remote_ids: set[str] = set()
                prestage_candidates: list[dict[str, Any]] = []

                async def _ensure_remote_claim_counts() -> None:
                    nonlocal pool_claim_counts, remote_active_job_counts
                    if pool_claim_counts is not None and remote_active_job_counts is not None:
                        return
                    from database import ExecutionTarget as _ExecTarget
                    from services.remote_execution.claims import shared_claim_clause as _shared_claim_clause
                    shared_rows = (await session.execute(
                        select(Job.id, Job.execution_target_id, Job.assigned_gpus, Job.assigned_gpu, Job.provenance).where(
                            Job.execution_target_id.is_not(None),
                            _shared_claim_clause(),
                        )
                    )).all()
                    legacy_pairs = (await session.execute(
                        select(_ExecTarget.id, _ExecTarget.leased_job_id).where(
                            _ExecTarget.leased_job_id.is_not(None)
                        )
                    )).all()
                    claims_by_id = {str(r[0]): r for r in shared_rows}
                    missing_legacy_ids = [
                        str(leased_jid)
                        for _tid, leased_jid in legacy_pairs
                        if leased_jid and str(leased_jid) not in claims_by_id
                    ]
                    if missing_legacy_ids:
                        legacy_rows = (await session.execute(
                            select(Job.id, Job.execution_target_id, Job.assigned_gpus, Job.assigned_gpu, Job.provenance).where(
                                Job.id.in_(missing_legacy_ids),
                                Job.execution_target_id.is_not(None),
                            )
                        )).all()
                        legacy_tid_by_jid = {str(ljid): str(tid) for tid, ljid in legacy_pairs if ljid}
                        for row in legacy_rows:
                            if str(row[1]) == legacy_tid_by_jid.get(str(row[0])):
                                claims_by_id[str(row[0])] = row
                    pool_claim_counts = {}
                    remote_active_job_counts = {}
                    for _cid, claimed_tid, c_gpus, c_gpu, c_prov in claims_by_id.values():
                        key = str(claimed_tid)
                        used_ids = resolve_assigned_gpu_ids({"assigned_gpus": c_gpus, "assigned_gpu": c_gpu, "provenance": c_prov})
                        pool_claim_counts[key] = pool_claim_counts.get(key, 0) + max(1, len(used_ids))
                        remote_active_job_counts[key] = remote_active_job_counts.get(key, 0) + 1
                current_remote_source: Any = _UNSET_CURRENT_SOURCE
                if any(_can_rebind_queued_remote_source(rjob) for rjob in remote_jobs):
                    from services.remote_execution.bundle import RemoteBundleError, current_source_identity
                    try:
                        current_remote_source = await asyncio.to_thread(current_source_identity)
                    except (RemoteBundleError, OSError, subprocess.SubprocessError, ValueError) as exc:
                        logger.warning(
                            "[REMOTE CLAIM] Deferring queued remote claims while committed source identity is unavailable: %s",
                            exc,
                        )
                        current_remote_source = None

                async def _get_telemetry(target_obj: Any) -> dict[str, Any]:
                    tid = str(target_obj.id)
                    if tid not in remote_telemetry_cache:
                        remote_telemetry_cache[tid] = await remote_target_telemetry(target_obj)
                    return remote_telemetry_cache[tid]

                async def _mark_remote_waiting(job_obj: Any, *, state: str, message: str) -> None:
                    truncated = message[:1500]
                    if job_obj.remote_state == state and job_obj.error_message == truncated:
                        return
                    with session.no_autoflush:
                        await session.execute(update(Job).where(
                            Job.id == str(job_obj.id),
                            Job.execution_target_id == job_obj.execution_target_id,
                            Job.status == "queued",
                            Job.queue_status == "queued",
                            Job.paused.is_(False),
                            Job.assigned_gpu.is_(None),
                            Job.started_at.is_(None),
                            Job.nextflow_run_id.is_(None),
                            Job.params == _normalize_job_params(job_obj.params),
                            ~outstanding_claim_clause(),
                        ).values(
                            remote_state=state,
                            error_message=truncated,
                        ).execution_options(synchronize_session=False))
                        await session.commit()
                        await session.refresh(job_obj)

                for job in remote_jobs:
                    from native_components import job_gpu_capacity_requirements
                    job_params = _normalize_job_params(job.params)
                    try:
                        capacity_requirements = job_gpu_capacity_requirements(job.model_id, job_params)
                    except (ValueError, OSError) as exc:
                        await _mark_remote_waiting(
                            job,
                            state="waiting_remote_capacity",
                            message=f"Native GPU requirements unavailable: {exc}",
                        )
                        if not is_any_worker_pool(job.execution_target_id):
                            handled_remote_ids.add(job.id)
                        continue
                    vram_override = _operator_vram_override_mb(job)
                    if vram_override is not None:
                        vram = vram_override
                    else:
                        vram = (max(job.vram_estimate_mb, capacity_requirements.get("gpu_memory_mb", 0))
                                if job.vram_estimate_mb is not None else capacity_requirements.get("gpu_memory_mb") or None)
                    if vram is None:
                        vram = estimate_vram(
                            job.model_id or "default",
                            job.sequence_length or 300,
                            job_params,
                        )
                    gpu_consuming = int(vram) != 0
                    required_gpus = resolve_requested_gpu_count(job.model_id, job_params) if gpu_consuming else 1
                    requested_remote_gpus = _normalize_pinned_gpus(
                        job_params.get("pinned_gpus") or job_params.get("bcp_gpu_ids")
                        or (job_params.get("opendde_gpu_ids") if job.model_id == "opendde" else None)
                        or (job_params.get("gpu_ids") if job.model_id in ("boltz_cp_experimental", "protenix", "boltz2", "esmfold2", "structure_prediction", "complex_prediction") else None)
                    )
                    if gpu_consuming and not requested_remote_gpus and isinstance(job.pinned_gpu, int):
                        requested_remote_gpus = [int(job.pinned_gpu)]
                    requested_remote_gpus = sorted(set(requested_remote_gpus or []))
                    if job.model_id == "boltz_cp_experimental":
                        from services.nextflow import derive_boltz_cp_gpu_launch_settings
                        try:
                            derive_boltz_cp_gpu_launch_settings(
                                pinned_gpus=requested_remote_gpus,
                                requested_size_cp=job_params.get("bcp_size_cp", job_params.get("size_cp")),
                                cp_topology=job_params.get("bcp_cp_topology", job_params.get("cp_topology", "2d")),
                            )
                        except ValueError as exc:
                            await _mark_remote_waiting(job, state="waiting_remote_gpu", message=str(exc))
                            handled_remote_ids.add(job.id)
                            continue
                    remote_gpu = requested_remote_gpus[0] if requested_remote_gpus else None

                    if is_execution_target_pool(job.execution_target_id):
                        allow_local_overflow = is_any_worker_pool(job.execution_target_id)
                        if cached_ready_targets is None:
                            cached_ready_targets = await _load_ready_targets()
                        await _ensure_remote_claim_counts()

                        if not cached_ready_targets:
                            if not allow_local_overflow:
                                await _mark_remote_waiting(
                                    job,
                                    state="waiting_remote_target",
                                    message="Waiting for a ready remote execution target",
                                )
                                handled_remote_ids.add(job.id)
                            continue

                        # Rank ready targets: model-provisioned affinity, fewer active
                        # claims (spread across fleet), more free VRAM, deterministic id.
                        eligible_candidates: list[tuple[tuple[int, int, int, int, str], Any, dict[str, Any]]] = []
                        telemetry_unavailable_count = 0
                        sufficient_gpu_targets = 0
                        for cand in cached_ready_targets:
                            caps = cand.capabilities if isinstance(cand.capabilities, dict) else {}
                            cand_gpu_count = int(caps.get("gpu_count") or 0)
                            if gpu_consuming and cand_gpu_count < required_gpus:
                                continue
                            sufficient_gpu_targets += 1
                            if any(gpu_id < 0 or gpu_id >= cand_gpu_count for gpu_id in requested_remote_gpus):
                                continue
                            cand_telemetry = await _get_telemetry(cand)
                            if gpu_consuming and not cand_telemetry.get("available"):
                                telemetry_unavailable_count += 1
                                continue
                            max_free_mb = 0
                            for g_row in (cand_telemetry.get("gpus") or []):
                                if not isinstance(g_row, dict):
                                    continue
                                tot = g_row.get("memory_total_mb") or 0
                                used = g_row.get("memory_used_mb") or 0
                                max_free_mb = max(max_free_mb, max(0, int(tot) - int(used)))
                            if not max_free_mb:
                                from services.remote_execution.contracts import effective_gpu_vram_mb
                                max_free_mb = int(effective_gpu_vram_mb(caps) or 0)
                            affinity = 1 if _target_has_model_affinity(cand, job.model_id) else 0
                            active_count = pool_claim_counts.get(str(cand.id), 0)
                            gpu_saturated = 1 if (active_count + required_gpus) > max(1, cand_gpu_count) else 0
                            rank = (gpu_saturated, -affinity, active_count, -max_free_mb, str(cand.id))
                            eligible_candidates.append((rank, cand, cand_telemetry))

                        eligible_candidates.sort(key=lambda item: item[0])
                        claimed_params = None
                        for _rank, cand, cand_telemetry in eligible_candidates:
                            admission_snapshot = {
                                "target_identity": {
                                    key: getattr(cand, key)
                                    for key in ("host", "port", "username", "remote_root", "host_key_sha256")
                                },
                            }
                            if cand_telemetry.get("available"):
                                admission_snapshot["telemetry"] = cand_telemetry
                            if session.new or session.dirty or session.deleted:
                                await session.commit()
                            claim_kwargs: Dict[str, Any] = {}
                            if current_remote_source is not _UNSET_CURRENT_SOURCE:
                                claim_kwargs["current_source"] = current_remote_source
                            claimed_params = await _claim_remote_job(
                                session,
                                job,
                                gpu_id=remote_gpu,
                                gpu_ids=requested_remote_gpus,
                                vram_estimate_mb=int(vram),
                                admission_snapshot=admission_snapshot,
                                target_id_override=str(cand.id),
                                target=cand,
                                **claim_kwargs,
                            )
                            if claimed_params is not None:
                                pool_claim_counts[str(cand.id)] = pool_claim_counts.get(str(cand.id), 0) + required_gpus
                                remote_active_job_counts[str(cand.id)] = remote_active_job_counts.get(str(cand.id), 0) + 1
                                break

                        if claimed_params is None:
                            if allow_local_overflow:
                                # Let the local CPU/GPU scheduler try this job in this cycle.
                                continue
                            if gpu_consuming and sufficient_gpu_targets == 0:
                                await _mark_remote_waiting(
                                    job,
                                    state="waiting_remote_target",
                                    message=f"Waiting for a ready remote worker with >= {required_gpus} GPUs",
                                )
                            elif not eligible_candidates and telemetry_unavailable_count > 0:
                                await _mark_remote_waiting(
                                    job,
                                    state="waiting_remote_telemetry",
                                    message="Waiting for fresh remote worker telemetry",
                                )
                            else:
                                await _mark_remote_waiting(
                                    job,
                                    state="waiting_remote_capacity",
                                    message="Waiting for available capacity across ready remote targets",
                                )
                                max_pool_prestage_per_target = max(1, len(eligible_candidates))
                                for _rank, cand, _cand_telemetry in eligible_candidates:
                                    cand_id = str(cand.id)
                                    if pool_claim_counts.get(cand_id, 0) > 0 and prestage_target_counts.get(cand_id, 0) < max_pool_prestage_per_target:
                                        prestage_target_counts[cand_id] = prestage_target_counts.get(cand_id, 0) + 1
                                        prestage_candidates.append({
                                            "target": cand,
                                            "job": job,
                                            "requested_gpu_ids": list(requested_remote_gpus),
                                            "required_gpus": required_gpus,
                                            "gpu_consuming": gpu_consuming,
                                        })
                            handled_remote_ids.add(job.id)
                            continue
                        handled_remote_ids.add(job.id)
                    else:
                        handled_remote_ids.add(job.id)
                        explicit_tid = str(job.execution_target_id)
                        if explicit_tid in cached_explicit_targets:
                            target = cached_explicit_targets[explicit_tid]
                        elif explicit_tid in cached_explicit_target_errors:
                            exc = cached_explicit_target_errors[explicit_tid]
                            msg = str(exc)[:1500]
                            if job.remote_state != "waiting_target" or job.error_message != msg:
                                job.remote_state = "waiting_target"
                                job.error_message = msg
                                await session.commit()
                            continue
                        else:
                            try:
                                target = await _load_ready_target(explicit_tid)
                                cached_explicit_targets[explicit_tid] = target
                            except Exception as exc:
                                cached_explicit_target_errors[explicit_tid] = exc
                                msg = str(exc)[:1500]
                                if job.remote_state != "waiting_target" or job.error_message != msg:
                                    job.remote_state = "waiting_target"
                                    job.error_message = msg
                                    await session.commit()
                                continue
                        capabilities = target.capabilities if isinstance(target.capabilities, dict) else {}
                        gpu_count = int(capabilities.get("gpu_count") or 0)
                        if gpu_consuming and gpu_count < required_gpus:
                            msg = f"Job requires {required_gpus} GPUs, exceeding target capacity ({gpu_count})"
                            if job.remote_state != "waiting_remote_gpu" or job.error_message != msg:
                                job.remote_state = "waiting_remote_gpu"
                                job.error_message = msg
                                await session.commit()
                            continue
                        if any(gpu_id < 0 or gpu_id >= gpu_count for gpu_id in requested_remote_gpus):
                            msg = "Pinned remote GPU is outside the active target inventory"
                            if job.remote_state != "waiting_remote_gpu" or job.error_message != msg:
                                job.remote_state = "waiting_remote_gpu"
                                job.error_message = msg
                                await session.commit()
                            continue
                        admission_snapshot: Dict[str, Any] = {}
                        telemetry = await _get_telemetry(target)
                        if gpu_consuming:
                            if not telemetry.get("available"):
                                msg = str(telemetry.get("error") or "Remote GPU telemetry is unavailable")[:1500]
                                if job.remote_state != "waiting_remote_telemetry" or job.error_message != msg:
                                    job.remote_state = "waiting_remote_telemetry"
                                    job.error_message = msg
                                    await session.commit()
                                continue
                            admission_snapshot = {"telemetry": telemetry}
                        elif telemetry.get("available"):
                            admission_snapshot = {"telemetry": telemetry}
                        admission_snapshot["target_identity"] = {
                            key: getattr(target, key)
                            for key in ("host", "port", "username", "remote_root", "host_key_sha256")
                        }
                        await _ensure_remote_claim_counts()
                        partition_policy = extract_partition_policy(getattr(target, "provider_metadata", None))
                        max_conc = partition_policy.get("max_concurrent_jobs")
                        req_cpus_hint, req_ram_hint = _remote_job_cpu_ram_requirements(job)
                        cap_sig = (
                            explicit_tid,
                            str(job.model_id or ""),
                            int(vram),
                            int(required_gpus),
                            tuple(requested_remote_gpus),
                            req_cpus_hint,
                            req_ram_hint,
                        )
                        if (
                            (max_conc is not None and remote_active_job_counts.get(explicit_tid, 0) >= max_conc)
                            or cap_sig in exhausted_capacity_sigs
                        ):
                            claimed_params = None
                        else:
                            # Ensure session is clean before _claim_remote_job so
                            # _begin_immediate_if_sqlite always acquires BEGIN IMMEDIATE.
                            if session.new or session.dirty or session.deleted:
                                await session.commit()
                            claim_kwargs_explicit: Dict[str, Any] = {}
                            if current_remote_source is not _UNSET_CURRENT_SOURCE:
                                claim_kwargs_explicit["current_source"] = current_remote_source
                            claimed_params = await _claim_remote_job(
                                session,
                                job,
                                gpu_id=remote_gpu,
                                gpu_ids=requested_remote_gpus,
                                vram_estimate_mb=int(vram),
                                admission_snapshot=admission_snapshot,
                                target=target,
                                **claim_kwargs_explicit,
                            )
                            if claimed_params is not None:
                                remote_active_job_counts[explicit_tid] = remote_active_job_counts.get(explicit_tid, 0) + 1
                                pool_claim_counts[explicit_tid] = pool_claim_counts.get(explicit_tid, 0) + required_gpus
                            else:
                                exhausted_capacity_sigs.add(cap_sig)
                        if claimed_params is None:
                            await _mark_remote_waiting(
                                job,
                                state="waiting_remote_capacity",
                                message="Waiting for available target placement and resource capacity",
                            )
                            if explicit_tid not in prestage_target_ids:
                                prestage_target_ids.add(explicit_tid)
                                prestage_candidates.append({
                                    "target": target,
                                    "job": job,
                                    "requested_gpu_ids": list(requested_remote_gpus),
                                    "required_gpus": required_gpus,
                                    "gpu_consuming": gpu_consuming,
                                })
                            continue
                    remote_gpu = job.assigned_gpu
                    await session.commit()
                    try:
                        remote_launch = self.launch_nextflow_job(
                            job_id=job.id,
                            model_id=job.model_id,
                            mode=job.mode,
                            params=claimed_params,
                            output_dir=_resolve_job_output_dir(job.child_output_dir or job.output_dir),
                        )
                        if not isinstance(remote_launch, asyncio.Task):
                            await remote_launch
                        logger.info(
                            "[LAUNCH REMOTE] %s on %s GPU %s",
                            job.name,
                            job.execution_target_id,
                            remote_gpu,
                        )
                    except Exception as exc:
                        logger.error(
                            "[LAUNCH REMOTE FAILED] %s on %s GPU %s: %s",
                            job.name,
                            job.execution_target_id,
                            remote_gpu,
                            exc,
                            exc_info=True,
                        )
                        try:
                            from services.remote_execution.executor import fail_remote_prestart
                            await fail_remote_prestart(
                                session,
                                job,
                                f"Remote launch handoff failed: {exc}",
                            )
                        except Exception:
                            logger.warning(
                                "[LAUNCH REMOTE FAILED] Could not publish prestart failure for %s",
                                job.id,
                                exc_info=True,
                            )
                await session.commit()
                if prestage_candidates:
                    try:
                        from services.remote_execution.prestaging import maybe_schedule_remote_prestaging
                        await maybe_schedule_remote_prestaging(
                            session,
                            prestage_candidates,
                            session_factory=self.db_session_factory,
                            current_source=(
                                None
                                if current_remote_source is _UNSET_CURRENT_SOURCE
                                else current_remote_source
                            ),
                        )
                    except Exception as exc:
                        logger.warning("[REMOTE PRESTAGE] Scheduling hook skipped: %s", exc)
                pending_jobs = [job for job in pending_jobs if job.id not in handled_remote_ids]
            
            
            if not pending_jobs:
                return  # Nothing to do
            
            # ═══════════════════════════════════════════════════════════════════════
            # CPU-ONLY FAST PATH: Launch vram_estimate_mb == 0 jobs directly
            # These jobs (e.g. FASTQ-only nanopore) don't need GPU allocation.
            # ═══════════════════════════════════════════════════════════════════════
            cpu_only_jobs = [j for j in pending_jobs if j.vram_estimate_mb == 0]
            gpu_jobs = [j for j in pending_jobs if j.vram_estimate_mb != 0]
            
            if cpu_only_jobs:
                from services.local_resource_placement import (
                    DEFAULT_LOCAL_CPU_THREADS,
                    DEFAULT_LOCAL_DRAM_BYTES,
                    LocalResourceBudgetExceeded,
                    LocalResourceRequest,
                    active_local_resource_usage,
                    extract_job_resource_request,
                    fits_local_resource_budget,
                )
                from sqlalchemy import text

                await session.commit()
                for job in cpu_only_jobs:
                    job_params = _normalize_job_params(job.params)
                    try:
                        local_req = extract_job_resource_request(
                            job_params, execution_target_id=None
                        )
                    except LocalResourceBudgetExceeded:
                        local_req = LocalResourceRequest(
                            cpu_threads=DEFAULT_LOCAL_CPU_THREADS,
                            dram_bytes=DEFAULT_LOCAL_DRAM_BYTES,
                        )
                    # Serialize the capacity read and claim, as on the GPU path.
                    await session.execute(text("BEGIN IMMEDIATE"))
                    used_local = await active_local_resource_usage(session)
                    if not fits_local_resource_budget(used_local, local_req):
                        await session.commit()
                        continue
                    params = await _claim_local_job(session, job, None, 0, job_params)
                    await session.commit()
                    if params is None:
                        continue
                    try:
                        await self.launch_nextflow_job(
                            job_id=job.id, model_id=job.model_id, mode=job.mode, params=dict(params),
                            output_dir=_resolve_job_output_dir(job.child_output_dir or job.output_dir),
                        )
                        logger.info("[LAUNCH CPU] %s", job.name)
                    except Exception as exc:
                        logger.error("[LAUNCH CPU FAILED] %s: %s", job.name, exc)
                        # Use the claimed snapshot, not a refreshed successor.
                        await _persist_pre_spawn_launch_failure(session, job, error=exc, completed_at=datetime.utcnow())

            pending_jobs = gpu_jobs
            if not pending_jobs:
                return  # Only CPU jobs were queued
            
            # Concurrency limits applied later after GPU stats are available
            
            # Convert to JobInfo for packing
            job_infos = []
            for job in pending_jobs:
                job_params = _normalize_job_params(job.params)

                from native_components import job_gpu_capacity_requirements
                try:
                    capacity_requirements = job_gpu_capacity_requirements(job.model_id, job_params)
                except (ValueError, OSError) as exc:
                    job.error_message = f"Native GPU requirements unavailable: {exc}"[:1500]
                    continue
                # Physical capacity and reservation are distinct requirements.
                vram = (max(job.vram_estimate_mb, capacity_requirements.get("gpu_memory_mb", 0))
                            if job.vram_estimate_mb is not None else capacity_requirements.get("gpu_memory_mb") or None)
                if vram is None:
                    seq_len = job.sequence_length or 300
                    model = job.model_id or 'default'
                    vram = estimate_vram(model, seq_len, job_params)
                
                # Extract pinned_gpus from job params if present
                pinned_gpus = _normalize_pinned_gpus(job_params.get('pinned_gpus'))
                
                effective_model = _effective_job_model_type(job)
                from services.local_resource_placement import (
                    DEFAULT_LOCAL_CPU_THREADS,
                    DEFAULT_LOCAL_DRAM_BYTES,
                    LocalResourceBudgetExceeded,
                    extract_job_resource_request,
                )
                try:
                    local_req = extract_job_resource_request(job_params)
                except LocalResourceBudgetExceeded:
                    local_req = SimpleNamespace(
                        cpu_threads=DEFAULT_LOCAL_CPU_THREADS,
                        dram_bytes=DEFAULT_LOCAL_DRAM_BYTES,
                    )

                job_infos.append(JobInfo(
                    id=job.id,
                    name=job.name,
                    model_type=effective_model,
                    vram_estimate_mb=vram,
                    sequence_length=job.sequence_length or 300,
                    priority=job.priority or 0,
                    pinned_gpu=job.pinned_gpu if isinstance(job.pinned_gpu, int) else None,
                    created_at=job.created_at,
                    batch_id=getattr(job, 'batch_id', None),  # For GPU locking
                    pinned_gpus=pinned_gpus,  # Multi-GPU allowlist
                    scheduler_reservation_mb=vram,
                    minimum_gpu_memory_mb=capacity_requirements["minimum_gpu_memory_mb"],
                    gpu_memory_mb=capacity_requirements.get("gpu_memory_mb", 0),
                    cpu_threads=local_req.cpu_threads,
                    dram_bytes=local_req.dram_bytes,
                    required_gpus=resolve_requested_gpu_count(job.model_id, job_params),
                    raw_model_id=job.model_id,
                    params=job_params,
                    mode=getattr(job, "mode", None),
                    operator_vram_override_mb=_operator_vram_override_mb(job),
                ))
            
            from sqlalchemy import text
            candidates = {j.id: j for j in pending_jobs}
            launch_limit = config.get("global", {}).get("max_launches_per_cycle", 3)
            launched = 0
            await self._evict_blocking_local_resident_servers(session, pending_jobs)
            await session.commit()
            while job_infos and launched < launch_limit:
                # The writer lock covers the reservation read, placement and Job CAS,
                # never a stagger, launcher or worker. No speculative budget ledger.
                await session.execute(text("BEGIN IMMEDIATE"))
                assignments = await self._pack_local_gpu_jobs(session, job_infos, config, target_fill)
                if not assignments:
                    await session.commit()
                    # If VRAM headroom blocked packing while an idle resident server holds
                    # an otherwise empty GPU, evict idle servers so VRAM is freed immediately.
                    host_root, _ = local_resident_pool_root()
                    if host_root.is_dir():
                        pool_mod = _load_cf_resident_pool()
                        await asyncio.to_thread(pool_mod.evict_idle, host_root, idle_seconds=0.0, reason="vram_headroom_reclaim")
                    break
                job_info, assigned_gpu_or_ids = assignments[0]
                assigned_gpu_ids = [int(g) for g in assigned_gpu_or_ids] if isinstance(assigned_gpu_or_ids, (list, tuple)) else [int(assigned_gpu_or_ids)]
                gpu_id = assigned_gpu_ids[0]
                job = candidates[job_info.id]
                job_infos = [info for info in job_infos if info.id != job_info.id]
                original_params = _normalize_job_params(getattr(job, "params", None))
                claim_gpu_uuids = (
                    [_scheduler_gpu_uuid(int(g)) for g in assigned_gpu_ids]
                    if GLOBAL_RESOURCE_ADMISSION_PARAM in original_params
                    else []
                )
                claim_gpu_uuid = claim_gpu_uuids[0] if claim_gpu_uuids else None
                scheduler_params = await _claim_job_for_gpu(
                    session,
                    job,
                    assigned_gpu_ids if len(assigned_gpu_ids) > 1 else int(gpu_id),
                    int(job_info.vram_estimate_mb),
                    gpu_uuid=claim_gpu_uuid,
                    gpu_uuids=[u for u in claim_gpu_uuids if u] if claim_gpu_uuids else None,
                )
                await session.commit()
                if scheduler_params is None:
                    logger.info("[LAUNCH SKIPPED] %s lost its queued-to-running claim", job.name)
                    continue
                launched += 1
                claim_started_at = job.started_at
                try:
                    await self._prepare_local_resident_for_launch(
                        job,
                        assigned_gpu_ids,
                        [candidates[info.id] for info in job_infos if info.id in candidates],
                    )
                    await self.launch_nextflow_job(
                        job_id=job.id,
                        model_id=job.model_id,
                        mode=job.mode,
                        params=scheduler_params,
                        output_dir=_resolve_job_output_dir(job.child_output_dir or job.output_dir)
                    )

                    if _gpu_quick_enable(gpu_id, config):
                        def consume_quick_enable(latest):
                            latest.setdefault('overrides', {}).setdefault(str(gpu_id), {})['quick_enable'] = False
                        mutate_scheduler_config(consume_quick_enable)
                        consume_quick_enable(config)
                    logger.info(f"[LAUNCH] {job.name} on GPU {gpu_id}")
                    
                except Exception as e:
                    logger.error(f"[LAUNCH FAILED] {job.name}: {e}")
                    # Reopen this publication under an immediate SQLite write
                    # lock. A cancellation or input gate that committed first
                    # remains authoritative; one that starts later serializes
                    # after this terminal publication.

                    await session.execute(text("BEGIN IMMEDIATE"))
                    failed_result = await session.execute(
                        select(Job)
                        .where(Job.id == job.id)
                        .execution_options(populate_existing=True)
                    )
                    job = failed_result.scalar_one_or_none()
                    if job is None or job.started_at != claim_started_at:
                        await session.commit()
                        continue
                    published = await _persist_pre_spawn_launch_failure(
                        session,
                        job,
                        error=e,
                        completed_at=datetime.utcnow(),
                    )
                    if published is None:
                        logger.info(
                            "[LAUNCH FAILURE DEFERRED] %s execution authority changed",
                            job.id,
                        )

                    await session.commit()
                if job_infos and launched < launch_limit:
                    await asyncio.sleep(0.5)

    async def _pack_local_gpu_jobs(self, session, job_infos, config, target_fill):
        from sqlalchemy import select
        from database import Job

        # 3. Get GPU state
        gpu_stats = self.get_gpu_stats()
        if not gpu_stats:
            logger.warning("[ORCHESTRATOR] No GPU stats available; skipping scheduling cycle")
            return []

        # ═══════════════════════════════════════════════════════════════════════
        # Live-aware VRAM projection and running-job metadata
        # ═══════════════════════════════════════════════════════════════════════
        running_jobs_result = await session.execute(
            select(Job).execution_options(populate_existing=True).where(
                Job.queue_status.in_(('running', 'cancelling', 'canceling')),
                Job.execution_target_id.is_(None),
                Job.assigned_gpu.isnot(None),
                Job.vram_estimate_mb.isnot(None)
            )
        )
        running_jobs = running_jobs_result.scalars().all()

        live_vram_by_job = _collect_live_vram_by_job_for_scheduler(running_jobs, gpu_stats)
        observed_live_by_model: Dict[str, List[int]] = {}
        running_jobs_per_gpu: Dict[int, int] = {}
        running_by_model: Dict[str, int] = {}
        gpu_last_launch_at: Dict[int, datetime] = {}
        for rj in running_jobs:
            effective_model = _effective_job_model_type(rj)
            running_by_model[effective_model] = running_by_model.get(effective_model, 0) + 1
            rj_gids = resolve_assigned_gpu_ids(rj)
            if rj_gids and job_uses_assigned_gpu(rj):
                started_at = getattr(rj, "started_at", None)
                for rj_gid in rj_gids:
                    running_jobs_per_gpu[rj_gid] = running_jobs_per_gpu.get(rj_gid, 0) + 1
                    if isinstance(started_at, datetime):
                        previous = gpu_last_launch_at.get(rj_gid)
                        if previous is None or started_at > previous:
                            gpu_last_launch_at[rj_gid] = started_at
            live_vram = live_vram_by_job.get(rj.id)
            if live_vram and live_vram > 0:
                observed_live_by_model.setdefault(effective_model, []).append(live_vram)

        for job_info in job_infos:
            job_info.scheduler_reservation_mb = _pending_job_reservation_mb(job_info, observed_live_by_model)

        gpu_totals_by_index = {g.index: g.memory_total_mb for g in gpu_stats}
        reservation_shortfall_by_gpu: Dict[int, int] = {}
        for rj in running_jobs:
            rj_gids = resolve_assigned_gpu_ids(rj)
            if not rj_gids or not job_uses_assigned_gpu(rj):
                continue
            live_vram = live_vram_by_job.get(rj.id)
            for gpu_idx in rj_gids:
                shortfall = _reservation_shortfall_mb(
                    rj, live_vram, gpu_capacity_mb=gpu_totals_by_index.get(gpu_idx)
                )
                if shortfall > 0:
                    reservation_shortfall_by_gpu[gpu_idx] = reservation_shortfall_by_gpu.get(gpu_idx, 0) + shortfall

        if reservation_shortfall_by_gpu:
            logger.debug(f"[ORCHESTRATOR] Reservation shortfall by GPU: {reservation_shortfall_by_gpu}")

        gpu_states = []
        for g in gpu_stats:
            effective_used = g.memory_used_mb + reservation_shortfall_by_gpu.get(g.index, 0)
            gpu_states.append(GPUState(
                index=g.index,
                name=g.name,
                memory_used_mb=effective_used,
                memory_total_mb=g.memory_total_mb,
                memory_free_mb=g.memory_total_mb - effective_used,
                utilization=g.utilization,
                temperature=g.temperature,
                power_draw_w=_optional_float(getattr(g, "power_draw_w", None)),
                power_limit_w=_optional_float(getattr(g, "power_limit_w", None)),
            ))

        from services.local_resource_placement import (
            active_local_resource_usage,
        )
        used_local = await active_local_resource_usage(session)
        limits = config.get("concurrency_limits", {})
        allowed = []
        auto_limits = {model: _compute_auto_limit(model, job_infos, gpu_states, config,
                       running_jobs_per_gpu=running_jobs_per_gpu)
                       for model, limit in limits.items() if str(limit).lower() == 'auto'}
        for info in job_infos:
            limit = auto_limits.get(info.model_type, limits.get(info.model_type))
            if isinstance(limit, (float, int)) and running_by_model.get(info.model_type, 0) >= limit:
                continue
            allowed.append(info)
        # 4. Run bin-packing (charges local CPU/RAM only when a job actually fits a GPU)
        return pack_jobs_to_gpu_sets(
            allowed,
            gpu_states,
            target_fill,
            config,
            running_jobs_per_gpu=running_jobs_per_gpu,
            gpu_last_launch_at=gpu_last_launch_at,
            local_resource_used=used_local,
        )

    async def _reconcile_remote_job(self, remote_id: str) -> None:
        """One control task per Job; a slow sibling cannot block its target."""
        from services.remote_execution.executor import reconcile_remote_job
        from database import Job
        backoff_map = getattr(self, "_remote_reconcile_backoff", None)
        if backoff_map is None:
            backoff_map = {}
            self._remote_reconcile_backoff = backoff_map
        try:
            async with self.db_session_factory() as session:
                job = await session.get(Job, remote_id)
                if job is not None:
                    await reconcile_remote_job(session, job)
                    if (job.params or {}).get("permanent_delete_cleanup") is True:
                        from services.job_control import finalize_permanent_delete_cleanup
                        await finalize_permanent_delete_cleanup(session, remote_id)
            backoff_map.pop(remote_id, None)
        except Exception as exc:
            msg = str(exc)
            _TRANSIENT_RECONCILE_BACKOFF_TOKENS = (
                "Remote SSH connection or authentication failed",
                "FOREIGN KEY constraint failed",
                "Remote attempt staging is not ready for restart recovery",
                "Colab runtime is no longer assigned",
                "Colab SSH ControlMaster failed to establish",
                "absent from the owned-runtime inventory",
                "Execution target is not active",
            )
            if any(tok in msg for tok in _TRANSIENT_RECONCILE_BACKOFF_TOKENS):
                backoff_map[remote_id] = time.monotonic() + 60.0
            logger.warning("[REMOTE COMPLETION] Job %s remains pending reconciliation: %s", remote_id, exc)

    async def check_job_completions(self):
        """
        Check running jobs for completion or failure.
        
        Uses multiple detection strategies:
        1. PID check (if tracked)
        2. Job name in running processes
        3. Model-type processes on assigned GPU
        """
        import subprocess
        
        try:
            from sqlalchemy import and_, func, literal_column, or_, select
            from database import Job, Design
            from services.nextflow import maybe_trigger_mutation_seed_refinement
            from services.binder_round import recover_rounds
            from experiment_database import experiment_session_factory
            # Recovery scans completed Jobs and their provenance JSON. It is a
            # recovery sweep, not a progress read: once per interval is enough,
            # and repeating it every orchestrator cycle read the whole Jobs table
            # several times a minute.
            now_monotonic = time.monotonic()
            if now_monotonic >= self._next_binder_recovery_at:
                self._next_binder_recovery_at = now_monotonic + BINDER_RECOVERY_INTERVAL_SECONDS
                await recover_rounds(self.db_session_factory, experiment_session_factory)

            # Native follow-ons remain pending after remote import releases its
            # lease. Recover only explicitly requested, unconsumed MSA batches;
            # completed historical jobs do not enter generic running finalization.
            async with self.db_session_factory() as recovery_session:
                # Same predicate as before, in an order that lets the batch_id index and the cheap
                # params test reject rows before the large provenance column is read on every cycle.
                from db_dialect import json_bool_is_false_or_missing, json_bool_is_true, json_text

                pending_batches = select(Job.batch_id).where(
                    Job.batch_id.is_not(None),
                    json_text(Job.params, "mutation_seed_refinement_trigger").is_not(None),
                    json_bool_is_false_or_missing(Job.params, "_mutation_seed_refinement_triggered"),
                    (Job.job_phase == 'msa_generation') |
                    json_text(Job.provenance, "mutation_seed_expansion").is_not(None),
                )
                representatives = await recovery_session.execute(select(func.min(Job.id)).where(
                    Job.batch_id.in_(pending_batches),
                    Job.job_phase == "inference", Job.status == "completed",
                ).group_by(Job.batch_id))
                pending_follow_ons = list(representatives.scalars())
            for representative_id in pending_follow_ons:
                async with self.db_session_factory() as recovery_session:
                    representative = await recovery_session.get(Job, representative_id)
                    if representative is not None:
                        await maybe_trigger_mutation_seed_refinement(representative, recovery_session)

            async with self.db_session_factory() as session:
                # Terminal host rows are not proof that remote writers stopped.
                # Existing-attempt reconciliation alone may release these leases.
                from database import ExecutionTarget
                from services.remote_execution.claims import shared_claim_clause
                # Execute each narrow indexed branch independently (never SQL UNION,
                # which causes SQLite MERGE to full-scan sqlite_autoindex_jobs_1)
                # and skip full Job ORM hydration for remote jobs.
                active_target_exists = select(ExecutionTarget.id).where(
                    ExecutionTarget.id == Job.execution_target_id,
                    ExecutionTarget.active.is_(True),
                    ExecutionTarget.state != "inactive",
                ).correlate(Job).exists()
                remote_id_set: set[str] = set()
                local_id_set: set[str] = set()

                for _jid, _tid in (await session.execute(
                    select(Job.id, Job.execution_target_id).where(
                        Job.queue_status.in_(("running", "cancelling", "preparing"))
                    )
                )).all():
                    (remote_id_set if _tid else local_id_set).add(str(_jid))

                for _jid, _tid in (await session.execute(
                    select(Job.id, Job.execution_target_id).where(
                        Job.status == "awaiting_input",
                        Job.awaiting_input.is_(True),
                        Job.queue_status != "cancelling",
                        json_text(Job.awaiting_payload, "component_checkpoint").is_not(None),
                        or_(Job.execution_target_id.is_(None), active_target_exists),
                    )
                )).all():
                    (remote_id_set if _tid else local_id_set).add(str(_jid))

                for _jid in (await session.scalars(
                    select(Job.id).where(
                        Job.execution_target_id.is_not(None),
                        shared_claim_clause(),
                    )
                )).all():
                    remote_id_set.add(str(_jid))

                # Inverted legacy-lease lookup via ix_execution_targets_leased_job_id
                _legacy_pairs = (await session.execute(
                    select(ExecutionTarget.id, ExecutionTarget.leased_job_id).where(
                        ExecutionTarget.leased_job_id.is_not(None)
                    )
                )).all()
                if _legacy_pairs:
                    _legacy_jids = [str(ljid) for _tid, ljid in _legacy_pairs if ljid]
                    _legacy_tid_by_jid = {str(ljid): str(tid) for tid, ljid in _legacy_pairs if ljid}
                    for _jid, _tid in (await session.execute(
                        select(Job.id, Job.execution_target_id).where(
                            Job.id.in_(_legacy_jids),
                            Job.execution_target_id.is_not(None),
                        )
                    )).all():
                        if str(_tid) == _legacy_tid_by_jid.get(str(_jid)):
                            remote_id_set.add(str(_jid))

                for _jid in (await session.scalars(
                    select(Job.id).where(
                        Job.execution_target_id.is_not(None),
                        json_bool_is_true(Job.params, "permanent_delete_cleanup"),
                    )
                )).all():
                    remote_id_set.add(str(_jid))

                for _jid in (await session.scalars(
                    select(Job.id).where(
                        Job.execution_target_id.is_not(None),
                        Job.remote_state.in_((literal_column("'results_available'"), literal_column("'returning'"))),
                        Job.status != "cancelled",
                        or_(
                            Job.remote_state == "returning",
                            and_(
                                Job.remote_state == "results_available",
                                json_text(Job.params, "remote_result_policy") == "automatic",
                                active_target_exists,
                            ),
                        ),
                    )
                )).all():
                    remote_id_set.add(str(_jid))

                for _jid in (await session.scalars(
                    select(Job.id).where(
                        Job.execution_target_id.is_not(None),
                        Job.status.in_((literal_column("'failed'"), literal_column("'cancelled'"))),
                        json_text(Job.provenance, "remote_diagnostics", "state") == literal_column("'returning'"),
                    )
                )).all():
                    remote_id_set.add(str(_jid))

                remote_ids = sorted(remote_id_set)
                running_jobs = (
                    list((await session.execute(select(Job).where(Job.id.in_(local_id_set)))).scalars().all())
                    if local_id_set
                    else []
                )
                backoff_map = getattr(self, "_remote_reconcile_backoff", None)
                now_reconcile = time.monotonic()
                for remote_id in remote_ids:
                    if backoff_map is not None:
                        retry_after = backoff_map.get(remote_id, 0.0)
                        if retry_after > now_reconcile:
                            continue
                    task = self._remote_reconciliation_tasks.get(remote_id)
                    if task is None or task.done():
                        self._remote_reconciliation_tasks[remote_id] = asyncio.create_task(
                            self._reconcile_remote_job(remote_id))
                for remote_id, task in list(self._remote_reconciliation_tasks.items()):
                    if task.done():
                        del self._remote_reconciliation_tasks[remote_id]

                local_gates = [job for job in running_jobs if job.status == "awaiting_input"
                               and (job.awaiting_payload or {}).get("component_checkpoint")]
                running_jobs = [job for job in running_jobs if job not in local_gates]
                from services.stage_review import publish_local_checkpoint_review_rows
                for gate in local_gates:
                    gate_id = str(gate.id)
                    attempts = getattr(self, "_local_review_row_attempts", {})
                    self._local_review_row_attempts = attempts
                    now = time.monotonic()
                    if now - attempts.get(gate_id, -60.0) < 60.0:
                        continue
                    attempts[gate_id] = now
                    # Separate session: rollback of this optional projection must
                    # not expire unrelated scheduler snapshots.
                    try:
                        async with self.db_session_factory() as review_session:
                            await publish_local_checkpoint_review_rows(review_session, gate_id)
                    except Exception:
                        logger.exception("Job %s: review projection remains pending", gate_id)
                if not running_jobs:
                    return

                # Snapshot terminal status from Nextflow history. This lets us
                # reconcile jobs even when API-side launch monitoring was interrupted.
                history_status_by_job = _read_nextflow_history_statuses(
                    [str(job.id) for job in running_jobs]
                )
                # Per-child workflows use their own output-local .nextflow/history.
                # Reconcile those histories in this background worker—not in a GET—so
                # spawn/wait parents cannot be stranded when the code-root history
                # lacks a child run.
                for job in running_jobs:
                    run_dir = resolve_nextflow_run_dir(_resolve_job_output_dir(job.child_output_dir or job.output_dir))
                    if not run_dir:
                        continue
                    status_token = nextflow_history_status_for_run_dir(run_dir, str(job.id))
                    if status_token in {"OK", "ERR"}:
                        history_status_by_job[str(job.id)] = (status_token, "")

                # Cross-check against launcher-tracked Nextflow processes.
                # This prevents stale "completed" reconciliation when ps parsing
                # misses a still-active process.
                active_launch_jobs = set()
                try:
                    from services.nextflow import get_running_jobs
                    active_launch_jobs = set(get_running_jobs().keys())
                except Exception as proc_err:
                    logger.debug(f"[COMPLETION] Could not query launcher running jobs: {proc_err}")
                
                # Get all running processes once (expensive operation)
                adapter_authoritative = workflow_adapter_enabled()
                adapter_lane = workflow_adapter_lane() if adapter_authoritative else None
                all_processes = ""
                gpu_has_activity = {}
                if not adapter_authoritative:
                    try:
                        ps_result = subprocess.run(
                            ['ps', 'aux'],
                            capture_output=True,
                            text=True,
                            timeout=5
                        )
                        all_processes = ps_result.stdout if ps_result.returncode == 0 else ""
                    except Exception as e:
                        logger.debug(f"[COMPLETION] Failed to get process list: {e}")
                        all_processes = ""

                    # Count FAMPNN/Nextflow processes per GPU
                    for line in all_processes.split('\n'):
                        if 'seq_design.py' in line or 'nextflow' in line:
                            # Try to extract gpu_id from the process args
                            gpu_match = re.search(r'gpu_id[=\s]+(\d+)', line)
                            if gpu_match:
                                gpu_id = int(gpu_match.group(1))
                                gpu_has_activity[gpu_id] = gpu_has_activity.get(gpu_id, 0) + 1
                
                stale_fail_after_seconds = 300
                try:
                    stale_fail_after_seconds = max(
                        60,
                        int(os.getenv("BMS_STALE_RECONCILE_FAIL_SECONDS", "300")),
                    )
                except Exception:
                    stale_fail_after_seconds = 300

                reconciled = 0
                for job in running_jobs:
                    # Never carry dirty recovery snapshots into another job's DB work:
                    # AsyncSession autoflush would otherwise bypass the guarded publisher.
                    if session.dirty:
                        await _commit_reconciled_job_mutations(session)
                    job_is_running = False

                    # Method 0: Trust launcher's active process registry.
                    if job.id in active_launch_jobs:
                        job_is_running = True
                    
                    # Method 1: Check if job ID appears in any process (Nextflow uses --job_id UUID)
                    # Also check job name as fallback for non-Nextflow processes
                    if job.id in all_processes:
                        job_is_running = True
                    elif job.name in all_processes or job.name.replace(' ', '.') in all_processes:
                        job_is_running = True
                    
                    # Method 2: Check if there's any activity on the job's assigned GPU.
                    # Terminal per-job history is stronger evidence than shared-GPU activity.
                    terminal_history = history_status_by_job.get(str(job.id))
                    if (
                        not job_is_running
                        and job.assigned_gpu is not None
                        and not _has_terminal_nextflow_history(terminal_history)
                    ):
                        if any(g in gpu_has_activity for g in (resolve_assigned_gpu_ids(job) or [job.assigned_gpu])):
                            # GPU has activity - job might be running
                            # But we need to be more specific for FAMPNN
                            if 'fampnn' in job.name.lower() and 'seq_design' not in all_processes:
                                # No FAMPNN processes at all - job is done
                                job_is_running = False
                            else:
                                job_is_running = True
                    
                    # Method 3: Reconcile immediately from terminal per-job history; otherwise
                    # retain the one-minute grace period for missing-process heuristics.
                    if not job_is_running and job.started_at:
                        age_seconds = (datetime.utcnow() - job.started_at).total_seconds()
                        if adapter_authoritative and (
                            age_seconds > 60 or _has_terminal_nextflow_history(terminal_history)
                        ):
                            if adapter_lane is None:
                                logger.critical(
                                    "[COMPLETION] Holding job %s because adapter lane authority is unavailable",
                                    job.id,
                                )
                                continue
                            owner_liveness = await _adapter_transient_owner_liveness(
                                job,
                                lane=adapter_lane,
                            )
                            if owner_liveness is not _AdapterTransientOwnerLiveness.INACTIVE:
                                continue
                        if age_seconds > 60 or _has_terminal_nextflow_history(terminal_history):
                            history_status = terminal_history
                            history_outcome = None
                            history_note = None
                            child_wait_success = None
                            if history_status:
                                status_token, duration = history_status
                                duration_suffix = f", duration {duration}" if duration else ""
                                if status_token == "ERR":
                                    history_outcome = "failed"
                                    history_note = f"Reconciled from .nextflow/history (ERR{duration_suffix})"
                                elif status_token == "OK":
                                    history_outcome = "completed"
                                    history_note = f"Reconciled from .nextflow/history (OK{duration_suffix})"

                            if history_outcome != "failed":
                                current_stage_name = (job.current_stage or "").lower()
                                if "waitfor" in current_stage_name and "children" in current_stage_name:
                                    child_wait_success = _read_successful_child_wait_result(job.stage_work_dir)

                            result_output_dir = _resolve_job_output_dir(job.child_output_dir or job.output_dir)
                            failure_reason = history_note if history_outcome == "failed" else None
                            if failure_reason is None and job.error_message:
                                failure_reason = str(job.error_message)
                            elif failure_reason is None and history_outcome != "completed" and result_output_dir:
                                try:
                                    out_dir = Path(result_output_dir)
                                    nf_log = out_dir / "nextflow.log"
                                    if not nf_log.exists():
                                        nf_log = out_dir / ".nextflow.log"
                                    if nf_log.exists():
                                        tail = nf_log.read_text(errors="ignore")[-8000:]
                                        error_markers = (
                                            "ERROR ~ Error executing process",
                                            "terminated with an error exit status",
                                            "Nextflow exited with code",
                                            "CUDA out of memory",
                                        )
                                        for marker in error_markers:
                                            if marker in tail:
                                                failure_reason = f"Reconciled from nextflow.log: {marker}"
                                                break
                                except Exception as log_err:
                                    logger.debug(f"[COMPLETION] Could not inspect nextflow log for {job.name}: {log_err}")

                            interrupted_after_child_wait_reason = None
                            if failure_reason is None and history_outcome != "completed" and child_wait_success:
                                completed = child_wait_success["completed"]
                                total = child_wait_success["total"]
                                child_summary = f"{completed}/{total}" if total > 0 else str(completed)
                                interrupted_after_child_wait_reason = (
                                    "Launcher/API interruption after successful child aggregation: "
                                    f"{child_summary} child workflows completed in "
                                    f"{job.stage_work_dir}; resume is recommended."
                                )

                            if failure_reason:
                                if job.status == "running":
                                    job.status = "failed"
                                job.queue_status = "failed"
                                job.error_message = failure_reason
                                job.completed_at = datetime.utcnow()
                                if (
                                    str(getattr(job, "model_id", "") or "").strip().lower() == "molecular_dynamics"
                                    and str(getattr(job, "mode", "") or "").strip().lower() == "analyze"
                                    and getattr(job, "parent_job_id", None)
                                ):
                                    try:
                                        await _commit_reconciled_job_mutations(session)
                                        from services.nextflow import reconcile_md_analysis_parent_if_current

                                        await reconcile_md_analysis_parent_if_current(str(job.parent_job_id), session, child=job)
                                        await session.commit()
                                    except Exception as exc:
                                        logger.warning("[COMPLETION] MD analysis failure reconciliation deferred for %s: %s", job.name, exc)
                                logger.warning(
                                    f"[COMPLETION] {job.name} reconciled as failed "
                                    f"(no process found, age: {age_seconds:.0f}s): {failure_reason}"
                                )
                            elif history_outcome == "completed":
                                # A persisted review gate is an operator decision point, never an
                                # implicit completion signal from stale scheduler history.
                                if has_stage_gate(job) or getattr(job, "awaiting_input", False):
                                    reconciled += 1
                                    continue
                                if not await _finalize_recovered_success(
                                    job,
                                    session,
                                    result_output_dir,
                                    snapshot_history=True,
                                    gate_present=False,
                                    age_seconds=age_seconds,
                                    stale_fail_after_seconds=stale_fail_after_seconds,
                                ):
                                    reconciled += 1
                                    continue
                                if history_note:
                                    logger.info(
                                        f"[COMPLETION] {job.name} completed (no process found, "
                                        f"age: {age_seconds:.0f}s): {history_note}"
                                    )
                                else:
                                    logger.info(
                                        f"[COMPLETION] {job.name} completed "
                                        f"(no process found, age: {age_seconds:.0f}s)"
                                    )
                            elif interrupted_after_child_wait_reason:
                                recovered_state = None
                                try:
                                    recovered_state = _recover_rfantibody_parent_after_child_wait(job, child_wait_success)
                                except Exception as recover_err:
                                    logger.warning(
                                        f"[COMPLETION] Failed to recover {job.name} after successful "
                                        f"child aggregation: {recover_err}"
                                    )

                                if recovered_state and recovered_state.get("opened_gate"):
                                    logger.warning(
                                        f"[COMPLETION] {job.name} recovered after launcher/API interruption: "
                                        f"restored {recovered_state['count']} RFantibody outputs and opened "
                                        f"post_rfantibody gate from {recovered_state['raw_dir']}"
                                    )
                                elif recovered_state:
                                    if job.status == "running":
                                        job.status = "failed"
                                    job.queue_status = "failed"
                                    job.error_message = (
                                        "Recovered completed RFantibody child outputs after launcher/API "
                                        f"interruption in {job.stage_work_dir}; resume is recommended."
                                    )
                                    job.completed_at = datetime.utcnow()
                                    logger.warning(
                                        f"[COMPLETION] {job.name} recovered child outputs but still requires "
                                        f"manual resume (age: {age_seconds:.0f}s): {job.error_message}"
                                    )
                                else:
                                    if job.status == "running":
                                        job.status = "failed"
                                    job.queue_status = "failed"
                                    job.error_message = interrupted_after_child_wait_reason
                                    job.completed_at = datetime.utcnow()
                                    logger.warning(
                                        f"[COMPLETION] {job.name} reconciled as interrupted after "
                                        f"successful child aggregation (age: {age_seconds:.0f}s): "
                                        f"{interrupted_after_child_wait_reason}"
                                    )
                            else:
                                history_status = nextflow_history_status(job)
                                gate_present = has_stage_gate(job)
                                if history_status == "OK":
                                    await _finalize_recovered_success(
                                        job,
                                        session,
                                        _resolve_job_output_dir(job.child_output_dir or job.output_dir),
                                        snapshot_history=False,
                                        gate_present=gate_present,
                                        age_seconds=age_seconds,
                                        stale_fail_after_seconds=stale_fail_after_seconds,
                                    )
                                elif not _reconcile_terminal_history_without_process(
                                    job,
                                    history_status=history_status,
                                    gate_present=gate_present,
                                    age_seconds=age_seconds,
                                    stale_fail_after_seconds=stale_fail_after_seconds,
                                ):
                                    continue

                            reconciled += 1
                
                if reconciled > 0:
                    applied = await _commit_reconciled_job_mutations(session)
                    logger.info(
                        f"[COMPLETION] Reconciled {applied} stale running jobs "
                        f"({reconciled - applied} superseded by operator state)"
                    )
                
        except Exception as e:
            logger.error(f"[COMPLETION] Error checking completions: {e}", exc_info=True)
    
    async def handle_oom_failures(self):
        """Handle OOM failures based on job's oom_tolerance setting."""
        # TODO: Implement by parsing Nextflow logs for OOM errors
        pass
    
    async def update_running_job_progress(self):
        """
        Poll stage progress for all running jobs.
        
        Reads work directory logs to extract granular progress (e.g., "5/30 designs").
        This runs every orchestrator cycle (~3 seconds) to provide live progress updates.
        """
        from services.nextflow import parse_stage_progress
        
        try:
            async with self.db_session_factory() as session:
                from sqlalchemy import select
                from database import Job
                
                # Get jobs that are currently running and have a work directory
                result = await session.execute(
                    select(Job).where(
                        Job.queue_status == "running",
                        Job.stage_work_dir.isnot(None)
                    )
                )
                running_jobs = result.scalars().all()
                
                for job in running_jobs:
                    if not job.current_stage or not job.stage_work_dir:
                        continue
                    
                    # Parse progress from work directory log
                    total_designs = None
                    job_params = _normalize_job_params(job.params)
                    if job_params:
                        total_designs = job_params.get('rfantibody_num_designs') or job_params.get('num_designs')
                    
                    progress = parse_stage_progress(
                        job.stage_work_dir,
                        job.current_stage,
                        total_designs
                    )
                    
                    if progress and progress != job.stage_progress:
                        job.stage_progress = progress
                        logger.debug(f"[ORCHESTRATOR] Job {job.name} progress: {progress}")
                
                await session.commit()
                
        except Exception as e:
            logger.debug(f"[ORCHESTRATOR] Error updating progress: {e}")
    
# ═══════════════════════════════════════════════════════════════════════════════
# STANDALONE TESTING
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    # Quick test of packing algorithm
    logging.basicConfig(level=logging.INFO)
    
    # Portable mock data for exercising the packing algorithm without embedding
    # workstation-specific adapter names or ordinals.
    test_gpus = [
        GPUState(0, "GPU-A", 5000, 32768, 27768, 10, 45),
        GPUState(1, "GPU-B", 2000, 16384, 14384, 5, 40),
        GPUState(2, "GPU-C", 8000, 24576, 16576, 15, 50),
        GPUState(3, "GPU-D", 3000, 24576, 21576, 8, 48),
    ]
    
    test_jobs = [
        JobInfo("1", "boltz_job_1", "boltz", 12000, 500, 0, None, datetime.now()),
        JobInfo("2", "protenix_job_1", "protenix", 14000, 600, 0, None, datetime.now()),
        JobInfo("3", "mpnn_job_1", "mpnn", 2000, 200, 0, None, datetime.now()),
        JobInfo("4", "mpnn_job_2", "mpnn", 2000, 200, 0, None, datetime.now()),
        JobInfo("5", "mpnn_job_3", "mpnn", 2000, 200, 0, None, datetime.now()),
        JobInfo("6", "fampnn_job_1", "fampnn", 4000, 300, 0, None, datetime.now()),
    ]
    
    config = {"global": {"target_vram_fill": 0.80, "enabled": True}, "overrides": {}}
    
    print("\n=== BIN PACKING TEST ===\n")
    assignments = pack_jobs_to_gpus(test_jobs, test_gpus, 0.80, config)
    
    print(f"\nTotal assigned: {len(assignments)} / {len(test_jobs)} jobs")
