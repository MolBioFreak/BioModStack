"""Tests for Lane 1 blockers and OpenDDE batch publication (#7, #8, P1, P2, G4)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SCRIPTS_DIR = REPO_ROOT / 'scripts'
for _p in (str(API_ROOT), str(SCRIPTS_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import align_opendde


def _resolve_java_17_plus() -> Path | None:
    candidates: list[Path] = []
    java_home = os.environ.get('JAVA_HOME', '').strip()
    if java_home:
        candidates.append(Path(java_home) / 'bin' / 'java')
    which_java = shutil.which('java')
    if which_java:
        candidates.append(Path(which_java))
    for jdk in (
        '/usr/lib/jvm/java-17-openjdk',
        '/usr/lib/jvm/java-17-openjdk-amd64',
        '/usr/lib/jvm/java-21-openjdk',
        '/usr/lib/jvm/java-21-openjdk-amd64',
    ):
        candidates.append(Path(jdk) / 'bin' / 'java')
    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen or not (cand.is_file() and os.access(cand, os.X_OK)):
            continue
        seen.add(key)
        probe = subprocess.run([str(cand), '-version'], capture_output=True, text=True, check=False)
        out = (probe.stdout or '') + (probe.stderr or '')
        match = re.search(r'version "(\d+)', out)
        if match and int(match.group(1)) >= 17:
            return cand
    return None


def _resolve_nextflow_jar() -> Path | None:
    configured = os.environ.get('BMS_TEST_NEXTFLOW_JAR', '').strip()
    if configured:
        jar = Path(configured)
        assert jar.is_file(), f'BMS_TEST_NEXTFLOW_JAR missing: {jar}'
        return jar
    preferred = Path.home() / '.nextflow' / 'framework' / '25.10.1' / 'nextflow-25.10.1-one.jar'
    if preferred.is_file():
        return preferred
    jars = sorted((Path.home() / '.nextflow' / 'framework').glob('*/*-one.jar'))
    return jars[-1] if jars else None


def _build_pdb(chain_coords: list[tuple[str, list[tuple[float, float, float]]]]) -> str:
    res_names = ['ALA', 'GLY', 'SER', 'LEU', 'MET', 'VAL', 'ILE', 'PHE']
    lines: list[str] = []
    atom_serial = 1
    for chain_id, coords in chain_coords:
        for idx, (x, y, z) in enumerate(coords, start=1):
            res_name = res_names[(idx - 1) % len(res_names)]
            lines.append(
                f'ATOM  {atom_serial:5d}  N   {res_name} {chain_id}{idx:4d}    '
                f'{x - 1.2:8.3f}{y:8.3f}{z:8.3f}  1.00 88.00           N'
            )
            atom_serial += 1
            lines.append(
                f'ATOM  {atom_serial:5d}  CA  {res_name} {chain_id}{idx:4d}    '
                f'{x:8.3f}{y:8.3f}{z:8.3f}  1.00 88.00           C'
            )
            atom_serial += 1
            lines.append(
                f'ATOM  {atom_serial:5d}  C   {res_name} {chain_id}{idx:4d}    '
                f'{x + 1.2:8.3f}{y + 0.5:8.3f}{z:8.3f}  1.00 88.00           C'
            )
            atom_serial += 1
        lines.append('TER')
    lines.append('END')
    return '\n'.join(lines) + '\n'


def _build_cif(chain_coords: list[tuple[str, list[tuple[float, float, float]]]]) -> str:
    res_names = ['ALA', 'GLY', 'SER', 'LEU', 'MET', 'VAL', 'ILE', 'PHE']
    lines = [
        'data_pred',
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
    atom_serial = 1
    for entity_id, (chain_id, coords) in enumerate(chain_coords, start=1):
        for idx, (x, y, z) in enumerate(coords, start=1):
            res_name = res_names[(idx - 1) % len(res_names)]
            for atom_name, elem, ax, ay, az in (
                ('N', 'N', x - 1.2, y, z),
                ('CA', 'C', x, y, z),
                ('C', 'C', x + 1.2, y + 0.5, z),
            ):
                lines.append(
                    f'ATOM {atom_serial} {elem} {atom_name} . {res_name} {chain_id} {entity_id} {idx} ? '
                    f'{ax:.3f} {ay:.3f} {az:.3f} 1.00 88.00 {idx} {res_name} {chain_id} {atom_name} 1'
                )
                atom_serial += 1
    return '\n'.join(lines) + '\n'


DEFAULT_BINDER_COORDS = [
    (1.458, 0.000, 0.000),
    (3.960, 2.840, 0.500),
    (7.550, 4.000, 1.200),
    (10.300, 6.500, 0.000),
]

DEFAULT_TARGET_COORDS = [
    (21.458, 0.000, 0.000),
    (23.960, 2.840, 0.500),
    (27.550, 4.000, 1.200),
    (30.300, 6.500, 0.000),
]


def _write_opendde_prediction(
    opendde_dir: Path,
    cand_name: str,
    seed: int,
    rank: int,
    cif_text: str,
    summary: dict,
    pae_val: float,
) -> Path:
    pred_dir = opendde_dir / cand_name / f'seed_{seed}' / 'predictions'
    pred_dir.mkdir(parents=True, exist_ok=True)
    (pred_dir / f'{cand_name}_sample_{rank}.cif').write_text(cif_text, encoding='utf-8')
    (pred_dir / f'{cand_name}_summary_confidence_sample_{rank}.json').write_text(
        json.dumps(summary),
        encoding='utf-8',
    )
    (pred_dir / f'{cand_name}_full_data_sample_{rank}.json').write_text(
        json.dumps({'token_pair_pae': [[pae_val] * 8 for _ in range(8)]}),
        encoding='utf-8',
    )
    return pred_dir


@pytest.mark.parametrize(
    'workflow_rel',
    [
        'workflows/antibody_denovo.nf',
        'workflows/antibody_child.nf',
        'workflows/protein_design.nf',
    ],
)
def test_nextflow_25_inspect_compiles_antibody_and_protein_workflows(tmp_path: Path, workflow_rel: str) -> None:
    java_bin = _resolve_java_17_plus()
    jar_path = _resolve_nextflow_jar()
    if java_bin is None or jar_path is None:
        pytest.skip('Offline Nextflow jar and Java 17+ required; set BMS_TEST_NEXTFLOW_JAR and JAVA_HOME')

    env = dict(
        os.environ,
        JAVA_HOME=str(java_bin.resolve().parent.parent),
        NXF_HOME=str(tmp_path / 'nxf-home'),
        LANG='C.UTF-8',
        LC_ALL='C.UTF-8',
    )
    result = subprocess.run(
        [str(java_bin), '-Dfile.encoding=UTF-8', '-jar', str(jar_path), 'inspect', workflow_rel],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f'{workflow_rel} inspect failed:\n{result.stdout}\n{result.stderr}'
    payload = json.loads(result.stdout)
    process_names = {proc['name'] for proc in payload['processes']}
    assert 'BatchBoltzValidation' in process_names


def test_batch_boltz_validation_always_passes_target_chains_without_duplication(tmp_path: Path) -> None:
    nf_text = (REPO_ROOT / 'modules' / 'antibody_batch.nf').read_text(encoding='utf-8')

    # BatchOpenDDEValidation reuses shellQuote instead of malformed def sq quoting
    opendde_section = nf_text.split('process BatchOpenDDEValidation {', 1)[1].split('process BatchImmunogenicity {', 1)[0]
    assert 'def sq =' not in opendde_section
    assert 'shellQuote(text)' in opendde_section
    assert 'shellQuote(distConstraintFile)' in opendde_section
    assert 'shellQuote(tfgConstraintFile)' in opendde_section

    # BatchBoltzValidation always passes --target_chains to prep_boltz_batch.py without duplicating in boltzAnchorArgs
    boltz_section = nf_text.split('process BatchBoltzValidation {', 1)[1].split('process ', 1)[0]
    anchor_line = next(line for line in boltz_section.splitlines() if 'def boltzAnchorArgs =' in line)
    assert '--target_chains' not in anchor_line
    assert '--anchor_target' in anchor_line
    assert '--template_manifest target_templates/manifest.json' in anchor_line

    prep_block = boltz_section.split('prep_boltz_batch.py', 1)[1].split('# Run Boltz', 1)[0]
    assert '--binder_chains "${resolvedBinderChains}"' in prep_block
    assert '--target_chains "${resolvedTargetChains}"' in prep_block
    assert '${boltzAnchorArgs}' in prep_block

    # Functional check: prep_boltz_batch.py with --target_chains and without --anchor_target marks target msa=empty
    pdb_path = tmp_path / 'cand_01.pdb'
    pdb_path.write_text(_build_pdb([('H', DEFAULT_BINDER_COORDS), ('T', DEFAULT_TARGET_COORDS)]), encoding='utf-8')
    msa_path = tmp_path / 'binder.a3m'
    msa_path.write_text('>q\nAGSL\n', encoding='utf-8')
    out_dir = tmp_path / 'yamls'
    res = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / 'prep_boltz_batch.py'),
            '--pdb_files', str(pdb_path),
            '--msa_path', str(msa_path),
            '--out_dir', str(out_dir),
            '--binder_chains', 'H',
            '--target_chains', 'T',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    config = yaml.safe_load((out_dir / 'cand_01.yaml').read_text(encoding='utf-8'))
    by_chain = {
        (entry['protein']['id'][0] if isinstance(entry['protein']['id'], list) else entry['protein']['id']): entry['protein']
        for entry in config['sequences']
    }
    assert by_chain['H']['msa'] == str(msa_path.resolve())
    assert by_chain['T']['msa'] == 'empty'
    assert 'templates' not in config


def test_pyproject_declares_gemmi_in_main_dependencies() -> None:
    pyproject = tomllib.loads((API_ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
    main_deps = pyproject['project']['dependencies']
    dev_deps = pyproject.get('dependency-groups', {}).get('dev', [])
    assert 'gemmi==0.7.5' in main_deps
    assert not any(dep.startswith('gemmi') for dep in dev_deps)

    uv_lock = tomllib.loads((API_ROOT / 'uv.lock').read_text(encoding='utf-8'))
    api_pkg = next(pkg for pkg in uv_lock['package'] if pkg['name'] == 'biomodstack-api')
    assert {'name': 'gemmi'} in api_pkg['dependencies']
    assert {'name': 'gemmi'} not in api_pkg.get('dev-dependencies', {}).get('dev', [])
    assert {'name': 'gemmi', 'specifier': '==0.7.5'} in api_pkg['metadata']['requires-dist']
    assert {'name': 'gemmi', 'specifier': '==0.7.5'} not in api_pkg['metadata'].get('requires-dev', {}).get('dev', [])
    gemmi_pkgs = [pkg for pkg in uv_lock['package'] if pkg['name'] == 'gemmi']
    assert len(gemmi_pkgs) == 1
    assert gemmi_pkgs[0]['version'] == '0.7.5'


def test_align_opendde_single_seed_legacy_and_multiseed_retention(tmp_path: Path) -> None:
    design_pdb = _build_pdb([('H', DEFAULT_BINDER_COORDS), ('T', DEFAULT_TARGET_COORDS)])
    pred_cif = _build_cif([('H', DEFAULT_BINDER_COORDS), ('T', DEFAULT_TARGET_COORDS)])

    # 1. Single-seed preserves legacy normalized filenames
    single_design_dir = tmp_path / 'single_designs'
    single_opendde_dir = tmp_path / 'single_opendde'
    single_output_dir = tmp_path / 'single_out'
    single_design_dir.mkdir()
    (single_design_dir / 'cand_01.pdb').write_text(design_pdb, encoding='utf-8')
    _write_opendde_prediction(
        single_opendde_dir,
        'cand_01',
        seed=101,
        rank=0,
        cif_text=pred_cif,
        summary={'plddt': 91.0, 'ptm': 0.85, 'iptm': 0.76, 'gpde': 0.35, 'ranking_score': 0.81},
        pae_val=0.4,
    )
    rc = align_opendde.main([
        '--design_dir', str(single_design_dir),
        '--opendde_dir', str(single_opendde_dir),
        '--output_dir', str(single_output_dir),
        '--design_type', 'binder',
        '--binder_chains', 'H',
        '--target_chains', 'T',
        '--checkpoint', 'opendde_v2',
    ])
    assert rc == 0
    assert (single_output_dir / 'cand_01_sample_0.pdb').is_file()
    assert (single_output_dir / 'cand_01_sample_0.cif').is_file()
    single_json = single_output_dir / 'cand_01_summary_confidence_sample_0.json'
    assert single_json.is_file()
    assert (single_output_dir / 'aligned_error' / 'cand_01_full_data_sample_0.json').is_file()
    single_metrics = json.loads(single_json.read_text(encoding='utf-8'))
    assert single_metrics['seed'] == 101
    assert single_metrics['sample_rank'] == 0
    assert single_metrics['source_design_name'] == 'cand_01'
    assert single_metrics['aligned_pdb'] == 'cand_01_sample_0.pdb'
    assert single_metrics['source_cif'] == 'cand_01_sample_0.cif'
    assert single_metrics['aligned_error_artifact'] == 'aligned_error/cand_01_full_data_sample_0.json'

    # 2. Multi-seed 101 and 102 at rank 0 retain BOTH normalized sets without collision,
    #    while another single-seed candidate in the same batch retains legacy filenames.
    multi_design_dir = tmp_path / 'multi_designs'
    multi_opendde_dir = tmp_path / 'multi_opendde'
    multi_output_dir = tmp_path / 'multi_out'
    multi_design_dir.mkdir()
    (multi_design_dir / 'cand_01.pdb').write_text(design_pdb, encoding='utf-8')
    (multi_design_dir / 'cand_02.pdb').write_text(design_pdb, encoding='utf-8')
    roles_path = tmp_path / 'chain_roles.json'
    roles_path.write_text(
        json.dumps({
            'entries': [
                {'name': 'cand_01', 'binder_chain_ids': ['H'], 'target_chain_ids': ['T']},
                {'name': 'cand_02', 'binder_chain_ids': ['H'], 'target_chain_ids': ['T']},
            ],
            'validation_conditioning': 'blind',
        }),
        encoding='utf-8',
    )
    _write_opendde_prediction(
        multi_opendde_dir,
        'cand_01',
        seed=101,
        rank=0,
        cif_text=pred_cif,
        summary={'plddt': 90.0, 'ptm': 0.81, 'iptm': 0.71, 'gpde': 0.42, 'ranking_score': 0.74},
        pae_val=1.1,
    )
    _write_opendde_prediction(
        multi_opendde_dir,
        'cand_01',
        seed=102,
        rank=0,
        cif_text=pred_cif,
        summary={'plddt': 94.0, 'ptm': 0.89, 'iptm': 0.83, 'gpde': 0.28, 'ranking_score': 0.87},
        pae_val=2.2,
    )
    _write_opendde_prediction(
        multi_opendde_dir,
        'cand_02',
        seed=101,
        rank=0,
        cif_text=pred_cif,
        summary={'plddt': 88.0, 'ptm': 0.79, 'iptm': 0.69, 'gpde': 0.50, 'ranking_score': 0.70},
        pae_val=3.3,
    )

    rc = align_opendde.main([
        '--design_dir', str(multi_design_dir),
        '--opendde_dir', str(multi_opendde_dir),
        '--output_dir', str(multi_output_dir),
        '--design_type', 'binder',
        '--chain_roles_json', str(roles_path),
        '--checkpoint', 'opendde_v2',
    ])
    assert rc == 0

    for seed, expected_ptm, expected_pae in ((101, 0.81, 1.1), (102, 0.89, 2.2)):
        pdb_file = multi_output_dir / f'cand_01_seed_{seed}_sample_0.pdb'
        cif_file = multi_output_dir / f'cand_01_seed_{seed}_sample_0.cif'
        json_file = multi_output_dir / f'cand_01_seed_{seed}_summary_confidence_sample_0.json'
        full_file = multi_output_dir / 'aligned_error' / f'cand_01_seed_{seed}_full_data_sample_0.json'
        assert pdb_file.is_file()
        assert cif_file.is_file()
        assert json_file.is_file()
        assert full_file.is_file()

        # result_ingester parses _summary_confidence_sample_ cleanly to find sibling cif/pdb
        base_name, rank_str = json_file.stem.rsplit('_summary_confidence_sample_', 1)
        assert f'{base_name}_sample_{rank_str}' == f'cand_01_seed_{seed}_sample_0'
        assert json_file.with_name(f'{base_name}_sample_{rank_str}.cif').is_file()
        assert json_file.with_name(f'{base_name}_sample_{rank_str}.pdb').is_file()

        payload = json.loads(json_file.read_text(encoding='utf-8'))
        assert payload['ptm'] == pytest.approx(expected_ptm)
        assert payload['seed'] == seed
        assert payload['sample_rank'] == 0
        assert payload['source_design_name'] == 'cand_01'
        assert payload['aligned_pdb'] == pdb_file.name
        assert payload['source_cif'] == cif_file.name
        assert payload['aligned_error_artifact'] == f'aligned_error/{full_file.name}'
        full_payload = json.loads(full_file.read_text(encoding='utf-8'))
        assert full_payload['token_pair_pae'][0][0] == pytest.approx(expected_pae)

    # Single-seed sibling candidate retains legacy filenames
    assert (multi_output_dir / 'cand_02_sample_0.pdb').is_file()
    assert (multi_output_dir / 'cand_02_sample_0.cif').is_file()
    assert (multi_output_dir / 'cand_02_summary_confidence_sample_0.json').is_file()
    assert (multi_output_dir / 'aligned_error' / 'cand_02_full_data_sample_0.json').is_file()


def test_align_opendde_propagates_validation_conditioning(tmp_path: Path) -> None:
    design_pdb = _build_pdb([('H', DEFAULT_BINDER_COORDS), ('T', DEFAULT_TARGET_COORDS)])
    pred_cif = _build_cif([('H', DEFAULT_BINDER_COORDS), ('T', DEFAULT_TARGET_COORDS)])

    for mode in ('blind', 'epitope_guided'):
        design_dir = tmp_path / f'designs_{mode}'
        opendde_dir = tmp_path / f'opendde_{mode}'
        output_dir = tmp_path / f'out_{mode}'
        design_dir.mkdir()
        (design_dir / 'cand_01.pdb').write_text(design_pdb, encoding='utf-8')
        _write_opendde_prediction(
            opendde_dir,
            'cand_01',
            seed=101,
            rank=0,
            cif_text=pred_cif,
            summary={'plddt': 90.0, 'ptm': 0.84, 'iptm': 0.72, 'gpde': 0.40, 'ranking_score': 0.77},
            pae_val=0.5,
        )
        roles_path = tmp_path / f'roles_{mode}.json'
        roles_path.write_text(
            json.dumps({
                'entries': [{'name': 'cand_01', 'binder_chain_ids': ['H'], 'target_chain_ids': ['T']}],
                'validation_conditioning': mode,
            }),
            encoding='utf-8',
        )
        rc = align_opendde.main([
            '--design_dir', str(design_dir),
            '--opendde_dir', str(opendde_dir),
            '--output_dir', str(output_dir),
            '--design_type', 'binder',
            '--chain_roles_json', str(roles_path),
            '--checkpoint', 'opendde_v2',
        ])
        assert rc == 0
        metrics = json.loads((output_dir / 'cand_01_summary_confidence_sample_0.json').read_text(encoding='utf-8'))
        assert metrics['validation_conditioning'] == mode

    # Per-entry validation_conditioning overrides top-level fallback
    override_design_dir = tmp_path / 'designs_override'
    override_opendde_dir = tmp_path / 'opendde_override'
    override_output_dir = tmp_path / 'out_override'
    override_design_dir.mkdir()
    for cname in ('cand_01', 'cand_02'):
        (override_design_dir / f'{cname}.pdb').write_text(design_pdb, encoding='utf-8')
        _write_opendde_prediction(
            override_opendde_dir,
            cname,
            seed=101,
            rank=0,
            cif_text=pred_cif,
            summary={'plddt': 90.0, 'ptm': 0.84, 'iptm': 0.72, 'gpde': 0.40, 'ranking_score': 0.77},
            pae_val=0.5,
        )
    override_roles = tmp_path / 'roles_override.json'
    override_roles.write_text(
        json.dumps({
            'entries': [
                {
                    'name': 'cand_01',
                    'binder_chain_ids': ['H'],
                    'target_chain_ids': ['T'],
                    'validation_conditioning': 'epitope_guided',
                },
                {
                    'name': 'cand_02',
                    'binder_chain_ids': ['H'],
                    'target_chain_ids': ['T'],
                },
            ],
            'validation_conditioning': 'blind',
        }),
        encoding='utf-8',
    )
    rc = align_opendde.main([
        '--design_dir', str(override_design_dir),
        '--opendde_dir', str(override_opendde_dir),
        '--output_dir', str(override_output_dir),
        '--design_type', 'binder',
        '--chain_roles_json', str(override_roles),
        '--checkpoint', 'opendde_v2',
    ])
    assert rc == 0
    m1 = json.loads((override_output_dir / 'cand_01_summary_confidence_sample_0.json').read_text(encoding='utf-8'))
    m2 = json.loads((override_output_dir / 'cand_02_summary_confidence_sample_0.json').read_text(encoding='utf-8'))
    assert m1['validation_conditioning'] == 'epitope_guided'
    assert m2['validation_conditioning'] == 'blind'


@pytest.mark.parametrize('pred_chain_ids', [('A', 'B'), ('X', 'Y')])
def test_align_opendde_keeps_declared_binder_z_target_a_after_remap(
    tmp_path: Path,
    pred_chain_ids: tuple[str, str],
) -> None:
    # Reference PDB: binder=Z (first chain), target=A (second chain)
    # Predicted CIF has renamed chains (e.g. A,B or X,Y) in the same chain order.
    # Target (chain A) matches reference identically (0.0 A RMSD).
    # Binder (chain Z) is both non-rigidly deformed and translated (+8 A in Z),
    # so swapping roles (alphabetical shared[0]=A as binder, shared[1]=Z as target)
    # would produce rmsd_target > 1.0 A instead of 0.0 A.
    deformed_binder_coords = [
        (1.458, 0.000, 8.000),
        (3.960, 2.840, 8.500),
        (7.550, 9.000, 12.200),
        (14.300, 1.500, 8.000),
    ]
    design_pdb = _build_pdb([('Z', DEFAULT_BINDER_COORDS), ('A', DEFAULT_TARGET_COORDS)])
    pred_cif = _build_cif([(pred_chain_ids[0], deformed_binder_coords), (pred_chain_ids[1], DEFAULT_TARGET_COORDS)])

    design_dir = tmp_path / 'designs'
    opendde_dir = tmp_path / 'opendde'
    output_dir = tmp_path / 'aligned'
    design_dir.mkdir()
    (design_dir / 'cand_01.pdb').write_text(design_pdb, encoding='utf-8')
    _write_opendde_prediction(
        opendde_dir,
        'cand_01',
        seed=101,
        rank=0,
        cif_text=pred_cif,
        summary={'plddt': 90.0, 'ptm': 0.84, 'iptm': 0.72, 'gpde': 0.40, 'ranking_score': 0.77},
        pae_val=0.5,
    )
    roles_path = tmp_path / 'chain_roles.json'
    roles_path.write_text(
        json.dumps({
            'entries': [{'name': 'cand_01', 'binder_chain_ids': ['Z'], 'target_chain_ids': ['A']}],
            'validation_conditioning': 'blind',
        }),
        encoding='utf-8',
    )

    rc = align_opendde.main([
        '--design_dir', str(design_dir),
        '--opendde_dir', str(opendde_dir),
        '--output_dir', str(output_dir),
        '--design_type', 'binder',
        '--chain_roles_json', str(roles_path),
        '--checkpoint', 'opendde_v2',
    ])
    assert rc == 0
    metrics = json.loads((output_dir / 'cand_01_summary_confidence_sample_0.json').read_text(encoding='utf-8'))
    assert metrics['rmsd_target'] == pytest.approx(0.0, abs=0.05)
    assert metrics['opendde_target_rmsd'] == pytest.approx(0.0, abs=0.05)
    assert metrics['rmsd_binder'] > 5.0
    assert metrics['opendde_binder_rmsd'] > 5.0
    assert metrics['rmsd_binder'] > metrics['rmsd_target'] + 5.0
