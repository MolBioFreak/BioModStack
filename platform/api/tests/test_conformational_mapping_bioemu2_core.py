"""Tests for BioEmu2 complex translation, one-copy preflight, canonical finalization, and live GPU execution."""

from __future__ import annotations

import copy
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import numpy as np
import pytest
import yaml

from services.conformational_mapping.bioemu2 import (
    BioEmu2MappingError,
    bioemu2_candidate_id,
    build_bioemu2_runtime_bundle,
    canonical_json_bytes,
    canonical_sha256,
    compute_pairwise_ca_rmsd_matrix,
    finalize_bioemu2_ensemble,
    prepare_bioemu2_execution_snapshot,
    snapshot_to_bioemu2_system,
    stage_bioemu2_msas,
    validate_bioemu2_schema,
    validate_pairwise_rmsd_payload,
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
    BIOEMU2_MODEL_ID,
    BIOEMU2_PAIRWISE_RMSD_FILENAME,
    BIOEMU2_UPSTREAM_COMMIT,
    BIOEMU2_UPSTREAM_REPO,
    BIOEMU2_UPSTREAM_TAG,
    BIOEMU2_HF_REPO,
    BIOEMU2_HF_REVISION,
    default_cm_bioemu2_settings,
)
from paths import get_container_dir, get_weights_root
from services.conformational_mapping.confornets_mds import validate_distance_matrix
from services.conformational_mapping.frustratometer_adapter import select_cm_frustratometer_candidates

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).parent / "fixtures" / "conformational_mapping"
BIOEMU2_SIF = Path(
    os.environ.get("BMS_BIOEMU2_CONTAINER_PATH")
    or os.environ.get("BMS_SELECTED_IMAGE_BIOEMU2_SIF")
    or (get_container_dir() / "bioemu2.sif")
)
BIOEMU2_WEIGHTS = Path(os.environ.get("BMS_BIOEMU2_WEIGHTS") or (get_weights_root() / "bioemu2"))
UBQ_SEQUENCE = "MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG"


def _phase0_case(index: int) -> dict:
    cases = json.loads((FIXTURES / "phase_0_vectors" / "complex_cases.json").read_text(encoding="utf-8"))["cases"]
    value = copy.deepcopy([case for case in cases if case["kind"] == "positive"][index])
    value.update(target_id=f"target-{index}", target_order=0, unsupported_fields=[])
    value.setdefault(
        "admission",
        {"token_count": 1, "atom_count": 1, "token_limit": 4096, "conversion_omissions": []},
    )
    return value


def _make_snapshot(
    target_id: str,
    entities: list[dict],
    *,
    bonds: list[dict] | None = None,
    target_order: int = 0,
    candidate_id: str = "cand-placeholder",
) -> dict:
    mappings = []
    runtime_order = 0
    for e_idx, entity in enumerate(entities, start=1):
        for inst in entity["ordered_instance_ids"]:
            mappings.append(
                {
                    "source_entity_id": entity["source_entity_id"],
                    "source_instance_id": inst,
                    "runtime_target_id": target_id,
                    "runtime_entity_id": str(e_idx),
                    "runtime_instance_id": inst,
                    "runtime_order": runtime_order,
                    "candidate_id": candidate_id,
                    "output_entity_id": str(e_idx),
                    "output_label_asym_id": inst if len(inst) <= 4 else f"C{runtime_order + 1:03d}",
                    "output_auth_asym_id": inst if len(inst) <= 4 else f"C{runtime_order + 1:03d}",
                    "output_entity_order": e_idx - 1,
                }
            )
            runtime_order += 1
    return {
        "schema_name": "cm_complex_snapshot",
        "schema_version": 1,
        "target_id": target_id,
        "target_order": target_order,
        "original_source_path": "input/source.cif",
        "original_source_sha256": "1" * 64,
        "normalized_source_sha256": "2" * 64,
        "entities": entities,
        "bonds": bonds or [],
        "instance_mappings": mappings,
        "admission": {
            "token_count": 100,
            "atom_count": 600,
            "token_limit": 4096,
            "conversion_omissions": [],
        },
        "unsupported_fields": [],
    }


def _make_request(
    targets: list[dict],
    *,
    ordered_seeds: list[int] | None = None,
    samples_per_seed: int = 2,
    bioemu2: dict | None = None,
    feature_policy: dict | None = None,
    frustratometer_requiredness: str = "disabled",
) -> dict:
    req_id = str(uuid.uuid4())
    body = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": req_id,
        "backend": BIOEMU2_BACKEND,
        "targets": targets,
        "ordered_seeds": ordered_seeds or [42],
        "samples_per_seed": samples_per_seed,
        "feature_policy": feature_policy
        or {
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
        "frustratometer_requiredness": frustratometer_requiredness,
        "frustratometer_settings": None,
        "bioemu2": bioemu2 or default_cm_bioemu2_settings(),
        "source": {"kind": "registered_snapshot", "sha256": "3" * 64},
        "created_by": {"principal_id": "test-user"},
    }
    body["request_sha256"] = canonical_sha256(body)
    return body


def test_translate_protein_monomer_and_multichain() -> None:
    mono = _make_snapshot(
        "ubq",
        [
            {
                "entity_type": "protein",
                "source_entity_id": "ent_1",
                "count": 1,
                "ordered_instance_ids": ["A"],
                "sequence": UBQ_SEQUENCE,
            }
        ],
    )
    sys_doc, audit, translation = snapshot_to_bioemu2_system(mono)
    assert sys_doc == {
        "entities": [{"entity_type": "protein", "asym_ids": ["A"], "sequence": UBQ_SEQUENCE}]
    }
    assert audit["entity_count"] == 1
    assert audit["instance_count"] == 1
    assert audit["bond_count"] == 0
    assert translation["remapped_asym_ids"] is False

    # Multichain repeated copy with >4-char BMS instance IDs (Phase 0 case 8)
    repeated = _phase0_case(8)
    rep_doc, rep_audit, rep_tr = snapshot_to_bioemu2_system(repeated)
    assert rep_tr["remapped_asym_ids"] is True
    asym_ids = rep_doc["entities"][0]["asym_ids"]
    assert len(asym_ids) == 2 and all(len(cid) <= 4 for cid in asym_ids)
    assert set(rep_doc["asym_id_to_author_id"].values()) == {"repeat_prot_copy1", "repeat_prot_copy2"}
    assert rep_audit["instance_count"] == 2


