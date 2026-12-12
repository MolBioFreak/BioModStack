"""Offline tests for OpenDDE v2 Refolding & Downstream Validators (Slice 3)."""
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

import align_opendde
import prep_opendde_batch
import prepare_protein_local_validator_input as plr_prep
from model_registry import ModelRegistry
from services import plr_validator_scores, plr_workflow_results, resequence_settings


SAMPLE_BINDER_PDB = '''ATOM      1  N   ALA H   1       0.000   0.000   0.000  1.00 85.00           N
ATOM      2  CA  ALA H   1       1.458   0.000   0.000  1.00 85.00           C
ATOM      3  C   ALA H   1       2.009   1.420   0.000  1.00 85.00           C
ATOM      4  O   ALA H   1       1.251   2.390   0.000  1.00 85.00           O
ATOM      5  N   GLY H   2       3.320   1.540   0.000  1.00 86.00           N
ATOM      6  CA  GLY H   2       3.960   2.840   0.500  1.00 86.00           C
ATOM      7  C   GLY H   2       5.470   2.760   0.500  1.00 86.00           C
ATOM      8  O   GLY H   2       6.060   1.690   0.500  1.00 86.00           O
ATOM      9  N   SER H   3       6.100   3.900   0.200  1.00 87.00           N
ATOM     10  CA  SER H   3       7.550   4.000   1.200  1.00 87.00           C
ATOM     11  C   SER H   3       8.200   5.350   1.000  1.00 87.00           C
ATOM     12  O   SER H   3       7.600   6.400   1.000  1.00 87.00           O
ATOM     13  N   LEU H   4       9.500   5.300   0.800  1.00 88.00           N
ATOM     14  CA  LEU H   4      10.300   6.500   0.000  1.00 88.00           C
ATOM     15  C   LEU H   4      11.750   6.200   0.200  1.00 88.00           C
ATOM     16  O   LEU H   4      12.200   5.100   0.500  1.00 88.00           O
TER
ATOM     17  N   MET T   1      20.000   0.000   0.000  1.00 90.00           N
ATOM     18  CA  MET T   1      21.458   0.000   0.000  1.00 90.00           C
ATOM     19  C   MET T   1      22.009   1.420   0.000  1.00 90.00           C
ATOM     20  O   MET T   1      21.251   2.390   0.000  1.00 90.00           O
ATOM     21  N   VAL T   2      23.320   1.540   0.000  1.00 91.00           N
ATOM     22  CA  VAL T   2      23.960   2.840   0.500  1.00 91.00           C
ATOM     23  C   VAL T   2      25.470   2.760   0.500  1.00 91.00           C
ATOM     24  O   VAL T   2      26.060   1.690   0.500  1.00 91.00           O
ATOM     25  N   ILE T   3      26.100   3.900   0.200  1.00 92.00           N
ATOM     26  CA  ILE T   3      27.550   4.000   1.200  1.00 92.00           C
ATOM     27  C   ILE T   3      28.200   5.350   1.000  1.00 92.00           C
ATOM     28  O   ILE T   3      27.600   6.400   1.000  1.00 92.00           O
ATOM     29  N   THR T   4      29.500   5.300   0.800  1.00 93.00           N
ATOM     30  CA  THR T   4      30.300   6.500   0.000  1.00 93.00           C
ATOM     31  C   THR T   4      31.750   6.200   0.200  1.00 93.00           C
ATOM     32  O   THR T   4      32.200   5.100   0.500  1.00 93.00           O
END
'''

