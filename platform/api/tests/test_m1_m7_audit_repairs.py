"""Regression tests for M1-M7 independent audit repairs (G2, G4, G5, G6, G7)."""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


# ---------------------------------------------------------------------------
# G4: Optional module switches (NGS lazy session, populated Project hub,
#     protein_compute launch guard vs retained readers, Stats disabled HTTP)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_g4_lazy_molbio_ngs_session_add_is_sync_and_persists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import molbio_ngs_database
    from molbio_ngs_migrations import run_all as init_ngs_db
    from molbio_ngs_models import MolBioNGSDomainState

    db_path = tmp_path / "molbio_ngs.db"
    init_ngs_db(db_path)
    monkeypatch.setenv("BMS_MOLBIO_NGS_DB_PATH", str(db_path))
    monkeypatch.setenv("BMS_FEATURE_NGS_ONT", "1")
    molbio_ngs_database.reset_molbio_ngs_state()

    proxy = molbio_ngs_database._LazyMolBioNgsSession()
    now = datetime.now(timezone.utc).isoformat()
    row = MolBioNGSDomainState(
        global_domain_experiment_id="dom-lazy-add-1",
        current_state_revision_id=None,
        project_id="proj-1",
        global_experiment_id="exp-1",
        global_domain_experiment_revision_id="dom-rev-1",
        binding_receipt_id="rcpt-1",
        binding_receipt_json="{}",
        binding_receipt_sha256="a" * 64,
        head_generation=0,
        created_at=now,
        updated_at=now,
    )
    try:
        # add() MUST be synchronous (not return a coroutine) even before _session is opened.
        result = proxy.add(row)
        assert not inspect.iscoroutine(result)
        await proxy.flush()
        await proxy.commit()
    finally:
        await proxy.close_if_opened()
        molbio_ngs_database.reset_molbio_ngs_state()

    conn = sqlite3.connect(db_path)
    try:
        persisted = conn.execute(
            "SELECT project_id, binding_receipt_id FROM molbio_ngs_domain_states WHERE global_domain_experiment_id = ?",
            ("dom-lazy-add-1",),
        ).fetchone()
        assert persisted == ("proj-1", "rcpt-1")
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_g4_populated_project_hub_degrades_ngs_item_without_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from experiment_database import create_experiment_engine
    from experiment_migrations import run_all as run_experiment_migrations
    from experiment_models import ExperimentAggregateHead, ExperimentResource, ExperimentRevision
    from molbio_database import create_molbio_engine, init_molbio_db
    from services.project_hub import get_project_hub_payload, get_projects_summary_counts

    exp_db = tmp_path / "experiments.db"
    molbio_db = tmp_path / "molbio.db"
    run_experiment_migrations(exp_db)
    exp_engine = create_experiment_engine(f"sqlite+aiosqlite:///{exp_db}")
    molbio_engine = create_molbio_engine(f"sqlite+aiosqlite:///{molbio_db}")
    core_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'core.db'}")
    from database import Base

    async with core_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await init_molbio_db(engine=molbio_engine)

    exp_sf = async_sessionmaker(exp_engine, class_=AsyncSession, expire_on_commit=False)
    molbio_sf = async_sessionmaker(molbio_engine, class_=AsyncSession, expire_on_commit=False)
    core_sf = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)

    now = datetime.now(timezone.utc).isoformat()
    async with exp_sf() as session:
        async def _add_agg(agg_id: str, kind: str, ws_id: str, parent_id: str | None, rev_id: str, name: str, payload: dict, sha: str) -> None:
            session.add(ExperimentResource(
                id=agg_id, kind=kind,
                workspace_id=None if kind == "workspace" else ws_id,
                lifecycle_owner_id=None if kind == "workspace" else (parent_id or ws_id),
                created_at=now,
            ))
            session.add(ExperimentResource(
                id=rev_id, kind="revision", workspace_id=ws_id, lifecycle_owner_id=agg_id, created_at=now,
            ))
            await session.flush()
            session.add(ExperimentRevision(
                resource_id=rev_id, subject_id=agg_id, revision_number=1,
                schema_name=f"bms.{kind}.v1", schema_version="1.0",
                canonical_payload=json.dumps(payload), payload_sha256=sha,
                dependency_graph_sha256=sha, created_at=now,
            ))
            await session.flush()
            session.add(ExperimentAggregateHead(
                aggregate_id=agg_id, aggregate_kind=kind, workspace_id=ws_id,
                parent_id=parent_id, current_revision_id=rev_id, head_generation=1,
                lifecycle_state="active", display_name=name, description="",
                created_at=now, updated_at=now,
            ))
            await session.flush()

        await _add_agg("proj-pop", "workspace", "proj-pop", None, "proj-pop-r1", "Shared Project", {"title": "Shared Project", "status": "active"}, "1" * 64)
        await _add_agg("exp-pop", "experiment", "proj-pop", "proj-pop", "exp-pop-r1", "Exp 1", {"title": "Exp 1", "status": "active"}, "2" * 64)
        await _add_agg("dom-ngs-1", "domain_experiment", "proj-pop", "exp-pop", "dom-ngs-1-r1", "NGS Domain", {"title": "NGS Domain", "domain_kind": "ngs_molbio", "status": "active"}, "3" * 64)
        await session.commit()

    class _BrokenNgsSession:
        async def execute(self, *args, **kwargs):
            raise HTTPException(status_code=503, detail="MolBio/NGS store is unavailable: simulated corruption")
        async def scalars(self, *args, **kwargs):
            raise HTTPException(status_code=503, detail="MolBio/NGS store is unavailable: simulated corruption")

    try:
        # Case 1: NGS enabled but broken (503 from NGS session) -> Project read still succeeds, NGS item marked unavailable.
        monkeypatch.setenv("BMS_FEATURE_NGS_ONT", "1")
        async with exp_sf() as exp_s, core_sf() as core_s, molbio_sf() as mb_s:
            hub = await get_project_hub_payload(
                None, exp_s, core_s, _BrokenNgsSession(), mb_s, project_id="proj-pop",
            )
            counts = await get_projects_summary_counts(
                exp_s, _BrokenNgsSession(), mb_s, ["proj-pop"],
            )
        assert hub["project"]["id"] == "proj-pop"
        ngs_items = [i for i in hub["sections"]["ngs_ont_and_alignments"] if i.get("kind") != "alignment"]
        assert len(ngs_items) >= 1
        assert all(item.get("unavailable") is True for item in ngs_items)
        assert all(item.get("open_href") is None for item in ngs_items)
        assert "proj-pop" in counts

        # Case 2: NGS disabled -> Project read still succeeds and surfaces unavailable NGS domain entry.
        monkeypatch.setenv("BMS_FEATURE_NGS_ONT", "0")
        async with exp_sf() as exp_s, core_sf() as core_s, molbio_sf() as mb_s:
            hub_off = await get_project_hub_payload(
                None, exp_s, core_s, _BrokenNgsSession(), mb_s, project_id="proj-pop",
            )
        assert hub_off["project"]["id"] == "proj-pop"
        assert any(item.get("unavailable") is True for item in hub_off["sections"]["ngs_ont_and_alignments"])
    finally:
        await exp_engine.dispose()
        await molbio_engine.dispose()
        await core_engine.dispose()


