"""Lane 6 verification: BoltzGen retained design vs observation refs and OpenDDE CO native_output_id."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from database import Design, Job, JobArtifact
from routers import jobs
from schemas import CandidateRef
from services import binder_selected_round as selected_round
from services import boltzgen_candidate_publication as bg_pub
from services import rfd4_proteina_results as native_results
from test_binder_continuation import PDB, selected
from test_core_protein_candidates import setup
from test_project_workflow_setups import setup_store

SCRIPTS = Path(__file__).resolve().parents[3] / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from filter_boltzgen import run_strict_filter


@pytest.fixture(autouse=True)
def isolated_scientific_artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv('BMS_SCIENTIFIC_ARTIFACT_ROOT', str(tmp_path / 'scientific_artifacts'))


def _build_boltzgen_publication(output_dir: Path) -> Path:
    source = output_dir / 'native'
    source.mkdir(parents=True, exist_ok=True)
    out = output_dir / 'collected' / 'boltzgen_filtered'
    out.mkdir(parents=True, exist_ok=True)
    pdbs, jsons = [], []
    complex_pdb = (
        'ATOM      1  CA  ALA A   1       1.000   2.000   3.000  1.00 80.00           C\n'
        'ATOM      2  CA  GLY B   1       6.000   2.000   3.000  1.00 80.00           C\n'
        'END\n'
    )
    candidates = [
        ('keep_a', 0.92, 0.88, 0.4),
        ('reject_thresh', 0.80, 0.70, 5.5),
        ('reject_budget', 0.55, 0.65, 0.8),
    ]
    for name, ptm, aff, rmsd in candidates:
        pdb = source / f'{name}.pdb'
        pdb.write_text(complex_pdb, encoding='utf-8')
        meta = source / f'confidence_{name}.json'
        meta.write_text(
            json.dumps({
                'design_id': name,
                'design_ptm': ptm,
                'affinity_probability': aff,
                'filter_rmsd': rmsd,
                'source': 'boltzgen',
                'metrics_source': 'npz',
            }),
            encoding='utf-8',
        )
        pdbs.append(str(pdb))
        jsons.append(str(meta))
    run_strict_filter(SimpleNamespace(
        pdbs=pdbs,
        jsons=jsons,
        out_dir=str(out),
        filter_biased='false',
        metrics_override=None,
        additional_filters=None,
        size_buckets=None,
        boltzgen_min_plddt=None,
        boltzgen_min_conf_score=None,
        boltzgen_max_rmsd=2.0,
        budget=1,
        alpha=0,
    ))
    return out


@pytest.mark.asyncio
async def test_boltzgen_retained_design_ref_and_rejected_observation_ref_roundtrip(selected, setup_store):
    client, session, _, _, tmp = selected
    client._transport.app.include_router(jobs.router, prefix='/api/jobs')

    output = tmp / 'results' / 'bg_lane6'
    output.mkdir(parents=True, exist_ok=True)
    _build_boltzgen_publication(output)

    target = tmp / 'inputs' / 'independent_target.pdb'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(PDB.replace('ALA A', 'GLY B'), encoding='utf-8')

    job = Job(
        id='bg-lane6',
        name='BoltzGen Lane 6',
        model_id='boltzgen',
        mode='protein_binder',
        params={'target_pdb': str(target), 'binder_chains': ['A'], 'target_chains': ['B']},
        status='completed',
        queue_status='completed',
        awaiting_input=False,
        output_dir=str(output),
        provenance={'core_protein_scientific_contract': 1},
    )
    session.add(job)
    await session.commit()

    persisted = await bg_pub.ingest(job, output, session, commit=True)
    assert persisted == 1

    design = await session.scalar(select(Design).where(Design.job_id == job.id))
    assert design is not None and design.name == 'keep_a'
    filter_artifact = await session.scalar(
        select(JobArtifact).where(
            JobArtifact.owner_job_id == job.id,
            JobArtifact.logical_path == 'boltzgen/native/filter_summary.json',
        )
    )
    assert filter_artifact is not None

    paged = await bg_pub.read_published_generation_page(job, session, offset=0, limit=10)
    full = await bg_pub.read_published_generation_results(job, session, offset=0, limit=10)
    assert paged['records'] == full['records']
    by_candidate = {row['candidate_id']: row for row in paged['records']}
    assert set(by_candidate) == {'keep_a', 'reject_thresh', 'reject_budget'}

    # W1: retained candidate emits coordinate-bearing kind='design' ref with exact artifact_id, never native_observation.
    retained = by_candidate['keep_a']
    assert retained['selected'] is True
    assert retained['disposition'] == 'passed'
    assert retained['design_id'] == design.id
    primary_artifact_id = retained['structures'][0]['artifact_id']
    assert retained['candidate_ref'] == {
        'kind': 'design',
        'job_id': job.id,
        'design_id': design.id,
        'document': {'artifact_id': primary_artifact_id},
    }
    assert selected_round.wire(retained['candidate_ref']) == retained['candidate_ref']
    CandidateRef.model_validate(retained['candidate_ref'])

    # W1: rejected/unselected observation-only candidates remain native_observation.
    for rejected_id, expected_disposition in [('reject_thresh', 'rejected_threshold'), ('reject_budget', 'passed')]:
        obs = by_candidate[rejected_id]
        assert obs['selected'] is False
        assert obs['disposition'] == expected_disposition
        assert 'design_id' not in obs
        assert not obs.get('structures')
        assert obs['candidate_ref'] == {
            'kind': 'native_observation',
            'job_id': job.id,
            'publication_ref': filter_artifact.id,
            'native_record_id': rejected_id,
        }
        assert selected_round.wire(obs['candidate_ref']) == obs['candidate_ref']

    # Coordinate-requiring selected-round receiver accepts the retained BoltzGen ref directly.
    round_payload = {
        'operation': 'round',
        'source_job_id': job.id,
        'idempotency_key': 'bg-lane6-retained-redesign',
        'selection': {'candidate_refs': [retained['candidate_ref']]},
        'execution_target_id': None,
        'round_plan': {
            'schema_version': 1,
            'stages': [
                {
                    'id': 'redesign',
                    'input': {'selected': True},
                    'kind': 'sequence_design',
                    'models': [
                        {
                            'model_id': 'proteinmpnn',
                            'params': {'design_chain': 'A', 'seqs_per_design': 2, 'mpnn_relax_max_cycles': 0},
                        }
                    ],
                }
            ],
        },
    }
    submitted = await client.post('/api/binder-continuation/selected', json=round_payload)
    assert submitted.status_code == 201, submitted.text
    body = submitted.json()
    assert body['selected_design_count'] == 1
    assert body['selected_native_count'] == 0
    assert len(body['launched_jobs']) == 1
    child = await session.get(Job, body['launched_jobs'][0]['id'])
    assert child is not None and child.model_id == 'proteinmpnn'
    assert Path(child.params['input_pdb']).is_file()
    manifest = json.loads(Path(child.params['selected_input_manifest']).read_text(encoding='utf-8'))
    assert manifest['designs'][0]['selected_document']['artifact_id'] == primary_artifact_id

    # Rejected observation ref resolves as observation-only (no coordinates) and saves in filter sets,
    # but cannot satisfy a coordinate-requiring stage or fabricate a Design.
    rejected_ref = by_candidate['reject_thresh']['candidate_ref']
    resolved_obs = await selected_round.resolve_ref(session, job, rejected_ref, snapshot=False)
    assert resolved_obs['native_record']['candidate_id'] == 'reject_thresh'
    assert 'path' not in resolved_obs and 'selection_dir' not in resolved_obs

    saved = await client.post(
        f'/api/jobs/{job.id}/review-filter-sets',
        json={
            'name': 'Rejected observation',
            'candidate_refs': [rejected_ref],
            'final_designation': {'final': False},
        },
    )
    assert saved.status_code == 200, saved.text
    assert [selected_round.wire(ref) for ref in saved.json()['filter_set']['candidate_refs']] == [rejected_ref]

    # A forged native_observation ref targeting the retained candidate is refused.
    forged_obs = {
        'kind': 'native_observation',
        'job_id': job.id,
        'publication_ref': filter_artifact.id,
        'native_record_id': 'keep_a',
    }
    with pytest.raises(ValueError, match='outside the registered native publication'):
        await selected_round.resolve_ref(session, job, forged_obs, snapshot=False)

    # Coordinate-requiring stage on rejected observation ref records an error and launches no job.
    obs_round = {
        **round_payload,
        'idempotency_key': 'bg-lane6-rejected-redesign',
        'selection': {'candidate_refs': [rejected_ref]},
    }
    obs_submit = await client.post('/api/binder-continuation/selected', json=obs_round)
    if obs_submit.status_code == 201:
        obs_body = obs_submit.json()
        assert obs_body['launched_jobs'] == []
        assert obs_body['selected_design_count'] == 0
        errors = list((obs_body['round'].get('errors') or {}).values()) + [
            step.get('error') or '' for step in (obs_body['round'].get('steps') or [])
        ]
        assert any('requires a structure' in err for err in errors), obs_body['round']
    else:
        assert obs_submit.status_code in {400, 422}

    designs_after = list((await session.scalars(select(Design).where(Design.job_id == job.id))).all())
    assert [d.id for d in designs_after] == [design.id]


@pytest.mark.asyncio
async def test_opendde_co_native_output_id_preserved_alongside_receipt_candidate_key(tmp_path):
    output = tmp_path / 'opendde_out'
    native_dir = output / 'collected' / 'protein_cad_native'
    (native_dir / 'raw' / 'pdbs').mkdir(parents=True)
    (native_dir / 'metadata').mkdir(parents=True)

    pdb_bytes = 'ATOM      1  CA  GLY A   1       1.000   2.000   3.000  1.00 85.00           C\nEND\n'
    (native_dir / 'raw' / 'pdbs' / 'sample_0.pdb').write_text(pdb_bytes, encoding='utf-8')
    (native_dir / 'raw' / 'pdbs' / 'sample_1.pdb').write_text(pdb_bytes, encoding='utf-8')
    (native_dir / 'metadata' / 'sample_0.json').write_text(
        json.dumps({'native_summary_confidence': {'plddt': 88.5, 'iptm': 0.61}}),
        encoding='utf-8',
    )
    (native_dir / 'metadata' / 'sample_1.json').write_text(
        json.dumps({'native_summary_confidence': {'plddt': 91.2, 'iptm': 0.72}}),
        encoding='utf-8',
    )
    (native_dir / 'opendde_co_publication.json').write_text(
        json.dumps({
            'schema': 'opendde_co_native_v1',
            'v2_only': True,
            'checkpoint_name': 'opendde_v2_co',
            'emitted_sample_count': 2,
            'diagnostics': [],
            'errors': [],
        }),
        encoding='utf-8',
    )
    (native_dir / 'design_manifest.json').write_text(
        json.dumps([
            {
                'design_id': 'opendde_co_sample_000',
                'structure_path': 'raw/pdbs/sample_0.pdb',
                'metadata_path': 'metadata/sample_0.json',
                'binder_chains': ['A'],
            },
            {
                'native_output_id': 'opendde_co_explicit_001',
                'structure_path': 'raw/pdbs/sample_1.pdb',
                'metadata_path': 'metadata/sample_1.json',
                'binder_chains': ['A'],
            },
        ]),
        encoding='utf-8',
    )

    factory, engine = await setup(tmp_path)
    try:
        async with factory() as db:
            job = Job(
                id='opendde-lane6',
                name='OpenDDE CO Lane 6',
                model_id='opendde',
                mode='design_backbone',
                params={},
                status='completed',
                queue_status='completed',
                awaiting_input=False,
                output_dir=str(output),
                provenance={},
            )
            db.add(job)
            await db.flush()
            receipt = await native_results.publish_native_generation(db, job, output)
            assert receipt['contract'] == 'opendde_co_native_v1'
            await db.commit()

        async with factory() as db:
            job = await db.get(Job, 'opendde-lane6')
            index_artifact = await db.scalar(
                select(JobArtifact).where(
                    JobArtifact.owner_job_id == job.id,
                    JobArtifact.logical_path == 'collected/protein_cad_native/design_manifest.json',
                )
            )
            assert index_artifact is not None
            page = await native_results.read_published_generation_page(job, db, offset=0, limit=10)
            assert page['model_id'] == 'opendde_co'
            assert page['total'] == 2
            first, second = page['records']
            assert first['native_output_id'] == 'opendde_co_sample_000'
            assert first['candidate_key'] == f'{index_artifact.id}:0'
            assert 'design_id' not in first
            assert first['candidate_ref']['kind'] == 'native_document'

            assert second['native_output_id'] == 'opendde_co_explicit_001'
            assert second['candidate_key'] == f'{index_artifact.id}:1'
            assert 'design_id' not in second
            assert second['candidate_ref']['kind'] == 'native_document'
    finally:
        await engine.dispose()
