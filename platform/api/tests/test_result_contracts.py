from __future__ import annotations

import sys
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]

if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from services.result_contracts import get_result_contract_definitions, resolve_result_contract


def test_result_contract_registry_definitions_are_explicit_and_inspectable() -> None:
    definitions = {definition.contract_id: definition for definition in get_result_contract_definitions()}

    assert "antibody_backbone_v1" not in definitions
    assert definitions["sequence_design_v1"].result_sets == ["sequence_designs"]
    assert "fampnn" in definitions["sequence_design_v1"].stage_families
    assert "proteinmpnn" in definitions["sequence_design_v1"].stage_families
    assert "pytorch_frustratometer" not in definitions["sequence_design_v1"].model_ids
    assert "pytorch_frustratometer" not in definitions["sequence_design_v1"].stage_families
    assert definitions["frustration_analysis_v1"].model_ids == ["pytorch_frustratometer"]
    assert definitions["frustration_analysis_v1"].supported_analyzers == ["frustration_landscape"]
    assert "substitution_landscape" in definitions["frustration_analysis_v1"].viewer_capabilities
    assert definitions["ppiflow_maturation_v1"].result_sets == [
        "ppiflow_candidates",
        "ppiflow_passed",
        "ppiflow_rejected",
    ]
    assert "rosetta_interface_score" in definitions["ppiflow_maturation_v1"].required_fields


def test_result_contract_registry_maps_known_result_sets_to_analyzers_and_capabilities() -> None:
    assert resolve_result_contract(result_set="sequence_designs").analysis_contract_id == "sequence_design_v1"
    assert resolve_result_contract(result_set="ppiflow_passed").analysis_contract_id == "ppiflow_maturation_v1"


def test_cad_family_reuses_generation_contract_without_granting_other_parent_tasks():
    for contract in (
            resolve_result_contract(model_type='protein_cad_experimental'),
            resolve_result_contract(stage_family='protein_cad_experimental')):
        assert contract.analysis_contract_id == 'de_novo_generation_v1'
        assert contract.required_artifacts == ['structure']
        assert 'pae_matrix' not in contract.supported_analyzers
        assert 'structure_confidence_metrics' not in contract.viewer_capabilities
    assert resolve_result_contract(model_type='protein_modification_experimental',
        stage_mode='de_novo_design').analysis_contract_id is None
    assert resolve_result_contract(model_type='protein_modification_experimental',
        stage_mode='region_redesign').analysis_contract_id == 'protein_local_redesign_validation_v1'


def test_result_contract_registry_fails_closed_for_unknown_model_with_metric_shaped_payload() -> None:
    contract = resolve_result_contract(
        stage_family="new_public_model",
        stage_mode="predict",
        artifact_class="novel_structure",
        provenance={"model_id": "new_public_model"},
    )

    assert contract.analysis_contract_id is None
    assert contract.supported_analyzers == []
    assert contract.viewer_capabilities == []
    assert contract.required_fields == []
    assert contract.required_artifacts == []
    assert contract.contract_source == "unsupported"


def test_result_contract_registry_pins_known_streams_without_metric_name_guessing() -> None:
    cases = [
        ("fampnn", "post_fampnn", "sequence_designed_complex", None, "sequence_design_v1"),
        ("proteinmpnn", "sequence_design", "sequence_designed_complex", None, "sequence_design_v1"),
        ("antifold", "sequence_design", "sequence_designed_complex", None, "sequence_design_v1"),
        ("caliby", "sequence_design", "sequence_designed_complex", None, "sequence_design_v1"),
        ("pytorch_frustratometer", "pytorch_frustratometer", None, None, "frustration_analysis_v1"),
        ("ppiflow", "maturation", "sequence_designed_complex", "ppiflow_candidates", "ppiflow_maturation_v1"),
        ("ppiflow", "maturation", "sequence_designed_complex", "ppiflow_passed", "ppiflow_maturation_v1"),
        ("ppiflow", "maturation", "sequence_designed_complex", "ppiflow_rejected", "ppiflow_maturation_v1"),
        ("boltz2", "validation", "validated_complex", None, "structure_prediction_v1"),
        ("protenix", "validation", "validated_complex", None, "structure_prediction_v1"),
        ("esmfold2", "validation", "validated_complex", None, "structure_prediction_v1"),
        ("confornets", "monomer_analysis", "monomer_conformation", None, "confornets_monomer_v1"),
    ]

    for family, mode, artifact, result_set, expected_contract in cases:
        contract = resolve_result_contract(
            result_set=result_set,
            stage_family=family,
            stage_mode=mode,
            artifact_class=artifact,
            provenance={"model_id": family},
        )
        assert contract.analysis_contract_id == expected_contract, (family, mode, artifact, result_set)


