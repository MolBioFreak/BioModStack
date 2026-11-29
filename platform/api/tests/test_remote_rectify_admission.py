"""Mounted canonical admission with real compiler; no provider/worker traffic."""
from copy import deepcopy
from datetime import datetime

import pytest
from types import SimpleNamespace
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, Job, get_session
from routers import jobs
from services import job_submission
from services import binder_continuation
from services import job_requests
from tests.test_msa_bundle_integration import offline_bundle


@pytest.fixture
def remote_project_store(monkeypatch, tmp_path):
    from tests import test_md_typed_launch as typed
    from tests.test_md_job_v2_contract import _catalog
    catalog = _catalog()
    view = catalog.view()
    profile = view.get_profile('gmx_amber99sb_ildn_tip3p_smoke_v1')
    assert profile is not None
    original = typed._intent_payload
    monkeypatch.setattr(typed, '_Catalog', lambda: catalog)
    monkeypatch.setattr(typed, '_profile', lambda: profile)
    monkeypatch.setattr(typed, '_intent_payload', lambda: {**original(),
        'chemistry_profile_id': profile['id'], 'chemistry_profile_sha256': profile['profile_sha256'],
        'catalog_digest': view.catalog_digest})
    # Existing real Project DB producer, now with its full catalog rather than
    # the old preview-only profile double (which lacks native preparation).
    for store in typed.project_context_preview_store.__wrapped__(monkeypatch, tmp_path, SimpleNamespace(param=None)):
        import asyncio, json, hashlib
        from experiment_models import (ExperimentRevision, ExperimentWorkflowPreparation,
            ExperimentValidation, ExperimentLaunchContext, ExperimentRunGroup)
        canonical = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
        sha = lambda value: hashlib.sha256(value.encode()).hexdigest()
        async def qualify_catalog_authority():
            async with store['experiment_sessions']() as session:
                ids = store['ids']
                revision = await session.get(ExperimentRevision, ids['workflow_revision'])
                preparation = await session.get(ExperimentWorkflowPreparation, ids['preparation'])
                validation = await session.get(ExperimentValidation, ids['validation'])
                context = await session.get(ExperimentLaunchContext, ids['context'])
                group = await session.get(ExperimentRunGroup, ids['run_group'])
                workflow = json.loads(revision.canonical_payload)
                workflow['scheduler']['params'].update(chemistry_profile_id=profile['id'],
                    chemistry_profile_sha256=profile['profile_sha256'], catalog_digest=view.catalog_digest)
                revision.canonical_payload = canonical(workflow)
                revision.payload_sha256 = sha(revision.canonical_payload)
                normalized = json.loads(preparation.normalized_request_json)
                normalized['workflow'] = workflow
                preparation.normalized_request_json = canonical(normalized)
                preparation.normalized_request_sha256 = sha(preparation.normalized_request_json)
                preparation.scheduler_payload_json = canonical(workflow['scheduler'])
                receipt = json.loads(validation.receipt_json)
                receipt['normalized_request_sha256'] = preparation.normalized_request_sha256
                preparation.validation_receipt_json = validation.receipt_json = canonical(receipt)
                validation.receipt_sha256 = sha(validation.receipt_json)
                context.normalized_request_sha256 = group.request_sha256 = preparation.normalized_request_sha256
                context.validation_receipt_sha256 = validation.receipt_sha256
                await session.commit()
        asyncio.run(qualify_catalog_authority())
        yield store


