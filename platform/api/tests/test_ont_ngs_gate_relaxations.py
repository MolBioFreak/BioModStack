'''Behavioral contract tests for Wave 2 Lane 2A relaxations (G1-G12), hot-path caching, and ont_runs router split.'''
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from routers import ngs_workflows, ont_instrument, ont_raw_signal_routes, ont_runs
from services import (
    ngs_molbio_capabilities,
    ont_ngs_contract,
    ont_ngs_reconciliation,
    ont_ngs_results,
    ont_submission,
    sequence_qc_manifest,
)


def test_g1_custom_barcode_kits_and_both_ends_policy() -> None:
    assert ont_ngs_contract.is_valid_barcode_kit('SQK-NBD114-96')
    assert ont_ngs_contract.is_valid_barcode_kit('CUSTOM-KIT-2026.1')
    assert not ont_ngs_contract.is_valid_barcode_kit('../bad')
    assert not ont_ngs_contract.is_valid_barcode_kit('SQK;rm')

    native = ont_ngs_contract.normalize_ont_launch_params(
        'ont_basecall_dna',
        {'barcode_kit': 'SQK-NBD114-96', 'barcode_both_ends': True},
    )
    assert native['barcode_kit'] == 'SQK-NBD114-96'
    assert native['barcode_both_ends'] is True

    rapid = ont_ngs_contract.normalize_ont_launch_params(
        'ont_basecall_dna',
        {'barcode_kit': 'SQK-RBK114-96', 'barcode_both_ends': True},
    )
    assert rapid['barcode_kit'] == 'SQK-RBK114-96'
    assert 'barcode_both_ends' not in rapid


def test_g2_custom_medaka_basecaller_model_in_wf_clone() -> None:
    normalized = ont_ngs_contract.normalize_ont_launch_params(
        'wf_clone_validation',
        {'wf_clone_basecaller_model': 'r1041_e82_400bps_sup_v5.2.0'},
    )
    assert normalized['wf_clone_basecaller_model'] == 'r1041_e82_400bps_sup_v5.2.0'
    with pytest.raises(ValueError, match='wf_clone_basecaller_model'):
        ont_ngs_contract.normalize_ont_launch_params(
            'wf_clone_validation',
            {'wf_clone_basecaller_model': '../evil'},
        )


def test_g3_explicit_dorado_model_and_cached_resume_lock_preservation() -> None:
    explicit = ont_ngs_contract.normalize_ont_launch_params(
        'ont_basecall_dna',
        {'dorado_model': 'dna_r10.4.1_e8.2_400bps_sup@v5.0.0'},
    )
    assert explicit['dorado_model'] == 'dna_r10.4.1_e8.2_400bps_sup@v5.0.0'
    assert explicit['dorado_resolved_model_id'] == 'dna_r10.4.1_e8.2_400bps_sup@v5.0.0'
    assert explicit['dorado_quality_mode'] == 'sup'

    resumed = ont_ngs_contract.normalize_ont_launch_params(
        'ont_basecall_dna',
        {
            'resume_job_id': 'retained-job',
            'dorado_quality_mode': 'hac',
            'dorado_model': 'legacy-model-v1',
            'dorado_resolved_model_id': 'legacy-model-v1',
            'dorado_lock_sha256': 'a' * 64,
        },
    )
    assert resumed['dorado_model'] == 'legacy-model-v1'
    assert resumed['dorado_resolved_model_id'] == 'legacy-model-v1'
    assert resumed['dorado_lock_sha256'] == 'a' * 64


def test_g4_multicontig_and_iupac_rna_fasta_identity(tmp_path: Path) -> None:
    single = tmp_path / 'single.fasta'
    single.write_text('''>plasmid1
acgtACGT
''', encoding='utf-8')
    digest, length = ont_ngs_contract.normalized_fasta_sequence_identity(single)
    assert length == 8
    assert digest == hashlib.sha256(b'ACGTACGT').hexdigest()

    multi = tmp_path / 'multi_iupac.fasta'
    multi.write_text('''>contig_a
ACGTURYSWKMBDHVN
>contig_b
UGCA
''', encoding='utf-8')
    multi_digest, multi_len = ont_ngs_contract.normalized_fasta_sequence_identity(multi)
    assert multi_len == 20
    assert len(multi_digest) == 64

    invalid = tmp_path / 'bad.fasta'
    invalid.write_text('''>bad
ACGTZ
''', encoding='utf-8')
    with pytest.raises(ValueError):
        ont_ngs_contract.normalized_fasta_sequence_identity(invalid)


