'''Wave 3 Lane 2C contract tests: R2.01/C2.01, R2.19/C2.19, R2.20/C2.20.'''
import hashlib
import json
from pathlib import Path

import pytest
from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError
from sqlalchemy import select

import paths
from database import Design, Job, JobArtifact
from routers import files, jobs
from schemas import CandidateRef, JobCreate
from services import (
    binder_evidence,
    binder_source_materialization as bsm,
    caliby_native,
    job_control,
    job_requests,
    job_submission,
    native_generation_sources,
    rfd4_proteina_results as rfd4,
)
from services.binder_source_materialization import StructureSourceRequest
from tests.test_binder_source_materialization import cif
from test_project_generation_bound_jobs import isolated_core
from test_project_setup_job_preparation import isolate_applied_local_policy

StructureSourceRequest.model_rebuild(_types_namespace={'CandidateRef': CandidateRef})


async def _publish_rfd4_fixture(
    session,
    out_dir: Path,
    *,
    job_id: str,
    mode: str = 'generate',
    include_state: bool = False,
):
    native = out_dir / 'collected' / 'rfd4_proteina'
    native.mkdir(parents=True, exist_ok=True)

    # Multi-MODEL mmCIF for seed 7 sample 0 (models 1 & 2) and seed 11 sample 0 (model 1)
    s7_cif = native / 'seed7_sample0.cif'
    s7_cif.write_bytes(cif(models=(1, 2)).encode())

    s11_cif = native / 'seed11_sample0.cif'
    s11_cif.write_bytes(cif(models=(1,)).encode())

    state_file = native / 'state_ckpt.pt'
    if include_state:
        state_file.write_bytes(b'retained-rfd4-sampling-state-bytes-v1')

    artifacts = [
        {'path': 'seed7_sample0.cif', 'role': 'sample_structure', 'sha256': hashlib.sha256(s7_cif.read_bytes()).hexdigest()},
        {'path': 'seed11_sample0.cif', 'role': 'sample_structure', 'sha256': hashlib.sha256(s11_cif.read_bytes()).hexdigest()},
    ]
    if include_state:
        artifacts.append({'path': 'state_ckpt.pt', 'role': 'sampling_state', 'sha256': hashlib.sha256(state_file.read_bytes()).hexdigest()})

    manifest = {
        'contract': 'rfd4_proteina_v1',
        'model_id': 'rfd4_proteina',
        'execution_status': 'completed',
        'population_completeness': 'complete',
        'observation_errors': [],
        'missingness': None,
        'receipt': {'seed': 7, 'mode': mode},
        'request': {'mode': mode},
        'artifacts': artifacts,
        'events': [
            {
                'record_kind': 'observation',
                'population': 'observation',
                'example_id': 'ex_obs',
                'event': 'oracle_step',
                'metrics': {'reward': 0.77},
            },
        ],
        'records': [
            {
                'record_kind': 'sample',
                'population': 'generated',
                'example_id': 'ex_shared',
                'sample_index': 0,
                'seed': 7,
                'model_number': 2,
                'target_state': 'complex',
                'document': 'seed7_sample0.cif',
                'binder_chains': ['B'],
                'target_chains': ['A'],
                'metrics': {'plddt': 0.91},
            },
            {
                'record_kind': 'sample',
                'population': 'retained',
                'example_id': 'ex_shared',
                'sample_index': 0,
                'seed': 11,
                'model_number': 1,
                'target_state': 'apo',
                'document': 'seed11_sample0.cif',
                'metrics': {'plddt': 0.84},
            },
            {
                'record_kind': 'sequence',
                'population': 'generated',
                'example_id': 'ex_seq_only',
                'sample_index': 0,
                'seed': 7,
                'sequence': 'MKTAYIAKQRQISFVK',
                'sequences': {'B': 'MKTAYIAKQRQISFVK'},
                'metrics': {'score': 1.25},
            },
            {
                'record_kind': 'sample',
                'population': 'rejected',
                'example_id': 'ex_rej',
                'sample_index': 1,
                'seed': 11,
                'sequence': 'ACDEFGHIK',
                'metrics': {'plddt': 0.35},
            },
        ],
    }
    (native / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')

    job = Job(
        id=job_id,
        name=f'RFD4 {job_id}',
        model_id='rfd4_proteina',
        mode=mode,
        status='completed',
        queue_status='completed',
        retry_count=0,
        remote_attempt_id='attempt-1',
        params={'rfd4_request': {'input': {'kind': 'unconditional', 'name': 'x', 'chains': [{'chain_id': 'A', 'min_length': 50, 'max_length': 50}]}}},
        output_dir=str(out_dir),
        provenance={},
    )
    session.add(job)
    await session.flush()
    await rfd4.publish_native_generation(session, job, out_dir)
    await session.commit()

    arts = list((await session.scalars(select(JobArtifact).where(JobArtifact.owner_job_id == job_id))).all())
    by_suffix = {Path(a.logical_path).name: a for a in arts}
    return job, by_suffix, {'s7_cif': s7_cif, 's11_cif': s11_cif, 'state_file': state_file}


def _configure_roots(monkeypatch, tmp_path: Path):
    root = tmp_path / 'owned'
    roots = {'inputs': root / 'inputs', 'bms_results': root / 'results'}
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(root / 'results'))
    for mod in (paths, files, bsm, job_submission, job_requests, native_generation_sources):
        monkeypatch.setattr(mod, 'get_allowed_roots', lambda: roots, raising=False)
    return root, roots


