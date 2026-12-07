"""Comprehensive tests for Slice 4 cohort structural compare engine and API routes."""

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
    TOOLKIT_BACKED_ANALYSIS_TYPES,
    get_analysis_definition,
)
from services.cohort_structural_analytics import (
    _run_cohort_stats_toolkit,
    _write_cohort_parquet_tables,
    compute_cohort_selection_signature,
    compute_cohort_structural_compare,
    kabsch_superpose,
    normalize_cohort_structural_compare_params,
    parse_structure_chains,
    render_aligned_mmcif,
)
from services.stats_toolkit_client import (
    BMS_STATS_PARQUET_ROOT_MAP_ENV,
    DEFAULT_BMS_WORKSPACE_NAME,
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    clear_workspace_cache,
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


def _helix_coords(n_res: int, *, radius: float = 4.5, rise: float = 1.6, twist: float = 0.85, origin: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> np.ndarray:
    ox, oy, oz = origin
    pts = []
    for i in range(n_res):
        ang = i * twist
        pts.append([ox + radius * math.cos(ang), oy + radius * math.sin(ang), oz + i * rise])
    return np.asarray(pts, dtype=np.float64)


def _write_synthetic_pdb(
    path: Path,
    anchor_seq: str,
    anchor_ca: np.ndarray,
    anchor_plddt: list[float],
    *,
    anchor_cb: dict[int, np.ndarray] | None = None,
    partner_seq: str | None = None,
    partner_ca: np.ndarray | None = None,
    partner_plddt: list[float] | None = None,
    partner_cb: dict[int, np.ndarray] | None = None,
) -> Path:
    lines: list[str] = []
    serial = 1
    anchor_cb = anchor_cb or {}
    for idx, aa in enumerate(anchor_seq):
        res3 = _AA1_TO_AA3[aa]
        x, y, z = anchor_ca[idx]
        b = anchor_plddt[idx]
        lines.append(
            f"ATOM  {serial:5d}  CA  {res3:>3s} A{idx + 1:4d}    {x:8.3f}{y:8.3f}{z:8.3f}  1.00{b:6.2f}           C"
        )
        serial += 1
        if idx in anchor_cb:
            cx, cy, cz = anchor_cb[idx]
            lines.append(
                f"ATOM  {serial:5d}  CB  {res3:>3s} A{idx + 1:4d}    {cx:8.3f}{cy:8.3f}{cz:8.3f}  1.00{b:6.2f}           C"
            )
            serial += 1
    lines.append("TER")
    if partner_seq and partner_ca is not None:
        partner_cb = partner_cb or {}
        p_plddt = partner_plddt or [90.0] * len(partner_seq)
        for idx, aa in enumerate(partner_seq):
            res3 = _AA1_TO_AA3[aa]
            x, y, z = partner_ca[idx]
            b = p_plddt[idx]
            lines.append(
                f"ATOM  {serial:5d}  CA  {res3:>3s} B{idx + 1:4d}    {x:8.3f}{y:8.3f}{z:8.3f}  1.00{b:6.2f}           C"
            )
            serial += 1
            if idx in partner_cb:
                cx, cy, cz = partner_cb[idx]
                lines.append(
                    f"ATOM  {serial:5d}  CB  {res3:>3s} B{idx + 1:4d}    {cx:8.3f}{cy:8.3f}{cz:8.3f}  1.00{b:6.2f}           C"
                )
                serial += 1
        lines.append("TER")
    lines.append("END")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _setup_db(tmp_path: Path):
    db_path = tmp_path / "cohort_test.db"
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


class _CohortMockToolkitServer:
    """In-memory Stats Toolkit mock covering all 10 cohort tools + zero-copy Parquet import."""

    def __init__(self, *, sentinel_mode: bool = False) -> None:
        self.sentinel_mode = sentinel_mode
        self.imports: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self._seq = 0
        self._dsv_columns: dict[str, list[dict[str, Any]]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        if request.method == "GET" and request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={
                "offset": 0,
                "limit": 100,
                "workspaces": [{"workspace_id": "ws_cohort", "name": DEFAULT_BMS_WORKSPACE_NAME, "status": "active"}],
            })
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            self._seq += 1
            self.imports.append(body)
            dsv_id = f"dsv_{self._seq}"
            col_names = [
                "job_id", "job_name", "design_id", "design_name", "display_label",
                "seed", "sample", "iptm", "ptm", "conf_score", "core_rmsd",
                "partner_lrmsd", "partner_tilt_deg", "interface_contact_count",
                "mean_anchor_plddt", "mean_interface_plddt",
            ]
            cols = [{"column_id": f"c_{c}", "display_name": c, "source_name": c} for c in col_names]
            self._dsv_columns[dsv_id] = cols
            return httpx.Response(201, json={
                "dataset_version_id": dsv_id,
                "workspace_id": body["workspace_id"],
                "name": body["name"],
                "columns": cols,
            })
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            self._seq += 1
            run_id = f"run_st_{self._seq}"
            tool_id = body["tool_id"]
            self.runs.append(body)
            inputs = body.get("inputs") or {}
            variables = body.get("variables") or {}
            parameters = body.get("parameters") or {}

            if tool_id == "descriptive.summary":
                cols_in = inputs.get("columns") if isinstance(inputs.get("columns"), dict) else {}
                if not cols_in and variables:
                    cols_in = {cid.removeprefix("c_"): [1.0, 2.0, 3.0] for cid in variables.get("columns", [])}
                cols_out = {}
                for k, vals in cols_in.items():
                    finite = [float(v) for v in vals if v is not None]
                    n = len(finite)
                    if self.sentinel_mode:
                        if k.endswith("::iptm"):
                            med = 0.7777
                        elif k.startswith("contact_dist::"):
                            med = 3.1415
                        else:
                            med = 0.5555
                    else:
                        s = sorted(finite)
                        med = s[n // 2] if n else None
                    cols_out[k] = {
                        "count": n,
                        "mean": (sum(finite) / n) if n else None,
                        "median": med,
                        "std": 0.1 if n >= 2 else None,
                        "min": min(finite) if n else None,
                        "max": max(finite) if n else None,
                        "q1": min(finite) if n else None,
                        "q3": max(finite) if n else None,
                        "iqr": (max(finite) - min(finite)) if n else None,
                    }
                result = {"keys": list(cols_out.keys()), "columns": cols_out, "method_version": "1.0.0"}
            elif tool_id == "descriptive.hierarchical_summary":
                expected = inputs.get("expected") or {}
                series = inputs.get("series") or {}
                result = {
                    "outer_keys": list(expected.keys()),
                    "value_mode": "numeric",
                    "series_keys": list(series.keys()),
                    "series_results": {sk: {"has_valid_data": True, "between_variance": 0.05} for sk in series},
                    "method_version": "1.0.0",
                }
            elif tool_id == "inference.kruskal_wallis":
                levels = parameters.get("level_order") or inputs.get("level_order") or ["g1", "g2"]
                result = {
                    "statistic": 5.4,
                    "degrees_of_freedom": max(1, len(levels) - 1),
                    "p_value": 0.02,
                    "alpha": 0.05,
                    "significant": True,
                    "epsilon_squared": 0.45,
                    "levels": levels,
                    "pairwise": [],
                    "method_version": "1.0.0",
                }
            elif tool_id == "inference.mann_whitney_u":
                result = {
                    "statistic": 2.0,
                    "p_value": 0.03,
                    "alpha": 0.05,
                    "significant": True,
                    "rank_biserial_correlation": -0.75,
                    "cliffs_delta": -0.75,
                    "method_version": "1.0.0",
                }
            elif tool_id == "inference.binomial_exact":
                k = int(inputs["successes"])
                n = int(inputs["trials"])
                p = k / n
                result = {
                    "successes": k,
                    "trials": n,
                    "observed_proportion": p,
                    "p_value": 0.25,
                    "ci_low": 0.1111 if self.sentinel_mode else max(0.0, p - 0.15),
                    "ci_high": 0.9999 if self.sentinel_mode else min(1.0, p + 0.15),
                    "method_version": "1.0.0",
                }
            elif tool_id == "inference.two_proportion_test":
                result = {
                    "successes_a": inputs["successes_a"],
                    "trials_a": inputs["trials_a"],
                    "successes_b": inputs["successes_b"],
                    "trials_b": inputs["trials_b"],
                    "method": inputs.get("method", "fisher_exact"),
                    "p_value": 0.04321 if self.sentinel_mode else 0.12,
                    "odds_ratio": 2.0,
                    "method_version": "1.0.0",
                }
            elif tool_id == "inference.adjust_p_values":
                pvals = inputs["p_values"]
                adj = [0.08642 for _ in pvals] if self.sentinel_mode else [min(1.0, float(p) * 1.5) for p in pvals]
                result = {
                    "original_p_values": pvals,
                    "adjusted_p_values": adj,
                    "reject": [q < 0.05 for q in adj],
                    "method": inputs["method"],
                    "family_size": len(pvals),
                    "method_version": "1.0.0",
                }
            elif tool_id == "inference.correlation_matrix":
                keys = list((inputs.get("columns") or {}).keys()) or [cid.removeprefix("c_") for cid in variables.get("columns", [])]
                m = len(keys)
                result = {
                    "keys": keys,
                    "method": "spearman",
                    "p_adjust_method": "benjamini_hochberg",
                    "correlation_matrix": [[1.0 if i == j else 0.5 for j in range(m)] for i in range(m)],
                    "p_value_matrix": [[0.0 if i == j else 0.04 for j in range(m)] for i in range(m)],
                    "adjusted_p_value_matrix": [[0.0 if i == j else 0.08 for j in range(m)] for i in range(m)],
                    "pairs": [],
                    "method_version": "1.0.0",
                }
            elif tool_id == "ranking.pareto_front":
                n_rows = len(inputs.get("rows", [])) if "rows" in inputs else 4
                result = {
                    "n_rows": n_rows,
                    "pareto_count": min(2, n_rows),
                    "is_pareto_front": [i < 2 for i in range(n_rows)],
                    "front_ranks": [1 if i < 2 else 2 for i in range(n_rows)],
                    "pareto_indices": list(range(min(2, n_rows))),
                    "method_version": "1.0.0",
                }
            elif tool_id == "multivariate.pca":
                n_samples = len(inputs.get("matrix", [])) if "matrix" in inputs else 4
                fnames = inputs.get("feature_names") or [cid.removeprefix("c_") for cid in variables.get("matrix", [])]
                result = {
                    "n_samples": n_samples,
                    "n_features": len(fnames),
                    "n_components": 2,
                    "feature_names": fnames,
                    "scores": [[float(i), -float(i)] for i in range(n_samples)],
                    "loadings": [[0.5] * len(fnames), [-0.5] * len(fnames)],
                    "explained_variance_ratio": [0.75, 0.20],
                    "method_version": "1.0.0",
                }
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

    def client(self, base_url: str = "http://stats-cohort.test") -> StatsToolkitClient:
        return StatsToolkitClient(base_url=base_url, transport=httpx.MockTransport(self.handler))


def _build_test_app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(analytics_router.router, prefix="/api/analytics")

    async def _override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    return app


def test_registry_registration_and_zero_local_stats_math_ast() -> None:
    defn = get_analysis_definition(COHORT_STRUCTURAL_COMPARE_ANALYSIS)
    assert defn is not None
    assert defn.subject_kind == "selection"
    assert defn.toolkit_backed is True
    assert COHORT_STRUCTURAL_COMPARE_ANALYSIS in TOOLKIT_BACKED_ANALYSIS_TYPES

    service_path = Path(__file__).resolve().parents[1] / "services" / "cohort_structural_analytics.py"
    source = service_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(( "scipy.stats", "statsmodels", "statistics" ))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith(( "scipy.stats", "statsmodels", "statistics" ))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "np":
            assert node.attr not in {"std", "percentile", "quantile", "median", "corrcoef", "histogram"}


@pytest.mark.asyncio
async def test_paralogs_5aa_indel_low_plddt_tail_kabsch_and_canonical_axis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)
    server = _CohortMockToolkitServer(sentinel_mode=True)
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: server.client())
    monkeypatch.setenv(
        BMS_STATS_PARQUET_ROOT_MAP_ENV,
        f"{tmp_path / 'scientific_artifacts' / 'by-id'}=/mnt/private/bms-readonly/scientific_artifacts",
    )

    core_seq_pre = "ACDEFGHIK"
    core_seq_post = "LMNPQRSTQWY"
    tail_seq = "VVVVV"
    ref_seq = core_seq_pre + core_seq_post + tail_seq
    paralog_seq = core_seq_pre + "GGSGG" + core_seq_post + tail_seq
    partner_seq = "DEFGHIKLMNPQ"

    ref_anchor_ca = _helix_coords(len(ref_seq), radius=6.0, rise=1.7, twist=0.9)
    ref_anchor_plddt = [92.0] * 20 + [35.0] * 5
    ref_partner_ca = _helix_coords(len(partner_seq), radius=4.0, rise=1.5, twist=0.8, origin=(16.5, 0.0, 4.0))
    ref_partner_plddt = [91.0] * len(partner_seq)

    r_true = _rot_matrix_axis_angle(np.array([1.0, 2.0, 3.0]), 42.0)
    t_true = np.array([15.5, -8.2, 22.0], dtype=np.float64)
    ins_ca = np.array([[10.0 + i * 1.5, 8.0 + i, 15.0] for i in range(5)], dtype=np.float64)
    tail_displaced = ref_anchor_ca[20:] + np.array([30.0, -25.0, 40.0], dtype=np.float64)
    paralog_in_ref = np.vstack([ref_anchor_ca[:9], ins_ca, ref_anchor_ca[9:20], tail_displaced])
    paralog_plddt = [92.0] * 9 + [70.0] * 5 + [92.0] * 11 + [35.0] * 5

    paralog_anchor_raw = (paralog_in_ref - t_true) @ r_true

    p_centroid = np.sum(ref_partner_ca, axis=0) / float(len(ref_partner_ca))
    r_tilt = _rot_matrix_axis_angle(np.array([0.0, 0.0, 1.0]), 18.0)
    partner_tilted_in_ref = (ref_partner_ca - p_centroid) @ r_tilt.T + p_centroid
    partner_raw = (partner_tilted_in_ref - t_true) @ r_true

    ref_anchor_cb = {2: ref_partner_ca[0] + np.array([-3.2, 0.0, 0.0]), 11: ref_partner_ca[5] + np.array([-4.45, 0.0, 0.0])}
    par_cb2_ref = partner_tilted_in_ref[0] + np.array([-3.2, 0.0, 0.0])
    par_cb16_ref = partner_tilted_in_ref[5] + np.array([-6.5, 0.0, 0.0])
    paralog_anchor_cb = {
        2: (par_cb2_ref - t_true) @ r_true,
        16: (par_cb16_ref - t_true) @ r_true,
    }

    ref_files = []
    par_files = []
    for i in range(3):
        rf = _write_synthetic_pdb(
            tmp_path / f"ref_seed_10{i}_sample_{i}.pdb",
            ref_seq, ref_anchor_ca, ref_anchor_plddt,
            anchor_cb=ref_anchor_cb,
            partner_seq=partner_seq, partner_ca=ref_partner_ca, partner_plddt=ref_partner_plddt,
        )
        ref_files.append(rf)
        pf = _write_synthetic_pdb(
            tmp_path / f"par_seed_20{i}_sample_{i}.pdb",
            paralog_seq, paralog_anchor_raw, paralog_plddt,
            anchor_cb=paralog_anchor_cb,
            partner_seq=partner_seq, partner_ca=partner_raw, partner_plddt=ref_partner_plddt,
        )
        par_files.append(pf)

    apo_plddt = list(ref_anchor_plddt)
    apo_plddt[2] = 70.0
    apo_file = _write_synthetic_pdb(tmp_path / "apo_ref.pdb", ref_seq, ref_anchor_ca, apo_plddt)

    try:
        async with factory() as session:
            session.add(Job(
                id="job-ref", name="22_Ba", model_id="protenix", mode="complex",
                params={"chain_labels": {"A": "MyoVBa_GTD", "B": "Rab11a"}}, status="completed",
            ))
            session.add(Job(
                id="job-par", name="22_Bb", model_id="protenix", mode="complex",
                params={"complex_components": [{"name": "MyoVBb_GTD", "chain_ids": ["A"]}, {"name": "Rab11a", "chain_ids": ["B"]}]},
                status="completed",
            ))
            session.add(Job(
                id="job-apo", name="22_Ba_apo", model_id="protenix", mode="monomer",
                params={}, status="completed",
            ))
            for i, rf in enumerate(ref_files):
                session.add(Design(
                    id=f"ref-d{i}", job_id="job-ref", name=f"22_Ba_seed_10{i}_sample_{i}",
                    pdb_path=str(rf), iptm=0.85 + 0.02 * i, ptm=0.82 + 0.01 * i, conf_score=0.84 + 0.01 * i,
                    plddt_overall=90.0,
                ))
            for i, pf in enumerate(par_files):
                session.add(Design(
                    id=f"par-d{i}", job_id="job-par", name=f"22_Bb_seed_20{i}_sample_{i}",
                    pdb_path=str(pf), iptm=0.72 + 0.02 * i, ptm=0.75 + 0.01 * i, conf_score=0.74 + 0.01 * i,
                    plddt_overall=86.0,
                ))
            session.add(Design(
                id="apo-d0", job_id="job-apo", name="22_Ba_apo_sample_0",
                pdb_path=str(apo_file), ptm=0.80, plddt_overall=85.0,
            ))
            await session.commit()

            params = normalize_cohort_structural_compare_params({
                "job_ids": ["job-ref", "job-par"],
                "reference_job_id": "job-ref",
                "anchor_chain": "A",
                "partner_chain": "B",
                "apo_job_ids": ["job-apo"],
                "plddt_threshold": 80.0,
                "contact_cutoff_angstrom": 4.5,
                "reference_sequence": ref_seq,
                "reference_numbering_offset": 1701,
                "reference_label": "4LX0",
            })
            sig = await compute_cohort_selection_signature(session, params)
            full_result, summary, inline_payload, primary_run = await compute_cohort_structural_compare(
                session,
                selection_signature=sig,
                params=params,
                cache_key="testcache123",
                bms_run_id="run-test-1",
            )

        assert inline_payload is None
        assert primary_run is not None

        runs_by_id = {r["job_id"]: r for r in full_result["runs"]}
        par_run = runs_by_id["job-par"]
        assert par_run["anchor_length"] == len(paralog_seq)
        assert par_run["aligned_residues"] == 25
        assert par_run["core_residues"] == 20
        assert par_run["chain_labels"] == {"A": "MyoVBb_GTD", "B": "Rab11a"}
        assert runs_by_id["job-ref"]["chain_labels"] == {"A": "MyoVBa_GTD", "B": "Rab11a"}

        par_models = [m for m in full_result["models"] if m["job_id"] == "job-par"]
        assert len(par_models) == 3
        m0 = par_models[0]
        assert m0["core_rmsd"] is not None and m0["core_rmsd"] < 1e-3
        assert m0["partner_tilt_deg"] is not None and abs(m0["partner_tilt_deg"] - 18.0) < 0.15
        assert m0["partner_lrmsd"] is not None and m0["partner_lrmsd"] > 0.5
        assert m0["seed"] == 200 and m0["sample"] == 0 and m0["display_label"] == "s200 · #1"

        mat = np.asarray(m0["transform_row_major_4x4"], dtype=np.float64).reshape(4, 4)
        assert np.allclose(mat[3, :], [0.0, 0.0, 0.0, 1.0])
        assert abs(float(np.linalg.det(mat[:3, :3])) - 1.0) < 1e-6
        par_core_raw = np.vstack([paralog_anchor_raw[:9], paralog_anchor_raw[14:25]])
        par_core_hom = np.hstack([par_core_raw, np.ones((20, 1))])
        mapped_core = (par_core_hom @ mat.T)[:, :3]
        assert float(np.max(np.linalg.norm(mapped_core - ref_anchor_ca[:20], axis=1))) < 1e-3

        plddt_by_pos = {r["aligned_pos"]: r for r in full_result["residue_plddt"]}
        assert plddt_by_pos[1718]["canonical_label"] == "4LX0:Q1718"
        assert plddt_by_pos[1703]["per_run_plddt"]["job-ref"] == pytest.approx(92.0)
        assert plddt_by_pos[1703]["per_run_delta_plddt"]["job-ref"] == pytest.approx(22.0)
        assert plddt_by_pos[1701]["per_run_delta_plddt"]["job-ref"] == pytest.approx(0.0)

        contacts_by_pos = {c["aligned_pos"]: c for c in full_result["contacts"]}
        assert 1703 in contacts_by_pos and 1712 in contacts_by_pos
        assert contacts_by_pos[1703]["per_run"]["job-ref"]["k"] == 3
        assert contacts_by_pos[1703]["per_run"]["job-ref"]["n"] == 3
        assert contacts_by_pos[1703]["per_run"]["job-ref"]["persistence"] == 1.0
        assert contacts_by_pos[1703]["per_run"]["job-par"]["k"] == 3
        assert contacts_by_pos[1712]["per_run"]["job-ref"]["k"] == 3
        assert contacts_by_pos[1712]["per_run"]["job-par"]["k"] == 0
        assert contacts_by_pos[1712]["per_run"]["job-par"]["persistence"] == 0.0

        pq_arts = full_result["parquet_artifacts"]
        assert set(pq_arts.keys()) == {"models", "contacts", "residue_plddt"}
        for key, expected_rows in [("models", 6), ("contacts", 12), ("residue_plddt", 150)]:
            info = pq_arts[key]
            p = Path(info["path"])
            assert p.exists()
            assert f"scientific_artifacts/by-id/cohort-testcache123/{key}.parquet" in str(p)
            assert info["sha256"] == _sha256_path(p)
            assert info["rows"] == expected_rows
            tbl = pq.read_table(p)
            assert tbl.num_rows == expected_rows
        assert len(server.imports) >= 1
        assert server.imports[0]["local_path"] == "/mnt/private/bms-readonly/scientific_artifacts/cohort-testcache123/models.parquet"
        assert server.imports[0]["expected_sha256"] == pq_arts["models"]["sha256"]

        st_block = full_result["stats_toolkit"]
        assert st_block["status"] == "ready"
        expected_tools = {
            "descriptive.summary",
            "descriptive.hierarchical_summary",
            "inference.kruskal_wallis",
            "inference.mann_whitney_u",
            "inference.binomial_exact",
            "inference.two_proportion_test",
            "inference.adjust_p_values",
            "inference.correlation_matrix",
            "ranking.pareto_front",
            "multivariate.pca",
        }
        assert expected_tools <= set(st_block["tools_invoked"])
        assert runs_by_id["job-ref"]["iptm_median"] == pytest.approx(0.7777)
        assert contacts_by_pos[1703]["per_run"]["job-ref"]["min_dist_median"] == pytest.approx(3.1415)
        assert contacts_by_pos[1703]["per_run"]["job-ref"]["ci_low"] == pytest.approx(0.1111)
        assert contacts_by_pos[1703]["per_run"]["job-ref"]["ci_high"] == pytest.approx(0.9999)
        assert contacts_by_pos[1703]["per_run"]["job-ref"]["fisher_p"] is None
        assert contacts_by_pos[1703]["per_run"]["job-par"]["fisher_p"] == pytest.approx(0.04321)
        assert contacts_by_pos[1703]["per_run"]["job-par"]["fdr_q"] == pytest.approx(0.08642)
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_offline_stats_toolkit_preserves_geometry_contacts_plddt_and_parquet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    monkeypatch.setenv("BMS_STATS_TOOLKIT_URL", "off")
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)

    seq_a = "ACDEFGHIKLMNPQ"
    seq_b = "DEFGHIKLMN"
    ca_a = _helix_coords(len(seq_a))
    ca_b = _helix_coords(len(seq_b), origin=(15.0, 0.0, 2.0))
    cb_a = {3: ca_b[0] + np.array([-3.0, 0.0, 0.0])}
    p1 = _write_synthetic_pdb(tmp_path / "off1.pdb", seq_a, ca_a, [91.0] * len(seq_a), anchor_cb=cb_a, partner_seq=seq_b, partner_ca=ca_b)
    p2 = _write_synthetic_pdb(tmp_path / "off2.pdb", seq_a, ca_a + np.array([5.0, 1.0, -2.0]), [89.0] * len(seq_a), anchor_cb={3: cb_a[3] + np.array([5.0, 1.0, -2.0])}, partner_seq=seq_b, partner_ca=ca_b + np.array([5.0, 1.0, -2.0]))
    p_apo = _write_synthetic_pdb(tmp_path / "off_apo.pdb", seq_a, ca_a, [71.0] * len(seq_a))

    try:
        async with factory() as session:
            session.add(Job(id="off-j1", name="r1", model_id="boltz2", mode="complex", params={}, status="completed"))
            session.add(Job(id="off-j2", name="r2", model_id="boltz2", mode="complex", params={}, status="completed"))
            session.add(Job(id="off-apo", name="r1_apo", model_id="boltz2", mode="monomer", params={}, status="completed"))
            session.add(Design(id="od1", job_id="off-j1", name="seed_1_sample_0", pdb_path=str(p1), iptm=0.88, ptm=0.84))
            session.add(Design(id="od2", job_id="off-j2", name="seed_2_sample_0", pdb_path=str(p2), iptm=0.81, ptm=0.79))
            session.add(Design(id="oapo", job_id="off-apo", name="apo_0", pdb_path=str(p_apo), ptm=0.80))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            post_resp = await client.post("/api/analytics/cohort-compare", json={
                "job_ids": ["off-j1", "off-j2"],
                "reference_job_id": "off-j1",
                "apo_job_ids": ["off-apo"],
            })
            assert post_resp.status_code == 202
            run_id = post_resp.json()["run_id"]

        assert await worker._async_main(run_id) == 0

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            get_resp = await client.get(f"/api/analytics/cohort-compare/{run_id}")
            assert get_resp.status_code == 200
            data = get_resp.json()

        assert data["status"] == "completed"
        assert data["stats_toolkit"]["status"] == "unavailable"
        assert data["stats_toolkit"]["reason"] == STATS_TOOLKIT_UNAVAILABLE_REASON
        assert len(data["runs"]) == 2
        assert len(data["models"]) == 2
        assert data["models"][1]["core_rmsd"] < 1e-4
        assert len(data["models"][1]["transform_row_major_4x4"]) == 16
        assert data["runs"][0]["iptm_median"] is None
        assert len(data["contacts"]) == 1
        assert data["contacts"][0]["per_run"]["off-j1"]["k"] == 1
        assert data["contacts"][0]["per_run"]["off-j1"]["n"] == 1
        assert data["contacts"][0]["per_run"]["off-j1"]["ci_low"] is None
        assert data["contacts"][0]["per_run"]["off-j1"]["min_dist_median"] is None
        assert data["residue_plddt"][0]["per_run_delta_plddt"]["off-j1"] == pytest.approx(20.0)
        assert set(data["parquet_artifacts"].keys()) == {"models", "contacts", "residue_plddt"}
        for info in data["parquet_artifacts"].values():
            assert Path(info["path"]).exists()
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_routes_cache_hit_tsv_and_aligned_cif_immutability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)
    server = _CohortMockToolkitServer(sentinel_mode=False)
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: server.client())

    seq_a = "ACDEFGHIKLMNPQRS"
    seq_b = "DEFGHIKLMN"
    ca_a = _helix_coords(len(seq_a))
    ca_b = _helix_coords(len(seq_b), origin=(12.0, 0.0, 2.0))
    r_shift = _rot_matrix_axis_angle(np.array([0.0, 1.0, 0.0]), 35.0)
    t_shift = np.array([-12.0, 9.0, 4.5], dtype=np.float64)
    ca_a_moved = (ca_a - t_shift) @ r_shift
    ca_b_moved = (ca_b - t_shift) @ r_shift

    p1 = _write_synthetic_pdb(tmp_path / "c1.pdb", seq_a, ca_a, [93.0] * len(seq_a), partner_seq=seq_b, partner_ca=ca_b)
    p2 = _write_synthetic_pdb(tmp_path / "c2.pdb", seq_a, ca_a_moved, [93.0] * len(seq_a), partner_seq=seq_b, partner_ca=ca_b_moved)
    raw_p2_sha_before = _sha256_path(p2)

    try:
        async with factory() as session:
            session.add(Job(
                id="route-j1", name="RunOne", model_id="protenix", mode="complex",
                params={"chain_labels": {"A": "AnchorOne", "B": "PartnerOne"}}, status="completed",
            ))
            session.add(Job(
                id="route-j2", name="RunTwo", model_id="protenix", mode="complex",
                params={"chain_labels": {"A": "MyoVBa_GTD", "B": "Rab11a"}}, status="completed",
            ))
            session.add(Design(id="rd1", job_id="route-j1", name="seed_10_sample_0", pdb_path=str(p1), iptm=0.90, ptm=0.87, conf_score=0.89))
            session.add(Design(id="rd2", job_id="route-j2", name="seed_20_sample_0", pdb_path=str(p2), iptm=0.82, ptm=0.80, conf_score=0.81))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.post("/api/analytics/cohort-compare", json={
                "job_ids": ["route-j1", "route-j2"],
                "reference_job_id": "route-j1",
            })
            assert r1.status_code == 202
            b1 = r1.json()
            assert b1["status"] == "queued"
            assert b1["cache_hit"] is False
            run_id = b1["run_id"]

            assert await worker._async_main(run_id) == 0

            r2 = await client.post("/api/analytics/cohort-compare", json={
                "job_ids": ["route-j2", "route-j1"],
                "reference_job_id": "route-j1",
            })
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["run_id"] == run_id
            assert b2["cache_hit"] is True
            assert b2["selection_signature"] == b1["selection_signature"]
            assert b2["status"] == "completed"

            r3 = await client.post("/api/analytics/cohort-compare", json={
                "job_ids": ["route-j1", "route-j2"],
                "reference_job_id": "route-j1",
                "force_refresh": True,
            })
            assert r3.status_code == 202
            assert r3.json()["run_id"] != run_id

            tsv_resp = await client.get(f"/api/analytics/cohort-compare/{run_id}/export.tsv")
            assert tsv_resp.status_code == 200
            assert "text/tab-separated-values" in tsv_resp.headers["content-type"]
            tsv_lines = [ln for ln in tsv_resp.text.splitlines() if ln.strip()]
            assert len(tsv_lines) == 3
            assert "core_rmsd" in tsv_lines[0]

            cif_resp = await client.get(
                f"/api/analytics/cohort-compare/{run_id}/aligned-cif",
                params={"job_id": "route-j2", "design_id": "rd2"},
            )
            assert cif_resp.status_code == 200
            assert "chemical/x-mmcif" in cif_resp.headers["content-type"]
            doc = gemmi.cif.read_string(cif_resp.text)
            block = doc.sole_block()
            descs = [gemmi.cif.as_string(v) for v in block.find_values("_entity.pdbx_description")]
            assert "MyoVBa_GTD" in descs
            assert "Rab11a" in descs

            aligned_st = gemmi.make_structure_from_block(block)
            aligned_a = aligned_st[0].find_chain("A")
            aligned_coords = np.array([[r.find_atom("CA", "*").pos.x, r.find_atom("CA", "*").pos.y, r.find_atom("CA", "*").pos.z] for r in aligned_a])
            assert float(np.max(np.linalg.norm(aligned_coords - ca_a, axis=1))) < 1e-3

            assert _sha256_path(p2) == raw_p2_sha_before
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_1000_row_synthetic_cohort_windowing_scale_and_parquet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    factory, engine = await _setup_db(tmp_path)
    _bind_test_env(monkeypatch, tmp_path, factory)
    server = _CohortMockToolkitServer(sentinel_mode=False)
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: server.client())
    monkeypatch.setenv(
        BMS_STATS_PARQUET_ROOT_MAP_ENV,
        f"{tmp_path / 'scientific_artifacts' / 'by-id'}=/mnt/private/bms-readonly/scientific_artifacts",
    )

    job_ids = [f"syn-job-{j}" for j in range(4)]
    models: list[dict[str, Any]] = []
    for idx in range(1000):
        j_idx = idx // 250
        jid = job_ids[j_idx]
        local_i = idx % 250
        seed = 100 + (local_i // 50)
        sample = local_i % 50
        models.append({
            "job_id": jid,
            "job_name": f"SynthRun_{j_idx}",
            "design_id": f"syn-{idx}",
            "design_name": f"syn_{jid}_s{seed}_m{sample}",
            "display_label": f"s{seed} · #{sample + 1}",
            "seed": seed,
            "sample": sample,
            "iptm": round(0.60 + 0.05 * j_idx + 0.0005 * local_i, 4),
            "ptm": round(0.65 + 0.04 * j_idx + 0.0004 * local_i, 4),
            "conf_score": round(0.62 + 0.04 * j_idx + 0.0004 * local_i, 4),
            "core_rmsd": round(0.5 + 0.3 * j_idx + 0.002 * local_i, 4),
            "partner_lrmsd": round(1.0 + 0.4 * j_idx + 0.003 * local_i, 4),
            "partner_tilt_deg": round(2.0 + 3.0 * j_idx + 0.01 * local_i, 4),
            "interface_contact_count": 10 + j_idx * 3 + (local_i % 5),
            "mean_anchor_plddt": round(88.0 + 0.01 * local_i, 3),
            "mean_interface_plddt": round(85.0 + 0.02 * local_i, 3),
            "transform_row_major_4x4": [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0],
        })

    runs = [
        {
            "job_id": jid,
            "job_name": f"SynthRun_{j_idx}",
            "chain_labels": {"A": "Anchor", "B": "Partner"},
            "anchor_chain": "A",
            "partner_chain": "B",
            "n_models": 250,
            "n_seeds": 5,
            "anchor_length": 100,
            "aligned_residues": 100,
            "core_residues": 90,
            "representative_design_id": f"syn-{j_idx * 250}",
            "representative_design_name": f"syn_{jid}_s100_m0",
            "representative_pdb_url": f"/api/designs/syn-{j_idx * 250}/structure",
            "aligned_cif_url": "",
            "transform_row_major_4x4": [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0],
            "is_reference": j_idx == 0,
            "core_rmsd_median": None,
            "partner_lrmsd_median": None,
            "partner_tilt_deg_median": None,
            "iptm_median": None,
            "ptm_median": None,
        }
        for j_idx, jid in enumerate(job_ids)
    ]
    contacts = [
        {
            "aligned_pos": 10,
            "canonical_label": "W10",
            "reference_residue": "W10",
            "per_run": {
                jid: {"residue": "W10", "res_num": 10, "k": 200, "n": 250, "persistence": 0.80, "min_dist_median": None, "ci_low": None, "ci_high": None, "fisher_p": None, "fdr_q": None}
                for jid in job_ids
            },
        },
        {
            "aligned_pos": 42,
            "canonical_label": "K42",
            "reference_residue": "K42",
            "per_run": {
                jid: {"residue": "K42", "res_num": 42, "k": 25, "n": 250, "persistence": 0.10, "min_dist_median": None, "ci_low": None, "ci_high": None, "fisher_p": None, "fdr_q": None}
                for jid in job_ids
            },
        },
    ]
    pq_arts = _write_cohort_parquet_tables(
        "scale1000",
        models_rows=models,
        contacts_rows=[],
        plddt_rows=[],
    )
    assert pq_arts["models"]["rows"] == 1000

    st_block, _primary = _run_cohort_stats_toolkit(
        cache_key="scale1000",
        bms_run_id="run-scale-1000",
        reference_job_id=job_ids[0],
        ordered_job_ids=job_ids,
        runs_list=runs,
        models_list=models,
        contacts_list=contacts,
        contact_min_dists={},
        parquet_artifacts=pq_arts,
    )
    assert st_block["status"] == "ready"
    assert "multivariate.pca" in st_block["tools_invoked"]
    assert "ranking.pareto_front" in st_block["tools_invoked"]
    assert "inference.kruskal_wallis" in st_block["tools_invoked"]
    assert any(imp["local_path"].endswith("/cohort-scale1000/models.parquet") for imp in server.imports)

    full_payload = {
        "selection_signature": "s" * 64,
        "config": {"job_ids": job_ids, "reference_job_id": job_ids[0]},
        "runs": runs,
        "models": models,
        "contacts": contacts,
        "residue_plddt": [],
        "parquet_artifacts": pq_arts,
        "stats_toolkit": st_block,
    }

    try:
        result_file = tmp_path / "analysis_cache" / "selection" / ("s" * 64) / COHORT_STRUCTURAL_COMPARE_ANALYSIS / "ck" / "run-scale-1000" / "result.json"
        result_file.parent.mkdir(parents=True, exist_ok=True)
        result_file.write_text(json.dumps(full_payload), encoding="utf-8")

        async with factory() as session:
            session.add(AnalysisRun(
                id="run-scale-1000",
                subject_kind="selection",
                subject_id="s" * 64,
                analysis_type=COHORT_STRUCTURAL_COMPARE_ANALYSIS,
                status="completed",
                resource_class="cpu_heavy",
                params_json={"job_ids": job_ids, "reference_job_id": job_ids[0]},
                params_hash="p" * 64,
                input_signature="s" * 64,
                code_version="2026-12-05-v1",
                cache_key="ck",
                artifact_manifest={"result_json": str(result_file.relative_to(tmp_path))},
                completed_at=datetime.utcnow(),
            ))
            await session.commit()

        app = _build_test_app(factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            p_default = (await client.get("/api/analytics/cohort-compare/run-scale-1000")).json()
            assert p_default["models_total"] == 1000
            assert len(p_default["models"]) == 500
            assert p_default["models_offset"] == 0
            assert p_default["models_limit"] == 500

            p_page = (await client.get(
                "/api/analytics/cohort-compare/run-scale-1000",
                params={"limit_models": 100, "offset_models": 250, "min_contact_persistence": 0.5},
            )).json()
            assert p_page["models_total"] == 1000
            assert len(p_page["models"]) == 100
            assert p_page["models"][0]["design_id"] == "syn-250"
            assert [c["aligned_pos"] for c in p_page["contacts"]] == [10]

            p_job = (await client.get(
                "/api/analytics/cohort-compare/run-scale-1000",
                params={"job_id": "syn-job-2", "limit_models": 100, "offset_models": 50},
            )).json()
            assert p_job["models_total"] == 250
            assert len(p_job["models"]) == 100
            assert all(m["job_id"] == "syn-job-2" for m in p_job["models"])
            assert p_job["models"][0]["design_id"] == "syn-550"

            tsv_resp = await client.get("/api/analytics/cohort-compare/run-scale-1000/export.tsv")
            assert tsv_resp.status_code == 200
            assert len([ln for ln in tsv_resp.text.splitlines() if ln.strip()]) == 1001
    finally:
        await engine.dispose()
        clear_workspace_cache()
