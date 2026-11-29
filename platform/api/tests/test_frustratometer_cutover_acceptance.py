"""Cutover acceptance tests for PyTorch Frustratometer (C2-C7, non-CM).

Covers:
- Zero legacy FrustraMPNN imports (M5 deletion safe)
- C2/C3: Defaults, command provenance, and 2-pass DMFS separation on real GPU outputs
- C4/C5: Full-table 1UBQ single-residue, 20-sub scan, contact, 5A density, and inverted smooth fidelity
- C6: Real GPU multichain PDB and mmCIF fixtures with --chain A,B (excluding chain C),
      insertion code A:10A, missing-residue gap A:14->A:17, partial-backbone excluded residue A:21,
      offset chain B:101..125 with inter-chain A-B contacts, and rebuilt/gap/excluded masking
- C7: All 10 non-CM entry points wiring model_id=pytorch_frustratometer with non-default settings
"""
from __future__ import annotations

import ast
import base64
import hashlib
import inspect
import json
import math
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from antibody_pipeline_contract import SEQUENCE_DESIGNED_COMPLEX, infer_antibody_artifact_class_from_stage
from database import Base, Design, Job, get_session
from experiment_database import get_experiment_session
from routers import binder_continuation as binder_cont_router
from routers import frustratometer as frustratometer_router
from routers import jobs as jobs_router
from schemas import JobCreate
from scripts.lib.frustratometer_contract import (
    CONTRACT,
    DEFAULT_CUTOFF,
    DEFAULT_DECOYS,
    DEFAULT_ELECTROSTATICS_K,
    DEFAULT_MIN_SEQ_SEP,
    DEFAULT_MODES,
    DIRECTORY,
    MODEL_ID,
    NATIVE_THRESHOLDS,
    build_cli_commands,
    classify_frustration_index,
    normalize_settings,
    plan_cli_passes,
)
from services import bindcraft2_scientific_consumer as bc2_consumer
from services import binder_continuation as binder_cont_svc
from services import binder_native_selection as binder_native_sel
from services import boltz_launch_authority
from services import boltz_scientific_consumer
from services import boltz_scientific_persistence
from services import canonical_json
from services.frustratometer import jobs as frustra_jobs
from services.frustratometer import reader as frustra_reader
from services.job_requests import normalize_job_request
from services.nextflow import compile_nextflow_invocation

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES_BASE = Path(__file__).resolve().parent / 'fixtures' / 'frustratometer'
REAL_1UBQ_DIR = FIXTURES_BASE / 'real_1ubq'
GAPPED_MULTICHAIN_DIR = FIXTURES_BASE / 'gapped_multichain'

# Canonical non-default settings exercised across all 10 non-CM C7 entry points
CUSTOM_SETTINGS = {
    'modes': ['singleresidue', 'mutational', 'smooth'],
    'singleresidue_scan': True,
    'mutational_contact_scan': False,
    'min_seq_sep': 5,
    'electrostatics': False,
    'cutoff': 9.5,
    'decoys': 100000,
    'decoy_distribution': 'sequence',
    'chains': None,
}


def _load_gapped_manifest() -> dict:
    return json.loads((GAPPED_MULTICHAIN_DIR / 'manifest.json').read_text(encoding='utf-8'))


def _setup_isolated_env(tmp_path: Path, monkeypatch, *, set_sif_env: bool = True) -> dict[str, Path]:
    data_root = tmp_path / 'data'
    inputs_dir = data_root / 'inputs'
    results_dir = data_root / 'results'
    containers_dir = data_root / 'containers'
    for d in (inputs_dir, results_dir, containers_dir):
        d.mkdir(parents=True, exist_ok=True)
    for sif in (
        'pytorch_frustratometer.sif',
        'boltz2.sif',
        'boltz.sif',
        'protenix.sif',
        'esmfold2.sif',
        'boltzgen.sif',
        'boltz_cp.sif',
        'boltz_cp_experimental.sif',
        'fampnn.sif',
        'antiberty.sif',
    ):
        (containers_dir / sif).write_bytes(b'placeholder-sif-image')
    monkeypatch.setenv('BMS_DATA', str(data_root))
    monkeypatch.setenv('BMS_CONTAINER_DIR', str(containers_dir))
    if set_sif_env:
        monkeypatch.setenv(
            'BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF',
            str(containers_dir / 'pytorch_frustratometer.sif'),
        )
    else:
        monkeypatch.delenv('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF', raising=False)
    return {
        'data': data_root,
        'inputs': inputs_dir,
        'results': results_dir,
        'containers': containers_dir,
    }


def _make_fake_submit(captured: list[JobCreate]):
    async def _fake_submit(job_create: JobCreate, _bg, _session, **kwargs):
        captured.append(job_create)
        return {
            'id': f'job-{len(captured)}',
            'name': job_create.name,
            'model_id': job_create.model_id,
            'mode': job_create.mode,
            'status': 'queued',
            'params': job_create.params,
        }

    return _fake_submit


def _cli_flag_value(command: list[str], flag: str) -> str:
    assert flag in command, f'Missing CLI flag {flag} in {command}'
    idx = command.index(flag)
    assert idx + 1 < len(command), f'Missing value after {flag}'
    return command[idx + 1]


def _assert_custom_settings(params_or_settings: dict) -> None:
    assert params_or_settings['modes'] == ['singleresidue', 'mutational', 'smooth']
    assert params_or_settings['singleresidue_scan'] is True
    assert params_or_settings['mutational_contact_scan'] is False
    assert params_or_settings['min_seq_sep'] == 5
    assert params_or_settings['electrostatics'] is False
    assert params_or_settings['cutoff'] == 9.5
    assert params_or_settings['decoys'] == 100000
    assert params_or_settings['decoy_distribution'] == 'sequence'
    assert params_or_settings['chains'] is None


# ===========================================================================
# 0. M5 deletion-safety hygiene: zero FrustraMPNN imports
# ===========================================================================

def test_acceptance_suite_has_zero_frustrampnn_imports():
    tree = ast.parse(Path(__file__).read_text(encoding='utf-8'))
    forbidden: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if 'frustrampnn' in alias.name.lower():
                    forbidden.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ''
            if 'frustrampnn' in mod.lower():
                forbidden.append(mod)
            for alias in node.names:
                if 'frustrampnn' in alias.name.lower():
                    forbidden.append(f'{mod}.{alias.name}')
    assert not forbidden, f'Forbidden legacy imports found: {forbidden}'


# ===========================================================================
# 1. C2 / C3 / C4 / C5 acceptance guardrails
# ===========================================================================