@pytest.mark.asyncio
async def test_r2_01_discriminated_identity_two_seeds_same_index_and_population_accounting(
    isolated_core, tmp_path, monkeypatch,
):
    '''R2.01 / C2.01: two seeds sharing a sample index stay distinct; no synthetic Design; exact model enforcement.'''
    root, _ = _configure_roots(monkeypatch, tmp_path)
    out_dir = root / 'results' / 'rfd4-parent'

    async with isolated_core() as session:
        job, arts, _ = await _publish_rfd4_fixture(session, out_dir, job_id='rfd4-parent')
        page = await rfd4.read_published_generation_page(job, session, offset=0, limit=20)

        # Zero synthetic Design rows created
        designs = list((await session.scalars(select(Design))).all())
        assert designs == []

        # Backwards-compatible record_counts AND separated population_accounting
        assert page['record_counts']['total'] == 5
        assert page['record_counts']['observations'] == 1
        assert page['record_counts']['molecular_records'] == 4
        acct = page['population_accounting']
        assert acct['total'] == 5
        assert acct['generated'] == 3
        assert acct['retained'] == 1
        assert acct['excluded'] == 1
        assert acct['observation_only'] == 1

        recs = page['records']
        assert len(recs) == 5
        by_ex = {(r.get('example_id'), r.get('seed')): r for r in recs}
        doc_s7 = by_ex[('ex_shared', 7)]
        doc_s11 = by_ex[('ex_shared', 11)]
        seq_rec = by_ex[('ex_seq_only', 7)]
        obs_rec = by_ex[('ex_obs', None)]

        # Two seeds sharing sample_index=0 & example_id='ex_shared' stay distinct
        assert doc_s7['candidate_ref']['kind'] == 'native_document'
        assert doc_s7['candidate_ref']['artifact_id'] == arts['seed7_sample0.cif'].id
        assert doc_s7['candidate_ref']['model'] == 2
        assert doc_s7['candidate_ref']['target_state'] == 'complex'
        assert doc_s7['identity_context']['seed'] == 7
        assert doc_s7['identity_context']['sample_index'] == 0

        assert doc_s11['candidate_ref']['kind'] == 'native_document'
        assert doc_s11['candidate_ref']['artifact_id'] == arts['seed11_sample0.cif'].id
        assert doc_s11['candidate_ref']['model'] == 1
        assert doc_s11['candidate_ref']['target_state'] == 'apo'
        assert doc_s11['identity_context']['seed'] == 11
        assert doc_s11['identity_context']['sample_index'] == 0
        assert doc_s7['candidate_ref'] != doc_s11['candidate_ref']

        # Sequence-only record retains sequence + sequences without coordinates
        assert seq_rec['candidate_ref']['kind'] == 'native_sequence'
        assert seq_rec['sequence'] == 'MKTAYIAKQRQISFVK'
        assert seq_rec['sequences'] == {'B': 'MKTAYIAKQRQISFVK'}
        assert seq_rec['structures'] == []

        # Observation-only record is explicitly discriminated
        assert obs_rec['candidate_ref']['kind'] == 'native_observation'
        assert obs_rec['structures'] == []

        # Exact lookup resolves each ref and rejects mismatched model / target_state (never falls back)
        resolved_s7, _ = await rfd4.read_publication_record(job, session, doc_s7['candidate_ref'])
        assert resolved_s7['identity_context']['seed'] == 7
        resolved_seq, _ = await rfd4.read_publication_record(job, session, seq_rec['candidate_ref'])
        assert resolved_seq['sequence'] == 'MKTAYIAKQRQISFVK'

        with pytest.raises(ValueError, match='identity differs|model'):
            await rfd4.read_publication_record(job, session, {**doc_s7['candidate_ref'], 'model': 99})
        with pytest.raises(ValueError, match='identity differs|state'):
            await rfd4.read_publication_record(job, session, {**doc_s7['candidate_ref'], 'target_state': 'wrong-state'})


