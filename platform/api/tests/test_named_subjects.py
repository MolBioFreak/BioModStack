"""Named records have identity outside a Project or prediction Job."""
import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from database import Base, get_session


@pytest_asyncio.fixture
async def client(tmp_path):
    from routers.subjects import router
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path / 'store.db'))
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=[
            Base.metadata.tables[k] for k in ('jobs', 'designs', 'analysis_runs', 'subject_revisions',
                'subject_links', 'structure_participants', 'structural_parts', 'user_sequences','subject_sequence_snapshots')]))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(router, prefix='/api')
    from routers.analytics import router as analytics
    app.include_router(analytics, prefix='/api/analytics')
    from experiment_database import get_experiment_session
    from experiment_models import ExperimentBase
    async with engine.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)

    @app.middleware('http')
    async def auth(request, call_next):
        request.state.authenticated_principal = {'id': request.headers.get('actor', 'alice'), 'roles': ['operator']}
        return await call_next(request)

    async def db():
        async with sessions() as s:
            yield s

    app.dependency_overrides[get_session] = db
    app.dependency_overrides[get_experiment_session] = db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test/api/') as c:
        yield c, sessions
    await engine.dispose()


@pytest.mark.asyncio
async def test_name_only_replay_and_rename(client):
    c, _ = client
    create = {'name': 'Ba', 'kind': 'protein'}
    first = (await c.post('subjects', json=create, headers={'Idempotency-Key': 'first'})).json()
    again = await c.post('subjects', json=create, headers={'Idempotency-Key': 'first'})
    assert first['id'] == again.json()['id']
    other = (await c.post('subjects', json=create, headers={'Idempotency-Key': 'other'})).json()
    assert first['id'] != other['id']
    url = 'subjects/' + first['id']
    edit = {'expected_revision': 1, 'name': 'Myo5Ba'}
    assert (await c.post(url + '/revisions', json=edit)).json()['revision'] == 2
    assert (await c.post(url + '/revisions', json=edit)).status_code == 409
    assert (await c.get(url, headers={'actor': 'bob'})).status_code == 404
    assert (await c.get(url+'?revision=1')).json()['name'] == 'Ba'
    assert (await c.get('subjects?q=Ba')).json()['total'] == 2
    assert (await c.get(url)).json()['aliases'] == ['Ba']


@pytest.mark.asyncio
async def test_exact_structure_frustration_round_trip(client):
    from database import Job, Design, AnalysisRun
    c, sessions = client
    async with sessions() as s:
        s.add(Job(id='j', name='test', model_id='protenix', mode='complex', status='completed', params={}))
        for d in ['one', 'two']:
            s.add(Design(id=d, name='same', job_id='j', pdb_path=d+'.cif'))
        for jid, source in [('fr','j'), ('wrong','other')]:
            s.add(Job(id=jid, name='stats', model_id='pytorch_frustratometer', mode='analyze',
                      status='completed', params={'source_job_id':source,'source_design_id':'two'}))
        s.add(AnalysisRun(id='summary', subject_kind='job', subject_id='fr', analysis_type='frustratometer_summary',
                          status='completed', params_hash='p', input_signature='i', code_version='v', cache_key='k'))
        await s.commit()
    resp = await c.get('subjects/structure:two/evidence')
    assert resp.status_code == 200
    data = resp.json()
    assert data['source']['href'] == '/designs/j?design_id=two&include_children=false'
    assert data['source']['producer']=='test' and data['source']['filename']=='two.cif'
    assert (await c.get('subjects/models?q=two.cif')).json()['total']==1
    assert [(a['job_id'],a['summary_ids']) for a in data['frustration']] == [('fr',['summary'])]
    assert not (await c.get('subjects/structure:one/evidence')).json()['frustration']
    assert (await c.get('subjects/structure:none/evidence')).status_code == 404
    assert (await c.post('subjects/resolve', json={'job_ids':['fr']})).json()['items'][0]['id'] == 'structure:two'
    assert not (await c.post('subjects/resolve', json={'job_ids':[]})).json()['items']
    bulk = await c.post('subjects/resolve',json={'design_ids':['two','one','missing']})
    assert bulk.status_code==200
    assert bulk.json()['unresolved']==['missing']
    assert [x['frustration_job_ids'] for x in bulk.json()['items']]==[['fr'],[]]
    # A producer lists exact outputs, not the models of its children. An analysis
    # consumes its source without claiming it as another output.
    producer = (await c.get('subjects/job:j/evidence')).json()['source']
    assert producer['output_count'] == 2
    consumer = (await c.get('subjects/job:fr/evidence')).json()['source']
    assert consumer['output_count'] == 0
    assert consumer['input_model']['design_id'] == 'two'
    assert not (await c.get('subjects/job:wrong/evidence')).json()['source']['input_model']
    assert (await c.get('subjects/sources?kind=job&q=stats')).json()['total'] == 2
    named = (await c.post('subjects', json={'name':'Target','kind':'protein'},
                         headers={'Idempotency-Key':'target'})).json()['id']
    for did in ['one','two']:
        await c.post('subjects/'+named+'/links', json={'ref':'structure:'+did, 'role':'model'})
    related = (await c.get('subjects/'+named+'/evidence')).json()
    assert related['frustration'] == []  # no protein-wide summary
    assert {r['other_id']:r['model_coverage']['frustration'] for r in related['links']} == {
        'structure:one':0, 'structure:two':1}
    filtered = await c.get('subjects/models', params={'subject_id':named, 'coverage':'frustration'})
    assert [r['design_id'] for r in filtered.json()['items']] == ['two']
    assert (await c.get('subjects/models', params={'subject_id':named},headers={'actor':'bob'})).status_code == 404
    assert (await c.get('subjects/models', params={'subject_id':''})).status_code == 422


