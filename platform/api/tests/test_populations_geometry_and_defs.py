"""Rigorous synthetic-oracle tests for R2.22/C2.22 coordinate geometry & R2.06/C2.06 definitions."""

from __future__ import annotations

import math
from pathlib import Path

from Bio.PDB.vectors import Vector, calc_dihedral
import biotite.structure as struc
from biotite.structure.io import gro as biotite_gro, xtc as biotite_xtc
import numpy as np
import pytest

from services.cohort_structural_analytics import kabsch_superpose as cohort_kabsch_superpose
from services.populations import (
    GEOMETRY_MAPPING_REVISION,
    POPULATION_DEFINITION_SCHEMA,
    PopulationDefinitionError,
    classify_value,
    compute_angle,
    compute_dihedral,
    compute_distance,
    compute_rmsd,
    convert_unit,
    evaluate_geometry_observable,
    extract_contact_pairs,
    iter_structure_frames,
    kabsch_superpose_proper,
    load_structure_frame,
    minimum_image_displacement,
    normalize_box_matrix,
    serialize_population_definition,
    structure_frame_from_dict,
    unwrap_trajectory_coords,
    validate_population_definition,
    wrap_periodic_angle,
)


def _rot_matrix(axis: list[float], deg: float) -> np.ndarray:
    u = np.asarray(axis, dtype=np.float64)
    u = u / float(np.linalg.norm(u))
    th = math.radians(deg)
    c, s = math.cos(th), math.sin(th)
    ux, uy, uz = float(u[0]), float(u[1]), float(u[2])
    k = np.array([[0.0, -uz, uy], [uz, 0.0, -ux], [-uy, ux, 0.0]], dtype=np.float64)
    return c * np.eye(3) + s * k + (1.0 - c) * np.outer(u, u)


def _write_pdb(path: Path, models: list[list[tuple[str, int, str, str, str, tuple[float, float, float], str, float]]], *, cryst1: str | None = None) -> None:
    lines: list[str] = []
    if cryst1:
        lines.append(cryst1)
    multi = len(models) > 1
    for m_idx, atoms in enumerate(models, start=1):
        if multi:
            lines.append(f"MODEL     {m_idx:4d}")
        for serial, (chain, rnum, icode, rname, aname, xyz, altloc, occ) in enumerate(atoms, start=1):
            alt = altloc if altloc else " "
            ic = icode if icode else " "
            elem = aname[0].upper()
            lines.append(
                f"ATOM  {serial:5d} {aname:<4s}{alt}{rname:>3s} {chain:1s}{rnum:4d}{ic:1s}   "
                f"{xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}{occ:6.2f} 50.00          {elem:>2s}"
            )
        if multi:
            lines.append("ENDMDL")
    lines.append("END")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# =============================================================================
# C2.22 Synthetic Geometry Oracles
# =============================================================================


def test_c222_distance_oracle_and_unit_conversion():
    # Exact 3-4-5 triangle oracle
    d_ang, excl, pbc = compute_distance([0.0, 0.0, 0.0], [3.0, 4.0, 0.0])
    assert excl is None
    assert pbc is False
    assert d_ang == pytest.approx(5.0, abs=1e-12)

    # Length unit conversion angstrom -> nm
    d_nm, excl_nm, _ = compute_distance([0.0, 0.0, 0.0], [3.0, 4.0, 0.0], input_unit="angstrom", output_unit="nm")
    assert excl_nm is None
    assert d_nm == pytest.approx(0.5, abs=1e-12)

    # Input length unit preserved when frame declares nm
    frame = structure_frame_from_dict({
        "length_unit": "nm",
        "atoms": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA", "coord": [0.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 2, "atom_name": "CA", "coord": [3.0, 4.0, 0.0]},
        ],
    })
    meas = evaluate_geometry_observable(frame, {
        "metric": "distance",
        "sites": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA"},
            {"chain_id": "A", "res_num": 2, "atom_name": "CA"},
        ],
    })
    assert meas.eligible is True
    assert meas.unit == "nm"
    assert meas.value == pytest.approx(5.0, abs=1e-12)
    assert len(meas.resolved_atoms) == 2
    assert [(a["chain_id"], a["res_num"], a["atom_name"]) for a in meas.resolved_atoms] == [
        ("A", 1, "CA"),
        ("A", 2, "CA"),
    ]


