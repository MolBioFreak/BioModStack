"""Tests that remote preload and workflow packs select colabfold_cuda.sif + compact weights when installed."""
from __future__ import annotations

from pathlib import Path
import pytest

from services.remote_execution import cache
from services.remote_execution.contracts import ProvisionSelection, WorkflowPackSelection


def _install_cf_cuda_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    containers = tmp_path / "containers"
    weights = tmp_path / "weights"
    data = tmp_path / "data"
    containers.mkdir()
    weights.mkdir()
    data.mkdir()

    (containers / "colabfold_cuda.sif").write_bytes(b"cf-cuda-sif-bytes")
    for legacy in ("protenix.sif", "boltz2.sif", "opendde.sif", "esmfold2.sif",
                   "rfd4_proteina.sif", "bioemu2.sif", "fold-cp.sif",
                   "confornets-canonical.sif", "pytorch_frustratometer.sif"):
        (containers / legacy).write_bytes(f"legacy-{legacy}".encode())

    cf_files = (
        "colabfold_cuda/af3am-protenix2/protenix2.int8.bin.zst",
        "colabfold_cuda/af3am-boltz2/boltz2.int8.bin.zst",
        "colabfold_cuda/af3am-opendde_v2/opendde_v2.int8.bin.zst",
        "colabfold_cuda/af3am-esmfold2_1_fast/esmfold2_1_fast.int8.bin.zst",
        "colabfold_cuda/af3am-esmfold2_1/esmfold2_1.int8.bin.zst",
        "colabfold_cuda/af3am-esmc/esmc.bin.zst",
        "colabfold_cuda/model-rfd4p-int8/shards/shard_000.bin",
        "colabfold_cuda/af3am-bioemu2/bioemu2.int8.bin.zst",
        "protenix/common/components.cif",
        "opendde/common/components.cif",
        "boltz/boltz2_conf.ckpt",
        "openfold3/of3-p2-155k.pt",
    )
    for rel in cf_files:
        p = weights / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(f"bytes:{rel}".encode())

    monkeypatch.delenv("BMS_COLABFOLD_CUDA_DISABLE", raising=False)
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(containers / ".image-store"))
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_LANE", "development")
    monkeypatch.delenv("BMS_COLABFOLD_CUDA_CONTAINER_PATH", raising=False)
    monkeypatch.setattr("paths.get_container_dir", lambda: containers)
    monkeypatch.setattr("paths.get_weights_root", lambda: weights)
    monkeypatch.setattr("paths.get_data_root", lambda: data)
    monkeypatch.setattr("services.remote_execution.bundle.get_container_dir", lambda: containers)
    monkeypatch.setattr("services.remote_execution.bundle.get_weights_root", lambda: weights)
    return containers, weights


def test_per_model_preload_uses_colabfold_cuda_when_installed(tmp_path, monkeypatch):
    _install_cf_cuda_fixture(tmp_path, monkeypatch)

    assert [(r.kind, r.relative_path) for r in cache._independent_dependencies(
        ProvisionSelection(kind="model", model_id="protenix")
    )] == [
        ("image", "colabfold_cuda.sif"),
        ("weights", "colabfold_cuda/af3am-protenix2"),
        ("weights", "protenix/common/components.cif"),
    ]
    assert [(r.kind, r.relative_path) for r in cache._independent_dependencies(
        ProvisionSelection(kind="model", model_id="boltz2")
    )] == [
        ("image", "colabfold_cuda.sif"),
        ("weights", "colabfold_cuda/af3am-boltz2"),
        ("weights", "protenix/common/components.cif"),
    ]
    assert [(r.kind, r.relative_path) for r in cache._independent_dependencies(
        ProvisionSelection(kind="model", model_id="opendde")
    )] == [
        ("image", "colabfold_cuda.sif"),
        ("weights", "colabfold_cuda/af3am-opendde_v2"),
        ("weights", "opendde/common/components.cif"),
    ]
    assert [(r.kind, r.relative_path) for r in cache._independent_dependencies(
        ProvisionSelection(kind="model", model_id="esmfold2")
    )] == [
        ("image", "colabfold_cuda.sif"),
        ("weights", "colabfold_cuda/af3am-esmfold2_1_fast"),
        ("weights", "colabfold_cuda/af3am-esmfold2_1"),
        ("weights", "colabfold_cuda/af3am-esmc"),
        ("weights", "protenix/common/components.cif"),
    ]
    assert [(r.kind, r.relative_path) for r in cache._independent_dependencies(
        ProvisionSelection(kind="model", model_id="rfd4_proteina")
    )] == [
        ("image", "colabfold_cuda.sif"),
        ("weights", "colabfold_cuda/model-rfd4p-int8"),
    ]
    assert [(r.kind, r.relative_path) for r in cache._independent_dependencies(
        ProvisionSelection(kind="image", model_id="boltz_cp_experimental")
    )] == [("image", "fold-cp.sif")]


