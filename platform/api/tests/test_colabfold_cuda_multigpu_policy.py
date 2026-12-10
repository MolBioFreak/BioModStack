"""Unit tests for generalized multi-GPU sharding and colabfold-cuda routing policy."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from migrations.add_jobs_assigned_gpus import migrate_add_jobs_assigned_gpus
from services.colabfold_cuda_policy import (
    colabfold_cuda_fallback_reasons,
    colabfold_cuda_required_weight_keys,
    colabfold_cuda_weights_ready,
    estimate_mg_shm_bytes,
    should_use_colabfold_cuda,
)
from services.execution_ownership import (
    SCHEDULER_GPU_ASSIGNMENT_PARAM,
    attach_scheduler_gpu_assignment,
    release_scheduler_gpu_assignment,
)
from services.gpu_orchestrator import GPUState, JobInfo, estimate_vram, pack_jobs_to_gpu_sets, pack_jobs_to_gpus
from services.sharded_gpu_policy import (
    parse_strict_gpu_count,
    resolve_assigned_gpu_ids,
    resolve_requested_gpu_count,
    resolve_sharded_per_gpu_vram_mb,
)


def test_parse_strict_gpu_count_bounds_and_types():
    assert parse_strict_gpu_count(None, param_name="protenix_gpu_count") == 1
    assert parse_strict_gpu_count(4, param_name="protenix_gpu_count") == 4
    assert parse_strict_gpu_count("8", param_name="protenix_gpu_count") == 8
    for bad in (True, False, 0, 17, "0", "17", "abc", 2.5):
        with pytest.raises(ValueError):
            parse_strict_gpu_count(bad, param_name="protenix_gpu_count", minimum=1, maximum=16)


def test_resolve_requested_gpu_count_all_models():
    assert resolve_requested_gpu_count("protenix", {"protenix_gpu_count": 4}) == 4
    assert resolve_requested_gpu_count("boltz2", {"boltz_gpu_count": 8}) == 8
    assert resolve_requested_gpu_count("esmfold2", {"esmfold2_gpu_count": 2}) == 2
    assert resolve_requested_gpu_count("opendde", {"opendde_cp_size": 4}) == 4
    assert resolve_requested_gpu_count("boltz_cp_experimental", {"bcp_size_cp": 8}) == 8
    assert resolve_requested_gpu_count("structure_prediction", {"pred_method": "protenix", "protenix_gpu_count": 4}) == 4
    assert resolve_requested_gpu_count("structure_prediction", {"pred_method": "boltz_protenix", "boltz_gpu_count": 2, "protenix_gpu_count": 8}) == 8
    assert resolve_requested_gpu_count("conformational_mapping", {"cm_request": {"protenix": {"gpu_count": 4}}}) == 4


def test_resolve_assigned_gpu_ids_precedence():
    job = SimpleNamespace(
        assigned_gpus=[0, 1, 2, 3],
        assigned_gpu=0,
        provenance={"remote_execution_assignment": {"gpu_indices": [2, 3]}},
    )
    assert resolve_assigned_gpu_ids(job) == [0, 1, 2, 3]
    remote_only = SimpleNamespace(
        assigned_gpus=None,
        assigned_gpu=2,
        provenance={"remote_execution_assignment": {"gpu_indices": [2, 3]}},
    )
    assert resolve_assigned_gpu_ids(remote_only) == [2, 3]
    legacy = SimpleNamespace(assigned_gpus=None, assigned_gpu=1, provenance=None)
    assert resolve_assigned_gpu_ids(legacy) == [1]


def test_estimate_vram_shards_activations_not_base_weights():
    v1 = estimate_vram("protenix", 2000, {"protenix_gpu_count": 1})
    v4 = estimate_vram("protenix", 2000, {"protenix_gpu_count": 4})
    v8 = estimate_vram("protenix", 2000, {"protenix_gpu_count": 8})
    assert v8 < v4 < v1
    # Weights stay replicated: per-GPU VRAM must stay strictly above base weight floor
    assert resolve_sharded_per_gpu_vram_mb(8000, 16000, 4) == 8000 + 4000 + 768


def test_pack_jobs_to_gpu_sets_allocates_multiple_gpus_atomically():
    now = datetime.utcnow()
    gpus = [
        GPUState(index=i, name="RTX PRO 6000", memory_used_mb=500, memory_total_mb=96000, memory_free_mb=95500, utilization=0, temperature=40)
        for i in range(4)
    ]
    job_4gpu = JobInfo(
        id="j4", name="big_myosin", model_type="protenix", vram_estimate_mb=20000,
        sequence_length=4000, priority=10, pinned_gpu=None, created_at=now, required_gpus=4,
    )
    job_1gpu = JobInfo(
        id="j1", name="small", model_type="protenix", vram_estimate_mb=6000,
        sequence_length=400, priority=1, pinned_gpu=None, created_at=now, required_gpus=1,
    )
    cfg = {"global": {"target_vram_fill": 0.85}, "overrides": {}, "locks": {}}
    sets = pack_jobs_to_gpu_sets([job_4gpu, job_1gpu], gpus, 0.85, cfg)
    assert sets[0][0].id == "j4"
    assert sets[0][1] == [0, 1, 2, 3]
    assert sets[1][0].id == "j1"
    assert len(sets[1][1]) == 1

    # Single-GPU wrapper remains backward compatible
    legacy = pack_jobs_to_gpus([job_1gpu], gpus, 0.85, cfg)
    assert legacy == [(job_1gpu, 0)]

    # Insufficient GPU count blocks atomic multi-GPU job
    blocked = pack_jobs_to_gpu_sets([job_4gpu], gpus[:2], 0.85, cfg)
    assert blocked == []


def test_execution_ownership_preserves_single_gpu_schema_and_supports_multi_gpu():
    single = attach_scheduler_gpu_assignment({"protenix_n_sample": 5}, 0)
    assert single["gpu_id"] == 0
    assert "gpu_ids" not in single
    assert set(single[SCHEDULER_GPU_ASSIGNMENT_PARAM].keys()) == {
        "schema", "assigned_gpu", "original_gpu_id_present", "original_gpu_id"
    }
    assert release_scheduler_gpu_assignment(single) == {"protenix_n_sample": 5}

    multi = attach_scheduler_gpu_assignment({"protenix_n_sample": 5}, [0, 1, 2, 3])
    assert multi["gpu_id"] == 0
    assert multi["gpu_ids"] == "0,1,2,3"
    assert multi[SCHEDULER_GPU_ASSIGNMENT_PARAM]["assigned_gpus"] == [0, 1, 2, 3]
    assert release_scheduler_gpu_assignment(multi) == {"protenix_n_sample": 5}


def test_migration_55_add_jobs_assigned_gpus_is_idempotent(tmp_path: Path):
    db_path = tmp_path / "m55.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE jobs (id VARCHAR(36) PRIMARY KEY, assigned_gpu INTEGER)")
    migrate_add_jobs_assigned_gpus(db_path)
    migrate_add_jobs_assigned_gpus(db_path)
    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info('jobs')").fetchall()}
    assert "assigned_gpus" in cols


def test_colabfold_cuda_fallback_predicates_all_six_models(tmp_path: Path):
    # Eligible fast-path defaults
    assert colabfold_cuda_fallback_reasons("protenix", {"protenix_gpu_count": 4}) == []
    assert colabfold_cuda_fallback_reasons("boltz2", {"boltz_gpu_count": 4}) == []
    assert colabfold_cuda_fallback_reasons("esmfold2", {"esmfold2_gpu_count": 2}) == []
    assert colabfold_cuda_fallback_reasons("opendde", {"opendde_cp_size": 1}) == []
    assert colabfold_cuda_fallback_reasons("bioemu2", {"mode": "equilibrium", "physicality_filter_mode": "none"}) == []
    assert colabfold_cuda_fallback_reasons("rfd4_proteina", {"mode": "generate"}) == []

    # Automatic fallbacks to PyTorch SIF
    assert "protenix_constraints_require_pytorch" in colabfold_cuda_fallback_reasons("protenix", {"constraint": [{"a": 1}]})
    assert "boltz2_affinity_head_requires_pytorch" in colabfold_cuda_fallback_reasons("boltz2", {"boltz_predict_affinity": True})
    assert "boltz2_potentials_or_force_constraints_require_pytorch" in colabfold_cuda_fallback_reasons("boltz2", {"boltz_use_potentials": True})
    assert "opendde_multigpu_cp_requires_opendde_sif" in colabfold_cuda_fallback_reasons("opendde", {"opendde_cp_size": 2})
    assert "opendde_backbone_design_requires_opendde_sif" in colabfold_cuda_fallback_reasons("opendde", {"opendde_masked_chains": ["A"]})
    assert any("physicality_filter" in r for r in colabfold_cuda_fallback_reasons("bioemu2", {"physicality_filter_mode": "high_quality"}))
    assert any("steered_propagation" in r for r in colabfold_cuda_fallback_reasons("bioemu2", {"mode": "propagation", "sampler_preset": "edm_gd"}))
    assert "esmfold2_distogram_conditioning_requires_pytorch" in colabfold_cuda_fallback_reasons("esmfold2", {"distogram_conditioning": "x"})
    assert "rfd4p_cfg_guidance_requires_pytorch" in colabfold_cuda_fallback_reasons("rfd4_proteina", {"guidance_w": 2.0})
    assert "rfd4p_protenix_oracle_requires_pytorch" in colabfold_cuda_fallback_reasons("rfd4_proteina", {"oracle_parameter_family": "protenix"})
    assert colabfold_cuda_fallback_reasons("rosettafold3", {})  # Skipped model

    # Weight readiness & SHM estimate
    assert colabfold_cuda_required_weight_keys("esmfold2", {"model_variant": "full"}) == ["esmc", "esmfold2_1"]
    assert colabfold_cuda_required_weight_keys("esmfold2", {"model_variant": "fast"}) == ["esmc", "esmfold2_1_fast"]
    ok, missing = colabfold_cuda_weights_ready(tmp_path, ["protenix2"])
    assert not ok and missing
    use_cf, reasons = should_use_colabfold_cuda("protenix", {}, container_root=tmp_path, weights_root=tmp_path)
    assert not use_cf and "colabfold_cuda_sif_not_installed" in reasons
    assert estimate_mg_shm_bytes(4000, 5, 4) == 3 * 4000 * 4000 * 4 * 5


def test_model_registry_compact_cf_checkpoint_dependencies():
    from model_registry import native_checkpoint_dependencies

    px_cf, px_blockers = native_checkpoint_dependencies("ProtenixPredict", {"use_colabfold_cuda": True})
    assert not px_blockers
    assert {d.relative_path for d in px_cf} == {
        "colabfold_cuda/af3am-protenix2",
        "protenix/common/components.cif",
    }

    bz_cf, bz_blockers = native_checkpoint_dependencies("RunBoltz", {"use_colabfold_cuda": True})
    assert not bz_blockers
    assert {d.relative_path for d in bz_cf} == {
        "colabfold_cuda/af3am-boltz2",
        "protenix/common/components.cif",
    }

    od_1, _ = native_checkpoint_dependencies("OpenDDEPredict", {"use_colabfold_cuda": True, "opendde_cp_size": 1})
    assert {d.relative_path for d in od_1} == {
        "colabfold_cuda/af3am-opendde_v2",
        "opendde/common/components.cif",
    }
    od_4, _ = native_checkpoint_dependencies("OpenDDEPredict", {"use_colabfold_cuda": True, "opendde_cp_size": 4})
    assert "opendde/checkpoint/opendde_v2.pt" in {d.relative_path for d in od_4}

    bio_cf, _ = native_checkpoint_dependencies("CanonicalBioEmu2Ensemble", {"use_colabfold_cuda": True})
    assert {d.relative_path for d in bio_cf} == {"colabfold_cuda/af3am-bioemu2"}

    rfd_cf, _ = native_checkpoint_dependencies("RunRFD4Proteina", {"use_colabfold_cuda": True})
    assert {d.relative_path for d in rfd_cf} == {"colabfold_cuda.sif", "colabfold_cuda/model-rfd4p-int8"}


def test_component_adapter_emits_ext_gpu_ids_for_sharded_protenix_and_boltz(tmp_path: Path):
    import sys
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from scripts.lib.component_adapter import native_resource_config

    plan_dict = {
        "metadata": {
            "static_components": [
                {
                    "component_key": "protenix_predict",
                    "authority": "modules/protenix.nf:ProtenixPredict",
                    "name": "ProtenixPredict",
                    "selection_json": {"native_process": "ProtenixPredict", "labels": ["Protenix", "gpu"], "directives": []},
                    "resources_json": {
                        "cpus": {"value": 8},
                        "memory": {"value": "32 GB"},
                        "gpu": {"count": 4, "count_authority": "modules/protenix.nf:ProtenixPredict:protenix_gpu_count"},
                    },
                }
            ]
        },
    }
    resources = {
        "gpu_ids": [0, 1, 2, 3],
        "target_adapted": False,
        "required": {"cpus": 16, "memory_bytes": 64 * 1024**3},
        "compute": {"cpus": 16, "memory_bytes": 64 * 1024**3},
        "components": [{"component_key": "protenix_predict", "gpu_count": 4}],
    }
    cfg = native_resource_config(plan_dict, resources, str(tmp_path / "compute.lock"), repo_root)
    assert "maxForks = 1" in cfg
    assert "ext.gpu_ids = '0,1,2,3'" in cfg
    assert "BMS_ASSIGNED_GPU_IDS" in cfg
    assert "NCCL_ASYNC_ERROR_HANDLING" in cfg


def test_msa_policy_allows_colabfold_cuda_runtime_keys_and_excludes_from_boltz_msa():
    from biomodstack_msa_policy import apply_msa_policy
    from services.model_msa_handoff import boltz_msa_settings

    out = apply_msa_policy(
        "protenix",
        {
            "protenix_use_msa": False,
            "use_colabfold_cuda": True,
            "colabfold_cuda_container_path": "/mnt/store/runtime.sif",
            "colabfold_cuda_weights": "/mnt/weights/colabfold_cuda",
            "protenix_gpu_count": 4,
        },
    )
    assert out["colabfold_cuda_container_path"] == "/mnt/store/runtime.sif"
    assert out["colabfold_cuda_weights"] == "/mnt/weights/colabfold_cuda"
    assert out["protenix_gpu_count"] == 4

    with pytest.raises(ValueError, match="Unknown ColabFold MSA setting"):
        apply_msa_policy("protenix", {"colabfold_bogus_flag": True})

    b_msa = boltz_msa_settings(
        {
            "msa_provider": "colabfold_api",
            "boltz_use_msa": True,
            "boltz_gpu_count": 4,
            "colabfold_cuda_container_path": "/mnt/store/runtime.sif",
            "colabfold_cuda_weights": "/mnt/weights/colabfold_cuda",
        }
    )
    assert "boltz_gpu_count" not in b_msa
    assert "colabfold_cuda_weights" not in b_msa
    assert "colabfold_cuda_container_path" not in b_msa
    assert b_msa["boltz_use_msa"] is True


def test_structure_prediction_execution_plan_switches_image_and_weights_for_colabfold_cuda():
    from services.nextflow import compile_nextflow_invocation

    px = compile_nextflow_invocation(
        "protenix", "predict",
        {"sequence": "NLYIQWLKDGGPSSGRPPPS", "sequence_name": "t", "protenix_use_msa": False, "use_colabfold_cuda": True},
        "/tmp/out",
    )
    px_deps = {(d.kind, d.relative_path) for d in px.execution_plan.dependencies}
    assert ("image", "colabfold_cuda.sif") in px_deps
    assert ("image", "protenix.sif") not in px_deps
    assert ("weights", "colabfold_cuda/af3am-protenix2") in px_deps
    assert ("weights", "protenix/common/components.cif") in px_deps

    bz = compile_nextflow_invocation(
        "boltz2", "predict",
        {"sequence": "NLYIQWLKDGGPSSGRPPPS", "sequence_name": "t", "boltz_use_msa": False, "use_colabfold_cuda": True},
        "/tmp/out",
    )
    bz_deps = {(d.kind, d.relative_path) for d in bz.execution_plan.dependencies}
    assert ("image", "colabfold_cuda.sif") in bz_deps
    assert ("image", "boltz2.sif") not in bz_deps
    assert ("weights", "colabfold_cuda/af3am-boltz2") in bz_deps
    assert ("weights", "boltz") not in bz_deps

    ef = compile_nextflow_invocation(
        "esmfold2", "predict",
        {"sequence": "NLYIQWLKDGGPSSGRPPPS", "sequence_name": "t", "esmf_use_msa": False, "esmf_model_variant": "fast", "use_colabfold_cuda": True},
        "/tmp/out",
    )
    ef_deps = {(d.kind, d.relative_path) for d in ef.execution_plan.dependencies}
    assert ("image", "colabfold_cuda.sif") in ef_deps
    assert ("image", "esmfold2.sif") not in ef_deps
    assert ("weights", "colabfold_cuda/af3am-esmfold2_1_fast") in ef_deps
    assert ("weights", "colabfold_cuda/af3am-esmc") in ef_deps
    assert ("weights", "esmfold2") not in ef_deps
