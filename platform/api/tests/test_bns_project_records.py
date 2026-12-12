from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from experiment_database import get_experiment_session
from routers.projects import router
from routers.projects import _complete_domain_v4_attestations
from services.ngs_molbio_capabilities import validate_domain_experiment, NgsMolBioCapabilityError
from routers._projects_domain_ops import list_domain_adapters, _edition_adapter
from services.global_experiments.adapters import AdapterError
from tests.test_project_manager_hierarchy import project_store, _app, _project_payload


def payload(**changes):
    return {'schema': 'bns.ngs-data-record.v1', 'record_key': str(uuid4()), 'title': 'QA plasmid reads',
            'sample_name': 'QA plasmid', 'data_format': 'fastq', 'use_case': 'sequence_identity',
            'workflow_stage': 'basecalled', 'data_location': '', 'notes': 'Operator intake only', 'files': [], **changes}


def test_inventory_workspace_is_draft_without_invented_execution_policy():
    domain = {'schema': 'bms.domain-experiment.v4', 'domain_kind': 'ngs_molbio', 'domain_contract_version': '3',
              'name': 'Sequences and NGS data', 'objective': '', 'status': 'draft', 'tags': [],
              'source_receipt_ids': [], 'dataset_revision_ids': [], 'created_by': 'operator', 'change_summary': 'Opened Project tools',
              'domain_payload': {'schema': 'bms.ngs-molbio-experiment.v2', 'experiment_mode': 'molecular_design',
                                 'scientific_objective': '', 'planned_capability_ids': [], 'grouping_intent': [], 'acceptance_criteria': [], 'evidence_plan': []}}
    validate_domain_experiment(_complete_domain_v4_attestations(domain))
    with pytest.raises(NgsMolBioCapabilityError):
        validate_domain_experiment(_complete_domain_v4_attestations({**domain, 'status': 'active'}))


@pytest.mark.asyncio
async def test_empty_project_records_persist_and_retry_without_duplicate(project_store):
    _, factory = project_store
    app = _app(factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        project = (await client.post('/api/projects', json=_project_payload())).json()
        path = f"/api/projects/{project['id']}/ngs-data-records"
        draft = payload()
        saved = await client.post(path, json=draft)
        assert saved.status_code == 201, saved.text
        assert saved.json()['author'] == 'operator'
        assert (await client.post(path, json=draft)).json()['id'] == saved.json()['id']
        assert (await client.post(path, json={**draft, 'notes': 'different'})).status_code == 409
        assert (await client.post(path, json=payload(hypothesis='unexpected'))).status_code == 422
        assert (await client.post(path, json=payload(data_format='protein'))).status_code == 422
        await client.post(f"/api/projects/{project['id']}/records", json={'record_kind': 'observation', 'body': 'Unrelated ordinary record'})
        await client.post(path, json=payload(title='RNA run', use_case='transcriptomics'))
        first = (await client.get(path, params={'limit': 1})).json()
        second = (await client.get(path, params={'limit': 1, 'cursor': first['next_cursor']})).json()
        assert first['items'][0]['payload']['title'] == 'RNA run'
        assert second['items'][0]['payload'] == draft
        assert second['next_cursor'] is None
        assert (await client.get(f"/api/projects/{project['id']}/experiments")).json()['items'] == []
    # Reopen with a new application/session against the same migrated DB.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(factory)), base_url='http://test') as client:
        assert len((await client.get(path)).json()['items']) == 2


@pytest.mark.asyncio
async def test_uploaded_inputs_must_belong_to_project_and_match_size(project_store, tmp_path, monkeypatch):
    _, factory = project_store
    monkeypatch.setenv('BMS_INPUTS', str(tmp_path / 'inputs'))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(factory)), base_url='http://test') as client:
        project = (await client.post('/api/projects', json=_project_payload())).json()
        root = tmp_path / 'inputs' / 'bns-projects' / project['id']
        root.mkdir(parents=True)
        (root / 'reads.fastq').write_text('@read\nACGT\n+\nIIII\n')
        file = {'name': 'reads.fastq', 'path': f"inputs/bns-projects/{project['id']}/reads.fastq", 'size': 18}
        path = f"/api/projects/{project['id']}/ngs-data-records"
        assert (await client.post(path, json=payload(files=[{**file, 'size': 999}]))).status_code == 422
        assert (await client.post(path, json=payload(files=[{**file, 'path': 'inputs/bns-projects/other/reads.fastq'}]))).status_code == 422
        file['size'] = (root / 'reads.fastq').stat().st_size
        saved = await client.post(path, json=payload(files=[file]))
        assert saved.status_code == 201, saved.text
        assert saved.json()['payload']['files'] == [file]
        unauthenticated = FastAPI()
        unauthenticated.include_router(router)
        unauthenticated.dependency_overrides[get_experiment_session] = _app(factory).dependency_overrides[get_experiment_session]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=unauthenticated), base_url='http://test') as outsider:
            assert (await outsider.post(path, json=payload())).status_code in {401, 403}


