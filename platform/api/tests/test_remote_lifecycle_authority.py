"""Regression probes for lease, poll isolation, and live preparation authority."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
import pytest_asyncio
from database import Job, ExecutionTarget
from services.remote_execution import executor as ex
from _remote_fixtures import store, receipt


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', [False, True])
@pytest.mark.parametrize('shared', [False, True])
async def test_lost_lease_must_fence_observation_and_terminal(store, monkeypatch, terminal, shared):
    async with store() as s:
        job = await s.get(Job, 'job')
        job.remote_state = 'old_state'
        if shared:
            (await s.get(ExecutionTarget, 'target')).leased_job_id = 'legacy-sibling'
            job.provenance = dict(job.provenance or {}, remote_execution_assignment=dict(
                policy='vram_packing', lease_id='claim', root_job_id='job', execution_target_id='target'))
        await s.commit()
    async def remote_status(*_):
        async with store() as other:
            if shared:
                current = await other.get(Job, 'job')
                current.provenance = dict(current.provenance, remote_execution_assignment=dict(
                    current.provenance['remote_execution_assignment'], lease_id='successor-claim'))
            else:
                (await other.get(ExecutionTarget, 'target')).leased_job_id = 'successor-job'
            await other.commit()
        return receipt('failed' if terminal else 'running')
    monkeypatch.setattr(ex, 'remote_status', remote_status)
    async with store() as s:
        assert not await ex.reconcile_remote_job(s, await s.get(Job, 'job'))
    async with store() as s:
        job = await s.get(Job, 'job')
        assert (job.status, job.remote_state) == ('running', 'old_state')
        assert (await s.get(ExecutionTarget, 'target')).leased_job_id == ('legacy-sibling' if shared else 'successor-job')


@pytest.mark.asyncio
@pytest.mark.parametrize('fails', [False, True])
async def test_finalizer_lost_lease_after_ingester_commit(store, fails):
    from services.result_state_integrity import finalize_successful_job
    async with store() as s:
        (await s.get(Job, 'job')).model_id = 'custom_file_workflow'
        await s.commit()
    async def ingest(_id, _root, s, **_):
        await s.commit()
        async with store() as other:
            (await other.get(ExecutionTarget, 'target')).leased_job_id = 'successor-job'
            await other.commit()
        if fails:
            raise ValueError('ingestion failed after commit')
        return 0
    async with store() as s:
        result = await finalize_successful_job(await s.get(Job, 'job'), '/unused', s, ingest_fn=ingest)
    assert not result.completed
    async with store() as s:
        assert (await s.get(Job, 'job')).status == 'running'
        assert (await s.get(ExecutionTarget, 'target')).leased_job_id == 'successor-job'


@pytest.mark.asyncio
@pytest.mark.parametrize('first_errors', [False, True])
async def test_production_poller_reconciles_two_remote_jobs_and_local(store, monkeypatch, first_errors):
    from services import gpu_orchestrator as go
    async with store() as s:
        s.add(Job(id='job2', name='job2', model_id='boltz2', mode='predict', params={}, status='running', queue_status='running', execution_target_id='target2', nextflow_run_id='remote:attempt2', remote_attempt_id='attempt2', remote_state='running'))
        s.add(ExecutionTarget(id='target2', provider='vast', provider_instance_id='2', leased_job_id='job2', lease_acquired_at=datetime.utcnow()))
        s.add(Job(id='local', name='local', model_id='custom_file_workflow', mode='predict', params={}, status='running', queue_status='running'))
        await s.commit()
    seen, local_seen = [], []
    async def remote_status(s, job):
        job_id, attempt = job.id, job.remote_attempt_id
        seen.append(job_id)
        if first_errors and job_id == 'job':
            await s.rollback()
            raise ValueError('first job lost transaction')
        return receipt('running', job_id=job_id, attempt_id=attempt)
    def history(ids):
        local_seen.extend(ids)
        return {}
    monkeypatch.setattr(ex, 'remote_status', remote_status)
    monkeypatch.setattr(go, '_read_nextflow_history_statuses', history)
    poller = go.GPUOrchestrator(store, lambda: [], lambda **kwargs: None)
    await poller.check_job_completions()
    await asyncio.gather(*poller._remote_reconciliation_tasks.values())
    await poller.stop()
    assert set(seen) == {'job', 'job2'}
    assert local_seen == ['local']


def test_controller_guard_is_cross_process_and_released_on_crash(tmp_path, monkeypatch):
    import multiprocessing
    monkeypatch.setattr(ex, 'get_data_root', lambda: tmp_path)
    ctx = multiprocessing.get_context('fork')
    parent, child = ctx.Pipe()
    def hold():
        with ex._controller_attempt_guard('job') as owned:
            child.send(owned)
            child.recv()
    process = ctx.Process(target=hold)
    process.start()
    try:
        assert parent.poll(5) and parent.recv() is True
        with ex._controller_attempt_guard('job') as owned:
            assert owned is False
        with ex._controller_attempt_guard('other-job') as owned:
            assert owned is True
        process.kill()
        process.join(5)
        assert not process.is_alive()
        with ex._controller_attempt_guard('job') as owned:
            assert owned is True
    finally:
        if process.is_alive():
            process.kill()
            process.join(5)
        parent.close()
        child.close()


@pytest_asyncio.fixture
async def isolated_db(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from database import MdRun

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/lifecycle_extra.db")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: ExecutionTarget.__table__.create(c))
        await conn.run_sync(lambda c: Job.__table__.create(c))
        await conn.run_sync(lambda c: MdRun.__table__.create(c))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session, factory
    await engine.dispose()


def test_executor_preparation_expired_handles_aware_datetime():
    from datetime import timezone

    job = SimpleNamespace(
        provenance={},
        started_at=datetime.now(timezone.utc),
        created_at=datetime.now(timezone.utc),
    )
    assert ex._preparation_expired(job) is False


@pytest.mark.asyncio
async def test_executor_remote_status_accepts_expected_generation_for_md_resume(isolated_db, monkeypatch):
    import json
    from services.remote_execution import transport

    session, _ = isolated_db
    now = datetime.utcnow()
    session.add(
        ExecutionTarget(
            id="vast:1",
            provider="vast",
            provider_instance_id="1",
            state="ready",
            active=True,
            host="203.0.113.1",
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
    job = Job(
        id="job-md",
        name="job-md",
        model_id="molecular_dynamics",
        mode="simulate",
        params={},
        status="running",
        queue_status="running",
        execution_target_id="vast:1",
        remote_attempt_id="att-1",
        nextflow_run_id="remote:att-1",
        remote_state="md_resume_requested",
        provenance={"remote_execution_receipt": {"generation": 0, "boot_id": "boot-1"}},
    )
    session.add(job)
    await session.commit()

    payload = {
        "job_id": "job-md",
        "attempt_id": "att-1",
        "state": "running",
        "boot_id": "boot-1",
        "generation": 1,
        "continuation_lease_id": "lease-gen-1",
        "quiescent": False,
    }

    async def _fake_run_remote(*args, **kwargs):
        return transport.CommandResult(0, json.dumps(payload), "")

    monkeypatch.setattr(ex, "run_remote", _fake_run_remote)

    # Without expected_generation, generation 1 vs receipt generation 0 fails closed.
    with pytest.raises(ex.RemoteExecutionError, match="generation observation is stale"):
        await ex.remote_status(session, job, include_activity=False)

    # With expected_generation=1 and expected_continuation_lease_id, remote_status succeeds.
    observed = await ex.remote_status(
        session,
        job,
        include_activity=False,
        expected_generation=1,
        expected_continuation_lease_id="lease-gen-1",
    )
    assert observed.generation == 1
    assert observed.continuation_lease_id == "lease-gen-1"


@pytest.mark.asyncio
async def test_executor_cancelled_staging_releases_claim_on_staging_incomplete(isolated_db, monkeypatch):
    session, _ = isolated_db
    now = datetime.utcnow()
    target = ExecutionTarget(
        id="vast:2",
        provider="vast",
        provider_instance_id="2",
        state="ready",
        active=True,
        host="203.0.113.2",
        port=22,
        username="root",
        remote_root="/opt/biomodstack",
        provider_metadata={},
        capabilities={},
        pricing={},
        created_at=now,
        updated_at=now,
    )
    job = Job(
        id="job-stage-cancel",
        name="job-stage-cancel",
        model_id="boltz2",
        mode="monomer",
        params={"pinned_gpus": [0]},
        status="cancelled",
        queue_status="cancelled",
        execution_target_id="vast:2",
        remote_attempt_id="att-2",
        nextflow_run_id="remote:att-2",
        remote_state="staging",
        provenance={
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": "lease-2",
                "execution_target_id": "vast:2",
                "root_job_id": "job-stage-cancel",
                "gpu_indices": [0],
                "released_at": None,
            }
        },
    )
    session.add(target)
    session.add(job)
    await session.commit()

    async def _incomplete(*args, **kwargs):
        raise ex.RemoteStagingIncomplete("never prepared")

    async def _quiescent(*args, **kwargs):
        return True

    monkeypatch.setattr(ex, "remote_status", _incomplete)
    monkeypatch.setattr(ex, "cancel_local_result_transfer", _quiescent)

    changed = await ex._reconcile_remote_job_owned(session, job)
    assert changed is True
    await session.refresh(job)
    assert job.remote_state == "cancelled"
    assert job.provenance["remote_execution_assignment"]["released_at"] is not None


@pytest.mark.asyncio
async def test_retry_job_blocks_remote_claim_or_returning_diagnostics(isolated_db):
    from fastapi import HTTPException
    from services import job_control

    session, _ = isolated_db
    now = datetime.utcnow()
    target = ExecutionTarget(
        id="vast:3",
        provider="vast",
        provider_instance_id="3",
        state="ready",
        active=True,
        host="203.0.113.3",
        port=22,
        username="root",
        remote_root="/opt/biomodstack",
        provider_metadata={},
        capabilities={},
        pricing={},
        created_at=now,
        updated_at=now,
    )
    job = Job(
        id="job-retry-remote",
        name="job-retry-remote",
        model_id="boltz2",
        mode="monomer",
        params={},
        status="failed",
        queue_status="failed",
        retry_count=0,
        max_retries=3,
        execution_target_id="vast:3",
        remote_attempt_id="att-3",
        nextflow_run_id="remote:att-3",
        remote_state="failed",
        provenance={
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": "lease-3",
                "execution_target_id": "vast:3",
                "root_job_id": "job-retry-remote",
                "released_at": None,
            }
        },
    )
    session.add(target)
    session.add(job)
    await session.commit()

    # Active GPU claim blocks retry with 409.
    with pytest.raises(HTTPException) as exc1:
        await job_control.retry_job("job-retry-remote", session)
    assert exc1.value.status_code == 409

    # Release claim, set diagnostic pull returning -> still blocked with 409.
    job.provenance = {
        "remote_execution_assignment": {
            "policy": "vram_packing",
            "lease_id": "lease-3",
            "execution_target_id": "vast:3",
            "root_job_id": "job-retry-remote",
            "released_at": "2026-11-28T00:00:00Z",
        },
        "remote_diagnostics": {"state": "returning"},
    }
    await session.commit()
    with pytest.raises(HTTPException) as exc2:
        await job_control.retry_job("job-retry-remote", session)
    assert exc2.value.status_code == 409

    # Finish diagnostic pull -> retry succeeds cleanly.
    job.provenance = {**job.provenance, "remote_diagnostics": {"state": "returned"}}
    await session.commit()
    retried = await job_control.retry_job("job-retry-remote", session)
    assert retried.status == "queued"
    assert retried.remote_attempt_id is None
    assert retried.remote_state == "queued"
