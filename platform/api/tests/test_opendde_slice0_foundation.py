"""Slice 0 offline foundation tests for OpenDDE v2 runtime, registry, packs, and launcher."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
for p in (str(API_ROOT), str(REPO_ROOT), str(REPO_ROOT / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import biomodstack_tools
import model_registry
import native_components
import attest_opendde_runtime
import run_opendde_inference
from services import gpu_config
from services.remote_execution import images as remote_images


def test_opendde_model_yaml_loads_v2_only():
    reg = model_registry.ModelRegistry(config_dir=API_ROOT / "config" / "models")
    model = reg.get_model("opendde")
    assert model is not None
    assert model.enabled is True
    assert model.container == "opendde.sif"
    assert model.version == "2.0.0"
    ckpt_param = next(p for p in model.params if p.name == "opendde_checkpoint")
    assert ckpt_param.default == "opendde_v2"
    assert ckpt_param.enum == ["opendde_v2", "opendde_v2_co"]
    assert "opendde_v1" not in (ckpt_param.enum or [])
    # Reject v1 via registry validation
    errors = reg.validate_job_params("opendde", "predict", {"sequence": "MKT", "opendde_checkpoint": "opendde_v1"})
    assert errors
    # Accept full native settings
    ok_errors = reg.validate_job_params(
        "opendde",
        "complex",
        {
            "sequence": "MKT",
            "opendde_checkpoint": "opendde_v2_co",
            "opendde_n_step": 200,
            "opendde_n_cycle": 10,
            "opendde_n_sample": 5,
            "opendde_dtype": "bf16",
            "opendde_kernel_mode": "auto",
            "opendde_low_memory": True,
            "opendde_numeric_mode": "compat",
            "opendde_use_tfg_guidance": True,
            "opendde_tfg_rigid": ["late_start=150"],
            "opendde_cp_size": 2,
        },
    )
    assert ok_errors == []


def test_opendde_selectors_and_gpu_config():
    assert biomodstack_tools._STORE_SELECTORS["opendde.sif"] == "BMS_OPENDDE_CONTAINER_PATH"
    assert remote_images.IMAGE_SELECTORS["opendde.sif"] == (
        "opendde_container_path",
        "BMS_OPENDDE_CONTAINER_PATH",
    )
    assert native_components.LABEL_ASSETS["OpenDDE"] == ("opendde.sif", "opendde_container_path", None, None)
    assert gpu_config.MANDATORY_CONCURRENCY_CAPS["opendde"] == 1


def test_native_checkpoint_dependencies_v2_only_and_no_templates():
    deps, blockers = model_registry.native_checkpoint_dependencies("OpenDDEPredict", {})
    assert blockers == ()
    rels = {d.relative_path for d in deps}
    assert "opendde/checkpoint/opendde_v2.pt" in rels
    assert "opendde/checkpoint/opendde_v2_co.pt" not in rels
    assert "opendde/common/components.cif" in rels
    assert not any("search_database" in r or "mmcif" in r for r in rels)

    deps_co, blockers_co = model_registry.native_checkpoint_dependencies("OpenDDEDesignBackbone", {})
    assert blockers_co == ()
    assert "opendde/checkpoint/opendde_v2_co.pt" in {d.relative_path for d in deps_co}

    deps_v1, blockers_v1 = model_registry.native_checkpoint_dependencies(
        "OpenDDEPredict", {"opendde_checkpoint": "opendde_v1"}
    )
    assert deps_v1 == ()
    assert blockers_v1 and "v2-only" in blockers_v1[0]


def test_run_opendde_inference_dry_run_single_and_multigpu_cp(tmp_path: Path):
    inp = tmp_path / "in.json"
    inp.write_text("[]", encoding="utf-8")
    out1 = tmp_path / "out1"
    rc = run_opendde_inference.main([
        "--input", str(inp),
        "--out-dir", str(out1),
        "--checkpoint", "opendde_v2",
        "--seeds", "101,102",
        "--sample", "2",
        "--step", "200",
        "--cycle", "10",
        "--use-tfg-guidance", "true",
        "--tfg-rigid", "late_start=150",
        "--enable-tf32", "false",
        "--dry-run",
    ])
    assert rc == 0
    m1 = json.loads((out1 / "opendde_run_manifest.json").read_text(encoding="utf-8"))
    assert m1["v2_only"] is True
    assert m1["weights_license"] == "OpenDDE-v2 Community License"
    assert m1["cmd"][0] == "opendde"
    assert "--use_template" in m1["cmd"]
    assert m1["cmd"][m1["cmd"].index("--use_template") + 1] == "false"
    assert "--tfg_rigid" in m1["cmd"]

    # Multi-GPU CP mode
    out2 = tmp_path / "out2"
    rc2 = run_opendde_inference.main([
        "--input", str(inp),
        "--out-dir", str(out2),
        "--checkpoint", "opendde_v2_co",
        "--cp-size", "4",
        "--low-memory", "true",
        "--numeric-mode", "compat",
        "--dry-run",
    ])
    assert rc2 == 0
    m2 = json.loads((out2 / "opendde_run_manifest.json").read_text(encoding="utf-8"))
    assert m2["cmd"][:4] == ["torchrun", "--standalone", "--nproc-per-node=4", "-m"]
    assert m2["cmd"][4] == "runner.batch_inference"
    assert m2["env_overrides"]["OPENDDE_KERNEL"] == "1"
    assert m2["env_overrides"]["OPENDDE_KERNEL_MEMORY_MODE"] == "low_memory"
    assert m2["env_overrides"]["OPENDDE_KERNEL_NUMERIC_MODE"] == "compat"
    assert m2["checkpoint_filename"] == "opendde_v2_co.pt"

    # Reject v1
    with pytest.raises(ValueError, match="forbidden"):
        run_opendde_inference.resolve_checkpoint_name("opendde_v1")


def test_run_opendde_inference_auto_kernel_mode_disables_bioir_on_fp32_or_turing(tmp_path: Path):
    inp = tmp_path / "in.json"
    inp.write_text("[]", encoding="utf-8")
    ckpt = tmp_path / "opendde_v2.pt"
    ckpt.write_bytes(b"ckpt")

    args_fp32 = run_opendde_inference.parse_args([
        "--input", str(inp), "--out-dir", str(tmp_path / "out_fp32"),
        "--dtype", "fp32", "--kernel-mode", "auto",
    ])
    plan_fp32 = run_opendde_inference.build_execution_plan(args_fp32, cache_root=tmp_path, checkpoint_path=ckpt)
    assert plan_fp32["kernel_mode"] == "0"
    assert plan_fp32["requested_kernel_mode"] == "auto"
    assert plan_fp32["env_overrides"]["OPENDDE_KERNEL"] == "0"

    args_bf16 = run_opendde_inference.parse_args([
        "--input", str(inp), "--out-dir", str(tmp_path / "out_t4"),
        "--dtype", "bf16", "--kernel-mode", "auto",
    ])
    plan_t4 = run_opendde_inference.build_execution_plan(
        args_bf16, cache_root=tmp_path, checkpoint_path=ckpt, gpu_compute_capability=(7, 5),
    )
    assert plan_t4["kernel_mode"] == "0"
    assert plan_t4["env_overrides"]["OPENDDE_KERNEL"] == "0"

    plan_ampere = run_opendde_inference.build_execution_plan(
        args_bf16, cache_root=tmp_path, checkpoint_path=ckpt, gpu_compute_capability=(8, 0),
    )
    assert plan_ampere["kernel_mode"] == "auto"
    assert plan_ampere["env_overrides"]["OPENDDE_KERNEL"] == "auto"

    args_forced = run_opendde_inference.parse_args([
        "--input", str(inp), "--out-dir", str(tmp_path / "out_forced"),
        "--dtype", "fp32", "--kernel-mode", "1",
    ])
    plan_forced = run_opendde_inference.build_execution_plan(args_forced, cache_root=tmp_path, checkpoint_path=ckpt)
    assert plan_forced["kernel_mode"] == "1"
    assert plan_forced["env_overrides"]["OPENDDE_KERNEL"] == "1"


def test_opendde_nf_modules_preserve_kernel_mode_zero():
    for rel in ('modules/antibody_batch.nf', 'modules/opendde.nf', 'modules/opendde_design.nf'):
        text = (REPO_ROOT / rel).read_text(encoding='utf-8')
        assert "opendde_kernel_mode', 'auto') ?: 'auto'" not in text, rel
        assert "params.opendde_kernel_mode ?: 'auto'" not in text, rel


def test_attest_opendde_runtime_rejects_v1_and_bad_provenance(tmp_path: Path):
    with pytest.raises(attest_opendde_runtime.OpenDDERuntimeAttestationError, match="v2-only"):
        attest_opendde_runtime.validate_checkpoint_name("opendde_v1")
    good_prov = {
        "schema_name": "opendde_build_provenance",
        "schema_version": 1,
        "v2_only": True,
        "upstream_commit": attest_opendde_runtime.PINNED_UPSTREAM_COMMIT,
        "opendde_kernel_commit": attest_opendde_runtime.PINNED_KERNEL_COMMIT,
    }
    assert attest_opendde_runtime.validate_build_provenance(good_prov)["v2_only"] is True
    bad_prov = dict(good_prov, upstream_commit="0" * 40)
    with pytest.raises(attest_opendde_runtime.OpenDDERuntimeAttestationError, match="upstream_commit"):
        attest_opendde_runtime.validate_build_provenance(bad_prov)


def test_job_submission_rejects_opendde_multigpu_cp_with_kernel_mode_zero(tmp_path: Path):
    from fastapi import HTTPException
    from services import job_submission

    weights = tmp_path / "opendde_weights"
    (weights / "checkpoint").mkdir(parents=True)
    (weights / "checkpoint" / "opendde_v2.pt").write_bytes(b"v2-stub")
    base = {"opendde_weights": str(weights), "opendde_checkpoint": "opendde_v2"}

    # Default / missing cp_size and kernel_mode stay unaffected
    job_submission._validate_opendde_checkpoint_requirements("opendde", dict(base))
    # cp_size=2 with auto or 1 is allowed
    job_submission._validate_opendde_checkpoint_requirements(
        "opendde", {**base, "opendde_cp_size": 2, "opendde_kernel_mode": "auto"}
    )
    job_submission._validate_opendde_checkpoint_requirements(
        "opendde", {**base, "opendde_cp_size": 2, "opendde_kernel_mode": "1"}
    )
    # cp_size=1 with kernel_mode='0' is allowed
    job_submission._validate_opendde_checkpoint_requirements(
        "opendde", {**base, "opendde_cp_size": 1, "opendde_kernel_mode": "0"}
    )

    expected_msg = "Multi-GPU context parallelism (opendde_cp_size > 1) requires opendde_kernel_mode != 0"
    for bad_params in (
        {**base, "opendde_cp_size": 2, "opendde_kernel_mode": "0"},
        {**base, "cp_size": 2, "kernel_mode": "0"},
        {**base, "opendde_cp_size": 4, "kernel_mode": "0"},
    ):
        with pytest.raises(HTTPException) as exc_info:
            job_submission._validate_opendde_checkpoint_requirements("opendde", bad_params)
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail == {"validation_errors": [expected_msg]}
