'''Offline control-plane, HTTP API, atomic SQLite, worker, and universal workflow tests for Colab targets (Lane 2A).'''
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, Job, get_session
from routers.execution_targets import router as execution_targets_router
import services.gpu_orchestrator as scheduler
from services.gpu_orchestrator import _claim_remote_job, _reserve_remote_capacity
from services.remote_execution import (
    bundle,
    cache,
    colab,
    colab_proxy_bridge,
    critical_runtime,
    executor,
    managed_inventory,
    providers,
    targets,
    transport,
)
from services.remote_execution.contracts import (
    ColabAccountUsage,
    ColabCreateRuntimeRequest,
    ColabStopRuntimeRequest,
    DiscoveredExecutionTarget,
    ExecutionTargetActivateRequest,
    ExecutionTargetInventoryResponse,
    SSHEndpoint,
    TargetPartitionPatchRequest,
)


@pytest.fixture(autouse=True)
def _isolate_colab_and_inventory_state(tmp_path: Path, monkeypatch):
    data_root = tmp_path / 'data_root'
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(targets, '_inventory_state_path', lambda: data_root / 'remote_inventory_state.json')
    monkeypatch.setenv('BMS_REMOTE_KNOWN_HOSTS', str(tmp_path / 'known_hosts'))
    monkeypatch.setenv('BMS_COLAB_PROXY_STATE_PATH', str(tmp_path / 'colab-proxy-tokens.json'))
    monkeypatch.setenv('BMS_COLAB_CONTROL_DIR', str(tmp_path / 'colab-ssh'))
    monkeypatch.setenv('BMS_COLAB_ADC_PATH', str(tmp_path / 'missing-adc.json'))
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)
    prev_vast = targets._empty_inventory_checked_at
    prev_colab = targets._colab_empty_inventory_checked_at
    targets._empty_inventory_checked_at = None
    targets._colab_empty_inventory_checked_at = None
    try:
        yield data_root
    finally:
        targets._empty_inventory_checked_at = prev_vast
        targets._colab_empty_inventory_checked_at = prev_colab


@pytest_asyncio.fixture
async def db_store(tmp_path: Path):
    db_path = tmp_path / 'colab-controlplane.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}', connect_args={'timeout': 30})
    async with engine.begin() as conn:
        await conn.execute(text('PRAGMA journal_mode=WAL'))
        await conn.execute(text('PRAGMA busy_timeout=30000'))
        await conn.run_sync(lambda c: ExecutionTarget.__table__.create(c))
        await conn.run_sync(lambda c: Job.__table__.create(c))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory, tmp_path
    finally:
        await engine.dispose()


def _make_app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(execution_targets_router, prefix='/api/execution-targets')

    async def _sessions():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _sessions
    return app


def _discovered_colab(
    endpoint: str = 'm-s-abc123',
    *,
    accelerator: str = 'A100',
    machine_shape: str = 'hm',
    host: str = '8080-m-s-abc123.prod.colab.dev',
    port: int = 443,
    name: str | None = 'Colab A100',
    provider_state: str = 'running',
    gpu_vram_mb: int = 40960,
) -> DiscoveredExecutionTarget:
    return DiscoveredExecutionTarget(
        provider='colab',
        provider_instance_id=endpoint,
        ssh_endpoints=[SSHEndpoint(host=host, port=port)],
        name=name,
        provider_state=provider_state,
        host=host,
        port=port,
        username='root',
        gpu_name=accelerator,
        gpu_count=1,
        gpu_vram_mb=gpu_vram_mb,
        hourly_rate_usd=None,
        verified=True,
        accelerator=accelerator,
        machine_shape=machine_shape,
        notebook_url='https://colab.research.google.com/#create=true',
        raw={},
    )


def _fresh_inventory(host: str = '8080-m-s-abc123.prod.colab.dev', port: int = 443) -> dict[str, Any]:
    return {
        'status': 'complete',
        'present': True,
        'running': True,
        'ssh_endpoints': [{'host': host, 'port': port}],
        'checked_at': datetime.utcnow().isoformat(),
    }