@pytest.mark.asyncio
async def test_exact_links_replay_and_withdrawal(client):
    from database import Job, Design
    c, sessions = client
    async with sessions() as s:
        s.add(Job(id='j', name='test', model_id='protenix', mode='complex', status='completed', params={}))
        s.add(Design(id='one', name='sample 1', job_id='j', pdb_path='one.cif'))
        await s.commit()
    obj = (await c.post('subjects', json={'name':'Ba','kind':'protein'}, headers={'Idempotency-Key':'k'})).json()
    base = 'subjects/' + obj['id']
    for chain in ['B', 'C', 'B']:
        pin = {'ref':'structure:one','role':'component','scope':chain}
        result = await c.post(base + '/links', json=pin)
        assert result.status_code == 200
    assert len((await c.get(base+'/evidence')).json()['links']) == 2
    assert len((await c.get(base+'/evidence?limit=1')).json()['links'])==1
    assert (await c.get(base+'/evidence?limit=1&offset=1')).json()['links'][0]['scope']=='C'
    assert (await c.get('subjects/models?coverage=unlinked')).json()['total']==0
    assert (await c.get('subjects/models?coverage=unlinked',headers={'actor':'bob'})).json()['total']==1
    reverse = 'subjects/structure:one/evidence'
    assert len((await c.get(reverse)).json()['links']) == 2
    await c.post(base + '/links', json={**pin,'withdraw':True})
    assert [x['scope'] for x in (await c.get(reverse)).json()['links']] == ['C']
    assert not (await c.get(reverse,headers={'actor':'bob'})).json()['links']
    assert (await c.get('subjects/models?q=sample')).json()['total'] == 1


@pytest.mark.asyncio
async def test_projection_keeps_partner_scope(client):
    from database import Job, Design, AnalysisRun
    from services.subjects import project_participants
    c, sessions = client
    async with sessions() as s:
        s.add(Job(id='j', name='stats', model_id='protenix', mode='complex', status='completed', params={}))
        for d in ['one','two']:
            s.add(Design(id=d,name=d,job_id='j',pdb_path=d+'.cif'))
        for chain in ['B','C']:
            run = AnalysisRun(id=chain, subject_kind='selection', subject_id='sel', analysis_type='cohort_structural_compare_v1',
                params_json={'partner_chain':chain},status='completed', params_hash='p', input_signature='i', code_version='v', cache_key='k')
            s.add(run)
            await s.flush()
            for _ in range(2):
                await project_participants(s,run,{'models':[{'job_id':'j','design_id':'two'},{'job_id':'wrong','design_id':'one'}]})
        await s.commit()
    rows = (await c.get('subjects/structure:two/evidence')).json()['analyses']
    assert sorted((r['run_id'], r['scope']) for r in rows)==[('B','B'),('C','C')]
    reverse = await c.get('subjects/participants/B?limit=1')
    assert reverse.status_code==200
    assert reverse.json()['items'][0]['design_id']=='two'
    assert reverse.json()['items'][0]['scope']=='B'
    assert (await c.get('subjects/participants/B?offset=1')).json()['items']==[]
    assert not (await c.get('subjects/structure:one/evidence')).json()['analyses']


