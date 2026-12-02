"""Offline tests for OpenDDE v2-CO masked backbone design (Slice 4)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SCRIPTS_DIR = REPO_ROOT / 'scripts'
for _p in (str(API_ROOT), str(SCRIPTS_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import opendde_backbone_design as engine
from services import opendde_design_service as svc
from model_registry import ModelRegistry
from _remote_fixtures import store


SAMPLE_UNK_CIF = '''data_co_test
#
loop_
_atom_site.group_PDB
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.auth_seq_id
_atom_site.auth_comp_id
_atom_site.auth_asym_id
_atom_site.auth_atom_id
_atom_site.B_iso_or_equiv
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.pdbx_PDB_model_num
_atom_site.id
_atom_site.occupancy
ATOM N N  . MET A 1 1 . 1 MET A N  90.0 1.0 0.0 0.0 1 1 1.0
ATOM C CA . MET A 1 1 . 1 MET A CA 91.0 2.0 0.0 0.0 1 2 1.0
ATOM C C  . MET A 1 1 . 1 MET A C  90.5 3.0 0.5 0.0 1 3 1.0
ATOM O O  . MET A 1 1 . 1 MET A O  89.5 3.0 1.7 0.0 1 4 1.0
ATOM N N  . UNK B 2 1 . 1 UNK B N  82.0 8.0 0.0 0.0 1 5 1.0
ATOM C CA . UNK B 2 1 . 1 UNK B CA 83.0 9.0 0.0 0.0 1 6 1.0
ATOM C C  . UNK B 2 1 . 1 UNK B C  82.5 10.0 0.5 0.0 1 7 1.0
ATOM O O  . UNK B 2 1 . 1 UNK B O  81.5 10.0 1.7 0.0 1 8 1.0
ATOM N N  . UNK B 2 2 . 2 UNK B N  80.0 11.0 0.0 0.0 1 9 1.0
ATOM C CA . UNK B 2 2 . 2 UNK B CA 81.0 12.0 0.0 0.0 1 10 1.0
ATOM C C  . UNK B 2 2 . 2 UNK B C  80.5 13.0 0.5 0.0 1 11 1.0
ATOM O O  . UNK B 2 2 . 2 UNK B O  79.5 13.0 1.7 0.0 1 12 1.0
'''


def test_opendde_yaml_exposes_design_backbone_mode_and_v2_only():
    reg = ModelRegistry()
    m = reg.get_model('opendde')
    assert m is not None
    mode_ids = [mode.id for mode in m.modes]
    assert 'design_backbone' in mode_ids
    assert 'predict' in mode_ids and 'complex' in mode_ids
    ckpt = next(p for p in m.params if p.name == 'opendde_checkpoint')
    assert ckpt.enum == ['opendde_v2', 'opendde_v2_co']
    assert 'opendde_v1' not in ckpt.enum


@pytest.mark.parametrize('bad_ckpt', ['opendde_v1', 'opendde_v2', 'opendde_abag', 'v1'])
def test_design_rejects_non_co_and_v1_checkpoints(bad_ckpt: str):
    with pytest.raises(ValueError):
        engine.validate_design_checkpoint(bad_ckpt)
    errs = svc.validate_backbone_design_params({'opendde_checkpoint': bad_ckpt, 'opendde_target_lengths': '20'})
    assert errs


def test_unconditional_masked_task_compilation():
    tasks, metas = svc.build_backbone_design_tasks({
        'opendde_design_task': 'unconditional',
        'opendde_target_lengths': '16,24',
        'opendde_binder_polymer_type': 'protein',
    })
    assert len(tasks) == 2
    assert tasks[0]['sequences'][0]['proteinChain']['sequence'] == 'X' * 16
    assert tasks[1]['sequences'][0]['proteinChain']['sequence'] == 'X' * 24
    assert metas[0].get('design_task', metas[0].get('task')) == 'unconditional'


def test_motif_scaffolding_from_masked_sequence_and_structure(tmp_path: Path):
    tasks, _ = svc.build_backbone_design_tasks({
        'opendde_design_task': 'motif_scaffolding',
        'opendde_masked_sequence': 'XXXXNLYIQXXXXGPSSXXXX',
    })
    assert tasks[0]['sequences'][0]['proteinChain']['sequence'] == 'XXXXNLYIQXXXXGPSSXXXX'

    cif_path = tmp_path / 'motif.cif'
    cif_path.write_text(SAMPLE_UNK_CIF, encoding='utf-8')
    tasks2, _ = svc.build_backbone_design_tasks({
        'opendde_design_task': 'motif_scaffolding',
        'opendde_motif_structure_path': str(cif_path),
        'opendde_motif_contig': '4/A1-1/5',
    })
    assert tasks2[0]['sequences'][0]['proteinChain']['sequence'] == 'XXXXMXXXXX'


def test_target_conditioned_binder_with_ligand_and_nucleic_and_constraints():
    tasks, _ = svc.build_backbone_design_tasks({
        'opendde_design_task': 'binder_design',
        'opendde_target_sequence': 'NLYIQWLKDGGPSSGRPPPS',
        'opendde_target_ligand_ccd': 'CCD_ATP',
        'opendde_target_ion': 'MG',
        'opendde_target_lengths': '12',
        'distance_constraint': {
            'site': [{'source': [{'entity': 4}], 'site': [{'entity': 1, 'positions': [1, 2]}], 'max_distance': 10.0}],
        },
        'constraint': {'movable_chains': ['D']},
    })
    assert len(tasks) == 1
    seqs = tasks[0]['sequences']
    assert 'proteinChain' in seqs[0] and seqs[0]['proteinChain']['sequence'] == 'NLYIQWLKDGGPSSGRPPPS'
    assert any('ligand' in s for s in seqs)
    assert any('ion' in s for s in seqs)
    assert seqs[-1]['proteinChain']['sequence'] == 'X' * 12
    assert 'distance_constraint' in tasks[0]
    assert 'constraint' in tasks[0]


def test_unk_cif_to_poly_gly_pdb_and_publication_preserves_raw_unk(tmp_path: Path):
    pred_root = tmp_path / 'predictions' / 'co_case' / 'seed_101' / 'predictions'
    pred_root.mkdir(parents=True)
    raw_cif = pred_root / 'co_case_sample_0.cif'
    raw_cif.write_text(SAMPLE_UNK_CIF, encoding='utf-8')
    (pred_root / 'co_case_summary_confidence_sample_0.json').write_text(
        json.dumps({'plddt': 87.1, 'ptm': 0.75, 'iptm': 0.56, 'gpde': 0.53, 'ranking_score': 0.59, 'has_clash': False}),
        encoding='utf-8',
    )
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    input_json = out_dir / 'input.json'
    input_json.write_text(json.dumps([{'name': 'co_case', 'sequences': [{'proteinChain': {'sequence': 'M', 'count': 1}}, {'proteinChain': {'sequence': 'XX', 'count': 1}}]}]), encoding='utf-8')
    manifest_in = out_dir / 'opendde_run_manifest.json'
    manifest_in.write_text(json.dumps({'v2_only': True, 'checkpoint_name': 'opendde_v2_co', 'model_version': 'opendde_v2'}), encoding='utf-8')

    manifest, pub = engine.publish_backbone_designs(
        output_dir=out_dir,
        predictions_dir=tmp_path / 'predictions',
        request={'job_id': 'j1', 'job_name': 'co_case', 'backend': 'opendde_co', 'task': 'binder_design', 'opendde_co': {'opendde_emit_poly_gly_pdb': True}},
        input_json_path=input_json,
        run_manifest_path=manifest_in,
        native_returncode=0,
        dry_run=False,
    )
    assert pub['v2_only'] is True
    assert pub['checkpoint_name'] == 'opendde_v2_co'
    orig_cifs = list((out_dir / 'original').rglob('*.cif'))
    assert orig_cifs and 'UNK' in orig_cifs[0].read_text(encoding='utf-8')
    pdbs = list((out_dir / 'raw' / 'pdbs').glob('*.pdb'))
    assert len(pdbs) == 1
    pdb_txt = pdbs[0].read_text(encoding='utf-8')
    atom_lines = [ln for ln in pdb_txt.splitlines() if ln.startswith(('ATOM', 'HETATM'))]
    assert any('MET A   1' in ln for ln in atom_lines)
    assert any('GLY B   1' in ln for ln in atom_lines)
    assert not any('UNK' in ln for ln in atom_lines)

    loaded = svc.read_opendde_design_publication(out_dir)
    assert loaded['publication']['checkpoint_name'] == 'opendde_v2_co'
    assert len(loaded['designs']) == 1


def test_dry_run_cli_and_local_msa_rejection(tmp_path: Path):
    assert svc.validate_backbone_design_params({'opendde_msa_backend': 'local'})
    assert svc.validate_backbone_design_params({'opendde_cp_size': 2, 'opendde_kernel_mode': '0'})
    weights = tmp_path / 'weights'
    (weights / 'checkpoint').mkdir(parents=True)
    (weights / 'checkpoint' / 'opendde_v2_co.pt').write_bytes(b'stub')
    (weights / 'common').mkdir(parents=True)
    for name in ('components.cif', 'components.cif.rdkit_mol.pkl', 'obsolete_to_successor.json', 'release_date_cache.json'):
        (weights / 'common' / name).write_bytes(b'stub')
    out_dir = tmp_path / 'dry_out'
    rc = engine.main([
        '--dry-run',
        '--task', 'unconditional',
        '--target-lengths', '16',
        '--weights-dir', str(weights),
        '--output-dir', str(out_dir),
        '--input-dir', str(tmp_path / 'inputs'),
    ])
    assert rc == 0
    assert (out_dir / 'opendde_co_publication.json').is_file()
    assert (out_dir / 'design_manifest.json').is_file()


def test_denovo_generation_workflow_wires_opendde_co():
    wf_text = (REPO_ROOT / 'workflows' / 'denovo_generation.nf').read_text(encoding='utf-8')
    mod_text = (REPO_ROOT / 'modules' / 'opendde_design.nf').read_text(encoding='utf-8')
    assert "backend == 'opendde_co'" in wf_text
    assert 'OpenDDEDesignBackbone' in wf_text
    assert "label 'OpenDDE'" in mod_text
    assert 'opendde_v2_co' in mod_text


def test_protein_modification_yaml_generator_enum_includes_opendde_co():
    reg = ModelRegistry()
    model = reg.get_model('protein_modification_experimental')
    assert model is not None
    gen_param = next(p for p in model.params if p.name == 'generator')
    assert gen_param.enum is not None
    assert 'opendde_co' in gen_param.enum
    for existing in ('rfd4_proteina', 'disco', 'laproteina', 'complexa'):
        assert existing in gen_param.enum


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('model_id', 'mode', 'job_params'),
    [
        ('opendde', 'design_backbone', {'opendde_design_task': 'binder_design'}),
        ('protein_modification_experimental', 'de_novo_design', {'generator': 'opendde_co', 'design_task': 'binder_design'}),
    ],
)
async def test_opendde_co_native_generation_publication_registration_and_readback(
    store,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model_id: str,
    mode: str,
    job_params: dict,
):
    from sqlalchemy import select
    from database import Job, JobArtifact
    from services import rfd4_proteina_results as native_results

    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path))

    output = tmp_path / 'job_out'
    native_dir = output / 'collected' / 'protein_cad_native'
    native_dir.mkdir(parents=True)

    pred_root = tmp_path / 'predictions' / 'co_pub' / 'seed_101' / 'predictions'
    pred_root.mkdir(parents=True)
    (pred_root / 'co_pub_sample_0.cif').write_text(SAMPLE_UNK_CIF, encoding='utf-8')
    (pred_root / 'co_pub_summary_confidence_sample_0.json').write_text(
        json.dumps({'plddt': 88.5, 'ptm': 0.77, 'iptm': 0.61, 'gpde': 0.48, 'ranking_score': 0.64, 'has_clash': False}),
        encoding='utf-8',
    )
    input_json = native_dir / 'input.json'
    input_json.write_text(
        json.dumps([{'name': 'co_pub', 'sequences': [{'proteinChain': {'sequence': 'M', 'count': 1}}, {'proteinChain': {'sequence': 'XX', 'count': 1}}]}]),
        encoding='utf-8',
    )
    run_manifest = native_dir / 'opendde_run_manifest.json'
    run_manifest.write_text(
        json.dumps({'v2_only': True, 'checkpoint_name': 'opendde_v2_co', 'model_version': 'opendde_v2'}),
        encoding='utf-8',
    )

    async with store() as session:
        job = await session.get(Job, 'job')
        job.model_id = model_id
        job.mode = mode
        job.params = dict(job_params)
        job.status = 'completed'
        job.output_dir = str(output)
        job.provenance = {}
        await session.commit()

        assert native_results.publication_model(job) == 'opendde_co'
        assert native_results.has_native_publication(job, output) is False

        engine.publish_backbone_designs(
            output_dir=native_dir,
            predictions_dir=tmp_path / 'predictions',
            request={
                'job_id': job.id,
                'job_name': 'co_pub',
                'backend': 'opendde_co',
                'task': 'binder_design',
                'opendde_co': {'opendde_emit_poly_gly_pdb': True},
            },
            input_json_path=input_json,
            run_manifest_path=run_manifest,
            native_returncode=0,
            dry_run=False,
        )

        assert native_results.has_native_publication(job, output) is True
        receipt = await native_results.publish_native_generation(session, job, output)
        assert receipt['contract'] == 'opendde_co_native_v1'
        assert receipt['model_id'] == model_id
        assert 'design_manifest.json' in receipt['files']
        assert 'opendde_co_publication.json' in receipt['files']
        assert await native_results.publish_native_generation(session, job, output) == receipt
        await session.commit()

    async with store() as session:
        job = await session.get(Job, 'job')
        assert native_results.has_native_publication(job) is True
        artifacts = list((await session.scalars(select(JobArtifact).where(JobArtifact.owner_job_id == job.id))).all())
        logical_paths = {a.logical_path for a in artifacts}
        assert 'collected/protein_cad_native/design_manifest.json' in logical_paths
        assert 'collected/protein_cad_native/opendde_co_publication.json' in logical_paths
        assert any(p.startswith('collected/protein_cad_native/raw/pdbs/') and p.endswith('.pdb') for p in logical_paths)
        assert any(p.startswith('collected/protein_cad_native/original/') and p.endswith('.cif') for p in logical_paths)

        page = await native_results.read_published_generation_page(job, session)
        assert page['model_id'] == 'opendde_co'
        assert page['owner_model_id'] == model_id
        assert page['total'] == 1
        rec = page['records'][0]
        assert rec['record_kind'] == 'document'
        assert rec['metrics']['plddt'] == pytest.approx(88.5)
        assert len(rec['structures']) == 1
        assert rec['structures'][0]['primary'] is True
        assert rec['structures'][0]['logical_path'].startswith('collected/protein_cad_native/raw/pdbs/')