def _make_ready_colab_target(
    endpoint: str = 'm-s-h100',
    *,
    accelerator: str = 'H100',
    machine_shape: str = 'hm',
    gpu_vram_mb: int = 81920,
    partition: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> ExecutionTarget:
    host = f'8080-{endpoint}.prod.colab.dev'
    metadata: dict[str, Any] = {
        'inventory': _fresh_inventory(host=host, port=443),
        'managed_boot_id': 'colab-boot-1',
        'colab': {
            'accelerator': accelerator,
            'machine_shape': machine_shape,
            'notebook_url': 'https://colab.research.google.com/#create=true',
        },
    }
    if partition is not None:
        metadata['partition'] = partition
    if extra_metadata:
        metadata.update(extra_metadata)
    now = datetime.utcnow()
    return ExecutionTarget(
        id=f'colab:{endpoint}',
        provider='colab',
        provider_instance_id=endpoint,
        name=f'Colab {accelerator}',
        state='ready',
        active=True,
        host=host,
        port=443,
        username='root',
        remote_root='/content/bms',
        host_key_sha256='b' * 64,
        capabilities={
            'gpu_name': accelerator,
            'gpu_count': 1,
            'gpu_vram_mb': gpu_vram_mb,
            'provider_verified': True,
            'accelerator': accelerator,
            'machine_shape': machine_shape,
            'notebook_url': 'https://colab.research.google.com/#create=true',
        },
        pricing={'currency': 'USD', 'hourly_rate': None, 'provider_started_at': None, 'billing_continues_after_deactivation': True},
        provider_metadata=metadata,
        last_seen_at=now,
        activated_at=now,
        created_at=now,
        updated_at=now,
    )


# ---------------------------------------------------------------------------
# 1. All 5 new HTTP endpoints (usage, refresh, create, stop, partition)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_colab_usage_endpoint_success_and_error(db_store, monkeypatch):
    factory, _ = db_store
    usage = ColabAccountUsage(
        available=True,
        credential_configured=True,
        auth_mode='adc',
        current_balance=142.5,
        consumption_rate_hourly=11.2,
        assignments_count=1,
        message='Colab account usage refreshed',
    )

    async def fake_usage():
        return usage

    monkeypatch.setattr(colab, 'get_account_usage', fake_usage)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        resp = await client.get('/api/execution-targets/providers/colab/usage')
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body['available'] is True
        assert body['current_balance'] == 142.5
        assert body['consumption_rate_hourly'] == 11.2
        assert body['assignments_count'] == 1

    async def failing_usage():
        raise colab.ColabInventoryError('Colab API request failed')

    monkeypatch.setattr(colab, 'get_account_usage', failing_usage)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        resp = await client.get('/api/execution-targets/providers/colab/usage')
        assert resp.status_code == 503
        assert 'Colab API request failed' in resp.json()['detail']


@pytest.mark.asyncio
async def test_colab_refresh_endpoint_persists_non_secret_metadata_and_compact_projection(db_store, monkeypatch):
    factory, _ = db_store
    instance = _discovered_colab('m-s-ref1', accelerator='L4', machine_shape='hm', gpu_vram_mb=23034)

    async def fake_list():
        return ExecutionTargetInventoryResponse(
            provider='colab',
            available=True,
            credential_configured=True,
            message='Owned Colab runtimes refreshed',
            instances=[instance],
        )

    monkeypatch.setattr(colab, 'list_owned_instances', fake_list)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        resp = await client.post('/api/execution-targets/providers/colab/refresh')
        assert resp.status_code == 200, resp.text
        inv = resp.json()
        assert inv['provider'] == 'colab'
        assert inv['available'] is True
        assert len(inv['instances']) == 1
        assert inv['instances'][0]['provider_instance_id'] == 'm-s-ref1'

        # Routine listing and direct status must project provider, Colab fields, and default partition.
        listing = await client.get('/api/execution-targets')
        assert listing.status_code == 200, listing.text
        rows = listing.json()
        assert len(rows) == 1
        item = rows[0]
        assert item['id'] == 'colab:m-s-ref1'
        assert item['provider'] == 'colab'
        assert item['capabilities']['accelerator'] == 'L4'
        assert item['capabilities']['machine_shape'] == 'hm'
        assert item['capabilities']['notebook_url'] == 'https://colab.research.google.com/#create=true'
        assert item['capabilities']['scheduling']['partition'] == {
            'max_vram_mb': None,
            'reserved_vram_mb': 0,
            'max_concurrent_jobs': None,
            'target_vram_fill': None,
        }
        direct = await client.get('/api/execution-targets/colab:m-s-ref1')
        assert direct.status_code == 200
        assert direct.json() == item

    async def failing_list():
        raise colab.ColabInventoryError('Colab assignments request failed with HTTP 502')

    monkeypatch.setattr(colab, 'list_owned_instances', failing_list)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        resp = await client.post('/api/execution-targets/providers/colab/refresh')
        assert resp.status_code == 503


@pytest.mark.asyncio
async def test_colab_create_runtime_endpoint_confirm_gate_and_201(db_store, monkeypatch):
    factory, _ = db_store
    create_calls: list[dict[str, Any]] = []

    async def fake_create(*, gpu: str, high_mem: bool = False, name: str | None = None):
        create_calls.append({'gpu': gpu, 'high_mem': high_mem, 'name': name})
        return _discovered_colab('m-s-new1', accelerator=gpu, machine_shape='hm' if high_mem else 'standard', name=name)

    monkeypatch.setattr(colab, 'create_runtime', fake_create)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        # confirm=False must return 400 and never invoke colab.create_runtime.
        refused = await client.post(
            '/api/execution-targets/providers/colab/runtimes',
            json={'gpu': 'A100', 'high_mem': True, 'name': 'Binder A100', 'confirm': False},
        )
        assert refused.status_code == 400
        assert create_calls == []

        # confirm omitted defaults to False -> 400.
        omitted = await client.post(
            '/api/execution-targets/providers/colab/runtimes',
            json={'gpu': 'T4'},
        )
        assert omitted.status_code == 400
        assert create_calls == []

        # confirm=True -> 201 and persists row.
        created = await client.post(
            '/api/execution-targets/providers/colab/runtimes',
            json={'gpu': 'A100', 'high_mem': True, 'name': 'Binder A100', 'confirm': True},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body['id'] == 'colab:m-s-new1'
        assert body['provider'] == 'colab'
        assert body['name'] == 'Binder A100'
        assert body['state'] == 'discovered'
        assert body['active'] is False
        assert body['capabilities']['accelerator'] == 'A100'
        assert body['capabilities']['machine_shape'] == 'hm'
        assert body['capabilities']['notebook_url'] == 'https://colab.research.google.com/#create=true'
        assert create_calls == [{'gpu': 'A100', 'high_mem': True, 'name': 'Binder A100'}]

    async def refused_by_colab(**_kwargs):
        raise colab.ColabInventoryError('Colab refused runtime allocation (outcome=4)')

    monkeypatch.setattr(colab, 'create_runtime', refused_by_colab)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        err = await client.post(
            '/api/execution-targets/providers/colab/runtimes',
            json={'gpu': 'H100', 'confirm': True},
        )
        assert err.status_code in {409, 503}


@pytest.mark.asyncio
async def test_colab_stop_runtime_endpoint_confirm_gate_active_guards_and_idle_stop(db_store, monkeypatch):
    factory, _ = db_store
    endpoint = 'm-s-stop1'
    target_key = f'colab:{endpoint}'
    async with factory() as session:
        session.add(_make_ready_colab_target(
            endpoint,
            partition={'max_vram_mb': 24000, 'reserved_vram_mb': 2048, 'max_concurrent_jobs': 2, 'target_vram_fill': 0.8},
            extra_metadata={'preload': {'phase': 'source_download_ready', 'operation_id': 'op-1'}},
        ))
        await session.commit()

    stop_calls: list[str] = []
    closed_masters: list[str] = []

    async def fake_stop(ep: str):
        stop_calls.append(ep)

    async def fake_close_master(ep: str):
        closed_masters.append(ep)

    monkeypatch.setattr(colab, 'stop_runtime', fake_stop)
    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, 'close_master', fake_close_master)

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        # 1. confirm=False -> 400
        r400 = await client.post(
            f'/api/execution-targets/providers/colab/runtimes/{endpoint}/stop',
            json={'confirm': False},
        )
        assert r400.status_code == 400
        assert stop_calls == [] and closed_masters == []

        # 2. Nonterminal job -> 409
        async with factory() as session:
            session.add(Job(
                id='job-running',
                name='job-running',
                model_id='boltz2',
                mode='predict',
                params={},
                status='running',
                queue_status='running',
                execution_target_id=target_key,
            ))
            await session.commit()
        r409_job = await client.post(
            f'/api/execution-targets/providers/colab/runtimes/{endpoint}/stop',
            json={'confirm': True},
        )
        assert r409_job.status_code == 409
        assert stop_calls == [] and closed_masters == []

        # 3. Completed job that STILL holds an unreleased shared claim -> 409
        async with factory() as session:
            job = await session.get(Job, 'job-running')
            job.status = 'cancelled'
            job.queue_status = 'cancelled'
            job.provenance = {
                'remote_execution_assignment': {
                    'policy': 'vram_packing',
                    'lease_id': 'lease-still-held',
                    'execution_target_id': target_key,
                    'root_job_id': 'job-running',
                    'claimed_at': datetime.utcnow().isoformat(),
                    'gpu_indices': [0],
                }
            }
            await session.commit()
        r409_claim = await client.post(
            f'/api/execution-targets/providers/colab/runtimes/{endpoint}/stop',
            json={'confirm': True},
        )
        assert r409_claim.status_code == 409
        assert stop_calls == [] and closed_masters == []

        # 4. Release claim -> idle stop returns 200, closes ControlMaster, calls stop_runtime, marks inactive/absent atomically
        async with factory() as session:
            job = await session.get(Job, 'job-running')
            prov = dict(job.provenance)
            prov['remote_execution_assignment'] = {
                **prov['remote_execution_assignment'],
                'released_at': datetime.utcnow().isoformat(),
            }
            job.provenance = prov
            await session.commit()
        r200 = await client.post(
            f'/api/execution-targets/providers/colab/runtimes/{endpoint}/stop',
            json={'confirm': True},
        )
        assert r200.status_code == 200, r200.text
        assert r200.json() == {'stopped': True, 'endpoint': endpoint, 'target_id': target_key}
        assert closed_masters == [endpoint]
        assert stop_calls == [endpoint]

    async with factory() as session:
        row = await session.get(ExecutionTarget, target_key)
        assert row.active is False
        assert row.state == 'inactive'
        assert row.provider_metadata['inventory']['present'] is False
        assert row.provider_metadata['inventory']['running'] is False
        assert row.provider_metadata['partition']['max_vram_mb'] == 24000
        assert row.provider_metadata['preload']['operation_id'] == 'op-1'


@pytest.mark.asyncio
async def test_patch_partition_endpoint_atomic_and_compact_no_orm_load(db_store, request):
    factory, _ = db_store
    endpoint = 'm-s-part1'
    target_key = f'colab:{endpoint}'
    async with factory() as session:
        session.add(_make_ready_colab_target(
            endpoint,
            extra_metadata={
                'setup': {'phase': 'ready', 'message': 'ok', 'started_at': '2026-11-29T00:00:00', 'updated_at': '2026-11-29T00:00:01'},
                'preload': {'operation_id': 'op-keep', 'phase': 'source_download_ready', 'sequence': 1,
                            'source_revision': 'a' * 40, 'source_tree': 'b' * 40, 'request_sha256': 'c' * 64,
                            'message': 'ready', 'started_at': '2026-11-29T00:00:00', 'updated_at': '2026-11-29T00:00:01',
                            'artifacts': []},
            },
        ))
        await session.commit()

    # Forbid full ExecutionTarget ORM loads during PATCH /partition, GET /execution-targets, and GET /{id}!
    def forbid_load(_target, _context):
        pytest.fail('Compact status / partition patch loaded full ExecutionTarget ORM object')

    event.listen(ExecutionTarget, 'load', forbid_load)
    request.addfinalizer(lambda: event.contains(ExecutionTarget, 'load', forbid_load) and event.remove(ExecutionTarget, 'load', forbid_load))

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        r404 = await client.patch(
            '/api/execution-targets/colab:missing/partition',
            json={'max_vram_mb': 16000},
        )
        assert r404.status_code == 404

        r200 = await client.patch(
            f'/api/execution-targets/{target_key}/partition',
            json={
                'max_vram_mb': 24576,
                'reserved_vram_mb': 4096,
                'max_concurrent_jobs': 2,
                'target_vram_fill': 0.85,
            },
        )
        assert r200.status_code == 200, r200.text
        patched = r200.json()
        expected_partition = {
            'max_vram_mb': 24576,
            'reserved_vram_mb': 4096,
            'max_concurrent_jobs': 2,
            'target_vram_fill': 0.85,
        }
        assert patched['capabilities']['scheduling']['partition'] == expected_partition
        assert patched['capabilities']['accelerator'] == 'H100'
        assert patched['capabilities']['machine_shape'] == 'hm'
        assert patched['capabilities']['notebook_url'] == 'https://colab.research.google.com/#create=true'
        assert patched['setup']['phase'] == 'ready'
        assert patched['preload']['operation_id'] == 'op-keep'

        listed = await client.get('/api/execution-targets')
        assert listed.status_code == 200
        assert listed.json()[0]['capabilities']['scheduling']['partition'] == expected_partition

        direct = await client.get(f'/api/execution-targets/{target_key}')
        assert direct.status_code == 200
        assert direct.json()['capabilities']['scheduling']['partition'] == expected_partition

    # Verify DB metadata preserved all sibling keys (remove listener first).
    event.remove(ExecutionTarget, 'load', forbid_load)
    async with factory() as session:
        row = await session.get(ExecutionTarget, target_key)
        assert row.provider_metadata['partition'] == expected_partition
        assert row.provider_metadata['setup']['phase'] == 'ready'
        assert row.provider_metadata['preload']['operation_id'] == 'op-keep'
        assert row.provider_metadata['colab']['accelerator'] == 'H100'
        assert row.provider_metadata['inventory']['present'] is True


# ---------------------------------------------------------------------------
# 2. Atomic json_set clobber protection on refresh_colab_targets & invalidate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_colab_targets_atomic_json_set_preserves_partition_setup_preload_and_readiness(db_store, monkeypatch):
    factory, _ = db_store
    endpoint = 'm-s-atomic1'
    target_key = f'colab:{endpoint}'
    preserved_partition = {'max_vram_mb': 32000, 'reserved_vram_mb': 2048, 'max_concurrent_jobs': 1, 'target_vram_fill': 0.8}
    preserved_setup = {'phase': 'ready', 'message': 'Ready', 'started_at': '2026-11-29T01:00:00', 'updated_at': '2026-11-29T01:05:00'}
    preserved_preload = {'operation_id': 'op-99', 'phase': 'source_download_ready', 'artifacts': [{'name': 'w.bin', 'sha256': 'd' * 64, 'size_bytes': 123}]}
    async with factory() as session:
        row = _make_ready_colab_target(
            endpoint,
            accelerator='A100',
            machine_shape='standard',
            gpu_vram_mb=40960,
            partition=preserved_partition,
            extra_metadata={'setup': preserved_setup, 'preload': preserved_preload},
        )
        row.capabilities = {**row.capabilities, 'readiness': {'architecture': 'x86_64', 'gpus': ['0, GPU-0, A100, 40960']}}
        session.add(row)
        await session.commit()

    # Refresh with updated machine_shape='hm'; verify partition/setup/preload/readiness untouched.
    updated_instance = _discovered_colab(endpoint, accelerator='A100', machine_shape='hm', host=f'8080-{endpoint}.prod.colab.dev', port=443)

    async def list_present():
        return ExecutionTargetInventoryResponse(
            provider='colab',
            available=True,
            credential_configured=True,
            message='refreshed',
            instances=[updated_instance],
        )

    monkeypatch.setattr(colab, 'list_owned_instances', list_present)
    async with factory() as session:
        await targets.refresh_colab_targets(session)

    async with factory() as session:
        row = await session.get(ExecutionTarget, target_key)
        assert row.active is True and row.state == 'ready'
        assert row.provider_metadata['partition'] == preserved_partition
        assert row.provider_metadata['setup'] == preserved_setup
        assert row.provider_metadata['preload'] == preserved_preload
        assert row.provider_metadata['colab']['machine_shape'] == 'hm'
        assert row.provider_metadata['inventory']['present'] is True
        assert row.capabilities['readiness']['architecture'] == 'x86_64'
        assert row.capabilities['machine_shape'] == 'hm'
        serialized = json.dumps(row.provider_metadata) + json.dumps(row.capabilities)
        assert 'token' not in serialized.lower()

    # Invalidate must patch only $.inventory.status without clobbering partition/setup/preload/colab.
    async with factory() as session:
        await targets.invalidate_colab_inventory(session)
    async with factory() as session:
        row = await session.get(ExecutionTarget, target_key)
        assert row.provider_metadata['inventory']['status'] == 'unknown'
        assert row.provider_metadata['partition'] == preserved_partition
        assert row.provider_metadata['setup'] == preserved_setup
        assert row.provider_metadata['preload'] == preserved_preload
        assert row.provider_metadata['colab']['machine_shape'] == 'hm'

    # Absent refresh must mark inactive/present=False while still preserving partition/setup/preload.
    async def list_empty():
        return ExecutionTargetInventoryResponse(
            provider='colab',
            available=True,
            credential_configured=True,
            message='empty',
            instances=[],
        )

    monkeypatch.setattr(colab, 'list_owned_instances', list_empty)
    async with factory() as session:
        await targets.refresh_colab_targets(session)
    async with factory() as session:
        row = await session.get(ExecutionTarget, target_key)
        assert row.active is False and row.state == 'inactive'
        assert row.provider_metadata['inventory']['present'] is False
        assert row.provider_metadata['partition'] == preserved_partition
        assert row.provider_metadata['setup'] == preserved_setup
        assert row.provider_metadata['preload'] == preserved_preload


# ---------------------------------------------------------------------------
# 3. Cross-process empty inventory avoiding 503
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cross_process_empty_colab_inventory_avoids_503_and_respects_expiry(db_store, _isolate_colab_and_inventory_state, monkeypatch):
    factory, _ = db_store
    state_file = _isolate_colab_and_inventory_state / 'remote_inventory_state.json'

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        # Cold empty DB before any refresh -> 503
        cold = await client.get('/api/execution-targets')
        assert cold.status_code == 503

    # Worker process performs a successful empty Colab refresh
    async def empty_colab():
        return ExecutionTargetInventoryResponse(
            provider='colab',
            available=True,
            credential_configured=True,
            message='empty',
            instances=[],
        )

    monkeypatch.setattr(colab, 'list_owned_instances', empty_colab)
    async with factory() as session:
        await targets.refresh_colab_targets(session)
    assert state_file.is_file()

    # Simulate a separate API process (no in-memory timestamps)
    targets._empty_inventory_checked_at = None
    targets._colab_empty_inventory_checked_at = None
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        ok = await client.get('/api/execution-targets')
        assert ok.status_code == 200, ok.text
        assert ok.json() == []

    # Expired persisted timestamp (> 120s) fails closed with 503
    expired_iso = (datetime.utcnow() - timedelta(seconds=targets.INVENTORY_MAX_AGE_SECONDS + 30)).isoformat()
    state_file.write_text(json.dumps({'version': 1, 'providers': {'colab': {'empty_checked_at': expired_iso}}}), encoding='utf-8')
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        expired = await client.get('/api/execution-targets')
        assert expired.status_code == 503

    # Refresh again, then invalidate_colab_inventory -> clears persisted entry -> 503
    async with factory() as session:
        await targets.refresh_colab_targets(session)
    targets._colab_empty_inventory_checked_at = None
    async with factory() as session:
        await targets.invalidate_colab_inventory(session)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url='http://test') as client:
        invalidated = await client.get('/api/execution-targets')
        assert invalidated.status_code == 503


