"""Regression tests for the 5 live binder-validation and BoltzGen defects."""
import hashlib
import io
import json
import re
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from Bio.PDB import MMCIFIO, PDBParser
from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / 'scripts'
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _atom_line(serial: int, chain: str, resseq: int, x: float, *, resname: str = 'ALA', icode: str = ' ') -> str:
    return (
        f'ATOM  {serial:5d}  CA  {resname:>3s} {chain:1s}{resseq:4d}{icode:1s}   '
        f'{x:8.3f}{0.0:8.3f}{0.0:8.3f}  1.00 80.00           C  \n'
    )


def _hetatm_ca_ion(serial: int, chain: str, resseq: int, x: float) -> str:
    return (
        f'HETATM{serial:5d} CA    CA {chain:1s}{resseq:4d}    '
        f'{x:8.3f}{5.0:8.3f}{0.0:8.3f}  1.00 20.00          CA  \n'
    )


def _build_non_one_based_complex(tmp_path: Path) -> tuple[Path, Path]:
    """Reference complex PDB with author numbering starting at 105 + insertion code 108A + Ca2+ HETATM,
    plus a 1-based predicted mmCIF (residues 1..N per chain) with identical coordinates."""
    binder_res = [(1, ' ', 'GLY', 0.0), (2, ' ', 'SER', 3.8), (3, ' ', 'ALA', 7.6), (4, ' ', 'TYR', 11.4)]
    target_res = [
        (105, ' ', 'VAL', 20.0),
        (106, ' ', 'LEU', 23.8),
        (107, ' ', 'ILE', 27.6),
        (108, ' ', 'ASP', 31.4),
        (108, 'A', 'GLU', 35.2),
        (109, ' ', 'LYS', 39.0),
    ]
    ref_lines = []
    pred_lines = []
    serial = 1
    for idx, (resseq, icode, resname, x) in enumerate(binder_res, start=1):
        ref_lines.append(_atom_line(serial, 'H', resseq, x, resname=resname, icode=icode))
        pred_lines.append(_atom_line(serial, 'H', idx, x, resname=resname))
        serial += 1
    for idx, (resseq, icode, resname, x) in enumerate(target_res, start=1):
        ref_lines.append(_atom_line(serial, 'T', resseq, x, resname=resname, icode=icode))
        pred_lines.append(_atom_line(serial, 'T', idx, x, resname=resname))
        serial += 1
    # Include a divalent Ca2+ ion with atom name CA on chain T to verify HETATM ions are ignored.
    ref_lines.append(_hetatm_ca_ion(serial, 'T', 501, 25.0))
    ref_lines.append('END\n')
    pred_lines.append('END\n')

    ref_pdb = tmp_path / 'cand_non1.pdb'
    ref_pdb.write_text(''.join(ref_lines), encoding='utf-8')

    pred_struct = PDBParser(QUIET=True).get_structure('pred', io.StringIO(''.join(pred_lines)))
    pred_cif = tmp_path / 'pred_one_based.cif'
    io_cif = MMCIFIO()
    io_cif.set_structure(pred_struct)
    io_cif.save(str(pred_cif))
    return ref_pdb, pred_cif


# ---------------------------------------------------------------------------
# Defect 1: AlignBoltzValidation imported in antibody_child.nf & antibody_denovo.nf
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('rel_path', ['workflows/antibody_child.nf', 'workflows/antibody_denovo.nf'])
def test_defect1_workflows_include_align_boltz_validation(rel_path: str) -> None:
    text = (REPO_ROOT / rel_path).read_text(encoding='utf-8')
    include_match = re.search(
        r"include\s*\{([^}]+)\}\s*from\s*['\"]\.\./modules/antibody_batch['\"]",
        text,
    )
    assert include_match is not None
    included = {token.strip() for token in include_match.group(1).split(';') if token.strip()}
    assert 'BatchBoltzValidation' in included
    assert 'AlignBoltzValidation' in included


# ---------------------------------------------------------------------------
# Defect 2: BatchProtenixValidation gates --auto_pocket_if_missing (blind default)
# ---------------------------------------------------------------------------

