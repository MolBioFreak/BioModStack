"""Launch-owned input/task authority, persisted before scientific execution."""
import copy
import json

import pytest
from database import Job
from services import nextflow
from test_core_protein_candidates import setup, job

KEY = 'boltz_launch_authority'


@pytest.mark.asyncio
@pytest.mark.parametrize('batch,primary', [(False, 'AAA:AA:A'), (True, ''), (True, 'WWWW')])
async def test_real_launcher_commits_authority_before_adapter_handoff(tmp_path, monkeypatch, batch, primary):
    import database
    factory, engine = await setup(tmp_path)
    try:
        async with factory() as session:
            current = job(tmp_path)
            current.model_id, current.mode = 'boltz2', 'predict'
            current.params = {'sequence': primary, 'sequence_name': 'sample', 'boltz_use_msa': False}
            if batch:
                current.params.update(num_parallel_jobs=2, sequence_batch_entries=[
                    dict(name='alpha', sequence='ACDE'), dict(name='beta', sequence='FGHI')])
            current.status = 'queued'
            session.add(current)
            await session.commit()
        monkeypatch.setattr(database, 'async_session', factory)
        monkeypatch.setattr(nextflow, 'configured_lane', lambda **kwargs: None)
        monkeypatch.setattr(nextflow, 'transient_workflow_runner_mode', lambda: False)
        monkeypatch.setattr(nextflow, 'workflow_adapter_enabled', lambda: True)
        async def prepare(params):
            return params, []
        async def cpu(*args):
            return None
        monkeypatch.setattr(nextflow, 'prepare_boltzgen_params_for_launch', prepare)
        monkeypatch.setattr(nextflow, '_resolve_dynamic_gpu_cpu_share', cpu)
        observed = []
        def boundary(**kwargs):
            import sqlite3
            # Independent connection, not the launcher's in-memory ORM object.
            with sqlite3.connect(tmp_path / 'test.db') as connection:
                value = connection.execute('SELECT provenance FROM jobs WHERE id=?', ('job',)).fetchone()
            authority = json.loads(value[0])[KEY]
            observed.append(authority)
            return {'accepted': True, 'run_id': '123'}
        monkeypatch.setattr(nextflow, 'launch_via_workflow_adapter', boundary)
        await nextflow.launch_nextflow_job('job', 'boltz2', 'predict', current.params, str(tmp_path))
        assert len(observed) == 1
        assert {task['namespace']: task['metadata']['producer_sequence'] for task in observed[0]['tasks']} == (
            {'sample_001_alpha': 'ACDE', 'sample_002_beta': 'FGHI'} if batch else {'sample': primary})
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize('damage', ['caller_sequence', 'caller_samples', 'typed_boolean', 'typed_count'])
async def test_launch_rejects_untrusted_or_untyped_settings(tmp_path, damage):
    factory, engine = await setup(tmp_path)
    try:
        async with factory() as session:
            current = job(tmp_path)
            current.model_id, current.mode = 'boltz2', 'predict'
            current.params = {'sequence': 'AAAA', 'sequence_name': 'sample', 'boltz_use_msa': False}
            if damage == 'typed_boolean':
                current.params['boltz_use_msa'] = 'true'
            if damage == 'typed_count':
                current.params['boltz_diffusion_samples'] = True
            session.add(current)
            await session.commit()
            supplied = dict(current.params)
            if damage == 'caller_sequence':
                supplied['sequence'] = 'CCCC'
            if damage == 'caller_samples':
                supplied['boltz_diffusion_samples'] = 2
            command = nextflow.build_nextflow_command('boltz2', 'predict', supplied, str(tmp_path), job_id='job')
            with pytest.raises(ValueError, match='persisted|typed'):
                await nextflow._persist_boltz_launch_authority(session, current, command)
            assert KEY not in current.provenance
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_launch_persists_exact_resolved_roster_and_resume_controls(tmp_path):
    factory, engine = await setup(tmp_path)
    try:
        async with factory() as session:
            current = job(tmp_path)
            current.model_id = 'boltz2'
            current.mode = 'predict'
            current.params = {'sequence': 'AAA:AA:A', 'sequence_name': 'sample', 'num_parallel_jobs': 2, 'use_msa': False}
            session.add(current)
            await session.commit()
            command = nextflow.build_nextflow_command(current.model_id, current.mode, current.params, str(tmp_path), job_id=current.id)
            owner = getattr(nextflow, '_persist_boltz_launch_authority', None)
            assert callable(owner), 'launch must persist authoritative tasks before producer execution'
            transport = await owner(session, current, command)
            expected = copy.deepcopy(current.provenance[KEY])
            assert [task['namespace'] for task in expected['tasks']] == ['sample_job0', 'sample_job1']
            assert all(task['metadata']['producer_sequence'] == 'AAA:AA:A' for task in expected['tasks'])
            assert '--boltz_launch_authority_path' in transport
            assert await owner(session, current, command) == transport
            assert current.provenance[KEY] == expected
            current.params = dict(current.params, sequence='AAAA')
            changed = nextflow.build_nextflow_command(current.model_id, current.mode, current.params, str(tmp_path), job_id=current.id)
            with pytest.raises(ValueError, match='attempt.*changed'):
                await owner(session, current, changed)
            assert current.provenance[KEY] == expected
            current.retry_count += 1
            await owner(session, current, changed)
            assert current.provenance[KEY]['attempt'] != expected['attempt']
        async with factory() as session:
            loaded = await session.get(Job, 'job')
            assert loaded.provenance[KEY]['tasks'][0]['metadata']['producer_sequence'] == 'AAAA'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_launch_complex_file_snapshot_rejects_same_attempt_mutation(tmp_path):
    factory, engine = await setup(tmp_path)
    source = tmp_path / 'input.json'
    source.write_text(json.dumps({'components': [{'type': 'protein', 'sequence': 'AAAA', 'id': 'A'}]}))
    try:
        async with factory() as session:
            current = job(tmp_path)
            current.model_id, current.mode = 'boltz2', 'complex'
            current.params = {'complex_json_path': str(source), 'sequence_name': 'sample', 'use_msa': False}
            session.add(current)
            await session.commit()
            owner = getattr(nextflow, '_persist_boltz_launch_authority', None)
            assert callable(owner), 'launch must snapshot mutable file bytes before execution'
            command = nextflow.build_nextflow_command('boltz2', 'complex', current.params, str(tmp_path), job_id='job')
            await owner(session, current, command)
            before = copy.deepcopy(current.provenance[KEY])
            source.write_text(source.read_text().replace('AAAA', 'CCCC'))
            with pytest.raises(ValueError, match='attempt.*changed'):
                await owner(session, current, command)
            assert current.provenance[KEY] == before
    finally:
        await engine.dispose()