# ---------------------------------------------------------------------------
# 4. Colab begin_activation / finish_activation / deactivate_target lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_colab_activation_and_deactivation_lifecycle_dispatches_via_provider(db_store, monkeypatch):
    factory, _ = db_store
    endpoint = 'm-s-act1'
    target_key = f'colab:{endpoint}'
    instance = _discovered_colab(endpoint, accelerator='A100', machine_shape='hm')

    async def fake_colab_list():
        return ExecutionTargetInventoryResponse(
            provider='colab',
            available=True,
            credential_configured=True,
            message='refreshed',
            instances=[instance],
        )

    async def forbid_vast_list():
        pytest.fail('Colab activation must not invoke Vast inventory refresh')

    async def forbid_vast_keyscan(*_args, **_kwargs):
        pytest.fail('Colab activation must dispatch host-key capture via provider adapter, not Vast capture_host_key')

    captured_connections: list[transport.RemoteConnection] = []
    closed_masters: list[str] = []

    async def fake_capture_target_host_key(conn: transport.RemoteConnection):
        captured_connections.append(conn)
        return f'colab.{endpoint} ssh-ed25519 AAAA', 'a' * 64

    async def fake_persist_host_key(_line: str, _fp: str):
        return None

    async def fake_run_remote(conn: transport.RemoteConnection, command: list[str], **_kwargs):
        assert conn.provider == 'colab'
        assert conn.colab_endpoint == endpoint
        if command[:3] == ['sh', '-s', '--']:
            return SimpleNamespace(stdout='BMS_ATTACHED' + chr(10) + 'BMS_TELEMETRY' + chr(10))
        return SimpleNamespace(stdout='')

    async def fake_probe(conn: transport.RemoteConnection):
        assert conn.provider == 'colab'
        return {'architecture': 'x86_64', 'free_bytes': 100 * 1024**3, 'gpus': ['0, GPU-0, A100, 40960']}

    manifest = {'selection': {'kind': 'critical_runtime', 'model_id': 'worker'}}

    async def fake_helper(conn, _req, fence):
        await fence()
        return {'boot_id': 'colab-boot-act'}

    async def fake_activate_release(*_args):
        return SimpleNamespace(
            critical=SimpleNamespace(observed={'backend': 'udocker', 'cuda': 'BMS_CUDA_OK'}),
            model_dump=lambda **_kw: {'state': 'verified'},
        )

    async def fake_observe_releases(*_args):
        return SimpleNamespace(
            boot_id='colab-boot-act',
            critical_runtime_ready=True,
            model_dump=lambda **_kw: {'boot_id': 'colab-boot-act'},
        )

    async def fake_noop(*_args, **_kwargs):
        return None

    async def fake_close_master(ep: str):
        closed_masters.append(ep)

    monkeypatch.setattr(colab, 'list_owned_instances', fake_colab_list)
    monkeypatch.setattr(targets, 'list_owned_instances', forbid_vast_list)
    monkeypatch.setattr(targets, 'capture_host_key', forbid_vast_keyscan)
    monkeypatch.setattr(providers, 'capture_target_host_key', fake_capture_target_host_key)
    monkeypatch.setattr(targets, 'persist_host_key', fake_persist_host_key)
    monkeypatch.setattr(targets, 'run_remote', fake_run_remote)
    monkeypatch.setattr(targets, 'probe_readiness', fake_probe)
    monkeypatch.setattr(critical_runtime, 'project_runtime', lambda *_a: (manifest, []))
    monkeypatch.setattr(critical_runtime, 'runtime_binding', lambda *_a: {'release_sha256': 'e' * 64})
    monkeypatch.setattr(cache, '_cache_artifacts', fake_noop)
    monkeypatch.setattr(managed_inventory, 'helper_call', fake_helper)
    monkeypatch.setattr(managed_inventory, 'activate_release', fake_activate_release)
    monkeypatch.setattr(managed_inventory, 'observe_releases', fake_observe_releases)
    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, 'close_master', fake_close_master)

    # Pre-seed a partition policy on the target before activation to prove activation preserves $.partition!
    async with factory() as session:
        await targets.refresh_colab_targets(session)
        await targets.update_target_partition(
            session,
            target_key,
            TargetPartitionPatchRequest(max_vram_mb=24000, reserved_vram_mb=2048, max_concurrent_jobs=1, target_vram_fill=0.8),
        )

    async with factory() as session:
        started = await targets.begin_activation(
            session,
            ExecutionTargetActivateRequest(provider='colab', provider_instance_id=endpoint, remote_root='/content/bms'),
        )
        assert started.id == target_key
        assert started.provider == 'colab'
        assert started.state == 'probing'
        assert started.capabilities['accelerator'] == 'A100'
        assert started.capabilities['scheduling']['partition']['max_vram_mb'] == 24000

        ready = await targets.finish_activation(session, target_key)
        assert ready.id == target_key
        assert ready.provider == 'colab'
        assert ready.state == 'ready'
        assert ready.active is True
        assert ready.host_key_sha256 == 'a' * 64
        assert ready.capabilities['accelerator'] == 'A100'
        assert ready.capabilities['machine_shape'] == 'hm'
        assert ready.capabilities['scheduling']['partition']['max_vram_mb'] == 24000
        assert len(captured_connections) == 1
        assert captured_connections[0].provider == 'colab'
        assert captured_connections[0].colab_endpoint == endpoint

        deactivated = await targets.deactivate_target(session, target_key)
        assert deactivated.active is False
        assert deactivated.state == 'inactive'
        assert deactivated.provider == 'colab'
        assert closed_masters == [endpoint]


