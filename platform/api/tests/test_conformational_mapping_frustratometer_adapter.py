from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

import pytest

from services.conformational_mapping.contracts import canonical_sha256, validate_schema
from services.conformational_mapping.frustratometer_adapter import (
    FrustratometerAdapterError,
    FrustratometerRuntimeError,
    PinnedContainer,
    bind_cm_candidate_snapshot_bytes,
    build_cm_frustratometer_source_inspection,
    cm_analysis_runtime_registry_v1,
    derive_producer_authority,
    normalize_cm_structure,
    open_verified_container,
    prepare_cm_candidate,
    read_structure_bytes_nofollow,
    sha256_fd,
)


def _pdb_atom(serial: int, atom: str, residue: str, chain: str, number: int) -> str:
    element = next(character for character in atom if character.isalpha())
    atom_field = atom if len(atom) == 4 else f" {atom:<3}"
    return (
        f"ATOM  {serial:5d} {atom_field} {residue:>3} {chain}{number:4d} "
        f"   {float(serial):8.3f}{float(serial + 1):8.3f}{float(serial + 2):8.3f}"
        f"{1.0:6.2f}{20.0:6.2f}          {element:>2}  \n"
    )


def _pdb() -> bytes:
    lines: list[str] = []
    serial = 1
    for residue, number in (("GLY", 10), ("ALA", 12)):
        for atom in ("N", "CA", "C", "O"):
            lines.append(_pdb_atom(serial, atom, residue, "X", number))
            serial += 1
    return ("".join(lines) + "END\n").encode("ascii")


def _hierarchy_mmcif(*, auth_asym_id: str, label_asym_id: str, entity_id: str) -> bytes:
    return (
        "data_candidate\n#\nloop_\n"
        "_atom_site.auth_asym_id\n"
        "_atom_site.label_asym_id\n"
        "_atom_site.label_entity_id\n"
        f"{auth_asym_id} {label_asym_id} {entity_id}\n#\n"
    ).encode("utf-8")


def _snapshot(source_sha256: str) -> dict:
    snapshot = {
        "schema_name": "cm_complex_snapshot", "schema_version": 1,
        "target_id": "t", "target_order": 0,
        "original_source_path": "inputs/source.pdb",
        "original_source_sha256": source_sha256,
        "normalized_source_sha256": "0" * 64,
        "entities": [{
            "entity_type": "protein", "source_entity_id": "source-protein", "count": 1,
            "ordered_instance_ids": ["protein-1"], "sequence": "GA",
        }],
        "bonds": [],
        "instance_mappings": [{
            "source_entity_id": "source-protein", "source_instance_id": "protein-1",
            "runtime_target_id": "t", "runtime_entity_id": "runtime-1",
            "runtime_instance_id": "runtime-protein-1", "runtime_order": 0,
            "candidate_id": "c", "output_entity_id": "output-protein",
            "output_label_asym_id": "AA", "output_auth_asym_id": "X",
            "output_entity_order": 0,
        }],
        "admission": {"token_count": 2, "atom_count": 8, "token_limit": 100,
                      "conversion_omissions": []},
        "unsupported_fields": [],
    }
    snapshot["normalized_source_sha256"] = canonical_sha256({
        key: value for key, value in snapshot.items() if key != "normalized_source_sha256"
    })
    return snapshot


def test_cm_source_inspection_exposes_source_identity_and_sequence_span_without_generated_chain_authority() -> None:
    inspection = build_cm_frustratometer_source_inspection(_snapshot("0" * 64))
    assert inspection == {
        "source_models": [1],
        "selected_source_model": 1,
        "observed_altlocs": [""],
        "selected_altloc": "",
        "protein_entities": [{
            "entity_instance_id": "protein-1",
            "source_entity_id": "source-protein",
            "label_asym_id": None,
            "auth_asym_id": None,
            "pdb_chain_id": None,
        }],
        "protein_sequence_spans": [{
            "entity_instance_id": "protein-1",
            "source_entity_id": "source-protein",
            "label_asym_id": None,
            "auth_asym_id": None,
            "sequence_start": 1,
            "sequence_end": 2,
        }],
        "mapped_residues": [],
    }


def test_cm_source_inspection_ignores_candidate_local_output_identity_changes() -> None:
    snapshot = _snapshot("0" * 64)
    duplicate = copy.deepcopy(snapshot["instance_mappings"][0])
    duplicate["candidate_id"] = "c-2"
    snapshot["instance_mappings"].append(duplicate)
    snapshot["normalized_source_sha256"] = canonical_sha256({
        key: value for key, value in snapshot.items() if key != "normalized_source_sha256"
    })
    assert len(build_cm_frustratometer_source_inspection(snapshot)["protein_entities"]) == 1

    snapshot["instance_mappings"][1]["output_auth_asym_id"] = "Y"
    snapshot["instance_mappings"][1]["output_label_asym_id"] = "YY"
    snapshot["instance_mappings"][1]["output_entity_id"] = "candidate-two-output"
    snapshot["normalized_source_sha256"] = canonical_sha256({
        key: value for key, value in snapshot.items() if key != "normalized_source_sha256"
    })
    assert len(build_cm_frustratometer_source_inspection(snapshot)["protein_entities"]) == 1