def test_workflow_pack_preload_preserves_fold_cp_and_emits_cf_cuda_layouts(tmp_path, monkeypatch):
    _install_cf_cuda_fixture(tmp_path, monkeypatch)

    sel = WorkflowPackSelection(kind="workflow_pack", workflow_id="structure_prediction",
                                component_ids=["protenix", "boltz2", "esmfold2"])
    entries = cache.independent_plan(sel)
    dests = {e.remote_destination for e in entries}
    assert "containers/colabfold_cuda.sif" in dests
    assert "containers/protenix.sif" not in dests
    assert "containers/boltz2.sif" not in dests
    assert "containers/esmfold2.sif" not in dests
    assert "weights/colabfold_cuda/af3am-protenix2/protenix2.int8.bin.zst" in dests
    assert "weights/colabfold_cuda/af3am-boltz2/boltz2.int8.bin.zst" in dests
    assert "weights/colabfold_cuda/af3am-esmfold2_1_fast/esmfold2_1_fast.int8.bin.zst" in dests
    assert "weights/colabfold_cuda/af3am-esmfold2_1/esmfold2_1.int8.bin.zst" in dests
    assert "weights/colabfold_cuda/af3am-esmc/esmc.bin.zst" in dests

    layouts = cache.workflow_pack_weight_layouts(sel, entries)
    assert {"protenix_cf_cuda", "boltz2_cf_cuda", "esmfold2_fast_cf_cuda", "esmfold2_full_cf_cuda"} <= set(layouts)

    # Full structure_prediction pack includes fold-cp.sif -> must keep legacy weights/boltz alongside af3am-boltz2
    full_refs = cache._independent_dependencies(
        WorkflowPackSelection(kind="workflow_pack", workflow_id="structure_prediction")
    )
    assert ("image", "fold-cp.sif") in {(r.kind, r.relative_path) for r in full_refs}
    assert ("weights", "boltz") in {(r.kind, r.relative_path) for r in full_refs}
    assert ("weights", "colabfold_cuda/af3am-boltz2") in {(r.kind, r.relative_path) for r in full_refs}


def test_preload_falls_back_to_pytorch_when_disabled_or_sif_absent(tmp_path, monkeypatch):
    containers, _ = _install_cf_cuda_fixture(tmp_path, monkeypatch)

    monkeypatch.setenv("BMS_COLABFOLD_CUDA_DISABLE", "1")
    assert [(r.kind, r.relative_path) for r in cache._independent_dependencies(
        ProvisionSelection(kind="model", model_id="protenix")
    )] == [("image", "protenix.sif"), ("weights", "protenix")]

    monkeypatch.delenv("BMS_COLABFOLD_CUDA_DISABLE", raising=False)
    (containers / "colabfold_cuda.sif").unlink()
    assert [(r.kind, r.relative_path) for r in cache._independent_dependencies(
        ProvisionSelection(kind="model", model_id="protenix")
    )] == [("image", "protenix.sif"), ("weights", "protenix")]