@pytest.mark.asyncio
async def test_project_membership_independent(client):
    from experiment_models import ExperimentResource, ExperimentAuditEvent
    c, sessions = client
    async with sessions() as s:
        for p in ['first','second']:
            s.add(ExperimentResource(id=p,kind='workspace'))
            s.add(ExperimentAuditEvent(id=p,workspace_id=p,resource_id=p,generation=1,
                event_type='workspace_owner_bound',payload_json='{"principal_id":"alice"}'))
        await s.commit()
    res = await c.post('subjects', json={'name':'GTD','kind':'construct'}, headers={'Idempotency-Key':'n'})
    rid = res.json()['id']
    url = f'subjects/{rid}/membership'
    for p in ['first', 'second']:
        r = await c.post(url,json={'project_id':p, 'include':True})
        assert r.status_code == 200, r.text
    assert (await c.get('subjects?project_id=first',headers={'actor':'bob'})).status_code==404
    assert (await c.get('subjects?project_id=first')).json()['total']==1
    assert (await c.post(url,json={'project_id':'first','include':False})).status_code==200
    assert (await c.get('subjects?project_id=first')).json()['total']==0
    assert (await c.get('subjects?project_id=second')).json()['total']==1
    assert (await c.get(f'subjects/{rid}/memberships')).json()['project_ids']==['second']
    assert (await c.get(f'subjects/{rid}/memberships',headers={'actor':'bob'})).status_code==404
    assert (await c.get('subjects')).json()['total']==1


@pytest.mark.asyncio
async def test_sequence_snapshot_is_not_retargeted(client):
    from database import UserSequence
    c, sessions = client
    async with sessions() as s:
        s.add(UserSequence(id='a', name='original', length=3, sequence='MNN'))
        await s.commit()
    r = await c.post('subjects',json={'kind':'protein','name':'reference'},headers={'Idempotency-Key':'t'})
    rid = 'subjects/'+r.json()['id']
    pick = await c.get('subjects/sources?kind=protein_sequence&q=orig')
    assert pick.status_code==200
    key = pick.json()['items'][0]['id']
    res = await c.post(rid+'/links',json={'ref':key,'role':'sequence'})
    assert res.status_code==200,res.text
    async with sessions() as s:
        (await s.get(UserSequence,'a')).sequence='MAA'
        await s.commit()
    original = await c.get('subjects/'+key+'/evidence')
    assert original.json()['source']['sequence']=='MNN'
    assert original.json()['links'][0]['other_id']==r.json()['id']
    assert (await c.get('subjects/'+key+'/evidence',headers={'actor':'bob'})).status_code==404
    assert (await c.get('subjects?q=MNN')).json()['total']==1
    assert (await c.get('subjects?q=MAA')).json()['total']==0


@pytest.mark.asyncio
async def test_table_participants_not_imputed_to_siblings(client):
    from database import Job,Design
    from services.project_cohort_stats import TableObservation,persist_protein_stats_run, PROTEIN_COHORT_GROUP_COMPARE_V1
    c, sessions = client
    source = dict(design_id='two',job_id='j',row=2,metrics=['m'])
    obs = TableObservation(label='group',group='A',metrics={'m':2},source_job_ids=['j'],source_rows=[2],source_models=[source])
    assert obs.model_dump()['source_models']==[source]
    async with sessions() as s:
        s.add(Job(id='j', name='stats', model_id='protenix', mode='complex', status='completed', params={}))
        for d in ['one','two']:
            s.add(Design(id=d,name=d,job_id='j',pdb_path=d+'.cif'))
        await s.commit()
        rid=await persist_protein_stats_run(s,analysis_type=PROTEIN_COHORT_GROUP_COMPARE_V1,
            request_payload={'observations':[obs.model_dump()]},job_ids=['j'],selection_sig='selection',
            params_hash='p',input_sig='i',response_dict={'units':[obs.model_dump()]})
    assert (await c.get('subjects/structure:two/evidence')).json()['analyses'][0]['run_id']==rid
    assert not (await c.get('subjects/structure:one/evidence')).json()['analyses']


