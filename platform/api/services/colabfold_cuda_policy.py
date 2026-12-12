"""Authoritative runtime routing policy for untouched sokrypton/colabfold-cuda.

Decides whether an active BMS job (across the 6 scoped models: Protenix v2,
Boltz-2 structure, ESMFold2/2.1, BioEmu2, RFD4-Proteina, OpenDDE v2) uses the
colabfold_cuda.sif fast path or automatically falls back to the pinned PyTorch
SIF. Never adds admission/refusal gates; unsupported features route cleanly to
the existing PyTorch runtime.

Per-stage projection (R1.04): ``resolve_workflow_colabfold_cuda_flags`` emits
``stage_decisions`` keyed by stage occurrence identity alongside the legacy
``eligible_models``, ``active_models``, ``fallback_reasons_by_model``, and
``params_updates`` fields so all downstream consumers read one authoritative
decision without controller inventory dictating non-target placement.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterator

from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_CF_MIN_NUM_STEPS,
    BIOEMU2_CHECKPOINT_RELPATH,
    BIOEMU2_MODEL_ID,
    BIOEMU2_UNCHECKED_PHYSICALITY_MODE,
    BioEmu2ContractError,
    default_cm_bioemu2_settings,
    is_bioemu2_propagation_settings,
    normalize_cm_bioemu2_settings,
)
from services.sharded_gpu_policy import resolve_requested_gpu_count

COLABFOLD_CUDA_UPSTREAM_REPO = "https://github.com/sokrypton/colabfold-cuda"
COLABFOLD_CUDA_COMMIT = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
COLABFOLD_CUDA_CPP_COMMIT = "f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23"
COLABFOLD_CUDA_PATCH_SET_SHA256 = "b0beef8af34d9975c4a3e6e8da8036f9febaaedebb7a7103df5ded7f21fbb150"
COLABFOLD_CUDA_SIF_NAME = "colabfold_cuda.sif"
STAGE_DECISIONS_SCHEMA_VERSION = 1

# Dialect identifiers for strict scientific output consumers
DIALECT_AF3 = "colabfold_cuda_af3_v1"
DIALECT_BOLTZ2 = "colabfold_cuda_boltz2_v1"
DIALECT_EF2 = "colabfold_cuda_ef2_v1"
DIALECT_BIOEMU2 = "colabfold_cuda_bioemu2_v1"
DIALECT_RFD4P = "colabfold_cuda_rfd4p_v1"

# Canonical per-model Nextflow / API boolean flag keys
COLABFOLD_CUDA_MODEL_FLAG_KEYS: dict[str, str] = {
    "protenix": "use_colabfold_cuda_protenix",
    "boltz2": "use_colabfold_cuda_boltz2",
    "opendde": "use_colabfold_cuda_opendde",
    "esmfold2": "use_colabfold_cuda_esmfold2",
    "bioemu2": "use_colabfold_cuda_bioemu2",
    "rfd4_proteina": "use_colabfold_cuda_rfd4_proteina",
}

# Relative present_if paths under <weights_root>/colabfold_cuda/ per weight key
WEIGHT_MARKERS: dict[str, tuple[str, ...]] = {
    "protenix2": (
        "af3am-protenix2/protenix2.int8.bin.zst",
        "af3am-protenix2/protenix2.int8.bin.zst.raw/done",
    ),
    "boltz2": (
        "af3am-boltz2/boltz2.int8.bin.zst",
        "af3am-boltz2/boltz2.int8.bin.zst.raw/done",
    ),
    "opendde_v2": (
        "af3am-opendde_v2/opendde_v2.int8.bin.zst",
        "af3am-opendde_v2/opendde_v2.int8.bin.zst.raw/done",
    ),
    "bioemu2": (
        "af3am-bioemu2/bioemu2.int8.bin.zst",
        "af3am-bioemu2/bioemu2.int8.bin.zst.raw/done",
    ),
    "esmc": (
        "af3am-esmc/esmc.bin.zst",
        "af3am-esmc/esmc.bin.zst.raw/done",
    ),
    "esmfold2_1": (
        "af3am-esmfold2_1/esmfold2_1.int8.bin.zst",
        "af3am-esmfold2_1/esmfold2_1.int8.bin.zst.raw/done",
        "af3am-esmfold2_1/esmfold2_1.lm.npz.raw/done",
    ),
    "esmfold2_1_fast": (
        "af3am-esmfold2_1_fast/esmfold2_1_fast.int8.bin.zst",
        "af3am-esmfold2_1_fast/esmfold2_1_fast.int8.bin.zst.raw/done",
        "af3am-esmfold2_1_fast/esmfold2_1_fast.lm.npz.raw/done",
    ),
    "rfd4p": (
        "model-rfd4p-int8/manifest.json",
        "model-rfd4p-int8/config.json",
    ),
}

# Canonical weight bundle relative paths under <weights_root>/ per weight key
WEIGHT_BUNDLE_RELPATHS: dict[str, str] = {
    "protenix2": "colabfold_cuda/af3am-protenix2",
    "boltz2": "colabfold_cuda/af3am-boltz2",
    "opendde_v2": "colabfold_cuda/af3am-opendde_v2",
    "bioemu2": "colabfold_cuda/af3am-bioemu2",
    "esmc": "colabfold_cuda/af3am-esmc",
    "esmfold2_1": "colabfold_cuda/af3am-esmfold2_1",
    "esmfold2_1_fast": "colabfold_cuda/af3am-esmfold2_1_fast",
    "rfd4p": "colabfold_cuda/model-rfd4p-int8",
}

# Reference PyTorch container image role per scoped model
MODEL_REFERENCE_IMAGES: dict[str, str] = {
    "protenix": "protenix.sif",
    "boltz2": "boltz2.sif",
    "opendde": "opendde.sif",
    "esmfold2": "esmfold2.sif",
    "bioemu2": "bioemu2.sif",
    "rfd4_proteina": "rfd4_proteina.sif",
}

# Shared common assets required alongside compact colabfold_cuda weights
MODEL_COMMON_ASSETS: dict[str, tuple[str, ...]] = {
    "protenix": ("protenix/common/components.cif",),
    "boltz2": ("protenix/common/components.cif",),
    "opendde": ("opendde/common/components.cif",),
    "esmfold2": ("protenix/common/components.cif",),
    "bioemu2": (),
    "rfd4_proteina": (),
}

# Authoritative mapping from Nextflow native process name to canonical scoped model key
PROCESS_TO_CF_MODEL: dict[str, str] = {
    "ProtenixPredict": "protenix",
    "ProtenixFromComplex": "protenix",
    "BatchProtenixValidation": "protenix",
    "CanonicalProtenixEnsemble": "protenix",
    "PrepareProtenixExecution": "protenix",
    "OpenDDEPredict": "opendde",
    "OpenDDEFromComplex": "opendde",
    "BatchOpenDDEValidation": "opendde",
    "CanonicalOpenDDEEnsemble": "opendde",
    "PrepareOpenDDEExecution": "opendde",
    "OpenDDEDesignBackbone": "opendde",
    "RunBoltz": "boltz2",
    "BoltzFromSequenceTask": "boltz2",
    "BoltzFromSequenceWithMSATask": "boltz2",
    "BoltzFromComplex": "boltz2",
    "BatchBoltzValidation": "boltz2",
    "PredictTargetComplex": "boltz2",
    "ESMFold2Predict": "esmfold2",
    "ESMFold2MSAPredict": "esmfold2",
    "BatchESMFold2Validation": "esmfold2",
    "ESMFold2FromPdb": "esmfold2",
    "BinderBlindPoseESMFold2": "esmfold2",
    "CanonicalBioEmu2Ensemble": "bioemu2",
    "PrepareBioEmu2Execution": "bioemu2",
    "RunRFD4Proteina": "rfd4_proteina",
}

# Companion preparation processes that share their execution stage's policy decision
PREP_PROCESS_TO_STAGE_ID: dict[str, str] = {
    "PrepareBioEmu2Execution": "CanonicalBioEmu2Ensemble",
    "PrepareProtenixExecution": "CanonicalProtenixEnsemble",
    "PrepareOpenDDEExecution": "CanonicalOpenDDEEnsemble",
}

SCOPED_MODELS = frozenset({
    "protenix",
    "boltz2",
    "boltz",
    "esmfold2",
    "bioemu2",
    "rfd4_proteina",
    "opendde",
})

_BIOEMU2_SETTING_KEYS = frozenset(default_cm_bioemu2_settings().keys()) | {"sampling_kind", "propagation"}
_BIOEMU2_POLICY_EXTRA_KEYS = frozenset({
    "resume_from_checkpoint",
    "rng_resume_state",
    "resume_from_job_id",
    "resume_job_id",
    "resume_source_dir",
    "resume_work_dir",
    "bioemu2_checkpoint",
    "bioemu2_checkpoint_path",
    "bioemu2_model_id",
    "checkpoint",
    "checkpoint_path",
    "registered_checkpoint_id",
    "samples_per_seed",
})
_BIOEMU2_LEGACY_UNCHECKED_ALIASES = frozenset({"none", "no_filter", "off", "disabled"})
_BIOEMU2_DEFAULT_CHECKPOINT_TOKENS = frozenset({
    "",
    "default",
    "auto",
    BIOEMU2_MODEL_ID.lower(),
    "af3am-bioemu2/bioemu2.int8.bin.zst",
    BIOEMU2_CHECKPOINT_RELPATH.lower(),
})

# Scoped in-memory ContextVars so compilation & metadata readers reuse one decision
# without polluting Nextflow params or canonical request/effective JSON hashes.
_SCOPED_STAGE_DECISIONS: ContextVar[Mapping[str, dict[str, Any]] | None] = ContextVar(
    "bms_cf_scoped_stage_decisions", default=None
)
_SCOPED_WORKFLOW_DECISION: ContextVar[tuple[str, dict[str, Any]] | None] = ContextVar(
    "bms_cf_scoped_workflow_decision", default=None
)


@contextmanager
def scoped_stage_decisions(
    stage_decisions: Mapping[str, dict[str, Any]] | None,
) -> Iterator[None]:
    """Expose finalized stage_decisions to metadata readers in the current context."""
    token = _SCOPED_STAGE_DECISIONS.set(dict(stage_decisions) if stage_decisions else None)
    try:
        yield
    finally:
        _SCOPED_STAGE_DECISIONS.reset(token)


def get_scoped_stage_decisions() -> Mapping[str, dict[str, Any]] | None:
    return _SCOPED_STAGE_DECISIONS.get()


@contextmanager
def scoped_workflow_policy_decision(
    cache_key: str,
    decision: dict[str, Any],
) -> Iterator[None]:
    """Bind one workflow policy decision across launch -> compilation without recomputing."""
    token = _SCOPED_WORKFLOW_DECISION.set((cache_key, decision))
    try:
        yield
    finally:
        _SCOPED_WORKFLOW_DECISION.reset(token)


def get_scoped_workflow_policy_decision(cache_key: str) -> dict[str, Any] | None:
    bound = _SCOPED_WORKFLOW_DECISION.get()
    if bound is not None and bound[0] == cache_key:
        return bound[1]
    return None


def _json_safe(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, Path):
        return str(val)
    if isinstance(val, Mapping):
        return {str(k): _json_safe(v) for k, v in sorted(val.items(), key=lambda kv: str(kv[0]))}
    if isinstance(val, (list, tuple)):
        return [_json_safe(v) for v in val]
    if isinstance(val, set):
        return sorted(_json_safe(v) for v in val)
    return repr(val)


def compute_policy_input_fingerprint(
    model_id: str | None,
    params: Mapping[str, Any] | None,
    *,
    mode: str | None = None,
    target_kind: str | None = None,
    target_id: str | None = None,
) -> str:
    """Stable fingerprint of policy-relevant inputs and placement target."""
    p = params if isinstance(params, Mapping) else {}
    # Ignore runtime-injected paths/flags that resolve_workflow_colabfold_cuda_flags itself produces
    # and non-policy transport fields (e.g. prepared MSA paths, gpu_id) so launch -> compile
    # reuses the same decision while deliberate input or target changes recompute.
    ignore_keys = {
        "gpu_id",
        "gpu_ids",
        "cpus_per_gpu",
        "colabfold_cuda_container_path",
        "colabfold_cuda_weights",
        "protenix_prepared_msa_dir",
        "protenix_prepared_msa_sha256",
        "opendde_prepared_msa_dir",
        "opendde_prepared_msa_sha256",
        "boltz_prepared_msa_dir",
        "boltz_prepared_msa_sha256",
        "bcp_input_path",
    }
    filtered = {str(k): _json_safe(v) for k, v in p.items() if str(k) not in ignore_keys}
    payload = {
        "model_id": str(model_id or "").strip().lower(),
        "mode": str(mode or "").strip().lower(),
        "target_kind": str(target_kind or "").strip().lower(),
        "target_id": str(target_id or "").strip(),
        "params": filtered,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _is_nonempty(val: Any) -> bool:
    if val is None or val is False:
        return False
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, (list, tuple, dict, set)):
        return len(val) > 0
    return True


def _truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return False


def _parse_optional_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    return None


def _is_forbidden_opendde_v1(token: str) -> bool:
    low = token.strip().lower()
    return low in ("opendde_v1", "opendde_abag") or ("opendde" in low and "v1" in low)


def _normalize_cf_model_key(model_key: str | None) -> str | None:
    raw = str(model_key or "").strip().lower()
    if not raw or _is_forbidden_opendde_v1(raw):
        return None
    if raw in ("boltz", "boltz2"):
        return "boltz2"
    if raw in ("protenix", "protenix_v2", "protenix-v2", "protenix2"):
        return "protenix"
    if raw in ("opendde", "opendde_v2", "opendde-v2", "opendde_v2_co"):
        return "opendde"
    if raw == "esmfold2":
        return "esmfold2"
    if raw == "bioemu2":
        return "bioemu2"
    if raw == "rfd4_proteina":
        return "rfd4_proteina"
    return None


def is_colabfold_cuda_enabled_for(
    model_key: str,
    params: Mapping[str, Any] | None,
) -> bool:
    """Return whether colabfold_cuda is active for one scoped model in ``params``.

    Precedence:
    1. Explicit per-model boolean ``use_colabfold_cuda_<model_key>`` if set.
    2. Global boolean ``use_colabfold_cuda`` if set.
    3. Conformational-mapping ``cm_runtime_registry.runtime_backend == 'colabfold_cuda'``.
    """
    eff = _normalize_cf_model_key(model_key)
    if eff is None:
        return False
    p = params if isinstance(params, Mapping) else {}
    flag_key = COLABFOLD_CUDA_MODEL_FLAG_KEYS[eff]
    if flag_key in p:
        per_model = _parse_optional_bool(p.get(flag_key))
        if per_model is not None:
            return per_model
    global_flag = _parse_optional_bool(p.get("use_colabfold_cuda"))
    if global_flag is not None:
        return global_flag
    cm_reg = p.get("cm_runtime_registry")
    if (
        isinstance(cm_reg, Mapping)
        and str(cm_reg.get("runtime_backend") or "").strip().lower() == "colabfold_cuda"
    ):
        return True
    return False


def _has_force_boltz_constraints(params: Mapping[str, Any]) -> bool:
    for key in ("boltz_constraints", "constraints", "constraint"):
        raw = params.get(key)
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, Mapping):
                    if _truthy(entry.get("force")):
                        return True
                    for sub in entry.values():
                        if isinstance(sub, Mapping) and _truthy(sub.get("force")):
                            return True
    return False


def _load_cm_request(params: Mapping[str, Any]) -> Mapping[str, Any]:
    cm_req = params.get("cm_request")
    if isinstance(cm_req, Mapping):
        return cm_req
    req_path = params.get("cm_request_path")
    if isinstance(req_path, (str, Path)) and str(req_path).strip():
        try:
            loaded = json.loads(Path(str(req_path)).read_text(encoding="utf-8"))
            if isinstance(loaded, Mapping):
                return loaded
        except Exception:
            pass
    return {}


def _resolve_cm_cf_model(params: Mapping[str, Any]) -> str | None:
    cm_req = _load_cm_request(params)
    engine = str(
        (cm_req.get("engine") if cm_req else None)
        or (cm_req.get("backend") if cm_req else None)
        or (cm_req.get("method") if cm_req else None)
        or params.get("cm_backend")
        or params.get("backend")
        or ""
    ).strip().lower()
    if "bioemu" in engine or isinstance(cm_req.get("bioemu2"), Mapping):
        return "bioemu2"
    if "opendde" in engine or isinstance(cm_req.get("opendde"), Mapping):
        return "opendde"
    if "protenix" in engine or isinstance(cm_req.get("protenix"), Mapping):
        return "protenix"
    return None


def _resolve_structure_pred_models(
    params: Mapping[str, Any],
    *,
    default_boltz: bool = True,
) -> list[str]:
    raw_pm = str(params.get("pred_method") or ("boltz" if default_boltz else "")).strip().lower()
    if not raw_pm or _is_forbidden_opendde_v1(raw_pm):
        return []
    if raw_pm == "boltz_protenix":
        return ["boltz2", "protenix"]
    norm = _normalize_cf_model_key(raw_pm)
    if norm in ("boltz2", "protenix", "esmfold2", "opendde"):
        return [norm]
    return []


def _resolve_antibody_validator_model(params: Mapping[str, Any]) -> str | None:
    """Match workflows/antibody_child.nf & workflows/antibody_denovo.nf validator selection."""
    raw = str(params.get("structure_validator") or "boltz2").strip().lower()
    if _is_forbidden_opendde_v1(raw):
        return None
    if raw in ("boltz", "boltz2"):
        return "boltz2"
    if raw in ("protenix", "protenix_v2", "protenix-v2", "protenix2"):
        return "protenix"
    if raw == "esmfold2":
        return "esmfold2"
    if raw in ("opendde", "opendde_v2", "opendde-v2", "opendde_v2_co"):
        return "opendde"
    # Unknown validator falls back to boltz2, matching antibody_child.nf / antibody_denovo.nf.
    return "boltz2"


def _resolve_region_redesign_models(params: Mapping[str, Any]) -> list[str]:
    """Match workflows/region_redesign.nf active validator resolution in stable deduplicated order."""
    if _is_nonempty(params.get("plr_validation_input_pdbs")):
        return []
    raw_validators: Any = None
    for key in ("plr_structure_validators", "structure_validators", "validators", "validation_methods"):
        candidate = params.get(key)
        if candidate is not None and not (isinstance(candidate, str) and not candidate.strip()):
            if not (isinstance(candidate, (list, tuple, set)) and len(candidate) == 0):
                raw_validators = candidate
                break
    if raw_validators is None:
        if _truthy(params.get("run_boltz_validation")):
            tokens = ["boltz2"]
        else:
            # Default in workflows/region_redesign.nf (line 19 & line 581) is protenix_v2.
            tokens = ["protenix_v2"]
    elif isinstance(raw_validators, str):
        tokens = [part.strip() for part in raw_validators.split(",") if part.strip()]
    elif isinstance(raw_validators, (list, tuple, set)):
        tokens = [str(part).strip() for part in raw_validators if str(part).strip()]
    else:
        tokens = [str(raw_validators).strip()] if str(raw_validators).strip() else []

    resolved: list[str] = []
    for token in tokens:
        if _is_forbidden_opendde_v1(token):
            continue
        model_key = _normalize_cf_model_key(token)
        if model_key in ("boltz2", "esmfold2", "protenix", "opendde") and model_key not in resolved:
            resolved.append(model_key)
    return resolved


def _resolve_protein_design_models(params: Mapping[str, Any]) -> list[str]:
    """Match workflows/protein_design.nf active folding / validation branches."""
    if _is_nonempty(params.get("sequence_input")) or _is_nonempty(params.get("sequence_batch_json_path")):
        return _resolve_structure_pred_models(params, default_boltz=True)
    if str(params.get("diffusion_method") or "").strip().lower() == "boltzgen":
        return []
    if _truthy(params.get("run_rfd_only")) or _truthy(params.get("skip_rfd_seq_pred")) or _truthy(params.get("skip_pred")):
        return []
    raw_method = str(params.get("pred_method") or params.get("structure_validator") or "boltz").strip().lower()
    if _is_forbidden_opendde_v1(raw_method):
        return []
    if raw_method == "boltz_protenix":
        return ["boltz2", "protenix"]
    norm = _normalize_cf_model_key(raw_method)
    if norm in ("boltz2", "protenix", "opendde", "esmfold2"):
        return [norm]
    return []


def _is_complex_prediction_input(model_id: str, mode_norm: str, p: Mapping[str, Any]) -> bool:
    return (
        model_id == "complex_prediction"
        or mode_norm == "complex"
        or _is_nonempty(p.get("complex_components"))
        or _is_nonempty(p.get("protenix_complex_json_path"))
        or _is_nonempty(p.get("opendde_complex_components_file"))
    )


def _structure_stage_id(model_key: str, *, complex_input: bool, mode_norm: str, p: Mapping[str, Any]) -> str:
    if model_key == "protenix":
        return "ProtenixFromComplex" if complex_input else "ProtenixPredict"
    if model_key == "opendde":
        if mode_norm == "design_backbone" or _is_nonempty(p.get("opendde_masked_chains")) or _is_nonempty(p.get("opendde_masked_sequence")):
            return "OpenDDEDesignBackbone"
        return "OpenDDEFromComplex" if complex_input else "OpenDDEPredict"
    if model_key == "boltz2":
        if complex_input:
            return "BoltzFromComplex"
        return "BoltzFromSequenceWithMSATask" if _truthy(p.get("boltz_use_msa")) else "BoltzFromSequenceTask"
    if model_key == "esmfold2":
        if mode_norm == "blind_pose":
            return "BinderBlindPoseESMFold2"
        if "core_protein_scientific_contract" in p or _is_nonempty(p.get("sequence_batch_json_path")):
            return "ESMFold2MSAPredict"
        return "ESMFold2Predict"
    if model_key == "bioemu2":
        return "CanonicalBioEmu2Ensemble"
    if model_key == "rfd4_proteina":
        return "RunRFD4Proteina"
    return model_key


def _antibody_validator_stage_id(model_key: str) -> str:
    return {
        "boltz2": "BatchBoltzValidation",
        "protenix": "BatchProtenixValidation",
        "esmfold2": "BatchESMFold2Validation",
        "opendde": "BatchOpenDDEValidation",
    }[model_key]


def _region_redesign_stage_id(model_key: str) -> str:
    return {
        "boltz2": "RunBoltz",
        "esmfold2": "ESMFold2FromPdb",
        "protenix": "BatchProtenixValidation",
        "opendde": "BatchOpenDDEValidation",
    }[model_key]


def resolve_workflow_cf_stages(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
    stage_overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return ordered per-stage colabfold_cuda occurrences invoked by a BMS workflow.

    Each entry has ``stage_id``, ``model_key``, and ``stage_params`` (merged with any
    per-stage override). A model key that occurs in multiple stages (e.g. ``boltz2`` in
    both ``PredictTargetComplex`` and ``BatchBoltzValidation`` in ``antibody_denovo``)
    emits distinct stage occurrences rather than collapsing into a single boolean.
    """
    p = params if isinstance(params, Mapping) else {}
    mid = str(model_id or "").strip().lower()
    mode_norm = str(mode or p.get("mode") or "").strip().lower()
    overrides: dict[str, Mapping[str, Any]] = {}
    raw_param_overrides = p.get("colabfold_cuda_stage_overrides")
    if isinstance(raw_param_overrides, Mapping):
        for k, v in raw_param_overrides.items():
            if isinstance(v, Mapping):
                overrides[str(k)] = v
    if isinstance(stage_overrides, Mapping):
        for k, v in stage_overrides.items():
            if isinstance(v, Mapping):
                overrides[str(k)] = v

    raw_entries: list[tuple[str, str, Mapping[str, Any] | None]] = []

    explicit_specs = p.get("colabfold_cuda_stage_specs")
    if isinstance(explicit_specs, (list, tuple)) and explicit_specs:
        for idx, spec in enumerate(explicit_specs):
            if not isinstance(spec, Mapping):
                continue
            mk = _normalize_cf_model_key(spec.get("model_key") or spec.get("model"))
            if mk is None:
                continue
            sid = str(spec.get("stage_id") or f"{mk}:{idx + 1}").strip()
            sp = spec.get("params") if isinstance(spec.get("params"), Mapping) else None
            raw_entries.append((sid, mk, sp))
    elif mid in SCOPED_MODELS:
        mk = "boltz2" if mid == "boltz" else mid
        complex_in = _is_complex_prediction_input(mid, mode_norm, p)
        raw_entries.append((_structure_stage_id(mk, complex_input=complex_in, mode_norm=mode_norm, p=p), mk, None))
    elif mid == "binder_blind_pose":
        raw_entries.append(("BinderBlindPoseESMFold2", "esmfold2", None))
    elif mid in ("structure_prediction", "complex_prediction"):
        complex_in = _is_complex_prediction_input(mid, mode_norm, p)
        for mk in _resolve_structure_pred_models(p, default_boltz=True):
            raw_entries.append((_structure_stage_id(mk, complex_input=complex_in, mode_norm=mode_norm, p=p), mk, None))
    elif mid == "conformational_mapping":
        cm_model = _resolve_cm_cf_model(p)
        if cm_model == "bioemu2":
            raw_entries.append(("CanonicalBioEmu2Ensemble", "bioemu2", None))
        elif cm_model == "protenix":
            raw_entries.append(("CanonicalProtenixEnsemble", "protenix", None))
        elif cm_model == "opendde":
            raw_entries.append(("CanonicalOpenDDEEnsemble", "opendde", None))
    elif mid == "antibody_child":
        val = _resolve_antibody_validator_model(p)
        if val:
            raw_entries.append((_antibody_validator_stage_id(val), val, None))
    elif mid in ("antibody_denovo", "template_antibody_denovo"):
        if mode_norm in ("maturation_child", "generator_backbone_refine"):
            raw_entries = []
        elif mode_norm == "nanobody_binder":
            nb_params = dict(p)
            nb_params.setdefault("diffusion_method", "boltzgen")
            for mk in _resolve_protein_design_models(nb_params):
                sid = "RunBoltz" if mk == "boltz2" else _antibody_validator_stage_id(mk)
                raw_entries.append((sid, mk, None))
        else:
            if not _is_nonempty(p.get("target_pdb")) and _is_nonempty(p.get("target_protein_seq")):
                raw_entries.append(("PredictTargetComplex", "boltz2", None))
            if _parse_optional_bool(p.get("run_structure_validation")) is not False:
                val = _resolve_antibody_validator_model(p)
                if val:
                    raw_entries.append((_antibody_validator_stage_id(val), val, None))
    elif mid == "protein_design":
        if _is_nonempty(p.get("sequence_input")) or _is_nonempty(p.get("sequence_batch_json_path")):
            complex_in = _is_complex_prediction_input(mid, mode_norm, p)
            for mk in _resolve_structure_pred_models(p, default_boltz=True):
                raw_entries.append((_structure_stage_id(mk, complex_input=complex_in, mode_norm=mode_norm, p=p), mk, None))
        else:
            for mk in _resolve_protein_design_models(p):
                sid = "RunBoltz" if mk == "boltz2" else _antibody_validator_stage_id(mk)
                raw_entries.append((sid, mk, None))
    elif mid in ("region_redesign", "protein_local_redesign"):
        for mk in _resolve_region_redesign_models(p):
            raw_entries.append((_region_redesign_stage_id(mk), mk, None))
    elif mid == "protein_modification_experimental":
        if mode_norm == "region_redesign":
            for mk in _resolve_region_redesign_models(p):
                raw_entries.append((_region_redesign_stage_id(mk), mk, None))
        elif mode_norm == "de_novo_design":
            gen = str(p.get("generator") or p.get("pcad_backend") or "rfd4_proteina").strip().lower()
            if gen == "rfd4_proteina":
                raw_entries.append(("RunRFD4Proteina", "rfd4_proteina", None))
        elif any(
            _is_nonempty(p.get(k))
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
        ):
            for mk in _resolve_region_redesign_models(p):
                raw_entries.append((_region_redesign_stage_id(mk), mk, None))
        elif _is_nonempty(p.get("generator")) or _is_nonempty(p.get("pcad_backend")):
            gen = str(p.get("generator") or p.get("pcad_backend") or "").strip().lower()
            if gen == "rfd4_proteina":
                raw_entries.append(("RunRFD4Proteina", "rfd4_proteina", None))

    # Disambiguate repeated stage_id occurrences deterministically (stage, stage:2, ...)
    seen_counts: dict[str, int] = {}
    stages: list[dict[str, Any]] = []
    for base_sid, mk, inline_override in raw_entries:
        count = seen_counts.get(base_sid, 0) + 1
        seen_counts[base_sid] = count
        sid = base_sid if count == 1 else f"{base_sid}:{count}"
        merged_stage_params: dict[str, Any] = dict(p)
        if inline_override:
            merged_stage_params.update(inline_override)
        if sid in overrides:
            merged_stage_params.update(overrides[sid])
        elif base_sid in overrides and count == 1:
            merged_stage_params.update(overrides[base_sid])
        stages.append({
            "stage_id": sid,
            "base_process": base_sid,
            "model_key": mk,
            "stage_params": merged_stage_params,
        })
    return stages