@pytest.mark.asyncio
async def test_r2_01_materialize_exact_model_and_reject_non_structure_refs(
    isolated_core, tmp_path, monkeypatch,
):
    '''Exact MODEL extraction succeeds; missing MODEL and native_sequence/native_observation fail 422.'''
    root, _ = _configure_roots(monkeypatch, tmp_path)
    out_dir = root / 'results' / 'rfd4-mat'

    async with isolated_core() as session:
        job, arts, _ = await _publish_rfd4_fixture(session, out_dir, job_id='rfd4-mat')
        art_s7 = arts['seed7_sample0.cif']
        art_s11 = arts['seed11_sample0.cif']
        # Stamp producer_document metadata for strict model/state verification
        art_s7.provenance = {**(art_s7.provenance or {}), 'target_state': 'complex', 'producer_document': {'model_numbers': [1, 2]}}
        art_s11.provenance = {**(art_s11.provenance or {}), 'target_state': 'apo', 'producer_document': {'model': 1, 'model_numbers': [1]}}
        await session.commit()

        # Model 2 on multi-MODEL native_document succeeds
        ok = await bsm.materialize_structure_source(
            StructureSourceRequest(candidate={
                'kind': 'native_document',
                'job_id': job.id,
                'artifact_id': art_s7.id,
                'target_state': 'complex',
                'model': 2,
            }),
            session,
            (),
        )
        assert ok['model_number'] == 2
        assert ok['model_numbers'] == [1, 2]

        # Missing model 9 fails 422 (no fallback to model 1)
        with pytest.raises(HTTPException) as exc_missing:
            await bsm.materialize_structure_source(
                StructureSourceRequest(candidate={
                    'kind': 'native_document',
                    'job_id': job.id,
                    'artifact_id': art_s7.id,
                    'target_state': 'complex',
                    'model': 9,
                }),
                session,
                (),
            )
        assert exc_missing.value.status_code == 422

        # Requesting model 2 on art_s11 whose producer_document pins model=1 fails 422
        with pytest.raises(HTTPException) as exc_pinned:
            await bsm.materialize_structure_source(
                StructureSourceRequest(candidate={
                    'kind': 'native_document',
                    'job_id': job.id,
                    'artifact_id': art_s11.id,
                    'target_state': 'apo',
                    'model': 2,
                }),
                session,
                (),
            )
        assert exc_pinned.value.status_code == 422

        # Sequence-only and observation-only refs are strictly rejected by materialize-structure
        page = await rfd4.read_published_generation_page(job, session, offset=0, limit=10)
        seq_ref = next(r['candidate_ref'] for r in page['records'] if r['candidate_ref']['kind'] == 'native_sequence')
        obs_ref = next(r['candidate_ref'] for r in page['records'] if r['candidate_ref']['kind'] == 'native_observation')
        for non_struct_ref in (seq_ref, obs_ref):
            with pytest.raises(HTTPException) as exc_ns:
                await bsm.materialize_structure_source(
                    StructureSourceRequest(candidate=non_struct_ref),
                    session,
                    (),
                )
            assert exc_ns.value.status_code == 422