# ---------------------------------------------------------------------------
# 5. _prove_pull_endpoint provider dispatch for provider='colab'
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prove_pull_endpoint_supports_colab_and_rejects_drift(db_store, monkeypatch):
    factory, _ = db_store
    endpoint = 'm-s-pull1'
    target_key = f'colab:{endpoint}'
    host = f'8080-{endpoint}.prod.colab.dev'
    attempt_id = 'att-colab-1'
    source_rev = '1' * 40
    source_tree = '2' * 40
    bundle_sha = '3' * 64
    receipt = {
        'attempt_id': attempt_id,
        'execution_target_id': target_key,
        'provider': 'colab',
        'provider_instance_id': endpoint,
        'ssh_host': host,
        'ssh_port': 443,
        'ssh_username': 'root',
        'source_revision': source_rev,
        'source_tree': source_tree,
        'execution_envelope_sha256': bundle_sha,
    }

    async with factory() as session:
        session.add(_make_ready_colab_target(endpoint, accelerator='A100'))
        session.add(Job(
            id='job-pull-colab',
            name='job-pull-colab',
            model_id='boltz2',
            mode='predict',
            params={},
            status='running',
            queue_status='running',
            remote_state='returning',
            execution_target_id=target_key,
            remote_attempt_id=attempt_id,
            nextflow_run_id=f'remote:{attempt_id}',
            execution_source_revision=source_rev,
            execution_source_tree=source_tree,
            execution_bundle_sha256=bundle_sha,
            provenance={'remote_execution_receipt': receipt},
        ))
        await session.commit()

    verified_conns: list[transport.RemoteConnection] = []

    async def fake_verify_runner(conn: transport.RemoteConnection, _target):
        verified_conns.append(conn)

    async def fake_colab_owned(ep: str):
        assert ep == endpoint
        return _discovered_colab(endpoint, host=host, port=443)

    monkeypatch.setattr(colab, 'get_owned_instance', fake_colab_owned)
    monkeypatch.setattr(executor, '_verify_remote_runner', fake_verify_runner)

    async with factory() as session:
        job = await session.get(Job, 'job-pull-colab')
        await executor._prove_pull_endpoint(session, job)
    assert len(verified_conns) == 1
    assert verified_conns[0].provider == 'colab'
    assert verified_conns[0].colab_endpoint == endpoint

    # Endpoint drift must be rejected before SSH verification.
    async def drifted_colab_owned(_ep: str):
        return _discovered_colab(endpoint, host='other-proxy.prod.colab.dev', port=443)

    async def forbid_verify(*_args):
        pytest.fail('SSH runner verification must not run after endpoint drift')

    monkeypatch.setattr(colab, 'get_owned_instance', drifted_colab_owned)
    monkeypatch.setattr(executor, '_verify_remote_runner', forbid_verify)
    async with factory() as session:
        job = await session.get(Job, 'job-pull-colab')
        with pytest.raises(executor.RemoteExecutionError, match='endpoint'):
            await executor._prove_pull_endpoint(session, job)