@pytest.mark.asyncio
async def test_domain_adapter_catalogue_gates_protein_by_runtime_capability():
    from types import SimpleNamespace

    bns_only_req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(hub_capabilities_override={'has_in_silico': False})))
    bns_catalogue = await list_domain_adapters(bns_only_req)
    assert bns_catalogue['adapters']
    assert all(item['domain_kind'] == 'ngs_molbio' for item in bns_catalogue['adapters'])
    assert any(item['adapter_id'] == 'bms.molbio.member-molecular-revision.adapter.v1' for item in bns_catalogue['adapters'])
    with pytest.raises(AdapterError):
        _edition_adapter('bms.cm.protenix_v2.adapter.v1', bns_only_req)
    with pytest.raises(AdapterError):
        _edition_adapter('bms.core-job.protenix.adapter.v1', bns_only_req)

    full_bms_req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(hub_capabilities_override={'has_in_silico': True})))
    full_catalogue = await list_domain_adapters(full_bms_req)
    ids = {item['adapter_id'] for item in full_catalogue['adapters']}
    assert 'bms.molbio.member-molecular-revision.adapter.v1' in ids
    assert 'bms.core-job.protenix.adapter.v1' in ids
    assert 'bms.core-job.pytorch_frustratometer.adapter.v1' in ids
    assert 'bms.cm.protenix_v2.adapter.v1' in ids
    assert 'bms.family-msa.family_msa_protein.adapter.v1' in ids
    assert _edition_adapter('bms.core-job.protenix.adapter.v1', full_bms_req).domain_kind == 'protein_in_silico'
    assert _edition_adapter('bms.core-job.pytorch_frustratometer.adapter.v1', full_bms_req).domain_kind == 'protein_in_silico'


@pytest.mark.asyncio
async def test_domain_adapters_http_route_honors_has_in_silico_capability(project_store):
    from database import Base, get_session as get_core_session
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    _, factory = project_store
    core_engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with core_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    core_factory = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_core():
        async with core_factory() as session:
            yield session

    try:
        bns_app = _app(factory)
        bns_app.state.hub_capabilities_override = {'has_in_silico': False}
        bns_app.dependency_overrides[get_core_session] = override_core
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bns_app), base_url='http://test') as client:
            resp = await client.get('/api/domain-adapters')
            assert resp.status_code == 200
            assert all(item['domain_kind'] == 'ngs_molbio' for item in resp.json()['adapters'])
            search_resp = await client.get('/api/domain-adapters/bms.core-job.protenix.adapter.v1/entities/search')
            assert search_resp.status_code == 404

        full_app = _app(factory)
        full_app.state.hub_capabilities_override = {'has_in_silico': True}
        full_app.dependency_overrides[get_core_session] = override_core
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=full_app), base_url='http://test') as client:
            resp = await client.get('/api/domain-adapters')
            assert resp.status_code == 200
            ids = {item['adapter_id'] for item in resp.json()['adapters']}
            assert 'bms.core-job.protenix.adapter.v1' in ids
            assert 'bms.core-job.pytorch_frustratometer.adapter.v1' in ids
            search_resp = await client.get('/api/domain-adapters/bms.core-job.protenix.adapter.v1/entities/search')
            assert search_resp.status_code == 200
            assert search_resp.json()['adapter_id'] == 'bms.core-job.protenix.adapter.v1'
    finally:
        await core_engine.dispose()