def resolve_workflow_cf_models(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
) -> list[str]:
    """Return ordered, deduplicated scoped colabfold_cuda model keys invoked by a BMS workflow."""
    stages = resolve_workflow_cf_stages(model_id, params, mode=mode)
    models: list[str] = []
    for st in stages:
        mk = st["model_key"]
        if mk not in models:
            models.append(mk)
    return models


def resolve_effective_cf_model(model_id: str | None, params: Mapping[str, Any] | None = None) -> str | None:
    """Resolve wrapper workflows (structure_prediction, conformational_mapping) to one of the 6 scoped models."""
    p = params if isinstance(params, Mapping) else {}
    mid = str(model_id or "").strip().lower()
    if mid in SCOPED_MODELS:
        return "boltz2" if mid == "boltz" else mid
    if mid in ("structure_prediction", "complex_prediction"):
        pm = str(p.get("pred_method") or "").strip().lower()
        if pm in ("boltz", "boltz2"):
            return "boltz2"
        if pm in ("protenix", "protenix_v2"):
            return "protenix"
        if pm in ("esmfold2",):
            return "esmfold2"
        if pm in ("opendde", "opendde_v2", "opendde_v2_co"):
            return "opendde"
        return None
    if mid == "conformational_mapping":
        return _resolve_cm_cf_model(p)
    return None


