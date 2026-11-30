"""Offline presence reconciliation: provider fixtures and isolated SQLite only.

Full managed-runtime activation needs native task witnesses, not version stubs.
Probe races stop before that boundary. Final publication races mock runtime
qualification explicitly; neither qualifies a native runtime.
"""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import ExecutionTarget, Job
from services.remote_execution import targets, vast
from services.remote_execution.contracts import ExecutionTargetInventoryResponse, ExecutionTargetActivateRequest


@pytest_asyncio.fixture
async def store(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/inventory.db")
    async with engine.begin() as connection:
        await connection.run_sync(lambda conn: ExecutionTarget.__table__.create(conn))
        await connection.run_sync(lambda conn: Job.__table__.create(conn))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        for identifier, state in [('49684651', 'ready'), ('49674511', 'discovered'), ('49604414', 'unavailable')]:
            session.add(ExecutionTarget(id=f'vast:{identifier}', provider='vast', provider_instance_id=identifier,
                state=state, active=state == 'ready', host='203.0.113.10', port=22, username='root',
                leased_job_id='attempt-owner' if state == 'ready' else None,
                capabilities={'readiness': {'ok': True}}, last_seen_at=datetime(2026, 9, 2)))
        for identifier in ['cancelled-1', 'cancelled-2']:
            session.add(Job(id=identifier, name=identifier, model_id='boltz2', mode='monomer', params={},
                status='cancelled', queue_status='cancelled', execution_target_id='vast:49684651',
                remote_attempt_id=identifier, provenance={'evidence': identifier}))
        await session.commit()
        yield session, factory
    await engine.dispose()


def inventory(monkeypatch, ids=(), *, available=True, host='203.0.113.10', state='running'):
    value = ExecutionTargetInventoryResponse(provider='vast', available=available, credential_configured=True,
        message='fixture', instances=[vast._normalize({'id': i, 'actual_status': state, 'ssh_host': host, 'ssh_port': 22}) for i in ids])
    async def read():
        return value
    monkeypatch.setattr(targets, 'list_owned_instances', read)


@pytest.mark.asyncio
async def test_complete_empty_retains_leased_history_without_touching_jobs_or_lease(store, monkeypatch):
    session, _ = store
    before = (await session.execute(select(Job.__table__))).all()
    inventory(monkeypatch)
    await targets.refresh_vast_targets(session)
    assert [t.id for t in await targets.list_targets(session)] == ['vast:49684651']
    rows = (await session.scalars(select(ExecutionTarget))).all()
    assert len(rows) == 3
    assert all(not row.active and row.provider_metadata['inventory']['present'] is False for row in rows)
    assert rows[0].leased_job_id == 'attempt-owner'
    assert (await session.execute(select(Job.__table__))).all() == before


@pytest.mark.asyncio
async def test_present_subset_preserves_attachment_but_changed_endpoint_does_not_redirect_lease(store, monkeypatch):
    session, _ = store
    inventory(monkeypatch, ['49684651'])
    await targets.refresh_vast_targets(session)
    assert [t.id for t in await targets.list_targets(session)] == ['vast:49684651']
    assert (await targets.get_ready_target(session, 'vast:49684651')).active
    inventory(monkeypatch, ['49684651'], host='203.0.113.99')
    await targets.refresh_vast_targets(session)
    with pytest.raises(targets.ExecutionTargetError):
        await targets.get_ready_target(session, 'vast:49684651')
    row = await session.get(ExecutionTarget, 'vast:49684651')
    assert row.host == '203.0.113.10'
    assert row.leased_job_id == 'attempt-owner'


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['unavailable', 'error'])
async def test_failed_inventory_preserves_presence_but_denies_current_reads_and_ssh(store, monkeypatch, failure):
    session, _ = store
    inventory(monkeypatch, ['49684651'])
    await targets.refresh_vast_targets(session)
    row = await session.get(ExecutionTarget, 'vast:49684651')
    seen = row.last_seen_at
    if failure == 'error':
        async def read():
            raise vast.VastInventoryError('offline error')
        monkeypatch.setattr(targets, 'list_owned_instances', read)
    else:
        inventory(monkeypatch, available=False)
    try:
        await targets.refresh_vast_targets(session)
    except targets.ExecutionTargetError:
        pass
    with pytest.raises(targets.ExecutionTargetError):
        await targets.get_ready_target(session, row.id)
    assert [t.id for t in await targets.list_targets(session)] == [row.id]
    assert row.provider_metadata['inventory']['present'] is True
    assert row.last_seen_at == seen
    async def forbidden(*args, **kwargs):
        pytest.fail('stale endpoint SSH')
    monkeypatch.setattr(targets, 'run_remote', forbidden)
    assert not (await targets.active_remote_telemetry(session))['available']
    with pytest.raises(targets.ExecutionTargetError):
        await targets.activate_target(session, ExecutionTargetActivateRequest(provider_instance_id='49684651'))