# ---------------------------------------------------------------------------
# 6. worker.py Colab refresh task lifecycle (configured vs unconfigured)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize('configured', [True, False])
async def test_worker_runtime_colab_inventory_refresh_task_lifecycle(db_store, tmp_path: Path, monkeypatch, configured: bool):
    import worker as bms_worker

    factory, _ = db_store
    events: list[str] = []
    colab_loop_started = asyncio.Event()
    colab_loop_cancelled = asyncio.Event()

    class _DummyWorker:
        def __init__(self, name: str):
            self.name = name

        async def start(self):
            events.append(f'start:{self.name}')

        async def stop(self):
            events.append(f'stop:{self.name}')

    async def _slow_poll(_sf, _stop):
        await asyncio.sleep(60)

    async def _tracked_colab_poll(_sf, stop_event):
        colab_loop_started.set()
        try:
            await stop_event.wait()
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            colab_loop_cancelled.set()
            raise

    invalidated_colab = []
    closed_all_masters = []

    async def _track_invalidate_colab(_session):
        invalidated_colab.append(True)

    async def _track_close_all():
        closed_all_masters.append(True)

    monkeypatch.setattr(bms_worker, '_worker_lock_path', lambda: tmp_path / '.worker.lock')
    monkeypatch.setattr(bms_worker.catalog_authority, 'require', lambda: None)
    monkeypatch.setattr(bms_worker, 'init_db', lambda: asyncio.sleep(0))
    monkeypatch.setattr(bms_worker, 'init_experiment_db', lambda: asyncio.sleep(0))
    monkeypatch.setattr(bms_worker, 'async_session', factory)
    monkeypatch.setattr(bms_worker, 'install_feature_enabled', lambda _k: False)
    monkeypatch.setattr(bms_worker, 'workflow_launches_allowed', lambda: False)
    monkeypatch.setattr(bms_worker, 'invalidate_vast_inventory', lambda _s: asyncio.sleep(0))
    monkeypatch.setattr(bms_worker, 'invalidate_colab_inventory', _track_invalidate_colab)
    monkeypatch.setattr(bms_worker, 'run_vast_inventory_refresh', _slow_poll)
    monkeypatch.setattr(bms_worker, 'run_colab_inventory_refresh', _tracked_colab_poll)
    monkeypatch.setattr(bms_worker.remote_telemetry, 'run', _slow_poll)
    monkeypatch.setattr(bms_worker.colab_client, 'is_configured', lambda: configured)
    monkeypatch.setattr(bms_worker.colab_control_master, 'close_all', _track_close_all)
    monkeypatch.setattr(bms_worker, 'ExternalImportWorker', lambda *a, **k: _DummyWorker('ext'))
    monkeypatch.setattr(bms_worker, 'AnalysisWorker', lambda *a, **k: _DummyWorker('analysis'))

    rt = bms_worker.WorkerRuntime(acquire_lock=True)
    await rt.start()
    try:
        # Colab refresh loop now starts unconditionally so newly added credentials
        # are picked up without restarting the worker.
        assert rt._colab_inventory_task is not None
        assert rt._colab_inventory_task.get_name() == 'colab-inventory-refresh'
        await asyncio.wait_for(colab_loop_started.wait(), timeout=2.0)
        assert bool(invalidated_colab) is configured
    finally:
        await asyncio.wait_for(rt.stop(), timeout=2.0)
    assert rt._colab_inventory_task is None
    assert colab_loop_cancelled.is_set()
    assert closed_all_masters == [True]