def test_g4_protein_compute_guard_and_stats_disabled_no_outbound_http(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.job_submission import is_protein_compute_model, require_protein_compute_feature
    from services.stats_toolkit_client import StatsToolkitClient, StatsToolkitUnavailableError
    from services.md.results import _compute_replica_convergence_diagnostics
    from services.conformational_mapping.analysis import _rank_stability

    # Protein compute guard blocks protein models when disabled, allows MD/ONT.
    monkeypatch.setenv("BMS_FEATURE_PROTEIN_COMPUTE", "0")
    assert is_protein_compute_model("boltz2") is True
    assert is_protein_compute_model("conformational_mapping") is True
    assert is_protein_compute_model("molecular_dynamics") is False
    assert is_protein_compute_model("nanopore") is False
    with pytest.raises(HTTPException) as exc_info:
        require_protein_compute_feature("boltz2")
    assert exc_info.value.status_code == 503
    require_protein_compute_feature("molecular_dynamics")
    require_protein_compute_feature("nanopore")

    # Stats disabled: no outbound HTTP call even when URL is configured.
    monkeypatch.setenv("BMS_FEATURE_STATS", "0")
    monkeypatch.setenv("BMS_STATS_TOOLKIT_URL", "http://127.0.0.1:9999")
    called = []

    def _fail_if_http(*args, **kwargs):
        called.append((args, kwargs))
        raise AssertionError("outbound Stats Toolkit HTTP call should not occur when stats is disabled")

    import httpx
    monkeypatch.setattr(httpx, "Client", _fail_if_http)
    client = StatsToolkitClient(base_url="http://127.0.0.1:9999")
    with pytest.raises(StatsToolkitUnavailableError):
        client.health_ready()
    assert _compute_replica_convergence_diagnostics([{"replica_id": "r1", "rmsd_nm": [0.1, 0.2]}]) is None
    stab = _rank_stability(
        {
            ("c1",): {"strata": {"o1": {"mean": 0.9, "valid_inner": ["i1"]}, "o2": {"mean": 0.8, "valid_inner": ["i1"]}, "o3": {"mean": 0.7, "valid_inner": ["i1"]}}},
            ("c2",): {"strata": {"o1": {"mean": 0.6, "valid_inner": ["i1"]}, "o2": {"mean": 0.5, "valid_inner": ["i1"]}, "o3": {"mean": 0.4, "valid_inner": ["i1"]}}},
            ("c3",): {"strata": {"o1": {"mean": 0.3, "valid_inner": ["i1"]}, "o2": {"mean": 0.2, "valid_inner": ["i1"]}, "o3": {"mean": 0.1, "valid_inner": ["i1"]}}},
        },
        {"o1": ["i1"], "o2": ["i1"], "o3": ["i1"]},
        inner_minimum=0.5,
        outer_minimum=0.5,
        common_minimum=3,
    )
    assert isinstance(stab, tuple) and stab.unavailable is True
    assert called == []


# ---------------------------------------------------------------------------
# G5: ngs_molbio_binding.py hub receipt truth, /domain-experiments/ URI,
#     and idempotent replay order
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_g5_ngs_binding_hub_receipt_truth_uri_and_replay_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import molbio_ngs_database
    from experiment_database import create_experiment_engine
    from experiment_migrations import run_all as run_experiment_migrations
    from experiment_models import ExperimentAggregateHead, ExperimentExternalEntityReceipt, ExperimentResource, ExperimentRevision
    from molbio_ngs_migrations import run_all as init_ngs_db
    from molbio_ngs_models import MolBioNGSDomainState
    from services.ngs_molbio_binding import bind_domain_to_hub, format_binding_status, get_binding_status

    exp_db = tmp_path / "experiments.db"
    ngs_db = tmp_path / "molbio_ngs.db"
    run_experiment_migrations(exp_db)
    exp_engine = create_experiment_engine(f"sqlite+aiosqlite:///{exp_db}")
    init_ngs_db(ngs_db)
    monkeypatch.setenv("BMS_MOLBIO_NGS_DB_PATH", str(ngs_db))
    monkeypatch.setenv("BMS_FEATURE_NGS_ONT", "1")
    molbio_ngs_database.reset_molbio_ngs_state()

    exp_sf = async_sessionmaker(exp_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc).isoformat()

    # 1. Pure formatter with missing hub receipt MUST NOT report applied/ready or substitute local ID.
    fake_state = SimpleNamespace(
        global_domain_experiment_id="dom-1",
        project_id="proj-1",
        global_experiment_id="exp-1",
        global_domain_experiment_revision_id="dom-r1",
        binding_receipt_id="local-only",
        binding_receipt_sha256="b" * 64,
        head_generation=0,
        created_at=now,
        updated_at=now,
    )
    unlinked = format_binding_status(
        project_id="proj-1", project_revision_id="proj-r1",
        global_experiment_id="exp-1", global_experiment_revision_id="exp-r1",
        domain_id="dom-1", domain_revision_id="dom-r1",
        state=fake_state, receipt_id=None, receipt_sha256=None, hub_receipt_present=False,
    )
    assert unlinked["command_state"] != "applied"
    assert unlinked["provisioning_state"] != "ready"
    assert unlinked["global_receipt_id"] is None
    assert unlinked["binding_revision_id"] is None

    # Seed hierarchy in experiments.db
    async with exp_sf() as exp_s:
        async def _add_agg(agg_id: str, kind: str, ws_id: str, parent_id: str | None, rev_id: str, name: str, payload: dict, sha: str) -> None:
            exp_s.add(ExperimentResource(
                id=agg_id, kind=kind,
                workspace_id=None if kind == "workspace" else ws_id,
                lifecycle_owner_id=None if kind == "workspace" else (parent_id or ws_id),
                created_at=now,
            ))
            exp_s.add(ExperimentResource(
                id=rev_id, kind="revision", workspace_id=ws_id, lifecycle_owner_id=agg_id, created_at=now,
            ))
            await exp_s.flush()
            exp_s.add(ExperimentRevision(
                resource_id=rev_id, subject_id=agg_id, revision_number=1,
                schema_name=f"bms.{kind}.v1", schema_version="1.0",
                canonical_payload=json.dumps(payload), payload_sha256=sha,
                dependency_graph_sha256=sha, created_at=now,
            ))
            await exp_s.flush()
            exp_s.add(ExperimentAggregateHead(
                aggregate_id=agg_id, aggregate_kind=kind, workspace_id=ws_id,
                parent_id=parent_id, current_revision_id=rev_id, head_generation=1,
                lifecycle_state="active", display_name=name, description="",
                created_at=now, updated_at=now,
            ))
            await exp_s.flush()

        await _add_agg("proj-1", "workspace", "proj-1", None, "proj-r1", "P1", {"title": "P1", "status": "active"}, "1" * 64)
        await _add_agg("exp-1", "experiment", "proj-1", "proj-1", "exp-r1", "E1", {"title": "E1", "status": "active"}, "2" * 64)
        await _add_agg("dom-1", "domain_experiment", "proj-1", "exp-1", "dom-r1", "D1", {"title": "D1", "domain_kind": "ngs_molbio", "status": "active"}, "3" * 64)
        await exp_s.commit()

    try:
        # 2. Simulate interrupted bind: domain committed via real lazy session, global session rolled back.
        lazy_dom = molbio_ngs_database._LazyMolBioNgsSession()
        try:
            async with exp_sf() as exp_s:
                await bind_domain_to_hub(
                    exp_s, lazy_dom,
                    project_id="proj-1", global_experiment_id="exp-1", domain_id="dom-1",
                    expected_domain_revision_id="dom-r1", idempotency_key="bind-key-1",
                )
                await exp_s.rollback()  # Crash before hub commit!
        finally:
            await lazy_dom.close_if_opened()

        # Read status after crash: domain exists, hub receipt missing -> NOT applied/ready!
        lazy_dom2 = molbio_ngs_database._LazyMolBioNgsSession()
        try:
            async with exp_sf() as exp_s:
                mid_status = await get_binding_status(
                    exp_s, lazy_dom2,
                    project_id="proj-1", global_experiment_id="exp-1", domain_id="dom-1",
                )
            assert mid_status["command_state"] == "needs_reverification"
            assert mid_status["provisioning_state"] == "degraded"
            assert mid_status["global_receipt_id"] is None
        finally:
            await lazy_dom2.close_if_opened()

        # 3. Retry with original idempotency key commits hub receipt and stores /domain-experiments/ URI.
        lazy_dom3 = molbio_ngs_database._LazyMolBioNgsSession()
        try:
            async with exp_sf() as exp_s:
                bound = await bind_domain_to_hub(
                    exp_s, lazy_dom3,
                    project_id="proj-1", global_experiment_id="exp-1", domain_id="dom-1",
                    expected_domain_revision_id="dom-r1", idempotency_key="bind-key-1",
                )
                await exp_s.commit()
            assert bound["command_state"] == "applied"
            assert bound["provisioning_state"] == "ready"
            assert bound["global_receipt_id"] is not None

            async with exp_sf() as exp_s:
                receipt = await exp_s.scalar(
                    select(ExperimentExternalEntityReceipt).where(
                        ExperimentExternalEntityReceipt.entity_id == "dom-1"
                    )
                )
                assert receipt is not None
                ack = json.loads(receipt.acknowledgement_json)
                assert ack["reopen_uri"] == "/molbio-ngs/domain-experiments/dom-1"
        finally:
            await lazy_dom3.close_if_opened()

        # 4. Advance domain revision to dom-r2, then replay with ORIGINAL idempotency key -> cached replay MUST win before revision check.
        async with exp_sf() as exp_s:
            exp_s.add(ExperimentResource(
                id="dom-r2", kind="revision", workspace_id="proj-1", lifecycle_owner_id="dom-1", created_at=now,
            ))
            exp_s.add(ExperimentRevision(
                resource_id="dom-r2", subject_id="dom-1", revision_number=2,
                schema_name="bms.domain_experiment.v1", schema_version="1.0",
                canonical_payload=json.dumps({"title": "D1 v2", "domain_kind": "ngs_molbio", "status": "active"}),
                payload_sha256="4" * 64, dependency_graph_sha256="4" * 64, created_at=now,
            ))
            dom_head = await exp_s.get(ExperimentAggregateHead, "dom-1")
            dom_head.current_revision_id = "dom-r2"
            dom_head.head_generation = 2
            await exp_s.commit()

        lazy_dom4 = molbio_ngs_database._LazyMolBioNgsSession()
        try:
            async with exp_sf() as exp_s:
                replayed = await bind_domain_to_hub(
                    exp_s, lazy_dom4,
                    project_id="proj-1", global_experiment_id="exp-1", domain_id="dom-1",
                    expected_domain_revision_id="dom-r1", idempotency_key="bind-key-1",
                )
            assert replayed == bound
        finally:
            await lazy_dom4.close_if_opened()
    finally:
        await exp_engine.dispose()
        molbio_ngs_database.reset_molbio_ngs_state()


# ---------------------------------------------------------------------------
# G2: Project cancel truth for completed Job + pre-M6 legacy handoff compat
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_g2_cancel_completed_job_does_not_overwrite_terminal_state_or_report_applied(tmp_path: Path) -> None:
    from database import Base, Job
    from experiment_database import create_experiment_engine
    from experiment_migrations import run_all as run_experiment_migrations
    from experiment_models import (
        ExperimentAggregateHead,
        ExperimentResource,
        ExperimentRevision,
        ExperimentRunAttempt,
        ExperimentRunGroup,
        ExperimentWorkflowPreparation,
        ExperimentWorkflowRun,
    )
    from services.job_control import cancel_project_run_group

    exp_db = tmp_path / "experiments.db"
    run_experiment_migrations(exp_db)
    exp_engine = create_experiment_engine(f"sqlite+aiosqlite:///{exp_db}")
    core_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'core.db'}")
    async with core_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    exp_sf = async_sessionmaker(exp_engine, class_=AsyncSession, expire_on_commit=False)
    core_sf = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc).isoformat()

    try:
        async with core_sf() as core_s:
            core_s.add(Job(
                id="job-done-1", name="done", model_id="boltz2", mode="predict",
                status="completed", params={},
            ))
            await core_s.commit()

        async with exp_sf() as exp_s:
            exp_s.add_all([
                ExperimentResource(id="proj-c", kind="workspace", workspace_id=None, lifecycle_owner_id=None, created_at=now),
                ExperimentResource(id="proj-c-r1", kind="revision", workspace_id="proj-c", lifecycle_owner_id="proj-c", created_at=now),
                ExperimentResource(id="prep-c", kind="workflow_preparation", workspace_id="proj-c", lifecycle_owner_id="proj-c", created_at=now),
                ExperimentResource(id="grp-c", kind="run_group", workspace_id="proj-c", lifecycle_owner_id="proj-c", created_at=now),
                ExperimentResource(id="run-c", kind="workflow_run", workspace_id="proj-c", lifecycle_owner_id="grp-c", created_at=now),
                ExperimentResource(id="att-c", kind="run_attempt", workspace_id="proj-c", lifecycle_owner_id="run-c", created_at=now),
            ])
            await exp_s.flush()
            exp_s.add(ExperimentRevision(
                resource_id="proj-c-r1", subject_id="proj-c", revision_number=1,
                schema_name="bms.workspace.v1", schema_version="1.0",
                canonical_payload=json.dumps({"status": "active"}), payload_sha256="a" * 64, dependency_graph_sha256="a" * 64, created_at=now,
            ))
            await exp_s.flush()
            exp_s.add(ExperimentAggregateHead(
                aggregate_id="proj-c", aggregate_kind="workspace", workspace_id="proj-c",
                current_revision_id="proj-c-r1", head_generation=1,
                lifecycle_state="active", display_name="Cancel Project", description="",
                created_at=now, updated_at=now,
            ))
            exp_s.add(ExperimentWorkflowPreparation(
                resource_id="prep-c", workspace_id="proj-c", workflow_revision_id="proj-c-r1",
                normalized_request_json="{}", normalized_request_sha256="b" * 64,
                scheduler_payload_json="{}", validation_status="valid",
                validation_receipt_json="{}", created_at=now,
            ))
            exp_s.add(ExperimentRunGroup(
                resource_id="grp-c", workspace_id="proj-c", launch_idempotency_key="k-c",
                request_sha256="c" * 64, state="running", generation=1, created_at=now, updated_at=now,
            ))
            await exp_s.flush()
            exp_s.add(ExperimentWorkflowRun(
                resource_id="run-c", workspace_id="proj-c", run_group_id="grp-c",
                preparation_id="prep-c", node_id="node-1", state="running", generation=1, created_at=now,
            ))
            await exp_s.flush()
            exp_s.add(ExperimentRunAttempt(
                resource_id="att-c", workspace_id="proj-c", workflow_run_id="run-c",
                preparation_id="prep-c", attempt_number=1, scheduler_job_id="job-done-1",
                state="running", created_at=now,
            ))
            await exp_s.commit()

        async with exp_sf() as exp_s, core_sf() as core_s:
            result = await cancel_project_run_group(
                exp_s, core_s, workspace_id="proj-c", run_group_id="grp-c",
                reason="late cancel",
            )
            await exp_s.commit()
            await core_s.commit()

        assert result["status"] != "applied"
        assert "job-done-1" not in result["cancelled_job_ids"]
        assert "job-done-1" in result["skipped_job_ids"]

        async with exp_sf() as exp_s, core_sf() as core_s:
            job = await core_s.get(Job, "job-done-1")
            att = await exp_s.get(ExperimentRunAttempt, "att-c")
            run = await exp_s.get(ExperimentWorkflowRun, "run-c")
            grp = await exp_s.get(ExperimentRunGroup, "grp-c")
            assert job.status == "completed"
            assert att.state == "completed"
            assert run.state == "completed"
            assert grp.state == "completed"
    finally:
        await exp_engine.dispose()
        await core_engine.dispose()


