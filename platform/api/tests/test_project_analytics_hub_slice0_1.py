from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import AnalysisRun, Base as CoreBase, Design, Job, get_session as get_core_session
from experiment_database import get_experiment_session
from experiment_models import ExperimentBase, ExperimentExternalEntityReceipt
from experiment_services import append_research_record, create_project
from routers.projects import (
    PROJECT_ANALYTICS_CONFIG_SCHEMA,
    STATS_TOOLKIT_RUN_VERIFIER,
    _records,
    router as projects_router,
)
from services.analysis_registry import (
    COHORT_STRUCTURAL_COMPARE_ANALYSIS,
    JOB_METRIC_SUMMARY_ANALYSIS,
    analysis_persists_result_json,
)
from services.project_hub import get_project_hub_payload
from services.protein_advanced_stats import extract_design_cluster_key


def test_analysis_persists_result_json_generalized() -> None:
    assert analysis_persists_result_json(COHORT_STRUCTURAL_COMPARE_ANALYSIS) is True
    assert analysis_persists_result_json(JOB_METRIC_SUMMARY_ANALYSIS) is False
    assert analysis_persists_result_json("nonexistent_analysis") is False


def test_extract_design_cluster_key_signed_seeds_and_native_producer() -> None:
    neg = SimpleNamespace(name="complex_seed_-1_sample_0", pdb_path="", provenance=None, confidence_metrics=None, metric_provenance=None)
    pos = SimpleNamespace(name="complex_seed_1_sample_0", pdb_path="", provenance=None, confidence_metrics=None, metric_provenance=None)
    assert extract_design_cluster_key(neg, "seed") == "seed_-1"
    assert extract_design_cluster_key(pos, "seed") == "seed_1"
    assert extract_design_cluster_key(neg, "seed") != extract_design_cluster_key(pos, "seed")

    from_prov = SimpleNamespace(
        name="opaque_design_hash",
        pdb_path="/tmp/opaque.cif",
        provenance={"native_producer": {"producer_output_key": "complex_definition/seed_104/predictions/sample_2.cif"}},
        confidence_metrics=None,
        metric_provenance=None,
    )
    assert extract_design_cluster_key(from_prov, "seed") == "seed_104"


