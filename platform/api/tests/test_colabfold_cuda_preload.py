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