def test_c222_angle_oracle_and_degeneracy():
    # Orthogonal rays give exact 90.0 degrees
    ang, excl, _ = compute_angle([1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    assert excl is None
    assert ang == pytest.approx(90.0, abs=1e-12)

    # Unsigned: symmetric under reversing ray order
    ang_rev, _, _ = compute_angle([0.0, 1.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0])
    assert ang_rev == pytest.approx(90.0, abs=1e-12)

    # Straight (180) and zero (0) boundaries
    ang_180, _, _ = compute_angle([-1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0])
    ang_0, _, _ = compute_angle([2.0, 0.0, 0.0], [0.0, 0.0, 0.0], [5.0, 0.0, 0.0])
    assert ang_180 == pytest.approx(180.0, abs=1e-12)
    assert ang_0 == pytest.approx(0.0, abs=1e-12)

    # Radians output
    ang_rad, _, _ = compute_angle([1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 1.0, 0.0], output_unit="rad")
    assert ang_rad == pytest.approx(math.pi / 2.0, abs=1e-12)

    # Degenerate zero-length ray -> excluded, never silent 0
    deg_val, deg_excl, _ = compute_angle([0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0])
    assert deg_val is None
    assert deg_excl == "degenerate_geometry"


def test_c222_signed_dihedral_independent_cross_check_and_wrap_crossing():
    p1 = np.array([1.0, 0.0, 0.0])
    p2 = np.array([0.0, 0.0, 0.0])
    p3 = np.array([0.0, 0.0, 1.0])

    test_angles_deg = [0.0, 35.0, 90.0, 179.0, 180.0, -179.0, -90.0, -42.5]
    for target in test_angles_deg:
        rad = math.radians(target)
        p4 = np.array([math.cos(rad), math.sin(rad), 1.0])
        val, excl, _ = compute_dihedral(p1, p2, p3, p4, wrap_interval="(-180,180]")
        assert excl is None
        assert val == pytest.approx(target, abs=1e-10)
        assert -180.0 < val <= 180.0

        # Independent check against biotite and Bio.PDB
        bt_deg = wrap_periodic_angle(float(np.degrees(struc.dihedral(p1, p2, p3, p4))), "(-180,180]")
        bp_deg = wrap_periodic_angle(
            float(np.degrees(calc_dihedral(Vector(p1), Vector(p2), Vector(p3), Vector(p4)))),
            "(-180,180]",
        )
        # biotite.structure.dihedral computes in float32 (~1e-5 deg); Bio.PDB uses float64
        assert val == pytest.approx(bt_deg, abs=1e-4)
        assert val == pytest.approx(bp_deg, abs=1e-10)

    # Verify wrap crossing: +179 and -179 wrap cleanly to [0, 360) as 179 and 181 (2 deg apart)
    p4_pos = np.array([math.cos(math.radians(179.0)), math.sin(math.radians(179.0)), 1.0])
    p4_neg = np.array([math.cos(math.radians(-179.0)), math.sin(math.radians(-179.0)), 1.0])
    v1, _, _ = compute_dihedral(p1, p2, p3, p4_pos, wrap_interval="[0,360)")
    v2, _, _ = compute_dihedral(p1, p2, p3, p4_neg, wrap_interval="[0,360)")
    assert v1 == pytest.approx(179.0, abs=1e-10)
    assert v2 == pytest.approx(181.0, abs=1e-10)
    assert abs(v2 - v1) == pytest.approx(2.0, abs=1e-10)

    # Collinear bonds -> degenerate exclusion
    col_val, col_excl, _ = compute_dihedral([0, 0, 0], [1, 0, 0], [2, 0, 0], [2, 1, 0])
    assert col_val is None
    assert col_excl == "degenerate_geometry"


def test_c222_kabsch_rigid_transform_reflection_rejection_and_fit_vs_measure():
    # Asymmetric chiral 3D core (fit) + mobile loop (measure)
    core_ref = np.array([
        [0.0, 0.0, 0.0],
        [3.5, 0.2, 0.0],
        [1.1, 4.1, 0.3],
        [0.4, 1.3, 5.2],
    ], dtype=np.float64)
    loop_ref = np.array([
        [6.0, 2.0, 1.0],
        [7.2, 3.5, 2.4],
        [8.1, 1.2, 3.9],
    ], dtype=np.float64)

    # 1. Exact rigid transform (proper rotation det=+1 + translation)
    rot_true = _rot_matrix([1.0, 2.0, -0.5], 63.0)
    assert float(np.linalg.det(rot_true)) == pytest.approx(1.0, abs=1e-12)
    trans_true = np.array([12.5, -7.25, 4.8])
    core_moved = core_ref @ rot_true.T + trans_true
    loop_moved_rigid = loop_ref @ rot_true.T + trans_true

    R, t, mat4, det_r = kabsch_superpose_proper(core_moved, core_ref)
    assert det_r == pytest.approx(1.0, abs=1e-12)
    assert float(np.linalg.det(R)) == pytest.approx(1.0, abs=1e-12)
    assert np.allclose(core_moved @ R.T + t, core_ref, atol=1e-11)

    # Also verify cohort_structural_analytics.kabsch_superpose shares proper rotation
    R_c, t_c, _ = cohort_kabsch_superpose(core_moved, core_ref)
    assert float(np.linalg.det(R_c)) == pytest.approx(1.0, abs=1e-12)
    assert np.allclose(R_c, R, atol=1e-11)

    meas_rmsd, fit_rmsd, det_rmsd, excl = compute_rmsd(
        core_moved, core_ref, moving_measure=loop_moved_rigid, fixed_measure=loop_ref
    )
    assert excl is None
    assert fit_rmsd == pytest.approx(0.0, abs=1e-11)
    assert meas_rmsd == pytest.approx(0.0, abs=1e-11)
    assert det_rmsd == pytest.approx(1.0, abs=1e-12)

    # 2. Reflected asymmetric points: det(R) MUST remain +1 and RMSD MUST be strictly > 0!
    mirror = np.diag([1.0, 1.0, -1.0])
    core_reflected = core_ref @ mirror.T
    R_ref, t_ref, _, det_ref = kabsch_superpose_proper(core_reflected, core_ref)
    assert det_ref == pytest.approx(1.0, abs=1e-12)
    assert float(np.linalg.det(R_ref)) == pytest.approx(1.0, abs=1e-12)
    refl_rmsd, refl_fit_rmsd, refl_det, refl_excl = compute_rmsd(core_reflected, core_ref)
    assert refl_excl is None
    assert refl_det == pytest.approx(1.0, abs=1e-12)
    assert refl_rmsd is not None and refl_rmsd > 0.5
    assert refl_fit_rmsd == pytest.approx(refl_rmsd, abs=1e-12)

    # 3. Separate fit_selection vs measure_selection: core rigid, loop shifted by (3,4,0) -> norm 5.0
    loop_shifted_ref = loop_ref + np.array([3.0, 4.0, 0.0])
    loop_shifted_moved = loop_shifted_ref @ rot_true.T + trans_true

    ref_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": i + 1, "atom_name": "CA", "coord": c.tolist()} for i, c in enumerate(core_ref)
        ] + [
            {"chain_id": "A", "res_num": i + 5, "atom_name": "CA", "coord": c.tolist()} for i, c in enumerate(loop_ref)
        ],
    })
    qry_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": i + 1, "atom_name": "CA", "coord": c.tolist()} for i, c in enumerate(core_moved)
        ] + [
            {"chain_id": "A", "res_num": i + 5, "atom_name": "CA", "coord": c.tolist()} for i, c in enumerate(loop_shifted_moved)
        ],
    })
    meas = evaluate_geometry_observable(
        qry_frame,
        {
            "metric": "rmsd",
            "fit_selection": {"chain_id": "A", "residue_ranges": [[1, 4]], "atom_names": ["CA"]},
            "measure_selection": {"chain_id": "A", "residue_ranges": [[5, 7]], "atom_names": ["CA"]},
        },
        reference_frame=ref_frame,
    )
    assert meas.eligible is True
    assert meas.rotation_det == pytest.approx(1.0, abs=1e-12)
    assert meas.fit_rmsd == pytest.approx(0.0, abs=1e-11)
    assert meas.value == pytest.approx(5.0, abs=1e-11)
    assert [a["res_num"] for a in meas.fit_atoms] == [1, 2, 3, 4]
    assert [a["res_num"] for a in meas.resolved_atoms] == [5, 6, 7]

    # Explicit no-fit mode computes direct unsuperposed RMSD
    nofit_meas = evaluate_geometry_observable(
        qry_frame,
        {
            "metric": "rmsd",
            "fit_mode": "none",
            "measure_selection": {"chain_id": "A", "residue_ranges": [[1, 4]], "atom_names": ["CA"]},
        },
        reference_frame=ref_frame,
    )
    assert nofit_meas.eligible is True
    assert nofit_meas.fit_rmsd is None
    assert nofit_meas.rotation_det is None
    assert nofit_meas.value is not None and nofit_meas.value > 5.0

    # Insufficient & collinear fit exclusion
    insuf_v, _, _, insuf_e = compute_rmsd(core_ref[:2], core_ref[:2])
    assert insuf_v is None and insuf_e == "insufficient_fit_atoms"
    collinear = np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0]], dtype=np.float64)
    col_v, _, _, col_e = compute_rmsd(collinear, collinear)
    assert col_v is None and col_e == "degenerate_fit_geometry"