SAMPLE_PRED_CIF = '''data_pred
#
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.auth_seq_id
_atom_site.auth_comp_id
_atom_site.auth_asym_id
_atom_site.auth_atom_id
_atom_site.pdbx_PDB_model_num
ATOM 1  N N  . ALA A 1 1 . 0.000  0.000 0.000 1.0 88.0 1 ALA A N  1
ATOM 2  C CA . ALA A 1 1 . 1.458  0.000 0.000 1.0 88.0 1 ALA A CA 1
ATOM 3  C C  . ALA A 1 1 . 2.009  1.420 0.000 1.0 88.0 1 ALA A C  1
ATOM 4  O O  . ALA A 1 1 . 1.251  2.390 0.000 1.0 88.0 1 ALA A O  1
ATOM 5  N N  . GLY A 1 2 . 3.320  1.540 0.000 1.0 89.0 2 GLY A N  1
ATOM 6  C CA . GLY A 1 2 . 3.960  2.840 0.500 1.0 89.0 2 GLY A CA 1
ATOM 7  C C  . GLY A 1 2 . 5.470  2.760 0.500 1.0 89.0 2 GLY A C  1
ATOM 8  O O  . GLY A 1 2 . 6.060  1.690 0.500 1.0 89.0 2 GLY A O  1
ATOM 9  N N  . SER A 1 3 . 6.100  3.900 0.200 1.0 89.0 3 SER A N  1
ATOM 10 C CA . SER A 1 3 . 7.550  4.000 1.200 1.0 89.0 3 SER A CA 1
ATOM 11 C C  . SER A 1 3 . 8.200  5.350 1.000 1.0 89.0 3 SER A C  1
ATOM 12 O O  . SER A 1 3 . 7.600  6.400 1.000 1.0 89.0 3 SER A O  1
ATOM 13 N N  . LEU A 1 4 . 9.500  5.300 0.800 1.0 90.0 4 LEU A N  1
ATOM 14 C CA . LEU A 1 4 . 10.300 6.500 0.000 1.0 90.0 4 LEU A CA 1
ATOM 15 C C  . LEU A 1 4 . 11.750 6.200 0.200 1.0 90.0 4 LEU A C  1
ATOM 16 O O  . LEU A 1 4 . 12.200 5.100 0.500 1.0 90.0 4 LEU A O  1
ATOM 17 N N  . MET B 2 1 . 20.000 0.000 0.000 1.0 92.0 1 MET B N  1
ATOM 18 C CA . MET B 2 1 . 21.458 0.000 0.000 1.0 92.0 1 MET B CA 1
ATOM 19 C C  . MET B 2 1 . 22.009 1.420 0.000 1.0 92.0 1 MET B C  1
ATOM 20 O O  . MET B 2 1 . 21.251 2.390 0.000 1.0 92.0 1 MET B O  1
ATOM 21 N N  . VAL B 2 2 . 23.320 1.540 0.000 1.0 93.0 2 VAL B N  1
ATOM 22 C CA . VAL B 2 2 . 23.960 2.840 0.500 1.0 93.0 2 VAL B CA 1
ATOM 23 C C  . VAL B 2 2 . 25.470 2.760 0.500 1.0 93.0 2 VAL B C  1
ATOM 24 O O  . VAL B 2 2 . 26.060 1.690 0.500 1.0 93.0 2 VAL B O  1
ATOM 25 N N  . ILE B 2 3 . 26.100 3.900 0.200 1.0 93.0 3 ILE B N  1
ATOM 26 C CA . ILE B 2 3 . 27.550 4.000 1.200 1.0 93.0 3 ILE B CA 1
ATOM 27 C C  . ILE B 2 3 . 28.200 5.350 1.000 1.0 93.0 3 ILE B C  1
ATOM 28 O O  . ILE B 2 3 . 27.600 6.400 1.000 1.0 93.0 3 ILE B O  1
ATOM 29 N N  . THR B 2 4 . 29.500 5.300 0.800 1.0 94.0 4 THR B N  1
ATOM 30 C CA . THR B 2 4 . 30.300 6.500 0.000 1.0 94.0 4 THR B CA 1
ATOM 31 C C  . THR B 2 4 . 31.750 6.200 0.200 1.0 94.0 4 THR B C  1
ATOM 32 O O  . THR B 2 4 . 32.200 5.100 0.500 1.0 94.0 4 THR B O  1
'''


