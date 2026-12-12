"""Sole writer and orchestration service for Project Job Cards, Templates, and On-Command Queue.

All card persistence lives in biomodstack.db alongside Job and ExecutionTarget.
Reads experiments.db strictly read-only for workspace validation and open
workflow_setup_contexts discovery/import; never writes to experiments.db.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import logging
import shutil
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from fastapi import BackgroundTasks, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from database import (
    ConformationalMappingRequest,
    Design,
    ExecutionTarget,
    Job,
    MdRun,
    ProjectJobCard,
    ProjectJobCardDispatchClaim,
)
from experiment_models import (
    ExperimentAggregateHead,
    ExperimentLaunchContext,
    ExperimentRevision,
    ExperimentRunAttempt,
    ExperimentWorkflowSetupContext,
)
from schemas import ExecutionPolicy, JobCreate
from services.conformational_mapping import submission as cm_submission
from services.core_protein_scientific_contract import REVISION_KEY as SCIENTIFIC_REVISION_KEY
from services.gpu_stats import get_gpu_stats
from services.job_control import (
    _load_job_lineage,
    _load_remaining_output_dir_refs,
    _plan_output_dir_cleanup,
    cancel_job_lineage,
    retain_permanent_delete_cleanup,
    visible_job_clause,
)
from services.job_readback import resolve_output_dir
from services.job_submission import (
    preview_submission,
    require_protein_compute_feature,
    submit_job,
)
from services.md.cancel_actuator import cancel_running_md_run
from services.md.starting_structures import (
    MdLaunchIntent,
    MdLaunchPreviewRequest,
    MdLaunchRequest,
    MdNativeLaunchIntent,
    StartingStructureError,
)
from services.md.chemistry_catalog import ChemistryProfileSelectionError
from services.md.launch_contract import MDLaunchError
from services.remote_execution.claims import outstanding_claim_clause
from services.remote_execution.targets import is_execution_target_pool, target_eligible
from services.workflow_request_types import SubmitRequest

logger = logging.getLogger(__name__)

VALID_CARD_STATES = frozenset({"draft", "staged", "template"})
VALID_PAYLOAD_KINDS = frozenset({"core_job", "md_intent", "cm_request"})
ACTIVE_EFFECTIVE_STATES = frozenset({"queued", "preparing", "running", "awaiting_input"})
TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled", "canceled"})
MAX_RUN_HISTORY = 50

# Runtime / cancellation / revision / scheduler keys stripped when saving a Job as a card.
_CORE_RUNTIME_STRIP_KEYS = frozenset({
    "remote_result_policy",
    "execution_policy",
    "cancellation_receipt",
    "permanent_delete_cleanup",
    "execution_attempts",
    "_scheduler_gpu_assignment",
    "operator_force_run",
    "gpu_id",
    "pinned_gpu",
    "pinned_gpus",
    "bcp_gpu_ids",
    "work_dir",
    "nextflow_work_dir",
    "nextflow_run_id",
    "resume_job_id",
    "resume_work_dir",
    "resume_source_dir",
    "resume_stage_work_dir",
    "reorchestrated_from_job_id",
    "checkpoint_successor",
    SCIENTIFIC_REVISION_KEY,
    "core_protein_requested_params",
    "esmf_msa_preparation",
    "esmf_requested_settings_json",
    "esmf_msa_preparation_json",
    "fampnn_analysis_policy",
    "fampnn_analysis_declaration",
    "fampnn_analysis_declaration_path",
    "fampnn_analysis_declaration_sha256",
})

_MODEL_DISPLAY_NAMES: dict[str, str] = {
    "protenix": "Protenix V2",
    "boltz2": "Boltz-2",
    "boltz_cp_experimental": "Boltz-CP",
    "esmfold2": "ESMFold2",
    "opendde": "OpenDDE",
    "fold_cp": "Fold-CP",
    "bindcraft2": "BindCraft2",
    "antibody_denovo": "Antibody De Novo",
    "boltzgen": "BoltzGen",
    "rfd3": "RFD3",
    "rfd4_proteina": "RFD4-Proteina",
    "ppiflow": "PPIFlow",
    "fampnn": "FAMPNN",
    "proteinmpnn": "ProteinMPNN",
    "ligandmpnn": "LigandMPNN",
    "protonpottsmpnn": "ProtonPottsMPNN",
    "caliby_experimental": "Caliby",
    "protein_modification_experimental": "Protein Modification",
    "protein_local_redesign": "Local Redesign",
    "pytorch_frustratometer": "Frustratometer",
    "molecular_dynamics": "Molecular Dynamics",
    "conformational_mapping": "Conformational Mapping",
}

_CM_BACKEND_LABELS: dict[str, str] = {
    "bioemu2_ensemble": "BioEmu2",
    "protenix_v2_ensemble": "Protenix V2 Ensemble",
    "opendde_v2_ensemble": "OpenDDE V2",
    "confornets": "ConforNets",
    "external_import": "External Import",
}


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        text_val = value.isoformat()
        return text_val if text_val.endswith("Z") or "+" in text_val else text_val + "Z"
    return str(value)


def _safe_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalize_execution_policy(value: Any) -> dict[str, str]:
    if isinstance(value, ExecutionPolicy):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        try:
            return ExecutionPolicy.model_validate(dict(value)).model_dump(mode="json")
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid execution_policy: {exc.errors()[0]['msg']}") from exc
    return ExecutionPolicy().model_dump(mode="json")


def _validate_native_route(route: str) -> str:
    cleaned = str(route or "").strip()
    if (
        not cleaned
        or len(cleaned) > 500
        or not cleaned.startswith("/submit")
        or cleaned.startswith("//")
        or "://" in cleaned
        or "\n" in cleaned
        or "\r" in cleaned
    ):
        raise HTTPException(status_code=422, detail="native_route must start with /submit and be a local relative path")
    if len(cleaned) > 7 and cleaned[7] not in {"?", "/", "#"}:
        raise HTTPException(status_code=422, detail="native_route must start with /submit")
    return cleaned


def default_native_route(payload_kind: str, model_id: str, mode: str) -> str:
    m = (model_id or "").strip()
    md = (mode or "").strip()
    if payload_kind == "md_intent" or m == "molecular_dynamics":
        return "/submit?template=molecular_dynamics"
    if payload_kind == "cm_request" or m == "conformational_mapping":
        return "/submit?template=conformational_mapping"
    if m in {"protenix", "boltz2", "esmfold2", "opendde", "fold_cp"} and md in {"predict", "complex"}:
        pred_method = "boltz" if m == "boltz2" else m
        return f"/submit?template=structure_prediction&pred_method={quote(pred_method, safe='')}"
    if m == "boltz_cp_experimental":
        return "/submit?template=structure_prediction&pred_method=fold_cp"
    if m in {"bindcraft2", "antibody_denovo"}:
        return "/submit?template=binder_design"
    if m in {"protein_modification_experimental", "protein_local_redesign"}:
        return "/submit?template=protein_modification_experimental"
    return f"/submit?model={quote(m, safe='')}&mode={quote(md, safe='')}"


def _job_open_href(job: Job) -> str:
    status_lower = str(job.status or "").strip().lower()
    if status_lower == "completed":
        return f"/designs/{job.id}"
    return f"/jobs/{job.id}"


def _type_group_label(model_id: str, mode: str | None) -> str:
    base = _MODEL_DISPLAY_NAMES.get(model_id) or model_id.replace("_", " ").title()
    if mode:
        if model_id == "conformational_mapping":
            mode_label = _CM_BACKEND_LABELS.get(mode, mode.replace("_", " "))
        else:
            mode_label = mode.replace("_", " ")
        return f"{base} · {mode_label}"
    return base


async def _load_project_meta(
    experiment_session: AsyncSession,
    project_id: str,
    *,
    require_compute: bool = False,
) -> dict[str, Any]:
    """Read-only workspace validation against experiments.db."""
    row = (
        await experiment_session.execute(
            select(ExperimentAggregateHead, ExperimentRevision.canonical_payload)
            .join(
                ExperimentRevision,
                ExperimentRevision.resource_id == ExperimentAggregateHead.current_revision_id,
            )
            .where(
                ExperimentAggregateHead.aggregate_id == project_id,
                ExperimentAggregateHead.aggregate_kind == "workspace",
            )
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")
    head, payload_raw = row
    payload = _safe_json(payload_raw)
    project_scope = "ngs_molbio_local" if payload.get("project_scope") == "ngs_molbio_local" else "global"
    if require_compute and project_scope == "ngs_molbio_local":
        raise HTTPException(
            status_code=422,
            detail="Project job cards are disabled for NGS/MolBio-only local projects",
        )
    return {
        "id": head.aggregate_id,
        "name": str(payload.get("name") or head.display_name or project_id),
        "project_scope": project_scope,
    }


def _sync_placement(
    payload_kind: str,
    submission_payload: Mapping[str, Any] | None,
    editor_state: Mapping[str, Any] | None,
    *,
    execution_target_id: str | None,
    execution_policy: Mapping[str, Any],
    pinned_gpu: int | None,
) -> tuple[dict[str, Any], dict[str, Any], str | None, dict[str, str], int | None]:
    """Synchronize placement across card columns, submission_payload, and editor_state."""
    target_id = execution_target_id.strip() if isinstance(execution_target_id, str) and execution_target_id.strip() else None
    policy = _normalize_execution_policy(execution_policy)
    eff_pinned_gpu = None if is_execution_target_pool(target_id) else pinned_gpu

    sub = copy.deepcopy(dict(submission_payload or {}))
    ed = copy.deepcopy(dict(editor_state or {}))

    if payload_kind == "core_job":
        sub["execution_target_id"] = target_id
        sub["execution_policy"] = dict(policy)
        sub["pinned_gpu"] = eff_pinned_gpu
        ed["execution_target_id"] = target_id
        ed["execution_policy"] = dict(policy)
        ed["pinned_gpu"] = eff_pinned_gpu
        if isinstance(ed.get("native_job_request"), dict):
            ed["native_job_request"] = {
                **ed["native_job_request"],
                "execution_target_id": target_id,
                "execution_policy": dict(policy),
                "pinned_gpu": eff_pinned_gpu,
            }
    elif payload_kind == "md_intent":
        intent_target = sub["intent"] if isinstance(sub.get("intent"), dict) else sub
        intent_target["execution_target_id"] = target_id
        intent_target["execution_policy"] = dict(policy)
        ed["execution_target_id"] = target_id
        ed["execution_policy"] = dict(policy)
        ed["pinned_gpu"] = eff_pinned_gpu
        if isinstance(ed.get("intent"), dict):
            ed["intent"] = {
                **ed["intent"],
                "execution_target_id": target_id,
                "execution_policy": dict(policy),
            }
    elif payload_kind == "cm_request":
        req_target = sub["request"] if isinstance(sub.get("request"), dict) else sub
        req_target["execution_target_id"] = target_id
        req_target["execution_policy"] = dict(policy)
        ed["execution_target_id"] = target_id
        ed["execution_policy"] = dict(policy)
        ed["pinned_gpu"] = eff_pinned_gpu
        if isinstance(ed.get("request"), dict):
            ed["request"] = {
                **ed["request"],
                "execution_target_id": target_id,
                "execution_policy": dict(policy),
            }
    return sub, ed, target_id, policy, eff_pinned_gpu


_MD_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _sanitize_md_intent_name(raw_name: Any, fallback: str = "md_simulation") -> str:
    text = str(raw_name or "").strip()
    if _MD_SLUG_RE.fullmatch(text):
        return text
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._-")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"md_{cleaned}" if cleaned else fallback
    cleaned = cleaned[:128]
    return cleaned if _MD_SLUG_RE.fullmatch(cleaned) else fallback


def _unwrap_md_intent_dict(submission_payload: Mapping[str, Any]) -> dict[str, Any]:
    raw = submission_payload.get("intent") if isinstance(submission_payload.get("intent"), Mapping) else submission_payload
    return copy.deepcopy(dict(raw or {}))


def _unwrap_cm_request_dict(submission_payload: Mapping[str, Any]) -> dict[str, Any]:
    raw = submission_payload.get("request") if isinstance(submission_payload.get("request"), Mapping) else submission_payload
    return copy.deepcopy(dict(raw or {}))


def _build_core_job_create(
    submission_payload: Mapping[str, Any],
    *,
    fallback_name: str,
    fallback_model_id: str,
    fallback_mode: str,
    execution_target_id: str | None,
    execution_policy: Mapping[str, Any],
    pinned_gpu: int | None,
    execution_plan_approval: str | None = None,
) -> JobCreate:
    raw = copy.deepcopy(dict(submission_payload or {}))
    params = raw.get("params")
    params_dict = copy.deepcopy(dict(params)) if isinstance(params, Mapping) else {}
    params_dict.pop("remote_result_policy", None)
    params_dict.pop("execution_policy", None)
    params_dict.pop("permanent_delete_cleanup", None)

    candidate: dict[str, Any] = {
        "name": str(raw.get("name") or fallback_name).strip() or fallback_name,
        "model_id": str(raw.get("model_id") or fallback_model_id).strip(),
        "mode": str(raw.get("mode") or fallback_mode).strip(),
        "params": params_dict,
        "execution_target_id": execution_target_id,
        "execution_policy": _normalize_execution_policy(execution_policy),
        "pinned_gpu": None if execution_target_id else pinned_gpu,
        "execution_plan_approval": execution_plan_approval,
        "launch_context_id": None,
    }
    for opt_key in (
        "source_structure",
        "sequence_design",
        "binder_round",
        "binder_round_step",
        "fampnn_analysis_overrides",
        "sequence_length",
    ):
        if raw.get(opt_key) is not None:
            candidate[opt_key] = raw[opt_key]
    return JobCreate.model_validate(candidate)


def _validate_submission_payload(
    payload_kind: str,
    submission_payload: Mapping[str, Any],
    *,
    name: str,
    model_id: str,
    mode: str,
    execution_target_id: str | None,
    execution_policy: Mapping[str, Any],
    pinned_gpu: int | None,
) -> tuple[bool, str | None]:
    """Validate submission_payload against the owning family's schema."""
    try:
        if payload_kind == "core_job":
            if model_id == "conformational_mapping":
                return False, "conformational_mapping cards must use payload_kind='cm_request'"
            _build_core_job_create(
                submission_payload,
                fallback_name=name,
                fallback_model_id=model_id,
                fallback_mode=mode,
                execution_target_id=execution_target_id,
                execution_policy=execution_policy,
                pinned_gpu=pinned_gpu,
            )
            return True, None
        if payload_kind == "md_intent":
            intent_dict = _unwrap_md_intent_dict(submission_payload)
            intent_dict["name"] = _sanitize_md_intent_name(intent_dict.get("name") or name)
            intent_dict["execution_target_id"] = execution_target_id
            intent_dict["execution_policy"] = _normalize_execution_policy(execution_policy)
            intent_dict["launch_context_id"] = None
            MdLaunchPreviewRequest.model_validate({"schema_version": "bms.md.launch-preview-request.v1", "intent": intent_dict})
            return True, None
        if payload_kind == "cm_request":
            req_dict = _unwrap_cm_request_dict(submission_payload)
            req_dict.setdefault("name", name)
            req_dict["execution_target_id"] = execution_target_id
            req_dict["execution_policy"] = _normalize_execution_policy(execution_policy)
            req_dict.pop("idempotency_key", None)
            SubmitRequest.model_validate(req_dict)
            return True, None
        return False, f"Unsupported payload_kind: {payload_kind}"
    except (ValidationError, ValueError) as exc:
        return False, str(exc)