def test_defect2_batch_protenix_gates_auto_pocket_off_by_default() -> None:
    nf_text = (REPO_ROOT / 'modules' / 'antibody_batch.nf').read_text(encoding='utf-8')
    start = nf_text.index('process BatchProtenixValidation')
    end = nf_text.index('process BatchESMFold2Validation')
    block = nf_text[start:end]
    assert "def enableAutoPocket = (params.protenix_auto_pocket_if_missing == true || params.protenix_auto_pocket_if_missing == 'true')" in block
    assert "${enableAutoPocket ? '--auto_pocket_if_missing' : ''}" in block
    # Must not have an unconditional --auto_pocket_if_missing flag line
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith('--auto_pocket_if_missing'):
            raise AssertionError(f'Unconditional --auto_pocket_if_missing found: {line}')


# ---------------------------------------------------------------------------
# Defect 3: Non-1-based author residue numbering in Protenix & OpenDDE alignment
# ---------------------------------------------------------------------------

def test_defect3_protenix_non_one_based_author_identities_and_strict_mismatch(tmp_path: Path, monkeypatch) -> None:
    import align_protenix
    import prep_protenix_batch

    ref_pdb, pred_cif = _build_non_one_based_complex(tmp_path)
    design_dir = tmp_path / 'validation_designs'
    raw_dir = tmp_path / 'raw_predictions' / 'cand_non1' / 'seed_101' / 'predictions'
    out_dir = tmp_path / 'aligned'
    raw_dir.mkdir(parents=True)
    out_json = tmp_path / 'input.json'
    roles_json = tmp_path / 'chain_roles.json'

    monkeypatch.setattr(
        sys,
        'argv',
        [
            'prep_protenix_batch.py',
            '--pdb_files', str(ref_pdb),
            '--out_json', str(out_json),
            '--chain_roles_json', str(roles_json),
            '--out_pdb_dir', str(design_dir),
            '--target_chains', 'T',
            '--default_binder_chains', 'H',
        ],
    )
    prep_protenix_batch.main()

    roles_payload = json.loads(roles_json.read_text(encoding='utf-8'))
    entry = roles_payload['entries'][0]
    assert entry['residue_identities']['T'] == [
        [105, '', 'VAL'],
        [106, '', 'LEU'],
        [107, '', 'ILE'],
        [108, '', 'ASP'],
        [108, 'A', 'GLU'],
        [109, '', 'LYS'],
    ]

    (raw_dir / 'cand_non1_sample_0.cif').write_text(pred_cif.read_text(encoding='utf-8'), encoding='utf-8')
    (raw_dir / 'cand_non1_summary_confidence_sample_0.json').write_text(json.dumps({'ptm': 0.9, 'iptm': 0.85}), encoding='utf-8')
    (raw_dir / 'cand_non1_full_data_sample_0.json').write_text(json.dumps({'token_pair_pae': [[0.5]]}), encoding='utf-8')

    monkeypatch.setattr(
        sys,
        'argv',
        [
            'align_protenix.py',
            '--design_dir', str(design_dir),
            '--protenix_dir', str(tmp_path / 'raw_predictions'),
            '--output_dir', str(out_dir),
            '--design_type', 'binder',
            '--binder_chains', 'H',
            '--target_chains', 'T',
            '--chain_roles_json', str(roles_json),
            '--core_protein_scientific_contract', '1',
        ],
    )
    align_protenix.main()

    aligned_json = json.loads((out_dir / 'cand_non1_summary_confidence_sample_0.json').read_text(encoding='utf-8'))
    assert aligned_json['rmsd_target'] == pytest.approx(0.0, abs=1e-2)
    assert aligned_json['rmsd_binder'] == pytest.approx(0.0, abs=1e-2)
    aligned_struct = PDBParser(QUIET=True).get_structure('out', out_dir / 'cand_non1_sample_0.pdb')
    t_ids = [(r.id[1], r.id[2].strip()) for r in aligned_struct[0]['T'] if r.id[0] == ' ' and 'CA' in r]
    assert t_ids == [(105, ''), (106, ''), (107, ''), (108, ''), (108, 'A'), (109, '')]

    # Corrupt one declared residue name -> strict alignment must fail (no blind positional fallback).
    bad_roles = json.loads(roles_json.read_text(encoding='utf-8'))
    bad_roles['entries'][0]['residue_identities']['T'][0][2] = 'TRP'
    bad_roles_json = tmp_path / 'bad_roles.json'
    bad_roles_json.write_text(json.dumps(bad_roles), encoding='utf-8')
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'align_protenix.py',
            '--design_dir', str(design_dir),
            '--protenix_dir', str(tmp_path / 'raw_predictions'),
            '--output_dir', str(tmp_path / 'aligned_bad'),
            '--design_type', 'binder',
            '--binder_chains', 'H',
            '--target_chains', 'T',
            '--chain_roles_json', str(bad_roles_json),
            '--core_protein_scientific_contract', '1',
        ],
    )
    with pytest.raises(SystemExit) as exc:
        align_protenix.main()
    assert exc.value.code == 1


