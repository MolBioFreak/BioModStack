from __future__ import annotations

import json
import subprocess
import sys
import warnings
from pathlib import Path

import pytest
import yaml

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SCRIPTS_DIR = REPO_ROOT / 'scripts'
NO_MSA = REPO_ROOT / 'lib' / 'NO_MSA'

for _path in (str(API_ROOT), str(SCRIPTS_DIR), str(REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import prep_boltzgen
import prep_opendde_batch
import prep_protenix_batch
import protenix_constraint_utils
import screen_rfantibody_backbones as rfa_screen
import validate_ppiflow_roles
from services import structure_utils


def _atom_line(
    serial: int,
    chain: str,
    resnum: int,
    x: float,
    y: float = 0.0,
    z: float = 0.0,
    *,
    resname: str = 'ALA',
    atom_name: str = 'CA',
    icode: str = '',
    element: str = 'C',
    record: str = 'ATOM',
) -> str:
    return (
        f'{record:<6}{serial:5d} {atom_name:^4} {resname:>3} {chain}{resnum:4d}{icode:1s}   '
        f'{x:8.3f}{y:8.3f}{z:8.3f}  1.00 20.00          {element:>2}'
    ) + chr(10)


def _write_mmcif(path: Path, rows: list[tuple[str, int, str, str, float, float, float]]) -> None:
    lines = [
        'data_fixture',
        'loop_',
        '_atom_site.group_PDB',
        '_atom_site.id',
        '_atom_site.type_symbol',
        '_atom_site.label_atom_id',
        '_atom_site.label_alt_id',
        '_atom_site.label_comp_id',
        '_atom_site.label_asym_id',
        '_atom_site.label_entity_id',
        '_atom_site.label_seq_id',
        '_atom_site.pdbx_PDB_ins_code',
        '_atom_site.Cartn_x',
        '_atom_site.Cartn_y',
        '_atom_site.Cartn_z',
        '_atom_site.occupancy',
        '_atom_site.B_iso_or_equiv',
        '_atom_site.auth_seq_id',
        '_atom_site.auth_comp_id',
        '_atom_site.auth_asym_id',
        '_atom_site.auth_atom_id',
        '_atom_site.pdbx_PDB_model_num',
    ]
    chain_entity: dict[str, int] = {}
    chain_seq: dict[str, int] = {}
    for idx, (chain, resnum, icode, resname, x, y, z) in enumerate(rows, start=1):
        if chain not in chain_entity:
            chain_entity[chain] = len(chain_entity) + 1
        chain_seq[chain] = chain_seq.get(chain, 0) + 1
        ins_tok = icode if icode else '?'
        lines.append(
            f'ATOM {idx} C CA . {resname} {chain} {chain_entity[chain]} {chain_seq[chain]} '
            f'{ins_tok} {x:.3f} {y:.3f} {z:.3f} 1.00 20.00 {resnum} {resname} {chain} CA 1'
        )
    path.write_text(chr(10).join(lines) + chr(10), encoding='utf-8')


# ---------------------------------------------------------------------------
# #1: scripts/prep_boltz_batch.py
# ---------------------------------------------------------------------------

def test_prep_boltz_batch_maps_author_selectors_aliases_models_and_filters_chains(tmp_path: Path) -> None:
    design_pdb = tmp_path / 'cand_01.pdb'
    design_pdb.write_text(
        _atom_line(1, 'H', 1, 0.0, resname='ALA')
        + _atom_line(2, 'H', 2, 3.8, resname='GLY')
        + _atom_line(3, 'T', 1, 10.0, resname='TYR')
        + _atom_line(4, 'T', 2, 13.8, resname='SER')
        + _atom_line(5, 'T', 3, 17.6, resname='VAL')
        + 'END' + chr(10),
        encoding='utf-8',
    )
    target_pdb = tmp_path / 'target.pdb'
    target_pdb.write_text(
        'MODEL        1' + chr(10)
        + _atom_line(1, 'X', 10, 0.0, resname='ALA')
        + 'ENDMDL' + chr(10)
        + 'MODEL        2' + chr(10)
        + _atom_line(2, 'X', -5, 0.0, resname='TYR')
        + _atom_line(3, 'X', 42, 3.8, resname='SER')
        + _atom_line(4, 'X', 42, 7.6, resname='VAL', icode='A')
        + 'ENDMDL' + chr(10) + 'END' + chr(10),
        encoding='utf-8',
    )
    out_dir = tmp_path / 'yamls'
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / 'prep_boltz_batch.py'),
            '--pdb_files', str(design_pdb),
            '--msa_path', str(NO_MSA),
            '--out_dir', str(out_dir),
            '--binder_chains', 'H',
            '--target_chains', 'T',
            '--target_pdb', str(target_pdb),
            '--source_target_chains', 'X',
            '--target_model_number', '2',
            '--epitope_residues', 'X42A,X:-5,X:42,Z:1,H:1,X:99',
            '--pocket_max_distance', '7.5',
            '--pocket_force',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = yaml.safe_load((out_dir / 'cand_01.yaml').read_text(encoding='utf-8'))
    pocket = payload['constraints'][0]['pocket']
    assert pocket['binder'] == 'H'
    assert pocket['contacts'] == [['T', 3], ['T', 1], ['T', 2]]
    assert all(isinstance(pos, int) for _cid, pos in pocket['contacts'])
    assert pocket['max_distance'] == pytest.approx(7.5)
    assert pocket['force'] is True


def test_prep_boltz_batch_multichar_cif_target_and_input_pdb_fallback(tmp_path: Path) -> None:
    design_pdb = tmp_path / 'cand_cif.pdb'
    design_pdb.write_text(
        _atom_line(1, 'H', 1, 0.0, resname='ALA')
        + _atom_line(2, 'T', 1, 10.0, resname='TYR')
        + _atom_line(3, 'T', 2, 13.8, resname='SER')
        + _atom_line(4, 'T', 3, 17.6, resname='VAL')
        + 'END' + chr(10),
        encoding='utf-8',
    )
    target_cif = tmp_path / 'target.cif'
    _write_mmcif(
        target_cif,
        [
            ('AA', 101, '', 'TYR', 0.0, 0.0, 0.0),
            ('AA', 102, '', 'SER', 3.8, 0.0, 0.0),
            ('AA', 102, 'A', 'VAL', 7.6, 0.0, 0.0),
        ],
    )
    out_dir = tmp_path / 'yamls_cif'
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / 'prep_boltz_batch.py'),
            '--pdb_files', str(design_pdb),
            '--msa_path', str(NO_MSA),
            '--out_dir', str(out_dir),
            '--binder_chains', 'H',
            '--target_chains', 'T',
            '--target_pdb', str(target_cif),
            '--source_target_chains', 'AA',
            '--epitope_residues', 'AA:102A,MISSING:1',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = yaml.safe_load((out_dir / 'cand_cif.yaml').read_text(encoding='utf-8'))
    assert payload['constraints'] == [
        {'pocket': {'binder': 'H', 'contacts': [['T', 3]], 'max_distance': 8.0, 'force': False}}
    ]

    direct_pdb = tmp_path / 'cand_direct.pdb'
    direct_pdb.write_text(
        _atom_line(1, 'H', 1, 0.0, resname='ALA')
        + _atom_line(2, 'A', -5, 10.0, resname='TYR')
        + _atom_line(3, 'A', 42, 13.8, resname='SER')
        + _atom_line(4, 'A', 42, 17.6, resname='VAL', icode='A')
        + 'END' + chr(10),
        encoding='utf-8',
    )
    out_direct = tmp_path / 'yamls_direct'
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / 'prep_boltz_batch.py'),
            '--pdb_files', str(direct_pdb),
            '--msa_path', str(NO_MSA),
            '--out_dir', str(out_direct),
            '--binder_chains', 'H',
            '--target_chains', 'A',
            '--epitope_residues', 'A42A,A:-5,NOCHAIN:1',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    direct_payload = yaml.safe_load((out_direct / 'cand_direct.yaml').read_text(encoding='utf-8'))
    assert direct_payload['constraints'][0]['pocket']['contacts'] == [['A', 3], ['A', 1]]

    out_blind = tmp_path / 'yamls_blind'
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / 'prep_boltz_batch.py'),
            '--pdb_files', str(direct_pdb),
            '--msa_path', str(NO_MSA),
            '--out_dir', str(out_blind),
            '--binder_chains', 'H',
            '--target_chains', 'A',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    blind_payload = yaml.safe_load((out_blind / 'cand_direct.yaml').read_text(encoding='utf-8'))
    assert 'constraints' not in blind_payload


