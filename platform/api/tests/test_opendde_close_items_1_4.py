from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

API_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = API_DIR.parents[1]
SCRIPTS_DIR = REPO_ROOT / 'scripts'
for _p in (str(API_DIR), str(SCRIPTS_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import opendde_backbone_design as design_engine
import opendde_chemistry
import prepare_opendde_msa
import run_opendde_inference
from services import binder_selected_round, job_submission, model_msa_handoff, opendde_design_service, opendde_structure_import, rfd4_proteina_results


# ---------------------------------------------------------------------------
# Item 4a: Structure-to-JSON conversion service + FastAPI endpoint
# ---------------------------------------------------------------------------

def test_opendde_native_json_to_bms_components_round_trip():
    native = {
        'name': 'ab_complex',
        'sequences': [
            {'proteinChain': {'sequence': 'ACDEFG', 'count': 1, 'modifications': [{'ptmType': 'CCD_SEP', 'ptmPosition': 3}]}},
            {'dnaSequence': {'sequence': 'ACGT', 'count': 1, 'modifications': [{'modificationType': 'CCD_5CM', 'basePosition': 2}]}},
            {'rnaSequence': {'sequence': 'ACGU', 'count': 1, 'unpairedMsaPath': 'inputs/rna.a3m'}},
            {'ligand': {'ligand': 'CCD_ZN', 'count': 1}},
            {'ligand': {'ligand': 'CCO', 'count': 1}},
        ],
        'covalent_bonds': [
            {'entity1': 1, 'copy1': 1, 'position1': 2, 'atom1': 'SG', 'entity2': 4, 'copy2': 1, 'position2': 1, 'atom2': 'ZN'},
        ],
    }
    out = opendde_structure_import.opendde_native_json_to_bms_components(native)
    assert out['name'] == 'ab_complex'
    assert out['entity_count'] == 5
    assert out['covalent_bond_count'] == 1
    comps = out['complex_components']
    assert [c['id'] for c in comps] == ['A', 'B', 'C', 'D', 'E']
    assert comps[0]['type'] == 'protein' and comps[0]['modifications'][0]['ptmType'] == 'CCD_SEP'
    assert comps[1]['type'] == 'dna' and comps[1]['modifications'][0]['modificationType'] == 'CCD_5CM'
    assert comps[2]['type'] == 'rna' and comps[2]['unpairedMsaPath'] == 'inputs/rna.a3m'
    assert comps[3] == {'id': 'D', 'type': 'ligand', 'count': 1, 'ccd': 'CCD_ZN'}
    assert comps[4] == {'id': 'E', 'type': 'ligand', 'count': 1, 'smiles': 'CCO'}
    assert out['covalent_bonds'][0]['atom2'] == 'ZN'


def test_validate_altloc_and_assembly_id():
    assert opendde_structure_import.validate_altloc('first') == 'first'
    assert opendde_structure_import.validate_altloc('local_largest') == 'local_largest'
    assert opendde_structure_import.validate_altloc('all') == 'all'
    assert opendde_structure_import.validate_altloc('B') == 'B'
    with pytest.raises(ValueError, match='altloc'):
        opendde_structure_import.validate_altloc('invalid_altloc')
    assert opendde_structure_import.validate_assembly_id('1') == '1'
    assert opendde_structure_import.validate_assembly_id('') is None
    with pytest.raises(ValueError, match='assembly_id'):
        opendde_structure_import.validate_assembly_id('bad/id')


@pytest.mark.asyncio
async def test_structure_to_json_endpoint_statuses(monkeypatch):
    from fastapi import FastAPI
    from routers.opendde import router as opendde_router

    app = FastAPI()
    app.include_router(opendde_router)

    def fake_convert(source_path, **kwargs):
        if source_path == 'inputs/missing.pdb':
            raise FileNotFoundError('missing')
        if kwargs.get('altloc') == 'bad':
            raise ValueError('Unsupported altloc')
        return {
            'name': 'mini',
            'source_path': source_path,
            'altloc': kwargs['altloc'],
            'assembly_id': kwargs['assembly_id'],
            'include_discont_poly_poly_bonds': kwargs['include_discont_poly_poly_bonds'],
            'entity_count': 1,
            'covalent_bond_count': 0,
            'complex_components': [{'id': 'A', 'type': 'protein', 'sequence': 'ACDE', 'count': 1}],
            'covalent_bonds': [],
            'native_json': {'name': 'mini', 'sequences': [{'proteinChain': {'sequence': 'ACDE', 'count': 1}}]},
        }

    monkeypatch.setattr('routers.opendde.convert_structure_to_opendde_json', fake_convert)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        r_ok = await client.post('/api/opendde/structure-to-json', json={'file_path': 'inputs/a.pdb', 'altloc': 'first', 'assembly_id': '1', 'include_discont_poly_poly_bonds': True})
        assert r_ok.status_code == 200
        assert r_ok.json()['entity_count'] == 1
        assert r_ok.json()['include_discont_poly_poly_bonds'] is True

        r_404 = await client.post('/api/opendde/structure-to-json', json={'file_path': 'inputs/missing.pdb'})
        assert r_404.status_code == 404

        r_422 = await client.post('/api/opendde/structure-to-json', json={'file_path': 'inputs/a.pdb', 'altloc': 'bad'})
        assert r_422.status_code == 422


def test_live_opendde_sif_structure_to_json_conversion(tmp_path: Path, monkeypatch):
    sif, weights = opendde_structure_import.resolve_opendde_container_and_weights()
    if not sif.is_file():
        pytest.skip(f'opendde.sif not installed at {sif}')
    mini_pdb = tmp_path / 'mini.pdb'
    mini_pdb.write_text(
        'ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00 20.00           N' + chr(10)
        + 'ATOM      2  CA  ALA A   1       1.458   0.000   0.000  1.00 20.00           C' + chr(10)
        + 'ATOM      3  C   ALA A   1       2.009   1.420   0.000  1.00 20.00           C' + chr(10)
        + 'ATOM      4  O   ALA A   1       1.251   2.390   0.000  1.00 20.00           O' + chr(10)
        + 'ATOM      5  CB  ALA A   1       1.986  -0.760  -1.220  1.00 20.00           C' + chr(10)
        + 'ATOM      6  N   GLY A   2       3.320   1.540   0.000  1.00 20.00           N' + chr(10)
        + 'ATOM      7  CA  GLY A   2       3.970   2.850   0.000  1.00 20.00           C' + chr(10)
        + 'ATOM      8  C   GLY A   2       5.480   2.750   0.000  1.00 20.00           C' + chr(10)
        + 'ATOM      9  O   GLY A   2       6.050   1.660   0.000  1.00 20.00           O' + chr(10)
        + 'HETATM   10 ZN    ZN B   1       8.000   0.000   0.000  1.00 20.00          ZN' + chr(10)
        + 'END' + chr(10),
        encoding='utf-8',
    )
    monkeypatch.setattr(opendde_structure_import, 'resolve_allowed_path', lambda rel: mini_pdb)
    result = opendde_structure_import.convert_structure_to_opendde_json('inputs/mini.pdb', altloc='first')
    assert result['entity_count'] == 2
    assert result['complex_components'][0]['type'] == 'protein'
    assert result['complex_components'][0]['sequence'] == 'AG'
    assert result['complex_components'][1]['type'] == 'ligand'
    assert result['complex_components'][1]['ccd'] == 'CCD_ZN'


# ---------------------------------------------------------------------------
# Items 4b & 4c: fast_layernorm + user-supplied templatesPath & RNA MSA
# ---------------------------------------------------------------------------

def test_fast_layernorm_and_supplied_templates_rna_msa_dry_run(tmp_path: Path):
    weights = tmp_path / 'weights'
    (weights / 'checkpoint').mkdir(parents=True)
    (weights / 'checkpoint' / 'opendde_v2.pt').write_bytes(b'ckpt')
    (weights / 'common').mkdir(parents=True)
    (weights / 'common' / 'components.cif').write_text('data_comp', encoding='utf-8')
    (weights / 'common' / 'components.cif.rdkit_mol.pkl').write_bytes(b'pkl')
    for rel_common in run_opendde_inference.COMMON_FILES:
        dst = weights / rel_common
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b'{}')
    inp = tmp_path / 'in.json'
    inp.write_text('[]', encoding='utf-8')
    out_dir = tmp_path / 'out'
    manifest_path = tmp_path / 'manifest.json'

    rc = run_opendde_inference.main([
        '--weights-dir', str(weights),
        '--work-cache', str(tmp_path / 'cache'),
        '--checkpoint', 'opendde_v2',
        '--input', str(inp),
        '--out-dir', str(out_dir),
        '--use-msa', 'true',
        '--use-template', 'true',
        '--use-rna-msa', 'true',
        '--layernorm-type', 'fast_layernorm',
        '--manifest-out', str(manifest_path),
        '--dry-run',
    ])
    assert rc == 0
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    assert manifest['layernorm_type'] == 'fast_layernorm'
    assert manifest['env_overrides']['LAYERNORM_TYPE'] == 'fast_layernorm'
    assert manifest['use_template'] is True
    assert manifest['use_rna_msa'] is True
    assert '--use_template' in manifest['cmd'] and manifest['cmd'][manifest['cmd'].index('--use_template') + 1] == 'true'
    assert '--use_rna_msa' in manifest['cmd'] and manifest['cmd'][manifest['cmd'].index('--use_rna_msa') + 1] == 'true'

    with pytest.raises(ValueError, match='use_msa'):
        run_opendde_inference.main([
            '--weights-dir', str(weights),
            '--work-cache', str(tmp_path / 'cache'),
            '--checkpoint', 'opendde_v2',
            '--input', str(inp),
            '--out-dir', str(out_dir),
            '--use-msa', 'false',
            '--use-rna-msa', 'true',
            '--dry-run',
        ])


def test_materialize_aux_opendde_inputs_guards_unsupplied_siblings(tmp_path: Path):
    tpl = tmp_path / 'hits.a3m'
    tpl.write_text('>query' + chr(10) + 'ACDEFG' + chr(10), encoding='utf-8')
    payload = [{
        'name': 'complex_aux',
        'modelSeeds': [101],
        'sequences': [
            {'proteinChain': {'sequence': 'ACDEFG', 'count': 1, 'templatesPath': str(tpl)}},
            {'proteinChain': {'sequence': 'MKTAYI', 'count': 1}},
            {'rnaSequence': {'sequence': 'GGGAAACCC', 'count': 1, 'unpairedMsa': '>query' + chr(10) + 'GGGAAACCC' + chr(10)}},
            {'rnaSequence': {'sequence': 'UUUGGGAAA', 'count': 1}},
        ],
    }]
    aux_dir = tmp_path / 'aux'
    prepare_opendde_msa.materialize_aux_opendde_inputs(
        payload, aux_dir, use_template=True, use_rna_msa=True,
    )
    seqs = payload[0]['sequences']
    assert seqs[0]['proteinChain']['templatesPath'] == str(tpl)
    guard_tpl = Path(seqs[1]['proteinChain']['templatesPath'])
    assert guard_tpl.is_file() and guard_tpl.read_text(encoding='utf-8') == ''
    rna1_msa = Path(seqs[2]['rnaSequence']['unpairedMsaPath'])
    assert rna1_msa.is_file() and 'GGGAAACCC' in rna1_msa.read_text(encoding='utf-8')
    assert 'unpairedMsa' not in seqs[2]['rnaSequence']
    rna2_guard = Path(seqs[3]['rnaSequence']['unpairedMsaPath'])
    assert rna2_guard.is_file() and 'UUUGGGAAA' in rna2_guard.read_text(encoding='utf-8')


def test_job_submission_allows_supplied_templates_rna_msa_and_rejects_bad_combos(tmp_path: Path):
    weights = tmp_path / 'weights'
    (weights / 'checkpoint').mkdir(parents=True)
    (weights / 'checkpoint' / 'opendde_v2.pt').write_bytes(b'ckpt')
    tpl = tmp_path / 't.hhr'
    tpl.write_text('Query test' + chr(10), encoding='utf-8')
    rna_a3m = tmp_path / 'r.a3m'
    rna_a3m.write_text('>q' + chr(10) + 'ACGU' + chr(10), encoding='utf-8')
    valid_params = {
        'opendde_weights': str(weights),
        'opendde_checkpoint': 'opendde_v2',
        'opendde_use_msa': True,
        'opendde_msa_backend': 'colabfold_api',
        'opendde_use_template': True,
        'opendde_use_rna_msa': True,
        'opendde_layernorm_type': 'fast_layernorm',
        'complex_components': [
            {'id': 'A', 'type': 'protein', 'sequence': 'ACDEFGHIK', 'count': 1, 'templatesPath': str(tpl)},
            {'id': 'B', 'type': 'rna', 'sequence': 'ACGU', 'count': 1, 'unpairedMsaPath': str(rna_a3m)},
        ],
    }
    job_submission._validate_opendde_checkpoint_requirements('opendde', valid_params)

    with pytest.raises(HTTPException) as bad_rna:
        job_submission._validate_opendde_checkpoint_requirements('opendde', {**valid_params, 'opendde_use_msa': False})
    assert bad_rna.value.status_code == 422

    with pytest.raises(HTTPException) as bad_ln:
        job_submission._validate_opendde_checkpoint_requirements('opendde', {**valid_params, 'opendde_layernorm_type': 'invalid'})
    assert bad_ln.value.status_code == 422

    with pytest.raises(HTTPException) as bad_local:
        job_submission._validate_opendde_checkpoint_requirements('opendde', {**valid_params, 'opendde_msa_backend': 'local'})
    assert bad_local.value.status_code == 422


# ---------------------------------------------------------------------------
# Item 1b: Paired multi-chain masked backbone design (VH + VL + target)
# ---------------------------------------------------------------------------

def test_paired_multichain_masked_design_with_constraints():
    params = {
        'opendde_checkpoint': 'opendde_v2_co',
        'opendde_design_task': 'binder_design',
        'opendde_masked_chains': [
            {'sequence': 'EVQLVXXXXXXWGQG', 'polymer_type': 'protein', 'count': 1, 'name': 'VH'},
            {'sequence': 'DIQMTXXXXFGQGTK', 'polymer_type': 'protein', 'count': 1, 'name': 'VL'},
        ],
        'opendde_target_sequence': 'MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALPDAQFEVVHSLAKWKRQQIAA',
        'distance_constraint': {
            'pair': [{
                'left': [{'entity': 2, 'copy': 1, 'positions': [6, 7]}],
                'right': [{'entity': 1, 'copy': 1, 'positions': [10, 11]}],
                'max_distance': 12.0,
            }],
        },
        'opendde_use_tfg_guidance': True,
        'constraint': {
            'movable_chains': ['B', 'C'],
            'epitope': {'residues': [{'entity': 1, 'copy': 1, 'position': 10}], 'paratope': 'all'},
        },
    }
    assert opendde_design_service.validate_backbone_design_params(params) == []
    tasks, metas = opendde_design_service.build_backbone_design_tasks(params)
    assert len(tasks) == 1
    seqs = tasks[0]['sequences']
    assert len(seqs) == 3
    assert seqs[0]['proteinChain']['sequence'].startswith('MKTAYIAK')
    assert seqs[1]['proteinChain']['sequence'] == 'EVQLVXXXXXXWGQG'
    assert seqs[2]['proteinChain']['sequence'] == 'DIQMTXXXXFGQGTK' 
    assert tasks[0]['distance_constraint']['pair'][0]['max_distance'] == 12.0
    assert metas[0]['designed_chain_count'] == 2


# ---------------------------------------------------------------------------
# Item 1c: Controller MSA handoff on opendde_co + query-only A3M on masked chains
# ---------------------------------------------------------------------------

def test_opendde_co_controller_msa_handoff_searches_only_unmasked_targets(tmp_path: Path, monkeypatch):
    assert model_msa_handoff.generated_msa_service_supported({
        'state': 'planned_from_generated_candidates',
        'provider': 'colabfold_api',
        'logical_id': 'opendde:generated_msa',
        'authority': 'platform/api/services/model_msa_handoff.py; modules/opendde_design.nf:OpenDDEDesignBackbone',
    }) is True

    searched_batches: list[list[str]] = []
    a3m_dir = tmp_path / 'fake_cache'
    a3m_dir.mkdir()

    def fake_prepare_model_msa(*, sequences, params):
        searched_batches.append(list(sequences))
        artifacts = []
        for idx, seq in enumerate(sequences):
            p = a3m_dir / f'hit_{idx}.a3m'
            raw = f'>query{chr(10)}{seq}{chr(10)}>homolog{chr(10)}{seq}{chr(10)}'.encode('utf-8')
            p.write_bytes(raw)
            artifacts.append({'chain_index': idx, 'role': 'unpaired', 'path': str(p), 'sha256': model_msa_handoff.digest(raw)})
        return {
            'provider': 'colabfold_api',
            'artifacts': artifacts,
            'provenance': {'provider': 'colabfold_api'},
            'request_digest': 'abc123',
            'cache_hit': False,
        }

    monkeypatch.setattr('services.msa_preparation.prepare_model_msa', fake_prepare_model_msa)
    monkeypatch.setattr('services.msa_provider_setup.selected_provider', lambda eff: 'colabfold_api')
    monkeypatch.setattr('services.msa_provider_setup.provider_settings', lambda eff: {'pairing_mode': 'unpaired'})
    monkeypatch.setattr('biomodstack_msa_api.validate_settings', lambda prov, cfg: {'pairing_mode': 'unpaired'})

    target_seq = 'MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQ'
    for model_id, extra in [
        ('opendde', {'mode': 'design_backbone', 'opendde_use_msa': True, 'opendde_msa_backend': 'colabfold_api'}),
        ('protein_modification_experimental', {'pcad_backend': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_use_msa': True, 'opendde_msa_backend': 'colabfold_api'}}),
    ]:
        dest = tmp_path / f'msa_{model_id}'
        params = {
            **extra,
            'opendde_checkpoint': 'opendde_v2_co',
            'opendde_design_task': 'binder_design',
            'opendde_masked_chains': [
                {'sequence': 'EVQLXXXXWGQG', 'polymer_type': 'protein', 'count': 1},
                {'sequence': 'XXXXXXXXXX', 'polymer_type': 'protein', 'count': 1},
            ],
            'opendde_target_sequence': target_seq,
        }
        out = model_msa_handoff.prepare_launch_msa(model_id, params, dest)
        assert out['opendde_prepared_msa_dir'] == str(dest.resolve())
        assert out['opendde_prepared_msa_sha256']
        manifest = json.loads((dest / 'msa-inputs.json').read_text(encoding='utf-8'))
        assert len(manifest['artifacts']) == 3
        from biomodstack_msa_handoff import hydrate_prepared_protenix_task
        hydrated = hydrate_prepared_protenix_task(manifest['model_input'], dest, out['opendde_prepared_msa_sha256'])
        for wrapper in hydrated[0]['sequences']:
            pc = wrapper['proteinChain']
            assert Path(pc['unpairedMsaPath']).is_file()
    assert searched_batches == [[target_seq], [target_seq]]


# ---------------------------------------------------------------------------
# Item 1d: Chained inverse folding auto-locking fixed_positions
# ---------------------------------------------------------------------------

def test_chained_inverse_folding_auto_locks_partial_mask_and_respects_overrides():
    partial_row = {
        'binder_chains': ['B', 'C'],
        'target_chains': ['A'],
        'fixed_positions': {
            'A': [1, 2, 3, 4, 5],
            'B': [1, 2, 3, 10, 11, 12],
            'C': [1, 2, 8],
        },
        'designable_positions': {'B': [4, 5, 6, 7, 8, 9], 'C': [3, 4, 5, 6, 7]},
    }
    pmpnn = binder_selected_round.role_defaults('proteinmpnn', {}, {}, partial_row)
    assert pmpnn['design_chain'] == 'B,C'
    assert pmpnn['fixed_positions'] == 'B:1-3,B:10-12,C:1-2,C:8'

    fampnn = binder_selected_round.role_defaults('fampnn', {}, {}, partial_row)
    assert fampnn['design_chain'] == 'B,C'
    assert fampnn['target_chain'] == 'A'
    assert fampnn['fixed_positions'] == 'B:1-3,B:10-12,C:1-2,C:8'

    # User override or explicit clear wins
    override = binder_selected_round.role_defaults('proteinmpnn', {'fixed_positions': 'B:1-2'}, {'fixed_positions': 'B:1-2'}, partial_row)
    assert override['fixed_positions'] == 'B:1-2'
    cleared = binder_selected_round.role_defaults('proteinmpnn', {}, {'fixed_positions': ''}, partial_row)
    assert 'fixed_positions' not in cleared

    # All-X design (no fixed residues on binder_chains) does NOT inject fixed_positions
    all_x_row = {
        'binder_chains': ['B'],
        'target_chains': ['A'],
        'fixed_positions': {'A': [1, 2, 3]},
        'designable_positions': {'B': [1, 2, 3, 4]},
    }
    pmpnn_all_x = binder_selected_round.role_defaults('proteinmpnn', {}, {}, all_x_row)
    assert 'fixed_positions' not in pmpnn_all_x

    # Caliby & LigandMPNN native formatters
    _, all_fixed = binder_selected_round._partial_mask_fixed_positions(partial_row)
    assert binder_selected_round._format_caliby_fixed_positions(all_fixed) == 'A1-5,B1-3,B10-12,C1-2,C8'
    assert binder_selected_round._format_ligandmpnn_fixed_residues(all_fixed) == [
        'A1', 'A2', 'A3', 'A4', 'A5', 'B1', 'B2', 'B3', 'B10', 'B11', 'B12', 'C1', 'C2', 'C8',
    ]


def test_cad_manifest_preserves_opendde_co_roles_and_fixed_positions(tmp_path: Path):
    native = tmp_path / 'native'
    (native / 'raw' / 'pdbs').mkdir(parents=True)
    (native / 'raw' / 'metadata').mkdir(parents=True)
    (native / 'raw' / 'pdbs' / 'd1.pdb').write_text('END' + chr(10), encoding='utf-8')
    meta = {
        'designed_chains': ['A'],
        'fixed_chains': ['B'],
        'fixed_positions': {'A': [1, 2], 'B': [1, 2, 3]},
        'designable_positions': {'A': [3, 4]},
    }
    (native / 'raw' / 'metadata' / 'd1.json').write_text(json.dumps(meta), encoding='utf-8')
    (native / 'opendde_co_publication.json').write_text(json.dumps({
        'schema': 'opendde_co_native_v1',
        'v2_only': True,
        'checkpoint_name': 'opendde_v2_co',
    }), encoding='utf-8')
    rows = [{'design_id': 'd1', 'structure_path': 'raw/pdbs/d1.pdb', 'metadata_path': 'raw/metadata/d1.json'}]
    parsed = rfd4_proteina_results._cad_manifest(native, json.dumps(rows), 'opendde_co')
    rec = parsed['records'][0]
    assert rec['binder_chains'] == ['A']
    assert rec['target_chains'] == ['B']
    assert rec['fixed_positions'] == {'A': [1, 2], 'B': [1, 2, 3]}
    assert rec['designable_positions'] == {'A': [3, 4]}


# ---------------------------------------------------------------------------
# Item 1e: Nucleic-acid masked backbone (RNA/DNA N/DN) publication
# ---------------------------------------------------------------------------

def test_nucleic_acid_masked_backbone_publishes_native_cif_without_fake_pdb(tmp_path: Path):
    pred_dir = tmp_path / 'predictions' / 'rna_task' / 'seed_101' / 'predictions'
    pred_dir.mkdir(parents=True)
    cif = pred_dir / 'rna_task_seed_101_sample_0.cif'
    cif.write_text(
        'data_rna' + chr(10)
        + 'loop_' + chr(10)
        + '_atom_site.group_PDB' + chr(10)
        + '_atom_site.id' + chr(10)
        + '_atom_site.type_symbol' + chr(10)
        + '_atom_site.label_atom_id' + chr(10)
        + '_atom_site.label_comp_id' + chr(10)
        + '_atom_site.label_asym_id' + chr(10)
        + '_atom_site.label_seq_id' + chr(10)
        + '_atom_site.Cartn_x' + chr(10)
        + '_atom_site.Cartn_y' + chr(10)
        + '_atom_site.Cartn_z' + chr(10)
        + '_atom_site.occupancy' + chr(10)
        + '_atom_site.B_iso_or_equiv' + chr(10)
        + '_atom_site.auth_seq_id' + chr(10)
        + '_atom_site.auth_comp_id' + chr(10)
        + '_atom_site.auth_asym_id' + chr(10)
        + 'ATOM 1 P P G A 1 0.0 0.0 0.0 1.0 80.0 1 G A' + chr(10)
        + 'ATOM 2 P P N A 2 3.0 0.0 0.0 1.0 75.0 2 N A' + chr(10)
        + 'ATOM 3 P P N A 3 6.0 0.0 0.0 1.0 75.0 3 N A' + chr(10)
        + 'ATOM 4 P P C A 4 9.0 0.0 0.0 1.0 80.0 4 C A' + chr(10),
        encoding='utf-8',
    )
    inspected = design_engine.inspect_raw_cif_chains(cif)
    assert inspected['designed_chains'] == ['A']
    assert inspected['designable_positions'] == {'A': [2, 3]}
    assert inspected['fixed_positions'] == {'A': [1, 4]}
    assert inspected['masked_nucleic_residues'] == 2
    assert inspected['polymer_types'] == {'A': 'rna'}

    _, pub = design_engine.publish_backbone_designs(
        output_dir=tmp_path,
        predictions_dir=tmp_path / 'predictions',
        request={'job_id': 'job_rna', 'design_task': 'unconditional', 'emit_poly_gly_pdb': True, 'task_metas': []},
        input_json_path=None,
        run_manifest_path=None,
        native_returncode=0,
    )
    assert pub['emitted_sample_count'] == 1
    manifest = json.loads((tmp_path / 'design_manifest.json').read_text(encoding='utf-8'))
    assert len(manifest) == 1
    row = manifest[0]
    assert row['structure_path'].endswith('.cif')
    assert row['inverse_fold_pdb_path'] is None
    assert row['inverse_fold_handoff_ready'] is False
    assert row['designable_positions'] == {'A': [2, 3]}
    assert row['fixed_positions'] == {'A': [1, 4]}
