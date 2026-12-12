'''Discriminating C1.15 and C1.16 regression tests for R1.15 / R1.16 / R1.18 perf deletions.'''
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import AnalysisRun, Base, Design, Job
from services import core_protein_result_contract as result_contract
from services import core_protein_scientific_contract as sci_contract
from services.storage_blobs import compact_large_value, is_blob_ref


class _SQLCounter:
    def __init__(self, engine):
        self.engine = engine.sync_engine
        self.stmts: list[str] = []
        self.updates = 0
        self.inserts = 0
        self.commits = 0
        self.job_selects = 0

    def _before_exec(self, conn, cursor, statement, parameters, context, executemany):
        s = ' '.join(statement.strip().split())
        self.stmts.append(s)
        u = s.upper()
        if u.startswith('UPDATE '):
            self.updates += 1
        elif u.startswith('INSERT '):
            self.inserts += 1
        if 'FROM JOBS' in u and u.startswith('SELECT '):
            self.job_selects += 1

    def _commit(self, conn):
        self.commits += 1

    def __enter__(self):
        event.listen(self.engine, 'before_cursor_execute', self._before_exec)
        event.listen(self.engine, 'commit', self._commit)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, 'before_cursor_execute', self._before_exec)
        event.remove(self.engine, 'commit', self._commit)


class _ReadBytesCounter:
    '''Counts actual bytes hashed via hashlib.sha256 in the current process.'''

    def __init__(self):
        self.sha256_bytes = 0
        self.sha256_calls = 0
        self._orig_sha256 = hashlib.sha256

    def __enter__(self):
        orig = self._orig_sha256
        counter = self

        def tracked_sha256(data=b'', *args, **kwargs):
            counter.sha256_calls += 1
            if data:
                counter.sha256_bytes += len(data)
            h = orig(data, *args, **kwargs)
            orig_update = h.update

            class _Wrap:
                __slots__ = ('_h',)

                def __init__(self, inner):
                    self._h = inner

                def update(self, buf):
                    counter.sha256_bytes += len(buf)
                    return orig_update(buf)

                def __getattr__(self, name):
                    return getattr(self._h, name)

            return _Wrap(h)

        hashlib.sha256 = tracked_sha256
        return self

    def __exit__(self, *exc):
        hashlib.sha256 = self._orig_sha256


def _make_multi_protenix_fixture(tmp_path: Path, n: int = 12, *, offload_blob: bool = True):
    from scripts import write_structure_producer_manifest as producer
    from test_protenix_native_confidence import mixed_bytes

    source_cif, full_bytes, summary_bytes = mixed_bytes()
    native = tmp_path / 'native'
    root = tmp_path / 'returned'
    root.mkdir()
    for i in range(n):
        sp = native / f'complex/seed_42/predictions/complex_sample_{i}.cif'
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_bytes(source_cif)
        names = producer.protenix_confidence_names(sp.name)
        sp.with_name(names['metrics']).write_bytes(summary_bytes)
        sp.with_name(names['pae']).write_bytes(full_bytes)
    manifest = producer.build_manifest(
        predictions_root=native, producer_method='protenix', producer_sample='complex', formats=['mmcif'],
    )
    raw = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    producer.write_publication(
        manifest_bytes=raw,
        native_candidates=manifest['candidates'],
        manifest=manifest,
        predictions_root=native,
        publication_dir=root / 'run/protenix/producer',
        published_structure_root='pdb_files/predictions',
        structure_publication_dir=tmp_path / 'structure_publication',
    )
    shutil.copytree(tmp_path / 'structure_publication', root / 'pdb_files/predictions')
    pub_path = next((root / 'run/protenix/producer').glob('*/publication.json'))
    man_path = next((root / 'run/protenix/producer').glob('*/producer_candidates.json'))
    pub_doc = json.loads(pub_path.read_bytes())
    cand_map = {}
    designs = []
    for i, b in enumerate(pub_doc['bindings']):
        cif_p = root / b['published_relative_path']
        names = producer.protenix_confidence_names(cif_p.name)
        met_p = cif_p.with_name(names['metrics'])
        arts = {
            'structure': {'path': str(cif_p), 'sha256': b['sha256']},
            'metrics': {'path': str(met_p), 'sha256': hashlib.sha256(met_p.read_bytes()).hexdigest()},
        }
        cand_map[cif_p.stem] = arts
        designs.append(
            Design(
                id=f'ptx-d-{i:02d}',
                job_id='ptx-job',
                name=cif_p.stem,
                pdb_path=str(cif_p),
                json_path=str(met_p),
                source_stage=None,
                review_profile_id='structure_prediction_v1',
                confidence_metrics={'core_protein_candidate_artifacts': arts},
                provenance={'native_producer': manifest['candidates'][i]},
            )
        )
    pub_payload = {'summary': {'stage_id': 'protenix'}, 'candidates': cand_map}
    if offload_blob:
        pub_stored = compact_large_value(
            pub_payload, threshold_bytes=16, data_dir=tmp_path,
        )
        assert is_blob_ref(pub_stored)
    else:
        pub_stored = pub_payload
    job = Job(
        id='ptx-job',
        name='protenix-perf',
        model_id='protenix',
        mode='complex',
        params={},
        status='completed',
        output_dir=str(root),
        provenance={
            'core_protein_scientific_contract': 1,
            'core_protein_candidate_publication': pub_stored,
            'protenix_primary_publication': [{
                'publication': {'path': str(pub_path), 'sha256': hashlib.sha256(pub_path.read_bytes()).hexdigest()},
                'producer_manifest': {'path': str(man_path), 'sha256': hashlib.sha256(man_path.read_bytes()).hexdigest()},
            }],
        },
    )
    return job, designs, root


# ---------------------------------------------------------------------------
# C1.15: Verified Regular Artifact Cache + Security Fault Injection
# ---------------------------------------------------------------------------