# ---------------------------------------------------------------------------
# #2 and R2: prepare_protenix_constraints.py, protenix_constraint_utils.py, modules/protenix.nf
# ---------------------------------------------------------------------------

def test_prepare_protenix_constraints_author_selectors_alias_model_and_no_silent_autopocket(tmp_path: Path) -> None:
    input_json = tmp_path / 'input.json'
    input_json.write_text(
        json.dumps([
            {
                'name': 'complex1',
                'sequences': [
                    {'proteinChain': {'id': ['B'], 'sequence': 'ACDE', 'count': 1}},
                    {'proteinChain': {'id': ['T'], 'sequence': 'YSV', 'count': 1}},
                ],
            }
        ]),
        encoding='utf-8',
    )
    target_pdb = tmp_path / 'target.pdb'
    target_pdb.write_text(
        'MODEL        1' + chr(10)
        + _atom_line(1, 'X', 1, 0.0, resname='ALA')
        + 'ENDMDL' + chr(10)
        + 'MODEL        2' + chr(10)
        + _atom_line(2, 'X', -5, 0.0, resname='TYR')
        + _atom_line(3, 'X', 42, 3.8, resname='SER')
        + _atom_line(4, 'X', 42, 7.6, resname='VAL', icode='A')
        + 'ENDMDL' + chr(10) + 'END' + chr(10),
        encoding='utf-8',
    )

    out_mapped = tmp_path / 'mapped.json'
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / 'prepare_protenix_constraints.py'),
            '--input_json', str(input_json),
            '--output_json', str(out_mapped),
            '--binder_chains', 'B',
            '--predicted_target_chains', 'T',
            '--source_target_chains', 'X',
            '--target_pdb', str(target_pdb),
            '--target_model_number', '2',
            '--epitope_residues', 'X42A,X:-5,X:42A,X:99',
            '--auto-pocket-if-missing',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    mapped_payload = json.loads(out_mapped.read_text(encoding='utf-8'))
    pocket = mapped_payload[0]['constraint']['pocket']
    assert pocket['binder_chain'] == {'entity': 1, 'copy': 1}
    assert pocket['contact_residues'] == [
        {'entity': 2, 'copy': 1, 'position': 3},
        {'entity': 2, 'copy': 1, 'position': 1},
    ]

    out_unmapped = tmp_path / 'unmapped.json'
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / 'prepare_protenix_constraints.py'),
            '--input_json', str(input_json),
            '--output_json', str(out_unmapped),
            '--binder_chains', 'B',
            '--predicted_target_chains', 'T',
            '--source_target_chains', 'X',
            '--target_pdb', str(target_pdb),
            '--target_model_number', '2',
            '--epitope_residues', 'Z:999',
            '--auto-pocket-if-missing',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    unmapped_payload = json.loads(out_unmapped.read_text(encoding='utf-8'))
    assert 'constraint' not in unmapped_payload[0]

    target_cif = tmp_path / 'target.cif'
    _write_mmcif(
        target_cif,
        [
            ('AA', 101, '', 'TYR', 0.0, 0.0, 0.0),
            ('AA', 102, '', 'SER', 3.8, 0.0, 0.0),
            ('AA', 102, 'A', 'VAL', 7.6, 0.0, 0.0),
        ],
    )
    out_cif = tmp_path / 'cif.json'
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / 'prepare_protenix_constraints.py'),
            '--input_json', str(input_json),
            '--output_json', str(out_cif),
            '--binder_chains', 'B',
            '--predicted_target_chains', 'T',
            '--source_target_chains', 'AA',
            '--target_pdb', str(target_cif),
            '--epitope_residues', 'AA:102A',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    cif_payload = json.loads(out_cif.read_text(encoding='utf-8'))
    assert cif_payload[0]['constraint']['pocket']['contact_residues'] == [
        {'entity': 2, 'copy': 1, 'position': 3}
    ]