def build_settings_summary(
    payload_kind: str,
    model_id: str,
    mode: str,
    submission_payload: Mapping[str, Any] | None,
    editor_state: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Derive a concise server-side settings summary list for card-face rendering."""
    sub = submission_payload if isinstance(submission_payload, Mapping) else {}
    ed = editor_state if isinstance(editor_state, Mapping) else {}
    items: list[dict[str, Any]] = []

    def add(key: str, label: str, value: Any, *, span: int | None = None) -> None:
        text_val = str(value).strip() if value is not None else ""
        if not text_val:
            return
        if len(text_val) > 120:
            text_val = text_val[:117] + "..."
        entry: dict[str, Any] = {"key": key, "label": label, "value": text_val}
        if span in (1, 2):
            entry["span"] = span
        items.append(entry)

    if payload_kind == "md_intent":
        intent = _unwrap_md_intent_dict(sub)
        if "input" in intent and isinstance(intent.get("input"), Mapping):
            inp = intent["input"]
            src_ref = inp.get("source_ref") if isinstance(inp.get("source_ref"), Mapping) else {}
            src_label = src_ref.get("id") or inp.get("structure") or inp.get("kind")
            if src_label:
                add("source", "Source", src_label, span=2)
            if inp.get("chemistry_profile_id"):
                add("chemistry", "Chemistry", inp["chemistry_profile_id"])
            engine = intent.get("engine") or "gromacs"
            replicas = intent.get("replicas") or 1
            stages = intent.get("stages") if isinstance(intent.get("stages"), list) else []
            add("run", "Simulation", f"{engine} · {replicas}x · {len(stages)} stages")
        else:
            src_ref = intent.get("source_ref") if isinstance(intent.get("source_ref"), Mapping) else {}
            if src_ref:
                kind = src_ref.get("kind", "source")
                sid = src_ref.get("id") or src_ref.get("pdb_id") or ""
                add("source", "Source", f"{kind}: {sid}" if sid else kind, span=2)
            if intent.get("chemistry_profile_id"):
                add("chemistry", "Forcefield", intent["chemistry_profile_id"])
            rs = intent.get("requested_settings") if isinstance(intent.get("requested_settings"), Mapping) else {}
            prod_parts: list[str] = []
            if rs.get("production_ns") is not None:
                prod_parts.append(f"{rs['production_ns']} ns")
            if rs.get("replicas") is not None:
                prod_parts.append(f"{rs['replicas']}x rep")
            if rs.get("temperature_k") is not None:
                prod_parts.append(f"{rs['temperature_k']} K")
            if prod_parts:
                add("production", "Production", " · ".join(prod_parts))
            if rs.get("salt_molar") is not None:
                add("solvent", "Solvent", f"{rs['salt_molar']} M salt")
        return items[:6]

    if payload_kind == "cm_request":
        req = _unwrap_cm_request_dict(sub)
        backend = str(req.get("backend") or sub.get("backend") or mode or "")
        add("backend", "Backend", _CM_BACKEND_LABELS.get(backend, backend))
        seeds = req.get("ordered_seeds")
        sps = req.get("samples_per_seed")
        if isinstance(seeds, list) and sps:
            add("sampling", "Sampling", f"{len(seeds)} seeds × {sps} samples")
        bioemu2 = req.get("bioemu2") if isinstance(req.get("bioemu2"), Mapping) else None
        if bioemu2:
            sampling_kind = bioemu2.get("sampling_kind") or bioemu2.get("mode")
            prop = bioemu2.get("propagation") if isinstance(bioemu2.get("propagation"), Mapping) else None
            if prop and prop.get("rollout_steps"):
                add("bioemu2", "Rollout", f"{prop['rollout_steps']} steps · {prop.get('lag_time_ns', '')} ns")
            elif sampling_kind:
                add("bioemu2", "Mode", str(sampling_kind))
        frust = req.get("frustratometer_requiredness")
        if frust:
            add("frustratometer", "Frustratometer", str(frust))
        src = (
            req.get("registered_snapshot_id")
            or (req.get("registered_artifact_ids") or [None])[0]
            or req.get("registered_sequence_id")
        )
        if src:
            add("source", "Source", src, span=2)
        return items[:6]

    # core_job
    params = sub.get("params") if isinstance(sub.get("params"), Mapping) else {}
    if model_id == "bindcraft2":
        bc2 = params.get("bindcraft2_settings") if isinstance(params.get("bindcraft2_settings"), Mapping) else {}
        targets = bc2.get("targets") if isinstance(bc2.get("targets"), list) else []
        if targets and isinstance(targets[0], Mapping):
            t0 = targets[0]
            t_parts = [str(t0.get("name") or Path(str(t0.get("target_path") or "target")).stem)]
            if t0.get("chains"):
                t_parts.append(f"chains {t0['chains']}")
            if t0.get("hotspots"):
                t_parts.append(f"hotspots {t0['hotspots']}")
            add("target", "Target", " · ".join(t_parts), span=2)
        lengths = bc2.get("binder_lengths")
        if isinstance(lengths, list) and len(lengths) == 2:
            add("lengths", "Binder Length", f"{lengths[0]}–{lengths[1]} aa")
        if bc2.get("modality"):
            add("modality", "Modality", str(bc2["modality"]))
        budget_parts: list[str] = []
        if bc2.get("number_of_final_designs"):
            budget_parts.append(f"{bc2['number_of_final_designs']} final")
        if bc2.get("max_trajectories"):
            budget_parts.append(f"{bc2['max_trajectories']} traj")
        if budget_parts:
            add("budget", "Budget", " · ".join(budget_parts))
        bround = sub.get("binder_round") if isinstance(sub.get("binder_round"), Mapping) else None
        if bround and bround.get("enabled"):
            seq_models = [m.get("model_id") for m in (bround.get("sequence_design") or []) if isinstance(m, Mapping) and m.get("model_id")]
            pred_models = [m.get("model_id") for m in (bround.get("prediction") or []) if isinstance(m, Mapping) and m.get("model_id")]
            round_desc = " → ".join([p for p in (", ".join(seq_models), ", ".join(pred_models)) if p])
            if round_desc:
                add("round", "Round Pipeline", round_desc, span=2)
        return items[:6]

    # Structure prediction & general protein models
    components = params.get("complex_components")
    if isinstance(components, list) and components:
        comp_strs: list[str] = []
        for comp in components[:4]:
            if not isinstance(comp, Mapping):
                continue
            cid = comp.get("id") or ""
            cname = comp.get("name") or comp.get("ccd") or comp.get("ion") or comp.get("type") or "chain"
            seq = comp.get("sequence")
            if isinstance(seq, str) and seq:
                comp_strs.append(f"{cid}:{cname} ({len(seq)}aa)" if cid else f"{cname} ({len(seq)}aa)")
            else:
                comp_strs.append(f"{cid}:{cname}" if cid else str(cname))
        if len(components) > 4:
            comp_strs.append(f"+{len(components) - 4} more")
        add("chains", "Components", ", ".join(comp_strs), span=2)
    else:
        seq = params.get("sequence") or params.get("sequence_input")
        if isinstance(seq, str) and seq.strip():
            add("sequence", "Sequence", f"{len(seq.strip())} aa")
        elif params.get("rfd_input_pdb") or params.get("input_pdb") or params.get("target_pdb"):
            raw_pdb = str(params.get("rfd_input_pdb") or params.get("input_pdb") or params.get("target_pdb"))
            add("input", "Input", Path(raw_pdb).name, span=2)

    # Sampling / cycles / steps
    samp_parts: list[str] = []
    seeds = params.get("protenix_seeds") or params.get("seeds")
    if isinstance(seeds, str) and seeds.strip():
        seed_count = len([s for s in seeds.split(",") if s.strip()])
        samp_parts.append(f"{seed_count} seeds")
    elif isinstance(seeds, list) and seeds:
        samp_parts.append(f"{len(seeds)} seeds")
    if params.get("protenix_n_sample"):
        samp_parts.append(f"{params['protenix_n_sample']} samples")
    elif params.get("diffusion_samples"):
        samp_parts.append(f"{params['diffusion_samples']} samples")
    if params.get("protenix_n_cycle"):
        samp_parts.append(f"{params['protenix_n_cycle']} cycles")
    elif params.get("recycling_steps"):
        samp_parts.append(f"{params['recycling_steps']} recycles")
    if params.get("protenix_n_step"):
        samp_parts.append(f"{params['protenix_n_step']} steps")
    elif params.get("sampling_steps"):
        samp_parts.append(f"{params['sampling_steps']} steps")
    if samp_parts:
        add("sampling", "Sampling", " · ".join(samp_parts))

    # Design count
    for dkey in ("num_designs", "rfd_num_designs", "n_designs", "num_samples", "seqs_per_design"):
        if params.get(dkey) is not None:
            add("designs", "Designs", f"{params[dkey]}")
            break

    # MSA
    msa_provider = params.get("protenix_msa_backend") or params.get("msa_provider") or params.get("opendde_msa_backend")
    use_msa = params.get("protenix_use_msa", params.get("use_msa"))
    if use_msa is False:
        add("msa", "MSA", "Disabled")
    elif msa_provider:
        msa_labels = {
            "neurosnap_api": "Neurosnap API",
            "colabfold_api": "ColabFold API",
            "local_mmseqs": "Local MMseqs2",
            "local": "Local MSA",
            "none": "Disabled",
        }
        add("msa", "MSA", msa_labels.get(str(msa_provider), str(msa_provider)))

    # Weights / model version
    weights = params.get("protenix_model_weights") or params.get("checkpoint") or params.get("model_weights")
    if weights:
        add("weights", "Weights", str(weights))

    # Contigs / pH
    if params.get("rfd_contigs"):
        add("contigs", "Contigs", str(params["rfd_contigs"]), span=2)
    if params.get("ph") is not None or params.get("target_ph") is not None:
        add("ph", "pH", str(params.get("target_ph", params.get("ph"))))

    if not items:
        add("workflow", "Workflow", _type_group_label(model_id, mode))
        if ed.get("arm"):
            add("arm", "Arm", str(ed["arm"]))
    return items[:6]


async def _project_cards(
    core_session: AsyncSession,
    cards: Sequence[ProjectJobCard],
) -> list[dict[str, Any]]:
    """Project live Job state onto cards without mutating card rows."""
    if not cards:
        return []

    active_job_ids = list({c.active_job_id for c in cards if c.active_job_id})
    jobs_by_id: dict[str, Job] = {}
    claimed_job_ids: set[str] = set()
    started_child_parents: set[str] = set()

    if active_job_ids:
        job_rows = (
            await core_session.scalars(
                select(Job).where(Job.id.in_(active_job_ids), visible_job_clause())
            )
        ).all()
        jobs_by_id = {str(j.id): j for j in job_rows}
        found_ids = list(jobs_by_id.keys())
        if found_ids:
            claimed_job_ids = set(
                (
                    await core_session.scalars(
                        select(Job.id).where(Job.id.in_(found_ids), outstanding_claim_clause())
                    )
                ).all()
            )
            child_rows = (
                await core_session.execute(
                    select(Job.parent_job_id).where(
                        Job.parent_job_id.in_(found_ids),
                        or_(
                            Job.status != "queued",
                            ~Job.queue_status.in_(("queued", "paused")),
                            Job.started_at.is_not(None),
                            Job.assigned_gpu.is_not(None),
                            Job.nextflow_run_id.is_not(None),
                            Job.remote_attempt_id.is_not(None),
                            outstanding_claim_clause(),
                        ),
                    )
                )
            ).scalars().all()
            started_child_parents = {str(pid) for pid in child_rows if pid}

    projected: list[dict[str, Any]] = []
    for card in cards:
        job = jobs_by_id.get(str(card.active_job_id)) if card.active_job_id else None
        active_job_dict: dict[str, Any] | None = None
        effective_state = str(card.card_state)
        can_unqueue = False
        last_run_status: str | None = None

        if job is not None:
            status_lower = str(job.status or "").strip().lower()
            q_status_lower = str(job.queue_status or "").strip().lower()
            remote_state_lower = str(job.remote_state or "").strip().lower()
            has_claim = str(job.id) in claimed_job_ids
            has_started_child = str(job.id) in started_child_parents
            unstarted_unclaimed = (
                status_lower == "queued"
                and q_status_lower in {"queued", "paused"}
                and job.started_at is None
                and job.assigned_gpu is None
                and job.nextflow_run_id is None
                and job.remote_attempt_id is None
                and not has_claim
            )

            if status_lower in {"running", "awaiting_input"}:
                effective_state = status_lower
                can_unqueue = False
            elif (
                q_status_lower in {"preparing", "cancelling"}
                or remote_state_lower == "preparing"
                or (status_lower == "queued" and not unstarted_unclaimed)
            ):
                effective_state = "preparing"
                can_unqueue = False
            elif unstarted_unclaimed:
                effective_state = "queued"
                can_unqueue = not has_started_child
            elif status_lower in TERMINAL_JOB_STATUSES:
                effective_state = str(card.card_state)
                can_unqueue = False
                last_run_status = "cancelled" if status_lower == "canceled" else status_lower
            else:
                effective_state = str(card.card_state)
                can_unqueue = False
                last_run_status = status_lower or None

            active_job_dict = {
                "id": str(job.id),
                "name": str(job.name),
                "status": str(job.status),
                "queue_status": str(job.queue_status),
                "remote_state": job.remote_state,
                "paused": bool(job.paused),
                "assigned_gpu": job.assigned_gpu,
                "execution_target_id": job.execution_target_id,
                "created_at": _iso(job.created_at),
                "started_at": _iso(job.started_at),
                "completed_at": _iso(job.completed_at),
                "error_message": job.error_message,
                "open_href": _job_open_href(job),
            }

        summary = card.settings_summary if isinstance(card.settings_summary, list) else []
        if not summary:
            summary = build_settings_summary(
                card.payload_kind,
                card.model_id,
                card.mode,
                card.submission_payload,
                card.editor_state,
            )

        projected.append(
            {
                "id": str(card.id),
                "project_id": card.project_id,
                "experiment_id": card.experiment_id,
                "name": str(card.name),
                "description": card.description,
                "card_state": str(card.card_state),
                "effective_state": effective_state,
                "last_run_status": last_run_status,
                "can_unqueue": can_unqueue,
                "is_ready": bool(card.is_ready),
                "payload_kind": str(card.payload_kind),
                "model_id": str(card.model_id),
                "mode": str(card.mode),
                "native_route": str(card.native_route),
                "editor_state": dict(card.editor_state) if isinstance(card.editor_state, dict) else {},
                "submission_payload": dict(card.submission_payload) if isinstance(card.submission_payload, dict) else {},
                "settings_summary": summary,
                "execution_target_id": card.execution_target_id,
                "execution_policy": _normalize_execution_policy(card.execution_policy),
                "pinned_gpu": card.pinned_gpu,
                "queue_position": card.queue_position,
                "source_template_id": card.source_template_id,
                "source_job_id": card.source_job_id,
                "source_setup_context_id": card.source_setup_context_id,
                "active_job_id": str(job.id) if job is not None else None,
                "active_job": active_job_dict,
                "run_history_job_ids": list(card.run_history_job_ids) if isinstance(card.run_history_job_ids, list) else [],
                "created_at": _iso(card.created_at),
                "updated_at": _iso(card.updated_at),
            }
        )
    return projected


async def _renormalize_staged_positions(
    core_session: AsyncSession,
    project_id: str,
    *,
    ordered_ids: Sequence[str] | None = None,
) -> list[ProjectJobCard]:
    """Assign dense 0..N-1 queue_position for all staged cards in project_id."""
    staged = list(
        (
            await core_session.scalars(
                select(ProjectJobCard)
                .where(
                    ProjectJobCard.project_id == project_id,
                    ProjectJobCard.card_state == "staged",
                )
                .order_by(
                    ProjectJobCard.queue_position.is_(None),
                    ProjectJobCard.queue_position.asc(),
                    ProjectJobCard.created_at.asc(),
                    ProjectJobCard.id.asc(),
                )
            )
        ).all()
    )
    if ordered_ids is not None:
        by_id = {str(c.id): c for c in staged}
        placed: list[ProjectJobCard] = []
        seen: set[str] = set()
        for cid in ordered_ids:
            card = by_id.get(str(cid))
            if card is not None and str(cid) not in seen:
                placed.append(card)
                seen.add(str(cid))
        for card in staged:
            if str(card.id) not in seen:
                placed.append(card)
        staged = placed
    for idx, card in enumerate(staged):
        card.queue_position = idx
    return staged


def _list_local_gpus_safe() -> list[dict[str, Any]]:
    try:
        gpus = get_gpu_stats()
    except Exception:
        return []
    result: list[dict[str, Any]] = []
    for gpu in gpus:
        result.append(
            {
                "index": int(gpu.index),
                "name": str(gpu.name),
                "memory_total_mb": int(gpu.memory_total_mb) if gpu.memory_total_mb is not None else None,
            }
        )
    return result


async def _list_remote_targets_readonly(core_session: AsyncSession) -> list[dict[str, Any]]:
    from services.remote_execution.targets import runtime_target_query, _runtime_target_row
    rows = [
        _runtime_target_row(row)
        for row in (
            await core_session.execute(
                runtime_target_query().order_by(
                    ExecutionTarget.active.desc(),
                    ExecutionTarget.updated_at.desc(),
                    ExecutionTarget.id.asc(),
                )
            )
        ).mappings()
    ]
    items: list[dict[str, Any]] = []
    for t in rows:
        meta = t.provider_metadata if isinstance(t.provider_metadata, dict) else {}
        inventory = meta.get("inventory") if isinstance(meta.get("inventory"), dict) else {}
        if not (t.active or t.leased_job_id or inventory.get("present") is True):
            continue
        caps = t.capabilities if isinstance(t.capabilities, dict) else {}
        setup = meta.get("setup") if isinstance(meta.get("setup"), dict) else {}
        gpu_count_raw = caps.get("gpu_count")
        try:
            gpu_count = int(gpu_count_raw) if gpu_count_raw is not None else 1
        except (TypeError, ValueError):
            gpu_count = 1
        inv_gpus_raw = inventory.get("gpus") if isinstance(inventory.get("gpus"), list) else []
        norm_gpu_count = max(1, gpu_count)
        gpus_list = [
            {
                "index": int(g["index"]),
                "name": str(g.get("name") or caps.get("gpu_name") or f"GPU {g['index']}"),
            }
            for g in inv_gpus_raw
            if isinstance(g, dict) and isinstance(g.get("index"), int)
        ]
        if not gpus_list:
            gpus_list = [
                {"index": idx, "name": str(caps.get("gpu_name") or f"GPU {idx}")}
                for idx in range(norm_gpu_count)
            ]
        items.append(
            {
                "id": str(t.id),
                "label": str(t.name or t.id),
                "provider": str(t.provider or ""),
                "gpu_name": str(caps["gpu_name"]) if caps.get("gpu_name") else None,
                "gpu_count": norm_gpu_count,
                "gpus": gpus_list,
                "ready": bool(target_eligible(t)),
                "phase": str(setup.get("phase") or t.state or "") or None,
            }
        )
    return items


def _extract_setup_label(
    draft: Mapping[str, Any],
    workflow_display_name: str | None,
    capability_id: str,
) -> str:
    native_req = draft.get("native_job_request") if isinstance(draft.get("native_job_request"), Mapping) else {}
    ed = draft.get("editor_state") if isinstance(draft.get("editor_state"), Mapping) else {}
    for candidate in (
        native_req.get("name"),
        ed.get("job_name"),
        ed.get("system_name"),
        ed.get("name"),
        workflow_display_name,
        capability_id,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()[:255]
    return capability_id[:255]


async def _list_unimported_open_setups(
    experiment_session: AsyncSession,
    core_session: AsyncSession,
    project_id: str,
) -> list[dict[str, Any]]:
    exp_head = aliased(ExperimentAggregateHead)
    rows = (
        await experiment_session.execute(
            select(
                ExperimentWorkflowSetupContext.setup_context_id,
                ExperimentWorkflowSetupContext.capability_id,
                ExperimentWorkflowSetupContext.updated_at,
                ExperimentWorkflowSetupContext.draft_json,
                ExperimentAggregateHead.display_name,
            )
            .outerjoin(
                ExperimentAggregateHead,
                ExperimentAggregateHead.aggregate_id == ExperimentWorkflowSetupContext.workflow_id,
            )
            .outerjoin(
                exp_head,
                exp_head.aggregate_id == ExperimentWorkflowSetupContext.global_experiment_id,
            )
            .where(
                ExperimentWorkflowSetupContext.project_id == project_id,
                ExperimentWorkflowSetupContext.deleted_at.is_(None),
                ExperimentWorkflowSetupContext.lifecycle_state == "open",
                or_(exp_head.lifecycle_state.is_(None), exp_head.lifecycle_state != "archived"),
            )
            .order_by(
                ExperimentWorkflowSetupContext.updated_at.desc(),
                ExperimentWorkflowSetupContext.setup_context_id.asc(),
            )
        )
    ).all()
    if not rows:
        return []
    setup_ids = [str(r[0]) for r in rows]
    imported = set(
        (
            await core_session.scalars(
                select(ProjectJobCard.source_setup_context_id).where(
                    ProjectJobCard.source_setup_context_id.in_(setup_ids)
                )
            )
        ).all()
    )
    result: list[dict[str, Any]] = []
    for sid, cap_id, updated_at, draft_json, wf_label in rows:
        if str(sid) in imported:
            continue
        draft = _safe_json(draft_json)
        result.append(
            {
                "setup_context_id": str(sid),
                "label": _extract_setup_label(draft, wf_label, str(cap_id)),
                "capability_id": str(cap_id),
                "updated_at": _iso(updated_at),
            }
        )
    return result


async def _list_untracked_active_project_jobs(
    experiment_session: AsyncSession,
    core_session: AsyncSession,
    project_id: str,
    tracked_active_job_ids: set[str],
    remote_targets_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Read-only discovery of live/queued project jobs not yet tracked by a ProjectJobCard."""
    lc_rows = (
        await experiment_session.execute(
            select(
                ExperimentLaunchContext.canonical_job_id,
                ExperimentLaunchContext.global_experiment_id,
                ExperimentLaunchContext.workflow_id,
            ).where(
                ExperimentLaunchContext.project_id == project_id,
                ExperimentLaunchContext.canonical_job_id.is_not(None),
            )
        )
    ).all()
    ra_rows = (
        await experiment_session.execute(
            select(
                ExperimentRunAttempt.scheduler_job_id,
                ExperimentLaunchContext.global_experiment_id,
                ExperimentLaunchContext.domain_experiment_id,
                ExperimentLaunchContext.workflow_id,
            )
            .outerjoin(
                ExperimentLaunchContext,
                ExperimentLaunchContext.run_attempt_id == ExperimentRunAttempt.resource_id,
            )
            .where(
                ExperimentRunAttempt.workspace_id == project_id,
                ExperimentRunAttempt.scheduler_job_id.is_not(None),
            )
        )
    ).all()

    job_meta: dict[str, dict[str, str | None]] = {}
    wf_ids_needed: set[str] = set()
    dom_ids_needed: set[str] = set()
    exp_ids_needed: set[str] = set()
    for jid_raw, gexp_id, wf_id in lc_rows:
        jid = str(jid_raw or "").strip()
        if not jid or jid in tracked_active_job_ids:
            continue
        job_meta[jid] = {
            "experiment_id": str(gexp_id) if gexp_id else None,
            "workflow_id": str(wf_id) if wf_id else None,
            "domain_id": None,
        }
        if gexp_id:
            exp_ids_needed.add(str(gexp_id))
        if wf_id:
            wf_ids_needed.add(str(wf_id))
    for jid_raw, gexp_id, dom_id, wf_id in ra_rows:
        jid = str(jid_raw or "").strip()
        if not jid or jid in tracked_active_job_ids:
            continue
        entry = job_meta.setdefault(jid, {"experiment_id": None, "workflow_id": None, "domain_id": None})
        if gexp_id and not entry["experiment_id"]:
            entry["experiment_id"] = str(gexp_id)
            exp_ids_needed.add(str(gexp_id))
        if dom_id and not entry["domain_id"]:
            entry["domain_id"] = str(dom_id)
            dom_ids_needed.add(str(dom_id))
        if wf_id and not entry["workflow_id"]:
            entry["workflow_id"] = str(wf_id)
            wf_ids_needed.add(str(wf_id))

    if not job_meta:
        return []

    candidate_ids = list(job_meta.keys())
    active_jobs = list(
        (
            await core_session.scalars(
                select(Job)
                .where(
                    Job.id.in_(candidate_ids),
                    visible_job_clause(),
                    Job.status.in_(("queued", "preparing", "running", "awaiting_input")),
                )
                .order_by(Job.created_at.asc(), Job.id.asc())
            )
        ).all()
    )
    active_jobs = [j for j in active_jobs if not _is_internal_child_job(j)]
    if not active_jobs:
        return []

    active_ids = [str(j.id) for j in active_jobs]
    claimed_ids = set(
        str(jid)
        for jid in (
            await core_session.scalars(
                select(Job.id).where(Job.id.in_(active_ids), outstanding_claim_clause())
            )
        ).all()
    )
    started_child_parents = set(
        str(pid)
        for pid in (
            await core_session.scalars(
                select(Job.parent_job_id).where(
                    Job.parent_job_id.in_(active_ids),
                    or_(
                        Job.status != "queued",
                        ~Job.queue_status.in_(("queued", "paused")),
                        Job.started_at.is_not(None),
                        Job.assigned_gpu.is_not(None),
                        Job.nextflow_run_id.is_not(None),
                        Job.remote_attempt_id.is_not(None),
                        outstanding_claim_clause(),
                    ),
                )
            )
        ).all()
        if pid
    )

    # Resolve experiment names and setup_context_ids cleanly in batched read-only queries
    dom_to_exp: dict[str, str] = {}
    if dom_ids_needed:
        dom_rows = (
            await experiment_session.execute(
                select(ExperimentAggregateHead.aggregate_id, ExperimentAggregateHead.parent_id).where(
                    ExperimentAggregateHead.aggregate_id.in_(list(dom_ids_needed))
                )
            )
        ).all()
        for did, pid_exp in dom_rows:
            if pid_exp:
                dom_to_exp[str(did)] = str(pid_exp)
                exp_ids_needed.add(str(pid_exp))

    exp_names: dict[str, str] = {}
    if exp_ids_needed:
        exp_rows = (
            await experiment_session.execute(
                select(ExperimentAggregateHead.aggregate_id, ExperimentAggregateHead.display_name).where(
                    ExperimentAggregateHead.aggregate_id.in_(list(exp_ids_needed))
                )
            )
        ).all()
        exp_names = {str(eid): str(name or eid) for eid, name in exp_rows}

    wf_to_setup: dict[str, str] = {}
    if wf_ids_needed:
        sc_rows = (
            await experiment_session.execute(
                select(
                    ExperimentWorkflowSetupContext.workflow_id,
                    ExperimentWorkflowSetupContext.setup_context_id,
                ).where(
                    ExperimentWorkflowSetupContext.project_id == project_id,
                    ExperimentWorkflowSetupContext.workflow_id.in_(list(wf_ids_needed)),
                    ExperimentWorkflowSetupContext.deleted_at.is_(None),
                )
            )
        ).all()
        for wf_id, sid in sc_rows:
            if wf_id and str(wf_id) not in wf_to_setup:
                wf_to_setup[str(wf_id)] = str(sid)

    result: list[dict[str, Any]] = []
    for job in active_jobs:
        jid = str(job.id)
        meta = job_meta.get(jid) or {}
        exp_id = meta.get("experiment_id") or (dom_to_exp.get(meta["domain_id"]) if meta.get("domain_id") else None)
        wf_id = meta.get("workflow_id")
        setup_id = wf_to_setup.get(wf_id) if wf_id else None

        status_lower = str(job.status or "").strip().lower()
        q_status_lower = str(job.queue_status or "").strip().lower()
        remote_state_lower = str(job.remote_state or "").strip().lower()
        unstarted_unclaimed = (
            status_lower == "queued"
            and q_status_lower in {"queued", "paused"}
            and job.started_at is None
            and job.assigned_gpu is None
            and job.nextflow_run_id is None
            and job.remote_attempt_id is None
            and jid not in claimed_ids
        )
        if status_lower in {"running", "awaiting_input"}:
            eff_state = status_lower
            can_recall = False
        elif (
            q_status_lower in {"preparing", "cancelling"}
            or remote_state_lower == "preparing"
            or (status_lower == "queued" and not unstarted_unclaimed)
        ):
            eff_state = "preparing"
            can_recall = False
        else:
            eff_state = "queued"
            can_recall = jid not in started_child_parents

        target_id = str(job.execution_target_id) if job.execution_target_id else None
        if not target_id:
            target_label = "Local"
        elif target_id in remote_targets_by_id:
            rt = remote_targets_by_id[target_id]
            target_label = f"Remote · {rt.get('label') or target_id}"
        elif is_execution_target_pool(target_id):
            target_label = target_id.replace("pool:", "Pool · ")
        else:
            target_label = f"Remote · {target_id}"

        params = job.params if isinstance(job.params, dict) else {}
        payload_kind = (
            "md_intent"
            if job.model_id == "molecular_dynamics"
            else "cm_request"
            if job.model_id == "conformational_mapping"
            else "core_job"
        )
        summary = build_settings_summary(
            payload_kind,
            str(job.model_id or ""),
            str(job.mode or ""),
            {"params": params} if payload_kind == "core_job" else params,
            params,
        )
        result.append(
            {
                "job_id": jid,
                "name": str(job.name or jid),
                "model_id": str(job.model_id or ""),
                "mode": str(job.mode or ""),
                "type_label": _type_group_label(str(job.model_id or ""), job.mode),
                "status": str(job.status or "queued"),
                "queue_status": str(job.queue_status or ""),
                "effective_state": eff_state,
                "batch_id": str(job.batch_id) if job.batch_id else None,
                "batch_name": str(job.batch_name) if job.batch_name else None,
                "experiment_id": exp_id,
                "experiment_name": exp_names.get(exp_id) if exp_id else None,
                "setup_context_id": setup_id,
                "execution_target_id": target_id,
                "execution_target_label": target_label,
                "settings_summary": summary,
                "created_at": _iso(job.created_at),
                "open_href": _job_open_href(job),
                "can_recall_to_staged": can_recall,
            }
        )
    return result


async def list_project_job_cards(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
) -> dict[str, Any]:
    """Pure read-only listing of cards, type groups, targets, and unimported setups."""
    await _load_project_meta(experiment_session, project_id, require_compute=False)

    cards = list(
        (
            await core_session.scalars(
                select(ProjectJobCard)
                .where(
                    or_(
                        ProjectJobCard.project_id == project_id,
                        and_(
                            ProjectJobCard.project_id.is_(None),
                            ProjectJobCard.card_state == "template",
                        ),
                    )
                )
                .order_by(
                    (ProjectJobCard.card_state != "staged").asc(),
                    ProjectJobCard.queue_position.is_(None).asc(),
                    ProjectJobCard.queue_position.asc(),
                    ProjectJobCard.created_at.asc(),
                    ProjectJobCard.name.asc(),
                    ProjectJobCard.id.asc(),
                )
            )
        ).all()
    )
    projected = await _project_cards(core_session, cards)

    groups: OrderedDict[tuple[str, str | None], dict[str, Any]] = OrderedDict()
    for item in projected:
        if item["card_state"] == "template":
            continue
        key = (item["model_id"], item["mode"])
        grp = groups.get(key)
        if grp is None:
            grp = {
                "model_id": item["model_id"],
                "mode": item["mode"],
                "label": _type_group_label(item["model_id"], item["mode"]),
                "staged_count": 0,
                "total_count": 0,
            }
            groups[key] = grp
        grp["total_count"] += 1
        if item["effective_state"] == "staged":
            grp["staged_count"] += 1

    local_gpus = await asyncio.to_thread(_list_local_gpus_safe)
    remote_targets = await _list_remote_targets_readonly(core_session)
    unimported_setups = await _list_unimported_open_setups(experiment_session, core_session, project_id)
    tracked_active_job_ids = {
        str(item["active_job_id"])
        for item in projected
        if item.get("active_job_id")
    }
    remote_targets_by_id = {str(t["id"]): t for t in remote_targets}
    external_active_jobs = await _list_untracked_active_project_jobs(
        experiment_session,
        core_session,
        project_id,
        tracked_active_job_ids,
        remote_targets_by_id,
    )

    return {
        "project_id": project_id,
        "cards": projected,
        "type_groups": list(groups.values()),
        "targets": {
            "local_gpus": local_gpus,
            "remote_targets": remote_targets,
        },
        "unimported_setups": unimported_setups,
        "external_active_jobs": external_active_jobs,
    }


async def _load_card_for_project(
    core_session: AsyncSession,
    project_id: str,
    card_id: str,
    *,
    allow_global_template: bool = False,
) -> ProjectJobCard:
    card = await core_session.get(ProjectJobCard, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Project job card not found")
    if card.project_id == project_id:
        return card
    if allow_global_template and card.project_id is None and card.card_state == "template":
        return card
    raise HTTPException(status_code=404, detail="Project job card not found")


async def get_project_job_card(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    card_id: str,
) -> dict[str, Any]:
    await _load_project_meta(experiment_session, project_id, require_compute=False)
    card = await _load_card_for_project(core_session, project_id, card_id, allow_global_template=True)
    return (await _project_cards(core_session, [card]))[0]


async def create_project_job_card(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    body: Mapping[str, Any],
) -> dict[str, Any]:
    await _load_project_meta(experiment_session, project_id, require_compute=True)

    from_card_id = body.get("from_card_id")
    from_template_id = body.get("from_template_id")
    if from_card_id and from_template_id:
        raise HTTPException(status_code=422, detail="Provide at most one of from_card_id or from_template_id")

    source: ProjectJobCard | None = None
    if from_card_id:
        source = await _load_card_for_project(
            core_session, project_id, str(from_card_id), allow_global_template=True
        )
    elif from_template_id:
        candidate = await core_session.get(ProjectJobCard, str(from_template_id))
        if candidate is None or candidate.card_state != "template":
            raise HTTPException(status_code=404, detail="Source template not found")
        if candidate.project_id not in {project_id, None}:
            raise HTTPException(status_code=404, detail="Source template not found")
        source = candidate

    global_template = bool(body.get("global_template", False))
    if global_template:
        if body.get("card_state") is not None and body.get("card_state") != "template":
            raise HTTPException(status_code=422, detail="global_template requires card_state='template'")
        card_state = "template"
        stored_project_id: str | None = None
    else:
        card_state = str(body.get("card_state") or ("draft" if source is not None else "draft"))
        stored_project_id = project_id

    if card_state not in VALID_CARD_STATES:
        raise HTTPException(status_code=422, detail=f"Invalid card_state: {card_state}")

    if source is not None:
        default_name = source.name if from_template_id else f"{source.name} (Copy)"
        name = str(body.get("name") if body.get("name") is not None else default_name).strip()[:255]
        description = body["description"] if "description" in body else source.description
        experiment_id = body["experiment_id"] if "experiment_id" in body else (None if global_template else source.experiment_id)
        payload_kind = str(body.get("payload_kind") or source.payload_kind)
        model_id = str(body.get("model_id") or source.model_id)
        mode = str(body.get("mode") or source.mode)
        native_route = _validate_native_route(
            body["native_route"] if body.get("native_route") else source.native_route
        )
        raw_editor = copy.deepcopy(body["editor_state"]) if "editor_state" in body and body["editor_state"] is not None else copy.deepcopy(source.editor_state or {})
        raw_sub = copy.deepcopy(body["submission_payload"]) if "submission_payload" in body and body["submission_payload"] is not None else copy.deepcopy(source.submission_payload or {})
        execution_target_id = body["execution_target_id"] if "execution_target_id" in body else source.execution_target_id
        execution_policy = body["execution_policy"] if "execution_policy" in body and body["execution_policy"] is not None else source.execution_policy
        pinned_gpu = body["pinned_gpu"] if "pinned_gpu" in body else source.pinned_gpu
        source_template_id = source.id if (from_template_id or source.card_state == "template") else source.source_template_id
        explicit_is_ready = body.get("is_ready")
    else:
        name = str(body.get("name") or "").strip()[:255]
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        description = body.get("description")
        experiment_id = None if global_template else body.get("experiment_id")
        payload_kind = str(body.get("payload_kind") or "core_job")
        model_id = str(body.get("model_id") or "").strip()
        mode = str(body.get("mode") or "").strip()
        if not model_id or not mode:
            raise HTTPException(status_code=422, detail="model_id and mode are required")
        raw_route = body.get("native_route") or default_native_route(payload_kind, model_id, mode)
        native_route = _validate_native_route(str(raw_route))
        raw_editor = copy.deepcopy(body.get("editor_state") or {})
        raw_sub = copy.deepcopy(body.get("submission_payload") or {})
        execution_target_id = body.get("execution_target_id")
        execution_policy = body.get("execution_policy") or {"remote_result_policy": "manual"}
        pinned_gpu = body.get("pinned_gpu")
        source_template_id = None
        explicit_is_ready = body.get("is_ready")

    if payload_kind not in VALID_PAYLOAD_KINDS:
        raise HTTPException(status_code=422, detail=f"Invalid payload_kind: {payload_kind}")
    if not name:
        raise HTTPException(status_code=422, detail="name must be non-empty")

    # Keep card name synced into submission_payload if core_job/md_intent/cm_request
    if payload_kind == "core_job":
        raw_sub.setdefault("name", name)
        raw_sub.setdefault("model_id", model_id)
        raw_sub.setdefault("mode", mode)
        raw_sub.setdefault("params", {})
    elif payload_kind == "md_intent":
        if isinstance(raw_sub.get("intent"), dict):
            raw_sub["intent"].setdefault("name", name)
        else:
            raw_sub.setdefault("name", name)
    elif payload_kind == "cm_request":
        if isinstance(raw_sub.get("request"), dict):
            raw_sub["request"].setdefault("name", name)
        else:
            raw_sub.setdefault("name", name)

    sub, ed, target_id, policy, eff_pinned_gpu = _sync_placement(
        payload_kind,
        raw_sub,
        raw_editor,
        execution_target_id=execution_target_id,
        execution_policy=execution_policy,
        pinned_gpu=pinned_gpu,
    )

    valid, err_msg = _validate_submission_payload(
        payload_kind,
        sub,
        name=name,
        model_id=model_id,
        mode=mode,
        execution_target_id=target_id,
        execution_policy=policy,
        pinned_gpu=eff_pinned_gpu,
    )
    if not valid:
        if card_state == "draft" and explicit_is_ready is not True:
            is_ready = False
        else:
            raise HTTPException(status_code=422, detail=f"Invalid {payload_kind} submission_payload: {err_msg}")
    else:
        is_ready = True if explicit_is_ready is None else bool(explicit_is_ready)

    if card_state == "staged" and not is_ready:
        raise HTTPException(status_code=422, detail="Incomplete draft cannot be staged; finish settings first")

    summary = build_settings_summary(payload_kind, model_id, mode, sub, ed)
    now = datetime.utcnow()
    card = ProjectJobCard(
        id=str(uuid.uuid4()),
        project_id=stored_project_id,
        experiment_id=experiment_id,
        name=name,
        description=description,
        card_state=card_state,
        is_ready=is_ready,
        payload_kind=payload_kind,
        model_id=model_id,
        mode=mode,
        native_route=native_route,
        editor_state=ed,
        submission_payload=sub,
        settings_summary=summary,
        execution_target_id=target_id,
        execution_policy=policy,
        pinned_gpu=eff_pinned_gpu,
        queue_position=None,
        source_template_id=source_template_id,
        source_job_id=None,
        source_setup_context_id=None,
        active_job_id=None,
        run_history_job_ids=[],
        created_at=now,
        updated_at=now,
    )
    core_session.add(card)
    await core_session.flush()
    if card_state == "staged" and stored_project_id is not None:
        await _renormalize_staged_positions(core_session, stored_project_id)
    await core_session.commit()
    await core_session.refresh(card)
    return (await _project_cards(core_session, [card]))[0]



async def update_project_job_card(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    card_id: str,
    updates: Mapping[str, Any],
) -> dict[str, Any]:
    await _load_project_meta(experiment_session, project_id, require_compute=True)
    card = await _load_card_for_project(core_session, project_id, card_id, allow_global_template=True)
    current = (await _project_cards(core_session, [card]))[0]

    locked_fields = {
        "submission_payload",
        "editor_state",
        "model_id",
        "mode",
        "payload_kind",
        "execution_target_id",
        "execution_policy",
        "pinned_gpu",
    }
    if current["effective_state"] in ACTIVE_EFFECTIVE_STATES and locked_fields.intersection(updates.keys()):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "CARD_ACTIVE_LOCKED",
                "detail": "Cannot edit payload, model, mode, or target while card job is active; unqueue first or duplicate the card.",
            },
        )

    prev_state = card.card_state
    if "name" in updates and updates["name"] is not None:
        new_name = str(updates["name"]).strip()[:255]
        if not new_name:
            raise HTTPException(status_code=422, detail="name must be non-empty")
        card.name = new_name
    if "description" in updates:
        card.description = updates["description"]
    if "experiment_id" in updates:
        card.experiment_id = None if card.project_id is None else updates["experiment_id"]
    if "card_state" in updates and updates["card_state"] is not None:
        next_state = str(updates["card_state"])
        if next_state not in VALID_CARD_STATES:
            raise HTTPException(status_code=422, detail=f"Invalid card_state: {next_state}")
        if card.project_id is None and next_state != "template":
            raise HTTPException(status_code=422, detail="Global templates must remain card_state='template'")
        card.card_state = next_state
    if "payload_kind" in updates and updates["payload_kind"] is not None:
        pk = str(updates["payload_kind"])
        if pk not in VALID_PAYLOAD_KINDS:
            raise HTTPException(status_code=422, detail=f"Invalid payload_kind: {pk}")
        card.payload_kind = pk
    if "model_id" in updates and updates["model_id"] is not None:
        card.model_id = str(updates["model_id"]).strip()
    if "mode" in updates and updates["mode"] is not None:
        card.mode = str(updates["mode"]).strip()
    if "native_route" in updates and updates["native_route"] is not None:
        card.native_route = _validate_native_route(str(updates["native_route"]))

    raw_sub = copy.deepcopy(updates["submission_payload"]) if "submission_payload" in updates and updates["submission_payload"] is not None else copy.deepcopy(card.submission_payload or {})
    raw_ed = copy.deepcopy(updates["editor_state"]) if "editor_state" in updates and updates["editor_state"] is not None else copy.deepcopy(card.editor_state or {})
    target_id = updates["execution_target_id"] if "execution_target_id" in updates else card.execution_target_id
    norm_req_target = target_id.strip() if isinstance(target_id, str) and target_id.strip() else None
    policy = updates["execution_policy"] if "execution_policy" in updates and updates["execution_policy"] is not None else card.execution_policy
    if "pinned_gpu" in updates:
        pinned_gpu = updates["pinned_gpu"]
    elif norm_req_target != card.execution_target_id:
        pinned_gpu = None
    else:
        pinned_gpu = card.pinned_gpu

    if "name" in updates and updates["name"] is not None:
        if card.payload_kind == "core_job":
            raw_sub["name"] = card.name
        elif card.payload_kind == "md_intent":
            target_dict = raw_sub["intent"] if isinstance(raw_sub.get("intent"), dict) else raw_sub
            target_dict["name"] = card.name
        elif card.payload_kind == "cm_request":
            target_dict = raw_sub["request"] if isinstance(raw_sub.get("request"), dict) else raw_sub
            target_dict["name"] = card.name

    sub, ed, norm_target, norm_policy, norm_gpu = _sync_placement(
        card.payload_kind,
        raw_sub,
        raw_ed,
        execution_target_id=target_id,
        execution_policy=policy,
        pinned_gpu=pinned_gpu,
    )
    card.submission_payload = sub
    card.editor_state = ed
    card.execution_target_id = norm_target
    card.execution_policy = norm_policy
    card.pinned_gpu = norm_gpu

    payload_touched = bool(
        {"submission_payload", "payload_kind", "model_id", "mode", "card_state", "is_ready", "execution_target_id", "execution_policy", "pinned_gpu"}.intersection(updates.keys())
    )
    if payload_touched:
        valid, err_msg = _validate_submission_payload(
            card.payload_kind,
            card.submission_payload,
            name=card.name,
            model_id=card.model_id,
            mode=card.mode,
            execution_target_id=card.execution_target_id,
            execution_policy=card.execution_policy,
            pinned_gpu=card.pinned_gpu,
        )
        explicit_ready = updates.get("is_ready") if "is_ready" in updates else None
        if not valid:
            if card.card_state == "draft" and explicit_ready is not True:
                card.is_ready = False
            else:
                raise HTTPException(status_code=422, detail=f"Invalid {card.payload_kind} submission_payload: {err_msg}")
        else:
            card.is_ready = True if explicit_ready is None else bool(explicit_ready)
        if card.card_state == "staged" and not card.is_ready:
            raise HTTPException(status_code=422, detail="Incomplete draft cannot be staged; finish settings first")

    card.settings_summary = build_settings_summary(
        card.payload_kind, card.model_id, card.mode, card.submission_payload, card.editor_state
    )
    if "queue_position" in updates:
        card.queue_position = updates["queue_position"] if card.card_state == "staged" else None
    elif card.card_state != "staged":
        card.queue_position = None

    card.updated_at = datetime.utcnow()
    await core_session.flush()
    if card.project_id is not None and (prev_state == "staged" or card.card_state == "staged"):
        await _renormalize_staged_positions(core_session, card.project_id)
    await core_session.commit()
    await core_session.refresh(card)
    return (await _project_cards(core_session, [card]))[0]