# ---------------------------------------------------------------------------
# 7. Universal workflow coverage (R5/C5): ONT nanopore + Boltz2 on Colab
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_universal_workflows_ont_nanopore_and_boltz2_bind_and_reserve_on_colab(db_store, tmp_path: Path, monkeypatch):
    factory, _ = db_store
    endpoint = 'm-s-universal-h100'
    target_key = f'colab:{endpoint}'

    monkeypatch.setattr(bundle, 'current_source_identity', lambda *_a, **_k: ('a' * 40, 'b' * 40))
    monkeypatch.setattr(
        scheduler,
        'read_scheduler_config',
        lambda: {
            'global': {
                'target_vram_fill': 0.90,
                'vram_safety_margin_mb': 0,
                'busy_threshold': 0.95,
                'cooldown_ms': 0,
                'nanopore_vram_fraction': 0.60,
            },
            'overrides': {},
            'concurrency_limits': {},
        },
    )

    async def fake_telemetry(_target):
        return {
            'available': True,
            'observed_at': datetime.now(timezone.utc).isoformat(),
            'gpus': [{
                'index': 0,
                'uuid': 'GPU-COLAB-H100-0',
                'name': 'NVIDIA H100 80GB HBM3',
                'memory_total_mb': 81920,
                'memory_used_mb': 0,
                'utilization': 0,
            }],
            'gpu_processes': [],
        }

    monkeypatch.setattr(targets, 'remote_target_telemetry', fake_telemetry)

    async with factory() as session:
        session.add(_make_ready_colab_target(endpoint, accelerator='H100', gpu_vram_mb=81920))
        await session.commit()
        # Apply GPU partition policy via update_target_partition (atomic json_set):
        # max_vram_mb=40000, reserved_vram_mb=4096, max_concurrent_jobs=2.
        await targets.update_target_partition(
            session,
            target_key,
            TargetPartitionPatchRequest(
                max_vram_mb=40000,
                reserved_vram_mb=4096,
                max_concurrent_jobs=2,
                target_vram_fill=0.90,
            ),
        )

    # 1. Both ONT nanopore (ont_basecall_dna) and Boltz2 bind cleanly via submission_target_fields.
    async with factory() as session:
        ont_fields = await targets.submission_target_fields(session, target_key)
        boltz_fields = await targets.submission_target_fields(session, target_key)
        assert ont_fields == {
            'execution_target_id': target_key,
            'execution_source_revision': 'a' * 40,
            'execution_source_tree': 'b' * 40,
        }
        assert boltz_fields == ont_fields

        ont_job = Job(
            id='ont-colab-1',
            name='ONT DNA Basecall on Colab',
            model_id='nanopore',
            mode='basecall_dna',
            params={'workflow_id': 'ont_basecall_dna'},
            status='queued',
            queue_status='queued',
            paused=False,
            priority=1,
            vram_estimate_mb=12288,
            output_dir=str(tmp_path / 'ont-1'),
            **ont_fields,
        )
        boltz_too_big = Job(
            id='boltz-colab-big',
            name='Boltz2 oversized for partition',
            model_id='boltz2',
            mode='predict',
            params={},
            status='queued',
            queue_status='queued',
            paused=False,
            priority=1,
            vram_estimate_mb=18000,
            output_dir=str(tmp_path / 'boltz-big'),
            **boltz_fields,
        )
        boltz_fits = Job(
            id='boltz-colab-fit',
            name='Boltz2 fits partition',
            model_id='boltz2',
            mode='predict',
            params={},
            status='queued',
            queue_status='queued',
            paused=False,
            priority=1,
            vram_estimate_mb=12000,
            output_dir=str(tmp_path / 'boltz-fit'),
            **boltz_fields,
        )
        boltz_third = Job(
            id='boltz-colab-3rd',
            name='Boltz2 blocked by max_concurrent_jobs',
            model_id='boltz2',
            mode='predict',
            params={},
            status='queued',
            queue_status='queued',
            paused=False,
            priority=1,
            vram_estimate_mb=2000,
            output_dir=str(tmp_path / 'boltz-3rd'),
            **boltz_fields,
        )
        session.add_all([ont_job, boltz_too_big, boltz_fits, boltz_third])
        await session.commit()

    # 2. Reserve ONT nanopore job: nanopore_vram_fraction (0.60) applied to partition max_vram_mb (40000) => 24000 MB!
    async with factory() as session:
        claimed_ont = await _claim_remote_job(session, await session.get(Job, 'ont-colab-1'), gpu_id=0, vram_estimate_mb=12288)
        assert claimed_ont is not None
        ont_row = await session.get(Job, 'ont-colab-1')
        ont_snap = ont_row.provenance['remote_execution_assignment']['admission_snapshot']
        assert ont_snap['required_per_gpu_mb'] == int(40000 * 0.60)

    # 3. Direct _reserve_remote_capacity check for oversized Boltz2 (24000 + 18000 > 40000) -> rejected.
    async with factory() as session:
        target = await session.get(ExecutionTarget, target_key)
        big_job = await session.get(Job, 'boltz-colab-big')
        assert await _reserve_remote_capacity(session, big_job, target, vram_estimate_mb=18000, gpu_ids=[0]) is None
        await session.rollback()

    # 4. Fitting Boltz2 (24000 + 12000 = 36000 <= 40000) -> admitted on colab:<endpoint>.
    async with factory() as session:
        claimed_boltz = await _claim_remote_job(session, await session.get(Job, 'boltz-colab-fit'), gpu_id=0, vram_estimate_mb=12000)
        assert claimed_boltz is not None
        boltz_row = await session.get(Job, 'boltz-colab-fit')
        assert boltz_row.execution_target_id == target_key

    # 5. Third job blocked by partition max_concurrent_jobs=2 even though 4000 MB remains.
    async with factory() as session:
        target = await session.get(ExecutionTarget, target_key)
        third_job = await session.get(Job, 'boltz-colab-3rd')
        assert await _reserve_remote_capacity(session, third_job, target, vram_estimate_mb=2000, gpu_ids=[0]) is None
        await session.rollback()

    # 6. Inactive/unready colab target is rejected by submission_target_fields.
    async with factory() as session:
        inactive_row = _make_ready_colab_target('m-s-inactive')
        inactive_row.active = False
        inactive_row.state = 'inactive'
        session.add(inactive_row)
        await session.commit()
        with pytest.raises(targets.ExecutionTargetError, match='active ready'):
            await targets.submission_target_fields(session, 'colab:m-s-inactive')


