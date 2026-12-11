"""Schema-strict tests for BMS Advanced Protein Statistics Pack — Slice 2.

Covers:
1. Multipart Parquet upload (`import_parquet_bytes`) and automatic overflow
   (`run_tool_with_parquet_overflow`) across per-tool inline caps (10,000 standard,
   5,000 PCA, 50,000 classification_metrics, and 12 MiB serialized JSON cap).
2. Metric expansion (`ipsae`, `ipsae_target_to_binder`/`ipsae_t2b`,
   `ipsae_binder_to_target`/`ipsae_b2t`, `complex_ipde`, `pair_iptm_AB` for both
   Boltz-2 nested dicts and Protenix nested lists) + `METRIC_METADATA` + `/capabilities`
   `metrics_catalog` and expanded required tools.
3. Enhanced `/paired-compare` (`pair_labels` -> labeled `plot_pairs`) and
   `/calibration-screening` (`exclude_groups`, `aggregation_unit` via batched
   `descriptive.summary`, automatic lower-is-better negation with `inverted_for_roc=True`,
   and multi-series `comparison_series` overlay run).
4. New `POST /api/analytics/protein-stats/factorial-matrix` endpoint (batched cell
   summaries & seed means, automatic largest complete rectangular sub-grid selection,
   single-seed saturation skip, Euclidean distance clustering -> PCA with `sample_labels`
   and cluster `group_labels`, pairwise Mann-Whitney contrasts + BH-FDR, and strict
   offline `stats_toolkit_status='unavailable'` with zero local math).
"""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, Design, Job, get_session
from routers.protein_stats import get_toolkit_client, router as protein_stats_router
from services.protein_advanced_stats import (
    CalibrationScreeningRequest,
    FactorialCellSpec,
    FactorialMatrixRequest,
    METRIC_METADATA,
    PROTEIN_STATS_REQUIRED_TOOLS,
    PairedCompareEntry,
    PairedCompareRequest,
    discover_capabilities,
    extract_design_metric,
    is_lower_is_better_metric,
    normalize_metric_name,
    run_calibration_screening,
    run_factorial_matrix,
    run_paired_compare,
)
from services.stats_toolkit_client import (
    DEFAULT_INLINE_VECTOR_CAP,
    INLINE_JSON_OVERFLOW_BYTES,
    StatsToolkitClient,
    StatsToolkitValidationError,
    TOOL_INLINE_ROW_CAPS,
    clear_workspace_cache,
)
from tests.test_protein_advanced_stats import SchemaStrictFakeStatsToolkitClient


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def _build_test_app(session: AsyncSession, toolkit_client: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(protein_stats_router)

    async def _override_session():
        yield session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_toolkit_client] = lambda: toolkit_client
    return app


def _extract_multipart_parquet(request: httpx.Request) -> tuple[dict[str, str], bytes]:
    """Parse multipart/form-data fields and raw Parquet file payload from an httpx.Request."""
    content_type = request.headers.get("content-type", "")
    assert "multipart/form-data" in content_type.lower()
    boundary_token = content_type.split("boundary=", 1)[1].strip().strip('"')
    boundary = f"--{boundary_token}".encode("utf-8")
    fields: dict[str, str] = {}
    file_bytes = b""
    for part in request.content.split(boundary)[1:]:
        if part.startswith(b"--") or not part.strip():
            continue
        header_blob, _, body = part.partition(b"\r\n\r\n")
        body = body[:-2] if body.endswith(b"\r\n") else body
        headers_text = header_blob.decode("utf-8", errors="replace")
        if 'name="file"' in headers_text:
            file_bytes = body
        elif 'name="workspace_id"' in headers_text:
            fields["workspace_id"] = body.decode("utf-8")
        elif 'name="name"' in headers_text:
            fields["name"] = body.decode("utf-8")
    return fields, file_bytes


