"""Actual scheduler/SQL claims, isolated SQLite; no provider or science calls."""
from datetime import datetime
import asyncio
import sqlite3
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import inspect, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, ExecutionTarget, Job
import services.gpu_orchestrator as scheduler
from migrations.enable_multiple_execution_targets import migrate


@pytest_asyncio.fixture
async def workers(tmp_path, monkeypatch):
    from services.remote_execution import targets
    async def telemetry(target):
        return dict(available=True, observed_at="fixture", gpus=[dict(index=i, uuid=f"GPU-{i}",
            memory_total_mb=100000, memory_used_mb=0, utilization=0) for i in range(4)])
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)
    path = tmp_path / 'workers.db'
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    # Reproduce the deployed old constraint; only the production migration
    # may remove it. Fleet cases must run, never skip or drop it in test SQL.
    with sqlite3.connect(path) as legacy:
        legacy.execute("CREATE UNIQUE INDEX uq_execution_targets_one_active ON execution_targets(active) WHERE active = 1")
    migrate(path)
    async with engine.begin() as connection:
        indexes = await connection.run_sync(lambda sync: inspect(sync).get_indexes("execution_targets"))
    assert not any(index["name"] == "uq_execution_targets_one_active" for index in indexes)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        for ordinal in (1, 2):
            target = f"vast:{ordinal}"
            session.add(ExecutionTarget(id=target, provider="vast", provider_instance_id=str(ordinal),
                active=True, state="ready", capabilities={"gpu_count": 4}, provider_metadata={"inventory": {
                    "status": "complete", "present": True, "running": True,
                    "checked_at": datetime.utcnow().isoformat()}}))
            session.add(Job(id=f"job-{ordinal}", name=f"job-{ordinal}", params={},
                status="queued", queue_status="queued", paused=False, priority=3-ordinal,
                model_id="cpu-only", mode="run", vram_estimate_mb=0,
                execution_target_id=target, output_dir=str(tmp_path / f"output-{ordinal}")))
        await session.commit()
    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_slow_target_control_does_not_block_other_target_or_release_terminal_lease(workers, monkeypatch):
    from services.remote_execution import executor
    blocked, second, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async with workers() as session:
        for i in (1, 2):
            target = await session.get(ExecutionTarget, f"vast:{i}")
            target.leased_job_id = f"job-{i}"
            job = await session.get(Job, f"job-{i}")
            job.status = job.queue_status = "failed"
        await session.commit()
    calls = []
    async def reconcile(session, job):
        calls.append(job.id)
        if job.id == "job-1":
            blocked.set()
            await release.wait()
        else:
            second.set()
    monkeypatch.setattr(executor, "reconcile_remote_job", reconcile)
    owner = scheduler.GPUOrchestrator(workers, lambda: [], lambda **kwargs: None)
    try:
        await owner.check_job_completions()
        await asyncio.wait_for(blocked.wait(), 2)
        await asyncio.wait_for(second.wait(), 2)
        await owner.check_job_completions()
        assert calls.count("job-1") == 1
        async with workers() as session:
            assert (await session.get(ExecutionTarget, "vast:1")).leased_job_id == "job-1"
    finally:
        release.set()
        await owner.stop()
    assert not owner._remote_reconciliation_tasks


@pytest.mark.asyncio
async def test_losing_cycle_cannot_overwrite_concurrent_owner_state(workers, monkeypatch):
    async with workers() as session:
        await session.execute(update(Job).where(Job.id == 'job-2').values(paused=True))
        await session.commit()
    original = scheduler._claim_remote_job
    raced = []
    async def competing_claim(session, job, **kwargs):
        async with workers() as writer:
            await writer.execute(update(Job).where(Job.id == job.id).values(
                status='cancelled', queue_status='cancelled', remote_state='cancelled',
                error_message='Cancelled by user'))
            await writer.commit()
        raced.append(job.id)
        return await original(session, job, **kwargs)
    monkeypatch.setattr(scheduler, '_claim_remote_job', competing_claim)
    monkeypatch.setattr(scheduler, 'read_scheduler_config', lambda: {'global': {'enabled': True}})
    launched = []
    async def launch(**kwargs):
        launched.append(kwargs['job_id'])
    await scheduler.GPUOrchestrator(workers, lambda: [], launch)._process_cycle()
    assert raced == ['job-1'] and launched == []
    async with workers() as verify:
        job = await verify.get(Job, 'job-1')
        assert job.remote_state == 'cancelled'
        assert job.queue_status == 'cancelled'
        assert job.error_message == 'Cancelled by user'