def test_c105_controller_full_worker_minimal_stage_decisions_project_only_selected_compact_assets(
    tmp_path, monkeypatch
):
    """C1.05: Controller-full host projects ONLY finalized R1.04 stage_decisions; no unused variants or marker overrides."""
    from model_registry import RuntimeDependencyRef
    from services.colabfold_cuda_policy import resolve_workflow_colabfold_cuda_flags
    from services.remote_execution.contracts import WorkflowProvisionSelection
    from schemas import JobCreate

    _install_cf_cuda_fixture(tmp_path, monkeypatch)

    # (A) ESMFold2 Fast remote decision on controller-full host (which has BOTH fast and full + legacy esmfold2.sif)
    dec_fast = resolve_workflow_colabfold_cuda_flags(
        "esmfold2",
        {"esmfold2_variant": "fast"},
        mode="predict",
        container_root=None,
        weights_root=None,
        require_installed=False,
        target_kind="remote",
        target_id="worker-minimal-1",
    )
    base_ef2 = (
        RuntimeDependencyRef(kind="image", relative_path="esmfold2.sif"),
        RuntimeDependencyRef(kind="weights", relative_path="esmfold2"),
    )
    refs_fast = cache._apply_colabfold_cuda_preload_overrides(
        ProvisionSelection(kind="model", model_id="esmfold2"),
        base_ef2,
        stage_decisions=dec_fast["stage_decisions"],
    )
    pairs_fast = [(r.kind, r.relative_path) for r in refs_fast]
    assert pairs_fast == [
        ("image", "colabfold_cuda.sif"),
        ("weights", "colabfold_cuda/af3am-esmc"),
        ("weights", "colabfold_cuda/af3am-esmfold2_1_fast"),
        ("weights", "protenix/common/components.cif"),
    ]
    # Unused Full variant and legacy PyTorch image/weights are strictly excluded
    assert ("weights", "colabfold_cuda/af3am-esmfold2_1") not in pairs_fast
    assert ("image", "esmfold2.sif") not in pairs_fast
    assert ("weights", "esmfold2") not in pairs_fast

    # (B) Finalized stage_decision with independent postprocessor preserves postprocessor_roles
    dec_bio_post = {
        "bioemu2_stage": {
            "stage_id": "bioemu2_stage",
            "model_key": "bioemu2",
            "backend": "colabfold_cuda",
            "image_role": "colabfold_cuda.sif",
            "weight_keys": ("bioemu2",),
            "common_asset_roles": (),
            "postprocessor_roles": ("pytorch_frustratometer.sif",),
        }
    }
    refs_bio = cache.resolve_stage_decision_asset_refs(
        dec_bio_post,
        base_refs=(
            RuntimeDependencyRef(kind="image", relative_path="bioemu2.sif"),
            RuntimeDependencyRef(kind="weights", relative_path="bioemu2"),
        ),
    )
    assert [(r.kind, r.relative_path) for r in refs_bio] == [
        ("image", "colabfold_cuda.sif"),
        ("weights", "colabfold_cuda/af3am-bioemu2"),
        ("image", "pytorch_frustratometer.sif"),
    ]

    # (C) Explicit PyTorch opt-out stays PyTorch even on a controller-full host with CF installed
    dec_pt = resolve_workflow_colabfold_cuda_flags(
        "esmfold2",
        {"use_colabfold_cuda": False, "esmfold2_variant": "fast"},
        mode="predict",
        container_root=None,
        weights_root=None,
        require_installed=False,
        target_kind="remote",
        target_id="worker-minimal-1",
    )
    refs_pt = cache._apply_colabfold_cuda_preload_overrides(
        ProvisionSelection(kind="model", model_id="esmfold2"),
        base_ef2,
        stage_decisions=dec_pt["stage_decisions"],
    )
    assert [(r.kind, r.relative_path) for r in refs_pt] == [
        ("image", "esmfold2.sif"),
        ("weights", "esmfold2"),
    ]

    # (D) Workflow selection without stage_decisions NEVER undergoes controller-marker substitution
    wf_sel = WorkflowProvisionSelection(
        kind="workflow",
        workflow_request=JobCreate(name="c105-wf", model_id="esmfold2", mode="predict", params={"sequence": "ACDEFGH"}),
    )
    assert cache._apply_colabfold_cuda_preload_overrides(wf_sel, base_ef2) == base_ef2


