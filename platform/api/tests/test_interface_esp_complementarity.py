"""Unit and route tests for R5: Interface Electrostatic Complementarity & Paralog Delta-Complementarity."""

from __future__ import annotations

import hashlib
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
    BMS_STATS_PARQUET_ROOT_MAP_ENV,
    DEFAULT_BMS_WORKSPACE_NAME,
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    clear_workspace_cache,
)
from services.structural_surface_analytics import (
    compute_interface_esp_complementarity,
    find_interchain_salt_bridges,
    list_polymer_chains,
    normalize_structural_surface_params,
    parse_surface_chain,
)

_AA1_TO_AA3 = {
    "A": "ALA", "R": "ARG", "N": "ASN", "D": "ASP", "C": "CYS",
    "Q": "GLN", "E": "GLU", "G": "GLY", "H": "HIS", "I": "ILE",
    "L": "LEU", "K": "LYS", "M": "MET", "F": "PHE", "P": "PRO",
    "S": "SER", "T": "THR", "W": "TRP", "Y": "TYR", "V": "VAL",
}


def _build_strand_atoms(
    sequence: str,
    *,
    y_backbone: float,
    sidechain_y_dir: float,
    z_offset: float = 0.0,
) -> list[dict[str, np.ndarray]]:
    """Build a clean synthetic strand with side-chain head-group atoms pointing along sidechain_y_dir."""
    residues: list[dict[str, np.ndarray]] = []
    for idx, aa in enumerate(sequence):
        x = float(idx) * 4.0
        ca = np.array([x, y_backbone, z_offset], dtype=np.float64)
        amap: dict[str, np.ndarray] = {
            "N": ca + np.array([-1.2, -0.3 * sidechain_y_dir, 0.0], dtype=np.float64),
            "CA": ca,
            "C": ca + np.array([1.2, -0.3 * sidechain_y_dir, 0.0], dtype=np.float64),
            "O": ca + np.array([1.2, -1.4 * sidechain_y_dir, 0.3], dtype=np.float64),
            "CB": ca + np.array([0.0, 1.3 * sidechain_y_dir, 0.0], dtype=np.float64),
        }
        tip_y = 2.2 * sidechain_y_dir
        if aa == "D":
            amap["OD1"] = ca + np.array([-0.5, tip_y, 0.0], dtype=np.float64)
            amap["OD2"] = ca + np.array([+0.5, tip_y, 0.0], dtype=np.float64)
        elif aa == "E":
            amap["OE1"] = ca + np.array([-0.5, tip_y, 0.0], dtype=np.float64)
            amap["OE2"] = ca + np.array([+0.5, tip_y, 0.0], dtype=np.float64)
        elif aa == "K":
            amap["NZ"] = ca + np.array([0.0, tip_y, 0.0], dtype=np.float64)
        elif aa == "R":
            amap["NH1"] = ca + np.array([-0.5, tip_y, 0.0], dtype=np.float64)
            amap["NH2"] = ca + np.array([+0.5, tip_y, 0.0], dtype=np.float64)
        residues.append(amap)
    return residues


def _write_multichain_mmcif(
    path: Path,
    chains: list[tuple[str, str, list[dict[str, np.ndarray]]]],
    *,
    plddt: float = 90.0,
) -> Path:
    """Write a valid multi-chain mmCIF file using gemmi."""
    st = gemmi.Structure()
    st.name = path.stem
    model = gemmi.Model("1")
    for chain_id, sequence, residues_atoms in chains:
        chain = gemmi.Chain(chain_id)
        for idx, (aa, atom_map) in enumerate(zip(sequence, residues_atoms)):
            res = gemmi.Residue()
            res.name = _AA1_TO_AA3[aa]
            res.seqid = gemmi.SeqId(idx + 1, " ")
            for aname, coord in atom_map.items():
                atom = gemmi.Atom()
                atom.name = aname
                atom.element = gemmi.Element(aname[0])
                atom.pos = gemmi.Position(float(coord[0]), float(coord[1]), float(coord[2]))
                atom.occ = 1.0
                atom.b_iso = float(plddt)
                res.add_atom(atom)
            chain.add_residue(res)
        model.add_chain(chain)
    st.add_model(model)
    st.setup_entities()
    st.assign_label_seq_id()
    path.parent.mkdir(parents=True, exist_ok=True)
    st.make_mmcif_document().write_file(str(path))
    return path


def _sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _setup_db(tmp_path: Path):
    db_path = tmp_path / "interface_esp_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return factory, engine