async def reorder_project_job_cards(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    card_ids: Sequence[str],
) -> list[dict[str, Any]]:
    await _load_project_meta(experiment_session, project_id, require_compute=True)
    cleaned = [str(cid).strip() for cid in card_ids if str(cid).strip()]
    if len(cleaned) != len(card_ids) or len(set(cleaned)) != len(cleaned):
        raise HTTPException(status_code=422, detail="card_ids must be unique non-empty card IDs")

    if cleaned:
        rows = (
            await core_session.scalars(
                select(ProjectJobCard).where(
                    ProjectJobCard.project_id == project_id,
                    ProjectJobCard.id.in_(cleaned),
                )
            )
        ).all()
        found_by_id = {str(c.id): c for c in rows}
        missing = [cid for cid in cleaned if cid not in found_by_id]
        if missing:
            raise HTTPException(status_code=404, detail=f"Cards not found in project: {', '.join(missing)}")
        non_staged = [cid for cid in cleaned if found_by_id[cid].card_state != "staged"]
        if non_staged:
            raise HTTPException(status_code=422, detail=f"Only staged cards can be reordered: {', '.join(non_staged)}")

    ordered = await _renormalize_staged_positions(core_session, project_id, ordered_ids=cleaned)
    now = datetime.utcnow()
    for card in ordered:
        card.updated_at = now
    await core_session.commit()
    return await _project_cards(core_session, ordered)