def test_translate_all_entity_types_ptm_bonds_and_contacts() -> None:
    snap = _make_snapshot(
        "full-complex",
        [
            {
                "entity_type": "protein",
                "source_entity_id": "p_ent",
                "count": 2,
                "ordered_instance_ids": ["A", "B"],
                "sequence": "MCSEFGHIKL",
                "modifications": [
                    {"position": 1, "modification": "MSE"},
                    {"position": 3, "modification": "SEP"},
                ],
            },
            {
                "entity_type": "dna",
                "source_entity_id": "d_ent",
                "count": 1,
                "ordered_instance_ids": ["C"],
                "sequence": "ACGT",
            },
            {
                "entity_type": "rna",
                "source_entity_id": "r_ent",
                "count": 1,
                "ordered_instance_ids": ["D"],
                "sequence": "ACGU",
            },
            {
                "entity_type": "ligand_ccd",
                "source_entity_id": "lc_ent",
                "count": 1,
                "ordered_instance_ids": ["E"],
                "ccd": "ATP",
            },
            {
                "entity_type": "ligand_smiles",
                "source_entity_id": "ls_ent",
                "count": 1,
                "ordered_instance_ids": ["F"],
                "smiles": "CCO",
            },
            {
                "entity_type": "ion",
                "source_entity_id": "i_ent",
                "count": 1,
                "ordered_instance_ids": ["G"],
                "ccd": "MG",
            },
        ],
        bonds=[
            {
                "left": {"instance_id": "A", "position": 3, "atom": "OG"},
                "right": {"instance_id": "E", "position": 1, "atom": "PG"},
            },
            {
                "left": {"instance_id": "B", "position": 2, "atom": "SG"},
                "right": {"instance_id": "F", "position": 1, "atom": "C1"},
            },
        ],
    )
    contacts = [
        {"chain_a": "A", "residue_a": 2, "chain_b": "B", "residue_b": 8, "max_distance_angstrom": 7.5},
        {"chain_a": "A", "residue_a": 4, "chain_b": "C", "residue_b": 2, "max_distance_angstrom": 6.0},
    ]
    sys_doc, audit, _tr = snapshot_to_bioemu2_system(snap, contacts=contacts)
    assert [e["entity_type"] for e in sys_doc["entities"]] == [
        "protein", "dna", "rna", "ligand", "ligand", "ligand"
    ]
    assert sys_doc["entities"][0]["mods"] == [
        {"res_id": 1, "ccd_code": "MSE"},
        {"res_id": 3, "ccd_code": "SEP"},
    ]
    assert sys_doc["entities"][3] == {"entity_type": "ligand", "asym_ids": ["E"], "ccd_code": "ATP"}
    assert sys_doc["entities"][4] == {"entity_type": "ligand", "asym_ids": ["F"], "smiles": "CCO"}
    assert sys_doc["entities"][5] == {"entity_type": "ligand", "asym_ids": ["G"], "ccd_code": "MG"}
    assert sys_doc["bonds"][0] == {
        "atom1": {"name": "OG", "res_name": "SEP", "res_id": 3, "asym_id": "A"},
        "atom2": {"name": "PG", "res_name": "ATP", "res_id": 1, "asym_id": "E"},
    }
    assert sys_doc["bonds"][1] == {
        "atom1": {"name": "SG", "res_name": "CYS", "res_id": 2, "asym_id": "B"},
        "atom2": {"name": "C1", "res_name": "LIG", "res_id": 1, "asym_id": "F"},
    }
    assert sys_doc["contacts"] == [
        {"token1": {"asym_id": "A", "res_id": 2}, "token2": {"asym_id": "B", "res_id": 8}, "max_distance": 7.5},
        {"token1": {"asym_id": "A", "res_id": 4}, "token2": {"asym_id": "C", "res_id": 2}, "max_distance": 6.0},
    ]
    assert audit["bond_count"] == 2
    assert audit["contact_count"] == 2

    # Reject out-of-range contact distance and unsupported min_distance_angstrom fail-closed
    with pytest.raises(BioEmu2MappingError, match="supported range"):
        snapshot_to_bioemu2_system(
            snap,
            contacts=[{"chain_a": "A", "residue_a": 1, "chain_b": "B", "residue_b": 2, "max_distance_angstrom": 25.0}],
        )
    with pytest.raises(BioEmu2MappingError, match="min_distance_angstrom"):
        snapshot_to_bioemu2_system(
            snap,
            contacts=[{"chain_a": "A", "residue_a": 1, "chain_b": "B", "residue_b": 2, "max_distance_angstrom": 8.0, "min_distance_angstrom": 3.0}],
        )
    with pytest.raises(BioEmu2MappingError, match="does not exist"):
        snapshot_to_bioemu2_system(
            snap,
            contacts=[{"chain_a": "Z", "residue_a": 1, "chain_b": "B", "residue_b": 2, "max_distance_angstrom": 8.0}],
        )