def test_defect3_opendde_non_one_based_author_identities(tmp_path: Path) -> None:
    import align_opendde
    import prep_opendde_batch

    ref_pdb, pred_cif = _build_non_one_based_complex(tmp_path)
    design_dir = tmp_path / 'validation_designs'
    raw_dir = tmp_path / 'raw_predictions' / 'cand_non1' / 'seed_101' / 'predictions'
    out_dir = tmp_path / 'aligned'
    raw_dir.mkdir(parents=True)
    out_json = tmp_path / 'input.json'
    roles_json = tmp_path / 'chain_roles.json'

    rc_prep = prep_opendde_batch.main([
        '--pdb_files', str(ref_pdb),
        '--out_json', str(out_json),
        '--chain_roles_json', str(roles_json),
        '--out_pdb_dir', str(design_dir),
        '--target_chains', 'T',
        '--default_binder_chains', 'H',
    ])
    assert rc_prep == 0

    (raw_dir / 'cand_non1_sample_0.cif').write_text(pred_cif.read_text(encoding='utf-8'), encoding='utf-8')
    (raw_dir / 'cand_non1_summary_confidence_sample_0.json').write_text(json.dumps({'ptm': 0.91, 'iptm': 0.84}), encoding='utf-8')
    (raw_dir / 'cand_non1_full_data_sample_0.json').write_text(json.dumps({'token_pair_pae': [[0.4]]}), encoding='utf-8')

    rc_align = align_opendde.main([
        '--design_dir', str(design_dir),
        '--opendde_dir', str(tmp_path / 'raw_predictions'),
        '--output_dir', str(out_dir),
        '--design_type', 'binder',
        '--binder_chains', 'H',
        '--target_chains', 'T',
        '--chain_roles_json', str(roles_json),
        '--checkpoint', 'opendde_v2',
        '--core_protein_scientific_contract', '1',
    ])
    assert rc_align == 0
    aligned_json = json.loads((out_dir / 'cand_non1_summary_confidence_sample_0.json').read_text(encoding='utf-8'))
    assert aligned_json['rmsd_target'] == pytest.approx(0.0, abs=1e-2)
    assert aligned_json['rmsd_binder'] == pytest.approx(0.0, abs=1e-2)


# ---------------------------------------------------------------------------
# Defect 4: BoltzGen affinity_probability default, native *_fraction preservation,
# and no double-conversion of intermediate_ranked mirrors
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('mode,expected', [
    ('protein_binder', None),
    ('peptide_binder', None),
    ('nanobody_binder', None),
    ('antibody_binder', None),
    ('ligand_binder', 1.0),
    ('ntp_binder', 1.0),
    ('scaffold_around_ligand', 1.0),
    ('backbone_docking', 1.0),
])
def test_defect4_boltzgen_affinity_default_matches_protocol_capability(mode: str, expected: float | None) -> None:
    from services.boltzgen_request_compatibility import compile_boltzgen_settings, parameter_contract

    compiled = compile_boltzgen_settings({}, mode=mode)
    assert compiled['boltzgen_rank_affinity_probability_weight'] == expected
    rank_names = [entry['name'] for entry in compiled['boltzgen_effective_rank']]
    assert ('affinity_probability' in rank_names) is (expected is not None)

    contract_fields = {f['name']: f for f in parameter_contract(mode)}
    assert contract_fields['boltzgen_rank_affinity_probability_weight']['default'] == expected