async def delete_project_job_card(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    card_id: str,
) -> dict[str, Any]:
    await _load_project_meta(experiment_session, project_id, require_compute=True)
    card = await _load_card_for_project(core_session, project_id, card_id, allow_global_template=True)
    was_staged = card.card_state == "staged"
    owner_project = card.project_id
    await core_session.delete(card)
    await core_session.flush()
    if was_staged and owner_project is not None:
        await _renormalize_staged_positions(core_session, owner_project)
    await core_session.commit()
    return {"deleted": True, "card_id": card_id}


def _setup_row_to_card_fields(
    row: ExperimentWorkflowSetupContext,
    workflow_display_name: str | None,
    card_state: str,
) -> dict[str, Any]:
    draft = _safe_json(row.draft_json)
    contract = _safe_json(row.capability_contract_json)
    capability = contract.get("capability") if isinstance(contract.get("capability"), Mapping) else {}
    allowed_modes = capability.get("allowed_model_modes") if isinstance(capability.get("allowed_model_modes"), list) else []
    default_mm = allowed_modes[0] if allowed_modes and isinstance(allowed_modes[0], Mapping) else {}

    native_req = draft.get("native_job_request") if isinstance(draft.get("native_job_request"), Mapping) else None
    ed = copy.deepcopy(draft.get("editor_state")) if isinstance(draft.get("editor_state"), Mapping) else copy.deepcopy(draft)

    cap_id = str(row.capability_id or "")
    name = _extract_setup_label(draft, workflow_display_name, cap_id)

    if cap_id.startswith("protein.molecular_dynamics") or (native_req and native_req.get("model_id") == "molecular_dynamics"):
        payload_kind = "md_intent"
        model_id = "molecular_dynamics"
        mode = str((native_req or {}).get("mode") or default_mm.get("mode") or "simulate")
        intent = copy.deepcopy(ed.get("intent") if isinstance(ed.get("intent"), Mapping) else (native_req or {}))
        intent.setdefault("name", name)
        intent["launch_context_id"] = None
        sub: dict[str, Any] = intent
        target_id = intent.get("execution_target_id")
        policy = intent.get("execution_policy") or {"remote_result_policy": "manual"}
        pinned_gpu = None
    elif cap_id.startswith("protein.conformational_mapping") or (native_req and native_req.get("model_id") == "conformational_mapping"):
        payload_kind = "cm_request"
        model_id = "conformational_mapping"
        req_part = copy.deepcopy(ed.get("request") if isinstance(ed.get("request"), Mapping) else (native_req or {}))
        backend = str(req_part.get("backend") or ed.get("backend") or default_mm.get("mode") or "bioemu2_ensemble")
        mode = backend
        req_part.setdefault("name", name)
        req_part.setdefault("backend", backend)
        sub = {"backend": backend, "request": req_part}
        target_id = req_part.get("execution_target_id")
        policy = req_part.get("execution_policy") or {"remote_result_policy": "manual"}
        pinned_gpu = None
    else:
        payload_kind = "core_job"
        if native_req is not None:
            sub = copy.deepcopy(dict(native_req))
            sub.pop("launch_context_id", None)
            sub.pop("execution_plan_approval", None)
            model_id = str(sub.get("model_id") or default_mm.get("model_id") or "protenix")
            mode = str(sub.get("mode") or default_mm.get("mode") or "predict")
            sub["name"] = str(sub.get("name") or name)
            sub["model_id"] = model_id
            sub["mode"] = mode
            sub.setdefault("params", {})
        else:
            model_id = str(ed.get("model_id") or default_mm.get("model_id") or "protenix")
            mode = str(ed.get("mode") or default_mm.get("mode") or "predict")
            sub = {
                "name": name,
                "model_id": model_id,
                "mode": mode,
                "params": copy.deepcopy(ed),
            }
        target_id = sub.get("execution_target_id") or ed.get("execution_target_id")
        policy = sub.get("execution_policy") or ed.get("execution_policy") or {"remote_result_policy": "manual"}
        pinned_gpu = sub.get("pinned_gpu") if "pinned_gpu" in sub else ed.get("pinned_gpu")
        ed.setdefault("job_name", name)
        ed.setdefault("model_id", model_id)
        ed.setdefault("mode", mode)
        ed["native_job_request"] = copy.deepcopy(sub)

    raw_route = row.setup_destination or capability.get("canonical_source_destination") or ""
    try:
        native_route = _validate_native_route(str(raw_route))
    except HTTPException:
        native_route = default_native_route(payload_kind, model_id, mode)

    sub, ed, norm_target, norm_policy, norm_gpu = _sync_placement(
        payload_kind,
        sub,
        ed,
        execution_target_id=target_id,
        execution_policy=policy,
        pinned_gpu=pinned_gpu,
    )
    valid, _err = _validate_submission_payload(
        payload_kind,
        sub,
        name=name,
        model_id=model_id,
        mode=mode,
        execution_target_id=norm_target,
        execution_policy=norm_policy,
        pinned_gpu=norm_gpu,
    )
    effective_state = card_state if (valid or card_state == "draft") else "draft"
    return {
        "project_id": row.project_id,
        "experiment_id": row.global_experiment_id,
        "name": name,
        "description": None,
        "card_state": effective_state,
        "is_ready": valid,
        "payload_kind": payload_kind,
        "model_id": model_id,
        "mode": mode,
        "native_route": native_route,
        "editor_state": ed,
        "submission_payload": sub,
        "settings_summary": build_settings_summary(payload_kind, model_id, mode, sub, ed),
        "execution_target_id": norm_target,
        "execution_policy": norm_policy,
        "pinned_gpu": norm_gpu,
        "source_setup_context_id": row.setup_context_id,
    }