async def _seed_factorial_matrix_jobs(
    session: AsyncSession,
    *,
    rows: tuple[str, ...] = ("R1", "R2", "R3", "R4"),
    cols: tuple[str, ...] = ("C1", "C2", "C3"),
    missing_cells: set[tuple[str, str]] | None = None,
    n_seeds: int = 3,
    n_samples_per_seed: int = 2,
) -> list[dict[str, Any]]:
    """Seed a multi-seed factorial matrix of jobs and designs with deterministic ipsae & ipde."""
    missing = set(missing_cells or ())
    specs: list[dict[str, Any]] = []
    for r_idx, row in enumerate(rows):
        for c_idx, col in enumerate(cols):
            if (row, col) in missing:
                continue
            jid = f"job-{row}-{col}"
            expected_pos = (r_idx < 2) and (c_idx == 0)
            subgroup = "family_alpha" if r_idx < 2 else "family_beta"
            session.add(
                Job(
                    id=jid,
                    name=f"{row}_{col}",
                    model_id="boltz2",
                    mode="complex",
                    status="completed",
                    params={},
                )
            )
            base_score = 0.85 - 0.14 * r_idx - 0.06 * c_idx + (0.04 if expected_pos else 0.0)
            for seed_idx in range(1, n_seeds + 1):
                for sample_idx in range(n_samples_per_seed):
                    ipsae_val = round(base_score + 0.015 * seed_idx + 0.004 * sample_idx, 5)
                    ipde_val = round(0.45 + 0.5 * r_idx + 0.2 * c_idx - 0.03 * seed_idx, 5)
                    session.add(
                        Design(
                            id=f"{jid}-s{seed_idx}-m{sample_idx}",
                            job_id=jid,
                            name=f"{row}_{col}_seed_{seed_idx}_sample_{sample_idx}",
                            pdb_path=f"/tmp/{jid}/seed_{seed_idx}/m{sample_idx}.cif",
                            iptm=round(min(0.99, ipsae_val + 0.03), 5),
                            ptm=round(min(0.99, ipsae_val + 0.01), 5),
                            ipsae=ipsae_val,
                            ipsae_target_to_binder=round(ipsae_val - 0.02, 5),
                            ipsae_binder_to_target=round(ipsae_val - 0.01, 5),
                            complex_ipde=ipde_val,
                            pair_chains_iptm={"0": {"0": 0.91, "1": ipsae_val}, "1": {"0": ipsae_val, "1": 0.89}},
                        )
                    )
            specs.append(
                {
                    "job_id": jid,
                    "row_factor": row,
                    "col_factor": col,
                    "expected_positive": expected_pos,
                    "subgroup": subgroup,
                    "label": f"{row} x {col}",
                }
            )
    await session.commit()
    return specs


# ---------------------------------------------------------------------------
# 0. AST Centralization Gate
# ---------------------------------------------------------------------------


def test_slice2_zero_forbidden_local_stats_imports() -> None:
    """Strict AST centralization guard covering Slice 2 additions in service and router."""
    api_root = Path(__file__).resolve().parents[1]
    forbidden = {"scipy", "numpy", "statsmodels", "statistics", "sklearn", "pandas"}
    for rel in ("services/protein_advanced_stats.py", "routers/protein_stats.py"):
        tree = ast.parse((api_root / rel).read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split(".")[0])
        assert not (found & forbidden), f"Forbidden imports in {rel}: {found & forbidden}"


# ---------------------------------------------------------------------------
# 1. Multipart Parquet Upload & Automatic Overflow (`stats_toolkit_client.py`)
# ---------------------------------------------------------------------------


