"""Native publication custody -> scratch SQLite -> existing Charts transport."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event

from database import Design, get_session
from services import scientific_analytics as analytics
import test_protenix_native_confidence as native


async def fixture(tmp_path, monkeypatch, summary, custody='local'):
    source, full, _ = native.mixed_bytes()
    raw = summary if isinstance(summary, bytes) else json.dumps(summary).encode()
    monkeypatch.setattr(native, 'mixed_bytes', lambda: (source, full, raw))
    job, design, root = native.make_publication(tmp_path, custody=custody)
    engine, factory = await native.store(tmp_path, job, design)
    return engine, factory, root


@pytest.mark.asyncio
@pytest.mark.parametrize('custody', ['local', 'retained_remote'])
async def test_charts_native_scalars_and_sources_without_spatial_reads(tmp_path, monkeypatch, custody):
    summary = dict(plddt=.5, ptm=0, iptm=.8, gpde=1.25, ranking_score=-99.2,
                   chain_plddt=[.99], has_clash=True)
    engine, factory, root = await fixture(tmp_path, monkeypatch, summary, custody)
    # Summary analytics does not require a PAE matrix or atom correspondence.
    next(root.rglob('*_full_data_sample_0.json')).unlink()
    before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}
    writes = []
    def statement(conn, cursor, sql, params, context, many):
        if sql.lstrip().split()[0].upper() in {'INSERT', 'UPDATE', 'DELETE'}:
            writes.append(sql)
    event.listen(engine.sync_engine, 'before_cursor_execute', statement)
    try:
        async with factory() as session:
            row = await session.get(Design, 'candidate')
            original = deepcopy(row.confidence_metrics)
            row.plddt_overall = 999
            row.ptm = 999
            result = await analytics.persisted_projection(row, session)
            assert result['metrics'] == {k: summary[k] for k in ('plddt', 'ptm', 'iptm', 'gpde', 'ranking_score')}
            assert result['metric_descriptors']['plddt'].unit == 'percent'
            assert result['metric_descriptors']['plddt'].scope == 'model_atom_mean'
            assert result['metric_descriptors']['gpde'].unit == 'angstrom'
            assert result['metric_descriptors']['gpde'].direction == 'lower'
            source = result['metric_sources']['plddt']
            assert source['candidate_id'] == row.provenance['native_producer']['producer_output_key']
            assert source['document_id'] == source['candidate_id']
            assert source['artifact_sha256'] == hashlib.sha256(Path(row.json_path).read_bytes()).hexdigest()
            # Drop only deliberately dirtied legacy columns before actual HTTP reads.
            await session.rollback()
            from routers.designs import router
            from routers.analytics import router as analytics_router
            app = FastAPI()
            app.include_router(router, prefix='/api/designs')
            app.include_router(analytics_router, prefix='/api/analytics')
            async def dependency():
                yield session
            app.dependency_overrides[get_session] = dependency
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                response = await client.get('/api/designs/by-job/job/plotly-metrics')
                assert response.status_code == 200, response.text
                body = response.json()
                point = body['points'][0]
                assert point['metrics'] == result['metrics']
                assert point['metric_sources'] == result['metric_sources']
                assert point['publication_state'] is None
                cohort = body['scientific_cohorts'][0]
                assert body['stats_status'] == 'not_computed'
                assert cohort['metrics']['plddt']['observed_count'] == 1
                assert cohort['metrics']['plddt']['statistics'] is None
                assert cohort['metrics']['plddt']['reason_code'] == 'not_computed'
                assert cohort['pairs']['plddt_vs_ptm']['pair_count'] == 1
                response = await client.get('/api/analytics/job/job/designs')
                assert response.status_code == 200, response.text
                assert response.json()[0]['metrics'] == result['metrics']
            assert (await session.get(Design, 'candidate')).confidence_metrics == original
            assert not session.dirty
        assert not writes
        assert {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()} == before
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize('summary,expected', [
    ({'plddt': 0, 'ptm': None}, {'plddt': ('ok', None), 'ptm': ('unavailable', 'native_null'), 'iptm': ('unavailable', 'not_reported')}),
    ({'plddt': True, 'ptm': '0.9', 'iptm': []}, {k: ('invalid', 'not_finite_real') for k in ('plddt', 'ptm', 'iptm')}),
    ({'plddt': 101, 'ptm': -1, 'iptm': 2, 'gpde': -1}, {k: ('invalid', 'out_of_range') for k in ('plddt', 'ptm', 'iptm', 'gpde')}),
    ({'full_plddt': 95, 'complex_plddt': .9, 'confidence_score': .8, 'pae': 3}, {k: ('unavailable', 'not_reported') for k in ('plddt', 'ranking_score', 'gpde')}),
])
async def test_native_missing_null_zero_invalid_and_no_aliases(tmp_path, monkeypatch, summary, expected):
    engine, factory, _ = await fixture(tmp_path, monkeypatch, summary)
    try:
        async with factory() as session:
            result = await analytics.persisted_projection(await session.get(Design, 'candidate'), session)
            for key, state in expected.items():
                assert (result['metric_states'][key].state, result['metric_states'][key].reason_code) == state
            if summary.get('plddt') == 0:
                assert result['metrics']['plddt'] == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['bytes', 'missing', 'foreign_path', 'foreign_candidate', 'nonfinite', 'duplicate'])
async def test_no_legacy_fallback_for_invalid_native_evidence(tmp_path, monkeypatch, fault):
    summary = {'plddt': 90, 'ptm': .9}
    if fault == 'nonfinite':
        summary['ptm'] = float('nan')
    elif fault == 'duplicate':
        summary = b'{"ptm":0,"ptm":1}'
    engine, factory, root = await fixture(tmp_path, monkeypatch, summary)
    try:
        async with factory() as session:
            row = await session.get(Design, 'candidate')
            row.ptm = .99
            path = Path(row.json_path)
            if fault == 'bytes': path.write_text('{"plddt": 99}')
            elif fault == 'missing': path.unlink()
            elif fault == 'foreign_path': row.json_path = str(root/'foreign.json')
            elif fault == 'foreign_candidate':
                data = deepcopy(row.provenance)
                data['native_producer']['producer_output_key'] = 'foreign_sample_0.cif'
                row.provenance = data
            result = await analytics.persisted_projection(row, session)
            assert result['metrics'] == {}
            assert result['publication_state'].reason_code == 'invalid_canonical_publication'
            assert all(s.state == 'invalid' for s in result['metric_states'].values())
            assert all(s is None for s in result['metric_sources'].values())
    finally:
        await engine.dispose()

# ---------------------------------------------------------------------------
# R1.11 / C1.11: Live reader, API, malformed/truncated, multi-seed & stale attempt
# ---------------------------------------------------------------------------


def _cf_cif_bytes(*, name='pep', b_factor=88.50):
    lines = [
        f'data_{name}', '#', f'_entry.id {name}', '#',
        'loop_', '_entity.id', '_entity.type', '1 polymer', '#',
        'loop_', '_entity_poly.entity_id', '_entity_poly.type', '1 polypeptide(L)', '#',
        'loop_', '_struct_asym.id', '_struct_asym.entity_id', 'A 1', '#',
        'loop_',
        '_atom_site.group_PDB', '_atom_site.id', '_atom_site.type_symbol',
        '_atom_site.label_atom_id', '_atom_site.label_alt_id', '_atom_site.label_comp_id',
        '_atom_site.label_asym_id', '_atom_site.label_entity_id', '_atom_site.label_seq_id',
        '_atom_site.pdbx_PDB_ins_code', '_atom_site.Cartn_x', '_atom_site.Cartn_y',
        '_atom_site.Cartn_z', '_atom_site.occupancy', '_atom_site.B_iso_or_equiv',
        '_atom_site.auth_seq_id', '_atom_site.auth_asym_id', '_atom_site.pdbx_PDB_model_num',
        f'ATOM 1 N N . ALA A 1 1 ? 0.000 0.000 0.000 1.00 {b_factor:.2f} 1 A 1',
        f'ATOM 2 C CA . ALA A 1 1 ? 1.500 0.000 0.000 1.00 {b_factor:.2f} 1 A 1',
        f'ATOM 3 C CB . ALA A 1 1 ? 2.000 1.500 0.000 1.00 {b_factor:.2f} 1 A 1',
        f'ATOM 4 N N . GLY A 1 2 ? 3.000 0.000 0.000 1.00 {b_factor:.2f} 2 A 1',
        f'ATOM 5 C CA . GLY A 1 2 ? 4.500 0.000 0.000 1.00 {b_factor:.2f} 2 A 1',
        '#',
    ]
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _cf_full_bytes(*, plddt=88.5, pae_offdiag=1.25):
    return json.dumps({
        'atom_plddts': [plddt] * 5,
        'atom_chain_ids': ['A'] * 5,
        'token_chain_ids': ['A', 'A'],
        'token_res_ids': [1, 2],
        'pae': [[0.5, pae_offdiag], [pae_offdiag, 0.4]],
        'contact_probs': [[1.0, 0.7], [0.7, 1.0]],
    }).encode('utf-8')


def _cf_summary_bytes(*, mean_plddt=88.5, ptm=0.84, chain_ptm=0.86):
    return json.dumps({
        'mean_plddt': mean_plddt,
        'ptm': ptm,
        'ranking_score': 0.89,
        'chain_ptm': [chain_ptm],
        'chain_pair_iptm': [[chain_ptm]],
        'has_clash': 0.0,
    }).encode('utf-8')


async def _setup_cf_protenix_db(
    tmp_path,
    *,
    samples,
    job_id='job-r11',
    attempt_id=None,
    job_retry_count=0,
    remote_attempt_id=None,
    remote_manifest_tamper=False,
):
    from scripts import write_structure_producer_manifest as producer
    from services import protenix_scientific_consumer as consumer
    from database import Job

    dialect = producer.COLABFOLD_CUDA_AF3_DIALECT
    native_root = tmp_path / 'native'
    for spec in samples:
        seed = spec['seed']
        cif_name = spec.get('cif_name', f'pep_sample{spec.get("sample", 0)}.cif')
        pdir = native_root / 'pep' / f'seed_{seed}' / 'predictions'
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / cif_name).write_bytes(spec['cif'])
        names = producer.protenix_confidence_names(cif_name, dialect=dialect)
        if spec.get('summary') is not None:
            (pdir / names['metrics']).write_bytes(spec['summary'])
        if spec.get('full') is not None:
            (pdir / names['pae']).write_bytes(spec['full'])

    manifest = producer.build_manifest(
        predictions_root=native_root,
        producer_method='protenix',
        producer_sample='pep',
        formats=['mmcif'],
        producer_dialect=dialect,
    )
    raw = (json.dumps(manifest, sort_keys=True, separators=(',', ':')) + '\n').encode()
    root = tmp_path / 'out'
    pub_root = root / 'run/protenix/producer'
    struct_pub = root / 'pdb_files/predictions'
    producer.write_publication(
        manifest_bytes=raw,
        native_candidates=manifest['candidates'],
        manifest=manifest,
        predictions_root=native_root,
        publication_dir=pub_root,
        published_structure_root='pdb_files/predictions',
        structure_publication_dir=struct_pub,
        producer_dialect=dialect,
        job_id=spec_job_id if (spec_job_id := samples[0].get('pub_job_id')) else None,
        attempt_id=attempt_id,
    )
    pub_path = next(pub_root.glob('*/publication.json'))
    cand_path = pub_path.with_name('producer_candidates.json')
    pub_doc = json.loads(pub_path.read_text(encoding='utf-8'))
    cand_doc = json.loads(cand_path.read_text(encoding='utf-8'))

    def _snap(p: Path):
        return consumer._snapshot_allow_empty(root, p.relative_to(root).as_posix())[0]

    candidates_pub = {}
    designs = []
    remote_items = []
    for idx, (cand, bind) in enumerate(zip(cand_doc['candidates'], pub_doc['bindings'], strict=True)):
        d_id = samples[idx].get('design_id', f'cand-{idx}')
        cif_path = root / bind['published_relative_path']
        cand_arts = {'structure': _snap(cif_path)}
        remote_items.append({
            'relative_path': bind['published_relative_path'],
            'sha256': bind['sha256'],
            'size_bytes': bind['size_bytes'],
            'is_symlink': False,
        })
        json_path = None
        if 'metrics' in bind.get('confidence', {}):
            m_desc = bind['confidence']['metrics']
            m_path = root / m_desc['published_relative_path']
            cand_arts['metrics'] = _snap(m_path)
            json_path = str(m_path)
            remote_items.append({
                'relative_path': m_desc['published_relative_path'],
                'sha256': m_desc['sha256'],
                'size_bytes': m_desc['size_bytes'],
                'is_symlink': False,
            })
        if 'pae' in bind.get('confidence', {}):
            p_desc = bind['confidence']['pae']
            remote_items.append({
                'relative_path': p_desc['published_relative_path'],
                'sha256': p_desc['sha256'],
                'size_bytes': p_desc['size_bytes'],
                'is_symlink': False,
            })
        candidates_pub[d_id] = cand_arts
        designs.append(Design(
            id=d_id, job_id=job_id, name=d_id, source_stage=None,
            pdb_path=str(cif_path), json_path=json_path,
            provenance={'native_producer': cand},
            confidence_metrics={'core_protein_candidate_artifacts': cand_arts},
        ))

    prov = {
        'core_protein_scientific_contract': 1,
        'protenix_primary_publication': [{
            'publication': _snap(pub_path),
            'producer_manifest': _snap(cand_path),
        }],
        'core_protein_candidate_publication': {
            'summary': {'stage_id': 'protenix'},
            'manifest': _snap(pub_path),
            'candidates': candidates_pub,
        },
    }
    job = Job(
        id=job_id, name=job_id, model_id='protenix', mode='complex', status='completed', params={},
        output_dir=str(root), retry_count=job_retry_count,
        remote_attempt_id=remote_attempt_id,
        execution_source_revision='rev-1' if remote_attempt_id else None,
        execution_source_tree='tree-1' if remote_attempt_id else None,
        execution_bundle_sha256=('a' * 64) if remote_attempt_id else None,
        provenance=prov,
    )
    if remote_attempt_id:
        from services.remote_execution.result_generation import identity as rg_identity
        rm_payload = {
            'schema_name': 'remote_result_manifest',
            'schema_version': 1,
            'job_id': job_id,
            'attempt_id': 'stale-attempt' if remote_manifest_tamper else remote_attempt_id,
            'source_revision': 'rev-1',
            'source_tree': 'tree-1',
            'execution_envelope_sha256': 'a' * 64,
            'artifacts': remote_items,
        }
        rm_bytes = json.dumps(rm_payload, sort_keys=True, separators=(',', ':')).encode()
        (root / 'result-manifest.json').write_bytes(rm_bytes)
        rm_sha = hashlib.sha256(rm_bytes).hexdigest()
        job.provenance = {
            **prov,
            'remote_result_generation': rg_identity(job, rm_sha),
            'remote_execution_receipt': {
                'result_manifest_sha256': rm_sha,
                'received_manifest_sha256': rm_sha,
            },
        }
    engine, factory = await native.store(tmp_path, job, designs[0], ingest=False)
    if len(designs) > 1:
        async with factory() as s:
            for extra_d in designs[1:]:
                s.add(extra_d)
            await s.commit()
    return engine, factory, root


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['summary_only', 'full_only', 'neither', 'both', 'summary_stem_both'])
async def test_r1_11_live_reader_independent_roles_summary_full_neither_both(tmp_path, mode):
    from services import protenix_scientific_consumer as consumer
    from routers.designs import router as designs_router
    from routers.analytics import router as analytics_router

    cif = _cf_cif_bytes(b_factor=88.5)
    full = _cf_full_bytes(plddt=88.5, pae_offdiag=1.25)
    summ = _cf_summary_bytes(mean_plddt=88.5, ptm=0.84, chain_ptm=0.86)
    spec = {
        'seed': 42,
        'sample': 0,
        'cif_name': 'pep_summary.cif' if mode == 'summary_stem_both' else 'pep_sample0.cif',
        'cif': cif,
        'summary': summ if mode in ('summary_only', 'both', 'summary_stem_both') else None,
        'full': full if mode in ('full_only', 'both', 'summary_stem_both') else None,
    }
    engine, factory, _ = await _setup_cf_protenix_db(tmp_path, samples=[spec])
    try:
        async with factory() as session:
            row = await session.get(Design, 'cand-0')
            # Coordinates are ALWAYS readable regardless of optional confidence roles
            doc = await consumer.scientific_document(row, session)
            assert doc is not None and doc.sourceKind == 'mmcif'

            res = await consumer.compute_persisted_native_metric(row, 'residue_plddt', session)
            chains = await consumer.compute_persisted_native_metric(row, 'chain_metrics', session)
            pae, pae_status, _ = await consumer.compute_persisted_pae(row, {'max_size': 10}, session)
            proj = await analytics.persisted_projection(row, session)

            has_summary = mode in ('summary_only', 'both', 'summary_stem_both')
            has_full = mode in ('full_only', 'both', 'summary_stem_both')

            if has_full:
                assert res.status == 'ok' and res.values == pytest.approx([0.885] * 5)
                assert pae_status['status'] == 'ok' and pae['pae_matrix'] == [[0.5, 1.25], [1.25, 0.4]]
                selected = await consumer.verified_native_design(row, session, required_roles=('structure', 'pae'))
                ipsae_art = consumer.native_ipsae_artifact(selected)
                assert ipsae_art.matrix.shape == (2, 2)
            else:
                # Summary must NEVER satisfy full_detail!
                assert res.status == 'unavailable'
                assert pae_status['status'] == 'unavailable'

            if has_summary:
                assert chains.status == 'ok' and chains.chains_ptm == {'0': 0.86}
                assert proj['metrics']['plddt'] == 88.5
                assert proj['metrics']['ptm'] == 0.84
                assert proj['metric_states']['gpde'].state == 'unavailable'
                assert proj['metric_states']['gpde'].reason_code == 'not_reported'
            else:
                assert chains.status == 'unavailable'
                # Legitimately absent summary: NO empty map posing as zero, and NOT invalid_canonical_publication
                assert proj['metrics'] == {}
                assert proj['publication_state'] is None
                for st in proj['metric_states'].values():
                    assert st.state == 'unavailable' and st.reason_code == 'not_reported' and st.value is None

            # Live FastAPI HTTP endpoints match the exact same independent role contract
            app = FastAPI()
            app.include_router(designs_router, prefix='/api/designs')
            app.include_router(analytics_router, prefix='/api/analytics')
            async def _dep():
                yield session
            app.dependency_overrides[get_session] = _dep
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                assert (await client.get('/api/designs/cand-0/pdb')).status_code == 200
                r_res = (await client.get('/api/designs/cand-0/residue-metrics')).json()
                r_ch = (await client.get('/api/designs/cand-0/chain-metrics')).json()
                r_pae = (await client.get('/api/designs/cand-0/pae')).json()
                r_an = (await client.get('/api/analytics/job/job-r11/designs')).json()[0]
                assert r_res['status'] == ('ok' if has_full else 'unavailable')
                assert r_pae['status'] == ('ok' if has_full else 'unavailable')
                assert r_ch['status'] == ('ok' if has_summary else 'unavailable')
                assert r_an['metrics'] == proj['metrics']
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['zero_byte_full', 'malformed_full', 'empty_map_summary', 'truncated_summary'])
async def test_r1_11_malformed_and_truncated_roles_stay_independent_and_never_forge_zero(tmp_path, fault):
    from services import protenix_scientific_consumer as consumer

    cif = _cf_cif_bytes(b_factor=88.5)
    full = _cf_full_bytes(plddt=88.5)
    summ = _cf_summary_bytes(mean_plddt=88.5, ptm=0.84, chain_ptm=0.86)
    if fault == 'zero_byte_full':
        full = b''
    elif fault == 'malformed_full':
        full = b'{"atom_plddts": [88.5'
    elif fault == 'empty_map_summary':
        summ = b'{}'
    elif fault == 'truncated_summary':
        summ = b'{"mean_plddt":'

    engine, factory, _ = await _setup_cf_protenix_db(
        tmp_path,
        samples=[{'seed': 42, 'sample': 0, 'cif': cif, 'summary': summ, 'full': full}],
    )
    try:
        async with factory() as session:
            row = await session.get(Design, 'cand-0')
            assert (await consumer.scientific_document(row, session)) is not None
            res = await consumer.compute_persisted_native_metric(row, 'residue_plddt', session)
            chains = await consumer.compute_persisted_native_metric(row, 'chain_metrics', session)
            _, pae_status, _ = await consumer.compute_persisted_pae(row, {'max_size': 10}, session)
            proj = await analytics.persisted_projection(row, session)

            if fault in ('zero_byte_full', 'malformed_full'):
                # Broken full_detail must NOT destroy valid summary / chain_metrics / scalars
                assert res.status == 'unavailable'
                assert pae_status['status'] == 'unavailable'
                assert chains.status == 'ok' and chains.chains_ptm == {'0': 0.86}
                assert proj['metrics']['plddt'] == 88.5
            elif fault == 'empty_map_summary':
                # Valid full_detail stays intact; empty summary {} NEVER poses as real zero
                assert res.status == 'ok' and pae_status['status'] == 'ok'
                assert chains.status == 'unavailable'
                assert proj['metrics'] == {}
                assert all(s.state == 'unavailable' and s.reason_code == 'not_reported' for s in proj['metric_states'].values())
            elif fault == 'truncated_summary':
                # Valid full_detail stays intact; truncated summary is invalid_canonical_publication
                assert res.status == 'ok' and pae_status['status'] == 'ok'
                assert chains.status == 'unavailable'
                assert proj['metrics'] == {}
                assert proj['publication_state'].reason_code == 'invalid_canonical_publication'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r1_11_repeated_sample_across_seeds_and_stale_sibling_attempt_rejected(tmp_path):
    from services import protenix_scientific_consumer as consumer

    # 1. Repeated sample0 across seed_42 and seed_43 stays completely distinct
    engine, factory, root = await _setup_cf_protenix_db(
        tmp_path / 'multiseed',
        samples=[
            {
                'design_id': 'd-seed42', 'seed': 42, 'sample': 0,
                'cif': _cf_cif_bytes(b_factor=81.0),
                'summary': _cf_summary_bytes(mean_plddt=81.0, ptm=0.71, chain_ptm=0.72),
                'full': _cf_full_bytes(plddt=81.0, pae_offdiag=2.5),
            },
            {
                'design_id': 'd-seed43', 'seed': 43, 'sample': 0,
                'cif': _cf_cif_bytes(b_factor=93.0),
                'summary': _cf_summary_bytes(mean_plddt=93.0, ptm=0.91, chain_ptm=0.92),
                'full': None,  # seed 43 is summary-only; must NEVER borrow seed 42's full_detail
            },
        ],
    )
    try:
        async with factory() as session:
            d42 = await session.get(Design, 'd-seed42')
            d43 = await session.get(Design, 'd-seed43')
            p42 = await analytics.persisted_projection(d42, session)
            p43 = await analytics.persisted_projection(d43, session)
            assert p42['metrics']['plddt'] == 81.0 and p43['metrics']['plddt'] == 93.0
            assert (await consumer.compute_persisted_pae(d42, {'max_size': 10}, session))[1]['status'] == 'ok'
            assert (await consumer.compute_persisted_pae(d43, {'max_size': 10}, session))[1]['status'] == 'unavailable'
    finally:
        await engine.dispose()

    # 2. Stale sibling directory on disk containing *_confidences.json is NEVER borrowed by summary-only attempt
    eng2, fac2, root2 = await _setup_cf_protenix_db(
        tmp_path / 'stale_dir',
        samples=[{
            'seed': 42, 'sample': 0,
            'cif': _cf_cif_bytes(b_factor=88.5),
            'summary': _cf_summary_bytes(mean_plddt=88.5),
            'full': None,
        }],
    )
    stale_dir = root2 / 'pdb_files/predictions' / ('0' * 64) / 'pep/seed_42/predictions'
    stale_dir.mkdir(parents=True)
    (stale_dir / 'pep_sample0_confidences.json').write_bytes(_cf_full_bytes(plddt=88.5))
    try:
        async with fac2() as session:
            row = await session.get(Design, 'cand-0')
            assert (await consumer.compute_persisted_native_metric(row, 'chain_metrics', session)).status == 'ok'
            assert (await consumer.compute_persisted_native_metric(row, 'residue_plddt', session)).status == 'unavailable'
            assert (await consumer.compute_persisted_pae(row, {'max_size': 10}, session))[1]['status'] == 'unavailable'
    finally:
        await eng2.dispose()

    # 3. Stale attempt_id and foreign job_id in publication receipt are rejected
    eng3, fac3, _ = await _setup_cf_protenix_db(
        tmp_path / 'stale_attempt',
        samples=[{
            'seed': 42, 'sample': 0,
            'cif': _cf_cif_bytes(b_factor=88.5),
            'summary': _cf_summary_bytes(mean_plddt=88.5),
            'full': _cf_full_bytes(plddt=88.5),
        }],
        attempt_id='attempt-0',
        remote_attempt_id='attempt-1',
    )
    try:
        async with fac3() as session:
            row = await session.get(Design, 'cand-0')
            assert (await consumer.compute_persisted_native_metric(row, 'residue_plddt', session)).status == 'unavailable'
            assert (await consumer.compute_persisted_native_metric(row, 'chain_metrics', session)).status == 'unavailable'
            proj = await analytics.persisted_projection(row, session)
            assert proj['metrics'] == {} and proj['publication_state'].reason_code == 'invalid_canonical_publication'
    finally:
        await eng3.dispose()

    # 4. Stale remote result-manifest.json is rejected even when binding['confidence'] is populated
    eng4, fac4, _ = await _setup_cf_protenix_db(
        tmp_path / 'stale_remote_manifest',
        samples=[{
            'seed': 42, 'sample': 0,
            'cif': _cf_cif_bytes(b_factor=88.5),
            'summary': _cf_summary_bytes(mean_plddt=88.5),
            'full': _cf_full_bytes(plddt=88.5),
        }],
        attempt_id='attempt-1',
        remote_attempt_id='attempt-1',
        remote_manifest_tamper=True,
    )
    try:
        async with fac4() as session:
            row = await session.get(Design, 'cand-0')
            assert (await consumer.compute_persisted_pae(row, {'max_size': 10}, session))[1]['status'] == 'unavailable'
            proj = await analytics.persisted_projection(row, session)
            assert proj['metrics'] == {} and proj['publication_state'].reason_code == 'invalid_canonical_publication'
    finally:
        await eng4.dispose()
