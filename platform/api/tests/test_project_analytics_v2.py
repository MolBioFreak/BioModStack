"""Tests for Project Analytics v2: scaling, saved-run tab routing, AnalysisRun
caching for Tabs 1-2, saved_cohorts config, and Cohort Group & Biophysical Stats."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import AnalysisRun, Base, Design, Job, get_session
from routers.analyses import router as analyses_router
from routers.protein_stats import get_toolkit_client, router as protein_stats_router
from services.analysis_registry import (
    PROTEIN_COHORT_GROUP_COMPARE_V1,
    STRUCTURAL_CROSS_ANALYSIS_V1,
    STRUCTURAL_SURFACE_V1,
)
from services.project_cohort_stats import (
    CohortGroupCompareRequest,
    CohortGroupRule,
    run_cohort_group_compare,
)
from services.project_hub import analytics_open_href_for_run
from services.protein_advanced_stats import (
    PairedCompareEntry,
    PairedCompareRequest,
    run_paired_compare,
)
from services.structural_cross_analysis import (
    MAX_JOBS_PER_CROSS_ANALYSIS,
    MAX_JOBS_PER_SURFACE_ANALYSIS,
    normalize_structural_cross_analysis_params,
)
from services.structural_surface_analytics import normalize_structural_surface_params




@pytest.mark.asyncio
async def test_structural_batch_survives_disconnect_and_reopens_by_project():
    from routers import analytics
    from services import project_hub
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    ids = [f'job-{i}' for i in range(1080)]
    async with sf() as s:
        s.add_all(Job(id=j, name=j, model_id='protenix', mode='analyze', status='completed', params={}) for j in ids)
        await s.commit()
        req = analytics.StructuralBatch(kind='surface', settings={'job_ids': ids, 'reference_job_id': ids[-1]})
        from fastapi import HTTPException
        from sqlalchemy import select
        missing = analytics.StructuralBatch(kind='cross', settings={'job_ids': [*ids[:255], 'missing']})
        with pytest.raises(HTTPException) as exc:
            await analytics.submit_structural_batch(missing, s)
        assert exc.value.status_code == 404
        assert not (await s.execute(select(AnalysisRun.id))).all()
        result = await analytics.submit_structural_batch(req, s)
        assert len(result['parts']) == 3
    async with sf() as s:
        rows = await project_hub.structural_activity(s, 'p', set(ids))
        assert len(rows) == 3 and {r['status'] for r in rows} == {'queued'}
        assert all(ids[-1] in r['source_job_ids'] for r in rows)
        assert set().union(*(set(r['source_job_ids']) for r in rows)) == set(ids)
        assert not await project_hub.structural_activity(s, 'q', set(ids[:-1]))
        for row in rows:
            run = await s.get(AnalysisRun, row['id'])
            run.status = 'completed'
        await s.commit()
    async with sf() as s:
        rows = await project_hub.structural_activity(s, 'p', set(ids))
        assert all(r['status'] == 'completed' and r['id'] in r['open_href'] for r in rows)
    await engine.dispose()


@pytest.mark.asyncio
async def test_graceful_stop_requeues_interrupted_structural_work_only():
    import io
    import subprocess
    import sys
    from services.analysis_worker import AnalysisWorker, _RunningProcess
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    worker = AnalysisWorker(sf)
    worker._stop_event.set()
    async with sf() as s:
        for rid, state in [('active','running'),('done','completed'),('cancel','cancelled')]:
            s.add(AnalysisRun(id=rid, analysis_type=STRUCTURAL_SURFACE_V1, status=state,
                subject_kind='selection',subject_id=rid,params_hash=rid,input_signature=rid,code_version='1',cache_key=rid))
            child = subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)'])
            worker._running[rid] = _RunningProcess(child,io.BytesIO(),io.BytesIO(),'cpu_heavy')
        await s.commit()
    await worker._terminate_running_processes()
    async with sf() as s:
        assert [(await s.get(AnalysisRun,rid)).status for rid in ('active','done','cancel')] == ['queued','completed','cancelled']
    await engine.dispose()


class _FakeStatsClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._counter = 0

    def supports_condition_labels(self, tool_id: str) -> bool:
        return tool_id in {'inference.paired_t','inference.wilcoxon_signed_rank'}

    def resolve_workspace_id(self) -> str:
        return "ws_test_v2"

    def run_tool(self, workspace_id: str, tool_id: str, inputs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        self._counter += 1
        self.calls.append((tool_id, inputs))
        ref = {"run_id": f"run_fake_{self._counter}", "workspace_id": workspace_id, "tool_id": tool_id, "tool_version": "1.0.0"}
        if tool_id == "descriptive.summary":
            cols_out = {}
            for k, vals in (inputs.get("columns") or {}).items():
                s = sorted(float(v) for v in vals)
                n = len(s)
                mean_v = sum(s) / float(n)
                med_v = s[n // 2] if n % 2 == 1 else 0.5 * (s[n // 2 - 1] + s[n // 2])
                cols_out[k] = {"count": n, "mean": mean_v, "std": 0.1, "median": med_v, "q25": s[0], "q75": s[-1], "min": s[0], "max": s[-1]}
            return ref, {"columns": cols_out}
        if tool_id == "inference.wilcoxon_signed_rank":
            return ref, {"statistic": 0.0, "p_value": 0.002}
        if tool_id == "inference.paired_t":
            return ref, {"statistic": 6.5, "p_value": 0.001, "cohens_d": 2.1, "ci_low": 0.05, "ci_high": 0.15}
        if tool_id == "inference.bootstrap_interval":
            return ref, {"point_estimate": 0.1, "confidence_interval": [0.06, 0.14]}
        if tool_id == "inference.mann_whitney_u":
            return ref, {"statistic": 1.0, "p_value": 0.004, "rank_biserial": 0.85}
        if tool_id == "inference.welch_t":
            return ref, {"statistic": 5.2, "p_value": 0.003, "cohens_d": 1.9}
        if tool_id == "inference.kruskal_wallis":
            return ref, {
                "statistic": 14.2,
                "p_value": 0.0008,
                "epsilon_squared": 0.72,
                "post_hoc_results": [{"group1": "Ba", "group2": "Bb", "p_adjusted": 0.001}],
            }
        if tool_id == "inference.one_way_anova":
            return ref, {"statistic": 22.0, "p_value": 0.0002}
        if tool_id == "inference.adjust_p_values":
            pvals = list(inputs.get("p_values") or [])
            return ref, {"adjusted_p_values": [min(1.0, p * len(pvals)) for p in pvals]}
        if tool_id == "multivariate.pca":
            mat = inputs.get("matrix") or []
            n_feat = len(mat[0]) if mat else 2
            scores = [[float(row[0]), float(row[1] if len(row) > 1 else 0.0)] for row in mat]
            loadings = [[0.7] * n_feat, [0.3] * n_feat]
            return ref, {"scores": scores, "explained_variance_ratio": [0.68, 0.22], "loadings": loadings}
        if tool_id == "inference.correlation_matrix":
            method = inputs.get("method", "spearman")
            val = 0.84 if method == "spearman" else 0.81
            return ref, {"pairs": [{"col_a": "x", "col_b": "y", "r": val, "p_value": 0.0012}]}
        return ref, {}


def test_analytics_open_href_routes_all_analysis_types() -> None:
    pid = "proj-123"
    assert analytics_open_href_for_run(pid, "r1", STRUCTURAL_CROSS_ANALYSIS_V1) == (
        "/projects/proj-123/analytics?tab=structural&analysis_run_id=r1"
    )
    assert analytics_open_href_for_run(pid, "r2", STRUCTURAL_SURFACE_V1) == (
        "/projects/proj-123/analytics?tab=structural&analysis_run_id=r2"
    )
    assert analytics_open_href_for_run(pid, "r3", "cohort_structural_compare_v1") == (
        "/projects/proj-123/analytics?tab=contacts&analysis_run_id=r3"
    )
    assert analytics_open_href_for_run(pid, "r4", PROTEIN_COHORT_GROUP_COMPARE_V1) == (
        "/projects/proj-123/analytics?tab=cohort_stats&analysis_run_id=r4"
    )


def test_structural_caps_raised_above_24() -> None:
    assert MAX_JOBS_PER_CROSS_ANALYSIS >= 250
    assert MAX_JOBS_PER_SURFACE_ANALYSIS >= 500
    jids_30 = [f"job-{i:03d}" for i in range(30)]
    norm_cross = normalize_structural_cross_analysis_params({"job_ids": jids_30})
    assert len(norm_cross["job_ids"]) == 30
    norm_surf = normalize_structural_surface_params({"job_ids": [f"job-{i:03d}" for i in range(120)]})
    assert len(norm_surf["job_ids"]) == 120


@pytest.mark.asyncio
async def test_paired_compare_caches_to_analysis_run_and_hydrates() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    try:
        async with sf() as session:
            client = _FakeStatsClient()
            req = PairedCompareRequest(
                label_a="Ba",
                label_b="Bb",
                metric="iptm",
                pairs=[
                    PairedCompareEntry(pair_id="sp1", value_a=0.70, value_b=0.82),
                    PairedCompareEntry(pair_id="sp2", value_a=0.68, value_b=0.80),
                    PairedCompareEntry(pair_id="sp3", value_a=0.72, value_b=0.86),
                ],
                n_bootstrap=100,
            )
            r1 = await run_paired_compare(session, req, client=client)
            assert r1.analysis_run_id is not None
            assert r1.cache_hit is False
            calls_after_first = len(client.calls)
            assert calls_after_first >= 2
            paired = [inputs for method, inputs in client.calls if method in ('inference.paired_t','inference.wilcoxon_signed_rank')]
            assert len(paired)==2
            assert all((inputs['before_label'],inputs['after_label'])==('Ba','Bb') for inputs in paired)

            # Second identical call hits cache with zero extra Stats Toolkit calls
            r2 = await run_paired_compare(session, req, client=client)
            assert r2.analysis_run_id == r1.analysis_run_id
            assert r2.cache_hit is True
            assert len(client.calls) == calls_after_first

            # Force refresh recomputes and saves a new AnalysisRun
            req_refresh = req.model_copy(update={"force_refresh": True})
            r3 = await run_paired_compare(session, req_refresh, client=client)
            assert r3.cache_hit is False
            assert r3.analysis_run_id != r1.analysis_run_id
            revision = await session.get(AnalysisRun, r3.analysis_run_id)
            assert revision.supersedes_run_id == r1.analysis_run_id
            assert revision.summary_json["toolkit_children"]
            assert len(client.calls) > calls_after_first
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cohort_group_compare_paired_biophysical_multigroup_and_target_granularity() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    try:
        async with sf() as session:
            # Seed 6 paired species (Ba vs Bb) + 4 Vaa jobs
            ba_ids, bb_ids, vaa_ids = [], [], []
            for idx in range(1, 7):
                jid_a = f"job-sp{idx}-ba"
                jid_b = f"job-sp{idx}-bb"
                ba_ids.append(jid_a)
                bb_ids.append(jid_b)
                session.add(Job(id=jid_a, name=f"species{idx}_Ba_GTD", model_id="protenix", mode="analyze", status="completed", params={}))
                session.add(Job(id=jid_b, name=f"species{idx}_Bb_GTD", model_id="protenix", mode="analyze", status="completed", params={}))
                for s in (1, 2):
                    session.add(Design(id=f"d-{jid_a}-{s}", job_id=jid_a, name=f"species{idx}_Ba_seed_{s}", pdb_path="/tmp/a.cif", iptm=0.72 + 0.01 * idx, ptm=0.80 + 0.01 * idx, confidence_metrics={"plddt": 88.0 + idx}, ipsae=0.74 + 0.01 * idx))
                    session.add(Design(id=f"d-{jid_b}-{s}", job_id=jid_b, name=f"species{idx}_Bb_seed_{s}", pdb_path="/tmp/b.cif", iptm=0.76 + 0.01 * idx, ptm=0.83 + 0.01 * idx, confidence_metrics={"plddt": 90.0 + idx}, ipsae=0.78 + 0.01 * idx))
            for idx in range(1, 5):
                jid_v = f"job-sp{idx}-vaa"
                vaa_ids.append(jid_v)
                session.add(Job(id=jid_v, name=f"species{idx}_Vaa_GTD", model_id="protenix", mode="analyze", status="completed", params={}))
                session.add(Design(id=f"d-{jid_v}-1", job_id=jid_v, name=f"species{idx}_Vaa_seed_1", pdb_path="/tmp/v.cif", iptm=0.65 + 0.01 * idx, ptm=0.76, confidence_metrics={"plddt": 85.0 + idx}, ipsae=0.62 + 0.01 * idx))

            # Seed one multi-target batch job containing 2 Ba and 2 Bb targets inside one job
            session.add(Job(id="job-batch-mt", name="batch_panel_01", model_id="protenix", mode="analyze", status="completed", params={}))
            for tname, val in (("fishA_Ba", 0.71), ("fishB_Ba", 0.73), ("fishA_Bb", 0.85), ("fishB_Bb", 0.87)):
                for s in (1, 2):
                    session.add(Design(id=f"d-mt-{tname}-{s}", job_id="job-batch-mt", name=f"{tname}_seed_{s}_sample_0", pdb_path="/tmp/m.cif", iptm=val, ptm=val, confidence_metrics={"plddt": 90.0}, ipsae=val))

            # Seed completed Surface & Cross AnalysisRuns to test biophysical metric joining
            surf_jobs = []
            for idx, jid in enumerate(ba_ids):
                surf_jobs.append({"job_id": jid, "whole_domain": {"exposed_net_charge": -3.0 - 0.2 * idx, "mean_esp_kTe": -0.25, "sasa": 16500.0}, "dipole_magnitude_debye": 420.0, "salt_bridge_count": 12})
            for idx, jid in enumerate(bb_ids):
                surf_jobs.append({"job_id": jid, "whole_domain": {"exposed_net_charge": 8.0 + 0.3 * idx, "mean_esp_kTe": 0.45, "sasa": 16800.0}, "dipole_magnitude_debye": 580.0, "salt_bridge_count": 14})

            session.add(AnalysisRun(
                id="surf-run-1", subject_kind="selection", subject_id="sig-surf", analysis_type=STRUCTURAL_SURFACE_V1,
                status="completed", resource_class="cpu_heavy", params_json={}, params_hash="h1", input_signature="i1",
                code_version="2026-12-06-v1", cache_key="ck-surf-1", summary_json={},
                result_inline_json={"jobs": surf_jobs[:6], "interface_complementarity": [{"job_id":ba_ids[0], "cosine_similarity":0.0}]}, completed_at=datetime.utcnow(),
            ))
            session.add(AnalysisRun(
                id="surf-run-2", subject_kind="selection", subject_id="sig-surf2", analysis_type=STRUCTURAL_SURFACE_V1,
                status="completed", resource_class="cpu_heavy", params_json={}, params_hash="h3", input_signature="i3",
                code_version="2026-12-06-v1", cache_key="ck-surf-2", summary_json={},
                result_inline_json={"jobs": surf_jobs[6:]},
            ))
            session.add(AnalysisRun(
                id="cross-run-1", subject_kind="selection", subject_id="sig-cross", analysis_type=STRUCTURAL_CROSS_ANALYSIS_V1,
                status="completed", resource_class="cpu_heavy", params_json={}, params_hash="h2", input_signature="i2",
                code_version="2026-12-06-v1", cache_key="ck-cross-1", summary_json={},
                result_inline_json={
                    "jobs": [{"job_id": jid, "within_rmsd_summary": {"median": 0.6}, "mean_rmsf_angstrom": 0.8} for jid in ba_ids + bb_ids],
                    "pairwise_comparisons": [
                        {"job_a_id": ba_ids[0], "job_b_id": jid, "rmsd_all_angstrom": 1.2 if jid in ba_ids else 3.4, "rigid_core_rmsd_angstrom": 0.9 if jid in ba_ids else 2.2, "inter_subdomain_hinges": [{"rotation_angle_deg": 4.0 if jid in ba_ids else 14.5, "com_shift_angstrom": 1.1 if jid in ba_ids else 4.2}]}
                        for jid in (ba_ids[1:] + bb_ids)
                    ],
                },
                completed_at=datetime.utcnow(),
            ))
            await session.commit()

            client = _FakeStatsClient()
            app = FastAPI()
            app.include_router(protein_stats_router)
            app.include_router(analyses_router, prefix="/api")

            async def _override_session():
                yield session

            app.dependency_overrides[get_session] = _override_session
            app.dependency_overrides[get_toolkit_client] = lambda: client

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
                from services.project_cohort_stats import _build_jobs_data_signature
                before = await _build_jobs_data_signature(session, ba_ids)
                sample = await session.get(Design,f"d-{ba_ids[0]}-1")
                sample.iptm = 0.715
                await session.flush()
                assert await _build_jobs_data_signature(session, ba_ids) != before
                rows = [dict(label=g+str(i), group=g, pair_key=str(i), source_job_ids=[ids[0]],
                             source_rows=[i+2], metrics={"charge": i+shift})
                        for g, ids, shift in [("A",ba_ids,0),("B",bb_ids,1)] for i in range(4)]
                payload = dict(job_ids=[ba_ids[0],bb_ids[0]], grouping_mode="table", observations=rows+[rows[0]],
                               metrics=["charge"], pairing_mode="key", run_pca=False)
                uri = "/api/analytics/protein-stats/cohort-group-compare"
                table = await hc.post(uri,json=payload)
                assert table.status_code == 200, table.text
                assert table.json()["n_matched_pairs"] == 3
                assert table.json()["ambiguous_keys"] == ["0"]
                assert table.json()["metric_summaries"][0]["delta_mean"] == 1
                payload["observations"] = rows[1:3]+rows[5:7]
                short = (await hc.post(uri,json=payload)).json()
                assert short["metric_summaries"][0]["test_family"] == "paired_2group"
                assert short["metric_summaries"][0]["primary_test"] is None
                # 1. Paired 2-group + biophysical Surface/Cross join + Spearman correlation + PCA
                resp = await hc.post(
                    "/api/analytics/protein-stats/cohort-group-compare",
                    json={
                        "project_id": "proj-1",
                        "job_ids": ba_ids + bb_ids,
                        "grouping_mode": "pattern_rules",
                        "group_rules": [
                            {"name": "Ba", "pattern": "_Ba_"},
                            {"name": "Bb", "pattern": "_Bb_"},
                        ],
                        "pairing_mode": "strip_group_token",
                        "metrics": ["ipsae", "exposed_net_charge", "whole_rmsd_A", "hinge_angle_deg"],
                        "surface_run_id": "surf-run-1", "surface_run_ids":["surf-run-2"],
                        "cross_run_id": "cross-run-1",
                        "correlate_x": "exposed_net_charge",
                        "correlate_y": "whole_rmsd_A",
                        "run_pca": True,
                    },
                )
                assert resp.status_code == 200, resp.text
                data = resp.json()
                assert sum("exposed_net_charge" in u["metrics"] for u in data["units"]) == 12
                assert data["analysis_run_id"] is not None
                assert data["cache_hit"] is False
                assert data["groups"] == ["Ba", "Bb"]
                assert data["n_matched_pairs"] == 6
                by_m = {m["metric"]: m for m in data["metric_summaries"]}
                assert by_m["exposed_net_charge"]["test_family"] == "paired_2group"
                assert by_m["exposed_net_charge"]["n_pairs"] == 6
                assert by_m["exposed_net_charge"]["frac_b_gt_a"] == 1.0
                assert by_m["exposed_net_charge"]["delta_mean"] > 10.0
                assert data["pca"]["status"] == "completed"
                assert len(data["pca"]["points"]) == 12
                assert data["correlation"]["status"] == "completed"
                assert data["correlation"]["spearman_rho"] == pytest.approx(0.84)

                # Verify readback via GET /api/analyses/{run_id}
                run_id = data["analysis_run_id"]
                readback = await hc.get(f"/api/analyses/{run_id}")
                assert readback.status_code == 200, readback.text
                rb = readback.json()
                assert rb["analysis_type"] == PROTEIN_COHORT_GROUP_COMPARE_V1
                assert rb["result"]["n_matched_pairs"] == 6

                # Verify cache hit on second POST
                calls_before = len(client.calls)
                resp2 = await hc.post(
                    "/api/analytics/protein-stats/cohort-group-compare",
                    json={
                        "project_id": "proj-1",
                        "job_ids": ba_ids + bb_ids,
                        "grouping_mode": "pattern_rules",
                        "group_rules": [
                            {"name": "Ba", "pattern": "_Ba_"},
                            {"name": "Bb", "pattern": "_Bb_"},
                        ],
                        "pairing_mode": "strip_group_token",
                        "metrics": ["ipsae", "exposed_net_charge", "whole_rmsd_A", "hinge_angle_deg"],
                        "surface_run_id": "surf-run-1", "surface_run_ids":["surf-run-2"],
                        "cross_run_id": "cross-run-1",
                        "correlate_x": "exposed_net_charge",
                        "correlate_y": "whole_rmsd_A",
                        "run_pca": True,
                    },
                )
                assert resp2.status_code == 200
                assert resp2.json()["cache_hit"] is True
                assert resp2.json()["analysis_run_id"] == run_id
                assert len(client.calls) == calls_before

                # 2. Multi-group (3 groups: Ba, Bb, Vaa) Kruskal-Wallis + PCA
                resp3 = await hc.post(
                    "/api/analytics/protein-stats/cohort-group-compare",
                    json={
                        "project_id": "proj-1",
                        "job_ids": ba_ids + bb_ids + vaa_ids,
                        "grouping_mode": "pattern_rules",
                        "group_rules": [
                            {"name": "Ba", "pattern": "_Ba_"},
                            {"name": "Vaa", "pattern": "_Vaa_"},
                            {"name": "Bb", "pattern": "_Bb_"},
                        ],
                        "metrics": ["ipsae", "iptm", "plddt"],
                        "run_pca": True,
                    },
                )
                assert resp3.status_code == 200, resp3.text
                d3 = resp3.json()
                assert d3["groups"] == ["Ba", "Vaa", "Bb"]
                assert d3["metric_summaries"][0]["test_family"] == "multi_group"
                assert d3["metric_summaries"][0]["primary_test"] == "Kruskal-Wallis (Dunn-Holm)"
                assert d3["pca"]["status"] == "completed"

                # 3. Target granularity splits a single multi-target batch job into 4 target units
                resp4 = await hc.post(
                    "/api/analytics/protein-stats/cohort-group-compare",
                    json={
                        "job_ids": ["job-batch-mt", ba_ids[0]],
                        "grouping_mode": "pattern_rules",
                        "target_granularity": "target",
                        "group_rules": [
                            {"name": "Ba", "pattern": "_Ba"},
                            {"name": "Bb", "pattern": "_Bb"},
                        ],
                        "metrics": ["ipsae"],
                        "run_pca": False,
                    },
                )
                assert resp4.status_code == 200, resp4.text
                d4 = resp4.json()
                assert d4["group_counts"]["Ba"] >= 3
                assert d4["group_counts"]["Bb"] == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cohort_retry_only_rejected_child() -> None:
    from services.stats_toolkit_client import StatsToolkitValidationError

    class Toolkit(_FakeStatsClient):
        def __init__(self):
            super().__init__()
            self.outputs = {}
            self.rejected = None

        def run_tool(self, workspace_id, tool_id, inputs):
            if tool_id == "inference.welch_t" and self.rejected is None:
                self.rejected = (tool_id, inputs)
                self.calls.append(self.rejected)
                raise StatsToolkitValidationError("Rejected Welch test", status_code=422)
            ref, result = super().run_tool(workspace_id, tool_id, inputs)
            self.outputs[ref["run_id"]] = result
            return ref, result

        def read_run_outputs(self, run_id):
            return self.outputs[run_id]

    client = Toolkit()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        ids = ["control1", "control2", "treated1", "treated2"]
        req = CohortGroupCompareRequest(
            job_ids=ids, metrics=["iptm"], run_pca=False,
            group_rules=[CohortGroupRule(name=g, pattern=g) for g in ("control", "treated")],
        )
        async with sessions() as session:
            for i, jid in enumerate(ids):
                session.add(Job(id=jid, name=jid, model_id="protenix", mode="analyze", status="completed", params={}))
                session.add(Design(id=f"d-{jid}", job_id=jid, name=jid, pdb_path="unused.cif", iptm=0.5 + i / 10))
            await session.commit()
            first = await run_cohort_group_compare(session, req, client=client)
            assert first.analysis_run_id and client.rejected
            assert first.metric_summaries[0].stats_run
            client.calls.clear()

        async with sessions() as session:
            saved = await session.get(AnalysisRun, first.analysis_run_id)
            assert saved.summary_json["failed_children"] == ["inference.welch_t"]
            assert saved.result_inline_json["stats_toolkit_status"] == "partial"
            retry = await run_cohort_group_compare(session, req, client=client)
            assert client.calls == [client.rejected]
            assert retry.stats_toolkit_status == "ready"
            assert retry.metric_summaries[0].stats_run == first.metric_summaries[0].stats_run
            assert retry.metric_summaries[0].secondary_stats_run
            revision = await session.get(AnalysisRun, retry.analysis_run_id)
            assert revision.supersedes_run_id == saved.id
            assert not revision.summary_json["failed_children"]
            for key, ref in saved.summary_json["toolkit_children"].items():
                assert revision.summary_json["toolkit_children"][key] == ref

        async with sessions() as session:
            reopened = await run_cohort_group_compare(session, req, client=client)
            assert reopened.cache_hit and reopened.analysis_run_id == retry.analysis_run_id
            assert client.calls == [client.rejected]
    finally:
        await engine.dispose()