def test_remote_device_zero_is_not_local_device_zero():
    from types import SimpleNamespace
    remote = SimpleNamespace(id="remote", execution_target_id="vast:2", queue_status="running")
    # Remote rows must be removed before local PID/GPU attribution or model limits.
    assert scheduler.collect_live_vram_by_job([remote], []) == {}
    assert scheduler.build_queue_scheduler_diagnostics([remote], [remote], [object()], {}) == {}


@pytest.mark.asyncio
async def test_claim_preserves_physical_assignment_and_rejects_endpoint_drift(workers):
    async with workers() as session:
        job = await session.get(Job, "job-2")
        target = await session.get(ExecutionTarget, "vast:2")
        identity = {key: getattr(target, key) for key in
                    ("host", "port", "username", "remote_root", "host_key_sha256")}
        bad = {**identity, "host": "replacement"}
        assert await scheduler._claim_remote_job(session, job, gpu_id=3, gpu_ids=[3],
            vram_estimate_mb=100, admission_snapshot={"target_identity": bad}) is None
        sample = {"target_identity": identity, "devices": [{"gpu_index": 3, "gpu_uuid": "GPU-two"}]}
        assert await scheduler._claim_remote_job(session, job, gpu_id=3, gpu_ids=[3],
            vram_estimate_mb=100, admission_snapshot=sample) is not None
        assignment = job.provenance["remote_execution_assignment"]
        assert assignment["root_job_id"] == "job-2" and assignment["lease_id"]
        assert assignment["execution_target_id"] == "vast:2"
        assert assignment["gpu_indices"] == [3]
        assert assignment["admission_snapshot"]["devices"][0]["gpu_index"] == 3
        assert assignment["admission_snapshot"]["devices"][0]["gpu_uuid"] == "GPU-3"


@pytest.mark.asyncio
async def test_stale_worker_does_not_hide_ready_fleet_member(workers):
    from services.remote_execution import targets
    async with workers() as session:
        first = await session.get(ExecutionTarget, "vast:1")
        first.provider_metadata = {"inventory": {"status": "unknown", "present": True}}
        await session.commit()
        listed = {row.id: row for row in await targets.list_targets(session)}
        assert set(listed) == {"vast:1", "vast:2"}
        assert not listed["vast:1"].capabilities["scheduling"]["new_work_ready"]
        assert listed["vast:2"].capabilities["scheduling"]["new_work_ready"]
        with pytest.raises(targets.ExecutionTargetError):
            await targets.get_ready_target(session, "vast:1")
        assert (await targets.get_target(session, "vast:1")).id == "vast:1"


@pytest.mark.asyncio
@pytest.mark.parametrize("shortage", [None, "ram"])
async def test_compiled_resources_bind_to_selected_target_only(workers, monkeypatch, shortage):
    from services.remote_execution import targets
    sample = {"available": True, "observed_at": "fixture", "cpu": {"allocated_cores": 8},
              "ram": {"limit_bytes": 1000, "used_bytes": 950 if shortage == "ram" else 200},
              "disk": {"path": "/opt/biomodstack", "free_bytes": 500},
              "gpus": [{"index": 3, "uuid": "GPU-target-two"}]}
    async def telemetry(target):
        assert target.id == "vast:2"
        return sample
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)
    async with workers() as session:
        target = await session.get(ExecutionTarget, "vast:2")
        target.remote_root = "/opt/biomodstack"
        kwargs: dict[str, Any] = dict(required_cpus=4, required_memory_bytes=100, required_scratch_bytes=200, gpu_ids=[3])
        if shortage:
            with pytest.raises(targets.ExecutionTargetError):
                await targets.admit_target_resources(target, **kwargs)
        else:
            receipt = await targets.admit_target_resources(target, **kwargs)
            assert receipt["execution_target_id"] == "vast:2"
            assert receipt["devices"] == [{"gpu_index": 3, "gpu_uuid": "GPU-target-two"}]
            assert receipt["required"] == {"cpus": 4, "memory_bytes": 100, "scratch_bytes": 200}