def test_c2_c3_defaults_command_provenance_and_real_dmfs_separation():
    defaults = normalize_settings({})
    assert defaults == {
        'modes': list(DEFAULT_MODES),
        'singleresidue_scan': True,
        'mutational_contact_scan': False,
        'min_seq_sep': DEFAULT_MIN_SEQ_SEP,
        'electrostatics': DEFAULT_ELECTROSTATICS_K,
        'cutoff': DEFAULT_CUTOFF,
        'decoys': DEFAULT_DECOYS,
        'decoy_distribution': 'sequence',
        'chains': None,
    }
    custom = normalize_settings({
        'modes': ['singleresidue', 'mutational', 'configurational', 'smooth'],
        'singleresidue_scan': True,
        'mutational_contact_scan': False,
        'min_seq_sep': 5,
        'electrostatics': False,
        'cutoff': 8.25,
        'decoys': 5000,
        'decoy_distribution': 'pseudocount',
        'chains': ['A', 'B'],
    })
    cmds = build_cli_commands('/in/x.cif', ['/tmp/p1', '/tmp/p2'], custom)
    assert len(cmds) == 2
    p1_argv, p2_argv = cmds[0]['argv'], cmds[1]['argv']
    assert cmds[0]['modes'] == ['singleresidue', 'smooth'] and cmds[0]['dmfs'] is True
    assert cmds[1]['modes'] == ['mutational', 'configurational'] and cmds[1]['dmfs'] is False
    assert '--DMFS' in p1_argv and '--no-pdb-write' not in p1_argv
    assert '--DMFS' not in p2_argv and '--no-pdb-write' in p2_argv
    for argv in (p1_argv, p2_argv):
        assert _cli_flag_value(argv, '--min-seq-sep') == '5'
        assert _cli_flag_value(argv, '--electrostatics') == 'false'
        assert _cli_flag_value(argv, '--cutoff') == '8.25'
        assert _cli_flag_value(argv, '--decoy-distribution') == 'pseudocount'
        assert _cli_flag_value(argv, '--chain') == 'A,B'
    assert _cli_flag_value(p2_argv, '--decoys') == '5000'
    assert '--decoys' not in p1_argv

    # C3: Verify real GPU outputs kept _singleresidue_mutations, omitted _mutational_mutations,
    # and retained repaired structure + repair_map.tsv + repair.log
    for fmt in ('pdb', 'cif'):
        pub = GAPPED_MULTICHAIN_DIR / fmt / DIRECTORY
        receipt = json.loads((pub / 'run_receipt.json').read_text(encoding='utf-8'))
        assert len(receipt['passes']) == 2
        assert receipt['passes'][0]['modes'] == ['singleresidue']
        assert receipt['passes'][0]['dmfs'] is True and receipt['passes'][0]['no_pdb_write'] is False
        assert '--DMFS' in receipt['passes'][0]['argv']
        assert receipt['passes'][1]['modes'] == ['mutational']
        assert receipt['passes'][1]['dmfs'] is False and receipt['passes'][1]['no_pdb_write'] is True
        assert '--DMFS' not in receipt['passes'][1]['argv']
        assert '--no-pdb-write' in receipt['passes'][1]['argv']
        fd = pub / 'gapped_multichain.done' / 'FrustrationData'
        assert (fd / f'gapped_multichain.{fmt}_singleresidue_mutations').is_file()
        assert not (fd / f'gapped_multichain.{fmt}_mutational_mutations').exists()
        assert (fd / f'gapped_multichain.{fmt}').is_file()
        assert (fd / f'gapped_multichain.{fmt}.repair_map.tsv').is_file()
        assert (fd / f'gapped_multichain.{fmt}.repair.log').is_file()

    opt_in = normalize_settings({'singleresidue_scan': True, 'mutational_contact_scan': True})
    opt_passes = plan_cli_passes(opt_in)
    assert len(opt_passes) == 1 and opt_passes[0]['dmfs'] is True
    assert opt_passes[0]['modes'] == ['singleresidue', 'mutational']


@pytest.mark.parametrize('fmt', ['pdb', 'cif'])
def test_c4_c5_real_1ubq_full_table_fidelity_and_smooth_inversion(tmp_path: Path, fmt: str):
    pub = tmp_path / DIRECTORY
    done_dir = pub / '1UBQ.done'
    shutil.copytree(REAL_1UBQ_DIR / fmt / '1UBQ.done', done_dir)
    fd = done_dir / 'FrustrationData'
    ext = 'pdb' if fmt == 'pdb' else 'cif'
    excerpt = fd / f'1UBQ.{ext}_mutational_mutations.excerpt'
    if excerpt.is_file():
        shutil.copy2(excerpt, fd / f'1UBQ.{ext}_mutational_mutations')
        excerpt.unlink()
    if fmt == 'cif':
        srm = ['orig_idx\tauth_asym_id\tauth_seq_id\tins_code\tlabel_asym_id\tlabel_seq_id\tres_name']
        for idx in range(76):
            srm.append(f'{idx}\tA\t{idx + 1}\t\tA\t{idx + 1}\tALA')
        (pub / 'source_residue_map.tsv').write_text('\n'.join(srm) + '\n', encoding='utf-8')

    sr_raw = (fd / f'1UBQ.{ext}_singleresidue').read_text(encoding='utf-8').splitlines()
    sr_cols = {h: i for i, h in enumerate(sr_raw[0].split())}
    parsed_res = frustra_reader.read_residues(pub)['residues']
    assert len(parsed_res) == 76
    assert NATIVE_THRESHOLDS['singleresidue']['minimally_min'] == 0.55
    assert classify_frustration_index('singleresidue', 0.56) == 'minimally'
    for row, raw_line in zip(parsed_res, sr_raw[1:]):
        parts = raw_line.split()
        fi = float(parts[sr_cols['FrstIndex']])
        nat_e = float(parts[sr_cols['NativeEnergy']])
        assert row['frst_index'] == pytest.approx(fi, rel=0, abs=1e-12)
        assert row['native_energy'] == pytest.approx(nat_e, rel=0, abs=1e-12)
        assert row['frst_state'] == classify_frustration_index('singleresidue', fi)
        assert not math.isclose(row['frst_index'], row['native_energy'], abs_tol=1e-6)

    mut_raw = (fd / f'1UBQ.{ext}_singleresidue_mutations').read_text(encoding='utf-8').splitlines()
    mut_doc = frustra_reader.read_singleresidue_mutations(pub)
    assert mut_doc['total'] == 76 * 20
    assert len(mut_doc['mutations']) == len(mut_raw) - 1
    mismatched_energy = sum(
        1 for m in mut_doc['mutations']
        if m['frst_index'] is not None and m['mutant_energy'] is not None
        and not math.isclose(m['frst_index'], m['mutant_energy'], abs_tol=1e-6)
    )
    assert mismatched_energy > 1500

    valid_welltypes = {'short', 'long', 'water-mediated'}
    for mode in ('mutational', 'configurational', 'smooth'):
        native_lines = (fd / f'1UBQ.{ext}_{mode}').read_text(encoding='utf-8').splitlines()[1:]
        cdoc = frustra_reader.read_contacts(pub, mode=mode, limit=5000)
        assert cdoc['total'] == len(native_lines) > 0
        seen_wt = {c['welltype'] for c in cdoc['contacts']}
        assert seen_wt <= valid_welltypes
        assert {'short', 'long'} <= seen_wt
        for c in cdoc['contacts']:
            assert c['residue1']['auth_chain'] == 'A' and c['residue1']['auth_seq'] is not None
            assert c['residue2']['auth_chain'] == 'A' and c['residue2']['auth_seq'] is not None
            assert c['frst_state'] == classify_frustration_index(mode, c['frst_index'])
            if mode == 'smooth':
                if c['frst_index'] > 0.8:
                    assert c['frst_state'] == 'highly'
                elif c['frst_index'] <= -1.2:
                    assert c['frst_state'] == 'minimally'
                else:
                    assert c['frst_state'] == 'neutral'
    for mode in ('mutational', 'configurational'):
        d_lines = (fd / f'1UBQ.{ext}_{mode}_5adens').read_text(encoding='utf-8').splitlines()[1:]
        ddoc = frustra_reader.read_density(pub, mode=mode)['density']
        assert len(ddoc) == len(d_lines) == 76
        for row, line in zip(ddoc, d_lines):
            parts = line.split()
            assert row['total'] == int(parts[2])
            assert row['n_highly'] == int(parts[3])
            assert row['n_neutral'] == int(parts[4])
            assert row['n_minimally'] == int(parts[5])