def test_c1_15_verified_regular_artifact_cache_and_fault_injection(tmp_path: Path):
    sci_contract.clear_verified_artifact_stamps()
    root = tmp_path / 'pub'
    (root / 'sub').mkdir(parents=True)
    target = root / 'sub' / 'model.cif'
    body = b'ATOM_CONTENT_0123456789' * 400
    target.write_bytes(body)
    expected_sha = hashlib.sha256(body).hexdigest()

    with _ReadBytesCounter() as cold:
        art1, size1 = sci_contract.verified_regular_artifact(root, 'sub/model.cif', expected_sha, expected_size=len(body))
    assert art1 == {'path': str(target), 'sha256': expected_sha} and size1 == len(body)
    assert cold.sha256_bytes == len(body)

    with _ReadBytesCounter() as warm:
        art2, size2 = sci_contract.verified_regular_artifact(root, 'sub/model.cif', expected_sha, expected_size=len(body))
    assert art2 == art1 and size2 == len(body)
    assert warm.sha256_bytes == 0

    orig_stat = target.stat()
    time.sleep(0.015)
    tampered = b'TAMPERED_DATA_987654321' * 400
    assert len(tampered) == len(body)
    target.write_bytes(tampered)
    os.utime(target, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    with pytest.raises(ValueError, match='changed native publication artifact'):
        sci_contract.verified_regular_artifact(root, 'sub/model.cif', expected_sha, expected_size=len(body))

    target.write_bytes(body)
    sci_contract.verified_regular_artifact(root, 'sub/model.cif', expected_sha, expected_size=len(body))
    swap_src = root / 'sub' / '.swap.tmp'
    swap_src.write_bytes(tampered)
    os.utime(swap_src, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    os.replace(swap_src, target)
    with pytest.raises(ValueError, match='changed native publication artifact'):
        sci_contract.verified_regular_artifact(root, 'sub/model.cif', expected_sha, expected_size=len(body))

    real_outside = tmp_path / 'outside.cif'
    real_outside.write_bytes(body)
    target.unlink()
    target.symlink_to(real_outside)
    with pytest.raises(OSError):
        sci_contract.verified_regular_artifact(root, 'sub/model.cif', expected_sha)

    link_dir = root / 'linked'
    link_dir.symlink_to(tmp_path)
    with pytest.raises(OSError):
        sci_contract.verified_regular_artifact(root, 'linked/outside.cif', expected_sha)

    for bad_key in ('../outside.cif', '/etc/passwd', 'sub' + chr(92) + 'model.cif', ''):
        with pytest.raises(ValueError):
            sci_contract.verified_regular_artifact(root, bad_key, expected_sha)


# ---------------------------------------------------------------------------
# C1.15 + C1.16: Protenix Batched Documents, Download, Signature, Cache Hit WAL=0
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c1_15_c1_16_protenix_batched_docs_download_and_zero_write_cache_hit(tmp_path: Path, monkeypatch):
    import paths
    from routers.designs import download_confidence_artifact, get_design
    from services import analysis_registry, analysis_runs, protenix_scientific_consumer as ptx, storage_blobs

    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_ROOT', str(tmp_path))
    monkeypatch.setattr(paths, 'get_data_root', lambda: tmp_path)
    sci_contract.clear_verified_artifact_stamps()
    job, designs, root = _make_multi_protenix_fixture(tmp_path, n=12, offload_blob=True)

    db_path = tmp_path / 'ptx_wal.sqlite'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.exec_driver_sql('PRAGMA journal_mode=WAL')
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as s:
        s.add(job)
        s.add_all(designs)
        await s.commit()

    try:
        hyd_calls = 0
        orig_hyd = storage_blobs.hydrate_if_blob_ref

        def count_hyd(v):
            nonlocal hyd_calls
            if is_blob_ref(v):
                hyd_calls += 1
            return orig_hyd(v)

        monkeypatch.setattr(storage_blobs, 'hydrate_if_blob_ref', count_hyd)
        async with factory() as s:
            rows = list((await s.execute(select(Design).order_by(Design.id))).scalars())
            with _SQLCounter(engine) as sc, _ReadBytesCounter() as cold_rb:
                docs_cold = await sci_contract.scientific_documents(rows, s)
            assert len(docs_cold) == 12
            assert len(sc.stmts) <= 2
            assert hyd_calls == 1

            hyd_calls = 0
            with _SQLCounter(engine) as sc_w, _ReadBytesCounter() as warm_rb:
                docs_warm = await sci_contract.scientific_documents(rows, s)
            assert len(docs_warm) == 12
            assert len(sc_w.stmts) <= 2
            assert hyd_calls == 1
            cif_size = Path(rows[0].pdb_path).stat().st_size
            assert (cold_rb.sha256_bytes - warm_rb.sha256_bytes) >= 12 * cif_size

            with _SQLCounter(engine) as sc_gd:
                resp = await get_design(design_id=rows[0].id, session=s)
            assert resp.scientific_structure_document is not None
            assert sc_gd.job_selects == 1

            pae_path = Path(rows[0].pdb_path).with_name('complex_full_data_sample_0.json')
            assert pae_path.is_file()
            await ptx.verified_native_design(rows[0], s, parse_native=False, verify_only=True)
            orig_derive = ptx.derive_native_identity
            monkeypatch.setattr(
                ptx, 'derive_native_identity',
                lambda *a, **k: (_ for _ in ()).throw(AssertionError('must not parse CIF/PAE')),
            )
            with _ReadBytesCounter() as dl_rb:
                dl = await download_confidence_artifact(design_id=rows[0].id, role='metrics', session=s)
            assert dl.status_code == 200
            met_size = Path(rows[0].json_path).stat().st_size
            assert dl_rb.sha256_bytes < cold_rb.sha256_bytes
            assert dl.body == Path(rows[0].json_path).read_bytes()
            assert len(dl.body) == met_size

            monkeypatch.setattr(ptx, 'derive_native_identity', orig_derive)
            monkeypatch.setattr(storage_blobs, 'hydrate_if_blob_ref', orig_hyd)

            # Inline vs blob-backed hydration parity + changed-owner rejection
            owner_for_inline = await s.get(Job, 'ptx-job')
            blob_ref_saved = owner_for_inline.provenance['core_protein_candidate_publication']
            assert is_blob_ref(blob_ref_saved)
            inline_pub = orig_hyd(blob_ref_saved)
            inline_job = Job(
                id=owner_for_inline.id,
                name=owner_for_inline.name,
                model_id=owner_for_inline.model_id,
                mode=owner_for_inline.mode,
                params=owner_for_inline.params,
                status=owner_for_inline.status,
                output_dir=owner_for_inline.output_dir,
                provenance={**owner_for_inline.provenance, 'core_protein_candidate_publication': inline_pub},
            )
            docs_inline = await ptx.scientific_documents(rows, s, job=inline_job)
            assert docs_inline == docs_cold
            foreign_design = Design(
                id='ptx-foreign',
                job_id='other-job-id',
                name=rows[0].name,
                pdb_path=rows[0].pdb_path,
                json_path=rows[0].json_path,
                confidence_metrics=rows[0].confidence_metrics,
                provenance=rows[0].provenance,
            )
            with pytest.raises(ValueError):
                await ptx.verified_native_design(foreign_design, s)
            defn_cm = analysis_registry.get_analysis_definition(analysis_registry.CHAIN_METRICS_ANALYSIS)
            sig_light = await analysis_registry.build_analysis_input_signature(defn_cm, rows[0], {}, s)
            full_sel = await sci_contract.verified_native_spatial_design(rows[0], s)
            sig_full = await analysis_registry.build_analysis_input_signature(
                defn_cm, rows[0], {}, s, native_selection=full_sel,
            )
            assert sig_light == sig_full

            sig_calls = 0
            orig_sig = analysis_runs.build_analysis_input_signature

            async def count_sig(*args, **kwargs):
                nonlocal sig_calls
                sig_calls += 1
                return await orig_sig(*args, **kwargs)

            monkeypatch.setattr(analysis_runs, 'build_analysis_input_signature', count_sig)
            owner_row = await s.get(Job, 'ptx-job')
            with _SQLCounter(engine) as sc_miss:
                run1, reused1 = await analysis_runs.request_job_analysis(
                    s, owner_row, analysis_registry.JOB_CORRELATION_MATRIX_ANALYSIS,
                )
            assert reused1 is False
            assert sig_calls == 1
            assert sc_miss.commits == 1

            # Cancellation & replay on correct attempt: cancelled run must NOT be reused
            run1.status = 'cancelled'
            await s.commit()
            sig_calls = 0
            with _SQLCounter(engine) as sc_replay:
                run_replay, reused_replay = await analysis_runs.request_job_analysis(
                    s, owner_row, analysis_registry.JOB_CORRELATION_MATRIX_ANALYSIS,
                )
            assert reused_replay is False
            assert run_replay.id != run1.id
            assert run_replay.supersedes_run_id == run1.id
            assert sig_calls == 1
            assert sc_replay.commits == 1

            run_replay.status = 'completed'
            await s.commit()

            wal_path = Path(str(db_path) + '-wal')
            wal_before = wal_path.stat().st_size if wal_path.exists() else 0
            reuse_before = run_replay.reuse_count
            sig_calls = 0
            with _SQLCounter(engine) as sc_hit:
                run2, reused2 = await analysis_runs.request_job_analysis(
                    s, owner_row, analysis_registry.JOB_CORRELATION_MATRIX_ANALYSIS,
                )
            wal_after = wal_path.stat().st_size if wal_path.exists() else 0
            assert reused2 is True and run2.id == run_replay.id
            assert sig_calls == 1
            assert sc_hit.updates == 0
            assert sc_hit.commits == 0
            assert wal_after == wal_before
            assert run2.reuse_count == reuse_before
            assert not s.dirty and not s.new

            # Explicit force_refresh replays onto a new attempt superseding completed run
            run_forced, reused_forced = await analysis_runs.request_job_analysis(
                s, owner_row, analysis_registry.JOB_CORRELATION_MATRIX_ANALYSIS, force_refresh=True,
            )
            assert reused_forced is False
            assert run_forced.id != run_replay.id
            assert run_forced.supersedes_run_id == run_replay.id
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# C1.15: Boltz2 0 .npz reads on structure_only / scientific_documents + Tier-2 blob parity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c1_15_boltz2_zero_npz_reads_and_blob_hydration_parity(tmp_path: Path, monkeypatch):
    import numpy as np
    import paths
    from services import boltz_scientific_consumer as boltz_consumer
    from services import boltz_scientific_persistence as bsp
    from services.result_ingester import ingest_job_results
    from test_boltz_scientific_persistence import job as make_boltz_job, publication as make_boltz_pub, setup as boltz_setup

    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_ROOT', str(tmp_path))
    monkeypatch.setattr(paths, 'get_data_root', lambda: tmp_path)
    sci_contract.clear_verified_artifact_stamps()
    make_boltz_pub(tmp_path, count=6)
    factory, engine = await boltz_setup(tmp_path)
    try:
        async with factory() as s:
            s.add(make_boltz_job(tmp_path))
            await s.commit()
            await ingest_job_results('job', str(tmp_path), s)
            pre_rows = list((await s.execute(select(Design).where(Design.job_id == 'job').order_by(Design.id))).scalars())
            docs_inline = await sci_contract.scientific_documents(pre_rows, s)
            assert len(docs_inline) == 6
            owner = await s.get(Job, 'job')
            offloaded = compact_large_value(
                owner.provenance['core_protein_candidate_publication'],
                threshold_bytes=16,
                data_dir=tmp_path,
            )
            assert is_blob_ref(offloaded)
            owner.provenance = {**owner.provenance, 'core_protein_candidate_publication': offloaded}
            await s.commit()
        sci_contract.clear_verified_artifact_stamps()

        async with factory() as s:
            rows = list((await s.execute(select(Design).where(Design.job_id == 'job').order_by(Design.id))).scalars())
            assert len(rows) == 6

            orig_np_load = np.load
            npz_opened: list[str] = []
            orig_snap = bsp._snapshot

            def guard_snap(root, key):
                if str(key).endswith('.npz'):
                    npz_opened.append(str(key))
                return orig_snap(root, key)

            monkeypatch.setattr(bsp, '_snapshot', guard_snap)
            monkeypatch.setattr(np, 'load', lambda *a, **k: (_ for _ in ()).throw(AssertionError('np.load forbidden')))

            with _SQLCounter(engine) as sc_cold, _ReadBytesCounter() as rb_cold:
                docs = await sci_contract.scientific_documents(rows, s)
            assert len(docs) == 6
            assert docs == docs_inline
            assert len(sc_cold.stmts) <= 2
            assert npz_opened == []

            with _SQLCounter(engine) as sc_warm, _ReadBytesCounter() as rb_warm:
                docs2 = await sci_contract.scientific_documents(rows, s)
            assert len(docs2) == 6
            assert npz_opened == []
            assert rb_warm.sha256_bytes < rb_cold.sha256_bytes

            sel = await boltz_consumer.verified_native_design(rows[0], s, structure_only=True)
            assert sel['snapshots']['structure']
            assert npz_opened == []
            assert not s.dirty

            monkeypatch.setattr(np, 'load', orig_np_load)
            monkeypatch.setattr(bsp, '_snapshot', orig_snap)
            full = await boltz_consumer.verified_boltz_design(rows[0], s)
            assert full['design_id'] == rows[0].id
            assert not s.dirty
            owner_after = await s.get(Job, 'job')
            assert is_blob_ref(owner_after.provenance['core_protein_candidate_publication'])
            foreign = Design(
                id='boltz-foreign', job_id='wrong-job', name=rows[0].name,
                pdb_path=rows[0].pdb_path, json_path=rows[0].json_path,
                confidence_metrics=rows[0].confidence_metrics, provenance=rows[0].provenance,
            )
            with pytest.raises(ValueError):
                await boltz_consumer.verified_native_design(foreign, s, structure_only=True)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# C1.15: CM Registered Image & Checkpoint Caches + Symlink/Tamper Rejection
# ---------------------------------------------------------------------------


def test_c1_15_cm_and_frustratometer_digest_caches_and_faults(tmp_path: Path, monkeypatch):
    from scripts.lib import shared_runtime_images as sri
    from services.conformational_mapping import frustratometer_adapter as fa, submission as cm_sub

    cm_sub.clear_verified_asset_digest_cache()
    sri.clear_verified_image_stamps()

    img_store = tmp_path / '.image-store'
    sif_body = b'SIF_IMAGE_BYTES' * 16384
    sif_sha = hashlib.sha256(sif_body).hexdigest()
    obj_dir = img_store / 'objects' / 'sha256' / sif_sha
    obj_dir.mkdir(parents=True)
    obj_file = obj_dir / 'runtime.sif'
    obj_file.write_bytes(sif_body)
    obj_file.chmod(0o400)
    obj_dir.chmod(0o500)
    state = {
        'schema_version': 1,
        'generation': 1,
        'current': {'production': 'r1'},
        'leases': {},
        'releases': {
            'r1': {
                'schema_version': 1,
                'lane': 'production',
                'created_ns': 1,
                'images': {
                    'BMS_PROTENIX_CONTAINER_PATH': {'sha256': sif_sha, 'path': str(obj_file)},
                    'BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF': {'sha256': sif_sha, 'path': str(obj_file)},
                },
            },
        },
    }
    (img_store / 'references').mkdir(parents=True, exist_ok=True)
    (img_store / 'references' / 'state.json').write_text(json.dumps(state))
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(img_store))
    monkeypatch.delenv('BMS_PROTENIX_CONTAINER_PATH', raising=False)
    monkeypatch.delenv('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF', raising=False)
    monkeypatch.delenv('BMS_SELECTED_IMAGE_PYTORCH_FRUSTRATOMETER_SIF', raising=False)

    try:
        assert cm_sub._registered_image_digest('BMS_PROTENIX_CONTAINER_PATH') == sif_sha
        with _ReadBytesCounter() as cm_warm:
            assert cm_sub._registered_image_digest('BMS_PROTENIX_CONTAINER_PATH') == sif_sha
        assert cm_warm.sha256_bytes < 4096

        with _ReadBytesCounter() as fr_warm:
            assert fa._resolve_managed_frustratometer_digest(tmp_path) == sif_sha
        assert fr_warm.sha256_bytes < 4096

        ckpt = tmp_path / 'model.ckpt'
        ckpt_body = b'CHECKPOINT_WEIGHTS' * 4096
        ckpt.write_bytes(ckpt_body)
        d1, sz1 = cm_sub._hash_regular_file_with_size(ckpt)
        assert d1 == hashlib.sha256(ckpt_body).hexdigest() and sz1 == len(ckpt_body)
        with _ReadBytesCounter() as ck_warm:
            d2, sz2 = cm_sub._hash_regular_file_with_size(ckpt)
        assert d2 == d1 and sz2 == sz1 and ck_warm.sha256_bytes == 0

        orig_st = ckpt.stat()
        time.sleep(0.015)
        ckpt_new = b'NEW_WEIGHTS_BYTES!' * 4096
        assert len(ckpt_new) == len(ckpt_body)
        ckpt.write_bytes(ckpt_new)
        os.utime(ckpt, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
        d3, _ = cm_sub._hash_regular_file_with_size(ckpt)
        assert d3 == hashlib.sha256(ckpt_new).hexdigest() and d3 != d1

        sym = tmp_path / 'sym.ckpt'
        sym.symlink_to(ckpt)
        with pytest.raises(OSError):
            cm_sub._hash_regular_file_with_size(sym)
    finally:
        obj_dir.chmod(0o700)
        obj_file.chmod(0o600)


# ---------------------------------------------------------------------------
# C1.15 + C1.16: ESMFold2 Single-Pass Ingest/Replay, Batched Metrics, Scope SQL, FASTA
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c1_15_c1_16_esmfold2_single_pass_batched_metrics_scope_and_fasta(tmp_path: Path, monkeypatch):
    import paths
    from routers import designs as designs_router
    from services import analysis_registry, esmfold2_scientific_consumer as ef2
    from services.metric_extractors import registry as extractor_registry
    from services.result_ingester import ingest_job_results

    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_ROOT', str(tmp_path))
    monkeypatch.setattr(paths, 'get_data_root', lambda: tmp_path)
    es_dir = tmp_path / 'es'
    es_res = es_dir / 'final/esmfold2/esmfold2_results'
    es_res.mkdir(parents=True)
    pdb_txt = 'ATOM      1  CA  ALA A   1       1.000   2.000   3.000  1.00 85.00           C' + chr(10) + 'END' + chr(10)
    samples_m = []
    for i in range(15):
        sid = f's{i:02d}'
        (es_res / f'{sid}.pdb').write_text(pdb_txt)
        m_obj = {
            'sample_id': sid,
            'pdb': f'{sid}.pdb',
            'plddt_mean': 0.85,
            'ptm': 0.8,
            'iptm': 0.0,
            'scalar_dialect': ef2.CF_EF2_DIALECT_DICT,
        }
        (es_res / f'{sid}.metrics.json').write_text(json.dumps(m_obj))
        samples_m.append({'sample_id': sid, 'pdb': f'{sid}.pdb', 'metrics': f'{sid}.metrics.json'})
    (es_res / 'manifest.json').write_text(
        json.dumps({'schema_version': 2, 'workflow': 'esmfold2', 'sample_count': 15, 'samples': samples_m})
    )
    disk_bytes = sum(p.stat().st_size for p in es_res.rglob('*') if p.is_file())

    es_db = tmp_path / 'es.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{es_db}')
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as s:
        s.add(Job(
            id='es-job', name='es', model_id='esmfold2', mode='predict',
            params={'num_diffusion_samples': 15}, status='completed',
            output_dir=str(es_dir), provenance={'core_protein_scientific_contract': 1},
        ))
        await s.commit()

    try:
        hashed = 0
        orig_art = result_contract._artifact

        def count_art(root, raw, candidate_id=None):
            nonlocal hashed
            a, raw_bytes = orig_art(root, raw, candidate_id)
            hashed += len(raw_bytes)
            return a, raw_bytes

        rglobs = 0
        orig_rglob = Path.rglob

        def count_rglob(self, pattern, *a, **k):
            nonlocal rglobs
            if str(es_res) in str(self):
                rglobs += 1
            return orig_rglob(self, pattern, *a, **k)

        extract_calls = 0
        orig_extract = extractor_registry.extract_design_metrics

        def count_extract(*a, **k):
            nonlocal extract_calls
            extract_calls += 1
            return orig_extract(*a, **k)

        monkeypatch.setattr(result_contract, '_artifact', count_art)
        monkeypatch.setattr(Path, 'rglob', count_rglob)
        monkeypatch.setattr(extractor_registry, 'extract_design_metrics', count_extract)

        async with factory() as s:
            with _SQLCounter(engine) as sc1:
                created = await ingest_job_results('es-job', str(es_dir), s)
            assert created == 15
            assert hashed == disk_bytes
            assert rglobs == 1
            assert extract_calls == 15
            assert sc1.inserts <= 5

        hashed = 0
        rglobs = 0
        async with factory() as s:
            created2 = await ingest_job_results('es-job', str(es_dir), s)
            assert created2 == 0
            assert hashed == disk_bytes
            assert rglobs == 1

        monkeypatch.setattr(result_contract, '_artifact', orig_art)
        monkeypatch.setattr(Path, 'rglob', orig_rglob)
        monkeypatch.setattr(extractor_registry, 'extract_design_metrics', orig_extract)

        async with factory() as s:
            pre_rows = list((await s.execute(select(Design).where(Design.job_id == 'es-job').order_by(Design.id))).scalars())
            docs_inline = await sci_contract.scientific_documents(pre_rows, s)
            _li, cohorts_inline, sources_inline = await analysis_registry.correlation_scientific_scope(pre_rows, s)
            owner = await s.get(Job, 'es-job')
            off = compact_large_value(
                owner.provenance['core_protein_candidate_publication'],
                threshold_bytes=16,
                data_dir=tmp_path,
            )
            assert is_blob_ref(off)
            owner.provenance = {**owner.provenance, 'core_protein_candidate_publication': off}
            await s.commit()

        async with factory() as s:
            rows = list((await s.execute(select(Design).where(Design.job_id == 'es-job').order_by(Design.id))).scalars())
            docs_blob = await sci_contract.scientific_documents(rows, s)
            assert docs_blob == docs_inline
            with _SQLCounter(engine) as sc_scope:
                _leg, cohorts, sources = await analysis_registry.correlation_scientific_scope(rows, s)
            strip_prov = lambda items: [{k: v for k, v in x.items() if k != 'owner_provenance_sha256'} for x in items]
            assert len(sources) == 15 and cohorts == cohorts_inline and strip_prov(sources) == strip_prov(sources_inline)
            assert len(sc_scope.stmts) == 1

            for d in rows:
                d.review_profile_id = 'ppiflow_maturation_v1'
                d.review_artifact_manifest = {'roles': {'has_binder': True}}
                d.binder_sequence = 'ACDEFGHIKLMNPQRSTVWY'
                d.detected_antibody_chains = None
            await s.commit()

            pdb_parses = 0
            orig_pdb = designs_router.extract_sequence_from_pdb

            def count_pdb(p):
                nonlocal pdb_parses
                pdb_parses += 1
                return orig_pdb(p)

            monkeypatch.setattr(designs_router, 'extract_sequence_from_pdb', count_pdb)
            resp = await designs_router.export_fasta(job_id='es-job', mode='binder', session=s)
            assert resp.status_code == 200
            assert pdb_parses == 0
            assert resp.body.decode().count('>s') == 15
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# C1.16: Settled Binder-Round Autorun + Terminal Nanopore read_job
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c1_16_settled_binder_round_autorun_and_terminal_read_job(tmp_path: Path, monkeypatch):
    from services import analysis_autorun, analysis_registry, analysis_runs, job_readback

    auto_db = tmp_path / 'auto.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{auto_db}')
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    out_dir = tmp_path / 'ont_out'
    out_dir.mkdir()
    async with factory() as s:
        br_job = Job(
            id='br-pred-1',
            name='br-pred',
            model_id='protenix',
            mode='complex',
            status='completed',
            output_dir=None,
            params={},
            provenance={'binder_round_step': {'schema_version': 1, 'stage': 'prediction', 'root_job_id': 'root-1', 'step_id': 's1'}},
        )
        s.add(br_job)
        br_design = Design(id='br-d1', job_id='br-pred-1', name='d1', pdb_path=str(tmp_path / 'a.pdb'))
        s.add(br_design)
        for atype in (analysis_registry.JOB_METRIC_SUMMARY_ANALYSIS, analysis_registry.JOB_CORRELATION_MATRIX_ANALYSIS):
            defn, norm = analysis_runs.normalize_analysis_params(atype, None)
            s.add(AnalysisRun(
                id=f'run-{atype}',
                subject_kind='job',
                subject_id='br-pred-1',
                analysis_type=atype,
                code_version=defn.version,
                params_hash=analysis_runs.stable_json_hash(norm),
                input_signature='sig',
                cache_key=f'k-{atype}',
                status='completed',
            ))
        for atype in set(analysis_autorun._viewer_minimum_analysis_types(br_job, br_design)):
            defn, norm = analysis_runs.normalize_analysis_params(atype, None)
            s.add(AnalysisRun(
                id=f'drun-{atype}',
                subject_kind='design',
                subject_id='br-d1',
                analysis_type=atype,
                code_version=defn.version,
                params_hash=analysis_runs.stable_json_hash(norm),
                input_signature='sig',
                cache_key=f'dk-{atype}',
                status='completed',
            ))
        ont_job = Job(
            id='ont-term-1',
            name='ont',
            model_id='nanopore',
            mode='ont_fastq_qc',
            status='completed',
            output_dir=str(out_dir),
            params={'fastq_path': '/data/a.fastq', 'reference_fasta': '/data/ref.fa', 'run_assembly': True},
            completed_stages=['fastq_align', 'fastq_qc'],
            stage_outputs={'fastq_align': ['aln/aligned.bam'], 'fastq_qc': ['qc/report.json']},
        )
        s.add(ont_job)
        s.add(Design(id='ont-d1', job_id='ont-term-1', name='d1', pdb_path=str(out_dir / 'a.pdb')))
        await s.commit()

    try:
        req_job_calls = 0
        orig_req_job = analysis_autorun.request_job_analysis

        async def count_req_job(*a, **k):
            nonlocal req_job_calls
            req_job_calls += 1
            return await orig_req_job(*a, **k)

        monkeypatch.setattr(analysis_autorun, 'request_job_analysis', count_req_job)
        monkeypatch.setattr(
            analysis_autorun, 'request_design_analysis',
            lambda *a, **k: (_ for _ in ()).throw(AssertionError('should not be called when settled')),
        )

        monkeypatch.setattr(analysis_autorun, 'async_session', factory)
        with _SQLCounter(engine) as sc_auto:
            res = await analysis_autorun.ensure_viewer_minimum_analyses_for_job('br-pred-1')
        assert req_job_calls == 0
        assert sc_auto.updates == 0 and sc_auto.commits == 0
        assert res['queued'] == 0

        exists_calls = 0
        orig_exists = Path.exists

        def count_exists(self, *a, **k):
            nonlocal exists_calls
            if str(out_dir) in str(self):
                exists_calls += 1
            return orig_exists(self, *a, **k)

        rc_calls = 0
        orig_rc = job_readback._review_candidate_count

        def count_rc(j):
            nonlocal rc_calls
            rc_calls += 1
            return orig_rc(j)

        monkeypatch.setattr(Path, 'exists', count_exists)
        monkeypatch.setattr(job_readback, '_review_candidate_count', count_rc)
        async with factory() as s:
            resp = await job_readback.read_job(s, 'ont-term-1')
        assert resp is not None and resp.design_count == 1
        assert exists_calls == 0
        assert rc_calls == 0
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# C1.15 + C1.16: Global Experiments _run_group_document (3 SQL) & retained_native_artifact (4 SQL, 1 blob)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c1_15_c1_16_run_group_3_sql_and_retained_native_artifact_single_open(tmp_path: Path, monkeypatch):
    import experiment_database as edb
    import experiment_migrations as em
    from experiment_models import ExperimentRunGroup
    from routers._projects_domain_ops import _run_group_document
    from services.family_msa import publication as fm_pub
    from services.global_experiments import receipts as ge_receipts
    from services.global_experiments import result_surfaces

    exp_db = tmp_path / 'exp.db'
    em.run_all(exp_db, verify_data=False)
    now = '2026-12-12T00:00:00Z'

    c_sync = sqlite3.connect(str(exp_db))
    c_sync.execute('PRAGMA foreign_keys = OFF')
    for rid_res, ws_res, kind_res, owner_res in (
        ('ws-1', None, 'workspace', None),
        ('owner-1', 'ws-1', 'result_owner', 'ws-1'),
        ('owner-other', 'ws-1', 'result_owner', 'ws-1'),
    ):
        c_sync.execute(
            'INSERT INTO resources (id, workspace_id, kind, lifecycle_owner_id, created_at) VALUES (?, ?, ?, ?, ?)',
            (rid_res, ws_res, kind_res, owner_res, now),
        )
    c_sync.execute(
        'INSERT INTO run_groups (resource_id, workspace_id, launch_idempotency_key, request_sha256, state, generation, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        ('rg-1', 'ws-1', 'k1', '0' * 64, 'completed', 1, now, now),
    )
    for r in range(20):
        rid = f'run-{r:02d}'
        c_sync.execute(
            'INSERT INTO workflow_runs (resource_id, workspace_id, run_group_id, preparation_id, node_id, requiredness, state, generation, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (rid, 'ws-1', 'rg-1', 'prep-1', f'n-{r}', 'required', 'completed', 1, now),
        )
        for a, st in ((1, 'cancelled'), (2, 'completed')):
            aid = f'att-{r:02d}-{a}'
            c_sync.execute(
                'INSERT INTO run_attempts (resource_id, workspace_id, workflow_run_id, preparation_id, attempt_number, scheduler_job_id, state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (aid, 'ws-1', rid, 'prep-1', a, f'job-{r}-{a}', st, now),
            )

    blob_dir = tmp_path / 'blobs'
    blob_dir.mkdir()
    monkeypatch.setenv('BMS_EXPERIMENT_ARTIFACT_ROOT', str(blob_dir))
    entries = []
    for k in range(30):
        body = f'retained-artifact-{k:02d}'.encode() * 64
        sha = hashlib.sha256(body).hexdigest()
        bp = blob_dir / f'{sha}.bin'
        bp.write_bytes(body)
        art_id = f'art-{k:02d}'
        logical = f'candidates/c{k:02d}.cif'
        entries.append({
            'resource_id': art_id,
            'sha256': sha,
            'logical_path': logical,
            'media_type': 'chemical/x-mmcif',
        })
        c_sync.execute(
            'INSERT INTO resources (id, workspace_id, kind, lifecycle_owner_id, created_at) VALUES (?, ?, ?, ?, ?)',
            (art_id, 'ws-1', 'artifact', 'owner-1', now),
        )
        c_sync.execute(
            'INSERT OR IGNORE INTO artifact_blobs (sha256, size_bytes, media_type, storage_key, state, created_at) VALUES (?, ?, ?, ?, ?, ?)',
            (sha, len(body), 'chemical/x-mmcif', f'{sha}.bin', 'present', now),
        )
        c_sync.execute(
            'INSERT INTO artifacts (resource_id, blob_sha256, logical_role, logical_key, schema_name, schema_version, provenance_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (art_id, sha, 'native_result', logical, 'bms.native-result.artifact', '1', '{}', now),
        )
    ack = {
        'schema': 'bms.global.external-entity-receipt.v1',
        'content_digest': 'a' * 64,
        'reopen_uri': '/designs/job-z',
        'entity_kind': 'native_binder_job_result',
        'entity_id': 'job-z',
        'metadata': {'retained_owner_id': 'owner-1', 'retained_artifacts': entries},
    }
    c_sync.execute(
        'INSERT INTO external_entity_receipts (id, workspace_id, resource_id, store_id, entity_kind, entity_id, generation_or_revision, content_digest, availability, verification_authority, acknowledgement_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        ('rcpt-1', 'ws-1', 'rcpt-1', 'core', 'native_binder_job_result', 'job-z', '1', 'a' * 64, 'available', 'bms.native-binder.v1', json.dumps(ack), now),
    )
    c_sync.commit()
    c_sync.close()

    exp_eng = edb.create_experiment_engine(f'sqlite+aiosqlite:///{exp_db}')
    exp_fac = edb.create_experiment_session_factory(exp_eng)
    try:
        async with exp_fac() as s:
            grp = await s.get(ExperimentRunGroup, 'rg-1')
            with _SQLCounter(exp_eng) as sc_rg:
                doc = await _run_group_document(s, grp)
            assert len(doc['runs']) == 20
            assert len(sc_rg.stmts) == 3
            assert [a['state'] for a in doc['runs'][0]['attempts']] == ['cancelled', 'completed']
            assert [a['attempt_number'] for a in doc['runs'][0]['attempts']] == [1, 2]

            monkeypatch.setattr(result_surfaces, '_validate_persisted_authority', lambda r, a: None)
            blob_opens = 0
            orig_retained_path = fm_pub.retained_path

            async def count_retained_path(sess, art):
                nonlocal blob_opens
                blob_opens += 1
                return await orig_retained_path(sess, art)

            monkeypatch.setattr(fm_pub, 'retained_path', count_retained_path)
            with _SQLCounter(exp_eng) as sc_art:
                found = await ge_receipts.retained_native_artifact(
                    s, workspace_id='ws-1', receipt_id='rcpt-1', artifact_id='art-17',
                )
            assert found is not None
            _ack, entry, path = found
            assert entry['resource_id'] == 'art-17' and Path(path).is_file()
            assert blob_opens == 1
            assert len(sc_art.stmts) == 4

            missing = await ge_receipts.retained_native_artifact(
                s, workspace_id='ws-1', receipt_id='rcpt-1', artifact_id='art-missing',
            )
            assert missing is None

            with pytest.raises(fm_pub.CustodyError):
                await ge_receipts.retained_native_artifact(
                    s, workspace_id='ws-wrong', receipt_id='rcpt-1', artifact_id='art-17',
                )

            from sqlalchemy import text as sql_text
            await s.execute(
                sql_text("UPDATE resources SET lifecycle_owner_id = 'owner-other' WHERE id = 'art-16'")
            )
            await s.commit()
            with pytest.raises(fm_pub.CustodyError):
                await ge_receipts.retained_native_artifact(
                    s, workspace_id='ws-1', receipt_id='rcpt-1', artifact_id='art-16',
                )

            Path(path).write_bytes(b'corrupted!')
            with pytest.raises(fm_pub.CustodyError):
                await ge_receipts.retained_native_artifact(
                    s, workspace_id='ws-1', receipt_id='rcpt-1', artifact_id='art-17',
                )
    finally:
        await exp_eng.dispose()