@pytest.mark.asyncio
async def test_r2_19_rfd4_state_artifact_custody_and_durable_return_to(
    isolated_core, isolate_applied_local_policy, tmp_path, monkeypatch,
):
    '''D14: rfd4_state retains artifact_id/source_job_id custody, rejects forged IDs, and stores durable return_to.'''
    root, _ = _configure_roots(monkeypatch, tmp_path)
    out_dir = root / 'results' / 'rfd4-state-parent'

    async with isolated_core() as session:
        parent, arts, files_map = await _publish_rfd4_fixture(
            session, out_dir, job_id='rfd4-state-parent', include_state=True,
        )
        art_s7 = arts['seed7_sample0.cif']
        art_state = arts['state_ckpt.pt']
        state_rel = paths.to_allowed_relative(files_map['state_file'])
        state_sha = art_state.sha256

        # Forged artifact_id fails 422
        bad_req = JobCreate(
            name='RFD4 bad state',
            model_id='rfd4_proteina',
            mode='generate',
            params={
                'rfd4_request': {'input': {'kind': 'annotated', 'slots': ['selected']}, 'resume_slot': 'resume'},
                'native_sources': {
                    'selected': {'candidate': {'kind': 'native_document', 'job_id': parent.id, 'artifact_id': art_s7.id, 'model': 1}},
                    'resume': {'kind': 'file', 'path': state_rel, 'artifact_id': 'forged-art-id', 'source_job_id': parent.id, 'expected_sha256': state_sha},
                },
            },
            source_structure={'candidate': {'kind': 'native_document', 'job_id': parent.id, 'artifact_id': art_s7.id, 'model': 1}},
        )
        with pytest.raises(HTTPException) as exc_bad:
            await job_submission._prepare_selected_structure(bad_req, session)
        assert exc_bad.value.status_code == 422

        # Valid artifact_id + mounted /bms/ _return_to sanitizes & persists durably
        good_req = JobCreate(
            name='RFD4 state continuation',
            model_id='rfd4_proteina',
            mode='generate',
            params={
                '_return_to': f'/bms/designs/{parent.id}?artifact_id={art_s7.id}&model_number=2',
                'rfd4_request': {'input': {'kind': 'annotated', 'slots': ['selected']}, 'resume_slot': 'resume'},
                'native_sources': {
                    'selected': {'candidate': {'kind': 'native_document', 'job_id': parent.id, 'artifact_id': art_s7.id, 'model': 2}},
                    'resume': {'kind': 'file', 'path': state_rel, 'artifact_id': art_state.id, 'source_job_id': parent.id, 'expected_sha256': state_sha},
                },
            },
            source_structure={'candidate': {'kind': 'native_document', 'job_id': parent.id, 'artifact_id': art_s7.id, 'model': 2}},
        )
        resp = await jobs.create_job(good_req, BackgroundTasks(), session)
        child = await session.get(Job, resp.id)
        assert child is not None
        # _return_to stripped from model params
        assert '_return_to' not in (child.params or {})
        # Resume artifact_id + source_job_id retained in native_sources
        resume_binding = child.params['native_sources']['resume']
        assert resume_binding['artifact_id'] == art_state.id
        assert resume_binding['source_job_id'] == parent.id
        # Durable app-relative return_to (no /bms/ prefix) and parent_return stored in provenance
        assert child.provenance['return_to'] == f'/designs/{parent.id}?artifact_id={art_s7.id}&model_number=2'
        assert child.provenance['parent_return']['job_id'] == parent.id
        assert child.provenance['parent_return']['resume_artifact_id'] == art_state.id
        assert child.provenance['parent_return']['model_number'] == 2