@pytest.mark.asyncio
async def test_attach_protein_core_job_respects_has_in_silico_and_persists_receipt(project_store, tmp_path, monkeypatch):
    import hashlib
    import json
    from database import Base, Design, Job, get_session as get_core_session
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    _, factory = project_store
    results_root = tmp_path / 'results'
    job_id = '11111111-2222-3333-4444-555555555555'
    job_dir = results_root / job_id
    job_dir.mkdir(parents=True)
    (job_dir / 'summary.json').write_text(json.dumps({'ok': True}), encoding='utf-8')
    cif_file = job_dir / 'sample_0.cif'
    cif_bytes = b'data_test' + bytes([10]) + b'#' + bytes([10])
    cif_file.write_bytes(cif_bytes)
    cif_digest = hashlib.sha256(cif_bytes).hexdigest()
    monkeypatch.setenv('BMS_RESULTS_DIR', str(results_root))
    monkeypatch.setenv('BMS_RESULTS_ROOT', str(results_root))

    core_engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with core_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    core_factory = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)
    async with core_factory() as core_session:
        core_session.add(Job(
            id=job_id,
            name='Myosin V test fold',
            model_id='protenix',
            mode='structure_prediction',
            status='completed',
            params={},
            output_dir=str(job_dir),
        ))
        core_session.add(Design(
            id='22222222-3333-4444-5555-666666666666',
            job_id=job_id,
            name='sample_0',
            producer_model_id='protenix',
            pdb_path=str(cif_file),
            json_path=str(job_dir / 'summary.json'),
            review_profile_id='structure_prediction_v1',
            review_contract_version=1,
            review_contract_source='producer',
            review_artifact_manifest={
                'schema': 'bms.review-artifacts.v1',
                'structure': {
                    'kind': 'structure',
                    'state': 'ready',
                    'path': str(cif_file),
                    'sha256': cif_digest,
                    'bytes': len(cif_bytes),
                },
                'roles': {'result_role': 'structure'},
            },
            review_role_map={'result_role': 'structure'},
        ))
        await core_session.commit()

    async def override_core():
        async with core_factory() as session:
            yield session

    try:
        full_app = _app(factory)
        full_app.state.hub_capabilities_override = {'has_in_silico': True}
        full_app.dependency_overrides[get_core_session] = override_core
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=full_app), base_url='http://test') as client:
            project = (await client.post('/api/projects', json=_project_payload())).json()
            setup_resp = await client.post(
                f"/api/projects/{project['id']}/workflow-setups",
                headers={'Idempotency-Key': 'create-test-setup-1'},
                json={
                    'schema': 'bms.project-workflow-setup.create.v1',
                    'relationship_kind': 'primary',
                    'global_experiment_id': None,
                    'experiment': {'name': 'In silico test', 'objective': 'Verify core job attachment'},
                    'domain_kind': 'protein_in_silico',
                    'capability_id': 'protein.structure_prediction.protenix_v2',
                },
            )
            assert setup_resp.status_code == 201, setup_resp.text
            setup = setup_resp.json()
            del_resp = await client.delete(
                f"/api/projects/{project['id']}/workflow-setups/{setup['setup_context_id']}",
                headers={'Idempotency-Key': 'delete-test-setup-1'},
            )
            assert del_resp.status_code == 200, del_resp.text

            head_gen = (await client.get(f"/api/projects/{project['id']}")).json()['head_generation']
            attach_url = f"/api/projects/{project['id']}/experiments/{setup['global_experiment_id']}/domains/{setup['domain_experiment_id']}/attach"
            attach_body = {
                'adapter_id': 'bms.core-job.protenix.adapter.v1',
                'entity_id': job_id,
                'operation': 'attach_reference',
                'role': 'references',
                'note': 'backfill test',
                'expected_head_generation': head_gen,
            }
            attached = await client.post(attach_url, json=attach_body)
            assert attached.status_code == 201, attached.text
            receipt = attached.json()
            assert receipt['adapter_id'] == 'bms.core-job.protenix.adapter.v1'
            assert receipt['source_receipt']['entity_id'] == job_id

            # Idempotent re-attach returns the exact same receipt
            replay = await client.post(attach_url, json={**attach_body, 'expected_head_generation': head_gen + 1})
            assert replay.status_code == 201, replay.text
            assert replay.json()['attachment_receipt_id'] == receipt['attachment_receipt_id']

        bns_app = _app(factory)
        bns_app.state.hub_capabilities_override = {'has_in_silico': False}
        bns_app.dependency_overrides[get_core_session] = override_core
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bns_app), base_url='http://test') as client:
            blocked = await client.post(attach_url, json={**attach_body, 'expected_head_generation': head_gen + 1})
            assert blocked.status_code == 404, blocked.text
    finally:
        await core_engine.dispose()