def test_c222_pbc_orthorhombic_triclinic_missing_box_and_xtc(tmp_path: Path):
    # 1. Orthorhombic minimum image: 0.5 vs 19.5 in L=20 -> 1.0 (not 19.0)
    d_euc, _, pbc_off = compute_distance([0.5, 0.0, 0.0], [19.5, 0.0, 0.0], pbc_policy="none")
    d_pbc, excl, pbc_on = compute_distance([0.5, 0.0, 0.0], [19.5, 0.0, 0.0], box=[20.0, 20.0, 20.0], pbc_policy="minimum_image")
    assert d_euc == pytest.approx(19.0, abs=1e-12) and pbc_off is False
    assert excl is None and pbc_on is True and d_pbc == pytest.approx(1.0, abs=1e-12)

    # 2. Missing box when PBC required -> explicit exclusion, NEVER fallback to Euclidean
    d_miss, excl_miss, pbc_miss = compute_distance([0.5, 0.0, 0.0], [19.5, 0.0, 0.0], box=None, pbc_policy="minimum_image")
    assert d_miss is None and excl_miss == "missing_periodic_box" and pbc_miss is False

    # 3. Skewed triclinic box (gamma = 120 deg)
    box_tri = normalize_box_matrix({"a": 20.0, "b": 20.0, "c": 20.0, "alpha": 90.0, "beta": 90.0, "gamma": 120.0})
    assert box_tri is not None
    # Shift by a + b + (0.6, 0.8, 0.0) -> true shortest image has norm 1.0
    true_delta = np.array([0.6, 0.8, 0.0])
    wrapped_delta = true_delta + box_tri[0] + box_tri[1]
    mic_delta = minimum_image_displacement(wrapped_delta, box_tri)
    assert np.allclose(mic_delta, true_delta, atol=1e-11)

    # 4. PDB without CRYST1 vs with CRYST1
    pdb_no_box = tmp_path / "nobox.pdb"
    pdb_with_box = tmp_path / "withbox.pdb"
    atoms = [
        ("A", 1, "", "ALA", "CA", (0.5, 0.0, 0.0), "", 1.0),
        ("A", 2, "", "ALA", "CA", (19.5, 0.0, 0.0), "", 1.0),
    ]
    _write_pdb(pdb_no_box, [atoms])
    _write_pdb(pdb_with_box, [atoms], cryst1="CRYST1   20.000   20.000   20.000  90.00  90.00  90.00 P 1           1")
    obs_dist = {
        "metric": "distance",
        "sites": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA"},
            {"chain_id": "A", "res_num": 2, "atom_name": "CA"},
        ],
    }
    m_nobox = evaluate_geometry_observable(load_structure_frame(pdb_no_box), obs_dist, pbc_policy="minimum_image")
    assert m_nobox.eligible is False and m_nobox.exclusion_reason == "missing_periodic_box" and m_nobox.value is None
    m_box = evaluate_geometry_observable(load_structure_frame(pdb_with_box), obs_dist, pbc_policy="minimum_image")
    assert m_box.eligible is True and m_box.pbc_applied is True and m_box.value == pytest.approx(1.0, abs=1e-3)

    # 5. XTC + GRO streaming + trajectory unwrapping
    topo = struc.AtomArray(2)
    topo.coord = np.array([[1.0, 0.0, 0.0], [19.0, 0.0, 0.0]], dtype=np.float32)
    topo.chain_id = np.array(["A", "A"])
    topo.res_id = np.array([1, 2])
    topo.res_name = np.array(["ALA", "ALA"])
    topo.atom_name = np.array(["CA", "CA"])
    topo.element = np.array(["C", "C"])
    topo.box = np.diag([20.0, 20.0, 20.0]).astype(np.float32)
    gro_path = tmp_path / "topo.gro"
    gf = biotite_gro.GROFile()
    gf.set_structure(topo)
    gf.write(str(gro_path))

    xtc_path = tmp_path / "traj.xtc"
    coords_seq = np.array([
        [[1.0, 0.0, 0.0], [19.0, 0.0, 0.0]],
        [[19.5, 0.0, 0.0], [18.5, 0.0, 0.0]],  # atom 0 wrapped across x=0 boundary (-1.5 shift)
    ], dtype=np.float32)
    boxes_seq = np.array([np.diag([20.0, 20.0, 20.0])] * 2, dtype=np.float32)
    xf = biotite_xtc.XTCFile()
    xf.set_coord(coords_seq)
    xf.set_time(np.array([0.0, 10.0], dtype=np.float32))
    xf.set_box(boxes_seq)
    xf.write(str(xtc_path))

    frames = list(iter_structure_frames(xtc_path, topology_path=gro_path, chunk_size=1))
    assert len(frames) == 2
    assert frames[0].time == pytest.approx(0.0, abs=1e-3)
    assert frames[1].time == pytest.approx(10.0, abs=1e-3)
    unwrapped = unwrap_trajectory_coords([f.coords for f in frames], [f.box for f in frames])
    # Frame 1 atom 0 moved from 1.0 across x=0 to 19.5 -> unwrapped x = -0.5
    assert unwrapped[1][0, 0] == pytest.approx(-0.5, abs=1e-2)
    m_xtc = evaluate_geometry_observable(frames[0], obs_dist, pbc_policy="minimum_image")
    assert m_xtc.eligible is True and m_xtc.value == pytest.approx(2.0, abs=1e-2)