def test_request_digest_strips_only_runtime_bookkeeping_keys():
    from services.boltz_launch_authority import RUNTIME_BOOKKEEPING_KEYS, request_digest
    from services.execution_ownership import attach_scheduler_gpu_assignment

    assert RUNTIME_BOOKKEEPING_KEYS == frozenset({
        'execution_attempts',
        'cancellation_receipt',
        '_global_resource_admission',
        '_global_dispatch_authority',
        'resource_usage_receipts',
    })
    base = attach_scheduler_gpu_assignment({
        'sequence': 'AAA:AA:A',
        'sequence_name': 'sample',
        'boltz_use_msa': False,
        'boltz_sampling_steps': 200,
    }, 0)
    with_bookkeeping = dict(
        base,
        execution_attempts=[{'lane': 'development', 'state': 'started', 'attempt': 1}],
        cancellation_receipt={'state': 'none'},
        _global_resource_admission={'canonical_job_id': 'job', 'gpu_index': 0},
        _global_dispatch_authority={'canonical_job_id': 'job', 'gpu_index': 0},
        resource_usage_receipts=[{'job_id': 'job', 'dispatch': {'gpu_index': 0}}],
    )
    assert request_digest(with_bookkeeping) == request_digest(base)
    assert request_digest(dict(base, boltz_sampling_steps=201)) != request_digest(base)
    assert request_digest(dict(base, gpu_id=1)) != request_digest(base)
    other_gpu = attach_scheduler_gpu_assignment({
        'sequence': 'AAA:AA:A',
        'sequence_name': 'sample',
        'boltz_use_msa': False,
        'boltz_sampling_steps': 200,
    }, 1)
    assert request_digest(other_gpu) != request_digest(base)


