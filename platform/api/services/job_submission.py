"""Canonical Job submission: admission, launch-context binding and selected child batches."""

from services.job_requests import ResubmitJobRequest, _normalize_antibody_job_params, _normalize_antibody_runtime_paths, _normalize_nanopore_runtime_paths, _normalize_structure_geometry_params, _normalize_structure_prediction_pred_method, _normalize_structure_runtime_paths, _should_normalize_antibody_job_params
from services import ont_ngs_contract

from typing import Optional
from services.job_requests import _dedupe_preserve_order

from fastapi import HTTPException, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from typing import List, Dict, Any, Callable, Mapping, NoReturn, Literal, cast
from dataclasses import dataclass
from copy import deepcopy
import asyncio
import uuid
import os
import hashlib
import logging
import json
import re
from datetime import datetime
from pathlib import Path
from pydantic import BaseModel
from jsonschema.exceptions import SchemaError
from antibody_pipeline_contract import (
    is_antibody_pipeline_mode,
    normalize_antibody_artifact_class,
    normalize_antibody_pipeline_contract_version,
)
from database import current_launch_context_id, Job, ExecutionTarget
from experiment_models import ExperimentRunAttempt
from services.job_stage_progress import project_execution_stages
from paths import get_data_root, get_allowed_roots, get_inputs_dir, get_results_dir, resolve_allowed_path
from runtime_policy import workflow_launch_block_detail, workflow_launches_allowed
from schemas import JobCreate, JobResponse, JobStatus
from services import alignment_access, ont_submission_trust
from services.md.chemistry_catalog import ChemistryCatalogError, ChemistryProfileSelectionError
from services.md.feature_gate import require_molecular_dynamics_feature
from services.md.launch_contract import MDLaunchError, materialize_md_job_spec
from services.md.results import expected_analysis_implementation_sha256
from services.md.state import MdStateError, create_md_run, create_replica_attempt
from services.nextflow import normalize_plr_input_pdb_path, normalize_plr_structure_validators
def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
from services.global_experiments.launch_contexts import (
    LaunchContextError,
    claim_launch_context,
    consume_launch_context,
    publish_launch_context_binding,
    release_launch_context_claim,
    resolve_launch_context,
    resolve_launch_context_for_display,
    validate_bound_job,
    validate_bound_job_request,
)
from model_registry import get_registry
from services.ligandmpnn_design import MODES as LIGANDMPNN_DESIGN_MODES
from services.job_requests import (
    ApprovedExecutionPlan,
    _coerce_nonempty_text,
    _coerce_positive_int,
    _execution_plan_preview,
    _is_antibody_launch,
    _normalize_boltz_cp_params_for_validation,
    _normalize_stage_family,
    _raise_md_launch_http_error,
    _resolve_md_input_path_for_runtime,
    _to_bool,
    normalize_job_request,
)
from services.job_readback import (
    _public_job_output_dir,
    _public_job_params,
    _serialized_saved_review_filter_sets,
)
from services.bindcraft2_launch import _bc2_prepared_action_output
from services.binder_continuation import (
    _awaiting_stage_to_resume_hint,
    _build_selected_loop_scope,
    _derive_job_stage_tags,
    _mutagenesis_variant_job_params,
)

logger = logging.getLogger(__name__)


DEFAULT_FAMPNN_CHECKPOINT = "fampnn_0_0.pt"


_NON_PROTEIN_COMPUTE_MODEL_IDS = frozenset({
    "nanopore",
    "family_msa_nucleic",
    "family_msa_protein",
    "molecular_dynamics",
})
_NON_PROTEIN_COMPUTE_PREFIXES = (
    "ont",
    "ngs",
    "dorado",
    "epi2me",
    "nextflow_ngs",
    "nanopore",
    "minknow",
    "family_msa",
)
_NON_PROTEIN_COMPUTE_CATEGORIES = frozenset({
    "alignment",
    "sequence_analysis",
    "molecular_dynamics",
})


def is_protein_compute_model(model_id: str | None) -> bool:
    """Return True when model_id launches a protein compute workflow."""
    normalized = str(model_id or "").strip().lower()
    if not normalized:
        return False
    if normalized in _NON_PROTEIN_COMPUTE_MODEL_IDS or normalized.startswith(_NON_PROTEIN_COMPUTE_PREFIXES):
        return False
    try:
        model = get_registry().get_model(normalized)
        category = str(getattr(model, "category", "") or "").strip().lower()
        if category in _NON_PROTEIN_COMPUTE_CATEGORIES:
            return False
    except Exception:
        pass
    return True


def require_protein_compute_feature(model_id: str | None) -> None:
    """Block protein compute job submissions when BMS_FEATURE_PROTEIN_COMPUTE is disabled."""
    if not is_protein_compute_model(model_id):
        return
    from biomodstack_runtime_profile import install_feature_enabled

    if not install_feature_enabled("protein_compute"):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "PROTEIN_COMPUTE_DISABLED",
                "message": "Protein compute module is disabled for this installation.",
                "model_id": str(model_id or "").strip(),
            },
        )


def _raise_if_workflow_launches_disabled(action: str) -> None:
    if workflow_launches_allowed():
        return
    raise HTTPException(status_code=409, detail=workflow_launch_block_detail(action))


_MD_OUTPUT_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


_MD_SHA256 = re.compile(r"^[0-9a-f]{64}$")


_MD_ANALYSIS_SIF_SHA256 = "f9ecfc7067744c2e11ab3d4546377bb62a3fcf6b76c8083bb2a550352d49e3b5"


_MD_TERMINAL_STATES = {"completed", "failed", "cancelled"}


def _md_output_path_forbidden() -> MDLaunchError:
    return MDLaunchError(
        "MD_OUTPUT_PATH_FORBIDDEN",
        "The molecular-dynamics output path is not permitted.",
        status_code=403,
    )


def _prepare_md_output_dir(job_name: str, timestamp: str, preallocated_job_id: str | None = None) -> tuple[Path, bool]:
    """Create one contained MD output directory and report whether this call owns it."""

    safe_name = str(job_name or "").strip()
    if not _MD_OUTPUT_SLUG.fullmatch(safe_name):
        raise _md_output_path_forbidden()

    try:
        results_root = get_results_dir().expanduser().resolve()
        # Typed internal replays have a deterministic identity.  Their result
        # root must be a direct, canonical child of Development's results root.
        output_path = results_root / (preallocated_job_id or f"{safe_name}_{timestamp}")
        resolved_output = output_path.resolve()
        if output_path.is_symlink() or not resolved_output.is_relative_to(results_root):
            raise _md_output_path_forbidden()
        try:
            output_path.mkdir(parents=True, exist_ok=False)
            created = True
        except FileExistsError:
            if output_path.is_symlink() or not output_path.is_dir():
                raise _md_output_path_forbidden()
            if preallocated_job_id is not None:
                raise MDLaunchError(
                    "MD_OUTPUT_COLLISION",
                    "The deterministic MD re-orchestration output root already exists without a durable replay receipt",
                    status_code=409,
                )
            created = False
        resolved_output = output_path.resolve()
        if not resolved_output.is_relative_to(results_root):
            raise _md_output_path_forbidden()
        return resolved_output, created
    except MDLaunchError:
        raise
    except (OSError, ValueError) as exc:
        raise _md_output_path_forbidden() from exc


def _cleanup_call_owned_md_output(output_dir: Path, *, created: bool) -> None:
    """Remove only empty MD contract directories owned by this failed call."""

    if not created:
        return
    for candidate in (output_dir / "inputs", output_dir):
        try:
            candidate.rmdir()
        except (FileNotFoundError, OSError):
            pass


def _md_analysis_error(code: str, message: str, *, status_code: int = 422) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _md_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _md_analysis_gpu_requested(job_data: JobCreate) -> bool:
    if job_data.pinned_gpu is not None:
        return True
    params = job_data.params if isinstance(job_data.params, dict) else {}
    if params.get("gpu_id") not in (None, ""):
        return True
    pinned_gpus = params.get("pinned_gpus")
    return pinned_gpus not in (None, "", [])


def _md_contained_file(root: Path, raw_path: Any, *, code: str, label: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise _md_analysis_error(code, f"{label} is required")
    candidate = Path(raw_path).expanduser()
    if candidate.is_symlink():
        raise _md_analysis_error(code, f"{label} must not be a symbolic link", status_code=409)
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise _md_analysis_error(code, f"{label} is not contained by the MD parent", status_code=409) from exc
    if not resolved.is_file():
        raise _md_analysis_error(code, f"{label} is unavailable", status_code=409)
    return resolved


async def _validate_md_analysis_child(job_data: JobCreate, session: AsyncSession) -> tuple[str | None, str | None]:
    """Bind one internal CPU analysis attempt to immutable completed parent dynamics."""

    if job_data.child_stage != "md_analysis" or not job_data.parent_job_id:
        raise _md_analysis_error(
            "MD_ANALYSIS_PARENT_REQUIRED",
            "An analysis child requires an MD parent and child_stage=md_analysis.",
        )
    parent = await session.get(Job, job_data.parent_job_id)
    if parent is None:
        raise _md_analysis_error("MD_ANALYSIS_PARENT_NOT_FOUND", "The MD analysis parent does not exist.", status_code=404)
    if parent.model_id != "molecular_dynamics" or parent.mode != "simulate":
        raise _md_analysis_error("MD_ANALYSIS_PARENT_INVALID", "The analysis parent is not an MD coordinator.")
    if str(parent.status or "").strip().lower() in _MD_TERMINAL_STATES:
        raise _md_analysis_error("MD_ANALYSIS_PARENT_TERMINAL", "The MD analysis parent is already terminal.", status_code=409)
    if not parent.output_dir:
        raise _md_analysis_error("MD_ANALYSIS_PARENT_INVALID", "The MD analysis parent has no result root.", status_code=409)

    from services.storage_paths import resolve_storage_path
    parent_root = resolve_storage_path(parent.output_dir).resolve()
    work_item_path = _md_contained_file(
        parent_root,
        job_data.params.get("md_analysis_work_item"),
        code="MD_ANALYSIS_WORK_ITEM_INVALID",
        label="The MD analysis work item",
    )
    try:
        work_item = json.loads(work_item_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _md_analysis_error("MD_ANALYSIS_WORK_ITEM_INVALID", "The MD analysis work item is invalid.") from exc
    if not isinstance(work_item, dict) or work_item.get("schema") != "bms.md.analysis-work-item.v1":
        raise _md_analysis_error("MD_ANALYSIS_WORK_ITEM_INVALID", "The MD analysis work item schema is invalid.")
    replica_index = work_item.get("replica_index")
    if isinstance(replica_index, bool) or not isinstance(replica_index, int) or replica_index < 0:
        raise _md_analysis_error("MD_ANALYSIS_WORK_ITEM_INVALID", "The MD analysis replica index is invalid.")
    if work_item.get("job_id") != parent.id:
        raise _md_analysis_error("MD_ANALYSIS_PARENT_MISMATCH", "The analysis work item belongs to another MD parent.")

    aggregate_path = parent_root / "manifest.json"
    try:
        aggregate = json.loads(aggregate_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _md_analysis_error("MD_ANALYSIS_REPLICAS_INCOMPLETE", "The completed MD aggregate manifest is unavailable.", status_code=409) from exc
    aggregate_replicas = aggregate.get("replicas") if isinstance(aggregate, dict) else None
    if (
        not isinstance(aggregate, dict)
        or aggregate.get("schema") != "bms.md.aggregate.v1"
        or aggregate.get("status") != "completed"
        or aggregate.get("job_id") != parent.id
        or not isinstance(aggregate_replicas, list)
        or not any(isinstance(item, dict) and item.get("replica_index") == replica_index for item in aggregate_replicas)
    ):
        raise _md_analysis_error("MD_ANALYSIS_REPLICAS_INCOMPLETE", "The MD replica aggregate is not complete.", status_code=409)

    expected_manifest = (parent_root / "replicas" / f"replica_{replica_index}" / "manifest.json").resolve()
    replica_manifest = _md_contained_file(
        parent_root,
        work_item.get("manifest"),
        code="MD_ANALYSIS_REPLICA_INVALID",
        label="The MD replica manifest",
    )
    if replica_manifest != expected_manifest:
        raise _md_analysis_error("MD_ANALYSIS_REPLICA_INVALID", "The MD replica manifest path is not canonical.", status_code=409)
    expected_sha256 = work_item.get("manifest_sha256")
    if not isinstance(expected_sha256, str) or not _MD_SHA256.fullmatch(expected_sha256) or _md_sha256(replica_manifest) != expected_sha256:
        raise _md_analysis_error("MD_ANALYSIS_REPLICA_CHECKSUM_MISMATCH", "The MD replica manifest checksum is invalid.", status_code=409)
    try:
        replica = json.loads(replica_manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _md_analysis_error("MD_ANALYSIS_REPLICA_INVALID", "The MD replica manifest is invalid.", status_code=409) from exc
    if (
        not isinstance(replica, dict)
        or replica.get("schema") != "bms.md.run.v1"
        or replica.get("status") != "completed"
        or replica.get("job_id") != parent.id
        or replica.get("replica_index") != replica_index
        or not isinstance(replica.get("artifacts"), dict)
        or not replica["artifacts"]
    ):
        raise _md_analysis_error("MD_ANALYSIS_REPLICA_INVALID", "The MD replica is not complete.", status_code=409)
    for artifact in replica["artifacts"].values():
        if not isinstance(artifact, dict):
            raise _md_analysis_error("MD_ANALYSIS_REPLICA_INVALID", "An MD replica artifact record is invalid.", status_code=409)
        artifact_path = _md_contained_file(
            replica_manifest.parent,
            str(replica_manifest.parent / str(artifact.get("path") or "")),
            code="MD_ANALYSIS_REPLICA_INVALID",
            label="An MD replica artifact",
        )
        artifact_bytes = artifact.get("bytes")
        artifact_sha256 = artifact.get("sha256")
        if (
            isinstance(artifact_bytes, bool)
            or not isinstance(artifact_bytes, int)
            or artifact_bytes < 0
            or not isinstance(artifact_sha256, str)
            or not _MD_SHA256.fullmatch(artifact_sha256)
            or artifact_path.stat().st_size != artifact_bytes
            or _md_sha256(artifact_path) != artifact_sha256
        ):
            raise _md_analysis_error("MD_ANALYSIS_REPLICA_CHECKSUM_MISMATCH", "An MD replica artifact checksum is invalid.", status_code=409)

    runtime_sha256 = job_data.params.get("md_analysis_sif_sha256")
    if runtime_sha256 != _MD_ANALYSIS_SIF_SHA256:
        raise _md_analysis_error("MD_ANALYSIS_RUNTIME_INVALID", "The qualified MD analysis runtime identity is required.")
    job_data.params.update(
        {
            "md_replica_index": replica_index,
            "md_replica_manifest": str(replica_manifest),
            "md_replica_manifest_sha256": expected_sha256,
            "md_aggregate_manifest_sha256": _md_sha256(aggregate_path),
            "md_analysis_implementation_sha256": expected_analysis_implementation_sha256(),
        }
    )
    return parent.nextflow_run_id, parent.remote_attempt_id


def _managed_resume_output_dir(value: Any) -> str | None:
    """Validate a resume destination without creating or relocating any data.

    Resume outputs belong below this deployment's results root. Input/weight
    roots being readable does not authorize writing workflow outputs into them.
    """
    if value is None:
        return None
    def refuse(code: str, message: str) -> NoReturn:
        raise HTTPException(status_code=422, detail={"code": code, "message": message})
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        refuse("RESUME_SOURCE_INVALID", "resume_source_dir must name an existing managed result directory.")
    try:
        from services.storage_paths import is_relative_storage_path, resolve_storage_path
        path = Path(value).expanduser()
        root = get_results_dir().resolve()
        if ".." in path.parts:
            refuse("RESUME_SOURCE_INVALID", "resume_source_dir must be a managed result path without traversal.")
        if not path.is_absolute():
            if not is_relative_storage_path(value):
                refuse("RESUME_SOURCE_INVALID", "resume_source_dir must be an absolute or portable managed result path without traversal.")
            path = resolve_storage_path(value)
        if any(part.is_symlink() for part in (path, *path.parents)):
            refuse("RESUME_SOURCE_SYMLINK", "resume_source_dir must not traverse a symlink.")
        resolved = path.resolve()
        if resolved == root or not resolved.is_relative_to(root):
            refuse("RESUME_SOURCE_OUTSIDE_MANAGED_STORAGE",
                   "resume_source_dir is outside this deployment's managed results; select a current retained job to resume.")
        if not resolved.is_dir():
            refuse("RESUME_SOURCE_UNAVAILABLE", "The managed resume result directory is missing or is not a directory.")
        return str(resolved)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail={"code": "RESUME_SOURCE_UNAVAILABLE",
            "message": "The managed resume result directory cannot be inspected."}) from exc


def _child_job_has_reusable_outputs(job: Any) -> bool:
    child_stage = (_coerce_nonempty_text(getattr(job, "child_stage", None)) or "").strip().lower()
    if child_stage not in {"maturation", "backbone_refine"}:
        return True

    output_dir = _coerce_nonempty_text(getattr(job, "output_dir", None))
    if not output_dir:
        return False

    from services.storage_paths import resolve_storage_path
    output_path = resolve_storage_path(output_dir)
    if not output_path.exists():
        return False

    try:
        for pdb_path in output_path.rglob("*.pdb"):
            name = pdb_path.name
            if "ppiflow" not in name.lower():
                continue
            if name.endswith("_enriched_complex.pdb"):
                continue
            return True
    except OSError as exc:
        logger.warning("Failed to inspect child output dir %s for reusable outputs: %s", output_path, exc)
        return False

    return False


def _job_uses_child_batches(model_id: str, mode: str, params: dict) -> bool:
    if not isinstance(params, dict):
        return False

    parallel_mode = _coerce_nonempty_text(params.get("parallel_mode"))
    if parallel_mode and parallel_mode.lower() == "full_orchestrator":
        return True

    if is_antibody_pipeline_mode(mode):
        return True


    if model_id == "boltzgen" and bool(params.get("boltzgen_parallel_mode")):
        return True

    return False


def _ensure_job_resume_identity(
    *,
    job_name: str,
    job_id: str,
    model_id: str,
    mode: str,
    params: dict,
) -> dict:
    normalized = dict(params or {})
    normalized.setdefault("job_name", job_name)

    if not _job_uses_child_batches(model_id, mode, normalized):
        return normalized

    root_job_id = _coerce_nonempty_text(normalized.get("resume_root_job_id")) or job_id
    normalized["resume_root_job_id"] = root_job_id

    if not _coerce_nonempty_text(normalized.get("batch_name")):
        batch_prefix = _coerce_nonempty_text(normalized.get("job_name")) or job_name or "job"
        normalized["batch_name"] = f"{batch_prefix}_{root_job_id}"

    return normalized


def _supports_colabfold_api_single_job(model_id: str, mode: str) -> bool:
    normalized_model = str(model_id or "").strip().lower()
    normalized_mode = str(mode or "").strip().lower()

    if normalized_model == "boltz_cp_experimental":
        return normalized_mode == "design"

    return normalized_model in {"boltz2", "protenix", "opendde"} and normalized_mode in {"predict", "complex"}


def _default_msa_provider_for_job(model_id: str, mode: str) -> str:
    """Default supported structure jobs to the remote ColabFold service."""
    if _supports_colabfold_api_single_job(model_id, mode):
        return "colabfold_api"
    return ""


def _supports_api_msa_launch(model_id: str, mode: str, params: dict | None, execution_preview: dict | None = None) -> bool:
    if _supports_colabfold_api_single_job(model_id, mode):
        return True
    normalized_model = str(model_id or '').strip().lower()
    normalized_mode = str(mode or '').strip().lower()
    if normalized_model == 'esmfold2' and normalized_mode in {'predict', 'complex'}:
        return True
    if execution_preview is not None:
        from services.model_msa_handoff import generated_msa_service_supported
        plan_services = ((execution_preview.get('plan') or {}).get('metadata') or {}).get('external_services') or []
        if any(generated_msa_service_supported(svc) for svc in plan_services):
            return True
    payload = params or {}
    if normalized_model == 'opendde' and normalized_mode == 'design_backbone':
        return True
    if (normalized_model == 'protein_modification_experimental'
            and normalized_mode == 'de_novo_design'
            and str(payload.get('pcad_backend') or payload.get('generator') or '').strip().lower() == 'opendde_co'):
        return True
    if (normalized_model == 'antibody_child'
            and normalized_mode in {'validation', 'validation_batch'}
            and str(payload.get('structure_validator') or '').strip().lower() in {'protenix', 'opendde', 'opendde_v2', 'opendde_v2_co'}):
        return True
    return False


def _validate_antibody_runtime_paths(model_id: str, params: dict) -> None:
    if not _is_antibody_launch(model_id, params) or not isinstance(params, dict):
        return

    # Skip target PDB validation for iteration/refinement jobs that bypass RFA
    skip_rfa = params.get("skip_rfantibody") or params.get("iteration_action") in ("ui_refinement",)
    target_pdb = str(params.get("target_pdb") or "").strip()
    if target_pdb and not skip_rfa and not Path(target_pdb).exists():
        raise HTTPException(
            status_code=422,
            detail=f"Target PDB not found: {target_pdb}",
        )

    framework_type = str(params.get("framework_type") or "").strip().lower()
    framework_pdb = str(params.get("framework_pdb") or "").strip()
    if framework_type == "custom":
        if not framework_pdb:
            raise HTTPException(
                status_code=422,
                detail="Custom framework selected, but no framework_pdb was provided.",
            )
        if not Path(framework_pdb).exists():
            raise HTTPException(
                status_code=422,
                detail=f"Custom framework PDB not found: {framework_pdb}",
            )
        try:
            chains = set()
            with Path(framework_pdb).open("r") as handle:
                for line in handle:
                    if line.startswith(("ATOM", "HETATM")):
                        chain = line[21:22].strip()
                        if chain:
                            chains.add(chain)
            if not ({"H", "L"} & chains):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Custom framework must be HLT-style with antibody chains labeled H or L. "
                        f"Found chains: {sorted(chains)} in {framework_pdb}"
                    ),
                )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Failed to validate framework PDB {framework_pdb}: {exc}",
            ) from exc


