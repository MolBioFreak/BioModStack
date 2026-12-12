"""Verification tests for BMS Slices 3 & 4: Structural Cross-Analysis & Surface Biophysics."""

from __future__ import annotations

import ast
from datetime import datetime
import hashlib
import json
import math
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

from database import AnalysisRun, Base, Design, Job, get_session
from routers import analytics as analytics_router
from services import analysis_subprocess as worker
from services.analysis_registry import (
    COHORT_STRUCTURAL_COMPARE_ANALYSIS,
    STRUCTURAL_CROSS_ANALYSIS_V1,
    STRUCTURAL_SURFACE_V1,
    TOOLKIT_BACKED_ANALYSIS_TYPES,
    analysis_persists_result_json,
    get_analysis_definition,
)
from services.stats_toolkit_client import (
    BMS_STATS_PARQUET_ROOT_MAP_ENV,
    DEFAULT_BMS_WORKSPACE_NAME,
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    clear_workspace_cache,
)
from services.structure_utils import (
    detect_helix_spans_hbond,
    get_per_residue_secondary_structure,
)

_AA1_TO_AA3 = {
    "A": "ALA", "R": "ARG", "N": "ASN", "D": "ASP", "C": "CYS",
    "Q": "GLN", "E": "GLU", "G": "GLY", "H": "HIS", "I": "ILE",
    "L": "LEU", "K": "LYS", "M": "MET", "F": "PHE", "P": "PRO",
    "S": "SER", "T": "THR", "W": "TRP", "Y": "TYR", "V": "VAL",
}


def _rot_matrix_axis_angle(axis: np.ndarray, angle_deg: float) -> np.ndarray:
    u = np.asarray(axis, dtype=np.float64)
    u = u / float(np.linalg.norm(u))
    th = math.radians(angle_deg)
    c, s = math.cos(th), math.sin(th)
    ux, uy, uz = float(u[0]), float(u[1]), float(u[2])
    k = np.array([[0.0, -uz, uy], [uz, 0.0, -ux], [-uy, ux, 0.0]], dtype=np.float64)
    return c * np.eye(3) + s * k + (1.0 - c) * np.outer(u, u)


