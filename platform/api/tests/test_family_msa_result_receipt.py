"""Scratch JobArtifact -> PM receipt and retained byte lifecycle."""
import json
import os
import shutil

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, Job, JobArtifact
from experiment_models import ExperimentArtifact, ExperimentExternalEntityReceipt, ExperimentLineageEdge, ExperimentRevision, ExperimentRunAttempt
from experiment_services import reconcile_run_group
from services.family_msa.execution import run_owned_job
from services.family_msa.publication import retained_path
from tests._project_store_helpers import read_model_store, _hierarchy, _add_workflow_runs, _add_retry_attempts


@pytest.mark.asyncio
@pytest.mark.parametrize('native', [False, True], ids=['fixture-engine', 'native-image'])
@pytest.mark.parametrize('model,molecule,sequence', [
    ('family_msa_nucleic', 'dna', 'ACGT'),
    ('family_msa_protein', 'protein', 'ACDE'),
])
async def test_receipt_custody_survives_source_delete(read_model_store, tmp_path, monkeypatch, model, molecule, sequence, native):
    results = tmp_path / 'results'
    output = results / 'job'
    output.mkdir(parents=True)
    monkeypatch.setenv('BMS_RESULTS_DIR', str(results))
    monkeypatch.setenv('BMS_EXPERIMENT_ARTIFACT_ROOT', str(tmp_path / 'blobs'))
    monkeypatch.delenv('INVOCATION_ID', raising=False)
    if native:
        image = os.environ.get('BMS_TEST_FAMILY_MSA_SIF')
        if not image:
            pytest.skip('set BMS_TEST_FAMILY_MSA_SIF to the isolated native image')
        monkeypatch.setenv('BMS_FAMILY_MSA_SIF', image)
    else:
        monkeypatch.delenv('BMS_FAMILY_MSA_SIF', raising=False)
        # Fixture process exercises the real producer/DB path, not native MAFFT.
        executable = tmp_path / 'mafft'
        executable.write_text('#!/bin/sh\nfor a in "$@"; do last="$a"; done\ncat "$last"\n')
        executable.chmod(0o755)
        monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'core.db'}")
    @event.listens_for(engine.sync_engine, 'connect')
    def foreign_keys(connection, _):
        connection.execute('PRAGMA foreign_keys=ON')
    async with engine.begin() as con:
        await con.run_sync(Base.metadata.create_all)
    core_factory = async_sessionmaker(engine, expire_on_commit=False)
    payload = {'roster': {'molecule': molecule, 'rows': [{'row_id': 'r1', 'header': 'one', 'sequence': sequence,
               'source_positions': [9, 5, 5, 0], 'transformation_provenance': 'synthetic reverse map'}]}, 'settings': {'threads': 1}}
    async with core_factory() as core:
        core.add(Job(id='canonical-job-completed', name='fixture', model_id=model, mode='family_msa',
                     status='running', queue_status='running', nextflow_run_id='unit', params=payload, output_dir=str(output)))
        await core.commit()
    await run_owned_job('canonical-job-completed', payload, str(output), core_factory)
    async with core_factory() as core:
        job = await core.get(Job, 'canonical-job-completed')
        assert job.status == 'completed'
        artifacts = (await core.scalars(select(JobArtifact))).all()
        assert {a.provenance['role'] for a in artifacts} == {'result_manifest', 'input', 'engine_log', 'receipt', 'alignment'}
        receipt = next(a for a in artifacts if a.provenance['role'] == 'receipt')
        observation = json.loads((output / receipt.logical_path).read_text())['observations']
        assert observation['output_headers'] == ['r1']
        assert observation['missing_ids'] == [] and observation['changed_residue_ids'] == []
        from services.global_experiments.adapters import registry, AdapterError
        adapter = registry.get(f'bms.family-msa.{model}.adapter.v1')
        alignment = next(a for a in artifacts if a.provenance['role'] == 'alignment')
        alignment_path = output / alignment.logical_path
        original_bytes = alignment_path.read_bytes()
        # MAFFT may change nucleotide case; compare the HTTP document to the
        # actual retained engine output rather than the submitted spelling.
        expected_aligned = ''.join(original_bytes.decode().splitlines()[1:])
        assert expected_aligned.upper() == sequence.upper()
        alignment_path.write_bytes(b'corrupt')
        with pytest.raises(AdapterError):
            await adapter.verify(core, job.id)
        alignment_path.write_bytes(original_bytes)
    async with read_model_store() as pm:
        project, _, domain = await _hierarchy(pm)
        workflow, runs = await _add_workflow_runs(pm, project_id=project.id, domain_experiment_id=domain.id)
        await _add_retry_attempts(pm, project_id=project.id, run=runs[0])
        attempt = await pm.get(ExperimentRunAttempt, 'run-attempt-completed')
        attempt.external_binding_receipt_json = '{}'
        revision = await pm.get(ExperimentRevision, workflow.current_revision_id)
        revision.canonical_payload = json.dumps({'adapter_id': f'bms.family-msa.{model}.adapter.v1'})
        attempt.terminal_receipt_json = json.dumps({'output_evidence': {'state': 'pending'}})
        await pm.commit()
        from services.family_msa import publication
        original = publication.retain_job_artifact
        calls = 0
        async def fail_after_first(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError('injected attachment failure')
            return await original(*args, **kwargs)
        monkeypatch.setattr(publication, 'retain_job_artifact', fail_after_first)
        async with core_factory() as core:
            await reconcile_run_group(pm, core, project.id, runs[0].run_group_id)
            await pm.commit()
            assert not (await pm.scalars(select(ExperimentArtifact))).all()
            monkeypatch.setattr(publication, 'retain_job_artifact', original)
            await reconcile_run_group(pm, core, project.id, runs[0].run_group_id)
            await pm.commit()
        edge = await pm.scalar(select(ExperimentLineageEdge).where(
            ExperimentLineageEdge.source_resource_id == attempt.resource_id,
            ExperimentLineageEdge.edge_key == 'verified-terminal-output'))
        assert edge is not None
        receipt = await pm.get(ExperimentExternalEntityReceipt, edge.target_resource_id)
        ack = json.loads(receipt.acknowledgement_json)
        retained = ack['metadata']['retained_artifacts']
        assert len(retained) == len(artifacts)
        before = {x['resource_id']: (await retained_path(pm, await pm.get(ExperimentArtifact, x['resource_id']))).read_bytes() for x in retained}
        from experiment_services import add_audit_event
        add_audit_event(pm, workspace_id=project.id, resource_id=project.id, event_type='workspace_owner_bound', generation=1, payload={'principal_id': 'owner'})
        await pm.commit()
        project_id, receipt_id, domain_id = project.id, receipt.id, domain.id
        other_project, _, _ = await _hierarchy(pm)
        add_audit_event(pm, workspace_id=other_project.id, resource_id=other_project.id, event_type='workspace_owner_bound', generation=1, payload={'principal_id': 'owner'})
        await pm.commit()
        other_project_id = other_project.id
        from services.global_experiments.result_surfaces import result_surface_for_receipt
        surface = await result_surface_for_receipt(pm, project_id=project_id, receipt_id=receipt_id)
        assert surface['route']['query'] == {'project_id': project_id, 'receipt_id': receipt_id}
        selected = next(x['resource_id'] for x in retained if x['role'] == 'alignment')
    # Saving a standalone Job through the same dialog attachment service must
    # retain bytes too, including upgrading a prior reference-only receipt.
    from services.global_experiments.receipts import attach_verified_entity
    async with read_model_store() as pm, core_factory() as core:
        manual_project, manual_global, manual_domain = await _hierarchy(pm)
        domain_revision = await pm.get(ExperimentRevision, manual_domain.current_revision_id)
        domain_payload = json.loads(domain_revision.canonical_payload)
        domain_payload['domain_kind'] = adapter.domain_kind
        domain_revision.canonical_payload = json.dumps(domain_payload)
        from experiment_operations import register_external_entity_receipt
        verified = await adapter.verify(core, 'canonical-job-completed')
        reference = await register_external_entity_receipt(pm, workspace_id=manual_project.id,
            store_id=verified['store_id'], entity_kind=verified['entity_kind'], entity_id=verified['entity_id'],
            generation_or_revision=verified['entity_revision_id'], content_digest=verified['content_digest'],
            availability='available', acknowledgement=verified, verification_authority=adapter.adapter_id)
        # Exercise the deployed immutable-receipt rule (the lightweight store
        # fixture does not otherwise install migration triggers).
        from sqlalchemy import text
        await pm.execute(text("CREATE TRIGGER IF NOT EXISTS test_receipt_immutable BEFORE UPDATE ON external_entity_receipts BEGIN SELECT RAISE(ABORT, 'external entity receipt is immutable'); END"))
        attachment = await attach_verified_entity(pm, core, project_id=manual_project.id,
            global_experiment_id=manual_global.id, domain_experiment_id=manual_domain.id,
            adapter_id=adapter.adapter_id, entity_id='canonical-job-completed',
            operation='link_output', role='produced', note=None, expected_head_generation=manual_project.head_generation)
        assert attachment['source_receipt_id'] == reference.id
        assert 'retained_artifacts' not in json.loads(reference.acknowledgement_json)['metadata']
        manual_project_id, manual_receipt_id = manual_project.id, reference.id
        await pm.commit()
    import httpx
    from fastapi import FastAPI, Request
    from database import get_session
    from experiment_database import get_experiment_session
    from routers.family_msa_results import router
    app = FastAPI()
    app.include_router(router)
    @app.middleware('http')
    async def principal(request: Request, call_next):
        actor = request.headers.get('x-test-actor')
        if actor:
            request.state.authenticated_principal = {'id': actor, 'roles': ['operator']}
        return await call_next(request)
    async def core_dep():
        async with core_factory() as session:
            yield session
    async def pm_dep():
        async with read_model_store() as session:
            yield session
    app.dependency_overrides[get_session] = core_dep
    app.dependency_overrides[get_experiment_session] = pm_dep
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
    job_url = '/api/family-msa/jobs/canonical-job-completed'
    assert (await client.get(job_url)).status_code == 401
    assert (await client.get(job_url, headers={'x-test-actor':'owner'})).status_code == 200
    job_doc = (await client.get(f'{job_url}/documents/{alignment.id}', headers={'x-test-actor':'owner'})).json()
    job_row = job_doc['rows'][0]
    assert job_row['aligned'] == expected_aligned
    assert job_row['source_positions'] == [9, None, None, 0]
    assert (await client.get(f'{job_url}/documents/{alignment.id}/similarity', params={'reference_row_id': job_row['row_id']})).status_code == 401
    job_sim = await client.get(f'{job_url}/documents/{alignment.id}/similarity', params={'reference_row_id': job_row['row_id']}, headers={'x-test-actor': 'owner'})
    assert job_sim.status_code == 200
    assert job_sim.json()['reference_row_id'] == job_row['row_id']
    assert job_sim.json()['pairs_complete'] is True
    assert (await client.get(f'{job_url}/documents/{alignment.id}/similarity', params={'reference_row_id': 'nonexistent'}, headers={'x-test-actor': 'owner'})).status_code == 404
    assert (await client.get(f'{job_url}/artifacts/{alignment.id}', headers={'x-test-actor':'owner'})).content == original_bytes
    async with core_factory() as core:
        await core.delete(await core.get(Job, 'canonical-job-completed'))
        await core.commit()
        assert not (await core.scalars(select(JobArtifact))).all()
    shutil.rmtree(output)
    async with read_model_store() as pm:
        for resource_id, expected in before.items():
            assert (await retained_path(pm, await pm.get(ExperimentArtifact, resource_id))).read_bytes() == expected
    async with read_model_store() as pm:
        from routers.family_msa_results import project_result_data, document
        manual_entries, manual_read = await project_result_data(pm, manual_project_id, manual_receipt_id)
        manual_alignment = next(entry['id'] for entry in manual_entries if entry['role'] == 'alignment')
        assert (await document(manual_entries, manual_read, manual_alignment))['rows'][0]['aligned'] == expected_aligned
    url = f'/api/family-msa/projects/{project_id}/receipts/{receipt_id}'
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers={'x-test-actor':'other'})).status_code == 404
    assert (await client.get(f'/api/family-msa/projects/{other_project_id}/receipts/{receipt_id}', headers={'x-test-actor':'owner'})).status_code == 404
    assert (await client.get(url, headers={'x-test-actor':'owner'})).status_code == 200
    retained_row = (await client.get(f'{url}/documents/{selected}', headers={'x-test-actor':'owner'})).json()['rows'][0]
    assert retained_row['aligned'] == expected_aligned
    assert retained_row['source_positions'] == [9, None, None, 0]
    assert (await client.get(f'{url}/documents/{selected}/similarity', params={'reference_row_id': retained_row['row_id']})).status_code == 401
    retained_sim = await client.get(f'{url}/documents/{selected}/similarity', params={'reference_row_id': retained_row['row_id']}, headers={'x-test-actor': 'owner'})
    assert retained_sim.status_code == 200
    assert retained_sim.json()['reference_row_id'] == retained_row['row_id']
    assert retained_sim.json()['pairs_complete'] is True
    assert (await client.get(f'{url}/documents/{selected}/similarity', params={'reference_row_id': 'nonexistent'}, headers={'x-test-actor': 'owner'})).status_code == 404
    assert (await client.get(f'{url}/artifacts/{selected}', headers={'x-test-actor':'owner'})).content == original_bytes
    assert (await client.get(f'{url}/artifacts/not-in-receipt', headers={'x-test-actor':'owner'})).status_code == 404
    state = {'marks': [
        {'id': 'mark', 'label': 'test', 'coordinate': {'scope': 'artifact_columns', 'artifact_id': selected, 'start': 0, 'end': 1}},
        {'id': 'duplicate', 'label': 'test', 'coordinate': {'scope': 'artifact_columns', 'artifact_id': selected, 'start': 0, 'end': 1}},
        {'id': 'unknown', 'label': 'unknown', 'coordinate': {'scope': 'artifact_columns', 'artifact_id': 'not-exported', 'start': 0, 'end': 1}}],
        'views': [{'id': 'view', 'name': 'view', 'artifact_id': selected}]}
    response = await client.post(f'/api/family-msa/projects/{project_id}/shared-state',
        headers={'x-test-actor':'owner'}, json={'name':'test marks', 'domain_experiment_id':domain_id, 'state':state})
    assert response.status_code == 201, response.text
    state_id = response.json()['id']
    import io, zipfile
    browser = await client.post(url + '/bundle', headers={'x-test-actor':'owner'}, json={'shared_state_ids':[state_id]})
    assert browser.status_code == 200, browser.text
    with zipfile.ZipFile(io.BytesIO(browser.content)) as archive:
        archive.extractall(tmp_path / 'browser-portable')
    zip_url = f'/api/family-msa/projects/{project_id}/imports/zip'
    params = {'replay_key': 'zip-roundtrip', 'domain_experiment_id': domain_id}
    assert (await client.post(zip_url, params=params, content=browser.content)).status_code == 401
    assert (await client.post(zip_url, params=params, headers={'x-test-actor':'other'}, content=browser.content)).status_code == 404
    assert (await client.post(zip_url, params={**params, 'domain_experiment_id': 'missing'}, headers={'x-test-actor':'owner'}, content=browser.content)).status_code == 404
    imported_zip = await client.post(zip_url, params=params, headers={'x-test-actor':'owner'}, content=browser.content)
    assert imported_zip.status_code == 200, imported_zip.text
    zipped = imported_zip.json()
    assert zipped['shared_state'] == 'imported_with_unresolved'
    retained = (await client.get(f"/api/family-msa/projects/{project_id}/receipts/{zipped['receipt_id']}", headers={'x-test-actor':'owner'})).json()
    zip_alignment = next(x['id'] for x in retained['artifacts'] if x['role'] == 'alignment')
    zip_state = (await client.get(f"/api/family-msa/projects/{project_id}/shared-state/{zipped['shared_states'][0]['dataset_id']}", headers={'x-test-actor':'owner'})).json()['state']
    assert zip_state['marks'][0]['coordinate']['artifact_id'] == zip_alignment
    assert (await client.get(f"/api/family-msa/projects/{project_id}/receipts/{zipped['receipt_id']}/documents/{zip_alignment}", headers={'x-test-actor':'owner'})).status_code == 200
    replay_zip = await client.post(zip_url, params=params, headers={'x-test-actor':'owner'}, content=browser.content)
    assert replay_zip.json()['replayed']
    unsafe = io.BytesIO()
    with zipfile.ZipFile(unsafe, 'w') as archive:
        archive.writestr('../escape', 'bad')
        archive.writestr('manifest.json', '{}')
    assert (await client.post(zip_url, params={**params, 'replay_key': 'unsafe'}, headers={'x-test-actor':'owner'}, content=unsafe.getvalue())).status_code == 400
    # Exercise SDK against the real mounted scratch API without network sockets.
    import asyncio
    import io
    from urllib.error import HTTPError
    from bms_alignment.http import AlignmentClient
    from bms_alignment.bundle import inspect_project_bundle
    loop = asyncio.get_running_loop()
    class AsgiOpener:
        def open(self, request, timeout):
            async def send():
                content = request.data
                if content is not None and not isinstance(content, bytes):
                    async def upload(source=content):
                        for chunk in source:
                            yield chunk
                    content = upload()
                return await client.request(request.method, request.full_url, headers=dict(request.header_items()), content=content)
            response = asyncio.run_coroutine_threadsafe(send(), loop).result(timeout=timeout)
            if response.status_code >= 400:
                raise HTTPError(request.full_url, response.status_code, 'error', {}, io.BytesIO(response.content))
            return io.BytesIO(response.content)
    sdk = AlignmentClient('http://test', headers={'x-test-actor':'owner'})
    sdk._opener = AsgiOpener()
    browser_import = await asyncio.to_thread(sdk.import_project_bundle, project_id, tmp_path / 'browser-portable', replay_key='browser-roundtrip', domain_experiment_id=domain_id)
    browser_state = await client.get(f"/api/family-msa/projects/{project_id}/shared-state/{browser_import.shared_states[0]['dataset_id']}", headers={'x-test-actor':'owner'})
    assert browser_state.status_code == 200 and len(browser_state.json()['state']['marks']) == 3
    destination = tmp_path / 'portable'
    await asyncio.to_thread(sdk.export_project_bundle, project_id, receipt_id, destination, shared_state_ids=[state_id])
    exported = inspect_project_bundle(destination)
    saved_state = json.loads((destination / exported['inventory']['shared_states'][0]['path']).read_text())
    assert saved_state['state']['marks'][0]['coordinate']['artifact_id'] == selected
    imported = await asyncio.to_thread(sdk.import_project_bundle, project_id, destination, replay_key='native-roundtrip', domain_experiment_id=domain_id)
    replay = await asyncio.to_thread(sdk.import_project_bundle_streaming, project_id, destination, replay_key='native-roundtrip', domain_experiment_id=domain_id)
    assert replay.replayed and replay.shared_states == imported.shared_states
    assert imported.shared_state == replay.shared_state == 'imported_with_unresolved'
    streamed = await asyncio.to_thread(sdk.import_project_bundle_streaming, project_id, destination, replay_key='streamed-roundtrip', domain_experiment_id=domain_id)
    assert streamed.shared_states[0]['status'] == 'imported'
    streamed_state = await client.get(f"/api/family-msa/projects/{project_id}/shared-state/{streamed.shared_states[0]['dataset_id']}", headers={'x-test-actor':'owner'})
    assert streamed_state.status_code == 200 and len(streamed_state.json()['state']['marks']) == 3
    report = imported.shared_states[0]
    assert report['status'] == 'imported'
    assert report['unresolved'] == [{'location': 'marks/2/coordinate/artifact_id', 'source_artifact_id': 'not-exported'}]
    imported_url = f'/api/family-msa/projects/{project_id}/receipts/{imported.receipt_id}'
    imported_listing = (await client.get(imported_url, headers={'x-test-actor':'owner'})).json()
    imported_alignment = next(x['id'] for x in imported_listing['artifacts'] if x['role'] == 'alignment')
    assert imported_listing['import_provenance']['artifact_id_map'][selected] == imported_alignment
    state_url = f"/api/family-msa/projects/{project_id}/shared-state/{report['dataset_id']}"
    assert (await client.get(state_url)).status_code == 401
    live = (await client.get(state_url, headers={'x-test-actor':'owner'})).json()['state']
    assert [m['coordinate']['artifact_id'] for m in live['marks']] == [imported_alignment, imported_alignment, 'not-exported']
    assert live['views'][0]['artifact_id'] == imported_alignment
    second = tmp_path / 'second-portable'
    await asyncio.to_thread(sdk.export_project_bundle, project_id, imported.receipt_id, second)
    assert len(inspect_project_bundle(second)['inventory']['shared_states']) == 1
    second_import = await asyncio.to_thread(sdk.import_project_bundle, project_id, second, replay_key='second-roundtrip', domain_experiment_id=domain_id)
    assert second_import.shared_states[0]['unresolved'][0]['source_artifact_id'] == 'not-exported'
    second_live = (await client.get(f"/api/family-msa/projects/{project_id}/shared-state/{second_import.shared_states[0]['dataset_id']}", headers={'x-test-actor':'owner'})).json()['state']
    second_listing = (await client.get(f'/api/family-msa/projects/{project_id}/receipts/{second_import.receipt_id}', headers={'x-test-actor':'owner'})).json()
    assert second_live['marks'][0]['coordinate']['artifact_id'] == next(x['id'] for x in second_listing['artifacts'] if x['role'] == 'alignment')
    import subprocess, sys
    inspected = subprocess.run([sys.executable, '-m', 'bms_alignment.cli', 'bundle', 'inspect-project', str(destination)], capture_output=True, text=True, check=True)
    assert json.loads(inspected.stdout)['inventory'] == exported['inventory']
    inventory = exported['inventory']['artifacts']
    assert {item['id'] for item in inventory} == set(before)
    for item in inventory:
        assert (destination / item['path']).read_bytes() == before[item['id']]
    portable_alignment = next(item for item in inventory if item['id'] == selected)
    assert (destination / portable_alignment['path']).read_bytes() == original_bytes
    (destination / portable_alignment['path']).write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='bundle verification failed'):
        inspect_project_bundle(destination)
    assert (await client.get(job_url, headers={'x-test-actor':'owner'})).status_code == 404
    await client.aclose()
    await engine.dispose()
