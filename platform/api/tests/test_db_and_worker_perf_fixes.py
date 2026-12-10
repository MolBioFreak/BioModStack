from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, literal_column, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

import database as db
import experiment_database as edb
import experiment_migrations as em
from experiment_services import _public_runtime_metadata
from services.gpu_orchestrator import GPUOrchestrator
from services.remote_execution.claims import shared_claim_clause
from services.remote_execution.targets import status_query


@pytest.mark.asyncio
async def test_experiment_db_savepoint_rollback_does_not_leak_audit_events(tmp_path: Path):
    exp_path = tmp_path / "experiments.db"
    em.run_all(exp_path, verify_data=False)
    eng = edb.create_experiment_engine(f"sqlite+aiosqlite:///{exp_path}")
    sf = edb.create_experiment_session_factory(eng)
    try:
        await edb.ensure_experiment_perf_indexes(eng)
        conn_sync = sqlite3.connect(str(exp_path))
        try:
            attest = em.attest_schema(conn_sync)
            assert attest["ok"] is True, attest
            assert attest["definition_errors"] == []
        finally:
            conn_sync.close()

        async with sf() as session:
            try:
                async with session.begin_nested():
                    await session.execute(
                        text("INSERT INTO resources (id, kind, created_at) VALUES (:id, :kind, :ts)"),
                        {"id": "ws-sp-rollback", "kind": "workspace", "ts": "2026-12-10T00:00:00Z"},
                    )
                raise RuntimeError("validation receipt exceeds 1 MiB")
            except RuntimeError:
                await session.rollback()

        async with sf() as session:
            leaked = (await session.execute(
                text("SELECT count(*) FROM resources WHERE id = :id"),
                {"id": "ws-sp-rollback"},
            )).scalar_one()
            assert leaked == 0

        async with sf() as session:
            async with session.begin_nested():
                await session.execute(
                    text("INSERT INTO resources (id, kind, created_at) VALUES (:id, :kind, :ts)"),
                    {"id": "ws-sp-commit", "kind": "workspace", "ts": "2026-12-10T00:00:00Z"},
                )
            await session.commit()

        async with sf() as session:
            committed = (await session.execute(
                text("SELECT count(*) FROM resources WHERE id = :id"),
                {"id": "ws-sp-commit"},
            )).scalar_one()
            assert committed == 1
    finally:
        await eng.dispose()