def test_protenix_add_pocket_constraint_length_validation_and_r2_target_restriction() -> None:
    entry_short = {
        'sequences': [
            {'proteinChain': {'id': ['H'], 'sequence': 'ACDEF', 'count': 1}},
            {'proteinChain': {'id': ['T'], 'sequence': 'YSV', 'count': 1}},
        ]
    }
    assert protenix_constraint_utils.add_pocket_constraint(
        entry_short,
        binder_chain_ids=['H'],
        target_residue_specs=[('T', 42), ('T', 0), ('T', -5)],
        target_chain_ids=['T'],
    ) is False
    assert 'constraint' not in entry_short

    entry_self = {
        'sequences': [
            {'proteinChain': {'id': ['H'], 'sequence': 'ACDEF', 'count': 1}},
            {'proteinChain': {'id': ['L'], 'sequence': 'GHIKL', 'count': 1}},
            {'proteinChain': {'id': ['T'], 'sequence': 'YSV', 'count': 1}},
        ]
    }
    assert protenix_constraint_utils.add_pocket_constraint(
        entry_self,
        binder_chain_ids=['H', 'L'],
        target_residue_specs=[('H', 1), ('L', 2)],
    ) is False
    assert 'constraint' not in entry_self

    assert protenix_constraint_utils.add_pocket_constraint(
        entry_self,
        binder_chain_ids=['H', 'L'],
        target_residue_specs=[('H', 1), ('L', 2), ('T', 2), ('T', 42)],
        target_chain_ids=['H', 'T'],
    ) is True
    assert entry_self['constraint']['pocket']['binder_chain'] == {'entity': 1, 'copy': 1}
    assert entry_self['constraint']['pocket']['contact_residues'] == [
        {'entity': 3, 'copy': 1, 'position': 2}
    ]