# ===========================================================================
# 2. C6: Real GPU multichain gapped + insertion-code PDB & mmCIF mapping
# ===========================================================================

@pytest.mark.parametrize('fmt', ['pdb', 'cif'])
def test_c6_real_gpu_multichain_selection_and_repair_provenance(fmt: str):
    manifest = _load_gapped_manifest()
    pub = GAPPED_MULTICHAIN_DIR / fmt / DIRECTORY
    receipt = json.loads((pub / 'run_receipt.json').read_text(encoding='utf-8'))
    assert receipt['model_id'] == MODEL_ID
    assert receipt['package_version'] == '0.1.0'
    assert receipt['image_digest'] == manifest['sif_sha256']
    assert receipt['settings']['chains'] == ['A', 'B']
    for p in receipt['passes']:
        assert _cli_flag_value(p['argv'], '--chain') == 'A,B'

    input_text = (GAPPED_MULTICHAIN_DIR / 'source_structures' / f'gapped_multichain.{fmt}').read_text(encoding='utf-8')
    assert (' C 201 ' in input_text) or (' 201 ' in input_text and ' C ' in input_text)

    summary = frustra_reader.read_summary(pub)
    assert summary['chains'] == ['A', 'B']
    assert 'C' not in summary['chains']
    assert summary['repair']['present'] is True
    assert summary['repair']['total_mapped_residues'] == 53
    assert summary['repair']['excluded_count'] == 1
    assert summary['repair']['status_counts'] == {'original': 52, 'excluded': 1}
    assert any('EXCLUDED_PARTIAL_BB' in line for line in summary['repair']['log_lines'])
    if fmt == 'cif':
        assert summary['repair']['has_source_residue_map'] is True
        srm_lines = (pub / 'source_residue_map.tsv').read_text(encoding='utf-8').splitlines()[1:]
        assert len(srm_lines) == 53
        assert all(line.split('\t')[1] in {'A', 'B'} for line in srm_lines)
        assert all(line.split('\t')[4] in {'X', 'Y'} for line in srm_lines)
        ins_cols = srm_lines[10].split('\t')
        assert (ins_cols[0], ins_cols[1], ins_cols[2], ins_cols[3], ins_cols[4]) == ('10', 'A', '10', 'A', 'X')


@pytest.mark.parametrize('fmt', ['pdb', 'cif'])
def test_c6_real_gpu_residue_contact_and_density_exact_source_mapping(fmt: str):
    manifest = _load_gapped_manifest()
    expected_obs = [r for r in manifest['expected_selected_residues'] if r['status'] == 'original']
    assert len(expected_obs) == 52
    expected_keys = [(r['auth_chain'], r['auth_seq'], r['ins_code'], r['aa']) for r in expected_obs]
    expected_id_set = {(r['auth_chain'], r['auth_seq'], r['ins_code']) for r in expected_obs}

    pub = GAPPED_MULTICHAIN_DIR / fmt / DIRECTORY
    residues = frustra_reader.read_residues(pub)['residues']
    assert len(residues) == 52
    assert all(r['is_observed'] is True and r['status'] == 'original' for r in residues)
    assert all(r['frst_index'] is not None and math.isfinite(r['frst_index']) for r in residues)
    assert all(r['frst_state'] in {'highly', 'neutral', 'minimally'} for r in residues)

    actual_keys = [(r['auth_chain'], r['auth_seq'], r['ins_code'], r['aa']) for r in residues]
    assert actual_keys == expected_keys

    ins_rows = [r for r in residues if r['ins_code'] == 'A']
    assert len(ins_rows) == 1
    assert ins_rows[0]['auth_chain'] == 'A'
    assert ins_rows[0]['auth_seq'] == 10
    assert ins_rows[0]['label'] == 'A:10A'
    assert ins_rows[0]['aa'] == 'K'
    assert not any(r['auth_chain'] == 'A' and r['auth_seq'] in (15, 16) for r in residues)
    assert not any(r['auth_chain'] == 'A' and r['auth_seq'] == 21 for r in residues)
    assert [r['auth_seq'] for r in residues if r['auth_chain'] == 'B'] == list(range(101, 126))
    assert not any(r['auth_chain'] == 'C' for r in residues)

    density = frustra_reader.read_density(pub, mode='mutational')['density']
    assert len(density) == 52
    assert [(d['auth_chain'], d['auth_seq'], d['ins_code']) for d in density] == [
        (r['auth_chain'], r['auth_seq'], r['ins_code']) for r in expected_obs
    ]

    contacts = frustra_reader.read_contacts(pub, mode='mutational', limit=5000)['contacts']
    assert len(contacts) == 220
    assert all(c['is_observed'] is True and c['frst_index'] is not None for c in contacts)
    inter_chain = 0
    for c in contacts:
        k1 = (c['residue1']['auth_chain'], c['residue1']['auth_seq'], c['residue1']['ins_code'])
        k2 = (c['residue2']['auth_chain'], c['residue2']['auth_seq'], c['residue2']['ins_code'])
        assert k1 in expected_id_set
        assert k2 in expected_id_set
        assert 'C' not in (k1[0], k2[0])
        if k1[0] != k2[0]:
            inter_chain += 1
    assert inter_chain >= 50


@pytest.mark.parametrize('fmt', ['pdb', 'cif'])
def test_c6_real_gpu_singleresidue_mutations_preserves_insertion_code(fmt: str):
    pub = GAPPED_MULTICHAIN_DIR / fmt / DIRECTORY
    mut_doc = frustra_reader.read_singleresidue_mutations(pub)
    assert mut_doc['total'] == 52 * 20
    assert all(m['is_observed'] is True and m['frst_index'] is not None for m in mut_doc['mutations'])
    muts_10 = frustra_reader.read_singleresidue_mutations(pub, chain='A', auth_seq=10)['mutations']
    assert len(muts_10) == 40
    by_ins = {'': [], 'A': []}
    for m in muts_10:
        by_ins[m['ins_code']].append(m)
    assert len(by_ins['']) == 20 and {m['aa_native'] for m in by_ins['']} == {'G'}
    assert len(by_ins['A']) == 20 and {m['aa_native'] for m in by_ins['A']} == {'K'}


def test_c6_real_gpu_pdb_and_cif_numerical_parity():
    pdb_res = frustra_reader.read_residues(GAPPED_MULTICHAIN_DIR / 'pdb' / DIRECTORY)['residues']
    cif_res = frustra_reader.read_residues(GAPPED_MULTICHAIN_DIR / 'cif' / DIRECTORY)['residues']
    pdb_map = {(r['auth_chain'], r['auth_seq'], r['ins_code']): r for r in pdb_res if r['is_observed']}
    cif_map = {(r['auth_chain'], r['auth_seq'], r['ins_code']): r for r in cif_res if r['is_observed']}
    assert set(pdb_map) == set(cif_map)
    assert len(pdb_map) == 52
    for key in sorted(cif_map, key=lambda k: (k[0], k[1], k[2])):
        assert pdb_map[key]['aa'] == cif_map[key]['aa']
        assert pdb_map[key]['frst_index'] == pytest.approx(cif_map[key]['frst_index'], abs=1e-3)
        assert pdb_map[key]['frst_state'] == cif_map[key]['frst_state']