def test_prep_opendde_batch_compiles_entries_and_enforces_v2_only(tmp_path: Path):
    pdb_path = tmp_path / 'cand_01.pdb'
    pdb_path.write_text(SAMPLE_BINDER_PDB, encoding='utf-8')
    out_json = tmp_path / 'batch.json'
    roles_json = tmp_path / 'roles.json'
    rc = prep_opendde_batch.main([
        '--pdb_files', str(pdb_path),
        '--out_json', str(out_json),
        '--checkpoint', 'opendde_v2',
        '--seeds', '101,102',
        '--default_binder_chains', 'H',
        '--target_chains', 'T',
        '--epitope_residues', 'T1,T2',
        '--enable_epitope_constraint',
        '--epitope_max_distance', '9.5',
        '--chain_roles_json', str(roles_json),
    ])
    assert rc == 0
    entries = json.loads(out_json.read_text(encoding='utf-8'))
    assert len(entries) == 1
    assert entries[0]['name'] == 'cand_01'
    assert entries[0]['modelSeeds'] == [101, 102]
    assert [s['proteinChain']['sequence'] for s in entries[0]['sequences']] == ['AGSL', 'MVIT']
    assert 'distance_constraint' in entries[0]
    roles = json.loads(roles_json.read_text(encoding='utf-8'))
    assert roles['model_version'] == 'opendde_v2'
    assert roles['checkpoint_name'] == 'opendde_v2'
    assert any(e['name'] == 'cand_01' and e['binder_chain_ids'] == ['H'] and e['target_chain_ids'] == ['T'] for e in roles['entries'])

    # Rejects v1, template, rna_msa, and anchor_target
    for bad_args in (
        ['--pdb_files', str(pdb_path), '--out_json', str(out_json), '--checkpoint', 'opendde_v1'],
        ['--pdb_files', str(pdb_path), '--out_json', str(out_json), '--use_template', 'true'],
        ['--pdb_files', str(pdb_path), '--out_json', str(out_json), '--use_rna_msa', 'true'],
        ['--pdb_files', str(pdb_path), '--out_json', str(out_json), '--anchor_target'],
    ):
        with pytest.raises((SystemExit, ValueError)):
            prep_opendde_batch.main(bad_args)


def test_align_opendde_emits_pdb_cif_confidence_and_aligned_error(tmp_path: Path):
    design_dir = tmp_path / 'designs'
    opendde_dir = tmp_path / 'opendde'
    output_dir = tmp_path / 'aligned'
    design_dir.mkdir()
    (design_dir / 'cand_01.pdb').write_text(SAMPLE_BINDER_PDB, encoding='utf-8')
    pred_dir = opendde_dir / 'cand_01' / 'seed_101' / 'predictions'
    pred_dir.mkdir(parents=True)
    (pred_dir / 'cand_01_sample_0.cif').write_text(SAMPLE_PRED_CIF, encoding='utf-8')
    (pred_dir / 'cand_01_summary_confidence_sample_0.json').write_text(
        json.dumps({'plddt': 90.5, 'ptm': 0.84, 'iptm': 0.72, 'gpde': 0.41, 'ranking_score': 0.75, 'has_clash': False}),
        encoding='utf-8',
    )
    (pred_dir / 'cand_01_full_data_sample_0.json').write_text(
        json.dumps({'token_pair_pae': [[0.5] * 8 for _ in range(8)]}),
        encoding='utf-8',
    )

    rc = align_opendde.main([
        '--design_dir', str(design_dir),
        '--opendde_dir', str(opendde_dir),
        '--output_dir', str(output_dir),
        '--design_type', 'binder',
        '--binder_chains', 'H',
        '--target_chains', 'T',
        '--checkpoint', 'opendde_v2',
    ])
    assert rc == 0
    assert list(output_dir.glob('cand_01*.pdb'))
    assert list(output_dir.glob('cand_01*.cif'))
    score_files = list(output_dir.glob('cand_01*.json'))
    assert score_files
    score_payload = json.loads(score_files[0].read_text(encoding='utf-8'))
    assert score_payload['ptm'] == pytest.approx(0.84)
    assert score_payload['iptm'] == pytest.approx(0.72)
    assert list((output_dir / 'aligned_error').glob('*.json'))


def test_prepare_protein_local_validator_input_writes_opendde_json(tmp_path: Path):
    pdb_path = tmp_path / 'cand_01.pdb'
    pdb_path.write_text(SAMPLE_BINDER_PDB, encoding='utf-8')
    contract = plr_prep.build_contract(pdb_path, [42], opendde_seeds=[101, 102])
    assert contract['protenix_input'][0]['modelSeeds'] == [42]
    assert contract['opendde_input'][0]['modelSeeds'] == [101, 102]
    assert contract['opendde_input'][0]['sequences'] == contract['protenix_input'][0]['sequences']