def _resolve_bioemu2_policy_context(params: Mapping[str, Any]) -> tuple[dict[str, Any] | None, list[str], dict[str, Any]]:
    """Normalize BioEmu2 settings via bioemu2_contract and compute fallback reasons + effective options.

    Guarantees:
    - Uses ``normalize_cm_bioemu2_settings`` and ``is_bioemu2_propagation_settings``.
    - ``mode`` never masks ``sampling_kind``.
    - Omitted ``physicality_filter_mode`` normalizes to contract default ``'high_quality'``
      rather than looking like an explicit ``'no_filter'`` opt-out.
    - ``num_steps < 2``, steered propagation, chunked ``batch_size < samples_per_seed``,
      custom checkpoints, and partial/RNG resume route to PyTorch cleanly.
    """
    cm_req = _load_cm_request(params)
    has_cm_req = bool(cm_req)
    raw_cm_bio = cm_req.get("bioemu2") if isinstance(cm_req.get("bioemu2"), Mapping) else None

    # Extract candidate BioEmu2 settings dictionary
    raw_bio_src: dict[str, Any] = {}
    if raw_cm_bio is not None:
        raw_bio_src = dict(raw_cm_bio)
    elif not has_cm_req:
        for k in _BIOEMU2_SETTING_KEYS:
            if k in params:
                raw_bio_src[k] = params[k]

    # Collect explicit non-contract / transport fields (resume, checkpoint, samples_per_seed)
    extra_sources: tuple[Mapping[str, Any], ...] = tuple(
        src for src in (raw_cm_bio, cm_req, params) if isinstance(src, Mapping)
    )
    reasons: list[str] = []

    # Check explicit resume indicators across bio_cfg, cm_req, and top-level params
    for resume_key in (
        "resume_from_checkpoint",
        "rng_resume_state",
        "resume_from_job_id",
        "resume_job_id",
        "resume_source_dir",
        "resume_work_dir",
    ):
        if any(_is_nonempty(src.get(resume_key)) for src in extra_sources):
            if "bioemu2_partial_rng_resume_requires_pytorch" not in reasons:
                reasons.append("bioemu2_partial_rng_resume_requires_pytorch")

    # Check custom / non-default checkpoint overrides
    explicit_ckpt: str | None = None
    for ckpt_key in (
        "bioemu2_checkpoint",
        "bioemu2_checkpoint_path",
        "bioemu2_model_id",
        "checkpoint",
        "checkpoint_path",
        "registered_checkpoint_id",
    ):
        for src in extra_sources:
            val = src.get(ckpt_key)
            if isinstance(val, str) and val.strip():
                explicit_ckpt = val.strip()
                break
        if explicit_ckpt is not None:
            break
    if explicit_ckpt is None and raw_cm_bio is not None:
        mid_val = raw_cm_bio.get("model_id")
        if isinstance(mid_val, str) and mid_val.strip():
            explicit_ckpt = mid_val.strip()
    if explicit_ckpt is not None and explicit_ckpt.lower() not in _BIOEMU2_DEFAULT_CHECKPOINT_TOKENS:
        reasons.append(f"bioemu2_custom_checkpoint_requires_pytorch:{explicit_ckpt}")

    # Prepare candidate for normalize_cm_bioemu2_settings
    # Keep legacy explicit aliases ('none', 'off', 'disabled') -> 'no_filter' ONLY when
    # explicitly supplied as a non-empty string (never when omitted/None/empty!).
    candidate = {k: v for k, v in raw_bio_src.items() if k in _BIOEMU2_SETTING_KEYS}
    raw_phys = candidate.get("physicality_filter_mode")
    if isinstance(raw_phys, str) and raw_phys.strip():
        phys_low = raw_phys.strip().lower()
        if phys_low in _BIOEMU2_LEGACY_UNCHECKED_ALIASES:
            candidate["physicality_filter_mode"] = BIOEMU2_UNCHECKED_PHYSICALITY_MODE

    # If a sparse policy caller passed sampling_kind='propagation' without an attached
    # propagation object yet, supply a structural placeholder so contract normalization
    # still validates all other fields cleanly.
    sparse_prop_placeholder = False
    if candidate.get("sampling_kind") == "propagation" and candidate.get("propagation") is None:
        candidate["propagation"] = {
            "propagation_mode": "endpoints",
            "lag_time_ns": 1.0,
            "rollout_steps": 1,
        }
        sparse_prop_placeholder = True

    normalized: dict[str, Any] | None = None
    try:
        normalized = normalize_cm_bioemu2_settings(candidate, require_x0_sources=False)
    except BioEmu2ContractError as exc:
        # Preserve specific steered-propagation diagnostics even for legacy non-contract callers
        # (e.g. legacy tests passing mode='propagation' with sampler_preset='edm_gd').
        raw_sk = str(raw_bio_src.get("sampling_kind") or "").strip().lower()
        raw_mode = str(raw_bio_src.get("mode") or "").strip().lower()
        raw_preset = str(raw_bio_src.get("sampler_preset") or "default").strip().lower()
        if (raw_sk == "propagation" or raw_mode == "propagation") and raw_preset not in ("", "default", "edm"):
            reasons.append(f"bioemu2_steered_propagation_requires_pytorch:{raw_preset}")
        else:
            reasons.append(f"bioemu2_contract_fallback_requires_pytorch:{exc}")
        eff_opts = {
            "mode": raw_mode or "equilibrium",
            "sampling_kind": raw_sk or "equilibrium",
            "sampler_preset": raw_preset or "default",
            "checkpoint": explicit_ckpt or BIOEMU2_MODEL_ID,
            "contract_valid": False,
        }
        return None, reasons, eff_opts

    is_prop = is_bioemu2_propagation_settings(normalized)
    sampler_preset = str(normalized["sampler_preset"])
    if is_prop and sampler_preset != "default":
        reasons.append(f"bioemu2_steered_propagation_requires_pytorch:{sampler_preset}")

    phys = str(normalized["physicality_filter_mode"])
    if phys != BIOEMU2_UNCHECKED_PHYSICALITY_MODE:
        reasons.append(f"bioemu2_physicality_filter_requires_pytorch:{phys}")

    num_steps = int(normalized["num_steps"])
    if num_steps < BIOEMU2_CF_MIN_NUM_STEPS:
        reasons.append(f"bioemu2_num_steps_requires_pytorch:{num_steps}")

    # Check batch_size vs samples_per_seed: cf-bioemu2 has no --batch-size flag and runs all
    # samples_per_seed concurrently; when batch_size < samples_per_seed, route to PyTorch so
    # chunked batch_size is honored rather than silently ignored.
    samples_per_seed: int | None = None
    for src in (cm_req, params):
        if isinstance(src, Mapping):
            raw_sps = src.get("samples_per_seed")
            if type(raw_sps) is int and raw_sps > 0:
                samples_per_seed = raw_sps
                break
    batch_size = int(normalized["batch_size"])
    if samples_per_seed is not None and batch_size < samples_per_seed:
        reasons.append(f"bioemu2_batch_size_chunking_requires_pytorch:{batch_size}<{samples_per_seed}")

    precision = str(normalized["precision"])
    matmul_precision = str(normalized["matmul_precision"])
    cf_exact = precision == "32-true"
    cf_no_fp8 = (not cf_exact) and matmul_precision == "highest"

    effective_options: dict[str, Any] = {
        "mode": str(normalized["mode"]),
        "sampling_kind": "propagation" if is_prop else "equilibrium",
        "sampler_preset": sampler_preset,
        "num_steps": num_steps,
        "batch_size": batch_size,
        "precision": precision,
        "matmul_precision": matmul_precision,
        "physicality_filter_mode": phys,
        "compute_pairwise_rmsd": bool(normalized["compute_pairwise_rmsd"]),
        "contacts_count": len(normalized.get("contacts") or ()),
        "checkpoint": explicit_ckpt or BIOEMU2_MODEL_ID,
        "cf_exact": cf_exact,
        "cf_no_fp8": cf_no_fp8,
    }
    if samples_per_seed is not None:
        effective_options["samples_per_seed"] = samples_per_seed
    if is_prop and not sparse_prop_placeholder:
        prop = normalized.get("propagation") or {}
        effective_options["propagation_mode"] = prop.get("propagation_mode")
        effective_options["lag_time_ns"] = prop.get("lag_time_ns")
        effective_options["rollout_steps"] = prop.get("rollout_steps")
    return normalized, reasons, effective_options


