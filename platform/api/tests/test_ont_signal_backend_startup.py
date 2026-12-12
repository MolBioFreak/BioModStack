"""Offline startup tests: no container, service, remote worker or network launch."""
from __future__ import annotations

import json

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, OntSignalCalibrationJob
from services import ont_signal_worker as workers


@pytest_asyncio.fixture
async def store(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'startup.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def seed_jobs(factory):
    # Persistence-only fixtures, not approved scientific input. No handler runs.
    async with factory() as session:
        for state in ("requested", "running", "ready", "failed", "cancelled"):
            session.add(OntSignalCalibrationJob(
                id=state, run_id="run", observed_generation=1,
                raw_representation_id="raw", move_source_id="moves", sample_count=1,
                request_fingerprint=state, state=state,
                attempt=1 if state == "running" else 0,
                claim_token="persisted-owner" if state == "running" else None,
                lease_expires_at=datetime.utcnow() - timedelta(hours=1) if state == "running" else None,
                stage_receipts={"existing": state},
            ))
        await session.commit()


async def snapshot(factory):
    async with factory() as session:
        return [dict(row) for row in (await session.execute(
            select(OntSignalCalibrationJob.__table__).order_by(OntSignalCalibrationJob.id)
        )).mappings()]


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", ["docker", "podman"])
@pytest.mark.parametrize("persisted", [False, True], ids=["empty-db", "persisted-jobs"])
async def test_absent_backend_leaves_recovery_and_dispatch_blocked(store, monkeypatch, caplog, runtime, persisted):
    monkeypatch.delenv("BMS_ONT_CONTAINER_RUNTIME", raising=False)
    monkeypatch.setenv("BMS_CONTAINER_RUNTIME", runtime)
    if persisted:
        await seed_jobs(store)
    before = await snapshot(store)
    spawn = AsyncMock(side_effect=FileNotFoundError(2, "No such file or directory", runtime))
    monkeypatch.setattr(workers.asyncio, "create_subprocess_exec", spawn)
    worker = workers.OntSignalWorker(store, store)
    recover = AsyncMock(side_effect=AssertionError("must not reclaim leases"))
    claim = AsyncMock(side_effect=AssertionError("must not claim scientific work"))
    monkeypatch.setattr(worker, "_recover_expired", recover)
    monkeypatch.setattr(worker, "_claim", claim)
    for _ in range(2):
        assert await worker.start() is False
        await asyncio.sleep(0)
        assert worker._task is None
        assert worker._stop.is_set()
        assert await snapshot(store) == before
    await worker.stop()
    recover.assert_not_awaited()
    claim.assert_not_awaited()
    assert spawn.await_count == 2
    assert spawn.call_args.args[:3] == (runtime, "ps", "-aq")
    assert "recovery and dispatch withheld" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [PermissionError("denied"), OSError("I/O error"), RuntimeError("unexpected")])
async def test_backend_spawn_errors_other_than_absence_propagate(monkeypatch, failure):
    monkeypatch.delenv("BMS_ONT_CONTAINER_RUNTIME", raising=False)
    monkeypatch.setenv("BMS_CONTAINER_RUNTIME", "docker")
    monkeypatch.setattr(workers.asyncio, "create_subprocess_exec", AsyncMock(side_effect=failure))
    worker = workers.OntSignalWorker(None, None)
    with pytest.raises(type(failure), match=str(failure)):
        await worker.start()
    assert worker._task is None