@pytest.mark.asyncio
async def test_stats_handoff_verification_idor_config_and_hub_surfacing(tmp_path) -> None:
    exp_db = tmp_path / "experiments.db"
    core_db = tmp_path / "biomodstack.db"

    exp_engine = create_async_engine(f"sqlite+aiosqlite:///{exp_db}")
    core_engine = create_async_engine(f"sqlite+aiosqlite:///{core_db}")
    async with exp_engine.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)
    async with core_engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)

    exp_session_factory = async_sessionmaker(exp_engine, class_=AsyncSession, expire_on_commit=False)
    core_session_factory = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)

    try:
        def _project_payload(name: str, owner: str) -> dict:
            return {
                "schema": "bms.project.v2",
                "project_scope": "global",
                "name": name,
                "description": f"{name} description",
                "research_objective": f"{name} objective",
                "owner": owner,
                "created_by": owner,
                "contributors": [],
                "tags": [],
                "external_references": [],
                "status": "active",
                "start_date": "2026-12-01",
                "target_end_date": "2026-12-31",
                "change_summary": "initial",
            }

        async with exp_session_factory() as exp_session:
            proj_a = await create_project(exp_session, payload=_project_payload("Project A", "alice"))
            proj_b = await create_project(exp_session, payload=_project_payload("Project B", "bob"))
            await exp_session.commit()
            proj_a_id = proj_a.aggregate_id
            proj_b_id = proj_b.aggregate_id

        async with core_session_factory() as core_session:
            job1 = Job(
                id="job-a1",
                name="01_zf_MyoVBb__Rab11a",
                status="completed",
                model_id="protenix",
                mode="complex",
                params={},
                batch_id="batch-tranche2a",
                batch_name="Tranche 2A",
            )
            design1 = Design(
                id="des-a1",
                job_id="job-a1",
                name="sample_0",
                pdb_path="/tmp/a1.cif",
                ipsae=0.858,
                iptm=0.858,
                ptm=0.888,
                plddt_overall=87.3,
            )
            arun = AnalysisRun(
                id="arun-1",
                subject_kind="selection",
                subject_id="sel-1",
                analysis_type=COHORT_STRUCTURAL_COMPARE_ANALYSIS,
                status="completed",
                resource_class="cpu_heavy",
                params_json={},
                params_hash="a" * 64,
                input_signature="b" * 64,
                code_version="2026-12-05-v1",
                cache_key="c" * 64,
            )
            core_session.add_all([job1, design1, arun])
            await core_session.commit()

        app = FastAPI()
        app.include_router(projects_router)

        async def _override_exp():
            async with exp_session_factory() as s:
                yield s

        async def _override_core():
            async with core_session_factory() as s:
                yield s

        app.dependency_overrides[get_experiment_session] = _override_exp
        app.dependency_overrides[get_core_session] = _override_core

        class _FakeToolkitClient:
            def get_run(self, run_id: str) -> dict:
                return {
                    "run_id": run_id,
                    "workspace_id": "ws_test",
                    "status": "completed",
                    "tool_id": "inference.factorial_anova",
                    "tool_version": "1.3.0",
                    "method_version": "1.0.0",
                    "result": {"anova_table": []},
                }

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            with patch("routers._project_auth._require_mutation_owner", return_value="alice"), patch(
                "routers.projects._require_mutation_owner", return_value="alice"
            ), patch("services.stats_toolkit_client.get_stats_toolkit_client", return_value=_FakeToolkitClient()):
                # 1. Cross-workspace IDOR must be rejected (proj_b root has workspace_id=None)
                idor = await client.post(
                    f"/api/projects/{proj_a_id}/analytics/stats-handoffs",
                    json={
                        "stats_run_id": "run_idor",
                        "toolkit_version": "1.3.0",
                        "source_resource_ids": [proj_b_id],
                        "source_content_digests": ["0" * 64],
                        "result_content_digest": "1" * 64,
                        "result_generation_or_revision": "1",
                    },
                )
                assert idor.status_code == 400

                # 2. Valid server-verified stats_toolkit_run handoff (caller cannot overwrite schema/verifier)
                ok = await client.post(
                    f"/api/projects/{proj_a_id}/analytics/stats-handoffs",
                    json={
                        "stats_run_id": "run_verified_01",
                        "title": "ZF 6x5 Factorial ANOVA",
                        "source_job_ids": ["job-a1"],
                        "acknowledgement": {"schema": "evil.overwrite", "verifier_id": "spoofed", "note": "keep"},
                    },
                )
                assert ok.status_code == 201, ok.text
                body = ok.json()
                assert body["verification_authority"] == STATS_TOOLKIT_RUN_VERIFIER
                assert body["availability"] == "available"
                receipt_id = body["receipt_id"]

                # 3. Verify receipt is evidence-eligible in ResearchRecord.source_receipt_ids
                async with exp_session_factory() as s:
                    rcpt = await s.get(ExperimentExternalEntityReceipt, receipt_id)
                    assert rcpt is not None
                    ack = json.loads(rcpt.acknowledgement_json)
                    assert ack["schema"] == "bms.global.external-entity-receipt.v1"
                    assert ack["verifier_id"] == STATS_TOOLKIT_RUN_VERIFIER
                    assert ack["metadata"]["caller_acknowledgement"]["note"] == "keep"
                    rec = await append_research_record(
                        s,
                        workspace_id=proj_a_id,
                        subject_resource_id=proj_a_id,
                        record_kind="observation",
                        body="Verified factorial result cited cleanly.",
                        author="alice",
                        source_receipt_ids=[receipt_id],
                    )
                    assert rec.resource_id
                    await s.commit()

                # 4. AnalysisRun receipt verification
                ar_resp = await client.post(
                    f"/api/projects/{proj_a_id}/analytics/stats-handoffs",
                    json={
                        "stats_run_id": "arun-1",
                        "entity_kind": "analysis_run",
                        "title": "Cohort Compare Run",
                        "source_job_ids": ["job-a1"],
                    },
                )
                assert ar_resp.status_code == 201, ar_resp.text
                assert ar_resp.json()["entity_kind"] == "analysis_run"

                # 5. Per-project analytics config save + superseding + exclude_schemas filtering
                cfg1 = await client.put(
                    f"/api/projects/{proj_a_id}/analytics/config",
                    json={
                        "schema": PROJECT_ANALYTICS_CONFIG_SCHEMA,
                        "title": "GTD Config v1",
                        "subdomains": [{"name": "SD-I", "ranges": [[1475, 1623], [1828, 1844]]}],
                        "pocket_pairs": [{"label": "MLPH_wall", "pos_a": 1527, "pos_b": 1580}],
                        "factor_rows": [
                            {"job_id": "job-a1", "row_factor": "zf_MyoVBb", "col_factor": "Rab11a", "expected_positive": True}
                        ],
                    },
                )
                assert cfg1.status_code == 200, cfg1.text
                rec1_id = cfg1.json()["record_id"]

                cfg2 = await client.put(
                    f"/api/projects/{proj_a_id}/analytics/config",
                    json={
                        "schema": PROJECT_ANALYTICS_CONFIG_SCHEMA,
                        "title": "GTD Config v2",
                        "subdomains": [{"name": "SD-I", "ranges": [[1475, 1623], [1828, 1844]]}],
                    },
                )
                assert cfg2.status_code == 200, cfg2.text
                assert cfg2.json()["supersedes_record_id"] == rec1_id

                # exclude_schemas keeps plain notes free of config JSON
                notes_only = await client.get(
                    f"/api/projects/{proj_a_id}/records",
                    params={"exclude_schemas": [PROJECT_ANALYTICS_CONFIG_SCHEMA]},
                )
                assert notes_only.status_code == 200
                assert all(PROJECT_ANALYTICS_CONFIG_SCHEMA not in item["body"] for item in notes_only.json()["items"])

        # 6. Project Hub surfaces analytics_runs receipts and has_stats=True
        async with exp_session_factory() as exp_s, core_session_factory() as core_s:
            hub = await get_project_hub_payload(
                None,
                exp_s,
                core_s,
                None,
                core_s,
                project_id=proj_a_id,
            )
            assert hub is not None
            assert hub["capabilities"]["has_stats"] is True
            assert hub["counts"]["analytics_runs"] == 2
            ids = {item["id"] for item in hub["sections"]["analytics_runs"]}
            assert ids == {"run_verified_01", "arun-1"}
            assert all(item["verified"] is True for item in hub["sections"]["analytics_runs"])
    finally:
        await exp_engine.dispose()
        await core_engine.dispose()