def test_c105_controller_minimal_worker_full_inverse_never_falls_back_to_pytorch_and_forbids_rglob(
    tmp_path, monkeypatch
):
    """C1.05 inverse: Controller has ZERO local CF files; remote policy & asset projection stay compact native."""
    from types import SimpleNamespace
    from model_registry import RuntimeDependencyRef
    from services.colabfold_cuda_policy import resolve_workflow_colabfold_cuda_flags
    from services.remote_execution import hf_assets

    # Empty controller roots: no colabfold_cuda.sif, no CF weights, no PyTorch SIFs/weights
    containers = tmp_path / "empty_containers"
    weights = tmp_path / "empty_weights"
    data = tmp_path / "empty_data"
    containers.mkdir()
    weights.mkdir()
    data.mkdir()
    monkeypatch.delenv("BMS_COLABFOLD_CUDA_DISABLE", raising=False)
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(containers / ".image-store"))
    monkeypatch.setattr("paths.get_container_dir", lambda: containers)
    monkeypatch.setattr("paths.get_weights_root", lambda: weights)
    monkeypatch.setattr("paths.get_data_root", lambda: data)
    monkeypatch.setattr("services.remote_execution.bundle.get_container_dir", lambda: containers)
    monkeypatch.setattr("services.remote_execution.bundle.get_weights_root", lambda: weights)
    monkeypatch.setattr(hf_assets, "publication_index", lambda: {})
    monkeypatch.setattr(cache, "current_source_identity", lambda *_a, **_kw: ("a" * 40, "b" * 40))

    def _forbid_rglob(*_a, **_kw):
        raise AssertionError("Recursive rglob must never run during named/stage-decision asset planning")

    monkeypatch.setattr(Path, "rglob", _forbid_rglob)

    dec = resolve_workflow_colabfold_cuda_flags(
        "esmfold2",
        {"esmfold2_variant": "fast"},
        mode="predict",
        container_root=None,
        weights_root=None,
        require_installed=False,
        target_kind="remote",
        target_id="worker-full-1",
    )
    assert dec["active_models"] == ["esmfold2"]
    refs = cache.resolve_stage_decision_asset_refs(
        dec["stage_decisions"],
        base_refs=(
            RuntimeDependencyRef(kind="image", relative_path="esmfold2.sif"),
            RuntimeDependencyRef(kind="weights", relative_path="esmfold2"),
        ),
    )
    assert [(r.kind, r.relative_path) for r in refs] == [
        ("image", "colabfold_cuda.sif"),
        ("weights", "colabfold_cuda/af3am-esmc"),
        ("weights", "colabfold_cuda/af3am-esmfold2_1_fast"),
        ("weights", "protenix/common/components.cif"),
    ]

    # If neither controller nor publication index has the selected assets, preview blocks cleanly
    # with host_asset_unavailable rather than silently changing backend to PyTorch.
    monkeypatch.setattr(cache, "_independent_dependencies", lambda _sel: refs)
    fake_target = SimpleNamespace(
        id="worker-full-1", host="198.51.100.7", port=22, username="root",
        remote_root="/opt/bms", host_key_sha256="c" * 64, managed_inventory=None,
    )
    preview, entries = cache.independent_preview(
        ProvisionSelection(kind="model", model_id="esmfold2"),
        fake_target,
    )
    assert entries == []
    assert any(b.startswith("host_asset_unavailable:") for b in preview.blockers)
    assert any(d.name == "containers/colabfold_cuda.sif" for d in preview.dependencies)
    assert not any(d.name == "containers/esmfold2.sif" for d in preview.dependencies)