@pytest.mark.asyncio
async def test_legacy_and_expired_positive_inventory_fail_closed(store, monkeypatch):
    session, _ = store
    with pytest.raises(targets.ExecutionTargetError):
        await targets.get_ready_target(session, 'vast:49684651')
    inventory(monkeypatch, ['49684651'])
    await targets.refresh_vast_targets(session)
    row = await session.get(ExecutionTarget, 'vast:49684651')
    row.provider_metadata = {'inventory': {**row.provider_metadata['inventory'], 'checked_at': (datetime.utcnow() - timedelta(seconds=121)).isoformat()}}
    await session.commit()
    with pytest.raises(targets.ExecutionTargetError):
        await targets.get_ready_target(session, row.id)
    from services.gpu_orchestrator import _claim_remote_job
    assert await _claim_remote_job(session, SimpleNamespace(id='new', execution_target_id=row.id), gpu_id=0, vram_estimate_mb=1) is None


@pytest.mark.asyncio
async def test_owned_lifecycle_invalidates_startup_and_refreshes_every_sixty_seconds(store, monkeypatch):
    import asyncio
    session, factory = store
    inventory(monkeypatch, ['49684651'])
    await targets.refresh_vast_targets(session)
    async def unavailable():
        raise vast.VastInventoryError('offline')
    monkeypatch.setattr(targets, 'list_owned_instances', unavailable)
    stop = asyncio.Event()
    delays = []
    async def wait(seconds):
        delays.append(seconds)
        async with factory() as check:
            with pytest.raises(targets.ExecutionTargetError):
                await targets.get_ready_target(check, 'vast:49684651')
        inventory(monkeypatch)
        if len(delays) == 2:
            stop.set()
    await targets.run_vast_inventory_refresh(factory, stop, wait=wait)
    assert delays == [60, 60]
    async with factory() as check:
        assert [t.id for t in await targets.list_targets(check)] == ['vast:49684651']


@pytest.mark.asyncio
async def test_new_present_resource_is_discovered_not_failed(store, monkeypatch):
    session, _ = store
    inventory(monkeypatch, ['new'])
    await targets.refresh_vast_targets(session)
    rows = {t.id: t for t in await targets.list_targets(session)}
    assert rows['vast:new'].state == 'discovered'
    assert 'vast:49684651' in rows


@pytest.mark.asyncio
async def test_cached_session_cannot_place_after_another_session_invalidates(store, monkeypatch):
    session, factory = store
    inventory(monkeypatch, ['49684651'])
    await targets.refresh_vast_targets(session)
    cached = await targets.get_ready_target(session, 'vast:49684651')
    cached.leased_job_id = None
    await session.commit()
    async with factory() as other:
        await targets.invalidate_vast_inventory(other)
    with pytest.raises(targets.ExecutionTargetError):
        await targets.get_ready_target(session, cached.id)


