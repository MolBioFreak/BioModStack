from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from services.conformational_mapping.contracts import canonical_sha256
from services.conformational_mapping.frustratometer_adapter import default_cm_frustratometer_settings
from services.frustratometer.settings import DIRECTORY


REPO_ROOT = Path(__file__).resolve().parents[3]
FRUSTRA_FIXTURE_PDB = Path(__file__).parent / "fixtures" / "frustratometer" / "real_1ubq" / "pdb"
CM_REAL_1UBQ_CIF = Path(__file__).parent / "fixtures" / "conformational_mapping" / "real_1ubq" / "1UBQ.protein-only-authoritative.cif"


def _load_analysis_plane():
    path = REPO_ROOT / "scripts/run_conformational_mapping_analysis_plane.py"
    spec = importlib.util.spec_from_file_location("cm_analysis_plane_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_production_cm_runner_uses_frustratometer_adapter_and_zero_legacy_imports() -> None:
    source = (REPO_ROOT / "scripts/run_conformational_mapping_analysis_plane.py").read_text(encoding="utf-8")
    assert "services.conformational_mapping.frustratometer_adapter" in source
    assert "build_cm_landscape_from_frustratometer_output" in source
    assert ("frustra" + "mpnn") not in source.lower()


def test_candidate_structure_path_preserves_symlink_for_no_follow_adapter(tmp_path: Path) -> None:
    module = _load_analysis_plane()
    target = tmp_path / "real.pdb"
    target.write_text("ATOM\n", encoding="utf-8")
    linked = tmp_path / "link.pdb"
    linked.symlink_to(target)
    resolved = module._candidate_structure_path(tmp_path, "link.pdb")
    assert resolved == linked
    assert resolved.is_symlink()
    with pytest.raises(RuntimeError, match="unsafe|relative"):
        module._candidate_structure_path(tmp_path, "../escape.pdb")


def test_cm_command_accepts_descriptor_backed_execution_path(tmp_path: Path) -> None:
    module = _load_analysis_plane()
    req = tmp_path / "req.json"
    req.write_text("{}", encoding="utf-8")
    norm = tmp_path / "normalized.pdb"
    norm.write_text("ATOM\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    runner = REPO_ROOT / "scripts/run_frustratometer.py"
    lib_dir = REPO_ROOT / "scripts/lib"
    argv = module._frustratometer_command(
        apptainer="apptainer",
        container=Path("/proc/self/fd/17"),
        runner_script=runner,
        lib_dir=lib_dir,
        request_json=req,
        normalized=norm,
        output_root=out_dir,
        gpu_id=2,
    )
    assert "/proc/self/fd/17" in argv
    assert argv[argv.index("CUDA_VISIBLE_DEVICES=2") - 1] == "--env"
    assert f"{norm.resolve()}:/bms/input/normalized.pdb:ro" in argv
    assert f"{out_dir.resolve()}:/bms/output:rw" in argv


def _write_1ubq_run_inputs(tmp_path: Path, *, symlink_candidate: bool = False):
    from services.conformational_mapping.import_snapshot import build_import_snapshot_from_mmcif

    req_dir = tmp_path / "request"
    req_dir.mkdir()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    cif_bytes = CM_REAL_1UBQ_CIF.read_bytes()
    real_cif = out_dir / "real_1ubq.cif"
    real_cif.write_bytes(cif_bytes)
    if symlink_candidate:
        cand_rel = "linked_1ubq.cif"
        (out_dir / cand_rel).symlink_to(real_cif)
    else:
        cand_rel = "real_1ubq.cif"
    cid = "cm_imp_1ubq_000000_deadbeef"
    snapshot = build_import_snapshot_from_mmcif(
        cif_bytes,
        target_id="1ubq-target",
        candidate_id=cid,
        original_source_path=cand_rel,
    )
    snapshots_path = req_dir / "cm_complex_snapshots_v1.json"
    snapshots_path.write_text(json.dumps([snapshot]), encoding="utf-8")
    container = tmp_path / "pytorch_frustratometer.sif"
    container.write_bytes(b"qualified-frustratometer-image")
    container_sha = hashlib.sha256(container.read_bytes()).hexdigest()
    (req_dir / "cm_runtime_registry_v1.json").write_text(
        json.dumps({"analysis_runtime": {"container_name": "pytorch_frustratometer.sif", "container_sha256": container_sha}}),
        encoding="utf-8",
    )
    request_doc = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": "req-plane-1",
        "request_sha256": "a" * 64,
        "backend": "external_import",
        "targets": [{"target_id": "1ubq-target", "target_order": 0}],
        "ordered_seeds": [0],
        "samples_per_seed": 1,
        "feature_policy": {"mode": "features_disabled_control_v1"},
        "runtime_policy": {"use_default_params": True},
        "analysis_policy": {
            "sign_zero_epsilon": 1e-6,
            "clash_detector_id": "bms_clash",
            "clash_detector_version": "1",
            "outer_support_minimum": 0.8,
            "inner_support_minimum": 0.6,
            "sign_consistency_minimum": 0.8,
            "clash_free_minimum": 0.9,
            "rank_stability_minimum": 0.6,
            "minimum_common_ranked_universe_size": 3,
        },
        "frustratometer_settings": default_cm_frustratometer_settings(),
        "frustratometer_requiredness": "required",
    }
    req_path = req_dir / "cm_request_v1.json"
    req_path.write_text(json.dumps(request_doc), encoding="utf-8")
    coord = {
        "backend": "external_import", "target_id": "1ubq-target", "staged_index": 0,
        "source_content_sha256": hashlib.sha256(cif_bytes).hexdigest(),
        "staged_receipt_sha256": "f" * 64,
    }
    ensemble = {
        "schema_name": "cm_ensemble",
        "schema_version": 1,
        "request_id": "req-plane-1",
        "request_sha256": "a" * 64,
        "backend": "external_import",
        "terminal_status": "complete",
        "expected_cardinality": 1,
        "expected_coordinates": [coord],
        "native_manifest_path": "cm_native_artifacts_v1.json",
        "native_manifest_sha256": "b" * 64,
        "resumable": False,
        "resume_key": "0" * 64,
        "candidates": [{
            "candidate_id": cid,
            "backend_coordinates": coord,
            "authoritative_structure_path": cand_rel,
            "authoritative_structure_sha256": hashlib.sha256(cif_bytes).hexdigest(),
            "sidecar_paths": [],
        }],
    }
    (out_dir / "cm_ensemble_v1.json").write_text(json.dumps(ensemble), encoding="utf-8")
    return req_path, snapshots_path, out_dir, container


def test_production_cm_runner_rejects_input_symlinks_no_follow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_analysis_plane()
    req_path, snapshots_path, out_dir, container = _write_1ubq_run_inputs(tmp_path, symlink_candidate=True)
    monkeypatch.setattr(sys, "argv", [
        "run_conformational_mapping_analysis_plane.py",
        "--request", str(req_path),
        "--snapshots", str(snapshots_path),
        "--out", str(out_dir),
        "--container", str(container),
        "--gpu-id", "0",
    ])
    with pytest.raises(Exception, match="symlink|without following"):
        module.main()


def test_cm_analysis_plane_omits_state_artifact_index_member_without_comparison_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_analysis_plane()
    req_path, snapshots_path, out_dir, container = _write_1ubq_run_inputs(tmp_path)

    def fake_exec(argv: list[str], _fd: int) -> None:
        bind_out = next(item for item in argv if item.endswith(":/bms/output:rw"))
        host_out = Path(bind_out.split(":/bms/output:rw")[0])
        shutil.copytree(FRUSTRA_FIXTURE_PDB, host_out / DIRECTORY)

    monkeypatch.setattr(module, "_execute_pinned_command", fake_exec)
    monkeypatch.setattr(sys, "argv", [
        "run_conformational_mapping_analysis_plane.py",
        "--request", str(req_path),
        "--snapshots", str(snapshots_path),
        "--out", str(out_dir),
        "--container", str(container),
        "--gpu-id", "0",
    ])
    module.main()
    index = json.loads((out_dir / "cm_derived_index_v1.json").read_text(encoding="utf-8"))
    assert "state_landscape_analyses" not in index
    assert len(index["landscapes"]) == 1
    assert index["landscapes"][0]["tool_id"] == "pytorch_frustratometer"
    assert index["landscapes"][0]["threshold_policy_id"] == "pytorch_frustratometer_singleresidue_v1"
    unsigned = {k: v for k, v in index.items() if k != "index_sha256"}
    assert index["index_sha256"] == canonical_sha256(unsigned)


def test_cm_analysis_plane_closes_pinned_container_when_execution_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_analysis_plane()
    req_path, snapshots_path, out_dir, container = _write_1ubq_run_inputs(tmp_path)
    closed = False

    class SpyPin(module._frustratometer_runtime.PinnedContainer):
        def close(self) -> None:
            nonlocal closed
            closed = True
            super().close()

    monkeypatch.setattr(module._frustratometer_runtime, "PinnedContainer", SpyPin)
    monkeypatch.setattr(module, "_execute_pinned_command", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(sys, "argv", [
        "run_conformational_mapping_analysis_plane.py",
        "--request", str(req_path),
        "--snapshots", str(snapshots_path),
        "--out", str(out_dir),
        "--container", str(container),
        "--gpu-id", "0",
    ])
    with pytest.raises(RuntimeError, match="boom"):
        module.main()
    assert closed is True