def test_c105_mixed_native_and_reference_stages_dedup_after_per_stage_resolution():
    """C1.05: Mixed colabfold_cuda + pytorch stages (including repeated model key & fold-cp.sif) dedup after per-stage resolution."""
    from model_registry import RuntimeDependencyRef

    stage_decisions = {
        "stage_protenix": {
            "stage_id": "stage_protenix",
            "model_key": "protenix",
            "backend": "colabfold_cuda",
            "image_role": "colabfold_cuda.sif",
            "weight_keys": ("protenix2",),
            "common_asset_roles": ("protenix/common/components.cif",),
            "postprocessor_roles": (),
        },
        "stage_ef2_native": {
            "stage_id": "stage_ef2_native",
            "model_key": "esmfold2",
            "backend": "colabfold_cuda",
            "image_role": "colabfold_cuda.sif",
            "weight_keys": ("esmc", "esmfold2_1_fast"),
            "common_asset_roles": ("protenix/common/components.cif",),
            "postprocessor_roles": (),
        },
        "stage_ef2_ref": {
            "stage_id": "stage_ef2_ref",
            "model_key": "esmfold2",
            "backend": "pytorch",
            "image_role": "esmfold2.sif",
            "weight_keys": (),
            "common_asset_roles": (),
            "postprocessor_roles": (),
        },
        "stage_boltz_native": {
            "stage_id": "stage_boltz_native",
            "model_key": "boltz2",
            "backend": "colabfold_cuda",
            "image_role": "colabfold_cuda.sif",
            "weight_keys": ("boltz2",),
            "common_asset_roles": ("protenix/common/components.cif",),
            "postprocessor_roles": ("pytorch_frustratometer.sif",),
        },
    }
    base_refs = (
        RuntimeDependencyRef(kind="image", relative_path="protenix.sif"),
        RuntimeDependencyRef(kind="weights", relative_path="protenix"),
        RuntimeDependencyRef(kind="image", relative_path="esmfold2.sif"),
        RuntimeDependencyRef(kind="weights", relative_path="esmfold2"),
        RuntimeDependencyRef(kind="image", relative_path="boltz2.sif"),
        RuntimeDependencyRef(kind="weights", relative_path="boltz"),
        RuntimeDependencyRef(kind="image", relative_path="fold-cp.sif"),
    )
    refs = cache.resolve_stage_decision_asset_refs(stage_decisions, base_refs=base_refs)
    pairs = [(r.kind, r.relative_path) for r in refs]
    # Exact post-stage deduplication: shared colabfold_cuda.sif & components.cif appear ONCE
    assert len(pairs) == len(set(pairs))
    assert pairs.count(("image", "colabfold_cuda.sif")) == 1
    assert pairs.count(("weights", "protenix/common/components.cif")) == 1
    # Fully native protenix & boltz2 drop legacy SIFs, while fold-cp.sif keeps legacy boltz weights
    assert ("image", "protenix.sif") not in pairs
    assert ("weights", "protenix") not in pairs
    assert ("image", "boltz2.sif") not in pairs
    assert ("image", "fold-cp.sif") in pairs
    assert ("weights", "boltz") in pairs
    # Repeated esmfold2 key in mixed native + reference stages keeps BOTH compact CF and reference PyTorch
    assert ("weights", "colabfold_cuda/af3am-esmfold2_1_fast") in pairs
    assert ("weights", "colabfold_cuda/af3am-esmc") in pairs
    assert ("image", "esmfold2.sif") in pairs
    assert ("weights", "esmfold2") in pairs
    # Postprocessor preserved
    assert ("image", "pytorch_frustratometer.sif") in pairs