@pytest.mark.asyncio
async def test_current_gets_are_read_only_and_retain_owned_history(store, monkeypatch):
    from routers.execution_targets import execution_targets
    session, _ = store
    before = (await session.execute(select(ExecutionTarget.__table__))).all()
    async def forbidden():
        pytest.fail('GET attempted provider refresh')
    monkeypatch.setattr(targets, 'list_owned_instances', forbidden)
    assert [t.id for t in await execution_targets(session)] == ['vast:49684651']
    assert (await session.execute(select(ExecutionTarget.__table__))).all() == before
    inventory(monkeypatch)
    await targets.refresh_vast_targets(session)
    monkeypatch.setattr(targets, 'list_owned_instances', forbidden)
    assert [t.id for t in await execution_targets(session)] == ['vast:49684651']


@pytest.mark.asyncio
async def test_scheduler_claim_rechecks_inventory_in_atomic_update(store, monkeypatch):
    from services.gpu_orchestrator import _claim_remote_job
    session, _ = store
    inventory(monkeypatch, ['49684651'])
    await targets.refresh_vast_targets(session)
    row = await targets.get_ready_target(session, 'vast:49684651')
    row.leased_job_id = None
    await session.commit()
    original = targets.get_ready_target
    async def invalidate_after_check(db, identifier):
        target = await original(db, identifier)
        await targets.invalidate_vast_inventory(db)
        return target
    monkeypatch.setattr(targets, 'get_ready_target', invalidate_after_check)
    job = Job(id='new', name='new', model_id='boltz2', mode='monomer', execution_target_id=row.id, params={}, status='queued', queue_status='queued')
    session.add(job)
    await session.commit()
    assert await _claim_remote_job(session, job, gpu_id=0, vram_estimate_mb=1) is None


@pytest.mark.asyncio
async def test_submission_rejects_legacy_ready_before_source_or_transport(store, monkeypatch):
    from fastapi import BackgroundTasks, HTTPException
    from routers import jobs
    from services import job_submission
    session, _ = store
    monkeypatch.setattr(job_submission, '_raise_if_workflow_launches_disabled', lambda *args: None)
    before = (await session.execute(select(Job.__table__))).all()
    request = jobs.JobCreate(name='new placement', model_id='boltz2', mode='monomer', params={}, execution_target_id='vast:49684651')
    with pytest.raises(HTTPException) as error:
        await job_submission._create_job(request, BackgroundTasks(), session)
    assert error.value.status_code == 422
    assert 'active ready' in error.value.detail
    assert (await session.execute(select(Job.__table__))).all() == before


