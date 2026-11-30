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
async def test_failed_inventory_preserves_presence_but_denies_current_reads_and_ssh(store, monkeypatch):
    session, _ = store
    inventory(monkeypatch, ['49684651'])
    await targets.refresh_vast_targets(session)
    row = await session.get(ExecutionTarget, 'vast:49684651')
    seen = row.last_seen_at
    async def read():
        raise vast.VastInventoryError('offline error')
    monkeypatch.setattr(targets, 'list_owned_instances', read)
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
async def test_activation_cannot_publish_ready_after_provider_stops_during_probe(store, monkeypatch):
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


@pytest.mark.parametrize('payload', [
    {'success': False, 'instances': []},
    {'success': True, 'instances': [], 'next_token': 'more'},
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
