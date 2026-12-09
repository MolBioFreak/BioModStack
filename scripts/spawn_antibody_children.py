#!/usr/bin/env python3
"""
Spawn child validation jobs for antibody designs.
Called by parent Nextflow job after FAMPNN completes.

Each child job enters the GPU orchestrator queue and gets
bin-packed across available GPUs for parallel processing.

Batching Strategy:
- Uses seqs_per_validation_job ratio to determine how many sequences per validation job
- Higher ratio = fewer validation jobs, fewer model loads
- Lower ratio = more parallelism, more model loads

Supports RESUME: If children already exist and completed, reuses them
instead of spawning new ones.
"""
import argparse
import requests
import json
import os
import sys
from pathlib import Path
from math import ceil
DEFAULT_API_URL = os.environ.get("API_BASE_URL", "http://localhost:8000")

from child_job_utils import (
    component_runtime_enabled,
    submit_child_job,
    apply_child_resume_params,
    child_status_kind,
    fetch_children_status,
    find_existing_child,
    preferred_child_gpu,
)


import re
from collections import defaultdict


def _child_display_name(display_prefix: str, stage_label: str, index: int, total: int) -> str:
    prefix = (display_prefix or "").strip() or "Antibody"
    if total > 1:
        return f"{prefix} · {stage_label} {index + 1}/{total}"
    return f"{prefix} · {stage_label}"


def _coerce_bool(value, default=False):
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


def _coerce_optional_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return None


def _normalize_runtime_overrides(
    extra_params: dict,
    *,
    runtime_backend: str = None,
    use_colabfold_cuda=None,
    cf_model_overrides: dict = None,
) -> dict:
    """Preserve explicit runtime_backend / use_colabfold_cuda* overrides without forcing defaults."""
    normalized = dict(extra_params)

    # Clean empty/null values serialized from unset parent Nextflow params, and coerce explicit booleans.
    if "runtime_backend" in normalized:
        raw_backend = normalized.get("runtime_backend")
        text_backend = str(raw_backend).strip().lower() if raw_backend is not None else ""
        if text_backend:
            normalized["runtime_backend"] = text_backend
        else:
            normalized.pop("runtime_backend", None)

    for key in list(normalized.keys()):
        if key == "use_colabfold_cuda" or key.startswith("use_colabfold_cuda_"):
            parsed = _coerce_optional_bool(normalized.get(key))
            if parsed is None:
                normalized.pop(key, None)
            else:
                normalized[key] = parsed
        elif key in {"colabfold_cuda_container_path", "colabfold_cuda_weights"}:
            raw_val = normalized.get(key)
            if raw_val is None or not str(raw_val).strip():
                normalized.pop(key, None)

    # Apply explicit CLI / caller overrides if supplied.
    if runtime_backend is not None and str(runtime_backend).strip():
        normalized["runtime_backend"] = str(runtime_backend).strip().lower()
    parsed_cf = _coerce_optional_bool(use_colabfold_cuda)
    if parsed_cf is not None:
        normalized["use_colabfold_cuda"] = parsed_cf
    if isinstance(cf_model_overrides, dict):
        for raw_key, raw_val in cf_model_overrides.items():
            parsed_flag = _coerce_optional_bool(raw_val)
            if parsed_flag is None:
                continue
            key_str = str(raw_key).strip()
            if not key_str:
                continue
            flag_key = key_str if key_str.startswith("use_colabfold_cuda_") else f"use_colabfold_cuda_{key_str}"
            normalized[flag_key] = parsed_flag

    return normalized


def _coerce_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_protenix_msa_backend(value):
    backend = str(value).strip().lower() if value is not None else ""
    if backend in {"auto", "local", "colabfold_api"}:
        return backend
    return "auto"


def _effective_validation_batch_size(requested_size: int, extra_params: dict, validator: str) -> tuple[int, str | None]:
    size = max(1, _coerce_int(requested_size, 10))
    if validator != "protenix" or not _coerce_bool(extra_params.get("protenix_use_msa", True), default=True):
        return size, None

    backend = _normalize_protenix_msa_backend(extra_params.get("protenix_msa_backend"))
    cap_key = "protenix_local_msa_max_seqs_per_validation_job" if backend == "local" else "protenix_msa_max_seqs_per_validation_job"
    cap = max(1, _coerce_int(extra_params.get(cap_key, 1), 1))
    effective = min(size, cap)
    if effective < size:
        return effective, f"[SPAWN] Protenix MSA batching override: {size} -> {effective} seqs/job ({backend} backend)"
    return effective, None


