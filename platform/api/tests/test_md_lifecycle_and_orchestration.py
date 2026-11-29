"""Lean behavioral tests for MD state machine, reconcile, cancel/pause actuators, read model, and v3 remote bundling."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, Job, MdRun
from md_test_helpers import _request
from services.md import cancel_actuator, pause_actuator, read_model, reconcile, state
from services.remote_execution import bundle
from services.remote_execution.executor import RemoteExecutionError


async def _db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _seed_running_run(session, parent: Job, child: Job, *, phase: str = "replicas_running"):
    run = await state.create_md_run(session, job=parent, normalized_request=_request())
    run.phase = phase
    replica, segment = await state.create_replica_attempt(
        session,
        job_id=parent.id,
        replica_index=0,
        attempt=0,
        engine="gromacs",
        execution_plan_sha256="b" * 64,
        compatibility_key="c" * 64,
        child_job_id=child.id,
    )
    replica.state = "running"
    await session.flush()
    return run, replica, segment


@pytest.mark.asyncio
async def test_accept_checkpoint_allows_finite_negative_time_and_rejects_nan() -> None:
    engine, maker = await _db()
    try:
        async with maker() as session:
            parent = Job(id="p1", name="MD", status="running", model_id="molecular_dynamics", mode="simulate", params={})
            child = Job(id="c1", name="rep", status="running", model_id="molecular_dynamics", mode="replica", params={})
            session.add_all([parent, child])
            await session.flush()
            _run, _rep, seg = await _seed_running_run(session, parent, child)
            ck = await state.accept_checkpoint(
                session,
                segment_id=seg.id,
                logical_role="production_checkpoint",
                relative_path="replicas/replica_0/state.cpt",
                sha256="a" * 64,
                bytes_=128,
                step=10,
                time_ps=-5.0,
                compatibility_key="c" * 64,
            )
            assert ck.time_ps == pytest.approx(-5.0)
            with pytest.raises(state.MdStateError):
                await state.accept_checkpoint(
                    session,
                    segment_id=seg.id,
                    logical_role="production_checkpoint",
                    relative_path="replicas/replica_0/state2.cpt",
                    sha256="b" * 64,
                    bytes_=128,
                    step=10,
                    time_ps=float("nan"),
                    compatibility_key="c" * 64,
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cancel_is_idempotent_and_paused_parent_not_orphaned() -> None:
    engine, maker = await _db()
    try:
        async with maker() as session:
            parent = Job(
                id="p-cancel", name="MD", status="running", model_id="molecular_dynamics",
                mode="simulate", params={}, nextflow_run_id="nf-parent",
            )
            child = Job(
                id="c-cancel", name="rep", status="running", model_id="molecular_dynamics",
                mode="replica", params={}, nextflow_run_id="nf-child",
            )
            session.add_all([parent, child])
            await session.flush()
            run, _replica, _seg = await _seed_running_run(session, parent, child)
            ver = run.state_version
            await session.commit()

        cancelled_targets: list[str] = []

        async def fake_cancel(target: str) -> bool:
            cancelled_targets.append(target)
            return True

        async with maker() as session:
            r1 = await cancel_actuator.cancel_running_md_run(
                session, job_id="p-cancel", expected_version=ver, idempotency_key="k1", cancel_worker=fake_cancel
            )
            await session.commit()
            assert r1.phase == "cancelled"
            assert set(cancelled_targets) == {"nf-parent", "nf-child"}

        # Idempotent replay with same key succeeds without re-invoking worker
        async with maker() as session:
            r2 = await cancel_actuator.cancel_running_md_run(
                session, job_id="p-cancel", expected_version=ver, idempotency_key="k1", cancel_worker=fake_cancel
            )
            assert r2.phase == "cancelled"
            assert len(cancelled_targets) == 2

        # Paused parent must NOT be marked orphaned by reconcile
        async with maker() as session:
            p2 = Job(id="p-paused", name="MD", status="paused", model_id="molecular_dynamics", mode="simulate", params={})
            session.add(p2)
            await session.flush()
            run2 = await state.create_md_run(session, job=p2, normalized_request=_request())
            run2.phase = "paused"
            await session.commit()

        async with maker() as session:
            await reconcile.reconcile_md_state(session, owner_id="own", apply=True)
            await session.commit()
            refreshed = await session.get(MdRun, "p-paused")
            assert refreshed is not None and refreshed.phase == "paused"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_pause_translates_remote_execution_error_to_md_state_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, maker = await _db()
    try:
        async with maker() as session:
            parent = Job(
                id="p-pause", name="MD", status="running", model_id="molecular_dynamics",
                mode="simulate", params={}, output_dir=str(tmp_path), nextflow_run_id="nf-parent",
                execution_target_id="remote-1",
                provenance={"remote_execution_receipt": {"component_context_identity": "ctx-1"}},
            )
            child = Job(
                id="c-pause", name="rep", status="running", model_id="molecular_dynamics",
                mode="replica", params={}, output_dir=str(tmp_path),
                nextflow_run_id="nf-child", stage_work_dir=str(tmp_path),
            )
            session.add_all([parent, child])
            await session.flush()
            run, _replica, _seg = await _seed_running_run(session, parent, child)
            ver = run.state_version
            await session.commit()

        from services.remote_execution import executor as remote_executor

        async def broken_remote(*_a, **_kw):
            raise RemoteExecutionError("ssh lost")

        monkeypatch.setattr(remote_executor, "pause_md_production", broken_remote)

        async with maker() as session:
            with pytest.raises(state.MdStateError, match="ssh lost") as exc:
                await pause_actuator.pause_running_md_run(
                    session,
                    job_id="p-pause",
                    expected_version=ver,
                    idempotency_key="pause-1",
                    receipt_timeout_seconds=0.05,
                )
            assert exc.value.code == "MD_PAUSE_ACTUATION_FAILED"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_reconcile_v3_segment_bounds_and_read_model_defaults(tmp_path: Path) -> None:
    manifest_dir = tmp_path / "replicas" / "replica_0"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "manifest.json").write_text(
        json.dumps({
            "schema": "bms.md.run.v1",
            "job_id": "p-v3",
            "replica_index": 0,
            "final_stage": "production",
            "config": {"schema": "bms.md.job.v3", "stages": [{"name": "production", "mdp": {"dt": 0.002, "nsteps": 5000}}]},
            "stages": {"production": {"status": "completed", "step": 5000, "time_ps": 10.0}},
            "native_endpoints": {"production": {"step": 5000, "time_ps": 10.0}},
        })
    )
    step, time_ps = reconcile._completed_segment_bounds(
        SimpleNamespace(id="p-v3", output_dir=str(tmp_path), child_output_dir=None),
        SimpleNamespace(replica_index=0),
    )
    assert step == 5000 and time_ps == pytest.approx(10.0)

    req = {
        "schema": "bms.md.job.v3",
        "stages": [{"name": "prod", "mdp": {"dt": 0.002, "nsteps": 5000}}],
    }
    assert read_model._requested_time_ps(req) == pytest.approx(10.0)


def test_remote_bundle_rewrites_md_source_provenance_snapshots(tmp_path: Path) -> None:
    local_root = tmp_path / "inputs"
    local_root.mkdir()
    doc = {
        "snapshot": {"structure": str(local_root / "selected.pdb")},
        "original_snapshot": {"path": str(local_root / "orig.pdb")},
        "source_path": "/observational/only",
    }
    rewritten = json.loads(bundle._rewrite_md_source_provenance(json.dumps(doc), {str(local_root): "/worker/inputs"}))
    assert rewritten["snapshot"]["structure"] == "/worker/inputs/selected.pdb"
    assert rewritten["original_snapshot"]["path"] == "/worker/inputs/orig.pdb"
    assert rewritten["source_path"] == "/observational/only"