def test_g5_confined_internal_symlink_allowed_and_escape_rejected(monkeypatch, tmp_path: Path) -> None:
    allowed = tmp_path / 'inputs'
    outside = tmp_path / 'outside'
    allowed.mkdir()
    outside.mkdir()
    real_file = allowed / 'reads.fastq'
    real_file.write_text('''@r1
ACGT
+
IIII
''', encoding='utf-8')
    internal_link = allowed / 'alias.fastq'
    internal_link.symlink_to(real_file)

    secret = outside / 'secret.fastq'
    secret.write_text('''@s1
ACGT
+
IIII
''', encoding='utf-8')
    escape_link = allowed / 'escape.fastq'
    escape_link.symlink_to(secret)

    monkeypatch.setattr(ont_submission, 'get_allowed_roots', lambda: {'inputs': allowed})
    monkeypatch.setattr(ont_submission, 'resolve_allowed_path', lambda raw: Path(raw))
    confined = ont_submission.confine_submitted_path(str(internal_link), 'fastq_path', directory=False)
    assert confined == str(real_file.resolve())
    with pytest.raises(ValueError):
        ont_submission.confine_submitted_path(str(escape_link), 'fastq_path', directory=False)


def test_g6_missing_resource_receipt_degrades_without_crashing_results(caplog) -> None:
    job = SimpleNamespace(id='job-no-receipt', params={}, provenance={}, assigned_gpu=None)
    with caplog.at_level(logging.WARNING):
        receipts = ont_ngs_results._validated_resource_receipts(job)
    assert receipts == []
    resources = ont_ngs_results._execution_resources(job, {'resource_evidence_status': 'corrupted'})
    assert resources['evidence_status'] == 'unavailable'


def test_g7_reconciliation_degrades_gracefully_when_backup_pruned(monkeypatch, tmp_path: Path, caplog) -> None:
    from tests.test_ont_ngs_reconciliation import PACKAGE_KEYS, _saved

    results_root = tmp_path / 'results'
    results_root.mkdir()
    monkeypatch.setenv('BMS_RESULTS_DIR', str(results_root))

    job, receipt, _preimage = _saved()
    package = {key: receipt[key] for key in PACKAGE_KEYS}
    with caplog.at_level(logging.WARNING):
        ont_ngs_reconciliation.validate_persisted_reconciliation_receipt(
            receipt, job=job, expected_package=package
        )
    assert any('pruned/absent' in rec.message or 'without backup preimage' in rec.message for rec in caplog.records)


def test_g8_consensus_method_and_self_consistent_profile_pass_eligibility(tmp_path: Path) -> None:
    values = {'automatic_pass_eligible': True, 'min_identity': 99.0}
    digest = hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    profile = {
        'calibration_status': 'calibrated',
        'public_accuracy_validated': True,
        'values': values,
        'sha256': digest,
    }
    assert sequence_qc_manifest._profile_is_canonically_pass_eligible(profile) is True

    tampered = dict(profile, sha256='0' * 64)
    assert sequence_qc_manifest._profile_is_canonically_pass_eligible(tampered) is False

    manifest_path = tmp_path / 'artifact_manifest.json'
    manifest_path.write_text(
        json.dumps({
            'artifact_schema_version': sequence_qc_manifest.MANIFEST_SCHEMA_VERSION,
            'workflow_id': 'ont_plasmid_qc',
            'job_id': 'job-test-1',
            'input_mode': 'fastq',
            'analysis_status': 'completed',
            'artifacts': [],
            'consensus': {'method': 'medaka_v2', 'fallback': True},
        }),
        encoding='utf-8',
    )
    loaded = sequence_qc_manifest.load_sequence_qc_manifest(manifest_path, expected_workflow_id='ont_plasmid_qc')
    assert loaded['consensus']['method'] == 'medaka_v2'
    assert loaded['consensus']['fallback'] is True

    bad_manifest = tmp_path / 'bad_manifest.json'
    bad_manifest.write_text(
        json.dumps({
            'artifact_schema_version': sequence_qc_manifest.MANIFEST_SCHEMA_VERSION,
            'workflow_id': 'ont_plasmid_qc',
            'job_id': 'job-test-1',
            'input_mode': 'fastq',
            'analysis_status': 'completed',
            'artifacts': [],
            'consensus': {'method': '../evil'},
        }),
        encoding='utf-8',
    )
    with pytest.raises(sequence_qc_manifest.SequenceQcManifestError):
        sequence_qc_manifest.load_sequence_qc_manifest(bad_manifest, expected_workflow_id='ont_plasmid_qc')


