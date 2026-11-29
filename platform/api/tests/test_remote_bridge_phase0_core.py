"""Phase 0 core regression tests for telemetry, inventory, targets, orchestrator, and worker stop."""
import asyncio
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import ExecutionTarget, Job
from services import gpu_orchestrator
from services.remote_execution import targets, telemetry, telemetry_probe, vast
from services.remote_execution.contracts import ExecutionTargetInventoryResponse
from worker import WorkerRuntime


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/phase0.db")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: ExecutionTarget.__table__.create(c))
        await conn.run_sync(lambda c: Job.__table__.create(c))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session, factory
    await engine.dispose()


def _mock_inventory(monkeypatch, instances=(), *, available=True, configured=True):
    payload = ExecutionTargetInventoryResponse(
        provider="vast",
        available=available,
        credential_configured=configured,
        message="fixture",
        instances=list(instances),
    )

    async def _list():
        return payload

    monkeypatch.setattr(targets, "list_owned_instances", _list)


def test_telemetry_snapshot_path_uses_get_data_root(monkeypatch, tmp_path):
    import paths

    monkeypatch.setattr(paths, "get_data_root", lambda: tmp_path)
    store = telemetry.RemoteTelemetry(persist=True)
    path = store._snapshot_path()
    assert path == tmp_path / "remote_telemetry_state.json"
    target = ExecutionTarget(
        id="vast:42",
        provider="vast",
        provider_instance_id="42",
        active=True,
        state="ready",
        host="203.0.113.42",
        port=22,
        username="root",
        remote_root="/opt/biomodstack",
        host_key_sha256="a" * 64,
        provider_metadata={},
        capabilities={},
        pricing={},
    )
    store.entries[telemetry.identity(target)] = {
        "history": [(1, 100.0, {"available": True, "gpus": []})],
        "failures": 0,
        "due": 0.0,
        "raw": None,
        "error": None,
    }
    store._write_snapshot()
    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert telemetry.RemoteTelemetry._key_str(telemetry.identity(target)) in data["entries"]


