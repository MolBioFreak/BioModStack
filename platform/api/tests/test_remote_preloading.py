import asyncio
from datetime import datetime
from dataclasses import replace
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from database import Base, ExecutionTarget, Job, get_session
from component_runtime import NativeInvocation, SourceIdentity, GeneratedInput
from routers.execution_targets import router
from services.remote_execution import preloading as p
from services.remote_execution.contracts import PreloadRequest
from services.remote_execution.progress import preload_idle_clause
from services.remote_execution.targets import deactivate_target, ExecutionTargetError


def saved_invocation(command=('nextflow', '--saved', '17')):
    return replace(NativeInvocation.capture(model_id='boltz2', mode='predict',
        command=tuple(command), requested={'science': 17}, effective={'science': 17},
        native_parameters={'science': 17}, entrypoint='test.nf',
        generated_inputs=(GeneratedInput('inputs/generated.json', b'{"science":17}'),)),
        source_identity=SourceIdentity('a' * 40, 'b' * 40))


def test_compile_recipe_uses_real_compiler_without_biological_files(tmp_path, monkeypatch):
    from services import nextflow
    import json
    identity = SourceIdentity('a' * 40, 'b' * 40)
    monkeypatch.setattr(SourceIdentity, 'from_checkout', classmethod(lambda cls, root: identity))
    monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: 'nextflow')
    monkeypatch.setattr('services.gpu_config.read_scheduler_config', lambda: {})
    params = {'complex_components': [{'type': 'protein', 'id': 'A', 'sequence': 'ACDEFG'}],
              'protenix_use_msa': False}
    job = SimpleNamespace(id='recipe', model_id='protenix', mode='complex', params=params,
        child_output_dir=None, output_dir=str(tmp_path / 'not-materialized'), provenance={},
        execution_source_revision=identity.revision, execution_source_tree=identity.tree)
    collected = []
    command = p.compile_recipe(job, native_invocations=collected)
    assert len(collected) == 1
    invocation = collected[0]
    assert tuple(command) == invocation.command
    assert invocation.source_identity == identity
    assert json.loads(invocation.requested_json) == params
    assert invocation.native_parameters['protenix_use_msa'] is False
    assert [item.relative_path for item in invocation.generated_inputs] == ['complex_definition.json']
    assert invocation.generated_inputs[0].payload == json.dumps(
        {'components': params['complex_components']}, indent=2).encode('utf-8')
    digest = p.recipe_digest(job)
    job.provenance = {'remote_execution_receipt': {'state': 'running', 'boot_id': 'boot'},
        'remote_execution_assignment': {'policy': 'vram_packing', 'lease_id': 'active'}}
    during_run = []
    assert p.compile_recipe(job, native_invocations=during_run) == command
    assert during_run == collected
    assert p.recipe_digest(job) == digest
    # A real scientific setting still changes both the compiled invocation and
    # the preload recipe identity, without materializing any biological files.
    job.params = dict(params, complex_components=[{'type': 'protein', 'id': 'A', 'sequence': 'ACDEFGH'}])
    changed = []
    p.compile_recipe(job, native_invocations=changed)
    assert changed != collected
    assert p.recipe_digest(job) != digest
    assert not list(tmp_path.iterdir())


def test_prewarm_plan_rejects_invocation_source_before_assets(tmp_path, monkeypatch):
    from services.remote_execution import cache
    monkeypatch.setattr(cache, 'get_code_root', lambda: tmp_path)
    monkeypatch.setattr(cache, 'current_source_identity', lambda repo: ('a' * 40, 'b' * 40))
    def forbidden(*args, **kwargs):
        pytest.fail('Source mismatch must fail before dependency or asset work')
    monkeypatch.setattr(cache, 'compile_remote_dependencies', forbidden)
    monkeypatch.setattr(cache, '_staged_source_archive', forbidden)
    invocation = replace(saved_invocation(), source_identity=SourceIdentity('c' * 40, 'b' * 40))
    with pytest.raises(ValueError, match='source identity'):
        cache._prewarm_plan(SimpleNamespace(model_id='boltz2', mode='predict'),
            list(invocation.command), 'a' * 40, 'b' * 40, tmp_path,
            native_invocation=invocation)
    assert not list(tmp_path.iterdir())


