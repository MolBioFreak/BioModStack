"""Unit and async DB tests for Workstream 5 (R17, R18, R19 / C11):
- Complete calibrated VRAM_PROFILES across all core folding, CM, de novo design,
  and de novo binder models (zero fallback to 'default').
- Complete COLABFOLD_CUDA_VRAM_PROFILES resolution for single- and multi-validator
  wrapper/binder/redesign/blind-pose workflows (with conservative PyTorch fallback
  on partial/mixed fallback predicates).
- Complete model_id/mode normalization for both estimate_vram and scheduler
  reservation profile lookup.
- Complete SCHEDULER_RESERVATION_PROFILES & remote live-VRAM packing simulation
  via _reserve_remote_capacity / _remote_owner_settled_for_live_packing while
  strictly preserving cold-start, unattributed, gpu_floor_mb, nanopore, and
  notebook-reserve guards.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import model_registry
from database import Base, ExecutionTarget, Job
from services.colabfold_cuda_policy import WEIGHT_MARKERS
import services.gpu_orchestrator as scheduler
from services.gpu_orchestrator import (
    COLABFOLD_CUDA_VRAM_PROFILES,
    JobInfo,
    SCHEDULER_RESERVATION_PROFILES,
    VRAM_PROFILES,
    _effective_job_model_type,
    _normalize_model_for_vram,
    _normalize_scheduler_model_type,
    _pending_job_reservation_mb,
    _remote_owner_settled_for_live_packing,
    _reserve_remote_capacity,
    _resolve_colabfold_cuda_vram_model,
    _running_job_reservation_mb,
    _scheduler_profile,
    estimate_vram,
)
from services.remote_execution import targets


def _install_fake_cf_assets(tmp_path: Path, weight_keys: list[str] | None = None) -> tuple[Path, Path]:
    containers = tmp_path / "containers"
    weights = tmp_path / "weights"
    containers.mkdir(parents=True, exist_ok=True)
    weights.mkdir(parents=True, exist_ok=True)
    (containers / "colabfold_cuda.sif").write_bytes(b"sif")
    keys = list(WEIGHT_MARKERS.keys()) if weight_keys is None else list(weight_keys)
    cf_root = weights / "colabfold_cuda"
    for key in keys:
        for rel in WEIGHT_MARKERS[key]:
            marker = cf_root / rel
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("ok", encoding="utf-8")
    return containers, weights


# ---------------------------------------------------------------------------
# R17 & R19: Exhaustive core-model VRAM & reservation matrix (zero 'default')
# ---------------------------------------------------------------------------


CORE_DIRECT_GPU_MODELS: dict[str, dict[str, int]] = {
    # Folding & conformational mapping
    "protenix": {"base": 10500, "scale": 84},
    "protenix_esm": {"base": 11800, "scale": 88},
    "protenix_mini_esm": {"base": 10800, "scale": 76},
    "boltz": {"base": 5000, "scale": 20},
    "boltz2": {"base": 5000, "scale": 20},
    "boltz_batch": {"base": 6000, "scale": 25},
    "boltz_cp_experimental": {"base": 6000, "scale": 25},
    "opendde": {"base": 11500, "scale": 85},
    "esmfold2": {"base": 8000, "scale": 50},
    "bioemu2": {"base": 7500, "scale": 35},
    "confornets": {"base": 6500, "scale": 30},
    # De novo design & sequence design
    "rfd4_proteina": {"base": 12000, "scale": 45},
    "disco": {"base": 10000, "scale": 40},
    "laproteina": {"base": 10000, "scale": 40},
    "complexa": {"base": 12000, "scale": 45},
    "caliby": {"base": 4500, "scale": 18},
    "caliby_binder": {"base": 4500, "scale": 18},
    "caliby_experimental": {"base": 4500, "scale": 18},
    "ligandmpnn": {"base": 2500, "scale": 8},
    "proteinmpnn": {"base": 2000, "scale": 5},
    "mpnn": {"base": 2000, "scale": 5},
    "protonpottsmpnn": {"base": 2000, "scale": 5},
    "fampnn": {"base": 3000, "scale": 10},
    "fampnn_child": {"base": 3000, "scale": 10},
    # De novo binders, antibody & redesign pipelines
    "boltzgen": {"base": 5000, "scale": 20},
    "boltzgen_child": {"base": 5000, "scale": 20},
    "bindcraft2": {"base": 11000, "scale": 55},
    "ppiflow": {"base": 18500, "scale": 25},
    "binder_refinement": {"base": 18500, "scale": 25},
    "maturation_child": {"base": 18500, "scale": 25},
    "rfantibody": {"base": 6000, "scale": 25},
    "rfantibody_child": {"base": 6000, "scale": 25},
    "antibody_child": {"base": 6000, "scale": 25},
    "antibody_denovo": {"base": 6500, "scale": 25},
    "protein_design": {"base": 6500, "scale": 25},
    "region_redesign": {"base": 6500, "scale": 25},
    "binder_blind_pose": {"base": 8000, "scale": 50},
    # Scientific analysis
    "pytorch_frustratometer": {"base": 600, "scale": 12},
}


def test_c11_exhaustive_core_models_never_hit_default_and_have_reservation_profiles(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")
    # Poison 'default' to mathematically prove zero core models fall through.
    monkeypatch.setitem(VRAM_PROFILES, "default", {"base": 999999, "scale": 999})

    # 1. Verify every direct core GPU model has exact calibrated VRAM + reservation profile.
    for model_id, expected in CORE_DIRECT_GPU_MODELS.items():
        assert model_id in VRAM_PROFILES, f"{model_id} missing from VRAM_PROFILES"
        assert VRAM_PROFILES[model_id] == expected, model_id
        assert model_id in SCHEDULER_RESERVATION_PROFILES, (
            f"{model_id} missing from SCHEDULER_RESERVATION_PROFILES"
        )
        assert _scheduler_profile(model_id) == SCHEDULER_RESERVATION_PROFILES[model_id]

        params: dict[str, Any] = {"runtime_backend": "pytorch"}
        if model_id == "protonpottsmpnn":
            # Default CPU fast path still returns 0; CUDA path uses calibrated profile.
            assert estimate_vram("protonpottsmpnn", 300, {}) == 0
            params["protonpottsmpnn_device"] = "cuda"
        if model_id == "boltz_cp_experimental":
            params["bcp_size_cp"] = 1

        est = estimate_vram(model_id, 400, params)
        expected_est = int(expected["base"] + expected["scale"] * 16)
        assert est == expected_est, f"{model_id}: got {est}, expected {expected_est}"
        assert est < 500000, f"{model_id} hit poisoned default!"

    # 2. Cross-check against ALL registered models in ModelRegistry (all 29 models).
    registered = list(model_registry.ModelRegistry()._models.values())
    assert len(registered) >= 29
    for model_def in registered:
        mid = model_def.id
        if mid in {"family_msa_protein", "family_msa_nucleic"}:
            assert estimate_vram(mid, 500, {}) == 0
            continue
        if mid == "molecular_dynamics":
            continue  # Uses md_root_vram_estimate separately.
        if mid == "nanopore":
            assert mid in VRAM_PROFILES
            assert estimate_vram(mid, 500, {}) == 12288
            continue

        modes = [md.id for md in (model_def.modes or [])] or [None]
        for mode in modes:
            params = {"runtime_backend": "pytorch"}
            if mid == "protonpottsmpnn":
                params["protonpottsmpnn_device"] = "cuda"
            if mid == "boltz_cp_experimental":
                params["bcp_size_cp"] = 1
            norm_vram = _normalize_model_for_vram(mid, params, mode=mode)
            norm_sched = _normalize_scheduler_model_type(mid, params, mode=mode)
            assert norm_vram in VRAM_PROFILES and norm_vram != "default", (mid, mode, norm_vram)
            assert norm_sched in SCHEDULER_RESERVATION_PROFILES, (mid, mode, norm_sched)
            est = estimate_vram(mid, 400, params, mode=mode)
            assert 0 < est < 500000, (mid, mode, est)


def test_r19_wrapper_and_mode_normalization_matrix(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")
    monkeypatch.setitem(VRAM_PROFILES, "default", {"base": 999999, "scale": 999})

    cm_req_file = tmp_path / "cm_req.json"
    cm_req_file.write_text(json.dumps({"backend": "opendde_v2_ensemble"}), encoding="utf-8")

    cases: list[tuple[str, str | None, dict[str, Any], str]] = [
        # protein_modification_experimental
        ("protein_modification_experimental", "region_redesign", {}, "region_redesign"),
        ("protein_modification_experimental", None, {"mode": "region_redesign"}, "region_redesign"),
        ("protein_modification_experimental", None, {"plr_structure_validators": "boltz2"}, "region_redesign"),
        ("protein_local_redesign", None, {}, "region_redesign"),
        ("protein_modification_experimental", "de_novo_design", {}, "disco"),
        ("protein_modification_experimental", "de_novo_design", {"pcad_backend": "disco"}, "disco"),
        ("protein_modification_experimental", "de_novo_design", {"pcad_backend": "laproteina"}, "laproteina"),
        ("protein_modification_experimental", "de_novo_design", {"pcad_backend": "rfd4_proteina"}, "rfd4_proteina"),
        ("protein_modification_experimental", "de_novo_design", {"backend": "laproteina"}, "laproteina"),
        ("protein_modification_experimental", "de_novo_design", {"de_novo_backend": "rfd4_proteina"}, "rfd4_proteina"),
        ("protein_modification_experimental", "de_novo_design", {"generator": "complexa"}, "complexa"),
        ("protein_modification_experimental", "de_novo_design", {"generator": "opendde_co"}, "opendde"),
        # esmfold2 blind_pose
        ("esmfold2", "blind_pose", {}, "binder_blind_pose"),
        ("esmfold2", None, {"mode": "blind_pose"}, "binder_blind_pose"),
        ("esmfold2", "predict", {}, "esmfold2"),
        # template_antibody_denovo & maturation_child
        ("template_antibody_denovo", "antibody_denovo_pipeline", {}, "antibody_denovo"),
        ("template_antibody_denovo", "default", {}, "antibody_denovo"),
        ("template_antibody_denovo", "maturation_child", {}, "maturation_child"),
        ("antibody_denovo", "maturation_child", {}, "maturation_child"),
        # conformational_mapping engines
        ("conformational_mapping", "map", {"cm_request": {"backend": "confornets"}}, "confornets"),
        ("conformational_mapping", "map", {"cm_request": {"backend": "bioemu2_ensemble"}}, "bioemu2"),
        ("conformational_mapping", "map", {"cm_request": {"backend": "opendde_v2_ensemble"}}, "opendde"),
        ("conformational_mapping", "map", {"cm_request": {"backend": "protenix_v2_ensemble"}}, "protenix"),
        ("conformational_mapping", "map", {"cm_request_path": str(cm_req_file)}, "opendde"),
        ("conformational_mapping", "map", {"cm_backend": "bioemu2"}, "bioemu2"),
        ("conformational_mapping", "map", {}, "confornets"),
        # structure_prediction / complex_prediction
        ("structure_prediction", None, {}, "boltz2"),
        ("structure_prediction", None, {"pred_method": "protenix"}, "protenix"),
        ("structure_prediction", None, {"pred_method": "opendde"}, "opendde"),
        ("structure_prediction", None, {"pred_method": "esmfold2"}, "esmfold2"),
        ("structure_prediction", None, {"pred_method": "boltz_protenix"}, "protenix"),
        ("complex_prediction", None, {"pred_method": "fold_cp"}, "boltz_cp_experimental"),
    ]

    for model_id, mode, params, expected_key in cases:
        norm_sched = _normalize_scheduler_model_type(model_id, params, mode=mode)
        assert norm_sched == expected_key, (model_id, mode, params, norm_sched, expected_key)
        assert _scheduler_profile(model_id, params, mode=mode) == SCHEDULER_RESERVATION_PROFILES[expected_key]
        job_ns = SimpleNamespace(model_id=model_id, mode=mode, params=params)
        assert _effective_job_model_type(job_ns) == expected_key

        pt_params = {**params, "runtime_backend": "pytorch"}
        if expected_key == "boltz_cp_experimental":
            pt_params["bcp_size_cp"] = 1
        est = estimate_vram(model_id, 300, pt_params, mode=mode)
        expected_vram = int(VRAM_PROFILES[expected_key]["base"] + VRAM_PROFILES[expected_key]["scale"] * 9)
        assert est == expected_vram, (model_id, mode, params, est, expected_vram)


# ---------------------------------------------------------------------------
# R17: COLABFOLD_CUDA_VRAM_PROFILES resolution for single & multi-validator workflows
# ---------------------------------------------------------------------------


def test_r17_colabfold_cuda_vram_resolution_rfd4p_and_wrappers(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")

    # 1. rfd4_proteina uses 3500/18 on colabfold_cuda and 12000/45 on PyTorch fallback.
    assert estimate_vram("rfd4_proteina", 300, {"use_colabfold_cuda": True}) == 2850 + 178 * 9
    assert estimate_vram("rfd4_proteina", 300, {"runtime_backend": "pytorch"}) == 12000 + 45 * 9
    assert estimate_vram("rfd4_proteina", 300, {"use_colabfold_cuda": True, "guidance_w": 2.0}) == 12000 + 45 * 9
    assert estimate_vram("rfd4_proteina", 300, {"use_colabfold_cuda": True}, mode="evaluate") == 12000 + 45 * 9

    # 2. protein_modification_experimental (de_novo_design)
    assert (
        estimate_vram(
            "protein_modification_experimental",
            300,
            {"mode": "de_novo_design", "pcad_backend": "rfd4_proteina", "use_colabfold_cuda": True},
        )
        == 2850 + 178 * 9
    )
    assert (
        estimate_vram(
            "protein_modification_experimental",
            300,
            {"mode": "de_novo_design", "de_novo_backend": "rfd4_proteina", "use_colabfold_cuda": True},
        )
        == 2850 + 178 * 9
    )
    # Non-CF de novo backends (disco/laproteina/complexa) NEVER use rfd4_proteina CF profile.
    for backend_key, backend_val in (
        ("pcad_backend", "disco"),
        ("backend", "disco"),
        ("de_novo_backend", "laproteina"),
        ("generator", "complexa"),
    ):
        est = estimate_vram(
            "protein_modification_experimental",
            300,
            {"mode": "de_novo_design", backend_key: backend_val, "use_colabfold_cuda": True},
        )
        assert est == VRAM_PROFILES[backend_val]["base"] + VRAM_PROFILES[backend_val]["scale"] * 9

    # 3. antibody_child (single validator)
    assert estimate_vram("antibody_child", 400, {"structure_validator": "boltz2", "use_colabfold_cuda": True}) == (
        COLABFOLD_CUDA_VRAM_PROFILES["boltz2"]["base"] + COLABFOLD_CUDA_VRAM_PROFILES["boltz2"]["scale"] * 16
    )
    px_cf_400_msa = estimate_vram("protenix", 400, {"use_colabfold_cuda": True})
    assert px_cf_400_msa == int(COLABFOLD_CUDA_VRAM_PROFILES["protenix"]["base"] + 3.8 * 400 + 17.5 * 400)
    assert estimate_vram("antibody_child", 400, {"structure_validator": "protenix_v2", "use_colabfold_cuda": True}) == (
        px_cf_400_msa
    )
    assert estimate_vram("antibody_child", 400, {"structure_validator": "boltz2", "runtime_backend": "pytorch"}) == (
        VRAM_PROFILES["antibody_child"]["base"] + VRAM_PROFILES["antibody_child"]["scale"] * 16
    )

    # 4. antibody_denovo & template_antibody_denovo (single & multi-validator)
    assert estimate_vram(
        "antibody_denovo", 400, {"target_pdb": "/t.pdb", "structure_validator": "boltz2", "use_colabfold_cuda": True}
    ) == COLABFOLD_CUDA_VRAM_PROFILES["boltz2"]["base"] + COLABFOLD_CUDA_VRAM_PROFILES["boltz2"]["scale"] * 16
    # target_protein_seq triggers PredictTargetComplex(boltz2) + validator(protenix_v2) -> picks max = protenix!
    assert _resolve_colabfold_cuda_vram_model(
        "antibody_denovo",
        {"target_protein_seq": "MKTLL", "structure_validator": "protenix_v2", "use_colabfold_cuda": True},
        sequence_length=400,
    ) == "protenix"
    assert estimate_vram(
        "template_antibody_denovo",
        400,
        {"target_protein_seq": "MKTLL", "structure_validator": "protenix_v2", "use_colabfold_cuda": True},
    ) == px_cf_400_msa
    # Mixed fallback (boltz_predict_affinity) conservatively returns None -> PyTorch antibody_denovo profile.
    assert _resolve_colabfold_cuda_vram_model(
        "antibody_denovo",
        {
            "target_protein_seq": "MKTLL",
            "structure_validator": "protenix_v2",
            "boltz_predict_affinity": True,
            "use_colabfold_cuda": True,
        },
        sequence_length=400,
    ) is None
    assert estimate_vram(
        "antibody_denovo",
        400,
        {
            "target_protein_seq": "MKTLL",
            "structure_validator": "protenix_v2",
            "boltz_predict_affinity": True,
            "use_colabfold_cuda": True,
        },
    ) == VRAM_PROFILES["antibody_denovo"]["base"] + VRAM_PROFILES["antibody_denovo"]["scale"] * 16

    # 5. protein_design
    assert estimate_vram("protein_design", 400, {"pred_method": "boltz", "use_colabfold_cuda": True}) == (
        COLABFOLD_CUDA_VRAM_PROFILES["boltz2"]["base"] + COLABFOLD_CUDA_VRAM_PROFILES["boltz2"]["scale"] * 16
    )
    assert estimate_vram("protein_design", 400, {"pred_method": "boltz_protenix", "use_colabfold_cuda": True}) == (
        px_cf_400_msa
    )
    assert estimate_vram("protein_design", 400, {"diffusion_method": "boltzgen", "use_colabfold_cuda": True}) == (
        VRAM_PROFILES["protein_design"]["base"] + VRAM_PROFILES["protein_design"]["scale"] * 16
    )

    # 6. region_redesign / protein_modification_experimental (multi-validator max + mixed fallback)
    assert _resolve_colabfold_cuda_vram_model(
        "protein_modification_experimental",
        {"mode": "region_redesign", "validators": ["boltz2", "protenix_v2"], "use_colabfold_cuda": True},
        sequence_length=500,
    ) == "protenix"
    assert estimate_vram(
        "protein_modification_experimental",
        500,
        {"mode": "region_redesign", "validators": ["boltz2", "protenix_v2"], "use_colabfold_cuda": True},
    ) == estimate_vram("protenix", 500, {"use_colabfold_cuda": True})
    # Calibrated wide-card profiles: at 300aa with MSA, Protenix-2 native MSA (12,190 MiB) exceeds
    # OpenDDE (11,015 MiB), while single-seq Protenix-2 (6,628 MiB) and 1500aa (OpenDDE 40,175 >
    # Protenix-2 37,750) pick opendde.
    assert _resolve_colabfold_cuda_vram_model(
        "region_redesign",
        {"validators": ["protenix_v2", "opendde_v2"], "use_colabfold_cuda": True},
        sequence_length=300,
    ) == "protenix"
    assert _resolve_colabfold_cuda_vram_model(
        "region_redesign",
        {"validators": ["protenix_v2", "opendde_v2"], "use_colabfold_cuda": True, "protenix_use_msa": False},
        sequence_length=300,
    ) == "opendde"
    assert _resolve_colabfold_cuda_vram_model(
        "region_redesign",
        {"validators": ["protenix_v2", "opendde_v2"], "use_colabfold_cuda": True},
        sequence_length=1500,
    ) == "opendde"
    # Mixed fallback in region_redesign (Boltz affinity) -> None -> PyTorch region_redesign profile.
    assert _resolve_colabfold_cuda_vram_model(
        "protein_modification_experimental",
        {
            "mode": "region_redesign",
            "validators": ["boltz2", "protenix_v2"],
            "boltz_predict_affinity": True,
            "use_colabfold_cuda": True,
        },
        sequence_length=500,
    ) is None
    assert estimate_vram(
        "protein_modification_experimental",
        500,
        {
            "mode": "region_redesign",
            "validators": ["boltz2", "protenix_v2"],
            "boltz_predict_affinity": True,
            "use_colabfold_cuda": True,
        },
    ) == VRAM_PROFILES["region_redesign"]["base"] + VRAM_PROFILES["region_redesign"]["scale"] * 25
    # Per-model explicit opt-out disables CF VRAM profile for the mixed workflow.
    assert _resolve_colabfold_cuda_vram_model(
        "region_redesign",
        {
            "validators": ["boltz2", "protenix_v2"],
            "use_colabfold_cuda_boltz2": False,
            "use_colabfold_cuda_protenix": True,
        },
        sequence_length=500,
    ) is None
    # Per-model explicit opt-in for ALL validators resolves max CF model.
    assert _resolve_colabfold_cuda_vram_model(
        "region_redesign",
        {
            "validators": ["boltz2", "protenix_v2"],
            "use_colabfold_cuda_boltz2": True,
            "use_colabfold_cuda_protenix": True,
        },
        sequence_length=500,
    ) == "protenix"

    # 7. esmfold2 (mode='blind_pose') & binder_blind_pose
    ef2_cf_400 = COLABFOLD_CUDA_VRAM_PROFILES["esmfold2"]["base"] + COLABFOLD_CUDA_VRAM_PROFILES["esmfold2"]["scale"] * 16
    ef2_pt_400 = VRAM_PROFILES["binder_blind_pose"]["base"] + VRAM_PROFILES["binder_blind_pose"]["scale"] * 16
    assert estimate_vram("esmfold2", 400, {"mode": "blind_pose", "use_colabfold_cuda": True}) == ef2_cf_400
    assert estimate_vram("esmfold2", 400, {"use_colabfold_cuda": True}, mode="blind_pose") == ef2_cf_400
    assert estimate_vram("binder_blind_pose", 400, {"use_colabfold_cuda": True}) == ef2_cf_400
    assert estimate_vram("esmfold2", 400, {"mode": "blind_pose", "runtime_backend": "pytorch"}) == ef2_pt_400
    assert estimate_vram("esmfold2", 400, {"mode": "blind_pose", "use_colabfold_cuda": True, "distogram_conditioning": "x"}) == ef2_pt_400
    assert estimate_vram("binder_blind_pose", 400, {"runtime_backend": "pytorch"}) == ef2_pt_400

    # 8. conformational_mapping (bioemu2, opendde, protenix, confornets)
    assert estimate_vram(
        "conformational_mapping", 400, {"cm_request": {"backend": "bioemu2_ensemble", "bioemu2": {"physicality_filter_mode": "off"}}, "use_colabfold_cuda": True}
    ) == COLABFOLD_CUDA_VRAM_PROFILES["bioemu2"]["base"] + COLABFOLD_CUDA_VRAM_PROFILES["bioemu2"]["scale"] * 16
    assert estimate_vram(
        "conformational_mapping", 400, {"cm_request": {"backend": "bioemu2_ensemble"}, "use_colabfold_cuda": True}
    ) == VRAM_PROFILES["bioemu2"]["base"] + VRAM_PROFILES["bioemu2"]["scale"] * 16
    assert estimate_vram(
        "conformational_mapping",
        400,
        {"cm_request": {"backend": "bioemu2_ensemble", "bioemu2": {"physicality_filter_mode": "strict"}}, "use_colabfold_cuda": True},
    ) == VRAM_PROFILES["bioemu2"]["base"] + VRAM_PROFILES["bioemu2"]["scale"] * 16
    assert estimate_vram(
        "conformational_mapping", 400, {"cm_request": {"backend": "confornets"}, "use_colabfold_cuda": True}
    ) == VRAM_PROFILES["confornets"]["base"] + VRAM_PROFILES["confornets"]["scale"] * 16


def test_r17_colabfold_cuda_auto_install_detection_for_wrappers(tmp_path: Path, monkeypatch):
    # Partial install: boltz2 + rfd4p + esmfold2_1_fast, WITHOUT protenix2 weights.
    containers, weights = _install_fake_cf_assets(
        tmp_path, weight_keys=["boltz2", "rfd4p", "esmc", "esmfold2_1_fast"]
    )
    monkeypatch.setattr("paths.get_container_dir", lambda: containers)
    monkeypatch.setattr("paths.get_weights_root", lambda: weights)

    # rfd4_proteina, antibody_child(boltz2), and esmfold2(blind_pose) auto-select CF profiles!
    assert estimate_vram("rfd4_proteina", 300, {}) == 2850 + 178 * 9
    assert estimate_vram("antibody_child", 400, {"structure_validator": "boltz2"}) == 4500 + 68 * 16
    assert estimate_vram("esmfold2", 400, {"mode": "blind_pose"}) == 8600 + 80 * 16
    assert estimate_vram("region_redesign", 400, {"validators": ["boltz2"]}) == 4500 + 68 * 16

    # Multi-validator region_redesign [boltz2, protenix_v2] is missing protenix2 weights ->
    # conservatively stays on PyTorch region_redesign profile!
    assert estimate_vram("region_redesign", 400, {"validators": ["boltz2", "protenix_v2"]}) == 6500 + 25 * 16

    # Install protenix2 weights -> now [boltz2, protenix_v2] auto-selects max CF profile (protenix)!
    _install_fake_cf_assets(tmp_path, weight_keys=["protenix2"])
    assert estimate_vram("region_redesign", 400, {"validators": ["boltz2", "protenix_v2"]}) == (
        estimate_vram("protenix", 400, {"use_colabfold_cuda": True})
    )


# ---------------------------------------------------------------------------
# R18: Complete SCHEDULER_RESERVATION_PROFILES & cold-start safety
# ---------------------------------------------------------------------------


def test_r18_scheduler_reservation_profiles_exact_specs_and_cold_start_reserve():
    expected_new_specs = {
        "ligandmpnn": (0.75, 1.0, 1200, 900, 30),
        "proteinmpnn": (0.75, 1.0, 1200, 900, 30),
        "mpnn": (0.75, 1.0, 1200, 900, 30),
        "protonpottsmpnn": (0.75, 1.0, 1200, 900, 30),
        "caliby": (0.75, 1.0, 1800, 1200, 45),
        "caliby_binder": (0.75, 1.0, 1800, 1200, 45),
        "caliby_experimental": (0.75, 1.0, 1800, 1200, 45),
        "rfd4_proteina": (0.70, 1.0, 2850, 1800, 45),
        "boltzgen": (0.75, 1.0, 3200, 2200, 60),
        "boltzgen_child": (0.75, 1.0, 3200, 2200, 60),
        "confornets": (0.75, 1.0, 2800, 1800, 60),
        "antibody_denovo": (0.75, 1.0, 3500, 2200, 60),
        "protein_design": (0.75, 1.0, 3500, 2200, 60),
        "region_redesign": (0.75, 1.0, 3500, 2200, 60),
        "binder_blind_pose": (0.75, 1.0, 3500, 2200, 60),
        "bindcraft2": (0.75, 1.0, 4000, 2800, 90),
        "disco": (0.75, 1.0, 4000, 2800, 90),
        "laproteina": (0.75, 1.0, 4000, 2800, 90),
        "complexa": (0.75, 1.0, 4000, 2800, 90),
        "ppiflow": (0.75, 1.0, 3200, 3500, 75),
        "binder_refinement": (0.75, 1.0, 3200, 3500, 75),
        "boltz_cp_experimental": (0.70, 1.0, 3500, 2000, 60),
    }
    now = datetime.utcnow()
    for model_id, (frac, pending_frac, startup_mb, surge_mb, grace_s) in expected_new_specs.items():
        prof = SCHEDULER_RESERVATION_PROFILES[model_id]
        assert prof["peak_reserve_fraction"] == pytest.approx(frac), model_id
        assert prof["pending_peak_reserve_fraction"] == pytest.approx(pending_frac), model_id
        assert prof["startup_reserve_mb"] == startup_mb, model_id
        assert prof["live_surge_mb"] == surge_mb, model_id
        assert prof["startup_grace_seconds"] == grace_s, model_id

        # Cold pending job always reserves full peak estimate (no cold-start overpacking).
        peak = max(startup_mb + 5000, 14000)
        pending = JobInfo(
            id=f"p-{model_id}",
            name=f"p-{model_id}",
            model_type=model_id,
            vram_estimate_mb=peak,
            sequence_length=300,
            priority=1,
            pinned_gpu=None,
            created_at=now,
        )
        assert _pending_job_reservation_mb(pending, {}) == peak

    # Existing entries remain intact.
    assert SCHEDULER_RESERVATION_PROFILES["antibody_child"] == {
        "startup_reserve_mb": 3500,
        "live_surge_mb": 2500,
        "startup_grace_seconds": 60,
    }
    assert SCHEDULER_RESERVATION_PROFILES["maturation_child"]["startup_grace_seconds"] == 75
    assert SCHEDULER_RESERVATION_PROFILES["protenix"]["startup_grace_seconds"] == 90


# ---------------------------------------------------------------------------
# R18 & C11: Remote live-VRAM packing simulation across core models & guards
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def db_factory(tmp_path: Path):
    db_path = tmp_path / "core-models-packing.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA busy_timeout=30000"))
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory, tmp_path
    finally:
        await engine.dispose()


def _make_remote_target(
    target_id: str,
    *,
    gpu_vram_mb: int = 24576,
    gpu_name: str = "NVIDIA L4",
    partition: dict[str, Any] | None = None,
) -> ExecutionTarget:
    now = datetime.utcnow()
    meta: dict[str, Any] = {
        "inventory": {
            "status": "complete",
            "present": True,
            "running": True,
            "checked_at": now.isoformat(),
        },
        "managed_boot_id": "boot-2c",
    }
    if partition is not None:
        meta["partition"] = partition
    return ExecutionTarget(
        id=target_id,
        provider="vast",
        provider_instance_id=target_id.split(":", 1)[-1],
        name=target_id,
        state="ready",
        active=True,
        host="remote.example",
        port=22,
        username="root",
        remote_root="/workspace/bms",
        host_key_sha256="b" * 64,
        capabilities={"gpu_name": gpu_name, "gpu_count": 1, "gpu_vram_mb": gpu_vram_mb},
        provider_metadata=meta,
        last_seen_at=now,
        activated_at=now,
        created_at=now,
        updated_at=now,
    )


def _make_owner_job(
    job_id: str,
    *,
    target_id: str,
    model_id: str,
    mode: str = "predict",
    params: dict[str, Any] | None = None,
    queue_status: str = "running",
    vram_estimate_mb: int,
    admission_floor_mb: int,
    started_at: datetime | None,
    output_dir: str,
    gpu_total_mb: int = 24576,
) -> Job:
    return Job(
        id=job_id,
        name=job_id,
        model_id=model_id,
        mode=mode,
        params=dict(params or {}),
        status="running" if queue_status == "running" else "queued",
        queue_status=queue_status,
        paused=False,
        priority=1,
        vram_estimate_mb=vram_estimate_mb,
        assigned_gpu=0,
        assigned_gpus=[0],
        execution_target_id=target_id,
        remote_attempt_id=f"att-{job_id}",
        started_at=started_at,
        output_dir=output_dir,
        provenance={
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": f"lease-{job_id}",
                "execution_target_id": target_id,
                "root_job_id": job_id,
                "gpu_indices": [0],
                "admission_snapshot": {
                    "required_per_gpu_mb": admission_floor_mb,
                    "devices": [{"gpu_index": 0, "gpu_uuid": "GPU-0", "memory_total_mb": gpu_total_mb}],
                },
            },
            "remote_execution_receipt": {
                "boot_id": "boot-2c",
                "generation": 0,
                "continuation_lease_id": None,
            },
        },
    )


def _make_candidate_job(
    job_id: str,
    *,
    target_id: str,
    model_id: str,
    mode: str = "predict",
    params: dict[str, Any] | None = None,
    vram_estimate_mb: int,
    output_dir: str,
) -> Job:
    return Job(
        id=job_id,
        name=job_id,
        model_id=model_id,
        mode=mode,
        params=dict(params or {}),
        status="queued",
        queue_status="queued",
        paused=False,
        priority=1,
        vram_estimate_mb=vram_estimate_mb,
        execution_target_id=target_id,
        output_dir=output_dir,
    )


def _telemetry(total_mb: int, used_mb: int, procs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "available": True,
        "observed_at": datetime.utcnow().isoformat() + "Z",
        "gpus": [
            {
                "index": 0,
                "uuid": "GPU-0",
                "name": "Remote-GPU",
                "memory_total_mb": total_mb,
                "memory_used_mb": used_mb,
                "utilization": 35,
            }
        ],
        "gpu_processes": procs,
    }


def _attr_proc(job_id: str, target_id: str, mb: int) -> dict[str, Any]:
    return {
        "gpu_uuid": "GPU-0",
        "memory_used_mb": mb,
        "job_id": job_id,
        "attempt_id": f"att-{job_id}",
        "execution_target_id": target_id,
        "boot_id": "boot-2c",
        "generation": 0,
        "continuation_lease_id": None,
    }


@pytest.mark.asyncio
async def test_c11_remote_live_vram_packing_all_core_models_and_guards(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    cfg = {
        "global": {
            "enabled": True,
            "target_vram_fill": 0.90,
            "vram_safety_margin_mb": 0,
            "cooldown_ms": 0,
            "nanopore_vram_fraction": 0.60,
        },
        "overrides": {},
        "concurrency_limits": {},
    }
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: cfg)

    tel_state: dict[str, dict[str, Any]] = {}

    async def fake_tel(target):
        return tel_state[str(target.id)]

    monkeypatch.setattr(targets, "remote_target_telemetry", fake_tel)

    # Scenarios across 24 GiB, 40 GiB, and 96 GiB remote GPUs covering all key core models + wrappers.
    # Each scenario picks (card_mb, admission_floor, live_mb, cand_fit_mb, cand_over_mb) so that:
    # - While static admission_floor holds (preparing or inside startup_grace): cand_fit is BLOCKED.
    # - Once settled past startup_grace: static admission_floor releases -> cand_fit FITS, cand_over BLOCKED!
    scenarios = [
        # (slug, model_id, mode, params, card_mb, floor_mb, live_mb, grace_s, cand_fit, cand_over)
        ("rfd4p", "rfd4_proteina", "generate", {}, 24576, 14000, 4200, 45, 11500, 13000),
        ("boltzgen", "boltzgen", "protein_binder", {}, 24576, 14000, 6500, 60, 11000, 12500),
        ("bindcraft2", "bindcraft2", "campaign", {}, 40960, 26000, 14000, 90, 16000, 18000),
        ("complexa", "complexa", "generate", {}, 40960, 26000, 14000, 90, 16000, 18000),
        ("caliby", "caliby", "design", {}, 24576, 12000, 4000, 45, 12000, 13500),
        ("ligandmpnn", "ligandmpnn", "ligand_aware", {}, 24576, 12000, 2500, 30, 12500, 14000),
        ("ab-child", "antibody_child", "validation_batch", {}, 24576, 14000, 5000, 60, 13000, 15000),
        ("tmpl-ab", "template_antibody_denovo", "antibody_denovo_pipeline", {}, 98304, 60000, 18000, 60, 40000, 45000),
        ("redesign", "protein_modification_experimental", "region_redesign", {}, 40960, 26000, 11000, 60, 16000, 18000),
        ("cm-cfn", "conformational_mapping", "map", {"cm_request": {"backend": "confornets", "confornets": {"confornet_count": 2}}}, 24576, 14000, 6000, 60, 11000, 13000),
        ("blind-pose", "esmfold2", "blind_pose", {}, 24576, 14000, 6200, 60, 11000, 13000),
        ("ppiflow", "ppiflow", "protein_binder", {}, 40960, 26000, 14000, 75, 16000, 18000),
    ]

    now = datetime.utcnow()
    for slug, model_id, mode, params, card_mb, floor_mb, live_mb, grace_s, cand_fit, cand_over in scenarios:
        tid = f"vast:{slug}"
        owner_id = f"own-{slug}"
        fit_id = f"fit-{slug}"
        over_id = f"over-{slug}"
        # antibody_child intentionally retains its pre-existing startup_reserve_mb pending profile;
        # pair it with a full-peak pending candidate (boltz2) so admission_floor vs settled release is isolated.
        cand_model = "boltz2" if model_id == "antibody_child" else model_id
        cand_mode = "predict" if model_id == "antibody_child" else mode
        cand_params = {} if model_id == "antibody_child" else params

        async with factory() as s:
            s.add(_make_remote_target(tid, gpu_vram_mb=card_mb))
            s.add_all([
                _make_owner_job(
                    owner_id,
                    target_id=tid,
                    model_id=model_id,
                    mode=mode,
                    params=params,
                    queue_status="preparing",
                    vram_estimate_mb=floor_mb,
                    admission_floor_mb=floor_mb,
                    started_at=now - timedelta(seconds=grace_s + 60),
                    output_dir=str(tmp_path / owner_id),
                    gpu_total_mb=card_mb,
                ),
                _make_candidate_job(
                    fit_id, target_id=tid, model_id=cand_model, mode=cand_mode, params=cand_params,
                    vram_estimate_mb=cand_fit, output_dir=str(tmp_path / fit_id),
                ),
                _make_candidate_job(
                    over_id, target_id=tid, model_id=cand_model, mode=cand_mode, params=cand_params,
                    vram_estimate_mb=cand_over, output_dir=str(tmp_path / over_id),
                ),
            ])
            await s.commit()

        # 1. Cold-start preparing -> admission_floor holds -> cand_fit BLOCKED.
        tel_state[tid] = _telemetry(card_mb, 0, [])
        async with factory() as s:
            res = await _reserve_remote_capacity(
                s, await s.get(Job, fit_id), await s.get(ExecutionTarget, tid),
                vram_estimate_mb=cand_fit, gpu_ids=[0],
            )
            assert res is None, f"{slug}: preparing must block cand_fit"
            await s.rollback()

        # 2. Running inside startup_grace_seconds with attributed live VRAM -> BLOCKED.
        async with factory() as s:
            o = await s.get(Job, owner_id)
            o.status = "running"
            o.queue_status = "running"
            o.started_at = datetime.utcnow() - timedelta(seconds=max(1, grace_s - 15))
            await s.commit()
        tel_state[tid] = _telemetry(card_mb, live_mb, [_attr_proc(owner_id, tid, live_mb)])
        async with factory() as s:
            res = await _reserve_remote_capacity(
                s, await s.get(Job, fit_id), await s.get(ExecutionTarget, tid),
                vram_estimate_mb=cand_fit, gpu_ids=[0],
            )
            assert res is None, f"{slug}: inside grace ({grace_s}s) must block cand_fit"
            await s.rollback()

        # 3. Running past startup_grace_seconds but UNATTRIBUTED live VRAM -> BLOCKED.
        async with factory() as s:
            o = await s.get(Job, owner_id)
            o.started_at = datetime.now(timezone.utc) - timedelta(seconds=grace_s + 30)
            await s.commit()
        tel_state[tid] = _telemetry(card_mb, live_mb, [])
        async with factory() as s:
            res = await _reserve_remote_capacity(
                s, await s.get(Job, fit_id), await s.get(ExecutionTarget, tid),
                vram_estimate_mb=cand_fit, gpu_ids=[0],
            )
            assert res is None, f"{slug}: unattributed live VRAM must block cand_fit"
            await s.rollback()

        # 4. Settled past startup_grace_seconds with attributed live VRAM ->
        #    static admission_floor releases -> cand_fit FITS, cand_over BLOCKED!
        tel_state[tid] = _telemetry(card_mb, live_mb, [_attr_proc(owner_id, tid, live_mb)])
        async with factory() as s:
            res_fit = await _reserve_remote_capacity(
                s, await s.get(Job, fit_id), await s.get(ExecutionTarget, tid),
                vram_estimate_mb=cand_fit, gpu_ids=[0],
            )
            assert res_fit is not None, f"{slug}: settled job should admit cand_fit"
            await s.rollback()

            res_over = await _reserve_remote_capacity(
                s, await s.get(Job, over_id), await s.get(ExecutionTarget, tid),
                vram_estimate_mb=cand_over, gpu_ids=[0],
            )
            assert res_over is None, f"{slug}: settled job must still block cand_over"
            await s.rollback()

    # 5. Guards check: gpu_floor_mb > 0, nanopore, and notebook reserved_vram_mb remain intact.
    # (a) gpu_floor_mb > 0 blocks release even for settled rfd4_proteina
    with monkeypatch.context() as mp:
        mp.setattr(scheduler, "_running_job_gpu_floor_mb", lambda _owner: 14000)
        async with factory() as s:
            res = await _reserve_remote_capacity(
                s, await s.get(Job, "fit-rfd4p"), await s.get(ExecutionTarget, "vast:rfd4p"),
                vram_estimate_mb=11500, gpu_ids=[0],
            )
            assert res is None
            await s.rollback()

    # (b) Notebook reserved_vram_mb guard on 24 GiB GPU alongside settled rfd4_proteina
    #     fillable = 24576 * 0.90 = 22118; rfd4p settled reserve = max(0.70*14000=9800, 4200+1800) = 9800;
    #     plus notebook reserve 4096 -> effective_used = 13896 -> 8000 fits (21896 <= 22118), 8500 blocked!
    async with factory() as s:
        s.add(_make_remote_target("vast:rfd4p-nb", gpu_vram_mb=24576, partition={"reserved_vram_mb": 4096}))
        s.add_all([
            _make_owner_job(
                "own-nb", target_id="vast:rfd4p-nb", model_id="rfd4_proteina", mode="generate",
                vram_estimate_mb=14000, admission_floor_mb=14000,
                started_at=datetime.utcnow() - timedelta(seconds=120),
                output_dir=str(tmp_path / "own-nb"), gpu_total_mb=24576,
            ),
            _make_candidate_job("nb-fit", target_id="vast:rfd4p-nb", model_id="rfd4_proteina", vram_estimate_mb=8000, output_dir=str(tmp_path / "nbf")),
            _make_candidate_job("nb-over", target_id="vast:rfd4p-nb", model_id="rfd4_proteina", vram_estimate_mb=8500, output_dir=str(tmp_path / "nbo")),
        ])
        await s.commit()
    tel_state["vast:rfd4p-nb"] = _telemetry(24576, 6000, [_attr_proc("own-nb", "vast:rfd4p-nb", 4200)])
    async with factory() as s:
        assert await _reserve_remote_capacity(
            s, await s.get(Job, "nb-fit"), await s.get(ExecutionTarget, "vast:rfd4p-nb"),
            vram_estimate_mb=8000, gpu_ids=[0],
        ) is not None
        await s.rollback()
        assert await _reserve_remote_capacity(
            s, await s.get(Job, "nb-over"), await s.get(ExecutionTarget, "vast:rfd4p-nb"),
            vram_estimate_mb=8500, gpu_ids=[0],
        ) is None
        await s.rollback()

    # (c) Nanopore unconditionally refuses live packing release
    settled_ns = SimpleNamespace(queue_status="running", started_at=now - timedelta(seconds=600), params={}, mode="basecall_dna")
    assert _remote_owner_settled_for_live_packing(settled_ns, "nanopore", 8000, gpu_floor_mb=0, now=now) is False