def _normalize_pinned_gpus(raw_value):
    if raw_value in (None, "", []):
        return None
    if isinstance(raw_value, list):
        values = raw_value
    else:
        text = str(raw_value).strip()
        if not text:
            return None
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        values = [part.strip() for part in text.split(",") if part.strip()]
    normalized = []
    for value in values:
        try:
            normalized.append(int(value))
        except (TypeError, ValueError):
            continue
    return normalized or None


def check_existing_children(parent_job_id: str, stage: str, api_url: str, batch_name: str = None):
    """
    Check if completed children already exist for this parent job and stage.
    
    Args:
        parent_job_id: Parent job ID
        stage: Child stage filter (e.g., 'structure_validation')
        api_url: API base URL
        batch_name: Optional batch name to search by (for resume scenarios)
    
    Returns:
        tuple: (bool all_done, list completed_children, dict child_status)
    """
    try:
        data = fetch_children_status(parent_job_id, stage, api_url=api_url, batch_name=batch_name)
        all_done = data.get("all_done", False)
        completed_children = data.get("children", [])
        
        return all_done, completed_children, data
        
    except Exception as e:
        if component_runtime_enabled():
            raise
        print(f"[SPAWN] Warning: Failed to check existing children: {e}", file=sys.stderr)
        return False, [], {}


def extract_sequence_from_pdb(pdb_path: Path) -> str:
    """Extract amino acid sequence from PDB file."""
    aa_codes = {
        'ALA': 'A', 'ARG': 'R', 'ASN': 'N', 'ASP': 'D', 'CYS': 'C',
        'GLN': 'Q', 'GLU': 'E', 'GLY': 'G', 'HIS': 'H', 'ILE': 'I',
        'LEU': 'L', 'LYS': 'K', 'MET': 'M', 'PHE': 'F', 'PRO': 'P',
        'SER': 'S', 'THR': 'T', 'TRP': 'W', 'TYR': 'Y', 'VAL': 'V'
    }
    
    sequence = []
    seen_residues = set()
    
    with open(pdb_path) as f:
        for line in f:
            if line.startswith('ATOM') and line[12:16].strip() == 'CA':
                res_name = line[17:20].strip()
                res_num = line[22:26].strip()
                chain = line[21]
                key = f"{chain}_{res_num}"
                
                if key not in seen_residues and res_name in aa_codes:
                    seen_residues.add(key)
                    sequence.append(aa_codes[res_name])
    
    return ''.join(sequence) if sequence else "AAAA"