@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.sqlite'}")
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(p, 'current_source_identity', lambda: ('a'*40, 'b'*40))
    def compile_saved(job, *, native_invocations=None):
        invocation = saved_invocation(['nextflow', '--saved', str(job.params['science'])])
        if native_invocations is not None:
            native_invocations.append(invocation)
        return list(invocation.command)
    monkeypatch.setattr(p, 'compile_recipe', compile_saved)
    async with factory() as s:
        s.add(Job(id='recipe', name='recipe', model_id='boltz2', mode='predict',
            params={'science':17}, status='completed', queue_status='completed', output_dir='/managed/results/recipe'))
        s.add(ExecutionTarget(id='vast:1', provider='vast', provider_instance_id='1',
            active=True, state='ready', host='host', port=22, username='root', host_key_sha256='c'*64,
            provider_metadata={'inventory':{'status':'complete','present':True,'running':True,
                'checked_at':datetime.utcnow().isoformat()}}))
        await s.commit()
    yield factory
    await engine.dispose()


async def settle(controller):
    await asyncio.gather(*list(controller.tasks.values()))


@pytest.mark.asyncio
async def test_mounted_post_only_progress_and_no_job_mutation(store):
    gate = asyncio.Event()
    reached = asyncio.Event()
    calls = []
    async def prewarm(**kw):
        calls.append(kw)
        await kw['progress']({'phase':'transferring','artifact':'containers/pytorch_frustratometer.sif',
            'message':'Uploading containers/pytorch_frustratometer.sif'})
        reached.set()
        await gate.wait()
        await kw['check_fence']()
        return {'source_revision':'a'*40,'source_tree':'b'*40,'artifacts':[]}
    controller = p.PreloadController(store, prewarm=prewarm)
    app = FastAPI()
    app.include_router(router, prefix='/execution-targets')
    app.state.preload_controller = controller
    async def session():
        async with store() as s:
            yield s
    app.dependency_overrides[get_session] = session
    async with store() as s:
        before = p.recipe_digest(await s.get(Job,'recipe'))
    async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
        assert (await client.get('/execution-targets')).status_code == 200
        assert calls == []
        assert (await client.post('/execution-targets/vast:1/preload',json={'job_id':'recipe','path':'/etc/passwd'})).status_code == 422
        result = await client.post('/execution-targets/vast:1/preload',json={'job_id':'recipe'})
        assert result.status_code == 202, result.text
        await reached.wait()
        rows = (await client.get('/execution-targets')).json()
        assert rows[0]['preload']['artifact'] == 'containers/pytorch_frustratometer.sif'
        assert (await client.post('/execution-targets/vast:1/preload',json={'job_id':'recipe'})).status_code == 409
        async with store() as s:
            with pytest.raises(ExecutionTargetError):
                await deactivate_target(s,'vast:1')
            from sqlalchemy import update
            claimed = await s.execute(update(ExecutionTarget).where(ExecutionTarget.id=='vast:1',preload_idle_clause()).values(leased_job_id='other'))
            assert claimed.rowcount == 0
            await s.rollback()
        gate.set()
        await settle(controller)
        rows = (await client.get('/execution-targets')).json()
        assert rows[0]['preload']['phase'] == 'source_download_ready'
        assert rows[0]['preload']['message'] == 'Downloads complete'
    async with store() as s:
        assert p.recipe_digest(await s.get(Job,'recipe')) == before
        assert (await s.get(ExecutionTarget,'vast:1')).leased_job_id is None
    assert calls[0]['command'] == ['nextflow','--saved','17']
    assert calls[0]['native_invocation'].command == tuple(calls[0]['command'])
    assert calls[0]['native_invocation'].native_parameters == {'science': 17}


@pytest.mark.asyncio
async def test_completion_fails_closed_on_authority_change(store):
    async def prewarm(**kw):
        async with store() as s:
            target = await s.get(ExecutionTarget,'vast:1')
            target.host = 'new-host'
            await s.commit()
        return {'source_revision':'a'*40,'source_tree':'b'*40}
    controller = p.PreloadController(store,prewarm=prewarm)
    async with store() as s: await controller.start(s,'vast:1',PreloadRequest(job_id='recipe'))
    await settle(controller)
    async with store() as s:
        assert (await s.get(ExecutionTarget,'vast:1')).provider_metadata['preload']['phase'] == 'recovery_blocked'