def test_validator_yamls_and_resequence_settings_expose_opendde_v2():
    reg = ModelRegistry()
    ab = reg.get_model('antibody_denovo')
    assert ab is not None
    sv = next(p for p in ab.params if p.name == 'structure_validator')
    assert 'opendde' in sv.enum
    ckpt = next(p for p in ab.params if p.name == 'opendde_checkpoint')
    assert ckpt.enum == ['opendde_v2', 'opendde_v2_co']
    msa_b = next(p for p in ab.params if p.name == 'opendde_msa_backend')
    assert 'local' not in msa_b.enum

    pm = reg.get_model('protein_modification_experimental')
    assert pm is not None
    svs = next(p for p in pm.params if p.name == 'structure_validators')
    assert 'opendde_v2' in svs.enum

    got = resequence_settings.validator_params(['opendde_v2'], {
        'opendde_v2': {'opendde_checkpoint': 'opendde_v2', 'opendde_n_sample': 4, 'opendde_cp_size': 2},
    })
    assert got == {'opendde_checkpoint': 'opendde_v2', 'opendde_n_sample': 4, 'opendde_cp_size': 2}
    assert resequence_settings.validator_params(['boltz2'], {'opendde_v2': {'opendde_n_sample': 4}}) == {}
    with pytest.raises(ValueError):
        resequence_settings.validator_params(['opendde_v2'], {'opendde_v2': {'opendde_checkpoint': 'opendde_v1'}})
    with pytest.raises(ValueError, match='not a setting the loop passes'):
        resequence_settings.validator_params(['opendde_v2'], {'opendde_v2': {'opendde_msa_backend': 'none'}})


def test_plr_validator_scores_and_results_read_opendde_v2(tmp_path: Path):
    name = 'cand_01'
    base = tmp_path / 'validation' / 'opendde_v2' / name / 'predictions' / 's0'
    base.mkdir(parents=True)
    for sample, (ranking, ptm) in enumerate([(0.61, 0.78), (0.83, 0.89)]):
        (base / f'{name}_summary_confidence_sample_{sample}.json').write_text(
            json.dumps({'plddt': 91.4, 'gpde': 0.36, 'ptm': ptm, 'iptm': 0.74, 'has_clash': False, 'disorder': 0.0, 'ranking_score': ranking, 'num_recycles': 10}),
            encoding='utf-8',
        )
    cols, whole = plr_validator_scores.validator_scores(tmp_path, name, ['opendde_v2'])
    assert cols['ptm'] == pytest.approx(0.89)
    assert cols['iptm'] == pytest.approx(0.74)
    assert cols['plddt_overall'] == pytest.approx(91.4)
    assert cols['conf_score'] == pytest.approx(0.83)
    assert whole['opendde_v2']['samples'] == 2

    stage_ids = [item[0] for item in plr_workflow_results._STAGE_DEFINITIONS]
    assert 'opendde_v2' in stage_ids


def test_all_five_workflows_wire_opendde_v2_and_reject_v1():
    for rel, needle in (
        ('modules/antibody_batch.nf', 'process BatchOpenDDEValidation'),
        ('workflows/antibody_child.nf', 'BatchOpenDDEValidation'),
        ('workflows/antibody_denovo.nf', 'BatchOpenDDEValidation'),
        ('workflows/region_redesign.nf', 'OpenDDEFromComplex'),
        ('workflows/complex_prediction.nf', "'opendde'"),
        ('workflows/protein_design.nf', 'BatchOpenDDEValidation'),
    ):
        text = (REPO_ROOT / rel).read_text(encoding='utf-8')
        assert needle in text, f'{rel} missing {needle}'
        assert 'opendde_v1' in text, f'{rel} missing v1 rejection guard'


