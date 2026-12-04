"""Tests for deterministic Kabsch CA-aligned BioEmu2 RMSF service and HTTP endpoint."""

from __future__ import annotations

import os

import csv
import io
import json
import math
from pathlib import Path
from typing import Any
import uuid

from fastapi import FastAPI
import httpx
import numpy as np
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, ConformationalMappingRequest, Job, get_session
from routers import conformational_mapping as cm_router
from services.conformational_mapping import bioemu2_rmsf
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_BACKEND_DIR,
    BIOEMU2_RMSF_FILENAME,
)


def _rotation_matrix_zyx(alpha: float, beta: float, gamma: float) -> np.ndarray:
    """Construct a deterministic proper rotation matrix R in SO(3) (det(R) = +1)."""
    ca, sa = math.cos(alpha), math.sin(alpha)
    cb, sb = math.cos(beta), math.sin(beta)
    cg, sg = math.cos(gamma), math.sin(gamma)
    rz = np.array([[ca, -sa, 0.0], [sa, ca, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    ry = np.array([[cb, 0.0, sb], [0.0, 1.0, 0.0], [-sb, 0.0, cb]], dtype=np.float64)
    rx = np.array([[1.0, 0.0, 0.0], [0.0, cg, -sg], [0.0, sg, cg]], dtype=np.float64)
    r = rz @ ry @ rx
    assert math.isclose(float(np.linalg.det(r)), 1.0, abs_tol=1e-12)
    return r


def _build_mmcif(
    residues: list[tuple[str, str, int, int, str, float, float, float]],
    *,
    extra_rows: list[str] | None = None,
    block_name: str = "test_be2",
) -> str:
    """Build a valid mmCIF containing CA atoms for each (chain, auth_chain, seq, auth_seq, comp, x, y, z)."""
    lines = [
        f"data_{block_name}",
        "#",
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_alt_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_seq_id",
        "_atom_site.auth_seq_id",
        "_atom_site.auth_comp_id",
        "_atom_site.auth_asym_id",
        "_atom_site.auth_atom_id",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.pdbx_PDB_model_num",
    ]
    atom_id = 1
    for chain, auth_chain, seq, auth_seq, comp, x, y, z in residues:
        lines.append(
            f"ATOM {atom_id} C CA . {comp} {chain} {seq} {auth_seq} {comp} {auth_chain} CA "
            f"{x:.6f} {y:.6f} {z:.6f} 1"
        )
        atom_id += 1
    if extra_rows:
        lines.extend(extra_rows)
    lines.append("#")
    return "\n".join(lines) + "\n"


def _chiral_symmetric_anchor_coords() -> np.ndarray:
    """9 chiral 3D anchor points around (0,0,0) with zero sum plus 1 origin residue at index 4 (N=10)."""
    anchors = np.array(
        [
            [12.0, 3.0, 4.0],
            [-12.0, -3.0, -4.0],
            [5.0, -13.0, 7.0],
            [-5.0, 13.0, -7.0],
            [0.0, 0.0, 0.0],  # index 4: mobile residue
            [9.0, 8.0, -10.0],
            [-9.0, -8.0, 10.0],
            [2.0, 6.0, 11.0],
            [-6.0, -4.0, -5.0],
            [4.0, -2.0, -6.0],
        ],
        dtype=np.float64,
    )
    assert np.allclose(anchors.sum(axis=0), 0.0, atol=1e-12)
    return anchors


def _write_synthetic_ensemble(
    job_output_dir: Path,
    *,
    request_id: str,
    coords_list: list[np.ndarray],
    candidate_ids: list[str],
    backend_coordinates_list: list[dict[str, Any]],
    res_names: list[str] | None = None,
    mds_payload: dict[str, Any] | None = None,
) -> Path:
    canonical_dir = (
        job_output_dir
        / "final"
        / "conformational_mapping"
        / BIOEMU2_BACKEND_DIR
        / "canonical_result"
    )
    conformers_dir = canonical_dir / "native" / "conformers"
    conformers_dir.mkdir(parents=True, exist_ok=True)

    candidates_meta: list[dict[str, Any]] = []
    for idx, (cid, coords, bc) in enumerate(zip(candidate_ids, coords_list, backend_coordinates_list)):
        names = res_names or ["ALA"] * coords.shape[0]
        rows = [
            ("A", "A", r_idx + 1, r_idx + 101, names[r_idx], float(xyz[0]), float(xyz[1]), float(xyz[2]))
            for r_idx, xyz in enumerate(coords)
        ]
        rel_path = f"native/conformers/{cid}.cif"
        (canonical_dir / rel_path).write_text(_build_mmcif(rows, block_name=cid), encoding="utf-8")
        candidates_meta.append(
            {
                "candidate_id": cid,
                "authoritative_structure_path": rel_path,
                "backend_coordinates": bc,
            }
        )

    ensemble_payload = {
        "schema_name": "cm_ensemble",
        "schema_version": 1,
        "backend": BIOEMU2_BACKEND,
        "request_id": request_id,
        "terminal_status": "complete",
        "candidates": candidates_meta,
    }
    (canonical_dir / "cm_ensemble_v1.json").write_text(
        json.dumps(ensemble_payload, indent=2),
        encoding="utf-8",
    )
    if mds_payload is not None:
        (canonical_dir / "cm_bioemu2_mds_v1.json").write_text(
            json.dumps(mds_payload, indent=2),
            encoding="utf-8",
        )
    return canonical_dir


def test_kabsch_rigid_rotation_and_translation_invariance() -> None:
    base = _chiral_symmetric_anchor_coords()
    rot1 = _rotation_matrix_zyx(0.73, -1.12, 2.05)
    rot2 = _rotation_matrix_zyx(-2.41, 0.44, -0.89)
    copy1 = base @ rot1.T + np.array([123.4, -56.7, 89.1])
    copy2 = base @ rot2.T + np.array([-42.0, 17.5, -310.2])

    rmsf = bioemu2_rmsf.compute_kabsch_rmsf(np.stack([base, copy1, copy2], axis=0))
    assert rmsf.shape == (base.shape[0],)
    assert np.allclose(rmsf, 0.0, atol=1e-12)

    # Reflection check: mirror image (det = -1) must NOT be collapsed to zero RMSF
    reflected = base.copy()
    reflected[:, 2] *= -1.0
    reflected_rmsf = bioemu2_rmsf.compute_kabsch_rmsf(np.stack([base, reflected], axis=0))
    assert float(reflected_rmsf.max()) > 1.0


def test_known_analytical_single_residue_displacement() -> None:
    """Displacing 1 residue by +/-2 A across 2 conformers matches exact analytical RMSF after Kabsch alignment."""
    base = _chiral_symmetric_anchor_coords()
    n_res = base.shape[0]
    mobile_idx = 4
    delta = 2.0

    conf_pos = base.copy()
    conf_pos[mobile_idx, 2] += delta
    conf_neg = base.copy()
    conf_neg[mobile_idx, 2] -= delta

    # Apply an arbitrary rigid rotation + translation to conf_neg to test Kabsch simultaneously
    rot = _rotation_matrix_zyx(1.23, -0.57, 0.88)
    conf_neg_moved = conf_neg @ rot.T + np.array([31.5, -18.2, 44.0])

    rmsf = bioemu2_rmsf.compute_kabsch_rmsf(np.stack([conf_pos, conf_neg_moved], axis=0))
    expected_mobile = delta * (1.0 - 1.0 / n_res)  # 1.8 A
    expected_anchor = delta / n_res  # 0.2 A

    assert math.isclose(float(rmsf[mobile_idx]), expected_mobile, rel_tol=0.0, abs_tol=1e-9)
    for idx in range(n_res):
        if idx != mobile_idx:
            assert math.isclose(float(rmsf[idx]), expected_anchor, rel_tol=0.0, abs_tol=1e-9)


def test_mmcif_parser_model1_altloc_and_common_intersection() -> None:
    cif_a = _build_mmcif(
        [
            ("A", "X", 1, 10, "MET", 0.0, 0.0, 0.0),
            ("A", "X", 2, 11, "GLY", 3.8, 0.0, 0.0),
            ("A", "X", 3, 12, "ALA", 7.6, 1.0, 0.0),
        ],
        extra_rows=[
            # Altloc B for res 1 should be ignored
            "ATOM 10 C CA B MET A 1 10 MET X CA 99.0 99.0 99.0 1",
            # Duplicate CA for res 2 should be ignored (first wins)
            "ATOM 11 C CA A GLY A 2 11 GLY X CA 88.0 88.0 88.0 1",
            # Model 2 should be ignored
            "ATOM 12 C CA . VAL A 4 13 VAL X CA 11.0 2.0 0.0 2",
            # HETATM calcium ion with atom name CA should be ignored
            "HETATM 13 CA CA . CA B 1 201 CA B CA 5.0 5.0 5.0 1",
            # Altloc A when no '.' exists should be accepted
            "ATOM 14 C CA A SER B 1 50 SER Y CA 1.0 5.0 2.0 1",
            "ATOM 15 C CA B SER B 1 50 SER Y CA 50.0 50.0 50.0 1",
        ],
    )
    parsed_a = bioemu2_rmsf.parse_mmcif_ca_atoms(cif_a)
    assert sorted(parsed_a.keys()) == [("A", 1), ("A", 2), ("A", 3), ("B", 1)]
    assert parsed_a[("A", 1)].auth_chain_id == "X"
    assert parsed_a[("A", 1)].auth_seq_id == 10
    assert parsed_a[("A", 1)].x == 0.0
    assert parsed_a[("A", 2)].x == 3.8
    assert parsed_a[("B", 1)].x == 1.0
    assert parsed_a[("B", 1)].res_name == "SER"

    # Second conformer drops (A, 3) and adds (B, 2); intersection keeps (A, 1), (A, 2), (B, 1)
    cif_b = _build_mmcif(
        [
            ("B", "Y", 2, 51, "THR", 4.0, 5.0, 2.0),
            ("A", "X", 2, 11, "GLY", 3.8, 0.2, 0.0),
            ("B", "Y", 1, 50, "SER", 1.0, 5.0, 2.0),
            ("A", "X", 1, 10, "MET", 0.0, 0.0, 0.0),
        ]
    )
    parsed_b = bioemu2_rmsf.parse_mmcif_ca_atoms(cif_b)
    payload = bioemu2_rmsf.compute_bioemu2_rmsf_from_conformers(
        request_id="req-intersect",
        conformers=[
            bioemu2_rmsf.ParsedConformer("c0", parsed_a, {}, 0),
            bioemu2_rmsf.ParsedConformer("c1", parsed_b, {}, 1),
        ],
    )
    assert payload["status"] == "available"
    assert payload["n_residues"] == 3
    assert [(r["chain_id"], r["seq_id"]) for r in payload["residues"]] == [
        ("A", 1),
        ("A", 2),
        ("B", 1),
    ]


def test_rollouts_clusters_mobile_regions_and_csv(tmp_path: Path) -> None:
    # Build a 30-residue chain with 8 separated mobile windows so top-6 ranking is exercised
    n_res = 30
    rng = np.random.default_rng(12345)
    base = rng.uniform(-15.0, 15.0, size=(n_res, 3))
    # Create 8 non-adjacent flexible positions with distinct amplitudes
    # Positions (0-indexed): 1, 4-5, 8, 11-12, 15, 19, 23-24, 28
    amplitudes = {
        1: 1.4,
        4: 2.2,
        5: 2.6,
        8: 1.8,
        11: 3.1,
        12: 3.5,
        15: 2.0,
        19: 4.2,
        23: 2.8,
        24: 2.9,
        28: 1.6,
    }

    def make_conf(scale: float) -> np.ndarray:
        arr = base.copy()
        for idx, amp in amplitudes.items():
            arr[idx, 2] += scale * amp
        return arr

    c0 = make_conf(0.0)
    c1 = make_conf(0.5)
    c2 = make_conf(1.0)
    c3 = make_conf(0.0)
    c4 = make_conf(-0.5)
    c5 = make_conf(-1.0)

    cids = ["cand_r0_s0", "cand_r0_s1", "cand_r0_s2", "cand_r1_s0", "cand_r1_s1", "cand_r1_s2"]
    bcs = [
        {"sampling_kind": "propagation", "propagation_mode": "rollout", "x0_index": 0, "ordered_seed": 42, "sample_index": 0, "step_index": 0, "time_ns": 0.0},
        {"sampling_kind": "propagation", "propagation_mode": "rollout", "x0_index": 0, "ordered_seed": 42, "sample_index": 0, "step_index": 1, "time_ns": 10.0},
        {"sampling_kind": "propagation", "propagation_mode": "rollout", "x0_index": 0, "ordered_seed": 42, "sample_index": 0, "step_index": 2, "time_ns": 20.0},
        {"sampling_kind": "propagation", "propagation_mode": "rollout", "x0_index": 0, "ordered_seed": 42, "sample_index": 1, "step_index": 0, "time_ns": 0.0},
        {"sampling_kind": "propagation", "propagation_mode": "rollout", "x0_index": 0, "ordered_seed": 42, "sample_index": 1, "step_index": 1, "time_ns": 10.0},
        {"sampling_kind": "propagation", "propagation_mode": "rollout", "x0_index": 0, "ordered_seed": 42, "sample_index": 1, "step_index": 2, "time_ns": 20.0},
    ]
    mds_payload = {
        "schema_name": "cm_bioemu2_mds",
        "schema_version": 1,
        "status": "available",
        "candidate_ids": cids,
        "coordinates": [
            {"candidate_id": cids[0], "x": 0.0, "y": 0.0, "cluster_id": 1},
            {"candidate_id": cids[1], "x": 0.5, "y": 0.1, "cluster_id": 2},
            {"candidate_id": cids[2], "x": 1.0, "y": 0.2, "cluster_id": 2},
            {"candidate_id": cids[3], "x": 0.0, "y": 0.0, "cluster_id": 1},
            {"candidate_id": cids[4], "x": -0.5, "y": -0.1, "cluster_id": 2},
            {"candidate_id": cids[5], "x": -1.0, "y": -0.2, "cluster_id": 3},  # singleton -> excluded
        ],
        "cluster_summary": {
            "clusters": [
                {"cluster_id": 1, "size": 2, "medoid_index": 0},
                {"cluster_id": 2, "size": 3, "medoid_index": 1},
                {"cluster_id": 3, "size": 1, "medoid_index": 5},
            ]
        },
    }

    req_id = str(uuid.uuid4())
    canonical_dir = _write_synthetic_ensemble(
        tmp_path,
        request_id=req_id,
        coords_list=[c0, c1, c2, c3, c4, c5],
        candidate_ids=cids,
        backend_coordinates_list=bcs,
        mds_payload=mds_payload,
    )

    result = bioemu2_rmsf.get_or_compute_bioemu2_rmsf(canonical_dir, request_id=req_id)
    assert result["schema_name"] == "bioemu2_rmsf"
    assert result["schema_version"] == 1
    assert result["status"] == "available"
    assert result["reason"] is None
    assert result["request_id"] == req_id
    assert result["atom_selection"] == "CA"
    assert result["units"] == "angstrom"
    assert result["alignment_method"] == "kabsch_ca_to_reference"
    assert result["reference_candidate_id"] == "cand_r0_s1"  # medoid of largest cluster (size 3)
    assert result["n_conformers"] == 6
    assert result["n_residues"] == n_res

    # Peak should be residue 20 (0-indexed 19, amplitude 4.2)
    assert result["summary"]["peak_seq_id"] == 20
    assert result["summary"]["peak_chain_id"] == "A"
    assert result["summary"]["max_rmsf_angstrom"] >= result["summary"]["mean_rmsf_angstrom"]

    # Rollouts
    assert [r["rollout_id"] for r in result["rollouts"]] == ["x0_s42_r0", "x0_s42_r1"]
    assert [r["label"] for r in result["rollouts"]] == [
        "Rollout 1 · seed 42",
        "Rollout 2 · seed 42",
    ]
    for r in result["rollouts"]:
        assert r["n_conformers"] == 3
        assert len(r["rmsf_angstrom"]) == n_res

    # Clusters (singleton cluster 3 excluded; cluster 1 identical x0 -> 0.0 RMSF)
    assert [c["cluster_id"] for c in result["clusters"]] == ["1", "2"]
    assert [c["label"] for c in result["clusters"]] == ["Cluster 1", "Cluster 2"]
    assert result["clusters"][0]["n_conformers"] == 2
    assert all(v == 0.0 for v in result["clusters"][0]["rmsf_angstrom"])
    assert result["clusters"][1]["n_conformers"] == 3
    assert max(result["clusters"][1]["rmsf_angstrom"]) > 0.5

    # Mobile regions: top 6 non-overlapping sorted descending by max_rmsf_angstrom
    mobile = result["mobile_regions"]
    assert 1 <= len(mobile) <= 6
    max_vals = [m["max_rmsf_angstrom"] for m in mobile]
    assert max_vals == sorted(max_vals, reverse=True)
    assert mobile[0]["peak_seq_id"] == 20
    # Verify pairwise non-overlapping intervals
    intervals = [(m["chain_id"], m["start_seq_id"], m["end_seq_id"]) for m in mobile]
    for i in range(len(intervals)):
        for j in range(i + 1, len(intervals)):
            if intervals[i][0] == intervals[j][0]:
                assert intervals[i][2] < intervals[j][1] or intervals[j][2] < intervals[i][1]

    # Verify atomic cache file landed
    cache_path = canonical_dir / "native" / BIOEMU2_RMSF_FILENAME
    assert cache_path.is_file()
    assert json.loads(cache_path.read_text(encoding="utf-8")) == result

    # Verify CSV serialization
    csv_text = bioemu2_rmsf.serialize_bioemu2_rmsf_csv(result)
    parsed_rows = list(csv.reader(io.StringIO(csv_text)))
    assert parsed_rows[0] == [
        "scope",
        "scope_id",
        "chain_id",
        "seq_id",
        "res_name",
        "rmsf_angstrom",
        "n_conformers",
    ]
    expected_data_rows = n_res * (1 + len(result["rollouts"]) + len(result["clusters"]))
    assert len(parsed_rows) - 1 == expected_data_rows
    scopes = {(row[0], row[1]) for row in parsed_rows[1:]}
    assert scopes == {
        ("all", "all"),
        ("rollout", "x0_s42_r0"),
        ("rollout", "x0_s42_r1"),
        ("cluster", "1"),
        ("cluster", "2"),
    }


def test_insufficient_conformers_and_no_common_ca_atoms(tmp_path: Path) -> None:
    req_id = str(uuid.uuid4())
    base = _chiral_symmetric_anchor_coords()
    canonical_dir = _write_synthetic_ensemble(
        tmp_path / "one_conf",
        request_id=req_id,
        coords_list=[base],
        candidate_ids=["only_one"],
        backend_coordinates_list=[{"ordered_seed": 42, "sample_index": 0}],
    )
    res = bioemu2_rmsf.get_or_compute_bioemu2_rmsf(canonical_dir, request_id=req_id)
    assert res["status"] == "insufficient_conformers"
    assert res["reason"] == "requires_at_least_2_conformers"
    assert res["summary"] is None
    assert res["n_conformers"] == 1
    assert res["n_residues"] == 0
    assert res["residues"] == []
    assert res["rollouts"] == []
    assert res["clusters"] == []
    assert res["mobile_regions"] == []

    # CSV for non-available returns header only
    csv_lines = bioemu2_rmsf.serialize_bioemu2_rmsf_csv(res).strip().splitlines()
    assert csv_lines == ["scope,scope_id,chain_id,seq_id,res_name,rmsf_angstrom,n_conformers"]

    # Disjoint chains => no_common_ca_atoms
    cif_a = _build_mmcif([("A", "A", 1, 1, "ALA", 0.0, 0.0, 0.0)])
    cif_b = _build_mmcif([("B", "B", 1, 1, "GLY", 1.0, 0.0, 0.0)])
    disjoint = bioemu2_rmsf.compute_bioemu2_rmsf_from_conformers(
        request_id=req_id,
        conformers=[
            bioemu2_rmsf.ParsedConformer("a", bioemu2_rmsf.parse_mmcif_ca_atoms(cif_a), {}, 0),
            bioemu2_rmsf.ParsedConformer("b", bioemu2_rmsf.parse_mmcif_ca_atoms(cif_b), {}, 1),
        ],
    )
    assert disjoint["status"] == "unavailable"
    assert disjoint["reason"] == "no_common_ca_atoms"
    assert disjoint["summary"] is None
    assert disjoint["residues"] == []


@pytest.mark.asyncio
async def test_http_bioemu2_rmsf_route_cache_recompute_csv_and_status_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BMS_CM_AUTHORIZATION_ENABLED", raising=False)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    app = FastAPI()
    app.include_router(cm_router.router)

    async def _override_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session

    req_ok = str(uuid.uuid4())
    req_other_backend = str(uuid.uuid4())
    req_running = str(uuid.uuid4())
    req_missing_cifs = str(uuid.uuid4())
    req_single = str(uuid.uuid4())
    req_readonly = str(uuid.uuid4())

    base = _chiral_symmetric_anchor_coords()
    conf_pos = base.copy()
    conf_pos[4, 2] += 2.0
    conf_neg = base.copy()
    conf_neg[4, 2] -= 2.0

    ok_dir = tmp_path / "job_ok"
    ok_canonical = _write_synthetic_ensemble(
        ok_dir,
        request_id=req_ok,
        coords_list=[conf_pos, conf_neg],
        candidate_ids=["c_0", "c_1"],
        backend_coordinates_list=[
            {"sampling_kind": "propagation", "propagation_mode": "rollout", "x0_index": 0, "ordered_seed": 7, "sample_index": 0, "step_index": 0, "time_ns": 0.0},
            {"sampling_kind": "propagation", "propagation_mode": "rollout", "x0_index": 0, "ordered_seed": 7, "sample_index": 0, "step_index": 1, "time_ns": 10.0},
        ],
    )

    missing_dir = tmp_path / "job_missing"
    missing_canonical = _write_synthetic_ensemble(
        missing_dir,
        request_id=req_missing_cifs,
        coords_list=[conf_pos, conf_neg],
        candidate_ids=["m_0", "m_1"],
        backend_coordinates_list=[{}, {}],
    )
    for cif_file in (missing_canonical / "native" / "conformers").glob("*.cif"):
        cif_file.unlink()

    single_dir = tmp_path / "job_single"
    _write_synthetic_ensemble(
        single_dir,
        request_id=req_single,
        coords_list=[conf_pos],
        candidate_ids=["s_0"],
        backend_coordinates_list=[{}],
    )

    ro_dir = tmp_path / "job_ro"
    ro_canonical = _write_synthetic_ensemble(
        ro_dir,
        request_id=req_readonly,
        coords_list=[conf_pos, conf_neg],
        candidate_ids=["ro_0", "ro_1"],
        backend_coordinates_list=[{}, {}],
    )

    principal = cm_router.cm_submission._PERSONAL_WORKFLOW_PRINCIPAL
    async with session_factory() as session:
        for idx, (rid, backend, status, out_dir) in enumerate(
            [
                (req_ok, BIOEMU2_BACKEND, "completed", str(ok_dir)),
                (req_other_backend, "protenix_v2_ensemble", "completed", str(ok_dir)),
                (req_running, BIOEMU2_BACKEND, "running", str(ok_dir)),
                (req_missing_cifs, BIOEMU2_BACKEND, "completed", str(missing_dir)),
                (req_single, BIOEMU2_BACKEND, "completed", str(single_dir)),
                (req_readonly, BIOEMU2_BACKEND, "completed", str(ro_dir)),
            ]
        ):
            jid = str(uuid.uuid4())
            session.add(
                Job(
                    id=jid,
                    name=f"cm-{idx}",
                    model_id="conformational_mapping",
                    mode=backend,
                    params={},
                    status=status,
                    queue_status=status,
                    output_dir=out_dir,
                )
            )
            session.add(
                ConformationalMappingRequest(
                    request_id=rid,
                    job_id=jid,
                    principal_id=principal,
                    backend=backend,
                    status=status,
                    request_sha256=f"{idx:064x}",
                    coordinate_plan_sha256=f"{idx + 100:064x}",
                    resume_key=f"{idx + 200:064x}",
                    result_contract_id="cm_v1",
                    request_json={},
                    coordinate_plan_json={},
                    progress_json={},
                )
            )
        await session.commit()

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Missing request -> 404
            resp_404 = await client.get(f"/api/conformational-mapping/requests/{uuid.uuid4()}/bioemu2/rmsf")
            assert resp_404.status_code == 404

            # 2. Non-BioEmu2 backend -> 200 unavailable
            resp_other = await client.get(f"/api/conformational-mapping/requests/{req_other_backend}/bioemu2/rmsf")
            assert resp_other.status_code == 200
            assert resp_other.json()["status"] == "unavailable"
            assert resp_other.json()["reason"] == "not_bioemu2_ensemble"

            # 3. Running / incomplete BioEmu2 request -> 200 unavailable
            resp_run = await client.get(f"/api/conformational-mapping/requests/{req_running}/bioemu2/rmsf")
            assert resp_run.status_code == 200
            assert resp_run.json()["status"] == "unavailable"
            assert resp_run.json()["reason"] == "request_not_completed"

            # 4. Missing conformer CIFs -> 200 unavailable
            resp_missing = await client.get(f"/api/conformational-mapping/requests/{req_missing_cifs}/bioemu2/rmsf")
            assert resp_missing.status_code == 200
            assert resp_missing.json()["status"] == "unavailable"
            assert resp_missing.json()["reason"] == "conformer_structures_missing"

            # 5. Single conformer -> 200 insufficient_conformers
            resp_single = await client.get(f"/api/conformational-mapping/requests/{req_single}/bioemu2/rmsf")
            assert resp_single.status_code == 200
            single_body = resp_single.json()
            assert single_body["status"] == "insufficient_conformers"
            assert single_body["reason"] == "requires_at_least_2_conformers"
            assert single_body["summary"] is None
            assert single_body["residues"] == []

            # 6. Full BioEmu2 request -> computes, caches atomically, hits cache, recomputes on demand
            compute_calls = 0
            real_compute = bioemu2_rmsf.compute_bioemu2_rmsf_for_result_dir

            def _spy_compute(*args: Any, **kwargs: Any) -> dict[str, Any]:
                nonlocal compute_calls
                compute_calls += 1
                return real_compute(*args, **kwargs)

            monkeypatch.setattr(bioemu2_rmsf, "compute_bioemu2_rmsf_for_result_dir", _spy_compute)

            resp1 = await client.get(f"/api/conformational-mapping/requests/{req_ok}/bioemu2/rmsf")
            assert resp1.status_code == 200
            body1 = resp1.json()
            assert body1["status"] == "available"
            assert body1["n_conformers"] == 2
            assert body1["n_residues"] == 10
            assert math.isclose(body1["summary"]["max_rmsf_angstrom"], 1.8, abs_tol=1e-6)
            assert compute_calls == 1

            cache_file = ok_canonical / "native" / BIOEMU2_RMSF_FILENAME
            assert cache_file.is_file()

            # Cache hit when recompute=false
            resp2 = await client.get(f"/api/conformational-mapping/requests/{req_ok}/bioemu2/rmsf")
            assert resp2.status_code == 200
            assert resp2.json() == body1
            assert compute_calls == 1

            # Force recompute=true
            resp3 = await client.get(f"/api/conformational-mapping/requests/{req_ok}/bioemu2/rmsf?recompute=true")
            assert resp3.status_code == 200
            assert resp3.json() == body1
            assert compute_calls == 2

            # Corrupt cache is recovered cleanly on recompute=false
            cache_file.write_text("{corrupt json", encoding="utf-8")
            resp4 = await client.get(f"/api/conformational-mapping/requests/{req_ok}/bioemu2/rmsf")
            assert resp4.status_code == 200
            assert resp4.json() == body1
            assert compute_calls == 3
            assert json.loads(cache_file.read_text(encoding="utf-8")) == body1

            # 7. CSV response format
            resp_csv = await client.get(f"/api/conformational-mapping/requests/{req_ok}/bioemu2/rmsf?format=csv")
            assert resp_csv.status_code == 200
            assert resp_csv.headers["content-type"].startswith("text/csv")
            assert "attachment;" in resp_csv.headers.get("content-disposition", "")
            rows = list(csv.reader(io.StringIO(resp_csv.text)))
            assert rows[0] == list(bioemu2_rmsf.BIOEMU2_RMSF_CSV_COLUMNS)
            assert len(rows) == 1 + 10 * 2  # all + 1 rollout (x0_s7_r0)

            # 8. Read-only native directory (PermissionError on cache write) still succeeds
            def _deny_temp(*_args: Any, **_kwargs: Any) -> Any:
                raise PermissionError("read-only filesystem")

            with monkeypatch.context() as mp:
                mp.setattr(bioemu2_rmsf.tempfile, "NamedTemporaryFile", _deny_temp)
                resp_ro = await client.get(f"/api/conformational-mapping/requests/{req_readonly}/bioemu2/rmsf")
                assert resp_ro.status_code == 200
                assert resp_ro.json()["status"] == "available"
                assert not (ro_canonical / "native" / BIOEMU2_RMSF_FILENAME).exists()
    finally:
        await engine.dispose()


def test_mobile_regions_cap_at_6_multichain_and_zero_variance() -> None:
    # Zero-variance rigid structure -> no mobile regions
    rigid = [
        {"chain_id": "A", "seq_id": i, "res_name": "ALA", "rmsf_angstrom": 0.0}
        for i in range(1, 11)
    ]
    assert bioemu2_rmsf.detect_mobile_regions(rigid) == []

    # 8 distinct high-RMSF windows across chains A and B; verify chain boundary split and top-6 cap
    residues: list[dict[str, Any]] = []
    peaks = {2: 1.6, 8: 2.8, 14: 3.9, 20: 2.1, 26: 4.5, 32: 1.9, 40: 3.3}
    for seq in range(1, 41):
        residues.append(
            {"chain_id": "A", "seq_id": seq, "res_name": "GLY", "rmsf_angstrom": peaks.get(seq, 0.2)}
        )
    # Chain B starts at seq 41 (immediately after high-RMSF A:40) to prove chain boundary does not merge
    residues.append({"chain_id": "B", "seq_id": 41, "res_name": "PRO", "rmsf_angstrom": 4.1})
    residues.append({"chain_id": "B", "seq_id": 42, "res_name": "SER", "rmsf_angstrom": 3.7})

    regions = bioemu2_rmsf.detect_mobile_regions(residues)
    assert len(regions) == 6
    assert [r["max_rmsf_angstrom"] for r in regions] == [4.5, 4.1, 3.9, 3.3, 2.8, 2.1]
    assert regions[0]["chain_id"] == "A" and regions[0]["peak_seq_id"] == 26
    assert regions[1]["chain_id"] == "B" and regions[1]["start_seq_id"] == 41 and regions[1]["end_seq_id"] == 42
    assert regions[3]["chain_id"] == "A" and regions[3]["start_seq_id"] == 40 and regions[3]["end_seq_id"] == 40


def test_readonly_real_persisted_2375507f_ensemble() -> None:
    """Read-only verification against real persisted 1UBQ BioEmu2 rollout ensemble when present on host."""
    raw_dir = os.environ.get("BMS_REAL_BIOEMU2_RESULT_DIR", "").strip()
    if not raw_dir:
        pytest.skip("BMS_REAL_BIOEMU2_RESULT_DIR not set")
    job_dir = Path(raw_dir)
    if not job_dir.is_dir():
        pytest.skip("real persisted BioEmu2 result directory not present")

    canonical_dir = bioemu2_rmsf.resolve_bioemu2_canonical_result_dir(job_dir)
    assert canonical_dir is not None
    cache_path = canonical_dir / "native" / BIOEMU2_RMSF_FILENAME
    existed_before = cache_path.exists()

    # Strictly read-only: never write into persisted result dir
    payload = bioemu2_rmsf.compute_bioemu2_rmsf_for_result_dir(
        canonical_dir,
        request_id="2375507f-ca48-42b3-b01b-89d55a7011fe",
    )
    assert cache_path.exists() == existed_before
    assert payload["status"] == "available"
    assert payload["n_conformers"] == 6
    assert payload["n_residues"] == 76
    assert payload["summary"]["mean_rmsf_angstrom"] > 0.0
    assert payload["summary"]["max_rmsf_angstrom"] > payload["summary"]["mean_rmsf_angstrom"]
    assert len(payload["rollouts"]) == 2
    assert len(payload["clusters"]) == 2
    assert 1 <= len(payload["mobile_regions"]) <= 6