def test_protenix_nf_gates_auto_pocket_on_explicit_epitope() -> None:
    nf_text = (REPO_ROOT / 'modules' / 'protenix.nf').read_text(encoding='utf-8')
    assert 'def hasExplicitEpitope = !epitopeResiduesCsv.toString().trim().isEmpty()' in nf_text
    assert "${hasExplicitEpitope ? '' : '--auto-pocket-if-missing'}" in nf_text


# ---------------------------------------------------------------------------
# #5 batch writers: prep_protenix_batch.py and prep_opendde_batch.py
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('module', [prep_protenix_batch, prep_opendde_batch])
def test_batch_writers_resolve_epitope_residues_author_and_legacy_ordinal(module) -> None:
    residue_positions = {
        ('AA', 101, ''): 1,
        ('AA', 102, ''): 2,
        ('AA', 102, 'A'): 3,
        ('A', -5, ''): 1,
        ('A', -4, ''): 2,
        ('A', 10, ''): 3,
        ('X', 42, ''): 1,
        ('X', 42, 'A'): 2,
    }
    aliases = {'AA': 'T', 'X': 'U'}

    resolved = module.resolve_epitope_residues(
        'AA:102A,A:-5,X:2,X:42,X42A,AA102A,A-5',
        residue_positions,
        aliases,
    )
    assert resolved == [
        ('T', 3),
        ('A', 1),
        ('U', 2),
        ('U', 1),
        ('U', 2),
        ('T', 3),
        ('A', 1),
    ]

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        bad = module.resolve_epitope_residues('AA:102B,A:-99,X:99', residue_positions, aliases)
    assert bad == []
    assert len(caught) == 3