def test_c105_p28_single_policy_eval_frozen_reuse_and_target_change_recomputation(
    tmp_path, monkeypatch
):
    """P2-8 + C1.05: Prestage evaluates policy once (target-aware on controller-minimal host); target/input change recomputes."""
    import asyncio
    from types import SimpleNamespace
    from services import colabfold_cuda_policy as cf_policy
    from services import nextflow as nf_svc
    from services.remote_execution import prestaging as prestaging_mod

    # Controller-minimal host: NO local colabfold_cuda files on controller!
    empty_c = tmp_path / "c"
    empty_w = tmp_path / "w"
    empty_d = tmp_path / "d"
    empty_c.mkdir()
    empty_w.mkdir()
    empty_d.mkdir()
    monkeypatch.delenv("BMS_COLABFOLD_CUDA_DISABLE", raising=False)
    monkeypatch.setattr("paths.get_container_dir", lambda: empty_c)
    monkeypatch.setattr("paths.get_weights_root", lambda: empty_w)
    monkeypatch.setattr("paths.get_data_root", lambda: empty_d)
    monkeypatch.setattr("services.remote_execution.bundle.get_container_dir", lambda: empty_c)
    monkeypatch.setattr("services.remote_execution.bundle.get_weights_root", lambda: empty_w)

    calls: list[dict] = []
    real_resolve = cf_policy.resolve_workflow_colabfold_cuda_flags

    def _spied_resolve(*args, **kwargs):
        calls.append({"args": args, "kwargs": dict(kwargs)})
        return real_resolve(*args, **kwargs)

    monkeypatch.setattr(cf_policy, "resolve_workflow_colabfold_cuda_flags", _spied_resolve)

    job_proxy = SimpleNamespace(
        id="job-c105-p28-1",
        model_id="esmfold2",
        mode="predict",
        execution_target_id="target-alpha",
        pinned_gpu=None,
        assigned_gpu=0,
        assigned_gpus=[0],
        params={"sequence": "MKTAYIAKQRQISFVK", "esmfold2_variant": "fast"},
        provenance={},
        execution_source_revision=None,
        execution_source_tree=None,
        output_dir=str(tmp_path / "out_prestage"),
        child_output_dir=None,
    )
    cmd, inv, _env = asyncio.run(prestaging_mod._compile_prestage_invocation(job_proxy))
    # P2-8: prestage evaluated policy ONCE (not 2x) and passed target_kind='remote', require_installed=False!
    assert len(calls) == 1
    assert calls[0]["kwargs"]["target_kind"] == "remote"
    assert calls[0]["kwargs"]["target_id"] == "target-alpha"
    assert calls[0]["kwargs"]["require_installed"] is False
    assert calls[0]["kwargs"]["container_root"] is None
    assert calls[0]["kwargs"]["weights_root"] is None
    # Controller-minimal host STILL compiled remote colabfold_cuda compact Fast plan!
    assert inv.native_parameters.get("use_colabfold_cuda") is True
    assert any(d.relative_path == "colabfold_cuda.sif" for d in inv.execution_plan.dependencies)
    assert any(d.relative_path == "colabfold_cuda/af3am-esmfold2_1_fast" for d in inv.execution_plan.dependencies)
    assert not any(d.relative_path == "colabfold_cuda/af3am-esmfold2_1" for d in inv.execution_plan.dependencies)
    assert cmd

    # Now verify compile_job_nextflow_invocation consumes a frozen decision with ZERO extra policy evals
    frozen_raw = real_resolve(
        "esmfold2",
        job_proxy.params,
        mode="predict",
        container_root=None,
        weights_root=None,
        require_installed=False,
        target_kind="remote",
        target_id="target-alpha",
    )
    from services.core_protein_scientific_contract import workflow_params
    launch_params = {**job_proxy.params, **frozen_raw["params_updates"]}
    fp_params = workflow_params(job_proxy, launch_params)
    cache_key = f"{job_proxy.id}:{cf_policy.compute_policy_input_fingerprint('esmfold2', fp_params, mode='predict', target_kind='remote', target_id='target-alpha')}"
    frozen = {**frozen_raw, "_policy_cache_key": cache_key}

    calls.clear()
    inv_same = nf_svc.compile_job_nextflow_invocation(
        job_proxy, launch_params, str(tmp_path / "out_same"), cf_policy_decision=frozen
    )
    assert len(calls) == 0
    assert inv_same.native_parameters.get("use_colabfold_cuda") is True

    # Deliberate target change invalidates frozen decision and forces recomputation for target-beta
    job_other_target = SimpleNamespace(**{**job_proxy.__dict__, "execution_target_id": "target-beta"})
    inv_other = nf_svc.compile_job_nextflow_invocation(
        job_other_target, launch_params, str(tmp_path / "out_beta"), cf_policy_decision=frozen
    )
    assert len(calls) == 1
    assert calls[0]["kwargs"]["target_id"] == "target-beta"
    assert inv_other.native_parameters.get("use_colabfold_cuda") is True

    # Deliberate input change (explicit PyTorch opt-out) invalidates frozen decision and recomputes to PyTorch
    calls.clear()
    optout_params = {**job_proxy.params, "use_colabfold_cuda": False}
    inv_optout = nf_svc.compile_job_nextflow_invocation(
        job_proxy, optout_params, str(tmp_path / "out_optout"), cf_policy_decision=frozen
    )
    assert len(calls) == 1
    assert inv_optout.native_parameters.get("use_colabfold_cuda") is not True
    assert any(d.relative_path == "esmfold2.sif" for d in inv_optout.execution_plan.dependencies)