def test_c222_contacts_missing_site_reordered_chains_altloc_and_multimodel(tmp_path: Path):
    # Contacts with min_seq_sep and cutoff_angstrom + native contact fraction Q
    ref_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA", "coord": [0.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 2, "atom_name": "CA", "coord": [3.8, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 5, "atom_name": "CA", "coord": [3.0, 0.0, 0.0]},   # contact with 1 (d=3.0) and 2 (d=0.8)
            {"chain_id": "A", "res_num": 10, "atom_name": "CA", "coord": [20.0, 0.0, 0.0]}, # far from all
        ],
    })
    # With min_seq_sep=3, eligible pairs: (1,5), (1,10), (2,5), (2,10), (5,10) -> 5 pairs; contacts <=4.5: (1,5) and (2,5) = 2
    c_meas = evaluate_geometry_observable(ref_frame, {
        "metric": "contact_count",
        "selection_a": {"chain_id": "A", "atom_names": ["CA"]},
        "min_seq_sep": 3,
        "cutoff_angstrom": 4.5,
    })
    assert c_meas.eligible is True
    assert c_meas.value == pytest.approx(2.0)
    assert c_meas.details["eligible_pair_count"] == 5

    # Native contact fraction Q: break (2,5) while keeping (1,5) -> Q = 1/2 = 0.5
    qry_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA", "coord": [0.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 2, "atom_name": "CA", "coord": [9.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 5, "atom_name": "CA", "coord": [3.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 10, "atom_name": "CA", "coord": [20.0, 0.0, 0.0]},
        ],
    })
    q_meas = evaluate_geometry_observable(
        qry_frame,
        {
            "metric": "contact_fraction",
            "selection_a": {"chain_id": "A", "atom_names": ["CA"]},
            "min_seq_sep": 3,
            "cutoff_angstrom": 4.5,
        },
        reference_frame=ref_frame,
    )
    assert q_meas.eligible is True
    assert q_meas.value == pytest.approx(0.5, abs=1e-12)

    # Missing site -> explicit exclusion, never silent 0
    miss_meas = evaluate_geometry_observable(qry_frame, {
        "metric": "distance",
        "sites": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA"},
            {"chain_id": "A", "res_num": 999, "atom_name": "CA"},
        ],
    })
    assert miss_meas.eligible is False
    assert miss_meas.value is None
    assert miss_meas.exclusion_reason == "missing_site"

    # Reordered chains & shuffled atoms give identical distance and atom IDs
    f_ab = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": 10, "icode": "A", "atom_name": "CA", "coord": [0.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 10, "icode": "", "atom_name": "CA", "coord": [10.0, 0.0, 0.0]},
            {"chain_id": "B", "res_num": 20, "atom_name": "CB", "coord": [3.0, 4.0, 0.0]},
        ],
    })
    f_ba = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "B", "res_num": 20, "atom_name": "CB", "coord": [3.0, 4.0, 0.0]},
            {"chain_id": "A", "res_num": 10, "icode": "", "atom_name": "CA", "coord": [10.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 10, "icode": "A", "atom_name": "CA", "coord": [0.0, 0.0, 0.0]},
        ],
    })
    obs_ic = {
        "metric": "distance",
        "sites": [
            {"chain_id": "A", "res_num": 10, "icode": "A", "atom_name": "CA"},
            {"chain_id": "B", "res_num": 20, "atom_name": "CB"},
        ],
    }
    m_ab = evaluate_geometry_observable(f_ab, obs_ic)
    m_ba = evaluate_geometry_observable(f_ba, obs_ic)
    assert m_ab.value == pytest.approx(5.0, abs=1e-12)
    assert m_ba.value == pytest.approx(5.0, abs=1e-12)
    assert [(a["chain_id"], a["res_num"], a["icode"], a["atom_name"]) for a in m_ab.resolved_atoms] == [
        (a["chain_id"], a["res_num"], a["icode"], a["atom_name"]) for a in m_ba.resolved_atoms
    ]

    # Altloc rules: highest_occupancy vs explicit B vs error_on_ambiguous
    alt_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA", "altloc": "A", "occupancy": 0.3, "coord": [0.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 1, "atom_name": "CA", "altloc": "B", "occupancy": 0.7, "coord": [1.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 2, "atom_name": "CA", "coord": [4.0, 0.0, 0.0]},
        ],
    })
    m_occ = evaluate_geometry_observable(alt_frame, {
        "metric": "distance",
        "altloc_rule": "highest_occupancy",
        "sites": [{"chain_id": "A", "res_num": 1}, {"chain_id": "A", "res_num": 2}],
    })
    m_amb = evaluate_geometry_observable(alt_frame, {
        "metric": "distance",
        "altloc_rule": "error_on_ambiguous",
        "sites": [{"chain_id": "A", "res_num": 1}, {"chain_id": "A", "res_num": 2}],
    })
    assert m_occ.eligible is True and m_occ.value == pytest.approx(3.0, abs=1e-12)
    assert m_amb.eligible is False and m_amb.exclusion_reason == "ambiguous_site_mapping"

    # Multi-MODEL PDB: select model 2 explicitly; missing model 99 raises KeyError
    mm_pdb = tmp_path / "multimodel.pdb"
    _write_pdb(mm_pdb, [
        [("A", 1, "", "ALA", "CA", (0, 0, 0), "", 1.0), ("A", 2, "", "ALA", "CA", (3, 0, 0), "", 1.0)],
        [("A", 1, "", "ALA", "CA", (0, 0, 0), "", 1.0), ("A", 2, "", "ALA", "CA", (8, 0, 0), "", 1.0)],
    ])
    fr2 = load_structure_frame(mm_pdb, model_number=2)
    assert fr2.model_number == 2
    m2 = evaluate_geometry_observable(fr2, {"metric": "distance", "sites": [{"chain_id": "A", "res_num": 1}, {"chain_id": "A", "res_num": 2}]})
    assert m2.value == pytest.approx(8.0, abs=1e-3)
    with pytest.raises(KeyError, match="missing_requested_model"):
        load_structure_frame(mm_pdb, model_number=99)