def _explicit_opt_out_reasons(eff: str, p: Mapping[str, Any]) -> list[str]:
    """Return explicit opt-out reasons if caller disabled colabfold_cuda for ``eff``."""
    if str(p.get("runtime_backend") or "").strip().lower() == "pytorch":
        return ["explicit_pytorch_backend_requested"]
    per_model_flag = _parse_optional_bool(p.get(COLABFOLD_CUDA_MODEL_FLAG_KEYS[eff]))
    if per_model_flag is False:
        return [f"explicit_colabfold_cuda_disabled:{eff}"]
    if per_model_flag is None and _parse_optional_bool(p.get("use_colabfold_cuda")) is False:
        return ["explicit_colabfold_cuda_disabled"]
    return []


def colabfold_cuda_fallback_reasons(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
) -> list[str]:
    """Return non-empty list of reasons if this job must route to its PyTorch SIF instead of colabfold-cuda."""
    p = params if isinstance(params, Mapping) else {}
    eff = resolve_effective_cf_model(model_id, p)
    if eff is None:
        return [f"model_not_in_colabfold_cuda_scope:{model_id}"]

    # Explicit opt-out overrides (for debugging / explicit PyTorch selection)
    opt_out = _explicit_opt_out_reasons(eff, p)
    if opt_out:
        return opt_out

    reasons: list[str] = []
    mode_norm = str(mode or p.get("mode") or "").strip().lower()

    if eff == "protenix":
        if _is_nonempty(p.get("constraint")) or _is_nonempty(p.get("constraints")) or _is_nonempty(p.get("protenix_constraints")):
            reasons.append("protenix_constraints_require_pytorch")
        if _truthy(p.get("protenix_use_template")) or _truthy(p.get("protenix_anchor_target")):
            reasons.append("protenix_templates_or_anchor_require_pytorch")
        if str(p.get("protenix_msa_backend") or "").strip().lower() == "esm":
            reasons.append("protenix_esm_msa_backend_requires_pytorch")
        weights_name = str(p.get("protenix_model_name") or p.get("protenix_model_weights") or "").strip().lower()
        if weights_name and weights_name not in ("protenix-v2", "protenix_v2", "protenix2", "default", "auto"):
            reasons.append(f"protenix_non_v2_checkpoint:{weights_name}")
        return reasons

    if eff == "boltz2":
        if _truthy(p.get("boltz_predict_affinity")) or _truthy(p.get("predict_affinity")) or _truthy(p.get("boltz_affinity_mw_correction")):
            reasons.append("boltz2_affinity_head_requires_pytorch")
        if _truthy(p.get("boltz_use_potentials")) or _has_force_boltz_constraints(p):
            reasons.append("boltz2_potentials_or_force_constraints_require_pytorch")
        if _is_nonempty(p.get("boltz_method")):
            reasons.append("boltz2_method_conditioning_requires_pytorch")
        if _is_nonempty(p.get("boltz_extra_config")):
            reasons.append("boltz2_extra_config_requires_pytorch")
        if _truthy(p.get("boltz_cp_experimental")) or str(p.get("pred_method") or "").strip().lower() == "fold_cp":
            reasons.append("boltz2_fold_cp_uses_fold_cp_sif")
        return reasons

    if eff == "opendde":
        cp_size = resolve_requested_gpu_count("opendde", p)
        if cp_size <= 1:
            cm_req = _load_cm_request(p)
            opendde_cfg = cm_req.get("opendde") if isinstance(cm_req, Mapping) else None
            if isinstance(opendde_cfg, Mapping) and opendde_cfg.get("cp_size") is not None:
                try:
                    cp_size = max(cp_size, int(opendde_cfg["cp_size"]))
                except (TypeError, ValueError):
                    pass
        if cp_size > 1:
            reasons.append("opendde_multigpu_cp_requires_opendde_sif")
        if mode_norm == "design_backbone" or _is_nonempty(p.get("opendde_masked_chains")) or _is_nonempty(p.get("opendde_masked_sequence")):
            reasons.append("opendde_backbone_design_requires_opendde_sif")
        ckpt = str(p.get("opendde_checkpoint") or "").strip().lower()
        if ckpt and ckpt not in ("opendde_v2", "opendde-v2", "v2", "default", "auto"):
            reasons.append(f"opendde_checkpoint_requires_opendde_sif:{ckpt}")
        if (
            _truthy(p.get("opendde_use_tfg_guidance"))
            or _is_nonempty(p.get("opendde_tfg_constraint_file"))
            or _is_nonempty(p.get("opendde_tfg_constraint"))
            or _is_nonempty(p.get("opendde_tfg_rigid"))
            or _is_nonempty(p.get("constraint"))
            or _is_nonempty(p.get("constraints"))
        ):
            reasons.append("opendde_tfg_constraints_require_opendde_sif")
        if (
            _is_nonempty(p.get("opendde_distance_constraint_file"))
            or _is_nonempty(p.get("opendde_distance_constraint"))
            or _is_nonempty(p.get("distance_constraint"))
            or _truthy(p.get("opendde_enable_epitope_constraint"))
        ):
            reasons.append("opendde_distance_or_epitope_constraints_require_opendde_sif")
        if _truthy(p.get("opendde_use_template")) or _truthy(p.get("opendde_use_rna_msa")):
            reasons.append("opendde_template_or_rna_msa_requires_opendde_sif")
        return reasons

    if eff == "bioemu2":
        _norm, bio_reasons, _eff_opts = _resolve_bioemu2_policy_context(p)
        return bio_reasons

    if eff == "esmfold2":
        if _is_nonempty(p.get("distogram_conditioning")):
            reasons.append("esmfold2_distogram_conditioning_requires_pytorch")
        custom_id = str(p.get("model_id_or_path") or p.get("esmf_model_id_or_path") or "").strip()
        if custom_id and custom_id not in ("biohub/ESMFold2.1", "biohub/ESMFold2.1-Fast", "ef2.1", "ef2.1-fast"):
            reasons.append(f"esmfold2_custom_model_id_requires_pytorch:{custom_id}")
        if str(p.get("device") or "").strip().lower() == "cpu":
            reasons.append("esmfold2_cpu_device_requires_pytorch")
        if str(p.get("msa_format") or "").strip().lower() == "stockholm":
            reasons.append("esmfold2_stockholm_msa_requires_pytorch")
        if p.get("msa_remove_insertions") is False:
            reasons.append("esmfold2_keep_insertions_requires_pytorch")
        if _is_nonempty(p.get("covalent_bonds")) or _is_nonempty(p.get("native_covalent_bonds")):
            reasons.append("esmfold2_covalent_bonds_require_pytorch")
        return reasons

    if eff == "rfd4_proteina":
        rfd4_req = p.get("rfd4_request")
        rfd4_req_mode = (
            str(rfd4_req.get("mode") or "").strip().lower()
            if isinstance(rfd4_req, Mapping)
            else ""
        )
        if mode_norm in ("evaluate", "preview_settings"):
            reasons.append(f"rfd4p_mode_requires_pytorch:{mode_norm}")
        elif rfd4_req_mode in ("evaluate", "preview_settings"):
            reasons.append(f"rfd4p_mode_requires_pytorch:{rfd4_req_mode}")
        guidance_w = p.get("guidance_w")
        if guidance_w is not None and not isinstance(guidance_w, bool):
            try:
                if abs(float(guidance_w) - 1.0) > 1e-6:
                    reasons.append("rfd4p_cfg_guidance_requires_pytorch")
            except (TypeError, ValueError):
                reasons.append("rfd4p_cfg_guidance_requires_pytorch")
        for key in ("guidance_model", "contract_ca", "adapter_path", "search_resume_from", "hydra_overrides"):
            if _is_nonempty(p.get(key)):
                reasons.append(f"rfd4p_{key}_requires_pytorch")
        if _truthy(p.get("use_rosetta_developability")) or _truthy(p.get("use_foldseek")) or _truthy(p.get("use_cath")):
            reasons.append("rfd4p_external_evaluators_require_pytorch")
        oracle_family = str(p.get("oracle_parameter_family") or "").strip().lower()
        if oracle_family in ("protenix", "af3"):
            reasons.append(f"rfd4p_{oracle_family}_oracle_requires_pytorch")
        if isinstance(rfd4_req, Mapping):
            req_oracle_family = str(rfd4_req.get("oracle_parameter_family") or "").strip().lower()
            if req_oracle_family in ("protenix", "af3"):
                reasons.append(f"rfd4p_{req_oracle_family}_oracle_requires_pytorch")
            try:
                from scripts.lib.rfd4_proteina_contract import selected_dependencies as _rfd4_selected_deps
                req_deps = _rfd4_selected_deps(rfd4_req)
                active_oracles = list(req_deps.get("active_oracle_profiles") or [])
                if active_oracles:
                    reasons.append(f"rfd4p_external_refold_oracle_requires_pytorch:{','.join(active_oracles)}")
            except Exception:
                pass
        assembly = str(p.get("input_assembly") or "1").strip()
        if assembly and assembly != "1":
            reasons.append(f"rfd4p_non_unit_assembly_requires_pytorch:{assembly}")
        return reasons

    return [f"unhandled_model:{eff}"]