def test_import_parquet_bytes_multipart_and_validation() -> None:
    clear_workspace_cache()
    table = pa.table({"a": pa.array([1.0, 2.0, 3.0], type=pa.float64())})
    buf = io.BytesIO()
    pq.write_table(table, buf)
    raw_pq = buf.getvalue()

    seen: list[tuple[dict[str, str], bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            fields, file_bytes = _extract_multipart_parquet(request)
            seen.append((fields, file_bytes))
            return httpx.Response(
                201,
                json={
                    "dataset_version_id": "dsv_mp_1",
                    "workspace_id": fields["workspace_id"],
                    "name": fields["name"],
                    "columns": [{"column_id": "col_a", "display_name": "a", "source_name": "a"}],
                },
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url="http://stats-mp.test", transport=httpx.MockTransport(handler))
    ds = client.import_parquet_bytes("ws-mp", "Large cohort", raw_pq)
    assert ds["dataset_version_id"] == "dsv_mp_1"
    assert len(seen) == 1
    assert seen[0][0] == {"workspace_id": "ws-mp", "name": "Large cohort"}
    assert seen[0][1] == raw_pq

    # Empty bytes & unsafe filenames rejected locally
    with pytest.raises(StatsToolkitValidationError, match="non-empty"):
        client.import_parquet_bytes("ws-mp", "Empty", b"")
    with pytest.raises(StatsToolkitValidationError, match="filename"):
        client.import_parquet_bytes("ws-mp", "BadName", raw_pq, filename="../escape.parquet")


def test_run_tool_with_parquet_overflow_respects_per_tool_caps() -> None:
    clear_workspace_cache()
    assert DEFAULT_INLINE_VECTOR_CAP == 10_000
    assert TOOL_INLINE_ROW_CAPS["multivariate.pca"] == 5_000
    assert TOOL_INLINE_ROW_CAPS["ranking.classification_metrics"] == 50_000
    assert INLINE_JSON_OVERFLOW_BYTES == 12 * 1024 * 1024

    uploads: list[tuple[dict[str, str], pa.Table]] = []
    run_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            fields, file_bytes = _extract_multipart_parquet(request)
            parsed_table = pq.read_table(io.BytesIO(file_bytes))
            uploads.append((fields, parsed_table))
            cols = [
                {"column_id": f"cid_{idx}_{name}", "display_name": name, "source_name": name}
                for idx, name in enumerate(parsed_table.column_names)
            ]
            return httpx.Response(
                201,
                json={
                    "dataset_version_id": f"dsv_ov_{len(uploads)}",
                    "workspace_id": fields["workspace_id"],
                    "name": fields["name"],
                    "columns": cols,
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            body = json.loads(request.content.decode("utf-8"))
            run_requests.append(body)
            return httpx.Response(
                200,
                json={
                    "run_id": f"run_ov_{len(run_requests)}",
                    "workspace_id": body["workspace_id"],
                    "tool_id": body["tool_id"],
                    "status": "completed",
                    "result": {"ok": True, "method_version": "1.0.0"},
                },
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url="http://stats-ov.test", transport=httpx.MockTransport(handler))

    # 1. Standard tool under 10,000 -> inline JSON, zero Parquet upload
    client.run_tool_with_parquet_overflow(
        "ws-ov",
        "inference.wilcoxon_signed_rank",
        {"before": [1.0, 2.0, 3.0], "after": [1.5, 2.5, 3.5], "pair_labels": ["p1", "p2", "p3"]},
    )
    assert len(uploads) == 0
    assert "inputs" in run_requests[-1]
    assert "dataset_version_id" not in run_requests[-1]

    # 2. Standard tool over 10,000 -> multipart Parquet upload + DatasetCreateRunRequest
    n_std = 10_001
    client.run_tool_with_parquet_overflow(
        "ws-ov",
        "inference.wilcoxon_signed_rank",
        {
            "before": [float(i) for i in range(n_std)],
            "after": [float(i) + 0.5 for i in range(n_std)],
            "pair_labels": [f"pair_{i}" for i in range(n_std)],
            "alpha": 0.05,
        },
    )
    assert len(uploads) == 1
    assert uploads[-1][1].num_rows == n_std
    assert set(uploads[-1][1].column_names) == {"before", "after", "pair_labels"}
    assert run_requests[-1]["dataset_version_id"] == "dsv_ov_1"
    assert set(run_requests[-1]["variables"].keys()) == {"before", "after", "pair_labels"}
    assert run_requests[-1]["parameters"] == {"alpha": 0.05}
    assert "inputs" not in run_requests[-1]

    # 3. PCA over 5,000 rows -> overflows at 5,001 even though below 10,000 standard cap!
    n_pca = 5_001
    client.run_tool_with_parquet_overflow(
        "ws-ov",
        "multivariate.pca",
        {
            "matrix": [[float(i), float(i) * 0.5] for i in range(n_pca)],
            "feature_names": ["f1", "f2"],
            "sample_labels": [f"s{i}" for i in range(n_pca)],
            "group_labels": ["gA" if i % 2 == 0 else "gB" for i in range(n_pca)],
            "n_components": 2,
            "standardize": False,
        },
    )
    assert len(uploads) == 2
    assert uploads[-1][1].num_rows == n_pca
    assert set(uploads[-1][1].column_names) == {"f1", "f2", "sample_labels", "group_labels"}
    assert len(run_requests[-1]["variables"]["matrix"]) == 2
    assert "sample_labels" in run_requests[-1]["variables"]
    assert "group_labels" in run_requests[-1]["variables"]
    assert run_requests[-1]["parameters"]["n_components"] == 2

    # 4. classification_metrics at 12,000 rows -> STILL INLINE (cap is 50,000!)
    n_cls_inline = 12_000
    client.run_tool_with_parquet_overflow(
        "ws-ov",
        "ranking.classification_metrics",
        {
            "labels": [i % 2 for i in range(n_cls_inline)],
            "scores": [float(i) / n_cls_inline for i in range(n_cls_inline)],
        },
    )
    assert len(uploads) == 2  # No upload!
    assert "inputs" in run_requests[-1]

    # 5. classification_metrics over 50,000 rows -> overflows with labels, scores & comparison_series
    n_cls_ov = 50_001
    client.run_tool_with_parquet_overflow(
        "ws-ov",
        "ranking.classification_metrics",
        {
            "labels": [i % 2 for i in range(n_cls_ov)],
            "scores": [float(i) / n_cls_ov for i in range(n_cls_ov)],
            "score_label": "ipSAE",
            "comparison_series": {"ipTM": [float(i) / (n_cls_ov + 1) for i in range(n_cls_ov)]},
            "alpha": 0.05,
        },
    )
    assert len(uploads) == 3
    assert uploads[-1][1].num_rows == n_cls_ov
    assert set(uploads[-1][1].column_names) == {"labels", "scores", "ipTM"}
    assert set(run_requests[-1]["variables"].keys()) == {"labels", "scores", "comparison_series"}
    assert run_requests[-1]["parameters"]["score_label"] == "ipSAE"

    # 6. Serialized JSON byte cap triggers overflow even when row count <= cap
    client.run_tool_with_parquet_overflow(
        "ws-ov",
        "descriptive.summary",
        {"columns": {"col_short": [1.0, 2.0], "col_long": [1.0, 2.0, 3.0, 4.0]}},
        inline_byte_cap=16,
    )
    assert len(uploads) == 4
    # Unequal-length columns in descriptive.summary are null-padded cleanly
    assert uploads[-1][1].num_rows == 4
    assert uploads[-1][1]["col_short"].null_count == 2
    assert run_requests[-1]["dataset_version_id"] == "dsv_ov_4"


# ---------------------------------------------------------------------------
# 2. Metric Expansion, Aliases, `pair_iptm_AB`, & `/capabilities`
# ---------------------------------------------------------------------------


def test_metric_expansion_metadata_aliases_and_pair_iptm_ab() -> None:
    expected_12 = {
        "iptm",
        "ptm",
        "conf_score",
        "score",
        "plddt",
        "rmsd",
        "pae",
        "ipsae",
        "ipsae_target_to_binder",
        "ipsae_binder_to_target",
        "complex_ipde",
        "pair_iptm_AB",
    }
    expected_universal = expected_12 | {"ipsae_min", "pdockq", "pdockq2", "lis", "ranking_score", "buried_sasa", "interface_ddg"}
    assert set(METRIC_METADATA.keys()) == expected_universal
    assert is_lower_is_better_metric("complex_ipde") is True
    assert is_lower_is_better_metric("pae") is True
    assert is_lower_is_better_metric("rmsd") is True
    assert is_lower_is_better_metric("ipsae") is False
    assert is_lower_is_better_metric("pair_iptm_AB") is False
    assert "gpde" in (METRIC_METADATA["complex_ipde"]["provenance_note"] or "").lower()
    assert "boltz-2" in (METRIC_METADATA["complex_ipde"]["provenance_note"] or "").lower()

    assert normalize_metric_name("ipsae_t2b") == "ipsae_target_to_binder"
    assert normalize_metric_name("ipsae_b2t") == "ipsae_binder_to_target"

    boltz_design = SimpleNamespace(
        ipsae=0.812,
        ipsae_target_to_binder=0.791,
        ipsae_binder_to_target=0.805,
        complex_ipde=0.64,
        pair_chains_iptm={"0": {"0": 0.91, "1": 0.77, "2": 0.42}, "1": {"0": 0.76, "1": 0.88, "2": 0.69}, "2": {"0": 0.41, "1": 0.68, "2": 0.85}},
        confidence_metrics={},
    )
    assert extract_design_metric(boltz_design, "ipsae") == pytest.approx(0.812)
    assert extract_design_metric(boltz_design, "ipsae_target_to_binder") == pytest.approx(0.791)
    assert extract_design_metric(boltz_design, "ipsae_t2b") == pytest.approx(0.791)
    assert extract_design_metric(boltz_design, "ipsae_binder_to_target") == pytest.approx(0.805)
    assert extract_design_metric(boltz_design, "ipsae_b2t") == pytest.approx(0.805)
    assert extract_design_metric(boltz_design, "complex_ipde") == pytest.approx(0.64)
    assert extract_design_metric(boltz_design, "pair_iptm_AB") == pytest.approx(0.77)
    assert extract_design_metric(boltz_design, "pair_iptm_AB", chain_pair=(1, 2)) == pytest.approx(0.69)
    assert extract_design_metric(boltz_design, "pair_iptm_AB", chain_pair=(0, 5)) is None
    assert extract_design_metric(boltz_design, "pair_iptm_AB", chain_pair=(0, 0)) is None

    # Protenix nested list format + gpde fallback
    protenix_design = SimpleNamespace(
        complex_ipde=None,
        pair_chains_iptm=[[0.90, 0.73, 0.35], [0.72, 0.86, 0.58], [0.34, 0.57, 0.84]],
        confidence_metrics={"gpde": 1.15},
    )
    assert extract_design_metric(protenix_design, "complex_ipde") == pytest.approx(1.15)
    assert extract_design_metric(protenix_design, "pair_iptm_AB") == pytest.approx(0.73)
    assert extract_design_metric(protenix_design, "pair_iptm_AB", chain_pair=(1, 2)) == pytest.approx(0.58)
    assert extract_design_metric(protenix_design, "pair_iptm_AB", chain_pair=(0, 9)) is None

    # Monomers / 1x1 matrices return None cleanly
    monomer_dict = SimpleNamespace(pair_chains_iptm={"0": {"0": 0.92}}, confidence_metrics={})
    monomer_list = SimpleNamespace(pair_chains_iptm=[[0.92]], confidence_metrics={})
    empty_matrix = SimpleNamespace(pair_chains_iptm=[], confidence_metrics={})
    assert extract_design_metric(monomer_dict, "pair_iptm_AB") is None
    assert extract_design_metric(monomer_list, "pair_iptm_AB") is None
    assert extract_design_metric(empty_matrix, "pair_iptm_AB") is None


def test_capabilities_includes_new_required_tools_and_metrics_catalog() -> None:
    assert "descriptive.summary" in PROTEIN_STATS_REQUIRED_TOOLS
    assert "inference.factorial_anova" in PROTEIN_STATS_REQUIRED_TOOLS

    ready = discover_capabilities(SchemaStrictFakeStatsToolkitClient())
    assert ready.stats_toolkit_status == "ready"
    assert "descriptive.summary" in ready.available_tools
    assert "inference.factorial_anova" in ready.available_tools
    assert ready.missing_tools == []
    catalog_by_key = {entry.metric: entry for entry in ready.metrics_catalog}
    assert len(catalog_by_key) == 19
    assert catalog_by_key["complex_ipde"].lower_is_better is True
    assert "ipsae_t2b" in catalog_by_key["ipsae_target_to_binder"].aliases
    assert "ipsae_b2t" in catalog_by_key["ipsae_binder_to_target"].aliases

    offline = discover_capabilities(SchemaStrictFakeStatsToolkitClient(unavailable_on={"health_ready"}))
    assert offline.stats_toolkit_status == "unavailable"
    assert len(offline.metrics_catalog) == 19


# ---------------------------------------------------------------------------
# 3. Enhanced `/paired-compare` & `/calibration-screening`
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_paired_compare_passes_pair_labels_to_wilcoxon(db_session: AsyncSession) -> None:
    client = SchemaStrictFakeStatsToolkitClient()
    res = await run_paired_compare(
        db_session,
        PairedCompareRequest(
            label_a="Boltz-2",
            label_b="Protenix",
            metric="ipsae",
            pairs=[
                PairedCompareEntry(pair_id="Paralog_A", value_a=0.72, value_b=0.81),
                PairedCompareEntry(pair_id="Paralog_B", value_a=0.65, value_b=0.77),
                PairedCompareEntry(pair_id="Paralog_C", value_a=0.58, value_b=0.70),
            ],
            n_bootstrap=100,
        ),
        client=client,
    )
    assert res.stats_toolkit_status == "ready"
    wilcox_calls = [inp for _ws, tid, inp in client.calls if tid == "inference.wilcoxon_signed_rank"]
    assert len(wilcox_calls) == 1
    assert wilcox_calls[0]["pair_labels"] == ["Paralog_A", "Paralog_B", "Paralog_C"]
    assert res.wilcoxon is not None
    plot_pairs = res.wilcoxon.raw_result.get("plot_pairs")
    assert isinstance(plot_pairs, list)
    assert [p["label"] for p in plot_pairs] == ["Paralog_A", "Paralog_B", "Paralog_C"]


@pytest.mark.asyncio
async def test_calibration_screening_exclude_groups_aggregation_inversion_and_overlay(
    db_session: AsyncSession,
) -> None:
    # Seed 4 positive jobs + 4 negative jobs + 1 excluded job, each with 2 seeds x 2 samples
    for grp_idx, (jid, name, is_pos) in enumerate(
        [
            ("pos-1", "Binder_Pos_1", True),
            ("pos-2", "Binder_Pos_2", True),
            ("pos-3", "Binder_Pos_3", True),
            ("pos-4", "Binder_Pos_4", True),
            ("neg-1", "Binder_Neg_1", False),
            ("neg-2", "Binder_Neg_2", False),
            ("neg-3", "Binder_Neg_3", False),
            ("neg-4", "Binder_Neg_4", False),
            ("excl-1", "Homodimer_Control", False),
        ]
    ):
        session = db_session
        session.add(Job(id=jid, name=name, model_id="boltz2", mode="complex", status="completed", params={}))
        for seed_idx in (1, 2):
            for sample_idx in (0, 1):
                ipsae_val = round((0.88 if is_pos else 0.35) - 0.01 * grp_idx + 0.01 * seed_idx + 0.002 * sample_idx, 4)
                ipde_val = round((0.60 if is_pos else 3.20) + 0.05 * grp_idx + 0.02 * seed_idx, 4)
                session.add(
                    Design(
                        id=f"{jid}-s{seed_idx}-m{sample_idx}",
                        job_id=jid,
                        name=f"{name}_seed_{seed_idx}_m{sample_idx}",
                        pdb_path=f"/tmp/{jid}/seed_{seed_idx}/m{sample_idx}.cif",
                        ipsae=ipsae_val,
                        complex_ipde=ipde_val,
                        iptm=round(ipsae_val + 0.02, 4),
                    )
                )
    await db_session.commit()

    # A. aggregation_unit="seed_mean" + exclude_groups + lower-is-better negation + comparison_series overlay
    client_seed = SchemaStrictFakeStatsToolkitClient()
    app = _build_test_app(db_session, client_seed)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp = await hc.post(
            "/api/analytics/protein-stats/calibration-screening",
            json={
                "positive_job_ids": ["pos-1", "pos-2", "pos-3", "pos-4"],
                "negative_job_ids": ["neg-1", "neg-2", "neg-3", "neg-4", "excl-1"],
                "exclude_groups": ["Homodimer_Control"],
                "aggregation_unit": "seed_mean",
                "metrics": ["ipsae", "complex_ipde"],
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["stats_toolkit_status"] == "ready"
    assert body["aggregation_unit"] == "seed_mean"
    assert body["excluded_groups"] == ["Homodimer_Control"]
    # 8 kept jobs x 2 seeds = 16 seed-mean units (excl-1 excluded!)
    assert body["n_total"] == 16
    assert body["n_positive"] == 8
    assert body["n_negative"] == 8

    # Single batched descriptive.summary call computes all seed means (zero local math!)
    desc_calls = [inp for _ws, tid, inp in client_seed.calls if tid == "descriptive.summary"]
    assert len(desc_calls) == 1
    assert len(desc_calls[0]["columns"]) == 16 * 2  # 16 units x 2 metrics

    # Verify lower-is-better metric complex_ipde was negated and flagged inverted_for_roc=True
    lb_by_metric = {entry["metric"]: entry for entry in body["classification_leaderboard"]}
    assert lb_by_metric["ipsae"]["inverted_for_roc"] is False
    assert lb_by_metric["complex_ipde"]["inverted_for_roc"] is True
    # Optimal threshold restored to original sign (fake mock returns 0.77, inverted -> -0.77)
    assert lb_by_metric["complex_ipde"]["optimal_threshold"] == pytest.approx(-0.77)

    cls_calls = [inp for _ws, tid, inp in client_seed.calls if tid == "ranking.classification_metrics"]
    # 2 per-metric calls + 1 multi-series overlay call
    assert len(cls_calls) == 3
    ipde_call = next(c for c in cls_calls if c.get("score_label", "").startswith("-Complex iPDE"))
    assert all(val < 0.0 for val in ipde_call["scores"])
    overlay_call = next(c for c in cls_calls if "comparison_series" in c)
    assert len(overlay_call["comparison_series"]) == 1
    assert body["roc_overlay_stats_run"]["tool_id"] == "ranking.classification_metrics"
    assert body["classification_leaderboard"][0]["stats_run"]["run_id"] == body["roc_overlay_stats_run"]["run_id"]

    # B. aggregation_unit="job_median" + single metric omits comparison_series
    client_job = SchemaStrictFakeStatsToolkitClient()
    res_job = await run_calibration_screening(
        db_session,
        CalibrationScreeningRequest(
            positive_job_ids=["pos-1", "pos-2", "pos-3", "pos-4"],
            negative_job_ids=["neg-1", "neg-2", "neg-3", "neg-4", "excl-1"],
            exclude_groups=["excl-1"],
            aggregation_unit="job_median",
            metrics=["ipsae"],
        ),
        client=client_job,
    )
    assert res_job.stats_toolkit_status == "ready"
    assert res_job.n_total == 8
    assert res_job.n_positive == 4
    assert res_job.n_negative == 4
    desc_job_calls = [inp for _ws, tid, inp in client_job.calls if tid == "descriptive.summary"]
    assert len(desc_job_calls) == 1
    cls_single_calls = [inp for _ws, tid, inp in client_job.calls if tid == "ranking.classification_metrics"]
    assert len(cls_single_calls) == 1
    assert "comparison_series" not in cls_single_calls[0]

    # C. Offline during seed_mean aggregation returns HTTP 200 unavailable with zero local math
    offline_client = SchemaStrictFakeStatsToolkitClient(unavailable_on={"descriptive.summary"})
    res_off = await run_calibration_screening(
        db_session,
        CalibrationScreeningRequest(
            positive_job_ids=["pos-1", "pos-2"],
            negative_job_ids=["neg-1", "neg-2"],
            aggregation_unit="seed_mean",
            metrics=["ipsae"],
        ),
        client=offline_client,
    )
    assert res_off.stats_toolkit_status == "unavailable"
    assert res_off.classification_leaderboard == []
    assert res_off.tools_invoked == []


# ---------------------------------------------------------------------------
# 4. New Endpoint `POST /api/analytics/protein-stats/factorial-matrix`
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_factorial_matrix_full_pipeline_via_router(db_session: AsyncSession) -> None:
    specs = await _seed_factorial_matrix_jobs(db_session, rows=("R1", "R2", "R3", "R4"), cols=("C1", "C2", "C3"), n_seeds=3)
    client = SchemaStrictFakeStatsToolkitClient()
    app = _build_test_app(db_session, client)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp = await hc.post(
            "/api/analytics/protein-stats/factorial-matrix",
            json={
                "project_id": "proj-spec-1",
                "factor_rows": specs,
                "metric": "ipsae",
                "aggregation_unit": "seed_mean",
                "pca_n_clusters": 2,
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["stats_toolkit_status"] == "ready"
    assert body["project_id"] == "proj-spec-1"
    assert body["row_levels"] == ["R1", "R2", "R3", "R4"]
    assert body["col_levels"] == ["C1", "C2", "C3"]
    assert len(body["matrix_cells"]) == 12
    assert all(cell["n_designs"] == 6 and cell["n_seeds"] == 3 and len(cell["seed_means"]) == 3 for cell in body["matrix_cells"])

    # Full subgrid selected with 4x3 = 12 cells, 36 seed observations, df_resid = 24
    sub = body["anova_subgrid"]
    assert sub["selection_mode"] == "full"
    assert sub["rows"] == ["R1", "R2", "R3", "R4"]
    assert sub["cols"] == ["C1", "C2", "C3"]
    assert sub["n_cells"] == 12
    assert sub["n_observations"] == 36
    assert sub["df_resid"] == 24

    # Factorial ANOVA
    assert body["factorial_anova"]["status"] == "completed"
    assert body["factorial_anova"]["stats_run"]["tool_id"] == "inference.factorial_anova"

    # Distance clustering runs before PCA and passes cluster group_labels into PCA!
    assert body["clustering"]["status"] == "completed"
    assert body["clustering"]["n_clusters"] == 2
    assert body["clustering"]["stats_run"]["tool_id"] == "multivariate.distance_clustering"
    assert all(c["medoid_label"] in body["row_levels"] for c in body["clustering"]["clusters"])

    assert body["pca"]["status"] == "completed"
    assert body["pca"]["row_labels"] == ["R1", "R2", "R3", "R4"]
    assert body["pca"]["feature_names"] == ["C1", "C2", "C3"]
    assert body["pca"]["stats_run"]["tool_id"] == "multivariate.pca"
    pca_call = next(inp for _ws, tid, inp in client.calls if tid == "multivariate.pca")
    assert pca_call["sample_labels"] == ["R1", "R2", "R3", "R4"]
    assert pca_call["feature_names"] == ["C1", "C2", "C3"]
    assert pca_call["group_labels"] == [f"Cluster {lbl}" for lbl in body["clustering"]["labels"]]

    # Contrasts + BH-FDR
    assert body["contrasts"]["status"] == "completed"
    assert len(body["contrasts"]["items"]) >= 2
    assert body["contrasts"]["stats_run"]["tool_id"] == "inference.adjust_p_values"
    assert all(item["fdr_q"] is not None for item in body["contrasts"]["items"])

    assert {
        "descriptive.summary",
        "inference.factorial_anova",
        "multivariate.distance_clustering",
        "multivariate.pca",
        "inference.mann_whitney_u",
        "inference.adjust_p_values",
    }.issubset(set(body["tools_invoked"]))


@pytest.mark.asyncio
async def test_factorial_matrix_incomplete_auto_subgrid_and_pca_column_drop(db_session: AsyncSession) -> None:
    # 4x3 grid missing cell (R4, C3) -> largest complete rectangular sub-grid is 4x2 (8 cells) or 3x3 (9 cells) -> 3x3 wins!
    specs = await _seed_factorial_matrix_jobs(
        db_session,
        rows=("R1", "R2", "R3", "R4"),
        cols=("C1", "C2", "C3"),
        missing_cells={("R4", "C3")},
        n_seeds=3,
    )
    client = SchemaStrictFakeStatsToolkitClient()
    res = await run_factorial_matrix(
        db_session,
        FactorialMatrixRequest(
            factor_rows=[FactorialCellSpec(**s) for s in specs],
            metric="ipsae",
            aggregation_unit="seed_mean",
            pca_n_clusters=2,
            contrasts=[("R1", "R3", "C1"), ("R2", "R4", "C2")],
        ),
        client=client,
    )
    assert res.stats_toolkit_status == "ready"
    assert res.anova_subgrid.selection_mode == "auto_largest_complete"
    assert res.anova_subgrid.rows == ["R1", "R2", "R3"]
    assert res.anova_subgrid.cols == ["C1", "C2", "C3"]
    assert res.anova_subgrid.dropped_rows == ["R4"]
    assert res.anova_subgrid.n_cells == 9
    assert res.factorial_anova.status == "completed"

    # For PCA across all 4 rows, C3 is incomplete and must be dropped cleanly
    assert res.pca.status == "completed"
    assert res.pca.feature_names == ["C1", "C2"]
    assert res.pca.dropped_cols == ["C3"]

    # Explicit contrasts ran exactly the 2 requested pairs
    assert len(res.contrasts.items) == 2
    assert {(c.row_a, c.row_b, c.col_factor) for c in res.contrasts.items} == {("R1", "R3", "C1"), ("R2", "R4", "C2")}

    # Explicit sub-grid override works & unknown level gives HTTP 422
    client_exp = SchemaStrictFakeStatsToolkitClient()
    res_exp = await run_factorial_matrix(
        db_session,
        FactorialMatrixRequest(
            factor_rows=[FactorialCellSpec(**s) for s in specs],
            anova_subgrid_rows=["R1", "R4"],
            anova_subgrid_cols=["C1", "C2"],
        ),
        client=client_exp,
    )
    assert res_exp.anova_subgrid.selection_mode == "explicit"
    assert res_exp.anova_subgrid.rows == ["R1", "R4"]
    assert res_exp.anova_subgrid.cols == ["C1", "C2"]
    assert res_exp.factorial_anova.status == "completed"


@pytest.mark.asyncio
async def test_factorial_matrix_single_seed_saturation_404_422_and_offline(db_session: AsyncSession) -> None:
    # Single seed per cell (N_seeds == 1) -> seed_mean has 1 obs/cell -> saturated df_resid == 0!
    specs = await _seed_factorial_matrix_jobs(
        db_session,
        rows=("R1", "R2", "R3"),
        cols=("C1", "C2", "C3"),
        n_seeds=1,
        n_samples_per_seed=2,
    )
    client = SchemaStrictFakeStatsToolkitClient()
    res = await run_factorial_matrix(
        db_session,
        FactorialMatrixRequest(
            factor_rows=[FactorialCellSpec(**s) for s in specs],
            metric="ipsae",
            aggregation_unit="seed_mean",
            pca_n_clusters=2,
        ),
        client=client,
    )
    assert res.stats_toolkit_status == "partial"
    assert res.anova_subgrid.df_resid == 0
    assert res.factorial_anova.status == "skipped"
    assert "saturated" in (res.factorial_anova.reason or "").lower()
    assert "inference.factorial_anova" not in res.tools_invoked
    # PCA and clustering still succeed on the 3x3 cell means!
    assert res.pca.status == "completed"
    assert res.clustering.status == "completed"
    # Contrasts gracefully skip (single seed -> n_a=1, n_b=1 < 2)
    assert res.contrasts.status == "skipped"

    # Offline -> HTTP 200 stats_toolkit_status='unavailable' with zero fabricated math
    offline_client = SchemaStrictFakeStatsToolkitClient(unavailable_on={"resolve_workspace_id"})
    app = _build_test_app(db_session, offline_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp_off = await hc.post(
            "/api/analytics/protein-stats/factorial-matrix",
            json={"factor_rows": specs, "metric": "ipsae"},
        )
        resp_404 = await hc.post(
            "/api/analytics/protein-stats/factorial-matrix",
            json={"factor_rows": [{"job_id": "missing-job", "row_factor": "R1", "col_factor": "C1"}]},
        )
        resp_422 = await hc.post(
            "/api/analytics/protein-stats/factorial-matrix",
            json={"factor_rows": specs, "anova_subgrid_rows": ["NONEXISTENT_ROW"]},
        )

    assert resp_off.status_code == 200
    off = resp_off.json()
    assert off["stats_toolkit_status"] == "unavailable"
    assert off["factorial_anova"]["status"] == "unavailable"
    assert off["pca"]["status"] == "unavailable"
    assert off["clustering"]["status"] == "unavailable"
    assert off["contrasts"]["status"] == "unavailable"
    assert off["tools_invoked"] == []
    assert all(cell["mean"] is None and cell["median"] is None and cell["seed_means"] == [] for cell in off["matrix_cells"])
    assert resp_404.status_code == 404
    assert resp_422.status_code == 422