# =============================================================================
# C2.06 Reusable State Definitions
# =============================================================================


def test_c206_inclusive_exclusive_bounds_units_and_other_vs_unknown():
    defn = validate_population_definition({
        "name": "Distance states",
        "observable": {"kind": "stored_field", "field": "dist", "unit": "angstrom"},
        "event_mode": "exclusive",
        "state_rules": [
            {"label": "Closed", "lower": 0.0, "upper": 0.5, "unit": "nm", "lower_inclusive": True, "upper_inclusive": True},  # [0, 5] A
            {"label": "Open", "lower": 5.0, "upper": 10.0, "lower_inclusive": False, "upper_inclusive": False},  # (5, 10) A
        ],
    })
    assert defn["schema_version"] == POPULATION_DEFINITION_SCHEMA
    assert defn["has_ambiguity"] is False
    assert defn["rule_conflicts"] == []
    assert defn["categories"] == ["Closed", "Open", "Other"]
    assert defn["state_rules"][0]["upper"] == pytest.approx(5.0, abs=1e-12)

    # Equality at each bound
    assert classify_value(0.0, defn)[0] == "Closed"
    assert classify_value(5.0, defn)[0] == "Closed"      # Closed includes 5.0, Open excludes 5.0
    assert classify_value(5.0001, defn)[0] == "Open"
    assert classify_value(10.0, defn)[0] == "Other"      # Open excludes 10.0 -> valid measurement outside ranges => Other!
    assert classify_value(10.0, defn)[2] is None         # Other has NO exclusion_reason!

    # Converted source unit: 0.4 nm == 4.0 A -> Closed
    st_nm, _, ex_nm, _, val_nm = classify_value(0.4, defn, source_unit="nm")
    assert st_nm == "Closed" and ex_nm is None and val_nm == pytest.approx(4.0, abs=1e-12)

    # Unknown vs Other: missing / NaN / Inf / upstream exclusion -> Unknown with explicit exclusion_reason
    for bad_val, expected_reason in [(None, "missing_value"), (float("nan"), "nonfinite_value"), (float("inf"), "nonfinite_value")]:
        st, ind, ex, _, _ = classify_value(bad_val, defn)
        assert st == "Unknown"
        assert ex == expected_reason
        assert all(v is None for v in ind.values())
    st_up, _, ex_up, _, _ = classify_value(3.0, defn, upstream_exclusion="missing_site")
    assert st_up == "Unknown" and ex_up == "missing_site"