async def import_project_workflow_setups(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    *,
    setup_context_ids: Sequence[str] | None = None,
    card_state: str = "draft",
) -> dict[str, Any]:
    """Idempotently import open experiments.db workflow_setup_contexts into project_job_cards.

    Never writes to experiments.db.
    """
    await _load_project_meta(experiment_session, project_id, require_compute=True)
    if card_state not in {"draft", "staged"}:
        raise HTTPException(status_code=422, detail="card_state must be 'draft' or 'staged'")

    exp_head = aliased(ExperimentAggregateHead)
    stmt = (
        select(ExperimentWorkflowSetupContext, ExperimentAggregateHead.display_name)
        .outerjoin(
            ExperimentAggregateHead,
            ExperimentAggregateHead.aggregate_id == ExperimentWorkflowSetupContext.workflow_id,
        )
        .outerjoin(
            exp_head,
            exp_head.aggregate_id == ExperimentWorkflowSetupContext.global_experiment_id,
        )
        .where(
            ExperimentWorkflowSetupContext.project_id == project_id,
            ExperimentWorkflowSetupContext.deleted_at.is_(None),
            ExperimentWorkflowSetupContext.lifecycle_state == "open",
            or_(exp_head.lifecycle_state.is_(None), exp_head.lifecycle_state != "archived"),
        )
        .order_by(
            ExperimentWorkflowSetupContext.created_at.asc(),
            ExperimentWorkflowSetupContext.setup_context_id.asc(),
        )
    )
    if setup_context_ids:
        cleaned_ids = [str(sid).strip() for sid in setup_context_ids if str(sid).strip()]
        stmt = stmt.where(ExperimentWorkflowSetupContext.setup_context_id.in_(cleaned_ids))

    rows = (await experiment_session.execute(stmt)).all()
    if not rows:
        return {
            "project_id": project_id,
            "imported_count": 0,
            "skipped_count": 0,
            "cards": [],
        }

    candidate_ids = [str(row.setup_context_id) for row, _ in rows]
    existing_ids = set(
        (
            await core_session.scalars(
                select(ProjectJobCard.source_setup_context_id).where(
                    ProjectJobCard.source_setup_context_id.in_(candidate_ids)
                )
            )
        ).all()
    )

    imported_cards: list[ProjectJobCard] = []
    skipped_count = 0
    now = datetime.utcnow()
    for row, wf_label in rows:
        if str(row.setup_context_id) in existing_ids:
            skipped_count += 1
            continue
        fields = _setup_row_to_card_fields(row, wf_label, card_state)
        card = ProjectJobCard(
            id=str(uuid.uuid4()),
            **fields,
            queue_position=None,
            active_job_id=None,
            run_history_job_ids=[],
            created_at=now,
            updated_at=now,
        )
        try:
            async with core_session.begin_nested():
                core_session.add(card)
                await core_session.flush()
            imported_cards.append(card)
            existing_ids.add(str(row.setup_context_id))
        except IntegrityError:
            skipped_count += 1

    if imported_cards and any(c.card_state == "staged" for c in imported_cards):
        await _renormalize_staged_positions(core_session, project_id)
    await core_session.commit()
    projected = await _project_cards(core_session, imported_cards)
    return {
        "project_id": project_id,
        "imported_count": len(projected),
        "skipped_count": skipped_count,
        "cards": projected,
    }


def _resolve_effective_target_for_card(
    card: ProjectJobCard,
    selector: Mapping[str, Any],
) -> tuple[str | None, dict[str, str], int | None]:
    if selector.get("override_target"):
        raw_tid = selector.get("execution_target_id")
        eff_tid = raw_tid.strip() if isinstance(raw_tid, str) and raw_tid.strip() else None
        eff_pol = _normalize_execution_policy(
            selector.get("execution_policy") if selector.get("execution_policy") is not None else card.execution_policy
        )
        if is_execution_target_pool(eff_tid):
            eff_gpu = None
        elif "pinned_gpu" in selector:
            eff_gpu = selector.get("pinned_gpu")
        elif eff_tid == card.execution_target_id:
            eff_gpu = card.pinned_gpu
        else:
            eff_gpu = None
        return eff_tid, eff_pol, eff_gpu
    return (
        card.execution_target_id,
        _normalize_execution_policy(card.execution_policy),
        None if is_execution_target_pool(card.execution_target_id) else card.pinned_gpu,
    )


async def _resolve_dispatch_cards(
    core_session: AsyncSession,
    project_id: str,
    selector: Mapping[str, Any],
) -> list[ProjectJobCard]:
    raw_card_ids = selector.get("card_ids")
    by_model_id = str(selector.get("by_model_id") or "").strip() or None
    by_mode = str(selector.get("by_mode") or "").strip() or None

    has_ids = isinstance(raw_card_ids, list) and len(raw_card_ids) > 0
    if not has_ids and not by_model_id:
        raise HTTPException(
            status_code=422,
            detail="Explicit selector required: supply non-empty card_ids or by_model_id (blind dispatch-all is forbidden).",
        )
    if has_ids and by_model_id:
        raise HTTPException(
            status_code=422,
            detail="Supply either card_ids or by_model_id, not both.",
        )

    if has_ids:
        cleaned_ids = [str(cid).strip() for cid in raw_card_ids if str(cid).strip()]
        if len(cleaned_ids) != len(raw_card_ids):
            raise HTTPException(status_code=422, detail="card_ids must contain non-empty strings")
        unique_ids = list(dict.fromkeys(cleaned_ids))
        rows = list(
            (
                await core_session.scalars(
                    select(ProjectJobCard)
                    .where(
                        ProjectJobCard.project_id == project_id,
                        ProjectJobCard.id.in_(unique_ids),
                    )
                    .order_by(
                        ProjectJobCard.queue_position.is_(None).asc(),
                        ProjectJobCard.queue_position.asc(),
                        ProjectJobCard.created_at.asc(),
                        ProjectJobCard.id.asc(),
                    )
                )
            ).all()
        )
        found_ids = {str(c.id) for c in rows}
        missing = [cid for cid in unique_ids if cid not in found_ids]
        if missing:
            raise HTTPException(status_code=404, detail=f"Cards not found in project: {', '.join(missing)}")
        templates = [c.id for c in rows if c.card_state == "template"]
        if templates:
            raise HTTPException(status_code=422, detail="Templates cannot be dispatched directly; clone into a draft or staged card first.")
        return rows

    # by_model_id selector: staged cards of that model (and optional mode)
    stmt = select(ProjectJobCard).where(
        ProjectJobCard.project_id == project_id,
        ProjectJobCard.card_state == "staged",
        ProjectJobCard.model_id == by_model_id,
    )
    if by_mode:
        stmt = stmt.where(ProjectJobCard.mode == by_mode)
    stmt = stmt.order_by(
        ProjectJobCard.queue_position.is_(None).asc(),
        ProjectJobCard.queue_position.asc(),
        ProjectJobCard.created_at.asc(),
        ProjectJobCard.id.asc(),
    )
    rows = list((await core_session.scalars(stmt)).all())
    if not rows:
        raise HTTPException(status_code=422, detail=f"No staged cards match model_id={by_model_id!r}")
    projected = await _project_cards(core_session, rows)
    proj_by_id = {p["id"]: p for p in projected}
    runnable = [c for c in rows if proj_by_id[str(c.id)]["effective_state"] not in ACTIVE_EFFECTIVE_STATES]
    if not runnable:
        raise HTTPException(
            status_code=409,
            detail={"code": "CARD_ALREADY_ACTIVE", "detail": "All matching staged cards are already active"},
        )
    return runnable