def _bind_test_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, factory) -> None:
    cache_dir = tmp_path / "analysis_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    sci_dir = tmp_path / "scientific_artifacts"
    sci_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(worker, "async_session", factory)
    monkeypatch.setattr("paths.get_analysis_cache_dir", lambda: cache_dir)
    monkeypatch.setattr("services.analysis_runs.get_analysis_cache_dir", lambda: cache_dir)
    monkeypatch.setenv("BMS_SCIENTIFIC_ARTIFACT_ROOT", str(sci_dir))


def _build_test_app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(analytics_router.router, prefix="/api/analytics")

    async def _override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    return app


class _MockToolkitServer:
    """Minimal in-memory Stats Toolkit mock for descriptive.summary + Parquet dataset imports."""

    def __init__(self) -> None:
        self.workspace_id = "ws-r5-test"
        self.imports: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self._datasets: dict[str, dict[str, Any]] = {}
        self._counter = 0

    def _summarize_col(self, vals: list[float]) -> dict[str, Any]:
        arr = np.asarray([float(v) for v in vals], dtype=np.float64)
        q1, med, q3 = np.percentile(arr, [25.0, 50.0, 75.0])
        std = float(np.std(arr, ddof=1)) if arr.size > 1 else 0.0
        return {
            "count": int(arr.size),
            "mean": float(np.mean(arr)),
            "std": std,
            "median": float(med),
            "q1": float(q1),
            "q3": float(q3),
            "iqr": float(q3 - q1),
            "min": float(np.min(arr)),
            "max": float(np.max(arr)),
        }

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        if request.method == "GET" and path == "/api/v1/workspaces":
            return httpx.Response(200, json={
                "offset": 0,
                "limit": 100,
                "workspaces": [{"workspace_id": self.workspace_id, "name": DEFAULT_BMS_WORKSPACE_NAME, "status": "active"}],
            })
        if request.method == "POST" and path == "/api/v1/datasets/import":
            self._counter += 1
            dsv_id = f"dsv_{self._counter}"
            self.imports.append(body)
            self._datasets[dsv_id] = body
            col_names = [
                "sasa_angstrom2",
                "esp_kTe",
                "pearson_r",
                "cosine_similarity",
                "opposing_charge_fraction",
                "net_charge_product",
                "interface_salt_bridge_count",
                "delta_vs_reference",
            ]
            cols = [{"column_id": f"c_{c}", "display_name": c, "source_name": c} for c in col_names]
            return httpx.Response(201, json={
                "dataset_version_id": dsv_id,
                "workspace_id": body["workspace_id"],
                "name": body["name"],
                "columns": cols,
            })
        if request.method == "POST" and path == "/api/v1/runs":
            self._counter += 1
            run_id = f"st_run_{self._counter}"
            self.runs.append(body)
            tool_id = str(body["tool_id"])
            inputs = body.get("inputs") or {}
            variables = body.get("variables") or {}
            cols_in = inputs.get("columns") if isinstance(inputs.get("columns"), dict) else {}
            if not cols_in and variables:
                cols_in = {cid.removeprefix("c_"): [0.0, 1.0] for cid in variables.get("columns", [])}
            cols_out = {
                str(k): self._summarize_col([float(v) for v in vals if v is not None])
                for k, vals in cols_in.items()
                if vals
            }
            return httpx.Response(200, json={
                "run_id": run_id,
                "workspace_id": body["workspace_id"],
                "tool_id": tool_id,
                "tool_version": "1.0.0",
                "status": "completed",
                "result": {"keys": list(cols_out.keys()), "columns": cols_out, "method_version": "1.0.0"},
            })
        return httpx.Response(404, json={"detail": f"Unhandled {request.method} {path}"})

    def client(self) -> StatsToolkitClient:
        return StatsToolkitClient(
            base_url="http://mock-toolkit",
            transport=httpx.MockTransport(self._handle),
        )