@pytest.mark.asyncio
async def test_explicit_surface_keeps_siblings_separate(client):
    from database import Job, Design, AnalysisRun
    from routers.analytics import StructuralBatch, submit_structural_batch
    from services.structural_surface_analytics import normalize_structural_surface_params
    from fastapi import HTTPException
    c,sessions=client
    async with sessions() as db:
        db.add(Job(id='j', name='siblings', model_id='protenix', mode='complex', status='completed', params={}))
        for name in ['a','b']:
            db.add(Design(id=name, name=name, job_id='j',pdb_path=name+'.cif'))
        await db.commit()
        req=StructuralBatch(kind='surface', settings={'job_ids':['j'], 'exact_design_ids':['a','b']})
        parts=(await submit_structural_batch(req, db))['parts']
        assert len(parts)==2
        assert len({p['run_id'] for p in parts})==2
        for p,name in zip(parts,['a','b']):
            assert p['reference_design_id'] == name
            run=await db.get(AnalysisRun,p['run_id'])
            assert normalize_structural_surface_params(run.params_json)['design_by_job']=={'j':name}
        for invalid in [[],['b','missing']]:
            with pytest.raises(HTTPException):
                await submit_structural_batch(StructuralBatch(kind='surface',settings={'job_ids':['j'],'exact_design_ids':invalid}),db)
    for name in ['a','b']:
        a=(await c.get('subjects/structure:'+name+'/evidence')).json()['analyses']
        assert len(a)==1 and a[0]['role']=='selected' and a[0]['status']=='queued'

@pytest.mark.asyncio
async def test_named_inputs_are_exact_and_follow_native_publication(client):
    from database import Job, Design
    c, sessions = client
    inputs = [dict(type='protein', name='same', id='A', count=2, copy_ids=['A','B'], sequence='ABCD'),
              dict(type='protein', name='same', id='C', sequence='ABCD')]
    async with sessions() as db:
        for jid, status in [('original','cancelled'), ('retry','queued')]:
            db.add(Job(id=jid, name='run', model_id='protenix', mode='complex', status=status,
                       lineage_root_job_id='original', params={'complex_components':inputs}))
        await db.commit()
    page = await c.get('subjects/inputs?q=same')
    assert page.status_code == 200
    rows = page.json()['items']
    assert page.json()['total'] == len({x['id'] for x in rows}) == 4
    item = next(x for x in rows if x['job_id']=='retry' and x['component']=='A')
    assert item['copies']==['A','B'] and item['output_count']==0
    key = item['id']
    async with sessions() as db:
        for name in ['one','two']:
            db.add(Design(id=name,name=name,job_id='retry',pdb_path=name+'.cif'))
        db.add(Design(id='sibling',name='sibling',job_id='original',pdb_path='other.cif'))
        await db.commit()
    model=(await c.get('subjects/structure:one/evidence')).json()
    assert {x['id'] for x in model['inputs']}=={x['id'] for x in rows if x['job_id']=='retry'}
    detail=(await c.get('subjects/'+key+'/evidence')).json()['source']
    assert detail['sequence']=='ABCD' and detail['output_count']==2
    assert detail['status']=='queued'
    batch={'inputs':[key, key, next(x['id'] for x in rows if x['job_id']=='original' and x['component']=='A')]}
    saved=await c.post('subjects/adopt',json=batch)
    assert saved.status_code == 200
    assert saved.json()['created']==2
    adopted=saved.json()['items'][0]['id']
    assert (await c.post('subjects/adopt',json=batch)).json()['created']==0
    assert (await c.get('subjects/'+adopted+'/evidence')).json()['links'][0]['other_id']==key
    assert (await c.get('subjects/models',params={'subject_id':adopted})).json()['total']==2
    assert (await c.get('subjects/structure:one/evidence')).json()['inputs'][0]['records'][0]['id']==adopted
    assert not (await c.get('subjects/structure:one/evidence',headers={'actor':'bob'})).json()['inputs'][0]['records']
    from experiment_models import ExperimentResource, ExperimentAuditEvent, ExperimentExternalEntityReceipt
    async with sessions() as db:
        db.add(ExperimentResource(id='work',kind='workspace'))
        db.add(ExperimentAuditEvent(id='bound',workspace_id='work',resource_id='work',generation=1,
            event_type='workspace_owner_bound',payload_json='{"principal_id":"alice"}'))
        db.add(ExperimentExternalEntityReceipt(id='receipt',workspace_id='work',resource_id='work',
            entity_kind='typed_core_job_result',store_id='core',entity_id='retry',generation_or_revision='1',content_digest='0'*64))
        await db.commit()
    project=(await c.get('subjects?project_id=work')).json()
    assert project['total']==1 and project['items'][0]['id']==adopted
    assert project['items'][0]['membership']=='from prediction'
    assert project['items'][0]['producer']=='run' and project['items'][0]['copies']==['A','B']
    assert (await c.get('subjects/models?coverage=unlinked')).json()['total']==0
    assert (await c.get('subjects/models?coverage=unlinked',headers={'actor':'bob'})).json()['total']==3
    assert (await c.get('subjects/inputs?project_id=work',headers={'actor':'bob'})).status_code==404
    assert (await c.post('subjects/'+adopted+'/links',json={'ref':key,'role':'component','scope':'','withdraw':True})).status_code==200
    assert (await c.post('subjects/adopt',json=batch)).json()['created']==0
    assert (await c.get('subjects/models',params={'subject_id':adopted})).json()['total']==0
    page=(await c.get('subjects/models',params={'subject_id':key})).json()
    assert {x['design_id'] for x in page['items']}=={'one','two'}
    record=(await c.post('subjects',json={'kind':'construct','name':'Curated'},headers={'Idempotency-Key':'named'})).json()['id']
    relation={'ref':key,'role':'component','scope':'B'}
    assert (await c.post('subjects/'+record+'/links',json=relation)).status_code==200
    assert (await c.get('subjects/models',params={'subject_id':record})).json()['total']==2
    assert (await c.post('subjects/'+record+'/links',json={**relation,'withdraw':True})).status_code==200
    assert (await c.get('subjects/models',params={'subject_id':record})).json()['total']==0
    async with sessions() as db:
        retry=await db.get(Job,'retry')
        retry.params={'complex_components':[{**inputs[0],'sequence':'EFGH'}]}
        await db.commit()
    assert (await c.get('subjects/'+key+'/evidence')).status_code==404

