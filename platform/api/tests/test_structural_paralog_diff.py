"""Tests for R2 (Per-Seed Contact Persistence & Crosswalked Paralog Diff) and R3 (Outgroup Polarity)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
import gemmi
import httpx
import numpy as np
import pyarrow.parquet as pq
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, Design, Job, get_session
from routers import analytics as analytics_router
from services import analysis_subprocess as worker
from services.stats_toolkit_client import (
    DEFAULT_BMS_WORKSPACE_NAME,
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    clear_workspace_cache,
)
from services.structural_cross_analysis import (
    compute_job_contact_persistence,
    compute_model_interchain_contacts,
)


def _make_residue_atoms(
    ca_pos: tuple[float, float, float],
    aa3: str,
    sidechain_tip: tuple[float, float, float] | None = None,
) -> dict[str, np.ndarray]:
    ca = np.asarray(ca_pos, dtype=np.float64)
    atoms: dict[str, np.ndarray] = {
        "N": ca + np.array([-1.2, 0.0, 0.0], dtype=np.float64),
        "CA": ca,
        "C": ca + np.array([1.2, 0.0, 0.0], dtype=np.float64),
        "O": ca + np.array([1.2, 1.2, 0.0], dtype=np.float64),
    }
    if sidechain_tip is not None:
        tip = np.asarray(sidechain_tip, dtype=np.float64)
        atoms["CB"] = ca + 0.5 * (tip - ca)
        if aa3 == "ASP":
            atoms["OD1"] = tip
            atoms["OD2"] = tip + np.array([0.0, 0.0, 0.8], dtype=np.float64)
        elif aa3 == "GLU":
            atoms["OE1"] = tip
            atoms["OE2"] = tip + np.array([0.0, 0.0, 0.8], dtype=np.float64)
        elif aa3 == "LYS":
            atoms["NZ"] = tip
        elif aa3 == "ARG":
            atoms["NH1"] = tip
            atoms["NH2"] = tip + np.array([0.0, 0.0, 0.8], dtype=np.float64)
        elif aa3 == "HIS":
            atoms["NE2"] = tip
        else:
            atoms["CB"] = tip
    elif aa3 != "GLY":
        atoms["CB"] = ca + np.array([0.0, -1.5, 0.0], dtype=np.float64)
    return atoms


def _write_complex_mmcif(
    path: Path,
    *,
    chain_a_id: str = "A",
    chain_b_id: str | None = "B",
    chain_a_spec: list[tuple[int, str, dict[str, np.ndarray]]],
    chain_b_spec: list[tuple[int, str, dict[str, np.ndarray]]] | None = None,
    plddt: float = 90.0,
) -> Path:
    st = gemmi.Structure()
    st.name = path.stem
    model = gemmi.Model("1")

    def _add_chain(cid: str, spec: list[tuple[int, str, dict[str, np.ndarray]]]) -> None:
        ch = gemmi.Chain(cid)
        for res_num, aa3, atom_map in spec:
            res = gemmi.Residue()
            res.name = aa3
            res.seqid = gemmi.SeqId(int(res_num), " ")
            for aname, coord in atom_map.items():
                atom = gemmi.Atom()
                atom.name = aname
                atom.element = gemmi.Element(aname[0])
                atom.pos = gemmi.Position(float(coord[0]), float(coord[1]), float(coord[2]))
                atom.occ = 1.0
                atom.b_iso = float(plddt)
                res.add_atom(atom)
            ch.add_residue(res)
        model.add_chain(ch)

    _add_chain(chain_a_id, chain_a_spec)
    if chain_b_id is not None and chain_b_spec:
        _add_chain(chain_b_id, chain_b_spec)
    st.add_model(model)
    st.setup_entities()
    st.assign_label_seq_id()
    path.parent.mkdir(parents=True, exist_ok=True)
    st.make_mmcif_document().write_file(str(path))
    return path


def _build_synthetic_complex(
    path: Path,
    *,
    rec_start: int = 1,
    chain_a_id: str = "A",
    chain_b_id: str = "B",
    active_slots: set[int],
    salt_bridge_slots: set[int] | None = None,
    jitter_z: float = 0.0,
) -> Path:
    """Build an 8-residue receptor + 8-residue partner complex where each slot i (0..7)
    can be toggled in/out of contact (and salt-bridge distance) independently.
    """
    sb_slots = set(salt_bridge_slots or set())
    rec_aas = ["ALA", "ASP", "ALA", "GLU", "ALA", "ASP", "ALA", "ALA"]
    part_aas = ["LYS", "ARG", "HIS", "LEU", "VAL", "ALA", "ALA", "ALA"]

    # Slot-to-partner mapping: slot 1->1(LYS), slot 3->2(ARG), slot 5->3(HIS), slot 6->4(LEU), slot 7->5(VAL)
    slot_to_partner_idx = {1: 0, 3: 1, 5: 2, 6: 3, 7: 4}
    partner_idx_to_slot = {v: k for k, v in slot_to_partner_idx.items()}

    chain_a_spec: list[tuple[int, str, dict[str, np.ndarray]]] = []
    for i, aa3 in enumerate(rec_aas):
        x = float(i * 15.0)
        ca = (x, 0.0, jitter_z)
        tip = (x, 2.5, jitter_z) if i in slot_to_partner_idx else None
        chain_a_spec.append((rec_start + i, aa3, _make_residue_atoms(ca, aa3, sidechain_tip=tip)))

    chain_b_spec: list[tuple[int, str, dict[str, np.ndarray]]] = []
    for p_idx, aa3 in enumerate(part_aas):
        if p_idx in partner_idx_to_slot:
            slot = partner_idx_to_slot[p_idx]
            x = float(slot * 15.0)
            if slot in active_slots:
                if slot in sb_slots:
                    # Sidechain tip at y=5.5 -> distance 3.0 A from receptor tip at y=2.5 (salt bridge + contact)
                    tip_y = 5.5
                    ca_y = 8.0
                else:
                    # Sidechain tip at y=6.7 -> distance 4.2 A (contact <= 4.5 A, NOT salt bridge <= 4.0 A)
                    tip_y = 6.7
                    ca_y = 9.2
            else:
                # Far away (y=25.0 -> distance > 20 A)
                tip_y = 25.0
                ca_y = 27.5
            ca = (x, ca_y, jitter_z)
            tip = (x, tip_y, jitter_z)
        else:
            x = float(p_idx * 15.0)
            ca = (x, 30.0, jitter_z)
            tip = None
        chain_b_spec.append((p_idx + 1, aa3, _make_residue_atoms(ca, aa3, sidechain_tip=tip)))

    return _write_complex_mmcif(
        path,
        chain_a_id=chain_a_id,
        chain_b_id=chain_b_id,
        chain_a_spec=chain_a_spec,
        chain_b_spec=chain_b_spec,
    )


class _MockToolkitServer:
    def __init__(self) -> None:
        self.imports: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self._seq = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={
                "offset": 0,
                "limit": 100,
                "workspaces": [{"workspace_id": "ws_pdiff", "name": DEFAULT_BMS_WORKSPACE_NAME, "status": "active"}],
            })
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            self._seq += 1
            self.imports.append({"url": str(request.url), "content_type": request.headers.get("content-type")})
            return httpx.Response(201, json={
                "dataset_version_id": f"dsv_{self._seq}",
                "workspace_id": "ws_pdiff",
                "name": f"paralog_diff_{self._seq}",
                "columns": [],
            })
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            self._seq += 1
            body = json.loads(request.content.decode("utf-8"))
            tool_id = body["tool_id"]
            self.runs.append(body)
            inputs = body.get("inputs") or {}
            if tool_id == "multivariate.distance_clustering":
                dmat = np.asarray(inputs["distance_matrix"], dtype=np.float64)
                n = int(dmat.shape[0])
                medoid_idx = int(np.argmin(np.sum(dmat, axis=1)))
                result = {
                    "n_items": n,
                    "clusters": [{"cluster_id": 1, "size": n, "medoid_index": medoid_idx, "member_indices": list(range(n))}],
                    "method_version": "1.0.0",
                }
            elif tool_id == "descriptive.summary":
                cols_out: dict[str, Any] = {}
                for cname, vals in (inputs.get("columns") or {}).items():
                    arr = np.asarray([float(v) for v in vals], dtype=np.float64)
                    q1, med, q3 = np.percentile(arr, [25.0, 50.0, 75.0])
                    cols_out[cname] = {
                        "count": int(arr.size),
                        "mean": float(np.mean(arr)),
                        "std": float(np.std(arr, ddof=1)) if arr.size > 1 else 0.0,
                        "median": float(med),
                        "q1": float(q1),
                        "q3": float(q3),
                        "iqr": float(q3 - q1),
                        "min": float(np.min(arr)),
                        "max": float(np.max(arr)),
                    }
                result = {"columns": cols_out, "method_version": "1.0.0"}
            else:
                return httpx.Response(404, json={"detail": f"Unknown tool {tool_id}"})
            return httpx.Response(200, json={
                "run_id": f"st_run_{self._seq}",
                "workspace_id": "ws_pdiff",
                "tool_id": tool_id,
                "tool_version": "1.0.0",
                "status": "completed",
                "result": result,
            })
        return httpx.Response(404, json={"detail": "not found"})


async def _setup_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    db_path = tmp_path / "paralog_diff_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    cache_dir = tmp_path / "analysis_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    sci_dir = tmp_path / "scientific_artifacts"
    sci_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(worker, "async_session", factory)
    monkeypatch.setattr("paths.get_analysis_cache_dir", lambda: cache_dir)
    monkeypatch.setattr("services.analysis_runs.get_analysis_cache_dir", lambda: cache_dir)
    monkeypatch.setenv("BMS_SCIENTIFIC_ARTIFACT_ROOT", str(sci_dir))

    app = FastAPI()
    app.include_router(analytics_router.router, prefix="/api/analytics")

    async def _override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    return factory, engine, app


def test_per_seed_contact_persistence_and_chain_agnosticism(tmp_path: Path) -> None:
    """Verify seed grouping, per-model fallback, salt bridges, and arbitrary chain IDs."""
    # Seed 1 (2 samples), Seed 2 (1 sample), Seed 3 (1 sample) -> seeds_total == 3
    p1_s0 = _build_synthetic_complex(tmp_path / "s1_0.cif", chain_a_id="X", chain_b_id="Y", active_slots={1, 3}, salt_bridge_slots={1, 3})
    p1_s1 = _build_synthetic_complex(tmp_path / "s1_1.cif", chain_a_id="X", chain_b_id="Y", active_slots={1}, salt_bridge_slots={1})
    p2_s0 = _build_synthetic_complex(tmp_path / "s2_0.cif", chain_a_id="X", chain_b_id="Y", active_slots={1, 3}, salt_bridge_slots={1})
    p3_s0 = _build_synthetic_complex(tmp_path / "s3_0.cif", chain_a_id="X", chain_b_id="Y", active_slots={1}, salt_bridge_slots={1})

    designs = [
        Design(id="d1", job_id="j1", name="seed-1_sample-0", pdb_path=str(p1_s0), provenance={"seed": 1, "sample": 0}),
        Design(id="d2", job_id="j1", name="seed-1_sample-1", pdb_path=str(p1_s1), provenance={"seed": 1, "sample": 1}),
        Design(id="d3", job_id="j1", name="seed-2_sample-0", pdb_path=str(p2_s0), provenance={"seed": 2, "sample": 0}),
        Design(id="d4", job_id="j1", name="seed-3_sample-0", pdb_path=str(p3_s0), provenance={"seed": 3, "sample": 0}),
    ]
    # Omit receptor_chain / partner_chain -> auto-resolves to first two polymer chains (X, Y)
    rows, chains = compute_job_contact_persistence(designs)
    assert chains == ("X", "Y")
    by_key = {(r["res_a"], r["res_b"], r["interaction_type"]): r for r in rows}

    # Slot 1 (res_a=2, res_b=1, ASP-LYS): present in 3/3 seeds as both contact & salt_bridge
    assert by_key[(2, 1, "contact")]["seeds_total"] == 3
    assert by_key[(2, 1, "contact")]["seeds_present"] == 3
    assert by_key[(2, 1, "contact")]["persistence"] == 1.0
    assert by_key[(2, 1, "salt_bridge")]["persistence"] == 1.0
    assert by_key[(2, 1, "salt_bridge")]["res_a_name"] == "ASP"
    assert by_key[(2, 1, "salt_bridge")]["res_b_name"] == "LYS"

    # Slot 3 (res_a=4, res_b=2, GLU-ARG): contact in 2/3 seeds (s1 + s2), salt bridge in 1/3 seeds (s1 only)
    assert by_key[(4, 2, "contact")]["seeds_present"] == 2
    assert by_key[(4, 2, "contact")]["persistence"] == pytest.approx(2.0 / 3.0, abs=1e-4)
    assert by_key[(4, 2, "salt_bridge")]["seeds_present"] == 1
    assert by_key[(4, 2, "salt_bridge")]["persistence"] == pytest.approx(1.0 / 3.0, abs=1e-4)

    # Per-model fallback when no seed metadata is present
    seedless = [
        Design(id="m1", job_id="j2", name="model_a", pdb_path=str(p1_s0)),
        Design(id="m2", job_id="j2", name="model_b", pdb_path=str(p3_s0)),
    ]
    rows_fb, _ = compute_job_contact_persistence(seedless)
    fb_key = {(r["res_a"], r["res_b"], r["interaction_type"]): r for r in rows_fb}
    assert fb_key[(4, 2, "contact")]["seeds_total"] == 2
    assert fb_key[(4, 2, "contact")]["seeds_present"] == 1
    assert fb_key[(4, 2, "contact")]["persistence"] == 0.5

    # Single-chain monomer -> empty contacts, no exception
    mono = _write_complex_mmcif(
        tmp_path / "monomer.cif",
        chain_a_id="A",
        chain_b_id=None,
        chain_a_spec=[(1, "ALA", _make_residue_atoms((0.0, 0.0, 0.0), "ALA"))],
    )
    c_pairs, sb_pairs, _, _ = compute_model_interchain_contacts(mono)
    assert c_pairs == set()
    assert sb_pairs == set()


@pytest.mark.asyncio
async def test_crosswalked_paralog_diff_3way_outgroup_polarity_and_stats_toolkit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end API test: crosswalked paralog diff, gained/lost salt bridges, R3 outgroup polarity, PAE/SASA, Mol* scalars, Stats Toolkit export."""
    clear_workspace_cache()
    factory, engine, app = await _setup_env(monkeypatch, tmp_path)
    mock_server = _MockToolkitServer()
    client = StatsToolkitClient(
        base_url="http://mock-stats-toolkit",
        transport=httpx.MockTransport(mock_server.handler),
    )
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **kw: client)

    try:
        # Paralog A (rec_start=1, crosswalked 1..8 -> 101..108):
        #   slot 1 (ref 102, p=1): salt_bridge 3/3 (1.0)
        #   slot 3 (ref 104, p=2): salt_bridge 3/3 (1.0)
        #   slot 5 (ref 106, p=3): absent (0.0)
        #   slot 6 (ref 107, p=4): contact 3/3 (1.0)
        #   slot 7 (ref 108, p=5): contact 3/3 (1.0)
        a_paths = [
            _build_synthetic_complex(tmp_path / f"a_s{s}.cif", rec_start=1, active_slots={1, 3, 6, 7}, salt_bridge_slots={1, 3}, jitter_z=0.05 * s)
            for s in (1, 2, 3)
        ]
        # Paralog B (rec_start=11, crosswalked 11..18 -> 101..108):
        #   slot 1 (ref 102, p=1): salt_bridge 3/3 (1.0) -> retained, ancestral_retained
        #   slot 3 (ref 104, p=2): absent (0.0)          -> lost (+lost_salt_bridge), derived_b
        #   slot 5 (ref 106, p=3): salt_bridge 3/3 (1.0) -> gained (+gained_salt_bridge), derived_b
        #   slot 6 (ref 107, p=4): absent (0.0)          -> lost, derived_a (outgroup=0.0, B matches outgroup)
        #   slot 7 (ref 108, p=5): contact 2/3 (0.6667)  -> reduced, divergent_both (outgroup=0.0, both A=1.0 & B=0.67 differ)
        b_slots = [{1, 5, 7}, {1, 5, 7}, {1, 5}]
        b_paths = [
            _build_synthetic_complex(tmp_path / f"b_s{s}.cif", rec_start=11, active_slots=b_slots[s - 1], salt_bridge_slots={1, 5}, jitter_z=0.05 * s)
            for s in (1, 2, 3)
        ]
        # Outgroup (rec_start=21, crosswalked 21..28 -> 101..108):
        #   slot 1 (ref 102, p=1): salt_bridge 2/2 (1.0)
        #   slot 3 (ref 104, p=2): salt_bridge 2/2 (1.0)
        #   slots 5, 6, 7: absent (0.0)
        out_paths = [
            _build_synthetic_complex(tmp_path / f"out_s{s}.cif", rec_start=21, active_slots={1, 3}, salt_bridge_slots={1, 3}, jitter_z=0.05 * s)
            for s in (1, 2)
        ]

        # 16x16 PAE matrices (8 receptor + 8 partner residues)
        pae_a = [[2.0 for _ in range(16)] for _ in range(16)]
        pae_b = [[6.0 for _ in range(16)] for _ in range(16)]

        async with factory() as session:
            session.add_all([
                Job(id="job_a", name="ParalogA", model_id="boltz", mode="complex", params={}, status="completed"),
                Job(id="job_b", name="ParalogB", model_id="boltz", mode="complex", params={}, status="completed"),
                Job(id="job_out", name="Outgroup", model_id="boltz", mode="complex", params={}, status="completed"),
            ])
            for idx, p in enumerate(a_paths, start=1):
                session.add(Design(id=f"da_{idx}", job_id="job_a", name=f"seed-{idx}_sample-0", pdb_path=str(p), plddt_overall=90.0, provenance={"seed": idx, "sample": 0}, pae_matrix=pae_a))
            for idx, p in enumerate(b_paths, start=1):
                session.add(Design(id=f"db_{idx}", job_id="job_b", name=f"seed-{idx}_sample-0", pdb_path=str(p), plddt_overall=90.0, provenance={"seed": idx, "sample": 0}, pae_matrix=pae_b))
            for idx, p in enumerate(out_paths, start=1):
                session.add(Design(id=f"do_{idx}", job_id="job_out", name=f"seed-{idx}_sample-0", pdb_path=str(p), plddt_overall=90.0, provenance={"seed": idx, "sample": 0}))
            await session.commit()

        crosswalk = {
            "job_a": {str(1 + i): 101 + i for i in range(8)},
            "job_b": {str(11 + i): 101 + i for i in range(8)},
            "job_out": {str(21 + i): 101 + i for i in range(8)},
        }

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            post = await api.post("/api/analytics/structural-cross-analysis", json={
                "job_ids": ["job_a", "job_b", "job_out"],
                "residue_crosswalk": crosswalk,
                "compute_contact_persistence": True,
                "contact_distance_cutoff_angstrom": 4.5,
                "paralog_diff_pair": {
                    "job_a_id": "job_a",
                    "job_b_id": "job_b",
                    "outgroup_job_id": "job_out",
                },
            })
            assert post.status_code == 202
            run_id = post.json()["run_id"]
            assert await worker._async_main(run_id) == 0

            get_resp = await api.get(f"/api/analytics/structural-cross-analysis/{run_id}")
            assert get_resp.status_code == 200
            data = get_resp.json()

            assert data["status"] == "completed"
            assert set(data["contact_persistence"].keys()) == {"job_a", "job_b", "job_out"}

            pdiff = data["paralog_diff"]
            assert pdiff is not None
            assert pdiff["job_a_id"] == "job_a"
            assert pdiff["job_b_id"] == "job_b"
            assert pdiff["outgroup_job_id"] == "job_out"

            diffs = {(d["ref_pos"], d["partner_pos"], d["interaction_type"]): d for d in pdiff["contact_diffs"]}

            # 102-1: retained, ancestral_retained
            assert diffs[(102, 1, "salt_bridge")]["status"] == "retained"
            assert diffs[(102, 1, "salt_bridge")]["polarity"] == "ancestral_retained"
            assert diffs[(102, 1, "contact")]["status"] == "retained"
            assert diffs[(102, 1, "contact")]["polarity"] == "ancestral_retained"

            # 104-2: lost salt bridge, derived_b
            assert diffs[(104, 2, "salt_bridge")]["status"] == "lost"
            assert diffs[(104, 2, "salt_bridge")]["polarity"] == "derived_b"
            assert diffs[(104, 2, "salt_bridge")]["delta_persistence"] == -1.0

            # 106-3: gained salt bridge, derived_b
            assert diffs[(106, 3, "salt_bridge")]["status"] == "gained"
            assert diffs[(106, 3, "salt_bridge")]["polarity"] == "derived_b"
            assert diffs[(106, 3, "salt_bridge")]["delta_persistence"] == 1.0

            # 107-4: lost contact, derived_a (B matches outgroup=0.0, A=1.0 differs)
            assert diffs[(107, 4, "contact")]["status"] == "lost"
            assert diffs[(107, 4, "contact")]["polarity"] == "derived_a"

            # 108-5: reduced contact, divergent_both (outgroup=0.0, A=1.0, B=0.6667)
            assert diffs[(108, 5, "contact")]["status"] == "reduced"
            assert diffs[(108, 5, "contact")]["polarity"] == "divergent_both"
            assert diffs[(108, 5, "contact")]["delta_persistence"] == pytest.approx(-1.0 / 3.0, abs=1e-4)

            # Summary counts
            summary = pdiff["summary"]
            assert summary["retained_contacts"] == 1
            assert summary["gained_contacts"] == 1
            assert summary["lost_contacts"] == 2
            assert summary["gained_salt_bridges"] == 1
            assert summary["lost_salt_bridges"] == 1

            # Residue deltas & Mol* diff scalars
            res_deltas = {r["ref_pos"]: r for r in pdiff["residue_deltas"]}
            assert res_deltas[104]["delta_contact_persistence"] == -1.0
            assert res_deltas[106]["delta_contact_persistence"] == 1.0
            assert res_deltas[104]["delta_interface_pae"] == pytest.approx(4.0, abs=1e-4)
            assert res_deltas[104]["delta_sasa"] is not None
            assert res_deltas[107]["polarity"] == "derived_a"
            assert res_deltas[108]["polarity"] == "divergent_both"

            molstar = pdiff["molstar_diff_values"]
            assert molstar["102"] == 0.0
            assert molstar["104"] == -1.0
            assert molstar["106"] == 1.0
            assert molstar["107"] == -1.0
            assert molstar["108"] == pytest.approx(-1.0 / 3.0, abs=1e-4)

            # Parquet artifact & Stats Toolkit export
            pdiff_pq = Path(data["parquet_artifacts"]["paralog_diff"]["path"])
            assert pdiff_pq.exists()
            tbl = pq.read_table(pdiff_pq)
            assert tbl.num_rows == len(pdiff["contact_diffs"])
            assert pdiff["stats_toolkit_dataset"]["dataset_version_id"] is not None
            assert pdiff["delta_persistence_summary"] is not None
            assert len(mock_server.imports) >= 1
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_paralog_diff_graceful_degradation_single_seed_no_pae_no_outgroup_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No refusal gates: 1 model/seed, no PAE, no outgroup, offline Stats Toolkit, plus invalid-pair 400 check."""
    clear_workspace_cache()
    factory, engine, app = await _setup_env(monkeypatch, tmp_path)

    def _offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Stats Toolkit offline", request=request)

    offline_client = StatsToolkitClient(
        base_url="http://offline-stats-toolkit",
        transport=httpx.MockTransport(_offline_handler),
    )
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **kw: offline_client)

    try:
        pa = _build_synthetic_complex(tmp_path / "single_a.cif", active_slots={1, 3}, salt_bridge_slots={1, 3})
        pb = _build_synthetic_complex(tmp_path / "single_b.cif", active_slots={1, 5}, salt_bridge_slots={1, 5})

        async with factory() as session:
            session.add_all([
                Job(id="sa", name="SingleA", model_id="boltz", mode="complex", params={}, status="completed"),
                Job(id="sb", name="SingleB", model_id="boltz", mode="complex", params={}, status="completed"),
            ])
            session.add_all([
                Design(id="dsa", job_id="sa", name="model_0", pdb_path=str(pa), plddt_overall=88.0),
                Design(id="dsb", job_id="sb", name="model_0", pdb_path=str(pb), plddt_overall=88.0),
            ])
            await session.commit()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            # Validation: unknown job in paralog_diff_pair -> 400
            bad = await api.post("/api/analytics/structural-cross-analysis", json={
                "job_ids": ["sa", "sb"],
                "paralog_diff_pair": {"job_a_id": "sa", "job_b_id": "unknown_job"},
            })
            assert bad.status_code == 400

            # Valid 2-way paralog diff without outgroup, PAE, crosswalk, or Stats Toolkit
            post = await api.post("/api/analytics/structural-cross-analysis", json={
                "job_ids": ["sa", "sb"],
                "paralog_diff_pair": {"job_a_id": "sa", "job_b_id": "sb"},
            })
            assert post.status_code == 202
            run_id = post.json()["run_id"]
            assert await worker._async_main(run_id) == 0

            data = (await api.get(f"/api/analytics/structural-cross-analysis/{run_id}")).json()
            assert data["status"] == "completed"
            assert data["stats_toolkit_status"] == "unavailable"
            assert data["stats_toolkit"]["reason"] == STATS_TOOLKIT_UNAVAILABLE_REASON

            pdiff = data["paralog_diff"]
            assert pdiff is not None
            assert pdiff["outgroup_job_id"] is None
            assert pdiff["delta_persistence_summary"] is None
            assert pdiff["stats_toolkit_dataset"] is None
            assert pdiff["summary"]["lost_salt_bridges"] == 1
            assert pdiff["summary"]["gained_salt_bridges"] == 1
            assert all(d["persistence_outgroup"] is None and d["polarity"] is None for d in pdiff["contact_diffs"])
            assert all(r["delta_interface_pae"] is None and r["polarity"] is None for r in pdiff["residue_deltas"])
            assert Path(data["parquet_artifacts"]["paralog_diff"]["path"]).exists()

            # Backward-compatibility: omitted flags -> contact_persistence & paralog_diff are None
            legacy = await api.post("/api/analytics/structural-cross-analysis", json={"job_ids": ["sa"]})
            assert legacy.status_code == 202
            legacy_id = legacy.json()["run_id"]
            assert await worker._async_main(legacy_id) == 0
            legacy_data = (await api.get(f"/api/analytics/structural-cross-analysis/{legacy_id}")).json()
            assert legacy_data["contact_persistence"] is None
            assert legacy_data["paralog_diff"] is None
    finally:
        await engine.dispose()
        clear_workspace_cache()