def test_opendde_binder_round_and_selected_round_contracts(tmp_path: Path):
    from types import SimpleNamespace
    from schemas import BinderRoundPrediction, SelectedRoundRequest, SelectedRoundStage
    from services import binder_round_inputs, binder_selected_round

    pred = BinderRoundPrediction(model_id='opendde', params={'opendde_use_msa': False})
    assert pred.model_id == 'opendde'

    stage = SelectedRoundStage.model_validate({
        'id': 'blind',
        'input': {'selected': True},
        'kind': 'prediction',
        'models': [{'model_id': 'opendde', 'params': {'opendde_use_msa': False}}],
    })
    assert stage.models[0].model_id == 'opendde'

    assert binder_round_inputs.MODES['opendde'] == 'complex'
    round_req = {
        'schema_version': 1,
        'enabled': True,
        'sequence_design': {'model_id': 'proteinmpnn', 'params': {'seqs_per_design': 2, 'mpnn_relax_max_cycles': 0}},
        'prediction': {'model_id': 'opendde', 'params': {'opendde_use_msa': False, 'opendde_n_sample': 2}},
        'binder_chains': ['H'],
        'target_chains': ['T'],
    }
    normalized_round = binder_round_inputs.normalize_request(round_req)
    pred_params = normalized_round.prediction_stages[0].params
    assert pred_params['opendde_checkpoint'] == 'opendde_v2'
    assert pred_params['opendde_use_msa'] is False
    assert pred_params['opendde_n_sample'] == 2
    assert pred_params['opendde_use_tfg_guidance'] is False

    # Rejects bare TFG without constraint, template leakage, invalid >32A constraints, and v1 checkpoint
    for bad_params in (
        {'opendde_use_msa': False, 'opendde_use_tfg_guidance': True},
        {'opendde_use_msa': False, 'opendde_use_template': True},
        {'opendde_use_msa': False, 'distance_constraint': {'site': [{'source': [{'entity': 1}], 'site': [{'entity': 2}], 'max_distance': 40.0}]}},
        {'opendde_use_msa': False, 'opendde_checkpoint': 'opendde_v1'},
    ):
        bad_req = {**round_req, 'prediction': {'model_id': 'opendde', 'params': bad_params}}
        with pytest.raises(ValueError):
            binder_round_inputs.normalize_request(bad_req)
    # Accepts opt-in user-authored OpenDDE v2 distance_constraint (<= 32 A)
    guided_round = binder_round_inputs.normalize_request({
        **round_req,
        'prediction': {
            'model_id': 'opendde',
            'params': {
                'opendde_use_msa': False,
                'distance_constraint': {'site': [{'source': [{'entity': 1}], 'site': [{'entity': 2}], 'max_distance': 10.0}]},
            },
        },
    })
    assert guided_round.prediction_stages[0].params['distance_constraint']['site'][0]['max_distance'] == 10.0

    assert binder_selected_round.MODES['opendde'] == 'complex'
    v1_payload = SelectedRoundRequest.model_validate({
        'operation': 'round',
        'source_job_id': 'root',
        'idempotency_key': 'opendde-v1-plan',
        'selection': {'candidate_refs': [{'kind': 'design', 'job_id': 'root', 'design_id': 'd0'}]},
        'round_plan': {
            'schema_version': 1,
            'stages': [{
                'id': 'blind',
                'input': {'selected': True},
                'kind': 'prediction',
                'models': [{'model_id': 'opendde', 'params': {'opendde_use_msa': False, 'opendde_n_sample': 3}}],
            }],
        },
    })
    norm_v1 = binder_selected_round.normalize(v1_payload)
    v1_params = norm_v1.round_plan.stages[0].models[0].params
    assert v1_params['opendde_checkpoint'] == 'opendde_v2'
    assert v1_params['opendde_use_tfg_guidance'] is False
    assert v1_params['opendde_n_sample'] == 3

    v2_payload = SelectedRoundRequest.model_validate({
        'operation': 'round',
        'source_job_id': 'root',
        'idempotency_key': 'opendde-v2-plan',
        'selection': {'candidate_refs': [{'kind': 'design', 'job_id': 'root', 'design_id': 'd0'}]},
        'round_plan': {
            'schema_version': 2,
            'stages': [{
                'id': 'blind',
                'input': {'selected': True},
                'kind': 'prediction',
                'models': [{
                    'invocation_id': 'opendde-complex',
                    'model_id': 'opendde',
                    'mode': 'complex',
                    'params': {
                        'opendde_use_msa': False,
                        'covalent_bonds': [{'left_entity': 1, 'right_entity': 2, 'left_position': 1, 'right_position': 1, 'left_atom': 'CA', 'right_atom': 'CA'}],
                    },
                }],
            }],
        },
    })
    norm_v2 = binder_selected_round.normalize(v2_payload)
    assert norm_v2.round_plan.stages[0].models[0].params['opendde_use_tfg_guidance'] is False

    for bad_sel_params in (
        {'opendde_use_msa': False, 'opendde_use_tfg_guidance': True},
        {'opendde_use_msa': False, 'opendde_checkpoint': 'opendde_v1'},
    ):
        bad_sel = SelectedRoundRequest.model_validate({
            'operation': 'round',
            'source_job_id': 'root',
            'idempotency_key': 'opendde-bad',
            'selection': {'candidate_refs': [{'kind': 'design', 'job_id': 'root', 'design_id': 'd0'}]},
            'round_plan': {
                'schema_version': 1,
                'stages': [{
                    'id': 'blind',
                    'input': {'selected': True},
                    'kind': 'prediction',
                    'models': [{'model_id': 'opendde', 'params': bad_sel_params}],
                }],
            },
        })
        with pytest.raises(ValueError):
            binder_selected_round.normalize(bad_sel)

    pdb_path = tmp_path / 'cand.pdb'
    pdb_path.write_text(SAMPLE_BINDER_PDB, encoding='utf-8')
    root = SimpleNamespace(id='root-1')
    row = {
        'path': str(pdb_path),
        'binder_chains': ['H'],
        'owner_job_id': 'owner-1',
        'ref': {'kind': 'design', 'job_id': 'owner-1', 'design_id': 'd0'},
    }
    target = {'components': [{'id': 'T', 'type': 'protein', 'sequence': 'MVIT', 'modifications': []}]}
    bonds = [{'left_entity': 1, 'right_entity': 2, 'left_position': 1, 'right_position': 1, 'left_atom': 'CA', 'right_atom': 'CA'}]
    # Default blind OpenDDE strips templates/initial_guess and stamps validation_conditioning='blind'
    blind_child, blind_binding = binder_selected_round.prediction_request(
        root, row, target, 'opendde',
        {
            'opendde_use_msa': False,
            'opendde_use_template': True,
            'templates': [{'pdb': 'leak.pdb'}],
            'initial_guess': 'leak.pdb',
            'covalent_bonds': bonds,
        },
        None,
    )
    assert blind_child.model_id == 'opendde'
    assert blind_child.mode == 'complex'
    assert blind_child.params['sequence'] == 'AGSL:MVIT'
    assert [c['sequence'] for c in blind_child.params['complex_components']] == ['AGSL', 'MVIT']
    assert blind_child.params['opendde_use_template'] is False
    assert 'templates' not in blind_child.params and 'initial_guess' not in blind_child.params
    assert 'distance_constraint' not in blind_child.params and 'constraint' not in blind_child.params
    assert blind_child.params['covalent_bonds'] == bonds
    assert blind_binding['binder_chains'] == ['A']
    assert blind_binding['target_chains'] == ['B']
    assert blind_binding['validation_conditioning'] == 'blind'

    # Opt-in epitope-guided OpenDDE preserves validated user constraints while still stripping templates
    child, binding = binder_selected_round.prediction_request(
        root, row, target, 'opendde',
        {
            'opendde_use_msa': False,
            'opendde_use_template': True,
            'templates': [{'pdb': 'leak.pdb'}],
            'opendde_use_tfg_guidance': True,
            'distance_constraint': {'site': [{'source': [{'entity': 1}], 'site': [{'entity': 2}], 'max_distance': 10.0}]},
            'constraint': {'movable_chains': ['A']},
            'opendde_tfg_rigid': ['contact=off'],
            'covalent_bonds': bonds,
        },
        None,
    )
    assert child.model_id == 'opendde'
    assert child.mode == 'complex'
    assert child.params['sequence'] == 'AGSL:MVIT'
    assert [c['sequence'] for c in child.params['complex_components']] == ['AGSL', 'MVIT']
    assert child.params['opendde_use_template'] is False
    assert 'templates' not in child.params
    assert child.params['opendde_use_tfg_guidance'] is True
    assert child.params['distance_constraint'] == {'site': [{'source': [{'entity': 1}], 'site': [{'entity': 2}], 'max_distance': 10.0}]}
    assert child.params['constraint'] == {'movable_chains': ['A']}
    assert child.params['opendde_tfg_rigid'] == ['contact=off']
    assert child.params['covalent_bonds'] == bonds
    assert binding['binder_chains'] == ['A']
    assert binding['target_chains'] == ['B']
    assert binding['validation_conditioning'] == 'epitope_guided'