@pytest.mark.asyncio
async def test_batch_model_ownership_never_broadens_to_all_targets(client):
    from database import Job, Design
    from services.nextflow import sequence_batch_roster
    c,sessions=client
    payload=dict(sequence_batch_component_id='A',sequence_batch_prefix='variant',
                 complex_components=[dict(type='protein',id='A',sequence='ACDE',name='placeholder'),
                                     dict(type='protein',id='B',sequence='FGHI',name='shared')],
                 sequence_batch_entries=[dict(name='duplicate',sequence='ACDE'),dict(name='duplicate',sequence='KLMN')])
    async with sessions() as db:
        db.add(Job(id='batch',name='batch test',model_id='protenix',mode='complex',status='completed',params=payload))
        for i,entry in enumerate(sequence_batch_roster(payload)):
            name=entry['name']
            db.add(Design(id=str(i),job_id='batch',name='same',pdb_path=f'outputs/{name}/seed_101/predictions/{name}_sample0.cif'))
        db.add(Design(id='unknown',job_id='batch',name='same',pdb_path='orphan.cif'))
        await db.commit()
    page=(await c.get('subjects/inputs')).json()
    assert page['total']==3
    targets=(await c.get('subjects/inputs?q=duplicate')).json()['items']
    assert len(targets)==2
    for row in targets:
        assert row['output_count']==1
        key=row['id']
        idx=row['batch_index']-1
        assert (await c.get('subjects/'+key)).json()['sequence']==payload['sequence_batch_entries'][idx]['sequence']
        saved=(await c.post('subjects/adopt',json={'inputs':[key]})).json()['items'][0]['id']
        for ref in (key,saved):
            models=(await c.get('subjects/models',params={'subject_id':ref})).json()
            assert [m['design_id'] for m in models['items']]==[str(idx)]
        result=(await c.get(f'subjects/structure:{idx}/evidence')).json()
        assert {r['id'] for r in result['inputs'] if r['component']=='A'}=={key}
    unknown=(await c.get('subjects/structure:unknown/evidence')).json()
    assert [r['component'] for r in unknown['inputs']]==['B']
    assert (await c.get('subjects/models?coverage=unlinked')).json()['total']==1

