"""Authoritative runtime routing policy for untouched sokrypton/colabfold-cuda.

Decides whether an active BMS job (across the 6 scoped models: Protenix v2,
Boltz-2 structure, ESMFold2/2.1, BioEmu2, RFD4-Proteina, OpenDDE v2) uses the
colabfold_cuda.sif fast path or automatically falls back to the pinned PyTorch
SIF. Never adds admission/refusal gates; unsupported features route cleanly to
the existing PyTorch runtime.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from services.sharded_gpu_policy import resolve_requested_gpu_count

COLABFOLD_CUDA_UPSTREAM_REPO = "https://github.com/sokrypton/colabfold-cuda"
COLABFOLD_CUDA_COMMIT = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
COLABFOLD_CUDA_CPP_COMMIT = "f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23"
COLABFOLD_CUDA_PATCH_SET_SHA256 = "b0beef8af34d9975c4a3e6e8da8036f9febaaedebb7a7103df5ded7f21fbb150"
COLABFOLD_CUDA_SIF_NAME = "colabfold_cuda.sif"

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

SCOPED_MODELS = frozenset({
    "protenix",
    "boltz2",
    "boltz",
    "esmfold2",
    "bioemu2",
    "rfd4_proteina",
    "opendde",
})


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


def resolve_workflow_cf_models(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
) -> list[str]:
    """Return ordered, deduplicated scoped colabfold_cuda model keys invoked by a BMS workflow."""
    p = params if isinstance(params, Mapping) else {}
    mid = str(model_id or "").strip().lower()
    mode_norm = str(mode or p.get("mode") or "").strip().lower()

    if mid in SCOPED_MODELS:
        return ["boltz2" if mid == "boltz" else mid]
    if mid == "binder_blind_pose":
        return ["esmfold2"]

    if mid in ("structure_prediction", "complex_prediction"):
        return _resolve_structure_pred_models(p, default_boltz=True)

    if mid == "conformational_mapping":
        cm_model = _resolve_cm_cf_model(p)
        return [cm_model] if cm_model else []

    if mid == "antibody_child":
        val = _resolve_antibody_validator_model(p)
        return [val] if val else []

    if mid in ("antibody_denovo", "template_antibody_denovo"):
        if mode_norm in ("maturation_child", "generator_backbone_refine"):
            return []
        if mode_norm == "nanobody_binder":
            # ("antibody_denovo", "nanobody_binder") defaults diffusion_method to boltzgen.
            nb_params = dict(p)
            nb_params.setdefault("diffusion_method", "boltzgen")
            return _resolve_protein_design_models(nb_params)
        models: list[str] = []
        # workflows/antibody_denovo.nf:2952-2976 runs PredictTargetComplex (Boltz-2)
        # iff target_pdb is absent and target_protein_seq is provided.
        if not _is_nonempty(p.get("target_pdb")) and _is_nonempty(p.get("target_protein_seq")):
            models.append("boltz2")
        # workflows/antibody_denovo.nf:2392 runs structure validation unless explicitly false.
        if _parse_optional_bool(p.get("run_structure_validation")) is not False:
            val = _resolve_antibody_validator_model(p)
            if val and val not in models:
                models.append(val)
        return models

    if mid == "protein_design":
        return _resolve_protein_design_models(p)

    if mid in ("region_redesign", "protein_local_redesign"):
        return _resolve_region_redesign_models(p)

    if mid == "protein_modification_experimental":
        if mode_norm == "region_redesign":
            return _resolve_region_redesign_models(p)
        if mode_norm == "de_novo_design":
            gen = str(p.get("generator") or p.get("pcad_backend") or "rfd4_proteina").strip().lower()
            # workflows/rfd4_proteina.nf is selected for rfd4_proteina; disco, laproteina,
            # complexa, and opendde_co (backbone design) are not colabfold_cuda fast-path models.
            return ["rfd4_proteina"] if gen == "rfd4_proteina" else []
        # Mode omitted: infer from explicit region_redesign or de_novo_design params if present.
        if any(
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
            return _resolve_region_redesign_models(p)
        if _is_nonempty(p.get("generator")) or _is_nonempty(p.get("pcad_backend")):
            gen = str(p.get("generator") or p.get("pcad_backend") or "").strip().lower()
            return ["rfd4_proteina"] if gen == "rfd4_proteina" else []
        return []

    return []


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
    if str(p.get("runtime_backend") or "").strip().lower() == "pytorch":
        return ["explicit_pytorch_backend_requested"]
    per_model_flag = _parse_optional_bool(p.get(COLABFOLD_CUDA_MODEL_FLAG_KEYS[eff]))
    if per_model_flag is False:
        return [f"explicit_colabfold_cuda_disabled:{eff}"]
    if per_model_flag is None and _parse_optional_bool(p.get("use_colabfold_cuda")) is False:
        return ["explicit_colabfold_cuda_disabled"]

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
        cm_req = _load_cm_request(p)
        bio_cfg = cm_req.get("bioemu2") if isinstance(cm_req.get("bioemu2"), Mapping) else p
        sampling_kind = str(bio_cfg.get("mode") or bio_cfg.get("sampling_kind") or "").strip().lower()
        sampler_preset = str(bio_cfg.get("sampler_preset") or "default").strip().lower()
        if sampling_kind == "propagation" and sampler_preset not in ("", "default", "edm"):
            reasons.append(f"bioemu2_steered_propagation_requires_pytorch:{sampler_preset}")
        phys = str(bio_cfg.get("physicality_filter_mode") or "none").strip().lower()
        if phys not in ("", "none", "no_filter", "off", "disabled"):
            reasons.append(f"bioemu2_physicality_filter_requires_pytorch:{phys}")
        if _is_nonempty(bio_cfg.get("resume_from_checkpoint")) or _is_nonempty(bio_cfg.get("rng_resume_state")):
            reasons.append("bioemu2_partial_rng_resume_requires_pytorch")
        return reasons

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
        variant = str(
            p.get("esmfold2_validation_variant")
            or p.get("esmf_model_variant")
            or p.get("model_variant")
            or "fast"
        ).strip().lower()
        if variant in ("full", "ef2.1", "biohub/esmfold2.1"):
            return ["esmc", "esmfold2_1"]
        return ["esmc", "esmfold2_1_fast"]
    return []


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


def should_use_colabfold_cuda(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
    container_root: Path | str | None = None,
    weights_root: Path | str | None = None,
    require_installed: bool = True,
) -> tuple[bool, list[str]]:
    """Return (use_cf_cuda, reasons). If False, reasons lists every fallback/missing-asset cause."""
    reasons = colabfold_cuda_fallback_reasons(model_id, params, mode=mode)
    if reasons:
        return False, reasons
    if not require_installed:
        return True, []
    sif = resolve_colabfold_cuda_container(container_root)
    if sif is None:
        reasons.append("colabfold_cuda_sif_not_installed")
    keys = colabfold_cuda_required_weight_keys(model_id, params)
    w_ok, w_missing = colabfold_cuda_weights_ready(weights_root, keys)
    if not w_ok:
        reasons.extend(w_missing)
    return (len(reasons) == 0), reasons


def resolve_workflow_colabfold_cuda_flags(
    model_id: str | None,
    params: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
    container_root: Path | str | None = None,
    weights_root: Path | str | None = None,
    require_installed: bool = True,
) -> dict[str, Any]:
    """Evaluate colabfold_cuda eligibility independently per scoped model in a workflow.

    Returns a structured dict:
      - ``active_models``: ordered list of scoped models routed to colabfold_cuda
      - ``eligible_models``: ordered list of all scoped models invoked by this workflow
      - ``fallback_reasons_by_model``: ``{model_key: reasons}`` for any non-active model
      - ``params_updates``: per-model ``use_colabfold_cuda_<m>`` flags, ``use_colabfold_cuda``
        when all models qualify or when globally opted out, plus
        ``colabfold_cuda_container_path`` and ``colabfold_cuda_weights`` whenever at least
        one model is active.

    Never adds an admission or refusal gate.
    """
    p = params if isinstance(params, Mapping) else {}
    eligible_models = resolve_workflow_cf_models(model_id, p, mode=mode)
    active_models: list[str] = []
    fallback_reasons_by_model: dict[str, list[str]] = {}
    params_updates: dict[str, Any] = {}

    for m in eligible_models:
        use_cf, reasons = should_use_colabfold_cuda(
            m,
            p,
            mode=mode,
            container_root=container_root,
            weights_root=weights_root,
            require_installed=require_installed,
        )
        flag_key = COLABFOLD_CUDA_MODEL_FLAG_KEYS[m]
        params_updates[flag_key] = bool(use_cf)
        if use_cf:
            active_models.append(m)
        else:
            fallback_reasons_by_model[m] = list(reasons)

    explicit_global_opt_out = (
        str(p.get("runtime_backend") or "").strip().lower() == "pytorch"
        or _parse_optional_bool(p.get("use_colabfold_cuda")) is False
    )

    if eligible_models and len(active_models) == len(eligible_models):
        params_updates["use_colabfold_cuda"] = True
    elif explicit_global_opt_out and not active_models:
        params_updates["use_colabfold_cuda"] = False

    if active_models:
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

    return {
        "active_models": active_models,
        "eligible_models": eligible_models,
        "fallback_reasons_by_model": fallback_reasons_by_model,
        "params_updates": params_updates,
    }


def estimate_mg_shm_bytes(sequence_length: int, n_samples: int = 5, gpu_count: int = 1) -> int:
    """Estimate /dev/shm bytes needed by colabfold-cuda mg::hostSlots() (af3/src/multigpu.cuh:208-228).

    Advisory estimate only (never a refusal gate): ~3 * N^2 * 4 * samples bytes.
    """
    if gpu_count <= 1:
        return 0
    n = max(1, int(sequence_length or 0))
    s = max(1, int(n_samples or 1))
    return int(3 * n * n * 4 * s)