@pytest.mark.asyncio
async def test_discover_serializes_complete_fetch_through_reconciliation(store, monkeypatch):
    import asyncio
    _, factory = store
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []
    async def read():
        calls.append(len(calls))
        if len(calls) == 1:
            entered.set()
            await release.wait()
            ids = ['49684651']
        else:
            ids = []
        return ExecutionTargetInventoryResponse(provider='vast', available=True, credential_configured=True,
            message='fixture', instances=[vast._normalize({'id': i, 'actual_status': 'running'}) for i in ids])
    monkeypatch.setattr(targets, 'list_owned_instances', read)
    async def refresh():
        async with factory() as session:
            await targets.refresh_vast_targets(session)
    first = asyncio.create_task(refresh())
    await entered.wait()
    second = asyncio.create_task(refresh())
    await asyncio.sleep(0.02)
    overlap = len(calls)
    release.set()
    await asyncio.gather(first, second)
    assert overlap == 1
    async with factory() as session:
        assert [t.id for t in await targets.list_targets(session)] == ['vast:49684651']


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['stopped', 'absent', 'unknown'])
async def test_activation_cannot_publish_ready_after_provider_stops_during_probe(store, monkeypatch, outcome):
    # This stops at the current-inventory fence, before native qualification.
    session, factory = store
    inventory(monkeypatch, ['49674511'])
    async def capture(*args): return ('fixture host key', 'a' * 64)
    async def noop(*args, **kwargs): pass
    calls = []
    async def probe(*args):
        async def stopped():
            return ExecutionTargetInventoryResponse(provider='vast', available=True, credential_configured=True,
                message='stopped', instances=[vast._normalize({'id': '49674511', 'actual_status': 'stopped', 'ssh_host': '203.0.113.10', 'ssh_port': 22})])

        monkeypatch.setattr(targets, 'list_owned_instances', stopped)
        async with factory() as other:
            if outcome == 'unknown':
                await targets.invalidate_vast_inventory(other)
            else:
                if outcome == 'absent':
                    inventory(monkeypatch)
                await targets.refresh_vast_targets(other)
        return {'ok': True}
    async def run(connection, command, **kwargs):
        calls.append('ssh')
        if command[:3] == ['sh', '-s', '--']:
            assert command[3] == connection.remote_root
            assert b'BMS_ATTACHED' in kwargs['input_bytes']
            return SimpleNamespace(stdout='BMS_ATTACHED\nBMS_TELEMETRY\n')
        assert command[:3] == ['bash', '-s', '--']
        assert command[3] in {'check', 'install'}
        return SimpleNamespace(stdout='')
    monkeypatch.setattr(targets, 'capture_host_key', capture)
    monkeypatch.setattr(targets, 'persist_host_key', noop)
    monkeypatch.setattr(targets, 'probe_readiness', probe)
    monkeypatch.setattr(targets, 'run_remote', run)

    with pytest.raises(targets.ExecutionTargetError):
        await targets.activate_target(session, ExecutionTargetActivateRequest(provider_instance_id='49674511'))
    await session.rollback()
    async with factory() as check:
        assert not (await check.get(ExecutionTarget, 'vast:49674511')).active
    # Authenticated attachment now precedes the two bootstrap calls.
    assert len(calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('state', ['stopped', 'running'])
async def test_activation_final_publication_rechecks_inventory(store, monkeypatch, state):
    # Controller/SQLite regression only: remote qualification is a mocked leaf,
    # not a version-only substitute for native task witnesses.
    from services.remote_execution import cache, critical_runtime, managed_inventory
    session, factory = store
    identifier = 'vast:49674511'
    inventory(monkeypatch, ['49674511'])
    async def capture(*args): return ('fixture host key', 'a' * 64)
    async def noop(*args, **kwargs): pass
    async def probe(*args): return {'ok': True}
    async def remote(connection, command, **kwargs):
        if command[:3] == ['sh', '-s', '--']:
            return SimpleNamespace(stdout='BMS_ATTACHED\nBMS_TELEMETRY\n')
        assert command[:3] == ['bash', '-s', '--'] and command[3] in {'check', 'install'}
        return SimpleNamespace(stdout='')
    manifest = {'selection': 'controller-unit-fixture'}
    async def helper(connection, request, fence):
        await fence()
        return {'boot_id': 'fixture-boot'}
    async def qualify(*args):
        return SimpleNamespace(critical=SimpleNamespace(observed={'backend': 'apptainer'}),
                               model_dump=lambda **kwargs: {})
    refreshed = []
    async def observe(*args):
        # Last remote readback: a second session commits before final publication.
        inventory(monkeypatch, ['49674511'], state=state)
        async with factory() as other:
            before = await other.get(ExecutionTarget, identifier)
            assert before.state == 'probing' and before.active
            attachment = dict(before.provider_metadata['attachment'])
            await targets.refresh_vast_targets(other)
            await other.refresh(before)
            refreshed.append((attachment, dict(before.provider_metadata['inventory'])))
        return SimpleNamespace(boot_id='fixture-boot', critical_runtime_ready=True,
                               model_dump=lambda **kwargs: {'boot_id': 'fixture-boot'})
    monkeypatch.setattr(targets, 'capture_host_key', capture)
    monkeypatch.setattr(targets, 'persist_host_key', noop)
    monkeypatch.setattr(targets, 'run_remote', remote)
    monkeypatch.setattr(targets, 'probe_readiness', probe)
    monkeypatch.setattr(critical_runtime, 'project_runtime', lambda *args: (manifest, []))
    monkeypatch.setattr(critical_runtime, 'runtime_binding', lambda *args: {})
    monkeypatch.setattr(cache, '_cache_artifacts', noop)
    monkeypatch.setattr(managed_inventory, 'helper_call', helper)
    monkeypatch.setattr(managed_inventory, 'activate_release', qualify)
    monkeypatch.setattr(managed_inventory, 'observe_releases', observe)
    published = []
    execute = session.execute
    async def record_publication(statement, *args, **kwargs):
        result = await execute(statement, *args, **kwargs)
        if getattr(statement, 'is_update', False) and statement.compile().params.get('state') == 'ready':
            published.append(result.rowcount)
        return result
    monkeypatch.setattr(session, 'execute', record_publication)
    request = ExecutionTargetActivateRequest(provider_instance_id='49674511',
        username='fixture-user', remote_root='/fixture-worker')
    if state == 'stopped':
        with pytest.raises(targets.ExecutionTargetError, match='changed during attachment'):
            await targets.activate_target(session, request)
    else:
        result = await targets.activate_target(session, request)
        assert result.active and result.state == 'ready'
    assert published == [0 if state == 'stopped' else 1]
    assert len(refreshed) == 1
    async with factory() as check:
        current = await check.get(ExecutionTarget, identifier)
        assert current.provider_metadata['inventory'] == refreshed[0][1]
        assert current.active is (state == 'running')
        if state == 'running':
            assert current.state == 'ready'
            assert current.provider_metadata['attachment'] == refreshed[0][0]
            assert (current.username, current.remote_root) == ('fixture-user', '/fixture-worker')
            assert current.host_key_sha256 == 'a' * 64
        else:
            assert current.state != 'ready'


@pytest.mark.asyncio
async def test_existing_attempt_unknown_inventory_retains_control_without_rewriting_history(store, monkeypatch):
    from services.remote_execution import executor
    session, _ = store
    job = await session.get(Job, 'cancelled-1')
    before = (await session.execute(select(Job.__table__))).all()
    calls = []
    async def remote(*args, **kwargs):
        calls.append('ssh')
        raise executor.RemoteExecutionError('offline probe')
    monkeypatch.setattr(executor, 'run_remote', remote)
    with pytest.raises(executor.RemoteExecutionError):
        await executor.remote_status(session, job)
    assert calls == ['ssh']
    assert (await session.execute(select(Job.__table__))).all() == before




@pytest.mark.asyncio
async def test_inventory_newer_endpoint_before_attachment_read_is_preserved(store, monkeypatch):
    session, factory = store
    inventory(monkeypatch, ['49674511'])
    refresh = targets.refresh_vast_targets
    async def superseded_inventory(db):
        old = await refresh(db)
        inventory(monkeypatch, ['49674511'], host='203.0.113.99')
        async with factory() as other:
            await refresh(other)
        db.expire_all()
        return old
    calls = []
    async def forbidden(*args):
        calls.append('ssh')
        raise AssertionError('superseded endpoint reached transport')
    monkeypatch.setattr(targets, 'refresh_vast_targets', superseded_inventory)
    monkeypatch.setattr(targets, 'capture_host_key', forbidden)
    with pytest.raises(targets.ExecutionTargetError):
        await targets.activate_target(session, ExecutionTargetActivateRequest(provider_instance_id='49674511'))
    await session.rollback()
    async with factory() as other:
        current = await other.get(ExecutionTarget, 'vast:49674511')
        assert current.host == '203.0.113.99'
        assert not current.active
    assert calls == []


@pytest.mark.parametrize('payload', [
    {'success': True, 'instances': [{'id': True}]},
    {'success': True, 'instances': [{'id': {'malformed': 1}}]},
    {'success': False, 'instances': []},
    {'success': True, 'instances': [], 'next_token': 'more'},
    {'success': True, 'instances': [], 'total_instances': 1},
    {'success': True, 'instances': [], 'instances_found': 1},
    {'success': True, 'instances': [None]},
    {'success': True, 'instances': [{}]},
    {'success': True, 'instances': [{'id': 1}, {'id': 1}]},
])
def test_adapter_rejects_incomplete_or_malformed_inventory(monkeypatch, payload):
    class Response:
        headers = SimpleNamespace(get_content_type=lambda: 'application/json')
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size): return json.dumps(payload).encode()
    monkeypatch.setenv('VAST_API_KEY', 'offline-fixture')
    monkeypatch.delenv('BMS_VAST_API_BASE_URL', raising=False)
    monkeypatch.setattr(vast.urllib.request, 'build_opener', lambda *args: SimpleNamespace(open=lambda *args, **kwargs: Response()))
    with pytest.raises(vast.VastInventoryError):
        vast._fetch_owned_instances()


