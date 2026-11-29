from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from services.conformational_mapping.contracts import AA_ORDER, validate_schema
from services.conformational_mapping.frustratometer_adapter import (
    CM_THRESHOLD_POLICY,
    CM_THRESHOLD_POLICY_ID,
    CM_THRESHOLD_POLICY_SHA256,
    FrustratometerAdapterError,
    build_cm_landscape_from_frustratometer_output,
    cm_singleresidue_score_class,
    default_cm_frustratometer_settings,
    normalize_cm_frustratometer_settings,
    normalize_cm_structure,
)
from services.conformational_mapping.import_snapshot import build_import_snapshot_from_mmcif


CM_FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "conformational_mapping" / "real_1ubq"
FRUSTRA_FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "frustratometer" / "real_1ubq"
SOURCE = CM_FIXTURE_ROOT / "1UBQ.protein-only-authoritative.cif"
CANDIDATE_ID = "cm_imp_1ubq_real_000000_deadbeef"


def _structure_map(tmp_path: Path) -> dict:
    payload = SOURCE.read_bytes()
    snapshot = build_import_snapshot_from_mmcif(
        payload,
        target_id="1ubq-real",
        candidate_id=CANDIDATE_ID,
        original_source_path="registered_import/1UBQ.cif",
    )
    return normalize_cm_structure(
        input_path=SOURCE,
        output_pdb_path=tmp_path / "normalized.pdb",
        map_path=tmp_path / "cm_structure_map_v1.json",
        target_id="1ubq-real",
        candidate_id=CANDIDATE_ID,
        complex_snapshot=snapshot,
        selected_model=None,
        selected_altloc="A",
    )


@pytest.mark.parametrize("fixture_kind", ["cif", "pdb"])
def test_real_1ubq_replays_through_frustratometer_reader_to_cm_landscape(
    tmp_path: Path, fixture_kind: str,
) -> None:
    structure_map = _structure_map(tmp_path)
    landscape = build_cm_landscape_from_frustratometer_output(
        FRUSTRA_FIXTURE_ROOT / fixture_kind,
        structure_map,
        target_id="1ubq-real",
        candidate_id=CANDIDATE_ID,
    )

    assert len(landscape["residues"]) == 76
    assert all(len(residue["slots"]) == 20 for residue in landscape["residues"])
    assert all(
        [slot["mutation_aa"] for slot in residue["slots"]] == list(AA_ORDER)
        for residue in landscape["residues"]
    )
    assert all(
        sum(slot["native"] is True for slot in residue["slots"]) == 1
        for residue in landscape["residues"]
    )
    assert all(
        slot["status"] == "ok" and slot["scoreable"] is True
        for residue in landscape["residues"]
        for slot in residue["slots"]
    )
    assert landscape["tool_id"] == "pytorch_frustratometer"
    assert landscape["threshold_policy_id"] == CM_THRESHOLD_POLICY_ID
    assert landscape["threshold_policy_sha256"] == CM_THRESHOLD_POLICY_SHA256
    assert landscape["input_issues"] == []
    validate_schema("cm_frustration_landscape_v1", landscape)


def test_cm_frustratometer_rejects_output_without_singleresidue_mutations_scan(
    tmp_path: Path,
) -> None:
    structure_map = _structure_map(tmp_path)
    copied = tmp_path / "no_scan"
    shutil.copytree(FRUSTRA_FIXTURE_ROOT / "pdb", copied)
    for mut_file in copied.rglob("*_singleresidue_mutations"):
        mut_file.unlink()

    with pytest.raises(FrustratometerAdapterError, match="Single-residue mutation scan|singleresidue_mutations"):
        build_cm_landscape_from_frustratometer_output(copied, structure_map)


def test_cm_threshold_semantics_use_canonical_055_and_minus_1_cutoffs() -> None:
    assert CM_THRESHOLD_POLICY["highly_max"] == -1.0
    assert CM_THRESHOLD_POLICY["minimally_min"] == 0.55
    assert cm_singleresidue_score_class(-1.0001) == "high"
    assert cm_singleresidue_score_class(-1.0) == "high"
    assert cm_singleresidue_score_class(-0.9999) == "neutral"
    assert cm_singleresidue_score_class(0.55) == "neutral"
    assert cm_singleresidue_score_class(0.5501) == "minimally_frustrated"
    assert cm_singleresidue_score_class(0.56) == "minimally_frustrated"
    assert cm_singleresidue_score_class(0.57) == "minimally_frustrated"
    assert cm_singleresidue_score_class(None) is None


def test_cm_frustratometer_settings_enforce_singleresidue_and_20aa_scan() -> None:
    defaults = default_cm_frustratometer_settings()
    assert "singleresidue" in defaults["modes"]
    assert defaults["singleresidue_scan"] is True

    coerced = normalize_cm_frustratometer_settings({
        "modes": ["mutational"],
        "singleresidue_scan": False,
        "electrostatics": False,
        "cutoff": 8.5,
    })
    assert coerced["modes"] == ["singleresidue", "mutational"]
    assert coerced["singleresidue_scan"] is True
    assert coerced["electrostatics"] is False
    assert coerced["cutoff"] == 8.5

    with pytest.raises(FrustratometerAdapterError, match="singleresidue_scan"):
        normalize_cm_frustratometer_settings({"singleresidue_scan": "yes"})

    with pytest.raises(FrustratometerAdapterError):
        normalize_cm_frustratometer_settings("not-an-object")
