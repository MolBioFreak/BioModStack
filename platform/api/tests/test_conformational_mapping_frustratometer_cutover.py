"""End-to-end M4b + C8 verification for Conformational Mapping on PyTorch Frustratometer."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, ConformationalMappingRecord, Job
from routers.conformational_mapping import SubmitRequest
from services.conformational_mapping.contracts import (
    AA_ORDER,
    canonical_json_bytes,
    canonical_sha256,
    candidate_id,
    request_sha256,
    validate_schema,
)
from services.conformational_mapping.frustratometer_adapter import (
    CM_THRESHOLD_POLICY_ID,
    default_cm_frustratometer_settings,
    normalize_cm_frustratometer_settings,
)
from services.conformational_mapping.import_snapshot import build_import_snapshot_from_mmcif
from services.conformational_mapping.persistence import (
    ingest_result_bundle,
    load_cm_landscapes_from_job_artifacts,
    paged_landscape,
    register_prepared_request,
)
from services.conformational_mapping.request_builder import (
    canonical_launch_params,
    materialize_trusted_internal_request,
    validate_request_params,
)
from services.conformational_mapping.state_landscape_analysis import (
    derive_state_landscape_analysis_from_frustratometer_outputs,
    resolve_state_landscape_comparison,
)
from services.frustratometer.settings import CONTRACT, DIRECTORY, MODEL_ID, RESULT_CONTRACT


REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_script(name: str):
    path = REPO_ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _two_residue_mmcif() -> bytes:
    return (
        "data_two\n_entry.id two\n"
        "loop_\n_entity.id\n_entity.type\n1 polymer\n"
        "loop_\n_struct_asym.id\n_struct_asym.entity_id\nA 1\n"
        "_entity_poly.entity_id 1\n_entity_poly.type 'polypeptide(L)'\n_entity_poly.pdbx_seq_one_letter_code_can GA\n"
        "loop_\n_entity_poly_seq.entity_id\n_entity_poly_seq.num\n_entity_poly_seq.mon_id\n_entity_poly_seq.hetero\n"
        "1 1 GLY n\n1 2 ALA n\nloop_\n"
        "_atom_site.group_PDB\n_atom_site.id\n_atom_site.type_symbol\n"
        "_atom_site.label_atom_id\n_atom_site.label_alt_id\n_atom_site.label_comp_id\n"
        "_atom_site.label_asym_id\n_atom_site.label_entity_id\n_atom_site.label_seq_id\n"
        "_atom_site.pdbx_PDB_ins_code\n_atom_site.Cartn_x\n_atom_site.Cartn_y\n_atom_site.Cartn_z\n"
        "_atom_site.occupancy\n_atom_site.B_iso_or_equiv\n_atom_site.auth_seq_id\n"
        "_atom_site.auth_comp_id\n_atom_site.auth_asym_id\n_atom_site.auth_atom_id\n"
        "_atom_site.pdbx_PDB_model_num\n"
        "ATOM 1 N N . GLY A 1 1 ? 0.000 0.000 0.000 1.00 20.00 10 GLY A N 1\n"
        "ATOM 2 C CA . GLY A 1 1 ? 1.450 0.000 0.000 1.00 20.00 10 GLY A CA 1\n"
        "ATOM 3 C C . GLY A 1 1 ? 2.000 1.400 0.000 1.00 20.00 10 GLY A C 1\n"
        "ATOM 4 O O . GLY A 1 1 ? 1.300 2.400 0.000 1.00 20.00 10 GLY A O 1\n"
        "ATOM 5 N N . ALA A 1 2 ? 3.300 1.400 0.000 1.00 20.00 11 ALA A N 1\n"
        "ATOM 6 C CA . ALA A 1 2 ? 4.000 2.600 0.000 1.00 20.00 11 ALA A CA 1\n"
        "ATOM 7 C C . ALA A 1 2 ? 5.500 2.500 0.000 1.00 20.00 11 ALA A C 1\n"
        "ATOM 8 O O . ALA A 1 2 ? 6.100 1.400 0.000 1.00 20.00 11 ALA A O 1\n"
        "ATOM 9 C CB . ALA A 1 2 ? 3.500 3.900 0.500 1.00 20.00 11 ALA A CB 1\n#\n"
    ).encode("utf-8")


def _write_native_frustratometer_output(
    root: Path,
    *,
    residue_scores: dict[tuple[str, int, str], dict[str, float]],
    image_digest: str = "a" * 64,
) -> Path:
    """Materialize a genuine native PyTorch Frustratometer output layout readable by reader.py."""
    root.mkdir(parents=True, exist_ok=True)
    done_dir = root / "canonical_source.done"
    data_dir = done_dir / "FrustrationData"
    data_dir.mkdir(parents=True, exist_ok=True)
    prefix = "canonical_source.pdb"
    srm_lines = ["orig_idx\tauth_asym_id\tauth_seq_id\tins_code\tlabel_asym_id\tlabel_seq_id\tres_name"]
    rm_lines = ["new_idx\torig_idx\tchain\tres_idx\tauth_seq\tins_code\tstatus"]
    sr_lines = ["Res ChainRes DensityRes AA NativeEnergy DecoyEnergy SDEnergy FrstIndex"]
    mut_lines = ["Res ChainRes AA_native AA_mutant NativeEnergy MutantEnergy FrstIndex"]
    for idx, ((chain, auth_seq, wt), scores_by_aa) in enumerate(residue_scores.items(), start=1):
        srm_lines.append(f"{idx - 1}\t{chain}\t{auth_seq}\t\t{chain}\t{idx}\t{wt}")
        rm_lines.append(f"{idx - 1}\t{idx - 1}\t{chain}\t{idx}\t{auth_seq}\t\toriginal")
        native_fi = float(scores_by_aa[wt])
        sr_lines.append(f"{idx} {chain} 1.0 {wt} -5.0 -2.0 1.5 {native_fi:.6f}")
        for mut_aa in AA_ORDER:
            fi = float(scores_by_aa[mut_aa])
            mut_lines.append(f"{idx} {chain} {wt} {mut_aa} -5.0 -3.0 {fi:.6f}")
    (data_dir / f"{prefix}_singleresidue").write_text("\n".join(sr_lines) + "\n", encoding="utf-8")
    (data_dir / f"{prefix}_singleresidue_mutations").write_text("\n".join(mut_lines) + "\n", encoding="utf-8")
    (data_dir / f"{prefix}.repair_map.tsv").write_text("\n".join(rm_lines) + "\n", encoding="utf-8")
    (root / "source_residue_map.tsv").write_text("\n".join(srm_lines) + "\n", encoding="utf-8")
    settings = default_cm_frustratometer_settings()
    receipt = {
        "contract": RESULT_CONTRACT,
        "request_contract": CONTRACT,
        "model_id": MODEL_ID,
        "package_version": "0.1.0",
        "image_digest": f"sha256:{image_digest}",
        "done_dir": "canonical_source.done",
        "frustration_data_dir": "canonical_source.done/FrustrationData",
        "source_residue_map": "source_residue_map.tsv",
        "settings": settings,
        "available_modes": ["singleresidue"],
        "available_scans": {"singleresidue_mutations": True, "mutational_contact_mutations": False},
        "source": {"filename": prefix, "sha256": "b" * 64},
    }
    (root / "run_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return root


def test_cm_workflow_and_modules_wire_pytorch_frustratometer_fanout_and_zero_legacy_refs() -> None:
    workflow_text = (REPO_ROOT / "workflows/conformational_mapping.nf").read_text(encoding="utf-8")
    module_text = (REPO_ROOT / "modules/conformational_mapping_frustratometer.nf").read_text(encoding="utf-8")

    assert "FrustratometerParentFanout" in workflow_text
    assert "modules/frustratometer_parent.nf" in workflow_text
    assert "PrepareConformationalMappingFrustratometer" in workflow_text
    assert "CanonicalConformationalAnalysisPlane" in workflow_text
    assert "singleresidue_scan = true" in workflow_text
    assert "frustratometer_settings" in workflow_text
    assert "prepare_conformational_mapping_frustratometer.py" in module_text
    assert "postprocess_conformational_mapping_frustratometer.py" in module_text
    legacy_token = "frustra" + "mpnn"
    assert legacy_token not in workflow_text.lower()
    assert legacy_token not in module_text.lower()
    assert not (REPO_ROOT / f"modules/conformational_mapping_{legacy_token}.nf").exists()


def test_cm_submission_and_request_builder_bind_frustratometer_defaults_and_singleresidue_scan(tmp_path: Path) -> None:
    body = SubmitRequest.model_validate({
        "name": "cm-frustratometer-default",
        "backend": "external_import",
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
        "registered_artifact_ids": ["src-1"],
        "frustratometer_settings": {"modes": ["mutational"], "singleresidue_scan": False},
    })
    assert "singleresidue" in body.frustratometer_settings["modes"]
    assert body.frustratometer_settings["singleresidue_scan"] is True

    params = {
        "backend": "external_import",
        "targets": [{"target_id": "t1", "target_order": 0}],
        "ordered_seeds": [0],
        "samples_per_seed": 1,
        "feature_policy": {"mode": "features_disabled_control_v1"},
        "runtime_policy": {"use_default_params": True},
        "analysis_policy": body.analysis_policy,
        "import_receipt_id": "b" * 64,
        "resolved_import_entries": [{
            "target_id": "t1",
            "staged_index": 0,
            "source_content_sha256": "a" * 64,
            "staged_receipt_sha256": "b" * 64,
            "relative_path": "inputs/t1.cif",
        }],
    }
    validated = validate_request_params(params)
    assert validated.request_fields["frustratometer_requiredness"] == "required"
    assert "singleresidue" in validated.request_fields["frustratometer_settings"]["modes"]
    assert validated.request_fields["frustratometer_settings"]["singleresidue_scan"] is True
    mat = materialize_trusted_internal_request(
        params,
        output_dir=tmp_path / "req-1",
        request_id="11111111-1111-4111-8111-111111111111",
        principal_id="alice",
    )
    assert mat.launch_params == canonical_launch_params(mat.request_path)
    assert mat.launch_params["run_frustratometer"] is True


@pytest.mark.asyncio
async def test_c8_two_state_comparison_reads_singleresidue_mutations_with_055_threshold_and_zero_legacy_reads(
    tmp_path: Path,
) -> None:
    """C8 acceptance test:
    - Prepares two conformational states (state A, state B) via prepare_conformational_mapping_frustratometer.py
    - Reads native _singleresidue_mutations directly via services/frustratometer/reader.py
    - Postprocesses into neutral cm_derived_index_v1.json and ingests into SQLite
    - Verifies exact C8 state-comparison formulas:
        1. native_score: b - a
        2. high_non_native_highly_frustrated_fraction: count(non_native == highly) / 19, b - a
        3. maximum_non_native_substitution_delta_relative_to_native: max(non_native - native), b - a
        4. native_class transitions using the 0.55 cutoff (0.56 -> minimally_frustrated, 0.55 -> neutral)
    - Verifies paged_landscape reads directly from Job artifacts via reader.py with zero legacy landscape DB reads
    """
    preparer = _load_script("prepare_conformational_mapping_frustratometer.py")
    postprocessor = _load_script("postprocess_conformational_mapping_frustratometer.py")

    cif_bytes = _two_residue_mmcif()
    cif_sha = hashlib.sha256(cif_bytes).hexdigest()
    canonical_dir = tmp_path / "canonical_import"
    (canonical_dir / "targets" / "state_a").mkdir(parents=True)
    (canonical_dir / "targets" / "state_b").mkdir(parents=True)
    (canonical_dir / "targets" / "state_a" / "model.cif").write_bytes(cif_bytes)
    (canonical_dir / "targets" / "state_b" / "model.cif").write_bytes(cif_bytes)

    coord_a = {
        "backend": "external_import", "target_id": "t1", "staged_index": 0,
        "source_content_sha256": cif_sha, "staged_receipt_sha256": "f" * 64,
    }
    coord_b = {
        "backend": "external_import", "target_id": "t1", "staged_index": 1,
        "source_content_sha256": cif_sha, "staged_receipt_sha256": "f" * 64,
    }
    cid_a = candidate_id(coord_a)
    cid_b = candidate_id(coord_b)
    if cid_a > cid_b:
        cid_a, cid_b = cid_b, cid_a
        coord_a, coord_b = coord_b, coord_a

    snapshot = build_import_snapshot_from_mmcif(
        cif_bytes,
        target_id="t1",
        candidate_id=cid_a,
        original_source_path="targets/state_a/model.cif",
    )
    (canonical_dir / "cm_complex_snapshots_v1.json").write_bytes(canonical_json_bytes([snapshot]))

    req_root = tmp_path / "req_root"
    req_root.mkdir()
    (req_root / "cm_complex_snapshots_v1.json").write_bytes(canonical_json_bytes([snapshot]))
    request_doc = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": "22222222-2222-4222-8222-222222222222",
        "created_by": {"principal_id": "alice"},
        "source": {"kind": "imported_ensemble", "sha256": cif_sha},
        "backend": "external_import",
        "targets": [{"target_id": "t1", "target_order": 0}],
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
        "import_receipt_id": "f" * 64,
        "state_landscape_comparison": {
            "mode": "pairwise",
            "target_id": "t1",
            "scope": "all_within_target",
        },
    }
    request_doc["request_sha256"] = request_sha256(request_doc)
    validate_schema("cm_request_v1", request_doc)
    request_path = req_root / "cm_request_v1.json"
    request_path.write_bytes(canonical_json_bytes(request_doc))

    receipt_bytes = canonical_json_bytes({"schema_name": "cm_import_receipt", "schema_version": 1})
    (canonical_dir / "cm_import_receipt_v1.json").write_bytes(receipt_bytes)
    native_doc = {
        "schema_name": "cm_native_artifacts",
        "schema_version": 1,
        "request_id": "22222222-2222-4222-8222-222222222222",
        "backend": "external_import",
        "settings_sha256": canonical_sha256(request_doc["runtime_policy"]),
        "files": [
            {
                "relative_path": "cm_import_receipt_v1.json",
                "sha256": hashlib.sha256(receipt_bytes).hexdigest(),
                "bytes": len(receipt_bytes),
                "media_type": "application/json",
                "semantic_role": "receipt",
                "candidate_id": None,
                "backend_coordinates": None,
                "provenance_sha256": "e" * 64,
                "related_paths": [],
            },
            {
                "relative_path": "targets/state_a/model.cif",
                "sha256": cif_sha,
                "bytes": len(cif_bytes),
                "media_type": "chemical/x-mmcif",
                "semantic_role": "authoritative_cif",
                "candidate_id": cid_a,
                "backend_coordinates": coord_a,
                "provenance_sha256": "e" * 64,
                "related_paths": [],
            },
            {
                "relative_path": "targets/state_b/model.cif",
                "sha256": cif_sha,
                "bytes": len(cif_bytes),
                "media_type": "chemical/x-mmcif",
                "semantic_role": "authoritative_cif",
                "candidate_id": cid_b,
                "backend_coordinates": coord_b,
                "provenance_sha256": "e" * 64,
                "related_paths": [],
            },
        ],
    }
    (canonical_dir / "cm_native_artifacts_v1.json").write_bytes(canonical_json_bytes(native_doc))

    ensemble_doc = {
        "schema_name": "cm_ensemble",
        "schema_version": 1,
        "request_id": "22222222-2222-4222-8222-222222222222",
        "request_sha256": request_doc["request_sha256"],
        "source_snapshot_sha256": canonical_sha256(snapshot),
        "backend": "external_import",
        "runtime_identity": "descriptor-safe-import-v1",
        "container_digest": "sha256:" + "0" * 64,
        "checkpoint_sha256": "0" * 64,
        "feature_policy_sha256": canonical_sha256(request_doc["feature_policy"]),
        "terminal_status": "complete",
        "started_at": "2026-11-29T00:00:00Z",
        "completed_at": "2026-11-29T00:01:00Z",
        "command": ["import"],
        "warnings": [],
        "omissions": [],
        "expected_cardinality": 2,
        "expected_coordinates": [coord_a, coord_b],
        "native_manifest_path": "cm_native_artifacts_v1.json",
        "native_manifest_sha256": canonical_sha256(native_doc),
        "resumable": False,
        "resume_key": "0" * 64,
        "resume_descriptor": None,
        "candidates": [
            {
                "candidate_id": cid_a,
                "backend_coordinates": coord_a,
                "authoritative_structure_path": "targets/state_a/model.cif",
                "authoritative_structure_sha256": cif_sha,
                "sidecar_paths": [],
            },
            {
                "candidate_id": cid_b,
                "backend_coordinates": coord_b,
                "authoritative_structure_path": "targets/state_b/model.cif",
                "authoritative_structure_sha256": cif_sha,
                "sidecar_paths": [],
            },
        ],
    }
    (canonical_dir / "cm_ensemble_v1.json").write_bytes(canonical_json_bytes(ensemble_doc))

    prepared_dir = tmp_path / "prepared"
    manifest_path = tmp_path / "cm_frustratometer_preparation_manifest_v1.json"
    prep_manifest = preparer.prepare_ensemble_candidates(
        parent_job_id="22222222-2222-4222-8222-222222222222",
        request_path=request_path,
        snapshots_path=canonical_dir / "cm_complex_snapshots_v1.json",
        canonical_dir=canonical_dir,
        output_dir=prepared_dir,
        manifest_path=manifest_path,
    )
    assert prep_manifest["expected_cardinality"] == 2

    # Construct exact single-residue mutation landscapes for State A and State B:
    # Residue 1 (GLY 10):
    #   State A: native G = 0.56 (> 0.55 => minimally_frustrated, NOT neutral under the legacy cutoff!)
    #            3 non-native AAs <= -1.0 (A=-1.5, C=-1.0, D=-2.0) -> high_frac_a = 3/19
    #            max non-native = W=1.06 -> max_delta_a = 1.06 - 0.56 = 0.50
    #   State B: native G = 0.55 (<= 0.55 => neutral!)
    #            5 non-native AAs <= -1.0 (A=-1.5, C=-1.0, D=-2.0, E=-1.2, F=-1.1) -> high_frac_b = 5/19
    #            max non-native = W=1.35 -> max_delta_b = 1.35 - 0.55 = 0.80
    # Residue 2 (ALA 11):
    #   State A: native A = -1.2 (high), 0 non-native high, max non-native = 0.2 -> max_delta_a = 1.4
    #   State B: native A = 0.60 (minimally_frustrated), 1 non-native high (C=-1.0), max non-native = 0.8 -> max_delta_b = 0.2
    scores_a_gly = {aa: 0.1 for aa in AA_ORDER}
    scores_a_gly.update({"G": 0.56, "A": -1.5, "C": -1.0, "D": -2.0, "W": 1.06})
    scores_a_ala = {aa: 0.0 for aa in AA_ORDER}
    scores_a_ala.update({"A": -1.2, "Y": 0.2})

    scores_b_gly = {aa: 0.1 for aa in AA_ORDER}
    scores_b_gly.update({"G": 0.55, "A": -1.5, "C": -1.0, "D": -2.0, "E": -1.2, "F": -1.1, "W": 1.35})
    scores_b_ala = {aa: 0.0 for aa in AA_ORDER}
    scores_b_ala.update({"A": 0.60, "C": -1.0, "Y": 0.8})

    parent_out_dir = tmp_path / "job_out"
    out_a = _write_native_frustratometer_output(
        parent_out_dir / "frustratometer_candidates" / cid_a / DIRECTORY,
        residue_scores={("A", 10, "G"): scores_a_gly, ("A", 11, "A"): scores_a_ala},
    )
    out_b = _write_native_frustratometer_output(
        parent_out_dir / "frustratometer_candidates" / cid_b / DIRECTORY,
        residue_scores={("A", 10, "G"): scores_b_gly, ("A", 11, "A"): scores_b_ala},
    )

    parent_receipt_path = parent_out_dir / "frustratometer_parent_receipt.json"
    parent_receipt = {
        "schema_name": "bms_frustratometer_parent_receipt",
        "schema_version": 1,
        "model_id": MODEL_ID,
        "parent_job_id": "22222222-2222-4222-8222-222222222222",
        "parent_workflow_id": "conformational_mapping",
        "execution_mode": "remote",
        "status": "completed",
        "settings": default_cm_frustratometer_settings(),
        "candidate_count": 2,
        "candidates": [
            {
                "candidate_id": cid_a,
                "status": "completed",
                "relative_output_dir": f"frustratometer_candidates/{cid_a}/{DIRECTORY}",
                "meta": {"candidate_id": cid_a},
            },
            {
                "candidate_id": cid_b,
                "status": "completed",
                "relative_output_dir": f"frustratometer_candidates/{cid_b}/{DIRECTORY}",
                "meta": {"candidate_id": cid_b},
            },
        ],
    }
    parent_receipt_path.write_text(json.dumps(parent_receipt, indent=2), encoding="utf-8")

    # 1. Direct C8 reader.py verification via derive_state_landscape_analysis_from_frustratometer_outputs
    smaps = [
        json.loads((prepared_dir / item["structure_map_relative_path"]).read_text(encoding="utf-8"))
        for item in prep_manifest["candidates"]
    ]
    direct_c8 = derive_state_landscape_analysis_from_frustratometer_outputs(
        ensemble_doc,
        {cid_a: out_a, cid_b: out_b},
        smaps,
        comparison=resolve_state_landscape_comparison(ensemble_doc, request_doc["state_landscape_comparison"]),
    )
    gly_row = next(r for r in direct_c8["rows"] if r["identity"]["auth_seq_id"] == 10)
    ala_row = next(r for r in direct_c8["rows"] if r["identity"]["auth_seq_id"] == 11)

    assert math.isclose(gly_row["metrics"]["native_score"]["a"], 0.56)
    assert math.isclose(gly_row["metrics"]["native_score"]["b"], 0.55)
    assert math.isclose(gly_row["metrics"]["native_score"]["delta_b_minus_a"], -0.01)
    assert gly_row["metrics"]["native_class"]["a"] == "minimally_frustrated"  # 0.56 > 0.55!
    assert gly_row["metrics"]["native_class"]["b"] == "neutral"               # 0.55 <= 0.55!
    assert gly_row["metrics"]["native_class"]["transition"] == "minimally_frustrated_to_neutral"
    assert math.isclose(gly_row["metrics"]["high_non_native_highly_frustrated_fraction"]["a"], 3 / 19)
    assert math.isclose(gly_row["metrics"]["high_non_native_highly_frustrated_fraction"]["b"], 5 / 19)
    assert math.isclose(gly_row["metrics"]["high_non_native_highly_frustrated_fraction"]["delta_b_minus_a"], 2 / 19)
    assert math.isclose(gly_row["metrics"]["maximum_non_native_substitution_delta_relative_to_native"]["a"], 0.50)
    assert math.isclose(gly_row["metrics"]["maximum_non_native_substitution_delta_relative_to_native"]["b"], 0.80)
    assert math.isclose(gly_row["metrics"]["maximum_non_native_substitution_delta_relative_to_native"]["delta_b_minus_a"], 0.30)

    assert ala_row["metrics"]["native_class"]["transition"] == "high_to_minimally_frustrated"
    assert math.isclose(ala_row["metrics"]["high_non_native_highly_frustrated_fraction"]["delta_b_minus_a"], 1 / 19)
    assert math.isclose(ala_row["metrics"]["maximum_non_native_substitution_delta_relative_to_native"]["delta_b_minus_a"], 0.2 - 1.4)

    # 2. Full postprocess -> neutral cm_derived_index_v1.json -> ingest_result_bundle
    final_result = parent_out_dir / "final" / "conformational_mapping" / "canonical_import" / "canonical_result"
    index = postprocessor.postprocess_frustratometer_results(
        request_path=request_path,
        canonical_dir=canonical_dir,
        prepared_dir=prepared_dir,
        preparation_manifest_path=manifest_path,
        parent_receipt_path=parent_receipt_path,
        parent_out_dir=parent_out_dir,
        output_dir=final_result,
    )
    assert "structure_maps" in index and "landscapes" in index
    assert len(index["landscapes"]) == 2
    assert all(item["threshold_policy_id"] == CM_THRESHOLD_POLICY_ID for item in index["landscapes"])
    assert index["state_landscape_analyses"][0]["analysis_id"] == direct_c8["analysis_id"]

    # 3. Persist into DB and verify paged_landscape reads from native Job artifacts via reader.py
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cm-c8.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()
    try:
        record = await register_prepared_request(
            session,
            job=Job(
                id="22222222-2222-4222-8222-222222222222",
                name="22222222-2222-4222-8222-222222222222",
                model_id="conformational_mapping",
                mode="map",
                status="queued",
                params={"run_frustratometer": True},
                output_dir=str(parent_out_dir),
                created_at=datetime.utcnow(),
            ),
            principal_id="alice",
            request=request_doc,
            coordinate_plan={
                "coordinate_plan_sha256": "c" * 64,
                "expected_cardinality": 2,
                "coordinates": [coord_a, coord_b],
            },
            resume_key="0" * 64,
            capability_sha256="d" * 64,
        )
        bundle = {
            "cm_ensemble_v1": ensemble_doc,
            "cm_native_artifacts_v1": native_doc,
            "cm_structure_maps": index["structure_maps"],
            "cm_frustration_landscapes": index["landscapes"],
            "cm_analysis_v1": index["analysis"],
            "cm_state_landscape_analyses": index["state_landscape_analyses"],
            "cm_support": index["support"],
            "cm_missingness": index["missingness"],
            "cm_lineage": index["lineage"],
            "cm_derived_files": index["records"],
        }
        await ingest_result_bundle(session, record, bundle=bundle, result_root=final_result)
        await session.commit()

        # Verify Parquet-backed paged_landscape
        rows_parquet = await paged_landscape(session, "22222222-2222-4222-8222-222222222222", limit=100)
        assert len(rows_parquet) == 80  # 2 states * 2 residues * 20 AAs

        # Now verify fallback reading directly from native Job artifacts via services/frustratometer/reader.py
        from database import ScientificArtifactReceipt
        from sqlalchemy import delete
        await session.execute(
            delete(ScientificArtifactReceipt).where(
                ScientificArtifactReceipt.owner_kind == "conformational_mapping_landscape"
            )
        )
        await session.commit()

        rows_from_reader = await paged_landscape(session, "22222222-2222-4222-8222-222222222222", candidate_id=cid_a, limit=100)
        assert len(rows_from_reader) == 40
        gly_native = next(r for r in rows_from_reader if r.auth_seq_id == "10" and r.mutation_aa == "G")
        assert math.isclose(gly_native.score, 0.56)
        assert gly_native.score_class == "minimally_frustrated"

        loaded_map = await load_cm_landscapes_from_job_artifacts(
            session, record, include_persisted_records=False
        )
        assert set(loaded_map) == {cid_a, cid_b}
    finally:
        await session.close()
        await engine.dispose()