@pytest.mark.asyncio
async def test_recover_structural_parts_from_reused_child(client, monkeypatch):
    from database import AnalysisRun, Job, Design
    from services import structural_cross_analysis as cross
    monkeypatch.setattr(cross, 'MAX_JOBS_PER_SURFACE_ANALYSIS', 2)
    c, sessions = client
    async with sessions() as db:
        for j in ['r','a','b']:
            db.add(Job(id=j, name=j, model_id='protenix', mode='complex', status='completed', params={}))
            db.add(Design(id='m'+j, job_id=j, name=j, pdb_path=j+'.cif'))
        await db.commit()
    payload={'kind':'surface','settings':{'job_ids':['r','a','b'],'exact_design_ids':['mr','ma','mb']}}
    result=(await c.post('analytics/structural-batch',json=payload)).json()
    ids=[part['run_id'] for part in result['parts']]
    assert len(ids)==2
    url='analytics/structural-batch/by-run/'+ids[-1]
    restored=await c.get(url)
    assert restored.status_code==200
    assert [p['run_id'] for p in restored.json()['batches'][0]['parts']]==ids
    async with sessions() as db:
        for k,j in zip(ids,['a','b']):
            run=await db.get(AnalysisRun,k)
            run.status='completed'
            run.result_inline_json={'jobs':[{'job_id':v,'design_id':'m'+v,'whole_domain':{'sasa':44}} for v in ['r',j]],
                                    'pairwise_charge_diffs':[{'job_a_id':'r','job_b_id':j}]}
        await db.commit()
    again=(await c.post('analytics/structural-batch',json=payload)).json()
    assert [p['run_id'] for p in again['parts']]==ids
    assert again['batch_id']==result['batch_id']
    assert len((await c.get(url)).json()['batches'])==1
    async with sessions() as db:
        db.add(Job(id='c', name='c', model_id='protenix', mode='complex', status='completed', params={}))
        db.add(Design(id='mc', job_id='c', name='c', pdb_path='c.cif'))
        await db.commit()
    overlap=(await c.post('analytics/structural-batch',json={'kind':'surface','settings':{'job_ids':['r','a','c'],'exact_design_ids':['mr','ma','mc']}})).json()
    assert overlap['parts'][0]['run_id']==ids[0]
    assert overlap['batch_id']!=result['batch_id']
    assert len((await c.get('analytics/structural-batch/by-run/'+ids[0])).json()['batches'])==2
    merged=(await c.get('analytics/structural-batch/'+result['batch_id'])).json()
    assert merged['models']==3 and merged['pairs']==2 and merged['missing_pairs']==1
    assert merged['missing_examples']==[['ma','mb']]
    assert len(merged['rows'])==4 and [r['reference'] for r in merged['rows']].count(True)==2
    assert [r['ordinal'] for r in merged['rows']] == [1, 1, 2, 2]
    assert merged['minimum_missing_pairs'] == 1
    assert merged['rows'][0]['data']['whole_domain']['sasa']==44
    assert len(merged['comparisons'])==2
    async with sessions() as db:
        second=await db.get(AnalysisRun,ids[-1])
        second.result_inline_json=None
        await db.commit()
    partial=(await c.get('analytics/structural-batch/'+result['batch_id'])).json()
    assert partial['models']==2 and partial['missing_pairs']==2 and partial['minimum_missing_pairs'] == 2 and partial['unavailable']==[ids[-1]]