@pytest.mark.asyncio
async def test_restart_marks_interruption_and_explicit_retry(store):
    async def prewarm(**kw):
        raise RuntimeError('secret-bearing stderr must not be projected')
    controller = p.PreloadController(store,prewarm=prewarm)
    async with store() as s: await controller.start(s,'vast:1',PreloadRequest(job_id='recipe'))
    await settle(controller)
    async with store() as s:
        row = await s.get(ExecutionTarget,'vast:1')
        metadata = dict(row.provider_metadata)
        metadata['preload'] = {**metadata['preload'],'phase':'transferring'}
        row.provider_metadata = metadata
        old = metadata['preload']['operation_id']
        await s.commit()
    restarted = p.PreloadController(store,prewarm=prewarm)
    await restarted.recover()
    assert not restarted.tasks
    async with store() as s:
        row = await s.get(ExecutionTarget,'vast:1')
        assert row.provider_metadata['preload']['phase'] == 'recovery_blocked'
        assert 'restart' in row.provider_metadata['preload']['message']
        with pytest.raises(ExecutionTargetError):
            await restarted.start(s,'vast:1',PreloadRequest(job_id='recipe'))
    async def confirmed_quiescence(connection, operation_id):
        assert operation_id == old
        return True
    restarted.quiesce = confirmed_quiescence
    async with store() as s:
        response = await restarted.cancel(s, 'vast:1', old)
        assert response.preload.phase == 'cancelled'
        response = await restarted.start(s,'vast:1',PreloadRequest(job_id='recipe'))
        assert response.preload.operation_id != old
    await settle(restarted)


@pytest.mark.asyncio
async def test_pending_return_without_lease_allows_preload_and_detach(store):
    async with store() as s:
        job = await s.get(Job, 'recipe')
        job.execution_target_id = 'vast:1'
        job.status = 'awaiting_input'
        job.awaiting_stage = 'remote_results'
        job.remote_state = 'results_available'
        await s.commit()
    async def prewarm(**kw):
        return {'source_revision': 'a'*40, 'source_tree': 'b'*40}
    controller = p.PreloadController(store, prewarm=prewarm)
    async with store() as s:
        await controller.start(s, 'vast:1', PreloadRequest(job_id='recipe'))
    await settle(controller)
    async with store() as s:
        with pytest.raises(ExecutionTargetError, match='unpulled remote results'):
            await deactivate_target(s, 'vast:1')
        assert (await deactivate_target(s, 'vast:1', force=True)).active is False
        assert (await s.get(Job, 'recipe')).status == 'awaiting_input'


def test_workflow_selection_preserves_legacy_and_rejects_acquisition():
    from pydantic import ValidationError
    from schemas import JobCreate
    from services.remote_execution.contracts import ProvisionSelection, WorkflowProvisionSelection
    from services.remote_execution.cache import validate_workflow_provision_authority
    assert ProvisionSelection(kind='image', model_id='protenix').model_dump() == {
        'kind': 'image', 'model_id': 'protenix'}
    request = JobCreate(name='Unsaved', model_id='protenix', mode='predict',
        params={'input_path': '/managed/input.pdb', 'reference': {'sha256': 'a'*64, 'source_path': '/managed/input.pdb'}})
    selection = WorkflowProvisionSelection(kind='workflow', workflow_request=request)
    validate_workflow_provision_authority(selection.workflow_request.params)
    for params in ({'bcp_container_path': '/etc/passwd'}, {'runtime_assets': []},
                   {'stages': [{'image_sha256': 'a'*64}]}, {'command': ['sh']}):
        with pytest.raises(ValueError, match='server-owned'):
            validate_workflow_provision_authority(params)
    with pytest.raises(ValidationError):
        WorkflowProvisionSelection(kind='workflow', workflow_request=request, acquisition_url='https://invalid')