@pytest.mark.parametrize('fmt', ['pdb', 'cif'])
def test_c6_gap_inserted_and_excluded_rows_never_observed_or_zero_coerced(tmp_path: Path, fmt: str):
    pub = tmp_path / DIRECTORY
    shutil.copytree(GAPPED_MULTICHAIN_DIR / fmt / DIRECTORY, pub)
    fd = pub / 'gapped_multichain.done' / 'FrustrationData'
    rm_path = fd / f'gapped_multichain.{fmt}.repair_map.tsv'
    sr_path = fd / f'gapped_multichain.{fmt}_singleresidue'
    mut_path = fd / f'gapped_multichain.{fmt}_mutational'
    sr_mut_path = fd / f'gapped_multichain.{fmt}_singleresidue_mutations'

    excl_token = '21' if fmt == 'pdb' else '20'
    rm_text = rm_path.read_text(encoding='utf-8')
    rm_path.write_text(rm_text + '53\t\tA\t99\t\t\tgap_inserted\n', encoding='utf-8')
    sr_text = sr_path.read_text(encoding='utf-8')
    sr_path.write_text(
        sr_text
        + f'{excl_token} A 1.0 T -1.2 -0.2 0.8 -1.250\n'
        + '99 A 1.0 X -0.5 -0.5 0.5 0.000\n',
        encoding='utf-8',
    )
    mut_text = mut_path.read_text(encoding='utf-8')
    mut_path.write_text(
        mut_text
        + f'1 {excl_token} A A 0.258 1.000 M T -2.0 -1.0 0.8 -1.250 short highly\n'
        + '1 99 A A 0.258 1.000 M X -2.0 -1.0 0.8 1.250 long minimally\n',
        encoding='utf-8',
    )
    sr_mut_text = sr_mut_path.read_text(encoding='utf-8')
    sr_mut_path.write_text(
        sr_mut_text + '99 A X A -0.5 -0.4 0.123\n',
        encoding='utf-8',
    )

    summary = frustra_reader.read_summary(pub)
    assert summary['repair']['gap_inserted_count'] == 1
    assert summary['repair']['excluded_count'] == 1
    assert summary['mode_summaries']['singleresidue']['unavailable'] >= 2

    all_res = frustra_reader.read_residues(pub, include_rebuilt=True)['residues']
    gap_rows = [r for r in all_res if r['status'] == 'gap_inserted']
    excl_rows = [r for r in all_res if r['status'] == 'excluded']
    assert len(gap_rows) == 1 and len(excl_rows) >= 1
    for row in (*gap_rows, *excl_rows):
        assert row['is_observed'] is False
        assert row['auth_seq'] is None
        assert row['frst_index'] is None
        assert row['frst_state'] == 'unavailable'

    obs_only = frustra_reader.read_residues(pub, include_rebuilt=False)['residues']
    assert all(r['is_observed'] is True for r in obs_only)
    assert not any(r['status'] in {'gap_inserted', 'excluded'} for r in obs_only)

    contacts = frustra_reader.read_contacts(pub, mode='mutational', limit=5000)['contacts']
    rebuilt_contacts = [c for c in contacts if c['residue2']['status'] in {'excluded', 'gap_inserted'}]
    assert len(rebuilt_contacts) >= 2
    for c in rebuilt_contacts:
        assert c['is_observed'] is False
        assert c['frst_index'] is None
        assert c['frst_state'] == 'unavailable'

    gap_muts = frustra_reader.read_singleresidue_mutations(pub, chain='A', res_idx=99)['mutations']
    assert len(gap_muts) == 1
    assert gap_muts[0]['is_observed'] is False
    assert gap_muts[0]['frst_index'] is None
    assert gap_muts[0]['frst_state'] == 'unavailable'


# ===========================================================================
# 3. C7: All 10 non-CM entry points (PyTorch Frustratometer + custom settings)
# ===========================================================================

@pytest.mark.asyncio
async def test_c7_01_standalone_owned_structure_launch(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch, set_sif_env=False)
    owned_pdb = env['inputs'] / 'owned_multichain.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', owned_pdb)

    captured: list[JobCreate] = []
    monkeypatch.setattr('services.job_submission.submit_job', _make_fake_submit(captured))

    app = FastAPI()
    app.include_router(frustratometer_router.router)
    app.dependency_overrides[get_session] = lambda: None
    app.dependency_overrides[get_experiment_session] = lambda: None

    client = TestClient(app)
    resp = client.post(
        '/api/frustratometer/jobs/owned',
        json={
            'target_pdb': str(owned_pdb),
            'settings': CUSTOM_SETTINGS,
            'job_name': 'C7 Owned Launch',
        },
    )
    assert resp.status_code == 200, resp.text
    assert len(captured) == 1
    jc = captured[0]
    assert jc.model_id == MODEL_ID and jc.mode == 'analyze'
    assert jc.params['source_kind'] == 'owned'
    _assert_custom_settings(jc.params)

    prep = frustra_jobs.prepare_for_job(
        'analyze',
        dict(jc.params),
        env['inputs'] / 'prep-owned',
        allowed_roots=(env['data'], env['inputs'], env['results']),
    )
    inv = compile_nextflow_invocation(
        jc.model_id, jc.mode, {**jc.params, **prep}, str(env['results'] / 'owned-out')
    )
    assert inv.entrypoint == 'workflows/frustratometer_analysis.nf'
    assert inv.execution_plan.complete, inv.execution_plan.blockers
    assert {c.component_key for c in inv.execution_plan.metadata.static_components} == {'RunPyTorchFrustratometer'}