@pytest.mark.asyncio
async def test_cycle_routes_independent_workers_without_idle_reservations(workers, monkeypatch):
    async with workers() as session:
        targets = [await session.get(ExecutionTarget, f"vast:{i}") for i in (1, 2)]
        assert all(target.leased_job_id is None for target in targets)
        # Retained results do not reserve idle worker capacity or cause a pull.
        session.add(Job(id="retained", name="retained", model_id="cpu-only", mode="run", params={}, status="awaiting_input",
            queue_status="awaiting_input", execution_target_id="vast:2",
            awaiting_stage="remote_results", remote_state="results_available"))
        await session.commit()
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: {"global": {"enabled": True}})
    launched = []
    async def launch(**kwargs):
        async with workers() as verify:
            job = await verify.get(Job, kwargs["job_id"])
            target = await verify.get(ExecutionTarget, job.execution_target_id)
            from services.remote_execution.claims import job_has_claim
            assert job_has_claim(target, job)
            assert job.queue_status == "preparing" and job.started_at is None
            assert "gpu_id" not in kwargs["params"]
            launched.append((job.id, target.id))
    await scheduler.GPUOrchestrator(workers, lambda: [], launch)._process_cycle()
    assert launched == [("job-1", "vast:1"), ("job-2", "vast:2")]
    async with workers() as verify:
        retained = await verify.get(Job, "retained")
        assert retained.remote_state == "results_available"


@pytest.mark.asyncio
async def test_same_target_concurrent_cpu_claims_share_and_leave_other_worker_idle(workers):
    async with workers() as session:
        await session.execute(update(Job).where(Job.id == "job-2").values(execution_target_id="vast:1"))
        await session.commit()
    async def claim(identifier):
        async with workers() as session:
            job = await session.get(Job, identifier)
            return await scheduler._claim_remote_job(session, job, gpu_id=None, vram_estimate_mb=0)
    results = await asyncio.gather(claim("job-1"), claim("job-2"))
    assert sum(result is not None for result in results) == 2
    async with workers() as session:
        assert (await session.get(ExecutionTarget, "vast:1")).leased_job_id is None
        for identifier in ("job-1", "job-2"):
            assert (await session.get(Job, identifier)).queue_status == "preparing"
        assert (await session.get(ExecutionTarget, "vast:2")).leased_job_id is None


async def gpu_competitors(workers, monkeypatch, *, count=3, capacity=24000, gpu_count=1, used=0):
    from services.remote_execution import targets
    async def telemetry(target):
        return dict(available=True, observed_at="inert", gpus=[dict(index=i, uuid=f"GPU-{i}",
            memory_total_mb=capacity, memory_used_mb=used, utilization=0) for i in range(gpu_count)])
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: {
        "global": {"enabled": True, "target_vram_fill": .75, "vram_safety_margin_mb": 0,
                   "busy_threshold": .01, "msa_preferred_gpu_ids": [7]},
        "overrides": {"0": {"disabled": True, "target_vram_fill": .01}},
        "workflow_pins": {"cpu-only": 7}, "batch_locks": {"batch": 7}})
    monkeypatch.setitem(scheduler.GPU_CAPABILITIES, 0, {"supports_heavy": False, "supports_protenix": False})
    async with workers() as s:
        target = await s.get(ExecutionTarget, "vast:1")
        target.capabilities = {"gpu_count": gpu_count}
        for ordinal in range(1, count + 1):
            job = await s.get(Job, f"job-{ordinal}")
            if job is None:
                job = Job(id=f"job-{ordinal}", name=f"job-{ordinal}", model_id="cpu-only", mode="run",
                          status="queued", queue_status="queued", paused=False, params={}, priority=0)
                s.add(job)
            job.execution_target_id = "vast:1"
            job.vram_estimate_mb = 8000
            job.pinned_gpu = 0
        await s.commit()


