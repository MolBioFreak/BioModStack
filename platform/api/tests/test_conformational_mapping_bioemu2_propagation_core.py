"""Tests for BioEmu2 time-lagged propagation (endpoints + rollouts), x0 preflight, resume, and finalization."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import pytest

from services.conformational_mapping.bioemu2 import (
    BioEmu2MappingError,
    bioemu2_candidate_id,
    build_bioemu2_runtime_bundle,
    canonical_json_bytes,
    canonical_sha256,
    finalize_bioemu2_ensemble,
    normalize_bioemu2_coordinates,
    stage_bioemu2_x0_sources,
    validate_bioemu2_schema,
    validate_rollout_rmsd_payload,
)
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_BACKEND_DIR,
    BIOEMU2_CHECKPOINT_BYTES,
    BIOEMU2_CHECKPOINT_RELPATH,
    BIOEMU2_CHECKPOINT_SHA256,
    BIOEMU2_CONFIG_BYTES,
    BIOEMU2_CONFIG_RELPATH,
    BIOEMU2_CONFIG_SHA256,
    BIOEMU2_HF_REPO,
    BIOEMU2_HF_REVISION,
    BIOEMU2_MODEL_ID,
    BIOEMU2_ROLLOUT_RMSD_FILENAME,
    BIOEMU2_UPSTREAM_COMMIT,
    BIOEMU2_UPSTREAM_REPO,
    BIOEMU2_UPSTREAM_TAG,
    build_bioemu2_coordinates,
    default_cm_bioemu2_settings,
)
from paths import get_container_dir, get_weights_root
from services.conformational_mapping import contracts as cm_contracts

REPO_ROOT = Path(__file__).resolve().parents[3]
BIOEMU2_SIF = Path(
    os.environ.get("BMS_BIOEMU2_CONTAINER_PATH")
    or os.environ.get("BMS_SELECTED_IMAGE_BIOEMU2_SIF")
    or (get_container_dir() / "bioemu2.sif")
)
BIOEMU2_WEIGHTS = Path(os.environ.get("BMS_BIOEMU2_WEIGHTS") or (get_weights_root() / "bioemu2"))
UBQ_SEQUENCE = "MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG"


def _make_snapshot(target_id: str, sequence: str = UBQ_SEQUENCE) -> dict:
    return {
        "schema_name": "cm_complex_snapshot",
        "schema_version": 1,
        "target_id": target_id,
        "target_order": 0,
        "original_source_path": "input/source.cif",
        "original_source_sha256": "1" * 64,
        "normalized_source_sha256": "2" * 64,
        "entities": [
            {
                "entity_type": "protein",
                "source_entity_id": "entity_1",
                "count": 1,
                "ordered_instance_ids": ["A"],
                "sequence": sequence,
            }
        ],
        "bonds": [],
        "instance_mappings": [
            {
                "source_entity_id": "entity_1",
                "source_instance_id": "A",
                "runtime_target_id": target_id,
                "runtime_entity_id": "1",
                "runtime_instance_id": "A",
                "runtime_order": 0,
                "candidate_id": "cand-placeholder",
                "output_entity_id": "1",
                "output_label_asym_id": "A",
                "output_auth_asym_id": "A",
                "output_entity_order": 0,
            }
        ],
        "admission": {
            "token_count": len(sequence),
            "atom_count": len(sequence) * 8,
            "token_limit": 4096,
            "conversion_omissions": [],
        },
        "unsupported_fields": [],
    }


def _make_request(
    target_id: str,
    *,
    ordered_seeds: list[int] | None = None,
    samples_per_seed: int = 2,
    bioemu2: dict | None = None,
) -> dict:
    req_id = str(uuid.uuid4())
    body = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": req_id,
        "backend": BIOEMU2_BACKEND,
        "targets": [{"target_id": target_id, "target_order": 0}],
        "ordered_seeds": ordered_seeds or [42],
        "samples_per_seed": samples_per_seed,
        "feature_policy": {
            "mode": "features_disabled_control_v1",
            "protein_msa_enabled": False,
            "templates_enabled": False,
            "rna_msa_enabled": False,
        },
        "runtime_policy": {"use_default_params": True},
        "analysis_policy": {
            "clash_detector_id": "bms_heavy_atom_clash",
            "clash_detector_version": "1",
        },
        "frustratometer_requiredness": "disabled",
        "frustratometer_settings": None,
        "bioemu2": bioemu2 or default_cm_bioemu2_settings(),
        "source": {"kind": "registered_snapshot", "sha256": "3" * 64},
        "created_by": {"principal_id": "test-user"},
    }
    body["request_sha256"] = canonical_sha256(body)
    return body


def _make_propagation_settings(
    *,
    propagation_mode: str,
    lag_time_ns: float,
    rollout_steps: int,
    x0_sources: list[dict],
    num_steps: int = 10,
    batch_size: int = 2,
    physicality_filter_mode: str = "high_quality",
    compute_pairwise_rmsd: bool = False,
) -> dict:
    return {
        **default_cm_bioemu2_settings(),
        "mode": "equilibrium",
        "num_steps": num_steps,
        "batch_size": batch_size,
        "physicality_filter_mode": physicality_filter_mode,
        "compute_pairwise_rmsd": compute_pairwise_rmsd,
        "sampling_kind": "propagation",
        "propagation": {
            "propagation_mode": propagation_mode,
            "lag_time_ns": lag_time_ns,
            "rollout_steps": rollout_steps,
            "x0_sources": x0_sources,
        },
    }


def _make_fake_weights(root: Path) -> tuple[str, int, str, int]:
    model_dir = root / "bioemu2-preview"
    model_dir.mkdir(parents=True, exist_ok=True)
    ckpt_bytes = b"FAKE_BIOEMU2_CKPT_BYTES"
    cfg_bytes = b"score_model: {use_dynamics_conditioning: true}\n"
    (model_dir / "checkpoint.ckpt").write_bytes(ckpt_bytes)
    (model_dir / "config.yaml").write_bytes(cfg_bytes)
    return (
        hashlib.sha256(ckpt_bytes).hexdigest(),
        len(ckpt_bytes),
        hashlib.sha256(cfg_bytes).hexdigest(),
        len(cfg_bytes),
    )


def _can_run_live_bioemu2_gpu() -> bool:
    if not BIOEMU2_SIF.is_file() or not (BIOEMU2_WEIGHTS / "bioemu2-preview" / "checkpoint.ckpt").is_file():
        return False
    if shutil.which("apptainer") is None:
        return False
    probe = subprocess.run(
        ["apptainer", "exec", "--nv", str(BIOEMU2_SIF), "python", "-c", "import torch; assert torch.cuda.is_available()"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return probe.returncode == 0


def test_equilibrium_vs_propagation_coordinate_normalization_and_candidate_id_determinism() -> None:
    eq_coord = {"backend": BIOEMU2_BACKEND, "target_id": "ubq_1ubq", "ordered_seed": 42, "sample_index": 0}
    eq_norm = normalize_bioemu2_coordinates(eq_coord)
    assert eq_norm == eq_coord
    eq_cid = bioemu2_candidate_id(eq_coord)
    assert eq_cid == cm_contracts.candidate_id(eq_coord)
    assert eq_cid == f"cm_be2_ubq-1ubq_{canonical_sha256(eq_norm)[:20]}"

    x0_sha = "a" * 64
    ep_coord = {
        "backend": BIOEMU2_BACKEND,
        "target_id": "ubq_1ubq",
        "ordered_seed": 42,
        "sample_index": 0,
        "sampling_kind": "propagation",
        "propagation_mode": "endpoints",
        "x0_index": 0,
        "x0_source_sha256": x0_sha,
        "x0_candidate_id": eq_cid,
        "lag_time_ns": 10,
        "step_index": 1,
        "time_ns": 10,
    }
    ep_norm = normalize_bioemu2_coordinates(ep_coord)
    assert isinstance(ep_norm["lag_time_ns"], float) and ep_norm["lag_time_ns"] == 10.0
    assert isinstance(ep_norm["time_ns"], float) and ep_norm["time_ns"] == 10.0
    ep_cid = bioemu2_candidate_id(ep_coord)
    assert ep_cid == f"cm_be2_ubq-1ubq_{canonical_sha256(ep_norm)[:20]}"
    assert ep_cid != eq_cid

    r0_coord = {
        **ep_norm,
        "propagation_mode": "rollout",
        "x0_candidate_id": None,
        "step_index": 0,
        "time_ns": 0,
    }
    r0_norm = normalize_bioemu2_coordinates(r0_coord)
    assert isinstance(r0_norm["time_ns"], float) and r0_norm["time_ns"] == 0.0
    r0_cid = bioemu2_candidate_id(r0_coord)
    assert r0_cid == f"cm_be2_ubq-1ubq_{canonical_sha256(r0_norm)[:20]}"
    assert len({eq_cid, ep_cid, r0_cid}) == 3

    x0_sources = [
        {
            "x0_index": 0,
            "source_id": "cm_src_0",
            "staged_path": "registered/cm_src_0.cif",
            "content_sha256": x0_sha,
            "x0_candidate_id": eq_cid,
            "x0_source_request_id": "req-prev",
            "label": "frame0",
        },
        {
            "x0_index": 1,
            "source_id": "cm_src_1",
            "staged_path": "registered/cm_src_1.cif",
            "content_sha256": "b" * 64,
            "x0_candidate_id": None,
            "x0_source_request_id": None,
            "label": None,
        },
    ]
    ep_settings = _make_propagation_settings(
        propagation_mode="endpoints", lag_time_ns=10.0, rollout_steps=1, x0_sources=x0_sources
    )
    ro_settings = _make_propagation_settings(
        propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=2, x0_sources=x0_sources
    )
    snap = _make_snapshot("ubq_1ubq", "ACDEF")
    ep_req = _make_request("ubq_1ubq", ordered_seeds=[42, 7], samples_per_seed=2, bioemu2=ep_settings)
    ep_bundle = build_bioemu2_runtime_bundle(ep_req, [snap])
    assert len(ep_bundle["expected_coordinates"]) == 2 * 2 * 2
    assert ep_bundle["coordinate_context"]["sampling_kind"] == "propagation"
    assert "staged_path" not in ep_bundle["coordinate_context"]["propagation"]["x0_sources"][0]
    for c in ep_bundle["expected_coordinates"]:
        assert normalize_bioemu2_coordinates(c) == c

    ro_req = _make_request("ubq_1ubq", ordered_seeds=[42], samples_per_seed=2, bioemu2=ro_settings)
    ro_bundle = build_bioemu2_runtime_bundle(ro_req, [snap])
    assert len(ro_bundle["expected_coordinates"]) == 2 * 1 * 2 * (2 + 1)
    for c in ro_bundle["expected_coordinates"]:
        assert normalize_bioemu2_coordinates(c) == c

    with pytest.raises(BioEmu2MappingError, match="keys are invalid"):
        normalize_bioemu2_coordinates({**eq_coord, "extra": 1})
    with pytest.raises(BioEmu2MappingError, match="step_index must be 1 for endpoints"):
        normalize_bioemu2_coordinates({**ep_norm, "step_index": 0, "time_ns": 0.0})
    with pytest.raises(BioEmu2MappingError, match="does not match step_index"):
        normalize_bioemu2_coordinates({**r0_norm, "step_index": 2, "time_ns": 15.0})
    with pytest.raises(BioEmu2MappingError, match="64-hex sha256"):
        normalize_bioemu2_coordinates({**ep_norm, "x0_source_sha256": "not-a-hash"})
    with pytest.raises(BioEmu2MappingError, match="lag_time_ns"):
        normalize_bioemu2_coordinates({**ep_norm, "lag_time_ns": 0.0, "time_ns": 0.0})


def test_x0_preflight_staging_and_tamper_symlink_rejection(tmp_path: Path) -> None:
    from prepare_bioemu2_conformational_mapping import prepare_bioemu2_preflight

    weights_root = tmp_path / "weights"
    ckpt_sha, ckpt_bytes, cfg_sha, cfg_bytes = _make_fake_weights(weights_root)

    req_root = tmp_path / "request_root"
    reg_dir = req_root / "registered"
    reg_dir.mkdir(parents=True)
    x0_bytes = b"data_x0\n#\n"
    x0_sha = hashlib.sha256(x0_bytes).hexdigest()
    x0_file = reg_dir / "cm_src_0.cif"
    x0_file.write_bytes(x0_bytes)

    snap = _make_snapshot("ubq_preflight", "ACDEF")
    x0_sources = [
        {
            "x0_index": 0,
            "source_id": "cm_src_0",
            "staged_path": "registered/cm_src_0.cif",
            "content_sha256": x0_sha,
            "x0_candidate_id": "cm_be2_ubq-preflight_0123456789abcdef0123",
            "x0_source_request_id": "00000000-0000-4000-8000-000000000001",
            "label": "start_A",
        }
    ]
    prop_settings = _make_propagation_settings(
        propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=2, x0_sources=x0_sources
    )
    req = _make_request("ubq_preflight", ordered_seeds=[42], samples_per_seed=1, bioemu2=prop_settings)
    req_path = req_root / "cm_request_v1.json"
    snaps_path = req_root / "cm_complex_snapshots_v1.json"
    req_path.write_bytes(canonical_json_bytes(req))
    snaps_path.write_bytes(canonical_json_bytes([snap]))

    out_dir = tmp_path / "preflight_ok"
    res = prepare_bioemu2_preflight(
        request_path=req_path,
        snapshots_path=snaps_path,
        weights_root=weights_root,
        out_dir=out_dir,
        expected_checkpoint_sha256=ckpt_sha,
        expected_checkpoint_bytes=ckpt_bytes,
        expected_config_sha256=cfg_sha,
        expected_config_bytes=cfg_bytes,
    )
    assert (out_dir / "x0" / "x0_0.cif").read_bytes() == x0_bytes
    assert (out_dir / "x0_plan.json").is_file()
    assert list(out_dir.rglob("checkpoint.ckpt")) == []
    exec_snap = res["execution_snapshot"]
    validate_bioemu2_schema("cm_bioemu2_execution_snapshot_v1", exec_snap)
    assert exec_snap["x0_plan"]["staged_count"] == 1
    assert exec_snap["x0_plan"]["manifest_path"] == "x0_plan.json"
    src_rec = exec_snap["x0_plan"]["sources"][0]
    assert src_rec["source_id"] == "cm_src_0"
    assert src_rec["source_path"] == "registered/cm_src_0.cif"
    assert src_rec["snapshot_path"] == "x0/x0_0.cif"
    assert src_rec["expected_sha256"] == x0_sha
    assert src_rec["verified_snapshot"]["sha256"] == x0_sha
    assert src_rec["verified_snapshot"]["logical_reference_only"] is False
    assert src_rec["x0_candidate_id"] == "cm_be2_ubq-preflight_0123456789abcdef0123"
    assert src_rec["x0_source_request_id"] == "00000000-0000-4000-8000-000000000001"
    assert src_rec["label"] == "start_A"

    # Equilibrium preflight must remain 100% unchanged
    eq_req = _make_request("ubq_preflight", ordered_seeds=[42], samples_per_seed=1)
    eq_req_path = req_root / "cm_request_eq.json"
    eq_req_path.write_bytes(canonical_json_bytes(eq_req))
    eq_out = tmp_path / "preflight_eq"
    eq_res = prepare_bioemu2_preflight(
        request_path=eq_req_path,
        snapshots_path=snaps_path,
        weights_root=weights_root,
        out_dir=eq_out,
        expected_checkpoint_sha256=ckpt_sha,
        expected_checkpoint_bytes=ckpt_bytes,
        expected_config_sha256=cfg_sha,
        expected_config_bytes=cfg_bytes,
    )
    assert "x0_plan" not in eq_res["execution_snapshot"]
    assert not (eq_out / "x0").exists()
    assert not (eq_out / "x0_plan.json").exists()

    # 1. Tampered x0 CIF bytes -> fail closed & cleanup out_dir
    x0_file.write_bytes(b"data_tampered\n#\n")
    tamper_out = tmp_path / "preflight_tampered"
    with pytest.raises(BioEmu2MappingError, match="SHA256 mismatch"):
        prepare_bioemu2_preflight(
            request_path=req_path,
            snapshots_path=snaps_path,
            weights_root=weights_root,
            out_dir=tamper_out,
            expected_checkpoint_sha256=ckpt_sha,
            expected_checkpoint_bytes=ckpt_bytes,
            expected_config_sha256=cfg_sha,
            expected_config_bytes=cfg_bytes,
        )
    assert not tamper_out.exists()

    # 2. Missing x0 CIF -> fail closed
    x0_file.unlink()
    with pytest.raises(BioEmu2MappingError, match="missing, symlinked, or unavailable"):
        stage_bioemu2_x0_sources(req_root, prop_settings, out_dir=tmp_path / "miss_out")

    # 3. Symlinked x0 CIF leaf -> fail closed
    external_cif = tmp_path / "external_real.cif"
    external_cif.write_bytes(x0_bytes)
    x0_file.symlink_to(external_cif)
    with pytest.raises(BioEmu2MappingError, match="missing, symlinked, or unavailable"):
        stage_bioemu2_x0_sources(req_root, prop_settings, out_dir=tmp_path / "sym_file_out")
    x0_file.unlink()

    # 4. Symlinked registered/ directory -> fail closed
    shutil.rmtree(reg_dir)
    external_dir = tmp_path / "external_reg"
    external_dir.mkdir()
    (external_dir / "cm_src_0.cif").write_bytes(x0_bytes)
    reg_dir.symlink_to(external_dir)
    with pytest.raises(BioEmu2MappingError, match="missing, symlinked, or unavailable"):
        stage_bioemu2_x0_sources(req_root, prop_settings, out_dir=tmp_path / "sym_dir_out")


def _build_synthetic_attestation(native_root: Path, request: dict, x0_plan_summary: dict, global_artifacts: list[dict]) -> dict:
    runtime_dir = native_root / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    exec_receipt = {
        "schema_name": "cm_bioemu2_execution_snapshot",
        "schema_version": 1,
        "status": "verified_before_execution",
        "model_id": BIOEMU2_MODEL_ID,
        "checkpoint": {
            "source_path": BIOEMU2_CHECKPOINT_RELPATH,
            "snapshot_path": BIOEMU2_CHECKPOINT_RELPATH,
            "expected_sha256": BIOEMU2_CHECKPOINT_SHA256,
            "observed_source": {"device": 1, "inode": 10, "mode": 0o444, "size": BIOEMU2_CHECKPOINT_BYTES, "mtime_ns": 1, "sha256": BIOEMU2_CHECKPOINT_SHA256, "bytes": BIOEMU2_CHECKPOINT_BYTES},
            "verified_snapshot": {"sha256": BIOEMU2_CHECKPOINT_SHA256, "bytes": BIOEMU2_CHECKPOINT_BYTES, "mode": 0o444, "logical_reference_only": True},
        },
        "config": {
            "source_path": BIOEMU2_CONFIG_RELPATH,
            "snapshot_path": BIOEMU2_CONFIG_RELPATH,
            "expected_sha256": BIOEMU2_CONFIG_SHA256,
            "observed_source": {"device": 1, "inode": 11, "mode": 0o444, "size": BIOEMU2_CONFIG_BYTES, "mtime_ns": 1, "sha256": BIOEMU2_CONFIG_SHA256, "bytes": BIOEMU2_CONFIG_BYTES},
            "verified_snapshot": {"sha256": BIOEMU2_CONFIG_SHA256, "bytes": BIOEMU2_CONFIG_BYTES, "mode": 0o444, "logical_reference_only": True},
        },
        "wrapper": {
            "source_path": "run_bioemu2_conformational_mapping.py",
            "snapshot_path": "bms-wrapper/run_bioemu2_conformational_mapping.py",
            "expected_sha256": None,
            "observed_source": {"device": 1, "inode": 12, "mode": 0o444, "size": 100, "mtime_ns": 1, "sha256": "a" * 64, "bytes": 100},
            "verified_snapshot": {"sha256": "a" * 64, "bytes": 100, "mode": 0o444, "logical_reference_only": False},
        },
        "x0_plan": x0_plan_summary,
    }
    validate_bioemu2_schema("cm_bioemu2_execution_snapshot_v1", exec_receipt)
    exec_bytes = canonical_json_bytes(exec_receipt)
    (runtime_dir / "execution-snapshot-receipt.json").write_bytes(exec_bytes)
    (runtime_dir / "feature-policy.json").write_bytes(canonical_json_bytes(request["feature_policy"]))
    (runtime_dir / "config.json").write_bytes(canonical_json_bytes(request["bioemu2"]))
    (runtime_dir / "composition-audit.json").write_text("[]", encoding="utf-8")
    (runtime_dir / "coordinate-context.json").write_text("{}", encoding="utf-8")
    (runtime_dir / "msa-record.json").write_text("{}", encoding="utf-8")
    att_body = {
        "schema_name": "cm_bioemu2_runtime_attestation",
        "schema_version": 1,
        "status": "observed_and_verified",
        "runtime_image": {"sha256": "b" * 64, "bytes": 1234, "measurement": "unit", "host_observed_source": None, "host_verified_snapshot": None, "receipt": None},
        "execution_snapshot": {"receipt": exec_receipt, "sha256": hashlib.sha256(exec_bytes).hexdigest(), "bytes": len(exec_bytes)},
        "checkpoint": {"sha256": BIOEMU2_CHECKPOINT_SHA256, "bytes": BIOEMU2_CHECKPOINT_BYTES, "relative_path": BIOEMU2_CHECKPOINT_RELPATH, "logical_reference_only": True},
        "config": {"sha256": BIOEMU2_CONFIG_SHA256, "bytes": BIOEMU2_CONFIG_BYTES, "relative_path": BIOEMU2_CONFIG_RELPATH, "logical_reference_only": True},
        "backend_source": {
            "distribution": "bioemu2", "distribution_version": "0.1.0rc0", "commit": BIOEMU2_UPSTREAM_COMMIT,
            "upstream_repo": BIOEMU2_UPSTREAM_REPO, "upstream_tag": BIOEMU2_UPSTREAM_TAG,
            "hf_repo": BIOEMU2_HF_REPO, "hf_revision": BIOEMU2_HF_REVISION,
            "measurement": "unit", "manifest_sha256": None,
        },
        "executed_wrapper": {"relative_path": "bms-wrapper/run_bioemu2_conformational_mapping.py", "sha256": "a" * 64, "bytes": 100},
        "backend_version": "0.1.0rc0", "backend_commit": BIOEMU2_UPSTREAM_COMMIT,
        "runtime_identity": "unit-test-bioemu2-prop", "container_digest": "sha256:" + "b" * 64,
        "checkpoint_sha256": BIOEMU2_CHECKPOINT_SHA256, "config_sha256": BIOEMU2_CONFIG_SHA256,
        "model_id": BIOEMU2_MODEL_ID,
        "offline_enforcement": {"hf_hub_offline": True, "transformers_offline": True, "network_guard_active": True, "blocked_network_attempts": []},
        "build_provenance": None, "started_at": "2026-12-01T21:00:00Z", "completed_at": "2026-12-01T21:00:05Z",
        "command": ["run_bioemu2_conformational_mapping.py"],
        "global_artifacts": global_artifacts,
    }
    att = {**att_body, "attestation_sha256": canonical_sha256(att_body)}
    (runtime_dir / "bioemu2-runtime-attestation.json").write_bytes(canonical_json_bytes(att))
    return att


def test_validate_rollout_rmsd_and_finalize_rollout_contracts(tmp_path: Path) -> None:
    x0_sha = "c" * 64
    x0_sources = [
        {
            "x0_index": 0,
            "source_id": "cm_src_0",
            "staged_path": "registered/cm_src_0.cif",
            "content_sha256": x0_sha,
            "x0_candidate_id": None,
            "x0_source_request_id": None,
            "label": "x0_start",
        }
    ]
    snap = _make_snapshot("ubq_ro", "ACDEF")
    settings = _make_propagation_settings(
        propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=2, x0_sources=x0_sources
    )
    request = _make_request("ubq_ro", ordered_seeds=[42], samples_per_seed=1, bioemu2=settings)
    expected_coords = build_bioemu2_coordinates(
        request["targets"], request["ordered_seeds"], 1, bioemu2_settings=settings
    )
    assert len(expected_coords) == 3

    native_root = tmp_path / "native_bioemu2"
    run_rel = "runs/ubq-ro/x0_0/seed_42/rollout_0"
    run_dir = native_root / run_rel
    run_dir.mkdir(parents=True)
    (native_root / "conformers").mkdir(parents=True)

    phys_raw = [
        {"frame": 0, "status": "passed", "reason": None},
        {"frame": 1, "status": "rejected", "reason": "bad_bonds_backbone"},
        {"frame": 2, "status": "not_checked", "reason": None},
    ]
    (run_dir / "physicality.json").write_text(json.dumps(phys_raw), encoding="utf-8")
    (run_dir / "topology.cif").write_text("data_top\n#\n", encoding="utf-8")
    (run_dir / "rollout.xtc").write_bytes(b"XTC_PLACEHOLDER")
    (run_dir / "system.yaml").write_text("entities: []\n", encoding="utf-8")

    ledger_rows = []
    cids = []
    for step_idx, coords in enumerate(expected_coords):
        cid = bioemu2_candidate_id(coords)
        cids.append(cid)
        cif_bytes = f"data_{cid}\n#\n".encode("utf-8")
        (native_root / "conformers" / f"{cid}.cif").write_bytes(cif_bytes)
        entry = phys_raw[step_idx]
        ledger_rows.append(
            canonical_json_bytes(
                {
                    "coordinates": coords,
                    "candidate_id": cid,
                    "run_dir": run_rel,
                    "frame_index": step_idx,
                    "physicality": {
                        "status": entry["status"],
                        "reason": entry["reason"],
                        "mode": "high_quality",
                        "checked": entry["status"] != "not_checked",
                    },
                    "artifacts": [
                        {
                            "semantic_role": "authoritative_cif",
                            "relative_path": f"conformers/{cid}.cif",
                            "sha256": hashlib.sha256(cif_bytes).hexdigest(),
                            "bytes": len(cif_bytes),
                        }
                    ],
                }
            ).decode("utf-8")
        )
    (native_root / "cm_bioemu2_coordinate_ledger_v1.jsonl").write_text("\n".join(ledger_rows) + "\n", encoding="utf-8")

    rollout_rmsd = {
        "schema_name": "bioemu2_rollout_rmsd",
        "schema_version": 1,
        "lag_time_ns": 10.0,
        "atom_selection": "CA",
        "units": "angstrom",
        "time_units": "ns",
        "rollouts": [
            {
                "rollout_id": "x0_s42_r0",
                "target_id": "ubq_ro",
                "x0_index": 0,
                "x0_source_sha256": x0_sha,
                "x0_candidate_id": None,
                "ordered_seed": 42,
                "sample_index": 0,
                "candidate_ids": cids,
                "step_indices": [0, 1, 2],
                "time_ns": [0.0, 10.0, 20.0],
                "rmsd_to_x0_angstrom": [0.0, 1.45, 2.31],
            }
        ],
    }
    validate_rollout_rmsd_payload(rollout_rmsd, expected_candidate_ids=cids, expected_lag_time_ns=10.0, expected_rollout_steps=2)
    bad_step0 = json.loads(json.dumps(rollout_rmsd))
    bad_step0["rollouts"][0]["rmsd_to_x0_angstrom"][0] = 0.05
    with pytest.raises(BioEmu2MappingError, match="must be 0.0"):
        validate_rollout_rmsd_payload(bad_step0)
    bad_neg = json.loads(json.dumps(rollout_rmsd))
    bad_neg["rollouts"][0]["rmsd_to_x0_angstrom"][1] = -0.1
    with pytest.raises(BioEmu2MappingError, match="invalid"):
        validate_rollout_rmsd_payload(bad_neg)
    bad_nan = json.loads(json.dumps(rollout_rmsd))
    bad_nan["rollouts"][0]["rmsd_to_x0_angstrom"][1] = float("nan")
    with pytest.raises(BioEmu2MappingError, match="invalid"):
        validate_rollout_rmsd_payload(bad_nan)
    bad_extra = {**rollout_rmsd, "extra_summary": 1.0}
    with pytest.raises(BioEmu2MappingError, match="unexpected keys"):
        validate_rollout_rmsd_payload(bad_extra)

    (native_root / BIOEMU2_ROLLOUT_RMSD_FILENAME).write_bytes(canonical_json_bytes(rollout_rmsd))
    x0_plan_summary = {
        "propagation_mode": "rollout",
        "lag_time_ns": 10.0,
        "rollout_steps": 2,
        "staged_count": 1,
        "manifest_path": "x0_plan.json",
        "sources": [
            {
                "x0_index": 0,
                "source_id": "cm_src_0",
                "source_path": "registered/cm_src_0.cif",
                "snapshot_path": "x0/x0_0.cif",
                "expected_sha256": x0_sha,
                "observed_source": {"device": 1, "inode": 20, "mode": 0o644, "size": 10, "mtime_ns": 1, "sha256": x0_sha, "bytes": 10},
                "verified_snapshot": {"sha256": x0_sha, "bytes": 10, "mode": 0o444, "logical_reference_only": False},
                "x0_candidate_id": None,
                "x0_source_request_id": None,
                "label": "x0_start",
            }
        ],
    }
    global_artifacts = [
        {"semantic_role": "feature_policy", "relative_path": "runtime/feature-policy.json"},
        {"semantic_role": "runtime_config", "relative_path": "runtime/config.json"},
        {"semantic_role": "composition_audit", "relative_path": "runtime/composition-audit.json"},
        {"semantic_role": "coordinate_context", "relative_path": "runtime/coordinate-context.json"},
        {"semantic_role": "msa_record", "relative_path": "runtime/msa-record.json"},
        {"semantic_role": "execution_snapshot_receipt", "relative_path": "runtime/execution-snapshot-receipt.json"},
        {"semantic_role": "coordinate_ledger", "relative_path": "cm_bioemu2_coordinate_ledger_v1.jsonl"},
        {"semantic_role": "runtime_attestation", "relative_path": "runtime/bioemu2-runtime-attestation.json"},
        {"semantic_role": "optional_analytics", "relative_path": BIOEMU2_ROLLOUT_RMSD_FILENAME},
    ]
    att = _build_synthetic_attestation(native_root, request, x0_plan_summary, global_artifacts)
    out_dir = tmp_path / BIOEMU2_BACKEND_DIR
    native_manifest, ensemble_manifest = finalize_bioemu2_ensemble(request, [snap], native_root, out_dir, att)
    assert ensemble_manifest["sampling_kind"] == "propagation"
    assert ensemble_manifest["propagation"] == {
        "propagation_mode": "rollout",
        "lag_time_ns": 10.0,
        "rollout_steps": 2,
        "x0_sources": [
            {
                "x0_index": 0,
                "source_id": "cm_src_0",
                "content_sha256": x0_sha,
                "x0_candidate_id": None,
                "x0_source_request_id": None,
                "label": "x0_start",
            }
        ],
    }
    assert [c["physicality"]["status"] for c in ensemble_manifest["candidates"]] == ["passed", "rejected", "not_checked"]
    rollout_entries = [f for f in native_manifest["files"] if f["relative_path"] == f"native/{BIOEMU2_ROLLOUT_RMSD_FILENAME}"]
    assert len(rollout_entries) == 1
    assert rollout_entries[0]["semantic_role"] == "optional_analytics"

    # Missing bioemu2_rollout_rmsd_v1.json on protein rollout -> fail closed
    (native_root / BIOEMU2_ROLLOUT_RMSD_FILENAME).unlink()
    att_no_rmsd = _build_synthetic_attestation(native_root, request, x0_plan_summary, global_artifacts[:-1])
    with pytest.raises(BioEmu2MappingError, match="missing required bioemu2_rollout_rmsd_v1.json"):
        finalize_bioemu2_ensemble(request, [snap], native_root, tmp_path / "out_missing_rmsd", att_no_rmsd)


def _run_bioemu2_in_container(
    *,
    preflight_dir: Path,
    native_out: Path,
    partial_dir: Path | None,
    bind_root: Path,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        "apptainer",
        "exec",
        "--nv",
        "--env",
        "HF_HUB_OFFLINE=1,TRANSFORMERS_OFFLINE=1",
        "-B",
        f"{BIOEMU2_WEIGHTS}:/weights/bioemu2:ro",
        "-B",
        f"{REPO_ROOT}:{REPO_ROOT}:ro",
        "-B",
        f"{bind_root}:{bind_root}",
        str(BIOEMU2_SIF),
        "python3",
        str(preflight_dir / "execution-snapshot" / "bms-wrapper" / "run_bioemu2_conformational_mapping.py"),
        "--preflight",
        str(preflight_dir),
        "--weights-root",
        "/weights/bioemu2",
        "--out",
        str(native_out),
    ]
    if partial_dir is not None:
        cmd.extend(["--partial-dir", str(partial_dir)])
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)


def test_live_offline_gpu_propagation_endpoints_and_rollout(tmp_path: Path) -> None:
    """Live GPU bioemu2.sif proof of endpoints + rollout, x0 chaining, partial_dir resume, and rollout RMSD."""
    if not _can_run_live_bioemu2_gpu():
        pytest.skip("Requires local bioemu2.sif + sealed weights + Apptainer --nv GPU access")

    real_ckpt_inode = (BIOEMU2_WEIGHTS / "bioemu2-preview" / "checkpoint.ckpt").stat().st_ino
    snap = _make_snapshot("ubq_prop", UBQ_SEQUENCE)

    # Step 0: Generate a real offline 1UBQ x0 CIF via 1-sample equilibrium BioEmu2 run
    eq_root = tmp_path / "eq_seed_req"
    eq_root.mkdir()
    eq_req = _make_request(
        "ubq_prop",
        ordered_seeds=[11],
        samples_per_seed=1,
        bioemu2={
            **default_cm_bioemu2_settings(),
            "num_steps": 10,
            "batch_size": 1,
            "compute_pairwise_rmsd": False,
        },
    )
    eq_req_path = eq_root / "cm_request_v1.json"
    eq_snaps_path = eq_root / "cm_complex_snapshots_v1.json"
    eq_req_path.write_bytes(canonical_json_bytes(eq_req))
    eq_snaps_path.write_bytes(canonical_json_bytes([snap]))
    eq_preflight = tmp_path / "eq_preflight"
    prep0 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "prepare_bioemu2_conformational_mapping.py"),
            "--request", str(eq_req_path),
            "--snapshots", str(eq_snaps_path),
            "--weights-root", str(BIOEMU2_WEIGHTS),
            "--out", str(eq_preflight),
        ],
        capture_output=True, text=True, check=False,
    )
    assert prep0.returncode == 0, prep0.stderr
    eq_native = tmp_path / "eq_native"
    run0 = _run_bioemu2_in_container(
        preflight_dir=eq_preflight, native_out=eq_native, partial_dir=None, bind_root=tmp_path
    )
    assert run0.returncode == 0, f"EQ STDOUT:\n{run0.stdout}\nEQ STDERR:\n{run0.stderr}"
    eq_cifs = list((eq_native / "conformers").glob("*.cif"))
    assert len(eq_cifs) == 1
    x0_cif_bytes = eq_cifs[0].read_bytes()
    x0_sha = hashlib.sha256(x0_cif_bytes).hexdigest()
    x0_candidate_id = eq_cifs[0].stem
    x0_source_request_id = eq_req["request_id"]

    # Part A: Live GPU ENDPOINTS propagation + batch-level partial_dir resume
    ep_root = tmp_path / "ep_req"
    (ep_root / "registered").mkdir(parents=True)
    (ep_root / "registered" / "cm_src_ubq.cif").write_bytes(x0_cif_bytes)
    ep_x0_sources = [
        {
            "x0_index": 0,
            "source_id": "cm_src_ubq",
            "staged_path": "registered/cm_src_ubq.cif",
            "content_sha256": x0_sha,
            "x0_candidate_id": x0_candidate_id,
            "x0_source_request_id": x0_source_request_id,
            "label": "ubq_eq_frame0",
        }
    ]
    ep_settings = _make_propagation_settings(
        propagation_mode="endpoints",
        lag_time_ns=10.0,
        rollout_steps=1,
        x0_sources=ep_x0_sources,
        num_steps=10,
        batch_size=1,
        physicality_filter_mode="high_quality",
        compute_pairwise_rmsd=True,
    )
    ep_req = _make_request("ubq_prop", ordered_seeds=[42], samples_per_seed=2, bioemu2=ep_settings)
    ep_req_path = ep_root / "cm_request_v1.json"
    ep_snaps_path = ep_root / "cm_complex_snapshots_v1.json"
    ep_req_path.write_bytes(canonical_json_bytes(ep_req))
    ep_snaps_path.write_bytes(canonical_json_bytes([snap]))
    ep_preflight = tmp_path / "ep_preflight"
    prep_ep = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "prepare_bioemu2_conformational_mapping.py"),
            "--request", str(ep_req_path),
            "--snapshots", str(ep_snaps_path),
            "--weights-root", str(BIOEMU2_WEIGHTS),
            "--out", str(ep_preflight),
        ],
        capture_output=True, text=True, check=False,
    )
    assert prep_ep.returncode == 0, prep_ep.stderr
    assert list(ep_preflight.rglob("checkpoint.ckpt")) == []
    ep_exec_snap = json.loads((ep_preflight / "cm_bioemu2_execution_snapshot_v1.json").read_text(encoding="utf-8"))
    validate_bioemu2_schema("cm_bioemu2_execution_snapshot_v1", ep_exec_snap)
    assert ep_exec_snap["checkpoint"]["observed_source"]["inode"] == real_ckpt_inode
    assert ep_exec_snap["x0_plan"]["sources"][0]["verified_snapshot"]["sha256"] == x0_sha

    ep_native = tmp_path / "ep_native"
    ep_partial = tmp_path / "ep_partial"
    run_ep = _run_bioemu2_in_container(
        preflight_dir=ep_preflight, native_out=ep_native, partial_dir=ep_partial, bind_root=tmp_path
    )
    assert run_ep.returncode == 0, f"EP STDOUT:\n{run_ep.stdout}\nEP STDERR:\n{run_ep.stderr}"
    ep_done_markers = sorted(p.name for p in ep_partial.rglob("*.done"))
    assert ep_done_markers == ["endpoints_000000-000001.done", "endpoints_000001-000002.done"]

    ep_native_resumed = tmp_path / "ep_native_resumed"
    run_ep_res = _run_bioemu2_in_container(
        preflight_dir=ep_preflight, native_out=ep_native_resumed, partial_dir=ep_partial, bind_root=tmp_path
    )
    assert run_ep_res.returncode == 0, run_ep_res.stderr
    ep_orig_cifs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (ep_native / "conformers").glob("*.cif")}
    ep_res_cifs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (ep_native_resumed / "conformers").glob("*.cif")}
    assert ep_orig_cifs == ep_res_cifs and len(ep_orig_cifs) == 2

    # Delete batch 1 and resume to prove mid-run batch-level partial_dir resume
    for p in list(ep_partial.rglob("endpoints_000001-000002.*")):
        p.unlink()
    ep_native_mid = tmp_path / "ep_native_mid_resume"
    run_ep_mid = _run_bioemu2_in_container(
        preflight_dir=ep_preflight, native_out=ep_native_mid, partial_dir=ep_partial, bind_root=tmp_path
    )
    assert run_ep_mid.returncode == 0, run_ep_mid.stderr
    ep_mid_cifs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (ep_native_mid / "conformers").glob("*.cif")}
    assert ep_mid_cifs == ep_orig_cifs

    ep_canon = tmp_path / "ep_canonical"
    fin_ep = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "finalize_bioemu2_conformational_mapping.py"),
            "--request", str(ep_req_path),
            "--snapshots", str(ep_snaps_path),
            "--native-root", str(ep_native),
            "--runtime", str(ep_native / "runtime" / "bioemu2-runtime-attestation.json"),
            "--out", str(ep_canon),
        ],
        capture_output=True, text=True, check=False,
    )
    assert fin_ep.returncode == 0, fin_ep.stderr
    ep_ens = json.loads((ep_canon / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    ep_att = json.loads((ep_canon / "cm_bioemu2_runtime_attestation_v1.json").read_text(encoding="utf-8"))
    validate_bioemu2_schema("cm_bioemu2_runtime_attestation_v1", ep_att)
    assert ep_att["offline_enforcement"]["blocked_network_attempts"] == []
    assert ep_att["checkpoint"]["inode"] == real_ckpt_inode
    assert ep_ens["sampling_kind"] == "propagation"
    assert ep_ens["propagation"]["propagation_mode"] == "endpoints"
    assert ep_ens["propagation"]["lag_time_ns"] == 10.0
    assert ep_ens["propagation"]["rollout_steps"] == 1
    assert "staged_path" not in ep_ens["propagation"]["x0_sources"][0]
    assert ep_ens["expected_cardinality"] == 2
    assert len(ep_ens["candidates"]) == 2
    for cand in ep_ens["candidates"]:
        bc = cand["backend_coordinates"]
        assert bc["sampling_kind"] == "propagation"
        assert bc["propagation_mode"] == "endpoints"
        assert bc["step_index"] == 1
        assert bc["time_ns"] == 10.0
        assert bc["x0_source_sha256"] == x0_sha
        assert bc["x0_candidate_id"] == x0_candidate_id
        assert cand["physicality"]["status"] in {"passed", "rejected", "not_checked"}
    assert not (ep_canon / "native" / BIOEMU2_ROLLOUT_RMSD_FILENAME).exists()

    # Part B: Live GPU ROLLOUT propagation + step-level partial_dir resume + rollout RMSD
    ro_root = tmp_path / "ro_req"
    (ro_root / "registered").mkdir(parents=True)
    (ro_root / "registered" / "cm_src_ubq.cif").write_bytes(x0_cif_bytes)
    ro_settings = _make_propagation_settings(
        propagation_mode="rollout",
        lag_time_ns=10.0,
        rollout_steps=2,
        x0_sources=ep_x0_sources,
        num_steps=10,
        batch_size=2,
        physicality_filter_mode="high_quality",
        compute_pairwise_rmsd=False,
    )
    ro_req = _make_request("ubq_prop", ordered_seeds=[42], samples_per_seed=2, bioemu2=ro_settings)
    ro_req_path = ro_root / "cm_request_v1.json"
    ro_snaps_path = ro_root / "cm_complex_snapshots_v1.json"
    ro_req_path.write_bytes(canonical_json_bytes(ro_req))
    ro_snaps_path.write_bytes(canonical_json_bytes([snap]))
    ro_preflight = tmp_path / "ro_preflight"
    prep_ro = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "prepare_bioemu2_conformational_mapping.py"),
            "--request", str(ro_req_path),
            "--snapshots", str(ro_snaps_path),
            "--weights-root", str(BIOEMU2_WEIGHTS),
            "--out", str(ro_preflight),
        ],
        capture_output=True, text=True, check=False,
    )
    assert prep_ro.returncode == 0, prep_ro.stderr

    ro_native = tmp_path / "ro_native"
    ro_partial = tmp_path / "ro_partial"
    run_ro = _run_bioemu2_in_container(
        preflight_dir=ro_preflight, native_out=ro_native, partial_dir=ro_partial, bind_root=tmp_path
    )
    assert run_ro.returncode == 0, f"RO STDOUT:\n{run_ro.stdout}\nRO STDERR:\n{run_ro.stderr}"
    ro_done_markers = sorted(p.name for p in ro_partial.rglob("*.done"))
    assert ro_done_markers == ["step_000001.done", "step_000002.done"]

    ro_native_res = tmp_path / "ro_native_resumed"
    run_ro_res = _run_bioemu2_in_container(
        preflight_dir=ro_preflight, native_out=ro_native_res, partial_dir=ro_partial, bind_root=tmp_path
    )
    assert run_ro_res.returncode == 0, run_ro_res.stderr
    ro_orig_cifs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (ro_native / "conformers").glob("*.cif")}
    ro_res_cifs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (ro_native_res / "conformers").glob("*.cif")}
    assert ro_orig_cifs == ro_res_cifs and len(ro_orig_cifs) == 6
    assert (ro_native / BIOEMU2_ROLLOUT_RMSD_FILENAME).read_bytes() == (ro_native_res / BIOEMU2_ROLLOUT_RMSD_FILENAME).read_bytes()

    # Delete step 2 checkpoint, keep step 1 + RNG state, re-run -> bit-for-bit identical
    for p in list(ro_partial.rglob("step_000002.*")):
        p.unlink()
    ro_native_step2 = tmp_path / "ro_native_step2_resume"
    run_ro_s2 = _run_bioemu2_in_container(
        preflight_dir=ro_preflight, native_out=ro_native_step2, partial_dir=ro_partial, bind_root=tmp_path
    )
    assert run_ro_s2.returncode == 0, run_ro_s2.stderr
    ro_s2_cifs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (ro_native_step2 / "conformers").glob("*.cif")}
    assert ro_s2_cifs == ro_orig_cifs
    assert (ro_native_step2 / BIOEMU2_ROLLOUT_RMSD_FILENAME).read_bytes() == (ro_native / BIOEMU2_ROLLOUT_RMSD_FILENAME).read_bytes()

    ro_canon = tmp_path / "ro_canonical"
    fin_ro = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "finalize_bioemu2_conformational_mapping.py"),
            "--request", str(ro_req_path),
            "--snapshots", str(ro_snaps_path),
            "--native-root", str(ro_native),
            "--runtime", str(ro_native / "runtime" / "bioemu2-runtime-attestation.json"),
            "--out", str(ro_canon),
        ],
        capture_output=True, text=True, check=False,
    )
    assert fin_ro.returncode == 0, fin_ro.stderr

    ro_ens = json.loads((ro_canon / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    ro_nat = json.loads((ro_canon / "cm_native_artifacts_v1.json").read_text(encoding="utf-8"))
    ro_att = json.loads((ro_canon / "cm_bioemu2_runtime_attestation_v1.json").read_text(encoding="utf-8"))
    validate_bioemu2_schema("cm_bioemu2_runtime_attestation_v1", ro_att)
    assert ro_att["offline_enforcement"]["blocked_network_attempts"] == []
    assert ro_att["checkpoint"]["inode"] == real_ckpt_inode
    assert ro_ens["sampling_kind"] == "propagation"
    assert ro_ens["propagation"]["propagation_mode"] == "rollout"
    assert ro_ens["propagation"]["lag_time_ns"] == 10.0
    assert ro_ens["propagation"]["rollout_steps"] == 2
    assert ro_ens["expected_cardinality"] == 6
    assert len(ro_ens["candidates"]) == 6
    assert [c["backend_coordinates"]["step_index"] for c in ro_ens["candidates"]] == [0, 1, 2, 0, 1, 2]
    assert [c["backend_coordinates"]["time_ns"] for c in ro_ens["candidates"]] == [0.0, 10.0, 20.0, 0.0, 10.0, 20.0]
    for cand in ro_ens["candidates"]:
        assert cand["physicality"]["status"] in {"passed", "rejected", "not_checked"}
        assert (ro_canon / cand["authoritative_structure_path"]).stat().st_size > 1000

    rmsd_file = ro_canon / "native" / BIOEMU2_ROLLOUT_RMSD_FILENAME
    assert rmsd_file.is_file()
    rmsd_payload = json.loads(rmsd_file.read_text(encoding="utf-8"))
    validate_rollout_rmsd_payload(
        rmsd_payload,
        expected_candidate_ids=[c["candidate_id"] for c in ro_ens["candidates"]],
        expected_lag_time_ns=10.0,
        expected_rollout_steps=2,
    )
    assert len(rmsd_payload["rollouts"]) == 2
    assert [r["rollout_id"] for r in rmsd_payload["rollouts"]] == ["x0_s42_r0", "x0_s42_r1"]
    for r in rmsd_payload["rollouts"]:
        assert r["rmsd_to_x0_angstrom"][0] == 0.0
        assert r["rmsd_to_x0_angstrom"][1] > 0.0
        assert r["rmsd_to_x0_angstrom"][2] > 0.0
    rmsd_manifest_rows = [f for f in ro_nat["files"] if f["relative_path"] == f"native/{BIOEMU2_ROLLOUT_RMSD_FILENAME}"]
    assert len(rmsd_manifest_rows) == 1
    assert rmsd_manifest_rows[0]["semantic_role"] == "optional_analytics"

    xtc_check = subprocess.run(
        [
            "apptainer", "exec", "-B", f"{tmp_path}:{tmp_path}:ro", str(BIOEMU2_SIF),
            "python3", "-c",
            f"import glob, mdtraj; xtcs = glob.glob('{ro_canon}/native/runs/ubq-prop*/x0_0/seed_42/rollout_0/rollout.xtc'); tops = glob.glob('{ro_canon}/native/runs/ubq-prop*/x0_0/seed_42/rollout_0/topology.cif'); assert len(xtcs) == 1 and len(tops) == 1; t = mdtraj.load(xtcs[0], top=tops[0]); assert t.n_frames == 3; assert list(t.time) == [0.0, 10000.0, 20000.0], list(t.time); print('XTC_OK', list(t.time))",
        ],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert xtc_check.returncode == 0, f"{xtc_check.stdout}\n{xtc_check.stderr}"
    assert list(tmp_path.rglob("checkpoint.ckpt")) == []

    # Part C: Atom/topology mismatch x0 CIF fails closed in worker
    bad_root = tmp_path / "bad_x0_req"
    (bad_root / "registered").mkdir(parents=True)
    bad_lines = [ln for ln in x0_cif_bytes.decode("utf-8").splitlines() if not (ln.startswith("ATOM ") and " 76 " in ln)]
    bad_cif_bytes = ("\n".join(bad_lines) + "\n").encode("utf-8")
    bad_sha = hashlib.sha256(bad_cif_bytes).hexdigest()
    (bad_root / "registered" / "cm_src_bad.cif").write_bytes(bad_cif_bytes)
    bad_settings = _make_propagation_settings(
        propagation_mode="endpoints",
        lag_time_ns=10.0,
        rollout_steps=1,
        x0_sources=[
            {
                "x0_index": 0,
                "source_id": "cm_src_bad",
                "staged_path": "registered/cm_src_bad.cif",
                "content_sha256": bad_sha,
                "x0_candidate_id": None,
                "x0_source_request_id": None,
                "label": "truncated",
            }
        ],
        num_steps=10,
        batch_size=1,
    )
    bad_req = _make_request("ubq_prop", ordered_seeds=[42], samples_per_seed=1, bioemu2=bad_settings)
    (bad_root / "cm_request_v1.json").write_bytes(canonical_json_bytes(bad_req))
    (bad_root / "cm_complex_snapshots_v1.json").write_bytes(canonical_json_bytes([snap]))
    bad_preflight = tmp_path / "bad_preflight"
    prep_bad = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "prepare_bioemu2_conformational_mapping.py"),
            "--request", str(bad_root / "cm_request_v1.json"),
            "--snapshots", str(bad_root / "cm_complex_snapshots_v1.json"),
            "--weights-root", str(BIOEMU2_WEIGHTS),
            "--out", str(bad_preflight),
        ],
        capture_output=True, text=True, check=False,
    )
    assert prep_bad.returncode == 0, prep_bad.stderr
    bad_run = _run_bioemu2_in_container(
        preflight_dir=bad_preflight, native_out=tmp_path / "bad_native", partial_dir=None, bind_root=tmp_path
    )
    assert bad_run.returncode != 0
    assert "atom/topology mismatch" in (bad_run.stderr + bad_run.stdout).lower()


def test_worker_supports_propagation_guard_and_partial_fingerprint_mismatch(tmp_path: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "run_bioemu2_cm_prop_guards",
        REPO_ROOT / "scripts" / "run_bioemu2_conformational_mapping.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    pdir = tmp_path / "partial_fp"
    fp1 = {"target_id": "ubq", "lag_time_ns": 10.0, "x0_source_sha256": "a" * 64}
    fp2 = {"target_id": "ubq", "lag_time_ns": 20.0, "x0_source_sha256": "a" * 64}
    mod._verify_or_write_partial_fingerprint(pdir, fp1)
    mod._verify_or_write_partial_fingerprint(pdir, fp1)
    with pytest.raises(BioEmu2MappingError, match="fingerprint mismatch"):
        mod._verify_or_write_partial_fingerprint(pdir, fp2)

    if not BIOEMU2_SIF.is_file() or shutil.which("apptainer") is None:
        pytest.skip("Requires bioemu2.sif and apptainer")
    probe_file = tmp_path / "probe_guards.py"
    probe_file.write_text(
        f"import hashlib, importlib.util, json, sys, types, uuid\n"
        f"from pathlib import Path\n"
        f"import mdtraj, numpy as np, torch\n"
        f"sys.path.insert(0, '{REPO_ROOT}/scripts')\n"
        f"sys.path.insert(0, '{REPO_ROOT}/platform/api')\n"
        f"spec = importlib.util.spec_from_file_location('rb', '{REPO_ROOT}/scripts/run_bioemu2_conformational_mapping.py')\n"
        f"mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
        f"import bioemu2, bioemu2.propagation as bp, bioemu2.trajectory_io as btio\n"
        f"from prepare_bioemu2_conformational_mapping import prepare_bioemu2_preflight\n"
        f"from services.conformational_mapping.bioemu2 import BioEmu2MappingError, canonical_json_bytes, canonical_sha256\n"
        f"from services.conformational_mapping.bioemu2_contract import BIOEMU2_BACKEND, default_cm_bioemu2_settings\n"
        f"weights = Path('{tmp_path}/w'); (weights / 'bioemu2-preview').mkdir(parents=True)\n"
        f"ckpt_b = b'CKPT'; cfg_b = b'cfg: 1' + bytes([10])\n"
        f"(weights / 'bioemu2-preview/checkpoint.ckpt').write_bytes(ckpt_b)\n"
        f"(weights / 'bioemu2-preview/config.yaml').write_bytes(cfg_b)\n"
        f"req_root = Path('{tmp_path}/rr'); (req_root / 'registered').mkdir(parents=True)\n"
        f"x0_a = b'data_a' + bytes([10]) + b'#' + bytes([10])\n"
        f"x0_b = b'data_b' + bytes([10]) + b'#' + bytes([10])\n"
        f"(req_root / 'registered/a.cif').write_bytes(x0_a)\n"
        f"(req_root / 'registered/b.cif').write_bytes(x0_b)\n"
        f"snap = {{'schema_name':'cm_complex_snapshot','schema_version':1,'target_id':'t1','target_order':0,'original_source_path':'s.cif','original_source_sha256':'1'*64,'normalized_source_sha256':'2'*64,'entities':[{{'entity_type':'protein','source_entity_id':'e1','count':1,'ordered_instance_ids':['A'],'sequence':'ACDEF'}}],'bonds':[],'instance_mappings':[{{'source_entity_id':'e1','source_instance_id':'A','runtime_target_id':'t1','runtime_entity_id':'1','runtime_instance_id':'A','runtime_order':0,'candidate_id':'c','output_entity_id':'1','output_label_asym_id':'A','output_auth_asym_id':'A','output_entity_order':0}}],'admission':{{'token_count':5,'atom_count':40,'token_limit':4096,'conversion_omissions':[]}},'unsupported_fields':[]}}\n"
        f"x0s = [{{'x0_index':0,'source_id':'s0','staged_path':'registered/a.cif','content_sha256':hashlib.sha256(x0_a).hexdigest(),'x0_candidate_id':None,'x0_source_request_id':None,'label':None}},{{'x0_index':1,'source_id':'s1','staged_path':'registered/b.cif','content_sha256':hashlib.sha256(x0_b).hexdigest(),'x0_candidate_id':None,'x0_source_request_id':None,'label':None}}]\n"
        f"body = {{'schema_name':'cm_request','schema_version':1,'request_id':str(uuid.uuid4()),'backend':BIOEMU2_BACKEND,'targets':[{{'target_id':'t1','target_order':0}}],'ordered_seeds':[1,2],'samples_per_seed':1,'feature_policy':{{'mode':'features_disabled_control_v1','protein_msa_enabled':False,'templates_enabled':False,'rna_msa_enabled':False}},'runtime_policy':{{'use_default_params':True}},'analysis_policy':{{'clash_detector_id':'bms_heavy_atom_clash','clash_detector_version':'1'}},'frustratometer_requiredness':'disabled','frustratometer_settings':None,'bioemu2':{{**default_cm_bioemu2_settings(),'sampling_kind':'propagation','compute_pairwise_rmsd':False,'propagation':{{'propagation_mode':'rollout','lag_time_ns':5.0,'rollout_steps':2,'x0_sources':x0s}}}},'source':{{'kind':'registered_snapshot','sha256':'3'*64}},'created_by':{{'principal_id':'t'}}}}\n"
        f"body['request_sha256'] = canonical_sha256(body)\n"
        f"(req_root / 'cm_request_v1.json').write_bytes(canonical_json_bytes(body))\n"
        f"(req_root / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([snap]))\n"
        f"pf = Path('{tmp_path}/pf')\n"
        f"prepare_bioemu2_preflight(request_path=req_root/'cm_request_v1.json', snapshots_path=req_root/'cm_complex_snapshots_v1.json', weights_root=weights, out_dir=pf, expected_checkpoint_sha256=hashlib.sha256(ckpt_b).hexdigest(), expected_checkpoint_bytes=len(ckpt_b), expected_config_sha256=hashlib.sha256(cfg_b).hexdigest(), expected_config_bytes=len(cfg_b))\n"
        f"bioemu2.load_model = lambda **kw: types.SimpleNamespace(supports_propagation=False, device=torch.device('cpu'))\n"
        f"try:\n"
        f"    mod.run_bioemu2_conformational_mapping(preflight_dir=pf, weights_root=weights, out_dir=Path('{tmp_path}/o1'), device='cpu')\n"
        f"    raise AssertionError('expected failure')\n"
        f"except BioEmu2MappingError as exc:\n"
        f"    assert 'does not support time-lagged propagation' in str(exc)\n"
        f"embed_calls = []; prop_calls = []\n"
        f"class FakeModel:\n"
        f"    supports_propagation = True\n"
        f"    device = torch.device('cpu')\n"
        f"    def embed(self, system, msa=None, mode=None, contacts=None):\n"
        f"        embed_calls.append(mode); return object()\n"
        f"bioemu2.load_model = lambda **kw: FakeModel()\n"
        f"def fake_map(system, cif_path):\n"
        f"    n = system.topology.n_atoms\n"
        f"    xyz = np.arange(n * 3, dtype=np.float32).reshape(1, n, 3) * 0.01\n"
        f"    return mdtraj.Trajectory(xyz=xyz, topology=system.topology)\n"
        f"def fake_prop(system, emb, *, x0, lag_time_ns, model, batch_size, sampler, seed, progress):\n"
        f"    prop_calls.append(lag_time_ns)\n"
        f"    return mdtraj.Trajectory(xyz=x0.xyz + 0.05, topology=x0.topology)\n"
        f"btio.map_cif_atom_order = fake_map\n"
        f"bp.propagate_with_embeddings = fake_prop\n"
        f"mod.run_bioemu2_conformational_mapping(preflight_dir=pf, weights_root=weights, out_dir=Path('{tmp_path}/o2'), device='cpu')\n"
        f"assert embed_calls == ['equilibrium'], embed_calls\n"
        f"assert len(prop_calls) == 8, len(prop_calls)\n"
        f"print('GUARDS_AND_EMBED_REUSE_OK')\n",
        encoding="utf-8",
    )
    res = subprocess.run(
        [
            "apptainer", "exec", "--env", "HF_HUB_OFFLINE=1,TRANSFORMERS_OFFLINE=1",
            "-B", f"{REPO_ROOT}:{REPO_ROOT}:ro", "-B", f"{tmp_path}:{tmp_path}",
            str(BIOEMU2_SIF), "python3", str(probe_file),
        ],
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "GUARDS_AND_EMBED_REUSE_OK" in res.stdout


def test_live_offline_nextflow_module_bioemu2_propagation_rollout(tmp_path: Path) -> None:
    """Live offline Nextflow proof of modules/conformational_mapping_bioemu2.nf with staged registered/ x0 CIF."""
    nf_bin = Path(
        os.environ.get("BMS_NEXTFLOW_BIN")
        or shutil.which("nextflow")
        or (Path.home() / ".local" / "bin" / "nextflow")
    )
    if not _can_run_live_bioemu2_gpu() or not (nf_bin.is_file() and os.access(nf_bin, os.X_OK)):
        pytest.skip("Requires local bioemu2.sif + GPU + offline Nextflow")

    real_ckpt_inode = (BIOEMU2_WEIGHTS / "bioemu2-preview" / "checkpoint.ckpt").stat().st_ino
    snap = _make_snapshot("ubq_nf", UBQ_SEQUENCE)

    eq_root = tmp_path / "eq_seed"
    eq_root.mkdir()
    eq_req = _make_request(
        "ubq_nf",
        ordered_seeds=[17],
        samples_per_seed=1,
        bioemu2={**default_cm_bioemu2_settings(), "num_steps": 10, "batch_size": 1, "compute_pairwise_rmsd": False},
    )
    (eq_root / "cm_request_v1.json").write_bytes(canonical_json_bytes(eq_req))
    (eq_root / "cm_complex_snapshots_v1.json").write_bytes(canonical_json_bytes([snap]))
    eq_pf = tmp_path / "eq_pf"
    prep0 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "prepare_bioemu2_conformational_mapping.py"),
            "--request", str(eq_root / "cm_request_v1.json"),
            "--snapshots", str(eq_root / "cm_complex_snapshots_v1.json"),
            "--weights-root", str(BIOEMU2_WEIGHTS),
            "--out", str(eq_pf),
        ],
        capture_output=True, text=True, check=False,
    )
    assert prep0.returncode == 0, prep0.stderr
    eq_nat = tmp_path / "eq_nat"
    run0 = _run_bioemu2_in_container(preflight_dir=eq_pf, native_out=eq_nat, partial_dir=None, bind_root=tmp_path)
    assert run0.returncode == 0, run0.stderr
    x0_cif = next((eq_nat / "conformers").glob("*.cif"))
    x0_bytes = x0_cif.read_bytes()
    x0_sha = hashlib.sha256(x0_bytes).hexdigest()

    req_root = tmp_path / "request_root"
    (req_root / "registered").mkdir(parents=True)
    (req_root / "registered" / "cm_src_nf0.cif").write_bytes(x0_bytes)
    prop_settings = _make_propagation_settings(
        propagation_mode="rollout",
        lag_time_ns=10.0,
        rollout_steps=2,
        x0_sources=[
            {
                "x0_index": 0,
                "source_id": "cm_src_nf0",
                "staged_path": "registered/cm_src_nf0.cif",
                "content_sha256": x0_sha,
                "x0_candidate_id": x0_cif.stem,
                "x0_source_request_id": eq_req["request_id"],
                "label": "nf_ubq_x0",
            }
        ],
        num_steps=10,
        batch_size=1,
        compute_pairwise_rmsd=False,
    )
    prop_req = _make_request("ubq_nf", ordered_seeds=[42], samples_per_seed=1, bioemu2=prop_settings)
    (req_root / "cm_request_v1.json").write_bytes(canonical_json_bytes(prop_req))
    (req_root / "cm_complex_snapshots_v1.json").write_bytes(canonical_json_bytes([snap]))

    nf_run_dir = tmp_path / "nf_run"
    nf_run_dir.mkdir()
    publish_dir = nf_run_dir / "published"
    work_dir = nf_run_dir / "work"
    nf_cfg = nf_run_dir / "test.config"
    nf_cfg.write_text(
        f"apptainer.enabled = true\n"
        f"apptainer.autoMount = true\n"
        f"params.code_root = '{REPO_ROOT}'\n"
        f"params.api_python = '{sys.executable}'\n"
        f"params.bioemu2_weights = '{BIOEMU2_WEIGHTS}'\n"
        f"params.bioemu2_container_path = '{BIOEMU2_SIF}'\n"
        f"params.container_dir = '{BIOEMU2_SIF.parent}'\n"
        f"params.runtime_image_store = '{nf_run_dir}/image-store'\n"
        f"params.msa_cache_dir = null\n"
        f"params.request_root = '{req_root}'\n"
        f"params.request_id = '{prop_req['request_id']}'\n"
        f"params.publish_dir = '{publish_dir}'\n"
        f"process {{\n"
        f"    withLabel: BioEmu2 {{\n"
        f"        container = '{BIOEMU2_SIF}'\n"
        f"        containerOptions = '--nv -B {BIOEMU2_WEIGHTS}:/weights/bioemu2:ro'\n"
        f"    }}\n"
        f"    withName: CanonicalBioEmu2Ensemble {{\n"
        f"        publishDir = [path: params.publish_dir, mode: 'copy']\n"
        f"    }}\n"
        f"}} \n",
        encoding="utf-8",
    )
    nf_main = nf_run_dir / "main.nf"
    nf_main.write_text(
        f"nextflow.enable.dsl = 2\n"
        f"include {{ CONFORMATIONAL_MAPPING_BIOEMU2 }} from '{REPO_ROOT}/modules/conformational_mapping_bioemu2.nf'\n"
        f"workflow {{\n"
        f"    def reqCh = Channel.value(tuple(params.request_id, file(params.request_root, checkIfExists: true)))\n"
        f"    CONFORMATIONAL_MAPPING_BIOEMU2(reqCh)\n"
        f"}} \n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["NXF_OFFLINE"] = "true"
    cmd = [str(nf_bin), "-C", str(nf_cfg), "run", str(nf_main), "-w", str(work_dir), "-offline"]
    res = subprocess.run(cmd, cwd=str(nf_run_dir), env=env, capture_output=True, text=True, timeout=600, check=False)
    assert res.returncode == 0, f"NF STDOUT:\n{res.stdout}\nNF STDERR:\n{res.stderr}"

    pub = publish_dir / BIOEMU2_BACKEND_DIR
    ens = json.loads((pub / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    nat = json.loads((pub / "cm_native_artifacts_v1.json").read_text(encoding="utf-8"))
    att = json.loads((pub / "cm_bioemu2_runtime_attestation_v1.json").read_text(encoding="utf-8"))
    rmsd = json.loads((pub / "native" / BIOEMU2_ROLLOUT_RMSD_FILENAME).read_text(encoding="utf-8"))
    validate_bioemu2_schema("cm_bioemu2_runtime_attestation_v1", att)
    validate_rollout_rmsd_payload(
        rmsd,
        expected_candidate_ids=[c["candidate_id"] for c in ens["candidates"]],
        expected_lag_time_ns=10.0,
        expected_rollout_steps=2,
    )
    assert ens["sampling_kind"] == "propagation"
    assert ens["propagation"]["propagation_mode"] == "rollout"
    assert len(ens["candidates"]) == 3
    assert rmsd["rollouts"][0]["rmsd_to_x0_angstrom"][0] == 0.0
    assert rmsd["rollouts"][0]["rmsd_to_x0_angstrom"][1] > 0.0
    assert att["offline_enforcement"]["blocked_network_attempts"] == []
    assert att["checkpoint"]["inode"] == real_ckpt_inode
    assert list(work_dir.rglob("checkpoint.ckpt")) == []
    assert list(publish_dir.rglob("checkpoint.ckpt")) == []
    assert any(
        f["relative_path"] == f"native/{BIOEMU2_ROLLOUT_RMSD_FILENAME}" and f["semantic_role"] == "optional_analytics"
        for f in nat["files"]
    )

    res2 = subprocess.run(cmd + ["-resume"], cwd=str(nf_run_dir), env=env, capture_output=True, text=True, timeout=180, check=False)
    assert res2.returncode == 0, f"NF RESUME STDOUT:\n{res2.stdout}\nSTDERR:\n{res2.stderr}"
    assert "cached:" in res2.stdout