def test_defect4_wrapper_stops_at_final_dir_and_filter_preserves_native_fractions(tmp_path: Path, monkeypatch) -> None:
    import run_boltzgen_wrapper as wrapper
    from lib import boltzgen_native
    from test_boltzgen_native_scalars import observed_source, run_strict_filter

    identity, root = observed_source(tmp_path)
    observe = boltzgen_native.observe_source
    monkeypatch.setattr(boltzgen_native, 'observe_source', lambda: observe(root / 'opt/venv/bin/boltzgen', root=root))
    monkeypatch.setattr(wrapper, 'report_stage', lambda *a, **k: None)

    def fixture_model(command: str) -> int:
        argv = shlex.split(command)
        output = Path(argv[argv.index('--output') + 1])
        ranked = output / 'final_ranked_designs'
        final_dir = ranked / 'final_30_designs'
        inter_dir = ranked / 'intermediate_ranked_10_designs'
        before_dir = final_dir / 'before_refolding'
        for d in (final_dir, inter_dir, before_dir):
            d.mkdir(parents=True, exist_ok=True)
        pdb_text = (
            _atom_line(1, 'A', 1, 0.0, resname='VAL')
            + _atom_line(2, 'A', 2, 3.8, resname='TRP')
            + _atom_line(3, 'B', 1, 10.0, resname='ALA')
            + _atom_line(4, 'B', 2, 13.8, resname='GLY')
            + _atom_line(5, 'B', 3, 17.6, resname='SER')
            + 'END\n'
        )
        struct = PDBParser(QUIET=True).get_structure('bg', io.StringIO(pdb_text))
        cif_writer = MMCIFIO()
        cif_writer.set_structure(struct)
        cif_writer.save(str(final_dir / 'rank1_bg_0.cif'))
        cif_writer.save(str(inter_dir / 'rank0_bg_0.cif'))
        cif_writer.save(str(before_dir / 'rank1_bg_0.cif'))
        # Native CSV emits non-ligand metrics + ALA_fraction computed differently than designed_sequence-only.
        (ranked / 'all_designs_metrics.csv').write_text(
            'id,final_rank,design_ptm,filter_rmsd,designed_sequence,ALA_fraction,GLY_fraction,GLU_fraction,LEU_fraction,VAL_fraction\n'
            'bg_0,1,0.86,1.15,AGS,0.20,0.20,0.0,0.0,0.20\n',
            encoding='utf-8',
        )
        return 0

    monkeypatch.setattr(wrapper.os, 'system', fixture_model)
    config = tmp_path / 'config.yaml'
    config.write_text('entities: []\n', encoding='utf-8')
    work = tmp_path / 'wrapper'
    monkeypatch.setattr(
        sys,
        'argv',
        ['wrapper', '--config', str(config), '--out_dir', str(work), '--num_designs', '1', '--core-protein-scientific-contract', '1'],
    )
    wrapper.main()

    designs_dir = work / 'designs'
    pdbs = sorted(p.name for p in designs_dir.glob('*.pdb'))
    assert pdbs == ['rank1_bg_0.pdb']

    filtered_out = tmp_path / 'collected' / 'boltzgen_filtered'
    filtered_out.mkdir(parents=True)
    run_strict_filter(
        SimpleNamespace(
            pdbs=[str(designs_dir / 'rank1_bg_0.pdb')],
            jsons=[str(designs_dir / 'confidence_rank1_bg_0.json')],
            out_dir=str(filtered_out),
            filter_biased='true',
            metrics_override='design_ptm=1.0 affinity_probability=none filter_rmsd=1.0',
            additional_filters=None,
            size_buckets=None,
            boltzgen_min_plddt=None,
            boltzgen_min_conf_score=None,
            boltzgen_max_rmsd=None,
            budget=1,
            alpha=0.01,
        )
    )
    report = json.loads((filtered_out / 'filter_summary.json').read_text(encoding='utf-8'))
    assert report['input_count'] == 1
    assert report['final_count'] == 1
    assert report['dispositions'][0]['disposition'] == 'passed'