def test_bind_cm_candidate_snapshot_bytes_updates_mmcif_hierarchy() -> None:
    cif = _hierarchy_mmcif(auth_asym_id="X", label_asym_id="LB", entity_id="ENT9")
    bound = bind_cm_candidate_snapshot_bytes(
        _snapshot("0" * 64),
        candidate_id="cand-1",
        source_bytes=cif,
        source_suffix=".cif",
        source_relative_path="targets/a/candidate.cif",
    )
    assert bound["original_source_sha256"] == hashlib.sha256(cif).hexdigest()
    assert bound["instance_mappings"][0]["candidate_id"] == "cand-1"
    assert bound["instance_mappings"][0]["output_label_asym_id"] == "LB"
    assert bound["instance_mappings"][0]["output_entity_id"] == "ENT9"
    authority = derive_producer_authority(
        bound, source_sha256=hashlib.sha256(cif).hexdigest(), target_id="t", candidate_id="cand-1"
    )
    assert authority["entities"][0]["label_asym_id"] == "LB"


def test_prepare_cm_candidate_normalizes_and_seals_artifacts(tmp_path: Path) -> None:
    from services.conformational_mapping.import_snapshot import build_import_snapshot_from_mmcif
    cif_fixture = Path(__file__).parent / "fixtures" / "conformational_mapping" / "real_1ubq" / "1UBQ.protein-only-authoritative.cif"
    source = tmp_path / "source.cif"
    payload = cif_fixture.read_bytes()
    source.write_bytes(payload)
    snapshot = build_import_snapshot_from_mmcif(
        payload, target_id="t", candidate_id="c", original_source_path="inputs/source.cif"
    )
    prepared = prepare_cm_candidate(
        input_path=source,
        candidate_dir=tmp_path / "prepared" / "c",
        target_id="t",
        parent_job_id="parent-job-1",
        candidate_id="c",
        complex_snapshot=snapshot,
        source_relative_path="inputs/source.cif",
    )
    assert prepared["settings"]["singleresidue_scan"] is True
    assert "singleresidue" in prepared["settings"]["modes"]
    assert (tmp_path / "prepared" / prepared["pdb_relative_path"]).is_file()
    smap = json.loads((tmp_path / "prepared" / prepared["structure_map_relative_path"]).read_text())
    validate_schema("cm_structure_map_v1", smap)
    assert len([r for r in smap["rows"] if r["status"] == "mapped"]) == 76


def test_read_structure_bytes_nofollow_rejects_leaf_and_parent_symlinks(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real_file = real_dir / "a.pdb"
    real_file.write_bytes(_pdb())
    leaf_link = real_dir / "link.pdb"
    leaf_link.symlink_to(real_file)
    parent_link = tmp_path / "linked"
    parent_link.symlink_to(real_dir, target_is_directory=True)

    assert read_structure_bytes_nofollow(real_file) == _pdb()
    with pytest.raises(FrustratometerAdapterError, match="symlink|without following"):
        read_structure_bytes_nofollow(leaf_link)
    with pytest.raises(FrustratometerAdapterError, match="symlink|without following"):
        read_structure_bytes_nofollow(parent_link / "a.pdb")


def test_cm_analysis_runtime_registry_and_pinned_container_verify_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    containers = tmp_path / "containers"
    containers.mkdir()
    sif = containers / "pytorch_frustratometer.sif"
    sif.write_bytes(b"pytorch-frustratometer-sif-fixture")
    expected_sha = hashlib.sha256(sif.read_bytes()).hexdigest()
    monkeypatch.delenv("BMS_SELECTED_IMAGE_PYTORCH_FRUSTRATOMETER_SIF", raising=False)
    monkeypatch.delenv("BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF", raising=False)
    monkeypatch.delenv("BMS_RUNTIME_IMAGE_STORE", raising=False)

    reg = cm_analysis_runtime_registry_v1(containers)
    assert reg == {
        "container_name": "pytorch_frustratometer.sif",
        "container_sha256": expected_sha,
    }

    with PinnedContainer(sif, expected_sha) as pin:
        assert pin.sha256 == expected_sha
        assert pin.fd is not None
        assert sha256_fd(pin.fd) == expected_sha

    with pytest.raises(FrustratometerRuntimeError, match="does not match"):
        open_verified_container(sif, "0" * 64)