@pytest.mark.asyncio
async def test_colab_activate_http_endpoint_and_host_key_unavailable_uses_provider_pin_check(db_store, monkeypatch):
    factory, _ = db_store
    endpoint = 'm-s-pin1'
    target_key = f'colab:{endpoint}'
    instance = _discovered_colab(endpoint, accelerator='T4', machine_shape='standard', gpu_vram_mb=15360)

    async def fake_colab_list():
        return ExecutionTargetInventoryResponse(
            provider='colab',
            available=True,
            credential_configured=True,
            message='refreshed',
            instances=[instance],
        )

    pin_checks: list[transport.RemoteConnection] = []

    async def fail_capture(_conn: transport.RemoteConnection):
        raise transport.RemoteHostKeyUnavailable('Unable to read the remote SSH host key')

    async def record_pin_check(conn: transport.RemoteConnection) -> bool:
        pin_checks.append(conn)
        return True

    monkeypatch.setattr(colab, 'list_owned_instances', fake_colab_list)
    monkeypatch.setattr(providers, 'capture_target_host_key', fail_capture)
    monkeypatch.setattr(providers, 'target_host_key_is_pinned', record_pin_check)

    app = _make_app(factory)
    controller = targets.AttachmentController(factory)
    app.state.attachment_controller = controller
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            resp = await client.post(
                '/api/execution-targets/activate',
                json={'provider': 'colab', 'provider_instance_id': endpoint, 'remote_root': '/content/bms'},
            )
            assert resp.status_code == 202, resp.text
            body = resp.json()
            assert body['id'] == target_key
            assert body['provider'] == 'colab'
            assert body['state'] == 'probing'
        await asyncio.gather(*list(controller.tasks.values()), return_exceptions=True)
    finally:
        await controller.close()

    assert len(pin_checks) == 1
    assert pin_checks[0].provider == 'colab'
    assert pin_checks[0].colab_endpoint == endpoint


