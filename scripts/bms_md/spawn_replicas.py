from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

import requests

from scripts.child_job_utils import component_runtime_enabled, submit_child_job
from ._io import canonical_digest
from .native_config import compatibility_key, final_stage_name, lane_config, lane_count, replica_seed


def _resolve_engine_container_path(config: dict[str, Any]) -> str | None:
    engine_runtime = config.get("engine_runtime")
    image_name = ""
    if isinstance(engine_runtime, dict):
        image_name = str(engine_runtime.get("image_name") or "").strip()
    if not image_name:
        chemistry = config.get("chemistry")
        if isinstance(chemistry, dict):
            profile_id = str(chemistry.get("profile_id") or "").strip()
            if profile_id.startswith("cphmd_phbuilder_"):
                image_name = "gromacs-constantph-phbuilder.sif"
            elif profile_id.startswith("cphmd_fmm_"):
                image_name = "gromacs-fmm-constantph.sif"
    if not image_name or not image_name.endswith(".sif") or Path(image_name).name != image_name:
        return None

    candidates: list[Path] = []
    selected_env = "BMS_SELECTED_IMAGE_" + re.sub(r"[^A-Za-z0-9]", "_", image_name).upper()
    for env_key in (
        selected_env,
        "BMS_MD_CPHMD_PHBUILDER_SIF" if image_name == "gromacs-constantph-phbuilder.sif" else "",
        "BMS_MD_CPHMD_FMM_SIF" if image_name == "gromacs-fmm-constantph.sif" else "",
        "BMS_MD_GROMACS_SIF" if image_name == "gromacs-md-2026.2.sif" else "",
    ):
        if env_key:
            val = str(os.getenv(env_key) or "").strip()
            if val:
                candidates.append(Path(val))
    if image_name != "gromacs-md-2026.2.sif":
        global_override = str(os.getenv("BMS_MD_GROMACS_SIF") or "").strip()
        if global_override and Path(global_override).name == image_name:
            candidates.append(Path(global_override))
    container_dir = str(os.getenv("BMS_CONTAINER_DIR") or "").strip()
    if container_dir:
        candidates.append(Path(container_dir) / image_name)
    data_root = str(os.getenv("BMS_DATA") or "").strip()
    if data_root:
        candidates.append(Path(data_root) / "apptainer" / image_name)
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    try:
        from services.md.chemistry_catalog import resolve_md_engine_image

        resolved = resolve_md_engine_image(image_name)
        if resolved is not None:
            return str(resolved)
    except Exception:
        pass
    return None


def spawn_replicas(
    *,
    parent_job_id: str,
    parent_name: str,
    normalized_config: Path,
    metadata_path: Path,
    preparation_bundle: Path,
    api_url: str,
) -> dict[str, Any]:
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    config = json.loads(normalized_config.read_text(encoding="utf-8"))
    replica_count = lane_count(config) if config.get("schema") == "bms.md.job.v3" else int(metadata["replicas"])
    engine = str(metadata["engine"])
    base_seed = int(config["random_seed"])
    execution = config.get("execution") or {}
    # Only pin replicas to a single GPU if the caller explicitly set execution.pin_to_gpu;
    # otherwise let the GPU orchestrator schedule independent replicas across all free GPUs.
    explicit_pin_gpu = execution.get("pin_to_gpu")
    created: list[dict[str, Any]] = []

    for replica_index in range(replica_count):
        effective = lane_config(config, replica_index)
        lane_path = normalized_config
        if config.get("windows"):
            from .aggregate_children import publish_json_immutable

            window_index = replica_index // int(config["replicas"])
            window = config["windows"][window_index]
            if isinstance(window, dict) and window.get("ph") is not None:
                prep = effective.get("preparation")
                if isinstance(prep, dict):
                    prep["ph"] = float(window["ph"])
                    cph = prep.get("constant_ph")
                    if isinstance(cph, dict):
                        cph["ph"] = float(window["ph"])
            lane_path = normalized_config.parent / "lanes" / f"replica_{replica_index}.json"
            publish_json_immutable(effective, lane_path)
        execution_plan_sha256 = canonical_digest(effective)
        seed = replica_seed(base_seed, replica_index)
        name = f"{parent_name} - MD replica {replica_index + 1}/{replica_count}"
        payload: dict[str, Any] = {
            "name": name,
            "model_id": "molecular_dynamics",
            "mode": "replica",
            "params": {
                "md_job_config": str(lane_path.resolve()),
                "md_preparation_bundle": str(preparation_bundle.resolve()),
                "md_replica_index": replica_index,
                "md_replica_seed": seed,
                "md_engine": engine,
                "md_replica_count": replica_count,
                "lineage_root_job_id": parent_job_id,
                "md_execution_plan_sha256": execution_plan_sha256,
                "md_compatibility_key": compatibility_key(effective),
                "md_attempt": 0,
            },
            "parent_job_id": parent_job_id,
            "batch_id": parent_job_id,
            "batch_name": parent_name,
            "child_stage": "md_replica",
        }
        if explicit_pin_gpu is not None:
            payload["pinned_gpu"] = int(explicit_pin_gpu)
        if config.get("schema") == "bms.md.job.v3":
            payload["params"]["md_final_stage"] = final_stage_name(effective)
        gromacs_container = _resolve_engine_container_path(effective)
        if gromacs_container:
            payload["params"]["md_gromacs_container"] = gromacs_container
        if "window_id" in effective:
            payload["params"].update(
                md_window_id=effective["window_id"],
                md_replicate_index=effective["replicate_index"],
            )
        if component_runtime_enabled():
            child_id = submit_child_job(
                payload,
                parent_job_id=parent_job_id,
                stage="md_replica",
                child_key=str(replica_index),
                required=True,
            )
            child = {"id": child_id, "name": payload["name"], "status": "queued"}
        else:
            response = requests.post(f"{api_url.rstrip('/')}/api/jobs", json=payload, timeout=30)
            if not response.ok:
                raise RuntimeError(
                    f"failed to create MD replica {replica_index}: HTTP {response.status_code} {response.text[:500]}"
                )
            child = response.json()
        created.append(
            {
                "id": child["id"],
                "name": child["name"],
                "replica_index": replica_index,
                **(
                    {"window_id": effective["window_id"], "replicate_index": effective["replicate_index"]}
                    if "window_id" in effective
                    else {}
                ),
                "replica_seed": seed,
                "status": child["status"],
            }
        )

    if component_runtime_enabled():
        from scripts.lib.component_adapter import runtime_from_environment

        runtime_from_environment().register_group(
            f"{parent_job_id}:md_replica", [child["id"] for child in created]
        )

    return {
        "schema": "bms.md.replica-spawn.v1",
        "parent_job_id": parent_job_id,
        "engine": engine,
        "replica_count": replica_count,
        "children": created,
    }


