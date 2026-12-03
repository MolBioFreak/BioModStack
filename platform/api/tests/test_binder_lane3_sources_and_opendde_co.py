"""Lane 3 tests: mmCIF/PDB source extraction, normalization, .ent support, and OpenDDE CO MODEL/motif compiler."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import gemmi
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SCRIPTS_DIR = REPO_ROOT / 'scripts'
for _p in (str(API_ROOT), str(SCRIPTS_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import extract_chain
import normalize_target_pdb
import opendde_backbone_design as obd
from model_registry import ModelRegistry
from routers import boltzgen as boltzgen_router
from routers import files as files_router
from services.boltzgen_source_positions import boltzgen_source_positions


# ---------------------------------------------------------------------------
# Three distinct valid mmCIF layouts
# ---------------------------------------------------------------------------

MMCIF_LAYOUT_1_MULTIMODEL = '''data_layout1
_cell.length_a 50.0
_cell.length_b 50.0
_cell.length_c 50.0
_cell.angle_alpha 90.0
_cell.angle_beta 90.0
_cell.angle_gamma 90.0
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
ATOM 1 N N  A ALA A 1 1 ? 1.0 2.0 3.0 0.6 20.0 -5 ALA AB N  1
ATOM 2 N N  B ALA A 1 1 ? 1.1 2.0 3.0 0.4 20.0 -5 ALA AB N  1
ATOM 3 C CA . ALA A 1 1 ? 2.0 2.0 3.0 1.0 20.0 -5 ALA AB CA 1
ATOM 4 H H  . ALA A 1 1 ? 2.5 2.0 3.0 1.0 20.0 -5 ALA AB H  1
ATOM 5 C CA . GLY A 1 2 A 3.0 2.0 3.0 1.0 20.0 7 GLY AB CA 1
HETATM 6 O O . HOH C 2 . ? 5.0 5.0 5.0 1.0 20.0 101 HOH AB O 1
HETATM 7 ZN ZN . ZN D 3 . ? 6.0 6.0 6.0 1.0 20.0 201 ZN AB ZN 1
ATOM 8 C CA . SER B 4 1 ? 4.0 5.0 6.0 1.0 20.0 1 SER a CA 1
ATOM 9 C CA . TRP E 5 1 ? 4.5 5.0 6.0 1.0 20.0 1 TRP A CA 1
ATOM 10 C CA . MET A 1 1 ? 7.0 8.0 9.0 1.0 20.0 -5 MET AB CA 2
ATOM 11 C CA . TYR A 1 2 ? 8.0 8.0 9.0 1.0 20.0 7 TYR AB CA 2
'''

MMCIF_LAYOUT_2_REORDERED_WRAPPED = '''data_layout2
# Reordered columns, wrapped rows, quoted atom name, label_asym_id only, no model_num
loop_
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.label_asym_id
_atom_site.label_comp_id
_atom_site.label_atom_id
_atom_site.label_seq_id
_atom_site.type_symbol
_atom_site.group_PDB
_atom_site.id
_atom_site.label_alt_id
1.0 2.0 3.0 A ALA
'CA' 1 C ATOM 1 .
2.0 3.0 4.0 A GLY CA 2 C ATOM 2 .
4.0 5.0 6.0 a TRP CA 1 C ATOM 3 .
'''

MMCIF_LAYOUT_3_NONLOOP_SINGLE = '''data_layout3
# Valid single-row non-loop key-value _atom_site mmCIF
_atom_site.group_PDB ATOM
_atom_site.id 1
_atom_site.type_symbol C
_atom_site.label_atom_id CA
_atom_site.label_alt_id .
_atom_site.label_comp_id VAL
_atom_site.label_asym_id X
_atom_site.label_entity_id 1
_atom_site.label_seq_id 1
_atom_site.Cartn_x 1.0
_atom_site.Cartn_y 2.0
_atom_site.Cartn_z 3.0
_atom_site.occupancy 1.0
_atom_site.B_iso_or_equiv 15.0
_atom_site.auth_asym_id Z1
_atom_site.auth_seq_id 42
'''


def _pdb_atom(
    serial: int,
    atom_name: str,
    resname: str,
    chain: str,
    resseq: int,
    icode: str = ' ',
    x: float = 1.0,
    y: float = 2.0,
    z: float = 3.0,
    altloc: str = ' ',
    element: str = 'C',
    record: str = 'ATOM',
) -> str:
    atom_field = f' {atom_name:<3s}' if len(atom_name) < 4 else atom_name[:4]
    return (
        f'{record:<6s}{serial:5d} {atom_field:4s}{altloc:1s}{resname:>3s} '
        f'{chain:1s}{resseq:4d}{icode:1s}   '
        f'{x:8.3f}{y:8.3f}{z:8.3f}{1.0:6.2f}{20.0:6.2f}          {element:>2s}  '
    )


def _build_files_client(monkeypatch: pytest.MonkeyPatch, root: Path) -> TestClient:
    app = FastAPI()
    app.include_router(files_router.router, prefix='/api/files')
    app.dependency_overrides[files_router.get_governed_ngs_result_roots] = lambda: ()
    monkeypatch.setattr(files_router, '_allowed_lexical_path', lambda p: (root / p).resolve())
    monkeypatch.setattr(files_router, 'resolve_allowed_path', lambda p: (root / p).resolve())
    monkeypatch.setattr(
        files_router,
        'to_allowed_relative',
        lambda p: Path(p).resolve().relative_to(root.resolve()).as_posix(),
    )
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Three valid mmCIF layouts through extract_chains, normalize_target_pdb, and files API
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ('filename', 'content', 'chain_id', 'model_number', 'expected_resnames'),
    [
        ('layout1.cif', MMCIF_LAYOUT_1_MULTIMODEL, 'AB', 2, ['MET', 'TYR']),
        ('layout2.mmcif', MMCIF_LAYOUT_2_REORDERED_WRAPPED, 'a', None, ['TRP']),
        ('layout3.cif', MMCIF_LAYOUT_3_NONLOOP_SINGLE, 'Z1', 1, ['VAL']),
    ],
    ids=['layout1_multimodel', 'layout2_reordered_wrapped', 'layout3_nonloop_single'],
)
def test_three_mmcif_layouts_through_extract_chains_and_files_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    content: str,
    chain_id: str,
    model_number: int | None,
    expected_resnames: list[str],
) -> None:
    inputs_dir = tmp_path / 'inputs'
    inputs_dir.mkdir()
    src = inputs_dir / filename
    src.write_text(content, encoding='utf-8')

    # Direct extract_chains check
    direct_out = tmp_path / f'direct_{filename}'
    stats = extract_chain.extract_chains(
        str(src),
        str(direct_out),
        [chain_id],
        model_number=model_number,
    )
    assert direct_out.is_file() and direct_out.stat().st_size > 0
    assert stats['chains_extracted'] == [chain_id]
    assert stats['atom_count'] == len(expected_resnames)

    parsed = gemmi.make_structure_from_block(gemmi.cif.read_file(str(direct_out)).sole_block())
    assert len(parsed) == 1
    assert parsed[0].num == 1
    assert [c.name for c in parsed[0]] == [chain_id]
    assert [r.name for r in parsed[0][chain_id]] == expected_resnames

    # Through FastAPI /api/files/extract-chain and /api/files/pdb/{path}
    client = _build_files_client(monkeypatch, tmp_path)
    rel_in = f'inputs/{filename}'
    form_data = {'input_path': rel_in, 'chain_id': chain_id}
    if model_number is not None:
        form_data['model_number'] = str(model_number)
    resp = client.post('/api/files/extract-chain', data=form_data)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['success'] is True
    assert body['chain_extracted'] == chain_id
    assert body['atom_count'] == len(expected_resnames)
    out_rel = body['output_path']
    if model_number is not None:
        assert f'_model{model_number}_chain{chain_id}' in out_rel
    else:
        assert f'_chain{chain_id}' in out_rel

    api_out = tmp_path / out_rel
    assert api_out.is_file() and api_out.stat().st_size > 0
    api_parsed = gemmi.make_structure_from_block(gemmi.cif.read_file(str(api_out)).sole_block())
    assert len(api_parsed) == 1
    assert [c.name for c in api_parsed[0]] == [chain_id]
    assert [r.name for r in api_parsed[0][chain_id]] == expected_resnames

    serve_resp = client.get(f'/api/files/pdb/{out_rel}')
    assert serve_resp.status_code == 200
    assert serve_resp.headers['content-type'].startswith('chemical/x-mmcif')


def test_mmcif_extract_chains_rename_renumber_case_and_missing_errors(tmp_path: Path) -> None:
    src = tmp_path / 'multi.cif'
    src.write_text(MMCIF_LAYOUT_1_MULTIMODEL, encoding='utf-8')

    # Case-distinct A vs a in mmCIF
    out_upper = tmp_path / 'upper.cif'
    out_lower = tmp_path / 'lower.cif'
    extract_chain.extract_chains(str(src), str(out_upper), ['A'], model_number=1)
    extract_chain.extract_chains(str(src), str(out_lower), ['a'], model_number=1)
    s_upper = gemmi.make_structure_from_block(gemmi.cif.read_file(str(out_upper)).sole_block())
    s_lower = gemmi.make_structure_from_block(gemmi.cif.read_file(str(out_lower)).sole_block())
    assert [c.name for c in s_upper[0]] == ['A']
    assert [r.name for r in s_upper[0]['A']] == ['TRP']
    assert [c.name for c in s_lower[0]] == ['a']
    assert [r.name for r in s_lower[0]['a']] == ['SER']

    # Rename + renumber on MODEL 2
    out_ren = tmp_path / 'renamed.cif'
    stats = extract_chain.extract_chains(
        str(src), str(out_ren), ['AB'], renumber=True, new_chain_id='T', model_number=2
    )
    assert stats['chain_renamed_to'] == 'T'
    assert stats['renumbered'] is True
    s_ren = gemmi.make_structure_from_block(gemmi.cif.read_file(str(out_ren)).sole_block())
    assert len(s_ren) == 1
    assert [c.name for c in s_ren[0]] == ['T']
    assert [(r.name, r.seqid.num) for r in s_ren[0]['T']] == [('MET', 1), ('TYR', 2)]

    # Missing model raises clean ValueError and does not leave a 0-byte output file
    missing_model_out = tmp_path / 'missing_model.cif'
    with pytest.raises(ValueError, match='Requested model 9 not found'):
        extract_chain.extract_chains(str(src), str(missing_model_out), ['AB'], model_number=9)
    assert not missing_model_out.exists()

    # Missing chain raises clean ValueError and does not leave a 0-byte output file
    missing_chain_out = tmp_path / 'missing_chain.cif'
    with pytest.raises(ValueError, match='Requested chain'):
        extract_chain.extract_chains(str(src), str(missing_chain_out), ['NOPE'], model_number=1)
    assert not missing_chain_out.exists()


@pytest.mark.parametrize(
    ('filename', 'content', 'keep_chains', 'model_number', 'expected_chain', 'expected_resnames'),
    [
        ('layout1.cif', MMCIF_LAYOUT_1_MULTIMODEL, {'AB'}, 1, 'AB', ['ALA', 'GLY']),
        ('layout2.mmcif', MMCIF_LAYOUT_2_REORDERED_WRAPPED, {'A'}, None, 'A', ['ALA', 'GLY']),
        ('layout3.cif', MMCIF_LAYOUT_3_NONLOOP_SINGLE, {'Z1'}, 1, 'Z1', ['VAL']),
    ],
    ids=['layout1_multimodel', 'layout2_reordered_wrapped', 'layout3_nonloop_single'],
)
def test_three_mmcif_layouts_through_normalize_target_pdb_cif_and_pdb_outputs(
    tmp_path: Path,
    filename: str,
    content: str,
    keep_chains: set[str],
    model_number: int | None,
    expected_chain: str,
    expected_resnames: list[str],
) -> None:
    src = tmp_path / filename
    src.write_text(content, encoding='utf-8')

    # Emit normalized mmCIF
    out_cif = tmp_path / 'normalized.cif'
    res_cif = normalize_target_pdb.normalize_pdb(
        input_path=src,
        output_path=out_cif,
        keep_chains=keep_chains,
        first_model_only=(model_number is None),
        model_number=model_number,
    )
    assert res_cif['kept_models'] == 1
    assert out_cif.is_file() and out_cif.stat().st_size > 0
    st_cif = gemmi.make_structure_from_block(gemmi.cif.read_file(str(out_cif)).sole_block())
    assert len(st_cif) == 1
    assert [c.name for c in st_cif[0]] == [expected_chain]
    assert [r.name for r in st_cif[0][expected_chain]] == expected_resnames

    # Emit normalized PDB matching .pdb output suffix
    out_pdb = tmp_path / 'normalized.pdb'
    res_pdb = normalize_target_pdb.normalize_pdb(
        input_path=src,
        output_path=out_pdb,
        keep_chains=keep_chains,
        first_model_only=(model_number is None),
        model_number=model_number,
    )
    assert res_pdb['atom_count'] == res_cif['atom_count']
    pdb_text = out_pdb.read_text(encoding='utf-8')
    assert 'MODEL' not in pdb_text
    assert 'ENDMDL' not in pdb_text
    st_pdb = gemmi.read_pdb_string(pdb_text)
    assert len(st_pdb) == 1
    assert [r.name for r in st_pdb[0][0]] == expected_resnames


def test_normalize_mmcif_honors_altloc_hydrogens_water_hetero_and_model2(tmp_path: Path) -> None:
    src = tmp_path / 'full.cif'
    src.write_text(MMCIF_LAYOUT_1_MULTIMODEL, encoding='utf-8')

    # Default drops altloc B, hydrogens, water, hetero
    out_default = tmp_path / 'default.cif'
    stats_default = normalize_target_pdb.normalize_pdb(
        src, out_default, {'AB'}, first_model_only=False, model_number=1
    )
    assert stats_default['dropped_altloc_records'] == 1
    assert stats_default['dropped_hydrogen_records'] == 1
    assert stats_default['dropped_water_records'] == 1
    assert stats_default['dropped_hetero_records'] == 1
    assert stats_default['retained_altlocs'] == ['A']
    assert stats_default['atom_count'] == 3
    st_def = gemmi.make_structure_from_block(gemmi.cif.read_file(str(out_default)).sole_block())
    # Altloc cleared after selecting conformer A
    for res in st_def[0]['AB']:
        for atom in res:
            assert atom.altloc == chr(0)

    # Keep altloc B + hydrogens + water + hetero
    out_all = tmp_path / 'all.cif'
    stats_all = normalize_target_pdb.normalize_pdb(
        src,
        out_all,
        {'AB'},
        first_model_only=False,
        model_number=1,
        selected_altloc='B',
        keep_hydrogens=True,
        keep_water=True,
        keep_hetero=True,
    )
    assert stats_all['retained_altlocs'] == ['B']
    assert stats_all['dropped_altloc_records'] == 1
    assert stats_all['dropped_hydrogen_records'] == 0
    assert stats_all['dropped_water_records'] == 0
    assert stats_all['dropped_hetero_records'] == 0
    assert stats_all['atom_count'] == 6

    # Explicit MODEL 2 selection
    out_m2 = tmp_path / 'model2.pdb'
    stats_m2 = normalize_target_pdb.normalize_pdb(
        src, out_m2, {'AB'}, first_model_only=False, model_number=2
    )
    assert stats_m2['atom_count'] == 2
    st_m2 = gemmi.read_pdb_string(out_m2.read_text(encoding='utf-8'))
    assert [r.name for r in st_m2[0][0]] == ['MET', 'TYR']

    # Missing model raises ValueError
    with pytest.raises(ValueError, match='Requested model 7 not found'):
        normalize_target_pdb.normalize_pdb(src, tmp_path / 'bad.cif', {'AB'}, False, model_number=7)


# ---------------------------------------------------------------------------
# 2. Distinct PDB MODEL 1 and MODEL 2 filenames via /api/files/extract-chain
# ---------------------------------------------------------------------------

def test_files_api_pdb_model1_and_model2_distinct_filenames_never_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs_dir = tmp_path / 'inputs'
    inputs_dir.mkdir()
    pdb_path = inputs_dir / 'ensemble.pdb'
    pdb_path.write_text(
        chr(10).join([
            'MODEL        1',
            _pdb_atom(1, 'CA', 'ALA', 'A', 1),
            _pdb_atom(2, 'CA', 'GLY', 'A', 2),
            'ENDMDL',
            'MODEL        2',
            _pdb_atom(1, 'CA', 'TRP', 'A', 1),
            _pdb_atom(2, 'CA', 'TYR', 'A', 2),
            _pdb_atom(3, 'CA', 'HIS', 'A', 3),
            'ENDMDL',
            'END',
        ]) + chr(10),
        encoding='utf-8',
    )

    client = _build_files_client(monkeypatch, tmp_path)
    r1 = client.post('/api/files/extract-chain', data={'input_path': 'inputs/ensemble.pdb', 'chain_id': 'A', 'model_number': '1'})
    r2 = client.post('/api/files/extract-chain', data={'input_path': 'inputs/ensemble.pdb', 'chain_id': 'A', 'model_number': '2'})
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text

    p1_rel = r1.json()['output_path']
    p2_rel = r2.json()['output_path']
    assert p1_rel == 'inputs/ensemble_model1_chainA.pdb'
    assert p2_rel == 'inputs/ensemble_model2_chainA.pdb'
    assert p1_rel != p2_rel

    t1 = (tmp_path / p1_rel).read_text(encoding='utf-8')
    t2 = (tmp_path / p2_rel).read_text(encoding='utf-8')
    assert 'ALA' in t1 and 'TRP' not in t1
    assert 'TRP' in t2 and 'HIS' in t2 and 'ALA' not in t2

    # Missing MODEL returns clean 400 and does not write file
    r_missing = client.post('/api/files/extract-chain', data={'input_path': 'inputs/ensemble.pdb', 'chain_id': 'A', 'model_number': '9'})
    assert r_missing.status_code == 400
    assert not (inputs_dir / 'ensemble_model9_chainA.pdb').exists()


# ---------------------------------------------------------------------------
# 3. Case-distinct PDB chains A vs a (S3)
# ---------------------------------------------------------------------------

def test_case_distinct_pdb_chains_a_vs_A_in_extract_and_normalize(tmp_path: Path) -> None:
    pdb_path = tmp_path / 'case_chains.pdb'
    pdb_path.write_text(
        chr(10).join([
            _pdb_atom(1, 'CA', 'ALA', 'A', 1),
            _pdb_atom(2, 'CA', 'GLY', 'A', 2),
            'TER       3      GLY A   2',
            _pdb_atom(4, 'CA', 'TRP', 'a', 1),
            _pdb_atom(5, 'CA', 'TYR', 'a', 2),
            'TER       6      TYR a   2',
            'END',
        ]) + chr(10),
        encoding='utf-8',
    )

    out_upper = tmp_path / 'chain_A.pdb'
    out_lower = tmp_path / 'chain_a.pdb'
    st_upper = extract_chain.extract_chains(str(pdb_path), str(out_upper), ['A'])
    st_lower = extract_chain.extract_chains(str(pdb_path), str(out_lower), ['a'])
    assert st_upper['chains_extracted'] == ['A']
    assert st_lower['chains_extracted'] == ['a']
    assert st_upper['atom_count'] == 2
    assert st_lower['atom_count'] == 2

    txt_upper = out_upper.read_text(encoding='utf-8')
    txt_lower = out_lower.read_text(encoding='utf-8')
    assert 'ALA A' in txt_upper and 'TRP a' not in txt_upper
    assert 'TRP a' in txt_lower and 'ALA A' not in txt_lower

    # normalize_target_pdb preserves case in parse_chain_set and filtering
    assert normalize_target_pdb.parse_chain_set('A,a') == {'A', 'a'}
    norm_upper = tmp_path / 'norm_A.pdb'
    norm_lower = tmp_path / 'norm_a.pdb'
    normalize_target_pdb.normalize_pdb(pdb_path, norm_upper, normalize_target_pdb.parse_chain_set('A'), True)
    normalize_target_pdb.normalize_pdb(pdb_path, norm_lower, normalize_target_pdb.parse_chain_set('a'), True)
    assert 'ALA A' in norm_upper.read_text(encoding='utf-8') and 'TRP a' not in norm_upper.read_text(encoding='utf-8')
    assert 'TRP a' in norm_lower.read_text(encoding='utf-8') and 'ALA A' not in norm_lower.read_text(encoding='utf-8')


# ---------------------------------------------------------------------------
# 4. .ent serving and boltzgen_source_positions
# ---------------------------------------------------------------------------

def test_ent_structure_serving_and_boltzgen_source_positions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs_dir = tmp_path / 'inputs'
    inputs_dir.mkdir()
    pdb_text = chr(10).join([
        'SEQRES   1 A    3  ALA GLY SER',
        _pdb_atom(1, 'N', 'ALA', 'A', 10, x=0.000, y=0.000, z=0.000, element='N'),
        _pdb_atom(2, 'CA', 'ALA', 'A', 10, x=1.458, y=0.000, z=0.000, element='C'),
        _pdb_atom(3, 'C', 'ALA', 'A', 10, x=2.009, y=1.420, z=0.000, element='C'),
        _pdb_atom(4, 'O', 'ALA', 'A', 10, x=1.251, y=2.390, z=0.000, element='O'),
        _pdb_atom(5, 'N', 'SER', 'A', 12, x=6.100, y=3.920, z=0.000, element='N'),
        _pdb_atom(6, 'CA', 'SER', 'A', 12, x=7.550, y=3.960, z=0.000, element='C'),
        _pdb_atom(7, 'C', 'SER', 'A', 12, x=8.100, y=5.380, z=0.000, element='C'),
        _pdb_atom(8, 'O', 'SER', 'A', 12, x=7.350, y=6.350, z=0.000, element='O'),
        'END',
    ]) + chr(10)
    pdb_file = inputs_dir / 'pdb1abc.pdb'
    ent_file = inputs_dir / 'pdb1abc.ent'
    pdb_file.write_text(pdb_text, encoding='utf-8')
    ent_file.write_text(pdb_text, encoding='utf-8')

    # Serve .ent as chemical/x-pdb via /api/files/pdb/{path}
    client = _build_files_client(monkeypatch, tmp_path)
    resp = client.get('/api/files/pdb/inputs/pdb1abc.ent')
    assert resp.status_code == 200, resp.text
    assert resp.headers['content-type'].startswith('chemical/x-pdb')
    assert resp.text == pdb_text

    # boltzgen_source_positions treats .ent identically to .pdb
    pos_pdb = boltzgen_source_positions(pdb_file)
    pos_ent = boltzgen_source_positions(ent_file)
    assert pos_ent['source_sha256'] == pos_pdb['source_sha256']
    assert pos_ent['positions'] == pos_pdb['positions']
    assert pos_ent['positions'] == [
        {'model_number': 1, 'auth_asym_id': 'A', 'auth_seq_id': 10, 'insertion_code': '', 'native_chain': 'A', 'native_position': 1},
        {'model_number': 1, 'auth_asym_id': 'A', 'auth_seq_id': 12, 'insertion_code': '', 'native_chain': 'A', 'native_position': 3},
    ]

    # Also exercise /api/boltzgen/source-positions route on .ent
    import paths as paths_mod
    monkeypatch.setattr(paths_mod, 'resolve_allowed_path', lambda p: (tmp_path / p).resolve())
    bz_app = FastAPI()
    bz_app.include_router(boltzgen_router.router)
    bz_client = TestClient(bz_app)
    bz_resp = bz_client.post('/api/boltzgen/source-positions', json={'path': 'inputs/pdb1abc.ent'})
    assert bz_resp.status_code == 200, bz_resp.text
    assert bz_resp.json()['positions'] == pos_pdb['positions']


# ---------------------------------------------------------------------------
# 5. OpenDDE CO prepare_request_bundle: MODEL 2, negative author numbers, A:7 vs A:7A
# ---------------------------------------------------------------------------

def test_opendde_prepare_request_bundle_model2_sequences_and_restraints(tmp_path: Path) -> None:
    # Multi-model PDB where MODEL 1 has chain A len 3 (AGS) and MODEL 2 has chain A len 5 (MDEFW) + chain B len 2 (VL)
    target_pdb = tmp_path / 'target_models.pdb'
    target_pdb.write_text(
        chr(10).join([
            'MODEL        1',
            _pdb_atom(1, 'CA', 'ALA', 'A', 1),
            _pdb_atom(2, 'CA', 'GLY', 'A', 2),
            _pdb_atom(3, 'CA', 'SER', 'A', 3),
            'ENDMDL',
            'MODEL        2',
            _pdb_atom(1, 'CA', 'MET', 'A', 1),
            _pdb_atom(2, 'CA', 'ASP', 'A', 2),
            _pdb_atom(3, 'CA', 'GLU', 'A', 3),
            _pdb_atom(4, 'CA', 'PHE', 'A', 4),
            _pdb_atom(5, 'CA', 'TRP', 'A', 5),
            _pdb_atom(6, 'CA', 'VAL', 'B', 10),
            _pdb_atom(7, 'CA', 'LEU', 'B', 11),
            'ENDMDL',
            'END',
        ]) + chr(10),
        encoding='utf-8',
    )

    dist_constraint = {
        'site': [{
            'source': [{'entity': 3}],
            'site': [
                {'entity': 1, 'positions': [4, 5]},
                {'entity': 2, 'positions': [2]},
            ],
            'max_distance': 10.0,
        }],
    }
    tfg_constraint = {
        'epitope': {
            'residues': [
                {'entity': 1, 'copy_index': 1, 'position': 5},
                {'entity': 2, 'copy': 1, 'position': 2},
            ],
            'paratope': 'all',
            'min_fraction': 0.5,
        },
    }

    # Via CLI --target-model-number 2
    out_req = tmp_path / 'req_m2.json'
    input_dir = tmp_path / 'inputs_m2'
    args = obd.parse_args([
        '--prepare-only',
        '--task', 'binder_design',
        '--target-structure-path', str(target_pdb),
        '--target-model-number', '2',
        '--target-chains', 'A,B',
        '--target-lengths', '16',
        '--use-tfg-guidance', 'true',
        '--distance-constraint-json', json.dumps(dist_constraint),
        '--tfg-constraint-json', json.dumps(tfg_constraint),
        '--output', str(out_req),
        '--input-dir', str(input_dir),
    ])
    req_doc = obd.prepare_request_bundle(args)
    assert req_doc['opendde_co']['target_model_number'] == 2
    compiled = json.loads(Path(req_doc['compiled_input_json']).read_text(encoding='utf-8'))
    assert len(compiled) == 1
    seqs = compiled[0]['sequences']
    assert seqs[0]['proteinChain']['sequence'] == 'MDEFW'
    assert seqs[1]['proteinChain']['sequence'] == 'VL'
    assert seqs[2]['proteinChain']['sequence'] == 'X' * 16
    assert compiled[0]['distance_constraint'] == dist_constraint
    assert compiled[0]['constraint']['movable_chains'] == ['C']
    assert compiled[0]['constraint']['epitope']['residues'] == [
        {'entity': 1, 'copy': 1, 'position': 5},
        {'entity': 2, 'copy': 1, 'position': 2},
    ]

    # Via settings JSON alias opendde_target_model_number
    args_overlay = obd.parse_args([
        '--prepare-only',
        '--task', 'binder_design',
        '--target-structure-path', str(target_pdb),
        '--target-chains', 'A,B',
        '--target-lengths', '12',
        '--opendde-settings-json', json.dumps({'opendde_target_model_number': 2}),
        '--input-dir', str(tmp_path / 'inputs_overlay'),
    ])
    req_overlay = obd.prepare_request_bundle(args_overlay)
    compiled_overlay = json.loads(Path(req_overlay['compiled_input_json']).read_text(encoding='utf-8'))
    assert compiled_overlay[0]['sequences'][0]['proteinChain']['sequence'] == 'MDEFW'
    assert compiled_overlay[0]['sequences'][1]['proteinChain']['sequence'] == 'VL'

    # Default omits model number -> MODEL 1 (AGS)
    args_default = obd.parse_args([
        '--prepare-only',
        '--task', 'binder_design',
        '--target-structure-path', str(target_pdb),
        '--target-chains', 'A',
        '--target-lengths', '12',
        '--input-dir', str(tmp_path / 'inputs_m1'),
    ])
    req_m1 = obd.prepare_request_bundle(args_default)
    compiled_m1 = json.loads(Path(req_m1['compiled_input_json']).read_text(encoding='utf-8'))
    assert compiled_m1[0]['sequences'][0]['proteinChain']['sequence'] == 'AGS'

    # Requesting absent MODEL 9 raises ValueError
    args_bad = obd.parse_args([
        '--prepare-only',
        '--task', 'binder_design',
        '--target-structure-path', str(target_pdb),
        '--target-model-number', '9',
        '--target-chains', 'A',
        '--target-lengths', '12',
        '--input-dir', str(tmp_path / 'inputs_bad'),
    ])
    with pytest.raises(ValueError, match='Requested model 9 not found'):
        obd.prepare_request_bundle(args_bad)


def test_opendde_prepare_request_bundle_model2_negative_numbers_and_insertion_codes(tmp_path: Path) -> None:
    # Build a multi-model mmCIF with negative author numbers (-5..10) and insertion sibling 7 vs 7A
    # MODEL 1 has all ALA; MODEL 2 has distinct amino acids per residue so any model mixup is caught.
    m2_seq_map = [
        (-5, '?', 'MET'), (-4, '?', 'ASP'), (-3, '?', 'GLU'), (-2, '?', 'PHE'), (-1, '?', 'TRP'),
        (0, '?', 'TYR'), (1, '?', 'HIS'), (2, '?', 'LYS'), (3, '?', 'ARG'), (4, '?', 'ASN'),
        (5, '?', 'GLN'), (6, '?', 'SER'), (7, '?', 'THR'), (7, 'A', 'CYS'),
        (8, '?', 'VAL'), (9, '?', 'ILE'), (10, '?', 'LEU'),
    ]
    cif_lines = [
        'data_motif_models',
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
    atom_id = 1
    for seq_idx, (resseq, icode, _comp) in enumerate(m2_seq_map, 1):
        cif_lines.append(
            f'ATOM {atom_id} C CA . ALA A 1 {seq_idx} {icode} {seq_idx}.0 0.0 0.0 1.0 20.0 {resseq} ALA A CA 1'
        )
        atom_id += 1
    for seq_idx, (resseq, icode, comp) in enumerate(m2_seq_map, 1):
        cif_lines.append(
            f'ATOM {atom_id} C CA . {comp} A 1 {seq_idx} {icode} {seq_idx}.0 1.0 0.0 1.0 20.0 {resseq} {comp} A CA 2'
        )
        atom_id += 1
    motif_cif = tmp_path / 'motif_models.cif'
    motif_cif.write_text(chr(10).join(cif_lines) + chr(10), encoding='utf-8')

    # 1) Negative single residues (A:-5 and A-5) and negative-to-positive range (A:-5-10) on MODEL 2
    for contig, expected_seq in [
        ('3/A:-5/2', 'XXXMXX'),
        ('3/A-5/2', 'XXXMXX'),
        ('2/A:-5-10/2', 'XXMDEFWYHKRNQSTVILXX'),
        ('2/A:7/2', 'XXTXX'),
        ('2/A:7A/2', 'XXCXX'),
        ('2/A:7-7A/2', 'XXTCXX'),
        ('2/A:7A-9/2', 'XXCVIXX'),
    ]:
        args = obd.parse_args([
            '--prepare-only',
            '--task', 'motif_scaffolding',
            '--motif-structure-path', str(motif_cif),
            '--motif-model-number', '2',
            '--motif-contig', contig,
            '--input-dir', str(tmp_path / f'in_{abs(hash(contig))}'),
        ])
        req = obd.prepare_request_bundle(args)
        tasks = json.loads(Path(req['compiled_input_json']).read_text(encoding='utf-8'))
        assert tasks[0]['sequences'][0]['proteinChain']['sequence'] == expected_seq, f'contig={contig}'

    # 2) Verify MODEL 1 default gets ALA instead of MODEL 2 residue
    args_m1 = obd.parse_args([
        '--prepare-only',
        '--task', 'motif_scaffolding',
        '--motif-structure-path', str(motif_cif),
        '--motif-contig', '2/A:-5/2',
        '--input-dir', str(tmp_path / 'in_m1_neg'),
    ])
    req_m1 = obd.prepare_request_bundle(args_m1)
    tasks_m1 = json.loads(Path(req_m1['compiled_input_json']).read_text(encoding='utf-8'))
    assert tasks_m1[0]['sequences'][0]['proteinChain']['sequence'] == 'XXAXX'

    # 3) Uninserted A:7 MUST fail when only sibling A:7A exists (never substitute 7A for 7!)
    only_7a_pdb = tmp_path / 'only_7a.pdb'
    only_7a_pdb.write_text(
        chr(10).join([
            _pdb_atom(1, 'CA', 'SER', 'A', 6, ' '),
            _pdb_atom(2, 'CA', 'CYS', 'A', 7, 'A'),
            _pdb_atom(3, 'CA', 'VAL', 'A', 8, ' '),
            'END',
        ]) + chr(10),
        encoding='utf-8',
    )
    for bad_contig in ('2/A:7/2', '2/A7/2', '2/A:7-7/2', '2/A:6-8/2'):
        args_bad = obd.parse_args([
            '--prepare-only',
            '--task', 'motif_scaffolding',
            '--motif-structure-path', str(only_7a_pdb),
            '--motif-contig', bad_contig,
            '--input-dir', str(tmp_path / f'in_bad_{abs(hash(bad_contig))}'),
        ])
        with pytest.raises(ValueError, match='missing'):
            obd.prepare_request_bundle(args_bad)

    # Explicit A:7A compiles cleanly from the same structure
    args_7a = obd.parse_args([
        '--prepare-only',
        '--task', 'motif_scaffolding',
        '--motif-structure-path', str(only_7a_pdb),
        '--motif-contig', '2/A:7A/2',
        '--input-dir', str(tmp_path / 'in_ok_7a'),
    ])
    req_7a = obd.prepare_request_bundle(args_7a)
    tasks_7a = json.loads(Path(req_7a['compiled_input_json']).read_text(encoding='utf-8'))
    assert tasks_7a[0]['sequences'][0]['proteinChain']['sequence'] == 'XXCXX'

    # 4) Standard PDB negative-to-positive numbering skipping residue 0 (-2, -1, 1, 2)
    skip0_pdb = tmp_path / 'skip0.pdb'
    skip0_pdb.write_text(
        chr(10).join([
            _pdb_atom(1, 'CA', 'MET', 'A', -2),
            _pdb_atom(2, 'CA', 'ASP', 'A', -1),
            _pdb_atom(3, 'CA', 'GLU', 'A', 1),
            _pdb_atom(4, 'CA', 'PHE', 'A', 2),
            'END',
        ]) + chr(10),
        encoding='utf-8',
    )
    args_skip0 = obd.parse_args([
        '--prepare-only',
        '--task', 'motif_scaffolding',
        '--motif-structure-path', str(skip0_pdb),
        '--motif-contig', '2/A:-2-2/2',
        '--input-dir', str(tmp_path / 'in_skip0'),
    ])
    req_skip0 = obd.prepare_request_bundle(args_skip0)
    tasks_skip0 = json.loads(Path(req_skip0['compiled_input_json']).read_text(encoding='utf-8'))
    assert tasks_skip0[0]['sequences'][0]['proteinChain']['sequence'] == 'XXMDEFXX'

    # 5) opendde_motif_model_number overlay + motif_ranges with negative start and insertion code
    args_ranges = obd.parse_args([
        '--prepare-only',
        '--task', 'motif_scaffolding',
        '--motif-structure-path', str(motif_cif),
        '--motif-ranges-json', json.dumps([
            {'chain': 'A', 'start': -5, 'end': -4, 'pad_left': 2, 'pad_right': 1},
            {'chain': 'A', 'start': 7, 'end': 7, 'icode': 'A', 'pad_right': 2},
        ]),
        '--opendde-settings-json', json.dumps({'opendde_motif_model_number': 2}),
        '--input-dir', str(tmp_path / 'in_ranges_m2'),
    ])
    req_ranges = obd.prepare_request_bundle(args_ranges)
    tasks_ranges = json.loads(Path(req_ranges['compiled_input_json']).read_text(encoding='utf-8'))
    assert tasks_ranges[0]['sequences'][0]['proteinChain']['sequence'] == 'XXMDXCXX'


def test_opendde_yaml_and_module_forward_model_number_params() -> None:
    reg = ModelRegistry()
    model = reg.get_model('opendde')
    assert model is not None
    design_mode = next(m for m in model.modes if m.id == 'design_backbone')
    assert 'opendde_target_model_number' in design_mode.params
    assert 'opendde_motif_model_number' in design_mode.params
    param_names = {p.name for p in model.params}
    assert {'opendde_target_model_number', 'opendde_motif_model_number'} <= param_names

    nf_text = (REPO_ROOT / 'modules' / 'opendde_design.nf').read_text(encoding='utf-8')
    assert '--target-model-number' in nf_text
    assert '--motif-model-number' in nf_text