def test_remote_typed_project_uses_validated_approval_handoff(remote_project_store, monkeypatch):
    import asyncio
    from component_runtime import SourceIdentity
    from services.remote_execution import bundle
    from services.md import launch_contract
    from tests.test_md_typed_launch import _Catalog, _intent_payload
    store = remote_project_store
    monkeypatch.setenv('BMS_FEATURE_MOLECULAR_DYNAMICS', '1')
    monkeypatch.setattr(job_submission, '_raise_if_workflow_launches_disabled', lambda *_: None)
    monkeypatch.setattr(launch_contract, 'get_chemistry_catalog', lambda: _Catalog())
    # Admission authority is independent of installed engine bytes.
    monkeypatch.setattr(launch_contract, '_bound_engine_runtime_identity',
        lambda: {'image_name': 'gromacs.sif', 'sif_sha256': 'a' * 64})
    source = SourceIdentity('1' * 40, '2' * 40)
    monkeypatch.setattr(SourceIdentity, 'from_checkout', lambda *_: source)
    monkeypatch.setattr(bundle, 'current_source_identity', lambda: (source.revision, source.tree))
    async def target():
        async with store['core_sessions']() as session:
            session.add(ExecutionTarget(id='vast:project', provider='vast', provider_instance_id='project',
                active=True, state='ready', capabilities={'gpu_count': 1},
                provider_metadata={'inventory': {'checked_at': datetime.utcnow().isoformat(),
                    'status': 'complete', 'present': True, 'running': True}}))
            await session.commit()
    asyncio.run(target())
    intent = {**_intent_payload(), 'name': 'Typed-MD-launch', 'execution_target_id': 'vast:project',
        'launch_context_id': store['ids']['context'],
        'source_ref': {'kind': 'design', 'id': store['expected_design_id']}}
    client = store['client']
    headers = {'x-bms-launch-context-id': store['ids']['context']}
    preview = client.post('/api/molecular-dynamics/launch-preview', headers=headers, json={
        'schema_version': 'bms.md.launch-preview-request.v1', 'intent': intent})
    assert preview.status_code == 200, preview.text
    launched = client.post('/api/molecular-dynamics/launch', headers=headers, json={
        'schema_version': 'bms.md.launch-request.v1', 'intent': intent,
        'preview_digest': preview.json()['preview_digest']})
    assert launched.status_code == 201, launched.text
    async def verify():
        async with store['core_sessions']() as session:
            job = await session.get(Job, launched.json()['id'])
            assert job.execution_target_id == 'vast:project'
            assert job.provenance['execution_plan_approval']['approval_digest'] == preview.json()['preview_digest']
    asyncio.run(verify())


def test_preparation_rebind_keeps_approved_scientific_identity(offline_bundle):
    from pathlib import Path
    from schemas import JobCreate
    from services import nextflow
    from services.model_msa_handoff import prepare_launch_msa
    _, job, _, _ = offline_bundle
    payload = JobCreate(name='prepared-identity', model_id=job.model_id, mode=job.mode, params=deepcopy(job.params))
    approved = job_requests._execution_plan_preview(payload)
    assert approved['admissible']
    invocation = nextflow.compile_job_nextflow_invocation(job, job.params, job.output_dir)
    invocation.materialize_inputs(Path(job.output_dir))
    supplied = prepare_launch_msa(job.model_id, {**job.params, **invocation.native_parameters},
                                  Path(job.output_dir) / 'prepared-msa')
    prepared = nextflow._bind_protenix_msa_transport(invocation, supplied)
    assert prepared.requested_json == invocation.requested_json
    assert prepared.effective_json == invocation.effective_json
    assert prepared.execution_plan.complete
    assert prepared.execution_plan.plan_sha256 != invocation.execution_plan.plan_sha256
    assert job_requests._execution_plan_preview(payload)['approval_digest'] == approved['approval_digest']


@pytest_asyncio.fixture
async def admission(tmp_path, monkeypatch):
    from component_runtime import SourceIdentity
    from services.remote_execution import bundle
    # Frozen source identity is infrastructure, never a replacement compiler.
    identity = SourceIdentity('a' * 40, 'b' * 40)
    monkeypatch.setattr(SourceIdentity, 'from_checkout', lambda *_: identity)
    monkeypatch.setattr(bundle, 'current_source_identity', lambda *_: (identity.revision, identity.tree))
    bms_root = tmp_path / 'bms_isolated'
    for env_key, sub in (('BMS_DATA', 'data'), ('BMS_INPUTS', 'inputs'),
                         ('BMS_RESULTS_DIR', 'results'), ('BMS_WEIGHTS', 'weights'),
                         ('BMS_CONTAINER_DIR', 'apptainer')):
        d = bms_root / sub
        d.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(env_key, str(d))
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "admission.sqlite"}')
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(job_submission, '_raise_if_workflow_launches_disabled', lambda *_: None)
    app = FastAPI()
    app.include_router(jobs.router, prefix='/jobs')
    from routers import molecular_dynamics
    app.include_router(molecular_dynamics.router)
    async def sessions():
        async with factory() as session:
            yield session
    app.dependency_overrides[get_session] = sessions
    async with factory() as session:
        for name in ('one', 'two'):
            session.add(ExecutionTarget(id='vast:' + name, provider='vast', provider_instance_id=name,
                active=True, state='ready', capabilities={'gpu_count': 1},
                provider_metadata={'inventory': {'checked_at': datetime.utcnow().isoformat(),
                    'status': 'complete', 'present': True, 'running': True}}))
        await session.commit()
    async with AsyncClient(transport=ASGITransport(app), base_url='http://fixture') as client:
        yield client, factory
    await engine.dispose()