def test_bms_a3m_msa_binding_and_msa_free_policy(tmp_path: Path) -> None:
    seq_a = "ACDEFGHIKL"
    seq_b = "MNPQRSTVWY"
    snap = _make_snapshot(
        "heterodimer",
        [
            {"entity_type": "protein", "source_entity_id": "e1", "count": 1, "ordered_instance_ids": ["A"], "sequence": seq_a},
            {"entity_type": "protein", "source_entity_id": "e2", "count": 1, "ordered_instance_ids": ["B"], "sequence": seq_b},
        ],
    )
    targets = [{"target_id": "heterodimer", "target_order": 0}]

    # 1. Explicit MSA-free control policy
    req_free = _make_request(targets)
    bundle_free = build_bioemu2_runtime_bundle(req_free, [snap])
    plan_free = stage_bioemu2_msas(req_free, bundle_free, out_dir=tmp_path / "free")
    assert plan_free["mode"] == "msa_free"
    assert plan_free["colabfold_disabled"] is True
    assert plan_free["staged_count"] == 0
    assert plan_free["targets"]["heterodimer"]["chains"]["A"]["source"] == "single_sequence_query_only"

    # 2. Precomputed BMS A3M binding (chain A from msa_dir, chain B from shared msa_cache_dir .a3m.gz)
    msa_dir = tmp_path / "bms_msa"
    msa_dir.mkdir()
    a3m_a = f">query\n{seq_a}\n>homolog1\nACDEFGHIKL\n"
    (msa_dir / "A.a3m").write_text(a3m_a, encoding="utf-8")
    cache_dir = tmp_path / "shared_cache"
    b_hash = hashlib.sha256(seq_b.encode("utf-8")).hexdigest()
    (cache_dir / b_hash[:2]).mkdir(parents=True)
    a3m_b = f">query\n{seq_b}\n>homolog1\nMNPQRSTVW-\n"
    (cache_dir / b_hash[:2] / f"{b_hash}.a3m.gz").write_bytes(gzip.compress(a3m_b.encode("utf-8")))

    req_msa = _make_request(
        targets,
        feature_policy={
            "mode": "regenerate_mutated_protein_v1",
            "protein_msa_enabled": True,
            "templates_enabled": False,
            "rna_msa_enabled": False,
        },
    )
    bundle_msa = build_bioemu2_runtime_bundle(req_msa, [snap])
    out_msa = tmp_path / "staged_msa"
    plan_msa = stage_bioemu2_msas(
        req_msa, bundle_msa, out_dir=out_msa, msa_dir=msa_dir, msa_cache_dir=cache_dir
    )
    assert plan_msa["mode"] == "precomputed_bms_a3m"
    assert plan_msa["staged_count"] == 2
    ch_a = plan_msa["targets"]["heterodimer"]["chains"]["A"]
    ch_b = plan_msa["targets"]["heterodimer"]["chains"]["B"]
    assert ch_a["sequence_count"] == 2 and ch_a["source"] == "bms_msa_dir"
    assert ch_b["sequence_count"] == 2 and ch_b["source"] == "bms_shared_msa_cache"
    assert (out_msa / ch_a["a3m_relative_path"]).read_text(encoding="utf-8") == a3m_a
    assert (out_msa / ch_b["a3m_relative_path"]).read_text(encoding="utf-8") == a3m_b

    # 3. Missing A3M fails closed (never falls back to ColabFold or MSA-free)
    with pytest.raises(BioEmu2MappingError, match="never call ColabFold"):
        stage_bioemu2_msas(req_msa, bundle_msa, out_dir=tmp_path / "missing_msa")

    # 4. Mismatched A3M query sequence fails closed
    bad_dir = tmp_path / "bad_msa"
    bad_dir.mkdir()
    (bad_dir / "A.a3m").write_text(">query\nAAAAAAAAAA\n", encoding="utf-8")
    with pytest.raises(BioEmu2MappingError, match="query sequence does not match"):
        stage_bioemu2_msas(req_msa, bundle_msa, out_dir=tmp_path / "bad_out", msa_dir=bad_dir, msa_cache_dir=cache_dir)


def test_one_copy_checkpoint_reference_and_schema_validation(tmp_path: Path) -> None:
    weights = tmp_path / "weights" / "bioemu2-preview"
    weights.mkdir(parents=True)
    ckpt_bytes = b"fake-checkpoint-payload-for-one-copy-test" * 128
    cfg_bytes = b"model: bioemu2-preview\n"
    ckpt_file = weights / "checkpoint.ckpt"
    cfg_file = weights / "config.yaml"
    ckpt_file.write_bytes(ckpt_bytes)
    cfg_file.write_bytes(cfg_bytes)
    ckpt_sha = hashlib.sha256(ckpt_bytes).hexdigest()
    cfg_sha = hashlib.sha256(cfg_bytes).hexdigest()

    runner = REPO_ROOT / "scripts" / "run_bioemu2_conformational_mapping.py"
    preflight_root = tmp_path / "preflight"
    receipt_path = preflight_root / "cm_bioemu2_execution_snapshot_v1.json"
    receipt = prepare_bioemu2_execution_snapshot(
        weights_root=tmp_path / "weights",
        runner_script=runner,
        runtime_root=preflight_root / "execution-snapshot",
        receipt_path=receipt_path,
        expected_checkpoint_sha256=ckpt_sha,
        expected_checkpoint_bytes=len(ckpt_bytes),
        expected_config_sha256=cfg_sha,
        expected_config_bytes=len(cfg_bytes),
    )
    validate_bioemu2_schema("cm_bioemu2_execution_snapshot_v1", receipt)
    assert receipt["checkpoint"]["verified_snapshot"]["logical_reference_only"] is True
    assert receipt["config"]["verified_snapshot"]["logical_reference_only"] is True
    assert receipt["checkpoint"]["observed_source"]["inode"] == ckpt_file.stat().st_ino
    # Prove zero checkpoint copy inside preflight directory
    copied_ckpts = list(preflight_root.rglob("checkpoint.ckpt"))
    assert copied_ckpts == []
    # Digest mismatch fails closed
    with pytest.raises(BioEmu2MappingError, match="SHA256 mismatch"):
        prepare_bioemu2_execution_snapshot(
            weights_root=tmp_path / "weights",
            runner_script=runner,
            runtime_root=tmp_path / "preflight2" / "execution-snapshot",
            receipt_path=tmp_path / "preflight2" / "receipt.json",
            expected_checkpoint_sha256="0" * 64,
            expected_checkpoint_bytes=len(ckpt_bytes),
            expected_config_sha256=cfg_sha,
            expected_config_bytes=len(cfg_bytes),
        )


def test_pairwise_ca_rmsd_symmetry_zero_diagonal_and_rigid_invariance() -> None:
    # Deterministic 6-atom 3D backbone
    base = np.array(
        [
            [0.0, 0.0, 0.0],
            [3.8, 0.0, 0.0],
            [5.5, 3.3, 0.0],
            [9.1, 3.8, 1.2],
            [11.0, 1.0, 2.5],
            [14.2, 2.4, 3.9],
        ],
        dtype=np.float64,
    )
    # Exact proper rotation + translation (90 deg around Z, shifted by [12, -5, 8])
    rot = np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    rigid_copy = base @ rot.T + np.array([12.0, -5.0, 8.0])
    perturbed = base.copy()
    perturbed[3] += np.array([0.0, 0.0, 2.5])
    perturbed[5] += np.array([1.5, -1.0, 0.5])

    payload = compute_pairwise_ca_rmsd_matrix(["c0", "c1", "c2"], [base, rigid_copy, perturbed])
    validate_pairwise_rmsd_payload(payload, ["c0", "c1", "c2"])
    assert set(payload.keys()) == {
        "schema_name", "schema_version", "candidate_ids", "atom_selection", "units", "distance_matrix"
    }
    dm = payload["distance_matrix"]
    validate_distance_matrix(dm)
    assert dm[0][0] == 0.0 and dm[1][1] == 0.0 and dm[2][2] == 0.0
    assert dm[0][1] == 0.0 and dm[1][0] == 0.0
    assert dm[0][2] > 0.5 and dm[0][2] == dm[2][0]
    assert dm[1][2] == dm[0][2]


