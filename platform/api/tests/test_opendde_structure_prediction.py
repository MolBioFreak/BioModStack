"""Comprehensive offline tests for OpenDDE v2 Structure Prediction (Slice 1)."""
from __future__ import annotations

import asyncio
import copy
import hashlib
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import yaml

from Bio.PDB import MMCIFIO
from fastapi import HTTPException
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
for _p in (str(API_ROOT), str(REPO_ROOT), str(REPO_ROOT / 'scripts')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from database import Base, Design, Job
from scripts import opendde_chemistry
from scripts import prepare_opendde_msa
from services import core_protein_execution_settings as exec_settings
from services import job_submission
from services import model_msa_handoff
from services import nextflow
from services import opendde_scientific_consumer as consumer
from services import result_ingester
from services import structure_native_schemas
from services.remote_execution import bundle as remote_bundle
import native_components
import paths as bms_paths


def _all_atom_params(tmp_path: Path, *, with_ligand_file: bool = True) -> dict:
    components = [
        {
            'id': 'antibody_h',
            'type': 'protein',
            'sequence': 'EVQLVESGGGLV',
            'count': 1,
            'modifications': [{'ptmPosition': 2, 'ptmType': 'CCD_SEP'}],
        },
        {
            'id': 'target_a',
            'type': 'protein',
            'sequence': 'MKTAYIAKQRQ',
            'count': 1,
        },
        {
            'id': 'dna_1',
            'type': 'dna',
            'sequence': 'ACGTAC',
            'count': 1,
            'modifications': [{'basePosition': 1, 'modificationType': 'CCD_5CM'}],
        },
        {
            'id': 'rna_1',
            'type': 'rna',
            'sequence': 'AUGC',
            'count': 1,
            'modifications': [{'basePosition': 2, 'modificationType': 'CCD_PSU'}],
        },
        {
            'id': 'lig_smiles',
            'type': 'ligand',
            'smiles': 'CCO',
            'count': 1,
        },
        {
            'id': 'lig_ccd',
            'type': 'ligand',
            'ccd': 'CCD_ATP',
            'count': 1,
        },
        {
            'id': 'mg_ion',
            'type': 'ion',
            'ion': 'MG',
            'count': 1,
        },
    ]
    if with_ligand_file:
        inputs_dir = tmp_path / 'inputs'
        inputs_dir.mkdir(parents=True, exist_ok=True)
        sdf = inputs_dir / 'cofactor.sdf'
        sdf.write_text('cofactor\n  OpenDDE\n\n  0  0  0  0  0  0            999 V2000\nM  END\n$$$$\n', encoding='utf-8')
        components.append({
            'id': 'lig_file',
            'type': 'ligand',
            'ligand_file': 'inputs/cofactor.sdf',
            'count': 1,
        })
    return {
        'complex_components': components,
        'covalent_bonds': [{
            'entity1': 1, 'copy1': 1, 'position1': 1, 'atom1': 'SG',
            'entity2': 5, 'copy2': 1, 'position2': 1, 'atom2': 'C1',
        }],
        'distance_constraint': {
            'site': [{
                'source': [{'entity': 1, 'copy': 1, 'positions': [3, 4]}],
                'site': [{'entity': 2, 'copy': 1, 'positions': [5, 6]}],
                'max_distance': 12.0,
            }],
            'pair': [{
                'left': [{'entity': 1, 'copy': 1, 'positions': [2]}],
                'right': [{'entity': 2, 'copy': 1, 'positions': [7]}],
                'min_distance': 4.0,
                'max_distance': 15.0,
            }],
        },
        'constraint': {
            'movable_chains': ['A'],
            'epitope': {
                'residues': [{'entity': 2, 'copy': 1, 'position': 5, 'residue': 'Y'}],
                'min_fraction': 0.5,
                'paratope': {'windows': {'A': [[1, 6]]}},
            },
        },
        'opendde_checkpoint': 'opendde_v2',
        'opendde_seeds': '101',
        'opendde_n_sample': 2,
        'opendde_n_step': 200,
        'opendde_n_cycle': 10,
        'opendde_dtype': 'bf16',
        'opendde_use_msa': True,
        'opendde_msa_backend': 'colabfold_api',
        'opendde_use_tfg_guidance': True,
        'opendde_tfg_rigid': ['late_start=150', 'scale=1.5'],
        'opendde_need_atom_confidence': True,
        'opendde_cp_size': 1,
    }


def _mixed_all_atom_outputs():
    rows = [
        ('A', '1', 'GLY', 'N'), ('A', '1', 'GLY', 'CA'), ('A', '1', 'GLY', 'C'),
        ('B', '2', 'DA', 'P'), ('B', '2', 'DA', 'C1' + chr(39)),
        ('C', '3', 'MG', 'MG'),
        ('D', '4', 'ATP', 'P'), ('D', '4', 'ATP', 'O1'), ('D', '4', 'ATP', 'C1'),
    ]
    cif = {
        'data_': 'opendde_v2_fixture',
        '_entity_poly.entity_id': ['1', '2'],
        '_entity_poly.type': ['polypeptide(L)', 'polydeoxyribonucleotide'],
        '_entity_poly.pdbx_strand_id': ['A', 'B'],
    }
    fields = dict(
        id=[], group_PDB=[], label_atom_id=[], auth_atom_id=[], type_symbol=[],
        label_comp_id=[], auth_comp_id=[], label_asym_id=[], auth_asym_id=[],
        label_entity_id=[], label_seq_id=[], auth_seq_id=[], pdbx_PDB_ins_code=[],
        label_alt_id=[], pdbx_PDB_model_num=[], B_iso_or_equiv=[],
        Cartn_x=[], Cartn_y=[], Cartn_z=[], occupancy=[],
    )
    for i, (chain, entity, residue, atom) in enumerate(rows):
        vals = [
            str(i + 1), 'ATOM' if chain in ('A', 'B') else 'HETATM', atom, atom,
            'MG' if atom == 'MG' else atom[0], residue, residue, chain, chain, entity,
            '1', '1', '.', '.', '1', str(85 + i + 0.2), str(float(i)), '0.0', '0.0', '1.0',
        ]
        for key, value in zip(fields, vals, strict=True):
            fields[key].append(value)
    cif.update({'_atom_site.' + key: value for key, value in fields.items()})
    buf = StringIO()
    writer = MMCIFIO()
    writer.set_dict(cif)
    writer.save(buf)
    full = {
        'atom_plddt': [(85 + i) / 100.0 for i in range(len(rows))],
        'atom_to_token_idx': [0, 0, 0, 1, 1, 2, 3, 4, 5],
        'token_asym_id': [0, 1, 2, 3, 3, 3],
        'token_pair_pae': [[float(i * 6 + j) / 10.0 for j in range(6)] for i in range(6)],
    }
    summary = {
        'plddt': 89.0,
        'ptm': 0.88,
        'iptm': 0.81,
        'gpde': 1.45,
        'ranking_score': 0.84,
        'pb_ranking_score': 0.86,
        'has_clash': 0.0,
        'disorder': 0.04,
        'chain_ptm': [0.91, 0.78, 0.0, 0.74],
        'chain_pair_iptm': [[0.0 if i == j else 0.42 for j in range(4)] for i in range(4)],
    }
    return buf.getvalue().encode('utf-8'), json.dumps(full).encode('utf-8'), json.dumps(summary).encode('utf-8')


def _valid_v2_manifest(checkpoint: str = 'opendde_v2') -> dict:
    return {
        'schema_name': 'opendde_run_manifest',
        'schema_version': 1,
        'model_version': 'opendde_v2',
        'v2_only': True,
        'checkpoint_name': checkpoint,
        'checkpoint_filename': f'{checkpoint}.pt',
        'checkpoint_path': f'/opendde_weights/checkpoint/{checkpoint}.pt',
        'weights_license': 'OpenDDE-v2 Community License',
        'code_license': 'Apache-2.0',
        'cp_size': 1,
        'dtype': 'bf16',
        'use_msa': True,
        'use_template': False,
        'use_rna_msa': False,
        'use_tfg_guidance': False,
        'kernel_mode': 'auto',
        'low_memory': False,
        'numeric_mode': 'default',
        'cache_root': '/tmp/cache',
        'cmd': [
            'opendde', 'pred', '-i', 'input.json', '-o', 'predictions',
            '-n', checkpoint, '--use_msa', 'true', '--use_template', 'false',
            '--use_rna_msa', 'false', '--sample', '5', '--step', '200', '--cycle', '10',
            '-s', '101', '--dtype', 'bf16', '--need_atom_confidence', 'true',
        ],
        'env_overrides': {'OPENDDE_KERNEL': 'auto'},
    }


# 1. All-atom chemistry, distance_constraint, TFG constraint, and strict v2-only validation
def test_opendde_all_atom_chemistry_and_constraints_valid(tmp_path: Path, monkeypatch):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setattr(bms_paths, 'get_inputs_dir', lambda: tmp_path / 'inputs')
    params = _all_atom_params(tmp_path)
    model = opendde_chemistry.validate_chemistry(params)
    assert model is not None
    assert len(model.complex_components) == 8
    assert model.distance_constraint is not None
    assert model.constraint is not None
    opendde_chemistry.validate_component_files(params)
    with pytest.raises(ValueError, match='managed file selection'):
        opendde_chemistry.resolve_ligand_file('/etc/passwd')
    assert opendde_chemistry.validate_checkpoint_name('opendde_v2') == 'opendde_v2'
    assert opendde_chemistry.validate_checkpoint_name('opendde_v2_co') == 'opendde_v2_co'


@pytest.mark.parametrize('bad_ckpt', ['opendde_v1', 'opendde', 'opendde_abag', 'opendde_v1.pt', 'v1_beta', 'protenix'])
def test_opendde_rejects_v1_checkpoints_everywhere(bad_ckpt: str):
    with pytest.raises(ValueError):
        opendde_chemistry.validate_checkpoint_name(bad_ckpt)


def test_opendde_distance_constraint_validation_bounds():
    # > 32 A rejected
    with pytest.raises(Exception):
        opendde_chemistry.validate_chemistry({
            'complex_components': [{'type': 'protein', 'sequence': 'MKTAY'}, {'type': 'protein', 'sequence': 'ACDEF'}],
            'distance_constraint': {'site': [{'source': [{'entity': 1}], 'site': [{'entity': 2}], 'max_distance': 32.5}]},
        })
    # min > max rejected
    with pytest.raises(Exception):
        opendde_chemistry.validate_chemistry({
            'complex_components': [{'type': 'protein', 'sequence': 'MKTAY'}, {'type': 'protein', 'sequence': 'ACDEF'}],
            'distance_constraint': {'pair': [{'left': [{'entity': 1}], 'right': [{'entity': 2}], 'min_distance': 12.0, 'max_distance': 8.0}]},
        })
    # Empty distance_constraint rejected
    with pytest.raises(Exception):
        opendde_chemistry.validate_chemistry({
            'complex_components': [{'type': 'protein', 'sequence': 'MKTAY'}],
            'distance_constraint': {},
        })


def test_opendde_tfg_constraint_validation_rules():
    base = {'complex_components': [{'type': 'protein', 'sequence': 'MKTAY'}, {'type': 'protein', 'sequence': 'ACDEF'}], 'opendde_use_tfg_guidance': True}
    # Valid contact constraint
    valid_contact = {**base, 'constraint': {'contact': [{'entity1': 1, 'position1': 1, 'entity2': 2, 'position2': 2, 'min_distance': 3.5, 'max_distance': 8.0}]}}
    assert opendde_chemistry.validate_chemistry(valid_contact) is not None
    # Cannot combine contact and epitope
    both = {
        **base,
        'constraint': {
            'movable_chains': ['A'],
            'contact': [{'entity1': 1, 'position1': 1, 'entity2': 2, 'position2': 2}],
            'epitope': {'residues': [{'entity': 2, 'copy': 1, 'position': 2}]},
        },
    }
    with pytest.raises(Exception):
        opendde_chemistry.validate_chemistry(both)
    # Epitope requires movable_chains
    no_movable = {**base, 'constraint': {'epitope': {'residues': [{'entity': 2, 'copy': 1, 'position': 2}]}}}
    with pytest.raises(Exception):
        opendde_chemistry.validate_chemistry(no_movable)
    # Epitope requires opendde_use_tfg_guidance=True
    no_tfg = {
        'complex_components': base['complex_components'],
        'opendde_use_tfg_guidance': False,
        'constraint': {'movable_chains': ['A'], 'epitope': {'residues': [{'entity': 2, 'copy': 1, 'position': 2}]}},
    }
    with pytest.raises(Exception):
        opendde_chemistry.validate_chemistry(no_tfg)


# 2. Schemas, templates, and native contracts
def test_opendde_schemas_templates_and_process_contracts():
    schema = structure_native_schemas.parameter_schema('opendde')
    assert schema['$schema'] == 'https://json-schema.org/draft/2020-12/schema'
    assert schema['properties']['opendde_checkpoint']['enum'] == ['opendde_v2', 'opendde_v2_co']
    assert 'distance_constraint' in schema['properties']
    assert 'constraint' in schema['properties']

    tpl = yaml.safe_load((API_ROOT / 'config/templates/structure_prediction.yaml').read_text(encoding='utf-8'))
    pm = next(p for p in tpl['user_params'] if p['name'] == 'pred_method')
    assert 'opendde' in pm['enum']
    ckpt = next(p for p in tpl['user_params'] if p['name'] == 'opendde_checkpoint')
    assert ckpt['enum'] == ['opendde_v2', 'opendde_v2_co']
    assert ckpt['condition'] == {'param': 'pred_method', 'values': ['opendde']}
    msa_backend = next(p for p in tpl['user_params'] if p['name'] == 'opendde_msa_backend')
    assert 'local' not in msa_backend['enum']

    nf_schema = json.loads((REPO_ROOT / 'nextflow_schema.json').read_text(encoding='utf-8'))
    assert 'opendde_parameters' in nf_schema['definitions']
    assert {'$ref': '#/definitions/opendde_parameters'} in nf_schema['allOf']
    od_props = nf_schema['definitions']['opendde_parameters']['properties']
    assert od_props['opendde_checkpoint']['enum'] == ['opendde_v2', 'opendde_v2_co']
    assert 'local' not in od_props['opendde_msa_backend']['enum']

    for proc in ('OpenDDEPredict', 'PrepOpenDDEComplex', 'OpenDDEFromComplex'):
        authority = f'modules/opendde.nf:{proc}'
        assert authority in native_components.PROCESS_CONTRACTS
        _, _, _, helpers, _ = native_components.PROCESS_CONTRACTS[authority]
        assert all((REPO_ROOT / h).is_file() for h in helpers)


# 3. Core protein execution settings resolution for OpenDDE v2
def test_opendde_execution_settings_resolution_and_v1_rejection():
    manifest = _valid_v2_manifest('opendde_v2_co')
    receipt = exec_settings.resolve_opendde_execution_settings(
        {'opendde_checkpoint': 'opendde_v2_co', 'opendde_n_sample': 5}, manifest
    )
    assert receipt['model'] == 'opendde'
    by_key = {s['key']: s for s in receipt['settings']}
    assert by_key['checkpoint']['effective'] == 'opendde_v2_co'
    assert by_key['checkpoint']['origin'] == 'request'
    assert by_key['use_template']['effective'] is False
    assert by_key['use_rna_msa']['effective'] is False

    v1_manifest = {**manifest, 'v2_only': False, 'model_version': 'opendde_v1', 'checkpoint_name': 'opendde_v1'}
    with pytest.raises(ValueError, match='v2-only'):
        exec_settings.resolve_opendde_execution_settings({}, v1_manifest)

    bad_tpl = {**manifest, 'use_template': True}
    with pytest.raises(ValueError, match='use_template'):
        exec_settings.resolve_opendde_execution_settings({}, bad_tpl)


# 4. Nextflow compilation, materialization, PrepOpenDDEComplex parity, and MSA blocker discharge
def test_nextflow_compilation_and_native_task_generation(tmp_path: Path, monkeypatch):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setattr(bms_paths, 'get_inputs_dir', lambda: tmp_path / 'inputs')
    out_dir = tmp_path / 'results' / 'job_od'
    out_dir.mkdir(parents=True)

    # Single-chain predict
    inv_seq = nextflow.compile_nextflow_invocation(
        'opendde', 'predict',
        {'sequence': 'MKTAYIAKQRQ', 'sequence_name': 'demo', 'opendde_checkpoint': 'opendde_v2', 'opendde_tfg_rigid': []},
        str(out_dir),
    )
    assert inv_seq.entrypoint == 'workflows/structure_prediction.nf'
    assert 'opendde' in inv_seq.command[inv_seq.command.index('-profile') + 1]
    assert '--opendde_tfg_rigid' not in inv_seq.command

    # All-atom complex with distance_constraint + TFG constraint + ligand FILE
    params = _all_atom_params(tmp_path)
    out_complex = tmp_path / 'results' / 'job_od_complex'
    out_complex.mkdir(parents=True)
    inv = nextflow.compile_nextflow_invocation('opendde', 'complex', params, str(out_complex))
    assert inv.entrypoint == 'workflows/complex_prediction.nf'
    inv.materialize_inputs(out_complex)
    assert (out_complex / 'complex_definition.json').is_file()
    assert (out_complex / 'opendde_distance_constraint.json').is_file()
    assert (out_complex / 'opendde_tfg_constraint.json').is_file()
    assert any(p.name.endswith('.sdf') for p in (out_complex / 'opendde_ligands').iterdir())
    assert '--opendde_distance_constraint_file' in inv.command
    assert '--opendde_tfg_constraint_file' in inv.command
    assert '--opendde_tfg_rigid' in inv.command

    # Load native OpenDDE task exactly as PrepOpenDDEComplex does
    tasks = prepare_opendde_msa.load_native_opendde_input(inv.native_parameters)
    assert len(tasks) == 1
    task = tasks[0]
    assert task['modelSeeds'] == [101]
    entity_kinds = [next(iter(item.keys())) for item in task['sequences']]
    assert entity_kinds == ['proteinChain', 'proteinChain', 'dnaSequence', 'rnaSequence', 'ligand', 'ligand', 'ion', 'ligand']
    assert task['sequences'][-1]['ligand']['ligand'].startswith('FILE_')
    assert 'covalent_bonds' in task and len(task['covalent_bonds']) == 1
    assert 'distance_constraint' in task and 'site' in task['distance_constraint'] and 'pair' in task['distance_constraint']
    assert 'constraint' in task and 'epitope' in task['constraint']

    # Reject v1, local MSA, invalid layernorm, and RNA MSA without MSA at compile time;
    # allow user-supplied templates and RNA MSA when MSA is active.
    with pytest.raises(ValueError):
        nextflow.compile_nextflow_invocation('opendde', 'predict', {'sequence': 'MKT', 'opendde_checkpoint': 'opendde_v1'}, str(out_dir))
    with pytest.raises(ValueError):
        nextflow.compile_nextflow_invocation('opendde', 'predict', {'sequence': 'MKT', 'opendde_msa_backend': 'local'}, str(out_dir))
    with pytest.raises(ValueError):
        nextflow.compile_nextflow_invocation('opendde', 'predict', {'sequence': 'MKT', 'opendde_layernorm_type': 'bogus'}, str(out_dir))
    with pytest.raises(ValueError):
        nextflow.compile_nextflow_invocation('opendde', 'predict', {'sequence': 'MKT', 'opendde_use_msa': False, 'opendde_use_rna_msa': True}, str(out_dir))
    with pytest.raises(ValueError):
        nextflow.compile_nextflow_invocation('opendde', 'predict', {'sequence': 'MKT', 'opendde_msa_backend': 'none', 'opendde_use_rna_msa': True}, str(out_dir))
    inv_opt = nextflow.compile_nextflow_invocation(
        'opendde', 'predict',
        {'sequence': 'MKT', 'opendde_use_template': True, 'opendde_use_rna_msa': True, 'opendde_layernorm_type': 'fast_layernorm'},
        str(out_dir),
    )
    assert inv_opt.native_parameters['opendde_use_template'] is True
    assert inv_opt.native_parameters['opendde_use_rna_msa'] is True
    assert inv_opt.native_parameters['opendde_layernorm_type'] == 'fast_layernorm'


# 5. Controller MSA handoff (ColabFold & Neurosnap) + plan blocker discharge
@pytest.mark.parametrize('provider', ['colabfold_api', 'neurosnap_api'])
def test_opendde_controller_msa_handoff_and_blocker_discharge(tmp_path: Path, monkeypatch, provider: str):
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    out_dir = tmp_path / 'results' / f'job_msa_{provider}'
    out_dir.mkdir(parents=True)
    seq1, seq2 = 'EVQLVESGGGLV', 'MKTAYIAKQRQ'
    params = {
        'complex_components': [
            {'id': 'a', 'type': 'protein', 'sequence': seq1},
            {'id': 'b', 'type': 'protein', 'sequence': seq2},
        ],
        'distance_constraint': {'site': [{'source': [{'entity': 1}], 'site': [{'entity': 2}], 'max_distance': 10.0}]},
        'opendde_checkpoint': 'opendde_v2',
        'opendde_use_msa': True,
        'opendde_msa_backend': provider,
        'msa_provider': provider,
        **({'colabfold_pairing_mode': 'unpaired_paired'} if provider == 'colabfold_api' else {}),
    }
    inv = nextflow.compile_nextflow_invocation('opendde', 'complex', params, str(out_dir))
    inv.materialize_inputs(out_dir)
    assert any(b.component_or_dependency_id == 'opendde:msa' for b in inv.execution_plan.metadata.blockers)

    # Stub shared provider prepare_model_msa without network
    a3m_dir = tmp_path / 'cache_a3m'
    a3m_dir.mkdir()
    expected_roles = ('unpaired', 'paired') if provider == 'colabfold_api' else ('unpaired',)
    def fake_prepare(*, sequences, params):
        arts = []
        for idx, seq in enumerate(sequences):
            for role in expected_roles:
                f = a3m_dir / f'{provider}_{idx}_{role}.a3m'
                body = f'>query\n{seq}\n>hit1\n{seq}\n'.encode('ascii')
                f.write_bytes(body)
                arts.append({
                    'chain_index': idx, 'role': role, 'path': str(f),
                    'sha256': hashlib.sha256(body).hexdigest(), 'size_bytes': len(body),
                })
        return {
            'provider': provider,
            'request_digest': 'a' * 64,
            'cache_hit': True,
            'provenance': {'provider': provider, 'database_version': 'stub-v1'},
            'artifacts': arts,
        }

    from services import msa_preparation
    monkeypatch.setattr(msa_preparation, 'prepare_model_msa', fake_prepare)

    dest = out_dir / 'prepared-msa'
    prepared = model_msa_handoff.prepare_launch_msa('opendde', params, dest, native_invocation=inv)
    assert prepared['opendde_prepared_msa_dir'] == str(dest.resolve())
    assert len(prepared['opendde_prepared_msa_sha256']) == 64

    # Bind onto invocation and verify opendde:msa blocker is discharged
    bound = nextflow._bind_protenix_msa_transport(inv, prepared)
    assert not any(b.component_or_dependency_id == 'opendde:msa' for b in bound.execution_plan.metadata.blockers)
    msa_svc = next(s for s in bound.execution_plan.metadata.external_services if s.logical_id == 'opendde:msa')
    assert msa_svc.state == 'prepared'

    # Hydrate inside worker prepare_opendde_msa and confirm distance_constraint survives
    hydrated_out = tmp_path / 'worker_hydrated.json'
    raw_in = tmp_path / 'raw_task.json'
    raw_in.write_text(json.dumps(prepare_opendde_msa.load_native_opendde_input(inv.native_parameters)), encoding='utf-8')
    rc = prepare_opendde_msa.main([
        '--prepared-inputs', str(dest),
        '--prepared-sha256', prepared['opendde_prepared_msa_sha256'],
        '--input_json', str(raw_in),
        '--output_json', str(hydrated_out),
        '--out_dir', str(tmp_path / 'worker_msa'),
        '--report_json', str(tmp_path / 'worker_report.json'),
        '--backend', provider,
    ])
    assert rc == 0
    hydrated = json.loads(hydrated_out.read_text(encoding='utf-8'))
    assert hydrated[0]['distance_constraint'] == params['distance_constraint']
    assert hydrated[0]['sequences'][0]['proteinChain']['unpairedMsaPath']
    if provider == 'colabfold_api':
        assert hydrated[0]['sequences'][0]['proteinChain']['pairedMsaPath']


def test_opendde_precomputed_msa_dir_and_no_msa_modes(tmp_path: Path):
    pre_dir = tmp_path / 'pre_msa'
    pre_dir.mkdir()
    (pre_dir / 'non_pairing.a3m').write_text('>query\nMKTAY\n>h1\nMKTAY\n', encoding='utf-8')
    (pre_dir / 'pairing.a3m').write_text('>query\nMKTAY\n>h1\nMKTAY\n', encoding='utf-8')
    payload = [{'name': 't1', 'modelSeeds': [101], 'sequences': [{'proteinChain': {'sequence': 'MKTAY', 'count': 1, 'msa': {'precomputed_msa_dir': str(pre_dir)}}}]}]
    assert prepare_opendde_msa.all_protein_chains_have_msa(payload)
    export_dir = tmp_path / 'exported'
    manifest = model_msa_handoff.export_opendde_inputs(payload, export_dir, {'opendde_msa_backend': 'colabfold_api'}, {'backend': 'supplied'})
    # Controller absolute path must not leak
    assert 'msa' not in manifest['model_input'][0]['sequences'][0]['proteinChain']
    assert len(manifest['artifacts']) == 2

    # No-MSA mode skips provider
    out_none = model_msa_handoff.prepare_launch_msa('opendde', {'sequence': 'MKTAY', 'opendde_use_msa': False}, tmp_path / 'skip')
    assert 'opendde_prepared_msa_dir' not in out_none
    # Local backend rejected
    with pytest.raises(ValueError, match='local'):
        model_msa_handoff.opendde_msa_settings({'opendde_msa_backend': 'local'})


# 6. Job submission validation (checkpoint staging + v1 + local MSA rejection)
def test_job_submission_opendde_validation(tmp_path: Path):
    assert job_submission._supports_colabfold_api_single_job('opendde', 'predict') is True
    assert job_submission._supports_colabfold_api_single_job('opendde', 'complex') is True
    weights = tmp_path / 'opendde_weights'
    (weights / 'checkpoint').mkdir(parents=True)

    # Missing checkpoint -> 422
    with pytest.raises(HTTPException) as exc:
        job_submission._validate_opendde_checkpoint_requirements('opendde', {'opendde_weights': str(weights), 'opendde_checkpoint': 'opendde_v2'})
    assert exc.value.status_code == 422

    # Stage v2 checkpoint -> passes
    (weights / 'checkpoint' / 'opendde_v2.pt').write_bytes(b'v2-stub')
    job_submission._validate_opendde_checkpoint_requirements('opendde', {'opendde_weights': str(weights), 'opendde_checkpoint': 'opendde_v2'})

    # Reject v1 -> 422
    with pytest.raises(HTTPException) as exc_v1:
        job_submission._validate_opendde_checkpoint_requirements('opendde', {'opendde_weights': str(weights), 'opendde_checkpoint': 'opendde_v1'})
    assert exc_v1.value.status_code == 422

    # Reject local MSA -> 422
    with pytest.raises(HTTPException) as exc_loc:
        job_submission._validate_opendde_checkpoint_requirements('opendde', {'opendde_weights': str(weights), 'opendde_msa_backend': 'local'})
    assert exc_loc.value.status_code == 422


# 7. Remote bundle input asset closure (Apptainer/Vast & udocker/Colab parity)
def test_remote_bundle_opendde_input_assets_and_guards(tmp_path: Path, monkeypatch):
    data_root = tmp_path / 'data'
    inputs_dir = data_root / 'inputs'
    results_dir = data_root / 'results'
    weights_root = data_root / 'weights'
    container_dir = data_root / 'containers'
    for d in (inputs_dir, results_dir, weights_root, container_dir):
        d.mkdir(parents=True)
    monkeypatch.setenv('BMS_DATA', str(data_root))
    monkeypatch.setattr(remote_bundle, 'get_data_root', lambda: data_root)
    monkeypatch.setattr(remote_bundle, 'get_inputs_dir', lambda: inputs_dir)
    monkeypatch.setattr(bms_paths, 'get_inputs_dir', lambda: inputs_dir)
    monkeypatch.setattr(remote_bundle, 'get_results_dir', lambda: results_dir)
    monkeypatch.setenv('BMS_WEIGHTS', str(weights_root))
    monkeypatch.setattr(bms_paths, 'get_weights_root', lambda: weights_root)
    monkeypatch.setattr(bms_paths, 'get_container_dir', lambda: container_dir)
    monkeypatch.setattr(remote_bundle, 'get_weights_root', lambda: weights_root)
    monkeypatch.setattr(remote_bundle, 'get_container_dir', lambda: container_dir)

    out_dir = results_dir / 'job_remote_od'
    out_dir.mkdir(parents=True)
    params = _all_atom_params(data_root)
    inv = nextflow.compile_nextflow_invocation('opendde', 'complex', params, str(out_dir))
    inv.materialize_inputs(out_dir)

    # Create valid prepared MSA dir under out_dir
    prep_dir = out_dir / 'prepared-msa'
    prep_dir.mkdir()
    manifest_bytes = json.dumps({'schema': 'bms.msa-inputs.v1', 'artifacts': [], 'model_input': []}).encode('utf-8')
    (prep_dir / 'msa-inputs.json').write_bytes(manifest_bytes)
    sha = hashlib.sha256(manifest_bytes).hexdigest()

    bundle_params = {
        **{k: v for k, v in inv.native_parameters.items() if k not in ('msa_local_db', 'api_python')},
        'opendde_prepared_msa_dir': str(prep_dir),
        'opendde_prepared_msa_sha256': sha,
    }
    rt_paths = {weights_root.resolve(), container_dir.resolve()}
    refs = []
    assets = remote_bundle._input_assets(
        bundle_params,
        native_invocation=inv,
        repo_root=REPO_ROOT,
        runtime_paths=rt_paths,
        output_dir=out_dir,
        references=refs,
    )
    asset_paths = {p.resolve() for p, _ in assets}
    assert prep_dir.resolve() in asset_paths
    assert (out_dir / 'complex_definition.json').resolve() in asset_paths
    assert (out_dir / 'opendde_distance_constraint.json').resolve() in asset_paths
    assert (out_dir / 'opendde_tfg_constraint.json').resolve() in asset_paths
    # Nested staged ligand .sdf discovered and included for Vast + Colab transfer
    staged_sdfs = list((out_dir / 'opendde_ligands').glob('*.sdf'))
    assert staged_sdfs and staged_sdfs[0].resolve() in asset_paths

    # Tampered prepared MSA sha256 fails closed
    with pytest.raises(remote_bundle.RemoteBundleError, match='digest mismatch'):
        remote_bundle._input_assets(
            {**bundle_params, 'opendde_prepared_msa_sha256': '0' * 64},
            native_invocation=inv,
            repo_root=REPO_ROOT,
            runtime_paths=rt_paths,
            output_dir=out_dir,
        )


# 8. End-to-end publication, SQLite ingestion, and scientific consumer verification
def test_opendde_publication_ingestion_and_scientific_consumer(tmp_path: Path, monkeypatch):
    async def _run():
        monkeypatch.setenv('BMS_DATA', str(tmp_path))
        job_dir = tmp_path / 'job_pub'
        raw_preds = tmp_path / 'task_work' / 'predictions'
        cif_path = raw_preds / 'complex' / 'seed_101' / 'predictions' / 'complex_sample_0.cif'
        cif_path.parent.mkdir(parents=True)
        cif_bytes, full_bytes, summary_bytes = _mixed_all_atom_outputs()
        cif_path.write_bytes(cif_bytes)
        names = prepare_opendde_msa.opendde_confidence_names(cif_path.name)
        cif_path.with_name(names['metrics']).write_bytes(summary_bytes)
        cif_path.with_name(names['pae']).write_bytes(full_bytes)

        # Write OpenDDE v2 producer publication (same CLI contract as modules/opendde.nf)
        pub_rc = prepare_opendde_msa.main([
            '--write-publication',
            '--predictions-root', str(raw_preds),
            '--producer-sample', 'complex',
            '--publication-dir', str(job_dir / 'run' / 'opendde' / 'producer'),
            '--published-structure-root', 'pdb_files/predictions',
            '--structure-publication-dir', str(job_dir / 'pdb_files' / 'predictions'),
            '--output', str(tmp_path / 'task_work' / 'producer_candidates.json'),
        ])
        assert pub_rc == 0

        # Write valid OpenDDE v2 run manifest
        manifest_dir = job_dir / 'run' / 'opendde_complex'
        manifest_dir.mkdir(parents=True)
        (manifest_dir / 'opendde_run_manifest.json').write_text(
            json.dumps(_valid_v2_manifest('opendde_v2_co'), indent=2), encoding='utf-8'
        )

        engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(engine, expire_on_commit=False)

        async with Session() as session:
            job = Job(
                id='11111111-2222-3333-4444-555555555555',
                name='opendde_test',
                model_id='opendde',
                mode='complex',
                status='completed',
                params={'pred_method': 'opendde', 'opendde_checkpoint': 'opendde_v2_co'},
                output_dir=str(job_dir),
                provenance={'core_protein_requested_params': {'opendde_checkpoint': 'opendde_v2_co'}},
            )
            session.add(job)
            await session.commit()

            count = await result_ingester.ingest_job_results(job.id, str(job_dir), session)
            assert count == 1

            refreshed_job = await session.scalar(select(Job).where(Job.id == job.id))
            designs = list((await session.execute(select(Design).where(Design.job_id == job.id))).scalars())
            assert len(designs) == 1
            design = designs[0]
            assert design.producer_model_id == 'opendde'
            assert design.name.startswith('opendde_')
            assert design.plddt_overall == pytest.approx(89.0)
            assert design.ptm == pytest.approx(0.88)
            assert design.iptm == pytest.approx(0.81)
            assert design.conf_score == pytest.approx(0.84)
            assert design.complex_ipde == pytest.approx(1.45)
            assert refreshed_job.provenance['opendde_v2_provenance']['checkpoint_name'] == 'opendde_v2_co'
            assert refreshed_job.provenance['opendde_v2_provenance']['v2_only'] is True
            assert refreshed_job.provenance['opendde_v2_provenance']['weights_license'] == 'OpenDDE-v2 Community License'
            assert 'opendde_primary_publication' in refreshed_job.provenance
            assert 'core_protein_execution_settings' in refreshed_job.provenance

            # Scientific consumer verification
            selected = consumer.verify_publication(refreshed_job, design, job_dir)
            assert selected['producer_version'] == consumer.PINNED_PRODUCER
            assert len(selected['native']['atom_values']) == 9
            assert len(selected['native']['pae']) == 6

            scalars = await consumer.verified_scalar_metrics(design, session)
            by_metric = {r['metric_key']: r for r in scalars}
            assert by_metric['plddt']['state'] == 'ok' and by_metric['plddt']['value'] == pytest.approx(89.0)
            assert by_metric['pb_ranking_score']['state'] == 'ok' and by_metric['pb_ranking_score']['value'] == pytest.approx(0.86)
            assert by_metric['has_clash']['state'] == 'ok' and by_metric['has_clash']['value'] == pytest.approx(0.0)
            assert by_metric['disorder']['state'] == 'ok' and by_metric['disorder']['value'] == pytest.approx(0.04)

            atom_metric = await consumer.compute_persisted_native_metric(design, 'residue_plddt', session)
            assert atom_metric.status == 'ok' and atom_metric.metric == 'atom_plddt'
            chain_metric = await consumer.compute_persisted_native_metric(design, 'chain_metrics', session)
            assert chain_metric.status == 'ok' and len(chain_metric.chain_index_map) == 4
            pae_payload, pae_meta, _ = await consumer.compute_persisted_pae(design, {'max_size': 300}, session)
            assert pae_meta['status'] == 'ok' and pae_payload['size'] == 6
            doc = await consumer.scientific_document(design, session)
            assert doc is not None and doc.sourceKind == 'mmcif'

            # Tampering published CIF fails closed
            from services.storage_paths import resolve_storage_path
            resolved_pdb = resolve_storage_path(design.pdb_path)
            resolved_pdb.write_bytes(cif_bytes + b'\n# tampered\n')
            with pytest.raises(ValueError, match='changed native publication artifact'):
                consumer.verify_publication(refreshed_job, design, job_dir)

            # v1 provenance fails closed
            resolved_pdb.write_bytes(cif_bytes)
            refreshed_job.provenance = {
                **refreshed_job.provenance,
                'opendde_v2_provenance': {'v2_only': False, 'model_version': 'opendde_v1', 'checkpoint_name': 'opendde_v1'},
            }
            with pytest.raises(ValueError, match='v1'):
                consumer.verify_publication(refreshed_job, design, job_dir)
        await engine.dispose()

    asyncio.run(_run())


@pytest.mark.parametrize('backend', ['apptainer', 'udocker'])
def test_remote_bundle_opendde_vast_and_colab_guards(tmp_path: Path, monkeypatch, backend: str):
    data_root = tmp_path / 'data'
    for sub in ('inputs', 'results', 'weights', 'containers'):
        (data_root / sub).mkdir(parents=True)
    out_dir = data_root / 'results' / f'job_{backend}'
    out_dir.mkdir(parents=True)
    monkeypatch.setenv('BMS_DATA', str(data_root))
    monkeypatch.setattr(bms_paths, 'get_inputs_dir', lambda: data_root / 'inputs')
    monkeypatch.setattr(remote_bundle, 'get_data_root', lambda: data_root)
    monkeypatch.setattr(remote_bundle, 'get_inputs_dir', lambda: data_root / 'inputs')
    monkeypatch.setattr(remote_bundle, 'get_results_dir', lambda: data_root / 'results')
    monkeypatch.setattr(remote_bundle, 'get_weights_root', lambda: data_root / 'weights')
    monkeypatch.setattr(remote_bundle, 'get_container_dir', lambda: data_root / 'containers')

    inv = nextflow.compile_nextflow_invocation(
        'opendde', 'predict',
        {'sequence': 'MKTAYIAKQRQ', 'opendde_checkpoint': 'opendde_v2', 'opendde_use_msa': True},
        str(out_dir),
    )
    inv.materialize_inputs(out_dir)
    target_caps = {}
    if backend == 'udocker':
        target_caps = {
            'critical_runtime_binding': {
                'environment': {'BMS_CONTAINER_BACKEND': 'udocker', 'BMS_NEXTFLOW_EXECUTABLE': '/remote/nf'},
                'paths': {'nextflow_container': '/remote/nf.sif', 'nextflow': '/remote/nf', 'python': '/remote/support/venv/bin/python'},
            }
        }
    rev, tree = 'a' * 40, 'b' * 40
    monkeypatch.setattr(remote_bundle, 'current_source_identity', lambda root: (rev, tree))
    monkeypatch.setattr(remote_bundle, '_git', lambda root, *args: tree)
    monkeypatch.setattr(remote_bundle, '_staged_source_archive', lambda root, data_root, r, sroot, extract=False: 'c' * 64)
    from dataclasses import replace as dc_replace
    from component_runtime import SourceIdentity
    inv = dc_replace(inv, source_identity=SourceIdentity(rev, tree))
    fake_target = SimpleNamespace(capabilities=target_caps, remote_root='/remote')
    fake_job = Job(
        id='aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
        name='od_remote_guard',
        model_id='opendde',
        mode='predict',
        output_dir=str(out_dir),
        execution_source_revision=rev,
        execution_source_tree=tree,
        provenance={},
    )

    monkeypatch.setattr(
        remote_bundle, 'compile_remote_dependencies',
        lambda mid, mode, cmd, native_invocation=None: (list(cmd), dict(inv.native_parameters)),
    )
    with pytest.raises(remote_bundle.RemoteBundleError, match='Controller-prepared OpenDDE MSA inputs are required'):
        remote_bundle.prepare_remote_bundle(
            job=fake_job, target=fake_target, command=list(inv.command),
            native_invocation=inv, attempt_id='11111111-1111-4111-8111-111111111111',
        )

    # Also reject opendde_v1 before bundling
    monkeypatch.setattr(
        remote_bundle, 'compile_remote_dependencies',
        lambda mid, mode, cmd, native_invocation=None: (list(cmd), {**inv.native_parameters, 'opendde_checkpoint': 'opendde_v1'}),
    )
    with pytest.raises(remote_bundle.RemoteBundleError, match='v1'):
        remote_bundle.prepare_remote_bundle(
            job=fake_job, target=fake_target, command=list(inv.command),
            native_invocation=inv, attempt_id='22222222-2222-4222-8222-222222222222',
        )

    # Also reject local MSA backend before bundling
    monkeypatch.setattr(
        remote_bundle, 'compile_remote_dependencies',
        lambda mid, mode, cmd, native_invocation=None: (list(cmd), {**inv.native_parameters, 'opendde_msa_backend': 'local'}),
    )
    with pytest.raises(remote_bundle.RemoteBundleError, match='local'):
        remote_bundle.prepare_remote_bundle(
            job=fake_job, target=fake_target, command=list(inv.command),
            native_invocation=inv, attempt_id='33333333-3333-4333-8333-333333333333',
        )


# 9. Typed single-sequence publication preserves non-null producer_rank across multi-sample output
def test_opendde_typed_single_sequence_publication_preserves_producer_rank(tmp_path: Path):
    import base64

    raw_preds = tmp_path / 'task_work' / 'predictions'
    pred_dir = raw_preds / 'seq_alpha' / 'seed_101' / 'predictions'
    pred_dir.mkdir(parents=True)
    cif_bytes, full_bytes, summary_bytes = _mixed_all_atom_outputs()
    for rank in (0, 1):
        cif_path = pred_dir / f'seq_alpha_sample_{rank}.cif'
        cif_path.write_bytes(cif_bytes + f'\n# rank {rank}\n'.encode('utf-8'))
        names = prepare_opendde_msa.opendde_confidence_names(cif_path.name)
        cif_path.with_name(names['metrics']).write_bytes(summary_bytes)
        cif_path.with_name(names['pae']).write_bytes(full_bytes)

    run_manifest = tmp_path / 'task_work' / 'opendde_run_manifest.json'
    run_manifest.write_text(json.dumps(_valid_v2_manifest('opendde_v2'), indent=2), encoding='utf-8')

    seq_meta = {
        'producer_artifact_id': 'seq_alpha',
        'producer_artifact_key': 'seq_alpha',
        'producer_sample': 'seq_alpha',
        'producer_sequence': 'MKTAYIAKQRQ',
        'producer_fold': 0,
        'producer_rank': None,
        'producer_submission_id': 'sub-1',
        'producer_submission_name': 'seq_alpha',
        'original_submission_identity': 'seq_alpha',
    }
    seq_meta_b64 = base64.b64encode(json.dumps(seq_meta).encode('utf-8')).decode('ascii')
    pub_dir = tmp_path / 'out' / 'run' / 'opendde' / 'producer'
    struct_dir = tmp_path / 'out' / 'pdb_files' / 'predictions'
    out_manifest = tmp_path / 'task_work' / 'producer_candidates.json'

    rc = prepare_opendde_msa.main([
        '--write-publication',
        '--predictions-root', str(raw_preds),
        '--sequence-metadata-base64', seq_meta_b64,
        '--publication-dir', str(pub_dir),
        '--published-structure-root', 'pdb_files/predictions',
        '--structure-publication-dir', str(struct_dir),
        '--run-manifest', str(run_manifest),
        '--output', str(out_manifest),
    ])
    assert rc == 0
    written = json.loads(out_manifest.read_text(encoding='utf-8'))
    assert written['schema_name'] == 'sequence_structure_producer_candidates'
    ranks = [item['producer_rank'] for item in written['candidates']]
    assert ranks == [0, 1]
    pub_dirs = list(pub_dir.iterdir())
    assert len(pub_dirs) == 1
    copied_manifest = pub_dirs[0] / 'opendde_run_manifest.json'
    assert copied_manifest.is_file()
    assert copied_manifest.read_bytes() == run_manifest.read_bytes()


# 10. Multi-task batch ingestion preserves distinct per-task execution receipts
@pytest.mark.parametrize('layout', ['producer_digest', 'tasks_dir'])
def test_opendde_multi_task_batch_ingestion_preserves_distinct_receipts(
    tmp_path: Path, monkeypatch, layout: str
):
    import base64

    async def _run():
        monkeypatch.setenv('BMS_DATA', str(tmp_path))
        job_dir = tmp_path / f'job_batch_{layout}'
        cif_bytes, full_bytes, summary_bytes = _mixed_all_atom_outputs()
        pub_dir = job_dir / 'run' / 'opendde' / 'producer'
        struct_dir = job_dir / 'pdb_files' / 'predictions'

        task_specs = [('seq_alpha', '101'), ('seq_beta', '202')]
        for task_name, seed in task_specs:
            task_work = tmp_path / f'work_{layout}_{task_name}'
            pred_dir = task_work / 'predictions' / task_name / f'seed_{seed}' / 'predictions'
            pred_dir.mkdir(parents=True)
            cif_path = pred_dir / f'{task_name}_sample_0.cif'
            cif_path.write_bytes(cif_bytes + f'\n# {task_name}\n'.encode('utf-8'))
            names = prepare_opendde_msa.opendde_confidence_names(cif_path.name)
            cif_path.with_name(names['metrics']).write_bytes(summary_bytes)
            cif_path.with_name(names['pae']).write_bytes(full_bytes)

            manifest_payload = _valid_v2_manifest('opendde_v2')
            manifest_payload['cmd'] = [
                'opendde', 'pred', '-i', f'{task_name}.json', '-o', 'predictions',
                '-n', 'opendde_v2', '--use_msa', 'true', '--use_template', 'false',
                '--use_rna_msa', 'false', '--sample', '1', '--step', '200', '--cycle', '10',
                '-s', seed, '--dtype', 'bf16', '--need_atom_confidence', 'true',
            ]
            task_manifest = task_work / 'opendde_run_manifest.json'
            task_manifest.write_text(json.dumps(manifest_payload, indent=2), encoding='utf-8')

            seq_meta = {
                'producer_artifact_id': task_name,
                'producer_artifact_key': task_name,
                'producer_sample': task_name,
                'producer_sequence': 'MKTAYIAKQRQ',
                'producer_fold': 0,
                'producer_rank': None,
                'producer_submission_id': f'sub-{task_name}',
                'producer_submission_name': task_name,
                'original_submission_identity': task_name,
            }
            cli = [
                '--write-publication',
                '--predictions-root', str(task_work / 'predictions'),
                '--sequence-metadata-base64', base64.b64encode(json.dumps(seq_meta).encode('utf-8')).decode('ascii'),
                '--publication-dir', str(pub_dir),
                '--published-structure-root', 'pdb_files/predictions',
                '--structure-publication-dir', str(struct_dir),
                '--output', str(task_work / 'producer_candidates.json'),
            ]
            if layout == 'producer_digest':
                cli.extend(['--run-manifest', str(task_manifest)])
            assert prepare_opendde_msa.main(cli) == 0

            # Also populate tasks/<task_name>/opendde_run_manifest.json and overwritten legacy top-level manifest
            task_dest = job_dir / 'run' / 'opendde' / 'tasks' / task_name / 'opendde_run_manifest.json'
            task_dest.parent.mkdir(parents=True, exist_ok=True)
            task_dest.write_bytes(task_manifest.read_bytes())
            legacy_dest = job_dir / 'run' / 'opendde' / 'opendde_run_manifest.json'
            legacy_dest.parent.mkdir(parents=True, exist_ok=True)
            legacy_dest.write_bytes(task_manifest.read_bytes())

        engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(engine, expire_on_commit=False)

        async with Session() as session:
            job = Job(
                id=f'22222222-3333-4444-5555-66666666666{0 if layout == "producer_digest" else 1}',
                name=f'opendde_batch_{layout}',
                model_id='opendde',
                mode='predict',
                status='completed',
                params={'pred_method': 'opendde', 'opendde_checkpoint': 'opendde_v2'},
                output_dir=str(job_dir),
                provenance={'core_protein_requested_params': {'opendde_checkpoint': 'opendde_v2'}},
            )
            session.add(job)
            await session.commit()

            count = await result_ingester.ingest_job_results(job.id, str(job_dir), session)
            assert count == 2

            refreshed_job = await session.scalar(select(Job).where(Job.id == job.id))
            designs = list((await session.execute(select(Design).where(Design.job_id == job.id))).scalars())
            assert len(designs) == 2

            job_receipts = refreshed_job.provenance[exec_settings.KEY]
            assert len(job_receipts) == 2
            job_shas = {r['artifact']['sha256'] for r in job_receipts}
            assert len(job_shas) == 2
            verified = exec_settings.verify_receipts(refreshed_job)
            assert verified.status == 'ok' and len(verified.receipts) == 2

            by_sample = {d.provenance['native_producer']['producer_sample']: d for d in designs}
            assert set(by_sample) == {'seq_alpha', 'seq_beta'}
            for task_name, expected_seed in task_specs:
                design = by_sample[task_name]
                assert design.provenance['native_producer']['producer_rank'] == 0
                d_receipts = design.confidence_metrics[exec_settings.KEY]
                assert len(d_receipts) == 1
                settings_map = {s['key']: s['effective'] for s in d_receipts[0]['receipt']['settings']}
                assert settings_map['seeds'] == expected_seed
            assert (
                by_sample['seq_alpha'].confidence_metrics[exec_settings.KEY][0]['artifact']['sha256']
                != by_sample['seq_beta'].confidence_metrics[exec_settings.KEY][0]['artifact']['sha256']
            )
        await engine.dispose()

    asyncio.run(_run())


def test_opendde_co_job_retains_manifest_provenance_and_producer_model_id(tmp_path: Path, monkeypatch):
    async def _run():
        monkeypatch.setenv('BMS_DATA', str(tmp_path))
        job_dir = tmp_path / 'job_co'
        co_manifest = job_dir / 'collected' / 'protein_cad_native' / 'opendde_run_manifest.json'
        co_manifest.parent.mkdir(parents=True)
        co_manifest.write_text(json.dumps(_valid_v2_manifest('opendde_v2_co'), indent=2), encoding='utf-8')

        # Exercise generic loose-file fallback with summary+cif under pdb_files/predictions
        pred_dir = job_dir / 'pdb_files' / 'predictions' / 'co_design_0'
        pred_dir.mkdir(parents=True)
        cif_bytes, _full_bytes, summary_bytes = _mixed_all_atom_outputs()
        (pred_dir / 'co_design_0_sample_0.cif').write_bytes(cif_bytes)
        (pred_dir / 'co_design_0_summary_confidence_sample_0.json').write_bytes(summary_bytes)

        engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(engine, expire_on_commit=False)

        async with Session() as session:
            job = Job(
                id='33333333-4444-5555-6666-777777777777',
                name='opendde_co_test',
                model_id='protein_modification_experimental',
                mode='de_novo_design',
                status='completed',
                params={'generator': 'opendde_co', 'opendde_checkpoint': 'opendde_v2_co'},
                output_dir=str(job_dir),
                provenance={'core_protein_requested_params': {'opendde_checkpoint': 'opendde_v2_co'}},
            )
            session.add(job)
            await session.commit()

            count = await result_ingester.ingest_job_results(job.id, str(job_dir), session)
            assert count == 1
            refreshed_job = await session.scalar(select(Job).where(Job.id == job.id))
            designs = list((await session.execute(select(Design).where(Design.job_id == job.id))).scalars())
            assert len(designs) == 1
            assert designs[0].producer_model_id == 'opendde'
            assert designs[0].name.startswith('opendde_')
            assert refreshed_job.provenance['opendde_v2_provenance']['checkpoint_name'] == 'opendde_v2_co'
            assert refreshed_job.provenance['opendde_v2_provenance']['v2_only'] is True
            verified = exec_settings.verify_receipts(refreshed_job)
            assert verified.status == 'ok' and len(verified.receipts) == 1
        await engine.dispose()

    asyncio.run(_run())


# 11. Project Hub capability exposes protein.structure_prediction.opendde_v2
def test_protein_project_capabilities_exposes_opendde_v2():
    from services import protein_project_capabilities as ppc

    full_inventory = ppc.protein_capability_inventory(project_ready_only=False)
    ready_inventory = ppc.protein_capability_inventory(project_ready_only=True)
    assert any(c['capability_id'] == 'protein.structure_prediction.opendde_v2' for c in full_inventory['capabilities'])
    ready_entry = next(
        c for c in ready_inventory['capabilities']
        if c['capability_id'] == 'protein.structure_prediction.opendde_v2'
    )
    assert ready_entry['state'] == 'ready'
    assert ready_entry['adapter_id'] == 'bms.core-job.opendde.adapter.v1'
    assert ready_entry['setup_destination'] == '/submit?template=structure_prediction&pred_method=opendde'

    record = ppc.protein_capability_record('protein.structure_prediction.opendde_v2')
    assert record['project_setup_state'] == 'ready'
    assert record['workflow_adapter_id'] == 'bms.core-job.opendde.adapter.v1'
    assert record['allowed_model_modes'] == [{'model_id': 'opendde', 'mode': 'predict'}]

    schema = ppc.protein_parameter_schema('protein.structure_prediction.opendde_v2')
    props = schema['properties']
    for field in (
        'opendde_checkpoint', 'opendde_use_msa', 'opendde_msa_backend',
        'opendde_seeds', 'opendde_n_sample', 'opendde_n_step', 'opendde_n_cycle', 'opendde_dtype',
    ):
        assert field in props
    assert props['opendde_checkpoint']['enum'] == ['opendde_v2', 'opendde_v2_co']
    assert props['opendde_msa_backend']['enum'] == ['auto', 'neurosnap_api', 'colabfold_api', 'none']
    assert 'local' not in props['opendde_msa_backend']['enum']
    assert props['opendde_dtype']['enum'] == ['bf16', 'fp32']

    setup_schema = ppc.protein_setup_parameter_schema('protein.structure_prediction.opendde_v2')
    assert setup_schema.get('x-bms-native-editor-draft') is True
    assert setup_schema['properties']['editor_state']['default']['pred_method'] == 'opendde'


# 12. OpenDDEFromComplex Resequence plr_validator_suite_active isolation contract
def test_opendde_from_complex_plr_validator_suite_isolation_contract():
    expected_error_strategy = (
        "errorStrategy { params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'ignore' : 'terminate' }"
    )
    contract = native_components.PROCESS_CONTRACTS['modules/opendde.nf:OpenDDEFromComplex']
    assert expected_error_strategy in contract[4]

    nf_text = (REPO_ROOT / 'modules' / 'opendde.nf').read_text(encoding='utf-8')
    complex_body = nf_text.split('process OpenDDEFromComplex {', 1)[1]
    assert expected_error_strategy in complex_body
    assert "'validation/opendde_v2/' + input_sample.candidate_id" in complex_body
    assert '--generated-service opendde:generated_msa' in complex_body
    assert '--run-manifest opendde_run_manifest.json' in complex_body
    assert 'run/opendde_complex/tasks/' in complex_body

    predict_body = nf_text.split('process OpenDDEPredict {', 1)[1].split('process PrepOpenDDEComplex {', 1)[0]
    assert 'run/opendde/tasks/' in predict_body
    assert 'msa/opendde_tasks' in predict_body
    assert '--run-manifest opendde_run_manifest.json' in predict_body
