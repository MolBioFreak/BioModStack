"""Behavioral tests for CpHMD profiles, multi-runtime catalog probes, static-pH + CpHMD launch compilation, dynamic container plumbing, and CpHMD titration results."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from component_runtime import SourceIdentity
from md_test_helpers import (
    CATALOG_DIR,
    GROMACS_SIF_SHA256,
    ONE_AKI_FIXTURE,
    ONE_AKI_SHA256,
    PREP_SIF_SHA256,
    _catalog,
    _intent_payload,
)
from model_registry import selected_execution_metadata
from scripts.bms_md.native_config import lane_config, lane_count
from services import nextflow
from services.md import chemistry_catalog, launch_contract, lifecycle, native_launch, results, starting_structures
from services.md.chemistry_catalog import (
    CPHMD_FMM_IMAGE,
    CPHMD_FMM_RUNTIME_ID,
    CPHMD_FMM_RUNTIME_VERSION,
    CPHMD_PHBUILDER_IMAGE,
    CPHMD_PHBUILDER_RUNTIME_ID,
    CPHMD_PHBUILDER_RUNTIME_VERSION,
    DEFAULT_GROMACS_IMAGE,
    DEFAULT_GROMACS_RUNTIME_ID,
    DEFAULT_PREPARATION_RUNTIME_ID,
    ChemistryCatalog,
    RuntimeProbeResult,
    probe_deployed_cphmd_fmm_assets,
    probe_deployed_cphmd_phbuilder_assets,
    probe_deployed_preparation_assets,
    resolve_md_engine_image,
)
from test_md_results_and_convergence import _completed_md_report_tree, _record

PHBUILDER_SIF_SHA256 = "1" * 64
FMM_SIF_SHA256 = "2" * 64


def _full_cphmd_catalog() -> ChemistryCatalog:
    return ChemistryCatalog(
        config_dir=CATALOG_DIR,
        probe=lambda: (
            RuntimeProbeResult(
                runtime_id=DEFAULT_GROMACS_RUNTIME_ID,
                runtime_version="2026.2",
                available=True,
                asset_ids=frozenset({"amber19sb.ff", "amber99sb-ildn.ff"}),
                checked_at="2026-12-04T00:00:00Z",
                sif_sha256=GROMACS_SIF_SHA256,
            ),
            RuntimeProbeResult(
                runtime_id=DEFAULT_PREPARATION_RUNTIME_ID,
                runtime_version="2",
                available=True,
                asset_ids=frozenset({
                    "amber/ff19SB",
                    "amber/OL15",
                    "water/opc",
                    "ions/opc-monovalent-pinned",
                    "static_ph_propka",
                }),
                checked_at="2026-12-04T00:00:00Z",
                sif_sha256=PREP_SIF_SHA256,
            ),
            RuntimeProbeResult(
                runtime_id=CPHMD_PHBUILDER_RUNTIME_ID,
                runtime_version=CPHMD_PHBUILDER_RUNTIME_VERSION,
                available=True,
                asset_ids=frozenset({"charmm36-mar2019-cphmd.ff", "amber14sb_mod.ff", "phbuilder"}),
                checked_at="2026-12-04T00:00:00Z",
                sif_sha256=PHBUILDER_SIF_SHA256,
            ),
            RuntimeProbeResult(
                runtime_id=CPHMD_FMM_RUNTIME_ID,
                runtime_version=CPHMD_FMM_RUNTIME_VERSION,
                available=True,
                asset_ids=frozenset({"charmm36m-lambdadyn.ff", "amber99sb-star-ildn-lambdadyn.ff", "plumed"}),
                checked_at="2026-12-04T00:00:00Z",
                sif_sha256=FMM_SIF_SHA256,
            ),
        ),
    )


def test_cphmd_profiles_gate_selectability_on_runtime_asset_probes() -> None:
    # Without CpHMD SIF probes: 3 standard profiles selectable, 4 CpHMD profiles non-selectable candidates.
    default_view = _catalog().view()
    default_selectable = {p["id"] for p in default_view.profiles if p["states"]["selectable"]}
    assert default_selectable == {
        "amber_ff19sb_opc_protein_v1",
        "amber_ff19sb_ol15_opc_protein_dna_v1",
        "gmx_amber99sb_ildn_tip3p_smoke_v1",
    }
    cphmd_ids = {
        "cphmd_phbuilder_charmm36m_tip3p_v1",
        "cphmd_phbuilder_amber14sb_tip3p_v1",
        "cphmd_fmm_charmm36m_tip3p_v1",
        "cphmd_fmm_amber99sb_ildn_tip3p_v1",
    }
    assert cphmd_ids.issubset({p["id"] for p in default_view.profiles})
    for cid in cphmd_ids:
        profile = default_view.get_profile(cid)
        assert profile is not None
        assert profile["states"]["selectable"] is False
        assert profile["inventory_class"] == "candidate"

    # With CpHMD probes available: all 4 CpHMD profiles become selectable with canonical scope and constraints.
    full_view = _full_cphmd_catalog().view()
    for cid in cphmd_ids:
        profile = full_view.get_profile(cid)
        assert profile is not None
        assert profile["states"]["selectable"] is True
        assert profile["inventory_class"] == "selectable"
        assert profile["scientific_validation"]["scope"]["launch_scope"] == "constant_ph_protein"
        assert profile["launch_constraints"]["box_type"] == "cubic"
        assert profile["launch_constraints"]["padding_nm"] >= 1.5

    # Missing phbuilder asset blocks phbuilder profiles while keeping FMM profiles selectable.
    partial_cat = ChemistryCatalog(
        config_dir=CATALOG_DIR,
        probe=lambda: (
            RuntimeProbeResult(
                runtime_id=CPHMD_PHBUILDER_RUNTIME_ID,
                runtime_version=CPHMD_PHBUILDER_RUNTIME_VERSION,
                available=True,
                asset_ids=frozenset({"charmm36-mar2019-cphmd.ff", "amber14sb_mod.ff"}),
                checked_at="2026-12-04T00:00:00Z",
                sif_sha256=PHBUILDER_SIF_SHA256,
            ),
            RuntimeProbeResult(
                runtime_id=CPHMD_FMM_RUNTIME_ID,
                runtime_version=CPHMD_FMM_RUNTIME_VERSION,
                available=True,
                asset_ids=frozenset({"charmm36m-lambdadyn.ff", "amber99sb-star-ildn-lambdadyn.ff", "plumed"}),
                checked_at="2026-12-04T00:00:00Z",
                sif_sha256=FMM_SIF_SHA256,
            ),
        ),
    )
    partial_view = partial_cat.view()
    assert partial_view.get_profile("cphmd_phbuilder_charmm36m_tip3p_v1")["states"]["selectable"] is False
    assert partial_view.get_profile("cphmd_fmm_charmm36m_tip3p_v1")["states"]["selectable"] is True


def test_multi_runtime_probes_static_ph_propka_and_image_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    phb_sif = tmp_path / CPHMD_PHBUILDER_IMAGE
    fmm_sif = tmp_path / CPHMD_FMM_IMAGE
    gmx_sif = tmp_path / DEFAULT_GROMACS_IMAGE
    prep_sif = tmp_path / "md-preparation-v2.sif"
    for p, content in [
        (phb_sif, b"phbuilder-sif"),
        (fmm_sif, b"fmm-sif"),
        (gmx_sif, b"gmx-sif"),
        (prep_sif, b"prep-sif"),
    ]:
        p.write_bytes(content)

    for key in (
        "BMS_MD_GROMACS_SIF",
        "BMS_MD_CPHMD_PHBUILDER_SIF",
        "BMS_MD_CPHMD_FMM_SIF",
        "BMS_SELECTED_IMAGE_GROMACS_MD_2026_2_SIF",
        "BMS_SELECTED_IMAGE_GROMACS_CONSTANTPH_PHBUILDER_SIF",
        "BMS_SELECTED_IMAGE_GROMACS_FMM_CONSTANTPH_SIF",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(tmp_path))

    assert resolve_md_engine_image(DEFAULT_GROMACS_RUNTIME_ID) == gmx_sif
    assert resolve_md_engine_image(DEFAULT_GROMACS_IMAGE) == gmx_sif
    assert resolve_md_engine_image(CPHMD_PHBUILDER_RUNTIME_ID) == phb_sif
    assert resolve_md_engine_image(CPHMD_PHBUILDER_IMAGE) == phb_sif
    assert resolve_md_engine_image(CPHMD_FMM_RUNTIME_ID) == fmm_sif
    assert resolve_md_engine_image(CPHMD_FMM_IMAGE) == fmm_sif

    # BMS_MD_GROMACS_SIF overrides default GROMACS without hijacking CpHMD runtimes.
    alt_gmx = tmp_path / "alt-gromacs.sif"
    alt_gmx.write_bytes(b"alt")
    monkeypatch.setenv("BMS_MD_GROMACS_SIF", str(alt_gmx))
    assert resolve_md_engine_image(DEFAULT_GROMACS_RUNTIME_ID) == alt_gmx
    assert resolve_md_engine_image(CPHMD_PHBUILDER_RUNTIME_ID) == phb_sif

    # BMS_SELECTED_IMAGE_* overrides the specific CpHMD image.
    staged_fmm = tmp_path / "staged-fmm.sif"
    staged_fmm.write_bytes(b"staged-fmm")
    monkeypatch.setenv("BMS_SELECTED_IMAGE_GROMACS_FMM_CONSTANTPH_SIF", str(staged_fmm))
    assert resolve_md_engine_image(CPHMD_FMM_RUNTIME_ID) == staged_fmm

    # Probe phbuilder assets
    phb_res = probe_deployed_cphmd_phbuilder_assets(
        image_path=phb_sif,
        runner=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="charmm36-mar2019-cphmd.ff\namber14sb_mod.ff\nphbuilder\n", stderr=""
        ),
    )
    assert phb_res.available is True
    assert phb_res.runtime_version == CPHMD_PHBUILDER_RUNTIME_VERSION
    assert {"charmm36-mar2019-cphmd.ff", "amber14sb_mod.ff", "phbuilder"} <= phb_res.asset_ids

    # Probe FMM assets
    fmm_res = probe_deployed_cphmd_fmm_assets(
        image_path=fmm_sif,
        runner=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="charmm36m-lambdadyn.ff\namber99sb-star-ildn-lambdadyn.ff\nplumed\n", stderr=""
        ),
    )
    assert fmm_res.available is True
    assert fmm_res.runtime_version == CPHMD_FMM_RUNTIME_VERSION
    assert {"charmm36m-lambdadyn.ff", "amber99sb-star-ildn-lambdadyn.ff", "plumed"} <= fmm_res.asset_ids

    # Probe preparation assets emits static_ph_propka when propka/pdb2pqr are present
    prep_res = probe_deployed_preparation_assets(
        image_path=prep_sif,
        runner=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="amber/ff19SB\namber/OL15\nwater/opc\nions/opc-monovalent-pinned\nstatic_ph_propka\n", stderr=""
        ),
    )
    assert prep_res.available is True
    assert "static_ph_propka" in prep_res.asset_ids
    assert "amber/ff19SB" in prep_res.asset_ids

    # probe_deployed_md_assets includes all 4 runtimes
    monkeypatch.setattr(chemistry_catalog, "probe_deployed_gromacs_assets", lambda: RuntimeProbeResult(DEFAULT_GROMACS_RUNTIME_ID, "2026.2", False, frozenset(), "2026-12-04T00:00:00Z"))
    monkeypatch.setattr(chemistry_catalog, "probe_deployed_preparation_assets", lambda: prep_res)
    monkeypatch.setattr(chemistry_catalog, "probe_deployed_cphmd_phbuilder_assets", lambda: phb_res)
    monkeypatch.setattr(chemistry_catalog, "probe_deployed_cphmd_fmm_assets", lambda: fmm_res)
    all_probes = chemistry_catalog.probe_deployed_md_assets()
    assert [p.runtime_id for p in all_probes] == [
        DEFAULT_GROMACS_RUNTIME_ID,
        DEFAULT_PREPARATION_RUNTIME_ID,
        CPHMD_PHBUILDER_RUNTIME_ID,
        CPHMD_FMM_RUNTIME_ID,
    ]


def test_starting_structure_admission_allows_constant_ph_protein() -> None:
    view = _full_cphmd_catalog().view()
    resolved = starting_structures.ResolvedStartingStructure(
        source_ref=starting_structures.StartingStructureSourceRef(kind="managed_fixture", id="1aki-admitted-v1"),
        path=ONE_AKI_FIXTURE,
        label="1AKI.pdb",
    )
    for profile_id in (
        "cphmd_phbuilder_charmm36m_tip3p_v1",
        "cphmd_phbuilder_amber14sb_tip3p_v1",
        "cphmd_fmm_charmm36m_tip3p_v1",
        "cphmd_fmm_amber99sb_ildn_tip3p_v1",
    ):
        profile = view.get_profile(profile_id)
        inspection = starting_structures.inspect_resolved_structure(
            resolved, chemistry_profile_id=profile_id, profile=profile
        )
        assert inspection.admission.state == "admitted"
        assert inspection.admission.profile_id == profile_id


def test_guided_v1_static_ph_for_regular_amber_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    cat = _full_cphmd_catalog()
    view = cat.view()
    for profile_id, expected_box in (
        ("amber_ff19sb_opc_protein_v1", "dodecahedron"),
        ("amber_ff19sb_ol15_opc_protein_dna_v1", "octahedron"),
    ):
        profile = view.get_profile(profile_id)
        assert profile is not None
        intent_dict = _intent_payload(cat, profile_id=profile_id)
        intent_dict["requested_settings"]["ph"] = 5.5
        intent = starting_structures.MdLaunchIntent.model_validate(intent_dict)
        resolved = starting_structures.ResolvedStartingStructure(
            source_ref=intent.source_ref, path=ONE_AKI_FIXTURE, label="1AKI.pdb"
        )
        preview = starting_structures.compile_launch_preview(
            intent=intent, resolved=resolved, profile=profile, current_catalog_digest=view.catalog_digest
        )
        assert preview.blockers == []
        assert preview.effective_request.preparation.ph == pytest.approx(5.5)
        assert preview.effective_request.preparation.protonation_method == "propka"
        assert preview.effective_request.preparation.box_type == expected_box

        spec = starting_structures.compile_guided_md_job_v3(
            preview=preview, profile=profile, job_id="job-static-ph", source_token=str(ONE_AKI_FIXTURE)
        )
        assert spec["preparation"]["ph"] == pytest.approx(5.5)
        assert spec["preparation"]["protonation_method"] == "propka"
        normalized = launch_contract.normalize_md_job_spec(
            params={"md_job_spec": spec},
            job_id="job-static-ph",
            resolve_runtime_path=lambda p: p,
            chemistry_catalog=cat,
        )
        assert normalized["preparation"]["ph"] == pytest.approx(5.5)
        assert normalized["preparation"]["protonation_method"] == "propka"

    # Multi-pH ladder on non-CpHMD profile is rejected.
    bad_intent = _intent_payload(cat, profile_id="amber_ff19sb_opc_protein_v1")
    bad_intent["requested_settings"]["ph_values"] = [4.0, 7.0]
    with pytest.raises(starting_structures.StartingStructureError) as exc:
        starting_structures.normalize_typed_launch_settings(
            intent=starting_structures.MdLaunchIntent.model_validate(bad_intent),
            profile=view.get_profile("amber_ff19sb_opc_protein_v1"),
            current_catalog_digest=view.catalog_digest,
        )
    assert exc.value.code == "MD_SETTING_UNSUPPORTED_BY_PROFILE"


def test_guided_v1_cphmd_phbuilder_and_fmm_single_and_titration_windows() -> None:
    cat = _full_cphmd_catalog()
    view = cat.view()
    resolved = starting_structures.ResolvedStartingStructure(
        source_ref=starting_structures.StartingStructureSourceRef(kind="managed_fixture", id="1aki-admitted-v1"),
        path=ONE_AKI_FIXTURE,
        label="1AKI.pdb",
    )

    # 1. phbuilder PME with multi-pH ladder + titratable_groups + automatic padding floor to 1.5 nm
    phb_id = "cphmd_phbuilder_charmm36m_tip3p_v1"
    phb_profile = view.get_profile(phb_id)
    assert phb_profile is not None
    phb_intent_dict = _intent_payload(cat, profile_id=phb_id)
    phb_intent_dict["requested_settings"].update({
        "replicas": 2,
        "padding_nm": 1.0,
        "ph": 7.0,
        "ph_values": [4.0, 5.5, 7.0],
        "titratable_groups": ["ASP", "GLU", "HIS"],
    })
    phb_preview = starting_structures.compile_launch_preview(
        intent=starting_structures.MdLaunchIntent.model_validate(phb_intent_dict),
        resolved=resolved,
        profile=phb_profile,
        current_catalog_digest=view.catalog_digest,
    )
    assert phb_preview.blockers == []
    assert any(w.code == "MD_CPHMD_PADDING_RAISED" for w in phb_preview.warnings)
    phb_spec = starting_structures.compile_guided_md_job_v3(
        preview=phb_preview, profile=phb_profile, job_id="job-cphmd-phb", source_token=str(ONE_AKI_FIXTURE)
    )
    assert phb_spec["preparation"]["box_type"] == "cubic"
    assert phb_spec["preparation"]["padding_nm"] == pytest.approx(1.5)
    assert phb_spec["preparation"]["ph"] == pytest.approx(7.0)
    assert phb_spec["preparation"]["protonation_method"] == "cphmd"
    assert phb_spec["preparation"]["constant_ph"]["backend"] == "phbuilder"
    assert phb_spec["preparation"]["constant_ph"]["titratable_groups"] == ["ASP", "GLU", "HIS"]
    assert [s["name"] for s in phb_spec["stages"]] == ["em", "nvt", "npt", "production"]
    assert phb_spec["stages"][3]["mdp"]["coulombtype"] == "PME"
    assert phb_spec["stages"][3]["mdp"]["lambda-dynamics-simulation-ph"] == pytest.approx(7.0)
    assert [w["id"] for w in phb_spec["windows"]] == ["ph_4", "ph_5.5", "ph_7"]
    assert phb_spec["windows"][1]["ph"] == pytest.approx(5.5)
    assert phb_spec["windows"][1]["mdp"]["production"]["lambda-dynamics-simulation-ph"] == pytest.approx(5.5)
    phb_norm = launch_contract.normalize_md_job_spec(
        params={"md_job_spec": phb_spec},
        job_id="job-cphmd-phb",
        resolve_runtime_path=lambda p: p,
        chemistry_catalog=cat,
    )
    assert lane_count(phb_norm) == 6
    lane_mid = lane_config(phb_norm, 2)
    assert lane_mid["window_id"] == "ph_5.5"
    assert lane_mid["stages"][-1]["mdp"]["lambda-dynamics-simulation-ph"] == pytest.approx(5.5)

    # 2. FMM + PLUMED with multi-pH ladder
    fmm_id = "cphmd_fmm_amber99sb_ildn_tip3p_v1"
    fmm_profile = view.get_profile(fmm_id)
    assert fmm_profile is not None
    fmm_intent_dict = _intent_payload(cat, profile_id=fmm_id)
    fmm_intent_dict["requested_settings"].update({
        "replicas": 1,
        "padding_nm": 1.6,
        "ph": 6.0,
        "ph_values": [4.5, 6.0, 8.5],
        "titratable_groups": ["ASP", "GLU", "HIS"],
    })
    fmm_preview = starting_structures.compile_launch_preview(
        intent=starting_structures.MdLaunchIntent.model_validate(fmm_intent_dict),
        resolved=resolved,
        profile=fmm_profile,
        current_catalog_digest=view.catalog_digest,
    )
    assert fmm_preview.blockers == []
    assert fmm_preview.warnings == []
    fmm_spec = starting_structures.compile_guided_md_job_v3(
        preview=fmm_preview, profile=fmm_profile, job_id="job-cphmd-fmm", source_token=str(ONE_AKI_FIXTURE)
    )
    assert fmm_spec["preparation"]["box_type"] == "cubic"
    assert fmm_spec["preparation"]["padding_nm"] == pytest.approx(1.6)
    assert fmm_spec["preparation"]["protonation_method"] == "cphmd"
    assert fmm_spec["preparation"]["constant_ph"]["backend"] == "fmm"
    assert [s["name"] for s in fmm_spec["stages"]] == ["em", "equil_lambda", "equil_structure", "production"]
    prod_mdp = fmm_spec["stages"][-1]["mdp"]
    assert prod_mdp["coulombtype"] == "FMM"
    assert prod_mdp["fmm-override-tree-depth"] == 3
    assert prod_mdp["fmm-override-multipole-order"] == 8
    assert prod_mdp["constantph-enable"] == "yes"
    assert prod_mdp["lambda-updater-enable"] == "yes"
    assert prod_mdp["constantph-mode"] == "dynamics"
    assert prod_mdp["constantph-ph-mode"] == "fixed"
    assert prod_mdp["constantph-fixed-ph"] == pytest.approx(6.0)
    assert prod_mdp["constantph-output-lambda-as-protonation"] == "yes"
    assert prod_mdp["pcoupl"] == "no"
    assert prod_mdp["constantph-online-well-position-adjustment"] == "yes"
    assert prod_mdp["constantph-online-barrier-height-adjustment"] == "yes"
    assert fmm_spec["stages"][1]["mdp"]["constantph-bias-initial-barrier"] == pytest.approx(1.0)
    assert fmm_spec["stages"][2]["mdp"]["pcoupl"] == "no"
    assert fmm_spec["stages"][2]["mdp"]["constantph-bias-initial-barrier"] == pytest.approx(6.0)
    assert [w["id"] for w in fmm_spec["windows"]] == ["ph_4.5", "ph_6", "ph_8.5"]
    assert fmm_spec["windows"][2]["mdp"]["production"]["constantph-fixed-ph"] == pytest.approx(8.5)
    fmm_norm = launch_contract.normalize_md_job_spec(
        params={"md_job_spec": fmm_spec},
        job_id="job-cphmd-fmm",
        resolve_runtime_path=lambda p: p,
        chemistry_catalog=cat,
    )
    assert lane_count(fmm_norm) == 3


def test_guided_v2_native_intent_supports_ph_titration_and_plumed() -> None:
    cat = _full_cphmd_catalog()
    view = cat.view()
    fmm_profile = view.get_profile("cphmd_fmm_charmm36m_tip3p_v1")
    assert fmm_profile is not None
    v2_intent = starting_structures.MdNativeLaunchIntent.model_validate({
        "schema_version": "bms.md.launch-intent.v2",
        "name": "Native FMM CpHMD",
        "input": {
            "kind": "guided",
            "source_ref": {"kind": "managed_fixture", "id": "1aki-admitted-v1"},
            "expected_source_sha256": ONE_AKI_SHA256,
            "chemistry_profile_id": fmm_profile["id"],
            "chemistry_profile_sha256": fmm_profile["profile_sha256"],
            "catalog_digest": view.catalog_digest,
            "ph": 5.0,
            "ph_values": [4.0, 5.0, 6.0],
            "titratable_groups": ["ASP", "GLU"],
        },
        "replicas": 1,
        "stages": [
            {
                "name": "production",
                "mdp": {"integrator": "md", "nsteps": 1000, "coulombtype": "FMM", "constantph-fixed-ph": 5.0},
                "plumed": "DISTANCE ATOMS=1,2 LABEL=d1\nPRINT ARG=d1 FILE=COLVAR",
            }
        ],
    })
    compiled = starting_structures.compile_native_job_intent(
        v2_intent, profile=fmm_profile, source_token=str(ONE_AKI_FIXTURE)
    )
    assert compiled["preparation"]["box_type"] == "cubic"
    assert compiled["preparation"]["padding_nm"] == pytest.approx(1.5)
    assert compiled["preparation"]["protonation_method"] == "cphmd"
    assert compiled["preparation"]["constant_ph"]["backend"] == "fmm"
    assert compiled["stages"][0]["plumed"].startswith("DISTANCE")
    assert [w["id"] for w in compiled["windows"]] == ["ph_4", "ph_5", "ph_6"]
    normalized = launch_contract.normalize_md_job_spec(
        params={"md_job_spec": compiled},
        job_id="job-v2-fmm",
        resolve_runtime_path=lambda p: p,
        chemistry_catalog=cat,
    )
    assert normalized["schema"] == "bms.md.job.v3"


def test_materialize_and_dynamic_container_plumbing_local_and_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Create distinct dummy SIFs to verify dynamic runtime sha256 + image_name binding
    container_dir = tmp_path / "containers"
    container_dir.mkdir()
    gmx_sif = container_dir / DEFAULT_GROMACS_IMAGE
    phb_sif = container_dir / CPHMD_PHBUILDER_IMAGE
    fmm_sif = container_dir / CPHMD_FMM_IMAGE
    gmx_sif.write_bytes(b"standard-gromacs-2026")
    phb_sif.write_bytes(b"cphmd-phbuilder-runtime")
    fmm_sif.write_bytes(b"cphmd-fmm-runtime")

    for key in (
        "BMS_MD_GROMACS_SIF",
        "BMS_MD_CPHMD_PHBUILDER_SIF",
        "BMS_MD_CPHMD_FMM_SIF",
        "BMS_SELECTED_IMAGE_GROMACS_MD_2026_2_SIF",
        "BMS_SELECTED_IMAGE_GROMACS_CONSTANTPH_PHBUILDER_SIF",
        "BMS_SELECTED_IMAGE_GROMACS_FMM_CONSTANTPH_SIF",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(container_dir))
    chemistry_catalog._clear_sif_digest_memo_for_tests()

    cat = _full_cphmd_catalog()
    view = cat.view()
    resolved = starting_structures.ResolvedStartingStructure(
        source_ref=starting_structures.StartingStructureSourceRef(kind="managed_fixture", id="1aki-admitted-v1"),
        path=ONE_AKI_FIXTURE,
        label="1AKI.pdb",
    )

    # 1. Materialize CpHMD FMM job -> binds gromacs-fmm-constantph.sif dynamically
    fmm_profile = view.get_profile("cphmd_fmm_charmm36m_tip3p_v1")
    fmm_intent = starting_structures.MdLaunchIntent.model_validate(_intent_payload(cat, profile_id="cphmd_fmm_charmm36m_tip3p_v1"))
    fmm_preview = starting_structures.compile_launch_preview(
        intent=fmm_intent, resolved=resolved, profile=fmm_profile, current_catalog_digest=view.catalog_digest
    )
    fmm_spec = starting_structures.compile_guided_md_job_v3(
        preview=fmm_preview, profile=fmm_profile, job_id="job-mat-fmm", source_token=str(ONE_AKI_FIXTURE)
    )
    mat_fmm = launch_contract.materialize_md_job_spec(
        params={"md_job_spec": fmm_spec},
        job_id="job-mat-fmm",
        output_dir=tmp_path / "out_fmm",
        resolve_runtime_path=lambda p: p,
        chemistry_catalog=cat,
    )
    assert mat_fmm["md_job_spec"]["engine_runtime"]["image_name"] == CPHMD_FMM_IMAGE
    assert mat_fmm["md_job_spec"]["engine_runtime"]["sif_sha256"] == hashlib.sha256(b"cphmd-fmm-runtime").hexdigest()

    # AmberTools preparation profile still binds standard GROMACS engine image
    amber_identity = launch_contract._bound_engine_runtime_identity(view.get_profile("amber_ff19sb_ol15_opc_protein_dna_v1"))
    assert amber_identity is not None
    assert amber_identity["image_name"] == DEFAULT_GROMACS_IMAGE

    # 2. native_components.py remote/Colab asset staging selects dynamic CpHMD SIF & static-pH prep container
    fmm_meta = selected_execution_metadata(
        "molecular_dynamics",
        "simulate",
        {"md_config": mat_fmm["md_job_spec"]},
        "workflows/experimental/molecular_dynamics/orchestrator.nf",
    )
    fmm_images = {row.relative_path for row in fmm_meta.dependencies if row.kind == "image"}
    assert fmm_images == {CPHMD_FMM_IMAGE, "md-analysis-1.0.0.sif"}
    assert not any(row.relative_path == "md-preparation/env-v2-explicit.txt" for row in fmm_meta.dependencies)

    static_ph_cfg = {
        "schema": "bms.md.job.v3",
        "engine": "gromacs",
        "replicas": 1,
        "input": {"structure": str(ONE_AKI_FIXTURE)},
        "chemistry": {"profile_id": "amber_ff19sb_opc_protein_v1"},
        "preparation": {"box_type": "dodecahedron", "padding_nm": 1.0, "salt_molar": 0.15, "neutralize": True, "ph": 5.5, "protonation_method": "propka"},
    }
    static_ph_meta = selected_execution_metadata(
        "molecular_dynamics",
        "simulate",
        {"md_config": static_ph_cfg},
        "workflows/experimental/molecular_dynamics/orchestrator.nf",
    )
    static_ph_images = {row.relative_path for row in static_ph_meta.dependencies if row.kind == "image"}
    assert static_ph_images == {DEFAULT_GROMACS_IMAGE, "md-preparation-v2.sif", "md-analysis-1.0.0.sif"}
    assert any(row.relative_path == "md-preparation/env-v2-explicit.txt" for row in static_ph_meta.dependencies)

    no_ph_cfg = {**static_ph_cfg, "preparation": {"box_type": "dodecahedron", "padding_nm": 1.0, "salt_molar": 0.15, "neutralize": True}}
    no_ph_meta = selected_execution_metadata(
        "molecular_dynamics",
        "simulate",
        {"md_config": no_ph_cfg},
        "workflows/experimental/molecular_dynamics/orchestrator.nf",
    )
    assert {row.relative_path for row in no_ph_meta.dependencies if row.kind == "image"} == {
        DEFAULT_GROMACS_IMAGE,
        "md-analysis-1.0.0.sif",
    }

    # 3. nextflow.py invocation wiring for simulate & replica
    import model_registry
    monkeypatch.setattr(model_registry, "molecular_dynamics_feature_enabled", lambda: True)
    inv_fmm = nextflow.compile_nextflow_invocation(
        "molecular_dynamics",
        "simulate",
        dict(mat_fmm),
        str(tmp_path / "run_fmm"),
        job_id="job-mat-fmm",
        source_identity=SourceIdentity("a" * 40, "b" * 40),
        execution_context=nextflow.NativeCompilerExecutionContext(gpu_id=0, gpu_ids=(0,), anarcii_execution_mode="cpu"),
    )
    assert inv_fmm.execution_plan is not None
    assert inv_fmm.execution_plan.complete
    assert "--md_gromacs_container" in inv_fmm.command
    assert str(fmm_sif) in inv_fmm.command
    assert "--md_preparation_owner" in inv_fmm.command
    assert "cphmd_fmm" in inv_fmm.command
    assert "--md_preparation_needs_container" in inv_fmm.command

    inv_static_ph = nextflow.compile_nextflow_invocation(
        "molecular_dynamics",
        "simulate",
        {"md_job_spec": static_ph_cfg, "md_job_config": str(mat_fmm["md_job_config"])},
        str(tmp_path / "run_static_ph"),
        job_id="job-static-ph",
        source_identity=SourceIdentity("a" * 40, "b" * 40),
        execution_context=nextflow.NativeCompilerExecutionContext(gpu_id=0, gpu_ids=(0,), anarcii_execution_mode="cpu"),
    )
    cmd_pairs = dict(zip(inv_static_ph.command, inv_static_ph.command[1:]))
    assert cmd_pairs.get("--md_preparation_owner") == "gromacs"
    assert cmd_pairs.get("--md_preparation_needs_container") == "true"
    assert "--md_preparation_runtime_lock" in inv_static_ph.command

    inv_replica = nextflow.compile_nextflow_invocation(
        "molecular_dynamics",
        "replica",
        {"md_job_spec": mat_fmm["md_job_spec"], "md_job_config": str(mat_fmm["md_job_config"]), "md_replica_index": 0},
        str(tmp_path / "run_fmm_rep0"),
        job_id="job-mat-fmm-r0",
        source_identity=SourceIdentity("a" * 40, "b" * 40),
        execution_context=nextflow.NativeCompilerExecutionContext(gpu_id=0, gpu_ids=(0,), anarcii_execution_mode="cpu"),
    )
    rep_pairs = dict(zip(inv_replica.command, inv_replica.command[1:]))
    assert rep_pairs.get("--md_gromacs_container") == str(fmm_sif)

    # 4. spawn_replicas propagates md_gromacs_container + per-window pH for local & remote BMS_SELECTED_IMAGE_*
    from scripts.bms_md import spawn_replicas as sr
    monkeypatch.setenv("BMS_SELECTED_IMAGE_GROMACS_CONSTANTPH_PHBUILDER_SIF", str(phb_sif))
    resolved_child_img = sr._resolve_engine_container_path({
        "engine_runtime": {"image_name": CPHMD_PHBUILDER_IMAGE, "sif_sha256": PHBUILDER_SIF_SHA256}
    })
    assert resolved_child_img == str(phb_sif)

    phb_profile = view.get_profile("cphmd_phbuilder_charmm36m_tip3p_v1")
    phb_intent_dict = _intent_payload(cat, profile_id="cphmd_phbuilder_charmm36m_tip3p_v1")
    phb_intent_dict["requested_settings"].update({"replicas": 1, "ph_values": [4.5, 7.0]})
    phb_intent = starting_structures.MdLaunchIntent.model_validate(phb_intent_dict)
    phb_preview = starting_structures.compile_launch_preview(
        intent=phb_intent, resolved=resolved, profile=phb_profile, current_catalog_digest=view.catalog_digest
    )
    phb_spec = starting_structures.compile_guided_md_job_v3(
        preview=phb_preview, profile=phb_profile, job_id="job-mat-phb", source_token=str(ONE_AKI_FIXTURE)
    )
    mat_phb = launch_contract.materialize_md_job_spec(
        params={"md_job_spec": phb_spec},
        job_id="job-mat-phb",
        output_dir=tmp_path / "out_phb",
        resolve_runtime_path=lambda p: p,
        chemistry_catalog=cat,
    )
    assert mat_phb["md_job_spec"]["engine_runtime"]["image_name"] == CPHMD_PHBUILDER_IMAGE
    spawn_dir = tmp_path / "spawn_phb"
    spawn_dir.mkdir()
    norm_cfg = spawn_dir / "normalized_config.json"
    norm_cfg.write_text(json.dumps(mat_phb["md_job_spec"]), encoding="utf-8")
    meta_path = spawn_dir / "md_metadata.json"
    meta_path.write_text(json.dumps({"engine": "gromacs", "replicas": 1, "schema": "bms.md.job.v3"}), encoding="utf-8")
    prep_bundle = spawn_dir / "preparation_bundle"
    prep_bundle.mkdir()
    posted: list[dict[str, Any]] = []

    def _fake_post(url: str, json: dict[str, Any], timeout: int = 30):
        posted.append(json)
        return SimpleNamespace(ok=True, status_code=200, text="", json=lambda: {"id": f"child-{len(posted)}", "name": json["name"], "status": "queued"})

    monkeypatch.setattr(sr, "component_runtime_enabled", lambda: False)
    monkeypatch.setattr(sr.requests, "post", _fake_post)
    spawned = sr.spawn_replicas(
        parent_job_id="job-mat-phb",
        parent_name="CpHMD Titration",
        normalized_config=norm_cfg,
        metadata_path=meta_path,
        preparation_bundle=prep_bundle,
        api_url="http://localhost:8000",
    )
    assert spawned["replica_count"] == 2
    assert [p["params"]["md_gromacs_container"] for p in posted] == [str(phb_sif), str(phb_sif)]
    lane0 = json.loads((spawn_dir / "lanes" / "replica_0.json").read_text(encoding="utf-8"))
    lane1 = json.loads((spawn_dir / "lanes" / "replica_1.json").read_text(encoding="utf-8"))
    assert lane0["preparation"]["ph"] == 4.5
    assert lane0["preparation"]["constant_ph"]["ph"] == 4.5
    assert lane1["preparation"]["ph"] == 7.0
    assert lane1["preparation"]["constant_ph"]["ph"] == 7.0

    # 5. prepare.nf and nextflow.config contain static-pH + dynamic container hooks
    repo_root = Path(__file__).resolve().parents[3]
    prepare_nf = (repo_root / "modules/experimental/molecular_dynamics/prepare.nf").read_text(encoding="utf-8")
    assert "build_static_protonation_bundle" in prepare_nf
    assert "ph=ph_value" in prepare_nf
    nf_cfg = (repo_root / "nextflow.config").read_text(encoding="utf-8")
    assert "md_preparation_needs_container = false" in nf_cfg
    assert "params.md_preparation_needs_container" in nf_cfg
    assert "BMS_SELECTED_IMAGE_GROMACS_CONSTANTPH_PHBUILDER_SIF" in nf_cfg
    assert "BMS_SELECTED_IMAGE_GROMACS_FMM_CONSTANTPH_SIF" in nf_cfg


def test_results_exposes_verified_cphmd_titration_and_replica_constant_ph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_job, manifest_path, report_path, _sidecar = _completed_md_report_tree(tmp_path, monkeypatch)
    job = cast(results.MDJobRecord, raw_job)
    analysis_dir = report_path.parent

    # Add per-replica constant_ph to report and re-sign analysis_identity_sha256 + sidecar
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["constant_ph"] = {
        "schema": "bms.md.cphmd-analysis.v1",
        "backend": "fmm",
        "ph": 7.0,
        "cutoff_deprotonated": 0.2,
        "cutoff_protonated": 0.8,
        "discard_fraction": 0.1,
        "sites": [{
            "site_index": 0, "label": "A:ASP:18", "resname": "ASP", "resid": 18, "chain": "A",
            "sample_count": 100, "protonated_count": 5, "deprotonated_count": 90, "unphysical_count": 5,
            "protonated_fraction": 0.0526, "deprotonated_fraction": 0.9474, "unphysical_fraction": 0.05,
            "transition_count": 4, "mean_lambda": 0.92, "block_sem": 0.01,
            "tautomer_hse_fraction": None, "tautomer_hsd_fraction": None,
            "points": [{"time_ps": 0.0, "lambda_p": 0.95}],
        }],
    }
    scientific = {k: v for k, v in report.items() if k not in {"created_at", "analysis_identity_sha256"}}
    report["analysis_identity_sha256"] = hashlib.sha256(
        json.dumps(scientific, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    report_path.write_text(json.dumps(report), encoding="utf-8")
    sidecar_path = analysis_dir / "md_analysis_replica_0.artifacts.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar["analysis_identity_sha256"] = report["analysis_identity_sha256"]
    sidecar["artifacts"]["analysis_report"] = _record(report_path, analysis_dir, semantic_role="md_analysis_report")
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")

    # Write cphmd_titration.json and bind its sha256 into analysis/manifest.json
    titration_payload = {
        "schema": "bms.md.cphmd-titration.v1",
        "status": "completed",
        "backend": "fmm",
        "ph_values": [4.0, 5.5, 7.0],
        "sites": [{
            "site_index": 0, "label": "A:ASP:18", "resname": "ASP", "resid": 18, "chain": "A",
            "pka": 3.85, "pka_stderr": 0.12,
            "hill_n": 0.98, "hill_n_stderr": 0.05,
            "pka_fixed_hill": 3.87, "pka_fixed_hill_stderr": 0.08,
            "r_squared": 0.992, "fit_status": "fitted",
            "points": [
                {"ph": 4.0, "protonated_fraction": 0.42, "sem": 0.03, "n_replicates": 1},
                {"ph": 5.5, "protonated_fraction": 0.04, "sem": 0.01, "n_replicates": 1},
                {"ph": 7.0, "protonated_fraction": 0.01, "sem": 0.01, "n_replicates": 1},
            ],
        }],
    }
    titration_path = analysis_dir / "cphmd_titration.json"
    titration_path.write_text(json.dumps(titration_payload), encoding="utf-8")
    aggregate_path = tmp_path / "manifest.json"
    collection = {
        "schema": "bms.md.analysis-collection.v1",
        "status": "completed",
        "job_id": job.id,
        "aggregate_manifest_sha256": hashlib.sha256(aggregate_path.read_bytes()).hexdigest(),
        "replica_manifest_set_sha256": hashlib.sha256(
            json.dumps([(0, hashlib.sha256(manifest_path.read_bytes()).hexdigest())], separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "required_analysis_children": 1,
        "completed_analysis_children": 1,
        "failed_analysis_children": 0,
        "cancelled_analysis_children": 0,
        "child_ids": ["analysis-child-0"],
        "analyses": [{"replica_index": 0}],
        "cphmd_titration": _record(titration_path, analysis_dir),
    }
    (analysis_dir / "manifest.json").write_text(json.dumps(collection), encoding="utf-8")

    out = results.analysis_report(job)
    assert out["status"] == "completed"
    assert out["cphmd_titration"] is not None
    assert out["cphmd_titration"]["schema"] == "bms.md.cphmd-titration.v1"
    assert out["cphmd_titration"]["sites"][0]["pka"] == pytest.approx(3.85)
    assert out["reports"][0]["constant_ph"]["backend"] == "fmm"
    assert out["reports"][0]["constant_ph"]["sites"][0]["label"] == "A:ASP:18"

    # Static protonation bundle does not trigger MD_PREPARATION_POLICY_INVALID in _qualified_gpu_offload
    prep_dir = tmp_path / "preparation" / "preparation_bundle"
    prep_dir.mkdir(parents=True)
    (prep_dir / "preparation_manifest.json").write_text(
        json.dumps({"schema": "bms.md.static-protonation-bundle.v1", "ph": 5.5}), encoding="utf-8"
    )
    assert results._qualified_gpu_offload(tmp_path, job.params["md_job_spec"]) is None

    # Tampering with cphmd_titration.json fails closed with 409 MD_ANALYSIS_REPORT_STALE
    titration_path.write_text(json.dumps({**titration_payload, "ph_values": [1.0, 2.0]}), encoding="utf-8")
    with pytest.raises(results.MDResultError) as exc:
        results.analysis_report(job)
    assert exc.value.code == "MD_ANALYSIS_REPORT_STALE"
    assert exc.value.status_code == 409


def test_remote_runtime_assets_allow_source_owned_md_preparation_lock_only(tmp_path, monkeypatch):
    from component_runtime import SourceIdentity
    from paths import get_md_preparation_runtime_lock
    from services.nextflow import build_selected_execution_plan
    from services.remote_execution import bundle as remote_bundle

    containers = tmp_path / 'containers'
    containers.mkdir()
    for name in ('gromacs-md-2026.2.sif', 'md-preparation-v2.sif', 'md-analysis-1.0.0.sif'):
        (containers / name).write_bytes(b'sif-placeholder')
    weights = tmp_path / 'weights'
    weights.mkdir()
    data = tmp_path / 'data'
    data.mkdir()
    monkeypatch.setattr(remote_bundle, 'get_container_dir', lambda: containers)
    monkeypatch.setattr(remote_bundle, 'get_weights_root', lambda: weights)
    monkeypatch.setattr(remote_bundle, 'get_data_root', lambda: data)
    cfg = {
        'engine': 'gromacs',
        'replicas': 1,
        'chemistry': {'profile_id': 'amber_ff19sb_opc_protein_v1'},
        'preparation': {'ph': 4.5, 'protonation_method': 'propka'},
    }
    lock_path = get_md_preparation_runtime_lock().resolve()
    assert lock_path.is_file()
    native_params = {
        'md_preparation_owner': 'amber',
        'md_preparation_needs_container': True,
        'md_preparation_runtime_lock': str(lock_path),
        'md_gromacs_container': str(containers / 'gromacs-md-2026.2.sif'),
    }
    plan = build_selected_execution_plan(
        model_id='molecular_dynamics',
        mode='simulate',
        entrypoint='workflows/experimental/molecular_dynamics/orchestrator.nf',
        requested={'md_config': cfg},
        effective={'md_config': cfg},
        metadata_settings={'md_config': cfg},
        native_parameters=native_params,
        source_identity=SourceIdentity('a' * 40, 'b' * 40),
    )
    assets = dict((rel, path) for path, rel in remote_bundle._runtime_assets('molecular_dynamics', 'simulate', {'md_config': cfg, **native_params}, selected_plan=plan))
    assert assets['data/md-preparation/env-v2-explicit.txt'] == lock_path

    # Also resolves checked-in lockfile when selector param is omitted
    assets_default = dict((rel, path) for path, rel in remote_bundle._runtime_assets('molecular_dynamics', 'simulate', {'md_config': cfg, 'md_gromacs_container': str(containers / 'gromacs-md-2026.2.sif')}, selected_plan=plan))
    assert assets_default['data/md-preparation/env-v2-explicit.txt'] == lock_path

    rogue = tmp_path / 'rogue.txt'
    rogue.write_text('nope', encoding='utf-8')
    with pytest.raises(remote_bundle.RemoteBundleError, match='escapes managed storage'):
        remote_bundle._runtime_assets('molecular_dynamics', 'simulate', {'md_config': cfg, **native_params, 'md_preparation_runtime_lock': str(rogue)}, selected_plan=plan)
