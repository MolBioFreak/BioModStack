"""Regressions for antibody_child OpenDDE/Protenix review contracts, producer identity, and aligned_error/ipSAE."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, Design, Job
from routers.designs import _design_to_response
from services.aligned_error_utils import (
    OPENDDE_FULL_JSON_FORMAT,
    PROTENIX_FULL_JSON_FORMAT,
    detect_aligned_error_artifact,
    load_aligned_error_artifact,
)
from services.ipsae import compute_ipsae_interface
from services.result_contracts import resolve_result_contract
from services.result_ingester import ingest_job_results


REPO_ROOT = Path(__file__).resolve().parents[3]


_TWO_CHAIN_PDB = chr(10).join([
    'ATOM      1  N   ALA H   1       0.000   0.000   0.000  1.00 85.00           N',
    'ATOM      2  CA  ALA H   1       1.458   0.000   0.000  1.00 85.00           C',
    'ATOM      3  C   ALA H   1       2.009   1.420   0.000  1.00 85.00           C',
    'ATOM      4  O   ALA H   1       1.251   2.390   0.000  1.00 85.00           O',
    'ATOM      5  CB  ALA H   1       1.986  -0.760  -1.220  1.00 85.00           C',
    'ATOM      6  N   GLY H   2       3.320   1.520   0.000  1.00 84.00           N',
    'ATOM      7  CA  GLY H   2       4.000   2.810   0.000  1.00 84.00           C',
    'ATOM      8  C   GLY H   2       5.510   2.660   0.000  1.00 84.00           C',
    'ATOM      9  O   GLY H   2       6.050   1.560   0.000  1.00 84.00           O',
    'TER',
    'ATOM     10  N   ALA A  10       1.458   0.000   4.500  1.00 88.00           N',
    'ATOM     11  CA  ALA A  10       2.916   0.000   4.500  1.00 88.00           C',
    'ATOM     12  C   ALA A  10       3.467   1.420   4.500  1.00 88.00           C',
    'ATOM     13  O   ALA A  10       2.709   2.390   4.500  1.00 88.00           O',
    'ATOM     14  CB  ALA A  10       3.444  -0.760   3.280  1.00 88.00           C',
    'ATOM     15  N   GLY A  11       4.778   1.520   4.500  1.00 86.00           N',
    'ATOM     16  CA  GLY A  11       5.458   2.810   4.500  1.00 86.00           C',
    'ATOM     17  C   GLY A  11       6.968   2.660   4.500  1.00 86.00           C',
    'ATOM     18  O   GLY A  11       7.508   1.560   4.500  1.00 86.00           O',
    'END',
    '',
])


@pytest.mark.parametrize('mode', ['validation', 'validation_batch'])
@pytest.mark.parametrize('stage_family', [None, '', 'antibody', 'validation'])
def test_antibody_child_validation_resolves_structure_prediction_contract(mode: str, stage_family: str | None) -> None:
    contract = resolve_result_contract(
        model_type='antibody_child',
        stage_family=stage_family,
        stage_mode=mode,
    )
    assert contract.analysis_contract_id == 'structure_prediction_v1'


def test_antibody_child_validation_contract_still_fails_closed_for_foreign_family_or_artifact() -> None:
    assert resolve_result_contract(
        model_type='antibody_child',
        stage_family='antibody',
        stage_mode='validation_batch',
        artifact_class='generated_backbone',
    ).analysis_contract_id != 'structure_prediction_v1'
    assert resolve_result_contract(
        model_type='antibody_child',
        stage_family='antibody',
        stage_mode='unrelated',
    ).analysis_contract_id is None


def test_antibody_batch_aligned_error_publish_dir_avoids_double_nesting() -> None:
    batch_nf = (REPO_ROOT / 'modules/antibody_batch.nf').read_text(encoding='utf-8')
    expected = 'publishDir "${params.out_dir}/pdb_files", mode: ' + repr('copy') + ', pattern: "predictions/aligned_error/*.json"'
    forbidden = 'publishDir "${params.out_dir}/pdb_files/aligned_error"'
    for proc in ('process BatchProtenixValidation', 'process BatchOpenDDEValidation'):
        section = batch_nf.split(proc, 1)[1].split('input:', 1)[0]
        assert expected in section
        assert forbidden not in section

    denovo_nf = (REPO_ROOT / 'workflows/antibody_denovo.nf').read_text(encoding='utf-8')
    assert '"pdb_files/predictions/aligned_error"' in denovo_nf


def test_detect_and_load_opendde_full_json_aligned_error_and_validated_designs_sibling(tmp_path: Path) -> None:
    pred_dir = tmp_path / 'pdb_files' / 'predictions'
    ae_dir = pred_dir / 'aligned_error'
    ae_dir.mkdir(parents=True)
    pdb_path = pred_dir / 'cand_sample_0.pdb'
    pdb_path.write_text(_TWO_CHAIN_PDB, encoding='utf-8')
    full_data_path = ae_dir / 'cand_full_data_sample_0.json'
    full_data_path.write_text(json.dumps({
        'token_pair_pae': [
            [0.5, 1.0, 2.5, 3.0],
            [1.0, 0.5, 2.8, 3.2],
            [2.5, 2.8, 0.5, 1.0],
            [3.0, 3.2, 1.0, 0.5],
        ],
        'token_has_frame': [1, 1, 1, 1],
    }), encoding='utf-8')
    summary_path = pred_dir / 'cand_summary_confidence_sample_0.json'
    summary_path.write_text(json.dumps({
        'validator': 'opendde',
        'aligned_error_artifact': 'aligned_error/cand_full_data_sample_0.json',
        'aligned_error_format': OPENDDE_FULL_JSON_FORMAT,
        'aligned_error_matrix_key': 'token_pair_pae',
    }), encoding='utf-8')

    detected = detect_aligned_error_artifact(structure_path=pdb_path, summary_json_path=summary_path)
    assert detected is not None
    path, fmt, key = detected
    assert path == full_data_path.resolve()
    assert fmt == OPENDDE_FULL_JSON_FORMAT
    assert key == 'token_pair_pae'

    artifact = load_aligned_error_artifact(
        aligned_error_path=path,
        aligned_error_format=fmt,
        matrix_key=key,
        structure_path=pdb_path,
    )
    ipsae = compute_ipsae_interface(artifact, binder_chains=['H'], target_chains=['A'])
    assert ipsae['ipsae'] is not None and ipsae['ipsae'] > 0

    val_dir = tmp_path / 'agg' / 'pdb_files' / 'validated_designs'
    sib_ae_dir = tmp_path / 'agg' / 'pdb_files' / 'aligned_error'
    val_dir.mkdir(parents=True)
    sib_ae_dir.mkdir(parents=True)
    val_pdb = val_dir / 'cand_sample_0.pdb'
    val_pdb.write_text(_TWO_CHAIN_PDB, encoding='utf-8')
    sib_fd = sib_ae_dir / 'cand_full_data_sample_0.json'
    sib_fd.write_text(full_data_path.read_text(encoding='utf-8'), encoding='utf-8')
    val_summary = val_dir / 'cand_summary_confidence_sample_0.json'
    val_summary.write_text(summary_path.read_text(encoding='utf-8'), encoding='utf-8')

    detected_sib = detect_aligned_error_artifact(structure_path=val_pdb, summary_json_path=val_summary)
    assert detected_sib is not None
    assert detected_sib[0] == sib_fd.resolve()
    assert detected_sib[1] == OPENDDE_FULL_JSON_FORMAT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('validator', 'expected_producer', 'expected_fmt'),
    [
        ('opendde', 'opendde', OPENDDE_FULL_JSON_FORMAT),
        ('protenix', 'protenix', PROTENIX_FULL_JSON_FORMAT),
    ],
)
async def test_antibody_child_validation_batch_ingests_profile_producer_and_ipsae(
    tmp_path: Path,
    validator: str,
    expected_producer: str,
    expected_fmt: str,
) -> None:
    out_dir = tmp_path / f'job_{validator}'
    pred_dir = out_dir / 'pdb_files' / 'predictions'
    ae_dir = pred_dir / 'aligned_error'
    ae_dir.mkdir(parents=True)

    pdb_path = pred_dir / 'complex_sample_0.pdb'
    pdb_path.write_text(_TWO_CHAIN_PDB, encoding='utf-8')
    full_data_path = ae_dir / 'complex_full_data_sample_0.json'
    full_data_path.write_text(json.dumps({
        'token_pair_pae': [
            [0.4, 0.9, 2.2, 2.9],
            [0.9, 0.4, 2.5, 3.1],
            [2.2, 2.5, 0.4, 0.9],
            [2.9, 3.1, 0.9, 0.4],
        ],
        'token_has_frame': [1, 1, 1, 1],
    }), encoding='utf-8')
    summary_payload = {
        'validator': validator,
        'aligned_pdb': 'complex_sample_0.pdb',
        'plddt': 85.5,
        'ptm': 0.72,
        'iptm': 0.65,
        'rmsd_overall': 2.1,
        'rmsd_binder': 1.8,
        'rmsd_target': 1.2,
        'aligned_error_artifact': 'aligned_error/complex_full_data_sample_0.json',
        'aligned_error_format': expected_fmt,
        'aligned_error_matrix_key': 'token_pair_pae',
    }
    if validator == 'opendde':
        summary_payload['model_version'] = 'opendde_v2'
    (pred_dir / 'complex_summary_confidence_sample_0.json').write_text(
        json.dumps(summary_payload),
        encoding='utf-8',
    )

    db_file = tmp_path / f'{validator}.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_file}')
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            job = Job(
                id=f'job-{validator}',
                name=f'val-{validator}',
                model_id='antibody_child',
                mode='validation_batch',
                stage_family='antibody',
                stage_mode='validation_batch',
                status='running',
                output_dir=str(out_dir),
                params={
                    'structure_validator': validator,
                    'antibody_chains': 'H',
                    'antigen_chains': 'A',
                },
            )
            session.add(job)
            await session.commit()

            created = await ingest_job_results(job.id, str(out_dir), session)
            assert created == 1

            design = (await session.execute(select(Design).where(Design.job_id == job.id))).scalar_one()
            assert design.producer_model_id == expected_producer
            assert design.review_profile_id == 'structure_prediction_v1'
            assert design.aligned_error_path == str(full_data_path.resolve())
            assert design.aligned_error_format == expected_fmt
            assert design.aligned_error_key == 'token_pair_pae'
            assert design.ipsae is not None and design.ipsae > 0
            assert design.review_artifact_manifest['artifacts']['aligned_error']['state'] == 'ready'

            response = _design_to_response(design, job=job)
            assert response.review_profile_id == 'structure_prediction_v1'
            assert response.analysis_contract_id == 'structure_prediction_v1'
            assert 'structure_viewer' in response.viewer_capabilities
            assert response.review_artifact_manifest['artifacts']['aligned_error']['state'] == 'ready'
            assert (response.provenance or {}).get('producer_model_id') == expected_producer
            assert response.iptm == pytest.approx(0.65)
            assert response.ipsae == pytest.approx(design.ipsae)
            assert response.ipsae_binder_to_target == pytest.approx(design.ipsae_binder_to_target)
            assert response.ipsae_target_to_binder == pytest.approx(design.ipsae_target_to_binder)
            assert response.ipsae_d0chn == pytest.approx(design.ipsae_d0chn)
            assert response.ipsae_d0dom == pytest.approx(design.ipsae_d0dom)
            assert response.ipsae_chain_pair == design.ipsae_chain_pair
            assert response.rmsd_binder is None
            assert response.rmsd_target is None
            assert response.detected_target_chain is None
    finally:
        await engine.dispose()