def request(model='boltz2', msa=False):
    return dict(name='admission', model_id=model, mode='predict', execution_target_id='vast:one',
        params={'sequence': 'ACDEFGHIKLMNPQRSTVWY', 'run_frustratometer': False,
                ('protenix_use_msa' if model == 'protenix' else 'boltz_use_msa'): msa})


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['custom', 'manual', 'interactive'])
async def test_custom_actions_prepare_once_before_review(admission, tmp_path, monkeypatch, action):
    from pathlib import Path
    from database import Design
    client, factory = admission
    inputs = tmp_path / 'inputs'
    inputs.mkdir()
    pdb = inputs / 'source.pdb'
    pdb.write_bytes((Path(__file__).parent / 'fixtures/md/1AKI.pdb').read_bytes())
    monkeypatch.setattr(job_submission, 'get_inputs_dir', lambda: inputs)
    monkeypatch.setattr(binder_continuation, 'get_inputs_dir', lambda: inputs)
    monkeypatch.setattr('paths.get_inputs_dir', lambda: inputs)
    monkeypatch.setattr(jobs, '_resolve_design_structure_path', lambda value: Path(value))
    monkeypatch.setattr(binder_continuation, '_resolve_design_structure_path', lambda value: Path(value))
    async with factory() as session:
        session.add(Job(id='source', name='antibody source', model_id='boltzgen', mode='antibody',
            status='awaiting_input', queue_status='awaiting_input', awaiting_input=True,
            awaiting_stage='post_boltzgen', execution_target_id='vast:one',
            execution_source_revision='a' * 40, execution_source_tree='b' * 40,
            params={'workflow_type': 'antibody', 'boltz_use_msa': False}, output_dir=str(tmp_path)))
        session.add(Design(id='design', job_id='source', name='selected', pdb_path=str(pdb),
            source_stage='post_boltzgen'))
        await session.commit()
    if action == 'manual':
        response = await client.post('/jobs/mutagenesis/from-designs', json={
            'source_job_id': 'source', 'design_ids': ['design'],
            'config': {'chain_id': 'A', 'mutation_sets': ['K1A'], 'predictor': 'boltz2'}})
    elif action == 'custom':
        response = await client.post('/jobs/antibody-iteration/from-designs', json={
            'source_job_id': 'source', 'design_ids': ['design'], 'action': 'validate_boltz2'})
    else:
        response = await client.post('/jobs/source/resume', json={})
    assert response.status_code == 409, response.text
    detail = response.json()['detail']
    assert detail['code'] == 'remote_prepared_job_review_required', detail
    prepared = detail['job_request']
    assert prepared['execution_target_id'] == 'vast:one'
    assert prepared['execution_plan_approval'] is None
    before = {str(p): p.read_bytes() for p in inputs.rglob('*') if p.is_file()}
    preview = await client.post('/jobs/execution-plan/preview', json=prepared)
    assert preview.status_code == 200, preview.text
    assert preview.json()['admissible'], preview.text
    assert {str(p): p.read_bytes() for p in inputs.rglob('*') if p.is_file()} == before
    async with factory() as session:
        assert [j.id for j in (await session.scalars(select(Job))).all()] == ['source']
        assert not (await session.get(Job, 'source')).decision_history
    if action != 'manual':
        no_approval = await client.post('/jobs', json=prepared)
        assert no_approval.status_code == 409, no_approval.text
        stale = await client.post('/jobs', json={**prepared,
            'execution_target_id': 'vast:two',
            'execution_plan_approval': preview.json()['approval_digest']})
        assert stale.status_code == 409, stale.text
        # The selected native directory is approval-bound by actual bytes.
        selected = Path(prepared['params']['selected_input_dir'])
        candidate = next(selected.rglob('*.pdb'))
        saved = candidate.read_bytes()
        candidate.write_bytes(saved + b'REMARK approval counterfactual\n')
        stale = await client.post('/jobs', json={**prepared,
            'execution_plan_approval': preview.json()['approval_digest']})
        assert stale.status_code == 409, stale.text
        candidate.write_bytes(saved)
        candidate.unlink()
        candidate.symlink_to(pdb)
        contained = await client.post('/jobs/execution-plan/preview', json=prepared)
        assert contained.status_code == 200 and contained.json()['admissible'], contained.text
        candidate.unlink()
        outside = tmp_path / 'outside-selected-roots.pdb'
        outside.write_bytes(saved)
        candidate.symlink_to(outside)
        unsafe = await client.post('/jobs/execution-plan/preview', json=prepared)
        assert unsafe.status_code == 422 and 'outside approved roots' in unsafe.text, unsafe.text
        candidate.unlink()
        candidate.write_bytes(saved)
        async with factory() as session:
            assert [j.id for j in (await session.scalars(select(Job))).all()] == ['source']
    submitted = await client.post('/jobs', json={**prepared,
        'execution_plan_approval': preview.json()['approval_digest']})
    assert submitted.status_code == 201, submitted.text
    async with factory() as session:
        child = await session.get(Job, submitted.json()['id'])
        assert child.execution_target_id == 'vast:one'
        assert child.provenance['execution_plan_approval']['approval_digest'] == preview.json()['approval_digest']
        if action != 'manual':
            qualify_root_bundle(child, tmp_path, monkeypatch)
    assert {str(p): p.read_bytes() for p in inputs.rglob('*') if p.is_file()} == before