async def _preview_single_card(
    core_session: AsyncSession,
    card: ProjectJobCard,
    projected_card: Mapping[str, Any],
    *,
    effective_target_id: str | None,
    effective_policy: dict[str, str],
    effective_pinned_gpu: int | None,
    request: Request | None = None,
) -> dict[str, Any]:
    base = {
        "card_id": str(card.id),
        "name": str(card.name),
        "payload_kind": str(card.payload_kind),
        "model_id": str(card.model_id),
        "mode": str(card.mode),
        "effective_target_id": effective_target_id,
        "requires_approval": bool(effective_target_id is not None),
        "approval_digest": None,
        "admissible": False,
        "blockers": [],
        "preview": None,
        "approved_request": None,
    }
    if not card.is_ready:
        base["blockers"] = [{"reason": "Card draft is incomplete and not ready for dispatch"}]
        return base
    if projected_card["effective_state"] in ACTIVE_EFFECTIVE_STATES:
        base["blockers"] = [{"reason": f"Card already has an active job ({projected_card['effective_state']})"}]
        return base

    # Check remote target eligibility and GPU pin bounds early
    if effective_target_id is not None:
        if is_execution_target_pool(effective_target_id):
            effective_pinned_gpu = None
        else:
            target = await core_session.get(ExecutionTarget, effective_target_id, populate_existing=True)
            if target is None or not target_eligible(target):
                base["blockers"] = [{"reason": f"Execution target '{effective_target_id}' is not an active ready remote target"}]
                return base
            if effective_pinned_gpu is not None:
                target_gpu_count = int((target.capabilities or {}).get("gpu_count") or 0)
                if effective_pinned_gpu < 0 or effective_pinned_gpu >= target_gpu_count:
                    base["blockers"] = [{"reason": f"Pinned GPU {effective_pinned_gpu} is outside target '{effective_target_id}' GPU inventory (gpu_count={target_gpu_count})"}]
                    return base

    if card.payload_kind == "core_job":
        try:
            job_data = _build_core_job_create(
                card.submission_payload,
                fallback_name=card.name,
                fallback_model_id=card.model_id,
                fallback_mode=card.mode,
                execution_target_id=effective_target_id,
                execution_policy=effective_policy,
                pinned_gpu=effective_pinned_gpu,
                execution_plan_approval=None,
            )
            require_protein_compute_feature(job_data.model_id)
        except (ValidationError, ValueError) as exc:
            base["blockers"] = [{"reason": str(exc)}]
            return base
        except HTTPException as exc:
            base["blockers"] = [{"reason": str(exc.detail)}]
            return base

        if effective_target_id is not None:
            try:
                preview = await preview_submission(job_data, core_session)
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
                base["blockers"] = [{"reason": detail}]
                return base
            except Exception as exc:
                base["blockers"] = [{"reason": str(exc)}]
                return base
            raw_blockers = preview.get("blockers") or []
            blockers = [
                {"reason": str(b.get("reason") or b.get("message") or b) if isinstance(b, Mapping) else str(b)}
                for b in raw_blockers
            ]
            base["approval_digest"] = preview.get("approval_digest")
            base["admissible"] = bool(preview.get("admissible", False)) and not blockers
            base["blockers"] = blockers
            base["preview"] = preview
            base["approved_request"] = preview.get("request") or job_data.model_dump(mode="json", exclude={"execution_plan_approval"})
            return base

        # Local core_job: validate via model registry without requiring remote execution plan
        from model_registry import get_registry
        registry = get_registry()
        model = registry.get_model(job_data.model_id)
        if model is None:
            base["blockers"] = [{"reason": f"Unknown or unavailable model: {job_data.model_id}"}]
            return base
        errors = registry.validate_job_params(job_data.model_id, job_data.mode, dict(job_data.params or {}))
        if errors:
            base["blockers"] = [{"reason": str(err)} for err in errors]
            return base
        base["requires_approval"] = False
        base["approval_digest"] = None
        base["admissible"] = True
        base["blockers"] = []
        base["preview"] = None
        base["approved_request"] = job_data.model_dump(mode="json", exclude={"execution_plan_approval"})
        return base

    if card.payload_kind == "md_intent":
        from routers.molecular_dynamics import _compile_typed_preview
        from services.md import native_launch
        intent_dict = _unwrap_md_intent_dict(card.submission_payload)
        intent_dict["name"] = _sanitize_md_intent_name(intent_dict.get("name") or card.name)
        intent_dict["execution_target_id"] = effective_target_id
        intent_dict["execution_policy"] = dict(effective_policy)
        intent_dict["launch_context_id"] = None
        try:
            req = MdLaunchPreviewRequest.model_validate({"schema_version": "bms.md.launch-preview-request.v1", "intent": intent_dict})
        except (ValidationError, ValueError) as exc:
            base["blockers"] = [{"reason": str(exc)}]
            return base
        resolved = None
        try:
            if isinstance(req.intent, MdNativeLaunchIntent):
                preview, resolved, _resolver = await native_launch._compile_native_preview(req.intent, core_session)
            else:
                preview, resolved, _profile = await _compile_typed_preview(req.intent, core_session)
        except (MDLaunchError, ChemistryProfileSelectionError, StartingStructureError) as exc:
            base["blockers"] = [{"reason": str(exc)}]
            return base
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
            base["blockers"] = [{"reason": detail}]
            return base
        finally:
            if resolved is not None:
                resolved.close()
        preview_dump = preview.model_dump(mode="json")
        raw_blockers = getattr(preview, "blockers", None) or []
        blockers = [
            {"reason": str(b.get("message") or b.get("reason") or b) if isinstance(b, Mapping) else str(getattr(b, "message", b))}
            for b in raw_blockers
        ]
        base["approval_digest"] = preview.preview_digest
        base["admissible"] = not blockers
        base["blockers"] = blockers
        base["preview"] = preview_dump
        base["approved_request"] = req.intent.model_dump(mode="json")
        return base

    if card.payload_kind == "cm_request":
        from routers.conformational_mapping import _cm_job_admission, _cm_target_fields
        req_dict = _unwrap_cm_request_dict(card.submission_payload)
        req_dict["name"] = str(req_dict.get("name") or card.name)
        req_dict["execution_target_id"] = effective_target_id
        req_dict["execution_policy"] = dict(effective_policy)
        req_dict.pop("idempotency_key", None)
        try:
            cm_body = SubmitRequest.model_validate(req_dict)
        except (ValidationError, ValueError) as exc:
            base["blockers"] = [{"reason": str(exc)}]
            return base
        principal_id = _resolve_cm_principal(request)
        try:
            with core_session.no_autoflush:
                normalized = await cm_submission._normalize_cm_submission(cm_body, principal_id, core_session)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
            base["blockers"] = [{"reason": detail}]
            return base
        except Exception as exc:
            base["blockers"] = [{"reason": str(exc)}]
            return base

        if effective_target_id is not None:
            try:
                from component_runtime import SourceIdentity, digest
                from services.nextflow import build_selected_execution_plan
                from services.remote_execution.bundle import RemoteBundleError, current_source_identity

                analysis_targets = (
                    normalized.snapshots
                    if cm_body.backend == "bioemu2_ensemble" and normalized.snapshots
                    else normalized.params.get("targets", [])
                )
                admission_request = {**normalized.request_fields, "targets": analysis_targets}
                admission = _cm_job_admission(cm_body.backend, admission_request)
                await _cm_target_fields(
                    core_session,
                    effective_target_id,
                    backend=cm_body.backend,
                    admission=admission,
                    request_payload=admission_request,
                )
                sources = [*normalized.import_sources, *normalized.confor_sources, *normalized.x0_sources]
                if normalized.snapshot_source is not None:
                    sources.append(normalized.snapshot_source)
                bindings = tuple(
                    {
                        "role": src.source_kind,
                        "source_ref": {"kind": "cm_registered_source", "id": src.source_id},
                        "sha256": src.content_sha256,
                        "size_bytes": src.size_bytes,
                        "required": True,
                        "state": "declared",
                    }
                    for src in sources
                )
                try:
                    source_identity = SourceIdentity(*current_source_identity())
                except RemoteBundleError as exc:
                    base["blockers"] = [{"reason": f"Committed BMS source identity is unavailable: {exc}"}]
                    return base
                plan = build_selected_execution_plan(
                    model_id="conformational_mapping",
                    mode="map",
                    entrypoint="workflows/conformational_mapping.nf",
                    requested=cm_body.model_dump(mode="json"),
                    effective={"cm_request": copy.deepcopy(normalized.request_fields)},
                    metadata_settings={"cm_request": copy.deepcopy(normalized.request_fields)},
                    native_parameters={"input_bindings": bindings},
                    source_identity=source_identity,
                )
                plan_dict = plan.to_dict()
                cm_blockers = [{"reason": str(b.reason)} for b in plan.blockers]
                cm_digest = digest(
                    {
                        "schema": "bms.cm.execution-preview.v1",
                        "request": cm_body.model_dump(mode="json"),
                        "execution_target_id": effective_target_id,
                        "plan": plan_dict,
                    }
                )
                base["approval_digest"] = cm_digest
                base["admissible"] = bool(plan.complete) and not cm_blockers
                base["blockers"] = cm_blockers
                base["preview"] = {
                    "schema": "bms.cm.execution-preview.v1",
                    "approval_digest": cm_digest,
                    "admissible": bool(plan.complete),
                    "blockers": cm_blockers,
                    "plan": plan_dict,
                    "request": cm_body.model_dump(mode="json"),
                }
                base["approved_request"] = cm_body.model_dump(mode="json")
                return base
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
                base["blockers"] = [{"reason": detail}]
                return base
            except Exception as exc:
                base["blockers"] = [{"reason": str(exc)}]
                return base

        base["requires_approval"] = False
        base["approval_digest"] = None
        base["admissible"] = True
        base["blockers"] = []
        base["preview"] = None
        base["approved_request"] = cm_body.model_dump(mode="json")
        return base

    base["blockers"] = [{"reason": f"Unsupported payload_kind: {card.payload_kind}"}]
    return base


def _resolve_cm_principal(request: Request | None) -> str:
    if request is not None:
        return cm_submission._mutation_principal(request)
    if not cm_submission._authorization_enabled():
        return cm_submission._PERSONAL_WORKFLOW_PRINCIPAL
    raise HTTPException(status_code=401, detail="authenticated conformational-mapping principal required")


async def preview_project_job_cards_dispatch(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    selector: Mapping[str, Any],
    *,
    request: Request | None = None,
) -> dict[str, Any]:
    """Non-executing batch preview for selected or by-type cards."""
    await _load_project_meta(experiment_session, project_id, require_compute=True)
    cards = await _resolve_dispatch_cards(core_session, project_id, selector)
    projected = await _project_cards(core_session, cards)
    proj_by_id = {p["id"]: p for p in projected}

    items: list[dict[str, Any]] = []
    for card in cards:
        eff_tid, eff_pol, eff_gpu = _resolve_effective_target_for_card(card, selector)
        item = await _preview_single_card(
            core_session,
            card,
            proj_by_id[str(card.id)],
            effective_target_id=eff_tid,
            effective_policy=eff_pol,
            effective_pinned_gpu=eff_gpu,
            request=request,
        )
        items.append(item)

    return {
        "project_id": project_id,
        "cards": items,
        "requires_approval": any(i["requires_approval"] for i in items),
        "all_admissible": all(i["admissible"] for i in items),
    }


def _scoped_idempotency_key(project_id: str, header_key: str) -> str:
    raw = f"{project_id}:{header_key.strip()}"
    if len(raw) <= 128:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"{project_id[:60]}:{digest}"