def spawn_children(
    parent_job_id: str,
    pdb_dir: str,
    batch_name: str,
    display_prefix: str = "",
    msa_path: str = None,
    params_json: str = None,
    seqs_per_validation_job: int = 10,
    api_url: str = DEFAULT_API_URL,
    runtime_backend: str = None,
    use_colabfold_cuda=None,
    cf_model_overrides: dict = None,
):
    """
    Create child validation jobs grouped by seqs_per_boltz_job ratio.
    
    Instead of one job per backbone, we batch sequences to reduce
    Boltz model load/unload cycles.
    
    Args:
        seqs_per_validation_job: Number of sequences per validation child job.
            1 = no batching (one job per sequence)
            10 = 10 sequences per job
            500 = heavy batching
    """
    pdbs = sorted(Path(pdb_dir).glob("*.pdb"))
    
    if not pdbs:
        print(f"[SPAWN] No PDB files found in {pdb_dir}", file=sys.stderr)
        return
    
    # Parse quality settings passed from parent workflow
    extra_params = {}
    if params_json:
        try:
            parsed_json = json.loads(params_json)
            if isinstance(parsed_json, dict):
                extra_params = parsed_json
            print(f"[SPAWN] Forwarding {len(extra_params)} params from parent workflow")
        except json.JSONDecodeError as e:
            print(f"[SPAWN] Warning: Failed to parse params_json: {e}", file=sys.stderr)

    extra_params = _normalize_runtime_overrides(
        extra_params,
        runtime_backend=runtime_backend,
        use_colabfold_cuda=use_colabfold_cuda,
        cf_model_overrides=cf_model_overrides,
    )

    pinned_gpus = _normalize_pinned_gpus(extra_params.get("pinned_gpus"))
    if pinned_gpus is not None:
        extra_params["pinned_gpus"] = pinned_gpus
    raw_pinned_gpu = extra_params.get("pinned_gpu")
    pinned_gpu = None
    if raw_pinned_gpu not in (None, ""):
        try:
            pinned_gpu = int(raw_pinned_gpu)
        except (TypeError, ValueError):
            pinned_gpu = None
    if pinned_gpu is None and pinned_gpus and len(pinned_gpus) == 1:
        pinned_gpu = pinned_gpus[0]
    
    # Calculate number of jobs based on ratio
    total_seqs = len(pdbs)
    structure_validator = str(extra_params.get("structure_validator", "boltz2")).strip().lower()
    if structure_validator == "protenix_v2":
        structure_validator = "protenix"
    elif structure_validator in {"opendde_v2", "opendde_v2_co"}:
        structure_validator = "opendde"
    elif structure_validator == "boltz":
        structure_validator = "boltz2"
    if structure_validator not in {"boltz2", "protenix", "esmfold2", "opendde"}:
        structure_validator = "boltz2"
    effective_batch_size, batch_override_message = _effective_validation_batch_size(
        seqs_per_validation_job,
        extra_params,
        structure_validator,
    )
    if batch_override_message:
        print(batch_override_message)
    num_jobs = max(1, ceil(total_seqs / effective_batch_size))
    chunk_size = ceil(total_seqs / num_jobs)
    child_stage = "structure_validation"
    validator_label = {
        "opendde": "OpenDDE",
        "protenix": "Protenix",
        "esmfold2": "ESMFold2",
        "boltz2": "Boltz",
    }[structure_validator]
    
    # =========================================================================
    # RESUME CHECK: See if children already exist and completed
    # If so, skip spawning and return early
    # Pass batch_name to find children from original run if this is a resume
    # =========================================================================
    all_done, existing_children, child_status = check_existing_children(
        parent_job_id, child_stage, api_url, batch_name=batch_name
    )
    existing_count = child_status.get("total", len(existing_children))
    if existing_count > 0:
        print(f"[SPAWN] Found {existing_count} existing {validator_label} validation children for parent {parent_job_id}")
        print(
            f"[SPAWN] Existing: "
            f"{child_status.get('completed', 0)} completed, "
            f"{child_status.get('running', 0)} running, "
            f"{child_status.get('pending', 0)} pending, "
            f"{child_status.get('failed', 0)} failed, "
            f"{child_status.get('cancelled', 0)} cancelled"
        )
    
    # =========================================================================
    # No existing children or all failed - proceed with fresh spawn
    # =========================================================================
    print(f"[SPAWN] {total_seqs} sequences → {num_jobs} {validator_label} validation jobs ({effective_batch_size} seqs/job ratio)")
    
    child_ids = []
    created = 0
    failed = 0
    reused = 0
    resumed = 0
    
    for job_idx in range(num_jobs):
        try:
            # Get this job's chunk of PDBs
            start_idx = job_idx * chunk_size
            end_idx = min((job_idx + 1) * chunk_size, total_seqs)
            chunk_pdbs = pdbs[start_idx:end_idx]
            child_name = _child_display_name(display_prefix, validator_label, job_idx, num_jobs)
            existing_child = find_existing_child(
                child_status,
                child_name=child_name,
                batch_index=job_idx,
            )
            existing_kind = child_status_kind(existing_child)

            if existing_kind == "completed" and not component_runtime_enabled():
                child_ids.append(existing_child["job_id"])
                reused += 1
                print(f"[SPAWN] RESUME: Reusing completed child {child_name}")
                continue

            if existing_kind == "active" and not component_runtime_enabled():
                child_ids.append(existing_child["job_id"])
                reused += 1
                print(f"[SPAWN] RESUME: Child still active, leaving in place: {child_name}")
                continue
            
            if not chunk_pdbs:
                continue
            
            # Prepare payload for batch job
            pdb_paths = [str(p.absolute()) for p in chunk_pdbs]
            
            # Calculate sequence length for VRAM estimation
            # NOTE: Use SINGLE sequence length, NOT total. Boltz processes one at a time.
            # VRAM is dictated by the largest single sequence, not the sum.
            example_pdb = chunk_pdbs[0]
            sequence = extract_sequence_from_pdb(example_pdb)
            seq_length = len(sequence)
            
            job_data = {
                "name": child_name,
                "model_id": "antibody_child",
                "mode": "validation_batch",
                "params": {
                    "pdb_paths": ",".join(pdb_paths),
                    "msa_path": msa_path or "",
                    "batch_index": job_idx,
                    "design_count": len(chunk_pdbs),
                    "rfd_mode": "antibody_child",
                    # Merge all quality settings from parent
                    **extra_params,
                    "structure_validator": structure_validator,
                },
                "batch_id": parent_job_id,
                "batch_name": batch_name,
                "parent_job_id": parent_job_id,
                "child_stage": child_stage,
                "sequence_length": seq_length,  # Single sequence, not multiplied!
            }
            effective_pinned_gpu = preferred_child_gpu(None if component_runtime_enabled() else existing_child, pinned_gpu)
            if effective_pinned_gpu is not None:
                job_data["pinned_gpu"] = effective_pinned_gpu
            if existing_kind == "failed" and not component_runtime_enabled():
                job_data["params"] = apply_child_resume_params(job_data["params"], existing_child)
                resumed += 1
                print(f"[SPAWN] RESUME: Relaunching failed child with Nextflow resume: {child_name}")

            
            if component_runtime_enabled():
                job_id = submit_child_job(
                    job_data, parent_job_id=parent_job_id,
                    stage=job_data["child_stage"], child_key=str(job_idx), required=False,
                )
                child_ids.append(job_id)
                created += 1
                print(f"[SPAWN] Created {validator_label} batch {job_idx} ({len(chunk_pdbs)} seqs): {job_id}")
                continue

            resp = requests.post(
                f"{api_url}/api/jobs",
                json=job_data,
                timeout=10
            )
            
            if resp.ok:
                job_id = resp.json().get("id", "unknown")
                print(f"[SPAWN] Created {validator_label} batch {job_idx} ({len(chunk_pdbs)} seqs): {job_id}")
                child_ids.append(job_id)
                created += 1
            else:
                print(f"[SPAWN] Failed to create batch {job_idx}: {resp.status_code} {resp.text}", file=sys.stderr)
                failed += 1
                
        except Exception as e:
            if component_runtime_enabled():
                raise
            print(f"[SPAWN] Error creating batch {job_idx}: {e}", file=sys.stderr)
            failed += 1
    
    print(
        f"[SPAWN] Complete: {created} {validator_label} batches created, "
        f"{reused} reused, {resumed} resumed, {failed} failed"
    )
    
    if failed > 0:
        sys.exit(1)
    return {"parent_job_id": parent_job_id, "children": [{"id": value} for value in child_ids],
            "spawned_jobs": created, "reused_jobs": reused, "status": "complete", "error": None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Spawn antibody child validation jobs")
    parser.add_argument("--parent_job_id", required=True, help="Parent job ID")
    parser.add_argument("--pdb_dir", required=True, help="Directory with FAMPNN PDB outputs")
    parser.add_argument("--batch_name", required=True, help="Batch name for dashboard")
    parser.add_argument("--display_prefix", default="", help="Human-readable prefix for child job names")
    parser.add_argument("--msa_path", default="", help="Path to shared MSA file")
    parser.add_argument("--params_json", default="", help="JSON string with quality settings from parent")
    parser.add_argument("--seqs_per_validation_job", type=int, default=None, help="Sequences per validation job (1=no batch, higher=more batch)")
    parser.add_argument("--seqs_per_boltz_job", type=int, default=None, help="Legacy alias for sequences per validation job")
    parser.add_argument("--runtime_backend", default=None, help="Explicit runtime backend override from parent (e.g., pytorch or colabfold_cuda)")
    parser.add_argument("--use_colabfold_cuda", default=None, help="Explicit use_colabfold_cuda override from parent (true/false)")
    parser.add_argument("--use_colabfold_cuda_boltz2", default=None, help="Explicit per-model boltz2 colabfold_cuda override (true/false)")
    parser.add_argument("--use_colabfold_cuda_protenix", default=None, help="Explicit per-model protenix colabfold_cuda override (true/false)")
    parser.add_argument("--use_colabfold_cuda_opendde", default=None, help="Explicit per-model opendde colabfold_cuda override (true/false)")
    parser.add_argument("--use_colabfold_cuda_esmfold2", default=None, help="Explicit per-model esmfold2 colabfold_cuda override (true/false)")
    parser.add_argument("--output", default="spawn_result.json", help="Exact child-set receipt")
    parser.add_argument("--api_url", default=DEFAULT_API_URL, help="API URL")
    
    args = parser.parse_args()
    cf_overrides = {
        key: val
        for key, val in (
            ("use_colabfold_cuda_boltz2", args.use_colabfold_cuda_boltz2),
            ("use_colabfold_cuda_protenix", args.use_colabfold_cuda_protenix),
            ("use_colabfold_cuda_opendde", args.use_colabfold_cuda_opendde),
            ("use_colabfold_cuda_esmfold2", args.use_colabfold_cuda_esmfold2),
        )
        if val is not None
    }
    
    result = spawn_children(
        parent_job_id=args.parent_job_id,
        pdb_dir=args.pdb_dir,
        batch_name=args.batch_name,
        display_prefix=args.display_prefix,
        msa_path=args.msa_path,
        params_json=args.params_json if args.params_json else None,
        seqs_per_validation_job=args.seqs_per_validation_job or args.seqs_per_boltz_job or 10,
        api_url=args.api_url,
        runtime_backend=args.runtime_backend,
        use_colabfold_cuda=args.use_colabfold_cuda,
        cf_model_overrides=cf_overrides or None,
    )
    Path(args.output).write_text(json.dumps(result, indent=2))