@pytest.mark.asyncio
async def test_g2_pre_m6_legacy_resource_handoff_compat_in_validate_bound_job(tmp_path: Path) -> None:
    from experiment_database import create_experiment_engine
    from experiment_migrations import run_all as run_experiment_migrations
    from experiment_models import (
        ExperimentAggregateHead,
        ExperimentResource,
        ExperimentRevision,
        ExperimentRunAttempt,
        ExperimentRunGroup,
        ExperimentWorkflowPreparation,
        ExperimentWorkflowRun,
    )
    from services.global_experiments.launch_contexts import LaunchContextError, validate_bound_job
    from services.resource_usage_evidence import (
        ResourceUsageEvidenceError,
        attach_dispatch_materialization_authority,
        attach_resource_admission_handoff,
        build_dispatch_materialization_authority,
        build_resource_admission_handoff,
    )

    exp_db = tmp_path / "experiments.db"
    run_experiment_migrations(exp_db)
    exp_engine = create_experiment_engine(f"sqlite+aiosqlite:///{exp_db}")
    exp_sf = async_sessionmaker(exp_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc).isoformat()

    try:
        async with exp_sf() as exp_s:
            async def _add_agg(agg_id: str, kind: str, ws_id: str, parent_id: str | None, rev_id: str, name: str, payload: dict, sha: str) -> None:
                exp_s.add(ExperimentResource(
                    id=agg_id, kind=kind,
                    workspace_id=None if kind == "workspace" else ws_id,
                    lifecycle_owner_id=None if kind == "workspace" else (parent_id or ws_id),
                    created_at=now,
                ))
                exp_s.add(ExperimentResource(
                    id=rev_id, kind="revision", workspace_id=ws_id, lifecycle_owner_id=agg_id, created_at=now,
                ))
                await exp_s.flush()
                exp_s.add(ExperimentRevision(
                    resource_id=rev_id, subject_id=agg_id, revision_number=1,
                    schema_name=f"bms.{kind}.v1", schema_version="1.0",
                    canonical_payload=json.dumps(payload), payload_sha256=sha,
                    dependency_graph_sha256=sha, created_at=now,
                ))
                await exp_s.flush()
                exp_s.add(ExperimentAggregateHead(
                    aggregate_id=agg_id, aggregate_kind=kind, workspace_id=ws_id,
                    parent_id=parent_id, current_revision_id=rev_id, head_generation=1,
                    lifecycle_state="active", display_name=name, description="",
                    created_at=now, updated_at=now,
                ))
                await exp_s.flush()

            await _add_agg("proj-1", "workspace", "proj-1", None, "proj-1-r1", "P1", {"title": "P1", "status": "active"}, "1" * 64)
            await _add_agg("exp-1", "experiment", "proj-1", "proj-1", "exp-1-r1", "E1", {"title": "E1", "status": "active"}, "2" * 64)
            await _add_agg("dom-1", "domain_experiment", "proj-1", "exp-1", "dom-1-r1", "D1", {"title": "D1", "domain_kind": "protein_in_silico", "status": "active"}, "3" * 64)
            await exp_s.flush()
            exp_s.add_all([
                ExperimentResource(id="prep-legacy-1", kind="workflow_preparation", workspace_id="proj-1", lifecycle_owner_id="proj-1", created_at=now),
                ExperimentResource(id="grp-legacy-1", kind="run_group", workspace_id="proj-1", lifecycle_owner_id="proj-1", created_at=now),
                ExperimentResource(id="run-legacy-1", kind="workflow_run", workspace_id="proj-1", lifecycle_owner_id="grp-legacy-1", created_at=now),
                ExperimentResource(id="att-legacy-1", kind="run_attempt", workspace_id="proj-1", lifecycle_owner_id="run-legacy-1", created_at=now),
            ])
            await exp_s.flush()
            exp_s.add(ExperimentWorkflowPreparation(
                resource_id="prep-legacy-1", workspace_id="proj-1", workflow_revision_id="proj-1-r1",
                normalized_request_json="{}", normalized_request_sha256="b" * 64,
                scheduler_payload_json="{}", validation_status="valid",
                validation_receipt_json="{}", created_at=now,
            ))
            exp_s.add(ExperimentRunGroup(
                resource_id="grp-legacy-1", workspace_id="proj-1", launch_idempotency_key="k-legacy",
                request_sha256="c" * 64, state="running", generation=1, created_at=now, updated_at=now,
            ))
            await exp_s.flush()
            exp_s.add(ExperimentWorkflowRun(
                resource_id="run-legacy-1", workspace_id="proj-1", run_group_id="grp-legacy-1",
                preparation_id="prep-legacy-1", node_id="node-1", state="running", generation=1, created_at=now,
            ))
            await exp_s.flush()
            exp_s.add(ExperimentRunAttempt(
                resource_id="att-legacy-1", workspace_id="proj-1", workflow_run_id="run-legacy-1",
                preparation_id="prep-legacy-1", attempt_number=1, scheduler_job_id="job-legacy-1",
                state="running", created_at=now,
            ))
            await exp_s.commit()

        base_params = {"sequence": "MKTAY", "num_samples": 2}
        handoff = build_resource_admission_handoff(
            admission_id="adm-legacy-1",
            run_attempt_id="att-legacy-1",
            canonical_job_id="job-legacy-1",
            preparation_id="prep-legacy-1",
            cpu_threads=4,
            dram_bytes=8 * 1024**3,
            gpu_index=0,
            gpu_uuid="GPU-1111",
            policy_source="test",
            policy_version="1",
            owner="scheduler",
            lease_token="lease-1",
            source_revision="1" * 40,
            source_tree="2" * 40,
        )
        payload_sha = hashlib.sha256(b"legacy-payload").hexdigest()
        dispatch_auth = build_dispatch_materialization_authority(
            payload_sha256=payload_sha,
            handoff=handoff,
            assign_admitted_gpu=True,
        )
        legacy_job_params = attach_dispatch_materialization_authority(
            attach_resource_admission_handoff(base_params, handoff),
            dispatch_auth,
        )

        context = SimpleNamespace(
            launch_context_id="lc-legacy-1",
            run_attempt_id="att-legacy-1",
            preparation_id="prep-legacy-1",
            project_id="proj-1",
            global_experiment_id="exp-1",
            domain_experiment_id="dom-1",
            workflow_id=None,
            workflow_revision_id=None,
            canonical_job_id="job-legacy-1",
            model_id="boltz2",
            mode="predict",
            contract_version="2",
            normalized_request_json=json.dumps({
                "model_id": "boltz2",
                "mode": "predict",
                "pinned_gpu": 0,
                "params": base_params,
            }),
            normalized_request_sha256=hashlib.sha256(b"x").hexdigest(),
        )
        job = SimpleNamespace(
            id="job-legacy-1",
            model_id="boltz2",
            mode="predict",
            pinned_gpu=0,
            execution_target_id=None,
            params=legacy_job_params,
            provenance={"launch_context_id": "lc-legacy-1"},
        )

        async with exp_sf() as exp_s:
            # Valid pre-M6 legacy handoff + dispatch authority MUST validate cleanly.
            await validate_bound_job(exp_s, context, job)

            # Tampered/mismatched job id MUST still be rejected.
            bad_job = SimpleNamespace(**{**job.__dict__, "id": "job-other"})
            with pytest.raises((LaunchContextError, ResourceUsageEvidenceError)):
                await validate_bound_job(exp_s, context, bad_job)
    finally:
        await exp_engine.dispose()