def test_workflow_preview_forwards_shared_plan_and_scrubs_worker_manifest(tmp_path, monkeypatch):
    import json
    from services import nextflow
    from services.remote_execution import cache, managed_inventory as mi
    from services.remote_execution.contracts import WorkflowProvisionSelection
    selection = WorkflowProvisionSelection(kind='workflow', workflow_request=dict(
        name='Unsaved', model_id='protenix', mode='predict', params={'sequence': 'ACDE'}))
    plan = nextflow.build_selected_execution_plan(model_id='protenix', mode='predict',
        entrypoint='workflows/structure_prediction.nf', requested={'science': 17},
        effective={'science': 17}, native_parameters={'science': 17},
        source_identity=SourceIdentity('a'*40, 'b'*40))
    invocation = SimpleNamespace(model_id='protenix', mode='predict',
        source_identity=plan.source_identity, native_parameters={'science': 17},
        effective_json=plan.effective_json, execution_plan=plan)
    compiled = []
    def compile_request(request):
        compiled.append(request)
        return invocation
    asset = tmp_path / 'model.pt'
    asset.write_bytes(b'controlled dependency fixture')
    def runtime_assets(model, mode, params, *, include_support, selected_plan, publication, resolved):
        assert selected_plan is plan
        assert (model, mode, params, include_support) == ('protenix', 'predict', {'science': 17}, False)
        return [(asset, 'weights/model.pt'), (asset, 'weights/model.pt')]
    monkeypatch.setattr(nextflow, 'compile_workflow_provision_request', compile_request)
    monkeypatch.setattr(cache, '_runtime_assets', runtime_assets)
    monkeypatch.setattr(cache, 'current_source_identity', lambda: ('a'*40, 'b'*40))
    target = SimpleNamespace(id='target', host='worker', port=22, username='root',
        remote_root='/worker', host_key_sha256='e'*64)
    preview, entries = cache.independent_preview(selection, target)
    assert compiled == [selection.workflow_request]
    assert len(entries) == 1
    assert preview.effective_params == {'science': 17}
    assert preview.plan_sha256 == plan.plan_sha256
    assert preview.asset_states[0].state == 'unknown'
    assert preview.transfer_bytes == asset.stat().st_size
    assert preview.storage_bytes == asset.stat().st_size
    manifest = mi.manifest_for(selection, entries, ('a'*40, 'b'*40))
    assert manifest['selection']['kind'] == 'workflow'
    assert len(manifest['selection']['model_id']) == 64
    wire = json.dumps(manifest)
    assert 'ACDE' not in wire and 'workflow_request' not in wire and 'sequence' not in wire
    assert [path.name for path in tmp_path.iterdir()] == ['model.pt']


@pytest.mark.asyncio
@pytest.mark.parametrize('quiet', [False, True])
async def test_cancel_retains_artifact_evidence_and_blocks_until_quiescent(store, quiet):
    reached = asyncio.Event()
    receipt = dict(name='weights/verified.pt', sha256='d'*64, size_bytes=4)
    async def prewarm(**kw):
        await kw['progress'](dict(phase='transferring', artifact='weights/pending.pt', message='Transferring',
            artifact_progress=[dict(receipt, state='verified'),
                dict(name='weights/pending.pt', sha256='e'*64, size_bytes=7, state='transferring')]))
        reached.set()
        await asyncio.Event().wait()
    observed = []
    async def quiesce(connection, operation_id):
        observed.append(operation_id)
        return quiet
    controller = p.PreloadController(store, prewarm=prewarm, quiesce=quiesce)
    async with store() as session:
        response = await controller.start(session, 'vast:1', PreloadRequest(job_id='recipe'))
    await reached.wait()
    operation = response.preload.operation_id
    async with store() as session:
        response = await controller.cancel(session, 'vast:1', operation)
        assert response.preload.phase == ('cancelled' if quiet else 'recovery_blocked')
        assert response.preload.recovery_required is (not quiet)
        assert response.preload.cancel_requested
        assert response.preload.sequence >= 3
        assert response.preload.artifact_summary.model_dump() == dict(
            total_count=2, verified_count=1, total_bytes=11, verified_bytes=4)
        from services.remote_execution.targets import artifact_page
        page = await artifact_page(session, 'vast:1', operation_id=operation, collection='progress')
        assert [row.state for row in page.items] == ['verified', 'interrupted']
        if not quiet:
            with pytest.raises(ExecutionTargetError):
                await controller.start(session, 'vast:1', PreloadRequest(job_id='recipe'))
    assert observed and all(value == operation for value in observed)
    assert not controller.tasks
    await controller.close()


def shared_remote_job(identifier, *, status='running'):
    return Job(id=identifier, name=identifier, model_id='boltz2', mode='predict', params={},
        status=status, queue_status=status, execution_target_id='vast:1',
        remote_attempt_id=f'{identifier}-attempt', remote_state='running', assigned_gpu=0,
        provenance={'remote_execution_assignment': {'schema': 'bms.remote-execution-assignment.v1',
            'policy': 'vram_packing', 'lease_id': f'{identifier}-lease', 'root_job_id': identifier,
            'execution_target_id': 'vast:1', 'gpu_indices': [0],
            'claimed_at': datetime.utcnow().isoformat()}})