def _ideal_alpha_helix_backbone(
    n_res: int,
    *,
    origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> list[dict[str, np.ndarray]]:
    """Generate realistic alpha-helix backbone (N, CA, C, O) coordinates with O(i)-N(i+4) ~ 2.95 A."""
    ox, oy, oz = origin
    radius = 2.3
    rise = 1.5
    twist = math.radians(100.0)
    residues: list[dict[str, np.ndarray]] = []
    for i in range(n_res):
        ang = i * twist
        ca = np.array([ox + radius * math.cos(ang), oy + radius * math.sin(ang), oz + i * rise], dtype=np.float64)
        # Tangent along helix axis (+z) with slight angular offsets for N, C, O
        ang_n = ang - math.radians(28.0)
        n_pos = np.array(
            [ox + (radius - 0.15) * math.cos(ang_n), oy + (radius - 0.15) * math.sin(ang_n), oz + i * rise - 0.72],
            dtype=np.float64,
        )
        ang_c = ang + math.radians(28.0)
        c_pos = np.array(
            [ox + (radius - 0.15) * math.cos(ang_c), oy + (radius - 0.15) * math.sin(ang_c), oz + i * rise + 0.72],
            dtype=np.float64,
        )
        # Place O(i) pointing along +z toward N(i+4) so ||O(i) - N(i+4)|| ~ 2.95 A
        o_pos = np.array(
            [ox + (radius + 0.05) * math.cos(ang_c), oy + (radius + 0.05) * math.sin(ang_c), oz + i * rise + 2.30],
            dtype=np.float64,
        )
        residues.append({"N": n_pos, "CA": ca, "C": c_pos, "O": o_pos})
    return residues


def _extended_coil_backbone(
    n_res: int,
    *,
    origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> list[dict[str, np.ndarray]]:
    """Generate extended strand/coil backbone coordinates with O(i)-N(i+4) > 10 A."""
    ox, oy, oz = origin
    residues: list[dict[str, np.ndarray]] = []
    for i in range(n_res):
        y_zig = 0.8 if (i % 2 == 0) else -0.8
        ca = np.array([ox + i * 3.8, oy + y_zig, oz], dtype=np.float64)
        n_pos = ca + np.array([-1.2, -0.4, 0.2], dtype=np.float64)
        c_pos = ca + np.array([1.2, 0.4, -0.2], dtype=np.float64)
        o_pos = c_pos + np.array([0.0, 1.25 if (i % 2 == 0) else -1.25, 0.3], dtype=np.float64)
        residues.append({"N": n_pos, "CA": ca, "C": c_pos, "O": o_pos})
    return residues


def _write_mmcif_structure(
    path: Path,
    *,
    chain_id: str,
    sequence: str,
    residues_atoms: list[dict[str, np.ndarray]],
    plddts: list[float],
    start_res_num: int = 1,
) -> Path:
    """Write a valid mmCIF file using gemmi."""
    st = gemmi.Structure()
    st.name = path.stem
    model = gemmi.Model("1")
    chain = gemmi.Chain(chain_id)
    for idx, (aa, atom_map, plddt) in enumerate(zip(sequence, residues_atoms, plddts)):
        res = gemmi.Residue()
        res.name = _AA1_TO_AA3[aa]
        res.seqid = gemmi.SeqId(start_res_num + idx, " ")
        for aname, coord in atom_map.items():
            atom = gemmi.Atom()
            atom.name = aname
            elem_char = aname[0]
            atom.element = gemmi.Element(elem_char)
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


def _transform_residue_atoms(
    residues_atoms: list[dict[str, np.ndarray]],
    rot: np.ndarray,
    trans: np.ndarray,
    *,
    pivot: np.ndarray | None = None,
) -> list[dict[str, np.ndarray]]:
    out: list[dict[str, np.ndarray]] = []
    piv = np.zeros(3, dtype=np.float64) if pivot is None else np.asarray(pivot, dtype=np.float64)
    for atom_map in residues_atoms:
        out.append({
            aname: ((coord - piv) @ rot.T) + piv + trans
            for aname, coord in atom_map.items()
        })
    return out


def _sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _setup_db(tmp_path: Path):
    db_path = tmp_path / "cross_surface_test.db"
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


class _CrossSurfaceMockToolkitServer:
    """In-memory Stats Toolkit mock supporting multivariate.distance_clustering & descriptive.summary."""

    def __init__(self, *, sentinel_descriptive: bool = False) -> None:
        self.sentinel_descriptive = sentinel_descriptive
        self.imports: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self._seq = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        if request.method == "GET" and request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={
                "offset": 0,
                "limit": 100,
                "workspaces": [{"workspace_id": "ws_cross_surf", "name": DEFAULT_BMS_WORKSPACE_NAME, "status": "active"}],
            })
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            self._seq += 1
            self.imports.append(body)
            dsv_id = f"dsv_{self._seq}"
            col_names = ["sasa_angstrom2", "esp_kTe", "rmsf_angstrom", "rmsd_angstrom"]
            cols = [{"column_id": f"c_{c}", "display_name": c, "source_name": c} for c in col_names]
            return httpx.Response(201, json={
                "dataset_version_id": dsv_id,
                "workspace_id": body["workspace_id"],
                "name": body["name"],
                "columns": cols,
            })
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            self._seq += 1
            run_id = f"st_run_{self._seq}"
            tool_id = body["tool_id"]
            self.runs.append(body)
            inputs = body.get("inputs") or {}
            variables = body.get("variables") or {}

            if tool_id == "multivariate.distance_clustering":
                dmat = np.asarray(inputs["distance_matrix"], dtype=np.float64)
                n = int(dmat.shape[0])
                row_sums = np.sum(dmat, axis=1)
                medoid_idx = int(np.argmin(row_sums))
                iu = np.triu_indices(n, k=1)
                mean_intra = float(np.mean(dmat[iu])) if n > 1 else 0.0
                result = {
                    "n_items": n,
                    "method": inputs.get("method", "hierarchical"),
                    "linkage": inputs.get("linkage", "average"),
                    "n_clusters": int(inputs.get("n_clusters", 1)),
                    "noise_count": 0,
                    "labels": [1] * n,
                    "clusters": [
                        {
                            "cluster_id": 1,
                            "size": n,
                            "medoid_index": medoid_idx,
                            "mean_intra_distance": mean_intra,
                            "member_indices": list(range(n)),
                        }
                    ],
                    "silhouette_mean": None,
                    "mds_coordinates": [[float(i), 0.0] for i in range(n)],
                    "mds_explained_variance_ratio": [0.9, 0.1],
                    "method_version": "1.0.0",
                }
            elif tool_id == "descriptive.summary":
                cols_in = inputs.get("columns") if isinstance(inputs.get("columns"), dict) else {}
                if not cols_in and variables:
                    cols_in = {cid.removeprefix("c_"): [10.0, 20.0, 30.0] for cid in variables.get("columns", [])}
                cols_out = {}
                for k, vals in cols_in.items():
                    finite = [float(v) for v in vals if v is not None]
                    n = len(finite)
                    s = sorted(finite)
                    if n == 0:
                        cols_out[k] = {"count": 0}
                    else:
                        mean_v = sum(finite) / float(n)
                        med_v = 4.2424 if self.sentinel_descriptive else (
                            s[n // 2] if n % 2 == 1 else 0.5 * (s[n // 2 - 1] + s[n // 2])
                        )
                        std_v = (
                            math.sqrt(sum((x - mean_v) ** 2 for x in finite) / float(n - 1))
                            if n >= 2
                            else None
                        )
                        q1_v = s[n // 4]
                        q3_v = s[(3 * n) // 4]
                        cols_out[k] = {
                            "count": n,
                            "mean": mean_v,
                            "std": std_v,
                            "median": med_v,
                            "q1": q1_v,
                            "q3": q3_v,
                            "iqr": q3_v - q1_v,
                            "min": s[0],
                            "max": s[-1],
                        }
                result = {"keys": list(cols_out.keys()), "columns": cols_out, "method_version": "1.0.0"}
            else:
                return httpx.Response(404, json={"detail": f"unknown tool {tool_id}"})

            return httpx.Response(200, json={
                "run_id": run_id,
                "workspace_id": body["workspace_id"],
                "tool_id": tool_id,
                "tool_version": "1.0.0",
                "status": "completed",
                "result": result,
            })
        return httpx.Response(404, json={"detail": f"unhandled {request.method} {request.url.path}"})

    def client(self, base_url: str = "http://stats-cross-surf.test") -> StatsToolkitClient:
        return StatsToolkitClient(base_url=base_url, transport=httpx.MockTransport(self.handler))


def test_registry_and_zero_local_stats_math_ast() -> None:
    for analysis_type in (STRUCTURAL_CROSS_ANALYSIS_V1, STRUCTURAL_SURFACE_V1):
        defn = get_analysis_definition(analysis_type)
        assert defn is not None
        assert defn.subject_kind == "selection"
        assert defn.toolkit_backed is True
        assert defn.persists_result_json is True
        assert analysis_type in TOOLKIT_BACKED_ANALYSIS_TYPES
        assert analysis_persists_result_json(analysis_type) is True

    services_dir = Path(__file__).resolve().parents[1] / "services"
    for fname in ("structural_cross_analysis.py", "structural_surface_analytics.py"):
        tree = ast.parse((services_dir / fname).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(("scipy.stats", "statsmodels", "statistics"))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith(("scipy.stats", "statsmodels", "statistics"))
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "np":
                assert node.attr not in {"std", "percentile", "quantile", "median", "corrcoef", "histogram"}


def test_detect_helix_spans_hbond_and_per_residue_sse(tmp_path: Path) -> None:
    helix_res = _ideal_alpha_helix_backbone(10, origin=(0.0, 0.0, 0.0))
    coil_res = _extended_coil_backbone(6, origin=(20.0, 15.0, 20.0))
    all_res = helix_res + coil_res
    seq = "A" * len(all_res)

    ca_by_seq = {i + 1: r["CA"] for i, r in enumerate(all_res)}
    o_by_seq = {i + 1: r["O"] for i, r in enumerate(all_res)}
    n_by_seq = {i + 1: r["N"] for i, r in enumerate(all_res)}

    spans = detect_helix_spans_hbond(ca_by_seq, o_by_seq, n_by_seq)
    assert spans == [(1, 10)]

    cif_path = _write_mmcif_structure(
        tmp_path / "helix_coil.cif",
        chain_id="A",
        sequence=seq,
        residues_atoms=all_res,
        plddts=[92.0] * len(all_res),
    )
    per_res_sse = get_per_residue_secondary_structure(cif_path, chain_id="A")
    assert len(per_res_sse) == len(all_res)
    assert all(item["chain_id"] == "A" for item in per_res_sse)
    assert all(item["sse"] in {"a", "b", "c"} for item in per_res_sse)
    assert [item["res_num"] for item in per_res_sse] == list(range(1, len(all_res) + 1))
    assert get_per_residue_secondary_structure(cif_path, chain_id="Z") == []


@pytest.mark.asyncio
async def test_c6_cross_analysis_medoid_delegation_rmsf_parquet_and_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)
    server = _CrossSurfaceMockToolkitServer(sentinel_descriptive=True)
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: server.client())

    base_res = _ideal_alpha_helix_backbone(16, origin=(0.0, 0.0, 0.0))
    seq = "ACDEFGHIKLMNPQRS"
    plddts = [93.0] * len(seq)

    def _perturb(res_list: list[dict[str, np.ndarray]], shifts: dict[int, np.ndarray]) -> list[dict[str, np.ndarray]]:
        out: list[dict[str, np.ndarray]] = []
        for i, amap in enumerate(res_list):
            delta = shifts.get(i, np.zeros(3, dtype=np.float64))
            out.append({k: v + delta for k, v in amap.items()})
        return out

    # Job A (4 models): index 0 is outlier (huge shift on tail), index 2 is central medoid!
    # Rank order by plddt_overall DESC puts outlier at index 0, central medoid at index 2!
    m_a_outlier = _perturb(base_res, {12: np.array([9.0, 0.0, 0.0]), 13: np.array([10.0, 0.0, 0.0]), 14: np.array([11.0, 0.0, 0.0]), 15: np.array([12.0, 0.0, 0.0])})
    m_a_near1 = _perturb(base_res, {14: np.array([0.8, 0.0, 0.0]), 15: np.array([1.0, 0.0, 0.0])})
    m_a_medoid = _perturb(base_res, {14: np.array([0.4, 0.0, 0.0]), 15: np.array([0.5, 0.0, 0.0])})
    m_a_near2 = _perturb(base_res, {14: np.array([0.0, 0.0, 0.0]), 15: np.array([0.0, 0.0, 0.0])})

    a_paths = [
        _write_mmcif_structure(tmp_path / f"jobA_m{i}.cif", chain_id="A", sequence=seq, residues_atoms=res_atoms, plddts=plddts)
        for i, res_atoms in enumerate([m_a_outlier, m_a_near1, m_a_medoid, m_a_near2])
    ]

    # Job B (2 models -> n < 3 trivial index 0, globally rotated + translated relative to Job A)
    r_glob = _rot_matrix_axis_angle(np.array([0.0, 1.0, 1.0]), 40.0)
    t_glob = np.array([18.0, -9.0, 11.0], dtype=np.float64)
    m_b0 = _transform_residue_atoms(m_a_medoid, r_glob, t_glob)
    m_b1 = _transform_residue_atoms(m_a_near1, r_glob, t_glob)
    b_paths = [
        _write_mmcif_structure(tmp_path / f"jobB_m{i}.cif", chain_id="A", sequence=seq, residues_atoms=res_atoms, plddts=plddts)
        for i, res_atoms in enumerate([m_b0, m_b1])
    ]
    b0_sha_before = _sha256_path(b_paths[0])

    try:
        async with factory() as session:
            session.add(Job(
                id="cross-jA", name="ApoA", model_id="protenix", mode="monomer",
                params={"chain_labels": {"A": "ApoA_GTD"}}, status="completed",
            ))
            session.add(Job(
                id="cross-jB", name="ApoB", model_id="protenix", mode="monomer",
                params={"chain_labels": {"A": "ApoB_GTD"}}, status="completed",
            ))
            for i, p in enumerate(a_paths):
                session.add(Design(
                    id=f"a-d{i}", job_id="cross-jA", name=f"apoA_seed_1_sample_{i}",
                    pdb_path=str(p), plddt_overall=95.0 - float(i), ptm=0.90,
                ))
            for i, p in enumerate(b_paths):
                session.add(Design(
                    id=f"b-d{i}", job_id="cross-jB", name=f"apoB_seed_2_sample_{i}",
                    pdb_path=str(p), plddt_overall=94.0 - float(i), ptm=0.88,
                ))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_post = await client.post("/api/analytics/structural-cross-analysis", json={
                "job_ids": ["cross-jA", "cross-jB"],
                "reference_job_id": "cross-jA",
                "anchor_chain": "A",
            })
            assert r_post.status_code == 202
            run_id = r_post.json()["run_id"]
            assert r_post.json()["status"] == "queued"

            assert await worker._async_main(run_id) == 0

            # Verify Stats Toolkit delegation: distance_clustering called once (n=4 job A only) with n_clusters=1
            dc_calls = [r for r in server.runs if r["tool_id"] == "multivariate.distance_clustering"]
            desc_calls = [r for r in server.runs if r["tool_id"] == "descriptive.summary"]
            assert len(dc_calls) == 1
            assert dc_calls[0]["inputs"]["n_clusters"] == 1
            assert len(dc_calls[0]["inputs"]["distance_matrix"]) == 4
            assert len(desc_calls) == 1

            # GET round-trip must read persisted result.json without re-calling Stats Toolkit!
            runs_count_before_get = len(server.runs)
            r_get = await client.get(f"/api/analytics/structural-cross-analysis/{run_id}")
            assert r_get.status_code == 200
            assert len(server.runs) == runs_count_before_get
            data = r_get.json()

            assert data["status"] == "completed"
            assert data["stats_toolkit_status"] == "ready"
            jobs_by_id = {j["job_id"]: j for j in data["jobs"]}
            assert jobs_by_id["cross-jA"]["medoid_index"] == 2
            assert jobs_by_id["cross-jA"]["medoid_design_id"] == "a-d2"
            assert jobs_by_id["cross-jA"]["medoid_selection_method"] == "stats_toolkit_distance_clustering"
            assert jobs_by_id["cross-jA"]["within_rmsd_summary"]["median"] == pytest.approx(4.2424)
            assert jobs_by_id["cross-jB"]["medoid_index"] == 0
            assert jobs_by_id["cross-jB"]["medoid_selection_method"] == "trivial_n_lt_3"

            # Verify immutable Parquet artifacts
            pq_arts = data["parquet_artifacts"]
            assert set(pq_arts.keys()) == {"rmsf", "within_rmsd"}
            rmsf_path = Path(pq_arts["rmsf"]["path"])
            wrmsd_path = Path(pq_arts["within_rmsd"]["path"])
            assert rmsf_path.exists() and "scientific_artifacts/by-id/cross-" in str(rmsf_path)
            assert wrmsd_path.exists()
            assert pq_arts["rmsf"]["sha256"] == _sha256_path(rmsf_path)
            assert pq_arts["within_rmsd"]["sha256"] == _sha256_path(wrmsd_path)
            rmsf_tbl = pq.read_table(rmsf_path)
            wrmsd_tbl = pq.read_table(wrmsd_path)
            assert rmsf_tbl.num_rows == 32  # 16 residues x 2 jobs
            assert wrmsd_tbl.num_rows == 7  # C(4,2)=6 + C(2,2)=1

            # Cache hit on reordered job_ids
            r_hit = await client.post("/api/analytics/structural-cross-analysis", json={
                "job_ids": ["cross-jB", "cross-jA"],
                "reference_job_id": "cross-jA",
                "anchor_chain": "A",
            })
            assert r_hit.status_code == 200
            assert r_hit.json()["run_id"] == run_id
            assert r_hit.json()["cache_hit"] is True

            # Aligned-CIF route streams transformed medoid matching reference medoid without mutating disk
            cif_resp = await client.get(
                f"/api/analytics/structural-cross-analysis/{run_id}/aligned-cif",
                params={"job_id": "cross-jB"},
            )
            assert cif_resp.status_code == 200
            assert "chemical/x-mmcif" in cif_resp.headers["content-type"]
            doc = gemmi.cif.read_string(cif_resp.text)
            aligned_st = gemmi.make_structure_from_block(doc.sole_block())
            aligned_ca = np.array([
                [r.find_atom("CA", "*").pos.x, r.find_atom("CA", "*").pos.y, r.find_atom("CA", "*").pos.z]
                for r in aligned_st[0].find_chain("A")
            ])
            ref_ca = np.array([r["CA"] for r in m_a_medoid])
            assert float(np.max(np.linalg.norm(aligned_ca - ref_ca, axis=1))) < 1e-2
            assert _sha256_path(b_paths[0]) == b0_sha_before
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_c7_multi_segment_subdomain_rmsd_hinge_angle_pockets_and_helices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)
    server = _CrossSurfaceMockToolkitServer(sentinel_descriptive=False)
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: server.client())

    # Canonical numbering: 1475..1514 (40 residues total)
    # SD-I segment 1: 1475..1484 (10 res, alpha helix)
    # Excluded linker: 1485..1488 (4 res, extended coil)
    # SD-II: 1489..1504 (16 res, alpha helix)
    # Inter-helix turn: 1505..1506 (2 res, coil)
    # SD-I segment 2: 1507..1514 (8 res, alpha helix rigidly attached to SD-I!)
    sd1_seg1 = _ideal_alpha_helix_backbone(10, origin=(0.0, 0.0, 0.0))
    linker = _extended_coil_backbone(4, origin=(8.0, 0.0, 15.0))
    sd2_seg = _ideal_alpha_helix_backbone(16, origin=(22.0, 5.0, 0.0))
    turn2 = _extended_coil_backbone(2, origin=(10.0, 12.0, 22.0))
    sd1_seg2 = _ideal_alpha_helix_backbone(8, origin=(-10.0, 4.0, 2.0))

    model_a_res = sd1_seg1 + linker + sd2_seg + turn2 + sd1_seg2
    n_tot = len(model_a_res)
    seq = "ACDEFGHIKL" + "GGGG" + "MNPQRSTVWYACDEFG" + "GS" + "HIKLMNPQ"
    assert len(seq) == n_tot
    plddts = [92.0] * 10 + [55.0] * 4 + [91.0] * 16 + [72.0] * 2 + [93.0] * 8

    # Construct model B:
    # - SD-I (both segments 1 & 2!) stays rigid (0.0 A RMSD)
    # - Linker shifts heavily by +12 A (must be excluded by exclude_ranges)
    # - SD-II rotates by exact 27.5 deg around its centroid + shifts COM by [2.5, -1.5, 1.0] A
    # - Whole model B then receives an arbitrary global rigid rotation + translation!
    hinge_deg_true = 27.5
    r_hinge_true = _rot_matrix_axis_angle(np.array([0.0, 0.0, 1.0]), hinge_deg_true)
    com_shift_vec = np.array([2.5, -1.5, 1.0], dtype=np.float64)
    expected_com_shift = float(np.linalg.norm(com_shift_vec))
    sd2_ca_com = np.mean(np.array([r["CA"] for r in sd2_seg]), axis=0)

    sd2_hinged = _transform_residue_atoms(sd2_seg, r_hinge_true, com_shift_vec, pivot=sd2_ca_com)
    linker_displaced = _transform_residue_atoms(linker, np.eye(3), np.array([12.0, -8.0, 5.0]))
    model_b_unrotated = sd1_seg1 + linker_displaced + sd2_hinged + turn2 + sd1_seg2

    r_glob = _rot_matrix_axis_angle(np.array([1.0, -2.0, 3.0]), 53.0)
    t_glob = np.array([-25.0, 14.0, -9.0], dtype=np.float64)
    model_b_res = _transform_residue_atoms(model_b_unrotated, r_glob, t_glob)

    p_a = _write_mmcif_structure(tmp_path / "c7_a.cif", chain_id="A", sequence=seq, residues_atoms=model_a_res, plddts=plddts)
    p_b = _write_mmcif_structure(tmp_path / "c7_b.cif", chain_id="A", sequence=seq, residues_atoms=model_b_res, plddts=plddts)

    crosswalk = {
        "c7-jA": {str(i + 1): 1475 + i for i in range(n_tot)},
        "c7-jB": {str(i + 1): 1475 + i for i in range(n_tot)},
    }
    expected_pocket_a = float(np.linalg.norm(model_a_res[0]["CA"] - model_a_res[32]["CA"]))
    expected_pocket_inter_a = float(np.linalg.norm(model_a_res[2]["CA"] - model_a_res[20]["CA"]))
    expected_pocket_inter_b = float(np.linalg.norm(model_b_res[2]["CA"] - model_b_res[20]["CA"]))

    try:
        async with factory() as session:
            session.add(Job(id="c7-jA", name="GTD_A", model_id="protenix", mode="monomer", params={}, status="completed"))
            session.add(Job(id="c7-jB", name="GTD_B", model_id="protenix", mode="monomer", params={}, status="completed"))
            session.add(Design(id="c7-dA", job_id="c7-jA", name="gtdA_m0", pdb_path=str(p_a), plddt_overall=90.0))
            session.add(Design(id="c7-dB", job_id="c7-jB", name="gtdB_m0", pdb_path=str(p_b), plddt_overall=90.0))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_post = await client.post("/api/analytics/structural-cross-analysis", json={
                "job_ids": ["c7-jA", "c7-jB"],
                "reference_job_id": "c7-jA",
                "residue_crosswalk": crosswalk,
                "rigid_core_plddt_cutoff": 80.0,
                "subdomains": [
                    {"name": "SD-I", "ranges": [[1475, 1484], [1507, 1514]]},
                    {"name": "SD-II", "ranges": [[1489, 1504]]},
                ],
                "exclude_ranges": [[1485, 1488]],
                "pocket_pairs": [
                    {"label": "SD1_intra", "pos_a": 1475, "pos_b": 1507},
                    {"label": "InterSD_cleft", "pos_a": 1477, "pos_b": 1495},
                ],
                "shift_peak_threshold_angstrom": 1.5,
            })
            assert r_post.status_code == 202
            run_id = r_post.json()["run_id"]
            assert await worker._async_main(run_id) == 0

            data = (await client.get(f"/api/analytics/structural-cross-analysis/{run_id}")).json()

        assert data["status"] == "completed"
        assert len(data["pairwise_comparisons"]) == 1
        pair = data["pairwise_comparisons"][0]
        assert pair["seq_identity_pct"] == pytest.approx(100.0)
        assert pair["subdomain_rmsds"]["SD-I"]["n_residues"] == 18
        assert pair["subdomain_rmsds"]["SD-II"]["n_residues"] == 16
        assert pair["subdomain_rmsds"]["SD-I"]["rmsd_angstrom"] < 0.01
        assert pair["subdomain_rmsds"]["SD-II"]["rmsd_angstrom"] < 0.01
        assert abs(pair["hinge_angle_deg"] - hinge_deg_true) <= 0.1
        assert abs(pair["com_shift_angstrom"] - expected_com_shift) <= 0.01

        # Excluded linker 1485..1488 must NOT appear in shift_peaks
        assert len(pair["shift_peaks"]) >= 1
        for pk in pair["shift_peaks"]:
            assert not (1485 <= pk["peak_pos"] <= 1488)

        # Pocket widths + Stats Toolkit descriptive.summary delegation
        pockets = {p["label"]: p for p in data["pocket_widths"]}
        assert pockets["SD1_intra"]["per_job"]["c7-jA"]["medoid_distance_angstrom"] == pytest.approx(expected_pocket_a, abs=0.01)
        assert pockets["SD1_intra"]["per_job"]["c7-jB"]["medoid_distance_angstrom"] == pytest.approx(expected_pocket_a, abs=0.01)
        assert pockets["SD1_intra"]["per_job"]["c7-jA"]["summary"]["mean"] == pytest.approx(expected_pocket_a, abs=0.01)
        assert pockets["InterSD_cleft"]["per_job"]["c7-jA"]["medoid_distance_angstrom"] == pytest.approx(expected_pocket_inter_a, abs=0.01)
        assert pockets["InterSD_cleft"]["per_job"]["c7-jB"]["medoid_distance_angstrom"] == pytest.approx(expected_pocket_inter_b, abs=0.01)

        # Helix spans mapped to canonical positions (SD-I seg1, SD-II, SD-I seg2)
        job_a_entry = next(j for j in data["jobs"] if j["job_id"] == "c7-jA")
        canon_spans = [(h["canonical_start"], h["canonical_end"]) for h in job_a_entry["helix_spans"]]
        assert (1475, 1484) in canon_spans
        assert (1489, 1504) in canon_spans
        assert (1507, 1514) in canon_spans

        # Verify cohort_run_id canonical axis reuse when reference_sequence/offset/label are omitted
        cohort_axis_file = tmp_path / "analysis_cache" / "c7_cohort_axis.json"
        cohort_axis_file.parent.mkdir(parents=True, exist_ok=True)
        cohort_axis_file.write_text(json.dumps({
            "config": {
                "anchor_chain": "A",
                "reference_sequence": seq,
                "reference_numbering_offset": 1701,
                "reference_label": "4LX0",
            },
            "runs": [],
        }), encoding="utf-8")
        async with factory() as session:
            session.add(AnalysisRun(
                id="c7-cohort-link", subject_kind="selection", subject_id="sig-c7-cohort",
                analysis_type=COHORT_STRUCTURAL_COMPARE_ANALYSIS, status="completed", resource_class="cpu_heavy",
                params_json={}, params_hash="e" * 64, input_signature="f" * 64, code_version="2026-12-05-v1",
                cache_key="ck-c7-cohort", artifact_manifest={"result_json": str(cohort_axis_file.relative_to(tmp_path))},
                completed_at=datetime.utcnow(),
            ))
            await session.commit()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_linked = await client.post("/api/analytics/structural-cross-analysis", json={
                "job_ids": ["c7-jA", "c7-jB"],
                "cohort_run_id": "c7-cohort-link",
            })
            assert r_linked.status_code == 202
            linked_id = r_linked.json()["run_id"]
            assert await worker._async_main(linked_id) == 0
            linked_data = (await client.get(f"/api/analytics/structural-cross-analysis/{linked_id}")).json()

        assert linked_data["residue_rmsf"][0]["canonical_pos"] == 1701
        assert linked_data["residue_rmsf"][0]["canonical_label"] == "4LX0:A1701"
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_c8_surface_sasa_esp_reversal_dipole_salt_bridges_and_parquet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)
    server = _CrossSurfaceMockToolkitServer(sentinel_descriptive=False)
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: server.client())
    monkeypatch.setenv(
        BMS_STATS_PARQUET_ROOT_MAP_ENV,
        f"{tmp_path / 'scientific_artifacts' / 'by-id'}=/mnt/private/bms-readonly/scientific_artifacts",
    )

    # 12-residue extended chain so every sidechain is well-exposed (SASA >> 20 A^2).
    # Pos 1..12:
    # - Pos 2 (LYS NZ) & Pos 9 (GLU OE1/OE2): engineered intramolecular salt bridge at 3.10 A!
    # - Pos 5: WT = ASP (OD1/OD2, q=-1), MUT = LYS (NZ, q=+1) -> exposed charge & ESP sign reversal!
    # - Pos 3 (LYS) & Pos 4 (ASP): adjacent |i-j|=1 at 3.0 A -> must NOT count as salt bridge!
    base_bb = _extended_coil_backbone(12, origin=(0.0, 0.0, 0.0))

    def _build_surface_residues(mut_pos5_basic: bool) -> tuple[str, list[dict[str, np.ndarray]]]:
        seq = "AKDK" + ("K" if mut_pos5_basic else "D") + "AAAEAAA"
        res_atoms: list[dict[str, np.ndarray]] = []
        for idx, bb in enumerate(base_bb):
            amap = {k: v.copy() for k, v in bb.items()}
            pos = idx + 1
            if pos == 2:
                # LYS NZ forming salt bridge with GLU9 OE1 at 3.10 A
                amap["NZ"] = np.array([15.0, 8.0, 6.0], dtype=np.float64)
            elif pos == 3:
                # Adjacent LYS3 NZ close to ASP4 OD1 (|3-4|=1 -> ignored by salt bridge rule)
                amap["NZ"] = np.array([9.5, -6.0, 4.0], dtype=np.float64)
            elif pos == 4:
                amap["OD1"] = np.array([9.5, -6.0, 7.0], dtype=np.float64)
                amap["OD2"] = np.array([11.0, -6.0, 7.0], dtype=np.float64)
            elif pos == 5:
                # Exposed mutation site well separated from other charges
                if mut_pos5_basic:
                    amap["NZ"] = amap["CA"] + np.array([0.0, 3.5, 4.0], dtype=np.float64)
                else:
                    amap["OD1"] = amap["CA"] + np.array([-0.6, 3.5, 4.0], dtype=np.float64)
                    amap["OD2"] = amap["CA"] + np.array([+0.6, 3.5, 4.0], dtype=np.float64)
            elif pos == 9:
                # GLU9 OE1 within 3.10 A of LYS2 NZ
                amap["OE1"] = np.array([15.0, 8.0, 9.10], dtype=np.float64)
                amap["OE2"] = np.array([16.5, 8.0, 9.50], dtype=np.float64)
            res_atoms.append(amap)
        return seq, res_atoms

    wt_seq, wt_atoms = _build_surface_residues(mut_pos5_basic=False)
    mut_seq, mut_atoms = _build_surface_residues(mut_pos5_basic=True)
    wt_path = _write_mmcif_structure(tmp_path / "surf_wt.cif", chain_id="A", sequence=wt_seq, residues_atoms=wt_atoms, plddts=[90.0] * 12)
    mut_path = _write_mmcif_structure(tmp_path / "surf_mut.cif", chain_id="A", sequence=mut_seq, residues_atoms=mut_atoms, plddts=[90.0] * 12)
    wt_alt_path = _write_mmcif_structure(tmp_path / "surf_wt_alt.cif", chain_id="A", sequence=wt_seq, residues_atoms=wt_atoms, plddts=[99.0] * 12)

    try:
        async with factory() as session:
            session.add(Job(id="surf-wt", name="WT_GTD", model_id="protenix", mode="monomer", params={}, status="completed"))
            session.add(Job(id="surf-mut", name="MUT_GTD", model_id="protenix", mode="monomer", params={}, status="completed"))
            # Add higher-pLDDT alt design for WT to prove cross_analysis_run_id medoid override works!
            session.add(Design(id="wt-d-medoid", job_id="surf-wt", name="wt_medoid", pdb_path=str(wt_path), plddt_overall=88.0))
            session.add(Design(id="wt-d-high", job_id="surf-wt", name="wt_high", pdb_path=str(wt_alt_path), plddt_overall=99.0))
            session.add(Design(id="mut-d0", job_id="surf-mut", name="mut_0", pdb_path=str(mut_path), plddt_overall=92.0))

            # Persist synthetic completed cross-analysis & cohort runs to verify composable links
            cross_result_file = tmp_path / "analysis_cache" / "cross_link_result.json"
            cross_result_file.parent.mkdir(parents=True, exist_ok=True)
            cross_result_file.write_text(json.dumps({
                "config": {},
                "jobs": [{"job_id": "surf-wt", "medoid_design_id": "wt-d-medoid"}],
            }), encoding="utf-8")
            cohort_result_file = tmp_path / "analysis_cache" / "cohort_link_result.json"
            cohort_result_file.write_text(json.dumps({
                "config": {"anchor_chain": "A"},
                "runs": [{"job_id": "holo-rab11", "job_name": "HoloRab11", "partner_chain": "B", "chain_labels": {"A": "GTD", "B": "Rab11a"}}],
                "contacts": [
                    {"aligned_pos": 5, "canonical_label": "D5", "per_run": {"holo-rab11": {"persistence": 0.85}}},
                    {"aligned_pos": 9, "canonical_label": "E9", "per_run": {"holo-rab11": {"persistence": 0.60}}},
                    {"aligned_pos": 1, "canonical_label": "A1", "per_run": {"holo-rab11": {"persistence": 0.25}}},
                ],
            }), encoding="utf-8")

            session.add(AnalysisRun(
                id="linked-cross-1", subject_kind="selection", subject_id="sig-cross",
                analysis_type=STRUCTURAL_CROSS_ANALYSIS_V1, status="completed", resource_class="cpu_heavy",
                params_json={}, params_hash="a" * 64, input_signature="b" * 64, code_version="2026-12-06-v1",
                cache_key="ck-cross", artifact_manifest={"result_json": str(cross_result_file.relative_to(tmp_path))},
                completed_at=datetime.utcnow(),
            ))
            session.add(AnalysisRun(
                id="linked-cohort-1", subject_kind="selection", subject_id="sig-cohort",
                analysis_type=COHORT_STRUCTURAL_COMPARE_ANALYSIS, status="completed", resource_class="cpu_heavy",
                params_json={}, params_hash="c" * 64, input_signature="d" * 64, code_version="2026-12-05-v1",
                cache_key="ck-cohort", artifact_manifest={"result_json": str(cohort_result_file.relative_to(tmp_path))},
                completed_at=datetime.utcnow(),
            ))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_post = await client.post("/api/analytics/structural-surface", json={
                "job_ids": ["surf-wt", "surf-mut"],
                "reference_job_id": "surf-wt",
                "cross_analysis_run_id": "linked-cross-1",
                "cohort_run_id": "linked-cohort-1",
                "subdomains": [
                    {"name": "SD-I", "ranges": [[1, 4], [10, 12]]},
                    {"name": "SD-II", "ranges": [[5, 9]]},
                ],
                "custom_patches": {"MutSite": [5]},
                "ionic_strength_mM": 150.0,
                "salt_bridge_cutoff_angstrom": 4.0,
                "exposed_sasa_threshold_angstrom2": 20.0,
            })
            assert r_post.status_code == 202
            run_id = r_post.json()["run_id"]
            assert await worker._async_main(run_id) == 0

            data = (await client.get(f"/api/analytics/structural-surface/{run_id}")).json()
            explicit = await client.post('/api/analytics/structural-surface',json={
                'job_ids':['surf-wt'], 'design_by_job':{'surf-wt':'wt-d-medoid'}})
            assert explicit.status_code==202
            exact_run=explicit.json()['run_id']
            assert await worker._async_main(exact_run)==0
            readback=(await client.get(f'/api/analytics/structural-surface/{exact_run}')).json()
            assert [(row['design_id'],row['design_selection_source']) for row in readback['jobs']]==[
                ('wt-d-medoid','explicit_design')]
            from database import StructureParticipant
            async with factory() as verify:
                assert await verify.get(StructureParticipant,(exact_run,'wt-d-medoid','measured','A'))
                assert not await verify.get(StructureParticipant,(exact_run,'wt-d-high','measured','A'))

        assert data["status"] == "completed"
        assert data["stats_toolkit_status"] == "ready"
        assert abs(data["physics"]["debye_length_angstrom"] - 7.85) < 0.01

        # Observed cohort patch (>= 50% persistence -> positions [5, 9], excluding pos 1 at 25%)
        assert "observed:Rab11a" in data["patch_definitions"]
        assert data["patch_definitions"]["observed:Rab11a"]["positions"] == [5, 9]

        jobs_by_id = {j["job_id"]: j for j in data["jobs"]}
        wt_job = jobs_by_id["surf-wt"]
        mut_job = jobs_by_id["surf-mut"]

        # Medoid override from cross_analysis_run_id picked wt-d-medoid despite wt-d-high having higher pLDDT!
        assert wt_job["design_id"] == "wt-d-medoid"
        assert wt_job["design_selection_source"] == "cross_analysis_medoid"
        assert mut_job["design_id"] == "mut-d0"
        assert mut_job["design_selection_source"] == "top_plddt"

        # SASA & ESP sign reversal on acidic (D5) -> basic (K5) mutation
        assert wt_job["whole_domain"]["sasa"] > 200.0
        assert wt_job["patches"]["MutSite"]["sasa"] >= 20.0
        assert mut_job["patches"]["MutSite"]["sasa"] >= 20.0
        assert wt_job["patches"]["MutSite"]["mean_esp_kTe"] < -0.5
        assert mut_job["patches"]["MutSite"]["mean_esp_kTe"] > 0.5
        assert wt_job["patches"]["observed:Rab11a"]["mean_esp_kTe"] < mut_job["patches"]["observed:Rab11a"]["mean_esp_kTe"]

        # Multi-segment subdomain summaries expose all required biophysics keys
        for key in ("sasa", "exposed_net_charge", "pos_sasa", "neg_sasa", "hydrophobic_sasa", "mean_esp_kTe"):
            assert key in wt_job["subdomains"]["SD-I"]
            assert key in wt_job["subdomains"]["SD-II"]

        # Dipole magnitude > 0
        assert wt_job["dipole_magnitude_debye"] > 0.0
        assert mut_job["dipole_magnitude_debye"] > 0.0

        # Salt bridges: LYS2-GLU9 (3.10 A) detected; adjacent LYS3-ASP4 (|3-4|=1) excluded!
        assert wt_job["salt_bridge_count"] == 1
        sb = wt_job["salt_bridges"][0]
        assert sb["pos_crop_pos"] == 2 and sb["pos_aa"] == "K"
        assert sb["neg_crop_pos"] == 9 and sb["neg_aa"] == "E"
        assert sb["min_distance_angstrom"] == pytest.approx(3.10, abs=0.01)

        # Pairwise exposed charge reversal diff detects pos 5 D -> K
        assert len(data["pairwise_charge_diffs"]) == 1
        diff = data["pairwise_charge_diffs"][0]
        assert diff["n_full_reversals"] == 1
        rev = diff["reversals"][0]
        assert rev["canonical_pos"] == 5
        assert rev["aa_a"] == "D" and rev["aa_b"] == "K"
        assert rev["delta_charge"] == pytest.approx(2.0)
        assert rev["esp_a_kTe"] < 0.0 and rev["esp_b_kTe"] > 0.0
        assert rev["is_full_reversal"] is True

        # Immutable residue_surface.parquet verified
        pq_info = data["parquet_artifacts"]["residue_surface"]
        pq_path = Path(pq_info["path"])
        assert pq_path.exists()
        assert "scientific_artifacts/by-id/surface-" in str(pq_path)
        assert pq_info["sha256"] == _sha256_path(pq_path)
        tbl = pq.read_table(pq_path)
        assert tbl.num_rows == 24  # 12 residues x 2 jobs
        assert any(imp["local_path"].endswith("/residue_surface.parquet") for imp in server.imports)
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_offline_stats_toolkit_preserves_3d_measurements_for_cross_and_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    monkeypatch.setenv("BMS_STATS_TOOLKIT_URL", "off")
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)

    res_a = _ideal_alpha_helix_backbone(8, origin=(0.0, 0.0, 0.0))
    for i, amap in enumerate(res_a):
        if i == 1:
            amap["OD1"] = amap["CA"] + np.array([0.0, 3.0, 0.0])
            amap["OD2"] = amap["CA"] + np.array([1.2, 3.0, 0.0])
        elif i == 5:
            amap["NZ"] = amap["CA"] + np.array([0.0, -3.0, 0.0])
    seq = "ADAAAKAA"
    p_list = [
        _write_mmcif_structure(
            tmp_path / f"off_m{i}.cif",
            chain_id="A",
            sequence=seq,
            residues_atoms=_transform_residue_atoms(res_a, np.eye(3), np.array([float(i) * 0.2, 0.0, 0.0])),
            plddts=[91.0] * 8,
        )
        for i in range(3)
    ]

    try:
        async with factory() as session:
            session.add(Job(id="off-j1", name="OffApo", model_id="protenix", mode="monomer", params={}, status="completed"))
            for i, p in enumerate(p_list):
                session.add(Design(id=f"off-d{i}", job_id="off-j1", name=f"off_m{i}", pdb_path=str(p), plddt_overall=91.0 - i))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 1. Cross-analysis offline
            c_post = await client.post("/api/analytics/structural-cross-analysis", json={
                "job_ids": ["off-j1"],
                "pocket_pairs": [{"label": "P1", "pos_a": 1, "pos_b": 8}],
            })
            assert c_post.status_code == 202
            c_run_id = c_post.json()["run_id"]
            assert await worker._async_main(c_run_id) == 0
            c_data = (await client.get(f"/api/analytics/structural-cross-analysis/{c_run_id}")).json()

            assert c_data["status"] == "completed"
            assert c_data["stats_toolkit_status"] == "unavailable"
            assert c_data["stats_toolkit"]["status"] == "unavailable"
            assert c_data["stats_toolkit"]["reason"] == STATS_TOOLKIT_UNAVAILABLE_REASON
            assert c_data["jobs"][0]["within_rmsd_summary"] is None
            assert c_data["pocket_widths"][0]["per_job"]["off-j1"]["summary"] is None
            # Raw 3D measurements still preserved!
            assert c_data["pocket_widths"][0]["per_job"]["off-j1"]["medoid_distance_angstrom"] > 0.0
            assert len(c_data["jobs"][0]["helix_spans"]) == 1
            assert Path(c_data["parquet_artifacts"]["rmsf"]["path"]).exists()
            assert Path(c_data["parquet_artifacts"]["within_rmsd"]["path"]).exists()

            # 2. Surface analytics offline
            s_post = await client.post("/api/analytics/structural-surface", json={
                "job_ids": ["off-j1"],
            })
            assert s_post.status_code == 202
            s_run_id = s_post.json()["run_id"]
            assert await worker._async_main(s_run_id) == 0
            s_data = (await client.get(f"/api/analytics/structural-surface/{s_run_id}")).json()

            assert s_data["status"] == "completed"
            assert s_data["stats_toolkit_status"] == "unavailable"
            assert s_data["stats_toolkit"]["status"] == "unavailable"
            assert s_data["jobs"][0]["sasa_distribution"] is None
            assert s_data["jobs"][0]["esp_distribution"] is None
            # Raw 3D surface biophysics still preserved!
            assert s_data["jobs"][0]["whole_domain"]["sasa"] > 100.0
            assert s_data["jobs"][0]["dipole_magnitude_debye"] > 0.0
            assert Path(s_data["parquet_artifacts"]["residue_surface"]["path"]).exists()
    finally:
        await engine.dispose()
        clear_workspace_cache()