@pytest.mark.asyncio
async def test_c7_02_standalone_uploaded_structure_launch(tmp_path: Path, monkeypatch):
    _setup_isolated_env(tmp_path, monkeypatch)
    cif_bytes = (GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.cif').read_bytes()
    expected_sha = hashlib.sha256(cif_bytes).hexdigest()

    captured: list[JobCreate] = []
    monkeypatch.setattr('services.job_submission.submit_job', _make_fake_submit(captured))

    app = FastAPI()
    app.include_router(frustratometer_router.router)
    app.dependency_overrides[get_session] = lambda: None
    app.dependency_overrides[get_experiment_session] = lambda: None

    client = TestClient(app)
    resp = client.post(
        '/api/frustratometer/jobs/upload',
        files={'file': ('gapped_multichain.cif', cif_bytes, 'chemical/x-mmcif')},
        data={'settings_json': json.dumps(CUSTOM_SETTINGS), 'job_name': 'C7 Upload Launch'},
    )
    assert resp.status_code == 200, resp.text
    assert len(captured) == 1
    jc = captured[0]
    assert jc.model_id == MODEL_ID and jc.mode == 'analyze'
    assert jc.params['source_kind'] == 'upload'
    assert jc.params['source_metadata']['upload_filename'] == 'gapped_multichain.cif'
    assert jc.params['source_metadata']['upload_sha256'] == expected_sha
    assert Path(jc.params['target_pdb']).is_file()
    assert hashlib.sha256(Path(jc.params['target_pdb']).read_bytes()).hexdigest() == expected_sha
    _assert_custom_settings(jc.params)


@pytest.mark.asyncio
async def test_c7_03_reanalysis_preserves_parent_ancestry_and_modified_settings(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    db_path = tmp_path / 'reanalyze.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    try:
        src_pdb = env['inputs'] / 'parent_source.pdb'
        shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', src_pdb)
        parent_id = str(uuid.uuid4())
        parent_out = env['results'] / parent_id
        parent_out.mkdir(parents=True)
        parent_settings = normalize_settings({})
        raw_parent_params = {
            'target_pdb': str(src_pdb),
            **parent_settings,
            'source_job_id': 'upstream-parent-1',
            'source_design_id': 'upstream-design-1',
        }
        prep = frustra_jobs.prepare_for_job(
            'analyze',
            raw_parent_params,
            parent_out / 'inputs' / 'frustratometer-analysis',
            allowed_roots=(env['data'], env['inputs'], env['results']),
        )
        async with SessionLocal() as session:
            session.add(Job(
                id=parent_id,
                name='Original Frustra Job',
                model_id=MODEL_ID,
                mode='analyze',
                status='completed',
                params={**raw_parent_params, **prep},
                output_dir=str(parent_out),
            ))
            await session.commit()

        captured: list[JobCreate] = []
        monkeypatch.setattr('services.job_submission.submit_job', _make_fake_submit(captured))

        async def _dep_session():
            async with SessionLocal() as s:
                yield s

        app = FastAPI()
        app.include_router(frustratometer_router.router)
        app.dependency_overrides[get_session] = _dep_session
        app.dependency_overrides[get_experiment_session] = lambda: None

        client = TestClient(app)
        resp = client.post(
            f'/api/frustratometer/jobs/{parent_id}/reanalyze',
            json={'settings': CUSTOM_SETTINGS, 'job_name': 'C7 Reanalysis'},
        )
        assert resp.status_code == 200, resp.text
        assert len(captured) == 1
        jc = captured[0]
        assert jc.model_id == MODEL_ID and jc.mode == 'analyze'
        assert jc.params['source_kind'] == 'reanalysis'
        assert jc.params['parent_frustratometer_job_id'] == parent_id
        assert jc.params['source_metadata']['reanalysis_of_job_id'] == parent_id
        assert jc.params['source_job_id'] == 'upstream-parent-1'
        assert jc.params['source_design_id'] == 'upstream-design-1'
        assert Path(jc.params['target_pdb']).is_file()
        _assert_custom_settings(jc.params)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c7_04_results_candidate_handoff(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    db_path = tmp_path / 'handoff.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    try:
        source_job_id = str(uuid.uuid4())
        design_id = str(uuid.uuid4())
        out_dir = env['results'] / source_job_id
        out_dir.mkdir(parents=True)
        design_pdb = out_dir / 'cand_1.pdb'
        shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', design_pdb)

        async with SessionLocal() as session:
            session.add(Job(
                id=source_job_id,
                name='Boltz Prediction',
                model_id='boltz2',
                mode='predict',
                status='completed',
                params={},
                output_dir=str(out_dir),
            ))
            await session.flush()
            await session.execute(Design.__table__.insert().values(
                id=design_id,
                job_id=source_job_id,
                name='cand_1',
                pdb_path=str(design_pdb),
            ))
            await session.commit()

        captured: list[JobCreate] = []
        monkeypatch.setattr('services.job_submission.submit_job', _make_fake_submit(captured))

        async def _dep_session():
            async with SessionLocal() as s:
                yield s

        app = FastAPI()
        app.include_router(frustratometer_router.router)
        app.dependency_overrides[get_session] = _dep_session
        app.dependency_overrides[get_experiment_session] = lambda: None

        client = TestClient(app)
        resp1 = client.post(
            '/api/frustratometer/candidates/handoff',
            json={
                'source_job_id': source_job_id,
                'design_id': design_id,
                'settings': CUSTOM_SETTINGS,
                'source_metadata': {'origin': 'results_viewer'},
            },
        )
        assert resp1.status_code == 200, resp1.text
        resp2 = client.post(
            '/api/frustratometer/candidates/handoff',
            json={
                'source_job_id': source_job_id,
                'structure_path': str(design_pdb),
                'settings': CUSTOM_SETTINGS,
            },
        )
        assert resp2.status_code == 200, resp2.text
        assert len(captured) == 2
        for jc in captured:
            assert jc.model_id == MODEL_ID and jc.mode == 'analyze'
            assert jc.params['source_kind'] == 'candidate_handoff'
            assert jc.params['source_job_id'] == source_job_id
            _assert_custom_settings(jc.params)
        assert captured[0].params['source_design_id'] == design_id
        assert captured[0].params['source_metadata']['design_name'] == 'cand_1'
        assert captured[0].params['source_metadata']['origin'] == 'results_viewer'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c7_05_loop_candidates_analysis(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    db_path = tmp_path / 'loop.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    try:
        loop_job_id = str(uuid.uuid4())
        d1_id, d2_id = str(uuid.uuid4()), str(uuid.uuid4())
        loop_out = env['results'] / loop_job_id
        loop_out.mkdir(parents=True)
        pdb_with_h = (
            'ATOM      1  N   ALA A   1      11.104  13.207   2.100  1.00 20.00           N  \n'
            'ATOM      2  CA  ALA A   1      12.560  13.207   2.100  1.00 20.00           C  \n'
            'ATOM      3  H   ALA A   1      10.500  13.207   2.100  1.00 20.00           H  \n'
            'END\n'
        )
        p1, p2 = loop_out / 'loop_1.pdb', loop_out / 'loop_2.pdb'
        p1.write_text(pdb_with_h, encoding='utf-8')
        p2.write_text(pdb_with_h, encoding='utf-8')

        async with SessionLocal() as session:
            session.add(Job(
                id=loop_job_id,
                name='Resequence Loop',
                model_id='antibody_denovo',
                mode='antibody_refinement_pipeline',
                status='completed',
                params={},
                output_dir=str(loop_out),
            ))
            await session.flush()
            await session.execute(Design.__table__.insert().values(id=d1_id, job_id=loop_job_id, name='loop_1', pdb_path=str(p1)))
            await session.execute(Design.__table__.insert().values(id=d2_id, job_id=loop_job_id, name='loop_2', pdb_path=str(p2)))
            await session.commit()

        captured: list[JobCreate] = []
        monkeypatch.setattr('services.job_submission.submit_job', _make_fake_submit(captured))

        async def _dep_session():
            async with SessionLocal() as s:
                yield s

        app = FastAPI()
        app.include_router(frustratometer_router.router)
        app.dependency_overrides[get_session] = _dep_session
        app.dependency_overrides[get_experiment_session] = lambda: None

        client = TestClient(app)
        resp_post = client.post(
            '/api/frustratometer/jobs/loop-candidates',
            json={'source_job_id': loop_job_id, 'design_ids': [d1_id, d2_id], 'settings': CUSTOM_SETTINGS},
        )
        assert resp_post.status_code == 200, resp_post.text
        body = resp_post.json()
        assert body['count'] == 2 and body['selected_design_ids'] == [d1_id, d2_id]
        assert len(captured) == 2
        for jc, did in zip(captured, (d1_id, d2_id)):
            assert jc.model_id == MODEL_ID and jc.mode == 'analyze'
            assert jc.params['source_kind'] == 'loop_candidate'
            assert jc.params['source_design_id'] == did
            assert jc.params['lineage_root_job_id'] == loop_job_id
            _assert_custom_settings(jc.params)
            assert '           H  ' not in Path(jc.params['target_pdb']).read_text(encoding='utf-8')
        assert '           H  ' in p1.read_text(encoding='utf-8')

        captured.clear()
        resp_path = client.post(
            f'/api/frustratometer/jobs/{loop_job_id}/analyze-loop-candidates',
            json={'design_ids': [d1_id], 'settings': CUSTOM_SETTINGS},
        )
        assert resp_path.status_code == 202, resp_path.text
        assert len(captured) == 1 and captured[0].model_id == MODEL_ID
        _assert_custom_settings(captured[0].params)
    finally:
        await engine.dispose()


def test_c7_06_structure_prediction_optional_frustration_and_fanout(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    req = JobCreate(
        name='Structure Pred + Frustra',
        model_id='boltz2',
        mode='predict',
        params={
            'sequence': 'MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALP',
            'run_frustratometer': True,
            'frustratometer_settings': CUSTOM_SETTINGS,
        },
    )
    norm = normalize_job_request(req)
    assert norm.params['run_frustratometer'] is True
    _assert_custom_settings(norm.params['frustratometer_settings'])

    out_dir = env['results'] / 'sp-out'
    out_dir.mkdir(parents=True)
    inv = compile_nextflow_invocation(norm.model_id, norm.mode, dict(norm.params), str(out_dir), job_id='job-sp-1')
    assert inv.entrypoint == 'workflows/structure_prediction.nf'
    assert _cli_flag_value(inv.command, '--run_frustratometer') == 'true'
    wire_settings = json.loads(_cli_flag_value(inv.command, '--frustratometer_settings'))
    _assert_custom_settings(wire_settings)
    assert _cli_flag_value(inv.command, '--pytorch_frustratometer_container_path').endswith('pytorch_frustratometer.sif')

    meta = inv.execution_plan.metadata
    assert 'SubmitAndWaitFrustratometerChildren' in {c.component_key for c in meta.static_components}
    dyn_frustra = [c for c in meta.dynamic_templates if c.component_key == 'pytorch_frustratometer']
    assert len(dyn_frustra) == 1
    assert json.loads(dyn_frustra[0].expansion_json)['child_model'] == MODEL_ID

    wf_text = (REPO_ROOT / 'workflows' / 'structure_prediction.nf').read_text(encoding='utf-8')
    assert 'FrustratometerParentFanout' in wf_text
    tpl_text = (REPO_ROOT / 'platform' / 'api' / 'config' / 'templates' / 'structure_prediction.yaml').read_text(encoding='utf-8')
    assert 'run_frustratometer' in tpl_text and 'frustratometer_settings' in tpl_text

    fixture_pdb = GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb'
    settings_b64 = base64.b64encode(canonical_json.canonical_json_bytes(CUSTOM_SETTINGS)).decode('ascii')
    meta_b64 = base64.b64encode(json.dumps({
        'candidate_id': 'cand_sp_1',
        'parent_job_id': 'job-sp-1',
    }).encode('utf-8')).decode('ascii')
    import run_frustratometer_parent_fanout as fanout_mod
    req_out = tmp_path / 'prepared_remote_request.json'
    prep_rc = fanout_mod.main([
        '--mode', 'prepare-remote',
        '--meta-base64', meta_b64,
        '--settings-base64', settings_b64,
        '--input', str(fixture_pdb),
        '--request-out', str(req_out),
    ])
    assert prep_rc == 0
    prepared_doc = json.loads(req_out.read_text(encoding='utf-8'))
    assert prepared_doc['contract'] == CONTRACT
    _assert_custom_settings(prepared_doc['settings'])
    assert prepared_doc['source']['source_job_id'] == 'job-sp-1'
    staged_dir = tmp_path / 'candidate_cand_sp_1'
    staged_dir.mkdir()
    shutil.copy2(fixture_pdb, staged_dir / 'gapped_multichain.pdb')
    (staged_dir / 'candidate_meta.json').write_text(
        json.dumps({'candidate_id': 'cand_sp_1', 'parent_job_id': 'job-sp-1'}),
        encoding='utf-8',
    )
    submitted_payloads: list[dict] = []
    monkeypatch.setattr(fanout_mod, '_submit_local_child', lambda payload, **kw: (submitted_payloads.append(payload), 'child-job-1')[1])
    import child_job_utils
    monkeypatch.setattr(child_job_utils, 'component_runtime_enabled', lambda: False)
    monkeypatch.setattr(
        child_job_utils,
        'fetch_children_status',
        lambda parent_id, stage, api_url='': {
            'children': [{'id': 'child-job-1', 'status': 'completed', 'output_dir': str(out_dir)}]
        },
    )
    receipt_out = tmp_path / 'frustratometer_parent_receipt.json'
    rc = fanout_mod.main([
        '--mode', 'local',
        '--parent-job-id', 'job-sp-1',
        '--parent-workflow-id', 'structure_prediction',
        '--parent-out-dir', str(out_dir),
        '--settings-base64', settings_b64,
        '--receipt-out', str(receipt_out),
        '--candidate-dirs', str(staged_dir),
    ])
    assert rc == 0
    assert len(submitted_payloads) == 1
    child_payload = submitted_payloads[0]
    assert child_payload['model_id'] == MODEL_ID
    assert child_payload['mode'] == 'analyze'
    assert child_payload['parent_job_id'] == 'job-sp-1'
    assert child_payload['child_stage'] == MODEL_ID
    _assert_custom_settings(child_payload['params'])
    parent_receipt = json.loads(receipt_out.read_text(encoding='utf-8'))
    assert parent_receipt['model_id'] == MODEL_ID
    assert parent_receipt['status'] == 'completed'
    assert parent_receipt['candidate_count'] == 1
    _assert_custom_settings(parent_receipt['settings'])


def test_c7_07_complex_prediction_optional_frustration(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    req = JobCreate(
        name='Complex Pred + Frustra',
        model_id='boltz2',
        mode='complex',
        params={
            'sequence': 'MKTAYIAKQRQISFVKSHFSRQLE',
            'complex_components': [
                {'type': 'protein', 'id': 'A', 'sequence': 'MKTAYIAKQRQISFVKSHFSRQLE'},
                {'type': 'protein', 'id': 'B', 'sequence': 'ERLGLIEVQAPILSRVGDGTQDNL'},
            ],
            'run_frustratometer': True,
            'frustratometer_settings': CUSTOM_SETTINGS,
        },
    )
    norm = normalize_job_request(req)
    out_dir = env['results'] / 'cp-out'
    out_dir.mkdir(parents=True)
    inv = compile_nextflow_invocation(norm.model_id, norm.mode, dict(norm.params), str(out_dir), job_id='job-cp-1')
    assert inv.entrypoint == 'workflows/complex_prediction.nf'
    assert _cli_flag_value(inv.command, '--run_frustratometer') == 'true'
    _assert_custom_settings(json.loads(_cli_flag_value(inv.command, '--frustratometer_settings')))
    assert _cli_flag_value(inv.command, '--pytorch_frustratometer_container_path').endswith('pytorch_frustratometer.sif')

    meta = inv.execution_plan.metadata
    assert 'SubmitAndWaitFrustratometerChildren' in {c.component_key for c in meta.static_components}
    dyn_frustra = [c for c in meta.dynamic_templates if c.component_key == 'pytorch_frustratometer']
    assert len(dyn_frustra) == 1
    assert json.loads(dyn_frustra[0].expansion_json)['child_model'] == MODEL_ID
    assert 'FrustratometerParentFanout' in (REPO_ROOT / 'workflows' / 'complex_prediction.nf').read_text(encoding='utf-8')


def test_c7_08_boltz_cp_optional_frustration_and_canonical_json_wiring(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    req = JobCreate(
        name='Boltz-CP + Frustra',
        model_id='boltz_cp_experimental',
        mode='design',
        params={
            'complex_components': [
                {'type': 'protein', 'id': 'A', 'sequence': 'MKTAYIAKQRQISFVKSHFSRQLE'},
            ],
            'gpu_ids': '0',
            'size_cp': 1,
            'run_frustratometer': True,
            'frustratometer_settings': CUSTOM_SETTINGS,
        },
    )
    norm = normalize_job_request(req)
    out_dir = env['results'] / 'bcp-out'
    out_dir.mkdir(parents=True)
    inv = compile_nextflow_invocation(norm.model_id, norm.mode, dict(norm.params), str(out_dir), job_id='job-bcp-1')
    assert inv.entrypoint == 'workflows/boltz_cp_experimental.nf'
    assert _cli_flag_value(inv.command, '--run_frustratometer') == 'true'
    _assert_custom_settings(json.loads(_cli_flag_value(inv.command, '--frustratometer_settings')))
    assert _cli_flag_value(inv.command, '--pytorch_frustratometer_container_path').endswith('pytorch_frustratometer.sif')

    meta = inv.execution_plan.metadata
    dyn_keys = {c.component_key for c in meta.dynamic_templates}
    assert 'pytorch_frustratometer' in dyn_keys
    assert any(k.startswith('SubmitAndWaitFrustratometerChildren') for k in ({c.component_key for c in meta.static_components} | dyn_keys))
    assert 'FrustratometerParentFanout' in (REPO_ROOT / 'workflows' / 'boltz_cp_experimental.nf').read_text(encoding='utf-8')

    for mod in (boltz_launch_authority, boltz_scientific_consumer, boltz_scientific_persistence):
        assert mod.canonical_json_bytes is canonical_json.canonical_json_bytes
        assert mod.canonical_json_bytes({'b': 1, 'a': 2}) == b'{"a":2,"b":1}'


@pytest.mark.asyncio
async def test_c7_09_protein_design_optional_frustration_and_metadata_projection(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    target_pdb = env['inputs'] / 'target.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', target_pdb)

    req = JobCreate(
        name='Protein Design + Frustra',
        model_id='antibody_denovo',
        mode='nanobody_binder',
        params={
            'target_pdb': str(target_pdb),
            'epitope_residues': 'A1',
            'num_designs': 1,
            'run_frustratometer': True,
            'frustratometer_settings': CUSTOM_SETTINGS,
        },
    )
    norm = normalize_job_request(req)
    out_dir = env['results'] / 'pd-out'
    out_dir.mkdir(parents=True)
    inv = compile_nextflow_invocation(norm.model_id, norm.mode, dict(norm.params), str(out_dir), job_id='job-pd-1')
    assert inv.entrypoint == 'workflows/protein_design.nf'
    assert _cli_flag_value(inv.command, '--run_frustratometer') == 'true'
    _assert_custom_settings(json.loads(_cli_flag_value(inv.command, '--frustratometer_settings')))
    assert _cli_flag_value(inv.command, '--pytorch_frustratometer_container_path').endswith('pytorch_frustratometer.sif')

    meta = inv.execution_plan.metadata
    assert 'SubmitAndWaitFrustratometerChildren' in {c.component_key for c in meta.static_components}
    dyn_frustra = [c for c in meta.dynamic_templates if c.component_key == 'pytorch_frustratometer']
    assert len(dyn_frustra) == 1
    assert json.loads(dyn_frustra[0].expansion_json)['child_model'] == MODEL_ID

    pd_nf = (REPO_ROOT / 'workflows' / 'protein_design.nf').read_text(encoding='utf-8')
    assert 'FrustratometerParentFanout' in pd_nf
    assert 'bms.frustratometer.parent-candidate.v1' in pd_nf

    import project_protein_design_metadata as ppdm
    assert ppdm.deterministic_candidate_id is canonical_json.deterministic_candidate_id
    cid1 = ppdm.deterministic_candidate_id(
        parent_job_id='job-pd-1',
        parent_workflow_id='protein_design',
        producer_stage='boltzgen',
        producer_candidate_key='cand_1',
    )
    cid2 = canonical_json.deterministic_candidate_id(
        parent_job_id='job-pd-1',
        parent_workflow_id='protein_design',
        producer_stage='boltzgen',
        producer_candidate_key='cand_1',
    )
    assert cid1 == cid2 and len(cid1) == 36

    raw_bytes = target_pdb.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    identity = {'artifact_id': 'art-1', 'artifact_sha256': sha, 'target_state': 'open'}
    async def _fake_resolve(_session, _job_id, _art_id):
        return target_pdb, identity
    monkeypatch.setattr(binder_native_sel, 'resolve_native_source', _fake_resolve)
    path_out, ident_out, bytes_out = await bc2_consumer.native_document_snapshot(None, 'job-bc2', 'art-1', target_state='open')
    assert path_out == target_pdb and ident_out == identity and bytes_out == raw_bytes
    assert 'services.frustratometer.jobs' in inspect.getsource(bc2_consumer.native_document_snapshot)


def test_c7_10a_antibody_denovo_workflow_contract_and_iteration_builder(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    sel_dir = env['inputs'] / 'selected_ab'
    sel_dir.mkdir(parents=True)
    ab_pdb = sel_dir / 'ab_cand_1.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', ab_pdb)

    ab_req = JobCreate(
        name='Antibody Denovo + Frustra',
        model_id='antibody_denovo',
        mode='antibody_refinement_pipeline',
        params={
            'target_pdb': str(ab_pdb),
            'epitope_residues': 'A1',
            'skip_rfantibody': True,
            'fampnn_collected_pdbs': str(sel_dir),
            'seq_design_fampnn': False,
            'seq_design_antifold': False,
            'seq_design_proteinmpnn': False,
            'run_structure_validation': False,
            'run_immunogenicity_scoring': False,
            'run_frustratometer': True,
            'frustratometer_settings': CUSTOM_SETTINGS,
        },
    )
    ab_norm = normalize_job_request(ab_req)
    ab_out = env['results'] / 'ab-out'
    ab_out.mkdir(parents=True)
    ab_inv = compile_nextflow_invocation(ab_norm.model_id, ab_norm.mode, dict(ab_norm.params), str(ab_out), job_id='job-ab-1')
    assert ab_inv.entrypoint == 'workflows/antibody_denovo.nf'
    assert _cli_flag_value(ab_inv.command, '--run_frustratometer') == 'true'
    _assert_custom_settings(json.loads(_cli_flag_value(ab_inv.command, '--frustratometer_settings')))
    assert _cli_flag_value(ab_inv.command, '--pytorch_frustratometer_container_path').endswith('pytorch_frustratometer.sif')
    assert 'SubmitAndWaitFrustratometerChildren' in {c.component_key for c in ab_inv.execution_plan.metadata.dynamic_templates}
    ab_nf = (REPO_ROOT / 'workflows' / 'antibody_denovo.nf').read_text(encoding='utf-8')
    assert 'FrustratometerParentFanout' in ab_nf and 'CheckFrustraYield' in ab_nf

    assert infer_antibody_artifact_class_from_stage(MODEL_ID, 'screening') == SEQUENCE_DESIGNED_COMPLEX
    assert binder_cont_svc._derive_iteration_stage_metadata(MODEL_ID, {}) == (MODEL_ID, 'screening')
    root_stub = SimpleNamespace(
        id='ab-root',
        name='AB Root',
        mode='antibody_denovo_pipeline',
        params={'target_pdb': str(ab_pdb), 'epitope_residues': 'A1'},
        pinned_gpu=None,
        execution_target_id=None,
    )
    iter_frustra = binder_cont_svc._build_antibody_iteration_job(
        root_stub, root_stub, MODEL_ID, sel_dir, ['d-1'], None, {'frustratometer_settings': CUSTOM_SETTINGS}
    )
    assert iter_frustra.params['run_frustratometer'] is True
    _assert_custom_settings(iter_frustra.params['frustratometer_settings'])
    iter_val = binder_cont_svc._build_antibody_iteration_job(
        root_stub, root_stub, 'validate_boltz2', sel_dir, ['d-1'], None, {}
    )
    assert iter_val.params['run_frustratometer'] is False

    ab_bytes = ab_pdb.read_bytes()
    ab_sha = hashlib.sha256(ab_bytes).hexdigest()
    native_ident = {
        'artifact_id': 'nat-art-1',
        'artifact_sha256': ab_sha,
        'owner_job_id': 'ab-root-db',
        'lineage_root_job_id': 'ab-root-db',
    }
    verified_native = binder_native_sel.frustra_native_selections([(ab_pdb, native_ident)])
    assert len(verified_native) == 1 and verified_native[0][0] == ab_pdb
    with pytest.raises(ValueError, match='Selected native bytes changed'):
        binder_native_sel.frustra_native_selections([(ab_pdb, {**native_ident, 'artifact_sha256': '0' * 64})])


@pytest.mark.asyncio
async def test_c7_10b_selected_binder_native_only_continuation(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    ab_pdb = env['inputs'] / 'native_cand.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', ab_pdb)
    ab_sha = hashlib.sha256(ab_pdb.read_bytes()).hexdigest()
    root_id = 'ab-root-native'
    native_ident = {
        'artifact_id': 'nat-art-1',
        'artifact_sha256': ab_sha,
        'owner_job_id': root_id,
        'lineage_root_job_id': root_id,
    }

    db_path = tmp_path / 'binder_cont_native.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        root_out = env['results'] / root_id
        root_out.mkdir(parents=True)
        async with SessionLocal() as session:
            session.add(Job(
                id=root_id,
                name='Binder Root',
                model_id='antibody_denovo',
                mode='antibody_denovo_pipeline',
                status='completed',
                params={},
                output_dir=str(root_out),
            ))
            await session.commit()

        captured: list[JobCreate] = []
        monkeypatch.setattr('services.job_submission.submit_job', _make_fake_submit(captured))

        async def _fake_resolve_natives(_session, _root, sources):
            return [(ab_pdb, native_ident)] if sources else []
        monkeypatch.setattr(binder_native_sel, 'resolve_native_sources', _fake_resolve_natives)

        async def _dep_session():
            async with SessionLocal() as s:
                yield s

        app = FastAPI()
        app.include_router(binder_cont_router.router)
        app.dependency_overrides[get_session] = _dep_session
        app.dependency_overrides[get_experiment_session] = lambda: None

        client = TestClient(app)
        resp = client.post(
            '/selected',
            json={
                'source_job_id': root_id,
                'native_sources': [{'job_id': root_id, 'artifact_id': 'nat-art-1'}],
                'operation': MODEL_ID,
                'frustratometer_settings': CUSTOM_SETTINGS,
            },
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body['operation'] == MODEL_ID
        assert body['selected_native_count'] == 1
        assert len(captured) == 1
        jc = captured[0]
        assert jc.model_id == MODEL_ID and jc.mode == 'analyze'
        assert jc.params['source_kind'] == 'binder_selected_native'
        assert jc.params['lineage_root_job_id'] == root_id
        assert jc.params['source_metadata']['candidate_id'] == 'nat-art-1'
        _assert_custom_settings(jc.params)

        bad_resp = client.post(
            '/selected',
            json={
                'source_job_id': root_id,
                'native_sources': [{'job_id': root_id, 'artifact_id': 'nat-art-1'}],
                'operation': 'fampnn',
                'frustratometer_settings': CUSTOM_SETTINGS,
            },
        )
        assert bad_resp.status_code == 422
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c7_10c_selected_binder_design_continuation(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    db_path = tmp_path / 'binder_cont_design.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        root_id = 'ab-root-design'
        design_id = str(uuid.uuid4())
        root_out = env['results'] / root_id
        root_out.mkdir(parents=True)
        design_pdb = root_out / 'selected_design.pdb'
        shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', design_pdb)
        async with SessionLocal() as session:
            session.add(Job(
                id=root_id,
                name='Binder Root',
                model_id='antibody_denovo',
                mode='antibody_denovo_pipeline',
                status='completed',
                params={},
                output_dir=str(root_out),
            ))
            await session.flush()
            await session.execute(Design.__table__.insert().values(
                id=design_id,
                job_id=root_id,
                name='selected_design',
                pdb_path=str(design_pdb),
            ))
            await session.commit()

        captured: list[JobCreate] = []
        monkeypatch.setattr('services.job_submission.submit_job', _make_fake_submit(captured))

        async def _dep_session():
            async with SessionLocal() as s:
                yield s

        app = FastAPI()
        app.include_router(binder_cont_router.router)
        app.dependency_overrides[get_session] = _dep_session
        app.dependency_overrides[get_experiment_session] = lambda: None

        client = TestClient(app)
        resp = client.post(
            '/selected',
            json={
                'source_job_id': root_id,
                'design_ids': [design_id],
                'operation': MODEL_ID,
                'frustratometer_settings': CUSTOM_SETTINGS,
            },
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body['operation'] == MODEL_ID and body['selected_design_count'] == 1
        assert len(captured) == 1
        jc = captured[0]
        assert jc.model_id == MODEL_ID and jc.mode == 'analyze'
        assert jc.params['source_kind'] == 'binder_selected'
        assert jc.params['source_design_id'] == design_id
        assert jc.params['lineage_root_job_id'] == root_id
        _assert_custom_settings(jc.params)
    finally:
        await engine.dispose()


def test_c7_10d_mutagenesis_request_forwarding_and_compilation(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    mut_variants = [
        {'name': 'WT', 'sequence': 'MKTAYIAKQRQISFVKSHFSRQLE'},
        {'name': 'K6A', 'sequence': 'MKTAYIAAQRQISFVKSHFSRQLE', 'mutation': 'K6A'},
    ]
    mut_req = normalize_job_request(JobCreate(
        name='Mutagenesis + Frustra',
        model_id='boltz2',
        mode='predict',
        params={
            'mutagenesis_variants': mut_variants,
            'pred_method': 'boltz',
            'run_frustratometer': True,
            'frustratometer_settings': CUSTOM_SETTINGS,
        },
    ))
    assert mut_req.params['run_frustratometer'] is True
    _assert_custom_settings(mut_req.params['frustratometer_settings'])
    base_params = dict(mut_req.params)
    variants = base_params.pop('mutagenesis_variants')
    for idx, var in enumerate(variants):
        vparams = binder_cont_svc._mutagenesis_variant_job_params(base_params, var, idx)
        assert vparams['run_frustratometer'] is True
        _assert_custom_settings(vparams['frustratometer_settings'])
        vout = env['results'] / f'mut-var-{idx}'
        vout.mkdir(parents=True)
        vinv = compile_nextflow_invocation('boltz2', 'predict', vparams, str(vout), job_id=f'job-mut-{idx}')
        assert vinv.entrypoint == 'workflows/structure_prediction.nf'
        assert _cli_flag_value(vinv.command, '--run_frustratometer') == 'true'
        _assert_custom_settings(json.loads(_cli_flag_value(vinv.command, '--frustratometer_settings')))

    mm_src = inspect.getsource(jobs_router._build_manual_mutagenesis_iteration_job)
    assert '"run_frustratometer": False' in mm_src
    assert 'run_frustrampnn' not in mm_src