@pytest.mark.asyncio
async def test_discovery_failure_is_not_backend_absence(monkeypatch):
    monkeypatch.delenv("BMS_ONT_CONTAINER_RUNTIME", raising=False)
    monkeypatch.setenv("BMS_CONTAINER_RUNTIME", "docker")
    process = AsyncMock()
    process.communicate.return_value = (b"", b"daemon unavailable or access denied")
    process.returncode = 1
    monkeypatch.setattr(workers.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    worker = workers.OntSignalWorker(None, None)
    with pytest.raises(workers.ContainerCleanupError, match="daemon unavailable"):
        await worker.start()
    assert worker._task is None


@pytest.mark.asyncio
async def test_restart_requires_container_recovery_before_lease_recovery_and_dispatch(monkeypatch):
    monkeypatch.delenv("BMS_ONT_CONTAINER_RUNTIME", raising=False)
    monkeypatch.setenv("BMS_CONTAINER_RUNTIME", "docker")
    spawn = AsyncMock(side_effect=FileNotFoundError(2, "missing", "docker"))
    monkeypatch.setattr(workers.asyncio, "create_subprocess_exec", spawn)
    worker = workers.OntSignalWorker(None, None)
    assert await worker.start() is False
    events = []
    process = AsyncMock()
    process.returncode = 0

    async def discover():
        events.append("discover")
        return b"stale-owned-container\n", b""

    async def cleanup():
        assert worker._active_container == ("docker", "stale-owned-container")
        events.append("cleanup")
        worker._active_container = None

    async def recover():
        events.append("leases")

    async def run():
        events.append("dispatch")
        await worker._stop.wait()

    process.communicate.side_effect = discover
    spawn.side_effect = None
    spawn.return_value = process
    monkeypatch.setattr(worker, "_remove_active_container", cleanup)
    monkeypatch.setattr(worker, "_recover_expired", recover)
    monkeypatch.setattr(worker, "_run", run)
    assert await worker.start() is True
    await asyncio.sleep(0)
    assert events == ["discover", "cleanup", "leases", "dispatch"]
    assert await worker.start() is True
    assert events == ["discover", "cleanup", "leases", "dispatch"]
    # Restore harmless shutdown behavior after the owned-container assertion.
    monkeypatch.setattr(worker, "_remove_active_container", AsyncMock())
    await worker.stop()


@pytest.mark.asyncio
async def test_missing_file_during_lease_recovery_is_not_swallowed(monkeypatch):
    worker = workers.OntSignalWorker(None, None)
    monkeypatch.setattr(worker, "_recover_stale_containers", AsyncMock())
    monkeypatch.setattr(worker, "_recover_expired", AsyncMock(side_effect=FileNotFoundError("database")))
    with pytest.raises(FileNotFoundError, match="database"):
        await worker.start()
    assert worker._task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("persisted", [False, True], ids=["empty-db", "persisted-jobs"])
async def test_api_lifespan_yields_with_absent_backend(store, monkeypatch, caplog, persisted):
    # Exercise the real lifespan and ONT startup against isolated SQLite. Other
    # workers/controllers are inert doubles: this is not a host service launch.
    import main
    from services.remote_execution import targets, preloading
    from services.remote_execution.telemetry import remote_telemetry

    if persisted:
        await seed_jobs(store)
    before = await snapshot(store)
    monkeypatch.setenv("BMS_CORE_RUNTIME_MODE", "1")
    monkeypatch.delenv("BMS_ONT_CONTAINER_RUNTIME", raising=False)
    monkeypatch.setenv("BMS_CONTAINER_RUNTIME", "docker")
    from services import ont_local_images
    def absent(env_name: str, runtime: str) -> tuple[str, str]:
        raise RuntimeError("no local image")
    # No raw-signal image on this machine; a locally built Squigualiser image is present.
    monkeypatch.setattr(ont_local_images, "local_image_identity", absent)
    monkeypatch.setattr(
        workers, "local_image_identity", lambda env_name, runtime: ("sha256:" + "a" * 64, "a" * 64)
    )
    monkeypatch.setattr(workers.asyncio, "create_subprocess_exec", AsyncMock(side_effect=FileNotFoundError(2, "missing", "docker")))
    import molbio_ngs_database
    for name in ("init_db", "init_experiment_db", "init_molbio_db"):
        monkeypatch.setattr(main, name, AsyncMock())
    monkeypatch.setattr(molbio_ngs_database, "init_molbio_ngs_db", AsyncMock())
    for name in ("async_session", "experiment_session_factory"):
        monkeypatch.setattr(main, name, store)
    monkeypatch.setattr(molbio_ngs_database, "molbio_ngs_session_factory", store)

    class IdleWorker:
        def __init__(self, *args, **kwargs):
            pass
        async def start(self):
            pass
        async def stop(self):
            pass
        async def recover(self):
            pass
        async def close(self):
            pass

    monkeypatch.setattr(targets, "AttachmentController", IdleWorker)
    monkeypatch.setattr(preloading, "PreloadController", IdleWorker)
    monkeypatch.setattr(targets, "invalidate_vast_inventory", AsyncMock())
    monkeypatch.setattr(targets, "run_vast_inventory_refresh", AsyncMock())
    monkeypatch.setattr(remote_telemetry, "run", AsyncMock())
    async with main.lifespan(main.app):
        assert main._ont_signal_worker is not None
        assert main._ont_signal_worker._task is None
        assert main._ont_signal_worker._stop.is_set()
        assert await snapshot(store) == before
    assert await snapshot(store) == before
    assert "backend unavailable: worker blocked" in caplog.text
    assert "governed ONT signal-workbench worker started" not in caplog.text


@pytest.mark.asyncio
async def test_remove_active_container_ignores_missing_container_but_fails_closed_on_daemon_error(
    monkeypatch,
):
    worker = workers.OntSignalWorker(None, None)
    worker._active_container = ("docker", "bms-ont-signal-view-abc")
    missing = AsyncMock()
    missing.returncode = 1
    missing.communicate.return_value = (b"", b"Error response from daemon: No such container: bms-ont-signal-view-abc")
    monkeypatch.setattr(workers.asyncio, "create_subprocess_exec", AsyncMock(return_value=missing))
    await worker._remove_active_container()
    assert worker._active_container is None
    assert not worker._stop.is_set()

    worker._active_container = ("docker", "bms-ont-signal-view-def")
    denied = AsyncMock()
    denied.returncode = 1
    denied.communicate.return_value = (b"", b"permission denied while connecting to docker daemon")
    monkeypatch.setattr(workers.asyncio, "create_subprocess_exec", AsyncMock(return_value=denied))
    with pytest.raises(workers.ContainerCleanupError, match="permission denied"):
        await worker._remove_active_container()
    assert worker._stop.is_set()


@pytest.mark.asyncio
async def test_execute_launch_error_does_not_halt_worker_or_remove_uncreated_container(
    store, tmp_path, monkeypatch
):
    async with store() as session:
        session.add(OntSignalCalibrationJob(
            id="cal-launch-err", run_id="run", observed_generation=1,
            raw_representation_id="raw", move_source_id="moves", sample_count=1,
            request_fingerprint="fp-launch-err", state="running", attempt=1,
            claim_token="claim-1", lease_expires_at=datetime.utcnow() + timedelta(minutes=5),
            stage_receipts={},
        ))
        await session.commit()
    calls = []

    async def failing_spawn(*args, **kwargs):
        calls.append(args)
        raise OSError("simulated spawn failure")

    monkeypatch.setattr(workers.asyncio, "create_subprocess_exec", failing_spawn)
    worker = workers.OntSignalWorker(store, store)
    with workers.MountedParentSet() as parents:
        with pytest.raises(OSError, match="simulated spawn failure"):
            await worker._execute(
                ["docker", "run", "--network", "none", "img", "python3", "/opt/bms/ont_signal_runtime.py"],
                "calibration",
                "cal-launch-err",
                "claim-1",
                tmp_path,
                parents=parents,
            )
    # Only the failed `docker run` was attempted; no bogus `docker rm -f` was spawned and worker stays alive.
    assert len(calls) == 1
    assert calls[0][:2] == ("docker", "run")
    assert worker._active_container is None
    assert not worker._stop.is_set()