def test_unit_complementary_vs_repulsive_and_monomer_fallback(tmp_path: Path) -> None:
    """Opposite-charge interfaces yield pearson_r < 0; like-charge yield pearson_r > 0; monomers return non-blocking fallback."""
    rec_seq = "DEDAAKRD"  # net -2
    comp_seq = "KRKAADEK"  # opposite charge at every charged site (net +2)
    rep_seq = "DEDAAKRD"  # identical charge at every charged site (net -2)

    rec_atoms = _build_strand_atoms(rec_seq, y_backbone=0.0, sidechain_y_dir=+1.0)
    comp_atoms = _build_strand_atoms(comp_seq, y_backbone=7.4, sidechain_y_dir=-1.0)
    rep_atoms = _build_strand_atoms(rep_seq, y_backbone=7.4, sidechain_y_dir=-1.0)

    # Use non-A/B chain IDs (X, Y) to verify 100% chain-name & protein-family agnosticism
    comp_cif = _write_multichain_mmcif(
        tmp_path / "complex_complementary.cif",
        [("X", rec_seq, rec_atoms), ("Y", comp_seq, comp_atoms)],
    )
    rep_cif = _write_multichain_mmcif(
        tmp_path / "complex_repulsive.cif",
        [("X", rec_seq, rec_atoms), ("Y", rep_seq, rep_atoms)],
    )
    mono_cif = _write_multichain_mmcif(
        tmp_path / "monomer_only.cif",
        [("X", rec_seq, rec_atoms)],
    )

    assert list_polymer_chains(comp_cif) == ["X", "Y"]
    assert list_polymer_chains(mono_cif) == ["X"]

    # 1. Opposite-charge (complementary) complex with default chain auto-selection
    comp_res = compute_interface_esp_complementarity(comp_cif)
    assert comp_res["status"] == "computed"
    assert comp_res["receptor_chain"] == "X"
    assert comp_res["partner_chain"] == "Y"
    assert comp_res["n_interface_pairs"] > 0
    assert comp_res["pearson_r"] is not None and comp_res["pearson_r"] < -0.5
    assert comp_res["cosine_similarity"] is not None and comp_res["cosine_similarity"] < -0.5
    assert comp_res["opposing_charge_fraction"] is not None
    assert 0.7 <= comp_res["opposing_charge_fraction"] <= 1.0
    assert comp_res["net_charge_product"] is not None and comp_res["net_charge_product"] < 0.0
    assert comp_res["interface_salt_bridge_count"] == 6

    # Direct salt-bridge helper check
    sbs = find_interchain_salt_bridges(parse_surface_chain(comp_cif, "X"), parse_surface_chain(comp_cif, "Y"))
    assert len(sbs) == 6

    # 2. Like-charge (repulsive) complex
    rep_res = compute_interface_esp_complementarity(rep_cif)
    assert rep_res["status"] == "computed"
    assert rep_res["pearson_r"] is not None and rep_res["pearson_r"] > 0.5
    assert rep_res["cosine_similarity"] is not None and rep_res["cosine_similarity"] > 0.5
    assert rep_res["opposing_charge_fraction"] is not None
    assert 0.0 <= rep_res["opposing_charge_fraction"] <= 0.3
    assert rep_res["net_charge_product"] is not None and rep_res["net_charge_product"] > 0.0
    assert rep_res["interface_salt_bridge_count"] == 0

    # 3. Monomer fallback (non-blocking, no refusal gate)
    mono_res = compute_interface_esp_complementarity(mono_cif)
    assert mono_res["status"] == "monomer_no_interface"
    assert mono_res["pearson_r"] is None
    assert mono_res["cosine_similarity"] is None
    assert mono_res["opposing_charge_fraction"] is None
    assert mono_res["net_charge_product"] is None
    assert mono_res["interface_salt_bridge_count"] is None
    assert mono_res["delta_vs_reference"] is None


def test_unit_multichain_selection_and_param_validation(tmp_path: Path) -> None:
    """Verify explicit receptor_chain/partner_chain selection on 3-chain complexes and param validation."""
    rec_seq = "DEDAAKRD"
    comp_seq = "KRKAADEK"
    rep_seq = "DEDAAKRD"

    c_atoms = _build_strand_atoms(rec_seq, y_backbone=0.0, sidechain_y_dir=+1.0)
    d_atoms = _build_strand_atoms(comp_seq, y_backbone=7.4, sidechain_y_dir=-1.0)
    e_atoms = _build_strand_atoms(rep_seq, y_backbone=7.4, sidechain_y_dir=-1.0, z_offset=2.0)

    trimer_cif = _write_multichain_mmcif(
        tmp_path / "trimer.cif",
        [("C", rec_seq, c_atoms), ("D", comp_seq, d_atoms), ("E", rep_seq, e_atoms)],
    )

    # Default picks first two polymer chains (C, D -> complementary)
    default_res = compute_interface_esp_complementarity(trimer_cif)
    assert default_res["receptor_chain"] == "C"
    assert default_res["partner_chain"] == "D"
    assert default_res["pearson_r"] is not None and default_res["pearson_r"] < 0.0

    # Explicit C vs E picks repulsive pair
    ce_res = compute_interface_esp_complementarity(trimer_cif, receptor_chain="C", partner_chain="E")
    assert ce_res["receptor_chain"] == "C"
    assert ce_res["partner_chain"] == "E"
    assert ce_res["pearson_r"] is not None and ce_res["pearson_r"] > 0.0

    # Missing explicit chain degrades cleanly instead of raising
    missing_res = compute_interface_esp_complementarity(trimer_cif, receptor_chain="C", partner_chain="Z")
    assert missing_res["status"] == "chain_not_found"
    assert missing_res["pearson_r"] is None

    # Param validation
    with pytest.raises(ValueError, match="different chains"):
        normalize_structural_surface_params({
            "job_ids": ["j1"],
            "compute_interface_complementarity": True,
            "receptor_chain": "A",
            "partner_chain": "A",
        })
    with pytest.raises(ValueError, match="interface_distance_cutoff_angstrom"):
        normalize_structural_surface_params({
            "job_ids": ["j1"],
            "interface_distance_cutoff_angstrom": -1.0,
        })