@pytest.mark.asyncio
async def test_run_colab_inventory_refresh_loop_invalidates_and_refreshes(db_store, monkeypatch):
    factory, _ = db_store
    endpoint = 'm-s-loop1'
    target_key = f'colab:{endpoint}'
    async with factory() as session:
        session.add(_make_ready_colab_target(
            endpoint,
            partition={'max_vram_mb': 16000, 'reserved_vram_mb': 1024, 'max_concurrent_jobs': 1, 'target_vram_fill': 0.8},
        ))
        await session.commit()

    calls = 0

    async def fake_list():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise colab.ColabInventoryError('temporary outage')
        return ExecutionTargetInventoryResponse(
            provider='colab',
            available=True,
            credential_configured=True,
            message='ok',
            instances=[_discovered_colab(endpoint, accelerator='H100', machine_shape='hm', host=f'8080-{endpoint}.prod.colab.dev', port=443)],
        )

    monkeypatch.setattr(colab, 'is_configured', lambda: True)
    monkeypatch.setattr(colab, 'list_owned_instances', fake_list)
    stop = asyncio.Event()
    delays: list[int] = []

    async def fake_wait(seconds: int):
        delays.append(seconds)
        if len(delays) == 1:
            async with factory() as check:
                row = await check.get(ExecutionTarget, target_key)
                assert row.provider_metadata['inventory']['status'] == 'unknown'
                assert row.provider_metadata['partition']['max_vram_mb'] == 16000
        if len(delays) == 2:
            stop.set()

    await targets.run_colab_inventory_refresh(factory, stop, wait=fake_wait)
    assert delays == [60, 60]
    async with factory() as check:
        row = await check.get(ExecutionTarget, target_key)
        assert row.provider_metadata['inventory']['status'] == 'complete'
        assert row.provider_metadata['inventory']['present'] is True
        assert row.provider_metadata['partition']['max_vram_mb'] == 16000