# ---------------------------------------------------------------------------
# Defect 5: BoltzGen design review_role_map persistence & historical fallback
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_defect5_boltzgen_chain_roles_persisted_and_next_round_fallback(tmp_path: Path, monkeypatch) -> None:
    from database import Design
    from services.binder_diagnostic_selection import boltzgen_chain_roles
    from services.binder_round_inputs import candidate_roles
    from services import boltzgen_candidate_publication as publication
    from test_boltzgen_native_scalars import make_job, run_strict_filter, setup

    monkeypatch.setenv('BMS_SCIENTIFIC_ARTIFACT_ROOT', str(tmp_path / 'artifacts'))

    # Prepare verified boltzgen_input.yaml (target chain A = VWD, designed protein chain B)
    prep_dir = tmp_path / 'prepared'
    prep_dir.mkdir()
    target_pdb = prep_dir / 'target.pdb'
    target_pdb.write_text(
        _atom_line(1, 'A', 105, 0.0, resname='VAL')
        + _atom_line(2, 'A', 106, 3.8, resname='TRP')
        + _atom_line(3, 'A', 107, 7.6, resname='ASP')
        + 'END\n',
        encoding='utf-8',
    )
    cfg_path = prep_dir / 'boltzgen_input.yaml'
    cfg_path.write_text(
        'entities:\n'
        '- file:\n'
        '    path: target.pdb\n'
        '    include:\n'
        '    - chain:\n'
        '        id: A\n'
        '- protein:\n'
        '    id: B\n'
        '    sequence: 3..5\n',
        encoding='utf-8',
    )
    from lib import boltzgen_inputs
    prep_digest = boltzgen_inputs.identity_digest(boltzgen_inputs.snapshot(cfg_path, prep_dir / 'staged'))
    staged_dir = prep_dir / 'staged'

    # Build raw BoltzGen design + run real strict filter to produce sealed publication
    raw_dir = tmp_path / 'raw_designs'
    raw_dir.mkdir()
    cand_pdb = raw_dir / 'rank1_bg_0.pdb'
    cand_pdb.write_text(
        _atom_line(1, 'A', 1, 0.0, resname='VAL')
        + _atom_line(2, 'A', 2, 3.8, resname='TRP')
        + _atom_line(3, 'A', 3, 7.6, resname='ASP')
        + _atom_line(4, 'B', 1, 15.0, resname='ALA')
        + _atom_line(5, 'B', 2, 18.8, resname='GLY')
        + _atom_line(6, 'B', 3, 22.6, resname='SER')
        + 'END\n',
        encoding='utf-8',
    )
    conf_payload = {
        'design_id': 'rank1_bg_0',
        'designed_sequence': 'AGS',
        'design_ptm': 0.85,
        'filter_rmsd': 1.1,
    }
    conf_path = raw_dir / 'confidence_rank1_bg_0.json'
    conf_path.write_text(json.dumps(conf_payload), encoding='utf-8')

    out_dir = tmp_path / 'job_out'
    filt = out_dir / 'collected' / 'boltzgen_filtered'
    filt.mkdir(parents=True)
    run_strict_filter(
        SimpleNamespace(
            pdbs=[str(cand_pdb)],
            jsons=[str(conf_path)],
            out_dir=str(filt),
            filter_biased='false',
            metrics_override='design_ptm=1.0 affinity_probability=none filter_rmsd=1.0',
            additional_filters=None,
            size_buckets=None,
            boltzgen_min_plddt=None,
            boltzgen_min_conf_score=None,
            boltzgen_max_rmsd=None,
            budget=1,
            alpha=0.01,
        )
    )

    factory, engine = await setup(tmp_path)
    try:
        async with factory() as db:
            job = make_job(out_dir)
            job.params = {
                **(job.params or {}),
                'boltzgen_yaml_config': str(staged_dir),
                'boltzgen_prepared_sha256': prep_digest,
            }
            db.add(job)
            await db.commit()
            count = await publication.ingest(job, out_dir, db)
            assert count == 1

        async with factory() as db:
            row = await db.scalar(select(Design))
            assert row is not None
            assert row.review_role_map == {
                'binder_chains': ['B'],
                'target_chains': ['A'],
                'chain_roles': {'B': 'binder', 'A': 'target'},
            }

            # Direct resolution and historical fallback (review_role_map=None) both succeed for Next Round.
            historical = SimpleNamespace(
                id=row.id,
                name=row.name,
                pdb_path=row.pdb_path,
                json_path=row.json_path,
                confidence_metrics=row.confidence_metrics,
                review_role_map=None,
                provenance=None,
            )
            assert boltzgen_chain_roles(job, historical) == row.review_role_map
            binder, target = candidate_roles(job, historical, SimpleNamespace(binder_chains=[], target_chains=[]))
            assert binder == ['B']
            assert target == ['A']
    finally:
        await engine.dispose()
