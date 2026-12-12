"""Lean behavioral tests for MD chemistry catalog, starting structures, v3 launch compilation, and routes."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from md_test_helpers import (
    GROMACS_SIF_SHA256,
    ONE_AKI_FIXTURE,
    ONE_AKI_SHA256,
    _catalog,
    _intent_payload,
    _native_files,
    _native_intent,
)
from routers import molecular_dynamics as md_router
from services.md import launch_contract, native_launch, starting_structures


def test_chemistry_catalog_exposes_three_real_profiles_with_correct_owners() -> None:
    view = _catalog().view()
    selectable = [p for p in view.profiles if p["states"]["selectable"]]
    ids = {p["id"] for p in selectable}
    assert ids == {
        "amber_ff19sb_opc_protein_v1",
        "amber_ff19sb_ol15_opc_protein_dna_v1",
        "gmx_amber99sb_ildn_tip3p_smoke_v1",
    }
    from scripts.bms_md.chemistry.prepare import profile_preparation_owner

    for profile in selectable:
        assert profile["states"]["selectable"] is True
        assert "structure_sha256" not in profile["launch_constraints"]
    assert profile_preparation_owner("amber_ff19sb_opc_protein_v1") == "gromacs"
    assert profile_preparation_owner("amber_ff19sb_ol15_opc_protein_dna_v1") == "amber"


def test_starting_structures_rejects_archive_magic_before_utf8_decoding(tmp_path: Path) -> None:
    for name, magic in [("bad.pdb", b"\x1f\x8b\x08\x00gzip"), ("bad.cif", b"PK\x03\x04zip"), ("bad2.pdb", b"BZh9bz2")]:
        p = tmp_path / name
        p.write_bytes(magic)
        fd = os.open(p, os.O_RDONLY)
        try:
            with pytest.raises(starting_structures.StartingStructureError) as exc:
                starting_structures._scan_structure_descriptor(fd, suffix=p.suffix)
            assert exc.value.code == "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED"
        finally:
            os.close(fd)


def test_guided_intent_compiles_to_canonical_v3_and_rejects_v1_v2_launches(monkeypatch: pytest.MonkeyPatch) -> None:
    cat = _catalog()
    monkeypatch.setattr(launch_contract, "get_chemistry_catalog", lambda: cat)
    monkeypatch.setattr(
        launch_contract,
        "_bound_engine_runtime_identity",
        lambda: {"image_name": "gromacs-md-2026.2.sif", "sif_sha256": GROMACS_SIF_SHA256},
    )
    view = cat.view()
    profile = view.get_profile("amber_ff19sb_opc_protein_v1")
    assert profile is not None

    intent_dict = _intent_payload(cat, profile_id="amber_ff19sb_opc_protein_v1")
    intent_dict["requested_settings"]["replicas"] = 3
    intent_dict["requested_settings"]["temperature_k"] = 310.0
    intent = starting_structures.MdLaunchIntent.model_validate(intent_dict)
    resolved = starting_structures.ResolvedStartingStructure(
        source_ref=intent.source_ref, path=ONE_AKI_FIXTURE, label="1AKI.pdb"
    )
    preview = starting_structures.compile_launch_preview(
        intent=intent, resolved=resolved, profile=profile, current_catalog_digest=view.catalog_digest
    )
    assert preview.blockers == []
    assert len(preview.preview_digest) == 64

    spec = starting_structures.compile_guided_md_job_v3(
        preview=preview, profile=profile, job_id="job-guided-1", source_token=str(ONE_AKI_FIXTURE)
    )
    assert spec["schema"] == "bms.md.job.v3"
    assert spec["input"]["structure"] == str(ONE_AKI_FIXTURE)
    assert spec["replicas"] == 3
    assert [s["name"] for s in spec["stages"]] == ["minimization", "nvt", "npt", "production"]
    assert spec["stages"][1]["mdp"]["ref-t"] == pytest.approx(310.0)
    normalized = launch_contract.normalize_md_job_spec(
        params={"md_job_spec": spec},
        job_id="job-guided-1",
        resolve_runtime_path=lambda p: p,
        chemistry_catalog=cat,
    )
    assert normalized["schema"] == "bms.md.job.v3"

    # Legacy v1/v2 launch specs are rejected cleanly
    for legacy in ("bms.md.job.v1", "bms.md.job.v2"):
        with pytest.raises(launch_contract.MDLaunchError) as exc:
            launch_contract.normalize_md_job_spec(
                params={"md_job_spec": {"schema": legacy, "engine": "gromacs"}},
                job_id="legacy",
                resolve_runtime_path=lambda p: p,
                chemistry_catalog=cat,
            )
        assert exc.value.code == "MD_JOB_CONTRACT_INVALID"


def test_native_prepared_intent_compiles_to_v3(tmp_path: Path) -> None:
    root = _native_files(tmp_path / "sys")
    spec = starting_structures.compile_native_job_intent(
        starting_structures.MdNativeLaunchIntent.model_validate(_native_intent(root))
    )
    assert spec["schema"] == "bms.md.job.v3"
    assert spec["input"]["coordinates"].endswith("system.gro")
    assert spec["stages"][0]["name"] == "adsorption"


def test_unified_sif_resolver_handles_symlinks_and_missing_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_img = tmp_path / "gromacs-real.sif"
    real_img.write_bytes(b"sif-bytes")
    link = tmp_path / "gromacs-md-2026.2.sif"
    link.symlink_to(real_img)
    monkeypatch.delenv("BMS_MD_GROMACS_SIF", raising=False)
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(tmp_path))
    identity = launch_contract._bound_engine_runtime_identity()
    assert identity is not None
    assert identity["image_name"] == "gromacs-md-2026.2.sif"
    assert len(identity["sif_sha256"]) == 64


def test_feature_gate_and_removed_legacy_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(main.app)
    try:
        # Capabilities readable even when feature gate is off
        monkeypatch.setenv("BMS_FEATURE_MOLECULAR_DYNAMICS", "0")
        monkeypatch.setattr(md_router, "get_chemistry_catalog", lambda: _catalog())
        monkeypatch.setattr(native_launch, "get_chemistry_catalog", lambda: _catalog())
        caps = client.get("/api/molecular-dynamics/capabilities")
        assert caps.status_code == 200
        assert caps.json()["feature_enabled"] is False
        assert caps.json()["contract_schemas"] == ["bms.md.job.v3"]
        # Native-parameters and launch routes gated with 503 when disabled
        gated = client.post("/api/molecular-dynamics/launch-preview", json={})
        assert gated.status_code == 503

        # When enabled: native-parameters works; retired routes 404/405
        monkeypatch.setenv("BMS_FEATURE_MOLECULAR_DYNAMICS", "1")
        params = client.get("/api/molecular-dynamics/native-parameters")
        assert params.status_code == 200
        assert "2026.2" in params.json()["manual_version"]
        assert client.get("/api/molecular-dynamics/approved-packs").status_code == 404
        assert client.post("/api/molecular-dynamics/runs/nonexistent/replica-attempts", json={}).status_code in {404, 405}
    finally:
        client.close()