# ---------------------------------------------------------------------------
# C1.15: OpenDDE Batched Documents + Inline/Blob Hydration Parity + Changed Owner
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c1_15_opendde_batched_docs_hydration_parity_and_changed_owner(tmp_path: Path, monkeypatch):
    import paths
    from scripts import prepare_opendde_msa
    from services import opendde_scientific_consumer as odd, result_ingester, storage_blobs
    from test_opendde_structure_prediction import _mixed_all_atom_outputs, _valid_v2_manifest

    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('BMS_DATA_ROOT', str(tmp_path))
    monkeypatch.setattr(paths, 'get_data_root', lambda: tmp_path)
    sci_contract.clear_verified_artifact_stamps()

    job_dir = tmp_path / 'odd_job'
    raw_preds = tmp_path / 'odd_work' / 'predictions'
    cif_bytes, full_bytes, summary_bytes = _mixed_all_atom_outputs()
    for i in range(6):
        cp = raw_preds / 'complex' / 'seed_101' / 'predictions' / f'complex_sample_{i}.cif'
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_bytes(cif_bytes)
        names = prepare_opendde_msa.opendde_confidence_names(cp.name)
        cp.with_name(names['metrics']).write_bytes(summary_bytes)
        cp.with_name(names['pae']).write_bytes(full_bytes)
    rc = prepare_opendde_msa.main([
        '--write-publication',
        '--predictions-root', str(raw_preds),
        '--producer-sample', 'complex',
        '--publication-dir', str(job_dir / 'run' / 'opendde' / 'producer'),
        '--published-structure-root', 'pdb_files/predictions',
        '--structure-publication-dir', str(job_dir / 'pdb_files' / 'predictions'),
        '--output', str(tmp_path / 'odd_work' / 'producer_candidates.json'),
    ])
    assert rc == 0
    mdir = job_dir / 'run' / 'opendde_complex'
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / 'opendde_run_manifest.json').write_text(
        json.dumps(_valid_v2_manifest('opendde_v2_co'), indent=2), encoding='utf-8'
    )

    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "odd.db"}')
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with factory() as s:
            job = Job(
                id='odd-job-1',
                name='odd_perf',
                model_id='opendde',
                mode='complex',
                status='completed',
                params={'pred_method': 'opendde', 'opendde_checkpoint': 'opendde_v2_co'},
                output_dir=str(job_dir),
                provenance={
                    'core_protein_scientific_contract': 1,
                    'core_protein_requested_params': {'opendde_checkpoint': 'opendde_v2_co'},
                },
            )
            s.add(job)
            await s.commit()
            count = await result_ingester.ingest_job_results(job.id, str(job_dir), s)
            assert count == 6

            rows_pre = list((await s.execute(select(Design).where(Design.job_id == job.id).order_by(Design.id))).scalars())
            docs_inline = await sci_contract.scientific_documents(rows_pre, s)
            assert len(docs_inline) == 6

            owner = await s.get(Job, job.id)
            off = compact_large_value(
                owner.provenance['core_protein_candidate_publication'],
                threshold_bytes=16,
                data_dir=tmp_path,
            )
            assert is_blob_ref(off)
            owner.provenance = {**owner.provenance, 'core_protein_candidate_publication': off}
            await s.commit()

        sci_contract.clear_verified_artifact_stamps()
        hyd_calls = 0
        orig_hyd = storage_blobs.hydrate_if_blob_ref

        def count_hyd(v):
            nonlocal hyd_calls
            if is_blob_ref(v):
                hyd_calls += 1
            return orig_hyd(v)

        monkeypatch.setattr(storage_blobs, 'hydrate_if_blob_ref', count_hyd)
        async with factory() as s:
            rows = list((await s.execute(select(Design).where(Design.job_id == 'odd-job-1').order_by(Design.id))).scalars())
            with _SQLCounter(engine) as sc_c, _ReadBytesCounter() as rb_c:
                docs_blob = await sci_contract.scientific_documents(rows, s)
            assert docs_blob == docs_inline
            assert len(sc_c.stmts) <= 2
            assert hyd_calls == 1

            hyd_calls = 0
            with _SQLCounter(engine) as sc_w, _ReadBytesCounter() as rb_w:
                docs_warm = await sci_contract.scientific_documents(rows, s)
            assert docs_warm == docs_inline
            assert len(sc_w.stmts) <= 2
            assert hyd_calls == 1
            assert rb_w.sha256_bytes < rb_c.sha256_bytes

            foreign = Design(
                id='odd-foreign', job_id='wrong-job', name=rows[0].name,
                pdb_path=rows[0].pdb_path, json_path=rows[0].json_path,
                confidence_metrics=rows[0].confidence_metrics, provenance=rows[0].provenance,
            )
            with pytest.raises(ValueError):
                await odd.verified_native_design(foreign, s)
    finally:
        await engine.dispose()