@pytest.mark.asyncio
async def test_r2_20_sequence_only_refold_attachment_retry_and_rerun(
    isolated_core, isolate_applied_local_policy, tmp_path, monkeypatch,
):
    '''R2.20 / C2.20 / D6: sequence-only refold without coordinates; multiple refolds + failed child; retry vs rerun.'''
    root, _ = _configure_roots(monkeypatch, tmp_path)
    out_dir = root / 'results' / 'rfd4-seq-parent'

    async with isolated_core() as session:
        parent, _, _ = await _publish_rfd4_fixture(session, out_dir, job_id='rfd4-seq-parent')
        page = await rfd4.read_published_generation_page(parent, session, offset=0, limit=10)
        seq_rec = next(r for r in page['records'] if r['candidate_ref']['kind'] == 'native_sequence')
        seq_ref = seq_rec['candidate_ref']

        # Structure-requiring model (proteinmpnn) MUST reject native_sequence with 422
        bad_mpnn = JobCreate(
            name='Bad sequence-only MPNN',
            model_id='proteinmpnn',
            mode='design',
            params={'num_seq_per_target': 2},
            source_structure={'candidate': seq_ref},
        )
        with pytest.raises(HTTPException) as exc_mpnn:
            await job_submission._prepare_selected_structure(bad_mpnn, session)
        assert exc_mpnn.value.status_code == 422

        # Fabricated native_output_id MUST fail 422 even on esmfold2
        bad_seq_id = JobCreate(
            name='Bad seq id',
            model_id='esmfold2',
            mode='predict',
            params={'sequence': 'MKTAYIAK', 'pred_method': 'esmfold2'},
            source_structure={'candidate': {**seq_ref, 'native_output_id': 'nonexistent:999'}},
        )
        with pytest.raises(HTTPException) as exc_bad_id:
            await job_submission._prepare_selected_structure(bad_seq_id, session)
        assert exc_bad_id.value.status_code == 422

        # Two sequence-only refolds under the same parent + failed child
        refold_1 = await jobs.create_job(
            JobCreate(
                name='Seq refold 1',
                model_id='esmfold2',
                mode='predict',
                params={'sequence': seq_rec['sequence'], 'pred_method': 'esmfold2', '_return_to': f'/designs/{parent.id}?native_candidate=seq0'},
                source_structure={'candidate': seq_ref},
            ),
            BackgroundTasks(),
            session,
        )
        refold_2 = await jobs.create_job(
            JobCreate(
                name='Seq refold 2',
                model_id='esmfold2',
                mode='predict',
                params={'sequence': seq_rec['sequence'], 'pred_method': 'esmfold2'},
                source_structure={'candidate': seq_ref},
            ),
            BackgroundTasks(),
            session,
        )
        assert refold_1.id != refold_2.id

        j1 = await session.get(Job, refold_1.id)
        j2 = await session.get(Job, refold_2.id)
        assert j1.selection_source_type == 'native_sequence'
        assert j1.selection_source_job_id == parent.id
        assert j1.source_stage_job_id == parent.id
        assert j1.provenance['source_structure']['candidate'] == seq_ref
        assert 'path' not in j1.provenance['source_structure']
        assert 'model_number' not in j1.provenance['source_structure']
        assert j1.provenance['return_to'] == f'/designs/{parent.id}?native_candidate=seq0'
        assert j2.provenance['parent_return']['job_id'] == parent.id

        # Mark refold_2 failed, verify retry mutates same Job.id without creating duplicate
        j2.status = 'failed'
        j2.queue_status = 'failed'
        j2.error_message = 'Synthetic test validation failure'
        await session.commit()

        evidence_before = await binder_evidence.binder_evidence(session, parent, offset=0, limit=50)
        child_ids_before = {c['job_id']: c for c in evidence_before['continuation_children']}
        assert set(child_ids_before) == {refold_1.id, refold_2.id}
        assert child_ids_before[refold_2.id]['status'] == 'failed'
        assert child_ids_before[refold_2.id]['error_message'] == 'Synthetic test validation failure'

        # Retry failed child in-place via job_control.retry_job
        retried = await job_control.retry_job(refold_2.id, session)
        assert retried.id == refold_2.id
        assert retried.retry_count == 1

        # Deliberate rerun creates a distinct Job.id
        rerun = await jobs.create_job(
            JobCreate(
                name='Seq refold deliberate rerun',
                model_id='esmfold2',
                mode='predict',
                params={'sequence': seq_rec['sequence'], 'pred_method': 'esmfold2'},
                source_structure={'candidate': seq_ref},
            ),
            BackgroundTasks(),
            session,
        )
        assert rerun.id not in {refold_1.id, refold_2.id}

        evidence_after = await binder_evidence.binder_evidence(session, parent, offset=0, limit=50)
        child_ids_after = {c['job_id']: c for c in evidence_after['continuation_children']}
        assert set(child_ids_after) == {refold_1.id, refold_2.id, rerun.id}
        assert child_ids_after[refold_2.id]['retry_count'] == 1
        assert child_ids_after[refold_1.id]['selection_source_type'] == 'native_sequence'


def test_r2_19_caliby_ensemble_design_vs_sidechain_pack_contract():
    '''Caliby multi-member ensemble_design stays strictly distinct from sidechain_pack.'''
    ens = caliby_native.EnsembleDesign.model_validate({
        'task': 'ensemble_design',
        'ensembles': [{
            'ensemble_id': 'ens-1',
            'states': [
                {'state_id': 'native_0', 'path': 'inputs/state0.cif'},
                {'state_id': 'conformer_1', 'path': 'inputs/state1.cif'},
            ],
        }],
    })
    assert len(ens.ensembles[0].states) == 2
    assert ens.ensembles[0].states[0].state_id == 'native_0'

    pack = caliby_native.SidechainPack.model_validate({
        'task': 'sidechain_pack',
        'structures': [{'state_id': 'single_0', 'path': 'inputs/state0.cif'}],
        'packer_model_name': 'caliby_packer_010',
    })
    assert pack.task == 'sidechain_pack'

    with pytest.raises(ValidationError):
        caliby_native.EnsembleDesign.model_validate({
            'task': 'ensemble_design',
            'ensembles': [{'ensemble_id': 'ens-1', 'states': [{'state_id': 's0', 'path': 'inputs/s0.cif'}]}],
            'packer_model_name': 'caliby_packer_010',
        })
    with pytest.raises(ValidationError):
        caliby_native.SidechainPack.model_validate({
            'task': 'sidechain_pack',
            'ensembles': [{'ensemble_id': 'ens-1', 'states': [{'state_id': 's0', 'path': 'inputs/s0.cif'}]}],
        })