def test_prep_opendde_batch_preserves_blind_default_and_maps_negative_and_insertion(tmp_path: Path) -> None:
    pdb_path = tmp_path / 'cand.pdb'
    pdb_path.write_text(
        _atom_line(1, 'H', 1, 0.0, resname='ALA')
        + _atom_line(2, 'H', 2, 3.8, resname='GLY')
        + _atom_line(3, 'A', -5, 10.0, resname='TYR')
        + _atom_line(4, 'A', 42, 13.8, resname='SER')
        + _atom_line(5, 'A', 42, 17.6, resname='VAL', icode='A')
        + 'END' + chr(10),
        encoding='utf-8',
    )
    blind_json = tmp_path / 'blind.json'
    assert prep_opendde_batch.main([
        '--pdb_files', str(pdb_path),
        '--out_json', str(blind_json),
        '--default_binder_chains', 'H',
        '--target_chains', 'A',
        '--epitope_residues', 'A:-5,A:42A',
    ]) == 0
    blind_entries = json.loads(blind_json.read_text(encoding='utf-8'))
    assert 'distance_constraint' not in blind_entries[0]

    guided_json = tmp_path / 'guided.json'
    assert prep_opendde_batch.main([
        '--pdb_files', str(pdb_path),
        '--out_json', str(guided_json),
        '--default_binder_chains', 'H',
        '--target_chains', 'A',
        '--epitope_residues', 'A:-5,A:42A,A:99',
        '--enable_epitope_constraint',
    ]) == 0
    guided_entries = json.loads(guided_json.read_text(encoding='utf-8'))
    assert guided_entries[0]['distance_constraint']['site'][0]['site'] == [
        {'entity': 2, 'copy': 1, 'positions': [1, 3]}
    ]


# ---------------------------------------------------------------------------
# #6, G1, G2, G3: structure_utils.py and screen_rfantibody_backbones.py
# ---------------------------------------------------------------------------

def _score_both(
    pdb_path: Path,
    epitope_residues: list[str],
    *,
    antibody_chain=None,
    target_chain=None,
    reference_target_pdb: Path | None = None,
) -> tuple[dict, dict]:
    su_metrics = structure_utils.compute_contact_geometry_metrics(
        pdb_path=pdb_path,
        epitope_residues=epitope_residues,
        antibody_chain=antibody_chain,
        target_chain=target_chain,
        reference_target_pdb=reference_target_pdb,
    )
    rfa_raw = rfa_screen.compute_geometry_metrics(
        pdb_path=pdb_path,
        epitope_residues=epitope_residues,
        antibody_chain=antibody_chain,
        target_chain=target_chain,
        target_contact_distance_threshold=12.0,
        epitope_contact_distance_threshold=8.0,
        reference_target_pdb=reference_target_pdb,
    )
    rfa_whole = {**rfa_raw, **rfa_raw['screening_metrics_by_scope']['whole_antibody']}
    return su_metrics, rfa_whole


def test_residue_spec_parsers_match_identically_for_all_formats() -> None:
    inputs = ['H1:12', 'AA:45', 'AA45', '1:45', 'A45-47', 'A:45-47', 'A:-5', 'A-5', 'T45', 'T45A', 'T:45A']
    expected = [
        ('H1', 12, ''),
        ('AA', 45, ''),
        ('AA', 45, ''),
        ('1', 45, ''),
        ('A', 45, ''), ('A', 46, ''), ('A', 47, ''),
        ('A', 45, ''), ('A', 46, ''), ('A', 47, ''),
        ('A', -5, ''),
        ('A', -5, ''),
        ('T', 45, ''),
        ('T', 45, 'A'),
        ('T', 45, 'A'),
    ]
    assert structure_utils._parse_residue_specs(inputs) == expected
    assert rfa_screen.parse_residue_specs(inputs) == expected