def test_c206_wrapped_periodic_intervals_and_conflicting_rules():
    dihedral_def = validate_population_definition({
        "observable": {
            "kind": "dihedral",
            "sites": [
                {"chain_id": "A", "res_num": 1},
                {"chain_id": "A", "res_num": 2},
                {"chain_id": "A", "res_num": 3},
                {"chain_id": "A", "res_num": 4},
            ],
            "wrap_interval": "(-180,180]",
        },
        "event_mode": "exclusive",
        "state_rules": [
            {"label": "Trans", "lower": 150.0, "upper": -150.0, "lower_inclusive": True, "upper_inclusive": True},
            {"label": "Cis", "lower": -30.0, "upper": 30.0, "lower_inclusive": True, "upper_inclusive": False},
        ],
    })
    assert dihedral_def["has_ambiguity"] is False
    assert classify_value(150.0, dihedral_def)[0] == "Trans"
    assert classify_value(180.0, dihedral_def)[0] == "Trans"
    assert classify_value(-180.0, dihedral_def)[0] == "Trans"   # wraps to +180
    assert classify_value(-179.0, dihedral_def)[0] == "Trans"
    assert classify_value(-150.0, dihedral_def)[0] == "Trans"
    assert classify_value(149.9, dihedral_def)[0] == "Other"
    assert classify_value(-149.9, dihedral_def)[0] == "Other"
    assert classify_value(-30.0, dihedral_def)[0] == "Cis"
    assert classify_value(30.0, dihedral_def)[0] == "Other"     # upper_inclusive=False

    # Conflicting exclusive rules without declared precedence -> shows ambiguity, never silently picks first!
    conflict_raw = {
        "observable": {"kind": "stored_field", "field": "x"},
        "event_mode": "exclusive",
        "state_rules": [
            {"label": "Low", "lower": 0.0, "upper": 5.0, "upper_inclusive": True},
            {"label": "High", "lower": 5.0, "upper": 10.0, "lower_inclusive": True},
        ],
    }
    amb = validate_population_definition(conflict_raw)
    assert amb["has_ambiguity"] is True
    assert len(amb["rule_conflicts"]) == 1
    st_c, _, ex_c, flags_c, _ = classify_value(5.0, amb)
    assert st_c == "Unknown"
    assert ex_c == "ambiguous_rule_overlap"
    assert "ambiguous_rule_overlap" in flags_c

    with pytest.raises(PopulationDefinitionError, match="Conflicting overlapping"):
        validate_population_definition(conflict_raw, strict_conflicts=True)

    # Explicit precedence resolves overlap deterministically
    prec = validate_population_definition({
        **conflict_raw,
        "overlap_policy": "explicit_precedence",
        "precedence_order": ["High", "Low"],
    })
    assert prec["has_ambiguity"] is False
    st_p, _, ex_p, flags_p, _ = classify_value(5.0, prec)
    assert st_p == "High" and ex_p is None and "resolved_by_precedence" in flags_p

    # Overlapping mode: separate binary questions
    ov = validate_population_definition({
        "observable": {"kind": "stored_field", "field": "x"},
        "event_mode": "overlapping",
        "state_rules": [
            {"label": "Near", "lower": 0.0, "upper": 6.0},
            {"label": "Mid", "lower": 4.0, "upper": 10.0},
        ],
    })
    st_ov, ind_ov, ex_ov, _, _ = classify_value(5.0, ov)
    assert ex_ov is None
    assert ind_ov == {"Near": 1, "Mid": 1}