async def dispatch_project_job_cards(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    body: Mapping[str, Any],
    *,
    idempotency_key: str | None = None,
    request: Request | None = None,
) -> dict[str, Any]:
    """Selective or by-type multi-owner dispatch with pre-validation, remote approval, and idempotency."""
    project_meta = await _load_project_meta(experiment_session, project_id, require_compute=True)

    # Validate selector first so empty selector always gets 422 even with idempotency header.
    raw_card_ids = body.get("card_ids")
    by_model_id = str(body.get("by_model_id") or "").strip() or None
    if not (isinstance(raw_card_ids, list) and len(raw_card_ids) > 0) and not by_model_id:
        raise HTTPException(
            status_code=422,
            detail="Explicit selector required: supply non-empty card_ids or by_model_id (blind dispatch-all is forbidden).",
        )

    # Idempotency check
    scoped_key: str | None = None
    req_sha: str | None = None
    if idempotency_key and idempotency_key.strip():
        scoped_key = _scoped_idempotency_key(project_id, idempotency_key)
        req_sha = _canonical_sha256({"project_id": project_id, "body": body})
        existing_claim = await core_session.get(ProjectJobCardDispatchClaim, scoped_key)
        if existing_claim is not None:
            if existing_claim.request_sha256 != req_sha:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "IDEMPOTENCY_CONFLICT",
                        "detail": "Idempotency-Key was already used with a different dispatch payload.",
                    },
                )
            return copy.deepcopy(existing_claim.response_json)

    cards = await _resolve_dispatch_cards(core_session, project_id, body)
    projected = await _project_cards(core_session, cards)
    proj_by_id = {p["id"]: p for p in projected}

    # Reject already-active cards before creating Job #1
    for card in cards:
        eff_state = proj_by_id[str(card.id)]["effective_state"]
        if eff_state in ACTIVE_EFFECTIVE_STATES:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "CARD_ALREADY_ACTIVE",
                    "detail": f"Card '{card.name}' already has an active job ({eff_state}).",
                    "card_id": str(card.id),
                },
            )

    # Pre-validate ALL selected cards before creating Job #1
    preview_items: list[dict[str, Any]] = []
    resolved_placements: dict[str, tuple[str | None, dict[str, str], int | None]] = {}
    for card in cards:
        eff_tid, eff_pol, eff_gpu = _resolve_effective_target_for_card(card, body)
        resolved_placements[str(card.id)] = (eff_tid, eff_pol, eff_gpu)
        item = await _preview_single_card(
            core_session,
            card,
            proj_by_id[str(card.id)],
            effective_target_id=eff_tid,
            effective_policy=eff_pol,
            effective_pinned_gpu=eff_gpu,
            request=request,
        )
        preview_items.append(item)

    preview_response = {
        "project_id": project_id,
        "cards": preview_items,
        "requires_approval": any(i["requires_approval"] for i in preview_items),
        "all_admissible": all(i["admissible"] for i in preview_items),
    }

    # Check admissibility before checking/requiring approvals if blockers exist on local/target
    unapproved_ids: list[str] = []
    approvals = body.get("approvals") if isinstance(body.get("approvals"), Mapping) else {}
    approved_requests = body.get("approved_requests") if isinstance(body.get("approved_requests"), Mapping) else {}

    for item in preview_items:
        cid = item["card_id"]
        if item["requires_approval"]:
            supplied = approvals.get(cid)
            expected = item.get("approval_digest")
            if not expected or not supplied or str(supplied) != str(expected):
                unapproved_ids.append(cid)
                continue
            if cid in approved_requests and item.get("approved_request") is not None:
                if _canonical_sha256(approved_requests[cid]) != _canonical_sha256(item["approved_request"]):
                    unapproved_ids.append(cid)

    if not preview_response["all_admissible"]:
        # If a remote card failed only because target isn't admissible, return 422;
        # if unapproved remote cards exist and are otherwise admissible, 409 takes precedence.
        inadmissible_msgs = [
            f"{i['name']}: {'; '.join(b['reason'] for b in i['blockers'])}"
            for i in preview_items
            if not i["admissible"]
        ]
        raise HTTPException(
            status_code=422,
            detail={
                "code": "DISPATCH_PREVALIDATION_FAILED",
                "detail": "; ".join(inadmissible_msgs) or "One or more cards failed pre-validation.",
                "preview": preview_response,
            },
        )

    if unapproved_ids:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "REMOTE_APPROVAL_REQUIRED",
                "detail": "Explicit per-card remote execution-plan approval is required before dispatch.",
                "preview": preview_response,
            },
        )

    # Execute sequentially in (queue_position ASC, created_at ASC, id ASC) order
    batch_id = str(uuid.uuid4())
    raw_batch_name = str(body.get("batch_name") or "").strip()
    batch_name = (raw_batch_name or f"Project Queue · {project_meta['name']}")[:255]
    base_created_at = datetime.utcnow()
    preview_by_id = {i["card_id"]: i for i in preview_items}

    submitted: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    from routers.molecular_dynamics import launch_typed_md_job
    from routers.conformational_mapping import submit_cm_request_internal

    card_snapshots = [
        {
            "id": str(c.id),
            "name": str(c.name),
            "payload_kind": str(c.payload_kind),
            "model_id": str(c.model_id),
            "mode": str(c.mode),
            "submission_payload": copy.deepcopy(c.submission_payload) if isinstance(c.submission_payload, Mapping) else {},
        }
        for c in cards
    ]

    for idx, snap in enumerate(card_snapshots):
        cid = snap["id"]
        cname = snap["name"]
        cpayload_kind = snap["payload_kind"]
        cmodel_id = snap["model_id"]
        cmode = snap["mode"]
        csub = snap["submission_payload"]
        eff_tid, eff_pol, eff_gpu = resolved_placements[cid]
        pitem = preview_by_id[cid]
        target_created_at = base_created_at + timedelta(milliseconds=10 * idx)

        try:
            if cpayload_kind == "core_job":
                approval_digest = str(approvals[cid]) if eff_tid is not None else None
                job_data = _build_core_job_create(
                    csub,
                    fallback_name=cname,
                    fallback_model_id=cmodel_id,
                    fallback_mode=cmode,
                    execution_target_id=eff_tid,
                    execution_policy=eff_pol,
                    pinned_gpu=eff_gpu,
                    execution_plan_approval=approval_digest,
                )
                job_resp = await submit_job(job_data, BackgroundTasks(), core_session)
                created_job = await core_session.get(Job, str(job_resp.id), populate_existing=True)
                if created_job is not None:
                    created_job.batch_id = batch_id
                    created_job.batch_name = batch_name
                    created_job.created_at = target_created_at
                created_job_id = str(job_resp.id)
                created_job_name = str(job_resp.name)
                created_model_id = str(job_resp.model_id)
                created_mode = str(job_resp.mode)
                created_status = str(job_resp.status.value if hasattr(job_resp.status, "value") else job_resp.status)
                created_target_id = job_resp.execution_target_id

            elif cpayload_kind == "md_intent":
                intent_dict = _unwrap_md_intent_dict(csub)
                intent_dict["name"] = _sanitize_md_intent_name(intent_dict.get("name") or cname)
                intent_dict["execution_target_id"] = eff_tid
                intent_dict["execution_policy"] = dict(eff_pol)
                intent_dict["launch_context_id"] = None
                md_digest = str(approvals[cid]) if eff_tid is not None else str(pitem["approval_digest"])
                md_req = MdLaunchRequest.model_validate({"schema_version": "bms.md.launch-request.v1", "intent": intent_dict, "preview_digest": md_digest})
                job_resp = await launch_typed_md_job(md_req, core_session)
                created_job = await core_session.get(Job, str(job_resp.id), populate_existing=True)
                if created_job is not None:
                    created_job.batch_id = batch_id
                    created_job.batch_name = batch_name
                    created_job.created_at = target_created_at
                    if eff_gpu is not None and not is_execution_target_pool(eff_tid):
                        created_job.pinned_gpu = eff_gpu
                created_job_id = str(job_resp.id)
                created_job_name = str(job_resp.name)
                created_model_id = str(job_resp.model_id)
                created_mode = str(job_resp.mode)
                created_status = str(job_resp.status.value if hasattr(job_resp.status, "value") else job_resp.status)
                created_target_id = job_resp.execution_target_id

            elif cpayload_kind == "cm_request":
                req_dict = _unwrap_cm_request_dict(csub)
                req_dict["name"] = str(req_dict.get("name") or cname)
                req_dict["execution_target_id"] = eff_tid
                req_dict["execution_policy"] = dict(eff_pol)
                req_dict.pop("idempotency_key", None)
                cm_body = SubmitRequest.model_validate(req_dict)
                principal_id = _resolve_cm_principal(request)
                cm_result, _token = await submit_cm_request_internal(
                    cm_body,
                    core_session,
                    principal_id=principal_id,
                    batch_id=batch_id,
                    batch_name=batch_name,
                    created_at=target_created_at,
                    pinned_gpu=eff_gpu,
                )
                created_job_id = str(cm_result["job_id"])
                created_job = await core_session.get(Job, created_job_id, populate_existing=True)
                created_job_name = str(created_job.name if created_job is not None else cm_body.name)
                created_model_id = "conformational_mapping"
                created_mode = str(cm_body.backend)
                created_status = str(cm_result.get("status") or "queued")
                created_target_id = cm_result.get("execution_target_id")
            else:
                raise HTTPException(status_code=422, detail=f"Unsupported payload_kind: {cpayload_kind}")

            # Bind card active_job_id and archive prior terminal active_job_id into run_history_job_ids
            db_card = await core_session.get(ProjectJobCard, cid, populate_existing=True)
            if db_card is not None:
                history = list(db_card.run_history_job_ids) if isinstance(db_card.run_history_job_ids, list) else []
                if db_card.active_job_id and str(db_card.active_job_id) != created_job_id:
                    if str(db_card.active_job_id) not in history:
                        history.append(str(db_card.active_job_id))
                    history = history[-MAX_RUN_HISTORY:]
                db_card.run_history_job_ids = history
                db_card.active_job_id = created_job_id
                db_card.updated_at = datetime.utcnow()
            await core_session.commit()

            submitted.append(
                {
                    "card_id": cid,
                    "job_id": created_job_id,
                    "name": created_job_name,
                    "model_id": created_model_id,
                    "mode": created_mode,
                    "execution_target_id": created_target_id,
                    "status": created_status,
                    "open_href": f"/jobs/{created_job_id}",
                }
            )
        except HTTPException as exc:
            await core_session.rollback()
            detail_str = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
            failed.append({"card_id": cid, "name": cname, "detail": detail_str})
        except Exception as exc:
            await core_session.rollback()
            logger.exception("Failed to dispatch project job card %s", cid)
            failed.append({"card_id": cid, "name": cname, "detail": str(exc)})

    response = {
        "project_id": project_id,
        "batch_id": batch_id,
        "batch_name": batch_name,
        "submitted": submitted,
        "failed": failed,
    }

    if scoped_key is not None and req_sha is not None:
        try:
            claim = ProjectJobCardDispatchClaim(
                idempotency_key=scoped_key,
                request_sha256=req_sha,
                response_json=response,
                created_at=datetime.utcnow(),
            )
            core_session.add(claim)
            await core_session.commit()
        except IntegrityError:
            await core_session.rollback()

    return response


async def _begin_immediate_if_sqlite(session: AsyncSession, *, release_clean_read_tx: bool = False) -> bool:
    """Acquire SQLite BEGIN IMMEDIATE when starting a fresh write transaction."""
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
        if session.new or session.dirty or session.deleted:
            return False
        await session.commit()
    if not session.in_transaction():
        await session.execute(text("BEGIN IMMEDIATE"))
        return True
    return False


async def _cleanup_unstarted_core_job(
    core_session: AsyncSession,
    job_id: str,
    lineage: Sequence[Job],
) -> None:
    """Delete never-started local core job + empty dir, or retain hidden custody for remote."""
    from experiment_operations import _controlled_root
    from services.scientific_artifacts.writer import artifact_root

    retained_ids: set[str] = set()
    for member in lineage:
        if await retain_permanent_delete_cleanup(core_session, member):
            retained_ids.add(str(member.id))

    delete_job_ids = {str(m.id) for m in lineage} - retained_ids
    candidate_dirs = [m.output_dir for m in lineage if str(m.id) not in retained_ids]
    remaining_refs = await _load_remaining_output_dir_refs(core_session, delete_job_ids)
    output_dirs_to_delete, _preserved = _plan_output_dir_cleanup(candidate_dirs, remaining_refs)

    protected_roots = [
        Path(path) for path in remaining_refs
    ] + [
        _controlled_root("BMS_EXPERIMENT_ARTIFACT_ROOT", "experiment-artifacts").resolve(),
        artifact_root().resolve(),
    ]

    # Delete child designs/jobs first, then root (only non-retained rows)
    children = [m for m in lineage if str(m.id) != str(job_id)]
    root_members = [m for m in lineage if str(m.id) == str(job_id)]
    from metric_models import delete_design_metrics_for_job_ids, delete_job_metrics_for_job_ids
    _all_member_ids = [str(m.id) for m in [*children, *root_members]]
    await delete_design_metrics_for_job_ids(core_session, _all_member_ids)
    await delete_job_metrics_for_job_ids(core_session, [mid for mid in _all_member_ids if mid not in retained_ids])
    for member in [*children, *root_members]:
        await core_session.execute(Design.__table__.delete().where(Design.job_id == member.id))
        if str(member.id) not in retained_ids:
            await core_session.delete(member)
    await core_session.commit()

    for raw_path in output_dirs_to_delete:
        output_path = resolve_output_dir(raw_path)
        if output_path is None:
            continue
        try:
            resolved = output_path.expanduser().resolve(strict=False)
        except TypeError:
            resolved = output_path.expanduser().resolve()
        if any(
            resolved == other or resolved in other.parents or other in resolved.parents
            for other in protected_roots
        ):
            continue
        if resolved.exists():
            try:
                shutil.rmtree(resolved)
            except FileNotFoundError:
                pass
            except Exception as exc:
                logger.warning("[UNQUEUE] Failed to remove unused output dir %s: %s", resolved, exc)


async def unqueue_project_job_card(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    card_id: str,
    *,
    restore_state: str = "staged",
) -> dict[str, Any]:
    """Atomically withdraw an unstarted, unclaimed queued Job back to its card."""
    await _load_project_meta(experiment_session, project_id, require_compute=True)
    if restore_state not in {"staged", "draft"}:
        raise HTTPException(status_code=422, detail="restore_state must be 'staged' or 'draft'")

    card = await _load_card_for_project(core_session, project_id, card_id, allow_global_template=False)
    if not card.active_job_id:
        raise HTTPException(
            status_code=409,
            detail={"code": "CARD_NOT_QUEUED", "detail": "Card does not have an active queued job."},
        )
    job_id = str(card.active_job_id)
    job = await core_session.get(Job, job_id)
    if job is None or bool((job.params or {}).get("permanent_delete_cleanup")):
        raise HTTPException(
            status_code=409,
            detail={"code": "CARD_NOT_QUEUED", "detail": "Card job is not queued."},
        )
    prior_paused = bool(job.paused)
    card_payload_kind = str(card.payload_kind)

    # Step 2: BEGIN IMMEDIATE atomic CAS fence setting paused=True
    await _begin_immediate_if_sqlite(core_session, release_clean_read_tx=True)
    cas_result = await core_session.execute(
        update(Job)
        .where(
            Job.id == job_id,
            Job.status == "queued",
            Job.queue_status.in_(("queued", "paused")),
            Job.started_at.is_(None),
            Job.assigned_gpu.is_(None),
            Job.nextflow_run_id.is_(None),
            Job.remote_attempt_id.is_(None),
            ~outstanding_claim_clause(),
        )
        .values(paused=True)
        .execution_options(synchronize_session=False)
    )
    if cas_result.rowcount != 1:
        await core_session.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "JOB_ALREADY_CLAIMED_OR_STARTED",
                "detail": "Job is already claimed, preparing, running, or terminal and cannot be unqueued.",
            },
        )
    await core_session.commit()

    # Step 3: Verify zero started or claimed descendant children
    _root, lineage, _depths = await _load_job_lineage(core_session, job_id)
    child_ids = [str(m.id) for m in lineage if str(m.id) != job_id]
    child_started = False
    if child_ids:
        started_child = await core_session.scalar(
            select(Job.id).where(
                Job.id.in_(child_ids),
                or_(
                    Job.status != "queued",
                    ~Job.queue_status.in_(("queued", "paused")),
                    Job.started_at.is_not(None),
                    Job.assigned_gpu.is_not(None),
                    Job.nextflow_run_id.is_not(None),
                    Job.remote_attempt_id.is_not(None),
                    outstanding_claim_clause(),
                ),
            ).limit(1)
        )
        child_started = started_child is not None

    if child_started:
        await core_session.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(paused=prior_paused)
            .execution_options(synchronize_session=False)
        )
        await core_session.commit()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "CHILD_JOB_ALREADY_STARTED",
                "detail": "A child job has already started or been claimed; unqueue is not permitted.",
            },
        )

    # Step 4: Withdraw via the family's real owner
    md_run = await core_session.get(MdRun, job_id)
    cm_record = await core_session.scalar(
        select(ConformationalMappingRequest).where(ConformationalMappingRequest.job_id == job_id)
    )

    if md_run is not None:
        await cancel_running_md_run(
            core_session,
            job_id=job_id,
            expected_version=md_run.state_version,
            idempotency_key=f"card-unqueue:{card_id}:{job_id}",
        )
        await core_session.commit()
    elif cm_record is not None:
        from routers.conformational_mapping import cancel_cm_request_internal

        await cancel_cm_request_internal(
            cm_record,
            core_session,
            error_message="Unqueued to project card",
        )
    else:
        _, cancelled_lineage = await cancel_job_lineage(
            job_id,
            core_session,
            error_message="Unqueued to project card",
        )
        # Detach card active_job_id before removing local job row (also protects against FK confusion)
        db_card = await core_session.get(ProjectJobCard, card_id, populate_existing=True)
        if db_card is not None:
            db_card.active_job_id = None
            await core_session.flush()
        await _cleanup_unstarted_core_job(core_session, job_id, cancelled_lineage)

    # Step 5: Restore card without recording unqueued job_id in run_history_job_ids
    db_card = await core_session.get(ProjectJobCard, card_id, populate_existing=True)
    if db_card is None:
        raise HTTPException(status_code=404, detail="Project job card not found")
    db_card.active_job_id = None
    db_card.card_state = restore_state
    if restore_state != "staged":
        db_card.queue_position = None
    db_card.updated_at = datetime.utcnow()
    await core_session.flush()
    await _renormalize_staged_positions(core_session, project_id)
    await core_session.commit()
    await core_session.refresh(db_card)
    return (await _project_cards(core_session, [db_card]))[0]


def _is_internal_child_job(job: Job) -> bool:
    if job.parent_job_id is not None:
        return True
    if job.child_stage is not None:
        return True
    model_lower = str(job.model_id or "").strip().lower()
    mode_lower = str(job.mode or "").strip().lower()
    if model_lower.endswith("_child"):
        return True
    if model_lower == "molecular_dynamics" and mode_lower in {"replica", "md_replica"}:
        return True
    return False