@pytest.mark.asyncio
async def test_transient_handoff_bookkeeping_preserves_authority_and_rejects_science_mutation(tmp_path):
    from services.boltz_launch_authority import request_digest
    from services.execution_ownership import attach_scheduler_gpu_assignment

    factory, engine = await setup(tmp_path)
    try:
        async with factory() as session:
            current = job(tmp_path)
            current.model_id, current.mode = 'boltz2', 'predict'
            current.params = attach_scheduler_gpu_assignment({
                'sequence': 'AAA:AA:A',
                'sequence_name': 'sample',
                'boltz_use_msa': False,
                'boltz_sampling_steps': 200,
            }, 0)
            session.add(current)
            await session.commit()
            command = nextflow.build_nextflow_command(
                current.model_id, current.mode, current.params, str(tmp_path), job_id=current.id,
            )
            transport = await nextflow._persist_boltz_launch_authority(session, current, command)
            sealed = copy.deepcopy(current.provenance[KEY])
            assert sealed['request_sha256'] == request_digest(current.params)

            current.params = dict(
                current.params,
                execution_attempts=[
                    {'lane': 'development', 'generation': 1, 'attempt': 1, 'state': 'started'},
                ],
                resource_usage_receipts=[
                    {'job_id': current.id, 'dispatch': {'gpu_index': 0, 'gpu_uuid': 'GPU-test'}},
                ],
                _global_resource_admission={'canonical_job_id': current.id, 'gpu_index': 0},
                _global_dispatch_authority={'canonical_job_id': current.id, 'gpu_index': 0},
                cancellation_receipt={'state': 'none'},
            )
            assert await nextflow._persist_boltz_launch_authority(session, current, command) == transport
            assert current.provenance[KEY] == sealed
            assert request_digest(current.params) == sealed['request_sha256']

            current.params = dict(current.params, boltz_sampling_steps=201)
            mutated = nextflow.build_nextflow_command(
                current.model_id, current.mode, current.params, str(tmp_path), job_id=current.id,
            )
            with pytest.raises(ValueError, match='Boltz same-attempt input authority changed'):
                await nextflow._persist_boltz_launch_authority(session, current, mutated)
            assert current.provenance[KEY] == sealed
    finally:
        await engine.dispose()


def _local_publication_job(tmp_path, *, user_gpu=None):
    from services.execution_ownership import attach_scheduler_gpu_assignment
    from test_boltz_scientific_persistence import job as pub_job, publication

    publication(tmp_path, sequence=True)
    path = tmp_path / 'fixture_launch.json'
    params = json.loads(path.read_text())
    params['boltz_sampling_steps'] = 200
    if user_gpu is not None:
        params['gpu_id'] = user_gpu
    path.write_text(json.dumps(attach_scheduler_gpu_assignment(params, 0)))
    current = pub_job(tmp_path)
    current.execution_target_id = None
    current.remote_attempt_id = None
    current.assigned_gpu = 0
    return current


def test_verified_publication_allows_transient_bookkeeping_and_rejects_science_mutation(tmp_path):
    from services.boltz_launch_authority import request_digest
    from services.boltz_scientific_persistence import _verified_publication

    current = _local_publication_job(tmp_path)
    sealed = copy.deepcopy(current.provenance[KEY])
    before, receipt = _verified_publication(current, tmp_path)
    current.params = dict(
        current.params,
        execution_attempts=[{'lane': 'development', 'attempt': 1, 'state': 'completed'}],
        resource_usage_receipts=[{'job_id': current.id, 'dispatch': {'gpu_index': 0}}],
        _global_resource_admission={'canonical_job_id': current.id, 'gpu_index': 0},
        _global_dispatch_authority={'canonical_job_id': current.id, 'gpu_index': 0},
        cancellation_receipt={'state': 'none'},
    )
    assert request_digest(current.params) == sealed['request_sha256']
    after, returned = _verified_publication(current, tmp_path)
    assert after == before and returned == receipt
    assert current.provenance[KEY] == sealed

    current.params = dict(current.params, boltz_sampling_steps=201)
    with pytest.raises(ValueError, match='Boltz launch authority job/input binding changed'):
        _verified_publication(current, tmp_path)