def test_c206_rejects_brush_density_default_cutoffs_and_tracks_reference_digest():
    # Rejects density/zoom/brush classification
    for forbidden in ("density_region", "plot_brush", "zoom_window", "embedding_brush"):
        with pytest.raises(PopulationDefinitionError, match="plotted density, zoom, or brush"):
            validate_population_definition({
                "observable": {"kind": forbidden},
                "state_rules": [{"label": "A", "equals": 1}],
            })

    # Rejects missing state_rules (no default activity cutoff)
    with pytest.raises(PopulationDefinitionError, match="no implicit default"):
        validate_population_definition({
            "observable": {"kind": "stored_field", "field": "iptm"},
        })

    # Rejects periodic flag on unsigned 3-site angle
    with pytest.raises(PopulationDefinitionError, match="Unsigned 3-site angle"):
        validate_population_definition({
            "observable": {
                "kind": "angle",
                "periodic": True,
                "sites": [{"res_num": 1}, {"res_num": 2}, {"res_num": 3}],
            },
            "state_rules": [{"label": "Right", "lower": 80.0, "upper": 100.0}],
        })

    # Changed reference changes definition_digest and measurement_digest
    d1 = validate_population_definition({
        "observable": {"kind": "rmsd", "fit_selection": {"chain_id": "A"}},
        "reference_source": {"kind": "design", "design_id": "ref-1"},
        "state_rules": [{"label": "Native", "lower": 0.0, "upper": 2.0}],
    })
    d2 = validate_population_definition({
        "observable": {"kind": "rmsd", "fit_selection": {"chain_id": "A"}},
        "reference_source": {"kind": "design", "design_id": "ref-2"},
        "state_rules": [{"label": "Native", "lower": 0.0, "upper": 2.0}],
    })
    assert d1["definition_digest"] != d2["definition_digest"]
    assert d1["measurement_digest"] != d2["measurement_digest"]

    # Serialization round-trip preserves exact digests (including unit conversion & explicit precedence)
    ser = serialize_population_definition(d1)
    assert validate_population_definition(ser)["definition_digest"] == d1["definition_digest"]

    d_nm = validate_population_definition({
        "observable": {"kind": "distance", "unit": "angstrom", "sites": [{"res_num": 1}, {"res_num": 2}]},
        "state_rules": [{"label": "Close", "lower": 0.0, "upper": 0.5, "unit": "nm"}],
    })
    assert validate_population_definition(serialize_population_definition(d_nm)) == d_nm

    d_prec = validate_population_definition({
        "observable": {"kind": "stored_field", "field": "x"},
        "event_mode": "exclusive",
        "overlap_policy": "explicit_precedence",
        "precedence_order": ["High", "Low"],
        "state_rules": [
            {"label": "Low", "lower": 0.0, "upper": 6.0},
            {"label": "High", "lower": 4.0, "upper": 10.0},
        ],
    })
    assert validate_population_definition(serialize_population_definition(d_prec)) == d_prec