def qualify_root_bundle(job, tmp_path, monkeypatch):
    """Actual approved root -> launch compiler -> package -> relocated inputs.

    Runtime installation/source checkout identity are infrastructure doubles;
    native compiler, result contract, input inventory and worker verifier are real.
    """
    import shutil
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace
    from services import nextflow
    from services.remote_execution import bundle
    from tools import bms_remote_worker as worker
    import paths
    root = Path(__file__).resolve().parents[3]
    for name in ('get_data_root', 'get_inputs_dir', 'get_results_dir', 'get_weights_root', 'get_container_dir'):
        monkeypatch.setattr(bundle, name, getattr(paths, name))
    monkeypatch.setattr(bundle, 'get_code_root', lambda: root)
    monkeypatch.setattr(bundle, '_git', lambda *_: 'b' * 40)
    for directory in (paths.get_weights_root(), paths.get_container_dir()):
        directory.mkdir(parents=True, exist_ok=True)
        fixture = directory / 'infrastructure-fixture.txt'
        fixture.write_text('Runtime inventory double; never executed.\n')
        fixture.chmod(0o444)
    monkeypatch.setattr(bundle, '_runtime_assets', lambda *_, **__: [
        (paths.get_weights_root(), 'weights'), (paths.get_container_dir(), 'containers')])
    actual_run = subprocess.run
    # The fixture freezes source authority to a/b above. Archive actual source
    # bytes from HEAD rather than requesting that synthetic infrastructure SHA.
    def archive(command, **kwargs):
        if command[:2] == ['git', 'archive']:
            command = list(command)
            command[command.index('a' * 40)] = 'HEAD'
        return actual_run(command, **kwargs)
    monkeypatch.setattr(bundle.subprocess, 'run', archive)
    job.assigned_gpu = 0
    job.provenance = {**job.provenance, 'remote_execution_assignment':
                      {'lease_id': 'fixture-lease', 'gpu_indices': [0]}}
    invocation = nextflow.compile_job_nextflow_invocation(job, job.params, job.output_dir)
    invocation.materialize_inputs(Path(job.output_dir))
    prepared = bundle.prepare_remote_bundle(job=job,
        target=SimpleNamespace(id=job.execution_target_id, remote_root=str(tmp_path / 'remote')),
        command=list(invocation.command), native_invocation=invocation)
    assert prepared.envelope.expected_result_contract['analysis_contract_id'] == 'antibody_pipeline_v1'
    for transfer in (*prepared.input_transfers, *prepared.runtime_transfers, prepared.source_transfer):
        destination = Path(transfer.remote_destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if transfer.source.is_dir():
            shutil.copytree(transfer.source, destination)
        else:
            shutil.copy2(transfer.source, destination)
    # Mirror source-cache materialization, not just archive transfer.
    import tarfile
    with tarfile.open(Path(prepared.remote_source_dir)/'.bms-source.tar.gz', 'r:*') as archive:
        archive.extractall(prepared.remote_source_dir, filter='data')
        for member in archive.getmembers():
            if member.isfile():
                (Path(prepared.remote_source_dir)/member.name).chmod(member.mode & 0o555)
    attempt = Path(prepared.remote_attempt_dir)
    shutil.copytree(prepared.local_attempt_dir, attempt, dirs_exist_ok=True)
    (attempt / 'bundle/source').symlink_to(prepared.remote_source_dir, target_is_directory=True)
    (attempt / 'bundle/runtime').symlink_to(prepared.remote_runtime_dir, target_is_directory=True)
    worker.verify_bundle(attempt)
    command = prepared.envelope.command
    if 'BMS_COMPONENT_CONTEXT' in prepared.envelope.environment:
        import json
        context = json.loads(Path(prepared.envelope.environment['BMS_COMPONENT_CONTEXT']).read_bytes())
        command = context['root_command']
    remote_selection = Path(command[command.index('--selected_input_dir') + 1])
    original = Path(job.params['selected_input_dir'])
    assert remote_selection != original
    assert {p.name: p.read_bytes() for p in remote_selection.glob('*.pdb')} == {
        p.name: p.read_bytes() for p in original.glob('*.pdb')}
    assert all(not p.is_symlink() and p.stat().st_nlink == 1 for p in remote_selection.glob('*.pdb'))
    # A post-POST source replacement must fail the actual dispatch boundary,
    # not merely be repackaged under a fresh transport digest.
    candidate = next(original.glob('*.pdb'))
    saved = candidate.read_bytes()
    candidate.write_bytes(saved + b'REMARK changed after approved POST\n')
    try:
        with pytest.raises(bundle.RemoteBundleError, match='Approved native input'):
            bundle.prepare_remote_bundle(job=job,
                target=SimpleNamespace(id=job.execution_target_id, remote_root=str(tmp_path / 'remote')),
                command=list(invocation.command), native_invocation=invocation)
    finally:
        candidate.write_bytes(saved)
    additional = original / 'unreviewed-member.pdb'
    additional.write_bytes(saved)
    try:
        with pytest.raises(bundle.RemoteBundleError, match='membership changed'):
            bundle.verify_approved_native_inputs(job, {})
    finally:
        additional.unlink()
    bundle.verify_approved_native_inputs(job, {})
    # Tampering with received native biological input fails actual worker custody.
    next(remote_selection.glob('*.pdb')).write_bytes(b'changed')
    with pytest.raises(Exception):
        worker.verify_bundle(attempt)


async def empty(factory):
    async with factory() as session:
        assert list((await session.scalars(select(Job))).all()) == []


@pytest.mark.asyncio
async def test_missing_stale_and_valid_direct_approval(admission):
    client, factory = admission
    payload = request()
    mismatch = await client.post('/jobs/execution-plan/preview', json={**payload, 'launch_context_id': 'unbound'})
    assert mismatch.status_code == 409, mismatch.text
    await empty(factory)
    response = await client.post('/jobs', json=payload)
    assert response.status_code == 409, response.text
    await empty(factory)
    response = await client.post('/jobs/execution-plan/preview', json=payload)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview['admissible'], preview['blockers']
    assert preview['plan']['requested_json'] == payload['params']
    await empty(factory)
    payload['execution_plan_approval'] = preview['approval_digest']
    for edited in ({**payload, 'execution_target_id': 'vast:two'},
                   {**payload, 'params': {**payload['params'], 'sequence': 'AAAAAAAA'}}):
        rejected = await client.post('/jobs', json=edited)
        assert rejected.status_code == 409, rejected.text
        await empty(factory)
    accepted = await client.post('/jobs', json=payload)
    assert accepted.status_code == 201, accepted.text
    async with factory() as session:
        row = (await session.scalars(select(Job))).one()
        assert row.status == 'queued'
        assert row.provenance['core_protein_requested_params'] == payload['params']
        assert row.provenance['execution_plan_approval']['approval_digest'] == preview['approval_digest']
        parent_id = row.id
    forged_child = await client.post('/jobs', json={**request(), 'parent_job_id': parent_id})
    assert forged_child.status_code == 409, forged_child.text


@pytest.mark.asyncio
async def test_declared_input_byte_change_invalidates_approval(admission):
    from paths import get_inputs_dir
    source = get_inputs_dir() / 'preview-input.a3m'
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text('>query\nACDEFGHIKLMNPQRSTVWY\n')
    client, factory = admission
    payload = request('protenix', True)
    payload['params']['msa_path'] = str(source)
    first = await client.post('/jobs/execution-plan/preview', json=payload)
    assert first.status_code == 200, first.text
    preview = first.json()
    assert preview['input_identities']
    source.write_text('>query\nACDEFGHIKLMNPQRSTVWY\n>hit\nACDEFGHIKLMNPQRSTVWY\n')
    response = await client.post('/jobs', json={**payload, 'execution_plan_approval': preview['approval_digest']})
    assert response.status_code == 409, response.text
    await empty(factory)


@pytest.mark.asyncio
@pytest.mark.parametrize('model', ['boltz2', 'protenix'])
async def test_msa_preview_is_declaration_not_preparation(admission, monkeypatch, model):
    from services import model_msa_handoff
    def forbidden(*args, **kwargs):
        pytest.fail('Read-only preview invoked MSA preparation')
    # Native compiler is deliberately not mocked.
    for name in dir(model_msa_handoff):
        if name.startswith('prepare_') and callable(getattr(model_msa_handoff, name)):
            monkeypatch.setattr(model_msa_handoff, name, forbidden)
    client, factory = admission
    response = await client.post('/jobs/execution-plan/preview', json=request(model, True))
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview['admissible'], preview['blockers']
    assert model + ':msa' in preview['deferred_preparation']
    assert preview['plan']['complete'] is False  # never relabel executable authority
    await empty(factory)


@pytest.mark.asyncio
async def test_extra_blocker_on_msa_service_remains_visible(admission, monkeypatch):
    from dataclasses import replace
    import model_registry
    from component_runtime import UnresolvedField
    original = model_registry.selected_execution_metadata
    def with_unsupported_metadata(*args, **kwargs):
        metadata = original(*args, **kwargs)
        return replace(metadata, blockers=metadata.blockers + (
            UnresolvedField('protenix:msa', 'effective_settings', 'future unsupported setting', 'Must remain blocked'),))
    monkeypatch.setattr(model_registry, 'selected_execution_metadata', with_unsupported_metadata)
    client, factory = admission
    response = await client.post('/jobs/execution-plan/preview', json=request('protenix', True))
    assert response.status_code == 200, response.text
    preview = response.json()
    assert not preview['admissible']
    assert preview['blockers'][0]['reason'] == 'Must remain blocked'
    await empty(factory)


@pytest.mark.asyncio
async def test_unsupported_plan_and_forged_parent_do_not_enqueue(admission, monkeypatch):
    from dataclasses import replace
    import model_registry
    from component_runtime import UnresolvedField
    original = model_registry.selected_execution_metadata
    def with_unsupported_settings(*args, **kwargs):
        metadata = original(*args, **kwargs)
        return replace(metadata, blockers=metadata.blockers + (
            UnresolvedField('boltz2', 'effective_settings', 'unsupported setting', 'Unsupported setting blocks admission'),))
    monkeypatch.setattr(model_registry, 'selected_execution_metadata', with_unsupported_settings)
    client, factory = admission
    payload = request()
    preview = (await client.post('/jobs/execution-plan/preview', json=payload)).json()
    assert preview['admissible'] is False
    assert any(row['field'] == 'effective_settings' for row in preview['blockers'])
    response = await client.post('/jobs', json={**payload, 'execution_plan_approval': preview['approval_digest']})
    assert response.status_code == 422, response.text
    response = await client.post('/jobs', json={**request(), 'parent_job_id': 'forged'})
    assert response.status_code == 409, response.text
    await empty(factory)


@pytest.mark.asyncio
async def test_md_native_preview_binds_shared_plan_without_second_approval(admission, monkeypatch):
    from routers import molecular_dynamics as md
    from services.md import native_launch
    from tests.test_md_typed_launch import _intent_payload
    from tests.test_md_job_v2_contract import _catalog
    from services.md import launch_contract
    monkeypatch.setenv('BMS_FEATURE_MOLECULAR_DYNAMICS', '1')
    catalog = _catalog()
    monkeypatch.setattr(md, 'get_chemistry_catalog', lambda: catalog)
    monkeypatch.setattr(native_launch, 'get_chemistry_catalog', lambda: catalog)
    monkeypatch.setattr(launch_contract, 'get_chemistry_catalog', lambda: catalog)
    # Admission authority is independent of installed engine bytes.
    monkeypatch.setattr(launch_contract, '_bound_engine_runtime_identity',
        lambda: {'image_name': 'gromacs.sif', 'sif_sha256': 'a' * 64})
    view = catalog.view()
    profile = view.get_profile('gmx_amber99sb_ildn_tip3p_smoke_v1')
    client, factory = admission
    intent = {**_intent_payload(), 'name': 'typed-md-admission', 'execution_target_id': 'vast:one',
        'chemistry_profile_id': profile['id'], 'chemistry_profile_sha256': profile['profile_sha256'],
        'catalog_digest': view.catalog_digest}
    response = await client.post('/api/molecular-dynamics/launch-preview', json={
        'schema_version': 'bms.md.launch-preview-request.v1', 'intent': intent})
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview['execution_plan']['complete']
    await empty(factory)
    response = await client.post('/api/molecular-dynamics/launch', json={
        'schema_version': 'bms.md.launch-request.v1', 'intent': intent,
        'preview_digest': preview['preview_digest']})
    assert response.status_code == 201, response.text
    async with factory() as session:
        row = (await session.scalars(select(Job))).one()
        assert row.provenance['execution_plan_approval']['approval_digest'] == preview['preview_digest']
        from database import MdRun
        run = await session.get(MdRun, row.id)
        run.phase = 'failed'  # infrastructure failure before any replica exists
        row.status = 'failed'
        job_id, version = row.id, run.state_version
        await session.commit()
    replay = await client.post(f'/api/molecular-dynamics/runs/{job_id}/reorchestrate', json={
        'idempotency_key': 'admission-md-reorchestrate', 'expected_state_version': version})
    assert replay.status_code == 201, replay.text
    async with factory() as session:
        successor = await session.get(Job, replay.json()['new_job_id'])
        assert successor.parent_job_id is None
        assert successor.execution_target_id == intent['execution_target_id']
        assert successor.provenance['execution_plan_approval']['approval_digest'] == preview['preview_digest']


@pytest.mark.asyncio
async def test_changed_source_rejects_prior_preview(admission, monkeypatch):
    from component_runtime import SourceIdentity
    from services.remote_execution import bundle
    client, factory = admission
    payload = request()
    preview = (await client.post('/jobs/execution-plan/preview', json=payload)).json()
    payload['execution_plan_approval'] = preview['approval_digest']
    changed = SourceIdentity('c' * 40, 'd' * 40)
    monkeypatch.setattr(SourceIdentity, 'from_checkout', lambda *_: changed)
    monkeypatch.setattr(bundle, 'current_source_identity', lambda: (changed.revision, changed.tree))
    response = await client.post('/jobs', json=payload)
    assert response.status_code == 409, response.text
    await empty(factory)