def test_public_runtime_metadata_bounds_oversized_provenance_below_1mib():
    huge_msa = ">seq0" + chr(10) + ("ACDEFGHIKLMNPQRSTVWY" * 80000)
    raw_prov = {
        "job_id": "job-123",
        "output_dir": "/secret/path/should/be/stripped",
        "execution_plan_approval": {
            "schema": "bms.execution-plan-approval.v1",
            "approval_digest": "a" * 64,
            "plan": {"plan_sha256": "b" * 64, "blob": huge_msa},
        },
        "core_protein_requested_params": {"unpairedMsa": huge_msa},
        "_family_msa_requested": {"roster": [{"id": i, "seq": "A" * 200} for i in range(500)]},
        "custom_large_text": "X" * 100000,
        "small_flag": True,
    }
    cleaned = _public_runtime_metadata(raw_prov)
    encoded = json.dumps(cleaned, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert len(encoded) < 16 * 1024
    assert "output_dir" not in cleaned
    assert cleaned["small_flag"] is True
    assert cleaned["execution_plan_approval"]["_omitted_large_value"] is True
    assert cleaned["execution_plan_approval"]["approval_digest"] == "a" * 64
    assert cleaned["execution_plan_approval"]["plan_sha256"] == "b" * 64
    assert cleaned["core_protein_requested_params"]["_omitted_large_value"] is True
    assert cleaned["custom_large_text"]["_omitted_large_value"] is True


@pytest.mark.asyncio
async def test_hotpath_indexes_engage_on_all_worker_queries(tmp_path: Path):
    bms_path = tmp_path / "bms.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{bms_path}")
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
            await db._ensure_remote_hotpath_indexes(conn)

        c = sqlite3.connect(str(bms_path))
        try:
            c.execute("ANALYZE")
            c.execute("INSERT OR REPLACE INTO sqlite_stat1 VALUES (?,?,?)", ("jobs", None, "4323"))
            c.execute("INSERT OR REPLACE INTO sqlite_stat1 VALUES (?,?,?)", ("execution_targets", None, "125"))
            c.execute("INSERT OR REPLACE INTO sqlite_stat1 VALUES (?,?,?)", ("analysis_runs", None, "14342"))
            c.commit()

            Job = db.Job
            ExecutionTarget = db.ExecutionTarget
            AnalysisRun = db.AnalysisRun

            queries = {
                "pending_batches": select(Job.batch_id).where(
                    Job.batch_id.is_not(None),
                    func.json_extract(Job.params, literal_column("'$.mutation_seed_refinement_trigger'")).is_not(None),
                ),
                "by_queue_status": select(Job.id, Job.execution_target_id).where(Job.queue_status.in_(("running", "cancelling", "preparing"))),
                "by_review_gate": select(Job.id, Job.execution_target_id).where(Job.status == "awaiting_input", Job.awaiting_input.is_(True)),
                "by_remote_shared_claim": select(Job.id).where(Job.execution_target_id.is_not(None), shared_claim_clause()),
                "by_remote_legacy_lease": select(ExecutionTarget.id, ExecutionTarget.leased_job_id).where(ExecutionTarget.leased_job_id.is_not(None)),
                "by_remote_perm_delete": select(Job.id).where(Job.execution_target_id.is_not(None), func.json_extract(Job.params, literal_column("'$.permanent_delete_cleanup'")) == literal_column("1")),
                "by_remote_returning": select(Job.id).where(Job.execution_target_id.is_not(None), Job.remote_state.in_((literal_column("'results_available'"), literal_column("'returning'")))),
                "by_remote_diag_returning": select(Job.id).where(Job.execution_target_id.is_not(None), Job.status.in_((literal_column("'failed'"), literal_column("'cancelled'"))), func.json_extract(Job.provenance, literal_column("'$.remote_diagnostics.state'")) == literal_column("'returning'")),
                "pending_light": select(Job.id).where(Job.queue_status.in_(("queued", "pending_msa")), Job.paused.is_(False)).order_by(Job.priority.desc(), Job.created_at),
                "cooldown_started": select(Job.id).where(Job.execution_target_id == "colab:x", Job.id != "abc", Job.started_at >= datetime.utcnow()),
                "cooldown_claimed": select(Job.id).where(Job.execution_target_id == "colab:x", Job.id != "abc", func.json_extract(Job.provenance, literal_column("'$.remote_execution_assignment.claimed_at'")).is_not(None), func.json_extract(Job.provenance, literal_column("'$.remote_execution_assignment.claimed_at'")) >= "2026-12-10"),
                "telemetry_active_targets": status_query(include_observations=False).where(ExecutionTarget.active.is_(True)),
                "boltz_api_jobs": select(Job.id).where(Job.model_id == "boltz_api", Job.status.in_(("queued", "running"))),
                "analysis_worker_dispatch": select(AnalysisRun).where(AnalysisRun.status == "queued", AnalysisRun.resource_class == "cpu_heavy").order_by(AnalysisRun.queued_at.asc(), AnalysisRun.id.asc()).limit(4),
                "binder_roots": select(Job.id).where(Job.status == literal_column("'completed'"), or_(func.json_extract(Job.provenance, literal_column("'$.binder_round_request.enabled'")) == literal_column("1"), func.json_extract(Job.provenance, literal_column("'$.sequence_design_request.enabled'")) == literal_column("1"))),
                "binder_predictions": select(Job.id).where(Job.status == literal_column("'completed'"), func.json_extract(Job.provenance, literal_column("'$.binder_round_step.stage'")) == literal_column("'prediction'")),
                "binder_selected": select(Job.id, Job.provenance).where(func.json_extract(Job.provenance, literal_column("'$.binder_round_progress.selected_rounds'")).is_not(None)),
            }
            for name, stmt in queries.items():
                compiled = stmt.compile(dialect=eng.dialect, compile_kwargs={"render_postcompile": True})
                params = [compiled.params[k] for k in compiled.positiontup]
                rows = c.execute("EXPLAIN QUERY PLAN " + str(compiled), params).fetchall()
                plan = " | ".join(r[3] for r in rows)
                if name == "binder_selected":
                    assert "ix_jobs_binder_recovery_selected" in plan, f"{name}: {plan}"
                else:
                    assert "SCAN jobs" not in plan, f"{name}: {plan}"
                    assert "SCAN execution_targets" not in plan, f"{name}: {plan}"
                    assert "SCAN analysis_runs" not in plan, f"{name}: {plan}"
        finally:
            c.close()
    finally:
        await eng.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "err_msg",
    [
        "Remote attempt staging is not ready for restart recovery",
        "Colab runtime is no longer assigned",
        "Colab SSH ControlMaster failed to establish",
        "The selected Colab runtime is absent from the owned-runtime inventory",
        "Execution target is not active and ready",
    ],
)
async def test_reconcile_remote_job_applies_backoff_for_absent_and_staging_errors(monkeypatch, tmp_path: Path, err_msg: str):
    bms_path = tmp_path / "bms.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{bms_path}")
    sf = sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        async with sf() as s:
            s.add(db.Job(id="job-backoff-1", name="t", params={}, status="running", queue_status="running", model_id="protenix", mode="predict", execution_target_id="colab:dead", remote_state="running"))
            await s.commit()

        async def _boom(session, job):
            raise RuntimeError(err_msg)

        import services.remote_execution.executor as ex_mod
        monkeypatch.setattr(ex_mod, "reconcile_remote_job", _boom)
        orch = GPUOrchestrator(sf, lambda: [], lambda **kw: asyncio.sleep(0))
        t0 = time.monotonic()
        await orch._reconcile_remote_job("job-backoff-1")
        retry_at = orch._remote_reconcile_backoff.get("job-backoff-1", 0.0)
        assert retry_at >= t0 + 50.0
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_run_inventory_refresh_respects_invalidate_false(monkeypatch):
    from services.remote_execution import targets as targets_mod
    calls = []
    async def _fake_inv(session):
        calls.append("inv")
    async def _fake_ref(session):
        calls.append("ref")
    class _DummySession:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
    monkeypatch.setattr(targets_mod, "invalidate_vast_inventory", _fake_inv)
    monkeypatch.setattr(targets_mod, "refresh_vast_targets", _fake_ref)
    stop = asyncio.Event()
    async def _stop_immediately(_sec):
        stop.set()
    await targets_mod.run_vast_inventory_refresh(lambda: _DummySession(), stop, wait=_stop_immediately, invalidate=False)
    assert calls == ["ref"]