# ---------------------------------------------------------------------------
# G7: Echo chunks V28, light NGS/MolBio health/startup, migration 51 compat,
#     MolBio 0012 geometry trigger, alignment preview mtime/digest check
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_g7_experiment_v28_retires_attempt_log_tables(tmp_path: Path) -> None:
    from experiment_migrations import MIGRATION_V28_NAME, MIGRATION_V28_VERSION, run_all as run_experiment_migrations

    exp_db = tmp_path / "experiments.db"
    run_experiment_migrations(exp_db)
    conn = sqlite3.connect(exp_db)
    try:
        assert MIGRATION_V28_VERSION == 28
        assert MIGRATION_V28_NAME == "retire_attempt_log_tables"
        max_ver = conn.execute("SELECT MAX(version) FROM experiment_schema_migrations").fetchone()[0]
        assert max_ver >= MIGRATION_V28_VERSION
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "log_streams" not in tables
        assert "log_chunks" not in tables
    finally:
        conn.close()

def test_g7_light_ngs_health_skips_definition_diff_and_migration_51_compat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import molbio_ngs_migrations
    from migrations import runner

    # Routine health checks the ledger; deep diagnostics verify definitions and retained data.
    ngs_db = tmp_path / "ngs.db"
    molbio_ngs_migrations.run_all(ngs_db)
    calls: list[tuple[bool, bool]] = []
    real_attest = molbio_ngs_migrations.attest_schema

    def _spy_attest(conn, *, verify_data=True, verify_definitions=True):
        calls.append((bool(verify_data), bool(verify_definitions)))
        return real_attest(conn, verify_data=verify_data, verify_definitions=verify_definitions)

    monkeypatch.setattr(molbio_ngs_migrations, "attest_schema", _spy_attest)
    light = molbio_ngs_migrations.health(ngs_db, deep=False)
    deep = molbio_ngs_migrations.health(ngs_db, deep=True)
    assert light["status"] == "healthy"
    assert deep["status"] == "healthy"
    assert calls == [(False, False), (True, True)]

    # 2. Core migration 51 ledger check accepts intermediate hash 72fd77ba... and rejects tampered hash.
    m51 = next(m for m in runner.MIGRATIONS if m.version == 51)
    current_sha = runner._migration_content_sha256(m51)
    compat_sha = next(iter(runner._MIGRATION_51_COMPATIBLE_CONTENT_SHA256))
    assert compat_sha.startswith("72fd77ba")
    assert compat_sha != current_sha

    core_db = tmp_path / "core_m51.db"
    conn = sqlite3.connect(core_db)
    try:
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT, content_sha256 TEXT)")
        conn.execute(
            "INSERT INTO schema_migrations VALUES (51, 'drop_retired_and_legacy_molbio_tables', ?)",
            (compat_sha,),
        )
        conn.commit()
        runner._validate_applied_migration_content(conn)
        reconciled = conn.execute("SELECT content_sha256 FROM schema_migrations WHERE version = 51").fetchone()[0]
        assert reconciled == current_sha

        # Tampered hash MUST still be rejected.
        conn.execute("UPDATE schema_migrations SET content_sha256 = ? WHERE version = 51", ("0" * 64,))
        conn.commit()
        with pytest.raises(RuntimeError):
            runner._validate_applied_migration_content(conn)
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_g7_molbio_startup_fast_check_and_0012_geometry_trigger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import molbio_database
    from molbio_migrations import restriction_digest_integrity_trigger_sql

    # 0012 trigger restores pure-SQLite JSON geometry check without Python UDF.
    trigger_sql = restriction_digest_integrity_trigger_sql()
    assert "json(json_extract(revision.provenance, '$.geometry'))" in trigger_sql
    assert "bms_restriction_digest_" not in trigger_sql

    db_path = tmp_path / "molbio_fast.db"
    engine = molbio_database.create_molbio_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        await molbio_database.init_molbio_db(engine=engine)
        # Second startup with no migrations should NOT invoke full _molbio_schema_issues diff.
        diff_calls = []
        orig_issues = molbio_database._molbio_schema_issues

        async def _spy_issues(*args, **kwargs):
            diff_calls.append(1)
            return await orig_issues(*args, **kwargs)

        monkeypatch.setattr(molbio_database, "_molbio_schema_issues", _spy_issues)
        await molbio_database.init_molbio_db(engine=engine)
        assert diff_calls == []
    finally:
        await engine.dispose()