@pytest.mark.asyncio
async def test_inventory_refresh_atomic_endpoint_preserves_racing_lease(store, monkeypatch):
    from sqlalchemy import create_engine, event, update
    from sqlalchemy.orm import Session
    session, factory = store
    ids = ['49684651', '49674511', '49604414']
    inventory(monkeypatch, ids)
    await targets.refresh_vast_targets(session)
    row = await session.get(ExecutionTarget, 'vast:49684651')
    row.leased_job_id = None
    await session.commit()
    engine = session.bind
    competitor = create_engine(str(engine.url).replace('+aiosqlite', ''))
    claimed = []
    def claim_before_write(conn, cursor, statement, parameters, context, many):
        if not claimed and statement.lstrip().upper().startswith('UPDATE'):
            with Session(competitor) as other:
                other.execute(update(ExecutionTarget).where(ExecutionTarget.id == row.id).values(leased_job_id='racing-owner'))
                other.commit()
            claimed.append(True)
    event.listen(engine.sync_engine, 'before_cursor_execute', claim_before_write)
    inventory(monkeypatch, ids, host='203.0.113.99')
    try:
        await targets.refresh_vast_targets(session)
    finally:
        event.remove(engine.sync_engine, 'before_cursor_execute', claim_before_write)
        competitor.dispose()
    async with factory() as check:
        current = await check.get(ExecutionTarget, row.id)
        assert claimed == [True]
        assert current.leased_job_id == 'racing-owner'
        assert (current.host, current.port, current.username) == ('203.0.113.10', 22, 'root')


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['lease', 'stopped'])
async def test_inventory_attachment_initial_mutation_is_fenced(store, monkeypatch, change):
    from sqlalchemy import update
    session, factory = store
    identifier = 'vast:49674511'
    inventory(monkeypatch, ['49674511'])
    original = session.execute
    transitions = []
    async def competing_transition(*args, **kwargs):
        statement = args[0]
        if (not transitions and getattr(statement, 'is_update', False)
                and statement.compile().params.get('state') == 'probing'):
            async with factory() as other:
                if change == 'lease':
                    await other.execute(update(ExecutionTarget).where(ExecutionTarget.id == identifier).values(
                        leased_job_id='racing-owner', state='ready', active=True))
                    await other.commit()
                else:
                    inventory(monkeypatch, ['49674511'], state='stopped')
                    await targets.refresh_vast_targets(other)
                current = await other.get(ExecutionTarget, identifier)
                transitions.append((current.state, current.active, current.host, current.username, current.remote_root))
        return await original(*args, **kwargs)
    monkeypatch.setattr(session, 'execute', competing_transition)
    calls = []
    async def forbidden(*args, **kwargs):
        calls.append('ssh')
        raise targets.RemoteTransportError('unexpected SSH')
    monkeypatch.setattr(targets, 'capture_host_key', forbidden)
    with pytest.raises(targets.ExecutionTargetError):
        await targets.activate_target(session, ExecutionTargetActivateRequest(
            provider_instance_id='49674511', username='different', remote_root='/different'))
    await session.rollback()
    async with factory() as check:
        current = await check.get(ExecutionTarget, identifier)
        assert (current.state, current.active, current.host, current.username, current.remote_root) == transitions[0]
        if change == 'lease':
            assert current.leased_job_id == 'racing-owner'
    assert calls == []