@pytest.mark.asyncio
async def test_route_interface_complementarity_delta_monomer_and_parquet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end route test for R5: reference complementary, repulsive paralog delta, monomer fallback, Parquet & toolkit export."""
    clear_workspace_cache()
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)
    server = _MockToolkitServer()
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: server.client())
    monkeypatch.setenv(
        BMS_STATS_PARQUET_ROOT_MAP_ENV,
        f"{tmp_path / 'scientific_artifacts' / 'by-id'}=/mnt/private/bms-readonly/scientific_artifacts",
    )

    rec_seq = "DEDAAKRD"
    comp_seq = "KRKAADEK"
    rep_seq = "DEDAAKRD"

    rec_atoms = _build_strand_atoms(rec_seq, y_backbone=0.0, sidechain_y_dir=+1.0)
    comp_atoms = _build_strand_atoms(comp_seq, y_backbone=7.4, sidechain_y_dir=-1.0)
    rep_atoms = _build_strand_atoms(rep_seq, y_backbone=7.4, sidechain_y_dir=-1.0)

    p_ref = _write_multichain_mmcif(
        tmp_path / "r5_ref.cif",
        [("A", rec_seq, rec_atoms), ("B", comp_seq, comp_atoms)],
    )
    p_rep = _write_multichain_mmcif(
        tmp_path / "r5_rep.cif",
        [("A", rec_seq, rec_atoms), ("B", rep_seq, rep_atoms)],
    )
    p_mono = _write_multichain_mmcif(
        tmp_path / "r5_mono.cif",
        [("A", rec_seq, rec_atoms)],
    )

    try:
        async with factory() as session:
            session.add(Job(id="ic-ref", name="Complex_Ref", model_id="protenix", mode="multimer", params={}, status="completed"))
            session.add(Job(id="ic-rep", name="Complex_Repulsive", model_id="protenix", mode="multimer", params={}, status="completed"))
            session.add(Job(id="ic-mono", name="Monomer_Only", model_id="protenix", mode="monomer", params={}, status="completed"))
            session.add(Design(id="d-ref", job_id="ic-ref", name="ref_m0", pdb_path=str(p_ref), plddt_overall=92.0))
            session.add(Design(id="d-rep", job_id="ic-rep", name="rep_m0", pdb_path=str(p_rep), plddt_overall=91.0))
            session.add(Design(id="d-mono", job_id="ic-mono", name="mono_m0", pdb_path=str(p_mono), plddt_overall=90.0))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 1. Default request (compute_interface_complementarity omitted -> False) stays backward compatible
            r_default = await client.post("/api/analytics/structural-surface", json={
                "job_ids": ["ic-ref"],
            })
            assert r_default.status_code == 202
            default_run_id = r_default.json()["run_id"]
            assert await worker._async_main(default_run_id) == 0
            default_data = (await client.get(f"/api/analytics/structural-surface/{default_run_id}")).json()
            assert default_data["status"] == "completed"
            assert default_data["interface_complementarity"] is None
            assert "interface_complementarity" not in default_data["parquet_artifacts"]

            # 2. R5 enabled across complementary reference, repulsive paralog, and monomer
            r_post = await client.post("/api/analytics/structural-surface", json={
                "job_ids": ["ic-ref", "ic-rep", "ic-mono"],
                "reference_job_id": "ic-ref",
                "compute_interface_complementarity": True,
                "interface_distance_cutoff_angstrom": 5.0,
            })
            assert r_post.status_code == 202
            run_id = r_post.json()["run_id"]
            assert await worker._async_main(run_id) == 0
            data = (await client.get(f"/api/analytics/structural-surface/{run_id}")).json()

        assert data["status"] == "completed"
        assert data["stats_toolkit_status"] == "ready"
        assert isinstance(data["interface_complementarity"], list)
        assert len(data["interface_complementarity"]) == 3

        by_job = {entry["job_id"]: entry for entry in data["interface_complementarity"]}
        ref_e = by_job["ic-ref"]
        rep_e = by_job["ic-rep"]
        mono_e = by_job["ic-mono"]

        assert ref_e["status"] == "computed"
        assert ref_e["pearson_r"] < -0.5
        assert ref_e["cosine_similarity"] < -0.5
        assert ref_e["opposing_charge_fraction"] >= 0.7
        assert ref_e["net_charge_product"] < 0.0
        assert ref_e["interface_salt_bridge_count"] == 6
        assert ref_e["delta_vs_reference"] == pytest.approx(0.0)

        assert rep_e["status"] == "computed"
        assert rep_e["pearson_r"] > 0.5
        assert rep_e["cosine_similarity"] > 0.5
        assert rep_e["net_charge_product"] > 0.0
        assert rep_e["interface_salt_bridge_count"] == 0
        assert rep_e["delta_vs_reference"] > 1.0
        assert rep_e["delta_vs_reference"] == pytest.approx(rep_e["pearson_r"] - ref_e["pearson_r"], abs=1e-5)

        assert mono_e["status"] == "monomer_no_interface"
        assert mono_e["pearson_r"] is None
        assert mono_e["cosine_similarity"] is None
        assert mono_e["opposing_charge_fraction"] is None
        assert mono_e["net_charge_product"] is None
        assert mono_e["interface_salt_bridge_count"] is None
        assert mono_e["delta_vs_reference"] is None

        # Immutable Parquet artifact + Stats Toolkit tabular export
        ic_pq = data["parquet_artifacts"]["interface_complementarity"]
        ic_pq_path = Path(ic_pq["path"])
        assert ic_pq_path.exists()
        assert ic_pq["sha256"] == _sha256_path(ic_pq_path)
        tbl = pq.read_table(ic_pq_path)
        assert tbl.num_rows == 3
        assert "interface_complementarity" in data["stats_toolkit"]["runs"]
        assert any(imp["local_path"].endswith("/interface_complementarity.parquet") for imp in server.imports)
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_route_interface_complementarity_offline_stats_toolkit_graceful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When Stats Toolkit is offline, R5 interface complementarity and Parquet export still succeed cleanly."""
    clear_workspace_cache()
    monkeypatch.setenv("BMS_STATS_TOOLKIT_URL", "off")
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)

    rec_seq = "DEDAAKRD"
    comp_seq = "KRKAADEK"
    rec_atoms = _build_strand_atoms(rec_seq, y_backbone=0.0, sidechain_y_dir=+1.0)
    comp_atoms = _build_strand_atoms(comp_seq, y_backbone=7.4, sidechain_y_dir=-1.0)
    p_ref = _write_multichain_mmcif(
        tmp_path / "r5_off.cif",
        [("A", rec_seq, rec_atoms), ("B", comp_seq, comp_atoms)],
    )

    try:
        async with factory() as session:
            session.add(Job(id="ic-off", name="OfflineComplex", model_id="protenix", mode="multimer", params={}, status="completed"))
            session.add(Design(id="d-off", job_id="ic-off", name="off_m0", pdb_path=str(p_ref), plddt_overall=92.0))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_post = await client.post("/api/analytics/structural-surface", json={
                "job_ids": ["ic-off"],
                "compute_interface_complementarity": True,
            })
            assert r_post.status_code == 202
            run_id = r_post.json()["run_id"]
            assert await worker._async_main(run_id) == 0
            data = (await client.get(f"/api/analytics/structural-surface/{run_id}")).json()

        assert data["status"] == "completed"
        assert data["stats_toolkit_status"] == "unavailable"
        assert data["stats_toolkit"]["reason"] == STATS_TOOLKIT_UNAVAILABLE_REASON
        assert len(data["interface_complementarity"]) == 1
        entry = data["interface_complementarity"][0]
        assert entry["status"] == "computed"
        assert entry["pearson_r"] < -0.5
        assert entry["interface_salt_bridge_count"] == 6
        assert Path(data["parquet_artifacts"]["interface_complementarity"]["path"]).exists()
    finally:
        await engine.dispose()
        clear_workspace_cache()