@pytest.mark.parametrize('user_gpu', [None, 3])
def test_local_completed_job_after_gpu_release_passes_verified_publication(tmp_path, user_gpu):
    from services.boltz_scientific_persistence import _verified_publication
    from services.execution_ownership import release_scheduler_gpu_assignment

    current = _local_publication_job(tmp_path, user_gpu=user_gpu)
    sealed = copy.deepcopy(current.provenance[KEY])
    before, receipt = _verified_publication(current, tmp_path)
    current.status = 'completed'
    current.queue_status = 'completed'
    current.params = dict(
        release_scheduler_gpu_assignment(current.params),
        execution_attempts=[{'lane': 'development', 'attempt': 1, 'state': 'completed'}],
    )
    released = copy.deepcopy(current.params)
    after, returned = _verified_publication(current, tmp_path)
    assert after == before and returned == receipt
    assert current.params == released
    assert current.provenance[KEY] == sealed

    # When local terminal cleanup also clears assigned_gpu, retained local completion state still verifies.
    current.assigned_gpu = None
    with pytest.raises(ValueError, match='Boltz launch authority job/input binding changed'):
        _verified_publication(current, tmp_path)
    current.params = dict(
        released,
        resource_usage_receipts=[{'job_id': current.id, 'dispatch': {'gpu_index': 0}}],
    )
    after_receipt, returned_receipt = _verified_publication(current, tmp_path)
    assert after_receipt == before and returned_receipt == receipt


@pytest.mark.parametrize('damage', [
    'science', 'input', 'user_gpu', 'wrong_assigned_gpu',
    'bool_assigned_gpu', 'negative_assigned_gpu', 'foreign_receipt_job_id',
])
def test_local_completed_released_job_rejects_tampering(tmp_path, damage):
    from services.boltz_scientific_persistence import _verified_publication
    from services.execution_ownership import release_scheduler_gpu_assignment

    current = _local_publication_job(tmp_path)
    current.status = 'completed'
    current.queue_status = 'completed'
    current.params = release_scheduler_gpu_assignment(current.params)
    if damage == 'science':
        current.params['boltz_sampling_steps'] = 201
    elif damage == 'input':
        current.params['sequence_input'] = 'CCC'
    elif damage == 'user_gpu':
        current.params['gpu_id'] = 0
    elif damage == 'wrong_assigned_gpu':
        current.assigned_gpu = 1
    elif damage == 'bool_assigned_gpu':
        current.assigned_gpu = True
    elif damage == 'negative_assigned_gpu':
        current.assigned_gpu = -1
    elif damage == 'foreign_receipt_job_id':
        current.assigned_gpu = None
        current.params['resource_usage_receipts'] = [{'job_id': 'other', 'dispatch': {'gpu_index': 0}}]
    with pytest.raises(ValueError, match='Boltz launch authority job/input binding changed'):
        _verified_publication(current, tmp_path)