def _validate_fampnn_checkpoint_requirements(model_id: str, params: dict) -> None:
    if not isinstance(params, dict):
        return

    model_id_normalized = (model_id or "").strip().lower()
    runs_fampnn = _to_bool(params.get("seq_design_fampnn")) or model_id_normalized in {
        "template_antibody_denovo",
        "fampnn_child",
    }
    runs_maturation = (
        _to_bool(params.get("run_maturation"))
        or _to_bool(params.get("run_post_validation_maturation"))
        or _to_bool(params.get("run_post_boltz_maturation"))
    )
    needs_fampnn_checkpoint = (
        runs_fampnn
        or runs_maturation
    )
    if not needs_fampnn_checkpoint:
        return

    checkpoint = str(params.get("fampnn_checkpoint") or "").strip()
    checkpoint_path = str(params.get("fampnn_checkpoint_path") or "").strip()
    if checkpoint or checkpoint_path:
        return

    params["fampnn_checkpoint"] = DEFAULT_FAMPNN_CHECKPOINT


def _has_protenix_template_db(mmcif_dir: Path) -> bool:
    if not mmcif_dir.is_dir():
        return False
    patterns = ("*.cif", "*.mmcif", "*.cif.gz", "*.mmcif.gz")
    for pattern in patterns:
        try:
            next(mmcif_dir.rglob(pattern))
            return True
        except StopIteration:
            continue
    return False


def _resolve_protenix_weights_dir(params: dict) -> Path:
    protenix_weights_raw = (
        params.get("protenix_weights")
        or os.getenv("BMS_PROTENIX_WEIGHTS")
        or (
            Path(os.getenv("BMS_WEIGHTS", "")).expanduser() / "protenix"
            if os.getenv("BMS_WEIGHTS")
            else None
        )
    )
    return (
        Path(protenix_weights_raw).expanduser()
        if protenix_weights_raw
        else get_data_root() / "weights" / "protenix"
    )


def _validate_protenix_template_requirements(model_id: str, params: dict) -> None:
    if model_id != "protenix":
        return
    if not _to_bool(params.get("protenix_use_template", False)):
        return

    fixed_target_source_path = str(params.get("fixed_target_source_path") or "").strip()
    fixed_target_source_chains = str(params.get("fixed_target_source_chains") or "").strip()
    if fixed_target_source_path and fixed_target_source_chains:
        # Anchored/fixed-target Protenix runs extract a task-local template DB from the
        # supplied target structure, so they do not require the shared global mmCIF cache.
        return

    mmcif_dir = _resolve_protenix_weights_dir(params) / "mmcif"

    if _has_protenix_template_db(mmcif_dir):
        return

    raise HTTPException(
        status_code=422,
        detail={
            "validation_errors": [
                (
                    "Protenix template mode requires an mmCIF database, but none was found at "
                    f"{mmcif_dir}. Disable protenix_use_template or populate that directory "
                    "before submitting."
                )
            ]
        },
    )


def _validate_protenix_checkpoint_requirements(model_id: str, params: dict) -> None:
    model_normalized = (model_id or "").strip().lower()
    pred_method = str(params.get("pred_method", "")).strip().lower()
    structure_validator = str(params.get("structure_validator", "")).strip().lower()
    predictor = str(params.get("predictor", "")).strip().lower()
    uses_protenix = (
        model_normalized == "protenix"
        or pred_method == "protenix"
        or structure_validator == "protenix"
        or predictor == "protenix"
    )
    if not uses_protenix:
        return

    selected_model = str(params.get("protenix_model_weights") or "protenix-v2").strip()
    if selected_model != "protenix-v2":
        raise HTTPException(
            status_code=422,
            detail={
                "validation_errors": [
                    "Protenix is pinned to the V2 checkpoint; set protenix_model_weights to protenix-v2."
                ]
            },
        )

    checkpoint_path = _resolve_protenix_weights_dir(params) / "checkpoint" / "protenix-v2.pt"
    if checkpoint_path.exists():
        return

    raise HTTPException(
        status_code=422,
        detail={
            "validation_errors": [
                (
                    "Protenix v2 is required, but the shared checkpoint was not found at "
                    f"{checkpoint_path}. Stage protenix-v2.pt in the shared Protenix weights directory before submitting."
                )
            ]
        },
    )


_OPENDDE_CHECKPOINT_FILES = {
    "opendde_v2": "opendde_v2.pt",
    "opendde_v2_co": "opendde_v2_co.pt",
}


def _resolve_opendde_weights_dir(params: dict) -> Path:
    opendde_weights_raw = (
        params.get("opendde_weights")
        or os.getenv("BMS_OPENDDE_WEIGHTS")
        or (
            Path(os.getenv("BMS_WEIGHTS", "")).expanduser() / "opendde"
            if os.getenv("BMS_WEIGHTS")
            else None
        )
    )
    return (
        Path(opendde_weights_raw).expanduser()
        if opendde_weights_raw
        else get_data_root() / "weights" / "opendde"
    )


def _validate_opendde_checkpoint_requirements(
    model_id: str,
    params: dict,
    mode: str | None = None,
) -> None:
    params = params if isinstance(params, dict) else {}
    model_normalized = (model_id or "").strip().lower()
    mode_normalized = str(mode if mode is not None else params.get("mode") or "").strip().lower()
    pred_method = str(params.get("pred_method", "")).strip().lower()
    structure_validator = str(params.get("structure_validator", "")).strip().lower()
    predictor = str(params.get("predictor", "")).strip().lower()
    generator = str(params.get("generator", "")).strip().lower()
    pcad_backend = str(params.get("pcad_backend", "")).strip().lower()
    is_co_design = (
        (model_normalized == "opendde" and mode_normalized == "design_backbone")
        or (
            model_normalized == "protein_modification_experimental"
            and (generator == "opendde_co" or pcad_backend == "opendde_co")
        )
        or pcad_backend == "opendde_co"
    )
    uses_opendde = (
        model_normalized == "opendde"
        or pred_method == "opendde"
        or structure_validator == "opendde"
        or predictor == "opendde"
        or is_co_design
    )
    if not uses_opendde:
        return

    effective_params = dict(params)
    if is_co_design:
        raw_nested = effective_params.get("pcad_opendde_co_settings_json") or effective_params.get("opendde_co_settings")
        if isinstance(raw_nested, str) and raw_nested.strip():
            try:
                raw_nested = json.loads(raw_nested)
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail={"validation_errors": [f"Invalid pcad_opendde_co_settings_json: {exc}"]},
                ) from exc
        if isinstance(raw_nested, dict):
            for k, v in raw_nested.items():
                if v is not None:
                    effective_params[k] = v

    from scripts.opendde_chemistry import (
        validate_checkpoint_name,
        validate_chemistry,
        validate_component_files,
    )
    try:
        if is_co_design:
            from scripts.opendde_backbone_design import validate_design_checkpoint
            if params.get("opendde_checkpoint") is not None and str(params.get("opendde_checkpoint")).strip():
                validate_design_checkpoint(params.get("opendde_checkpoint"))
            selected_checkpoint = validate_design_checkpoint(
                effective_params.get("opendde_checkpoint") or "opendde_v2_co"
            )
        else:
            selected_checkpoint = validate_checkpoint_name(
                effective_params.get("opendde_checkpoint") or "opendde_v2"
            )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"validation_errors": [str(exc)]},
        ) from exc

    raw_backend = str(effective_params.get("opendde_msa_backend") or "").strip().lower()
    if raw_backend == "local":
        raise HTTPException(
            status_code=422,
            detail={
                "validation_errors": [
                    "OpenDDE local MSA search is disabled; use Neurosnap (neurosnap_api) or ColabFold API (colabfold_api) controller preparation."
                ]
            },
        )
    if params.get("opendde_layernorm_type") is not None:
        top_layernorm = str(params.get("opendde_layernorm_type") or "torch").strip().lower()
        if top_layernorm not in {"torch", "fast_layernorm"}:
            raise HTTPException(
                status_code=422,
                detail={"validation_errors": [f"Unsupported opendde_layernorm_type {top_layernorm!r}; expected torch or fast_layernorm."]},
            )
    raw_layernorm = str(effective_params.get("opendde_layernorm_type") or "torch").strip().lower()
    if raw_layernorm not in {"torch", "fast_layernorm"}:
        raise HTTPException(
            status_code=422,
            detail={"validation_errors": [f"Unsupported opendde_layernorm_type {raw_layernorm!r}; expected torch or fast_layernorm."]},
        )
    use_msa_default = False if is_co_design else True
    use_msa_effective = _to_bool(effective_params.get("opendde_use_msa", use_msa_default)) and raw_backend != "none"
    if _to_bool(effective_params.get("opendde_use_rna_msa", False)) and not use_msa_effective:
        raise HTTPException(
            status_code=422,
            detail={"validation_errors": ["OpenDDE v2 RNA MSA (opendde_use_rna_msa=true) requires opendde_use_msa=true and opendde_msa_backend != none."]},
        )
    raw_cp = effective_params.get("opendde_cp_size")
    if raw_cp is None or raw_cp == "":
        raw_cp = effective_params.get("cp_size")
    if raw_cp is None or raw_cp == "" or isinstance(raw_cp, bool):
        cp_size = 1
    else:
        try:
            cp_size = int(raw_cp)
        except (TypeError, ValueError):
            cp_size = 1
    raw_kernel_mode = effective_params.get("opendde_kernel_mode")
    if raw_kernel_mode is None or raw_kernel_mode == "":
        raw_kernel_mode = effective_params.get("kernel_mode")
    kernel_mode = str(raw_kernel_mode if raw_kernel_mode not in (None, "") else "auto").strip().lower()
    if cp_size > 1 and kernel_mode == "0":
        raise HTTPException(
            status_code=422,
            detail={
                "validation_errors": [
                    "Multi-GPU context parallelism (opendde_cp_size > 1) requires opendde_kernel_mode != 0"
                ]
            },
        )
    if is_co_design:
        from services import opendde_design_service
        design_errors = opendde_design_service.validate_backbone_design_params(params)
        if design_errors:
            raise HTTPException(
                status_code=422,
                detail={"validation_errors": design_errors},
            )
        try:
            if effective_params.get("complex_components") is not None:
                validate_chemistry({
                    "complex_components": effective_params["complex_components"],
                    "opendde_checkpoint": selected_checkpoint,
                })
            validate_component_files(effective_params)
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail={"validation_errors": [str(exc)]},
            ) from exc
    else:
        try:
            validate_chemistry(effective_params)
            validate_component_files(effective_params)
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail={"validation_errors": [str(exc)]},
            ) from exc

    checkpoint_filename = _OPENDDE_CHECKPOINT_FILES[selected_checkpoint]
    weights_dir = _resolve_opendde_weights_dir(effective_params)
    checkpoint_path = weights_dir / "checkpoint" / checkpoint_filename
    if checkpoint_path.exists():
        return

    raise HTTPException(
        status_code=422,
        detail={
            "validation_errors": [
                (
                    f"OpenDDE v2 checkpoint {selected_checkpoint!r} is required, but was not found at "
                    f"{checkpoint_path}. Stage {checkpoint_filename} in the shared OpenDDE v2 weights directory before submitting."
                )
            ]
        },
    )


def _validate_plr_validator_availability(registry, params: dict) -> None:
    selected = params.get("structure_validators")
    if not isinstance(selected, list):
        return
    registry_ids = {
        "boltz2": "boltz2",
        "esmfold2": "esmfold2",
        "protenix_v2": "protenix",
        "opendde_v2": "opendde",
    }
    unavailable = [
        validator
        for validator in selected
        if registry.get_model(registry_ids[validator]) is None
    ]
    if unavailable:
        raise HTTPException(
            status_code=422,
            detail=f"Selected structure validators are disabled or unavailable: {', '.join(unavailable)}",
        )


def _standard_job_output_dir(name: str, timestamp: str, preallocated_job_id: str | None) -> Path:
    if preallocated_job_id is not None:
        return get_results_dir() / preallocated_job_id
    return get_results_dir() / f"{name}_{timestamp}"


def _resolve_job_sequence_length(
    explicit_length: int | None,
    params: Mapping[str, Any],
) -> int:
    if explicit_length is not None:
        return explicit_length
    for key in ("sequence", "sequence_input"):
        sequence = params.get(key)
        if isinstance(sequence, str) and sequence:
            return len(sequence)
    components = params.get("complex_components")
    if isinstance(components, list):
        lengths = [
            len(component["sequence"])
            for component in components
            if isinstance(component, Mapping)
            and component.get("type") == "protein"
            and isinstance(component.get("sequence"), str)
            and component["sequence"]
        ]
        if lengths:
            return max(lengths)
    return 300


class PreparedJobReview(BaseModel):
    code: Literal['remote_prepared_job_review_required'] = 'remote_prepared_job_review_required'
    job_request: JobCreate
    response_context: dict[str, Any]


def _require_prepared_remote_review(request: JobCreate, response_context: dict[str, Any]) -> None:
    """An explicit action may prepare selections, but cannot approve new science.

    The caller forwards this exact request to the pure shared preview/submit path;
    it must not repeat selection materialization or silently copy old approval.
    """
    if request.execution_target_id:
        raise HTTPException(status_code=409, detail=PreparedJobReview(
            job_request=request, response_context=response_context).model_dump(mode='json'))


_SEQUENCE_ONLY_CONTINUATION_MODELS = frozenset({'boltz2', 'protenix', 'esmfold2', 'boltz_cp_experimental'})
_SAFE_RETURN_RE = re.compile(r'^/(?:designs|projects)/[^\s?#\\]+(?:[?#][^\r\n\\]*)?$')