@pytest.mark.asyncio
async def test_flat_boltz2_and_protenix_batch_paths_and_implicit_receptor(client):
    from database import Job, Design
    from services.nextflow import sequence_batch_roster
    from services.subject_inputs import output_target
    c, sessions = client
    boltz_params = dict(
        sequence_batch_component_id='E', sequence_batch_prefix='variant',
        complex_components=[dict(type='protein', id='A', sequence='ACDE', name='receptor'),
                            dict(type='protein', id='E', sequence='FGHI', name='placeholder')],
        sequence_batch_entries=[dict(name='v1', sequence='KLMN'), dict(name='v2', sequence='PQRS')],
    )
    flat_protenix_params = dict(
        sequence_batch_component_id='A', sequence_batch_prefix='Sample_Sequence',
        complex_components=[dict(type='protein', id='A', sequence='ACDE', name='placeholder')],
        sequence_batch_entries=[dict(name='s1', sequence='WXYZ')],
    )
    implicit_params = dict(
        sequence_batch_prefix='binder',
        complex_components=[dict(type='protein', id='A', sequence='ACDE', name='static_receptor')],
        sequence_batch_entries=[dict(name='b1', sequence='MNPQ')],
    )
    async with sessions() as db:
        db.add(Job(id='bj', name='boltz batch', model_id='boltz2', mode='complex', status='completed', params=boltz_params))
        for i, entry in enumerate(sequence_batch_roster(boltz_params)):
            db.add(Design(id=f'bd{i}', job_id='bj', name=f'b{i}', pdb_path=f"bms_results/run/pdb_files/predictions/{entry['name']}_model_9.pdb"))
        db.add(Job(id='pj', name='protenix flat', model_id='protenix', mode='complex', status='completed', params=flat_protenix_params))
        p_target = sequence_batch_roster(flat_protenix_params)[0]['name']
        db.add(Design(id='pd0', job_id='pj', name='p0', pdb_path=f"bms_results/run/pdb_files/predictions/{p_target}_sample_4.cif"))
        db.add(Job(id='ij', name='implicit binder', model_id='protenix', mode='complex', status='completed', params=implicit_params))
        await db.commit()

    # Ownership guards stay strict on spoofed nested paths and arbitrary directories
    assert output_target('outputs/wrong_dir/seed_101/predictions/right_target_sample0.cif') is None
    assert output_target('/tmp/other/predictions/v1_model_0.pdb') is None

    boltz_rows = (await c.get('subjects/inputs?q=v1')).json()['items']
    assert len(boltz_rows) == 1 and boltz_rows[0]['output_count'] == 1
    assert [m['design_id'] for m in (await c.get('subjects/models', params={'subject_id': boltz_rows[0]['id']})).json()['items']] == ['bd0']
    ev_bd0 = (await c.get('subjects/structure:bd0/evidence')).json()
    assert {r['name'] for r in ev_bd0['inputs']} == {'receptor', 'v1'}

    prot_rows = (await c.get('subjects/inputs?q=s1')).json()['items']
    assert len(prot_rows) == 1 and prot_rows[0]['output_count'] == 1

    imp_rows = (await c.get('subjects/inputs?q=static_receptor')).json()['items']
    assert len(imp_rows) == 1 and imp_rows[0]['component'] == 'A'


@pytest.mark.asyncio
async def test_alias_removal_link_context_adopt_relink_and_archive_unlinked(client):
    from database import Job, Design
    c, sessions = client
    async with sessions() as db:
        db.add(Job(id='jctx', name='Myo5A Fold', model_id='protenix', mode='monomer', status='completed',
                   params={'sequence_name': 'Myo5A_GTD', 'sequence': 'MKTAYIAK'}))
        db.add(Design(id='dctx', job_id='jctx', name='model_0', pdb_path='out/myo5a_sample_0.cif'))
        await db.commit()

    # Alias removal works when editing without renaming; rename still retains prior name
    rec = (await c.post('subjects', json={'kind': 'protein', 'name': 'Myo5A', 'aliases': ['typo', 'keep']}, headers={'Idempotency-Key': 'k-al'})).json()
    rev2 = (await c.post(f"subjects/{rec['id']}/revisions", json={'name': 'Myo5A', 'aliases': ['keep'], 'expected_revision': 1})).json()
    assert rev2['aliases'] == ['keep']
    rev3 = (await c.post(f"subjects/{rec['id']}/revisions", json={'name': 'Myo5A_renamed', 'expected_revision': 2})).json()
    assert set(rev3['aliases']) == {'keep', 'Myo5A'}

    # Adopt -> linked() exposes other_kind & other_context -> withdraw -> input evidence exposes adopted_record
    inp = (await c.get('subjects/inputs?q=Myo5A_GTD')).json()['items'][0]
    adopted = (await c.post('subjects/adopt', json={'inputs': [inp['id']]})).json()['items'][0]['id']
    ev_adopted = (await c.get(f'subjects/{adopted}/evidence')).json()
    assert ev_adopted['links'][0]['other_kind'] == 'protein input'
    assert 'Myo5A Fold' in (ev_adopted['links'][0]['other_context'] or '')

    await c.post(f"subjects/{adopted}/links", json={'ref': inp['id'], 'role': 'component', 'scope': '', 'withdraw': True})
    ev_inp = (await c.get(f"subjects/{inp['id']}/evidence")).json()
    assert ev_inp['source']['has_component_link'] is False
    assert ev_inp['source']['adopted_record']['id'] == adopted

    # Archiving a linked named record returns its model to coverage=unlinked
    await c.post(f"subjects/{rec['id']}/links", json={'ref': 'structure:dctx', 'role': 'model', 'scope': ''})
    assert [m['design_id'] for m in (await c.get('subjects/models?coverage=unlinked')).json()['items']] == []
    await c.post(f"subjects/{rec['id']}/revisions", json={'name': 'Myo5A_renamed', 'archived': True, 'expected_revision': 3})
    assert [m['design_id'] for m in (await c.get('subjects/models?coverage=unlinked')).json()['items']] == ['dctx']