def _resolve_esmfold2_variant(p: Mapping[str, Any]) -> tuple[str, list[str]]:
    raw = str(
        p.get("esmfold2_validation_variant")
        or p.get("esmf_model_variant")
        or p.get("model_variant")
        or p.get("esmf_model_id_or_path")
        or p.get("model_id_or_path")
        or "fast"
    ).strip()
    low = raw.lower()
    if low in ("full", "ef2.1", "biohub/esmfold2.1"):
        return "ef2.1", ["esmc", "esmfold2_1"]
    if low in ("fast", "ef2.1-fast", "biohub/esmfold2.1-fast"):
        return "ef2.1-fast", ["esmc", "esmfold2_1_fast"]
    return raw, ["esmc", "esmfold2_1_fast"]


def colabfold_cuda_required_weight_keys(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return the exact colabfold-cuda weight keys required for this job."""
    p = params if isinstance(params, Mapping) else {}
    eff = resolve_effective_cf_model(model_id, p)
    if eff == "protenix":
        return ["protenix2"]
    if eff == "boltz2":
        return ["boltz2"]
    if eff == "opendde":
        return ["opendde_v2"]
    if eff == "bioemu2":
        return ["bioemu2"]
    if eff == "rfd4_proteina":
        return ["rfd4p"]
    if eff == "esmfold2":
        _variant, keys = _resolve_esmfold2_variant(p)
        return keys
    return []


def _resolve_stage_variant_and_options(
    eff: str,
    p: Mapping[str, Any],
    *,
    mode: str | None = None,
) -> tuple[str | None, dict[str, Any]]:
    mode_norm = str(mode or p.get("mode") or "").strip().lower()
    if eff == "bioemu2":
        _norm, _reasons, eff_opts = _resolve_bioemu2_policy_context(p)
        return str(eff_opts.get("checkpoint") or BIOEMU2_MODEL_ID), eff_opts
    if eff == "esmfold2":
        variant, _keys = _resolve_esmfold2_variant(p)
        return variant, {
            "model_variant": variant,
            "model_id_or_path": str(p.get("esmf_model_id_or_path") or p.get("model_id_or_path") or "").strip() or None,
            "gpu_count": resolve_requested_gpu_count("esmfold2", p),
        }
    if eff == "protenix":
        wname = str(p.get("protenix_model_name") or p.get("protenix_model_weights") or "protenix-v2").strip()
        return (wname or "protenix-v2"), {
            "model_weights": wname or "protenix-v2",
            "gpu_count": resolve_requested_gpu_count("protenix", p),
            "use_template": _truthy(p.get("protenix_use_template")),
        }
    if eff == "boltz2":
        is_fold_cp = _truthy(p.get("boltz_cp_experimental")) or str(p.get("pred_method") or "").strip().lower() == "fold_cp"
        return ("fold_cp" if is_fold_cp else "boltz2"), {
            "gpu_count": resolve_requested_gpu_count("boltz2", p),
            "predict_affinity": _truthy(p.get("boltz_predict_affinity")) or _truthy(p.get("predict_affinity")),
            "use_potentials": _truthy(p.get("boltz_use_potentials")),
        }
    if eff == "opendde":
        ckpt = str(p.get("opendde_checkpoint") or "opendde_v2").strip() or "opendde_v2"
        cp_size = resolve_requested_gpu_count("opendde", p)
        cm_req = _load_cm_request(p)
        opendde_cfg = cm_req.get("opendde") if isinstance(cm_req, Mapping) else None
        if isinstance(opendde_cfg, Mapping) and opendde_cfg.get("cp_size") is not None:
            try:
                cp_size = max(cp_size, int(opendde_cfg["cp_size"]))
            except (TypeError, ValueError):
                pass
        return ckpt, {
            "checkpoint": ckpt,
            "cp_size": cp_size,
            "mode": mode_norm or "predict",
        }
    if eff == "rfd4_proteina":
        rfd4_req = p.get("rfd4_request")
        eff_mode = (
            str(rfd4_req.get("mode") or mode_norm or "generate").strip().lower()
            if isinstance(rfd4_req, Mapping)
            else (mode_norm or "generate")
        )
        return eff_mode, {
            "mode": eff_mode,
            "guidance_w": p.get("guidance_w"),
            "oracle_parameter_family": (
                str(p.get("oracle_parameter_family") or (rfd4_req.get("oracle_parameter_family") if isinstance(rfd4_req, Mapping) else "") or "").strip().lower() or None
            ),
        }
    return None, {}


def _resolve_postprocessor_roles(workflow_model_id: str | None, p: Mapping[str, Any]) -> list[str]:
    roles: list[str] = []
    mid = str(workflow_model_id or "").strip().lower()
    if mid == "conformational_mapping" or isinstance(p.get("cm_request"), Mapping) or _is_nonempty(p.get("cm_request_path")):
        cm_req = _load_cm_request(p)
        req_mode = str(cm_req.get("frustratometer_requiredness") or "").strip().lower()
        run_fm = _parse_optional_bool(p.get("run_frustratometer"))
        if run_fm is True or (run_fm is None and req_mode in ("required", "optional")):
            roles.append("pytorch_frustratometer.sif")
    elif _parse_optional_bool(p.get("run_frustratometer")) is True:
        roles.append("pytorch_frustratometer.sif")
    return roles


def colabfold_cuda_weights_ready(
    weights_root: Path | str | None,
    weight_keys: list[str],
) -> tuple[bool, list[str]]:
    """Verify all required pre-decompressed weight markers exist under <weights_root>/colabfold_cuda."""
    if not weights_root:
        return False, ["colabfold_cuda_weights_root_unset"]
    base = Path(weights_root)
    cf_dir = base if base.name == "colabfold_cuda" else base / "colabfold_cuda"
    missing: list[str] = []
    for key in weight_keys:
        markers = WEIGHT_MARKERS.get(key)
        if not markers:
            missing.append(f"unknown_weight_key:{key}")
            continue
        for rel in markers:
            if not (cf_dir / rel).is_file():
                missing.append(f"missing_weight:{rel}")
    return (len(missing) == 0), missing


def resolve_colabfold_cuda_container(container_root: Path | str | None = None) -> Path | None:
    """Resolve installed colabfold_cuda.sif via managed image selector or conventional path."""
    env_path = os.environ.get("BMS_COLABFOLD_CUDA_CONTAINER_PATH", "").strip()
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    if container_root is not None:
        try:
            from services.remote_execution.images import image_reference
            resolved, _ = image_reference(COLABFOLD_CUDA_SIF_NAME, Path(container_root))
            if resolved.is_file():
                return resolved
        except Exception:
            cand = Path(container_root) / COLABFOLD_CUDA_SIF_NAME
            if cand.is_file():
                return cand
    return None


def _check_target_availability(
    weight_keys: list[str],
    *,
    container_root: Path | str | None,
    weights_root: Path | str | None,
    target_availability: Callable[[str, list[str]], tuple[bool, list[str]]] | Mapping[str, Any] | None,
) -> tuple[bool, list[str]]:
    if callable(target_availability):
        ok, missing = target_availability(COLABFOLD_CUDA_SIF_NAME, list(weight_keys))
        return bool(ok), list(missing)
    if isinstance(target_availability, Mapping):
        missing: list[str] = []
        if not bool(target_availability.get("has_container", True)):
            missing.append("colabfold_cuda_sif_not_installed")
        avail_keys = target_availability.get("available_weight_keys")
        if avail_keys is not None:
            avail_set = {str(k) for k in avail_keys}
            for key in weight_keys:
                if key not in avail_set:
                    missing.append(f"missing_weight_key:{key}")
        elif target_availability.get("weights_root") is not None:
            w_ok, w_missing = colabfold_cuda_weights_ready(target_availability.get("weights_root"), weight_keys)
            if not w_ok:
                missing.extend(w_missing)
        return (len(missing) == 0), missing
    missing = []
    sif = resolve_colabfold_cuda_container(container_root)
    if sif is None:
        missing.append("colabfold_cuda_sif_not_installed")
    w_ok, w_missing = colabfold_cuda_weights_ready(weights_root, weight_keys)
    if not w_ok:
        missing.extend(w_missing)
    return (len(missing) == 0), missing


def should_use_colabfold_cuda(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
    container_root: Path | str | None = None,
    weights_root: Path | str | None = None,
    require_installed: bool = True,
    target_kind: str | None = None,
    target_id: str | None = None,
    target_availability: Callable[[str, list[str]], tuple[bool, list[str]]] | Mapping[str, Any] | None = None,
) -> tuple[bool, list[str]]:
    """Return (use_cf_cuda, reasons). If False, reasons lists every fallback/missing-asset cause."""
    reasons = colabfold_cuda_fallback_reasons(model_id, params, mode=mode)
    if reasons:
        return False, reasons
    eff_target_kind = _resolve_target_kind(
        target_kind=target_kind,
        target_id=target_id,
        require_installed=require_installed,
        target_availability=target_availability,
    )
    if eff_target_kind == "preview":
        return True, []
    if eff_target_kind == "remote" and target_availability is None:
        return True, []
    if not require_installed and target_availability is None:
        return True, []
    keys = colabfold_cuda_required_weight_keys(model_id, params)
    ok, missing = _check_target_availability(
        keys,
        container_root=container_root,
        weights_root=weights_root,
        target_availability=target_availability,
    )
    return ok, missing


def _resolve_target_kind(
    *,
    target_kind: str | None,
    target_id: str | None,
    require_installed: bool,
    target_availability: Any,
) -> str:
    if target_kind is not None:
        tk = str(target_kind).strip().lower()
        if tk in ("local", "remote", "preview"):
            return tk
    if target_id is not None and str(target_id).strip():
        return "remote"
    if not require_installed and target_availability is None:
        return "preview"
    return "local"


def _build_stage_decision(
    *,
    stage_id: str,
    base_process: str,
    model_key: str,
    stage_params: Mapping[str, Any],
    workflow_model_id: str | None,
    mode: str | None,
    eff_target_kind: str,
    require_installed: bool,
    container_root: Path | str | None,
    weights_root: Path | str | None,
    target_availability: Callable[[str, list[str]], tuple[bool, list[str]]] | Mapping[str, Any] | None,
) -> dict[str, Any]:
    effective_variant, effective_options = _resolve_stage_variant_and_options(
        model_key, stage_params, mode=mode
    )
    postprocessor_roles = _resolve_postprocessor_roles(workflow_model_id, stage_params)
    ref_image = (
        "fold-cp.sif"
        if (model_key == "boltz2" and effective_variant == "fold_cp")
        else MODEL_REFERENCE_IMAGES[model_key]
    )

    # 1. Explicit opt-out always wins, independent of target inventory
    opt_out = _explicit_opt_out_reasons(model_key, stage_params)
    if opt_out:
        return {
            "stage_id": stage_id,
            "model_key": model_key,
            "effective_variant": effective_variant,
            "backend": "pytorch",
            "eligibility_status": "disabled",
            "effective_options": effective_options,
            "weight_keys": [],
            "common_asset_roles": [],
            "image_role": ref_image,
            "postprocessor_roles": postprocessor_roles,
            "reason": opt_out,
        }

    # 2. Pure model science / feature eligibility (never consults filesystem)
    sci_reasons: list[str] = []
    if base_process == "OpenDDEDesignBackbone":
        sci_reasons.append("opendde_backbone_design_requires_opendde_sif")
    else:
        sci_reasons = colabfold_cuda_fallback_reasons(model_key, stage_params, mode=mode)
    if sci_reasons:
        return {
            "stage_id": stage_id,
            "model_key": model_key,
            "effective_variant": effective_variant,
            "backend": "pytorch",
            "eligibility_status": "not_supported",
            "effective_options": effective_options,
            "weight_keys": [],
            "common_asset_roles": [],
            "image_role": ref_image,
            "postprocessor_roles": postprocessor_roles,
            "reason": sci_reasons,
        }

    req_weight_keys = colabfold_cuda_required_weight_keys(model_key, stage_params)
    common_assets = list(MODEL_COMMON_ASSETS.get(model_key, ()))

    # 3. Target placement & availability (target resolver supplies availability, never non-target disk)
    if eff_target_kind == "preview" and target_availability is None:
        return {
            "stage_id": stage_id,
            "model_key": model_key,
            "effective_variant": effective_variant,
            "backend": "colabfold_cuda",
            "eligibility_status": "not_yet_placed",
            "effective_options": effective_options,
            "weight_keys": req_weight_keys,
            "common_asset_roles": common_assets,
            "image_role": COLABFOLD_CUDA_SIF_NAME,
            "postprocessor_roles": postprocessor_roles,
            "reason": [],
        }

    if eff_target_kind == "remote" and target_availability is None:
        return {
            "stage_id": stage_id,
            "model_key": model_key,
            "effective_variant": effective_variant,
            "backend": "colabfold_cuda",
            "eligibility_status": "supported",
            "effective_options": effective_options,
            "weight_keys": req_weight_keys,
            "common_asset_roles": common_assets,
            "image_role": COLABFOLD_CUDA_SIF_NAME,
            "postprocessor_roles": postprocessor_roles,
            "reason": [],
        }

    should_check_availability = bool(require_installed) or (target_availability is not None)
    if should_check_availability:
        avail_ok, missing = _check_target_availability(
            req_weight_keys,
            container_root=container_root,
            weights_root=weights_root,
            target_availability=target_availability,
        )
        if not avail_ok:
            return {
                "stage_id": stage_id,
                "model_key": model_key,
                "effective_variant": effective_variant,
                "backend": "pytorch",
                "eligibility_status": "supported_but_absent",
                "effective_options": effective_options,
                "weight_keys": [],
                "common_asset_roles": [],
                "image_role": ref_image,
                "postprocessor_roles": postprocessor_roles,
                "reason": missing,
            }

    return {
        "stage_id": stage_id,
        "model_key": model_key,
        "effective_variant": effective_variant,
        "backend": "colabfold_cuda",
        "eligibility_status": "supported",
        "effective_options": effective_options,
        "weight_keys": req_weight_keys,
        "common_asset_roles": common_assets,
        "image_role": COLABFOLD_CUDA_SIF_NAME,
        "postprocessor_roles": postprocessor_roles,
        "reason": [],
    }


def resolve_workflow_colabfold_cuda_flags(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
    container_root: Path | str | None = None,
    weights_root: Path | str | None = None,
    require_installed: bool = True,
    target_kind: str | None = None,
    target_id: str | None = None,
    target_availability: Callable[[str, list[str]], tuple[bool, list[str]]] | Mapping[str, Any] | None = None,
    stage_overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate colabfold_cuda eligibility per stage occurrence in a workflow.

    Returns a structured dict:
      - ``active_models``: ordered list of scoped models whose stage occurrences all route to colabfold_cuda
      - ``eligible_models``: ordered list of all scoped models invoked by this workflow
      - ``fallback_reasons_by_model``: ``{model_key: reasons}`` for any model with a non-active stage
      - ``params_updates``: per-model ``use_colabfold_cuda_<m>`` flags, ``use_colabfold_cuda``
        when all models qualify or when globally opted out, plus
        ``colabfold_cuda_container_path`` and ``colabfold_cuda_weights`` whenever at least
        one stage is active on a local/bound target.
      - ``stage_decisions``: ordered mapping ``stage_id -> StageDecision`` with
        ``stage_id``, ``model_key``, ``effective_variant``, ``backend``,
        ``eligibility_status``, ``effective_options``, ``weight_keys``,
        ``common_asset_roles``, ``image_role``, ``postprocessor_roles``, ``reason``.
      - ``placement``: ``{target_kind, target_id, provisional, availability_checked}``.

    Never adds an admission or refusal gate.
    """
    p = params if isinstance(params, Mapping) else {}
    eff_target_id = str(target_id).strip() if target_id is not None and str(target_id).strip() else None
    eff_target_kind = _resolve_target_kind(
        target_kind=target_kind,
        target_id=eff_target_id,
        require_installed=require_installed,
        target_availability=target_availability,
    )
    availability_checked = (
        target_availability is not None
        or (eff_target_kind == "local" and bool(require_installed))
    )

    stages = resolve_workflow_cf_stages(model_id, p, mode=mode, stage_overrides=stage_overrides)
    stage_decisions: dict[str, dict[str, Any]] = {}
    eligible_models: list[str] = []
    decisions_by_model: dict[str, list[dict[str, Any]]] = {}

    for st in stages:
        sid = st["stage_id"]
        mk = st["model_key"]
        if mk not in eligible_models:
            eligible_models.append(mk)
        dec = _build_stage_decision(
            stage_id=sid,
            base_process=st["base_process"],
            model_key=mk,
            stage_params=st["stage_params"],
            workflow_model_id=model_id,
            mode=mode,
            eff_target_kind=eff_target_kind,
            require_installed=require_installed,
            container_root=container_root,
            weights_root=weights_root,
            target_availability=target_availability,
        )
        stage_decisions[sid] = dec
        decisions_by_model.setdefault(mk, []).append(dec)

    active_models: list[str] = []
    fallback_reasons_by_model: dict[str, list[str]] = {}
    params_updates: dict[str, Any] = {}
    any_stage_cf = any(d["backend"] == "colabfold_cuda" for d in stage_decisions.values())

    for m in eligible_models:
        model_decs = decisions_by_model.get(m, [])
        # Never union incompatible stage choices into a blanket model-level True.
        all_cf = bool(model_decs) and all(d["backend"] == "colabfold_cuda" for d in model_decs)
        flag_key = COLABFOLD_CUDA_MODEL_FLAG_KEYS[m]
        params_updates[flag_key] = bool(all_cf)
        if all_cf:
            active_models.append(m)
        else:
            combined_reasons: list[str] = []
            for d in model_decs:
                for r in d["reason"]:
                    if r not in combined_reasons:
                        combined_reasons.append(r)
            fallback_reasons_by_model[m] = combined_reasons

    explicit_global_opt_out = (
        str(p.get("runtime_backend") or "").strip().lower() == "pytorch"
        or _parse_optional_bool(p.get("use_colabfold_cuda")) is False
    )

    if eligible_models and len(active_models) == len(eligible_models):
        params_updates["use_colabfold_cuda"] = True
    elif explicit_global_opt_out and not any_stage_cf:
        params_updates["use_colabfold_cuda"] = False

    if any_stage_cf:
        # Never inject controller local disk paths for remote or provisional preview placement
        # unless explicitly supplied in params or target_availability.
        if isinstance(target_availability, Mapping):
            t_sif = target_availability.get("container_path")
            if _is_nonempty(t_sif):
                params_updates["colabfold_cuda_container_path"] = str(t_sif)
            t_w = target_availability.get("weights_root")
            if _is_nonempty(t_w):
                wb = Path(str(t_w))
                params_updates["colabfold_cuda_weights"] = str(wb if wb.name == "colabfold_cuda" else (wb / "colabfold_cuda"))
        elif eff_target_kind == "local":
            sif = resolve_colabfold_cuda_container(container_root)
            if sif is not None:
                params_updates["colabfold_cuda_container_path"] = str(sif)
            elif _is_nonempty(p.get("colabfold_cuda_container_path")):
                params_updates["colabfold_cuda_container_path"] = str(p["colabfold_cuda_container_path"])

            if weights_root is not None:
                w_base = Path(weights_root)
                cf_weights = w_base if w_base.name == "colabfold_cuda" else (w_base / "colabfold_cuda")
                params_updates["colabfold_cuda_weights"] = str(cf_weights)
            elif _is_nonempty(p.get("colabfold_cuda_weights")):
                params_updates["colabfold_cuda_weights"] = str(p["colabfold_cuda_weights"])
            else:
                env_weights = os.environ.get("BMS_COLABFOLD_CUDA_WEIGHTS_DIR", "").strip()
                if env_weights:
                    params_updates["colabfold_cuda_weights"] = env_weights
        else:
            if _is_nonempty(p.get("colabfold_cuda_container_path")):
                params_updates["colabfold_cuda_container_path"] = str(p["colabfold_cuda_container_path"])
            if _is_nonempty(p.get("colabfold_cuda_weights")):
                params_updates["colabfold_cuda_weights"] = str(p["colabfold_cuda_weights"])

    return {
        "active_models": active_models,
        "eligible_models": eligible_models,
        "fallback_reasons_by_model": fallback_reasons_by_model,
        "params_updates": params_updates,
        "stage_decisions": stage_decisions,
        "placement": {
            "target_kind": eff_target_kind,
            "target_id": eff_target_id,
            "provisional": eff_target_kind == "preview",
            "availability_checked": availability_checked,
        },
    }


def _has_bioemu2_scientific_context(params: Mapping[str, Any]) -> bool:
    if isinstance(params.get("cm_request"), Mapping) or _is_nonempty(params.get("cm_request_path")):
        return True
    if isinstance(params.get("bioemu2"), Mapping):
        return True
    return any(k in params for k in (_BIOEMU2_SETTING_KEYS | _BIOEMU2_POLICY_EXTRA_KEYS))


def resolve_stage_colabfold_cuda_decision(
    stage_id: str,
    params: Mapping[str, Any] | None = None,
    *,
    base_process: str | None = None,
    mode: str | None = None,
    stage_decisions: Mapping[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Read one stage's authoritative colabfold_cuda decision without probing controller disk.

    Lookup order:
    1. Explicit ``stage_decisions`` argument (exact ``stage_id``, companion prep stage, or ``base_process``).
    2. Explicit ``params['colabfold_cuda_stage_decisions']`` mapping.
    3. Active ``scoped_stage_decisions(...)`` ContextVar from the enclosing compilation.
    4. Pure metadata fallback from ``params`` flags + model-science predicates (zero disk I/O).
    """
    p = params if isinstance(params, Mapping) else {}
    raw_base = base_process or str(stage_id).split(":", 1)[0]
    model_key = PROCESS_TO_CF_MODEL.get(raw_base)
    if model_key is None:
        return None

    lookup_keys = [stage_id]
    companion = PREP_PROCESS_TO_STAGE_ID.get(raw_base)
    if companion:
        if ":" in stage_id:
            suffix = stage_id.split(":", 1)[1]
            lookup_keys.append(f"{companion}:{suffix}")
        lookup_keys.append(companion)
    if raw_base != stage_id:
        lookup_keys.append(raw_base)

    for source in (
        stage_decisions,
        p.get("colabfold_cuda_stage_decisions") if isinstance(p.get("colabfold_cuda_stage_decisions"), Mapping) else None,
        get_scoped_stage_decisions(),
    ):
        if isinstance(source, Mapping):
            for key in lookup_keys:
                found = source.get(key)
                if isinstance(found, Mapping):
                    return dict(found)

    # Standalone metadata reader path: honor projected CF flags in params without disk probes
    # and without turning CF on when params did not enable it.
    if not is_colabfold_cuda_enabled_for(model_key, p):
        variant, eff_opts = _resolve_stage_variant_and_options(model_key, p, mode=mode)
        ref_img = (
            "fold-cp.sif"
            if (model_key == "boltz2" and variant == "fold_cp")
            else MODEL_REFERENCE_IMAGES[model_key]
        )
        return {
            "stage_id": stage_id,
            "model_key": model_key,
            "effective_variant": variant,
            "backend": "pytorch",
            "eligibility_status": "disabled",
            "effective_options": eff_opts,
            "weight_keys": [],
            "common_asset_roles": [],
            "image_role": ref_img,
            "postprocessor_roles": _resolve_postprocessor_roles(None, p),
            "reason": [f"colabfold_cuda_not_enabled:{model_key}"],
        }

    # For BioEmu2 bare-flag dependency closure probes (e.g. {'use_colabfold_cuda': True} with no
    # BioEmu2 scientific context), honor the explicit flag directly rather than synthesizing defaults.
    if model_key == "bioemu2" and not _has_bioemu2_scientific_context(p):
        return {
            "stage_id": stage_id,
            "model_key": "bioemu2",
            "effective_variant": BIOEMU2_MODEL_ID,
            "backend": "colabfold_cuda",
            "eligibility_status": "supported",
            "effective_options": {"checkpoint": BIOEMU2_MODEL_ID},
            "weight_keys": ["bioemu2"],
            "common_asset_roles": list(MODEL_COMMON_ASSETS["bioemu2"]),
            "image_role": COLABFOLD_CUDA_SIF_NAME,
            "postprocessor_roles": _resolve_postprocessor_roles(None, p),
            "reason": [],
        }

    return _build_stage_decision(
        stage_id=stage_id,
        base_process=raw_base,
        model_key=model_key,
        stage_params=p,
        workflow_model_id=None,
        mode=mode,
        eff_target_kind="remote",
        require_installed=False,
        container_root=None,
        weights_root=None,
        target_availability=None,
    )


def estimate_mg_shm_bytes(sequence_length: int, n_samples: int = 5, gpu_count: int = 1) -> int:
    """Estimate /dev/shm bytes needed by colabfold-cuda mg::hostSlots() (af3/src/multigpu.cuh:208-228).

    Advisory estimate only (never a refusal gate): ~3 * N^2 * 4 * samples bytes.
    """
    if gpu_count <= 1:
        return 0
    n = max(1, int(sequence_length or 0))
    s = max(1, int(n_samples or 1))
    return int(3 * n * n * 4 * s)