@pytest.mark.asyncio
async def test_same_gpu_fit_overflow_and_durable_reservations_across_cycles(workers, monkeypatch):
    from sqlalchemy import select
    from services.remote_execution.claims import outstanding_claim_clause, has_target_claims, target_idle_clause
    from services.remote_execution import executor
    await gpu_competitors(workers, monkeypatch)
    async with workers() as s:
        target = await s.get(ExecutionTarget, "vast:1")
        target.provider_metadata = {**target.provider_metadata, "preload": {
            "phase": "transferring", "operation_id": "independent-download"}}
        await s.commit()
    launched = []
    async def launch(**kwargs):
        launched.append(kwargs["job_id"])
    owner = scheduler.GPUOrchestrator(workers, lambda: [], launch)
    await owner._process_cycle()
    assert launched == ["job-1", "job-2"]
    await owner._process_cycle()
    assert launched == ["job-1", "job-2"]
    async with workers() as s:
        assert await has_target_claims(s, "vast:1")
        assert not (await s.execute(select(ExecutionTarget.id).where(
            ExecutionTarget.id == "vast:1", target_idle_clause()))).first()
        assert set((await s.execute(select(Job.id).where(outstanding_claim_clause()))).scalars()) == {"job-1", "job-2"}
        first = await s.get(Job, "job-1")
        sibling = await s.get(Job, "job-2")
        sibling_claim = dict(sibling.provenance)
        target = await s.get(ExecutionTarget, "vast:1")
        target.provider_metadata = {**target.provider_metadata, "job_progress": {
            "job-1": {"phase": "staging"}, "job-2": {"phase": "staging"}}}
        await s.commit()
        # Existing quiescent/prestart publication owner releases just this claim.
        assert await executor._publish_remote_transition(s, first,
            {"status": "failed", "queue_status": "failed"}, release_lease=True)
        assert first.provenance["remote_execution_assignment"]["released_at"]
        await s.refresh(sibling)
        await s.refresh(target)
        assert sibling.provenance == sibling_claim
        assert target.provider_metadata["job_progress"] == {"job-2": {"phase": "staging"}}
    await owner._process_cycle()
    assert launched == ["job-1", "job-2", "job-3"]
    async with workers() as s:
        target = await s.get(ExecutionTarget, "vast:1")
        assert target.provider_metadata["preload"] == {
            "phase": "transferring", "operation_id": "independent-download"}


@pytest.mark.asyncio
async def test_shared_claim_race_revalidates_budget_under_target_write(workers, monkeypatch):
    from sqlalchemy import select
    from services.remote_execution.claims import shared_claim_clause
    await gpu_competitors(workers, monkeypatch, count=4)
    loaded = asyncio.Event()
    readers = 0
    async def claim(identifier):
        nonlocal readers
        async with workers() as s:
            job = await s.get(Job, identifier)
            readers += 1
            if readers == 4:
                loaded.set()
            await loaded.wait()
            return await scheduler._claim_remote_job(s, job, gpu_id=0, gpu_ids=[0], vram_estimate_mb=8000)
    results = await asyncio.gather(*(claim(f"job-{i}") for i in range(1, 5)))
    assert sum(value is not None for value in results) == 2
    async with workers() as s:
        owners = (await s.execute(select(Job).where(shared_claim_clause()))).scalars().all()
        assert len(owners) == 2
        assert all(job.queue_status == "preparing" for job in owners)
        assert (await s.get(ExecutionTarget, "vast:1")).leased_job_id is None


@pytest.mark.asyncio
async def test_remote_requested_gpu_set_reserves_every_device(workers, monkeypatch):
    await gpu_competitors(workers, monkeypatch, gpu_count=2, capacity=16000)
    async with workers() as s:
        first = await s.get(Job, "job-1")
        assert await scheduler._claim_remote_job(s, first, gpu_id=0, gpu_ids=[0, 1], vram_estimate_mb=8000)
        assert first.provenance["remote_execution_assignment"]["gpu_indices"] == [0, 1]
        second = await s.get(Job, "job-2")
        for index in (0, 1):
            assert await scheduler._claim_remote_job(s, second, gpu_id=index, gpu_ids=[index], vram_estimate_mb=8000) is None


@pytest.mark.asyncio
async def test_aggregate_usage_is_not_attributed_to_each_shared_claim(workers, monkeypatch):
    await gpu_competitors(workers, monkeypatch, capacity=24000, used=4000)
    async with workers() as s:
        first = await s.get(Job, "job-1")
        second = await s.get(Job, "job-2")
        assert await scheduler._claim_remote_job(s, first, gpu_id=0, vram_estimate_mb=8000)
        # 18GB admissible - 4GB aggregate - 8GB claimed leaves only 6GB.
        assert await scheduler._claim_remote_job(s, second, gpu_id=0, vram_estimate_mb=8000) is None