def test_insertion_code_distinction_and_multichar_cif_scoring(tmp_path: Path) -> None:
    pdb_path = tmp_path / 'ins_complex.pdb'
    pdb_path.write_text(
        _atom_line(1, 'H', 1, 0.0, resname='ALA')
        + _atom_line(2, 'T', 45, 25.0, resname='TYR', icode='')
        + _atom_line(3, 'T', 45, 5.0, resname='GLY', icode='A')
        + _atom_line(4, 'T', -5, 7.0, resname='SER')
        + 'END' + chr(10),
        encoding='utf-8',
    )

    su_plain, rfa_plain = _score_both(pdb_path, ['T45'], antibody_chain='H', target_chain='T')
    for metrics in (su_plain, rfa_plain):
        assert metrics['epitope_residue_count'] == 1
        assert metrics['epitope_min_distance'] == pytest.approx(25.0)
        assert metrics['epitope_contact_count'] == 0
        assert metrics['epitope_nearest_target_residue'] == 'T45:TYR'

    su_ins, rfa_ins = _score_both(pdb_path, ['T45A'], antibody_chain='H', target_chain='T')
    for metrics in (su_ins, rfa_ins):
        assert metrics['epitope_residue_count'] == 1
        assert metrics['epitope_min_distance'] == pytest.approx(5.0)
        assert metrics['epitope_contact_count'] == 1
        assert metrics['epitope_nearest_target_residue'] == 'T45A:GLY'

    # Both T45 and T45A together keep distinct per-hotspot keys and distances
    rfa_both = rfa_screen.compute_geometry_metrics(
        pdb_path=pdb_path,
        epitope_residues=['T45', 'T45A'],
        antibody_chain='H',
        target_chain='T',
        target_contact_distance_threshold=12.0,
        epitope_contact_distance_threshold=8.0,
        reference_target_pdb=None,
    )
    hs = rfa_both['rfa_hotspot_metrics_by_scope']['whole_antibody']
    assert set(hs.keys()) == {'T45:TYR', 'T45A:GLY'}
    assert hs['T45:TYR']['ca_min_distance'] == pytest.approx(25.0)
    assert hs['T45A:GLY']['ca_min_distance'] == pytest.approx(5.0)

    su_neg1, rfa_neg1 = _score_both(pdb_path, ['T:-5'], antibody_chain='H', target_chain='T')
    su_neg2, rfa_neg2 = _score_both(pdb_path, ['T-5'], antibody_chain='H', target_chain='T')
    for metrics in (su_neg1, rfa_neg1, su_neg2, rfa_neg2):
        assert metrics['epitope_residue_count'] == 1
        assert metrics['epitope_min_distance'] == pytest.approx(7.0)

    cif_path = tmp_path / 'multichar.cif'
    _write_mmcif(
        cif_path,
        [
            ('H1', 12, '', 'ALA', 0.0, 0.0, 0.0),
            ('AA', 45, '', 'TYR', 6.0, 0.0, 0.0),
            ('AA', 45, 'A', 'GLY', 30.0, 0.0, 0.0),
        ],
    )
    su_cif, rfa_cif = _score_both(cif_path, ['AA:45'], antibody_chain='H1', target_chain='AA')
    for metrics in (su_cif, rfa_cif):
        assert metrics['detected_antibody_chains'] == 'H1'
        assert metrics['detected_target_chain'] == 'AA'
        assert metrics['epitope_residue_count'] == 1
        assert metrics['epitope_min_distance'] == pytest.approx(6.0)


