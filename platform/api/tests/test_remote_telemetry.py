import asyncio
from collections import deque
from datetime import datetime
import json
import time
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from database import Base, ExecutionTarget
from services.remote_execution import telemetry as mod, targets, telemetry_probe


def target():
    return ExecutionTarget(id='vast:8', provider='vast', provider_instance_id='8', active=True, state='ready',
        host='example.test', port=22, username='root', remote_root='/opt/biomodstack',
        host_key_sha256='a'*64, activated_at=datetime.utcnow(),
        provider_metadata={'inventory': {'status': 'complete', 'present': True, 'running': True,
                                         'checked_at': datetime.utcnow().isoformat()}},
        capabilities={}, pricing={}, created_at=datetime.utcnow(), updated_at=datetime.utcnow())


def fixture(t=100):
    return {'worker_time': t, 'gpus': [dict(index=i, uuid=f'GPU-{i}', name='Eight GPU fixture',
        utilization=30, memory_total_mb=24000, memory_used_mb=1000, temperature=None, power_draw_w=90) for i in range(8)],
        'cpu': {'scope': 'cgroup', 'allocated_cores': 8, 'usage_seconds': t * 4},
        'ram': {'limit_bytes': 2**35, 'used_bytes': 2**30}, 'disk': {'free_bytes': 2**39, 'total_bytes': 2**40},
        'network': {'eth0': {'rx_bytes': t*1024, 'tx_bytes': t*2048}}}


def entry():
    return {'history': deque(maxlen=361), 'failures': 0, 'due': 0}


@pytest.mark.asyncio
async def test_eight_gpu_payload_incremental_fresh_admission_and_expiry(monkeypatch):
    store = mod.RemoteTelemetry(); worker = target(); state = entry()
    store.entries[mod.identity(worker)] = state
    async def remote(*args, **kwargs):
        assert kwargs['timeout'] == 15
        assert kwargs['establishment_timeout'] == 30
        assert args[1] == ['python3', '-', '/opt/biomodstack']
        return SimpleNamespace(stdout=json.dumps(fixture()))
    monkeypatch.setattr(mod, 'run_remote', remote)
    monkeypatch.setattr(mod, 'remote_telemetry', store)
    await store.collect(worker, state)
    first = store.read(worker)
    assert first['available'] and len(first['gpus']) == 8
    assert first['payload_bytes'] < 4096
    assert isinstance(first['collection_duration_ms'], (int, float)) and first['collection_duration_ms'] >= 0
    assert store.read(worker, first['cursor'])['history'] == []
    assert (await targets.remote_target_telemetry(worker))['available']
    assert len(store.read(worker, 'different:1')['history']) == 1
    seq, stamp, sample = state['history'][-1]
    state['history'][-1] = (seq, stamp-21, sample)
    assert not (await targets.remote_target_telemetry(worker))['available']
    state['history'][-1] = (seq, stamp-3601, sample)
    assert not store.read(worker)['history']
    print('eight_gpu_measurement', first['payload_bytes'], first['collection_duration_ms'])


@pytest.mark.asyncio
async def test_missing_vram_never_authorizes_admission(monkeypatch):
    store = mod.RemoteTelemetry(); worker = target(); state = entry()
    store.entries[mod.identity(worker)] = state
    async def remote(*args, **kwargs):
        raw = fixture(); raw['gpus'][0]['memory_used_mb'] = None
        return SimpleNamespace(stdout=json.dumps(raw))
    monkeypatch.setattr(mod, 'run_remote', remote)
    monkeypatch.setattr(mod, 'remote_telemetry', store)
    await store.collect(worker, state)
    assert not (await targets.remote_target_telemetry(worker))['available']
    worker.host = 'new.example.test'
    assert not store.read(worker)['available']