def test_c222_sequence_global_alignment_and_binary_contact_event():
    # Shifted residue numbering (101..105 vs 1..5) aligned cleanly via sequence_global
    seq_res = ["ALA", "CYS", "ASP", "GLU", "PHE"]
    base_coords = np.array([
        [0.0, 0.0, 0.0],
        [3.8, 0.4, 0.1],
        [6.1, 3.2, 0.9],
        [9.0, 2.5, 3.4],
        [12.2, 5.1, 2.2],
    ])
    rot = _rot_matrix([0.3, 1.0, -0.4], 73.0)
    moved = (base_coords @ rot.T) + np.array([11.0, -7.5, 4.2])
    ref_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": i + 1, "res_name": r, "atom_name": "CA", "coord": base_coords[i].tolist()}
            for i, r in enumerate(seq_res)
        ]
    })
    qry_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": i + 101, "res_name": r, "atom_name": "CA", "coord": moved[i].tolist()}
            for i, r in enumerate(seq_res)
        ]
    })
    # explicit mode fails due to numbering mismatch (missing atoms)
    m_explicit = evaluate_geometry_observable(
        qry_frame,
        {"metric": "rmsd", "alignment_mode": "explicit", "fit_selection": {"chain_id": "A", "atom_names": ["CA"]}},
        reference_frame=ref_frame,
    )
    assert m_explicit.eligible is False

    # sequence_global aligns 101..105 -> 1..5 and recovers exact zero RMSD
    m_seq = evaluate_geometry_observable(
        qry_frame,
        {"metric": "rmsd", "alignment_mode": "sequence_global", "fit_selection": {"chain_id": "A", "atom_names": ["CA"]}},
        reference_frame=ref_frame,
    )
    assert m_seq.eligible is True
    assert m_seq.value == pytest.approx(0.0, abs=1e-10)
    assert m_seq.details["measure_atom_count"] == 5

    # Binary contact_event on a close vs distant residue pair
    close_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA", "coord": [0.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 5, "atom_name": "CA", "coord": [4.0, 0.0, 0.0]},
        ]
    })
    far_frame = structure_frame_from_dict({
        "atoms": [
            {"chain_id": "A", "res_num": 1, "atom_name": "CA", "coord": [0.0, 0.0, 0.0]},
            {"chain_id": "A", "res_num": 5, "atom_name": "CA", "coord": [9.0, 0.0, 0.0]},
        ]
    })
    obs_ce = {
        "metric": "contact_event",
        "cutoff_angstrom": 4.5,
        "sites": [{"chain_id": "A", "res_num": 1, "atom_name": "CA"}, {"chain_id": "A", "res_num": 5, "atom_name": "CA"}],
    }
    assert evaluate_geometry_observable(close_frame, obs_ce).value == 1.0
    assert evaluate_geometry_observable(far_frame, obs_ce).value == 0.0