def test_binder_continuation_validate_opendde_labels_and_stage_resolution(tmp_path: Path):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from services.binder_continuation import (
        ANTIBODY_ITERATION_ACTION_LABELS,
        _build_antibody_iteration_job,
        _derive_iteration_stage_metadata,
        _derive_job_stage_tags,
    )

    assert ANTIBODY_ITERATION_ACTION_LABELS['validate_opendde'] == 'OpenDDE v2 validation'
    assert _derive_iteration_stage_metadata('validate_opendde', {}) == ('validation', 'opendde')
    assert _derive_job_stage_tags('opendde', 'complex', {}, None) == ('validation', 'opendde')
    assert _derive_job_stage_tags('opendde', 'predict', {}, None) == ('validation', 'opendde')

    root_job = SimpleNamespace(id='root-ab', name='AbRoot', model_id='antibody_denovo', mode='antibody_denovo_pipeline', params={'target_pdb': 'target.pdb'}, execution_target_id=None)
    source_job = SimpleNamespace(id='src-ab', name='AbSrc', model_id='antibody_denovo', mode='antibody_denovo_pipeline', params={}, child_stage=None, execution_target_id=None)

    with pytest.raises(HTTPException) as exc_info:
        _build_antibody_iteration_job(root_job, source_job, 'invalid_action', tmp_path, ['d0'], None, {})
    assert exc_info.value.status_code == 422
    assert 'validate_opendde' in str(exc_info.value.detail)

    built = _build_antibody_iteration_job(root_job, source_job, 'validate_opendde', tmp_path, ['d0'], None, {})
    assert built.params['structure_validator'] == 'opendde'
    assert built.params['stage_family'] == 'validation'
    assert built.params['stage_mode'] == 'opendde'