def test_c105_interrupted_staging_recovery_target_change_and_reconnect_without_resubmit(
    tmp_path, monkeypatch
):
    """C1.05: Interrupted remote pre-staging cleans up cleanly, recovers without partial receipt, reconnects without restaging, and invalidates on target change."""
    import asyncio
    from datetime import datetime, timezone
    import hashlib
    import json
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from database import Base, ExecutionTarget, Job
    from services.remote_execution import executor as executor_mod
    from services.remote_execution import prestaging as prestaging_mod
    from services.remote_execution.bundle import PreparedRemoteBundle, TransferPlan, _canonical_bytes
    from services.remote_execution.contracts import RemoteExecutionEnvelope
    from services.remote_execution.transport import CommandResult

    SOURCE = ("a" * 40, "b" * 40)
    HOST_KEY = "c" * 64
    RUNNER_SHA = "1" * 64
    LAUNCHER_SHA = "2" * 64
    BOOT_1 = "11111111-1111-1111-1111-111111111111"

    async def _run():
        prestaging_mod.reset_prestage_registry()
        prestaging_mod._FAILED_PRESTAGE_COOLDOWN.clear()
        monkeypatch.setattr("paths.get_data_root", lambda: tmp_path)
        monkeypatch.setattr(prestaging_mod, "get_data_root", lambda: tmp_path)

        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'c105.db'}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        def _mk_target(tid: str, host: str):
            return ExecutionTarget(
                id=tid, provider="vast", provider_instance_id=tid.split(":")[-1],
                active=True, state="ready", host=host, port=2222, username="root",
                remote_root="/opt/bms", host_key_sha256=HOST_KEY,
                capabilities={
                    "gpu_count": 1, "gpu_vram_mb": 24576,
                    "runner_sha256": RUNNER_SHA, "nextflow_launcher_sha256": LAUNCHER_SHA,
                },
                activated_at=now,
                provider_metadata={
                    "managed_boot_id": BOOT_1,
                    "setup": {"started_at": now.isoformat()},
                    "inventory": {"status": "complete", "present": True, "running": True, "checked_at": now.isoformat()},
                    "attachment": {"started_at": now.isoformat(), "telemetry": True, "host": host, "port": 2222, "username": "root", "remote_root": "/opt/bms", "fingerprint": HOST_KEY},
                },
                created_at=now, updated_at=now,
            )

        target_a = _mk_target("vast:101", "203.0.113.101")
        target_b = _mk_target("vast:102", "203.0.113.102")
        job = Job(
            id="job-c105-stage", name="job-c105-stage", model_id="esmfold2", mode="predict",
            status="queued", queue_status="queued",
            execution_target_id="vast:101",
            params={"sequence": "ACDEFGH", "esmfold2_variant": "fast"},
            provenance={},
            output_dir=str(tmp_path / "job_out"),
        )
        async with session_factory() as s:
            s.add_all([target_a, target_b, job])
            await s.commit()

        def _fake_bundle(job, target, command, environment, attempt_id, **_kw):
            aid = str(attempt_id)
            remote_attempt = f"{target.remote_root.rstrip('/')}/attempts/{aid}"
            remote_source = f"{remote_attempt}/bundle/source"
            remote_runtime = f"{remote_attempt}/bundle/runtime"
            remote_results = f"{remote_attempt}/results"
            local_output = Path(str(job.output_dir))
            local_output.mkdir(parents=True, exist_ok=True)
            local_dir = tmp_path / "staging" / aid / "attempt"
            local_dir.mkdir(parents=True, exist_ok=True)
            src_dir = tmp_path / "staging" / aid / "src"
            src_dir.mkdir(parents=True, exist_ok=True)
            env_obj = RemoteExecutionEnvelope(
                job_id=str(job.id),
                root_job_id=str(job.id),
                parent_job_id=None,
                attempt_id=aid,
                execution_target_id=str(target.id),
                source_revision=SOURCE[0],
                source_tree=SOURCE[1],
                source_archive_sha256="9" * 64,
                command=list(command),
                working_directory=remote_source,
                environment={
                    "BMS_TARGET_RESOURCES": json.dumps({"gpus": 1}, sort_keys=True),
                    "CUDA_VISIBLE_DEVICES": "0",
                    "BMS_REMOTE_ATTEMPT_ID": aid,
                    "BMS_REMOTE_JOB_ID": str(job.id),
                    "BMS_REMOTE_OUTPUT_ROOT": remote_results,
                    **dict(environment),
                },
                output_directory=remote_results,
                expected_result_contract={"required_globs": []},
                path_map={str(local_output): remote_results},
                files=[],
                created_at=datetime.now(timezone.utc),
            )
            env_bytes = _canonical_bytes(env_obj.model_dump(mode="json", by_alias=True))
            env_sha = hashlib.sha256(env_bytes).hexdigest()
            (local_dir / "execution-envelope.json").write_bytes(env_bytes)
            (local_dir / "manifest.json").write_text(json.dumps({"files": []}), encoding="utf-8")
            return PreparedRemoteBundle(
                attempt_id=aid,
                local_attempt_dir=local_dir,
                remote_attempt_dir=remote_attempt,
                remote_source_dir=remote_source,
                remote_runtime_dir=remote_runtime,
                remote_output_alias=remote_results,
                local_output_dir=local_output,
                envelope=env_obj,
                envelope_sha256=env_sha,
                runtime_identity_sha256="e" * 64,
                source_transfer=TransferPlan(src_dir, remote_source),
                runtime_transfers=(),
                input_transfers=(),
            )

        stage_calls: list[str] = []
        prune_calls: list[str] = []
        fail_first = {"flag": True}

        async def _fake_compile(job_proxy, **_kw):
            from types import SimpleNamespace as _SN2
            inv_stub = _SN2(command=("nextflow", "run", "main.nf", "--use_colabfold_cuda", "true"), requested_json="{}", native_parameters={}, execution_plan=_SN2(plan_sha256="d" * 64))
            return list(inv_stub.command), inv_stub, {"NXF_ANSI_LOG": "false"}

        async def _fake_verify(_conn, _target):
            return None

        async def _fake_stage(_conn, bundle, **_kw):
            stage_calls.append(bundle.envelope.attempt_id)
            if fail_first["flag"]:
                fail_first["flag"] = False
                raise ConnectionError("simulated mid-staging link drop")

        async def _fake_run_remote(_conn, argv, **_kw):
            if argv and argv[0] == "rm":
                prune_calls.append(argv[-1])
                return CommandResult(returncode=0, stdout="", stderr="")
            return CommandResult(returncode=0, stdout=json.dumps({"boot_id": BOOT_1}) + "\n", stderr="")

        monkeypatch.setattr(prestaging_mod, "_compile_prestage_invocation", _fake_compile)
        monkeypatch.setattr(prestaging_mod, "prepare_remote_bundle", _fake_bundle)
        monkeypatch.setattr(prestaging_mod, "run_remote", _fake_run_remote)
        monkeypatch.setattr(executor_mod, "_verify_remote_runner", _fake_verify)
        monkeypatch.setattr(executor_mod, "_stage_bundle", _fake_stage)
        from types import SimpleNamespace as _SN
        monkeypatch.setattr(
            prestaging_mod.RemoteConnection,
            "from_target",
            classmethod(lambda cls, t: _SN(remote_root=t.remote_root, host=t.host, port=t.port, runtime_binding=None)),
        )

        # 1. Interrupted staging: fails cleanly, leaves queued job unmutated, writes NO receipt, cleans local staging
        r1 = await prestaging_mod.prestage_remote_job(
            session_factory, job_id="job-c105-stage", target_id="vast:101", current_source=SOURCE
        )
        assert r1 is None
        assert len(stage_calls) == 1
        async with session_factory() as s:
            j1 = await s.get(Job, "job-c105-stage")
            assert j1.status == "queued"
            assert j1.remote_state is None
            assert j1.remote_attempt_id is None
            assert prestaging_mod.PRESTAGED_ATTEMPT_PROVENANCE_KEY not in (j1.provenance or {})
        assert not (tmp_path / "staging" / stage_calls[0]).exists()

        # 2. Recovery after interruption succeeds and records prestaged receipt
        prestaging_mod._FAILED_PRESTAGE_COOLDOWN.clear()
        r2 = await prestaging_mod.prestage_remote_job(
            session_factory, job_id="job-c105-stage", target_id="vast:101", current_source=SOURCE
        )
        assert isinstance(r2, dict) and r2["execution_target_id"] == "vast:101"
        assert len(stage_calls) == 2

        # 3. Reconnect / re-entry reuses compatible receipt WITHOUT restaging or resubmitting
        r3 = await prestaging_mod.prestage_remote_job(
            session_factory, job_id="job-c105-stage", target_id="vast:101", current_source=SOURCE
        )
        assert r3 == r2
        assert len(stage_calls) == 2

        # 4. Launch-time handoff matches bit-exact bundle (no fresh staging) and invalidates on target change
        async with session_factory() as s:
            j_cur = await s.get(Job, "job-c105-stage")
            t_a = await s.get(ExecutionTarget, "vast:101")
            t_b = await s.get(ExecutionTarget, "vast:102")
        assert prestaging_mod.is_prestaged_receipt_compatible(r2, job=j_cur, target=t_a, expected_gpu_ids=[0], expected_source=SOURCE) is True
        assert prestaging_mod.is_prestaged_receipt_compatible(r2, job=j_cur, target=t_b, expected_gpu_ids=[0], expected_source=SOURCE) is False
        launch_bundle = _fake_bundle(
            j_cur, t_a, ["nextflow", "run", "main.nf", "--use_colabfold_cuda", "true"],
            {"NXF_ANSI_LOG": "false"}, r2["attempt_id"]
        )
        assert prestaging_mod.match_prestaged_bundle(r2, launch_bundle) is not None

        await engine.dispose()

    asyncio.run(_run())