async def _complete_local_boltz_via_runner(
    tmp_path,
    monkeypatch,
    *,
    user_gpu=None,
    initial_state='planned',
    release_in_nextflow=True,
):
    import database
    import workflow_job_runner as runner
    from services import execution_ownership as ownership
    from services.boltz_scientific_persistence import _verified_publication
    from services.result_ingester import ingest_job_results

    current = _local_publication_job(tmp_path, user_gpu=user_gpu)
    sealed = copy.deepcopy(current.provenance[KEY])
    before, receipt = _verified_publication(current, tmp_path)
    unit = ownership.deterministic_unit_name('development', current.id, 1)
    attempt_receipt = ownership.planned_execution_attempt(
        lane='development',
        job_id=current.id,
        generation=1,
        attempt=1,
        unit=unit,
        owner_nonce='nonce-boltz',
        request_fingerprint_value='fp-boltz',
    )
    if initial_state == 'started':
        attempt_receipt.update({
            'state': 'started',
            'invocation_id': 'inv-boltz',
            'started_at': ownership.utc_timestamp(),
        })
    current.params = ownership.append_execution_attempt(current.params, attempt_receipt)
    current.nextflow_run_id = unit
    current.status = 'running'
    current.queue_status = 'running'
    current.pinned_gpu = None

    factory, engine = await setup(tmp_path)
    async with factory() as session:
        session.add(current)
        await session.commit()

    monkeypatch.setenv('BMS_WORKFLOW_ADAPTER_LANE', 'development')
    monkeypatch.setenv('BMS_STATE_DIR', str(tmp_path / 'state'))
    monkeypatch.setenv('BMS_DB_PATH', str(tmp_path / 'test.db'))
    monkeypatch.setenv('BMS_WORK', str(tmp_path / 'work'))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_TRANSIENT_WORKFLOW_UNIT', '1')
    monkeypatch.setenv('BMS_TRANSIENT_WORKFLOW_UNIT_NAME', unit)
    monkeypatch.setenv('BMS_TRANSIENT_WORKFLOW_OWNER_NONCE', 'nonce-boltz')
    monkeypatch.setenv('INVOCATION_ID', 'inv-boltz')
    monkeypatch.setattr(database, 'async_session', factory)
    monkeypatch.setattr('paths.get_analysis_cache_dir', lambda: tmp_path / 'analysis_cache')
    monkeypatch.setattr('services.analysis_runs.get_analysis_cache_dir', lambda: tmp_path / 'analysis_cache')
    monkeypatch.setattr(
        runner,
        'show_unit_properties',
        lambda *_args: ownership.UnitProperties(
            'active', 'running', '', '42', '0', 'success',
            ownership.workflow_slice_for_lane('development'), 'inv-boltz',
        ),
    )

    async def fake_launch(**kwargs):
        async with factory() as session:
            row = await session.get(Job, kwargs['job_id'])
            assert row is not None
            assert await ingest_job_results(row.id, kwargs['output_dir'], session) == 1
            row.status = 'completed'
            row.queue_status = 'completed'
            if release_in_nextflow:
                row.params = ownership.release_scheduler_gpu_assignment(row.params)
                row.assigned_gpu = None
            await session.commit()

    monkeypatch.setattr(nextflow, 'launch_nextflow_job', fake_launch)
    rc = await runner.run_workflow_job(current.id, 'development')
    assert rc == 0
    return factory, engine, sealed, before, receipt, unit


