"""Tests for persistent run titles, captions, and inline rename across BMS & Project Hub."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import AnalysisRun, Base as CoreBase, get_session as get_core_session
from experiment_database import get_experiment_session
from experiment_models import ExperimentBase
from experiment_services import create_project
from migrations.add_analysis_run_labels import migrate as migrate_analysis_run_labels
from routers.analyses import router as analyses_router
from routers.projects import router as projects_router
from services.project_hub import get_project_hub_payload


def test_migration_60_is_idempotent_and_adds_columns_and_table(tmp_path: Path) -> None:
    db_path = tmp_path / "core.db"
    with sqlite3.connect(db_path) as db:
        db.execute(
            """
            CREATE TABLE analysis_runs (
                id VARCHAR(36) PRIMARY KEY,
                subject_kind VARCHAR(32) NOT NULL,
                subject_id VARCHAR(64) NOT NULL,
                analysis_type VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL
            )
            """
        )
        db.commit()

    migrate_analysis_run_labels(str(db_path))
    migrate_analysis_run_labels(str(db_path))

    with sqlite3.connect(db_path) as db:
        cols = {row[1] for row in db.execute("PRAGMA table_info(analysis_runs)")}
        assert {"title", "caption"} <= cols
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "project_run_labels" in tables


@pytest.mark.asyncio
async def test_patch_analysis_run_and_project_run_labels_roundtrip(tmp_path: Path) -> None:
    core_db = tmp_path / "biomodstack.db"
    exp_db = tmp_path / "experiments.db"

    core_engine = create_async_engine(f"sqlite+aiosqlite:///{core_db}")
    exp_engine = create_async_engine(f"sqlite+aiosqlite:///{exp_db}")
    async with core_engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
    async with exp_engine.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)

    core_sm = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)
    exp_sm = async_sessionmaker(exp_engine, class_=AsyncSession, expire_on_commit=False)

    app = FastAPI()
    app.include_router(analyses_router, prefix="/api")
    app.include_router(projects_router)

    async def override_core():
        async with core_sm() as s:
            yield s

    async def override_exp():
        async with exp_sm() as s:
            yield s

    app.dependency_overrides[get_core_session] = override_core
    app.dependency_overrides[get_experiment_session] = override_exp

    try:
        async with core_sm() as s:
            s.add(
                AnalysisRun(
                    id="ar-label-test-1",
                    subject_kind="selection",
                    subject_id="sig-1",
                    analysis_type="structural_surface_v1",
                    status="completed",
                    resource_class="cpu_heavy",
                    params_json={"job_ids": ["j1"]},
                    params_hash="h1",
                    input_signature="i1",
                    code_version="v1",
                    cache_key="ck-1",
                    summary_json={"source_job_ids": ["j1"]},
                    queued_at=datetime.utcnow(),
                    completed_at=datetime.utcnow(),
                )
            )
            await s.commit()

        async with exp_sm() as es:
            project = await create_project(
                es,
                payload={
                    "schema": "bms.project.v2",
                    "project_scope": "global",
                    "name": "Label Test Project",
                    "description": "Testing run labels",
                    "research_objective": "Testing run labels",
                    "owner": "test-owner",
                    "created_by": "test-owner",
                    "contributors": [],
                    "tags": [],
                    "external_references": [],
                    "status": "active",
                    "start_date": "2026-12-01",
                    "target_end_date": "2026-12-31",
                    "change_summary": "initial",
                },
            )
            await es.commit()
            project_id = project.aggregate_id

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"x-bms-user-id": "test-owner"}

            # 1. Direct PATCH /api/analyses/{run_id} updates title/caption without touching cache_key
            r = await client.patch(
                "/api/analyses/ar-label-test-1",
                json={"title": "  Surface Charge Panel A  ", "caption": "  Baseline charge comparison. "},
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["title"] == "Surface Charge Panel A"
            assert body["caption"] == "Baseline charge comparison."

            fake_client = MagicMock()
            fake_client.get_run.return_value = {
                "run_id": "run_stats_abc",
                "workspace_id": "ws_default",
                "status": "completed",
                "tool_id": "inference.mann_whitney_u",
                "tool_version": "1.0.0",
                "title": "Toolkit Original Name",
                "notes": "Toolkit original notes",
                "result": {"p_value": 0.01},
            }
            fake_client.update_run_metadata.return_value = {"run_id": "run_stats_abc"}

            async def _allow_owner(*_a, **_kw):
                return "test-owner"

            # Unauthenticated mutation on a global project must be rejected (401)
            unauth = await client.patch(
                f"/api/projects/{project_id}/analytics/runs/ar-label-test-1",
                json={"entity_kind": "analysis_run", "title": "Should fail"},
            )
            assert unauth.status_code in {401, 403}

            with patch("routers.projects._require_mutation_owner", side_effect=_allow_owner), patch("services.stats_toolkit_client.get_stats_toolkit_client", return_value=fake_client):
                h_resp = await client.post(
                    f"/api/projects/{project_id}/analytics/stats-handoffs",
                    headers=headers,
                    json={
                        "stats_run_id": "run_stats_abc",
                        "entity_kind": "stats_toolkit_run",
                        "source_resource_ids": [project_id],
                        "source_content_digests": ["a" * 64],
                    },
                )
                assert h_resp.status_code == 201, h_resp.text
                assert h_resp.json()["title"] == "Toolkit Original Name"
                assert h_resp.json()["caption"] == "Toolkit original notes"

                h_ar = await client.post(
                    f"/api/projects/{project_id}/analytics/stats-handoffs",
                    headers=headers,
                    json={
                        "stats_run_id": "ar-label-test-1",
                        "entity_kind": "analysis_run",
                        "source_resource_ids": [project_id],
                        "source_content_digests": ["b" * 64],
                    },
                )
                assert h_ar.status_code == 201, h_ar.text
                assert h_ar.json()["title"] == "Surface Charge Panel A"
                assert h_ar.json()["caption"] == "Baseline charge comparison."

                # 2. PATCH stats_toolkit_run title only -> preserves existing caption AND syncs to Stats Toolkit
                p_stats = await client.patch(
                    f"/api/projects/{project_id}/analytics/runs/run_stats_abc",
                    headers=headers,
                    json={"entity_kind": "stats_toolkit_run", "title": "Figure 2: Mann-Whitney"},
                )
                assert p_stats.status_code == 200, p_stats.text
                assert p_stats.json()["title"] == "Figure 2: Mann-Whitney"
                assert p_stats.json()["caption"] == "Toolkit original notes"
                assert p_stats.json()["remote_synced"] is True
                fake_client.update_run_metadata.assert_called_once()

                # 3. PATCH analysis_run via project route -> updates BOTH ProjectRunLabel and AnalysisRun
                p_ar = await client.patch(
                    f"/api/projects/{project_id}/analytics/runs/ar-label-test-1",
                    headers=headers,
                    json={
                        "entity_kind": "analysis_run",
                        "title": "Figure 1: Surface Electrostatics",
                        "caption": "Updated caption for hub and analytics.",
                    },
                )
                assert p_ar.status_code == 200, p_ar.text
                assert p_ar.json()["title"] == "Figure 1: Surface Electrostatics"
                assert p_ar.json()["caption"] == "Updated caption for hub and analytics."

                # 3b. Cross-project stats_toolkit_run rename rejected with 404
                p_other = await client.patch(
                    f"/api/projects/{project_id}/analytics/runs/run_unlinked_other_project",
                    headers=headers,
                    json={"entity_kind": "stats_toolkit_run", "title": "Cross-project hijack"},
                )
                assert p_other.status_code == 404

                # 4. Empty patch rejected cleanly
                p_empty = await client.patch(
                    f"/api/projects/{project_id}/analytics/runs/ar-label-test-1",
                    headers=headers,
                    json={},
                )
                assert p_empty.status_code == 422

            # 5. Project Hub reflects updated titles and captions for both items
            async with exp_sm() as es, core_sm() as cs:
                hub_payload = await get_project_hub_payload(
                    None, es, cs, None, es, project_id=project_id
                )
            assert hub_payload is not None
            items = {i["id"]: i for i in hub_payload["sections"]["analytics_runs"]}
            assert items["run_stats_abc"]["title"] == "Figure 2: Mann-Whitney"
            assert items["run_stats_abc"]["caption"] == "Toolkit original notes"
            assert items["ar-label-test-1"]["title"] == "Figure 1: Surface Electrostatics"
            assert items["ar-label-test-1"]["caption"] == "Updated caption for hub and analytics."

            # 6. Direct GET /api/analyses/{run_id} also shows updated AnalysisRun labels
            ar_get = await client.get("/api/analyses/ar-label-test-1")
            assert ar_get.status_code == 200
            assert ar_get.json()["title"] == "Figure 1: Surface Electrostatics"
            assert ar_get.json()["caption"] == "Updated caption for hub and analytics."
    finally:
        await core_engine.dispose()
        await exp_engine.dispose()