@pytest.mark.asyncio
async def test_shared_owners_pin_endpoint_until_last_claim_releases(store, monkeypatch):
    from services.remote_execution.executor import _release_remote_target_lease
    session, _ = store
    target = await session.get(ExecutionTarget, 'vast:49684651')
    target.leased_job_id = None
    jobs = []
    for identifier in ('shared-a', 'shared-b'):
        job = Job(id=identifier, name=identifier, model_id='boltz2', mode='predict', params={},
            status='cancelled', queue_status='cancelled', remote_state='cancelling',
            execution_target_id=target.id, remote_attempt_id=f'{identifier}-attempt',
            provenance={'remote_execution_assignment': {'policy': 'vram_packing',
                'lease_id': f'{identifier}-lease', 'execution_target_id': target.id, 'root_job_id': identifier,
                'claimed_at': datetime.utcnow().isoformat(), 'gpu_indices': [0]}})
        jobs.append(job)
        session.add(job)
    await session.commit()
    inventory(monkeypatch, ['49684651'], host='203.0.113.99')
    await targets.refresh_vast_targets(session)
    assert (await targets.get_target(session, target.id)).host == '203.0.113.10'
    # Absence from provider inventory does not hide outstanding terminal writers.
    inventory(monkeypatch)
    await targets.refresh_vast_targets(session)
    rows = await targets.list_targets(session)
    assert [row.id for row in rows] == [target.id]
    assert set(rows[0].active_job_ids) == {'shared-a', 'shared-b'}
    await _release_remote_target_lease(session, jobs[0])
    await session.commit()
    inventory(monkeypatch, ['49684651'], host='203.0.113.99')
    await targets.refresh_vast_targets(session)
    assert (await targets.get_target(session, target.id)).host == '203.0.113.10'
    await _release_remote_target_lease(session, jobs[1])
    await session.commit()
    await targets.refresh_vast_targets(session)
    assert (await targets.get_target(session, target.id)).host == '203.0.113.99'