@pytest.mark.asyncio
@pytest.mark.parametrize('user_gpu', [None, 3])
@pytest.mark.parametrize('initial_state,release_in_nextflow', [
    ('planned', True),
    ('started', True),
    ('started', False),
])
async def test_local_boltz_completion_via_runner_allows_structure_readback_without_409(
    tmp_path, monkeypatch, user_gpu, initial_state, release_in_nextflow,
):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select
    from database import Design, get_session
    from routers.designs import get_pae_data, router as designs_router
    from services import execution_ownership as ownership
    from services.boltz_scientific_persistence import _verified_publication

    factory, engine, sealed, before, receipt, unit = await _complete_local_boltz_via_runner(
        tmp_path,
        monkeypatch,
        user_gpu=user_gpu,
        initial_state=initial_state,
        release_in_nextflow=release_in_nextflow,
    )
    try:
        async with factory() as session:
            reloaded = await session.get(Job, 'job')
            design = (await session.execute(select(Design).where(Design.job_id == 'job'))).scalar_one()
            assert reloaded is not None
            assert reloaded.status == 'completed'
            assert reloaded.assigned_gpu is None
            assert reloaded.pinned_gpu is None
            assert ownership.SCHEDULER_GPU_ASSIGNMENT_PARAM not in reloaded.params
            assert reloaded.params.get('gpu_id') == user_gpu
            assert 'resource_usage_receipts' not in reloaded.params
            assert '_global_dispatch_authority' not in reloaded.params
            latest = ownership.latest_execution_attempt(reloaded.params)
            assert latest is not None
            assert latest['state'] == 'completed'
            assert latest['unit'] == unit
            assert latest['assigned_gpu'] == 0
            assert reloaded.provenance[KEY] == sealed

            after, returned = _verified_publication(reloaded, tmp_path)
            assert after == before and returned == receipt

            app = FastAPI()
            app.include_router(designs_router, prefix='/designs')

            async def _dep():
                yield session

            app.dependency_overrides[get_session] = _dep
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                resp = await client.get(f'/designs/{design.id}/pdb')
                assert resp.status_code == 200, resp.text
                assert resp.content == before[design.name]['snapshots']['structure']

            pae = await get_pae_data(design.id, 200, session)
            assert pae.status == 'ok'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize('damage', [
    'science', 'input', 'user_gpu', 'wrong_attempt_gpu', 'bool_attempt_gpu',
    'negative_attempt_gpu', 'foreign_attempt_unit', 'mismatched_run_id',
    'planned_attempt_state', 'failed_attempt_state', 'missing_invocation_id',
    'wrong_attempt_schema', 'stale_prior_attempt_only',
])
async def test_local_completed_runner_attempt_gpu_rejects_tampering(tmp_path, monkeypatch, damage):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select
    from database import Design, get_session
    from routers.designs import router as designs_router
    from services import execution_ownership as ownership
    from services.boltz_scientific_persistence import _verified_publication

    factory, engine, _sealed, _before, _receipt, unit = await _complete_local_boltz_via_runner(
        tmp_path, monkeypatch,
    )
    try:
        async with factory() as session:
            reloaded = await session.get(Job, 'job')
            design = (await session.execute(select(Design).where(Design.job_id == 'job'))).scalar_one()
            params = copy.deepcopy(reloaded.params)
            latest = params[ownership.EXECUTION_ATTEMPTS_PARAM][-1]
            if damage == 'science':
                params['boltz_sampling_steps'] = 201
            elif damage == 'input':
                params['sequence_input'] = 'CCC'
            elif damage == 'user_gpu':
                params['gpu_id'] = 0
            elif damage == 'wrong_attempt_gpu':
                latest['assigned_gpu'] = 1
            elif damage == 'bool_attempt_gpu':
                latest['assigned_gpu'] = True
            elif damage == 'negative_attempt_gpu':
                latest['assigned_gpu'] = -1
            elif damage == 'foreign_attempt_unit':
                foreign = ownership.deterministic_unit_name('development', 'other-job', 1)
                latest['unit'] = foreign
                reloaded.nextflow_run_id = foreign
            elif damage == 'mismatched_run_id':
                reloaded.nextflow_run_id = ownership.deterministic_unit_name('development', 'job', 2)
            elif damage == 'planned_attempt_state':
                latest['state'] = 'planned'
            elif damage == 'failed_attempt_state':
                latest['state'] = 'failed'
            elif damage == 'missing_invocation_id':
                latest['invocation_id'] = ''
            elif damage == 'wrong_attempt_schema':
                latest['schema'] = 'bms.workflow-execution-attempt.v0'
            elif damage == 'stale_prior_attempt_only':
                second = dict(latest, attempt=2, generation=2,
                              unit=ownership.deterministic_unit_name('development', 'job', 2))
                second.pop('assigned_gpu', None)
                params[ownership.EXECUTION_ATTEMPTS_PARAM].append(second)
                reloaded.nextflow_run_id = second['unit']
            reloaded.params = params
            await session.commit()

            with pytest.raises(ValueError, match='Boltz launch authority job/input binding changed'):
                _verified_publication(reloaded, tmp_path)

            app = FastAPI()
            app.include_router(designs_router, prefix='/designs')

            async def _dep():
                yield session

            app.dependency_overrides[get_session] = _dep
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                resp = await client.get(f'/designs/{design.id}/pdb')
                assert resp.status_code == 409
                assert resp.json()['detail'] == 'invalid_scientific_structure_binding'
    finally:
        await engine.dispose()
