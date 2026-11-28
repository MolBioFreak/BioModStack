"""Closeout regression tests for Stats Toolkit centralization repairs."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import AnalysisRun, Base, ConformationalMappingRecord, ConformationalMappingRequest, Design, Job
from routers.analyses import AnalysisRunRequest, get_analysis_run, get_job_analysis, trigger_job_analysis
from routers.analytics import SelectionSummaryRequest, get_batch_analytics, request_selection_metric_summary
from routers.conformational_mapping import _CM_RESULT_SUMMARY_FIELDS
from services import analysis_runs
from services.conformational_mapping.analysis import analyze_landscapes, refresh_cm_analysis_on_controller
from services.conformational_mapping.confornets_mds import (
    CONFORNETS_MDS_ARTIFACT_FILENAME,
    format_confornets_mds_coordinates,
    ingest_confornets_mds_for_job,
)
from services.conformational_mapping.persistence import supersede_cm_analysis_bundle
from services.scientific_analytics import assemble_cohort_from_toolkit, summarize
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    clear_workspace_cache,
)


@pytest.mark.asyncio
async def test_confornets_mds_and_md_convergence_load_and_recompute_without_name_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clear_workspace_cache()
    monkeypatch.setattr(
        analysis_runs,
        "build_artifact_manifest_for_run",
        lambda run: {
            "root": str(tmp_path / "cache" / str(run.id)),
            "summary_json": str(tmp_path / "cache" / str(run.id) / "summary.json"),
            "result_json": str(tmp_path / "cache" / str(run.id) / "result.json"),
        },
    )
    monkeypatch.setattr("services.analysis_subprocess.resolve_allowed_path", lambda p: Path(p))

    # Prepare ConforNets pairwise RMSD CSV
    eval_dir = tmp_path / "canonical_confornets" / "native" / "evaluation"
    eval_dir.mkdir(parents=True)
    csv_path = eval_dir / "pairwise_rmsd_matrix.csv"
    sample_ids = ["s0", "s1", "s2"]
    dm = [[0.0, 3.0, 4.0], [3.0, 0.0, 5.0], [4.0, 5.0, 0.0]]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["sample_id", *sample_ids])
        for sid, row in zip(sample_ids, dm):
            writer.writerow([sid, *row])

    post_count = 0
    stored_runs: dict[str, dict] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-closeout", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            post_count += 1
            body = json.loads(request.content.decode())
            rid = f"tk-run-{post_count}"
            if body["tool_id"] == "multivariate.distance_clustering":
                out = {"mds_coordinates": [[0.0, 0.0], [3.0, float(post_count)], [0.0, 4.0]], "method_version": "1.0.0"}
            else:
                out = {
                    "n_frames": 12, "mean": 1.2, "std": 0.1, "block_sem": 0.02,
                    "ess": 9.0, "tau_int": 1.1, "drift_slope": 0.001, "drift_p_value": 0.5,
                    "split_half_mean_first": 1.19, "split_half_mean_second": 1.21,
                    "split_half_z_score": 0.2, "method_version": "1.0.0",
                }
            stored_runs[rid] = {"tool_id": body["tool_id"], "result": out}
            return httpx.Response(200, json={
                "run_id": rid, "workspace_id": "ws-closeout", "tool_id": body["tool_id"],
                "status": "completed", "result": out,
            })
        if request.method == "GET" and request.url.path.startswith("/api/v1/runs/"):
            rid = request.url.path.rsplit("/", 1)[-1]
            entry = stored_runs[rid]
            return httpx.Response(200, json={
                "run_id": rid, "workspace_id": "ws-closeout", "tool_id": entry["tool_id"],
                "status": "completed", "result": entry["result"],
            })
        return httpx.Response(404)

    client_factory = lambda **_: StatsToolkitClient(base_url="http://stats.closeout", transport=httpx.MockTransport(handler))
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", client_factory)
    monkeypatch.setattr("services.conformational_mapping.confornets_mds.get_stats_toolkit_client", client_factory)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'closeout.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    import services.analysis_subprocess as subproc
    monkeypatch.setattr(subproc, "async_session", Session)

    try:
        async with Session() as session:
            cf_job = Job(
                id="job-cf-closeout", name="cf", model_id="conformational_mapping",
                mode="confornets", status="completed", params={}, output_dir=str(tmp_path),
            )
            md_job = Job(
                id="job-md-closeout", name="md", model_id="molecular_dynamics",
                mode="simulate", status="completed", params={}, output_dir=str(tmp_path / "md"),
            )
            session.add_all([cf_job, md_job])
            await session.commit()

            # Ingest ConforNets MDS -> receipt on disk must NOT duplicate coordinates
            payload = await ingest_confornets_mds_for_job(
                session, cf_job, result_root=tmp_path / "canonical_confornets", output_path=tmp_path
            )
            await session.commit()
            assert payload is not None and len(payload["coordinates"]) == 3
            disk_receipt = json.loads((tmp_path / "canonical_confornets" / CONFORNETS_MDS_ARTIFACT_FILENAME).read_text())
            assert "coordinates" not in disk_receipt
            assert disk_receipt["stats_run"]["run_id"] == "tk-run-1"

            # GET /jobs/{id}/analyses/confornets_mds and GET /analyses/{run_id} succeed without NameError
            expected_coords_1 = format_confornets_mds_coordinates([[0.0, 0.0], [3.0, 1.0], [0.0, 4.0]], sample_ids=sample_ids)
            cf_get = await get_job_analysis("job-cf-closeout", "confornets_mds", session=session)
            assert cf_get.status == "completed"
            assert cf_get.result["coordinates"] == expected_coords_1
            by_id = await get_analysis_run(cf_get.run_id, session=session)
            assert by_id.result["coordinates"] == expected_coords_1

            # POST recompute creates superseding Toolkit run via analysis_subprocess
            expected_coords_2 = format_confornets_mds_coordinates([[0.0, 0.0], [3.0, 2.0], [0.0, 4.0]], sample_ids=sample_ids)
            cf_recomp = await trigger_job_analysis(
                "job-cf-closeout", "confornets_mds", AnalysisRunRequest(force_refresh=True), session=session
            )
            assert cf_recomp.status == "completed"
            assert cf_recomp.stats_run["run_id"] == "tk-run-2"
            assert cf_recomp.result["coordinates"] == expected_coords_2
            assert cf_recomp.result["coordinates"] != expected_coords_1
            assert cf_recomp.supersedes_run_id == cf_get.run_id

            # MD convergence persisted AnalysisRun also loads via GET /analyses/{run_id} without NameError
            _, md_diag = client_factory().run_tool(None, "timeseries.convergence_diagnostics", {"values": [1.0, 1.1]})
            assert md_diag["block_sem"] == pytest.approx(0.02)
            md_run = AnalysisRun(
                id="md-conv-ar-1", subject_kind="job", subject_id="job-md-closeout",
                analysis_type="md_convergence_diagnostics", input_signature="sig-md",
                params_json={"include_children": True, "design_ids": []}, params_hash="ph",
                code_version="1.0.0", cache_key="ck-md", status="completed",
                summary_json={
                    "stats_run": {"run_id": "tk-run-3", "tool_id": "timeseries.convergence_diagnostics"},
                    "stats_runs": [{"run_id": "tk-run-3", "tool_id": "timeseries.convergence_diagnostics"}],
                    "replica_runs": [{"replica": 0, "stats_run": {"run_id": "tk-run-3"}}],
                },
                result_inline_json=None,
            )
            session.add(md_run)
            await session.commit()
            md_loaded = await get_analysis_run("md-conv-ar-1", session=session)
            assert md_loaded.status == "completed"
            assert md_loaded.result["replicas"][0]["block_sem"] == pytest.approx(0.02)

        # Toolkit off -> ConforNets MDS ingestion records failed stats_toolkit_unavailable run
        monkeypatch.setenv("BMS_STATS_TOOLKIT_URL", "off")
        monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: StatsToolkitClient(base_url="off"))
        monkeypatch.setattr("services.conformational_mapping.confornets_mds.get_stats_toolkit_client", lambda: StatsToolkitClient(base_url="off"))
        async with Session() as session:
            cf_off = Job(
                id="job-cf-off", name="cf-off", model_id="conformational_mapping",
                mode="confornets", status="completed", params={}, output_dir=str(tmp_path),
            )
            session.add(cf_off)
            await session.commit()
            off_payload = await ingest_confornets_mds_for_job(
                session, cf_off, result_root=tmp_path / "canonical_confornets", output_path=tmp_path
            )
            await session.commit()
            assert off_payload is not None and off_payload["status"] == "unavailable"
            off_resp = await get_job_analysis("job-cf-off", "confornets_mds", session=session)
            assert off_resp.status == "unavailable"
            assert off_resp.reason == STATS_TOOLKIT_UNAVAILABLE_REASON
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_cm_controller_refresh_upgrades_worker_unavailable_and_summary_fields_include_stats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert "stats_status" in _CM_RESULT_SUMMARY_FIELDS["analysis"]
    assert "stats_unavailable_reason" in _CM_RESULT_SUMMARY_FIELDS["analysis"]
    assert "stats_runs" in _CM_RESULT_SUMMARY_FIELDS["analysis"]

    from test_step5_cm_md_confornets import _make_cm_fixture
    ensemble, landscapes, _cm_policy = _make_cm_fixture()

    # Simulate worker run where localhost Stats Toolkit was unreachable
    monkeypatch.setenv("BMS_STATS_TOOLKIT_URL", "off")
    worker_analysis = analyze_landscapes(ensemble, landscapes, policy=_cm_policy)
    assert worker_analysis["stats_status"] == "unavailable"
    assert worker_analysis["stats_runs"] == []

    # Now controller refreshes against reachable Stats Toolkit
    monkeypatch.delenv("BMS_STATS_TOOLKIT_URL", raising=False)
    run_seq = 0

    def tk_handler(request: httpx.Request) -> httpx.Response:
        nonlocal run_seq
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-cm", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            run_seq += 1
            body = json.loads(request.content.decode())
            tid = body["tool_id"]
            params = body.get("inputs") or body.get("parameters") or {}
            if tid == "descriptive.hierarchical_summary":
                series_out = {
                    sk: {
                        "has_valid_data": True, "mean": 0.5, "outer_support_fraction": 1.0,
                        "coordinate_support_fraction": 1.0, "valid_outer_count": 2, "expected_outer_count": 2,
                        "valid_coordinate_count": 4, "expected_coordinate_count": 4, "between_variance": 0.01,
                        "between_range": 0.1, "stratum_mean_median": 0.5, "stratum_mean_iqr": 0.05, "strata": {},
                    }
                    for sk in params["series"]
                }
                out = {"series": series_out, "method_version": "1.0.0"}
            elif tid == "inference.correlation_matrix":
                cols = list(params["columns"].keys())
                pairs = [
                    {"var_a": cols[i], "var_b": cols[j], "statistic": 0.95, "n": 4}
                    for i in range(len(cols)) for j in range(i + 1, len(cols))
                ]
                out = {"variables": cols, "pairs": pairs, "method_version": "1.0.0"}
            else:
                cols_out = {k: {"count": len(v), "mean": 0.95, "median": 0.95} for k, v in params["columns"].items()}
                out = {"columns": cols_out, "method_version": "1.0.0"}
            return httpx.Response(200, json={
                "run_id": f"cm-tk-{run_seq}", "workspace_id": "ws-cm", "tool_id": tid,
                "status": "completed", "result": out,
            })
        return httpx.Response(404)

    monkeypatch.setattr(
        "services.stats_toolkit_client.get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats.cm", transport=httpx.MockTransport(tk_handler)),
    )
    refreshed, support, missingness = refresh_cm_analysis_on_controller(
        request_id="req-cm-1",
        ensemble=ensemble,
        landscapes_by_candidate=landscapes,
        policy=_cm_policy,
        existing_analysis=worker_analysis,
    )
    assert refreshed["stats_status"] == "available"
    assert refreshed["analysis_id"] == worker_analysis["analysis_id"]
    assert len(refreshed["stats_runs"]) >= 2
    assert support["analysis_id"] == refreshed["analysis_id"]
    assert missingness["analysis_id"] == refreshed["analysis_id"]

    # Verify supersede_cm_analysis_bundle replaces records cleanly in SQLite
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cm_sup.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as session:
            session.add(ConformationalMappingRecord(
                id="old-rec", request_id="req-cm-1", record_type="analysis",
                record_key=worker_analysis["analysis_id"], content_sha256="0" * 64,
                payload_json=worker_analysis,
            ))
            await session.commit()
            await supersede_cm_analysis_bundle(
                session, "req-cm-1", analysis=refreshed, support=support, missingness=missingness
            )
            await session.commit()
            rows = list((
                await session.execute(
                    select(ConformationalMappingRecord).where(ConformationalMappingRecord.request_id == "req-cm-1")
                )
            ).scalars().all())
            assert {r.record_type for r in rows} == {"analysis", "support", "missingness"}
    finally:
        await engine.dispose()
        clear_workspace_cache()


@pytest.mark.asyncio
async def test_batch_and_selection_do_not_autoretry_failed_runs_and_summarize_is_pure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clear_workspace_cache()
    monkeypatch.setattr(
        analysis_runs,
        "build_artifact_manifest_for_run",
        lambda run: {
            "root": str(tmp_path / "cache" / str(run.id)),
            "summary_json": str(tmp_path / "cache" / str(run.id) / "summary.json"),
            "result_json": str(tmp_path / "cache" / str(run.id) / "result.json"),
        },
    )
    monkeypatch.setattr("services.analysis_subprocess.resolve_allowed_path", lambda p: Path(p))

    # 1. assemble_cohort_from_toolkit is pure (zero network calls)
    def fail_client(**_kwargs):
        raise AssertionError("assemble_cohort_from_toolkit must not call StatsToolkitClient directly")
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", fail_client)
    empty_cohort = assemble_cohort_from_toolkit("", [], summary_columns={})
    assert empty_cohort.metrics == {}
    assert summarize([]) == {"metrics": {}, "pairs": {}}

    # 2. Failed selection/batch runs do NOT auto-retry until force_refresh=True
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sel.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    import services.analysis_subprocess as subproc
    monkeypatch.setattr(subproc, "async_session", Session)

    monkeypatch.setenv("BMS_STATS_TOOLKIT_URL", "off")
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: StatsToolkitClient(base_url="off"))

    try:
        async with Session() as session:
            session.add(Job(id="jb-1", name="jb1", model_id="boltzgen", mode="denovo", params={}, status="completed"))
            for i in range(4):
                session.add(Design(
                    id=f"db-{i}", job_id="jb-1", name=f"db-{i}", pdb_path="/tmp/x.pdb",
                    review_profile_id="de_novo_generation_v1", plddt_overall=80.0 + i,
                ))
            await session.commit()

            first_batch = await get_batch_analytics(["jb-1"], session=session)
            assert first_batch.stats_status == "unavailable"
            first_run_id = first_batch.run_id

            # Now make Toolkit available, and verify a plain read (force_refresh=False) does NOT silently retry the failed run
            monkeypatch.delenv("BMS_STATS_TOOLKIT_URL", raising=False)
            tk_calls = 0
            def ok_handler(request: httpx.Request) -> httpx.Response:
                nonlocal tk_calls
                if request.url.path == "/api/v1/workspaces":
                    return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-b", "name": "BioModStack analyses"}]})
                if request.method == "POST" and request.url.path == "/api/v1/runs":
                    tk_calls += 1
                    return httpx.Response(200, json={
                        "run_id": f"b-tk-{tk_calls}", "workspace_id": "ws-b", "tool_id": "descriptive.summary",
                        "status": "completed",
                        "result": {"columns": {"job::jb-1::plddt_overall": {"count": 4, "mean": 81.5, "median": 81.5, "min": 80.0, "max": 83.0}}},
                    })
                if request.method == "GET" and request.url.path.startswith("/api/v1/runs/"):
                    return httpx.Response(200, json={
                        "run_id": "b-tk-1", "workspace_id": "ws-b", "tool_id": "descriptive.summary",
                        "status": "completed",
                        "result": {"columns": {"job::jb-1::plddt_overall": {"count": 4, "mean": 81.5, "median": 81.5, "min": 80.0, "max": 83.0}}},
                    })
                return httpx.Response(404)

            monkeypatch.setattr(
                "services.stats_toolkit_client.get_stats_toolkit_client",
                lambda **_: StatsToolkitClient(base_url="http://stats.b", transport=httpx.MockTransport(ok_handler)),
            )
            second_batch = await get_batch_analytics(["jb-1"], force_refresh=False, session=session)
            assert tk_calls == 0
            assert second_batch.run_id == first_run_id

            # Explicit force_refresh=True with custom histogram_bins=20 executes and supersedes!
            refreshed_batch = await get_batch_analytics(["jb-1"], force_refresh=True, histogram_bins=20, session=session)
            assert tk_calls == 1
            assert refreshed_batch.stats_status == "completed"
            assert refreshed_batch.metrics_summary["plddt_overall"]["jb-1"] == pytest.approx(81.5)
    finally:
        await engine.dispose()
        clear_workspace_cache()