def _reconstruct_cm_submit_request(cm_record: ConformationalMappingRequest, job: Job, card_name: str) -> dict[str, Any]:
    req_json = copy.deepcopy(cm_record.request_json) if isinstance(cm_record.request_json, dict) else {}
    backend = str(cm_record.backend or req_json.get("backend") or "")
    run_record = req_json.get("run_record") if isinstance(req_json.get("run_record"), Mapping) else {}
    selected_input = run_record.get("selected_input") if isinstance(run_record.get("selected_input"), Mapping) else {}
    selected_source_id = selected_input.get("source_id")
    exec_policy = ExecutionPolicy.from_params(job.params if isinstance(job.params, dict) else {}).model_dump(mode="json")

    rebuilt: dict[str, Any] = {
        "name": card_name,
        "execution_target_id": job.execution_target_id,
        "execution_policy": exec_policy,
        "notes": str(run_record.get("notes") or "")[:4000],
        "backend": backend,
        "ordered_seeds": list(req_json.get("ordered_seeds") or [0]),
        "samples_per_seed": int(req_json.get("samples_per_seed") or 1),
        "feature_policy": copy.deepcopy(req_json.get("feature_policy") or {}),
        "runtime_policy": copy.deepcopy(req_json.get("runtime_policy") or {"use_default_params": True}),
        "analysis_policy": copy.deepcopy(req_json.get("analysis_policy") or {}),
        "frustratometer_requiredness": str(req_json.get("frustratometer_requiredness") or "required"),
    }
    if req_json.get("frustratometer_selection") is not None:
        rebuilt["frustratometer_selection"] = copy.deepcopy(req_json["frustratometer_selection"])
    if req_json.get("frustratometer_settings") is not None:
        rebuilt["frustratometer_settings"] = copy.deepcopy(req_json["frustratometer_settings"])
    if req_json.get("state_landscape_comparison") is not None:
        rebuilt["state_landscape_comparison"] = copy.deepcopy(req_json["state_landscape_comparison"])

    if backend in {"protenix_v2_ensemble", "opendde_v2_ensemble", "bioemu2_ensemble"}:
        snap_id = (
            selected_source_id
            or req_json.get("protenix_snapshot_id")
            or req_json.get("opendde_snapshot_id")
        )
        if snap_id:
            rebuilt["registered_snapshot_id"] = str(snap_id)
        if backend == "opendde_v2_ensemble" and req_json.get("opendde") is not None:
            rebuilt["opendde"] = copy.deepcopy(req_json["opendde"])
        if backend == "bioemu2_ensemble":
            bioemu2 = copy.deepcopy(req_json.get("bioemu2")) if isinstance(req_json.get("bioemu2"), Mapping) else None
            if isinstance(bioemu2, dict):
                prop = bioemu2.get("propagation")
                if isinstance(prop, dict) and "x0_sources" in prop:
                    x0_sources = prop.pop("x0_sources", None) or []
                    x0_ids = [
                        str(entry["source_id"])
                        for entry in x0_sources
                        if isinstance(entry, Mapping) and entry.get("source_id")
                    ]
                    if x0_ids:
                        rebuilt["registered_x0_artifact_ids"] = x0_ids
                rebuilt["bioemu2"] = bioemu2
    elif backend == "external_import":
        art_ids: list[str] = []
        if selected_source_id:
            art_ids = [str(selected_source_id)]
        elif isinstance(req_json.get("resolved_import_entries"), list):
            for entry in req_json["resolved_import_entries"]:
                if isinstance(entry, Mapping) and entry.get("artifact_id"):
                    art_ids.append(str(entry["artifact_id"]))
        if art_ids:
            rebuilt["registered_artifact_ids"] = art_ids[:1]
    elif backend == "confornets":
        if selected_source_id:
            rebuilt["registered_sequence_id"] = str(selected_source_id)
        raw_cf = copy.deepcopy(req_json.get("confornets")) if isinstance(req_json.get("confornets"), Mapping) else {}
        if isinstance(raw_cf.get("checkpoint"), Mapping) and raw_cf["checkpoint"].get("path"):
            rebuilt["registered_checkpoint_id"] = Path(str(raw_cf["checkpoint"]["path"])).stem
        if isinstance(raw_cf.get("config"), Mapping) and raw_cf["config"].get("path"):
            rebuilt["registered_config_id"] = Path(str(raw_cf["config"]["path"])).stem
        if isinstance(raw_cf.get("transfer_source"), Mapping) and raw_cf["transfer_source"].get("reference_id"):
            rebuilt["registered_transfer_id"] = str(raw_cf["transfer_source"]["reference_id"])
        if isinstance(raw_cf.get("references"), list):
            ref_ids = [
                str(r["reference_id"])
                for r in raw_cf["references"]
                if isinstance(r, Mapping) and r.get("reference_id")
            ]
            if ref_ids:
                rebuilt["registered_reference_ids"] = ref_ids[:2]
        for server_key in (
            "sequence", "chain_id", "test_case_id", "benchmark_name",
            "checkpoint", "config", "references", "transfer_source", "backend_identity",
        ):
            raw_cf.pop(server_key, None)
        rebuilt["confornets"] = raw_cf

    return rebuilt


def _strip_runtime_keys_recursive(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _strip_runtime_keys_recursive(v)
            for k, v in value.items()
            if k not in _CORE_RUNTIME_STRIP_KEYS
        }
    if isinstance(value, list):
        return [_strip_runtime_keys_recursive(v) for v in value]
    return value


async def save_job_as_card(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    job_id: str,
    body: Mapping[str, Any],
) -> dict[str, Any]:
    """Reconstruct a Project Job Card or Template from an existing persisted root Job."""
    project_id = str(body.get("project_id") or "").strip()
    if not project_id:
        raise HTTPException(status_code=422, detail="project_id is required")
    await _load_project_meta(experiment_session, project_id, require_compute=True)

    card_state = str(body.get("card_state") or "draft")
    if card_state not in VALID_CARD_STATES:
        raise HTTPException(status_code=422, detail=f"Invalid card_state: {card_state}")

    job = await core_session.scalar(
        select(Job).where(Job.id == job_id, visible_job_clause())
    )
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    if _is_internal_child_job(job):
        raise HTTPException(
            status_code=422,
            detail="Internal child jobs cannot be saved as project job cards; save the root job instead.",
        )

    card_name = str(body.get("name") or job.name or job.id).strip()[:255]
    description = body.get("description")
    experiment_id = body.get("experiment_id")
    job_params = copy.deepcopy(job.params) if isinstance(job.params, dict) else {}
    provenance = copy.deepcopy(job.provenance) if isinstance(job.provenance, dict) else {}
    exec_policy = ExecutionPolicy.from_params(job_params).model_dump(mode="json")

    md_run = await core_session.get(MdRun, job.id)
    cm_record = await core_session.scalar(
        select(ConformationalMappingRequest).where(ConformationalMappingRequest.job_id == job.id)
    )

    if job.model_id == "molecular_dynamics" or md_run is not None:
        payload_kind = "md_intent"
        model_id = "molecular_dynamics"
        mode = str(job.mode or "simulate")
        raw_intent = copy.deepcopy(job_params.get("intent")) if isinstance(job_params.get("intent"), dict) else None
        if raw_intent is None:
            raise HTTPException(
                status_code=422,
                detail="Molecular Dynamics job does not contain a reconstructable launch intent.",
            )
        raw_intent["name"] = card_name
        raw_intent["launch_context_id"] = None
        raw_intent["execution_target_id"] = job.execution_target_id
        raw_intent["execution_policy"] = dict(exec_policy)
        sub: dict[str, Any] = raw_intent
        ed: dict[str, Any] = {
            "intent": copy.deepcopy(raw_intent),
            "name": card_name,
            "job_name": card_name,
            "model_id": model_id,
            "mode": mode,
        }
        native_route = default_native_route(payload_kind, model_id, mode)
        pinned_gpu = None if is_execution_target_pool(job.execution_target_id) else job.pinned_gpu

    elif job.model_id == "conformational_mapping" or cm_record is not None:
        if cm_record is None:
            raise HTTPException(
                status_code=422,
                detail="Conformational Mapping job is missing its canonical ConformationalMappingRequest record.",
            )
        payload_kind = "cm_request"
        model_id = "conformational_mapping"
        mode = str(cm_record.backend or job.stage_mode or "bioemu2_ensemble")
        cm_req = _reconstruct_cm_submit_request(cm_record, job, card_name)
        sub = {"backend": mode, "request": cm_req}
        ed = {"backend": mode, "request": copy.deepcopy(cm_req), "_cmAuthoritative": True}
        native_route = default_native_route(payload_kind, model_id, mode)
        pinned_gpu = None if is_execution_target_pool(job.execution_target_id) else job.pinned_gpu

    else:
        payload_kind = "core_job"
        model_id = str(job.model_id)
        mode = str(job.mode)
        from experiment_services import hydrate_experiment_payload
        requested_params = hydrate_experiment_payload(provenance.get("core_protein_requested_params"))
        raw_source_params = copy.deepcopy(requested_params) if isinstance(requested_params, dict) and requested_params else hydrate_experiment_payload(job_params)
        clean_params = _strip_runtime_keys_recursive(raw_source_params)
        if not isinstance(clean_params, dict):
            clean_params = {}
        sub = {
            "name": card_name,
            "model_id": model_id,
            "mode": mode,
            "params": clean_params,
            "execution_target_id": job.execution_target_id,
            "execution_policy": dict(exec_policy),
            "pinned_gpu": None if job.execution_target_id else job.pinned_gpu,
        }
        if provenance.get("source_structure") is not None:
            sub["source_structure"] = copy.deepcopy(provenance["source_structure"])
        if provenance.get("sequence_design_request") is not None:
            sub["sequence_design"] = copy.deepcopy(provenance["sequence_design_request"])
        if provenance.get("binder_round_request") is not None:
            sub["binder_round"] = copy.deepcopy(provenance["binder_round_request"])
        ed = {
            **copy.deepcopy(clean_params),
            "job_name": card_name,
            "model_id": model_id,
            "mode": mode,
            "native_job_request": copy.deepcopy(sub),
        }
        if "source_structure" in sub:
            ed["source_structure"] = copy.deepcopy(sub["source_structure"])
        if "sequence_design" in sub:
            ed["sequence_design"] = copy.deepcopy(sub["sequence_design"])
        if "binder_round" in sub:
            ed["binder_round"] = copy.deepcopy(sub["binder_round"])
        native_route = default_native_route(payload_kind, model_id, mode)
        pinned_gpu = None if is_execution_target_pool(job.execution_target_id) else job.pinned_gpu

    sub, ed, norm_target, norm_policy, norm_gpu = _sync_placement(
        payload_kind,
        sub,
        ed,
        execution_target_id=job.execution_target_id,
        execution_policy=exec_policy,
        pinned_gpu=pinned_gpu,
    )
    valid, err_msg = _validate_submission_payload(
        payload_kind,
        sub,
        name=card_name,
        model_id=model_id,
        mode=mode,
        execution_target_id=norm_target,
        execution_policy=norm_policy,
        pinned_gpu=norm_gpu,
    )
    if not valid and card_state != "draft":
        raise HTTPException(status_code=422, detail=f"Reconstructed {payload_kind} payload is not valid for state '{card_state}': {err_msg}")

    now = datetime.utcnow()
    card = ProjectJobCard(
        id=str(uuid.uuid4()),
        project_id=project_id,
        experiment_id=experiment_id,
        name=card_name,
        description=description,
        card_state=card_state,
        is_ready=valid,
        payload_kind=payload_kind,
        model_id=model_id,
        mode=mode,
        native_route=native_route,
        editor_state=ed,
        submission_payload=sub,
        settings_summary=build_settings_summary(payload_kind, model_id, mode, sub, ed),
        execution_target_id=norm_target,
        execution_policy=norm_policy,
        pinned_gpu=norm_gpu,
        queue_position=None,
        source_template_id=None,
        source_job_id=str(job.id),
        source_setup_context_id=None,
        active_job_id=None,
        run_history_job_ids=[],
        created_at=now,
        updated_at=now,
    )
    core_session.add(card)
    await core_session.flush()
    if card_state == "staged":
        await _renormalize_staged_positions(core_session, project_id)
    await core_session.commit()
    await core_session.refresh(card)
    return (await _project_cards(core_session, [card]))[0]


async def adopt_project_active_jobs(
    core_session: AsyncSession,
    experiment_session: AsyncSession,
    project_id: str,
    *,
    job_ids: Sequence[str] | None = None,
    recall_to_staged: bool = False,
) -> dict[str, Any]:
    """Adopt live/queued project jobs into ProjectJobCards, optionally recalling queued jobs to staged."""
    await _load_project_meta(experiment_session, project_id, require_compute=True)

    existing_cards = list(
        (
            await core_session.scalars(
                select(ProjectJobCard).where(ProjectJobCard.project_id == project_id)
            )
        ).all()
    )
    tracked_active = {str(c.active_job_id) for c in existing_cards if c.active_job_id}
    remote_targets = await _list_remote_targets_readonly(core_session)
    remote_by_id = {str(t["id"]): t for t in remote_targets}
    candidates = await _list_untracked_active_project_jobs(
        experiment_session,
        core_session,
        project_id,
        tracked_active,
        remote_by_id,
    )
    cand_by_id = {str(c["job_id"]): c for c in candidates}

    if job_ids is not None:
        requested = [str(jid).strip() for jid in job_ids if str(jid).strip()]
        unknown = [jid for jid in requested if jid not in cand_by_id]
        if unknown:
            raise HTTPException(
                status_code=404,
                detail=f"Active project job(s) not found or already tracked: {', '.join(unknown[:5])}",
            )
        targets = [cand_by_id[jid] for jid in dict.fromkeys(requested)]
    else:
        targets = candidates

    adopted_cards: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    recalled_count = 0

    for item in targets:
        jid = str(item["job_id"])
        try:
            created = await save_job_as_card(
                core_session,
                experiment_session,
                jid,
                {
                    "project_id": project_id,
                    "experiment_id": item.get("experiment_id"),
                    "name": item.get("name"),
                    "card_state": "staged",
                },
            )
        except HTTPException as exc:
            if not recall_to_staged and exc.status_code == 422:
                try:
                    created = await save_job_as_card(
                        core_session,
                        experiment_session,
                        jid,
                        {
                            "project_id": project_id,
                            "experiment_id": item.get("experiment_id"),
                            "name": item.get("name"),
                            "card_state": "draft",
                        },
                    )
                except HTTPException as draft_exc:
                    skipped.append({"job_id": jid, "name": item.get("name"), "detail": str(draft_exc.detail)})
                    continue
            else:
                skipped.append({"job_id": jid, "name": item.get("name"), "detail": str(exc.detail)})
                continue

        db_card = await core_session.get(ProjectJobCard, created["id"], populate_existing=True)
        if db_card is None:
            continue
        db_card.active_job_id = jid
        if item.get("setup_context_id"):
            existing_setup_card = await core_session.scalar(
                select(ProjectJobCard.id).where(
                    ProjectJobCard.source_setup_context_id == str(item["setup_context_id"])
                )
            )
            if existing_setup_card is None:
                db_card.source_setup_context_id = str(item["setup_context_id"])
        db_card.updated_at = datetime.utcnow()
        await core_session.commit()

        if recall_to_staged:
            if not item.get("can_recall_to_staged"):
                projected_card = (await _project_cards(core_session, [db_card]))[0]
                adopted_cards.append(projected_card)
                skipped.append({
                    "job_id": jid,
                    "name": item.get("name"),
                    "detail": "Job is already preparing or running; adopted as a live card without cancelling.",
                })
                continue
            try:
                recalled_card = await unqueue_project_job_card(
                    core_session,
                    experiment_session,
                    project_id,
                    str(db_card.id),
                    restore_state="staged",
                )
                adopted_cards.append(recalled_card)
                recalled_count += 1
            except HTTPException as exc:
                await core_session.refresh(db_card)
                adopted_cards.append((await _project_cards(core_session, [db_card]))[0])
                skipped.append({
                    "job_id": jid,
                    "name": item.get("name"),
                    "detail": str(exc.detail),
                })
        else:
            await core_session.refresh(db_card)
            adopted_cards.append((await _project_cards(core_session, [db_card]))[0])

    return {
        "project_id": project_id,
        "adopted_count": len(adopted_cards),
        "recalled_count": recalled_count,
        "skipped": skipped,
        "cards": adopted_cards,
    }