@pytest.mark.asyncio
async def test_refresh_colab_targets_skips_redundant_teardown_when_already_inactive_absent(monkeypatch, tmp_path: Path):
    from services.remote_execution import targets as targets_mod, colab_proxy_bridge
    colab_client = targets_mod.colab_client
    bms_path = tmp_path / "bms.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{bms_path}")
    sf = sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        async with sf() as s:
            s.add(db.ExecutionTarget(
                id="colab:gpu-g4-dead", provider="colab", provider_instance_id="gpu-g4-dead",
                name="dead", state="inactive", active=False,
                last_error="Absent from complete owned Colab inventory",
                leased_job_id="job-still-claimed",
                provider_metadata={"inventory": {"status": "complete", "present": False, "running": False, "checked_at": "2026-12-10T00:00:00"}},
                capabilities={},
            ))
            await s.commit()

        closed = []
        removed = []
        async def _close(ep): closed.append(ep)
        monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", _close)
        monkeypatch.setattr(colab_client, "remove_proxy_credentials", lambda ep: removed.append(ep))
        class _FakeProvider:
            async def list_owned_instances(self):
                return SimpleNamespace(available=True, instances=[])
        monkeypatch.setattr(targets_mod, "get_provider", lambda name: _FakeProvider())
        async with sf() as s:
            await targets_mod._refresh_colab_targets(s)
        assert closed == []
        assert removed == []
    finally:
        await eng.dispose()
