"""C1.14 tests & benchmark: separated exact lookup, paged listing, and full inventory.

Exercises R1.14 under conservative Decision D1:
- Exact body-less sequence/observation lookup vs exact native_document lookup with relations
- Paged listing (first/last/page-scoped) vs deliberate full inventory/export
- Inline, Tier-2 blob ref, pre-1C single-blob, indexed blob, and verified legacy file manifests
- Off-page sibling, requested file, owner, attempt, and remote-attempt mutation detection
- Measured rows scanned vs returned, hydrated bytes, copied receipt bytes, peak memory, and duration
"""
from __future__ import annotations

import copy
import hashlib
import json
import resource
import time
import tracemalloc
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, Job, JobArtifact
from services import rfd4_proteina_results as rfd4
from services import storage_blobs
from services.remote_execution import manifest_store


async def _make_db(tmp_path: Path, name: str = 'c114.db'):
    db_path = tmp_path / name
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory, db_path


def _write_rfd4_fixture(
    out_dir: Path,
    *,
    n_docs: int = 80,
    n_seqs: int = 20,
    n_obs: int = 20,
    duplicate_doc: bool = False,
    large_receipt: bool = True,
) -> tuple[Path, dict]:
    native = out_dir / 'collected' / 'rfd4_proteina'
    (native / 'generated').mkdir(parents=True, exist_ok=True)
    (native / 'refold').mkdir(parents=True, exist_ok=True)
    (native / 'confidence').mkdir(parents=True, exist_ok=True)
    (native / 'inputs').mkdir(parents=True, exist_ok=True)
    (native / 'states').mkdir(parents=True, exist_ok=True)

    input_bytes = b'data_input_target\n'
    (native / 'inputs' / 'target.cif').write_bytes(input_bytes)
    input_sha = hashlib.sha256(input_bytes).hexdigest()

    state_bytes = b'inert_sampling_state_specimen'
    (native / 'states' / 'step_20.pt').write_bytes(state_bytes)
    state_sha = hashlib.sha256(state_bytes).hexdigest()

    artifacts = [
        {'path': 'inputs/target.cif', 'sha256': input_sha, 'size_bytes': len(input_bytes), 'role': 'input'},
        {'path': 'states/step_20.pt', 'sha256': state_sha, 'size_bytes': len(state_bytes), 'role': 'sampling_state'},
    ]
    records = []
    for i in range(n_docs):
        gen_rel = f'generated/design_{i:04d}.cif'
        ref_rel = f'refold/design_{i:04d}.cif'
        conf_rel = f'confidence/design_{i:04d}.json'
        g_bytes = f'data_gen_{i:04d}\n'.encode()
        r_bytes = f'data_ref_{i:04d}\n'.encode()
        c_bytes = json.dumps({'plddt': 80.0 + (i % 10)}).encode()
        (native / gen_rel).write_bytes(g_bytes)
        (native / ref_rel).write_bytes(r_bytes)
        (native / conf_rel).write_bytes(c_bytes)
        g_sha = hashlib.sha256(g_bytes).hexdigest()
        r_sha = hashlib.sha256(r_bytes).hexdigest()
        c_sha = hashlib.sha256(c_bytes).hexdigest()
        artifacts.append({
            'path': gen_rel,
            'sha256': g_sha,
            'size_bytes': len(g_bytes),
            'role': 'generated',
            'relations': [
                {'role': 'input', 'document': 'inputs/target.cif'},
                {'role': 'refold', 'document': ref_rel},
            ],
        })
        artifacts.append({'path': ref_rel, 'sha256': r_sha, 'size_bytes': len(r_bytes), 'role': 'refold'})
        artifacts.append({'path': conf_rel, 'sha256': c_sha, 'size_bytes': len(c_bytes), 'role': 'refold_confidence'})
        records.append({
            'example_id': f'ex_{i:04d}',
            'document': gen_rel,
            'population': 'final_beam' if i < max(1, n_docs // 4) else 'completed_rollout',
            'metrics': {'reward': round(0.1 + i * 0.001, 4), 'oracle.overall_plddt': round(75.0 + (i % 20), 2)},
            'relations': [
                {'role': 'input', 'document': 'inputs/target.cif', 'availability': 'stored', 'producer_field': 'input_cif_path'},
                {'role': 'refold', 'document': ref_rel, 'availability': 'stored', 'producer_field': 'af2.refolded_structure_path'},
                {'role': 'refold_confidence', 'document': conf_rel, 'availability': 'stored', 'producer_field': 'af2.confidence_json_path'},
                {'role': 'trajectory', 'document': None, 'availability': 'not_retained', 'producer_field': 'traj_path'},
            ],
            'native_metadata': {'step': i % 10, 'note': f'doc-{i:04d}-' + 'x' * 80},
        })
    if duplicate_doc and n_docs >= 1:
        records.append({
            'example_id': 'ex_dup',
            'document': 'generated/design_0000.cif',
            'population': 'completed_rollout',
            'metrics': {'reward': 0.5},
        })
    for i in range(n_seqs):
        records.append({
            'example_id': f'seq_{i:04d}',
            'population': 'sequence_only',
            'sequence': 'MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEK',
            'metrics': {'reward': round(0.5 + i * 0.002, 4)},
            'binder_chains': ['B'],
            'target_chains': ['A'],
            'native_metadata': {'note': f'seq-{i:04d}-' + 'y' * 80},
        })
    events = [
        {
            'event': 'search_scoring',
            'population': 'ranking_intermediate',
            'step': i,
            'reward': round(0.05 * i, 3),
            'metrics': {'beam_score': round(0.2 + i * 0.003, 4)},
            'native_metadata': {'note': f'obs-{i:04d}-' + 'z' * 80},
        }
        for i in range(n_obs)
    ]
    # Include a native_writer event to verify filtering parity across indexed/legacy modes
    events.insert(0, {'event': 'native_writer', 'example_id': 'ex_0000', 'path': '/ignored/writer.cif'})

    receipt = {
        'generator': 'rfd4_proteina',
        'execution_status': 'completed',
        'metrics_enabled': True,
        'seed': 0,
        'input_identity': [
            {'example_id': f'ex_{i:04d}', 'sha256': 'a' * 64, 'notes': 'r' * 160}
            for i in range(max(n_docs, 200) if large_receipt else 2)
        ],
    }
    request = {
        'mode': 'generate',
        'input': {'kind': 'unconditional', 'name': 'c114'},
        'settings': {'seed': 0, 'padding': 'q' * (2048 if large_receipt else 16)},
    }
    manifest = {
        'contract': 'rfd4_proteina_v1',
        'model_id': 'rfd4_proteina',
        'execution_status': 'completed',
        'population_completeness': 'complete',
        'observation_errors': [],
        'missingness': None,
        'records': records,
        'events': events,
        'artifacts': artifacts,
        'receipt': receipt,
        'request': request,
    }
    (native / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return native, manifest


async def _publish_job(factory, out_dir: Path, *, job_id: str = 'job-c114', retry_count: int = 0, remote_attempt_id: str | None = 'attempt-1'):
    async with factory() as session:
        job = Job(
            id=job_id,
            name=job_id,
            model_id='rfd4_proteina',
            mode='generate',
            params={},
            status='completed',
            queue_status='completed',
            retry_count=retry_count,
            remote_attempt_id=remote_attempt_id,
            output_dir=str(out_dir),
            provenance={},
        )
        session.add(job)
        await session.flush()
        receipt = await rfd4.publish_native_generation(session, job, out_dir)
        await session.commit()
        return receipt


@pytest.mark.asyncio
async def test_c114_exact_lookup_separates_bodyless_and_document_with_relations(tmp_path, monkeypatch):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    engine, factory, _ = await _make_db(tmp_path, 'exact.db')
    try:
        out_dir = tmp_path / 'results' / 'job-exact'
        _write_rfd4_fixture(out_dir, n_docs=40, n_seqs=15, n_obs=15, large_receipt=False)
        await _publish_job(factory, out_dir, job_id='job-exact')

        async with factory() as session:
            job = await session.get(Job, 'job-exact')
            full = await rfd4.read_published_generation_inventory(job, session)
            assert full['total'] == 70
            assert len(full['records']) == 70
            assert full['limit'] == 70 and full['offset'] == 0

            doc_expected = full['records'][25]
            seq_expected = full['records'][45]
            obs_expected = full['records'][62]
            assert doc_expected['candidate_ref']['kind'] == 'native_document'
            assert seq_expected['candidate_ref']['kind'] == 'native_sequence'
            assert obs_expected['candidate_ref']['kind'] == 'native_observation'
            assert len(doc_expected['structures']) == 3  # primary + input + refold (not json)

            # Exact lookups MUST NOT call read_published_generation_page
            with patch.object(rfd4, 'read_published_generation_page', side_effect=AssertionError('exact lookup called page reader')):
                seq_rec, seq_pub = await rfd4.read_publication_record(job, session, seq_expected['candidate_ref'])
                obs_rec, obs_pub = await rfd4.read_publication_record(job, session, obs_expected['candidate_ref'])
                doc_rec, doc_pub = await rfd4.read_publication_record(job, session, doc_expected['candidate_ref'])
                doc_rec2, doc_pub2 = await rfd4.read_publication_document_record(job, session, doc_expected['candidate_ref'])

            assert seq_rec == seq_expected
            assert obs_rec == obs_expected
            assert doc_rec == doc_expected
            assert doc_rec2 == doc_expected
            assert doc_pub == doc_pub2

            # Narrow publication contains manifest + requested record files ONLY (no unrelated siblings)
            assert set(seq_pub['files']) == {'manifest.json'}
            assert set(obs_pub['files']) == {'manifest.json'}
            assert set(doc_pub['files']) == {
                'manifest.json',
                'generated/design_0025.cif',
                'inputs/target.cif',
                'refold/design_0025.cif',
                'confidence/design_0025.json',
            }
            assert seq_pub['manifest_sha256'] == full['publication']['manifest_sha256']
            assert doc_pub['manifest_sha256'] == full['publication']['manifest_sha256']

            # Body-less lookup is NOT document lookup (cross-rejection)
            pub_ref = seq_expected['candidate_ref']['publication_ref']
            with pytest.raises(ValueError):
                await rfd4.read_publication_document_record(job, session, seq_expected['candidate_ref'])
            with pytest.raises(ValueError):
                await rfd4.read_publication_document_record(job, session, obs_expected['candidate_ref'])
            # Forged body-less ref pointing at a document ordinal must be rejected
            with pytest.raises(ValueError):
                await rfd4.read_publication_record(job, session, {
                    'kind': 'native_sequence', 'job_id': job.id,
                    'publication_ref': pub_ref, 'native_output_id': f'{pub_ref}:25',
                })
            # Document ref pointing at non-document artifacts (index, sampling_state, relation-only input) must fail
            non_doc_ids = {
                a['artifact_id'] for a in full['artifacts']
                if a['path'].endswith(('manifest.json', 'inputs/target.cif', 'states/step_20.pt'))
            }
            assert len(non_doc_ids) == 3
            for non_doc_id in non_doc_ids:
                with pytest.raises(ValueError):
                    await rfd4.read_publication_record(job, session, {
                        'kind': 'native_document', 'job_id': job.id, 'artifact_id': non_doc_id,
                    })
            # Invalid/negative/leading-zero/out-of-range ordinals & mismatched owners fail closed
            for bad_ref in (
                None,
                'bad',
                {'kind': 'native_sequence', 'job_id': job.id, 'publication_ref': pub_ref, 'native_output_id': f'{pub_ref}:-1'},
                {'kind': 'native_sequence', 'job_id': job.id, 'publication_ref': pub_ref, 'native_output_id': f'{pub_ref}:045'},
                {'kind': 'native_sequence', 'job_id': job.id, 'publication_ref': pub_ref, 'native_output_id': f'{pub_ref}:999'},
                {'kind': 'native_sequence', 'job_id': 'other-job', 'publication_ref': pub_ref, 'native_output_id': f'{pub_ref}:45'},
                {'kind': 'native_sequence', 'job_id': job.id, 'publication_ref': 'wrong-pub', 'native_output_id': 'wrong-pub:45'},
                {**seq_expected['candidate_ref'], 'extra': True},
                {**doc_expected['candidate_ref'], 'extra': True},
                {'kind': 'native_document', 'job_id': 'other-job', 'artifact_id': doc_expected['candidate_ref']['artifact_id']},
            ):
                with pytest.raises(ValueError):
                    await rfd4.read_publication_record(job, session, bad_ref)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c114_ambiguous_document_lookup_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    engine, factory, _ = await _make_db(tmp_path, 'ambig.db')
    try:
        out_dir = tmp_path / 'results' / 'job-ambig'
        _write_rfd4_fixture(out_dir, n_docs=2, n_seqs=1, n_obs=1, duplicate_doc=True, large_receipt=False)
        await _publish_job(factory, out_dir, job_id='job-ambig')
        async with factory() as session:
            job = await session.get(Job, 'job-ambig')
            full = await rfd4.read_published_generation_inventory(job, session)
            dup_ref = full['records'][0]['candidate_ref']
            uniq_ref = full['records'][1]['candidate_ref']
            with pytest.raises(ValueError, match='registered publication'):
                await rfd4.read_publication_record(job, session, dup_ref)
            rec, _ = await rfd4.read_publication_record(job, session, uniq_ref)
            assert rec == full['records'][1]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c114_all_manifest_backends_and_tamper_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    engine, factory, db_path = await _make_db(tmp_path, 'backends.db')
    try:
        out_dir = tmp_path / 'results' / 'job-backends'
        native, raw_manifest = _write_rfd4_fixture(out_dir, n_docs=40, n_seqs=10, n_obs=10, large_receipt=False)
        await _publish_job(factory, out_dir, job_id='job-backends')

        async with factory() as session:
            job = await session.get(Job, 'job-backends')
            index = await session.scalar(select(JobArtifact).where(
                JobArtifact.owner_job_id == job.id,
                JobArtifact.logical_path == 'collected/rfd4_proteina/manifest.json',
            ))
            assert index is not None
            summary = index.provenance['native_generation_manifest_summary']
            index_sha = summary['manifest_index_blob_sha256']
            manifest_sha = summary['manifest_blob_sha256']
            assert index_sha and manifest_sha

            # Verify GC transitively discovers index + all chunks/sections
            referenced = storage_blobs.collect_referenced_blob_digests(data_dir=tmp_path, core_db_path=db_path)
            index_doc = manifest_store.get_indexed_native_manifest(index_sha)
            assert index_sha in referenced and manifest_sha in referenced
            for chunk in index_doc['record_chunks']:
                assert chunk['sha256'] in referenced
            for sec_key in ('receipt_blob_sha256', 'request_blob_sha256', 'artifacts_blob_sha256', 'document_index_blob_sha256'):
                if index_doc.get(sec_key):
                    assert index_doc[sec_key] in referenced

            baseline_full = await rfd4.read_published_generation_inventory(job, session)
            doc_ref = baseline_full['records'][35]['candidate_ref']
            seq_ref = baseline_full['records'][44]['candidate_ref']
            obs_ref = baseline_full['records'][55]['candidate_ref']

            async def _assert_parity(label: str):
                p0 = await rfd4.read_published_generation_page(job, session, offset=0, limit=15)
                p_last = await rfd4.read_published_generation_page(job, session, offset=45, limit=15)
                inv = await rfd4.read_published_generation_inventory(job, session)
                d_rec, d_pub = await rfd4.read_publication_record(job, session, doc_ref)
                s_rec, s_pub = await rfd4.read_publication_record(job, session, seq_ref)
                o_rec, o_pub = await rfd4.read_publication_record(job, session, obs_ref)
                assert p0['records'] == baseline_full['records'][:15], label
                assert p_last['records'] == baseline_full['records'][45:60], label
                assert p0['record_counts'] == p_last['record_counts'] == baseline_full['record_counts'], label
                assert inv['records'] == baseline_full['records'], label
                assert inv['receipt'] == baseline_full['receipt'], label
                assert inv['publication'] == baseline_full['publication'], label
                assert d_rec == baseline_full['records'][35], label
                assert s_rec == baseline_full['records'][44], label
                assert o_rec == baseline_full['records'][55], label
                assert d_pub['manifest_sha256'] == s_pub['manifest_sha256'] == o_pub['manifest_sha256']
                return p0, d_rec

            # 1) Indexed blob-backed (default)
            await _assert_parity('indexed_blob')

            orig_prov = copy.deepcopy(index.provenance)
            doc_art = await session.get(JobArtifact, doc_ref['artifact_id'])
            orig_doc_prov = copy.deepcopy(doc_art.provenance)

            # 2) Pre-1C single-blob legacy (no manifest_index_blob_sha256, no record_ordinal)
            pre1c_prov = copy.deepcopy(orig_prov)
            pre1c_prov['native_generation_manifest_summary'].pop('manifest_index_blob_sha256')
            pre1c_prov['native_generation_manifest_summary'].pop('total_records', None)
            index.provenance = pre1c_prov
            no_ord_prov = copy.deepcopy(orig_doc_prov)
            no_ord_prov['native_document'].pop('record_ordinal', None)
            doc_art.provenance = no_ord_prov
            await session.flush()
            await _assert_parity('pre1c_single_blob')
            # Replay publish_native_generation must accept pre-1C rows idempotently
            await rfd4.publish_native_generation(session, job, out_dir)

            # 3) Inline legacy manifest (must stay mutation-isolated)
            inline_prov = copy.deepcopy(orig_prov)
            inline_prov.pop('native_generation_manifest_summary')
            inline_prov['native_generation_manifest'] = copy.deepcopy(raw_manifest)
            index.provenance = inline_prov
            await session.flush()
            p0_inline, d_inline = await _assert_parity('inline_legacy')
            p0_inline['records'][0]['metrics']['reward'] = -999
            d_inline['metrics']['reward'] = -888
            p0_inline['receipt']['seed'] = 999
            assert index.provenance['native_generation_manifest']['records'][0]['metrics']['reward'] != -999
            assert index.provenance['native_generation_manifest']['records'][35]['metrics']['reward'] != -888
            assert index.provenance['native_generation_manifest']['receipt']['seed'] == 0

            # 4) Tier-2 blob ref in native_generation_manifest
            blob_ref_prov = copy.deepcopy(orig_prov)
            blob_ref_prov.pop('native_generation_manifest_summary')
            blob_ref_prov['native_generation_manifest'] = storage_blobs.store_blob_json(raw_manifest)
            index.provenance = blob_ref_prov
            await session.flush()
            await _assert_parity('blob_ref_legacy')

            # 5) Verified legacy on-disk file manifest (no inline manifest, no blob SHAs)
            file_only_prov = copy.deepcopy(orig_prov)
            file_only_prov.pop('native_generation_manifest_summary')
            index.provenance = file_only_prov
            await session.flush()
            await _assert_parity('verified_file_legacy')

            # Tampering with legacy on-disk manifest fails closed
            manifest_file = native / 'manifest.json'
            saved_manifest_bytes = manifest_file.read_bytes()
            manifest_file.write_bytes(saved_manifest_bytes + b' ')
            with pytest.raises(ValueError, match='bytes changed'):
                await rfd4.read_publication_record(job, session, seq_ref)
            with pytest.raises(ValueError, match='bytes changed'):
                await rfd4.read_published_generation_page(job, session, offset=0, limit=10)
            manifest_file.write_bytes(saved_manifest_bytes)

            # 6) Tampered indexed chunk blob fails closed
            index.provenance = orig_prov
            doc_art.provenance = orig_doc_prov
            await session.flush()
            chunk0_sha = index_doc['record_chunks'][0]['sha256']
            chunk0_path = storage_blobs.blob_path(chunk0_sha, ext='json')
            saved_chunk = chunk0_path.read_bytes()
            chunk0_path.chmod(0o600)
            chunk0_path.write_bytes(b'corrupted-gzip-bytes')
            with pytest.raises(ValueError, match='digest mismatch'):
                await rfd4.read_published_generation_page(job, session, offset=0, limit=5)
            chunk0_path.write_bytes(saved_chunk)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize('mutation', [
    'offpage_sibling_sha',
    'offpage_sibling_bytes',
    'offpage_sibling_deleted',
    'offpage_sibling_extra',
    'requested_file_sha',
    'requested_relation_sha',
    'owner_sibling',
    'owner_index',
    'attempt_job',
    'attempt_sibling',
    'remote_attempt',
])
async def test_c114_conservative_d1_mutations_detected_across_all_paths(tmp_path, monkeypatch, mutation):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    engine, factory, _ = await _make_db(tmp_path, f'mut_{mutation}.db')
    try:
        out_dir = tmp_path / 'results' / f'job-{mutation}'
        _write_rfd4_fixture(out_dir, n_docs=40, n_seqs=10, n_obs=10, large_receipt=False)
        await _publish_job(factory, out_dir, job_id='job-mut')

        async with factory() as session:
            job = await session.get(Job, 'job-mut')
            full = await rfd4.read_published_generation_inventory(job, session)
            doc_ref = full['records'][2]['candidate_ref']
            seq_ref = full['records'][44]['candidate_ref']
            obs_ref = full['records'][55]['candidate_ref']

            # Choose an off-page sibling unrelated to first page [0:10], last page [50:60], doc #2, seq #44, obs #55
            offpage_art = await session.scalar(select(JobArtifact).where(
                JobArtifact.owner_job_id == job.id,
                JobArtifact.logical_path == 'collected/rfd4_proteina/generated/design_0030.cif',
            ))
            req_doc_art = await session.get(JobArtifact, doc_ref['artifact_id'])
            req_rel_art = await session.scalar(select(JobArtifact).where(
                JobArtifact.owner_job_id == job.id,
                JobArtifact.logical_path == 'collected/rfd4_proteina/refold/design_0002.cif',
            ))
            index_art = await session.scalar(select(JobArtifact).where(
                JobArtifact.owner_job_id == job.id,
                JobArtifact.logical_path == 'collected/rfd4_proteina/manifest.json',
            ))

            if mutation == 'offpage_sibling_sha':
                offpage_art.sha256 = 'f' * 64
            elif mutation == 'offpage_sibling_bytes':
                offpage_art.bytes = offpage_art.bytes + 1
            elif mutation == 'offpage_sibling_deleted':
                await session.delete(offpage_art)
            elif mutation == 'offpage_sibling_extra':
                session.add(JobArtifact(
                    id='extra-sibling-art', owner_job_id=job.id, attempt=0,
                    logical_path='collected/rfd4_proteina/generated/stray.cif',
                    storage_path='results/stray.cif', sha256='e' * 64, bytes=5,
                    media_type='chemical/x-mmcif', provenance={},
                ))
            elif mutation == 'requested_file_sha':
                req_doc_art.sha256 = 'd' * 64
            elif mutation == 'requested_relation_sha':
                req_rel_art.sha256 = 'c' * 64
            elif mutation == 'owner_sibling':
                offpage_art.owner_job_id = 'foreign-job'
            elif mutation == 'owner_index':
                index_art.owner_job_id = 'foreign-job'
            elif mutation == 'attempt_job':
                job.retry_count = 1
            elif mutation == 'attempt_sibling':
                offpage_art.attempt = 1
            elif mutation == 'remote_attempt':
                job.remote_attempt_id = 'attempt-2'
            await session.commit()

        async with factory() as fresh:
            job = await fresh.get(Job, 'job-mut')
            for call in (
                lambda: rfd4.read_published_generation_page(job, fresh, offset=0, limit=10),
                lambda: rfd4.read_published_generation_page(job, fresh, offset=50, limit=10),
                lambda: rfd4.read_publication_record(job, fresh, seq_ref),
                lambda: rfd4.read_publication_record(job, fresh, obs_ref),
                lambda: rfd4.read_publication_record(job, fresh, doc_ref),
                lambda: rfd4.read_published_generation_inventory(job, fresh),
            ):
                with pytest.raises(ValueError):
                    await call()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c114_full_inventory_exceeds_page_cap_and_handles_zero_yield(tmp_path, monkeypatch):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    engine, factory, _ = await _make_db(tmp_path, 'inventory_bounds.db')
    try:
        # Zero-yield run
        out_zero = tmp_path / 'results' / 'job-zero'
        _write_rfd4_fixture(out_zero, n_docs=0, n_seqs=0, n_obs=0, large_receipt=False)
        await _publish_job(factory, out_zero, job_id='job-zero')
        async with factory() as session:
            job = await session.get(Job, 'job-zero')
            page = await rfd4.read_published_generation_page(job, session, offset=0, limit=10)
            inv = await rfd4.read_published_generation_inventory(job, session)
            assert page['total'] == inv['total'] == 0
            assert page['records'] == inv['records'] == []

        # >1000 records: paged API caps limit at 1000, deliberate full inventory returns all 1050
        out_large = tmp_path / 'results' / 'job-1050'
        _write_rfd4_fixture(out_large, n_docs=10, n_seqs=1040, n_obs=0, large_receipt=False)
        await _publish_job(factory, out_large, job_id='job-1050')
        async with factory() as session:
            job = await session.get(Job, 'job-1050')
            with pytest.raises(ValueError, match='Invalid native page'):
                await rfd4.read_published_generation_page(job, session, offset=0, limit=1050)
            inv = await rfd4.read_published_generation_inventory(job, session)
            assert inv['total'] == 1050 and len(inv['records']) == 1050
            p0 = await rfd4.read_published_generation_page(job, session, offset=0, limit=1000)
            p1 = await rfd4.read_published_generation_page(job, session, offset=1000, limit=100)
            assert p0['records'] + p1['records'] == inv['records']
    finally:
        await engine.dispose()


def test_c114_manifest_store_indexed_helpers_boundaries_and_tamper(tmp_path, monkeypatch):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    records = [
        {'document': f'doc_{i}.cif', 'population': 'sample', 'idx': i} if i % 2 == 0
        else {'sequence': 'ACDE', 'population': 'seq', 'idx': i}
        for i in range(70)
    ]
    manifest = {
        'contract': 'rfd4_proteina_v1',
        'model_id': 'rfd4_proteina',
        'execution_status': 'completed',
        'population_completeness': 'complete',
        'records': records,
        'artifacts': [{'path': 'doc_0.cif', 'role': 'generated', 'relations': [{'role': 'input', 'document': 'in.cif'}]}],
        'receipt': {'seed': 7},
        'request': {'mode': 'generate'},
    }
    full_sha, _ = manifest_store.put_json(manifest, namespace=manifest_store.NATIVE_GENERATION_NAMESPACE)
    idx_sha, idx_doc = manifest_store.put_indexed_native_manifest(
        manifest, records,
        contract='rfd4_proteina_v1', model_id='rfd4_proteina', manifest_blob_sha256=full_sha, chunk_size=32,
    )
    loaded = manifest_store.get_indexed_native_manifest(
        idx_sha, expected_manifest_blob_sha256=full_sha,
        expected_contract='rfd4_proteina_v1', expected_model_id='rfd4_proteina',
    )
    assert loaded == idx_doc
    assert loaded['record_counts'] == {'total': 70, 'observations': 0, 'molecular_records': 70, 'populations': {'sample': 35, 'seq': 35}}
    assert len(loaded['record_chunks']) == 3

    # Boundary-straddling slice (chunk 0 -> chunk 1)
    sliced = manifest_store.read_indexed_record_slice(loaded, 30, 5)
    assert [pos for pos, _ in sliced] == [30, 31, 32, 33, 34]
    assert [row['idx'] for _, row in sliced] == [30, 31, 32, 33, 34]
    assert manifest_store.read_indexed_record(loaded, 69)['idx'] == 69
    assert manifest_store.read_indexed_record(loaded, 70) is None
    assert manifest_store.read_indexed_record(loaded, -1) is None
    assert manifest_store.lookup_indexed_document_ordinals(loaded, 'doc_64.cif') == [64]
    assert manifest_store.lookup_indexed_document_ordinals(loaded, 'missing.cif') == []
    assert manifest_store.read_indexed_section(loaded, 'receipt_blob_sha256') == {'seed': 7}
    assert manifest_store.read_indexed_section(loaded, 'request_blob_sha256') == {'mode': 'generate'}
    assert 'doc_0.cif' in manifest_store.read_indexed_section(loaded, 'artifacts_blob_sha256')

    # Contract / model / digest mismatch fails closed
    with pytest.raises(ValueError, match='contract mismatch'):
        manifest_store.get_indexed_native_manifest(idx_sha, expected_contract='complexa_v1')
    with pytest.raises(ValueError, match='model mismatch'):
        manifest_store.get_indexed_native_manifest(idx_sha, expected_model_id='complexa')
    with pytest.raises(ValueError, match='digest mismatch'):
        manifest_store.get_indexed_native_manifest(idx_sha, expected_manifest_blob_sha256='0' * 64)

    # Explicit legacy root also works cleanly
    legacy_root = tmp_path / 'legacy-ns'
    l_full, _ = manifest_store.put_json(manifest, root=legacy_root)
    l_idx, _ = manifest_store.put_indexed_native_manifest(
        manifest, records, contract='rfd4_proteina_v1', model_id='rfd4_proteina',
        manifest_blob_sha256=l_full, root=legacy_root,
    )
    l_doc = manifest_store.get_indexed_native_manifest(l_idx, root=legacy_root)
    assert manifest_store.read_indexed_record(l_doc, 33, root=legacy_root)['idx'] == 33


@pytest.mark.asyncio
async def test_c114_benchmark_metrics_and_bounds(tmp_path, monkeypatch):
    """Measure rows scanned vs returned, hydrated bytes, copied receipt bytes, peak memory, and duration."""
    import paths as api_paths

    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    engine, factory, _ = await _make_db(tmp_path, 'bench_test.db')
    try:
        out_dir = tmp_path / 'results' / 'job-bench'
        _write_rfd4_fixture(out_dir, n_docs=240, n_seqs=80, n_obs=80, large_receipt=True)
        await _publish_job(factory, out_dir, job_id='job-bench')

        async with factory() as session:
            job = await session.get(Job, 'job-bench')
            full_ref = await rfd4.read_published_generation_inventory(job, session)
            doc_ref = full_ref['records'][120]['candidate_ref']
            seq_ref = full_ref['records'][260]['candidate_ref']
            obs_ref = full_ref['records'][350]['candidate_ref']
            total_artifacts = len(full_ref['artifacts'])

        async def measure(label: str, fn):
            stats = {
                'db_rows_scanned': 0,
                'manifest_records_hydrated': 0,
                'hydrated_bytes': 0,
                'deepcopy_receipt_bytes': 0,
                'to_allowed_calls': 0,
            }
            orig_load = storage_blobs.load_blob_bytes
            orig_to_allowed = api_paths.to_allowed_relative
            orig_deepcopy = copy.deepcopy
            orig_stream = AsyncSession.stream
            orig_scalar = AsyncSession.scalar
            orig_scalars = AsyncSession.scalars

            def counted_load(*args, **kwargs):
                raw = orig_load(*args, **kwargs)
                stats['hydrated_bytes'] += len(raw)
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and 'records' in parsed:
                    stats['manifest_records_hydrated'] += len(parsed['records']) + sum(
                        1 for e in parsed.get('events', []) if e.get('event') != 'native_writer'
                    )
                elif isinstance(parsed, list):
                    stats['manifest_records_hydrated'] += len(parsed)
                return raw

            def counted_to_allowed(*args, **kwargs):
                stats['to_allowed_calls'] += 1
                return orig_to_allowed(*args, **kwargs)

            def counted_deepcopy(obj, *args, **kwargs):
                if isinstance(obj, dict) and (
                    obj.get('schema') == 'bms.native-generation-publication.v1' or 'input_identity' in obj
                ):
                    stats['deepcopy_receipt_bytes'] += len(json.dumps(obj, separators=(',', ':')).encode())
                return orig_deepcopy(obj, *args, **kwargs)

            class _CountPartitions:
                def __init__(self, inner):
                    self._inner = inner
                def __aiter__(self):
                    return self
                async def __anext__(self):
                    batch = await self._inner.__anext__()
                    stats['db_rows_scanned'] += len(batch)
                    return batch

            class _CountStream:
                def __init__(self, inner):
                    self._inner = inner
                def __aiter__(self):
                    return self
                async def __anext__(self):
                    row = await self._inner.__anext__()
                    stats['db_rows_scanned'] += 1
                    return row
                def partitions(self, size=None):
                    return _CountPartitions(self._inner.partitions(size))
                def __getattr__(self, name):
                    return getattr(self._inner, name)

            async def counted_stream(self, *args, **kwargs):
                return _CountStream(await orig_stream(self, *args, **kwargs))

            async def counted_scalar(self, *args, **kwargs):
                res = await orig_scalar(self, *args, **kwargs)
                if res is not None:
                    stats['db_rows_scanned'] += 1
                return res

            async def counted_scalars(self, *args, **kwargs):
                res = await orig_scalars(self, *args, **kwargs)
                items = list(res.all())
                stats['db_rows_scanned'] += len(items)
                class _Wrap:
                    def all(self):
                        return items
                return _Wrap()

            with (
                patch.object(storage_blobs, 'load_blob_bytes', counted_load),
                patch.object(api_paths, 'to_allowed_relative', counted_to_allowed),
                patch.object(copy, 'deepcopy', counted_deepcopy),
                patch.object(AsyncSession, 'stream', counted_stream),
                patch.object(AsyncSession, 'scalar', counted_scalar),
                patch.object(AsyncSession, 'scalars', counted_scalars),
            ):
                async with factory() as session:
                    job = await session.get(Job, 'job-bench')
                    tracemalloc.start()
                    tracemalloc.reset_peak()
                    t0 = time.perf_counter()
                    rec_n, art_n, rcpt, pub = await fn(job, session)
                    dur_ms = (time.perf_counter() - t0) * 1000.0
                    _, peak_py = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
            rcpt_b = len(json.dumps(rcpt, separators=(',', ':')).encode()) if rcpt else 0
            pub_b = len(json.dumps(pub, separators=(',', ':')).encode()) if pub else 0
            return {
                'op': label,
                **stats,
                'records_returned': rec_n,
                'artifacts_returned': art_n,
                'returned_receipt_pub_bytes': rcpt_b + pub_b,
                'peak_py_kib': round(peak_py / 1024.0, 1),
                'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                'duration_ms': round(dur_ms, 2),
            }

        results = {}
        results['first_page'] = await measure('first_page', lambda j, s: _run_page(j, s, 0, 25))
        results['first_page_scoped'] = await measure('first_page_scoped', lambda j, s: _run_page(j, s, 0, 25, include_artifacts=False, include_receipt=False))
        results['last_page'] = await measure('last_page', lambda j, s: _run_page(j, s, 375, 25))
        results['exact_sequence'] = await measure('exact_sequence', lambda j, s: _run_exact(j, s, seq_ref))
        results['exact_observation'] = await measure('exact_observation', lambda j, s: _run_exact(j, s, obs_ref))
        results['exact_document'] = await measure('exact_document', lambda j, s: _run_exact(j, s, doc_ref))
        results['full_export'] = await measure('full_export', _run_full)

        full_m = results['full_export']
        assert full_m['records_returned'] == 400
        assert full_m['artifacts_returned'] == total_artifacts
        assert full_m['deepcopy_receipt_bytes'] == 0

        # First page: only 1 chunk hydrated (<=32 of 400 records), zero deepcopy of receipt
        assert results['first_page']['records_returned'] == 25
        assert results['first_page']['manifest_records_hydrated'] <= 32
        assert results['first_page']['deepcopy_receipt_bytes'] == 0
        assert results['first_page']['hydrated_bytes'] < full_m['hydrated_bytes'] * 0.55

        # Last page & exact lookups: tiny chunk hydration, zero receipt deepcopy, narrow publication, no sibling path resolution
        for key in ('last_page', 'exact_sequence', 'exact_observation', 'exact_document', 'first_page_scoped'):
            m = results[key]
            assert m['manifest_records_hydrated'] <= 64, key
            assert m['hydrated_bytes'] < full_m['hydrated_bytes'] * 0.15, key
            assert m['deepcopy_receipt_bytes'] == 0, key
            assert m['returned_receipt_pub_bytes'] < full_m['returned_receipt_pub_bytes'] * 0.10, key
            assert m['artifacts_returned'] == 0, key
            # Conservative Decision D1: DB artifact inventory scan stays active
            assert m['db_rows_scanned'] >= total_artifacts, key

        assert results['exact_sequence']['to_allowed_calls'] == 0
        assert results['exact_observation']['to_allowed_calls'] == 0
        assert results['last_page']['to_allowed_calls'] == 0
        # Document + input + refold + confidence = 4 needed files (not all 723 artifacts!)
        assert results['exact_document']['to_allowed_calls'] == 4
        assert results['exact_document']['to_allowed_calls'] < full_m['to_allowed_calls'] // 100
    finally:
        await engine.dispose()


async def _run_page(job, session, offset, limit, **kwargs):
    res = await rfd4.read_published_generation_page(job, session, offset=offset, limit=limit, **kwargs)
    return len(res['records']), len(res['artifacts']), res['receipt'], res['publication']


async def _run_exact(job, session, ref):
    _, pub = await rfd4.read_publication_record(job, session, ref)
    return 1, 0, None, pub


@pytest.mark.asyncio
@pytest.mark.parametrize('model', ['complexa', 'laproteina', 'disco'])
async def test_c114_non_rfd4_producers_exact_page_and_inventory_parity(tmp_path, monkeypatch, model):
    from test_denovo_canonical_return import native_tree

    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    engine, factory, _ = await _make_db(tmp_path, f'producer_{model}.db')
    try:
        out_dir = tmp_path / 'results' / f'job-{model}'
        native_tree(out_dir, model, 'partial', compressed=False)
        async with factory() as session:
            job = Job(
                id=f'job-{model}',
                name=model,
                model_id='protein_cad_experimental' if model in {'laproteina', 'disco'} else model,
                mode='design' if model in {'laproteina', 'disco'} else 'generate',
                params={'backend': model} if model in {'laproteina', 'disco'} else {},
                status='failed',
                queue_status='failed',
                retry_count=0,
                remote_attempt_id='attempt-1',
                output_dir=str(out_dir),
                provenance={},
            )
            session.add(job)
            await session.flush()
            await rfd4.publish_native_generation(session, job, out_dir)
            await session.commit()

        async with factory() as fresh:
            job = await fresh.get(Job, f'job-{model}')
            inv = await rfd4.read_published_generation_inventory(job, fresh)
            p0 = await rfd4.read_published_generation_page(job, fresh, offset=0, limit=1)
            p1 = await rfd4.read_published_generation_page(job, fresh, offset=1, limit=1)
            assert inv['total'] == p0['total'] == p1['total'] == 2
            assert p0['records'] + p1['records'] == inv['records']
            doc_rec, doc_pub = await rfd4.read_publication_record(job, fresh, inv['records'][0]['candidate_ref'])
            bodyless_rec, bodyless_pub = await rfd4.read_publication_record(job, fresh, inv['records'][1]['candidate_ref'])
            assert doc_rec == inv['records'][0]
            assert bodyless_rec == inv['records'][1]
            assert doc_pub['manifest_sha256'] == bodyless_pub['manifest_sha256'] == inv['publication']['manifest_sha256']
    finally:
        await engine.dispose()


async def _run_full(job, session):
    res = await rfd4.read_published_generation_inventory(job, session)
    return len(res['records']), len(res['artifacts']), res['receipt'], res['publication']


@pytest.mark.asyncio
async def test_c110_rfd4_reopen_stage_role_evidence_mixed_backend_and_optional_stage_failure(tmp_path, monkeypatch):
    """C1.10: On reopen, verify independent generator, evaluation, and refold stage roles;
    prove a native refold validator never implies native generation; and prove an optional
    failed evaluation/refold stage never erases the primary published records.
    """
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))
    engine, factory, _ = await _make_db(tmp_path, 'c110_stage_roles.db')
    try:
        # 1. Mixed backend job: PyTorch generator + native colabfold_cuda Protenix refold validator
        mixed_dir = tmp_path / 'results' / 'job-mixed'
        native_mixed, manifest_mixed = _write_rfd4_fixture(mixed_dir, n_docs=2, n_seqs=0, n_obs=0, large_receipt=False)
        manifest_mixed['receipt']['oracle_runtime'] = {
            'protenix': {'PROTENIX_IMAGE': '/containers/colabfold_cuda.sif', 'PROTENIX_MODEL_DIR': '/weights/colabfold_cuda/af3am-protenix2'},
        }
        manifest_mixed['request']['oracle_parameter_family'] = 'protenix'
        manifest_mixed['request']['settings']['metrics_tags'] = ['unconditional_refolding']
        (native_mixed / 'manifest.json').write_text(json.dumps(manifest_mixed), encoding='utf-8')

        async with factory() as session:
            j_mixed = Job(
                id='job-mixed', name='mixed', model_id='rfd4_proteina', mode='generate',
                params={'rfd4_request': manifest_mixed['request']},
                status='completed', queue_status='completed', retry_count=0,
                remote_attempt_id='attempt-1', output_dir=str(mixed_dir),
                provenance={
                    'colabfold_cuda_stage_decisions': {
                        'RunRFD4Proteina': {'backend': 'pytorch', 'model_key': 'rfd4_proteina'},
                        'RunRFD4ProteinaRefold': {'backend': 'colabfold_cuda', 'model_key': 'protenix'},
                    }
                },
            )
            session.add(j_mixed)
            await session.flush()
            await rfd4.publish_native_generation(session, j_mixed, mixed_dir)
            await session.commit()

        async with factory() as fresh:
            j = await fresh.get(Job, 'job-mixed')
            page = await rfd4.read_published_generation_page(j, fresh, offset=0, limit=10)
            inv = await rfd4.read_published_generation_inventory(j, fresh)
            for view in (page, inv):
                sr = view['stage_roles']
                assert sr['primary_role'] == 'generator'
                assert sr['generator']['backend'] == 'pytorch'
                assert sr['refold']['backend'] == 'colabfold_cuda'
                assert sr['refold']['status'] == 'completed'
                assert sr['native_generation_verified'] is False
                assert sr['mixed_backend'] is True
                assert sr['primary_records_preserved'] is True
                assert sr['optional_stage_failures'] == []

        # 2. Pure native colabfold_cuda generation (no refold oracle)
        cf_dir = tmp_path / 'results' / 'job-native-gen'
        native_cf, manifest_cf = _write_rfd4_fixture(cf_dir, n_docs=2, n_seqs=0, n_obs=0, large_receipt=False)
        manifest_cf['receipt']['runtime_backend'] = 'colabfold_cuda'
        manifest_cf['artifacts'] = [a for a in manifest_cf['artifacts'] if a.get('role') not in {'refold', 'refold_confidence'}]
        for rec in manifest_cf['records']:
            rec['relations'] = [rel for rel in rec.get('relations', []) if rel['role'] == 'input']
            rec['metrics'] = {k: v for k, v in (rec.get('metrics') or {}).items() if not str(k).startswith('oracle.')}
        (native_cf / 'manifest.json').write_text(json.dumps(manifest_cf), encoding='utf-8')

        async with factory() as session:
            j_cf = Job(
                id='job-native-gen', name='native-gen', model_id='rfd4_proteina', mode='generate',
                params={'rfd4_request': manifest_cf['request']},
                status='completed', queue_status='completed', retry_count=0,
                remote_attempt_id='attempt-1', output_dir=str(cf_dir), provenance={},
            )
            session.add(j_cf)
            await session.flush()
            await rfd4.publish_native_generation(session, j_cf, cf_dir)
            await session.commit()

        async with factory() as fresh:
            j = await fresh.get(Job, 'job-native-gen')
            inv_cf = await rfd4.read_published_generation_inventory(j, fresh)
            sr_cf = inv_cf['stage_roles']
            assert sr_cf['generator']['backend'] == 'colabfold_cuda'
            assert sr_cf['native_generation_verified'] is True
            assert sr_cf['refold']['status'] == 'not_requested'
            assert sr_cf['mixed_backend'] is False

        # 3. Optional failed stages (refold + evaluation) NEVER erase the primary generated record
        opt_fail_dir = tmp_path / 'results' / 'job-opt-fail'
        native_opt, manifest_opt = _write_rfd4_fixture(opt_fail_dir, n_docs=2, n_seqs=0, n_obs=0, large_receipt=False)
        manifest_opt['observation_errors'] = [
            'protenix refold oracle failed for ex_0000',
            'foldseek developability evaluation failed',
        ]
        manifest_opt['receipt']['oracle_runtime'] = {
            'protenix': {'PROTENIX_IMAGE': '/containers/colabfold_cuda.sif'},
            'foldseek': {'FOLDSEEK_EXEC': '/data/foldseek'},
        }
        for rec in manifest_opt['records']:
            rec['relations'] = [
                {'role': 'input', 'document': 'inputs/target.cif', 'availability': 'stored', 'producer_field': 'input_cif_path'},
                {'role': 'refold', 'document': None, 'availability': 'not_retained', 'producer_field': 'oracle.refolded_structure_path'},
            ]
            rec['metrics'] = {k: v for k, v in (rec.get('metrics') or {}).items() if not str(k).startswith('oracle.')}
        (native_opt / 'manifest.json').write_text(json.dumps(manifest_opt), encoding='utf-8')

        async with factory() as session:
            j_opt = Job(
                id='job-opt-fail', name='opt-fail', model_id='rfd4_proteina', mode='generate',
                params={'rfd4_request': manifest_opt['request']},
                status='completed', queue_status='completed', retry_count=0,
                remote_attempt_id='attempt-1', output_dir=str(opt_fail_dir),
                provenance={
                    'stage_terminal_states': {
                        'RunRFD4ProteinaRefold': {'status': 'failed'},
                        'RunRFD4ProteinaEvaluate': {'status': 'failed'},
                    }
                },
            )
            session.add(j_opt)
            await session.flush()
            await rfd4.publish_native_generation(session, j_opt, opt_fail_dir)
            await session.commit()

        async with factory() as fresh:
            j = await fresh.get(Job, 'job-opt-fail')
            page_opt = await rfd4.read_published_generation_page(j, fresh, offset=0, limit=10)
            inv_opt = await rfd4.read_published_generation_inventory(j, fresh)
            for view in (page_opt, inv_opt):
                # Primary records and primary structures remain 100% preserved!
                assert view['total'] == 2
                assert len(view['records']) == 2
                assert all(any(s['primary'] for s in r['structures']) for r in view['records'])
                sr = view['stage_roles']
                assert sr['primary_records_preserved'] is True
                assert sr['primary_record_count'] == 2
                assert sr['generator']['status'] == 'completed'
                assert sr['generator']['backend'] == 'pytorch'
                assert sr['refold']['status'] == 'failed' and sr['refold']['optional'] is True
                assert sr['evaluation']['status'] == 'failed' and sr['evaluation']['optional'] is True
                assert set(sr['optional_stage_failures']) == {'refold', 'evaluation'}
                assert sr['native_generation_verified'] is False

        # 4. Evaluate-mode job keeps evaluation primary and generator not_requested
        eval_dir = tmp_path / 'results' / 'job-eval-mode'
        native_ev, manifest_ev = _write_rfd4_fixture(eval_dir, n_docs=1, n_seqs=0, n_obs=0, large_receipt=False)
        manifest_ev['request']['mode'] = 'evaluate'
        manifest_ev['receipt']['oracle_runtime'] = {
            'protenix': {'PROTENIX_IMAGE': '/containers/colabfold_cuda.sif'},
        }
        (native_ev / 'manifest.json').write_text(json.dumps(manifest_ev), encoding='utf-8')

        async with factory() as session:
            j_ev = Job(
                id='job-eval-mode', name='eval-mode', model_id='rfd4_proteina', mode='evaluate',
                params={'rfd4_request': manifest_ev['request']},
                status='completed', queue_status='completed', retry_count=0,
                remote_attempt_id='attempt-1', output_dir=str(eval_dir), provenance={},
            )
            session.add(j_ev)
            await session.flush()
            await rfd4.publish_native_generation(session, j_ev, eval_dir)
            await session.commit()

        async with factory() as fresh:
            j = await fresh.get(Job, 'job-eval-mode')
            inv_ev = await rfd4.read_published_generation_inventory(j, fresh)
            sr_ev = inv_ev['stage_roles']
            assert sr_ev['primary_role'] == 'evaluation'
            assert sr_ev['evaluation']['optional'] is False and sr_ev['evaluation']['backend'] == 'pytorch'
            assert sr_ev['generator']['status'] == 'not_requested'
            assert sr_ev['refold']['backend'] == 'colabfold_cuda'
            assert sr_ev['native_generation_verified'] is False
            assert sr_ev['mixed_backend'] is True
    finally:
        await engine.dispose()