def test_g9_barcoding_with_qc_and_modkit_allowed_while_rna_duplex_still_rejected() -> None:
    normalized = ont_ngs_contract.normalize_ont_launch_params(
        'ont_plasmid_qc',
        {'barcode_kit': 'SQK-RBK114-96', 'run_fastq_qc': True, 'run_modkit': True},
    )
    assert normalized['barcode_kit'] == 'SQK-RBK114-96'
    assert normalized['run_fastq_qc'] is True
    assert normalized['run_modkit'] is True

    with pytest.raises(ValueError, match='RNA duplex'):
        ont_ngs_contract.normalize_ont_launch_params(
            'ont_basecall_rna',
            {'dorado_basecall_mode': 'duplex', 'duplex_pairs': '/tmp/pairs.tsv'},
        )


@pytest.mark.asyncio
async def test_g10_run_multimer_qc_ignored_and_managed_reference_path_allowed(monkeypatch, tmp_path: Path) -> None:
    ref_root = tmp_path / 'managed_refs'
    ref_root.mkdir()
    ref_fasta = ref_root / 'egfp.fasta'
    ref_fasta.write_text('''>eGFP
ACGTACGT
''', encoding='utf-8')
    reads = tmp_path / 'reads.fastq'
    reads.write_text('''@r1
ACGT
+
IIII
''', encoding='utf-8')
    outside_ref = tmp_path / 'outside.fasta'
    outside_ref.write_text('''>out
ACGT
''', encoding='utf-8')

    monkeypatch.setattr(ont_runs, 'get_molbio_ngs_reference_root', lambda: ref_root)
    monkeypatch.setattr(ont_runs, '_confine_submitted_path', lambda value, _label, **_kwargs: str(Path(value).resolve()))

    job, _req, _wf, _mode = await ngs_workflows._prepare_ont_ngs_workflow(
        'ont_plasmid_qc',
        ont_runs.OntNgsSubmitRequest(
            name='managed-direct',
            params={'fastq_path': str(reads), 'reference_fasta': str(ref_fasta), 'run_multimer_qc': True},
        ),
        session=SimpleNamespace(),
        molbio_ngs_session=SimpleNamespace(),
    )
    assert job.params['reference_fasta'] == str(ref_fasta.resolve())
    assert 'run_multimer_qc' not in job.params

    with pytest.raises(Exception) as exc_info:
        await ngs_workflows._prepare_ont_ngs_workflow(
            'ont_plasmid_qc',
            ont_runs.OntNgsSubmitRequest(
                name='outside-ref',
                params={'fastq_path': str(reads), 'reference_fasta': str(outside_ref)},
            ),
            session=SimpleNamespace(),
            molbio_ngs_session=SimpleNamespace(),
        )
    assert 'immutable MolBio receipt' in str(exc_info.value)


