from __future__ import annotations

import os
from typing import Any, Mapping

from .contract import normalize_job_config

CUDA_CONTRACT_ERROR = "MD_CUDA_CONTRACT_VIOLATION"
VALID_GPU_OFFLOAD = frozenset({"auto", "full", "full_forces", "none"})


class CudaContractError(RuntimeError):
    code = CUDA_CONTRACT_ERROR


def assert_single_cuda_device(
    job_config: Mapping[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate the engine-neutral one-replica/one-CUDA-device contract.

    CPU-only runs (`gpu_offload == "none"`) bypass CUDA device visibility checks.
    GPU runs (`"auto"`, `"full"`, `"full_forces"`) require exactly one visible CUDA
    device addressed as logical index `"0"` inside the container.
    """

    config = normalize_job_config(job_config)
    execution = config["execution"]
    offload = execution["gpu_offload"]
    if offload not in VALID_GPU_OFFLOAD:
        raise CudaContractError(
            f"{CUDA_CONTRACT_ERROR}: execution.gpu_offload must be one of {sorted(VALID_GPU_OFFLOAD)}"
        )
    if offload == "none":
        return {
            "schema": "bms.md.cuda-allocation.v1",
            "request": None,
            "platform": "CPU",
            "scheduler_device_id": None,
            "visible_device_token": None,
            "container_device_index": None,
        }
    if execution["gpu_id"] != "0":
        raise CudaContractError(
            f"{CUDA_CONTRACT_ERROR}: the sole container-visible CUDA device must be logical index 0"
        )

    env = os.environ if environ is None else environ
    raw_visible = str(env.get("CUDA_VISIBLE_DEVICES") or "").strip()
    visible = [value.strip() for value in raw_visible.split(",") if value.strip()]
    if len(visible) != 1:
        raise CudaContractError(
            f"{CUDA_CONTRACT_ERROR}: exactly one CUDA device must be visible to each replica; "
            f"observed {len(visible)}"
        )

    scheduler_device = str(execution.get("scheduler_gpu_id") or visible[0])
    return {
        "schema": "bms.md.cuda-allocation.v1",
        "request": {"vendor": "nvidia", "api": "cuda", "count": 1},
        "platform": "CUDA",
        "scheduler_device_id": scheduler_device,
        "visible_device_token": visible[0],
        "container_device_index": "0",
    }