@pytest.mark.asyncio
@pytest.mark.parametrize('timeouts,command_stamp', [(3, True), (4, False)])
async def test_collection_initial_plus_three_retries_publish_once(monkeypatch, timeouts, command_stamp):
    from copy import deepcopy
    from datetime import timezone

    store = mod.RemoteTelemetry(); worker = target(); state = entry()
    store.entries[mod.identity(worker)] = state
    monkeypatch.setattr(mod, 'remote_telemetry', store)
    clock = [100.0]
    monkeypatch.setattr(mod.time, 'monotonic', lambda: clock[0])
    wall = datetime(2026, 1, 1, tzinfo=timezone.utc)
    class ClockDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return wall
    monkeypatch.setattr(mod, 'datetime', ClockDateTime)

    async def seed(*args, **kwargs):
        return SimpleNamespace(stdout=json.dumps(fixture(100)), command_started=100.0)
    monkeypatch.setattr(mod, 'run_remote', seed)
    await store.collect(worker, state)
    before = deepcopy(state)
    calls = 0
    async def remote(*args, **kwargs):
        nonlocal calls
        calls += 1
        assert kwargs['timeout'] == 15
        assert kwargs['establishment_timeout'] == 30
        assert kwargs['input_bytes'] == mod.PROBE
        # No intermediate failure, counter reset, history or scheduling mutation.
        assert state == before
        assert store.sequence == 1
        current = await targets.remote_target_telemetry(worker)
        assert current['available'] == (clock[0] - 100 <= mod.FRESH_SECONDS)
        clock[0] += 15
        if calls <= timeouts:
            raise mod.RemoteExecutionTimeout('transient command timeout')
        return SimpleNamespace(stdout=json.dumps(fixture(110)),
                               command_started=clock[0] - 1 if command_stamp else None)
    monkeypatch.setattr(mod, 'run_remote', remote)
    await store.collect(worker, state)
    # Three retries AFTER the initial attempt: four attempts maximum.
    assert calls == min(timeouts + 1, 4)
    assert store.sequence == 2 and len(state['history']) == 2
    _, stamp, sample = state['history'][-1]
    admission = await targets.remote_target_telemetry(worker)
    if timeouts == 4:
        assert state['failures'] == 1 and state['raw'] is None
        assert state['due'] == clock[0] + 20
        assert sample['error'] and 'timed out' in sample['error'].lower()
        assert not admission['available'] and admission['gpus'] == []
    else:
        expected_stamp = clock[0] - (1 if command_stamp else 15)
        assert stamp == expected_stamp
        assert (datetime.fromisoformat(sample['observed_at']) - wall).total_seconds() == expected_stamp - 100
        assert state['raw'] == fixture(110) and state['failures'] == 0
        assert state['due'] == 100 + 10
        assert sample['cpu']['utilization'] == 50
        assert sample['network'][0]['rx_bytes_per_second'] == 1024
        assert admission['available'] and len(admission['gpus']) == 8


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['authentication', 'parse'])
async def test_non_command_timeout_failures_are_not_retried(monkeypatch, failure):
    store = mod.RemoteTelemetry(); worker = target(); state = entry()
    calls = 0
    async def remote(*args, **kwargs):
        nonlocal calls
        calls += 1
        if failure == 'authentication':
            raise mod.RemoteConnectionError('authentication failed')
        return SimpleNamespace(stdout='{')
    monkeypatch.setattr(mod, 'run_remote', remote)
    await store.collect(worker, state)
    assert calls == 1 and state['failures'] == 1
    assert state['raw'] is None and len(state['history']) == 1
    sample = state['history'][-1][2]
    assert not sample['available']
    assert sample['error'] and ('ssh' in sample['error'].lower() if failure == 'authentication' else 'failed' in sample['error'].lower())


