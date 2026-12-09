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
COLABFOLD_CUDA_COMMIT = "90e9d96421f9a1f404b6d632426c96536f898285"
COLABFOLD_CUDA_CPP_COMMIT = "0356327bb18325f7c4403c9d7d4f65bb9b63bbb0"
COLABFOLD_CUDA_SIF_NAME = "colabfold_cuda.sif"

# Dialect identifiers for strict scientific output consumers
DIALECT_AF3 = "colabfold_cuda_af3_v1"
DIALECT_BOLTZ2 = "colabfold_cuda_boltz2_v1"
DIALECT_EF2 = "colabfold_cuda_ef2_v1"
DIALECT_BIOEMU2 = "colabfold_cuda_bioemu2_v1"
DIALECT_RFD4P = "colabfold_cuda_rfd4p_v1"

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
        if pm in ("protenix", "esmfold2", "opendde"):
            return pm
        return None
    if mid == "conformational_mapping":
        cm_req = _load_cm_request(p)
        if cm_req:
            engine = str(cm_req.get("engine") or cm_req.get("backend") or cm_req.get("method") or "").strip().lower()
            if "bioemu" in engine or isinstance(cm_req.get("bioemu2"), Mapping):
                return "bioemu2"
            if "opendde" in engine or isinstance(cm_req.get("opendde"), Mapping):
                return "opendde"
            if "protenix" in engine or isinstance(cm_req.get("protenix"), Mapping):
                return "protenix"
        return None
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

    # Explicit opt-out override (for debugging / explicit PyTorch selection)
    if str(p.get("runtime_backend") or "").strip().lower() == "pytorch":
        return ["explicit_pytorch_backend_requested"]
    if p.get("use_colabfold_cuda") is False:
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
        cp_size = resolve_requested_gpu_count(model_id, p)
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
        if mode_norm in ("evaluate", "preview_settings"):
            reasons.append(f"rfd4p_mode_requires_pytorch:{mode_norm}")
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
        if oracle_family == "of3":
            reasons.append("rfd4p_official_of3_oracle_requires_pytorch")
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
        variant = str(p.get("model_variant") or p.get("esmf_model_variant") or "fast").strip().lower()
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


def estimate_mg_shm_bytes(sequence_length: int, n_samples: int = 5, gpu_count: int = 1) -> int:
    """Estimate /dev/shm bytes needed by colabfold-cuda mg::hostSlots() (af3/src/multigpu.cuh:208-228).

    Advisory estimate only (never a refusal gate): ~3 * N^2 * 4 * samples bytes.
    """
    if gpu_count <= 1:
        return 0
    n = max(1, int(sequence_length or 0))
    s = max(1, int(n_samples or 1))
    return int(3 * n * n * 4 * s)