def prepare_replica_retry(runtime, *, component_id: str, operation_id: str, failure_code: str):
    """Native format adapter for the shared retry/compiler."""
    from component_runtime import ComponentRequest, digest
    from .contract import RETRYABLE_INFRASTRUCTURE_FAILURES

    if failure_code not in RETRYABLE_INFRASTRUCTURE_FAILURES or not operation_id:
        raise ValueError("MD retry requires an allowlisted infrastructure failure")
    original = runtime.request(component_id)
    payload = original.payload
    if (
        original.stage != "md_replica"
        or original.parent_job_id != runtime.root_job_id
        or payload.get("model_id") != "molecular_dynamics"
        or payload.get("mode") != "replica"
    ):
        raise ValueError("MD replica retry requires its original native component request")
    params = dict(payload["params"])
    config = json.loads(Path(params["md_job_config"]).read_bytes())
    expected_seed = replica_seed(int(config["random_seed"]), int(params["md_replica_index"]))
    if (
        canonical_digest(config) != params.get("md_execution_plan_sha256")
        or params.get("md_replica_seed") not in {expected_seed, int(config["random_seed"]) + int(params["md_replica_index"])}
        or params.get("md_replica_count") != config["replicas"]
        or params.get("md_engine") != config["engine"]
    ):
        raise ValueError("retained MD retry configuration or replica identity changed")
    for key in (
        "md_resume_checkpoint",
        "md_resume_checkpoint_sha256",
        "md_resume_output_dir",
        "md_resume_segment_id",
    ):
        params.pop(key, None)
    params["md_attempt"] = int(params.get("md_attempt", 0)) + 1
    payload["params"] = params
    replacement = ComponentRequest.capture(
        parent_job_id=original.parent_job_id,
        stage=original.stage,
        child_key="retry:" + digest([component_id, operation_id]),
        payload=payload,
        required=original.required,
    )
    ids = runtime.group_children(f"{runtime.root_job_id}:md_replica")
    prior = runtime.retry_status(operation_id)
    expected_id = replacement.component_id if prior else component_id
    if expected_id not in ids:
        raise ValueError("retry component is not in the current required replica set")
    children = []
    for identity in ids:
        request = replacement if identity == expected_id else runtime.request(identity)
        child_params = request.payload["params"]
        children.append(
            dict(
                id=request.component_id,
                name=request.payload.get("name", ""),
                replica_index=child_params["md_replica_index"],
                replica_seed=child_params["md_replica_seed"],
                attempt=child_params.get("md_attempt", 0),
                status="queued",
                **(
                    {"window_id": child_params["md_window_id"], "replicate_index": child_params["md_replicate_index"]}
                    if "md_window_id" in child_params
                    else {}
                ),
            )
        )
    children.sort(key=lambda row: row["replica_index"])
    count = int(params["md_replica_count"])
    if [row["replica_index"] for row in children] != list(range(count)):
        raise ValueError("retry requires the complete original replica roster")
    receipt = dict(
        schema="bms.md.replica-spawn.v1",
        parent_job_id=runtime.root_job_id,
        engine=params["md_engine"],
        replica_count=count,
        children=children,
    )
    return replacement, receipt


def main() -> None:
    parser = argparse.ArgumentParser(description="Create durable BMS MD replica child jobs")
    parser.add_argument("--parent-job-id", required=True)
    parser.add_argument("--parent-name", required=True)
    parser.add_argument("--normalized-config", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--preparation-bundle", type=Path, required=True)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--output", type=Path, default=Path("spawn_md_replicas.json"))
    args = parser.parse_args()

    result = spawn_replicas(
        parent_job_id=args.parent_job_id,
        parent_name=args.parent_name,
        normalized_config=args.normalized_config,
        metadata_path=args.metadata,
        preparation_bundle=args.preparation_bundle,
        api_url=args.api_url,
    )
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