def test_result_contract_registry_rejects_unknown_even_with_known_metric_names() -> None:
    contract = resolve_result_contract(
        stage_family="external_new_model",
        stage_mode="predict",
        artifact_class="novel_complex",
        provenance={
            "model_id": "external_new_model",
            "plddt": 99.1,
            "fampnn_psce": 0.12,
            "ppiflow_objective_score": -42.0,
        },
    )

    assert contract.analysis_contract_id is None
    assert contract.supported_analyzers == []
    assert contract.contract_source == "unsupported"


def test_result_contract_registry_resolves_family_msa_protein_and_nucleic() -> None:
    definitions = {definition.contract_id: definition for definition in get_result_contract_definitions()}
    assert "family_msa_protein_v1" in definitions
    assert "family_msa_nucleic_v1" in definitions
    assert definitions["family_msa_protein_v1"].model_ids == ["family_msa_protein"]
    assert definitions["family_msa_nucleic_v1"].model_ids == ["family_msa_nucleic"]

    for model_id, expected_id in (
        ("family_msa_protein", "family_msa_protein_v1"),
        ("family_msa_nucleic", "family_msa_nucleic_v1"),
    ):
        contract = resolve_result_contract(model_type=model_id, stage_mode="family_msa")
        assert contract.analysis_contract_id == expected_id
        assert contract.contract_source == "registry"
        assert contract.supported_analyzers == []
        assert "family_msa_viewer" in contract.viewer_capabilities
        assert "alignment" in contract.required_artifacts
        assert "result_manifest" in contract.required_artifacts

    # Mode alone without model identity must still fail closed.
    assert resolve_result_contract(stage_mode="family_msa").analysis_contract_id is None


def test_result_contract_registry_and_preview_admit_caliby_binder_and_binder_refinement(
    tmp_path, monkeypatch,
) -> None:
    import paths
    from schemas import JobCreate
    from services import job_requests

    assert resolve_result_contract(model_type="caliby_binder", stage_mode="design").analysis_contract_id == "sequence_design_v1"
    assert resolve_result_contract(model_type="binder_refinement", stage_mode="refine").analysis_contract_id == "binder_refinement_v1"
    assert resolve_result_contract(stage_mode="refine").analysis_contract_id is None

    monkeypatch.setattr(paths, "get_results_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_inputs_dir", lambda: tmp_path)
    launcher = tmp_path / "nextflow"
    launcher.write_text("#!/bin/sh\nexit 125\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("BMS_NEXTFLOW_BIN", str(launcher))

    pdb = tmp_path / "selected.pdb"
    pdb.write_text("ATOM      1  N   ALA A   1       1.000   2.000   3.000  1.00 90.00           N\nEND\n", encoding="utf-8")

    caliby_preview = job_requests._execution_plan_preview(
        JobCreate(
            name="Caliby Binder Preview",
            model_id="caliby_binder",
            mode="design",
            params={"pdb_paths": str(pdb), "binder_chains": "A", "target_chains": "B"},
        )
    )
    assert caliby_preview["admissible"] is True, caliby_preview["blockers"]
    assert caliby_preview["blockers"] == []

    refinement_preview = job_requests._execution_plan_preview(
        JobCreate(
            name="Binder Refinement Preview",
            model_id="binder_refinement",
            mode="refine",
            params={
                "pdb_paths": str(pdb),
                "binder_chains": "A",
                "target_chains": "B",
                "maturation_repack_enabled": True,
            },
        )
    )
    assert refinement_preview["admissible"] is True, refinement_preview["blockers"]
    assert refinement_preview["blockers"] == []