@pytest_asyncio.fixture
async def empty_store(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/empty_inventory.db")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: ExecutionTarget.__table__.create(c))
        await conn.run_sync(lambda c: Job.__table__.create(c))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session, factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_list_targets_cold_empty_inventory_fails_closed(empty_store, tmp_path, monkeypatch):
    session, _ = empty_store
    monkeypatch.setenv("BMS_DATA_ROOT", str(tmp_path / "isolated_data"))
    monkeypatch.delenv("VAST_API_KEY", raising=False)
    targets._empty_inventory_checked_at = None
    targets._colab_empty_inventory_checked_at = None
    inventory(monkeypatch, (), available=False)
    with pytest.raises(targets.ExecutionTargetError, match="unknown or expired"):
        await targets.list_targets(session)


@pytest.mark.asyncio
async def test_empty_inventory_freshness_persists_across_processes(empty_store, monkeypatch):
    session, _ = empty_store
    monkeypatch.setenv("VAST_API_KEY", "test-key")
    inventory(monkeypatch, (), available=True)
    await targets.refresh_vast_targets(session)
    assert targets._empty_inventory_checked_at is not None
    # Simulate another process (empty in-memory global) reading shared DB-scoped file.
    targets._empty_inventory_checked_at = None
    assert targets._read_empty_inventory_checked_at(session) is not None
    assert await targets.list_targets(session) == []


@pytest.mark.asyncio
async def test_refresh_preserves_metadata_keys_and_clears_active_when_host_disappears(empty_store, monkeypatch):
    session, _ = empty_store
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

    inventory(monkeypatch, ["100"], host="203.0.113.10", state="running")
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

    # Host disappears from Vast payload while instance is still listed.
    inst_no_host = vast._normalize({"id": 100, "actual_status": "running"})
    async def _list_no_host():
        return ExecutionTargetInventoryResponse(
            provider="vast",
            available=True,
            credential_configured=True,
            message="fixture",
            instances=[inst_no_host],
        )
    monkeypatch.setattr(targets, "list_owned_instances", _list_no_host)
    await targets.refresh_vast_targets(session)
    await session.refresh(row)
    assert row.active is False
    assert row.state == "unavailable"


@pytest.mark.asyncio
async def test_fail_setup_handles_none_started_at(empty_store):
    session, _ = empty_store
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
async def test_deactivate_target_blocks_returning_and_unpulled_unless_forced(empty_store):
    from sqlalchemy import update

    session, _ = empty_store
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

    # Returning pull cannot be detached even with force=True.
    with pytest.raises(targets.ExecutionTargetError, match="active result pull"):
        await targets.deactivate_target(session, "vast:300", force=True)

    # Transition job to results_available (unpulled).
    await session.execute(
        update(Job).where(Job.id == "job-returning").values(remote_state="results_available")
    )
    await session.commit()

    # Default force=False blocks detach.
    with pytest.raises(targets.ExecutionTargetError, match="unpulled remote results"):
        await targets.deactivate_target(session, "vast:300")

    # Explicit force=True succeeds.
    row = await targets.deactivate_target(session, "vast:300", force=True)
    assert row.active is False
    assert row.state == "inactive"


@pytest.mark.asyncio
async def test_worker_runtime_stop_cancels_executor_and_nextflow_tasks():
    import asyncio
    from services import nextflow as nextflow_mod
    from services.remote_execution import executor as executor_mod
    from worker import WorkerRuntime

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


def test_vast_verification_finite_numbers_and_endpoint_selection():
    assert vast._verified("verified") is True
    assert vast._verified("unverified") is False
    assert vast._verified("deverified") is False
    assert vast._verified(True) is True
    assert vast._verified(False) is False
    assert vast._verified(None) is None

    assert vast._number(float("nan")) is None
    assert vast._number(float("inf")) is None
    assert vast._number("-inf", integer=True) is None
    assert vast._number("42", integer=True) == 42

    # When ports dict is present without 22/tcp, must NOT blindly fall back to direct_port_start.
    host, port = vast._ssh_endpoint(
        {
            "public_ipaddr": "203.0.113.10",
            "ports": {"8080/tcp": [{"HostPort": "40000"}]},
            "direct_port_start": 40000,
            "ssh_host": "ssh5.vast.ai",
            "ssh_port": 15000,
        }
    )
    assert (host, port) == ("ssh5.vast.ai", 15000)


def test_vast_base_url_strict_validation_and_transient_retry(monkeypatch):
    import io
    import urllib.error
    import urllib.request

    monkeypatch.setenv("VAST_API_KEY", "test-secret")
    for bad_url in (
        "https://console.vast.ai:8443/api/v1",
        "https://user:pass@console.vast.ai/api/v1",
        "https://console.vast.ai/api/v1?extra=1",
        "https://console.vast.ai/api/v1#frag",
    ):
        monkeypatch.setenv("BMS_VAST_API_BASE_URL", bad_url)
        with pytest.raises(vast.VastInventoryError, match="approved HTTPS origin"):
            vast._fetch_owned_instances()

    monkeypatch.setenv("BMS_VAST_API_BASE_URL", vast.DEFAULT_API_BASE)
    monkeypatch.setattr(vast.time, "sleep", lambda _s: None)

    calls = {"count": 0}

    class _FakeResp:
        headers = SimpleNamespace(get_content_type=lambda: "application/json")

        def read(self, _n=-1):
            return json.dumps({"success": True, "instances": []}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _RetryOpener:
        def open(self, _req, timeout=15):
            calls["count"] += 1
            if calls["count"] == 1:
                raise urllib.error.HTTPError("https://console.vast.ai", 503, "Service Unavailable", {}, io.BytesIO())
            return _FakeResp()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: _RetryOpener())
    res = vast._fetch_owned_instances()
    assert res.available is True
    assert calls["count"] == 2

    # 401 must NOT retry.
    calls["count"] = 0

    class _AuthFailOpener:
        def open(self, _req, timeout=15):
            calls["count"] += 1
            raise urllib.error.HTTPError("https://console.vast.ai", 401, "Unauthorized", {}, io.BytesIO())

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: _AuthFailOpener())
    with pytest.raises(vast.VastInventoryError):
        vast._fetch_owned_instances()
    assert calls["count"] == 1