def test_g7_alignment_preview_manifest_checks_digest_when_mtime_missing(tmp_path: Path) -> None:
    import rfc8785
    from services.ngs_alignment_sessions import _load_derived_package

    authority = {"source": "demo", "v": 1}
    auth_sha = hashlib.sha256(rfc8785.dumps(authority)).hexdigest()
    pkg_dir = tmp_path / auth_sha
    pkg_dir.mkdir()
    files = {
        "bam": pkg_dir / "alignment-preview.bam",
        "index": pkg_dir / "alignment-preview.bam.bai",
        "coverage": pkg_dir / "full-source-primary-coverage.bedgraph",
    }
    outputs = {}
    for key, p in files.items():
        data = f"content-{key}".encode()
        p.write_bytes(data)
        outputs[key] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
            # Deliberately omit mtime_ns (legacy manifest without mtime)
        }
    manifest = {
        "schema": "bms.ngs.alignment-presentation-manifest.v3",
        "authority": authority,
        "authority_sha256": auth_sha,
        "source_manifest_sha256": "a" * 64,
        "source_alignment_sha256": "b" * 64,
        "source_index_sha256": "c" * 64,
        "outputs": outputs,
    }
    (pkg_dir / "manifest.json").write_text(json.dumps(manifest))

    # Same-size tampered content with missing mtime_ns MUST be rejected (SHA-256 verified).
    files["bam"].write_bytes(b"TAMPERD-bam")
    assert len(b"TAMPERD-bam") == len(b"content-bam")
    assert _load_derived_package(pkg_dir, expected_authority_sha256=auth_sha) is None

    # Untampered bytes with missing mtime_ns are accepted after SHA-256 verification.
    files["bam"].write_bytes(b"content-bam")
    loaded = _load_derived_package(pkg_dir, expected_authority_sha256=auth_sha)
    assert loaded is not None

    # Invalid non-int mtime_ns (bool) MUST be rejected.
    manifest["outputs"]["bam"]["mtime_ns"] = True
    (pkg_dir / "manifest.json").write_text(json.dumps(manifest))
    assert _load_derived_package(pkg_dir, expected_authority_sha256=auth_sha) is None