def test_telemetry_probe_subtracts_cgroup_v2_inactive_file(tmp_path):
    source = Path(telemetry_probe.__file__).read_text(encoding="utf-8")
    assert "inactive_file" in source
    assert "total_inactive_file" in source
    proc = subprocess.run(
        [sys.executable, "-", str(tmp_path)],
        input=source,
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    payload = json.loads(proc.stdout)
    assert "worker_time" in payload
    assert "ram" in payload
    assert "disk" in payload
    assert payload["disk"]["free_bytes"] is not None


@pytest.mark.asyncio
async def test_list_targets_cold_empty_inventory_fails_closed(db_session, tmp_path, monkeypatch):
    session, _ = db_session
    monkeypatch.setenv("BMS_DATA_ROOT", str(tmp_path / "isolated_data"))
    monkeypatch.delenv("VAST_API_KEY", raising=False)
    targets._empty_inventory_checked_at = None
    targets._colab_empty_inventory_checked_at = None
    _mock_inventory(monkeypatch, instances=(), available=False, configured=False)
    with pytest.raises(targets.ExecutionTargetError, match="unknown or expired"):
        await targets.list_targets(session)


@pytest.mark.asyncio
async def test_empty_inventory_freshness_persists_across_processes(db_session, monkeypatch):
    session, _ = db_session
    monkeypatch.setenv("VAST_API_KEY", "test-key")
    _mock_inventory(monkeypatch, instances=(), available=True, configured=True)
    await targets.refresh_vast_targets(session)
    assert targets._empty_inventory_checked_at is not None
    # Simulate another process (empty in-memory global) reading shared DB-scoped file
    targets._empty_inventory_checked_at = None
    assert targets._read_empty_inventory_checked_at(session) is not None
    assert await targets.list_targets(session) == []


@pytest.mark.asyncio
async def test_refresh_preserves_metadata_keys_and_clears_active_when_host_disappears(db_session, monkeypatch):
    session, _ = db_session
    now = datetime.utcnow()
    session.add(
        ExecutionTarget(
            id="vast:100",
            provider="vast",
            provider_instance_id="100",
            state="ready",
            active=True,
            host="203.0.113.10",
            port=22,
            username="root",
            remote_root="/opt/biomodstack",
            provider_metadata={
                "setup": {"phase": "ready", "started_at": "2026-11-28T00:00:00"},
                "attachment": {"telemetry": True},
                "preload": {"status": "idle"},
                "partition": {"reserved_vram_mb": 2048},
                "dismissed_from_list": True,
            },
            capabilities={"readiness": {"ok": True}, "custom_cap": 1},
            pricing={},
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()

    inst = vast._normalize({"id": 100, "actual_status": "running", "ssh_host": "203.0.113.10", "ssh_port": 22})
    _mock_inventory(monkeypatch, instances=[inst])
    await targets.refresh_vast_targets(session)

    row = await session.get(ExecutionTarget, "vast:100")
    await session.refresh(row)
    assert row.active is True
    assert row.provider_metadata["setup"]["phase"] == "ready"
    assert row.provider_metadata["attachment"]["telemetry"] is True
    assert row.provider_metadata["preload"]["status"] == "idle"
    assert row.provider_metadata["partition"]["reserved_vram_mb"] == 2048
    assert "dismissed_from_list" not in row.provider_metadata
    assert row.capabilities["readiness"]["ok"] is True
    assert row.capabilities["custom_cap"] == 1

    # Host disappears from Vast payload while instance is still listed
    inst_no_host = vast._normalize({"id": 100, "actual_status": "running"})
    _mock_inventory(monkeypatch, instances=[inst_no_host])
    await targets.refresh_vast_targets(session)
    await session.refresh(row)
    assert row.active is False
    assert row.state == "unavailable"


@pytest.mark.asyncio
async def test_fail_setup_handles_none_started_at(db_session):
    session, _ = db_session
    now = datetime.utcnow()
    session.add(
        ExecutionTarget(
            id="vast:200",
            provider="vast",
            provider_instance_id="200",
            state="probing",
            active=False,
            provider_metadata={"setup": {"phase": "probing"}},
            capabilities={},
            pricing={},
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()
    await targets.fail_setup(session, "vast:200", None, "Recovered after restart")
    row = await session.get(ExecutionTarget, "vast:200")
    await session.refresh(row)
    assert row.state == "unavailable"
    assert row.provider_metadata["setup"]["phase"] == "failed"
    assert row.provider_metadata["setup"]["message"] == "Recovered after restart"


@pytest.mark.asyncio
async def test_deactivate_target_blocks_returning_and_unpulled_unless_forced(db_session):
    session, _ = db_session
    now = datetime.utcnow()
    session.add(
        ExecutionTarget(
            id="vast:300",
            provider="vast",
            provider_instance_id="300",
            state="ready",
            active=True,
            host="203.0.113.30",
            port=22,
            username="root",
            remote_root="/opt/biomodstack",
            provider_metadata={},
            capabilities={},
            pricing={},
            created_at=now,
            updated_at=now,
        )
    )
    session.add(
        Job(
            id="job-returning",
            name="job-returning",
            model_id="boltz2",
            mode="monomer",
            params={},
            status="completed",
            queue_status="completed",
            execution_target_id="vast:300",
            remote_state="returning",
            remote_attempt_id="att-1",
            provenance={},
        )
    )
    await session.commit()

    # Returning pull cannot be detached even with force=True
    with pytest.raises(targets.ExecutionTargetError, match="active result pull"):
        await targets.deactivate_target(session, "vast:300", force=True)

    # Transition job to results_available (unpulled)
    await session.execute(
        update(Job).where(Job.id == "job-returning").values(remote_state="results_available")
    )
    await session.commit()

    # Default force=False blocks detach
    with pytest.raises(targets.ExecutionTargetError, match="unpulled remote results"):
        await targets.deactivate_target(session, "vast:300")

    # Explicit force=True succeeds
    row = await targets.deactivate_target(session, "vast:300", force=True)
    assert row.active is False
    assert row.state == "inactive"


@pytest.mark.asyncio
async def test_gpu_orchestrator_naive_utc_and_nanopore_remote_vram(db_session, monkeypatch):
    session, _ = db_session
    aware = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    naive = gpu_orchestrator._naive_utc(aware)
    assert naive.tzinfo is None
    assert (datetime(2026, 11, 28, 12, 0, 10) - naive).total_seconds() == 10.0

    monkeypatch.setattr(
        gpu_orchestrator,
        "read_scheduler_config",
        lambda: {
            "global": {
                "target_vram_fill": 0.90,
                "vram_safety_margin_mb": 1024,
                "nanopore_vram_fraction": 0.75,
            },
            "overrides": {},
        },
    )
    now = datetime.utcnow()
    target = ExecutionTarget(
        id="vast:400",
        provider="vast",
        provider_instance_id="400",
        state="ready",
        active=True,
        host="203.0.113.40",
        port=22,
        username="root",
        remote_root="/opt/biomodstack",
        host_key_sha256="b" * 64,
        provider_metadata={
            "inventory": {
                "status": "complete",
                "present": True,
                "running": True,
                "checked_at": now.isoformat(),
            }
        },
        capabilities={"readiness": {"ok": True}, "gpu_count": 1},
        pricing={},
        created_at=now,
        updated_at=now,
    )
    job = Job(
        id="job-ont",
        name="job-ont",
        model_id="nanopore",
        mode="default",
        params={"gpu_count": 1},
        status="queued",
        queue_status="queued",
        execution_target_id="vast:400",
    )
    session.add(target)
    session.add(job)
    await session.commit()

    telemetry_sample = {
        "available": True,
        "gpus": [{"index": 0, "uuid": "GPU-0", "memory_total_mb": 80000, "memory_used_mb": 500}],
        "ram": {"limit_bytes": 64 * 1024**3, "used_bytes": 4 * 1024**3},
    }
    assignment = await gpu_orchestrator._reserve_remote_capacity(
        session,
        job,
        target,
        vram_estimate_mb=12000,
        gpu_ids=[0],
        admission_snapshot={"telemetry": telemetry_sample},
    )
    assert assignment is not None
    # 75% of 80000 MB = 60000 MB (NOT 12000 MB floor)
    assert assignment["admission_snapshot"]["required_per_gpu_mb"] == 60000


@pytest.mark.asyncio
async def test_worker_runtime_stop_cancels_executor_and_nextflow_tasks(monkeypatch):
    from services import nextflow as nextflow_mod
    from services.remote_execution import executor as executor_mod

    cancelled = []

    async def _sleeper(tag):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(tag)
            raise

    t_return = asyncio.create_task(_sleeper("return"))
    t_launch = asyncio.create_task(_sleeper("launch"))
    executor_mod._result_return_tasks.add(t_return)
    nextflow_mod._detached_launch_tasks.add(t_launch)
    await asyncio.sleep(0)

    runtime = WorkerRuntime()

    try:
        await runtime.stop()
    finally:
        executor_mod._result_return_tasks.discard(t_return)
        nextflow_mod._detached_launch_tasks.discard(t_launch)

    assert t_return.cancelled() and t_launch.cancelled()
    assert sorted(cancelled) == ["launch", "return"]