def test_finalize_retains_passed_rejected_and_not_checked_physicality(tmp_path: Path) -> None:
    snap = _make_snapshot(
        "ubq",
        [{"entity_type": "protein", "source_entity_id": "e1", "count": 1, "ordered_instance_ids": ["A"], "sequence": "ACDEF"}],
    )
    request = _make_request(
        [{"target_id": "ubq", "target_order": 0}],
        ordered_seeds=[42],
        samples_per_seed=3,
        bioemu2={**default_cm_bioemu2_settings(), "physicality_filter_mode": "high_quality"},
    )
    native_root = tmp_path / "native_bioemu2"
    run_dir = native_root / "runs" / "ubq" / "seed_42"
    run_dir.mkdir(parents=True)
    runtime_dir = native_root / "runtime"
    runtime_dir.mkdir(parents=True)
    (native_root / "conformers").mkdir(parents=True)

    # Raw upstream files with 3 frames: passed, rejected, not_checked
    phys_raw = [
        {"frame": 0, "status": "passed", "reason": None},
        {"frame": 1, "status": "rejected", "reason": "bad_bonds_backbone"},
        {"frame": 2, "status": "not_checked", "reason": None},
    ]
    (run_dir / "physicality.json").write_text(json.dumps(phys_raw), encoding="utf-8")
    (run_dir / "topology.cif").write_text("data_top\n#\n", encoding="utf-8")
    (run_dir / "samples.xtc").write_bytes(b"XTC_PLACEHOLDER")
    (run_dir / "system.yaml").write_text("entities: []\n", encoding="utf-8")

    ledger_rows = []
    cids = []
    for idx, entry in enumerate(phys_raw):
        coords = {"backend": BIOEMU2_BACKEND, "target_id": "ubq", "ordered_seed": 42, "sample_index": idx}
        cid = bioemu2_candidate_id(coords)
        cids.append(cid)
        cif_path = native_root / "conformers" / f"{cid}.cif"
        cif_bytes = f"data_{cid}\n#\n".encode("utf-8")
        cif_path.write_bytes(cif_bytes)
        ledger_rows.append(
            canonical_json_bytes(
                {
                    "coordinates": coords,
                    "candidate_id": cid,
                    "run_dir": "runs/ubq/seed_42",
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

    # Synthetic pairwise RMSD
    rmsd_payload = {
        "schema_name": "bioemu2_pairwise_rmsd",
        "schema_version": 1,
        "candidate_ids": cids,
        "atom_selection": "CA",
        "units": "angstrom",
        "distance_matrix": [[0.0, 1.2, 2.4], [1.2, 0.0, 1.8], [2.4, 1.8, 0.0]],
    }
    (native_root / BIOEMU2_PAIRWISE_RMSD_FILENAME).write_bytes(canonical_json_bytes(rmsd_payload))

    # Synthetic runtime metadata & execution snapshot receipt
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
        "runtime_image": {
            "sha256": "b" * 64,
            "bytes": 1234,
            "measurement": "unit_test_fixture",
            "host_observed_source": None,
            "host_verified_snapshot": None,
            "receipt": None,
        },
        "execution_snapshot": {
            "receipt": exec_receipt,
            "sha256": hashlib.sha256(exec_bytes).hexdigest(),
            "bytes": len(exec_bytes),
        },
        "checkpoint": {
            "sha256": BIOEMU2_CHECKPOINT_SHA256,
            "bytes": BIOEMU2_CHECKPOINT_BYTES,
            "relative_path": BIOEMU2_CHECKPOINT_RELPATH,
            "logical_reference_only": True,
        },
        "config": {
            "sha256": BIOEMU2_CONFIG_SHA256,
            "bytes": BIOEMU2_CONFIG_BYTES,
            "relative_path": BIOEMU2_CONFIG_RELPATH,
            "logical_reference_only": True,
        },
        "backend_source": {
            "distribution": "bioemu2",
            "distribution_version": "0.1.0rc0",
            "commit": BIOEMU2_UPSTREAM_COMMIT,
            "upstream_repo": BIOEMU2_UPSTREAM_REPO,
            "upstream_tag": BIOEMU2_UPSTREAM_TAG,
            "hf_repo": BIOEMU2_HF_REPO,
            "hf_revision": BIOEMU2_HF_REVISION,
            "measurement": "unit_test",
            "manifest_sha256": None,
        },
        "executed_wrapper": {
            "relative_path": "bms-wrapper/run_bioemu2_conformational_mapping.py",
            "sha256": "a" * 64,
            "bytes": 100,
        },
        "backend_version": "0.1.0rc0",
        "backend_commit": BIOEMU2_UPSTREAM_COMMIT,
        "runtime_identity": "unit-test-bioemu2",
        "container_digest": "sha256:" + "b" * 64,
        "checkpoint_sha256": BIOEMU2_CHECKPOINT_SHA256,
        "config_sha256": BIOEMU2_CONFIG_SHA256,
        "model_id": BIOEMU2_MODEL_ID,
        "offline_enforcement": {
            "hf_hub_offline": True,
            "transformers_offline": True,
            "network_guard_active": True,
            "blocked_network_attempts": [],
        },
        "build_provenance": None,
        "started_at": "2026-12-01T21:00:00Z",
        "completed_at": "2026-12-01T21:00:05Z",
        "command": ["run_bioemu2_conformational_mapping.py"],
        "global_artifacts": [
            {"semantic_role": "feature_policy", "relative_path": "runtime/feature-policy.json"},
            {"semantic_role": "runtime_config", "relative_path": "runtime/config.json"},
            {"semantic_role": "composition_audit", "relative_path": "runtime/composition-audit.json"},
            {"semantic_role": "coordinate_context", "relative_path": "runtime/coordinate-context.json"},
            {"semantic_role": "msa_record", "relative_path": "runtime/msa-record.json"},
            {"semantic_role": "execution_snapshot_receipt", "relative_path": "runtime/execution-snapshot-receipt.json"},
            {"semantic_role": "coordinate_ledger", "relative_path": "cm_bioemu2_coordinate_ledger_v1.jsonl"},
            {"semantic_role": "runtime_attestation", "relative_path": "runtime/bioemu2-runtime-attestation.json"},
            {"semantic_role": "optional_analytics", "relative_path": BIOEMU2_PAIRWISE_RMSD_FILENAME},
        ],
    }
    attestation = {**att_body, "attestation_sha256": canonical_sha256(att_body)}
    validate_bioemu2_schema("cm_bioemu2_runtime_attestation_v1", attestation)
    (runtime_dir / "bioemu2-runtime-attestation.json").write_bytes(canonical_json_bytes(attestation))

    out_dir = tmp_path / BIOEMU2_BACKEND_DIR
    native_manifest, ensemble_manifest = finalize_bioemu2_ensemble(
        request, [snap], native_root, out_dir, attestation
    )
    assert native_manifest["backend"] == BIOEMU2_BACKEND
    assert ensemble_manifest["backend"] == BIOEMU2_BACKEND
    assert ensemble_manifest["expected_cardinality"] == 3
    assert len(ensemble_manifest["candidates"]) == 3
    assert [c["physicality"] for c in ensemble_manifest["candidates"]] == [
        {"status": "passed", "reason": None, "mode": "high_quality", "checked": True},
        {"status": "rejected", "reason": "bad_bonds_backbone", "mode": "high_quality", "checked": True},
        {"status": "not_checked", "reason": None, "mode": "high_quality", "checked": False},
    ]
    assert (out_dir / "cm_ensemble_v1.json").is_file()
    assert (out_dir / "cm_native_artifacts_v1.json").is_file()
    assert (out_dir / "cm_bioemu2_runtime_attestation_v1.json").is_file()
    assert (out_dir / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME).is_file()

    # Verify opt-in exclude_physicality_rejected works on finalized BioEmu2 candidates
    sel_all, skip_all, _ = select_cm_frustratometer_candidates(
        ensemble_manifest["candidates"],
        requiredness="optional",
        selection={"exclude_physicality_rejected": False},
    )
    assert len(sel_all) == 3 and skip_all == []
    sel_filt, skip_filt, _ = select_cm_frustratometer_candidates(
        ensemble_manifest["candidates"],
        requiredness="optional",
        selection={"exclude_physicality_rejected": True},
    )
    assert len(sel_filt) == 2 and len(skip_filt) == 1
    assert skip_filt[0]["physicality"]["status"] == "rejected"


def test_nextflow_module_and_workflow_wiring() -> None:
    module_text = (REPO_ROOT / "modules" / "conformational_mapping_bioemu2.nf").read_text(encoding="utf-8")
    workflow_text = (REPO_ROOT / "workflows" / "conformational_mapping.nf").read_text(encoding="utf-8")

    assert "process PrepareBioEmu2Execution" in module_text
    assert "process CanonicalBioEmu2Ensemble" in module_text
    assert "workflow CONFORMATIONAL_MAPPING_BIOEMU2" in module_text
    assert "label 'BioEmu2'" in module_text
    assert "label 'gpu'" in module_text
    assert "export HF_HUB_OFFLINE=1" in module_text
    assert "export TRANSFORMERS_OFFLINE=1" in module_text
    assert "--weights-root /weights/bioemu2" in module_text
    assert "emit: prepared" in module_text
    assert "emit: canonical" in module_text
    assert "emit: native_manifest" in module_text
    assert "emit: ensemble_manifest" in module_text

    assert "include { CONFORMATIONAL_MAPPING_BIOEMU2 } from '../modules/conformational_mapping_bioemu2.nf'" in workflow_text
    assert "else if (request.backend == 'bioemu2_ensemble')" in workflow_text
    assert "'canonical_bioemu2'" in workflow_text


def test_finalize_rejects_physicality_mismatch_with_raw_json(tmp_path: Path) -> None:
    snap = _make_snapshot(
        "ubq",
        [{"entity_type": "protein", "source_entity_id": "e1", "count": 1, "ordered_instance_ids": ["A"], "sequence": "ACDEF"}],
    )
    request = _make_request([{"target_id": "ubq", "target_order": 0}], ordered_seeds=[42], samples_per_seed=1)
    native_root = tmp_path / "native_bad"
    run_dir = native_root / "runs" / "ubq" / "seed_42"
    run_dir.mkdir(parents=True)
    runtime_dir = native_root / "runtime"
    runtime_dir.mkdir(parents=True)
    (native_root / "conformers").mkdir(parents=True)
    (run_dir / "physicality.json").write_text(
        json.dumps([{"frame": 0, "status": "rejected", "reason": "bad_bonds_backbone"}]),
        encoding="utf-8",
    )
    (run_dir / "topology.cif").write_text("data_t\n#\n", encoding="utf-8")
    (run_dir / "samples.xtc").write_bytes(b"XTC")
    (run_dir / "system.yaml").write_text("entities: []\n", encoding="utf-8")
    coords = {"backend": BIOEMU2_BACKEND, "target_id": "ubq", "ordered_seed": 42, "sample_index": 0}
    cid = bioemu2_candidate_id(coords)
    cif_bytes = b"data_c\n#\n"
    (native_root / "conformers" / f"{cid}.cif").write_bytes(cif_bytes)
    (native_root / "cm_bioemu2_coordinate_ledger_v1.jsonl").write_text(
        canonical_json_bytes(
            {
                "coordinates": coords,
                "candidate_id": cid,
                "run_dir": "runs/ubq/seed_42",
                "physicality": {"status": "passed", "reason": None, "mode": "high_quality", "checked": True},
                "artifacts": [
                    {
                        "semantic_role": "authoritative_cif",
                        "relative_path": f"conformers/{cid}.cif",
                        "sha256": hashlib.sha256(cif_bytes).hexdigest(),
                        "bytes": len(cif_bytes),
                    }
                ],
            }
        ).decode("utf-8") + "\n",
        encoding="utf-8",
    )
    exec_receipt = {
        "schema_name": "cm_bioemu2_execution_snapshot",
        "schema_version": 1,
        "status": "verified_before_execution",
        "model_id": BIOEMU2_MODEL_ID,
        "checkpoint": {
            "source_path": BIOEMU2_CHECKPOINT_RELPATH, "snapshot_path": BIOEMU2_CHECKPOINT_RELPATH,
            "expected_sha256": BIOEMU2_CHECKPOINT_SHA256,
            "observed_source": {"device": 1, "inode": 1, "mode": 0o444, "size": 1, "mtime_ns": 1, "sha256": BIOEMU2_CHECKPOINT_SHA256, "bytes": 1},
            "verified_snapshot": {"sha256": BIOEMU2_CHECKPOINT_SHA256, "bytes": 1, "mode": 0o444, "logical_reference_only": True},
        },
        "config": {
            "source_path": BIOEMU2_CONFIG_RELPATH, "snapshot_path": BIOEMU2_CONFIG_RELPATH,
            "expected_sha256": BIOEMU2_CONFIG_SHA256,
            "observed_source": {"device": 1, "inode": 2, "mode": 0o444, "size": 1, "mtime_ns": 1, "sha256": BIOEMU2_CONFIG_SHA256, "bytes": 1},
            "verified_snapshot": {"sha256": BIOEMU2_CONFIG_SHA256, "bytes": 1, "mode": 0o444, "logical_reference_only": True},
        },
        "wrapper": {
            "source_path": "run.py", "snapshot_path": "bms-wrapper/run.py", "expected_sha256": None,
            "observed_source": {"device": 1, "inode": 3, "mode": 0o444, "size": 1, "mtime_ns": 1, "sha256": "a" * 64, "bytes": 1},
            "verified_snapshot": {"sha256": "a" * 64, "bytes": 1, "mode": 0o444, "logical_reference_only": False},
        },
    }
    exec_bytes = canonical_json_bytes(exec_receipt)
    att_body = {
        "schema_name": "cm_bioemu2_runtime_attestation", "schema_version": 1, "status": "observed_and_verified",
        "runtime_image": {"sha256": "b" * 64, "bytes": 0, "measurement": "t", "host_observed_source": None, "host_verified_snapshot": None, "receipt": None},
        "execution_snapshot": {"receipt": exec_receipt, "sha256": hashlib.sha256(exec_bytes).hexdigest(), "bytes": len(exec_bytes)},
        "checkpoint": {"sha256": BIOEMU2_CHECKPOINT_SHA256, "bytes": 1, "relative_path": BIOEMU2_CHECKPOINT_RELPATH, "logical_reference_only": True},
        "config": {"sha256": BIOEMU2_CONFIG_SHA256, "bytes": 1, "relative_path": BIOEMU2_CONFIG_RELPATH, "logical_reference_only": True},
        "backend_source": {
            "distribution": "bioemu2", "distribution_version": "0.1.0rc0", "commit": BIOEMU2_UPSTREAM_COMMIT,
            "upstream_repo": BIOEMU2_UPSTREAM_REPO, "upstream_tag": BIOEMU2_UPSTREAM_TAG,
            "hf_repo": BIOEMU2_HF_REPO, "hf_revision": BIOEMU2_HF_REVISION, "measurement": "t", "manifest_sha256": None,
        },
        "executed_wrapper": {"relative_path": "bms-wrapper/run.py", "sha256": "a" * 64, "bytes": 1},
        "backend_version": "0.1.0rc0", "backend_commit": BIOEMU2_UPSTREAM_COMMIT,
        "runtime_identity": "t", "container_digest": "sha256:" + "b" * 64,
        "checkpoint_sha256": BIOEMU2_CHECKPOINT_SHA256, "config_sha256": BIOEMU2_CONFIG_SHA256,
        "model_id": BIOEMU2_MODEL_ID,
        "offline_enforcement": {"hf_hub_offline": True, "transformers_offline": True, "network_guard_active": True, "blocked_network_attempts": []},
        "build_provenance": None, "started_at": "2026-12-01T21:00:00Z", "completed_at": "2026-12-01T21:00:01Z",
        "command": ["run.py"],
        "global_artifacts": [{"semantic_role": "runtime_attestation", "relative_path": "runtime/att.json"}],
    }
    att = {**att_body, "attestation_sha256": canonical_sha256(att_body)}
    with pytest.raises(BioEmu2MappingError, match="disagrees with raw physicality.json"):
        finalize_bioemu2_ensemble(request, [snap], native_root, tmp_path / "out", att)


def test_runner_network_socket_guard_blocks_inet() -> None:
    import importlib.util
    import socket
    import types

    spec = importlib.util.spec_from_file_location(
        "run_bioemu2_cm_test",
        REPO_ROOT / "scripts" / "run_bioemu2_conformational_mapping.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fake_v4 = types.SimpleNamespace(family=socket.AF_INET)
    fake_v6 = types.SimpleNamespace(family=socket.AF_INET6)
    with mod._block_inet_sockets() as blocked:
        with pytest.raises(RuntimeError, match="Outbound network blocked"):
            socket.socket.connect(fake_v4, ("1.1.1.1", 443))
        with pytest.raises(RuntimeError, match="Outbound network blocked"):
            socket.socket.connect_ex(fake_v6, ("2606:4700:4700::1111", 443, 0, 0))
    assert len(blocked) == 2


def test_translated_full_complex_loads_in_bioemu2_sif(tmp_path: Path) -> None:
    if not BIOEMU2_SIF.is_file() or shutil.which("apptainer") is None:
        pytest.skip("Requires bioemu2.sif and apptainer")
    probe = subprocess.run(
        ["apptainer", "exec", str(BIOEMU2_SIF), "python3", "-c", "import bioemu2"],
        capture_output=True, text=True, timeout=60, check=False,
    )
    if probe.returncode != 0:
        pytest.skip(f"Apptainer unavailable in current sandbox: {probe.stderr.strip()}")
    snap = _make_snapshot(
        "full-complex",
        [
            {
                "entity_type": "protein", "source_entity_id": "p", "count": 2,
                "ordered_instance_ids": ["A", "B"], "sequence": "MCSEFGHIKL",
                "modifications": [{"position": 1, "modification": "MSE"}, {"position": 3, "modification": "SEP"}],
            },
            {"entity_type": "dna", "source_entity_id": "d", "count": 1, "ordered_instance_ids": ["C"], "sequence": "ACGT"},
            {"entity_type": "rna", "source_entity_id": "r", "count": 1, "ordered_instance_ids": ["D"], "sequence": "ACGU"},
            {"entity_type": "ligand_ccd", "source_entity_id": "lc", "count": 1, "ordered_instance_ids": ["E"], "ccd": "ATP"},
            {"entity_type": "ligand_smiles", "source_entity_id": "ls", "count": 1, "ordered_instance_ids": ["F"], "smiles": "CCO"},
            {"entity_type": "ion", "source_entity_id": "i", "count": 1, "ordered_instance_ids": ["G"], "ccd": "MG"},
        ],
        bonds=[
            {
                "left": {"instance_id": "A", "position": 3, "atom": "OG"},
                "right": {"instance_id": "E", "position": 1, "atom": "PG"},
            }
        ],
    )
    contacts = [{"chain_a": "A", "residue_a": 2, "chain_b": "B", "residue_b": 8, "max_distance_angstrom": 7.5}]
    sys_doc, _audit, _tr = snapshot_to_bioemu2_system(snap, contacts=contacts)
    yaml_path = tmp_path / "system.yaml"
    yaml_path.write_text(yaml.safe_dump(sys_doc, sort_keys=False), encoding="utf-8")
    script = (
        "import importlib.util, os\n"
        f"os.environ['BIOEMU2_CCD_CACHE'] = '{tmp_path}/ccd'\n"
        f"os.environ['BIOEMU2_TEMPLATE_CACHE'] = '{tmp_path}/tpl'\n"
        f"spec = importlib.util.spec_from_file_location('rb', '{REPO_ROOT}/scripts/run_bioemu2_conformational_mapping.py')\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "from bioemu2 import load_system_and_contacts\n"
        "from bioemu2.structure import AllAtomStructure\n"
        "from bioemu2.denoising.steering.feats import potential_features_from_system\n"
        "with mod._block_inet_sockets() as blocked, mod._disable_bioemu2_network_entrypoints():\n"
        f"    s, c = load_system_and_contacts('{yaml_path}')\n"
        "    st = AllAtomStructure.from_system(s, mode='equilibrium', contacts=c)\n"
        "    pf = potential_features_from_system(s)\n"
        "assert blocked == [] and len(s.chain_ids) == 7 and len(c) == 1 and st.coords.shape[0] > 0\n"
        "assert pf['rdkit_bounds_index'].shape[-1] > 0\n"
        "print('OK', s.chain_ids, st.coords.shape[0], pf['rdkit_bounds_index'].shape[-1])\n"
    )
    res = subprocess.run(
        [
            "apptainer", "exec", "-B", f"{tmp_path}:{tmp_path}", "-B", f"{REPO_ROOT}:{REPO_ROOT}:ro", str(BIOEMU2_SIF),
            "python3", "-c", script,
        ],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert res.returncode == 0, f"STDOUT:{res.stdout}\nSTDERR:{res.stderr}"
    assert "OK ['A', 'B', 'C', 'D', 'E', 'F', 'G']" in res.stdout


def _can_run_live_bioemu2_gpu() -> bool:
    if not BIOEMU2_SIF.is_file() or not (BIOEMU2_WEIGHTS / "bioemu2-preview" / "checkpoint.ckpt").is_file():
        return False
    if shutil.which("apptainer") is None:
        return False
    # Check whether apptainer --nv works in this environment (may be blocked inside unshare netns).
    probe = subprocess.run(
        [
            "apptainer",
            "exec",
            "--nv",
            str(BIOEMU2_SIF),
            "python",
            "-c",
            "import torch; assert torch.cuda.is_available()",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return probe.returncode == 0


def test_live_offline_gpu_1ubq_end_to_end(tmp_path: Path) -> None:
    """Live offline GPU proof: prepare -> bioemu2.sif --nv run -> finalize -> ensemble-only postprocess."""
    if not _can_run_live_bioemu2_gpu():
        pytest.skip("Requires local bioemu2.sif + sealed weights + Apptainer --nv GPU access")
    req_root = tmp_path / "request_root"
    req_root.mkdir()
    snap = _make_snapshot(
        "ubq_1ubq",
        [
            {
                "entity_type": "protein",
                "source_entity_id": "entity_1",
                "count": 1,
                "ordered_instance_ids": ["A"],
                "sequence": UBQ_SEQUENCE,
            }
        ],
    )
    request = _make_request(
        [{"target_id": "ubq_1ubq", "target_order": 0}],
        ordered_seeds=[42],
        samples_per_seed=2,
        bioemu2={
            "mode": "equilibrium",
            "sampler_preset": "default",
            "num_steps": 20,
            "batch_size": 2,
            "precision": "bf16-mixed",
            "matmul_precision": "high",
            "physicality_filter_mode": "high_quality",
            "contacts": [],
            "compute_pairwise_rmsd": True,
        },
        frustratometer_requiredness="disabled",
    )
    req_path = req_root / "cm_request_v1.json"
    snaps_path = req_root / "cm_complex_snapshots_v1.json"
    req_path.write_bytes(canonical_json_bytes(request))
    snaps_path.write_bytes(canonical_json_bytes([snap]))

    # 1. Preflight (verifies sealed 2.05 GB checkpoint SHA256 WITHOUT copying it)
    preflight_dir = tmp_path / "bioemu2_preflight"
    prep_res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "prepare_bioemu2_conformational_mapping.py"),
            "--request",
            str(req_path),
            "--snapshots",
            str(snaps_path),
            "--weights-root",
            str(BIOEMU2_WEIGHTS),
            "--out",
            str(preflight_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert prep_res.returncode == 0, prep_res.stderr
    assert list(preflight_dir.rglob("checkpoint.ckpt")) == []
    exec_snap = json.loads((preflight_dir / "cm_bioemu2_execution_snapshot_v1.json").read_text(encoding="utf-8"))
    validate_bioemu2_schema("cm_bioemu2_execution_snapshot_v1", exec_snap)
    real_ckpt_inode = (BIOEMU2_WEIGHTS / "bioemu2-preview" / "checkpoint.ckpt").stat().st_ino
    assert exec_snap["checkpoint"]["observed_source"]["inode"] == real_ckpt_inode
    assert exec_snap["checkpoint"]["verified_snapshot"]["logical_reference_only"] is True

    # 2. Live offline GPU execution inside bioemu2.sif --nv with read-only /weights/bioemu2 bind
    native_out = tmp_path / "native_bioemu2"
    partial_dir = tmp_path / "bioemu2_partial"
    run_cmd = [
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
        f"{tmp_path}:{tmp_path}",
        str(BIOEMU2_SIF),
        "python3",
        str(preflight_dir / "execution-snapshot" / "bms-wrapper" / "run_bioemu2_conformational_mapping.py"),
        "--preflight",
        str(preflight_dir),
        "--weights-root",
        "/weights/bioemu2",
        "--out",
        str(native_out),
        "--partial-dir",
        str(partial_dir),
    ]
    run_res = subprocess.run(run_cmd, capture_output=True, text=True, timeout=600, check=False)
    assert run_res.returncode == 0, f"STDOUT:\n{run_res.stdout}\nSTDERR:\n{run_res.stderr}"
    # Confirm partial_dir batch resume markers were written and resume produces identical CIFs
    assert list(partial_dir.rglob("*.done"))
    resumed_out = tmp_path / "native_bioemu2_resumed"
    resume_cmd = list(run_cmd)
    resume_cmd[resume_cmd.index("--out") + 1] = str(resumed_out)
    resume_res = subprocess.run(resume_cmd, capture_output=True, text=True, timeout=300, check=False)
    assert resume_res.returncode == 0, f"RESUME STDOUT:\n{resume_res.stdout}\nSTDERR:\n{resume_res.stderr}"
    orig_cifs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (native_out / "conformers").glob("*.cif")}
    resumed_cifs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (resumed_out / "conformers").glob("*.cif")}
    assert orig_cifs == resumed_cifs and len(orig_cifs) == 2

    # 3. Canonical finalization
    canonical_dir = tmp_path / BIOEMU2_BACKEND_DIR
    fin_res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "finalize_bioemu2_conformational_mapping.py"),
            "--request",
            str(req_path),
            "--snapshots",
            str(snaps_path),
            "--native-root",
            str(native_out),
            "--runtime",
            str(native_out / "runtime" / "bioemu2-runtime-attestation.json"),
            "--out",
            str(canonical_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert fin_res.returncode == 0, fin_res.stderr

    ensemble = json.loads((canonical_dir / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    attestation = json.loads((canonical_dir / "cm_bioemu2_runtime_attestation_v1.json").read_text(encoding="utf-8"))
    validate_bioemu2_schema("cm_bioemu2_runtime_attestation_v1", attestation)
    assert attestation["offline_enforcement"]["blocked_network_attempts"] == []
    assert attestation["checkpoint"]["inode"] == real_ckpt_inode
    assert attestation["checkpoint"]["sha256"] == BIOEMU2_CHECKPOINT_SHA256
    assert len(ensemble["candidates"]) == 2
    for cand in ensemble["candidates"]:
        cif_file = canonical_dir / cand["authoritative_structure_path"]
        assert cif_file.is_file() and cif_file.stat().st_size > 1000
        assert cand["physicality"]["status"] in {"passed", "rejected", "not_checked"}
        assert cand["physicality"]["mode"] == "high_quality"

    rmsd_file = canonical_dir / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME
    assert rmsd_file.is_file()
    rmsd_data = json.loads(rmsd_file.read_text(encoding="utf-8"))
    validate_pairwise_rmsd_payload(rmsd_data, [c["candidate_id"] for c in ensemble["candidates"]])
    assert rmsd_data["distance_matrix"][0][0] == 0.0
    assert rmsd_data["distance_matrix"][1][1] == 0.0
    assert rmsd_data["distance_matrix"][0][1] == rmsd_data["distance_matrix"][1][0] > 0.0

    # 4. Prove ensemble-only postprocess (Frustratometer disabled) normalizes BioEmu2 mmCIFs cleanly
    post_out = tmp_path / "canonical_result"
    post_res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "postprocess_conformational_mapping_frustratometer.py"),
            "--skip-frustratometer",
            "--request",
            str(req_path),
            "--canonical",
            str(canonical_dir),
            "--out",
            str(post_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert post_res.returncode == 0, post_res.stderr
    derived_idx = json.loads((post_out / "cm_derived_index_v1.json").read_text(encoding="utf-8"))
    assert len(derived_idx["structure_maps"]) == 2
    assert derived_idx["frustratometer_summary"]["status"] == "skipped"


def test_bioemu2_mode_structure_physicality_preset_and_no_rmsd(tmp_path: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "run_bioemu2_cm_presets",
        REPO_ROOT / "scripts" / "run_bioemu2_conformational_mapping.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._SAMPLER_PRESET_MAP["default"] == "edm"
    assert mod._SAMPLER_PRESET_MAP["physicality"] == "edm_gd"

    snap = _make_snapshot(
        "ubq_struct",
        [{"entity_type": "protein", "source_entity_id": "p1", "count": 1, "ordered_instance_ids": ["A"], "sequence": UBQ_SEQUENCE}],
    )
    req = _make_request(
        [{"target_id": "ubq_struct", "target_order": 0}],
        ordered_seeds=[7],
        samples_per_seed=2,
        bioemu2={
            "mode": "structure",
            "sampler_preset": "physicality",
            "num_steps": 50,
            "batch_size": 2,
            "precision": "32-true",
            "matmul_precision": "highest",
            "physicality_filter_mode": "no_filter",
            "contacts": [],
            "compute_pairwise_rmsd": False,
        },
    )
    bundle = build_bioemu2_runtime_bundle(req, [snap])
    assert bundle["bioemu2_settings"]["mode"] == "structure"
    assert bundle["bioemu2_settings"]["sampler_preset"] == "physicality"
    assert bundle["bioemu2_settings"]["precision"] == "32-true"
    assert bundle["bioemu2_settings"]["physicality_filter_mode"] == "no_filter"
    assert bundle["bioemu2_settings"]["compute_pairwise_rmsd"] is False
