"""Regressions for compact remote scheduler reads, zero-churn waiting cycles, and MSA polling serialization."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, Job
from services.gpu_orchestrator import GPUOrchestrator, _claim_remote_job
from services.remote_execution import targets


@pytest_asyncio.fixture
async def db_factory(tmp_path):
    db_path = tmp_path / 'sched.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield engine, factory
    finally:
        await engine.dispose()


def _seed_target_and_jobs(now: datetime, *, active_claims: int = 1, waiting_jobs: int = 15):
    big_artifacts = [
        {'name': f'support-python/venv/file_{i:05d}.py', 'sha256': f'{i:064x}', 'size_bytes': 128}
        for i in range(500)
    ]
    target = ExecutionTarget(
        id='colab:test-g4',
        provider='colab',
        provider_instance_id='test-g4',
        name='Test G4',
        state='ready',
        active=True,
        host='colab-runtime',
        port=443,
        username='root',
        remote_root='/opt/biomodstack',
        host_key_sha256='a' * 64,
        capabilities={
            'gpu_count': 1,
            'gpu_name': 'G4',
            'gpu_vram_mb': 98304,
            'runner_sha256': 'b' * 64,
            'nextflow_launcher_sha256': 'c' * 64,
            'critical_runtime': {'state': 'verified', 'artifacts': big_artifacts},
        },
        provider_metadata={
            'inventory': {
                'status': 'complete',
                'present': True,
                'running': True,
                'checked_at': now.isoformat(),
            },
            'partition': {
                'max_vram_mb': None,
                'reserved_vram_mb': 0,
                'max_concurrent_jobs': 1,
                'target_vram_fill': None,
            },
            'managed_boot_id': str(uuid.uuid4()),
            'critical_runtime_manifest': {'artifacts': big_artifacts},
            'managed_inventory': {'manifests': [{'artifacts': big_artifacts}], 'observation': {'releases': [{'artifacts': big_artifacts}]}},
        },
    )
    jobs = []
    for idx in range(active_claims):
        jid = f'active-job-{idx}'
        jobs.append(Job(
            id=jid,
            name=jid,
            model_id='protenix',
            mode='predict',
            status='running',
            queue_status='running',
            paused=False,
            execution_target_id=target.id,
            assigned_gpu=0,
            assigned_gpus=[0],
            vram_estimate_mb=8000,
            params={'sequence': 'M' * 40},
            provenance={
                'remote_execution_assignment': {
                    'policy': 'vram_packing',
                    'lease_id': f'lease-{idx}',
                    'execution_target_id': target.id,
                    'root_job_id': jid,
                    'gpu_indices': [0],
                    'claimed_at': (now - timedelta(minutes=5)).isoformat() + 'Z',
                }
            },
        ))
    for idx in range(waiting_jobs):
        jid = f'queued-job-{idx:03d}'
        jobs.append(Job(
            id=jid,
            name=jid,
            model_id='protenix',
            mode='predict',
            status='queued',
            queue_status='queued',
            remote_state='waiting_remote_capacity',
            error_message='Waiting for available target placement and resource capacity',
            paused=False,
            execution_target_id=target.id,
            vram_estimate_mb=8000,
            params={'sequence': 'M' * 40},
            provenance={},
        ))
    return target, jobs


@pytest.mark.asyncio
async def test_process_cycle_avoids_full_target_load_and_noop_writes_when_full(db_factory, monkeypatch):
    engine, factory = db_factory
    now = datetime.utcnow()
    target, jobs = _seed_target_and_jobs(now, active_claims=1, waiting_jobs=15)
    async with factory() as session:
        session.add(target)
        session.add_all(jobs)
        await session.commit()

    async def fake_telemetry(t):
        return {
            'available': True,
            'observed_at': now.isoformat() + 'Z',
            'gpus': [{'index': 0, 'uuid': 'GPU-0', 'name': 'G4', 'memory_total_mb': 98304, 'memory_used_mb': 12000, 'utilization': 50}],
        }

    monkeypatch.setattr(targets, 'remote_target_telemetry', fake_telemetry)
    monkeypatch.setattr('services.remote_execution.bundle.current_source_identity', lambda: ('a' * 40, 'b' * 40))
    monkeypatch.setattr('services.remote_execution.prestaging.is_remote_prestage_enabled', lambda: False)

    full_loads = []
    sql_updates = []

    def on_target_load(obj, ctx):
        full_loads.append(obj.id)

    def on_sql(conn, cursor, statement, parameters, context, executemany):
        stmt = statement.strip().upper()
        if stmt.startswith('UPDATE '):
            sql_updates.append(stmt)

    event.listen(ExecutionTarget, 'load', on_target_load)
    event.listen(engine.sync_engine, 'before_cursor_execute', on_sql)
    try:
        orch = GPUOrchestrator(
            db_session_factory=factory,
            get_gpu_stats_fn=lambda: [],
            launch_nextflow_job_fn=lambda **kw: None,
            poll_interval=3.0,
        )
        await orch._process_cycle()
    finally:
        event.remove(ExecutionTarget, 'load', on_target_load)
        event.remove(engine.sync_engine, 'before_cursor_execute', on_sql)

    assert full_loads == [], f'Scheduler loaded full ExecutionTarget ORM rows: {full_loads}'
    assert sql_updates == [], f'Full target waiting cycle issued unexpected UPDATEs: {sql_updates}'


@pytest.mark.asyncio
async def test_claim_remote_job_skips_target_update_when_full_and_claims_when_free(db_factory, monkeypatch):
    engine, factory = db_factory
    now = datetime.utcnow()
    target, jobs = _seed_target_and_jobs(now, active_claims=1, waiting_jobs=1)
    async with factory() as session:
        session.add(target)
        session.add_all(jobs)
        await session.commit()

    telemetry = {
        'available': True,
        'observed_at': now.isoformat() + 'Z',
        'gpus': [{'index': 0, 'uuid': 'GPU-0', 'name': 'G4', 'memory_total_mb': 98304, 'memory_used_mb': 12000, 'utilization': 50}],
    }
    monkeypatch.setattr('services.remote_execution.bundle.current_source_identity', lambda: ('a' * 40, 'b' * 40))

    target_updates = []
    def on_sql(conn, cursor, statement, parameters, context, executemany):
        if statement.strip().upper().startswith('UPDATE EXECUTION_TARGETS'):
            target_updates.append(statement)

    event.listen(engine.sync_engine, 'before_cursor_execute', on_sql)
    try:
        async with factory() as session:
            qjob = await session.get(Job, 'queued-job-000')
            res = await _claim_remote_job(
                session,
                qjob,
                gpu_id=0,
                gpu_ids=[0],
                vram_estimate_mb=8000,
                admission_snapshot={'telemetry': telemetry},
                current_source=('a' * 40, 'b' * 40),
            )
            assert res is None
            assert target_updates == []

            # Release active claim -> now claiming succeeds and updates target mutex once
            active_job = await session.get(Job, 'active-job-0')
            prov = dict(active_job.provenance)
            prov['remote_execution_assignment'] = {**prov['remote_execution_assignment'], 'released_at': now.isoformat() + 'Z'}
            active_job.provenance = prov
            await session.commit()

            res2 = await _claim_remote_job(
                session,
                qjob,
                gpu_id=0,
                gpu_ids=[0],
                vram_estimate_mb=8000,
                admission_snapshot={'telemetry': telemetry},
                current_source=('a' * 40, 'b' * 40),
            )
            assert res2 is not None
            assert len(target_updates) == 1
    finally:
        event.remove(engine.sync_engine, 'before_cursor_execute', on_sql)


def test_msa_preparation_serializes_active_polling_drains_orphan_and_preserves_submitting_fail_closed(tmp_path, monkeypatch):
    import biomodstack_msa_api as msa_api
    from services import msa_preparation, msa_provider_setup

    state_root = tmp_path / 'controller'
    state_root.mkdir()
    cache_root = tmp_path / 'msa_cache'
    cred = tmp_path / 'ns.key'
    cred.write_text('dummy-key', encoding='utf-8')

    monkeypatch.setenv('BMS_MSA_API_STATE_ROOT', str(state_root))
    monkeypatch.setenv('BMS_NEUROSNAP_MAX_CONCURRENT', '1')
    monkeypatch.setattr(msa_provider_setup, 'cache_root', lambda: cache_root)
    monkeypatch.setattr(msa_provider_setup, 'credential_file', lambda: cred)

    seq_a = 'ACDEFGHIKLMNPQRSTVWY' * 2
    seq_b = 'WYVTSRQPNMLKIHGFEDCA' * 2
    params = {'msa_provider': 'neurosnap_api'}
    settings = msa_provider_setup.provider_settings(params)
    ident_a, digest_a = msa_api.MSAClient()._identity([seq_a], 'neurosnap_api', settings)
    entry_a = cache_root / 'neurosnap_api' / digest_a
    entry_a.mkdir(parents=True)

    active_file = state_root / 'neurosnap_api-active.json'
    binding_a = {'request_digest': digest_a, 'cache_entry': str(entry_a), 'role': 'unpaired'}

    # Case 1: active polling ticket owned by live sibling -> PendingMSA (never fatal ReconciliationRequired)
    (entry_a / 'state.json').write_text(json.dumps({
        'identity': ident_a,
        'request_digest': digest_a,
        'tickets': {'unpaired': {'phase': 'polling', 'remote_id': 'job-123'}},
    }), encoding='utf-8')
    active_file.write_text(json.dumps(binding_a), encoding='utf-8')
    msa_preparation._mark_provider_poll_inflight('neurosnap_api', digest_a)
    try:
        with pytest.raises(msa_api.PendingMSA, match='serialized'):
            msa_preparation.prepare_model_msa(sequences=[seq_b], params=params)
    finally:
        msa_preparation._clear_provider_poll_inflight('neurosnap_api', {digest_a})

    # Case 2: orphaned polling ticket (after restart) -> drains orphan, clears active.json, runs seq_b
    calls = []
    def fake_prepare_msa(**kwargs):
        if kwargs.get('cache_only'):
            raise msa_api.MSACacheMiss()
        calls.append(kwargs['sequences'])
        if kwargs['sequences'] == [seq_a]:
            active_file.write_text('null', encoding='utf-8')
            return {'provider': 'neurosnap_api', 'request_digest': digest_a, 'artifacts': [], 'provenance': {}, 'cache_hit': False}
        return {'provider': 'neurosnap_api', 'request_digest': 'b' * 64, 'artifacts': [], 'provenance': {}, 'cache_hit': False}

    monkeypatch.setattr(msa_api, 'prepare_msa', fake_prepare_msa)
    res = msa_preparation.prepare_model_msa(sequences=[seq_b], params=params)
    assert calls == [[seq_a], [seq_b]]
    assert res['request_digest'] == 'b' * 64

    # Case 3: ambiguous submitting ticket (no durable remote_id) -> still fails closed with ReconciliationRequired
    (entry_a / 'state.json').write_text(json.dumps({
        'identity': ident_a,
        'request_digest': digest_a,
        'tickets': {'unpaired': {'phase': 'submitting'}},
    }), encoding='utf-8')
    active_file.write_text(json.dumps(binding_a), encoding='utf-8')
    def real_conflict(**kwargs):
        if kwargs.get('cache_only'):
            raise msa_api.MSACacheMiss()
        raise msa_api.ReconciliationRequired('another provider operation is pending; reconcile it first')

    monkeypatch.setattr(msa_api, 'prepare_msa', real_conflict)
    with pytest.raises(msa_api.ReconciliationRequired, match='another provider operation is pending'):
        msa_preparation.prepare_model_msa(sequences=[seq_b], params=params)


def test_msa_preparation_allows_parallel_neurosnap_up_to_cap_and_drains_orphan_at_cap(tmp_path, monkeypatch):
    import biomodstack_msa_api as msa_api
    from services import msa_preparation, msa_provider_setup

    state_root = tmp_path / 'controller'
    state_root.mkdir()
    cache_root = tmp_path / 'msa_cache'
    cred = tmp_path / 'ns.key'
    cred.write_text('dummy-key', encoding='utf-8')
    cred.chmod(0o600)

    monkeypatch.setenv('BMS_MSA_API_STATE_ROOT', str(state_root))
    monkeypatch.setenv('BMS_NEUROSNAP_MAX_CONCURRENT', '2')
    monkeypatch.setattr(msa_provider_setup, 'cache_root', lambda: cache_root)
    monkeypatch.setattr(msa_provider_setup, 'credential_file', lambda: cred)

    seq_a = 'ACDEFGHIKLMNPQRSTVWY' * 2
    seq_b = 'WYVTSRQPNMLKIHGFEDCA' * 2
    seq_c = 'MNPQRSTVWYACDEFGHIKL' * 2
    params = {'msa_provider': 'neurosnap_api'}
    settings = msa_provider_setup.provider_settings(params)
    client = msa_api.MSAClient()
    ident_a, digest_a = client._identity([seq_a], 'neurosnap_api', settings)
    ident_b, digest_b = client._identity([seq_b], 'neurosnap_api', settings)
    entry_a = cache_root / 'neurosnap_api' / digest_a
    entry_b = cache_root / 'neurosnap_api' / digest_b
    entry_a.mkdir(parents=True)
    entry_b.mkdir(parents=True)

    active_file = state_root / 'neurosnap_api-active.json'
    binding_a = {'request_digest': digest_a, 'cache_entry': str(entry_a), 'role': 'unpaired'}
    binding_b = {'request_digest': digest_b, 'cache_entry': str(entry_b), 'role': 'unpaired'}
    (entry_a / 'state.json').write_text(json.dumps({
        'identity': ident_a, 'request_digest': digest_a,
        'tickets': {'unpaired': {'phase': 'polling', 'remote_id': 'job-a'}},
    }), encoding='utf-8')
    (entry_b / 'state.json').write_text(json.dumps({
        'identity': ident_b, 'request_digest': digest_b,
        'tickets': {'unpaired': {'phase': 'polling', 'remote_id': 'job-b'}},
    }), encoding='utf-8')

    # Case 1: 1 active slot (< cap=2) -> seq_b runs immediately without blocking
    msa_api.save_active_bindings(active_file, {digest_a: binding_a})
    calls = []
    def fake_prepare_msa(**kwargs):
        if kwargs.get('cache_only'):
            raise msa_api.MSACacheMiss()
        calls.append(kwargs['sequences'])
        if kwargs['sequences'] == [seq_b]:
            msa_api.save_active_bindings(active_file, {digest_a: binding_a})
        return {'provider': 'neurosnap_api', 'request_digest': 'ok', 'artifacts': [], 'provenance': {}, 'cache_hit': False}

    monkeypatch.setattr(msa_api, 'prepare_msa', fake_prepare_msa)
    msa_preparation._mark_provider_poll_inflight('neurosnap_api', digest_a)
    try:
        res = msa_preparation.prepare_model_msa(sequences=[seq_b], params=params)
        assert res['request_digest'] == 'ok'
        assert calls == [[seq_b]]

        # Case 2: 2 live active slots (== cap=2) -> seq_c raises PendingMSA
        msa_api.save_active_bindings(active_file, {digest_a: binding_a, digest_b: binding_b})
        msa_preparation._mark_provider_poll_inflight('neurosnap_api', digest_b)
        with pytest.raises(msa_api.PendingMSA, match='serialized'):
            msa_preparation.prepare_model_msa(sequences=[seq_c], params=params)

        # Case 3: 1 live + 1 orphaned polling slot (== cap=2) -> drains orphan seq_b then runs seq_c
        msa_preparation._clear_provider_poll_inflight('neurosnap_api', {digest_b})
        calls.clear()
        res = msa_preparation.prepare_model_msa(sequences=[seq_c], params=params)
        assert calls == [[seq_b], [seq_c]]
        assert res['request_digest'] == 'ok'
    finally:
        msa_preparation._clear_provider_poll_inflight('neurosnap_api', {digest_a, digest_b})

    # Case 4: 2 ambiguous submitting slots (== cap=2) -> fail closed with ReconciliationRequired
    for entry, ident, digest in ((entry_a, ident_a, digest_a), (entry_b, ident_b, digest_b)):
        (entry / 'state.json').write_text(json.dumps({
            'identity': ident, 'request_digest': digest,
            'tickets': {'unpaired': {'phase': 'submitting'}},
        }), encoding='utf-8')
    msa_api.save_active_bindings(active_file, {digest_a: binding_a, digest_b: binding_b})
    def fail_conflict(**kwargs):
        if kwargs.get('cache_only'):
            raise msa_api.MSACacheMiss()
        raise msa_api.ReconciliationRequired('another provider operation is pending; reconcile it first')

    monkeypatch.setattr(msa_api, 'prepare_msa', fail_conflict)
    with pytest.raises(msa_api.ReconciliationRequired, match='another provider operation is pending'):
        msa_preparation.prepare_model_msa(sequences=[seq_c], params=params)