def test_g1_explicit_chain_hints_override_conventional_hl_bt(tmp_path: Path) -> None:
    pdb_path = tmp_path / 'g1_complex.pdb'
    pdb_path.write_text(
        _atom_line(1, 'A', 1, 0.0, resname='ALA')
        + _atom_line(2, 'H', 10, 4.0, resname='TYR')
        + _atom_line(3, 'L', 10, 40.0, resname='SER')
        + _atom_line(4, 'B', 10, 50.0, resname='VAL')
        + 'END' + chr(10),
        encoding='utf-8',
    )

    su_explicit, rfa_explicit = _score_both(pdb_path, ['H10'], antibody_chain='A', target_chain='H')
    for metrics in (su_explicit, rfa_explicit):
        assert metrics['detected_antibody_chains'] == 'A'
        assert metrics['detected_target_chain'] == 'H'
        assert metrics['epitope_min_distance'] == pytest.approx(4.0)

    su_fallback, rfa_fallback = _score_both(pdb_path, ['B10'], antibody_chain='Z', target_chain='B')
    for metrics in (su_fallback, rfa_fallback):
        assert metrics['detected_antibody_chains'] == 'H,L'
        assert metrics['detected_target_chain'] == 'B'

    # Explicit H antibody + L target must NOT let H pull L into antibody chains
    su_hl, rfa_hl = _score_both(pdb_path, ['L10'], antibody_chain='H', target_chain='L')
    for metrics in (su_hl, rfa_hl):
        assert metrics['detected_antibody_chains'] == 'H'
        assert metrics['detected_target_chain'] == 'L'
        assert metrics['epitope_min_distance'] == pytest.approx(36.0)


def test_g2_scores_all_resolved_target_chains_order_invariantly(tmp_path: Path) -> None:
    pdb_path = tmp_path / 'g2_multitarget.pdb'
    pdb_path.write_text(
        _atom_line(1, 'H', 1, 0.0, resname='ALA')
        + _atom_line(2, 'T', 1, 30.0, resname='TYR')
        + _atom_line(3, 'T', 2, 34.0, resname='SER')
        + _atom_line(4, 'U', 1, 5.0, resname='VAL')
        + _atom_line(5, 'U', 2, 9.0, resname='LEU')
        + _atom_line(6, 'U', 3, 15.0, resname='ILE')
        + 'END' + chr(10),
        encoding='utf-8',
    )
    su_tu, rfa_tu = _score_both(pdb_path, ['T1', 'U1'], antibody_chain='H', target_chain='T,U')
    su_ut, rfa_ut = _score_both(pdb_path, ['T1', 'U1'], antibody_chain='H', target_chain='U,T')

    for a, b in ((su_tu, su_ut), (rfa_tu, rfa_ut), (su_tu, rfa_tu)):
        assert a['target_residue_count'] == b['target_residue_count'] == 5
        assert a['epitope_residue_count'] == b['epitope_residue_count'] == 2
        assert a['target_min_distance'] == pytest.approx(b['target_min_distance'])
        assert a['target_min_distance'] == pytest.approx(5.0)
        assert a['epitope_min_distance'] == pytest.approx(b['epitope_min_distance'])
        assert a['epitope_min_distance'] == pytest.approx(5.0)
        assert a['target_contact_count'] == b['target_contact_count'] == 1
        assert a['epitope_contact_count'] == b['epitope_contact_count'] == 1