def test_g11_capabilities_design_constraints_list_and_hash_drift_warning(tmp_path: Path, caplog) -> None:
    ngs_molbio_capabilities._verify_protein_domain_semantics(
        {
            'domain_kind': 'protein_in_silico',
            'domain_payload': {
                'design_constraints': [{'kind': 'hotspot', 'residues': [10, 20]}],
                'targets': [],
            },
            'dataset_revision_ids': [],
        },
        {},
    )
    with pytest.raises(ngs_molbio_capabilities.NgsMolBioCapabilityError):
        ngs_molbio_capabilities._verify_protein_domain_semantics(
            {
                'domain_kind': 'protein_in_silico',
                'domain_payload': {'design_constraints': ['not-a-dict'], 'targets': []},
                'dataset_revision_ids': [],
            },
            {},
        )

    schema_file = tmp_path / 'sample.schema.json'
    schema_file.write_text(json.dumps({'$id': 'bms.test.drift.v1', 'type': 'object'}), encoding='utf-8')
    st = schema_file.stat()
    ngs_molbio_capabilities._verified_schema_version.cache_clear()
    with caplog.at_level(logging.WARNING):
        loaded = ngs_molbio_capabilities._verified_schema_version(
            schema_file, st.st_mtime_ns, st.st_size, 'bms.test.drift.v1', '0' * 64, '0' * 64
        )
    assert loaded['$id'] == 'bms.test.drift.v1'
    assert any('drift' in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_g12_direct_domain_binding_fallback_without_external_receipt(caplog) -> None:
    from experiment_models import ExperimentAggregateHead, ExperimentBase, ExperimentRevision
    from molbio_ngs_services import verify_global_domain_binding

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as session:
            session.add(ExperimentAggregateHead(
                aggregate_id='proj-1', aggregate_kind='project', workspace_id='proj-1',
                current_revision_id='proj-rev-1', head_generation=1, lifecycle_state='active', display_name='Proj',
            ))
            session.add(ExperimentAggregateHead(
                aggregate_id='gexp-1', aggregate_kind='global_experiment', workspace_id='proj-1',
                parent_id='proj-1', current_revision_id='gexp-rev-1', head_generation=1, lifecycle_state='active', display_name='GExp',
            ))
            session.add(ExperimentAggregateHead(
                aggregate_id='dexp-1', aggregate_kind='domain_experiment', workspace_id='proj-1',
                parent_id='gexp-1', current_revision_id='dexp-rev-1', head_generation=1, lifecycle_state='active', display_name='DExp',
            ))
            session.add(ExperimentRevision(
                resource_id='dexp-rev-1', subject_id='dexp-1', revision_number=1,
                schema_name='bms.domain_experiment.v4', schema_version='4',
                canonical_payload='{}', payload_sha256='a' * 64, dependency_graph_sha256='b' * 64,
            ))
            await session.commit()

            with caplog.at_level(logging.WARNING):
                binding = await verify_global_domain_binding(session, 'dexp-1', 'dexp-rev-1')
            assert binding.global_domain_experiment_id == 'dexp-1'
            assert binding.global_domain_experiment_revision_id == 'dexp-rev-1'
            assert binding.global_experiment_id == 'gexp-1'
            assert binding.project_id == 'proj-1'
            assert any('direct hierarchy' in rec.message for rec in caplog.records)
    finally:
        await engine.dispose()


def test_p2_manifest_cache_reuses_and_invalidates_on_change(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'artifact_manifest.json'
    payload1 = {
        'artifact_schema_version': sequence_qc_manifest.MANIFEST_SCHEMA_VERSION,
        'workflow_id': 'ont_plasmid_qc',
        'job_id': 'job-cache-1',
        'input_mode': 'fastq',
        'analysis_status': 'completed',
        'artifacts': [],
        'consensus': {'method': 'samtools', 'fallback': False},
    }
    manifest_path.write_text(json.dumps(payload1), encoding='utf-8')
    sequence_qc_manifest._MANIFEST_CACHE.clear()

    first = sequence_qc_manifest.load_sequence_qc_manifest(manifest_path, expected_workflow_id='ont_plasmid_qc')
    assert len(sequence_qc_manifest._MANIFEST_CACHE) == 1
    second = sequence_qc_manifest.load_sequence_qc_manifest(manifest_path, expected_workflow_id='ont_plasmid_qc')
    assert second == first
    assert second is not first

    payload2 = dict(payload1, consensus={'method': 'medaka_v2', 'fallback': True})
    manifest_path.write_text(json.dumps(payload2), encoding='utf-8')
    third = sequence_qc_manifest.load_sequence_qc_manifest(manifest_path, expected_workflow_id='ont_plasmid_qc')
    assert third['consensus']['method'] == 'medaka_v2'


def test_r17_ont_runs_split_route_parity_and_facade_monkeypatch(monkeypatch) -> None:
    assert ont_runs.barcode_router is ngs_workflows.barcode_router
    assert len(ont_instrument.router.routes) == 57
    assert len(ont_raw_signal_routes.router.routes) == 17
    assert len(ngs_workflows.router.routes) == 6
    assert len(ont_runs.barcode_router.routes) == 12

    sentinel = lambda value, _label, **_kwargs: f'patched:{value}'
    monkeypatch.setattr(ont_runs, '_confine_submitted_path', sentinel)
    assert ngs_workflows._confine_submitted_path is sentinel