@pytest.mark.asyncio
async def test_shared_job_progress_is_independent_and_exact_claim_fenced(store):
    from services.remote_execution.progress import publish_job_progress
    from services.remote_execution.targets import target_status, get_target, _target_response
    from services.remote_execution.executor import _release_remote_target_lease
    async with store() as session:
        session.add_all([shared_remote_job('shared-a'), shared_remote_job('shared-b')])
        await session.commit()
    async with store() as stale:
        a = await stale.get(Job, 'shared-a')
        b = await stale.get(Job, 'shared-b')
        assert await publish_job_progress(stale, a, phase='running', artifact=None, message='A running')
        assert await publish_job_progress(stale, b, phase='transferring', artifact=None, message='B staging')
        status = await target_status(stale, 'vast:1')
        assert set(status.active_job_ids) == {'shared-a', 'shared-b'}
        assert {row.job_id: row.message for row in status.job_progress} == {
            'shared-a': 'A running', 'shared-b': 'B staging'}
        assert status.capabilities['scheduling']['policy'] == 'vram_packing'
        assert status.capabilities['scheduling']['new_work_ready'] is True
        assert 'max_concurrent_root_attempts' not in status.capabilities['scheduling']
        details = _target_response(await get_target(stale, 'vast:1'), details=True)
        assert set(details.active_job_ids) == set(status.active_job_ids)
        await stale.rollback()
    # A delayed callback cannot publish under a replaced lease of the same attempt.
    async with store() as stale:
        a = await stale.get(Job, 'shared-a')
        async with store() as writer:
            current = await writer.get(Job, 'shared-a')
            current.provenance = {**current.provenance, 'remote_execution_assignment': {
                **current.provenance['remote_execution_assignment'], 'lease_id': 'replacement'}}
            await writer.commit()
        assert not await publish_job_progress(stale, a, phase='running', artifact=None, message='Stale A')
    async with store() as session:
        a = await session.get(Job, 'shared-a')
        await _release_remote_target_lease(session, a)
        await session.commit()
        status = await target_status(session, 'vast:1')
        assert status.active_job_ids == ['shared-b']
        assert [(row.job_id, row.message) for row in status.job_progress] == [('shared-b', 'B staging')]
        metadata = (await get_target(session, 'vast:1')).provider_metadata
        assert 'shared-a' not in metadata.get('job_progress', {})
        assert metadata['job_progress']['shared-b']['message'] == 'B staging'


@pytest.mark.asyncio
async def test_shared_claim_not_progress_preserves_maintenance_exclusion(store):
    from services.remote_execution.claims import has_target_claims, target_idle_clause
    from services.remote_execution.executor import _release_remote_target_lease
    from services.remote_execution.targets import list_targets
    from sqlalchemy import update
    async def prewarm(**kwargs):
        return {'source_revision': 'a'*40, 'source_tree': 'b'*40, 'artifacts': []}
    controller = p.PreloadController(store, prewarm=prewarm)
    async with store() as session:
        a, b = shared_remote_job('shared-a', status='running'), shared_remote_job('shared-b', status='running')
        session.add_all([a, b])
        await session.commit()
        assert await has_target_claims(session, 'vast:1')
        assert (await list_targets(session))[0].progress is None
        assert set((await list_targets(session))[0].active_job_ids) == {'shared-a', 'shared-b'}
        changed = await session.execute(update(ExecutionTarget).where(
            ExecutionTarget.id == 'vast:1', target_idle_clause()).values(host='replacement'))
        assert changed.rowcount == 0
        await session.rollback()
        with pytest.raises(ExecutionTargetError, match='idle'):
            await controller.refresh_inventory(session, 'vast:1')
        with pytest.raises(ExecutionTargetError):
            await deactivate_target(session, 'vast:1')
        a = await session.get(Job, 'shared-a')
        await _release_remote_target_lease(session, a)
        await session.commit()
        assert await has_target_claims(session, 'vast:1')
        with pytest.raises(ExecutionTargetError, match='idle'):
            await controller.refresh_inventory(session, 'vast:1')
        await controller.start(session, 'vast:1', PreloadRequest(job_id='recipe'))
    await settle(controller)
    async with store() as session:
        target = await session.get(ExecutionTarget, 'vast:1')
        assert target.provider_metadata['preload']['phase'] == 'source_download_ready'
        assert await has_target_claims(session, 'vast:1')
        assert (await session.get(Job, 'shared-b')).status == 'running'
    await controller.close()