def _sanitize_continuation_return_to(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or len(candidate) > 2048 or candidate.startswith('//') or '\\' in candidate:
        return None
    # Strip an optional single-segment mounted base prefix (e.g. /bms/designs/... -> /designs/...)
    if not candidate.startswith(('/designs/', '/projects/')):
        mounted = re.match(r'^/[^/\s?#]+(/(?:designs|projects)/.*)$', candidate)
        if mounted:
            candidate = mounted.group(1)
    return candidate if _SAFE_RETURN_RE.match(candidate) else None


def _pop_continuation_return_to(params: dict | None) -> str | None:
    if not isinstance(params, dict):
        return None
    raw = params.pop('_return_to', None)
    return _sanitize_continuation_return_to(raw)


def _synthesize_parent_return_metadata(
    job_data: JobCreate,
    selected_structure_identity: dict | None,
    explicit_return_to: str | None = None,
) -> dict | None:
    source = job_data.source_structure
    identity = selected_structure_identity if isinstance(selected_structure_identity, dict) else {}
    native_sources = (job_data.params or {}).get('native_sources') if isinstance(job_data.params, dict) else None
    resume_binding = native_sources.get('resume') if isinstance(native_sources, dict) and isinstance(native_sources.get('resume'), dict) else None
    resume_artifact_id = resume_binding.get('artifact_id') if isinstance(resume_binding, dict) and isinstance(resume_binding.get('artifact_id'), str) else None

    parent_job_id = (
        identity.get('owner_job_id')
        or (source.candidate.job_id if source and source.candidate else None)
        or (source.job_id if source else None)
        or (resume_binding.get('source_job_id') if isinstance(resume_binding, dict) else None)
    )
    if not parent_job_id and not explicit_return_to and not resume_artifact_id:
        return None

    candidate_ref = identity.get('candidate_ref')
    if candidate_ref is None and source is not None and source.candidate is not None:
        candidate_ref = source.candidate.model_dump(exclude_none=True)
    design_id = (
        identity.get('design_id')
        or (source.candidate.design_id if source and source.candidate and source.candidate.kind == 'design' else None)
        or (source.design_id if source else None)
    )
    artifact_id = (
        identity.get('artifact_id')
        or (source.candidate.artifact_id if source and source.candidate and source.candidate.kind == 'native_document' else None)
        or (source.candidate.document.artifact_id if source and source.candidate and source.candidate.kind == 'design' and source.candidate.document else None)
        or (source.document.artifact_id if source and source.document else None)
    )
    target_state = (
        identity.get('target_state')
        or (source.candidate.target_state if source and source.candidate and source.candidate.kind == 'native_document' else None)
        or (source.candidate.document.target_state if source and source.candidate and source.candidate.kind == 'design' and source.candidate.document else None)
        or (source.document.target_state if source and source.document else None)
    )
    model_number = (
        identity.get('model')
        if identity.get('model') is not None
        else (source.model_number if source else None)
    )
    if candidate_ref is None and parent_job_id:
        if design_id:
            doc_ref = {}
            if artifact_id:
                doc_ref['artifact_id'] = artifact_id
            if target_state is not None:
                doc_ref['target_state'] = target_state
            if model_number is not None:
                doc_ref['model'] = model_number
            candidate_ref = {'kind': 'design', 'job_id': parent_job_id, 'design_id': design_id, **({'document': doc_ref} if doc_ref else {})}
        elif artifact_id:
            candidate_ref = {
                'kind': 'native_document',
                'job_id': parent_job_id,
                'artifact_id': artifact_id,
                **({'target_state': target_state} if target_state is not None else {}),
                **({'model': model_number} if model_number is not None else {}),
            }

    return_to = explicit_return_to
    if return_to is None and parent_job_id:
        from urllib.parse import quote, urlencode
        query_items = []
        if design_id:
            query_items.append(('design_id', str(design_id)))
        if artifact_id:
            query_items.append(('artifact_id', str(artifact_id)))
        if target_state is not None:
            query_items.append(('target_state', str(target_state)))
        if model_number is not None:
            query_items.append(('model_number', str(model_number)))
        if candidate_ref and candidate_ref.get('kind') in {'native_sequence', 'native_observation'}:
            nat_key = candidate_ref.get('native_output_id') or candidate_ref.get('native_record_id')
            if nat_key:
                query_items.append(('native_candidate', str(nat_key)))
        qs = urlencode(query_items)
        return_to = f'/designs/{quote(str(parent_job_id), safe="")}' + (f'?{qs}' if qs else '')

    meta = {}
    if parent_job_id:
        meta['job_id'] = parent_job_id
    if identity.get('lineage_root_job_id'):
        meta['lineage_root_job_id'] = identity['lineage_root_job_id']
    if candidate_ref is not None:
        meta['candidate_ref'] = candidate_ref
    if design_id:
        meta['design_id'] = design_id
    if artifact_id:
        meta['artifact_id'] = artifact_id
    if target_state is not None:
        meta['target_state'] = target_state
    if model_number is not None:
        meta['model_number'] = model_number
    if resume_artifact_id:
        meta['resume_artifact_id'] = resume_artifact_id
    if return_to:
        meta['return_to'] = return_to
    return meta or None


async def _prepare_selected_structure(job_data: JobCreate, session):
    """Retain source bytes independently of placement and scientific settings."""
    from services.native_generation_sources import prepare_native_sources
    await prepare_native_sources(job_data, session)
    source = job_data.source_structure
    if source is None:
        # Fall back to native_sources.selected only for read-only parent identity if no top-level source_structure was stamped.
        native_sources = (job_data.params or {}).get('native_sources') if isinstance(job_data.params, dict) else None
        selected_binding = native_sources.get('selected') if isinstance(native_sources, dict) and isinstance(native_sources.get('selected'), dict) else None
        if selected_binding and selected_binding.get('kind') != 'file' and any(selected_binding.get(k) for k in ('candidate', 'design_id', 'job_id', 'document')):
            from services.binder_source_materialization import StructureSourceRequest, resolve_structure_source
            try:
                derived_source = StructureSourceRequest.model_validate(selected_binding)
                _, derived_identity = await resolve_structure_source(derived_source, session)
                if derived_identity:
                    return derived_identity
            except (ValueError, OSError):
                pass
        return None
    from services.binder_source_materialization import (
        resolve_structure_source, resolve_non_structure_candidate_source,
        materialize_structure_source, governed_ngs_result_roots,
        _under_persisted_ngs_root, _reject_governed_ngs_artifact, _sha256_regular_file_nofollow,
    )
    if source.candidate is not None and source.candidate.kind == 'native_sequence' and source.path is None:
        allows_sequence_parent = (
            job_data.model_id in _SEQUENCE_ONLY_CONTINUATION_MODELS
            or (job_data.model_id == 'opendde' and job_data.mode != 'design_backbone')
        )
        if allows_sequence_parent:
            try:
                return await resolve_non_structure_candidate_source(source, session)
            except (ValueError, OSError) as exc:
                raise HTTPException(422, str(exc)) from exc
    try:
        path, identity = await resolve_structure_source(source, session)
        governed_roots = await governed_ngs_result_roots(session)
        if _under_persisted_ngs_root(path, governed_roots):
            raise HTTPException(403, "Access denied to this structure")
        _reject_governed_ngs_artifact(path)
        if source.path is None or not (path.parent.name.startswith('structure-') and source.expected_sha256):
            prepared = await materialize_structure_source(source, session, governed_roots=governed_roots)
            old_path = str(path)
            consumed = str(resolve_allowed_path(prepared['path']))
            def retained(value):
                if isinstance(value, dict):
                    return {key: retained(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [retained(item) for item in value]
                return consumed if isinstance(value, str) and value in {old_path, source.path} else value
            job_data.params = retained(job_data.params)
            job_data.source_structure = type(source).model_validate(prepared['source_structure'])
        else:
            # Prepared originals remain producer-bound, including compressed
            # native artifacts. No historical bytes are opened on replay.
            digest, _ = _sha256_regular_file_nofollow(path)
            for expected in (identity.get('artifact_sha256'), source.expected_sha256):
                if expected is not None and digest != expected:
                    raise ValueError('Selected source bytes differ from the exact document digest')
        return identity
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


def _guard_resequence_submission(function):
    """Acquire one ordered source union before canonical or prepared-batch work."""
    from functools import wraps
    from inspect import signature
    parameters = signature(function)

    @wraps(function)
    async def guarded(*args, **kwargs):
        from services.binder_source_materialization import resequence_submission_guard
        bound = parameters.bind(*args, **kwargs).arguments
        requests = bound.get("requests")
        value = ([item.model_dump(mode="json") for item in requests] if requests is not None
                 else bound["job_data"].model_dump(mode="json"))
        async with resequence_submission_guard(value, bound["session"]):
            return await function(*args, **kwargs)
    return guarded


async def _resolve_successor_submission(session, job_data, _bound_launch_context_id):
    successor_source = None
    successor_request_digest = None
    successor_binding = job_data.params.get("checkpoint_successor")
    if successor_binding is not None:
        from services.remote_execution.executor import (prepare_checkpoint_successor,
            checkpoint_successor_id, RemoteExecutionError)
        try:
            from component_runtime import digest
            supplied = job_data.model_dump(mode="json", exclude={"execution_plan_approval"})
            supplied["params"].pop("permanent_delete_cleanup", None)
            if _bound_launch_context_id:
                from services.resource_usage_evidence import strip_resource_execution_metadata
                supplied["params"] = strip_resource_execution_metadata(supplied["params"])
            successor_request_digest = digest(supplied)
            if not isinstance(successor_binding, dict):
                raise RemoteExecutionError("Invalid checkpoint successor binding")
            from services.job_control import visible_job_clause
            successor_source = await session.scalar(select(Job).where(
                Job.id == successor_binding.get("source_job_id"), visible_job_clause()))
            if successor_source is None:
                raise RemoteExecutionError("Checkpoint source is unavailable")
            existing_id = checkpoint_successor_id(successor_source, successor_binding)
            if existing_id:
                existing = await session.scalar(select(Job).where(Job.id == existing_id, visible_job_clause()))
                if existing is None:
                    raise RemoteExecutionError("Checkpoint successor is no longer available")
                if (existing.provenance or {}).get("checkpoint_successor_request_sha256") != successor_request_digest:
                    raise RemoteExecutionError("Checkpoint successor retry request changed")
                return successor_binding, successor_source, successor_request_digest, JobResponse.model_validate(existing)
            checkpoint = (successor_source.awaiting_payload or {}).get("component_checkpoint") or {}
            if (successor_binding.get("checkpoint_id") != checkpoint.get("checkpoint_id") or
                    successor_binding.get("checkpoint_sha256") != checkpoint.get("checkpoint_sha256")):
                raise RemoteExecutionError("Checkpoint successor binding changed")
            prepared = await prepare_checkpoint_successor(session, successor_source, checkpoint,
                successor_binding["decision"], successor_binding["execution_target_id"],
                name_suffix=successor_binding["name_suffix"])
            # Policy and Project context are authored at placement, not native scientific settings.
            prepared.execution_policy = job_data.execution_policy
            prepared.launch_context_id = job_data.launch_context_id
            expected = prepared.model_dump(mode="json", exclude={"execution_plan_approval"})
            if supplied != expected:
                raise RemoteExecutionError("Checkpoint successor request changed; prepare it again")
        except (RemoteExecutionError, KeyError, TypeError, ValueError) as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return successor_binding, successor_source, successor_request_digest, None


async def _prepare_remote_model_request(job_data, normalized_model_id, normalized_mode, selected_execution_target, original_requested_params):
    if (normalized_model_id == 'protonpottsmpnn' and normalized_mode == 'redesign'
            and selected_execution_target is not None
            and not job_data.params.get('protonpottsmpnn_design_request')):
        from services.protonpottsmpnn_design import prepare_for_job
        job_data = normalize_job_request(job_data)
        prepared = get_inputs_dir() / 'protonpottsmpnn-design' / str(uuid.uuid4())
        try:
            job_data.params.update(await asyncio.to_thread(
                prepare_for_job, normalized_mode, job_data.params, prepared,
                allowed_roots=(*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir()),
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    if (normalized_model_id == 'pytorch_frustratometer' and normalized_mode == 'analyze'
            and selected_execution_target is not None
            and not job_data.params.get('frustratometer_request')):
        from services.frustratometer.jobs import prepare_for_job
        job_data = normalize_job_request(job_data)
        prepared = get_inputs_dir() / 'frustratometer-analysis' / str(uuid.uuid4())
        try:
            job_data.params.update(await asyncio.to_thread(
                prepare_for_job, normalized_mode, job_data.params, prepared,
                allowed_roots=(*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir()),
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    if (normalized_model_id == 'ligandmpnn' and normalized_mode in LIGANDMPNN_DESIGN_MODES
            and selected_execution_target is not None
            and not job_data.params.get('ligandmpnn_design_request')):
        from services.ligandmpnn_design import prepare_for_job
        job_data = normalize_job_request(job_data)
        prepared = get_inputs_dir() / 'ligandmpnn-design' / str(uuid.uuid4())
        try:
            job_data.params.update(await asyncio.to_thread(
                prepare_for_job, normalized_mode, job_data.params, prepared,
                allowed_roots=(*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir()),
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, detail=str(exc)) from exc
        job_data.execution_plan_approval = None
        _require_prepared_remote_review(job_data, {'model_id': normalized_model_id, 'mode': normalized_mode})

    if (normalized_model_id == 'caliby_experimental'
            and normalized_mode in {'ensemble_design', 'sidechain_pack'}
            and selected_execution_target is not None
            and not job_data.params.get('caliby_request_dir')):
        from services.caliby_native import prepare_for_job
        job_data = normalize_job_request(job_data)
        prepared = get_inputs_dir() / 'caliby-native' / str(uuid.uuid4())
        try:
            job_data.params.update(await asyncio.to_thread(
                prepare_for_job, normalized_mode, job_data.params, prepared,
                allowed_roots=(*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir()),
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, detail=str(exc)) from exc
        job_data.execution_plan_approval = None
        _require_prepared_remote_review(job_data, {'model_id': normalized_model_id, 'mode': normalized_mode})

    if (normalized_model_id == 'ppiflow' and selected_execution_target is not None
            and not job_data.params.get('ppiflow_generation_request')):
        from services.ppiflow_generation import prepare_ppiflow_generation_request, parameter_contract
        job_data = normalize_job_request(job_data)
        names = {field['name'] for field in parameter_contract(normalized_mode)}
        prepared = get_inputs_dir() / 'ppiflow-generation' / str(uuid.uuid4())
        try:
            job_data.params.update(await asyncio.to_thread(
                prepare_ppiflow_generation_request, normalized_mode, job_data.params, prepared,
                allowed_roots=tuple(get_allowed_roots().values()),
                requested_settings={key: value for key, value in original_requested_params.items() if key in names},
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Reuse the existing remote prepared-request review. Only these retained
        # bytes are approved; the selected endpoint is not replayed on approval.
        job_data.execution_plan_approval = None
        _require_prepared_remote_review(job_data, {'model_id': 'ppiflow', 'mode': normalized_mode})

    if (normalized_model_id == 'boltzgen'
            and normalized_mode in {'protein_binder', 'peptide_binder', 'nanobody_binder', 'antibody_binder', 'ligand_binder', 'ntp_binder', 'scaffold_around_ligand', 'backbone_docking'}
            and selected_execution_target is not None
            and not (job_data.params.get('boltzgen_yaml_config') and job_data.params.get('boltzgen_prepared_sha256'))):
        from services.boltzgen_scaffolding import prepare_boltzgen_generation_input
        job_data = normalize_job_request(job_data)
        prepared = get_inputs_dir() / 'boltzgen-generation' / str(uuid.uuid4())
        try:
            job_data.params = await prepare_boltzgen_generation_input(job_data.params, prepared,
                allowed_input_roots=tuple(get_allowed_roots().values()))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        job_data.execution_plan_approval = None
        _require_prepared_remote_review(job_data, {'model_id': 'boltzgen', 'mode': normalized_mode})
    return job_data


async def _find_reusable_child(session, job_data):
    if job_data.parent_job_id and job_data.child_stage and job_data.name:
        existing_child_result = await session.execute(
            select(Job)
            .where(
                Job.parent_job_id == job_data.parent_job_id,
                Job.child_stage == job_data.child_stage,
                Job.name == job_data.name,
            )
            .order_by(Job.created_at.desc())
        )
        existing_children = existing_child_result.scalars().all()
        for existing_child in existing_children:
            if existing_child.status in {
                JobStatus.FAILED.value,
                JobStatus.CANCELLED.value,
            }:
                logger.info(
                    "[QUEUE] Existing child job %s for parent=%s stage=%s name=%s is %s; creating a new attempt",
                    existing_child.id,
                    job_data.parent_job_id,
                    job_data.child_stage,
                    job_data.name,
                    existing_child.status,
                )
                continue
            if not _child_job_has_reusable_outputs(existing_child):
                logger.info(
                    "[QUEUE] Existing child job %s for parent=%s stage=%s name=%s has no reusable final outputs in %s; creating a new attempt",
                    existing_child.id,
                    job_data.parent_job_id,
                    job_data.child_stage,
                    job_data.name,
                    existing_child.output_dir,
                )
                continue

            logger.info(
                "[QUEUE] Reusing existing child job %s for parent=%s stage=%s name=%s",
                existing_child.id,
                job_data.parent_job_id,
                job_data.child_stage,
                job_data.name,
            )
            return JobResponse(
                id=existing_child.id,
                execution_stages=project_execution_stages(existing_child),
                name=existing_child.name,
                status=existing_child.status,
                model_id=existing_child.model_id,
                mode=existing_child.mode,
                params=_public_job_params(existing_child),
                created_at=existing_child.created_at,
                started_at=existing_child.started_at,
                completed_at=existing_child.completed_at,
                output_dir=_public_job_output_dir(existing_child),
                error_message=existing_child.error_message,
                design_count=0,
                batch_id=existing_child.batch_id,
                batch_name=existing_child.batch_name,
                parent_job_id=existing_child.parent_job_id,
                child_stage=existing_child.child_stage,
                lineage_root_job_id=existing_child.lineage_root_job_id,
                stage_family=existing_child.stage_family,
                stage_mode=existing_child.stage_mode,
                source_stage_job_id=existing_child.source_stage_job_id,
                source_stage_family=existing_child.source_stage_family,
                source_stage_mode=existing_child.source_stage_mode,
                source_selection_manifest_path=existing_child.source_selection_manifest_path,
                source_selection_count=existing_child.source_selection_count,
                selected_input_artifact_class=existing_child.selected_input_artifact_class,
                selected_input_schema_version=existing_child.selected_input_schema_version,
                selection_source_type=existing_child.selection_source_type,
                selection_source_job_id=existing_child.selection_source_job_id,
                selection_dataset_name=existing_child.selection_dataset_name,
                selected_loop_scope=existing_child.selected_loop_scope,
                provenance=existing_child.provenance,
                saved_selection_sets=_serialized_saved_review_filter_sets(existing_child),
                pinned_gpu=existing_child.pinned_gpu,
                execution_target_id=existing_child.execution_target_id,
                execution_source_revision=existing_child.execution_source_revision,
                execution_source_tree=existing_child.execution_source_tree,
                execution_bundle_sha256=existing_child.execution_bundle_sha256,
                remote_attempt_id=existing_child.remote_attempt_id,
                remote_state=existing_child.remote_state,
                awaiting_input=existing_child.awaiting_input,
                awaiting_stage=existing_child.awaiting_stage,
                awaiting_payload=existing_child.awaiting_payload,
                decision_history=existing_child.decision_history,
            )


def _create_batch_msa_job(session, job_data, num_jobs, mutagenesis_variants, msa_provider,
                          base_output_dir, batch_id, batch_name, inherited_source_revision, inherited_source_tree):
    return None


async def _materialize_job_inputs(job_params, job_id, output_dir, normalized_model_id, normalized_mode,
                                  execution_preview, original_requested_params, bc2_action_source, bc2_action_prepared):
    if normalized_model_id == 'protonpottsmpnn' and normalized_mode == 'redesign':
        from services.protonpottsmpnn_design import prepare_for_job
        try:
            job_params.update(await asyncio.to_thread(
                prepare_for_job, normalized_mode, job_params,
                Path(output_dir) / 'inputs' / 'protonpottsmpnn-design',
                allowed_roots=(*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir()),
                retain_prepared=execution_preview is not None,
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    if normalized_model_id == 'pytorch_frustratometer' and normalized_mode == 'analyze':
        from services.frustratometer.jobs import prepare_for_job
        try:
            job_params.update(await asyncio.to_thread(
                prepare_for_job, normalized_mode, job_params,
                Path(output_dir) / 'inputs' / 'frustratometer-analysis',
                allowed_roots=(*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir()),
                retain_prepared=execution_preview is not None,
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    if normalized_model_id == 'ligandmpnn' and normalized_mode in LIGANDMPNN_DESIGN_MODES:
        from services.ligandmpnn_design import prepare_for_job
        try:
            job_params.update(await asyncio.to_thread(
                prepare_for_job, normalized_mode, job_params,
                Path(output_dir) / 'inputs' / 'ligandmpnn-design',
                allowed_roots=(*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir()),
                retain_prepared=execution_preview is not None,
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    if (normalized_model_id == 'caliby_experimental'
            and normalized_mode in {'ensemble_design', 'sidechain_pack'}):
        from services.caliby_native import prepare_for_job
        try:
            job_params.update(await asyncio.to_thread(
                prepare_for_job, normalized_mode, job_params,
                Path(output_dir) / 'inputs' / 'caliby-native',
                allowed_roots=(*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir()),
                retain_prepared=execution_preview is not None,
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    if normalized_model_id == 'ppiflow':
        from services.ppiflow_generation import prepare_ppiflow_generation_request, parameter_contract
        names = {field['name'] for field in parameter_contract(normalized_mode)}
        try:
            job_params.update(await asyncio.to_thread(
                prepare_ppiflow_generation_request, normalized_mode, job_params,
                Path(output_dir) / 'inputs' / 'ppiflow-generation',
                allowed_roots=tuple(get_allowed_roots().values()),
                source_identity={'job_id': job_id},
                retain_prepared=execution_preview is not None,
                requested_settings={key: value for key, value in original_requested_params.items() if key in names},
            ))
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if normalized_model_id == 'boltzgen' and normalized_mode in {
            'protein_binder', 'peptide_binder', 'nanobody_binder', 'antibody_binder', 'ligand_binder', 'ntp_binder', 'scaffold_around_ligand', 'backbone_docking'}:
        from services.boltzgen_scaffolding import prepare_boltzgen_generation_input
        try:
            job_params = await prepare_boltzgen_generation_input(job_params,
                Path(output_dir) / 'inputs' / 'boltzgen-generation',
                allowed_input_roots=tuple(get_allowed_roots().values()),
                retain_prepared=execution_preview is not None)
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if normalized_model_id == 'bindcraft2' and normalized_mode == 'campaign':
        from services.bindcraft2_launch import materialize_campaign
        try:
            job_params = {
                **job_params,
                **await asyncio.to_thread(
                    materialize_campaign,
                    job_params['bindcraft2_settings'],
                    Path(output_dir),
                    preview_digest=job_params['bc2_preview_digest'],
                ),
            }
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if bc2_action_source is not None and not bc2_action_prepared:
        from services.bindcraft2_launch import materialize_native_action
        from services.bindcraft2_publication import published_campaign_immutable
        from services.storage_paths import resolve_storage_path
        try:
            job_params = {**job_params, **await asyncio.to_thread(
                materialize_native_action, resolve_storage_path(bc2_action_source.output_dir), Path(output_dir),
                operation=normalized_mode, options=job_params.get('bc2_action_options', {}),
                source_job_id=bc2_action_source.id,
                source_campaign_immutable=published_campaign_immutable(bc2_action_source),
            )}
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    selected_generator = (job_params.get('generator')
        if normalized_model_id == 'protein_modification_experimental' and normalized_mode == 'de_novo_design'
        else normalized_model_id)
    if selected_generator in {'rfd4_proteina', 'complexa'}:
        native_mode = normalized_mode if selected_generator == normalized_model_id else 'generate'
        if selected_generator == 'rfd4_proteina':
            from services.rfd4_proteina import bind_for_job
        else:
            from services.complexa import bind_for_job
        job_params, generated = bind_for_job(native_mode, job_params, output_dir)
        for item in generated:
            item.materialize(Path(output_dir))
    return job_params


INLINE_MSA_EXTERNALIZE_THRESHOLD_BYTES = 128
REQUESTED_PARAMS_INLINE_THRESHOLD_BYTES = 8_192
ROSTER_EXTERNALIZE_THRESHOLD_BYTES = 16_384

_REQUESTED_SUMMARY_SCALAR_KEYS = (
    "model_id",
    "mode",
    "sequence_name",
    "msa_provider",
    "protenix_msa_backend",
    "opendde_msa_backend",
    "opendde_checkpoint",
    "protenix_model_weights",
    "boltz_use_msa",
    "esmf_seed",
    "esmf_use_msa",
    "num_diffusion_samples",
    "num_designs",
    "rfd_mode",
    "parallel_mode",
    "ont_workflow_id",
)


def _externalize_msa_mapping(
    container: dict[str, Any],
    *,
    threshold_bytes: int = INLINE_MSA_EXTERNALIZE_THRESHOLD_BYTES,
) -> dict[str, Any]:
    from services.storage_blobs import store_blob_text

    updated = dict(container)
    for inline_key, path_key in (("unpairedMsa", "unpairedMsaPath"), ("pairedMsa", "pairedMsaPath")):
        raw = updated.get(inline_key)
        if isinstance(raw, str) and raw.strip() and len(raw.encode("utf-8")) > threshold_bytes:
            ref = store_blob_text(raw, ext="a3m")
            updated.pop(inline_key, None)
            updated[path_key] = ref["rel_path"]
    return updated


def _externalize_inline_msas_in_params(
    params: dict[str, Any],
    *,
    threshold_bytes: int = INLINE_MSA_EXTERNALIZE_THRESHOLD_BYTES,
) -> dict[str, Any]:
    """Externalize inline unpairedMsa/pairedMsa payloads to Tier-2 .a3m.gz blobs."""
    if not isinstance(params, dict):
        return params
    out = _externalize_msa_mapping(params, threshold_bytes=threshold_bytes)
    for list_key in ("complex_components", "esmf_complex_components"):
        items = out.get(list_key)
        if isinstance(items, list):
            out[list_key] = [
                _externalize_msa_mapping(item, threshold_bytes=threshold_bytes)
                if isinstance(item, dict)
                else item
                for item in items
            ]
    if isinstance(out.get("sequences"), list):
        new_seqs = []
        for entry in out["sequences"]:
            if isinstance(entry, dict):
                entry_copy = dict(entry)
                for chain_key in ("proteinChain", "rnaSequence", "protein", "rna"):
                    if isinstance(entry_copy.get(chain_key), dict):
                        entry_copy[chain_key] = _externalize_msa_mapping(
                            entry_copy[chain_key], threshold_bytes=threshold_bytes
                        )
                new_seqs.append(entry_copy)
            else:
                new_seqs.append(entry)
        out["sequences"] = new_seqs
    if isinstance(out.get("tasks"), list):
        new_tasks = []
        for task in out["tasks"]:
            if isinstance(task, dict) and isinstance(task.get("sequences"), list):
                task_copy = dict(task)
                task_copy["sequences"] = [
                    {
                        k: (
                            _externalize_msa_mapping(v, threshold_bytes=threshold_bytes)
                            if k in {"proteinChain", "rnaSequence", "protein", "rna"} and isinstance(v, dict)
                            else v
                        )
                        for k, v in entry.items()
                    }
                    if isinstance(entry, dict)
                    else entry
                    for entry in task["sequences"]
                ]
                new_tasks.append(task_copy)
            else:
                new_tasks.append(task)
        out["tasks"] = new_tasks
    return out


def _summarize_requested_params(requested: Any) -> dict[str, Any]:
    if not isinstance(requested, dict):
        return {"type": type(requested).__name__}
    scalars: dict[str, Any] = {}
    for key in _REQUESTED_SUMMARY_SCALAR_KEYS:
        if key in requested:
            val = requested[key]
            if val is None or isinstance(val, (bool, int, float)):
                scalars[key] = val
            elif isinstance(val, str) and len(val) <= 256:
                scalars[key] = val
    return {
        "key_count": len(requested),
        "keys": sorted(str(k) for k in requested.keys())[:64],
        "scalars": scalars,
    }


def _compact_requested_params(
    requested: Any,
    *,
    threshold_bytes: int = REQUESTED_PARAMS_INLINE_THRESHOLD_BYTES,
) -> Any:
    """Keep small requested params inline; externalize >8KB payloads to Tier-2 blob ref + summary."""
    from services.storage_blobs import canonical_json_bytes, is_blob_ref, store_blob_json

    if requested is None or is_blob_ref(requested):
        return requested
    raw = canonical_json_bytes(requested)
    if len(raw) <= threshold_bytes:
        return deepcopy(requested)
    return store_blob_json(requested, summary=_summarize_requested_params(requested))


_STALE_LIFECYCLE_PARAM_KEYS = ("permanent_delete_cleanup", "cancellation_receipt")


def _hydrate_params_blob_refs(value: Any) -> Any:
    """Recursively hydrate Tier-2 __bms_blob_ref__ dicts inside cloned/resumed job params."""
    from services.storage_blobs import hydrate_if_blob_ref, is_blob_ref

    if is_blob_ref(value):
        try:
            return hydrate_if_blob_ref(value)
        except (FileNotFoundError, OSError, ValueError) as exc:
            sha = str(value.get("sha256", "unknown"))[:16]
            raise ValueError(f"Referenced input blob {sha} is missing or unreadable: {exc}") from exc
    if isinstance(value, dict):
        return {k: _hydrate_params_blob_refs(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_hydrate_params_blob_refs(item) for item in value]
    return value


def _reconcile_msa_override_conflicts(
    source_params: dict[str, Any],
    param_overrides: dict[str, Any],
) -> dict[str, Any]:
    """Drop stale inline/path MSA counterpart keys when param_overrides switches representation."""
    reconciled = dict(source_params)
    if not isinstance(param_overrides, dict):
        return reconciled
    for inline_key, path_key in (("unpairedMsa", "unpairedMsaPath"), ("pairedMsa", "pairedMsaPath")):
        has_inline_override = (
            inline_key in param_overrides
            and isinstance(param_overrides.get(inline_key), str)
            and bool(param_overrides[inline_key].strip())
        )
        has_path_override = (
            path_key in param_overrides
            and isinstance(param_overrides.get(path_key), str)
            and bool(param_overrides[path_key].strip())
        )
        if has_inline_override and not has_path_override:
            reconciled.pop(path_key, None)
        elif has_path_override and not has_inline_override:
            reconciled.pop(inline_key, None)
    return reconciled


def _externalize_oversized_rosters(
    params: dict[str, Any],
    *,
    threshold_bytes: int = ROSTER_EXTERNALIZE_THRESHOLD_BYTES,
) -> dict[str, Any]:
    """Externalize oversized roster / _family_msa_requested payloads (>16KB) to Tier-2 blob refs."""
    from services.storage_blobs import compact_large_value, is_blob_ref

    if not isinstance(params, dict):
        return params
    out = dict(params)
    for key in ("roster", "_family_msa_requested"):
        val = out.get(key)
        if val is None or is_blob_ref(val):
            continue
        summary: dict[str, Any] | None = None
        if isinstance(val, dict):
            rows = val.get("rows") if isinstance(val.get("rows"), list) else None
            nested_roster = val.get("roster") if isinstance(val.get("roster"), dict) else None
            if rows is None and isinstance(nested_roster, dict) and isinstance(nested_roster.get("rows"), list):
                rows = nested_roster["rows"]
            summary = {
                "keys": sorted(str(k) for k in val.keys())[:16],
                **({"molecule": val.get("molecule")} if val.get("molecule") else {}),
                **({"row_count": len(rows)} if rows is not None else {}),
            }
        elif isinstance(val, list):
            summary = {"row_count": len(val)}
        out[key] = compact_large_value(val, threshold_bytes=threshold_bytes, summary=summary)
    return out


def _portable_storage_path(raw: str | Path | None) -> str | None:
    if not raw:
        return None
    from services.storage_paths import to_relative_storage_path
    try:
        return to_relative_storage_path(raw)
    except ValueError:
        return str(raw)


def _attach_execution_approval(provenance_payload, job_data, job_params, output_dir, execution_preview, _approved_execution_plan):
    if execution_preview is not None:
        if 'input_identities' not in execution_preview:
            # Typed MD already approved its resolved structure and frozen
            # profile; its trusted materializer just sealed the derived MD
            # config. Bind that actual closure, not a second approval or an
            # invented empty generic preview.
            if not (job_data.model_id == 'molecular_dynamics'
                    and isinstance(_approved_execution_plan, ApprovedExecutionPlan)):
                raise HTTPException(status_code=409, detail='Native approval lacks input authority')
            from scripts.lib.portable_inputs import discover_native_input_references
            import yaml
            input_request = {'model_id': job_data.model_id, 'mode': job_data.mode,
                'params': deepcopy(job_params), 'output_dir': str(output_dir)}
            approved_inputs = discover_native_input_references(job_data.model_id, job_data.mode,
                job_params, (), output_dir=Path(output_dir),
                allowed_roots=(get_data_root(), get_inputs_dir(), get_results_dir()),
                yaml_loader=yaml.safe_load)
        else:
            approved_inputs = execution_preview['input_identities']
            input_request = {'model_id': execution_preview['request']['model_id'],
                'mode': execution_preview['request']['mode'],
                'params': execution_preview['request']['params'],
                'output_dir': execution_preview['plan']['native_parameters_json']['out_dir']}
        from services.remote_execution.manifest_store import compact_execution_plan_approval
        provenance_payload['execution_plan_approval'] = compact_execution_plan_approval({
            'approval_digest': execution_preview['approval_digest'],
            'plan_sha256': execution_preview['plan']['plan_sha256'],
            'plan': execution_preview['plan'],
            'source_identity': execution_preview['plan']['source_identity'],
            'input_identities': approved_inputs,
            'input_request': input_request,
            'deferred_preparation': execution_preview['deferred_preparation'],
            'declared_expansions': execution_preview.get('declared_expansions', []),
            **({'expansion_approval': execution_preview['expansion_approval']}
               if 'expansion_approval' in execution_preview else {}),
        }, force_externalize=True)


async def _persist_submitted_job(session, job, job_data, job_params, successor_source, successor_request_digest,
                                 successor_binding, execution_preview, original_requested_params, is_md_launch):
    if successor_source is not None:
        from services.storage_paths import resolve_storage_path
        job.provenance = {**(job.provenance or {}),
            "checkpoint_successor_request_sha256": successor_request_digest,
            "checkpoint_successor_selection_sha256": file_sha256(resolve_storage_path(job.source_selection_manifest_path))}
        from services.remote_execution.executor import claim_checkpoint_successor, RemoteExecutionError
        try:
            await claim_checkpoint_successor(session, successor_source, job, successor_binding)
        except RemoteExecutionError as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.add(job)
    if (successor_source is None and execution_preview is not None and original_requested_params.get('interactive_gate_continue') is True
            and original_requested_params.get('selection_source_type') == 'review_gate'):
        review_source = await session.get(Job, original_requested_params.get('selection_source_job_id'))
        if review_source is None or not review_source.awaiting_input:
            raise HTTPException(status_code=409, detail='The source review gate is no longer available')
        review_source.decision_history = [*(review_source.decision_history or []), {
            'stage': review_source.awaiting_stage, 'timestamp': datetime.utcnow().isoformat() + 'Z',
            'new_job_id': job.id, 'resume_mode': 'spawn_refinement',
            'from_stage': _awaiting_stage_to_resume_hint(review_source.awaiting_stage) or 'generator',
            'approval_digest': execution_preview['approval_digest'],
        }]
        from services.stage_review import close_review_gate
        close_review_gate(review_source)
    if is_md_launch:
        await create_md_run(
            session,
            job=job,
            normalized_request=job_params["md_job_spec"],
        )
    if job_data.model_id == "molecular_dynamics" and job_data.mode == "replica":
        try:
            await create_replica_attempt(
                session,
                job_id=str(job.parent_job_id or ""),
                child_job_id=job.id,
                replica_index=int(job_params["md_replica_index"]),
                attempt=int(job_params.get("md_attempt", 0)),
                engine=str(job_params["md_engine"]),
                execution_plan_sha256=str(job_params["md_execution_plan_sha256"]),
                compatibility_key=str(job_params["md_compatibility_key"]),
            )
        except (KeyError, TypeError, ValueError, MdStateError) as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": getattr(exc, "code", "MD_REPLICA_REGISTRATION_INVALID"),
                        "message": str(exc)},
            ) from exc


@_guard_resequence_submission
async def _create_job(
    job_data: JobCreate,
    background_tasks: BackgroundTasks,
    session: AsyncSession,
    _preallocated_job_id: Any = None,
    _commit: Any = True,
    _md_output_creation: Any = None,
    _md_input_resolver: Any = None,
    _trusted_workflow_adapter: Any = False,
    _approved_execution_plan: Any = None,
    _bound_launch_context_id: str | None = None,
):
    """Create and queue a new pipeline job."""
    successor_binding, successor_source, successor_request_digest, replay = await _resolve_successor_submission(
        session, job_data, _bound_launch_context_id)
    if replay is not None:
        return replay
    from services.binder_round import bind_step
    round_step_metadata, _preallocated_job_id, round_existing = await bind_step(
        session, job_data, _preallocated_job_id, project_bound=bool(_bound_launch_context_id))
    if round_existing is not None:
        return JobResponse.model_validate(round_existing)
    if job_data.binder_round is not None:
        from services.binder_round_inputs import normalize_request
        try:
            job_data.binder_round = normalize_request(job_data.binder_round)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if job_data.sequence_design is not None:
        from services.sequence_round_inputs import normalize_request as normalize_sequence_request
        try:
            job_data.sequence_design = normalize_sequence_request(job_data.sequence_design)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    # Reject stale/foreign resume paths before preview, job rows or output writes.
    _managed_resume_output_dir(job_data.params.get("resume_source_dir"))
    from services import core_protein_scientific_contract as scientific_contract
    try:
        # Also covers internal callers that mutate/model_construct JobCreate,
        # including template and mutagenesis registry-validation bypasses.
        scientific_contract.reject_reserved_marker(job_data.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    from copy import deepcopy
    continuation_return_to = _pop_continuation_return_to(job_data.params)
    selected_structure_identity = await _prepare_selected_structure(job_data, session)
    approval_request = job_data.model_copy(deep=True)
    execution_preview = None
    original_requested_params = deepcopy(job_data.params)
    from services.msa_policy import apply_msa_policy
    try:
        job_data.params = apply_msa_policy(job_data.model_id, job_data.params)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    require_molecular_dynamics_feature(job_data.model_id)
    require_protein_compute_feature(job_data.model_id)
    _raise_if_workflow_launches_disabled("create new workflow jobs")
    md_input_resolver: Callable[[str], str] = (
        cast(Callable[[str], str], _md_input_resolver)
        if callable(_md_input_resolver)
        else _resolve_md_input_path_for_runtime
    )
    # BindCraft is the only retired workflow.  The dedicated antibody/de-novo
    # launcher remains supported and resolves to workflows/antibody_denovo.nf.
    retired_model_ids = {
        "bind" + "craft",
    }
    retired_modes = {
        "bind" + "craft",
    }
    normalized_model_id = str(job_data.model_id or "").strip().lower()
    normalized_mode = str(job_data.mode or "").strip().lower()
    inherited_source_revision: str | None = None
    if (normalized_model_id, normalized_mode) == ('esmfold2', 'blind_pose'):
        from services.binder_blind_pose_trust import is_selected_submission
        from services.binder_blind_pose_selected import is_retained_selected_submission
        if not is_selected_submission() and not await is_retained_selected_submission(job_data, session):
            raise HTTPException(status_code=422, detail='Blind pose requires the selected Design route')
    if (normalized_model_id, normalized_mode) == ('ligandmpnn', 'interface_context'):
        from services.ligandmpnn_interface_selection import selected_submission
        from services.ligandmpnn_interface_publication import is_retained_selected_submission
        if not selected_submission.get() and not await is_retained_selected_submission(job_data, session):
            raise HTTPException(status_code=403, detail='Use the selected interface-context route')
    inherited_source_tree: str | None = None
    selected_execution_target: ExecutionTarget | None = None
    execution_parent: Job | None = None
    if job_data.parent_job_id:
        execution_parent = await session.get(Job, str(job_data.parent_job_id))
        if execution_parent is not None:
            parent_target_id = str(execution_parent.execution_target_id or "").strip() or None
            requested_target_id = str(job_data.execution_target_id or "").strip() or None
            if "execution_target_id" in job_data.model_fields_set and requested_target_id != parent_target_id:
                raise HTTPException(
                    status_code=422,
                    detail="Child execution_target_id must match the parent Job",
                )
            job_data.execution_target_id = parent_target_id
            inherited_source_revision = execution_parent.execution_source_revision
            inherited_source_tree = execution_parent.execution_source_tree
    is_pool_execution_target = False
    requires_remote_contract = False
    if job_data.execution_target_id:
        from services.remote_execution.targets import (
            is_execution_target_pool,
            target_eligible,
        )
        target_id_str = str(job_data.execution_target_id).strip()
        job_data.execution_target_id = target_id_str
        is_pool_execution_target = is_execution_target_pool(target_id_str)
        requires_remote_contract = True
        from services.sharded_gpu_policy import normalize_gpu_id_list, resolve_requested_gpu_count
        req_pinned_gpus = normalize_gpu_id_list((job_data.params or {}).get("pinned_gpus"))
        req_gpu_count = resolve_requested_gpu_count(job_data.model_id, job_data.params)
        if is_pool_execution_target:
            if execution_parent is not None:
                raise HTTPException(
                    status_code=422,
                    detail="Child execution_target_id must match the parent Job",
                )
            if job_data.pinned_gpu is not None or req_pinned_gpus:
                raise HTTPException(
                    status_code=422,
                    detail="pinned_gpu / pinned_gpus cannot be used with a worker pool target",
                )
        else:
            selected_execution_target = await session.get(
                ExecutionTarget,
                target_id_str,
                populate_existing=True,
            )
            if selected_execution_target is None or not target_eligible(selected_execution_target):
                raise HTTPException(
                    status_code=422,
                    detail="execution_target_id is not an active ready execution target",
                )
            target_gpu_count = int((selected_execution_target.capabilities or {}).get("gpu_count") or 0)
            if req_gpu_count > 1 and target_gpu_count > 0 and req_gpu_count > target_gpu_count:
                raise HTTPException(
                    status_code=422,
                    detail=f"Requested {req_gpu_count} GPUs exceeds target '{target_id_str}' capacity (gpu_count={target_gpu_count})",
                )
            if job_data.pinned_gpu is not None:
                if job_data.pinned_gpu < 0 or job_data.pinned_gpu >= target_gpu_count:
                    raise HTTPException(
                        status_code=422,
                        detail=f"pinned_gpu {job_data.pinned_gpu} is outside target '{target_id_str}' GPU inventory (gpu_count={target_gpu_count})",
                    )
            if req_pinned_gpus and any(g < 0 or g >= target_gpu_count for g in req_pinned_gpus):
                raise HTTPException(
                    status_code=422,
                    detail=f"pinned_gpus {req_pinned_gpus} is outside target '{target_id_str}' GPU inventory (gpu_count={target_gpu_count})",
                )
        if execution_parent is not None:
            if not inherited_source_revision or not inherited_source_tree:
                raise HTTPException(
                    status_code=409,
                    detail="Remote parent Job is missing its immutable source identity",
                )
        else:
            try:
                from services.remote_execution.bundle import current_source_identity

                inherited_source_revision, inherited_source_tree = current_source_identity()
            except Exception as exc:
                logger.exception("Unable to capture the remote Job source identity")
                raise HTTPException(
                    status_code=503,
                    detail="Committed BMS source identity is unavailable",
                ) from exc
    job_data = await _prepare_remote_model_request(
        job_data,
        normalized_model_id,
        normalized_mode,
        selected_execution_target if selected_execution_target is not None else (job_data.execution_target_id if requires_remote_contract else None),
        original_requested_params,
    )

    bc2_action_source = None
    bc2_action_prepared = False
    if normalized_model_id == 'bindcraft2':
        from services.bindcraft2_runtime import NATIVE_ACTIONS
        if normalized_mode in NATIVE_ACTIONS:
            # Resolve the source and native options before preparing review bytes.
            # Scientific lineage does not imply placement inheritance.
            job_data.params = normalize_job_request(job_data).params
            source_id = job_data.params.get('bc2_source_job_id')
            bc2_action_source = await session.get(Job, source_id) if source_id else None
            if bc2_action_source is None:
                raise HTTPException(status_code=404, detail='BC2 native action source Job not found')
            if bc2_action_source.model_id != 'bindcraft2' or not bc2_action_source.output_dir:
                raise HTTPException(status_code=422, detail='BC2 native actions require a BC2 source Job output')
            if (job_data.params.get('resume_source_dir') or job_data.params.get('mutagenesis_variants')
                    or job_data.params.get('num_parallel_jobs', 1) not in (None, 1)):
                raise HTTPException(status_code=422, detail='BC2 native actions own one new Job output')
            job_data.params['lineage_root_job_id'] = bc2_action_source.lineage_root_job_id or bc2_action_source.id
            job_data.params['selection_source_job_id'] = bc2_action_source.id
            job_data.params['selection_source_type'] = 'native_campaign'
            if normalized_mode != 'resume':
                job_data.pinned_gpu = None
            if job_data.params.get('bc2_compilation'):
                try:
                    prepared_id, prepared_output = _bc2_prepared_action_output(job_data.params, normalized_mode)
                except (OSError, ValueError, KeyError) as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                if isinstance(_preallocated_job_id, str) and _preallocated_job_id != prepared_id:
                    raise HTTPException(status_code=409, detail='BC2 prepared Job identity changed')
                prepared_rel = _portable_storage_path(prepared_output)
                existing_owner = await session.scalar(select(Job.id).where(
                    (Job.id == prepared_id)
                    | (Job.output_dir == str(prepared_output))
                    | (Job.output_dir == prepared_rel)
                ).limit(1))
                if existing_owner is not None:
                    raise HTTPException(status_code=409, detail='BC2 prepared output already belongs to a Job')
                _preallocated_job_id = prepared_id
                bc2_action_prepared = True
            elif requires_remote_contract:
                # Allocate through the existing controller-only identity seam.
                # The response contains a receipt reference, not a writable output
                # override. Approval must bind these exact already-prepared bytes.
                from services.bindcraft2_launch import materialize_native_action
                from services.bindcraft2_publication import published_campaign_immutable
                from services.storage_paths import resolve_storage_path
                if not isinstance(_preallocated_job_id, str):
                    _preallocated_job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'bms-bc2-action:' + str(uuid.uuid4())))
                output = _standard_job_output_dir(job_data.name, '', _preallocated_job_id).resolve()
                try:
                    job_data.params.update(await asyncio.to_thread(
                        materialize_native_action, resolve_storage_path(bc2_action_source.output_dir), output,
                        operation=normalized_mode, options=job_data.params.get('bc2_action_options', {}),
                        source_job_id=bc2_action_source.id,
                        source_campaign_immutable=published_campaign_immutable(bc2_action_source)))
                except (OSError, ValueError) as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                job_data.execution_plan_approval = None
                _require_prepared_remote_review(job_data, {'source_job_id': bc2_action_source.id})
            elif not isinstance(_preallocated_job_id, str):
                # Same-name local actions must not share a timestamp output.
                _preallocated_job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'bms-bc2-action:' + str(uuid.uuid4())))

    if requires_remote_contract:
        approval_request.execution_target_id = job_data.execution_target_id
        if isinstance(_approved_execution_plan, ApprovedExecutionPlan):
            from component_runtime import canonical_bytes
            if canonical_bytes(approval_request.model_dump(mode='json')) != _approved_execution_plan.request_json:
                raise HTTPException(status_code=409, detail='Trusted native preview request changed')
            execution_preview = json.loads(_approved_execution_plan.preview_json)
            if 'expansion_approval' in execution_preview:
                from services.declared_job_expansion import approve_derived
                expansion_parent = await session.get(Job, execution_preview['expansion_approval']['parent_job_id'])
                if expansion_parent is None:
                    raise HTTPException(status_code=409, detail='Reviewed expansion parent is unavailable')
                try:
                    refreshed = await approve_derived(approval_request, expansion_parent, session)
                except (ValueError, OSError) as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                if refreshed.preview_json != _approved_execution_plan.preview_json:
                    raise HTTPException(status_code=409, detail='Derived child inputs or plan changed before admission')
        elif job_data.execution_plan_approval:
            # Execution plan approval is opt-in: validate when explicitly supplied,
            # without blocking submissions that omit the approval digest.
            try:
                from services.declared_job_expansion import declarations
                expansions = await declarations(approval_request, session, lock=True)
                execution_preview = await asyncio.to_thread(_execution_plan_preview, approval_request, expansions)
            except (ValueError, OSError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if execution_preview is not None:
            if not execution_preview['admissible']:
                raise HTTPException(status_code=422, detail={'message': 'Selected execution plan is unsupported', 'blockers': execution_preview['blockers']})
            if (not isinstance(_approved_execution_plan, ApprovedExecutionPlan)
                    and execution_preview['approval_digest'] != job_data.execution_plan_approval):
                raise HTTPException(status_code=409, detail='Execution plan approval is stale; preview and approve the current request')
            source = execution_preview['plan']['source_identity']
            if (source['revision'], source['tree']) != (inherited_source_revision, inherited_source_tree):
                raise HTTPException(status_code=409, detail='Execution preview source changed before admission')
    if normalized_model_id == "protein_modification_experimental" and normalized_mode == "region_redesign":
        try:
            job_data.params = normalize_plr_structure_validators(job_data.params or {})
            job_data.params = normalize_plr_input_pdb_path(job_data.params, resolve_relative=resolve_allowed_path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        input_pdb = (job_data.params or {}).get("input_pdb")
        if isinstance(input_pdb, str) and input_pdb.strip() and not Path(input_pdb).is_file():
            raise HTTPException(
                status_code=422,
                detail=f"PLR input_pdb provisioned file is missing: {input_pdb}",
            )
    if normalized_model_id == "molecular_dynamics" and normalized_mode == "analyze" and _md_analysis_gpu_requested(job_data):
        raise _md_analysis_error(
            "MD_ANALYSIS_GPU_FORBIDDEN",
            "MD analysis children are CPU-only and cannot request a GPU assignment.",
        )
    if normalized_model_id == "conformational_mapping":
        raise HTTPException(
            status_code=403,
            detail=(
                "Generic conformational-mapping launch is disabled: this endpoint has no "
                "authenticated principal or server-owned artifact registry. Use a separately "
                "authorized typed/internal launcher."
            ),
        )
    if normalized_model_id in retired_model_ids or normalized_mode in retired_modes:
        raise HTTPException(status_code=410, detail="This retired workflow has been permanently removed.")
    if normalized_model_id == "caliby_experimental":
        from services.caliby_native import SUPPORTED_MODES
        if normalized_mode not in SUPPORTED_MODES:
            raise HTTPException(410, detail="Historical Caliby design mode remains retired")
    reserved_review_keys = {
        "review_profile_id",
        "review_contract_version",
        "review_contract_source",
        "review_role_map",
        "review_artifact_manifest",
    }
    forged_review_keys = sorted(reserved_review_keys.intersection(job_data.params or {}))
    if forged_review_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Review authority fields are server-controlled: {', '.join(forged_review_keys)}",
        )
    registry = get_registry()

    # Keep model schema in sync with disk changes during long-lived API sessions.
    try:
        registry.reload()
    except Exception as e:
        logger.warning(f"Failed to reload model registry before validation: {e}")

    if normalized_model_id == "protein_modification_experimental" and normalized_mode == "region_redesign":
        _validate_plr_validator_availability(registry, job_data.params or {})

    if job_data.model_id == "nanopore" and not ont_submission_trust.is_trusted_ont_job_creation():
        raise HTTPException(
            status_code=422,
            detail="Nanopore jobs must be submitted through the typed /api/ont/ngs submission endpoints",
        )
    capability_digest: str | None = None
    if job_data.model_id == "nanopore":
        capability_digest = ont_submission_trust.alignment_capability_digest()
        if not capability_digest or len(capability_digest) != 64:
            raise HTTPException(status_code=500, detail="trusted Nanopore submission is missing alignment authorization")

    normalized_request = normalize_job_request(
        job_data, registry=registry, md_input_resolver=md_input_resolver,
    )
    job_data.params = normalized_request.params
    if normalized_model_id in {'family_msa_protein', 'family_msa_nucleic'}:
        job_data.model_id, job_data.mode = normalized_request.model_id, normalized_request.mode
    is_mutagenesis = 'mutagenesis_variants' in job_data.params

    _validate_protenix_template_requirements(job_data.model_id, job_data.params)
    _validate_protenix_checkpoint_requirements(job_data.model_id, job_data.params)
    _validate_opendde_checkpoint_requirements(job_data.model_id, job_data.params, mode=job_data.mode)
    _validate_fampnn_checkpoint_requirements(job_data.model_id, job_data.params)
    _validate_antibody_runtime_paths(job_data.model_id, job_data.params)
    md_parent_attempt = None
    if normalized_model_id == "molecular_dynamics" and normalized_mode == "analyze":
        md_parent_attempt = await _validate_md_analysis_child(job_data, session)

    try:
        scientific_revision = scientific_contract.admission_revision(
            normalized_model_id, normalized_mode, params=job_data.params,
        )
        if scientific_revision == 1 and normalized_model_id in {'boltzgen', 'boltzgen_child'}:
            from services.boltzgen_request_compatibility import compile_boltzgen_settings
            job_data.params = compile_boltzgen_settings(job_data.params, mode=normalized_mode)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    child = await _find_reusable_child(session, job_data)
    if child is not None:
        return child

    # New declarations are compiled only after historical-child reuse has
    # returned, but before any new job/output directory can be written.
    try:
        from services.fampnn_policy_admission import compile_declaration
        fampnn_declaration = None
        if scientific_revision is None and job_data.fampnn_analysis_overrides is not None:
            raise ValueError('FA-MPNN analysis overrides require a supported core-protein caller')
        if scientific_revision is not None:
            scientific_parent = await session.get(Job, job_data.parent_job_id) if job_data.parent_job_id else None
            fampnn_declaration = compile_declaration(
                normalized_model_id, normalized_mode, job_data.params,
                job_data.fampnn_analysis_overrides.model_dump() if job_data.fampnn_analysis_overrides is not None else None,
                parent=scientific_parent,
            )
            if normalized_model_id == 'fampnn_child' and fampnn_declaration and 'materialization' in fampnn_declaration:
                settings = fampnn_declaration['materialization']['settings']
                for key, value in settings.items():
                    if key in job_data.params and job_data.params[key] != value:
                        raise ValueError(f'child {key} conflicts with parent declaration')
                job_data.params.update(settings)
                job_data.params['fampnn_constraint_mode'] = 'antibody'
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Detect complex components for logging (info level)
    if 'complex_components' in job_data.params:
        logger.info(f"Job contains {len(job_data.params['complex_components'])} complex components")

    # ═══════════════════════════════════════════════════════════════════════════
    # FORCE FLAGS FOR RFANTIBODY BACKBONE MODE
    # ═══════════════════════════════════════════════════════════════════════════
    if job_data.params.get('rfd_mode') == 'rfantibody_backbone':
        job_data.params['seq_design_fampnn'] = False
        job_data.params['seq_design_antifold'] = False
        job_data.params['seq_design_proteinmpnn'] = False
        job_data.params['seq_design_caliby'] = False
        job_data.params['run_structure_validation'] = False
        job_data.params['run_immunogenicity_scoring'] = False
        job_data.params['run_maturation'] = False
        logger.info("[QUEUE] rfantibody_backbone mode detected. Silencing downstream validation flags.")

    # ═══════════════════════════════════════════════════════════════════════════
    # JOB MULTIPLIER: Create N separate jobs for multi-GPU distribution
    # ═══════════════════════════════════════════════════════════════════════════

    # Check for mutagenesis batch submission (variants array)
    # This allows a single API call to create MSA batch job + N inference jobs
    mutagenesis_variants = job_data.params.pop('mutagenesis_variants', None)

    # Extract num_parallel_jobs (job multiplier) and remove from params passed to Nextflow
    # This way each individual Nextflow run does 1 simulation, but we create N jobs
    num_jobs = job_data.params.pop('num_parallel_jobs', 1)
    if mutagenesis_variants and len(mutagenesis_variants) > 0:
        # Mutagenesis mode: num_jobs = number of variants
        num_jobs = len(mutagenesis_variants)
        logger.info(f"[MUTAGENESIS] Detected {num_jobs} variants in batch submission")
    elif num_jobs is None or num_jobs < 1:
        num_jobs = 1
    if job_data.model_id == "nanopore" and num_jobs != 1:
        raise HTTPException(status_code=422, detail="Nanopore submissions must create exactly one authorized job")

    # ColabFold API is the default for supported structure-prediction jobs.
    # Local search is disabled; API batch admission remains fail-closed.
    default_msa_provider = _default_msa_provider_for_job(job_data.model_id, job_data.mode)
    msa_provider = str(job_data.params.get("msa_provider", default_msa_provider) or default_msa_provider).strip().lower()
    if msa_provider not in {"", "colabfold_api", "neurosnap_api"}:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid msa_provider '{msa_provider}'. Enabled search backends: colabfold_api, neurosnap_api; local search is disabled.",
        )
    if msa_provider:
        job_data.params["msa_provider"] = msa_provider

    from services.msa_policy import requires_msa_search
    if msa_provider in {"colabfold_api", "neurosnap_api"} and requires_msa_search(job_data.model_id, job_data.params):
        if not _supports_api_msa_launch(job_data.model_id, job_data.mode, job_data.params, execution_preview):
            raise HTTPException(
                status_code=422,
                detail=(
                    "API MSA preparation is supported for "
                    "structure launches (boltz2/protenix/opendde/esmfold2 predict|complex, "
                    "boltz_cp_experimental design)."
                ),
            )
        # Each canonical variant uses the same hosted launch preparation as a
        # direct Job. Never create a legacy local-search MSA batch for it.
        from services.msa_provider_setup import preflight_msa_provider
        try:
            preflight_msa_provider(job_data.model_id, job_data.params)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    validated_variant_params = None
    if is_mutagenesis and scientific_revision is not None:
        # Validate the complete expansion before even the MSA dependency row is
        # added. Keep legacy/out-of-scope batch admission behavior unchanged.
        if mutagenesis_variants:
            if not isinstance(mutagenesis_variants, list) or any(
                not isinstance(variant, dict) for variant in mutagenesis_variants
            ):
                raise HTTPException(status_code=422, detail="mutagenesis_variants must contain parameter objects")
            validated_variant_params = [
                _mutagenesis_variant_job_params(job_data.params, variant, i)
                for i, variant in enumerate(mutagenesis_variants)
            ]
        for generated_params in validated_variant_params or [job_data.params]:
            errors = registry.validate_job_params(
                job_data.model_id, job_data.mode,
                _normalize_boltz_cp_params_for_validation(job_data.model_id, generated_params),
            )
            if errors:
                raise HTTPException(status_code=422, detail={"validation_errors": errors})
            _validate_protenix_template_requirements(job_data.model_id, generated_params)
            _validate_protenix_checkpoint_requirements(job_data.model_id, generated_params)
            _validate_opendde_checkpoint_requirements(job_data.model_id, generated_params, mode=job_data.mode)
            _validate_fampnn_checkpoint_requirements(job_data.model_id, generated_params)
            _validate_antibody_runtime_paths(job_data.model_id, generated_params)

    preallocated_job_id = _preallocated_job_id if isinstance(_preallocated_job_id, str) else None
    if preallocated_job_id is not None:
        if num_jobs != 1 or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
            preallocated_job_id,
        ):
            raise HTTPException(status_code=500, detail="Invalid internal preallocated Job identity")

    # Create output directory (base for all jobs in batch). Internal typed
    # launchers use the deterministic Job ID so concurrent idempotent callers
    # cannot leave timestamp-split loser directories outside the DB transaction.
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    is_md_launch = job_data.model_id == "molecular_dynamics" and job_data.mode == "simulate"
    md_output_dir_created = False
    if is_md_launch:
        try:
            md_output_path, md_output_dir_created = _prepare_md_output_dir(
                job_data.name, timestamp, preallocated_job_id,
            )
        except MDLaunchError as exc:
            _raise_md_launch_http_error(exc)
        base_output_dir = str(md_output_path)
        if isinstance(_md_output_creation, dict):
            _md_output_creation.update({"path": md_output_path, "created": md_output_dir_created})
    else:
        # Presentation-only names must not split one deterministic Job's
        # filesystem ownership across concurrent equivalent requests.
        base_output_dir = str(
            _standard_job_output_dir(job_data.name, timestamp, preallocated_job_id)
        )
        os.makedirs(base_output_dir, exist_ok=True)

    # Extract sequence length for VRAM estimation (same for all jobs in batch).
    sequence_length = _resolve_job_sequence_length(
        job_data.sequence_length,
        job_data.params,
    )

    # Estimate VRAM based on model type
    from services.gpu_orchestrator import estimate_vram, estimate_protenix_tokens
    estimate_model_id = job_data.model_id
    if job_data.mode == "maturation_child":
        estimate_model_id = "maturation_child"
    if estimate_model_id in {"protenix", "opendde"} or (
        estimate_model_id in {"boltz", "boltz2", "boltz_batch"}
        and isinstance(job_data.params, dict)
        and job_data.params.get("complex_components")
    ):
        sequence_length = estimate_protenix_tokens(job_data.params, sequence_length)
    vram_estimate = estimate_vram(estimate_model_id, sequence_length, job_data.params)
    if (successor_source is not None and successor_source.awaiting_stage == "post_structure_validation"
            and job_data.params.get("plr_validation_input_pdbs")):
        # The native remaining plan is FinalizeProteinLocalSelectedResults:
        # byte publication only, not a second designer/validator GPU launch.
        vram_estimate = 0
        job_data.pinned_gpu = None

    # Family alignment never requests a GPU, even when a cloned request has a pin.
    if normalized_model_id in {'family_msa_protein', 'family_msa_nucleic'}:
        job_data.pinned_gpu = None
        for key in ('gpu_id', 'pinned_gpu', 'pinned_gpus', 'cpus_per_gpu'):
            job_data.params.pop(key, None)

    # ─── CPU-only override: orchestration/launcher jobs should not consume GPU slots ─────
    if is_antibody_pipeline_mode(job_data.mode) and str(job_data.params.get("parallel_mode") or "").strip().lower() == "full_orchestrator":
        vram_estimate = 0
        job_data.pinned_gpu = None
        logger.info(f"[QUEUE] Orchestrator parent job '{job_data.name}': CPU-only launcher, vram_estimate=0")
    if bc2_action_source is not None and normalized_mode != 'resume':
        vram_estimate = 0
        job_data.pinned_gpu = None
    if job_data.model_id == "molecular_dynamics" and job_data.mode == "analyze":
        vram_estimate = 0
        job_data.pinned_gpu = None
        logger.info(f"[QUEUE] MD {job_data.mode} job '{job_data.name}': CPU-only, vram_estimate=0")

    # ─── CPU-only override: FASTQ-only nanopore jobs don't need a GPU ─────
    if job_data.model_id == "nanopore" and isinstance(job_data.params, dict):
        has_pod5 = bool((job_data.params.get("pod5_dir") or "").strip())
        has_bam = bool((job_data.params.get("bam_path") or "").strip())
        has_fastq = bool((job_data.params.get("fastq_path") or "").strip())
        if has_fastq and not has_pod5 and not has_bam:
            vram_estimate = 0
            job_data.pinned_gpu = None
            logger.info(f"[QUEUE] FASTQ-only nanopore job '{job_data.name}': CPU-only, vram_estimate=0")
        elif str(job_data.params.get("dorado_device") or "").strip().lower() == "cpu":
            vram_estimate = 0
            job_data.pinned_gpu = None
            logger.info(f"[QUEUE] CPU Dorado nanopore job '{job_data.name}': vram_estimate=0")

    # Generate batch_id if creating multiple jobs
    batch_id = str(uuid.uuid4()) if num_jobs > 1 or original_requested_params.get('mutation_seed_refinement_trigger') else None
    batch_name = job_data.name if num_jobs > 1 else None

    # ═══════════════════════════════════════════════════════════════════════════
    # MSA BATCH JOB: For multi-sequence jobs, create MSA job first
    # ═══════════════════════════════════════════════════════════════════════════
    msa_job = _create_batch_msa_job(
        session, job_data, num_jobs, mutagenesis_variants, msa_provider, base_output_dir,
        batch_id, batch_name, inherited_source_revision, inherited_source_tree)

    logger.info(f"[QUEUE] Creating {num_jobs} job(s) for '{job_data.name}': model={job_data.model_id}, seq_len={sequence_length}, vram_est={vram_estimate}MB")

    created_jobs = []
    first_job = None

    for i in range(num_jobs):
        job_id = preallocated_job_id or str(uuid.uuid4())

        # For multiple jobs: use sim_1, sim_2, etc. subdirectories (or variant names for mutagenesis)
        if mutagenesis_variants and i < len(mutagenesis_variants):
            # Mutagenesis mode: use variant name and sequence
            variant = mutagenesis_variants[i]
            job_name = f"{job_data.name}_{variant.get('name', f'var_{i+1}')}"
            output_dir = str(Path(base_output_dir) / variant.get('name', f'var_{i+1}'))
            job_params = (dict(validated_variant_params[i]) if validated_variant_params is not None
                          else _mutagenesis_variant_job_params(job_data.params, variant, i))
        elif num_jobs > 1:
            job_name = f"{job_data.name}_sim{i+1}"
            output_dir = str(Path(base_output_dir) / f"sim_{i+1}")
            job_params = job_data.params
        else:
            job_name = job_data.name
            output_dir = base_output_dir
            job_params = dict(job_data.params)

        job_params = await _materialize_job_inputs(
            job_params, job_id, output_dir, normalized_model_id, normalized_mode, execution_preview,
            original_requested_params, bc2_action_source, bc2_action_prepared)

        if is_md_launch:
            try:
                job_params = materialize_md_job_spec(
                    params=job_params,
                    job_id=job_id,
                    output_dir=Path(output_dir),
                    resolve_runtime_path=md_input_resolver,
                )
            except (
                MDLaunchError,
                ChemistryCatalogError,
                ChemistryProfileSelectionError,
                OSError,
                SchemaError,
                ValueError,
            ) as exc:
                _cleanup_call_owned_md_output(
                    Path(base_output_dir),
                    created=md_output_dir_created,
                )
                _raise_md_launch_http_error(exc)
            job_params["job_name"] = job_name
            from services.gpu_orchestrator import md_root_vram_estimate
            vram_estimate = md_root_vram_estimate(job_params, vram_estimate,
                selected_plan=execution_preview['plan'] if execution_preview is not None else None)

        if isinstance(job_params, dict):
            job_params = _ensure_job_resume_identity(
                job_name=job_name,
                job_id=job_id,
                model_id=job_data.model_id,
                mode=job_data.mode,
                params=job_params,
            )
            resume_source_dir = _managed_resume_output_dir(job_params.get("resume_source_dir"))
            if resume_source_dir and num_jobs == 1:
                output_dir = resume_source_dir

        if msa_job:
            sequence_for_hash = str(job_params.get('sequence') or job_params.get('sequence_input') or '')
            reference_for_hash = str(job_data.params.get('msa_reference_sequence') or '')
            hash_source = reference_for_hash or sequence_for_hash
            if hash_source:
                job_params = {
                    **job_params,
                    'msa_sequence_hash': hashlib.sha256(hash_source.encode()).hexdigest(),
                }

        provenance_lineage_root = _coerce_nonempty_text(
            job_params.get("lineage_root_job_id")
            or job_params.get("iteration_source_root_job_id")
            or job_params.get("resume_root_job_id")
            or job_data.parent_job_id
            or job_id
        )
        provenance_stage_family, provenance_stage_mode = _derive_job_stage_tags(
            job_data.model_id,
            job_data.mode,
            job_params if isinstance(job_params, dict) else {},
            job_data.child_stage,
        )
        provenance_selection_scope = _build_selected_loop_scope(job_params if isinstance(job_params, dict) else {})
        provenance_selection_source_type = _coerce_nonempty_text(
            job_params.get("selection_source_type") if isinstance(job_params, dict) else None
        )
        provenance_selection_source_job_id = _coerce_nonempty_text(
            job_params.get("selection_source_job_id")
            if isinstance(job_params, dict)
            else None
        ) or _coerce_nonempty_text(
            job_params.get("iteration_source_job_id") if isinstance(job_params, dict) else None
        ) or _coerce_nonempty_text(job_data.parent_job_id)
        provenance_selection_dataset_name = _coerce_nonempty_text(
            job_params.get("selection_dataset_name") if isinstance(job_params, dict) else None
        )
        provenance_source_stage_job_id = _coerce_nonempty_text(
            job_params.get("source_stage_job_id") if isinstance(job_params, dict) else None
        ) or _coerce_nonempty_text(
            job_params.get("selected_input_source_job_id") if isinstance(job_params, dict) else None
        )
        provenance_source_stage_family = _normalize_stage_family(
            job_params.get("source_stage_family") if isinstance(job_params, dict) else None
        ) or _normalize_stage_family(
            job_params.get("selected_input_stage_family") if isinstance(job_params, dict) else None
        )
        provenance_source_stage_mode = _normalize_stage_family(
            job_params.get("source_stage_mode") if isinstance(job_params, dict) else None
        ) or _normalize_stage_family(
            job_params.get("selected_input_stage_mode") if isinstance(job_params, dict) else None
        )
        provenance_source_selection_manifest_path = _coerce_nonempty_text(
            job_params.get("source_selection_manifest_path") if isinstance(job_params, dict) else None
        ) or _coerce_nonempty_text(
            job_params.get("selected_input_manifest") if isinstance(job_params, dict) else None
        )
        provenance_source_selection_count = _coerce_positive_int(
            job_params.get("source_selection_count") if isinstance(job_params, dict) else None
        )
        provenance_selected_input_artifact_class = normalize_antibody_artifact_class(
            job_params.get("selected_input_artifact_class") if isinstance(job_params, dict) else None
        )
        provenance_selected_input_schema_version = normalize_antibody_pipeline_contract_version(
            job_params.get("selected_input_schema_version") if isinstance(job_params, dict) else None
        )
        if selected_structure_identity and not job_data.parent_job_id:
            provenance_lineage_root = selected_structure_identity.get('lineage_root_job_id') or provenance_lineage_root
            provenance_selection_source_job_id = selected_structure_identity.get('owner_job_id')
            provenance_source_stage_job_id = provenance_selection_source_job_id
            provenance_selection_source_type = (
                'native_sequence' if selected_structure_identity.get('kind') == 'native_sequence' else 'structure'
            )
            provenance_source_selection_count = 1
        provenance_payload = {
            "job_id": job_id,
            "job_name": job_name,
            "model_id": job_data.model_id,
            "mode": job_data.mode,
            "ont_request_workflow_id": job_params.get("ont_request_workflow_id") if isinstance(job_params, dict) else None,
            "ont_workflow_id": job_params.get("ont_workflow_id") if isinstance(job_params, dict) else None,
            "ont_model_mode": job_params.get("ont_model_mode") if isinstance(job_params, dict) else None,
            "ont_input_mode": job_params.get("ont_input_mode") if isinstance(job_params, dict) else None,
            "ont_input_provenance": job_params.get("ont_input_provenance") if isinstance(job_params, dict) else None,
            "parent_job_id": job_data.parent_job_id,
            "child_stage": job_data.child_stage,
            "lineage_root_job_id": provenance_lineage_root,
            "stage_family": provenance_stage_family,
            "stage_mode": provenance_stage_mode,
            "selection_source_type": provenance_selection_source_type,
            "selection_source_job_id": provenance_selection_source_job_id,
            "selection_dataset_name": provenance_selection_dataset_name,
            "selected_loop_scope": provenance_selection_scope,
            "source_stage_job_id": provenance_source_stage_job_id,
            "source_stage_family": provenance_source_stage_family,
            "source_stage_mode": provenance_source_stage_mode,
            "source_selection_manifest_path": provenance_source_selection_manifest_path,
            "source_selection_count": provenance_source_selection_count,
            "selected_input_artifact_class": provenance_selected_input_artifact_class,
            "selected_input_schema_version": provenance_selected_input_schema_version,
            "iteration_action": job_params.get("iteration_action") if isinstance(job_params, dict) else None,
        }
        if md_parent_attempt is not None:
            provenance_payload["md_parent_attempt"] = list(md_parent_attempt)
        if job_data.model_id == "nanopore":
            provenance_payload[alignment_access.PROVENANCE_DIGEST_KEY] = capability_digest
            provenance_payload[alignment_access.PROVENANCE_SCHEME_KEY] = alignment_access.SCHEME

        if job_params.get("resume_source_dir") and num_jobs == 1:
            # Recheck at the write boundary; never mkdir a missing resume root.
            output_dir = _managed_resume_output_dir(job_params["resume_source_dir"])
        else:
            os.makedirs(output_dir, exist_ok=True)

        # Determine queue status: if MSA job exists, this job waits for it
        initial_queue_status = 'pending_msa' if msa_job else 'queued'
        parent_msa_id = msa_job.id if msa_job else None

        # Use parent_job_id from request (spawn-wait-collect) or MSA parent
        effective_parent_id = job_data.parent_job_id or parent_msa_id

        # Use batch_id/batch_name from request if provided (child jobs), else use local values
        effective_batch_id = job_data.batch_id or batch_id
        effective_batch_name = job_data.batch_name or batch_name

        # Use sequence_length from request if provided (child jobs)
        effective_seq_length = job_data.sequence_length or sequence_length

        job_params, provenance_payload = scientific_contract.admitted_payload(
            job_params, provenance_payload, scientific_revision,
        )
        if fampnn_declaration is not None:
            from copy import deepcopy
            job_params['fampnn_analysis_declaration'] = deepcopy(fampnn_declaration)
            provenance_payload['fampnn_analysis_declaration'] = deepcopy(fampnn_declaration)

        if any(key in job_params for key in ('msa_provider', 'protenix_msa_backend', 'opendde_msa_backend')):
            from services.msa_policy import POLICY
            provenance_payload['msa_search_policy'] = {
                'revision': POLICY['revision'],
                'requested': {key: original_requested_params[key] for key in
                              ('msa_provider', 'protenix_msa_backend', 'opendde_msa_backend') if key in original_requested_params},
                'effective': {key: job_params[key] for key in
                              ('msa_provider', 'protenix_msa_backend', 'opendde_msa_backend') if key in job_params},
                'disclosure': POLICY['disclosure'],
                'provider_database_version': None,
            }

        # The existing compiler provenance slot carries request origin for every
        # supported typed workflow, not only core-protein scientific revisions.
        # In particular MD materialization and NGS path normalization must not
        # replace the submitted settings with scheduler-effective values.
        provenance_payload['core_protein_requested_params'] = _compact_requested_params(original_requested_params)
        provenance_payload['parameter_diagnostics'] = get_registry().parameter_diagnostics(
            job_data.model_id, original_requested_params)
        if job_data.source_structure is not None:
            provenance_payload['source_structure'] = job_data.source_structure.model_dump(mode='json', exclude_none=True)
            provenance_payload['source_structure_identity'] = selected_structure_identity
        parent_return_meta = _synthesize_parent_return_metadata(
            job_data, selected_structure_identity, continuation_return_to
        )
        if parent_return_meta is not None:
            provenance_payload['parent_return'] = parent_return_meta
            if parent_return_meta.get('return_to'):
                provenance_payload['return_to'] = parent_return_meta['return_to']
        if job_data.binder_round is not None:
            provenance_payload['binder_round_request'] = job_data.binder_round.model_dump(mode='json')
        if job_data.sequence_design is not None:
            provenance_payload['sequence_design_request'] = job_data.sequence_design.model_dump(mode='json')
        if round_step_metadata is not None:
            provenance_payload['binder_round_step'] = deepcopy(round_step_metadata)
            # A retained invocation owns ancestry independently of native params.
            provenance_lineage_root = round_step_metadata['root_job_id']
            provenance_source_stage_job_id = round_step_metadata['source_job_id']
            provenance_selection_source_job_id = round_step_metadata['source_job_id']
            provenance_source_selection_count = len(round_step_metadata.get('source_refs') or [round_step_metadata.get('source_ref')])
            if round_step_metadata.get('kind') == 'general_sequence_design':
                # Server-bound retained step owns ancestry even for native models
                # whose closed scientific request has no lineage parameters.
                provenance_lineage_root = round_step_metadata['root_job_id']
                provenance_source_stage_job_id = round_step_metadata['source_job_id']
                provenance_selection_source_job_id = round_step_metadata['source_job_id']
                provenance_selection_source_type = 'selected_designs'
                provenance_source_selection_count = 1
                provenance_source_selection_manifest_path = round_step_metadata['source_binding']['selection_manifest']

        if is_pool_execution_target and job_data.execution_target_id:
            provenance_payload['requested_execution_target_id'] = str(job_data.execution_target_id)
        _attach_execution_approval(provenance_payload, job_data, job_params, output_dir,
                                   execution_preview, _approved_execution_plan)

        # Externalize large inline MSAs and oversized rosters to Tier-2 blobs before persisting.
        persisted_params = _externalize_oversized_rosters(
            _externalize_inline_msas_in_params(job_params)
        )
        stored_output_dir = _portable_storage_path(output_dir)
        stored_manifest_path = _portable_storage_path(provenance_source_selection_manifest_path)
        if stored_manifest_path is not None:
            provenance_payload['source_selection_manifest_path'] = stored_manifest_path

        # Create job record with queue fields
        job = Job(
            id=job_id,
            name=job_name,
            model_id=job_data.model_id,
            mode=job_data.mode,
            params={**persisted_params, "remote_result_policy": job_data.execution_policy.remote_result_policy},
            # Execution policy is persisted only after scientific admission.
            output_dir=stored_output_dir,
            status=JobStatus.QUEUED.value,
            # Batch grouping for job sets
            batch_id=effective_batch_id,
            batch_name=effective_batch_name,
            lineage_root_job_id=provenance_lineage_root,
            stage_family=provenance_stage_family,
            stage_mode=provenance_stage_mode,
            source_stage_job_id=provenance_source_stage_job_id,
            source_stage_family=provenance_source_stage_family,
            source_stage_mode=provenance_source_stage_mode,
            source_selection_manifest_path=stored_manifest_path,
            source_selection_count=provenance_source_selection_count,
            selected_input_artifact_class=provenance_selected_input_artifact_class,
            selected_input_schema_version=provenance_selected_input_schema_version,
            selection_source_type=provenance_selection_source_type,
            selection_source_job_id=provenance_selection_source_job_id,
            selection_dataset_name=provenance_selection_dataset_name,
            selected_loop_scope=provenance_selection_scope,
            provenance=({**(provenance_payload or {}), 'launch_context_id': _bound_launch_context_id}
                        if _bound_launch_context_id else provenance_payload),
            execution_target_id=job_data.execution_target_id,
            execution_source_revision=inherited_source_revision,
            execution_source_tree=inherited_source_tree,
            # GPU Orchestrator fields
            queue_status=initial_queue_status,
            vram_estimate_mb=vram_estimate,
            sequence_length=effective_seq_length,
            pinned_gpu=job_data.pinned_gpu,  # User-specified GPU pin from frontend
            priority=0,  # Default priority
            paused=False,
            retry_count=0,
            max_retries=2,
            oom_tolerance='allow',
            # Parent-child linking (spawn-wait-collect or MSA)
            parent_job_id=effective_parent_id,
            child_stage=job_data.child_stage,  # Stage identifier for filtering
            job_phase='inference',
        )
        await _persist_submitted_job(
            session, job, job_data, job_params, successor_source, successor_request_digest,
            successor_binding, execution_preview, original_requested_params, is_md_launch)
        created_jobs.append(job)

        if first_job is None:
            first_job = job

    if execution_preview is not None and execution_preview.get('declared_expansions'):
        from services.declared_job_expansion import retain
        retain(msa_job or first_job, created_jobs, execution_preview)

    if _commit is False:
        await session.flush()
    else:
        await session.commit()

    # Refresh first job for response
    if first_job is None:
        raise HTTPException(status_code=500, detail="Job creation produced no canonical Job")
    await session.refresh(first_job)

    if num_jobs > 1:
        logger.info(f"[BATCH] Created batch {batch_id[:8]}... with {num_jobs} jobs: {[j.name for j in created_jobs]}")

    # NOTE: Jobs are now launched by the GPU Orchestrator, not directly here
    # The orchestrator polls for queued jobs and assigns them to GPUs
    # based on VRAM availability and bin-packing algorithm.
    # Each job in the batch gets its own GPU assignment.

    return JobResponse(
        id=first_job.id,
        execution_stages=project_execution_stages(first_job),
        name=first_job.name,
        status=first_job.status,
        model_id=first_job.model_id,
        mode=first_job.mode,
        params=_public_job_params(first_job),
        created_at=first_job.created_at,
        started_at=first_job.started_at,
        completed_at=first_job.completed_at,
        output_dir=_public_job_output_dir(first_job),
        error_message=first_job.error_message,
        design_count=0,
        batch_id=first_job.batch_id,
        batch_name=first_job.batch_name,
        parent_job_id=first_job.parent_job_id,
        child_stage=first_job.child_stage,
        lineage_root_job_id=first_job.lineage_root_job_id,
        stage_family=first_job.stage_family,
        stage_mode=first_job.stage_mode,
        source_stage_job_id=first_job.source_stage_job_id,
        source_stage_family=first_job.source_stage_family,
        source_stage_mode=first_job.source_stage_mode,
        source_selection_manifest_path=first_job.source_selection_manifest_path,
        source_selection_count=first_job.source_selection_count,
        selected_input_artifact_class=first_job.selected_input_artifact_class,
        selected_input_schema_version=first_job.selected_input_schema_version,
        selection_source_type=first_job.selection_source_type,
        selection_source_job_id=first_job.selection_source_job_id,
        selection_dataset_name=first_job.selection_dataset_name,
        selected_loop_scope=first_job.selected_loop_scope,
        provenance=first_job.provenance,
        saved_selection_sets=_serialized_saved_review_filter_sets(first_job),
        pinned_gpu=first_job.pinned_gpu,
        execution_target_id=first_job.execution_target_id,
        execution_source_revision=first_job.execution_source_revision,
        execution_source_tree=first_job.execution_source_tree,
        execution_bundle_sha256=first_job.execution_bundle_sha256,
        remote_attempt_id=first_job.remote_attempt_id,
        remote_state=first_job.remote_state,
        awaiting_input=first_job.awaiting_input,
        awaiting_stage=first_job.awaiting_stage,
        awaiting_payload=first_job.awaiting_payload,
        decision_history=first_job.decision_history,
    )


_TYPED_MD_INTENT_AUTHORITY_FIELDS = frozenset(
    {
        "schema_version",
        "source_ref",
        "expected_source_sha256",
        "chemistry_profile_id",
        "chemistry_profile_sha256",
        "catalog_digest",
        "requested_settings",
    }
)


@dataclass(frozen=True, slots=True)
class TypedMdProjectLaunch:
    """Server-owned handoff from the sealed typed MD route to canonical Job creation."""

    request_schema_version: str
    intent: Mapping[str, Any]
    preview: Mapping[str, Any]
    preview_digest: str
    md_job_spec: Mapping[str, Any]
    source_token: str
    source_params: Mapping[str, Any] | None = None


def _canonical_typed_md_document(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _typed_md_adapter_error(message: str) -> LaunchContextError:
    return LaunchContextError(
        "launch_context_typed_md_adapter_invalid",
        message,
        status_code=409,
    )


async def _validated_typed_md_project_params(
    *,
    experiment_session: AsyncSession,
    context: Any,
    job_data: JobCreate,
    adapter: Any,
    md_input_resolver: Any,
) -> dict[str, Any]:
    """Bind current prepared MD authority to its server-compiled effective request."""

    if not isinstance(adapter, TypedMdProjectLaunch):
        raise _typed_md_adapter_error("Typed MD launch requires its sealed internal adapter.")
    if (
        adapter.request_schema_version != "bms.md.launch-request.v1"
        or job_data.model_id != "molecular_dynamics"
        or job_data.mode != "simulate"
        or job_data.launch_context_id != context.launch_context_id
        or not callable(md_input_resolver)
    ):
        raise _typed_md_adapter_error(
            "Typed MD adapter route, context, model, mode, or resolver authority is invalid."
        )

    intent = deepcopy(dict(adapter.intent))
    preview = deepcopy(dict(adapter.preview))
    md_job_spec = deepcopy(dict(adapter.md_job_spec))
    source_params = deepcopy(dict(adapter.source_params or {}))
    supplied_params = dict(job_data.params or {})
    native = intent.get("schema_version") == "bms.md.launch-intent.v2"
    if native:
        from services.md.starting_structures import MdNativeLaunchIntent
        authority_fields = set(MdNativeLaunchIntent.model_fields) - {
            "name", "launch_context_id", "execution_target_id", "execution_policy", "return_to",
        }
    else:
        authority_fields = _TYPED_MD_INTENT_AUTHORITY_FIELDS
    optional_navigation = {'return_to'}
    required_intent = authority_fields | {
        'name', 'launch_context_id', 'execution_target_id', 'execution_policy'}
    if not required_intent <= set(intent) or set(intent) - required_intent - optional_navigation:
        raise _typed_md_adapter_error("Typed MD intent authority is not the sealed schema.")
    from services.md.starting_structures import MdLaunchIntent, MdNativeLaunchIntent, StartingStructureSourceRef
    try:
        (MdNativeLaunchIntent if native else MdLaunchIntent).model_validate(intent)
    except ValueError as exc:
        raise _typed_md_adapter_error('Typed MD intent is invalid.') from exc
    if (
        intent.get("execution_target_id") != job_data.execution_target_id
        or intent.get("execution_policy") != job_data.execution_policy.model_dump(mode='json')
        or preview.get("execution_target_id") != intent.get("execution_target_id")
        or preview.get("execution_policy") != intent.get("execution_policy")
    ):
        raise _typed_md_adapter_error('Typed MD placement or execution policy changed after preview.')
    if (
        intent.get("schema_version") != ("bms.md.launch-intent.v2" if native else "bms.md.launch-intent.v1")
        or intent.get("launch_context_id") != context.launch_context_id
        or _canonical_typed_md_document(supplied_params)
        != _canonical_typed_md_document({**source_params, "md_job_spec": md_job_spec})
    ):
        raise _typed_md_adapter_error(
            "Typed MD request contains caller-owned or divergent server fields."
        )

    intent_authority = {
        key: intent[key] for key in authority_fields
    }
    source_ref = intent_authority.get("source_ref")
    preview_source = preview.get("source")
    preview_chemistry = preview.get("chemistry")
    effective_request = preview.get("effective_request")
    if not native and (
        not isinstance(source_ref, dict)
        or source_ref.get("kind") not in {"design", "candidate"}
        or not isinstance(source_ref.get("id"), str)
        or not source_ref["id"]
        or preview.get("schema_version") != "bms.md.launch-preview.v1"
        or preview.get("preview_digest") != adapter.preview_digest
        or not isinstance(preview_source, dict)
        or preview_source.get("source_ref") != source_ref
        or preview_source.get("sha256") != intent_authority["expected_source_sha256"]
        or preview.get("requested_settings") != intent_authority["requested_settings"]
        or not isinstance(preview_chemistry, dict)
        or preview_chemistry.get("profile_id") != intent_authority["chemistry_profile_id"]
        or preview_chemistry.get("profile_sha256")
        != intent_authority["chemistry_profile_sha256"]
        or preview_chemistry.get("catalog_digest") != intent_authority["catalog_digest"]
        or preview_chemistry.get("admitted") is not True
        or preview.get("blockers") != []
        or not isinstance(effective_request, dict)
    ):
        raise _typed_md_adapter_error(
            "Typed MD preview no longer matches its source, settings, profile, or catalog authority."
        )

    expected_execution = deepcopy(effective_request.get("execution"))
    if not isinstance(expected_execution, dict):
        raise _typed_md_adapter_error("Typed MD effective execution authority is invalid.")
    expected_execution.pop("placement_authority", None)
    expected_execution["gpu_id"] = "0"
    spec_input = md_job_spec.get("input")
    spec_chemistry = md_job_spec.get("chemistry")
    if not native and (
        set(md_job_spec)
        != {
            "schema",
            "job_id",
            "engine",
            "replicas",
            "random_seed",
            "input",
            "chemistry",
            "preparation",
            "stages",
            "execution",
        }
        or md_job_spec.get("schema") != "bms.md.job.v3"
        or md_job_spec.get("job_id") != "assigned-by-server"
        or not isinstance(spec_input, dict)
        or set(spec_input) != {"structure"}
        or spec_input.get("structure") != adapter.source_token
        or not isinstance(adapter.source_token, str)
        or not adapter.source_token.startswith("bms-md-starting-structure:")
        or not isinstance(spec_chemistry, dict)
        or spec_chemistry.get("profile_id") != intent_authority["chemistry_profile_id"]
        or spec_chemistry.get("profile_sha256")
        != intent_authority["chemistry_profile_sha256"]
        or spec_chemistry.get("catalog_digest") != intent_authority["catalog_digest"]
        or set(spec_chemistry)
        != {"profile_id", "profile_sha256", "catalog_digest", "requested_scope"}
        or not isinstance(spec_chemistry.get("requested_scope"), str)
        or not spec_chemistry["requested_scope"]
        or md_job_spec.get("engine") != effective_request.get("engine")
        or md_job_spec.get("replicas") != effective_request.get("replicas")
        or md_job_spec.get("random_seed") != effective_request.get("random_seed")
        or md_job_spec.get("preparation") != effective_request.get("preparation")
        or not isinstance(md_job_spec.get("stages"), list)
        or not md_job_spec.get("stages")
        or md_job_spec.get("execution") != expected_execution
    ):
        raise _typed_md_adapter_error(
            "Server-compiled MD v3 authority does not match the current typed preview."
        )

    if native:
        if (
            preview.get("schema_version") != "bms.md.launch-preview.v2"
            or preview.get("preview_digest") != adapter.preview_digest
            or preview.get("blockers") != []
            or md_job_spec.get("schema") != "bms.md.job.v3"
            or _canonical_typed_md_document(md_job_spec)
            != _canonical_typed_md_document(preview.get("effective_request"))
            or source_params.get("md_source_provenance", {}).get("native_input_identity")
            != preview.get("input_identity")
            or source_params.get("intent") != intent
        ):
            raise _typed_md_adapter_error("Native MD effective request or input identity changed after preview.")

    from experiment_models import (
        ExperimentAggregateHead,
        ExperimentRevision,
        ExperimentValidation,
        ExperimentWorkflowPreparation,
    )
    from services.md.native_launch import _launch_context_source_refs

    preparation = await experiment_session.get(
        ExperimentWorkflowPreparation, context.preparation_id
    )
    workflow = await experiment_session.get(ExperimentAggregateHead, context.workflow_id)
    revision = await experiment_session.get(
        ExperimentRevision, context.workflow_revision_id
    )
    domain = await experiment_session.get(
        ExperimentAggregateHead, context.domain_experiment_id
    )
    domain_revision = await experiment_session.get(
        ExperimentRevision,
        domain.current_revision_id if domain is not None else "",
    )
    validation = await experiment_session.get(
        ExperimentValidation,
        preparation.validation_resource_id if preparation is not None else "",
    )
    if (
        preparation is None
        or workflow is None
        or revision is None
        or domain is None
        or domain_revision is None
        or validation is None
        or preparation.resource_id != context.preparation_id
        or preparation.workspace_id != context.project_id
        or preparation.workflow_revision_id != context.workflow_revision_id
        or preparation.normalized_request_sha256 != context.normalized_request_sha256
        or preparation.validation_status != "valid"
        or preparation.validation_resource_id != context.validation_receipt_id
        or hashlib.sha256(preparation.validation_receipt_json.encode()).hexdigest()
        != context.validation_receipt_sha256
        or validation.subject_resource_id != preparation.resource_id
        or validation.outcome != "valid"
        or validation.receipt_json != preparation.validation_receipt_json
        or validation.receipt_sha256
        != hashlib.sha256(validation.receipt_json.encode()).hexdigest()
        or workflow.parent_id != context.domain_experiment_id
        or workflow.current_revision_id != context.workflow_revision_id
        or revision.subject_id != context.workflow_id
    ):
        raise _typed_md_adapter_error(
            "Typed MD context hierarchy, revision, preparation, or validation authority diverged."
        )
    try:
        normalized_request = json.loads(preparation.normalized_request_json)
        workflow_payload = json.loads(revision.canonical_payload)
        domain_payload = json.loads(domain_revision.canonical_payload)
        validation_receipt = json.loads(preparation.validation_receipt_json)
        scheduler_payload = json.loads(preparation.scheduler_payload_json)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise _typed_md_adapter_error(
            "Typed MD preparation is no longer current and usable."
        ) from exc
    if not all(
        isinstance(value, dict)
        for value in (
            normalized_request,
            workflow_payload,
            domain_payload,
            validation_receipt,
            scheduler_payload,
        )
    ):
        raise _typed_md_adapter_error("Typed MD prepared authority has an invalid shape.")
    scheduler = workflow_payload.get("scheduler")
    expected_params = scheduler.get("params") if isinstance(scheduler, dict) else None
    expected_science = ({key: value for key, value in expected_params.items()
                         if key not in optional_navigation} if isinstance(expected_params, dict) else None)
    bound_refs = _launch_context_source_refs(normalized_request, workflow_payload)
    if (
        _canonical_typed_md_document(normalized_request)
        != preparation.normalized_request_json
        or hashlib.sha256(preparation.normalized_request_json.encode()).hexdigest()
        != preparation.normalized_request_sha256
        or _canonical_typed_md_document(workflow_payload) != revision.canonical_payload
        or hashlib.sha256(revision.canonical_payload.encode()).hexdigest()
        != revision.payload_sha256
        or normalized_request.get("workflow_revision_id")
        != context.workflow_revision_id
        or normalized_request.get("workflow") != workflow_payload
        or not isinstance(normalized_request.get("input_dataset_revision_ids"), list)
        or not isinstance(normalized_request.get("input_authority"), dict)
        or validation_receipt.get("status") != "valid"
        or validation_receipt.get("workflow_revision_id")
        != context.workflow_revision_id
        or validation_receipt.get("normalized_request_sha256")
        != context.normalized_request_sha256
        or scheduler_payload != scheduler
        or _canonical_typed_md_document(scheduler_payload)
        != preparation.scheduler_payload_json
        or domain_payload.get("domain_kind") != "protein_in_silico"
        or workflow_payload.get("adapter_id") != "molecular-dynamics.v2"
        or not isinstance(scheduler, dict)
        or scheduler.get("model_id") != "molecular_dynamics"
        or scheduler.get("mode") != "simulate"
        or not isinstance(expected_params, dict)
        or set(expected_science) != authority_fields
        or _canonical_typed_md_document(expected_science)
        != _canonical_typed_md_document(intent_authority)
        or (not native and (
            len(bound_refs) != 1
            or bound_refs[0] != StartingStructureSourceRef.model_validate(source_ref)
        ))
    ):
        raise _typed_md_adapter_error(
            "Typed MD intent does not match the prepared Project authority."
        )

    canonical_params = await validate_bound_job_request(
        experiment_session,
        context,
        job_name=job_data.name,
        model_id=job_data.model_id,
        mode=job_data.mode,
        params=deepcopy(expected_params),
        pinned_gpu=job_data.pinned_gpu,
    )
    return {**canonical_params, **source_params, "md_job_spec": md_job_spec}


def _launch_context_http_error(exc: LaunchContextError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": str(exc)},
    )


async def submit_selected_child_jobs(
    requests: list[JobCreate], background_tasks: BackgroundTasks,
    session: AsyncSession, experiment_session: AsyncSession, *,
    destination_launch_context_id: str | None, idempotency_key: str,
    response_context: dict[str, Any],
    preallocated_attempt_ids: list[str] | None = None,
) -> list[JobResponse]:
    """Submit native selected requests with one destination attempt per child.

    Preparation and publication reuse the Project transaction owners. Core Jobs
    are inserted as one transaction, and no child is scheduler-visible until all
    Project bindings have committed. This is the existing two-store handoff, not
    a distributed transaction or a replacement scheduler.
    """
    from services.global_experiments.launch_contexts import prepare_child_launch_contexts
    from services.nextflow import MODEL_MODE_WORKFLOW_ENTRYPOINTS

    prepared = None
    try:
        if destination_launch_context_id:
            prepared = await prepare_child_launch_contexts(
                experiment_session, destination_launch_context_id=destination_launch_context_id,
                job_requests=requests,
                native_entrypoints=[MODEL_MODE_WORKFLOW_ENTRYPOINTS.get((r.model_id, r.mode)) for r in requests],
                idempotency_key=idempotency_key, core_session=session,
                preallocated_attempt_ids=preallocated_attempt_ids)
            requests = [JobCreate.model_validate(child['job_request']) for child in prepared['children']]
        remote = any(item.execution_target_id for item in requests)
        if remote:
            # Preserve the actual normalized child requests across review. Their
            # source snapshots and destination attempts are not reacquired.
            if prepared:
                await experiment_session.commit()
            if len(requests) == 1:
                _require_prepared_remote_review(requests[0], response_context)
            else:
                raise HTTPException(409, {'code': 'remote_prepared_job_review_required',
                    'job_requests': [item.model_dump(mode='json') for item in requests],
                    'response_context': response_context})
        if not prepared:
            responses = [await submit_job(item, background_tasks, session, _commit=False) for item in requests]
            await session.commit()
            return responses
        return await _create_prepared_child_batch(requests, background_tasks, session, experiment_session)
    except LaunchContextError as exc:
        await session.rollback()
        await experiment_session.rollback()
        raise _launch_context_http_error(exc) from exc
    except HTTPException as exc:
        if not (exc.status_code == 409 and isinstance(exc.detail, dict)
                and exc.detail.get('code') == 'remote_prepared_job_review_required'):
            await session.rollback()
            if prepared:
                await experiment_session.rollback()
        raise
    except Exception:
        await session.rollback()
        if destination_launch_context_id:
            await experiment_session.rollback()
        raise


@_guard_resequence_submission
async def _create_prepared_child_batch(requests, background_tasks, session, experiment_session, *, native_job_kwargs=None):
    from services.global_experiments.launch_contexts import validate_prepared_child_job_request
    from services.global_experiments.launch_contexts import _project_bound_job
    pending = []
    # The incoming header describes the destination, not any child. Explicit
    # server-owned provenance below replaces that transport-only inheritance;
    # never manufacture a child HTTP header or modify the destination context.
    transport_token = current_launch_context_id.set(None)
    try:
        for original in requests:
            item = original.model_copy(deep=True)
            context = await resolve_launch_context_for_display(experiment_session, item.launch_context_id)
            attempt = await experiment_session.get(ExperimentRunAttempt, context.run_attempt_id)
            await validate_prepared_child_job_request(experiment_session, context, item)
            existing = await session.get(Job, attempt.scheduler_job_id)
            if existing is not None:
                await validate_bound_job(experiment_session, context, existing)
                pending.append((context, context.claim_token, existing, JobResponse.model_validate(existing)))
                continue
            native_kwargs = dict(native_job_kwargs or {})
            approved = native_kwargs.get('_approved_execution_plan')
            if isinstance(approved, ApprovedExecutionPlan):
                from component_runtime import canonical_bytes
                if canonical_bytes(item.model_dump(mode='json')) != approved.request_json:
                    raise HTTPException(409, 'Trusted native preview request changed')
            context, claim = await claim_launch_context(experiment_session, item.launch_context_id)
            item.params = await validate_bound_job_request(experiment_session, context,
                job_name=item.name, model_id=item.model_id, mode=item.mode,
                params=dict(item.params), pinned_gpu=item.pinned_gpu)
            if isinstance(approved, ApprovedExecutionPlan):
                native_kwargs['_approved_execution_plan'] = ApprovedExecutionPlan(
                    canonical_bytes(item.model_dump(mode='json')), approved.preview_json)
            response = await _create_job(item, background_tasks, session,
                _preallocated_job_id=attempt.scheduler_job_id, _commit=False,
                _trusted_workflow_adapter=True, _bound_launch_context_id=context.launch_context_id, **native_kwargs)
            job = await session.get(Job, response.id)
            await validate_bound_job(experiment_session, context, job)
            pending.append((context, claim, job, response))
        # No partial core Job set is committed if any later child fails. Durable
        # claims precede the core commit just as on canonical single submission.
        await experiment_session.commit()
        await session.commit()
        bindings = []
        for context, claim, job, response in pending:
            if context.canonical_job_id:
                binding = json.loads(context.binding_receipt_json)
            else:
                context, binding = await consume_launch_context(experiment_session,
                    launch_context_id=context.launch_context_id, claim_token=claim,
                    canonical_job_id=job.id, canonical_batch_id=job.batch_id)
            await _project_bound_job(experiment_session, session, context, job, binding)
            bindings.append((context, job, response, binding))
        await experiment_session.commit()
        for context, job, response, binding in bindings:
            await publish_launch_context_binding(session, context=context, job=job, binding=binding, commit=False)
        await session.commit()
        return [response.model_copy(update={'launch_context_id': context.launch_context_id,
            'launch_context_binding': binding, 'return_uri': context.return_uri})
            for context, job, response, binding in bindings]
    finally:
        current_launch_context_id.reset(transport_token)


@_guard_resequence_submission
async def submit_job(
    job_data: JobCreate,
    background_tasks: BackgroundTasks,
    session: AsyncSession,
    _preallocated_job_id: Any = None,
    _commit: Any = True,
    _md_output_creation: Any = None,
    _md_input_resolver: Any = None,
    _typed_md_project_launch: Any = None,
    experiment_session: AsyncSession | None = None,
    _approved_execution_plan: Any = None,
) -> JobResponse:
    """Canonical Job submission, optionally bound by one opaque launch context."""
    launch_context_id = str(job_data.launch_context_id or "").strip()
    typed_md_project_launch = _typed_md_project_launch
    if not launch_context_id:
        if typed_md_project_launch is not None:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "launch_context_typed_md_adapter_invalid",
                    "message": "Typed MD Project authority requires one launch context.",
                },
            )
        return await _create_job(
            job_data,
            background_tasks,
            session,
            _preallocated_job_id=_preallocated_job_id,
            _commit=_commit,
            _md_output_creation=_md_output_creation,
            _md_input_resolver=_md_input_resolver,
            _approved_execution_plan=_approved_execution_plan,
        )
    if current_launch_context_id.get() != launch_context_id:
        raise HTTPException(
            status_code=409,
            detail={"code": "launch_context_transport_mismatch", "message": "Launch context header and body must match."},
        )
    if _commit is False:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "launch_context_noncanonical_submission",
                "message": "Launch contexts can bind only a committed canonical Job submission.",
            },
        )

    try:
        preview_context = await resolve_launch_context(experiment_session, launch_context_id)
        if preview_context.contract_version == "2":
            prepared_attempt = await experiment_session.get(ExperimentRunAttempt, preview_context.run_attempt_id)
            if prepared_attempt is None:
                raise LaunchContextError("launch_context_binding_invalid", "Reserved attempt is unavailable.", status_code=409)
            _preallocated_job_id = prepared_attempt.scheduler_job_id
        if typed_md_project_launch is None:
            from services.global_experiments.launch_contexts import validate_prepared_child_job_request
            retained_preview = None
            if await validate_prepared_child_job_request(experiment_session, preview_context, job_data):
                if job_data.execution_target_id:
                    # Review covers the immutable child request before the Project
                    # owner adds reservation metadata. Reuse the same approved-plan
                    # handoff as other native owners, without changing science.
                    from component_runtime import canonical_bytes
                    if isinstance(_approved_execution_plan, ApprovedExecutionPlan):
                        if canonical_bytes(job_data.model_dump(mode='json')) != _approved_execution_plan.request_json:
                            raise HTTPException(409, 'Trusted native preview request changed')
                        retained_preview = json.loads(_approved_execution_plan.preview_json)
                    elif job_data.execution_plan_approval:
                        from services.declared_job_expansion import declarations
                        try:
                            expansions = await declarations(job_data, session, lock=True)
                            retained_preview = await asyncio.to_thread(_execution_plan_preview, job_data, expansions)
                        except (ValueError, OSError) as exc:
                            raise HTTPException(422, str(exc)) from exc
                        if retained_preview['approval_digest'] != job_data.execution_plan_approval:
                            raise HTTPException(409, 'Execution plan approval is stale; preview and approve the current request')
            job_data.params = await validate_bound_job_request(
                experiment_session,
                preview_context,
                job_name=job_data.name,
                model_id=job_data.model_id,
                mode=job_data.mode,
                params=dict(job_data.params or {}),
                pinned_gpu=job_data.pinned_gpu,
            )
            if retained_preview is not None:
                from component_runtime import canonical_bytes
                _approved_execution_plan = ApprovedExecutionPlan(
                    canonical_bytes(job_data.model_dump(mode='json')), canonical_bytes(retained_preview))
        else:
            from component_runtime import canonical_bytes
            if isinstance(_approved_execution_plan, ApprovedExecutionPlan):
                if canonical_bytes(job_data.model_dump(mode='json')) != _approved_execution_plan.request_json:
                    raise _typed_md_adapter_error('Trusted remote MD request changed before Project binding.')
            job_data.params = await _validated_typed_md_project_params(
                experiment_session=experiment_session,
                context=preview_context,
                job_data=job_data,
                adapter=typed_md_project_launch,
                md_input_resolver=_md_input_resolver,
            )
            if isinstance(_approved_execution_plan, ApprovedExecutionPlan):
                # The existing adapter verified identical source/profile/science;
                # only its server-owned Project materialization fields were added.
                _approved_execution_plan = ApprovedExecutionPlan(
                    canonical_bytes(job_data.model_dump(mode='json')),
                    _approved_execution_plan.preview_json)
        if _preallocated_job_id:
            existing_job = await session.get(Job, str(_preallocated_job_id))
            if existing_job is not None:
                raise LaunchContextError(
                    "launch_context_claimed",
                    "The canonical Job already exists for this launch context.",
                    status_code=409,
                )
        context, claim_token = await claim_launch_context(experiment_session, launch_context_id)
        await experiment_session.commit()
    except LaunchContextError as exc:
        await experiment_session.rollback()
        if exc.code == "launch_context_consumed":
            context = await resolve_launch_context_for_display(experiment_session, launch_context_id)
            if context.canonical_job_id:
                existing_job = await session.get(Job, context.canonical_job_id)
                if existing_job is not None:
                    await validate_bound_job(experiment_session, context, existing_job)
                    binding = json.loads(context.binding_receipt_json or "{}")
                    from services.global_experiments.launch_contexts import _project_bound_job
                    await _project_bound_job(experiment_session, session, context, existing_job, binding)
                    await experiment_session.commit()
                    try:
                        await publish_launch_context_binding(
                            session,
                            context=context,
                            job=existing_job,
                            binding=binding,
                        )
                    except LaunchContextError as publish_exc:
                        raise _launch_context_http_error(publish_exc) from publish_exc
                    return JobResponse.model_validate(existing_job).model_copy(update={
                        "params": _public_job_params(existing_job),
                        "output_dir": _public_job_output_dir(existing_job),
                        "pinned_gpu": existing_job.pinned_gpu,
                        "launch_context_id": context.launch_context_id,
                        "launch_context_binding": binding,
                        "return_uri": context.return_uri,
                    })
        if exc.code == "launch_context_claimed":
            from db_dialect import json_text

            context = await resolve_launch_context_for_display(experiment_session, launch_context_id)
            tagged_jobs = (await session.scalars(
                select(Job).where(json_text(Job.provenance, "launch_context_id") == launch_context_id).limit(2)
            )).all()
            if len(tagged_jobs) == 1 and context.claim_token:
                existing_job = tagged_jobs[0]
                await validate_bound_job(experiment_session, context, existing_job)
                context, binding = await consume_launch_context(
                    experiment_session,
                    launch_context_id=launch_context_id,
                    claim_token=context.claim_token,
                    canonical_job_id=existing_job.id,
                    canonical_batch_id=None,
                )
                from services.global_experiments.launch_contexts import _project_bound_job
                await _project_bound_job(experiment_session, session, context, existing_job, binding)
                await experiment_session.commit()
                try:
                    await publish_launch_context_binding(
                        session,
                        context=context,
                        job=existing_job,
                        binding=binding,
                    )
                except LaunchContextError as publish_exc:
                    raise _launch_context_http_error(publish_exc) from publish_exc
                return JobResponse.model_validate(existing_job).model_copy(update={
                    "params": _public_job_params(existing_job),
                    "output_dir": _public_job_output_dir(existing_job),
                    "pinned_gpu": existing_job.pinned_gpu,
                    "launch_context_id": context.launch_context_id,
                    "launch_context_binding": binding,
                    "return_uri": context.return_uri,
                })
        raise _launch_context_http_error(exc) from exc

    try:
        response = await _create_job(
            job_data,
            background_tasks,
            session,
            _preallocated_job_id=_preallocated_job_id,
            _commit=_commit,
            _md_output_creation=_md_output_creation,
            _md_input_resolver=_md_input_resolver,
            _approved_execution_plan=_approved_execution_plan,
            _trusted_workflow_adapter=True,
            _bound_launch_context_id=launch_context_id,
        )
    except HTTPException:
        await session.rollback()
        try:
            await release_launch_context_claim(
                experiment_session,
                launch_context_id=launch_context_id,
                claim_token=claim_token,
            )
            await experiment_session.commit()
        except Exception:
            await experiment_session.rollback()
            logger.exception("Failed to release launch-context claim after rejected Job submission")
        raise
    except Exception:
        await session.rollback()
        # Unknown post-commit failures keep the durable claim fail-closed.
        raise

    try:
        created_job = await session.get(Job, str(response.id))
        if created_job is None:
            raise LaunchContextError("launch_context_job_unavailable", "Created Job cannot be resolved.", status_code=409)
        await validate_bound_job(experiment_session, context, created_job)
        consumed, binding = await consume_launch_context(
            experiment_session,
            launch_context_id=launch_context_id,
            claim_token=claim_token,
            canonical_job_id=str(response.id),
            canonical_batch_id=response.batch_id,
        )
        from services.global_experiments.launch_contexts import _project_bound_job
        created_job = await session.get(Job, str(response.id))
        if created_job is None:
            raise LaunchContextError("launch_context_job_unavailable", "Created Job cannot be projected.", status_code=409)
        await _project_bound_job(experiment_session, session, consumed, created_job, binding)
        await experiment_session.commit()
        await publish_launch_context_binding(
            session,
            context=consumed,
            job=created_job,
            binding=binding,
        )
    except LaunchContextError as exc:
        await experiment_session.rollback()
        # The core Job already committed. Keep its claim so retry can finish
        # the binding against that same Job instead of attempting a new insert.
        raise _launch_context_http_error(exc) from exc

    return response.model_copy(
        update={
            "launch_context_id": consumed.launch_context_id,
            "launch_context_binding": binding,
            "return_uri": context.return_uri,
        }
    )


async def preview_submission(job_data: JobCreate, session: AsyncSession, experiment_session: AsyncSession | None = None):
    """Prepare the request for its existing nonexecuting preview."""
    require_protein_compute_feature(job_data.model_id)
    _managed_resume_output_dir(job_data.params.get("resume_source_dir"))
    job_data = job_data.model_copy(deep=True)
    _pop_continuation_return_to(job_data.params)
    await _prepare_selected_structure(job_data, session)
    if job_data.launch_context_id:
        if current_launch_context_id.get() != job_data.launch_context_id:
            raise HTTPException(status_code=409, detail='Launch context header and body must match')
        try:
            context = await resolve_launch_context(experiment_session, job_data.launch_context_id)
            from services.global_experiments.launch_contexts import validate_prepared_child_job_request
            native_child = await validate_prepared_child_job_request(experiment_session, context, job_data)
            job_data.params = await validate_bound_job_request(
                experiment_session, context, job_name=job_data.name,
                model_id=job_data.model_id, mode=job_data.mode,
                params=job_data.params, pinned_gpu=job_data.pinned_gpu,
                attach_resource_authority=not native_child)
        except LaunchContextError as exc:
            raise _launch_context_http_error(exc) from exc
    from services.remote_execution.targets import is_execution_target_pool, target_eligible
    if job_data.execution_target_id:
        if is_execution_target_pool(job_data.execution_target_id):
            if job_data.pinned_gpu is not None:
                raise HTTPException(status_code=422, detail='pinned_gpu cannot be used with a worker pool target')
        else:
            target = await session.get(ExecutionTarget, job_data.execution_target_id, populate_existing=True)
            if target is None or not target_eligible(target):
                raise HTTPException(status_code=422, detail='execution_target_id is not an active ready execution target')
            if job_data.pinned_gpu is not None:
                gpu_count = int((target.capabilities or {}).get('gpu_count') or 0)
                if job_data.pinned_gpu < 0 or job_data.pinned_gpu >= gpu_count:
                    raise HTTPException(status_code=422, detail=f'pinned_gpu {job_data.pinned_gpu} is outside target GPU inventory (gpu_count={gpu_count})')
    try:
        from services.declared_job_expansion import declarations
        expansions = await declarations(job_data, session)
        return await asyncio.to_thread(_execution_plan_preview, job_data, expansions)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _retain_ont_replay_lineage(source: Job, replay: Job) -> None:
    """Copy data ancestry, never historical approval, leases or attempt state."""
    params = dict(replay.params or {})
    params["reorchestrated_from_job_id"] = source.id
    for key in (
        "lineage_root_job_id", "stage_family", "stage_mode", "source_stage_job_id",
        "source_stage_family", "source_stage_mode", "selection_source_type",
        "selection_source_job_id", "source_selection_count",
    ):
        value = params.get(key, (source.params or {}).get(key, getattr(source, key, None)))
        if key == "lineage_root_job_id":
            value = value or source.id
        if value is not None:
            setattr(replay, key, value)
            params[key] = value
    independent = bool(params.get("barcode_mapping_binding") or params.get("pooled_assignment_release_binding"))
    replay.parent_job_id = None if independent else source.parent_job_id
    replay.child_stage = None if independent else source.child_stage
    replay.params = params


def _candidate_child_batch_aliases(
    *,
    job: Optional[Job],
    root_job_id: str,
    provided_batch_name: Optional[str] = None,
) -> List[str]:
    aliases: List[str] = []

    def add(value: Any) -> None:
        text = _coerce_nonempty_text(value)
        if text and text not in aliases:
            aliases.append(text)

    add(provided_batch_name)

    if job is None:
        return aliases

    params = job.params if isinstance(job.params, dict) else {}
    add(job.batch_name)
    add(params.get("batch_name"))

    job_name = _coerce_nonempty_text(params.get("job_name")) or _coerce_nonempty_text(job.name)
    if job_name:
        add(f"{job_name}_{root_job_id}")

    model_id_normalized = (job.model_id or "").strip().lower()
    if _is_antibody_launch(job.model_id, params):
        add(f"antibody_batch_{root_job_id}")
    elif model_id_normalized == "boltzgen":
        add(_coerce_nonempty_text(params.get("name")) or "boltzgen_campaign")

    return aliases


async def _resolve_resume_child_batch_name(
    session: AsyncSession,
    job: Job,
    root_job_id: str,
) -> Optional[str]:
    parent_ids = _dedupe_preserve_order([root_job_id, job.id])
    original_rows = await session.execute(
        select(Job.batch_name)
        .where(
            Job.parent_job_id == root_job_id,
            Job.batch_name.isnot(None),
        )
        .order_by(Job.created_at.asc())
    )
    original_batch_names = [
        batch_name
        for batch_name in original_rows.scalars().all()
        if _coerce_nonempty_text(batch_name)
    ]
    if original_batch_names:
        return original_batch_names[0]

    lineage_rows = await session.execute(
        select(Job.batch_name)
        .where(
            Job.parent_job_id.in_(parent_ids),
            Job.batch_name.isnot(None),
        )
        .order_by(Job.created_at.asc())
    )
    lineage_batch_names = [
        batch_name
        for batch_name in lineage_rows.scalars().all()
        if _coerce_nonempty_text(batch_name)
    ]
    if lineage_batch_names:
        return lineage_batch_names[0]

    aliases = _candidate_child_batch_aliases(job=job, root_job_id=root_job_id)
    return aliases[0] if aliases else None


async def create_resubmitted_job(
    original_job, job_id, session, placement, grant_access,
):
    # Build resubmit name
    resubmit_suffix = "_resubmit"
    base_name = original_job.name
    # Handle multiple resubmits by not doubling suffix
    if base_name.endswith(resubmit_suffix):
        new_name = base_name
    else:
        new_name = f"{base_name}{resubmit_suffix}"

    # Create new job with same params - GPU orchestrator will pick it up
    import uuid
    import os
    from pathlib import Path

    # Create new output directory for resubmitted job
    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    output_dir = str(get_results_dir() / f"{new_name}_{timestamp}")
    if original_job.model_id in {'family_msa_protein', 'family_msa_nucleic'}:
        output_dir = str(get_results_dir() / f"{new_name}_{timestamp}_{uuid.uuid4().hex}")

    try:
        resubmit_params = (
            _hydrate_params_blob_refs(deepcopy(original_job.params))
            if isinstance(original_job.params, dict)
            else {}
        )
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    for _stale_key in _STALE_LIFECYCLE_PARAM_KEYS:
        resubmit_params.pop(_stale_key, None)
    from scripts.lib.protein_cad_settings import replay_cad_settings
    resubmit_params = replay_cad_settings(original_job.model_id, original_job.mode,
                                          resubmit_params, resubmit_params)
    if original_job.model_id == "nanopore":
        resubmit_params = ont_submission_trust.fresh_computation_params(resubmit_params)
        resubmit_params = ont_ngs_contract.replay_expected_plasmid_size(
            resubmit_params, original_job.provenance, mode=original_job.mode,
        )
    resubmit_params.pop("remote_result_policy", None)
    from services.msa_policy import apply_msa_policy
    try:
        resubmit_params = apply_msa_policy(original_job.model_id, resubmit_params)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    resubmit_params = _normalize_nanopore_runtime_paths(original_job.model_id, resubmit_params)
    resubmit_params = _normalize_antibody_runtime_paths(original_job.model_id, resubmit_params)
    resubmit_params = _normalize_structure_runtime_paths(original_job.model_id, resubmit_params)
    resubmit_params = _normalize_structure_geometry_params(resubmit_params)
    resubmit_params = _normalize_antibody_job_params(resubmit_params)
    resubmit_workflow_id = str(
        resubmit_params.get("ont_workflow_id")
        or resubmit_params.get("ont_request_workflow_id")
        or resubmit_params.get("workflow_id")
        or ""
    ).strip()
    resubmit_input_mode = str(
        resubmit_params.get("ont_input_mode") or resubmit_params.get("input_mode") or ""
    ).strip()
    if (
        original_job.model_id == "nanopore"
        and resubmit_workflow_id == "ont_fastq_qc"
        and resubmit_input_mode == "fastq"
    ):
        resubmit_params = ont_ngs_contract.normalize_ont_launch_params(
            "ont_fastq_qc", resubmit_params
        )
    # MSA refresh/cache intent is scientific input; replay never rewrites it.

    _validate_protenix_template_requirements(original_job.model_id, resubmit_params)
    _validate_protenix_checkpoint_requirements(original_job.model_id, resubmit_params)
    _validate_opendde_checkpoint_requirements(original_job.model_id, resubmit_params, mode=original_job.mode)
    _validate_fampnn_checkpoint_requirements(original_job.model_id, resubmit_params)
    _validate_antibody_runtime_paths(original_job.model_id, resubmit_params)

    from services.gpu_orchestrator import estimate_vram, estimate_protenix_tokens
    resubmit_sequence_length = original_job.sequence_length or 300
    if original_job.model_id in {"protenix", "opendde"} or (
        original_job.model_id in {"boltz", "boltz2", "boltz_batch"}
        and isinstance(resubmit_params, dict)
        and resubmit_params.get("complex_components")
    ):
        resubmit_sequence_length = estimate_protenix_tokens(
            resubmit_params,
            resubmit_sequence_length,
        )
    resubmit_vram_estimate = estimate_vram(
        original_job.model_id,
        resubmit_sequence_length,
        resubmit_params,
    )
    if original_job.model_id in {'family_msa_protein', 'family_msa_nucleic'}:
        for key in ('gpu_id', 'pinned_gpu', 'pinned_gpus', 'cpus_per_gpu'):
            resubmit_params.pop(key, None)
    if original_job.model_id == "nanopore" and resubmit_workflow_id == "ont_fastq_qc" and resubmit_input_mode == "fastq":
        resubmit_vram_estimate = 0
        for key in ("gpu_id", "pinned_gpu", "pinned_gpus", "cpus_per_gpu"):
            resubmit_params.pop(key, None)
    resubmit_selected_input_artifact_class = normalize_antibody_artifact_class(
        resubmit_params.get("selected_input_artifact_class")
    )
    resubmit_selected_input_schema_version = normalize_antibody_pipeline_contract_version(
        resubmit_params.get("selected_input_schema_version")
    )

    from services import core_protein_scientific_contract as scientific_contract
    try:
        source_revision = scientific_contract.revision_for_job(original_job)
        # Every fresh attempt uses current admission, including former children.

        resubmit_params.pop(scientific_contract.REVISION_KEY, None)
        resubmit_params.pop('fampnn_analysis_declaration', None)
        resubmit_params.pop('fampnn_analysis_policy', None)
        scientific_contract.reject_reserved_marker(resubmit_params)
        resubmit_revision = scientific_contract.admission_revision(
            original_job.model_id, original_job.mode, params=resubmit_params,
        )

        if resubmit_revision is not None:
            errors = get_registry().validate_job_params(
                original_job.model_id, original_job.mode,
                _normalize_boltz_cp_params_for_validation(original_job.model_id, resubmit_params),
            )
            if errors:
                raise HTTPException(status_code=422, detail={"validation_errors": errors})
        resubmit_params, resubmit_provenance = scientific_contract.admitted_payload(
            resubmit_params, {}, resubmit_revision,
        )
        resubmit_provenance['parameter_diagnostics'] = get_registry().parameter_diagnostics(
            original_job.model_id, resubmit_params)
        original_round = (original_job.provenance or {}).get('binder_round_request')
        if original_round is not None:
            resubmit_provenance['binder_round_request'] = deepcopy(original_round)
        original_sequence = (original_job.provenance or {}).get('sequence_design_request')
        if original_sequence is not None:
            resubmit_provenance['sequence_design_request'] = deepcopy(original_sequence)
        original_request = (original_job.provenance or {}).get('core_protein_requested_params')
        if original_request is not None:
            resubmit_provenance['core_protein_requested_params'] = _compact_requested_params(deepcopy(original_request))
        if resubmit_revision is not None:
            from services.fampnn_policy_admission import compile_declaration, overrides_from_declaration
            trusted_declaration = (original_job.provenance or {}).get('fampnn_analysis_declaration')
            declaration = compile_declaration(original_job.model_id, original_job.mode, resubmit_params,
                overrides_from_declaration(trusted_declaration),
                parent=await session.get(Job, original_job.parent_job_id) if original_job.parent_job_id else None)
            if declaration is not None:
                resubmit_params['fampnn_analysis_declaration'] = declaration
                resubmit_provenance['fampnn_analysis_declaration'] = declaration
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    resubmit_target = original_job.execution_target_id
    resubmit_source_revision = original_job.execution_source_revision
    resubmit_source_tree = original_job.execution_source_tree
    if original_job.model_id == "nanopore":
        resubmit_target = placement.execution_target_id if isinstance(placement, ResubmitJobRequest) else None
        resubmit_source_revision = resubmit_source_tree = None
        if resubmit_target:
            from services.remote_execution.targets import is_execution_target_pool, target_eligible
            if not is_execution_target_pool(resubmit_target):
                target = await session.get(ExecutionTarget, resubmit_target, populate_existing=True)
                if target is None or not target_eligible(target):
                    raise HTTPException(status_code=422, detail="execution_target_id is not an active ready execution target")
            from services.remote_execution.bundle import current_source_identity
            resubmit_source_revision, resubmit_source_tree = current_source_identity()

    persisted_resubmit_params = _externalize_oversized_rosters(
        _externalize_inline_msas_in_params(resubmit_params)
    )
    new_job = Job(
        id=str(uuid.uuid4()),
        name=new_name,
        model_id=original_job.model_id,
        mode=original_job.mode,
        params={**persisted_resubmit_params, "remote_result_policy":
                "automatic" if (original_job.params or {}).get("remote_result_policy") == "automatic" else "manual"},
        provenance=resubmit_provenance,
        status=JobStatus.QUEUED.value,
        created_at=datetime.utcnow(),
        output_dir=_portable_storage_path(output_dir),
        # Preserve batch info if any
        batch_id=original_job.batch_id,
        batch_name=original_job.batch_name,
        selected_input_artifact_class=resubmit_selected_input_artifact_class,
        selected_input_schema_version=resubmit_selected_input_schema_version,
        execution_target_id=resubmit_target,
        execution_source_revision=resubmit_source_revision,
        execution_source_tree=resubmit_source_tree,
        # GPU Orchestrator fields - let orchestrator pick it up
        queue_status='queued',
        vram_estimate_mb=resubmit_vram_estimate,
        sequence_length=resubmit_sequence_length,
        pinned_gpu=(None if original_job.model_id in {'family_msa_protein', 'family_msa_nucleic'}
                    else original_job.pinned_gpu),
        priority=0,
        paused=False,
        retry_count=0,
        max_retries=2,
    )

    if new_job.model_id in {'family_msa_protein', 'family_msa_nucleic'} and resubmit_params.get('managed_operation'):
        from services.family_msa.operations import ManagedOperation, bind_request
        from experiment_database import experiment_session_factory
        operation = ManagedOperation.model_validate(resubmit_params['managed_operation'])
        async with experiment_session_factory() as project_session:
            rebound = await bind_request(project_session, request=operation.request, project_id=operation.project_id,
                shared_states=operation.shared_states, job_id=new_job.id)
        new_job.params = {**new_job.params, 'managed_operation': rebound.model_dump(mode='json')}

    if new_job.model_id == "nanopore":
        _retain_ont_replay_lineage(original_job, new_job)
        output_dir = str(get_results_dir() / new_job.id)
        new_job.output_dir = _portable_storage_path(output_dir)
        if isinstance(placement, ResubmitJobRequest) and placement.execution_policy is not None:
            new_job.params = {**new_job.params, "remote_result_policy": placement.execution_policy.remote_result_policy}
        new_job.provenance = grant_access(new_job.id, new_job.provenance)
    os.makedirs(output_dir, exist_ok=True)
    session.add(new_job)
    await session.commit()
    await session.refresh(new_job)

    return {
        "message": "Job resubmitted successfully",
        "original_job_id": job_id,
        "new_job_id": new_job.id,
        "new_job_name": new_job.name
    }


async def create_resumed_job(
    job, job_id, session, requested_name_suffix, param_overrides, effective_from_stage, fresh_execution,
     target_changed, source_changed, execution_target_id, execution_source_revision,
     execution_source_tree, grant_access,
):
    from services import core_protein_scientific_contract as scientific_contract
    # Determine work directory for resumption
    # We use the shared 'work' directory in project root by default
    # This allows Nextflow to find cached tasks from the previous run
    resume_work_dir = "work"

    # Create new job with resume info
    import uuid
    new_job_id = str(uuid.uuid4())
    base_name = job.name.replace("_resubmit", "").replace("_resumed", "")
    suffix = requested_name_suffix.strip() if requested_name_suffix else "_resumed"
    if not suffix.startswith("_"):
        suffix = f"_{suffix}"
    new_name = f"{base_name}{suffix}"

    # True resume should keep the original execution directory so Nextflow can
    # reuse cached task hashes that depend on params.out_dir/publishDir paths.
    output_dir = str(get_results_dir() / new_job_id) if fresh_execution else job.output_dir

    try:
        raw_source_params = (
            _hydrate_params_blob_refs(deepcopy(job.params))
            if isinstance(job.params, dict)
            else {}
        )
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    for _stale_key in _STALE_LIFECYCLE_PARAM_KEYS:
        raw_source_params.pop(_stale_key, None)
    source_params = _normalize_structure_geometry_params(raw_source_params)
    if _should_normalize_antibody_job_params(job.model_id, job.mode, source_params):
        source_params = _normalize_antibody_job_params(source_params)
    reconciled_source_params = _reconcile_msa_override_conflicts(source_params, param_overrides)
    merged_params = {**reconciled_source_params, **param_overrides}
    from scripts.lib.protein_cad_settings import replay_cad_settings
    merged_params = replay_cad_settings(job.model_id, job.mode, source_params, merged_params, overrides=param_overrides)
    # Use the existing prospective complex interpretation, as fresh admission does.
    # The source Job (linked by resume_job_id) retains the original selector token.
    if (
        str(job.mode or "").strip().lower() == "complex"
        and not _should_normalize_antibody_job_params(job.model_id, job.mode, merged_params)
        and str(merged_params.get("pred_method") or "").strip().lower() in {"both", "all", "boltz_protenix"}
    ):
        merged_params = _normalize_structure_prediction_pred_method(job.model_id, job.mode, merged_params)
    if job.model_id == "nanopore":
        merged_params = ont_ngs_contract.replay_expected_plasmid_size(
            merged_params, job.provenance, mode=job.mode,
        )
        if fresh_execution:
            merged_params = ont_submission_trust.fresh_computation_params(merged_params)
    from services.msa_policy import apply_msa_policy
    try:
        merged_params = apply_msa_policy(job.model_id, merged_params)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if fresh_execution:
        # Placement or source drift starts fresh, never reusing historical runtime/cache state.
        runtime_keys = {
            "batch_name", "job_name", "out_dir", "output_dir", "work_dir", "stage_work_dir",
            "cache_dir", "nxf_cache_dir", "NXF_CACHE_DIR", "lineage_root_job_id",
            "execution_target_id", "execution_source_revision", "execution_source_tree",
            "data_root", "code_root", "weights_root", "container_dir", "msa_cache_dir",
        }
        hardware_keys = {
            "pinned_gpus", "gpu_ids", "bcp_gpu_ids", "opendde_gpu_ids", "gpu_id", "gpu_device",
            "cuda_visible_devices", "CUDA_VISIBLE_DEVICES", "msa_preferred_gpu_ids",
            "msa_excluded_gpus",
        }
        merged_params = {
            key: value for key, value in merged_params.items()
            if not key.startswith("resume_") and key not in runtime_keys
            and (not target_changed or key not in hardware_keys or key in param_overrides)
        }
        merged_params["reorchestrated_from_job_id"] = job_id
    merged_params = _ensure_job_resume_identity(
        job_name=new_name if fresh_execution else (job.params or {}).get("job_name") or base_name,
        job_id=new_job_id if fresh_execution else _coerce_nonempty_text(merged_params.get("resume_root_job_id")) or job_id,
        model_id=job.model_id,
        mode=job.mode,
        params=merged_params,
    )
    resolved_child_batch_name = await _resolve_resume_child_batch_name(
        session,
        job,
        _coerce_nonempty_text(merged_params.get("resume_root_job_id")) or job_id,
    )
    if resolved_child_batch_name and not fresh_execution:
        merged_params["batch_name"] = resolved_child_batch_name
    if "remote_result_policy" in param_overrides or "execution_policy" in param_overrides:
        raise HTTPException(status_code=422, detail="execution policy is not a scientific override")
    merged_params.pop("remote_result_policy", None)
    merged_params = _normalize_antibody_runtime_paths(job.model_id, merged_params)
    merged_params = _normalize_structure_runtime_paths(job.model_id, merged_params)
    merged_params = _normalize_structure_geometry_params(merged_params)
    if _should_normalize_antibody_job_params(job.model_id, job.mode, merged_params):
        merged_params = _normalize_antibody_job_params(merged_params)
    if job.model_id == "boltz_cp_experimental":
        # An explicit workflow override must replace the parent's public value.
        for public_key, workflow_key in (("cp_topology", "bcp_cp_topology"), ("size_cp", "bcp_size_cp")):
            if public_key in param_overrides or workflow_key in param_overrides:
                merged_params[public_key] = param_overrides.get(public_key, param_overrides.get(workflow_key))
                merged_params.pop(workflow_key, None)
        merged_params["cp_topology"] = merged_params.get(
            "cp_topology", merged_params.get("bcp_cp_topology", "2d")
        )
        merged_params.pop("bcp_cp_topology", None)
    _validate_antibody_runtime_paths(job.model_id, merged_params)
    resume_selected_input_artifact_class = normalize_antibody_artifact_class(
        merged_params.get("selected_input_artifact_class")
    )
    resume_selected_input_schema_version = normalize_antibody_pipeline_contract_version(
        merged_params.get("selected_input_schema_version")
    )

    try:
        # Only true cached resume stays in its original scientific cohort.
        # Overrides may not supply authority (including review-payload defaults).
        scientific_contract.reject_reserved_marker(param_overrides)
        source_revision = scientific_contract.revision_for_job(job)
        resume_revision = source_revision
        merged_params.pop(scientific_contract.REVISION_KEY, None)
        merged_params.pop('fampnn_analysis_declaration', None)
        merged_params.pop('fampnn_analysis_policy', None)
        scientific_contract.reject_reserved_marker(merged_params)
        if fresh_execution:
            # Match fresh resubmission: current admission, no silent downgrade,
            # and current registry validation rather than historical authority.
            resume_revision = scientific_contract.admission_revision(
                job.model_id, job.mode, params=merged_params,
            )

            if resume_revision is not None:
                errors = get_registry().validate_job_params(
                    job.model_id, job.mode,
                    _normalize_boltz_cp_params_for_validation(job.model_id, merged_params),
                )
                if errors:
                    raise HTTPException(status_code=422, detail={"validation_errors": errors})
        trusted_declaration = (job.provenance or {}).get('fampnn_analysis_declaration')
        merged_params, resume_provenance = scientific_contract.admitted_payload(
            merged_params, {}, resume_revision,
        )
        resume_provenance['parameter_diagnostics'] = get_registry().parameter_diagnostics(
            job.model_id, merged_params)
        from services.storage_blobs import hydrate_if_blob_ref
        from services.storage_paths import resolve_storage_path
        original_request = hydrate_if_blob_ref((job.provenance or {}).get('core_protein_requested_params'))
        if original_request is not None:
            base_requested = (
                _reconcile_msa_override_conflicts(deepcopy(original_request), param_overrides)
                if isinstance(original_request, dict)
                else {}
            )
            merged_requested = {
                **base_requested,
                **deepcopy(param_overrides),
            }
            resume_provenance['core_protein_requested_params'] = _compact_requested_params(merged_requested)
        if fresh_execution and resume_revision is not None:
            from services.fampnn_policy_admission import compile_declaration, overrides_from_declaration
            declaration = compile_declaration(
                job.model_id, job.mode, merged_params,
                overrides_from_declaration(trusted_declaration),
                parent=await session.get(Job, job.parent_job_id) if job.parent_job_id else None,
            )
            if declaration is not None:
                merged_params['fampnn_analysis_declaration'] = declaration
                resume_provenance['fampnn_analysis_declaration'] = declaration
        elif not fresh_execution and trusted_declaration is not None:
            merged_params['fampnn_analysis_declaration'] = deepcopy(trusted_declaration)
            resume_provenance['fampnn_analysis_declaration'] = deepcopy(trusted_declaration)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    abs_resume_output_dir = str(resolve_storage_path(output_dir)) if output_dir else output_dir
    os.makedirs(abs_resume_output_dir, exist_ok=True)
    persisted_merged_params = _externalize_oversized_rosters(
        _externalize_inline_msas_in_params(merged_params)
    )
    resolved_resume_source = str(resolve_storage_path(job.output_dir)) if job.output_dir else job.output_dir
    new_job = Job(
        id=new_job_id,
        name=new_name,
        status="queued",
        model_id=job.model_id,
        mode=job.mode,
        provenance=resume_provenance,
        params={
            **persisted_merged_params,
            "remote_result_policy": "automatic" if (job.params or {}).get("remote_result_policy") == "automatic" else "manual",
            **({} if fresh_execution else {
                "resume_job_id": job_id,
                "resume_work_dir": resume_work_dir,
                "resume_source_dir": resolved_resume_source,
                "resume_requested_stage": effective_from_stage,
            }),
        },
        output_dir=_portable_storage_path(abs_resume_output_dir),
        batch_id=job.batch_id,
        batch_name=job.batch_name,
        selected_input_artifact_class=resume_selected_input_artifact_class,
        selected_input_schema_version=resume_selected_input_schema_version,
        parent_job_id=job.parent_job_id,
        child_stage=job.child_stage,
        # Don't copy completed_stages/stage_outputs - they will be re-populated
        # as the resumed workflow re-emits cached results
        completed_stages=[],
        stage_outputs={},

        # GPU Orchestrator fields - critical for scheduling
        queue_status='queued',
        vram_estimate_mb=job.vram_estimate_mb,
        sequence_length=job.sequence_length,
        pinned_gpu=None if target_changed else job.pinned_gpu,
        execution_target_id=execution_target_id,
        execution_source_revision=execution_source_revision,
        execution_source_tree=execution_source_tree,
        lineage_root_job_id=new_job_id if fresh_execution else job.lineage_root_job_id,
        priority=job.priority,
    )

    history = list(job.decision_history or [])
    if job.awaiting_input:
        history.append({
            "stage": job.awaiting_stage,
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "new_job_id": new_job_id,
            "from_stage": effective_from_stage,
            "applied_overrides": sorted(param_overrides.keys()),
        })
        job.decision_history = history
        from services.stage_review import close_review_gate
        close_review_gate(job)

    if new_job.model_id == "nanopore":
        _retain_ont_replay_lineage(job, new_job)
        new_job.provenance = grant_access(new_job.id, new_job.provenance)
    session.add(new_job)
    await session.commit()

    logger.info(
        f"Job {job_id} resumed as {new_job_id} using work dir '{resume_work_dir}'"
        + (f" (requested_stage_hint={effective_from_stage})" if effective_from_stage else "")
    )

    return {
        "message": "Job re-orchestrated with current source and a fresh cache" if fresh_execution else f"Job resumed. Checking cache in '{resume_work_dir}'",
        "execution_target_id": execution_target_id,
        "placement_changed": target_changed,
        "source_changed": source_changed,
        "fresh_execution": fresh_execution,
        "original_job_id": job_id,
        "new_job_id": new_job_id,
        "new_job_name": new_name,
        "resume_from_stage": effective_from_stage or "auto",
        "resume_stage_mode": "fresh" if fresh_execution else "hint",
        "resume_stage_note": (
            "BMS source changed; prior task caches are not reused." if source_changed
            else "Execution target changed; prior task caches are not reused." if target_changed
            else "Stage selection is advisory; cache hits determine exact task reuse."
        ),
        "preserved_stages": [],
        "applied_overrides": sorted(param_overrides.keys())
    }