@pytest.mark.asyncio
async def test_background_singleflight_slow_failure_and_many_viewers(tmp_path, monkeypatch):
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path}/telemetry.db')
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(target()); await session.commit()
    store = mod.RemoteTelemetry(); stop = asyncio.Event(); started = asyncio.Event(); release = asyncio.Event()
    calls = 0
    async def remote(*args, **kwargs):
        nonlocal calls
        calls += 1; started.set(); await release.wait()
        raise TimeoutError('fixture slow SSH')
    monkeypatch.setattr(mod, 'run_remote', remote)
    monkeypatch.setattr(mod, 'remote_telemetry', store)
    task = asyncio.create_task(store.run(factory, stop))
    try:
        await asyncio.wait_for(started.wait(), 2)
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from database import get_session
        from routers.execution_targets import router
        app = FastAPI()
        app.include_router(router, prefix='/api/execution-targets')
        async def session_dependency():
            async with factory() as session:
                yield session
        app.dependency_overrides[get_session] = session_dependency
        async def viewer():
            async with AsyncClient(transport=ASGITransport(app), base_url='http://fixture') as client:
                response = await client.get('/api/execution-targets/active/telemetry')
                assert response.status_code == 200
                return response.json()
        values = await asyncio.wait_for(asyncio.gather(*[viewer() for _ in range(8)]), 1)
        assert all(not value['available'] for value in values)
        await asyncio.sleep(1.1)  # another owner tick while SSH remains in flight
        assert calls == 1
        release.set()
        await asyncio.sleep(0.01)
        state = next(iter(store.entries.values()))
        assert state['failures'] == 1
        assert state['due'] - time.monotonic() > 15
        async with factory() as session:
            value = await asyncio.wait_for(targets.active_remote_telemetry(session), 0.5)
        assert value['error'] and not value['available'] and 'fixture slow SSH' not in value['error']
        assert calls == 1
    finally:
        stop.set(); release.set(); await task; await engine.dispose()
    assert not store.entries


def test_probe_one_gpu_command_missing_optional_values(monkeypatch):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(stdout='0, GPU-0, fixture, 24000, 500, N/A, N/A, N/A, [N/A]\n')
    monkeypatch.setattr(telemetry_probe.subprocess, 'run', run)
    result = telemetry_probe.snapshot('/definitely/not/present')
    assert len(calls) == 1 and calls[0][0] == 'nvidia-smi'
    assert result['gpus'][0]['utilization'] is None
    assert result['gpus'][0]['power_limit_w'] is None
    assert result['disk'] == {}
    assert len(json.dumps(result)) < 65536


def test_vm_probe_does_not_measure_only_ssh_session(monkeypatch):
    original = telemetry_probe.read
    def read(path):
        assert str(path) != '/proc/self/cgroup'
        return original(path)
    monkeypatch.setattr(telemetry_probe, 'read', read)
    monkeypatch.setattr(telemetry_probe.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout=''))
    result = telemetry_probe.snapshot('/tmp')
    assert result['cpu']['scope'] in ('host', 'cgroup')
    assert result['cpu']['allocated_cores'] > 0


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [None, 'response-race'])
async def test_process_attribution_is_same_boot_attempt_and_survives_sample_readback(tmp_path, monkeypatch, change):
    import os
    attempt = tmp_path/'attempts'/'attempt-one'; attempt.mkdir(parents=True)
    pid = os.getpid()
    boot = telemetry_probe.read('/proc/sys/kernel/random/boot_id')
    ticks = telemetry_probe.process_identity(pid)[1]
    state = dict(job_id='job-one', attempt_id='attempt-one', boot_id=boot,
        workflow_pid=pid, workflow_start_ticks=ticks, generation=2, continuation_lease_id='retry-one')
    (attempt/'status.json').write_text(json.dumps(state))
    (attempt/'execution-envelope.json').write_text(json.dumps(dict(job_id='job-one',
        attempt_id='attempt-one', execution_target_id='vast:8')))
    def query(argv, **kwargs):
        assert '--query-compute-apps=gpu_uuid,pid,used_gpu_memory' in argv
        if change == 'response-race':
            (attempt/'status.json').write_text(json.dumps(dict(state, generation=3)))
        return SimpleNamespace(stdout=f'GPU-0, {pid}, 700\n')
    monkeypatch.setattr(telemetry_probe.subprocess, 'run', query)
    processes = telemetry_probe.gpu_processes(tmp_path)
    if change:
        assert processes == []
    else:
        assert processes == [dict(job_id='job-one', attempt_id='attempt-one', execution_target_id='vast:8',
            boot_id=boot, generation=2, continuation_lease_id='retry-one', gpu_uuid='GPU-0',
            pid=pid, memory_used_mb=700)]
    raw = dict(fixture(), gpu_processes=processes)
    async def remote(*args, **kwargs): return SimpleNamespace(stdout=json.dumps(raw))
    monkeypatch.setattr(mod, 'run_remote', remote)
    owner = mod.RemoteTelemetry(); worker = target(); value = entry()
    owner.entries[mod.identity(worker)] = value
    await owner.collect(worker, value)
    assert owner.read(worker, include_history=False)['gpu_processes'] == processes