def test_g3_per_residue_reference_mapping_does_not_short_circuit(tmp_path: Path) -> None:
    ref_pdb = tmp_path / 'ref_target.pdb'
    ref_pdb.write_text(
        _atom_line(1, 'T', 1, 30.0, resname='TYR')
        + _atom_line(2, 'T', 10, 25.0, resname='SER')
        + _atom_line(3, 'T', 15, 20.0, resname='VAL')
        + _atom_line(4, 'T', 20, 4.5, resname='LEU')
        + _atom_line(5, 'T', 25, 18.0, resname='ILE')
        + 'END' + chr(10),
        encoding='utf-8',
    )
    design_pdb = tmp_path / 'renumbered_design.pdb'
    design_pdb.write_text(
        _atom_line(1, 'H', 1, 0.0, resname='ALA')
        + _atom_line(2, 'T', 1, 30.0, resname='TYR')
        + _atom_line(3, 'T', 2, 25.0, resname='SER')
        + _atom_line(4, 'T', 3, 20.0, resname='VAL')
        + _atom_line(5, 'T', 4, 4.5, resname='LEU')
        + _atom_line(6, 'T', 5, 18.0, resname='ILE')
        + 'END' + chr(10),
        encoding='utf-8',
    )

    su_m, rfa_m = _score_both(
        design_pdb,
        ['T1', 'T20'],
        antibody_chain='H',
        target_chain='T',
        reference_target_pdb=ref_pdb,
    )
    for metrics in (su_m, rfa_m):
        assert metrics['epitope_mapping_mode'] == 'reference_order'
        assert metrics['epitope_residue_count'] == 2
        assert metrics['epitope_min_distance'] == pytest.approx(4.5)
        assert metrics['epitope_contact_count'] == 1
        assert metrics['epitope_nearest_target_residue'] == 'T4:LEU'


# ---------------------------------------------------------------------------
# #6 legacy BoltzGen: scripts/prep_boltzgen.py::parse_binding_site
# ---------------------------------------------------------------------------

def test_prep_boltzgen_parse_binding_site_multichar_insertions_and_negative() -> None:
    parsed = prep_boltzgen.parse_binding_site(
        'AA45,H100A,A:-5,A:-5--2,A:-5-2,A-5,AA:102A,H1:12,1:45-50,A:2..5'
    )
    assert parsed == [
        ('AA', 45, 45),
        ('H', 100, 100),
        ('A', -5, -5),
        ('A', -5, -2),
        ('A', -5, 2),
        ('A', -5, -5),
        ('AA', 102, 102),
        ('H1', 12, 12),
        ('1', 45, 50),
        ('A', 2, 5),
    ]


# ---------------------------------------------------------------------------
# #11 preflight: scripts/validate_ppiflow_roles.py
# ---------------------------------------------------------------------------

def test_validate_ppiflow_roles_accepts_colon_and_compact_tokens(tmp_path: Path) -> None:
    pdb_path = tmp_path / 'ab_complex.pdb'
    pdb_path.write_text(
        _atom_line(1, 'H', 1, 0.0, resname='ALA')
        + _atom_line(2, 'T', 11, 5.0, resname='TYR', icode='A')
        + _atom_line(3, 'T', -5, 8.0, resname='SER')
        + 'END' + chr(10),
        encoding='utf-8',
    )
    assert validate_ppiflow_roles.roles(pdb_path, 'H', '', 'T', 'T11A,T:11A,T:-5,T-5') == 'T'

    with pytest.raises(ValueError, match='does not identify'):
        validate_ppiflow_roles.roles(pdb_path, 'H', '', 'T', 'AA:18')

    with pytest.raises(ValueError, match='absent'):
        validate_ppiflow_roles.roles(pdb_path, 'H', '', 'T', 'T:11B')

    cif_path = tmp_path / 'ab_multichar.cif'
    _write_mmcif(
        cif_path,
        [
            ('H', 1, '', 'ALA', 0.0, 0.0, 0.0),
            ('AA', 18, '', 'TYR', 5.0, 0.0, 0.0),
            ('AA', -5, '', 'SER', 8.0, 0.0, 0.0),
        ],
    )
    assert validate_ppiflow_roles.roles(cif_path, 'H', '', 'AA', 'AA:18,AA:-5') == 'AA'
    with pytest.raises(ValueError, match='absent'):
        validate_ppiflow_roles.roles(cif_path, 'H', '', 'AA', 'AA:99')