@pytest.mark.asyncio
async def test_stale_shared_lease_cannot_publish_or_release_successor(workers, monkeypatch):
    from services.remote_execution import executor
    await gpu_competitors(workers, monkeypatch, count=2)
    async with workers() as stale:
        old = await stale.get(Job, "job-1")
        assert await scheduler._claim_remote_job(stale, old, gpu_id=0, vram_estimate_mb=8000)
        async with workers() as writer:
            current = await writer.get(Job, "job-1")
            current.provenance = {**current.provenance, "remote_execution_assignment": {
                **current.provenance["remote_execution_assignment"], "lease_id": "successor"}}
            await writer.commit()
        await executor._release_remote_target_lease(stale, old)
        await stale.commit()
        assert not await executor._publish_remote_transition(stale, old,
            {"status": "failed", "queue_status": "failed"}, release_lease=True)
    async with workers() as s:
        current = await s.get(Job, "job-1")
        assignment = current.provenance["remote_execution_assignment"]
        assert assignment["lease_id"] == "successor" and not assignment.get("released_at")
        assert current.queue_status == "preparing"


@pytest.mark.asyncio
@pytest.mark.parametrize('policy', ['busy', 'cap-index'])
async def test_target_qualified_policy_uses_same_target_claims(workers, monkeypatch, policy):
    from services.remote_execution import targets
    await gpu_competitors(workers, monkeypatch, capacity=48000)
    config = {'global': {'target_vram_fill': .75, 'vram_safety_margin_mb': 0,
                         'busy_threshold': .5, 'cooldown_ms': 0},
              'overrides': {'0': {'disabled': True, 'max_concurrent_jobs': 1}}}
    monkeypatch.setattr(scheduler, 'read_scheduler_config', lambda: config)
    async with workers() as s:
        first = await s.get(Job, 'job-1')
        second = await s.get(Job, 'job-2')
        assert await scheduler._claim_remote_job(s, first, gpu_id=0, vram_estimate_mb=8000)
        if policy == 'busy':
            async def telemetry(target):
                return dict(available=True, gpus=[dict(index=0, uuid='GPU-0', memory_total_mb=48000,
                    memory_used_mb=0, utilization=99,
                    power_draw_w=540.0 if target.id == 'vast:1' else 150.0, power_limit_w=600.0)])
            monkeypatch.setattr(targets, 'remote_target_telemetry', telemetry)
        else:
            config['overrides']['vast:1:gpu:0'] = {'max_concurrent_jobs': 1}
        assert await scheduler._claim_remote_job(s, second, gpu_id=0, vram_estimate_mb=8000) is None
        # An identically indexed/UUID fixture GPU on a different target is independent.
        other = await s.get(Job, 'job-3')
        other.execution_target_id = 'vast:2'
        await s.commit()
        assert await scheduler._claim_remote_job(s, other, gpu_id=0, vram_estimate_mb=8000)
        assert (await s.get(Job, 'job-1')).provenance['remote_execution_assignment']['lease_id']


@pytest.mark.asyncio
async def test_attributed_vram_credit_is_exact_attempt_only(workers, monkeypatch):
    from services.remote_execution import targets
    await gpu_competitors(workers, monkeypatch, capacity=48000)
    async with workers() as s:
        first = await s.get(Job, 'job-1')
        first.vram_estimate_mb = 16000
        await s.commit()
        assert await scheduler._claim_remote_job(s, first, gpu_id=0, vram_estimate_mb=16000)
        first.remote_attempt_id = 'attempt-one'
        first.provenance = {**first.provenance, 'remote_execution_receipt': {
            'boot_id': 'boot', 'generation': 2, 'continuation_lease_id': 'continuation'}}
        await s.commit()
        second = await s.get(Job, 'job-2')
        base_process = dict(job_id='job-1', attempt_id='attempt-one', execution_target_id='vast:1',
            boot_id='boot', generation=2, continuation_lease_id='continuation', gpu_uuid='GPU-0', memory_used_mb=16000)
        for mismatch in ('boot_id', 'staging', None):
            first.queue_status = 'preparing' if mismatch == 'staging' else 'running'
            await s.commit()
            process = dict(base_process)
            if mismatch == 'boot_id':
                process['boot_id'] = 'foreign'
            async def telemetry(target, _p=process):
                return dict(available=True, gpus=[dict(index=0, uuid='GPU-0', memory_total_mb=48000,
                    memory_used_mb=20000, utilization=0)], gpu_processes=[_p])
            monkeypatch.setattr(targets, 'remote_target_telemetry', telemetry)
            result = await scheduler._claim_remote_job(s, second, gpu_id=0, vram_estimate_mb=8000)
            assert (result is not None) == (mismatch is None), mismatch
            await s.refresh(first)
            assert first.provenance['remote_execution_assignment'].get('released_at') is None