@pytest.mark.asyncio
async def test_source_search_matches_receipt_title_and_degrades_on_broken_projects_store(client, tmp_path):
    import json
    from experiment_database import create_experiment_engine, create_experiment_session_factory, get_experiment_session
    from experiment_models import ExperimentAuditEvent, ExperimentExternalEntityReceipt as Receipt, ExperimentResource
    c, sessions = client
    ws_id = 'search-proj'
    async with sessions() as es:
        es.add(ExperimentResource(id=ws_id, kind='workspace'))
        await es.flush()
        es.add(ExperimentAuditEvent(id='ae-search', workspace_id=ws_id, resource_id=ws_id, generation=1,
            event_type='workspace_owner_bound', payload_json='{"principal_id":"alice"}'))
        ack = json.dumps({
            'schema': 'bms.global.external-entity-receipt.v1',
            'verifier_id': 'test', 'store_id': 'family_msa', 'entity_kind': 'family_msa_import',
            'entity_id': 'ent-opaque-1', 'entity_revision_id': '1', 'content_digest': 'dig1',
            'source_build_revision': 'rev', 'verified_at': '2026-12-12T00:00:00Z',
            'reopen_uri': '/alignments', 'metadata': {'title': 'Teleost Myosin V Family MSA'},
        })
        es.add(Receipt(
            id='rec-title-1', workspace_id=ws_id, resource_id=ws_id, store_id='family_msa',
            entity_kind='family_msa_import', entity_id='ent-opaque-1', generation_or_revision='1',
            content_digest='dig1', availability='available', verification_authority='test',
            acknowledgement_json=ack, created_at='2026-12-12T00:00:00Z',
        ))
        es.add(Receipt(
            id='rec-badjson', workspace_id=ws_id, resource_id=ws_id, store_id='family_msa',
            entity_kind='family_msa_import', entity_id='ent-bad', generation_or_revision='1',
            content_digest='dig2', availability='available', verification_authority='test',
            acknowledgement_json='{not-json', created_at='2026-12-12T00:00:00Z',
        ))
        await es.commit()

    found = (await c.get('subjects/sources', params={'kind': 'alignment', 'project_id': ws_id, 'q': 'Teleost'})).json()
    assert found['total'] == 1 and found['items'][0]['id'] == 'receipt:rec-title-1:dig1'

    rec = (await c.post('subjects', json={'kind': 'protein', 'name': 'MyoBrokenExp'}, headers={'Idempotency-Key': 'k-be'})).json()
    assert (await c.post(f"subjects/{rec['id']}/links", json={'ref': 'receipt:rec-title-1:dig1', 'role': 'alignment', 'scope': ''})).status_code == 200

    # Swap experiment DB to an uninitialized SQLite file: evidence must return 200 and hide unverified receipts
    test_app = c._transport.app
    exp_override = test_app.dependency_overrides[get_experiment_session]
    broken_eng = create_experiment_engine(f"sqlite+aiosqlite:///{tmp_path / 'broken_exp.db'}")
    broken_sess = create_experiment_session_factory(broken_eng)
    async def ov_broken():
        async with broken_sess() as s:
            yield s
    test_app.dependency_overrides[get_experiment_session] = ov_broken
    try:
        ev = await c.get(f"subjects/{rec['id']}/evidence")
        assert ev.status_code == 200
        assert ev.json()['links'] == []
    finally:
        test_app.dependency_overrides[get_experiment_session] = exp_override
        await broken_eng.dispose()