def test_spawn_antibody_children_labels_opendde_validator(tmp_path: Path, monkeypatch):
    import spawn_antibody_children

    for idx in (1, 2):
        (tmp_path / f'cand_0{idx}.pdb').write_text(SAMPLE_BINDER_PDB, encoding='utf-8')

    monkeypatch.setattr(spawn_antibody_children, 'component_runtime_enabled', lambda: False)
    monkeypatch.setattr(spawn_antibody_children, 'check_existing_children', lambda *args, **kwargs: (False, [], {}))

    for raw_validator in ('opendde', 'OpenDDE'):
        posted = []

        class _FakeResp:
            ok = True
            status_code = 200
            text = ''
            def __init__(self, idx):
                self._idx = idx
            def json(self):
                return {'id': f'child-{self._idx}'}

        def _fake_post(url, json=None, timeout=None):
            posted.append(json)
            return _FakeResp(len(posted))

        monkeypatch.setattr(spawn_antibody_children.requests, 'post', _fake_post)
        result = spawn_antibody_children.spawn_children(
            parent_job_id='parent-ab',
            pdb_dir=str(tmp_path),
            batch_name='ab-batch',
            display_prefix='AbRun',
            params_json=json.dumps({'structure_validator': raw_validator, 'opendde_checkpoint': 'opendde_v2'}),
            seqs_per_validation_job=10,
            api_url='http://127.0.0.1:8000',
        )
        assert result['spawned_jobs'] == 1
        assert len(posted) == 1
        assert posted[0]['name'] == 'AbRun · OpenDDE'
        assert 'Boltz' not in posted[0]['name']
        assert posted[0]['params']['structure_validator'] == 'opendde'


def test_batch_opendde_validation_enforces_atom_confidence_true():
    nf_text = (REPO_ROOT / 'modules/antibody_batch.nf').read_text(encoding='utf-8')
    start = nf_text.index('process BatchOpenDDEValidation {')
    end = nf_text.index('process BatchImmunogenicity {', start)
    block = nf_text[start:end]
    assert '--need-atom-confidence true' in block
    assert '--need-atom-confidence ${need_atom_conf}' not in block
    assert 'opendde_need_atom_confidence=false overridden to true' in block
