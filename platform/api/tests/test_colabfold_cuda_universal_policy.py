"""Unit tests for universal colabfold_cuda routing policy, asset closure, and child propagation (R1, R4, R5 / C1, C2, C4)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from model_registry import native_checkpoint_dependencies, selected_execution_metadata
from services.colabfold_cuda_policy import (
    COLABFOLD_CUDA_MODEL_FLAG_KEYS,
    COLABFOLD_CUDA_SIF_NAME,
    WEIGHT_MARKERS,
    colabfold_cuda_fallback_reasons,
    colabfold_cuda_required_weight_keys,
    is_colabfold_cuda_enabled_for,
    resolve_workflow_cf_models,
    resolve_workflow_colabfold_cuda_flags,
)

SAMPLE_PDB = (
    "ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00 20.00           N\n"
    "ATOM      2  CA  ALA A   1       1.458   0.000   0.000  1.00 20.00           C\n"
    "ATOM      3  C   ALA A   1       2.009   1.420   0.000  1.00 20.00           C\n"
    "ATOM      4  O   ALA A   1       1.251   2.390   0.000  1.00 20.00           O\n"
    "END\n"
)


def _install_fake_cf_assets(tmp_path: Path, weight_keys: list[str] | tuple[str, ...] | None = None) -> tuple[Path, Path]:
    container_root = tmp_path / "containers"
    container_root.mkdir(parents=True, exist_ok=True)
    (container_root / COLABFOLD_CUDA_SIF_NAME).write_bytes(b"fake-sif")

    weights_root = tmp_path / "weights"
    cf_dir = weights_root / "colabfold_cuda"
    keys = list(WEIGHT_MARKERS.keys()) if weight_keys is None else list(weight_keys)
    for key in keys:
        for rel in WEIGHT_MARKERS[key]:
            marker = cf_dir / rel
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_bytes(b"ok")
    return container_root, weights_root


def test_per_model_flag_helpers_and_precedence():
    assert COLABFOLD_CUDA_MODEL_FLAG_KEYS == {
        "protenix": "use_colabfold_cuda_protenix",
        "boltz2": "use_colabfold_cuda_boltz2",
        "opendde": "use_colabfold_cuda_opendde",
        "esmfold2": "use_colabfold_cuda_esmfold2",
        "bioemu2": "use_colabfold_cuda_bioemu2",
        "rfd4_proteina": "use_colabfold_cuda_rfd4_proteina",
    }

    assert is_colabfold_cuda_enabled_for("boltz2", {}) is False
    assert is_colabfold_cuda_enabled_for("boltz2", {"use_colabfold_cuda": True}) is True
    assert is_colabfold_cuda_enabled_for("boltz", {"use_colabfold_cuda": True}) is True
    assert is_colabfold_cuda_enabled_for("protenix_v2", {"use_colabfold_cuda": "true"}) is True

    # Per-model boolean overrides global flag in both directions
    mixed = {"use_colabfold_cuda": True, "use_colabfold_cuda_boltz2": False}
    assert is_colabfold_cuda_enabled_for("boltz2", mixed) is False
    assert is_colabfold_cuda_enabled_for("protenix", mixed) is True

    override_on = {"use_colabfold_cuda": False, "use_colabfold_cuda_esmfold2": True}
    assert is_colabfold_cuda_enabled_for("esmfold2", override_on) is True
    assert is_colabfold_cuda_enabled_for("boltz2", override_on) is False

    # CM runtime registry fallback
    cm_params = {"cm_runtime_registry": {"runtime_backend": "colabfold_cuda"}}
    assert is_colabfold_cuda_enabled_for("bioemu2", cm_params) is True
    assert is_colabfold_cuda_enabled_for("bioemu2", {**cm_params, "use_colabfold_cuda_bioemu2": False}) is False
    assert is_colabfold_cuda_enabled_for("bioemu2", {**cm_params, "use_colabfold_cuda": False}) is False

    # Forbidden OpenDDE v1 and unknown models never enable
    assert is_colabfold_cuda_enabled_for("opendde_v1", {"use_colabfold_cuda": True}) is False
    assert is_colabfold_cuda_enabled_for("rosettafold3", {"use_colabfold_cuda": True}) is False


def test_resolve_workflow_cf_models_universal_coverage(tmp_path: Path):
    # Direct 6 models + blind_pose mode
    assert resolve_workflow_cf_models("protenix", {}) == ["protenix"]
    assert resolve_workflow_cf_models("boltz2", {}) == ["boltz2"]
    assert resolve_workflow_cf_models("boltz", {}) == ["boltz2"]
    assert resolve_workflow_cf_models("opendde", {}) == ["opendde"]
    assert resolve_workflow_cf_models("esmfold2", {}) == ["esmfold2"]
    assert resolve_workflow_cf_models("esmfold2", {}, mode="blind_pose") == ["esmfold2"]
    assert resolve_workflow_cf_models("binder_blind_pose", {}) == ["esmfold2"]
    assert resolve_workflow_cf_models("bioemu2", {}) == ["bioemu2"]
    assert resolve_workflow_cf_models("rfd4_proteina", {}, mode="generate") == ["rfd4_proteina"]

    # Wrappers: structure_prediction & complex_prediction
    assert resolve_workflow_cf_models("structure_prediction", {}) == ["boltz2"]
    assert resolve_workflow_cf_models("structure_prediction", {"pred_method": "protenix"}) == ["protenix"]
    assert resolve_workflow_cf_models("structure_prediction", {"pred_method": "esmfold2"}) == ["esmfold2"]
    assert resolve_workflow_cf_models("structure_prediction", {"pred_method": "opendde"}) == ["opendde"]
    assert resolve_workflow_cf_models("structure_prediction", {"pred_method": "boltz_protenix"}) == ["boltz2", "protenix"]
    assert resolve_workflow_cf_models("complex_prediction", {}) == ["boltz2"]
    assert resolve_workflow_cf_models("complex_prediction", {"pred_method": "opendde"}) == ["opendde"]
    assert resolve_workflow_cf_models("complex_prediction", {"pred_method": "boltz_protenix"}) == ["boltz2", "protenix"]
    assert resolve_workflow_cf_models("structure_prediction", {"pred_method": "fold_cp"}) == []

    # Conformational mapping (inline dict and cm_request_path)
    assert resolve_workflow_cf_models("conformational_mapping", {"cm_request": {"backend": "bioemu2_ensemble"}}) == ["bioemu2"]
    assert resolve_workflow_cf_models("conformational_mapping", {"cm_request": {"backend": "protenix_v2_ensemble"}}) == ["protenix"]
    assert resolve_workflow_cf_models("conformational_mapping", {"cm_request": {"backend": "opendde_v2_ensemble"}}) == ["opendde"]
    assert resolve_workflow_cf_models("conformational_mapping", {"cm_request": {"backend": "confornets"}}) == []
    req_file = tmp_path / "cm_req.json"
    req_file.write_text(json.dumps({"backend": "bioemu2_ensemble"}), encoding="utf-8")
    assert resolve_workflow_cf_models("conformational_mapping", {"cm_request_path": str(req_file)}) == ["bioemu2"]

    # antibody_child (matches workflows/antibody_child.nf defaults & aliases)
    assert resolve_workflow_cf_models("antibody_child", {}) == ["boltz2"]
    assert resolve_workflow_cf_models("antibody_child", {"structure_validator": "boltz"}) == ["boltz2"]
    assert resolve_workflow_cf_models("antibody_child", {"structure_validator": "protenix_v2"}) == ["protenix"]
    assert resolve_workflow_cf_models("antibody_child", {"structure_validator": "esmfold2"}) == ["esmfold2"]
    assert resolve_workflow_cf_models("antibody_child", {"structure_validator": "opendde_v2"}) == ["opendde"]
    assert resolve_workflow_cf_models("antibody_child", {"structure_validator": "opendde_v2_co"}) == ["opendde"]
    assert resolve_workflow_cf_models("antibody_child", {"structure_validator": "opendde_v1"}) == []

    # antibody_denovo & template_antibody_denovo
    assert resolve_workflow_cf_models("antibody_denovo", {"target_pdb": "/t.pdb"}) == ["boltz2"]
    assert resolve_workflow_cf_models(
        "antibody_denovo",
        {"target_protein_seq": "MKTLL", "structure_validator": "protenix_v2"},
    ) == ["boltz2", "protenix"]
    assert resolve_workflow_cf_models(
        "template_antibody_denovo",
        {"target_protein_seq": "MKTLL", "structure_validator": "esmfold2"},
    ) == ["boltz2", "esmfold2"]
    assert resolve_workflow_cf_models(
        "antibody_denovo",
        {"target_protein_seq": "MKTLL", "run_structure_validation": False},
    ) == ["boltz2"]
    assert resolve_workflow_cf_models(
        "antibody_denovo",
        {"target_pdb": "/t.pdb", "run_structure_validation": False},
    ) == []
    assert resolve_workflow_cf_models(
        "antibody_denovo",
        {"target_protein_seq": "MKTLL", "structure_validator": "boltz2"},
    ) == ["boltz2"]
    # Non-antibody_denovo.nf modes route to BoltzGen/PPIFlow only
    assert resolve_workflow_cf_models("template_antibody_denovo", {}, mode="maturation_child") == []
    assert resolve_workflow_cf_models("antibody_denovo", {}, mode="generator_backbone_refine") == []
    assert resolve_workflow_cf_models("antibody_denovo", {}, mode="nanobody_binder") == []

    # protein_design
    assert resolve_workflow_cf_models("protein_design", {}) == ["boltz2"]
    assert resolve_workflow_cf_models("protein_design", {"pred_method": "opendde"}) == ["opendde"]
    assert resolve_workflow_cf_models("protein_design", {"structure_validator": "opendde_v2"}) == ["opendde"]
    assert resolve_workflow_cf_models("protein_design", {"sequence_input": "MKTLL", "pred_method": "protenix"}) == ["protenix"]
    assert resolve_workflow_cf_models("protein_design", {"sequence_input": "MKTLL", "pred_method": "boltz_protenix"}) == ["boltz2", "protenix"]
    assert resolve_workflow_cf_models("protein_design", {"diffusion_method": "boltzgen"}) == []
    assert resolve_workflow_cf_models("protein_design", {"run_rfd_only": True}) == []
    assert resolve_workflow_cf_models("protein_design", {"skip_pred": True}) == []

    # protein_modification_experimental (region_redesign & de_novo_design) + region_redesign alias
    assert resolve_workflow_cf_models("protein_modification_experimental", {}, mode="region_redesign") == ["protenix"]
    assert resolve_workflow_cf_models(
        "protein_modification_experimental",
        {"plr_structure_validators": "boltz2,esmfold2,protenix_v2,opendde_v2"},
        mode="region_redesign",
    ) == ["boltz2", "esmfold2", "protenix", "opendde"]
    assert resolve_workflow_cf_models(
        "region_redesign",
        {"validators": ["protenix_v2", "boltz2", "protenix"]},
    ) == ["protenix", "boltz2"]
    assert resolve_workflow_cf_models(
        "region_redesign",
        {"validation_methods": "esmfold2,opendde_v2"},
    ) == ["esmfold2", "opendde"]
    assert resolve_workflow_cf_models(
        "protein_modification_experimental",
        {"plr_validation_input_pdbs": "/some/dir"},
        mode="region_redesign",
    ) == []
    assert resolve_workflow_cf_models("protein_modification_experimental", {}, mode="de_novo_design") == ["rfd4_proteina"]
    assert resolve_workflow_cf_models(
        "protein_modification_experimental",
        {"generator": "rfd4_proteina"},
        mode="de_novo_design",
    ) == ["rfd4_proteina"]
    for non_cf_gen in ("disco", "laproteina", "complexa", "opendde_co"):
        assert resolve_workflow_cf_models(
            "protein_modification_experimental",
            {"generator": non_cf_gen},
            mode="de_novo_design",
        ) == []

    # Out-of-scope workflows
    for unrelated in ("boltzgen", "bindcraft2", "caliby", "nanopore", "rosettafold3", "pytorch_frustratometer"):
        assert resolve_workflow_cf_models(unrelated, {}) == []


def test_c1_resolve_workflow_colabfold_cuda_flags_all_workflows(tmp_path: Path):
    container_root, weights_root = _install_fake_cf_assets(tmp_path)

    cases = [
        ("protenix", None, {}, ["protenix"]),
        ("boltz2", None, {}, ["boltz2"]),
        ("opendde", None, {}, ["opendde"]),
        ("esmfold2", "predict", {}, ["esmfold2"]),
        ("esmfold2", "blind_pose", {"esmfold2_validation_variant": "full"}, ["esmfold2"]),
        ("bioemu2", None, {"mode": "equilibrium", "physicality_filter_mode": "no_filter"}, ["bioemu2"]),
        ("rfd4_proteina", "generate", {}, ["rfd4_proteina"]),
        ("structure_prediction", None, {"pred_method": "protenix"}, ["protenix"]),
        ("complex_prediction", None, {"pred_method": "boltz_protenix"}, ["boltz2", "protenix"]),
        ("conformational_mapping", "map", {"cm_request": {"backend": "bioemu2_ensemble", "bioemu2": {"physicality_filter_mode": "no_filter"}}}, ["bioemu2"]),
        ("antibody_child", "validation_batch", {"structure_validator": "opendde_v2"}, ["opendde"]),
        (
            "antibody_denovo",
            "antibody_denovo_pipeline",
            {"target_protein_seq": "MKTLL", "structure_validator": "protenix_v2"},
            ["boltz2", "protenix"],
        ),
        ("protein_design", None, {"pred_method": "boltz"}, ["boltz2"]),
        (
            "protein_modification_experimental",
            "region_redesign",
            {"plr_structure_validators": "boltz2,esmfold2,protenix_v2,opendde_v2"},
            ["boltz2", "esmfold2", "protenix", "opendde"],
        ),
        (
            "protein_modification_experimental",
            "de_novo_design",
            {"generator": "rfd4_proteina"},
            ["rfd4_proteina"],
        ),
    ]

    for model_id, mode, params, expected_models in cases:
        res = resolve_workflow_colabfold_cuda_flags(
            model_id,
            params,
            mode=mode,
            container_root=container_root,
            weights_root=weights_root,
            require_installed=True,
        )
        assert res["eligible_models"] == expected_models, (model_id, mode)
        assert res["active_models"] == expected_models, (model_id, mode)
        assert res["fallback_reasons_by_model"] == {}, (model_id, mode)
        updates = res["params_updates"]
        assert updates["use_colabfold_cuda"] is True, (model_id, mode)
        for m in expected_models:
            assert updates[COLABFOLD_CUDA_MODEL_FLAG_KEYS[m]] is True
        assert updates["colabfold_cuda_container_path"].endswith("colabfold_cuda.sif")
        assert updates["colabfold_cuda_weights"] == str(weights_root / "colabfold_cuda")


def test_c2_mixed_validator_partial_fallback_and_explicit_opt_outs(tmp_path: Path):
    container_root, weights_root = _install_fake_cf_assets(tmp_path)

    # Boltz affinity head falls back ONLY Boltz-2; Protenix, ESMFold2, OpenDDE remain on colabfold_cuda
    params = {
        "plr_structure_validators": ["boltz2", "esmfold2", "protenix_v2", "opendde_v2"],
        "boltz_predict_affinity": True,
    }
    res = resolve_workflow_colabfold_cuda_flags(
        "protein_modification_experimental",
        params,
        mode="region_redesign",
        container_root=container_root,
        weights_root=weights_root,
        require_installed=True,
    )
    assert res["eligible_models"] == ["boltz2", "esmfold2", "protenix", "opendde"]
    assert res["active_models"] == ["esmfold2", "protenix", "opendde"]
    assert list(res["fallback_reasons_by_model"].keys()) == ["boltz2"]
    assert "boltz2_affinity_head_requires_pytorch" in res["fallback_reasons_by_model"]["boltz2"]

    updates = res["params_updates"]
    assert updates["use_colabfold_cuda_boltz2"] is False
    assert updates["use_colabfold_cuda_esmfold2"] is True
    assert updates["use_colabfold_cuda_protenix"] is True
    assert updates["use_colabfold_cuda_opendde"] is True
    assert "use_colabfold_cuda" not in updates
    assert updates["colabfold_cuda_container_path"].endswith("colabfold_cuda.sif")
    assert updates["colabfold_cuda_weights"] == str(weights_root / "colabfold_cuda")

    # Per-model explicit opt-out only disables that model
    assert colabfold_cuda_fallback_reasons("protenix", {"use_colabfold_cuda_protenix": False}) == [
        "explicit_colabfold_cuda_disabled:protenix"
    ]
    assert colabfold_cuda_fallback_reasons("boltz2", {"use_colabfold_cuda_protenix": False}) == []

    # Global pytorch opt-out disables all models and preserves use_colabfold_cuda=False
    opt_out = resolve_workflow_colabfold_cuda_flags(
        "protein_modification_experimental",
        {"plr_structure_validators": "boltz2,protenix_v2", "runtime_backend": "pytorch"},
        mode="region_redesign",
        container_root=container_root,
        weights_root=weights_root,
        require_installed=True,
    )
    assert opt_out["active_models"] == []
    assert opt_out["params_updates"]["use_colabfold_cuda"] is False
    assert opt_out["params_updates"]["use_colabfold_cuda_boltz2"] is False
    assert opt_out["params_updates"]["use_colabfold_cuda_protenix"] is False
    assert "colabfold_cuda_container_path" not in opt_out["params_updates"]

    # Partial installed weights: missing full ESMFold2 weight falls back ONLY ESMFold2 (zero refusal gate)
    partial_c, partial_w = _install_fake_cf_assets(tmp_path / "partial", weight_keys=["boltz2", "protenix2", "esmc", "esmfold2_1_fast"])
    partial_res = resolve_workflow_colabfold_cuda_flags(
        "antibody_denovo",
        {
            "target_protein_seq": "MKTLL",
            "structure_validator": "esmfold2",
            "esmfold2_validation_variant": "full",
        },
        container_root=partial_c,
        weights_root=partial_w,
        require_installed=True,
    )
    assert partial_res["eligible_models"] == ["boltz2", "esmfold2"]
    assert partial_res["active_models"] == ["boltz2"]
    assert partial_res["params_updates"]["use_colabfold_cuda_boltz2"] is True
    assert partial_res["params_updates"]["use_colabfold_cuda_esmfold2"] is False
    assert any("af3am-esmfold2_1/" in r for r in partial_res["fallback_reasons_by_model"]["esmfold2"])

    # OpenDDE CM multi-GPU CP fallback
    cm_od = resolve_workflow_colabfold_cuda_flags(
        "conformational_mapping",
        {"cm_request": {"backend": "opendde_v2_ensemble", "opendde": {"cp_size": 2}}},
        mode="map",
        container_root=container_root,
        weights_root=weights_root,
        require_installed=True,
    )
    assert cm_od["active_models"] == []
    assert "opendde_multigpu_cp_requires_opendde_sif" in cm_od["fallback_reasons_by_model"]["opendde"]


def test_esmfold2_validation_variant_weight_keys_and_checkpoint_deps():
    assert colabfold_cuda_required_weight_keys("esmfold2", {"esmfold2_validation_variant": "full"}) == ["esmc", "esmfold2_1"]
    assert colabfold_cuda_required_weight_keys("esmfold2", {"esmfold2_validation_variant": "fast"}) == ["esmc", "esmfold2_1_fast"]
    assert colabfold_cuda_required_weight_keys(
        "esmfold2",
        {"esmfold2_validation_variant": "full", "esmf_model_variant": "fast"},
    ) == ["esmc", "esmfold2_1"]

    for proc in ("ESMFold2FromPdb", "BinderBlindPoseESMFold2", "BatchESMFold2Validation"):
        full_deps, blockers = native_checkpoint_dependencies(
            proc,
            {"use_colabfold_cuda_esmfold2": True, "esmfold2_validation_variant": "full"},
        )
        assert not blockers
        assert {d.relative_path for d in full_deps} == {
            "colabfold_cuda/af3am-esmfold2_1",
            "colabfold_cuda/af3am-esmc",
            "protenix/common/components.cif",
        }
        fast_deps, blockers = native_checkpoint_dependencies(
            proc,
            {"use_colabfold_cuda_esmfold2": True, "esmfold2_validation_variant": "fast"},
        )
        assert not blockers
        assert {d.relative_path for d in fast_deps} == {
            "colabfold_cuda/af3am-esmfold2_1_fast",
            "colabfold_cuda/af3am-esmc",
            "protenix/common/components.cif",
        }

    ptc_deps, ptc_blockers = native_checkpoint_dependencies("PredictTargetComplex", {"use_colabfold_cuda_boltz2": True})
    assert not ptc_blockers
    assert {d.relative_path for d in ptc_deps} == {
        "colabfold_cuda/af3am-boltz2",
        "protenix/common/components.cif",
    }
    # When Boltz-2 colabfold_cuda is disabled, PredictTargetComplex does not emit CF weights
    ptc_off, _ = native_checkpoint_dependencies(
        "PredictTargetComplex",
        {"use_colabfold_cuda": True, "use_colabfold_cuda_boltz2": False},
    )
    assert ptc_off == ()


def test_c2_c4_native_components_mixed_region_redesign_exact_images_and_weights(tmp_path: Path):
    container_root, weights_root = _install_fake_cf_assets(tmp_path)
    base_params = {
        "plr_sequence_input_pdbs": str(tmp_path),
        "plr_structure_validators": ["boltz2", "esmfold2", "protenix_v2", "opendde_v2"],
        "boltz_predict_affinity": True,
        "esmfold2_validation_variant": "fast",
        "interactive_gating": False,
    }
    decision = resolve_workflow_colabfold_cuda_flags(
        "protein_modification_experimental",
        base_params,
        mode="region_redesign",
        container_root=container_root,
        weights_root=weights_root,
        require_installed=True,
    )
    merged = {**base_params, **decision["params_updates"]}

    meta = selected_execution_metadata(
        "protein_modification_experimental",
        "region_redesign",
        merged,
        "workflows/region_redesign.nf",
    )
    deps = {(d.kind, d.relative_path) for d in meta.dependencies}

    # Boltz-2 fell back -> boltz2.sif + PyTorch boltz weights
    assert ("image", "boltz2.sif") in deps
    assert ("weights", "boltz/boltz2_conf.ckpt") in deps
    assert ("weights", "colabfold_cuda/af3am-boltz2") not in deps

    # Sibling validators stay on colabfold_cuda.sif + exact compact bundles ONLY
    assert ("image", "colabfold_cuda.sif") in deps
    assert ("image", "protenix.sif") not in deps
    assert ("image", "esmfold2.sif") not in deps
    assert ("image", "opendde.sif") not in deps
    assert ("weights", "colabfold_cuda/af3am-protenix2") in deps
    assert ("weights", "colabfold_cuda/af3am-esmfold2_1_fast") in deps
    assert ("weights", "colabfold_cuda/af3am-esmc") in deps
    assert ("weights", "colabfold_cuda/af3am-opendde_v2") in deps
    assert ("weights", "esmfold2") not in deps
    assert ("weights", "protenix/checkpoint/protenix-v2.pt") not in deps
    assert ("weights", "opendde/checkpoint/opendde_v2.pt") not in deps
    assert ("weights", "colabfold_cuda/af3am-bioemu2") not in deps
    assert ("weights", "colabfold_cuda/model-rfd4p-int8") not in deps

    # All-4 eligible region_redesign selects ZERO PyTorch validator SIFs
    all_cf_params = {
        "plr_sequence_input_pdbs": str(tmp_path),
        "plr_structure_validators": ["boltz2", "esmfold2", "protenix_v2", "opendde_v2"],
        "interactive_gating": False,
    }
    all_cf_decision = resolve_workflow_colabfold_cuda_flags(
        "protein_modification_experimental",
        all_cf_params,
        mode="region_redesign",
        container_root=container_root,
        weights_root=weights_root,
        require_installed=True,
    )
    all_meta = selected_execution_metadata(
        "protein_modification_experimental",
        "region_redesign",
        {**all_cf_params, **all_cf_decision["params_updates"]},
        "workflows/region_redesign.nf",
    )
    all_deps = {(d.kind, d.relative_path) for d in all_meta.dependencies}
    assert ("image", "colabfold_cuda.sif") in all_deps
    for py_sif in ("boltz2.sif", "protenix.sif", "esmfold2.sif", "opendde.sif"):
        assert ("image", py_sif) not in all_deps
    assert ("weights", "colabfold_cuda/af3am-boltz2") in all_deps


def test_c4_antibody_blind_pose_and_protein_design_zero_pytorch_sif_leakage(tmp_path: Path):
    container_root, weights_root = _install_fake_cf_assets(tmp_path)

    # 1. antibody_denovo with PredictTargetComplex + BatchProtenixValidation
    ab_params = {
        "target_protein_seq": "MKTLLILAVVAAALA",
        "skip_rfantibody": True,
        "selected_input_dir": str(tmp_path),
        "structure_validator": "protenix_v2",
        "protenix_use_msa": False,
        "run_immunogenicity_scoring": False,
        "run_frustratometer": False,
    }
    ab_dec = resolve_workflow_colabfold_cuda_flags(
        "antibody_denovo", ab_params, container_root=container_root, weights_root=weights_root
    )
    ab_meta = selected_execution_metadata(
        "antibody_denovo",
        "antibody_denovo_pipeline",
        {**ab_params, **ab_dec["params_updates"]},
        "workflows/antibody_denovo.nf",
    )
    ab_deps = {(d.kind, d.relative_path) for d in ab_meta.dependencies}
    assert ("image", "colabfold_cuda.sif") in ab_deps
    assert ("image", "boltz2.sif") not in ab_deps
    assert ("image", "protenix.sif") not in ab_deps
    assert ("weights", "boltz") not in ab_deps
    assert ("weights", "colabfold_cuda/af3am-boltz2") in ab_deps
    assert ("weights", "colabfold_cuda/af3am-protenix2") in ab_deps
    assert ("weights", "colabfold_cuda/af3am-esmc") not in ab_deps

    # 2. antibody_child across all 4 validators -> zero PyTorch SIF leakage and zero sibling weights
    expected_bundles = {
        "boltz2": ("boltz2.sif", {"colabfold_cuda/af3am-boltz2"}),
        "protenix": ("protenix.sif", {"colabfold_cuda/af3am-protenix2"}),
        "esmfold2": ("esmfold2.sif", {"colabfold_cuda/af3am-esmfold2_1_fast", "colabfold_cuda/af3am-esmc"}),
        "opendde": ("opendde.sif", {"colabfold_cuda/af3am-opendde_v2"}),
    }
    for validator, (py_sif, expected_cf_weights) in expected_bundles.items():
        c_params = {"structure_validator": validator, "run_immunogenicity_scoring": False}
        c_dec = resolve_workflow_colabfold_cuda_flags(
            "antibody_child", c_params, mode="validation_batch",
            container_root=container_root, weights_root=weights_root,
        )
        c_meta = selected_execution_metadata(
            "antibody_child", "validation_batch",
            {**c_params, **c_dec["params_updates"]}, "workflows/antibody_child.nf",
        )
        c_deps = {(d.kind, d.relative_path) for d in c_meta.dependencies}
        assert ("image", "colabfold_cuda.sif") in c_deps, validator
        assert ("image", py_sif) not in c_deps, validator
        cf_weight_paths = {p for k, p in c_deps if k == "weights" and p and p.startswith("colabfold_cuda/")}
        assert cf_weight_paths == expected_cf_weights, validator

    # 3. esmfold2 blind_pose (colabfold_cuda fast/full AND PyTorch fallback)
    bp_params = {"esmfold2_validation_variant": "full"}
    bp_dec = resolve_workflow_colabfold_cuda_flags(
        "esmfold2", bp_params, mode="blind_pose",
        container_root=container_root, weights_root=weights_root,
    )
    bp_meta = selected_execution_metadata(
        "esmfold2", "blind_pose", {**bp_params, **bp_dec["params_updates"]}, "workflows/binder_blind_pose.nf",
    )
    bp_deps = {(d.kind, d.relative_path) for d in bp_meta.dependencies}
    assert ("image", "colabfold_cuda.sif") in bp_deps
    assert ("image", "esmfold2.sif") not in bp_deps
    assert ("weights", "esmfold2") not in bp_deps
    assert ("weights", "colabfold_cuda/af3am-esmfold2_1") in bp_deps
    assert ("weights", "colabfold_cuda/af3am-esmc") in bp_deps

    bp_py_meta = selected_execution_metadata(
        "esmfold2", "blind_pose", {"use_colabfold_cuda_esmfold2": False}, "workflows/binder_blind_pose.nf",
    )
    bp_py_deps = {(d.kind, d.relative_path) for d in bp_py_meta.dependencies}
    assert ("image", "esmfold2.sif") in bp_py_deps
    assert ("image", "colabfold_cuda.sif") not in bp_py_deps
    assert ("weights", "esmfold2") in bp_py_deps

    # 4. structure_prediction boltz_protenix partial fallback via model_registry managed()
    sp_params = {
        "pred_method": "boltz_protenix",
        "boltz_predict_affinity": True,
        "boltz_use_msa": False,
        "protenix_use_msa": False,
    }
    sp_dec = resolve_workflow_colabfold_cuda_flags(
        "structure_prediction", sp_params, container_root=container_root, weights_root=weights_root
    )
    sp_meta = selected_execution_metadata(
        "structure_prediction", "predict",
        {**sp_params, **sp_dec["params_updates"]}, "workflows/structure_prediction.nf",
    )
    sp_deps = {(d.kind, d.relative_path) for d in sp_meta.dependencies}
    assert ("image", "boltz2.sif") in sp_deps
    assert ("image", "colabfold_cuda.sif") in sp_deps
    assert ("image", "protenix.sif") not in sp_deps
    assert ("weights", "colabfold_cuda/af3am-protenix2") in sp_deps
    assert ("weights", "colabfold_cuda/af3am-boltz2") not in sp_deps

    # 5. protein_design with pred_method=opendde
    pd_params = {"skip_rfd_seq": True, "pred_method": "opendde", "opendde_use_msa": False}
    pd_dec = resolve_workflow_colabfold_cuda_flags(
        "protein_design", pd_params, container_root=container_root, weights_root=weights_root
    )
    pd_meta = selected_execution_metadata(
        "protein_design", "binder_denovo",
        {**pd_params, **pd_dec["params_updates"]}, "workflows/protein_design.nf",
    )
    pd_deps = {(d.kind, d.relative_path) for d in pd_meta.dependencies}
    assert ("image", "colabfold_cuda.sif") in pd_deps
    assert ("image", "opendde.sif") not in pd_deps
    assert ("weights", "colabfold_cuda/af3am-opendde_v2") in pd_deps


def test_r5_spawn_antibody_children_runtime_override_propagation(tmp_path: Path, monkeypatch):
    import spawn_antibody_children

    for idx in (1, 2):
        (tmp_path / f"cand_0{idx}.pdb").write_text(SAMPLE_PDB, encoding="utf-8")

    monkeypatch.setattr(spawn_antibody_children, "component_runtime_enabled", lambda: False)
    monkeypatch.setattr(spawn_antibody_children, "check_existing_children", lambda *a, **kw: (False, [], {}))

    posted: list[dict] = []

    class _FakeResp:
        ok = True
        status_code = 200
        text = ""

        def __init__(self, idx: int):
            self._idx = idx

        def json(self):
            return {"id": f"child-{self._idx}"}

    def _fake_post(url, json=None, timeout=None):
        posted.append(json)
        return _FakeResp(len(posted))

    monkeypatch.setattr(spawn_antibody_children.requests, "post", _fake_post)

    # 1. Default parent params + null/empty runtime keys -> never forces use_colabfold_cuda=False
    spawn_antibody_children.spawn_children(
        parent_job_id="parent-1",
        pdb_dir=str(tmp_path),
        batch_name="batch-1",
        display_prefix="Ab",
        params_json=json.dumps({
            "structure_validator": "boltz2",
            "runtime_backend": None,
            "use_colabfold_cuda": None,
            "use_colabfold_cuda_boltz2": "",
        }),
        seqs_per_validation_job=10,
        api_url="http://127.0.0.1:8000",
    )
    assert len(posted) == 1
    default_params = posted[0]["params"]
    assert "use_colabfold_cuda" not in default_params
    assert "use_colabfold_cuda_boltz2" not in default_params
    assert "runtime_backend" not in default_params

    # 2. Explicit overrides in params_json (coerced to bool/normalized)
    posted.clear()
    spawn_antibody_children.spawn_children(
        parent_job_id="parent-2",
        pdb_dir=str(tmp_path),
        batch_name="batch-2",
        display_prefix="Ab",
        params_json=json.dumps({
            "structure_validator": "protenix_v2",
            "runtime_backend": "PyTorch",
            "use_colabfold_cuda": "false",
            "use_colabfold_cuda_protenix": "false",
        }),
        seqs_per_validation_job=10,
        api_url="http://127.0.0.1:8000",
    )
    assert len(posted) == 2  # Protenix MSA defaults to 1 seq/job
    for child_payload in posted:
        p2 = child_payload["params"]
        assert p2["structure_validator"] == "protenix"
        assert p2["runtime_backend"] == "pytorch"
        assert p2["use_colabfold_cuda"] is False
        assert p2["use_colabfold_cuda_protenix"] is False

    # 3. Explicit CLI/kwarg overrides + ESMFold2 validator preservation
    posted.clear()
    spawn_antibody_children.spawn_children(
        parent_job_id="parent-3",
        pdb_dir=str(tmp_path),
        batch_name="batch-3",
        display_prefix="Ab",
        params_json=json.dumps({"structure_validator": "esmfold2"}),
        seqs_per_validation_job=10,
        api_url="http://127.0.0.1:8000",
        runtime_backend="colabfold_cuda",
        use_colabfold_cuda="true",
        cf_model_overrides={"use_colabfold_cuda_esmfold2": "true"},
    )
    assert len(posted) == 1
    assert posted[0]["name"] == "Ab · ESMFold2"
    p3 = posted[0]["params"]
    assert p3["structure_validator"] == "esmfold2"
    assert p3["runtime_backend"] == "colabfold_cuda"
    assert p3["use_colabfold_cuda"] is True
    assert p3["use_colabfold_cuda_esmfold2"] is True

# ---------------------------------------------------------------------------
# R1.04 / C1.04 — Authoritative stage-level policy projection & target placement
# ---------------------------------------------------------------------------

_STAGE_DECISION_REQUIRED_KEYS = {
    "stage_id",
    "model_key",
    "effective_variant",
    "backend",
    "eligibility_status",
    "effective_options",
    "weight_keys",
    "common_asset_roles",
    "image_role",
    "postprocessor_roles",
    "reason",
}


def test_r104_stage_decisions_schema_and_eligibility_status_distinctions(tmp_path: Path):
    containers, weights = _install_fake_cf_assets(tmp_path)
    empty_containers = tmp_path / "empty_containers"
    empty_weights = tmp_path / "empty_weights"
    empty_containers.mkdir()
    empty_weights.mkdir()

    # 1. Local supported
    res_ok = resolve_workflow_colabfold_cuda_flags(
        "protenix",
        {},
        container_root=containers,
        weights_root=weights,
        require_installed=True,
        target_kind="local",
    )
    assert res_ok["placement"] == {
        "target_kind": "local",
        "target_id": None,
        "provisional": False,
        "availability_checked": True,
    }
    dec_ok = res_ok["stage_decisions"]["ProtenixPredict"]
    assert set(dec_ok.keys()) == _STAGE_DECISION_REQUIRED_KEYS
    assert dec_ok["model_key"] == "protenix"
    assert dec_ok["backend"] == "colabfold_cuda"
    assert dec_ok["eligibility_status"] == "supported"
    assert dec_ok["weight_keys"] == ["protenix2"]
    assert dec_ok["common_asset_roles"] == ["protenix/common/components.cif"]
    assert dec_ok["image_role"] == "colabfold_cuda.sif"
    assert dec_ok["reason"] == []

    # 2. Local supported_but_absent (missing assets on local target)
    res_abs = resolve_workflow_colabfold_cuda_flags(
        "protenix",
        {},
        container_root=empty_containers,
        weights_root=empty_weights,
        require_installed=True,
        target_kind="local",
    )
    dec_abs = res_abs["stage_decisions"]["ProtenixPredict"]
    assert dec_abs["backend"] == "pytorch"
    assert dec_abs["eligibility_status"] == "supported_but_absent"
    assert dec_abs["image_role"] == "protenix.sif"
    assert dec_abs["weight_keys"] == []
    assert any("colabfold_cuda_sif_not_installed" in r for r in dec_abs["reason"])

    # 3. Preview (not_yet_placed, provisional=True, never consults controller disk)
    res_prev = resolve_workflow_colabfold_cuda_flags(
        "protenix",
        {},
        container_root=empty_containers,
        weights_root=empty_weights,
        require_installed=False,
        target_kind="preview",
    )
    assert res_prev["placement"] == {
        "target_kind": "preview",
        "target_id": None,
        "provisional": True,
        "availability_checked": False,
    }
    dec_prev = res_prev["stage_decisions"]["ProtenixPredict"]
    assert dec_prev["backend"] == "colabfold_cuda"
    assert dec_prev["eligibility_status"] == "not_yet_placed"
    assert "colabfold_cuda_container_path" not in res_prev["params_updates"]
    assert "colabfold_cuda_weights" not in res_prev["params_updates"]

    # 4. Explicit opt-out (disabled, independent of target inventory)
    res_dis = resolve_workflow_colabfold_cuda_flags(
        "protenix",
        {"runtime_backend": "pytorch"},
        container_root=containers,
        weights_root=weights,
        require_installed=True,
    )
    dec_dis = res_dis["stage_decisions"]["ProtenixPredict"]
    assert dec_dis["backend"] == "pytorch"
    assert dec_dis["eligibility_status"] == "disabled"
    assert dec_dis["reason"] == ["explicit_pytorch_backend_requested"]

    # 5. Scientific fallback (not_supported, distinct from disabled & supported_but_absent)
    res_ns = resolve_workflow_colabfold_cuda_flags(
        "protenix",
        {"protenix_use_template": True},
        container_root=containers,
        weights_root=weights,
        require_installed=True,
    )
    dec_ns = res_ns["stage_decisions"]["ProtenixPredict"]
    assert dec_ns["backend"] == "pytorch"
    assert dec_ns["eligibility_status"] == "not_supported"
    assert "protenix_templates_or_anchor_require_pytorch" in dec_ns["reason"]

    # 6. Unrelated workflow unchanged (empty stage_decisions and params_updates)
    for unrelated in ("boltzgen", "bindcraft2", "caliby", "nanopore"):
        res_u = resolve_workflow_colabfold_cuda_flags(
            unrelated, {}, container_root=containers, weights_root=weights, require_installed=True
        )
        assert res_u["stage_decisions"] == {}
        assert res_u["eligible_models"] == []
        assert res_u["params_updates"] == {}


def test_r104_null_false_zero_omitted_and_repeated_key_never_unions(tmp_path: Path):
    from model_registry import native_checkpoint_dependencies
    from services.colabfold_cuda_policy import resolve_stage_colabfold_cuda_decision, scoped_stage_decisions

    containers, weights = _install_fake_cf_assets(tmp_path)

    # Omitted / null / default (1.0) guidance_w stays colabfold_cuda, while zero (0 / 0.0)
    # is NEVER silently treated as omitted (CFG guidance != 1.0 routes to PyTorch).
    for gw_ok in (None, False, 1, 1.0, "1.0"):
        p = {} if gw_ok is None else {"guidance_w": gw_ok}
        res = resolve_workflow_colabfold_cuda_flags(
            "rfd4_proteina",
            p,
            mode="generate",
            container_root=containers,
            weights_root=weights,
            require_installed=True,
        )
        assert res["stage_decisions"]["RunRFD4Proteina"]["backend"] == "colabfold_cuda", gw_ok
        assert res["stage_decisions"]["RunRFD4Proteina"]["eligibility_status"] == "supported"
    for gw_zero in (0, 0.0, "0"):
        res_z = resolve_workflow_colabfold_cuda_flags(
            "rfd4_proteina",
            {"guidance_w": gw_zero},
            mode="generate",
            container_root=containers,
            weights_root=weights,
            require_installed=True,
        )
        assert res_z["stage_decisions"]["RunRFD4Proteina"]["backend"] == "pytorch", gw_zero
        assert res_z["stage_decisions"]["RunRFD4Proteina"]["eligibility_status"] == "not_supported"
        assert "rfd4p_cfg_guidance_requires_pytorch" in res_z["stage_decisions"]["RunRFD4Proteina"]["reason"]

    # Repeated model key in one workflow: antibody_denovo has BOTH PredictTargetComplex (boltz2)
    # and BatchBoltzValidation (boltz2). When PredictTargetComplex requires affinity (PyTorch)
    # while BatchBoltzValidation stays native CF, policy MUST keep stage_decisions distinct
    # and NEVER union incompatible choices into use_colabfold_cuda_boltz2=True.
    res_rep = resolve_workflow_colabfold_cuda_flags(
        "antibody_denovo",
        {"target_protein_seq": "MKTLL", "structure_validator": "boltz2"},
        mode="antibody_denovo_pipeline",
        container_root=containers,
        weights_root=weights,
        require_installed=True,
        stage_overrides={
            "PredictTargetComplex": {"boltz_predict_affinity": True},
        },
    )
    decs = res_rep["stage_decisions"]
    assert "PredictTargetComplex" in decs and "BatchBoltzValidation" in decs
    assert decs["PredictTargetComplex"]["model_key"] == "boltz2"
    assert decs["BatchBoltzValidation"]["model_key"] == "boltz2"
    assert decs["PredictTargetComplex"]["backend"] == "pytorch"
    assert decs["PredictTargetComplex"]["eligibility_status"] == "not_supported"
    assert decs["BatchBoltzValidation"]["backend"] == "colabfold_cuda"
    assert decs["BatchBoltzValidation"]["eligibility_status"] == "supported"
    # Global per-model flag MUST NOT be True when one occurrence is PyTorch
    assert res_rep["params_updates"]["use_colabfold_cuda_boltz2"] is False
    assert "boltz2" not in res_rep["active_models"]

    # Downstream stage consumers read exact per-stage decisions via scoped_stage_decisions
    with scoped_stage_decisions(decs):
        assert resolve_stage_colabfold_cuda_decision("PredictTargetComplex", {})["backend"] == "pytorch"
        assert resolve_stage_colabfold_cuda_decision("BatchBoltzValidation", {})["backend"] == "colabfold_cuda"
        pt_deps, _ = native_checkpoint_dependencies("PredictTargetComplex", {})
        cf_deps, _ = native_checkpoint_dependencies("BatchBoltzValidation", {})
        assert all(not d.relative_path.startswith("colabfold_cuda/") for d in pt_deps)
        assert "colabfold_cuda/af3am-boltz2" in {d.relative_path for d in cf_deps}


def test_r104_non_target_controller_inventory_does_not_change_remote_or_preview_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from types import SimpleNamespace
    from services import nextflow as nf_service
    from services.gpu_orchestrator import _resolve_colabfold_cuda_vram_model

    populated_c, populated_w = _install_fake_cf_assets(tmp_path / "populated")
    empty_c = tmp_path / "empty_c"
    empty_w = tmp_path / "empty_w"
    empty_c.mkdir()
    empty_w.mkdir()

    results = []
    for label, c_dir, w_dir in (("populated", populated_c, populated_w), ("empty", empty_c, empty_w)):
        monkeypatch.setattr("paths.get_container_dir", lambda c=c_dir: c)
        monkeypatch.setattr("paths.get_weights_root", lambda w=w_dir: w)
        monkeypatch.setattr("paths.get_results_dir", lambda: tmp_path)

        out_dir = tmp_path / f"out_{label}"
        out_dir.mkdir(exist_ok=True)
        req_file = out_dir / "cm_request_v1.json"
        req_file.write_text(
            json.dumps({
                "backend": "bioemu2_ensemble",
                "feature_policy": {
                    "mode": "features_disabled_control_v1",
                    "protein_msa_enabled": False,
                    "templates_enabled": False,
                    "rna_msa_enabled": False,
                },
                "bioemu2": {"physicality_filter_mode": "no_filter"},
                "frustratometer_requiredness": "optional",
                "sequence": "MKTAYIAKQRQISFVK",
                "sequence_name": "ubq",
            }),
            encoding="utf-8",
        )

        # 1. Remote target job compilation
        remote_job = SimpleNamespace(
            id="job-remote-1",
            model_id="conformational_mapping",
            mode="map",
            execution_target_id="remote-h100",
            params={"cm_request_path": str(req_file), "gpu_id": 0},
            provenance={},
        )
        remote_inv = nf_service.compile_job_nextflow_invocation(remote_job, dict(remote_job.params), str(out_dir))
        remote_deps = sorted({
            (d.kind, d.relative_path)
            for d in remote_inv.execution_plan.metadata.dependencies
        })

        # 2. Preview compilation (no execution_target_id, _preview_only=True)
        preview_job = SimpleNamespace(
            id="job-preview-1",
            model_id="conformational_mapping",
            mode="map",
            execution_target_id=None,
            params={"cm_request_path": str(req_file)},
            provenance={},
        )
        preview_inv = nf_service.compile_job_nextflow_invocation(
            preview_job, dict(preview_job.params), str(out_dir), _preview_only=True
        )
        preview_deps = sorted({
            (d.kind, d.relative_path)
            for d in preview_inv.execution_plan.metadata.dependencies
        })

        # 3. GPU orchestrator VRAM model for remote target
        vram_model = _resolve_colabfold_cuda_vram_model(
            "conformational_mapping",
            {"cm_request_path": str(req_file), "execution_target_id": "remote-h100"},
            mode="map",
            sequence_length=300,
        )

        # 4. Direct policy check with remote target
        pol_remote = resolve_workflow_colabfold_cuda_flags(
            "conformational_mapping",
            {"cm_request_path": str(req_file)},
            mode="map",
            target_kind="remote",
            target_id="remote-h100",
        )
        results.append({
            "remote_flag": remote_inv.native_parameters.get("use_colabfold_cuda_bioemu2"),
            "remote_deps": remote_deps,
            "remote_has_local_sif": "colabfold_cuda_container_path" in remote_inv.native_parameters,
            "preview_flag": preview_inv.native_parameters.get("use_colabfold_cuda_bioemu2"),
            "preview_deps": preview_deps,
            "vram_model": vram_model,
            "stage_decisions": pol_remote["stage_decisions"],
        })

    assert results[0] == results[1]
    assert results[0]["remote_flag"] is True
    assert results[0]["preview_flag"] is True
    assert results[0]["remote_has_local_sif"] is False
    assert results[0]["vram_model"] == "bioemu2"
    assert ("image", "colabfold_cuda.sif") in results[0]["remote_deps"]
    assert ("weights", "colabfold_cuda/af3am-bioemu2") in results[0]["remote_deps"]
    assert results[0]["stage_decisions"]["CanonicalBioEmu2Ensemble"]["postprocessor_roles"] == [
        "pytorch_frustratometer.sif"
    ]


def test_r104_scoped_workflow_policy_reuses_and_recomputes_on_input_or_target_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from types import SimpleNamespace
    from services import colabfold_cuda_policy as cf_pol
    from services import nextflow as nf_service

    containers, weights = _install_fake_cf_assets(tmp_path)
    monkeypatch.setattr("paths.get_container_dir", lambda: containers)
    monkeypatch.setattr("paths.get_weights_root", lambda: weights)
    monkeypatch.setattr("paths.get_results_dir", lambda: tmp_path)

    out_dir = tmp_path / "reuse_cm"
    out_dir.mkdir()
    req_file = out_dir / "cm_request_v1.json"
    req_file.write_text(
        json.dumps({
            "backend": "bioemu2_ensemble",
            "feature_policy": {
                "mode": "features_disabled_control_v1",
                "protein_msa_enabled": False,
                "templates_enabled": False,
                "rna_msa_enabled": False,
            },
            "bioemu2": {"physicality_filter_mode": "no_filter"},
            "sequence": "MKTAYIAKQRQISFVK",
            "sequence_name": "ubq",
        }),
        encoding="utf-8",
    )
    base_params = {"cm_request_path": str(req_file), "gpu_id": 0}
    decision = cf_pol.resolve_workflow_colabfold_cuda_flags(
        "conformational_mapping",
        base_params,
        mode="map",
        container_root=containers,
        weights_root=weights,
        require_installed=True,
        target_kind="local",
    )
    merged_params = {**base_params, **decision["params_updates"]}
    cache_key = f"job-reuse-1:{cf_pol.compute_policy_input_fingerprint('conformational_mapping', merged_params, mode='map', target_kind='local', target_id=None)}"

    calls: list[tuple[str | None, str | None]] = []
    real_resolve = cf_pol.resolve_workflow_colabfold_cuda_flags

    def _counting_resolve(*args, **kwargs):
        calls.append((kwargs.get("target_kind"), kwargs.get("target_id")))
        return real_resolve(*args, **kwargs)

    monkeypatch.setattr(cf_pol, "resolve_workflow_colabfold_cuda_flags", _counting_resolve)

    job_local = SimpleNamespace(
        id="job-reuse-1",
        model_id="conformational_mapping",
        mode="map",
        execution_target_id=None,
        params=dict(merged_params),
        provenance={},
    )
    # Same inputs & target -> ZERO recomputation inside compile_job_nextflow_invocation
    with cf_pol.scoped_workflow_policy_decision(cache_key, decision):
        inv1 = nf_service.compile_job_nextflow_invocation(job_local, dict(merged_params), str(out_dir))
        assert inv1.native_parameters.get("use_colabfold_cuda_bioemu2") is True
        assert len(calls) == 0

        # Deliberate target change -> cache key misses -> recomputes!
        job_remote = SimpleNamespace(
            id="job-reuse-1",
            model_id="conformational_mapping",
            mode="map",
            execution_target_id="remote-h100",
            params=dict(merged_params),
            provenance={},
        )
        inv2 = nf_service.compile_job_nextflow_invocation(job_remote, dict(merged_params), str(out_dir))
        assert inv2.native_parameters.get("use_colabfold_cuda_bioemu2") is True
        assert calls == [("remote", "remote-h100")]

        # Deliberate input change (opt-out) -> cache key misses -> recomputes!
        opt_out_params = {**merged_params, "runtime_backend": "pytorch"}
        inv3 = nf_service.compile_job_nextflow_invocation(job_local, opt_out_params, str(out_dir))
        assert inv3.native_parameters.get("use_colabfold_cuda_bioemu2") is False
        assert len(calls) == 2


# ---------------------------------------------------------------------------
# R1.10 / C1.10 — RFD4 nested option policy, seed/zero handling & mixed backend
# ---------------------------------------------------------------------------


def test_c110_rfd4_nested_fresh_saved_resumed_seed_zero_and_mixed_backend(tmp_path: Path):
    """C1.10: Compare freshly authored, saved, and resumed RFD4 requests, including
    legacy seed handling, omitted/null/zero values, nested saved-state/resume/pair-condition/
    metric options, mixed backend (PyTorch generator + native Protenix refold validator),
    and module policy CLI parity.
    """
    import subprocess
    from services.colabfold_cuda_policy import resolve_rfd4_stage_policy

    containers, weights = _install_fake_cf_assets(tmp_path)
    policy_script = REPO_ROOT / "platform" / "api" / "services" / "colabfold_cuda_policy.py"

    base_req = {
        "mode": "generate",
        "input": {
            "kind": "unconditional",
            "name": "mono40",
            "chains": [{"chain_id": "A", "min_length": 40, "max_length": 40}],
        },
        "settings": {"num_replicates": 2, "seed": 0},
    }

    # 1. Fresh inline vs saved prepared request JSON vs resumed closure dir -> identical decisions & CLI parity
    prepared_file = tmp_path / "saved_request.json"
    prepared_file.write_text(json.dumps({"request": base_req, "oracle_runtime": {}}), encoding="utf-8")
    closure_dir = tmp_path / "resumed_closure"
    closure_dir.mkdir()
    (closure_dir / "request.json").write_text(json.dumps({"request": base_req, "oracle_runtime": {}}), encoding="utf-8")

    fresh_res = resolve_workflow_colabfold_cuda_flags("rfd4_proteina", {"rfd4_request": base_req}, container_root=containers, weights_root=weights)
    saved_res = resolve_workflow_colabfold_cuda_flags("rfd4_proteina", {"rfd4_prepared_request": str(prepared_file)}, container_root=containers, weights_root=weights)
    resumed_res = resolve_workflow_colabfold_cuda_flags("rfd4_proteina", {"rfd4_input_closure": str(closure_dir)}, container_root=containers, weights_root=weights)

    for res, expected_src in ((fresh_res, "inline"), (saved_res, "prepared_file"), (resumed_res, "closure_dir")):
        dec = res["stage_decisions"]["RunRFD4Proteina"]
        assert dec["backend"] == "colabfold_cuda"
        assert dec["eligibility_status"] == "supported"
        assert dec["weight_keys"] == ["rfd4p"]
        assert dec["effective_options"]["stage_role"] == "generator"
        assert dec["effective_options"]["request_source"] == expected_src
        assert dec["effective_options"]["seed"] == 0
        assert dec["effective_options"]["seed_source"] == "settings.seed"
        assert "RunRFD4ProteinaRefold" not in res["stage_decisions"]

    cli_ok = subprocess.run([sys.executable, str(policy_script), "--check-rfd4-request", str(prepared_file)], check=True, capture_output=True, text=True)
    assert json.loads(cli_ok.stdout)["use_colabfold_cuda"] is True

    # 2. Legacy seed handling & omitted/null/False/zero distinctions
    legacy_seed_zero = resolve_rfd4_stage_policy({"seed": 0, "rfd4_request": {"mode": "generate", "input": base_req["input"]}})
    assert legacy_seed_zero["reasons"] == []
    assert legacy_seed_zero["effective_options"]["seed"] == 0
    assert legacy_seed_zero["effective_options"]["seed_source"] == "legacy_seed"

    canonical_beats_legacy = resolve_rfd4_stage_policy({"seed": 99, "rfd4_request": base_req})
    assert canonical_beats_legacy["effective_options"]["seed"] == 0
    assert canonical_beats_legacy["effective_options"]["seed_source"] == "settings.seed"

    omitted_seed = resolve_rfd4_stage_policy({"rfd4_request": {"mode": "generate", "input": base_req["input"], "settings": {"seed": None}}})
    assert omitted_seed["reasons"] == []
    assert omitted_seed["effective_options"]["seed"] is None
    assert omitted_seed["effective_options"]["seed_source"] == "omitted"

    # Omitted / null / False / 0 benign values stay colabfold_cuda
    benign_req = {
        **base_req,
        "resume_slot": None,
        "adapter_slot": None,
        "metric_extensions": [],
        "settings": {
            "seed": 0,
            "search": {"save_states": False, "save_rollouts": False, "checkpoints": None, "resume_seed": None},
            "generation": {"args": {"guidance_w": None, "save_trajectory_every": 0}},
        },
        "input": {
            "kind": "condition_spec",
            "examples": [{"name": "ex1", "sources": [{"slot": "s0"}], "pair_conditions": []}],
            "global_args": {"assembly_id": "1"},
        },
    }
    assert colabfold_cuda_fallback_reasons("rfd4_proteina", {"rfd4_request": benign_req}) == []

    # 3. Every nested saved-state, resume (including resume_seed=0!), pair-condition, guidance_w=0, and metric option routes to PyTorch
    nested_fallback_cases = [
        ("save_states", {**base_req, "settings": {"search": {"save_states": True}}}, "rfd4p_saved_states_require_pytorch"),
        ("save_rollouts", {**base_req, "settings": {"search": {"save_rollouts": True}}}, "rfd4p_saved_rollouts_require_pytorch"),
        ("resume_seed_zero", {**base_req, "settings": {"search": {"resume_seed": 0}}}, "rfd4p_search_resume_seed_requires_pytorch"),
        ("checkpoints", {**base_req, "settings": {"search": {"checkpoints": {"step_5": {"metrics": ["m1"]}}}}}, "rfd4p_beam_search_requires_pytorch"),
        ("resume_slot", {**base_req, "resume_slot": "state_0"}, "rfd4p_search_resume_requires_pytorch"),
        ("adapter_slot", {**base_req, "adapter_slot": "lora_0"}, "rfd4p_adapter_requires_pytorch"),
        ("metric_extensions", {**base_req, "metric_extensions": [{"name": "ext"}]}, "rfd4p_metric_extensions_require_pytorch"),
        ("nested_guidance_w_zero", {**base_req, "settings": {"generation": {"args": {"guidance_w": 0}}}}, "rfd4p_cfg_guidance_requires_pytorch"),
        ("save_trajectory_every_pos", {**base_req, "settings": {"generation": {"args": {"save_trajectory_every": 5}}}}, "rfd4p_trajectory_saving_requires_pytorch"),
        ("pair_conditions", {**base_req, "input": {"kind": "condition_spec", "examples": [{"name": "e1", "sources": [{"slot": "s0"}], "pair_conditions": [{"left": "A1", "right": "A5", "value": "PAIR"}]}]}}, "rfd4p_pair_conditions_require_pytorch"),
        ("nested_assembly_2", {**base_req, "input": {"kind": "condition_spec", "examples": [{"name": "e1", "sources": [{"slot": "s0"}]}], "global_args": {"assembly_id": "2"}}}, "rfd4p_non_unit_assembly_requires_pytorch:2"),
        ("developability_profile", {**base_req, "providers": {"inline_metrics": {"profile": "developability_metrics"}}}, "rfd4p_external_evaluator_profile_requires_pytorch:developability_metrics"),
        ("foldseek_tag", {**base_req, "settings": {"metrics_tags": ["foldseek_novelty"]}}, "rfd4p_external_evaluator_tag_requires_pytorch:foldseek_novelty"),
    ]
    for label, nested_req, expected_reason in nested_fallback_cases:
        f_req = tmp_path / f"nested_{label}.json"
        f_req.write_text(json.dumps({"request": nested_req, "oracle_runtime": {}}), encoding="utf-8")
        reasons_inline = colabfold_cuda_fallback_reasons("rfd4_proteina", {"rfd4_request": nested_req})
        reasons_saved = colabfold_cuda_fallback_reasons("rfd4_proteina", {"rfd4_prepared_request": str(f_req)})
        assert expected_reason in reasons_inline, (label, reasons_inline)
        assert reasons_saved == reasons_inline, label
        cli_out = json.loads(
            subprocess.run([sys.executable, str(policy_script), "--check-rfd4-request", str(f_req)], check=True, capture_output=True, text=True).stdout
        )
        assert cli_out["use_colabfold_cuda"] is False, label
        assert expected_reason in cli_out["reasons"], (label, cli_out)

    # 4. Mixed backend job: PyTorch RFD4 generator + native colabfold_cuda Protenix V2 refold validator
    mixed_req = {
        **base_req,
        "settings": {"num_replicates": 2, "seed": 0, "metrics_tags": ["unconditional_refolding"]},
    }
    mixed_res = resolve_workflow_colabfold_cuda_flags(
        "rfd4_proteina", {"rfd4_request": mixed_req}, container_root=containers, weights_root=weights, require_installed=True
    )
    decs = mixed_res["stage_decisions"]
    assert set(decs.keys()) == {"RunRFD4Proteina", "RunRFD4ProteinaRefold"}
    assert decs["RunRFD4Proteina"]["backend"] == "pytorch"
    assert decs["RunRFD4Proteina"]["image_role"] == "rfd4_proteina.sif"
    assert decs["RunRFD4Proteina"]["effective_options"]["stage_role"] == "generator"
    assert decs["RunRFD4Proteina"]["weight_keys"] == []
    # Independent refold validator runs natively on colabfold_cuda without implying native generation!
    assert decs["RunRFD4ProteinaRefold"]["model_key"] == "protenix"
    assert decs["RunRFD4ProteinaRefold"]["backend"] == "colabfold_cuda"
    assert decs["RunRFD4ProteinaRefold"]["image_role"] == "colabfold_cuda.sif"
    assert decs["RunRFD4ProteinaRefold"]["weight_keys"] == ["protenix2"]
    assert decs["RunRFD4ProteinaRefold"]["common_asset_roles"] == ["protenix/common/components.cif"]
    assert decs["RunRFD4ProteinaRefold"]["effective_options"]["stage_role"] == "refold"
    assert decs["RunRFD4ProteinaRefold"]["effective_options"]["optional"] is True
    assert mixed_res["params_updates"]["use_colabfold_cuda_rfd4_proteina"] is False
    assert mixed_res["params_updates"]["use_colabfold_cuda_protenix"] is True
    assert "use_colabfold_cuda" not in mixed_res["params_updates"]
    assert mixed_res["active_models"] == ["protenix"]

    # Opting out of Protenix independently disables ONLY the refold validator stage
    mixed_optout = resolve_workflow_colabfold_cuda_flags(
        "rfd4_proteina",
        {"rfd4_request": mixed_req, "use_colabfold_cuda_protenix": False},
        container_root=containers,
        weights_root=weights,
        require_installed=True,
    )
    assert mixed_optout["stage_decisions"]["RunRFD4Proteina"]["eligibility_status"] == "not_supported"
    assert mixed_optout["stage_decisions"]["RunRFD4ProteinaRefold"]["eligibility_status"] == "disabled"
    assert mixed_optout["stage_decisions"]["RunRFD4ProteinaRefold"]["backend"] == "pytorch"

    # 5. Evaluate mode with Protenix refold keeps evaluation (PyTorch) and refold (colabfold_cuda) independent
    eval_mixed_req = {
        "mode": "evaluate",
        "input": {"kind": "annotated", "slots": ["s0"]},
        "settings": {"metrics_tags": ["unconditional_refolding"]},
    }
    eval_res = resolve_workflow_colabfold_cuda_flags(
        "rfd4_proteina", {"rfd4_request": eval_mixed_req}, mode="evaluate", container_root=containers, weights_root=weights
    )
    assert eval_res["stage_decisions"]["RunRFD4Proteina"]["effective_options"]["stage_role"] == "evaluation"
    assert eval_res["stage_decisions"]["RunRFD4Proteina"]["backend"] == "pytorch"
    assert eval_res["stage_decisions"]["RunRFD4ProteinaRefold"]["effective_options"]["stage_role"] == "refold"
    assert eval_res["stage_decisions"]["RunRFD4ProteinaRefold"]["backend"] == "colabfold_cuda"

    # 6. modules/rfd4_proteina.nf delegates nested request eligibility to colabfold_cuda_policy.py
    nf_src = (REPO_ROOT / "modules" / "rfd4_proteina.nf").read_text(encoding="utf-8")
    assert "colabfold_cuda_policy.py" in nf_src
    assert "--check-rfd4-request" in nf_src