@pytest.mark.asyncio
async def test_attach_protenix_job_hydrates_tier2_blob_candidate_publication(project_store, tmp_path, monkeypatch):
    import hashlib
    import json
    from database import Base, Design, Job, get_session as get_core_session
    from services.storage_blobs import store_blob_json
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    _, factory = project_store
    data_dir = tmp_path / 'data'
    results_root = data_dir / 'bms_results'
    job_id = '33333333-4444-5555-6666-777777777777'
    job_dir = results_root / job_id
    job_dir.mkdir(parents=True)
    cif_file = job_dir / 'sample_0.cif'
    cif_bytes = b'data_blob_test' + bytes([10]) + b'#' + bytes([10])
    cif_file.write_bytes(cif_bytes)
    cif_digest = hashlib.sha256(cif_bytes).hexdigest()
    manifest_file = job_dir / 'manifest.json'
    manifest_bytes = json.dumps({'ok': True}).encode('utf-8')
    manifest_file.write_bytes(manifest_bytes)
    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()

    monkeypatch.setenv('BMS_DATA', str(data_dir))
    monkeypatch.setenv('BMS_STATE_DIR', str(data_dir))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(results_root))
    monkeypatch.setenv('BMS_RESULTS_ROOT', str(results_root))

    rel_cif = f'bms_results/{job_id}/sample_0.cif'
    rel_manifest = f'bms_results/{job_id}/manifest.json'
    struct_evidence = {'path': rel_cif, 'sha256': cif_digest, 'bytes': len(cif_bytes)}
    pub_payload = {
        'schema': 'bms.core-protein-candidate-publication.v1',
        'summary': {'stage_id': 'protenix', 'candidate_count': 1},
        'manifest': {'path': rel_manifest, 'sha256': manifest_digest, 'bytes': len(manifest_bytes)},
        'candidates': {'sample_0': {'structure': struct_evidence}},
    }
    pub_blob_ref = store_blob_json(pub_payload, data_dir=data_dir)
    assert pub_blob_ref.get('__bms_blob_ref__') is True

    core_engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with core_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    core_factory = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)
    async with core_factory() as core_session:
        core_session.add(Job(
            id=job_id,
            name='Large batch Protenix job',
            model_id='protenix',
            mode='structure_prediction',
            status='completed',
            params={},
            output_dir=str(job_dir),
            provenance={'core_protein_candidate_publication': pub_blob_ref},
        ))
        core_session.add(Design(
            id='44444444-5555-6666-7777-888888888888',
            job_id=job_id,
            name='sample_0',
            producer_model_id='protenix',
            pdb_path=rel_cif,
            review_profile_id='structure_prediction_v1',
            review_contract_version=1,
            review_contract_source='job_identity',
            review_artifact_manifest={'schema': 'bms.review-artifacts.v1', 'artifacts': {}},
            confidence_metrics={'core_protein_candidate_artifacts': {'structure': struct_evidence}},
        ))
        await core_session.commit()

    async def override_core():
        async with core_factory() as session:
            yield session

    try:
        full_app = _app(factory)
        full_app.state.hub_capabilities_override = {'has_in_silico': True}
        full_app.dependency_overrides[get_core_session] = override_core
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=full_app), base_url='http://test') as client:
            project = (await client.post('/api/projects', json=_project_payload())).json()
            setup = (await client.post(
                f"/api/projects/{project['id']}/workflow-setups",
                headers={'Idempotency-Key': 'blob-setup-1'},
                json={
                    'schema': 'bms.project-workflow-setup.create.v1',
                    'relationship_kind': 'primary',
                    'global_experiment_id': None,
                    'experiment': {'name': 'Blob test', 'objective': 'Verify offloaded publication'},
                    'domain_kind': 'protein_in_silico',
                    'capability_id': 'protein.structure_prediction.protenix_v2',
                },
            )).json()
            head_gen = (await client.get(f"/api/projects/{project['id']}")).json()['head_generation']
            attached = await client.post(
                f"/api/projects/{project['id']}/experiments/{setup['global_experiment_id']}/domains/{setup['domain_experiment_id']}/attach",
                json={
                    'adapter_id': 'bms.core-job.protenix.adapter.v1',
                    'entity_id': job_id,
                    'operation': 'attach_reference',
                    'role': 'references',
                    'note': 'blob test',
                    'expected_head_generation': head_gen,
                },
            )
            assert attached.status_code == 201, attached.text
            assert attached.json()['source_receipt']['entity_id'] == job_id
    finally:
        await core_engine.dispose()
