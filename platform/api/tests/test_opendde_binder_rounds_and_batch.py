"""End-to-end tests for Lane 2 (R8, R9, R10, R13, R14):
OpenDDE v2-CO binder-round interoperability, native selection, opt-in epitope-guided
OpenDDE v2 validation across rounds, and batch validation (antibody_denovo.yaml,
modules/antibody_batch.nf, scripts/prep_opendde_batch.py).
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
import yaml
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, Job, JobArtifact
from schemas import BinderRoundRequest, SelectedRoundRequest
from services import binder_diagnostic_selection as diag
from services import binder_native_selection as native_sel
from services import binder_round as initial_round
from services import binder_round_inputs as round_inputs
from services import binder_selected_round as selected_round
from services.rfd4_proteina_results import PUBLICATIONS

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_pdb(chains: list[tuple[str, str]]) -> str:
    aa3 = {
        'A': 'ALA', 'C': 'CYS', 'D': 'ASP', 'E': 'GLU', 'F': 'PHE',
        'G': 'GLY', 'H': 'HIS', 'I': 'ILE', 'K': 'LYS', 'L': 'LEU',
        'M': 'MET', 'N': 'ASN', 'P': 'PRO', 'Q': 'GLN', 'R': 'ARG',
        'S': 'SER', 'T': 'THR', 'V': 'VAL', 'W': 'TRP', 'Y': 'TYR',
    }
    lines: list[str] = []
    atom_idx = 1
    for chain_idx, (chain_id, seq) in enumerate(chains):
        for res_idx, aa in enumerate(seq, start=1):
            res3 = aa3.get(aa, 'ALA')
            x = float(chain_idx * 20 + res_idx * 3.8)
            lines.append(
                f'ATOM  {atom_idx:5d}  CA  {res3:>3s} {chain_id:1s}{res_idx:4d}    '
                f'{x:8.3f}{0.0:8.3f}{0.0:8.3f}  1.00 50.00           C  '
            )
            atom_idx += 1
        lines.append(f'TER   {atom_idx:5d}      {aa3.get(seq[-1], "ALA"):>3s} {chain_id:1s}{len(seq):4d}')
        atom_idx += 1
    lines.append('END')
    return '\n'.join(lines) + '\n'


@pytest_asyncio.fixture
async def mem_session():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with SessionLocal() as session:
        yield session
    await engine.dispose()


# ---------------------------------------------------------------------------
# R8: OpenDDE v2-CO declared target extraction
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_r8_declared_targets_opendde_design_backbone_structure_and_inline(mem_session, tmp_path):
    target_pdb = tmp_path / 'antigen.pdb'
    target_pdb.write_text(_make_pdb([('T', 'ACDEFGHIKL'), ('U', 'MNPQRSTVWY')]), encoding='utf-8')

    job = Job(
        id='co-struct-1',
        name='co-struct-1',
        model_id='opendde',
        mode='design_backbone',
        status='completed',
        params={
            'opendde_target_structure_path': str(target_pdb),
            'opendde_target_chains': 'T',
            'opendde_target_ligand_ccd': 'ATP',
            'opendde_target_ion': 'MG',
        },
    )
    mem_session.add(job)
    await mem_session.commit()

    targets = await diag.declared_targets(job, mem_session)
    assert len(targets) == 1
    entry = targets[0]
    assert entry['owner_job_id'] == 'co-struct-1'
    assert entry['target_path'] == str(target_pdb)
    assert entry['sha256']
    comps = entry['components']
    assert [c['type'] for c in comps] == ['protein', 'ligand', 'ion']
    assert comps[0]['sequence'] == 'ACDEFGHIKL'
    assert comps[1]['ccd'] == 'CCD_ATP'
    assert comps[2]['ion'] == 'MG'


@pytest.mark.asyncio
async def test_r8_declared_targets_nested_pcad_settings_and_complex_components_skips_masked(mem_session):
    nested = {
        'complex_components': [
            {'id': 'B', 'type': 'protein', 'sequence': 'XXXXXXXXXX', 'is_designed': True},
            {'id': 'A', 'type': 'protein', 'sequence': 'MKTAYIAKQRQISFVK'},
            {'id': 'D', 'type': 'dna', 'sequence': 'ACGTACGT'},
            {'id': 'L', 'type': 'ligand', 'smiles': 'CCO'},
        ],
    }
    job = Job(
        id='co-pcad-1',
        name='co-pcad-1',
        model_id='protein_modification_experimental',
        mode='de_novo_design',
        status='completed',
        params={
            'generator': 'opendde_co',
            'pcad_opendde_co_settings_json': json.dumps(nested),
        },
    )
    mem_session.add(job)
    await mem_session.commit()

    targets = await diag.declared_targets(job, mem_session)
    assert len(targets) == 1
    comps = targets[0]['components']
    assert [(c['id'], c['type']) for c in comps] == [('A', 'protein'), ('D', 'dna'), ('L', 'ligand')]
    assert comps[0]['sequence'] == 'MKTAYIAKQRQISFVK'


@pytest.mark.asyncio
async def test_r8_declared_targets_nested_target_pdb_fallback(mem_session, tmp_path):
    target_pdb = tmp_path / 'nested_target.pdb'
    target_pdb.write_text(_make_pdb([('A', 'ACDEFGHIK')]), encoding='utf-8')
    job = Job(
        id='co-nested-pdb',
        name='co-nested-pdb',
        model_id='opendde',
        mode='design_backbone',
        status='completed',
        params={
            'pcad_opendde_co_settings_json': json.dumps({
                'target_pdb': str(target_pdb),
                'target_chains': 'A',
            }),
        },
    )
    mem_session.add(job)
    await mem_session.commit()

    targets = await diag.declared_targets(job, mem_session)
    assert len(targets) == 1
    assert targets[0]['target_path'] == str(target_pdb)
    assert targets[0]['components'][0]['sequence'] == 'ACDEFGHIK'


# ---------------------------------------------------------------------------
# R9 + R10: requires_design, initial-round native plan, and native selection
# ---------------------------------------------------------------------------

def test_r9_requires_design_for_opendde_co_owners():
    design = SimpleNamespace(artifact_class=None, provenance={})
    direct = SimpleNamespace(model_id='opendde', mode='design_backbone', params={}, provenance={})
    pcad = SimpleNamespace(
        model_id='protein_modification_experimental',
        mode='de_novo_design',
        params={'generator': 'opendde_co'},
        provenance={},
    )
    pub_owner = SimpleNamespace(
        model_id='opendde',
        mode='design_backbone',
        params={},
        provenance={'native_generation_publication': {'contract': PUBLICATIONS['opendde_co'][2]}},
    )
    assert round_inputs.requires_design(direct, design) is True
    assert round_inputs.requires_design(pcad, design) is True
    assert round_inputs.requires_design(pub_owner, design) is True


def test_r9_binder_round_to_selected_plan_includes_design_and_prediction_for_opendde_co():
    root = SimpleNamespace(id='co-root', model_id='opendde', mode='design_backbone', params={}, provenance={})
    req = BinderRoundRequest.model_validate({
        'schema_version': 2,
        'sequence_design': [{'model_id': 'proteinmpnn', 'params': {'num_seq_per_target': 2}}],
        'prediction': [{'model_id': 'opendde', 'params': {'opendde_n_sample': 1}}],
        'binder_chains': ['A'],
        'target_chains': ['T'],
    })
    plan = initial_round._binder_round_to_selected_plan(root, req)
    assert [s.kind for s in plan.stages] == ['sequence_design', 'prediction']
    assert plan.stages[0].models[0].model_id == 'proteinmpnn'
    assert plan.stages[0].models[0].params['design_chain'] == 'A'
    assert plan.stages[1].models[0].model_id == 'opendde'
    assert plan.stages[1].models[0].mode == 'complex'


@pytest.mark.asyncio
async def test_r10_resolve_native_source_for_opendde_co_publication(mem_session, tmp_path, monkeypatch):
    import hashlib
    from services import binder_publication_roots

    prefix, _manifest, contract = PUBLICATIONS['opendde_co']
    outputs_dir = tmp_path / 'outputs'
    out_dir = outputs_dir / 'co-pub-job'
    cif_path = out_dir / prefix / 'designs' / 'sample_000.cif'
    cif_path.parent.mkdir(parents=True, exist_ok=True)
    payload = b'data_sample_000\n#\n'
    cif_path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(binder_publication_roots, 'publication_root', lambda _owner, *_a, **_kw: out_dir)

    owner = Job(
        id='co-pub-job',
        name='co-pub-job',
        model_id='protein_modification_experimental',
        mode='de_novo_design',
        status='completed',
        output_dir=str(out_dir),
        params={'generator': 'opendde_co'},
        provenance={'native_generation_publication': {'contract': contract, 'root_dir': prefix}},
    )
    art = JobArtifact(
        id='art-co-0',
        owner_job_id='co-pub-job',
        attempt=0,
        logical_path=f'{prefix}/designs/sample_000.cif',
        storage_path=str(cif_path),
        sha256=digest,
        bytes=len(payload),
        media_type='chemical/x-mmcif',
        provenance={'native_document': {'sha256': digest, 'native_output_id': 'sample_000'}},
    )
    mem_session.add_all([owner, art])
    await mem_session.commit()

    resolved_path, meta = await native_sel.resolve_native_source(mem_session, 'co-pub-job', 'art-co-0')
    assert resolved_path == cif_path
    assert meta['artifact_id'] == 'art-co-0'
    assert meta['owner_job_id'] == 'co-pub-job'
    assert meta['producer_model_id'] == 'opendde_co'


# ---------------------------------------------------------------------------
# R13: Blind default + opt-in epitope-guided OpenDDE v2 round conditioning
# ---------------------------------------------------------------------------

def _sample_complex_and_mapping():
    components = [
        {'id': 'binder_0', 'type': 'protein', 'sequence': 'ACDEFGHIKLMNPQRSTVWY', 'count': 1, 'copy_ids': ['H']},
        {'id': 'target_0', 'type': 'protein', 'sequence': 'MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQ', 'count': 1, 'copy_ids': ['T']},
    ]
    mapping = [
        {'id': 'binder_0', 'role': 'binder', 'source_chain': 'H', 'entity_index': 1, 'copy_ids': ['H']},
        {'id': 'target_0', 'role': 'target', 'source_chain': 'T', 'entity_index': 2, 'copy_ids': ['T']},
    ]
    return components, mapping


def test_r13_opendde_round_conditioning_blind_default_and_opt_in_remapping():
    components, mapping = _sample_complex_and_mapping()

    # 1. Blind by default (stale template flag forced false)
    blind_params, cond = round_inputs.prepare_opendde_round_conditioning(
        {'opendde_n_sample': 2, 'opendde_use_template': True}, components, mapping
    )
    assert cond == 'blind'
    assert 'distance_constraint' not in blind_params
    assert 'constraint' not in blind_params
    assert blind_params['opendde_use_template'] is False

    # 2. Opt-in distance_constraint with role & chain remapping
    dist_params, cond2 = round_inputs.prepare_opendde_round_conditioning(
        {
            'distance_constraint': {
                'site': [{
                    'source': [{'role': 'binder'}],
                    'site': [{'chain': 'T', 'positions': [5, 8]}],
                    'max_distance': 10.0,
                }],
            },
        },
        components,
        mapping,
    )
    assert cond2 == 'epitope_guided'
    site_entry = dist_params['distance_constraint']['site'][0]
    assert site_entry['source'] == [{'entity': 1}]
    assert site_entry['site'] == [{'entity': 2, 'positions': [5, 8]}]
    assert site_entry['max_distance'] == 10.0

    # 3. Opt-in TFG epitope with copy_index -> copy and auto movable_chains
    tfg_params, cond3 = round_inputs.prepare_opendde_round_conditioning(
        {
            'opendde_use_tfg_guidance': True,
            'opendde_tfg_rigid': ['step_size=0.1'],
            'constraint': {
                'epitope': {
                    'residues': [{'role': 'target', 'copy_index': 1, 'position': 5}],
                    'paratope': 'cdr',
                    'min_fraction': 0.3,
                },
            },
        },
        components,
        mapping,
    )
    assert cond3 == 'epitope_guided'
    assert tfg_params['constraint']['movable_chains'] == ['H']
    assert tfg_params['constraint']['epitope']['residues'] == [{'entity': 2, 'copy': 1, 'position': 5}]


def test_r13_opendde_round_conditioning_rejects_invalid_inputs_loudly():
    components, mapping = _sample_complex_and_mapping()

    # > 32 A distance fails
    with pytest.raises(ValueError):
        round_inputs.prepare_opendde_round_conditioning(
            {'distance_constraint': {'site': [{'source': [{'role': 'binder'}], 'site': [{'role': 'target', 'positions': [5]}], 'max_distance': 40.0}]}},
            components,
            mapping,
        )

    # TFG guidance without constraint fails
    with pytest.raises(ValueError, match='constraint'):
        round_inputs.prepare_opendde_round_conditioning(
            {'opendde_use_tfg_guidance': True},
            components,
            mapping,
        )

    # Epitope constraint with TFG off fails
    with pytest.raises(ValueError, match='opendde_use_tfg_guidance'):
        round_inputs.validate_opendde_round_conditioning_shape(
            {'opendde_use_tfg_guidance': False, 'constraint': {'epitope': {'residues': [{'entity': 2, 'copy': 1, 'position': 5}]}}},
        )

    # Unknown chain fails
    with pytest.raises(ValueError, match='unknown chain'):
        round_inputs.prepare_opendde_round_conditioning(
            {'distance_constraint': {'site': [{'source': [{'role': 'binder'}], 'site': [{'chain': 'Z', 'positions': [5]}], 'max_distance': 8.0}]}},
            components,
            mapping,
        )

    # Bad tfg_rigid token fails
    with pytest.raises(ValueError, match='KEY=VALUE'):
        round_inputs.validate_opendde_round_conditioning_shape({'opendde_tfg_rigid': ['not_kv']})


def test_r13_selected_round_prediction_request_tags_provenance_and_keeps_other_models_blind():
    root = SimpleNamespace(id='root-1', params={})
    row = {
        'owner_job_id': 'owner-1',
        'ref': {'kind': 'design', 'job_id': 'owner-1', 'design_id': 'd1'},
        'sequence': 'ACDEFGHIKLMNPQRSTVWY',
        'binder_chains': ['H'],
        'unresolved_chemistry': [],
    }
    target = {
        'owner_job_id': 'root-1',
        'name': 'antigen',
        'components': [{'id': 'T', 'type': 'protein', 'sequence': 'MKTAYIAKQRQISFVKSHFSR'}],
    }

    # Blind OpenDDE
    child_blind, meta_blind = selected_round.prediction_request(root, row, target, 'opendde', {}, None)
    assert meta_blind['validation_conditioning'] == 'blind'
    assert 'distance_constraint' not in child_blind.params

    # Guided OpenDDE
    child_guided, meta_guided = selected_round.prediction_request(
        root,
        row,
        target,
        'opendde',
        {
            'distance_constraint': {
                'site': [{'source': [{'role': 'binder'}], 'site': [{'chain': 'T', 'positions': [4, 7]}], 'max_distance': 9.5}],
            },
        },
        None,
    )
    assert meta_guided['validation_conditioning'] == 'epitope_guided'
    assert child_guided.params['distance_constraint']['site'][0]['site'][0]['entity'] == 2

    # Protenix stays blind even if constraint keys were passed
    child_px, meta_px = selected_round.prediction_request(
        root,
        row,
        target,
        'protenix',
        {'constraint': {'movable_chains': ['H']}, 'distance_constraint': {'site': []}},
        None,
    )
    assert meta_px['validation_conditioning'] == 'blind'
    assert 'constraint' not in child_px.params
    assert 'distance_constraint' not in child_px.params


# ---------------------------------------------------------------------------
# R14: Batch validation YAML, Nextflow module, and prep_opendde_batch.py
# ---------------------------------------------------------------------------

def test_r14_antibody_denovo_yaml_and_batch_nf_wire_opendde_constraints_and_layernorm():
    yaml_data = yaml.safe_load((REPO_ROOT / 'platform/api/config/models/antibody_denovo.yaml').read_text(encoding='utf-8'))
    param_names = set()
    for p in (yaml_data.get('params') or yaml_data.get('parameters') or []):
        if isinstance(p, dict) and p.get('name'):
            param_names.add(p['name'])

    expected = {
        'opendde_layernorm_type',
        'opendde_enable_epitope_constraint',
        'opendde_epitope_max_distance',
        'opendde_distance_constraint',
        'distance_constraint',
        'opendde_use_tfg_guidance',
        'opendde_tfg_constraint',
        'constraint',
        'opendde_tfg_rigid',
    }
    assert expected <= param_names

    nf_text = (REPO_ROOT / 'modules/antibody_batch.nf').read_text(encoding='utf-8')
    assert '--layernorm-type' in nf_text
    assert '--distance-constraint-json' in nf_text
    assert '--distance-constraint-file' in nf_text
    assert '--tfg-constraint-json' in nf_text
    assert '--tfg-constraint-file' in nf_text
    assert '--use-tfg-guidance' in nf_text


def test_r14_prep_opendde_batch_blind_distance_tfg_and_fail_loud(tmp_path):
    import prep_opendde_batch as prep

    # Binder-only PDB (chain A) + external target PDB (colliding chain A -> aliased to B!)
    design_pdb = tmp_path / 'cand_01.pdb'
    target_pdb = tmp_path / 'target.pdb'
    design_pdb.write_text(_make_pdb([('A', 'ACDEFGHIKLMNPQ')]), encoding='utf-8')
    target_pdb.write_text(_make_pdb([('A', 'MKTAYIAKQRQISFVKSHFSRQLE')]), encoding='utf-8')

    # 1. Blind default
    blind_json = tmp_path / 'blind.json'
    blind_roles = tmp_path / 'blind_roles.json'
    rc = prep.main([
        '--pdb_files', str(design_pdb),
        '--out_json', str(blind_json),
        '--chain_roles_json', str(blind_roles),
        '--target_pdb', str(target_pdb),
        '--external-target-as-target',
    ])
    assert rc == 0
    entries = json.loads(blind_json.read_text(encoding='utf-8'))
    roles = json.loads(blind_roles.read_text(encoding='utf-8'))
    assert len(entries) == 1
    assert 'distance_constraint' not in entries[0]
    assert 'constraint' not in entries[0]
    assert roles['validation_conditioning'] == 'blind'

    # 2. Opt-in distance_constraint with role/target-alias remapping
    dist_file = tmp_path / 'dist.json'
    dist_file.write_text(json.dumps({
        'site': [{
            'source': [{'role': 'binder'}],
            'site': [{'role': 'target', 'positions': [3, 7]}],
            'max_distance': 12.0,
        }],
    }), encoding='utf-8')
    guided_dist_json = tmp_path / 'guided_dist.json'
    guided_dist_roles = tmp_path / 'guided_dist_roles.json'
    rc = prep.main([
        '--pdb_files', str(design_pdb),
        '--out_json', str(guided_dist_json),
        '--chain_roles_json', str(guided_dist_roles),
        '--target_pdb', str(target_pdb),
        '--external-target-as-target',
        '--distance-constraint-file', str(dist_file),
    ])
    assert rc == 0
    g_entries = json.loads(guided_dist_json.read_text(encoding='utf-8'))
    g_roles = json.loads(guided_dist_roles.read_text(encoding='utf-8'))
    assert g_roles['validation_conditioning'] == 'epitope_guided'
    assert g_entries[0]['distance_constraint']['site'][0]['source'] == [{'entity': 1}]
    assert g_entries[0]['distance_constraint']['site'][0]['site'] == [{'entity': 2, 'positions': [3, 7]}]

    # 3. Opt-in TFG epitope constraint with copy_index -> copy and auto movable_chains
    tfg_json_str = json.dumps({
        'epitope': {
            'residues': [{'role': 'target', 'copy_index': 1, 'position': 5}],
            'paratope': 'cdr',
            'min_fraction': 0.3,
        },
    })
    guided_tfg_json = tmp_path / 'guided_tfg.json'
    guided_tfg_roles = tmp_path / 'guided_tfg_roles.json'
    rc = prep.main([
        '--pdb_files', str(design_pdb),
        '--out_json', str(guided_tfg_json),
        '--chain_roles_json', str(guided_tfg_roles),
        '--target_pdb', str(target_pdb),
        '--external-target-as-target',
        '--tfg-constraint-json', tfg_json_str,
        '--use-tfg-guidance', 'true',
    ])
    assert rc == 0
    tfg_entries = json.loads(guided_tfg_json.read_text(encoding='utf-8'))
    tfg_roles = json.loads(guided_tfg_roles.read_text(encoding='utf-8'))
    assert tfg_roles['validation_conditioning'] == 'epitope_guided'
    assert tfg_entries[0]['constraint']['movable_chains'] == ['A']
    assert tfg_entries[0]['constraint']['epitope']['residues'] == [{'entity': 2, 'copy': 1, 'position': 5}]

    # 4. Fail loud when --use-tfg-guidance true without constraint
    with pytest.raises(ValueError, match='constraint'):
        prep.main([
            '--pdb_files', str(design_pdb),
            '--out_json', str(tmp_path / 'bad1.json'),
            '--target_pdb', str(target_pdb),
            '--external-target-as-target',
            '--use-tfg-guidance', 'true',
        ])

    # 5. Fail loud when distance_constraint > 32 A
    with pytest.raises(ValueError):
        prep.main([
            '--pdb_files', str(design_pdb),
            '--out_json', str(tmp_path / 'bad2.json'),
            '--target_pdb', str(target_pdb),
            '--external-target-as-target',
            '--distance-constraint-json', json.dumps({
                'site': [{'source': [{'role': 'binder'}], 'site': [{'role': 'target', 'positions': [3]}], 'max_distance': 45.0}],
            }),
        ])


# ---------------------------------------------------------------------------
# Cross-lane integration tests: antibody_denovo + OpenDDE opt-in constraints
# and Manual Mutagenesis opendde/esmfold2 backend parity
# ---------------------------------------------------------------------------

def test_cross_lane_antibody_denovo_nextflow_compiles_opendde_constraints_without_complex_components(tmp_path, monkeypatch):
    from services import nextflow

    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    target_pdb = tmp_path / 'antigen.pdb'
    target_pdb.write_text(_make_pdb([('T', 'MKTAYIAKQRQISFVKSHFSRQLE')]), encoding='utf-8')
    out_dir = tmp_path / 'ab_out'
    out_dir.mkdir(parents=True, exist_ok=True)

    dist_payload = {
        'site': [{'source': [{'role': 'binder'}], 'site': [{'chain': 'T', 'positions': [4, 7]}], 'max_distance': 10.0}],
    }
    tfg_payload = {
        'epitope': {
            'residues': [{'role': 'target', 'copy_index': 1, 'position': 5}],
            'paratope': 'cdr',
            'min_fraction': 0.3,
        },
    }
    inv = nextflow.compile_nextflow_invocation(
        'antibody_denovo',
        'antibody_denovo_pipeline',
        {
            'target_pdb': str(target_pdb),
            'antigen_chains': 'T',
            'validation_predictor': 'opendde',
            'opendde_checkpoint': 'opendde_v2',
            'opendde_layernorm_type': 'fast_layernorm',
            'opendde_distance_constraint': dist_payload,
            'distance_constraint': dist_payload,
            'opendde_use_tfg_guidance': True,
            'opendde_tfg_constraint': tfg_payload,
            'constraint': tfg_payload,
            'opendde_tfg_rigid': ['step_size=0.1'],
        },
        str(out_dir),
    )
    assert inv.native_parameters['opendde_layernorm_type'] == 'fast_layernorm'
    assert inv.native_parameters['opendde_distance_constraint_file'].endswith('opendde_distance_constraint.json')
    assert inv.native_parameters['opendde_tfg_constraint_file'].endswith('opendde_tfg_constraint.json')
    assert inv.native_parameters['opendde_use_tfg_guidance'] is True
    assert 'opendde_distance_constraint' not in inv.native_parameters
    assert 'opendde_tfg_constraint' not in inv.native_parameters
    gen_paths = [
        str(getattr(item, 'relative_path', getattr(item, 'path', item)))
        for item in (inv.generated_inputs.items() if isinstance(inv.generated_inputs, dict) else (inv.generated_inputs or ()))
    ]
    assert (out_dir / 'opendde_distance_constraint.json').is_file() or any(
        p.endswith('opendde_distance_constraint.json') for p in gen_paths
    )
    assert (out_dir / 'opendde_tfg_constraint.json').is_file() or any(
        p.endswith('opendde_tfg_constraint.json') for p in gen_paths
    )

    # Fail loud on conflicting alias or missing TFG constraint
    with pytest.raises(ValueError, match='Conflicting'):
        nextflow.compile_nextflow_invocation(
            'antibody_denovo',
            'antibody_denovo_pipeline',
            {
                'target_pdb': str(target_pdb),
                'validation_predictor': 'opendde',
                'opendde_distance_constraint': dist_payload,
                'distance_constraint': {'site': [{'source': [{'role': 'binder'}], 'site': [{'chain': 'T', 'positions': [1]}], 'max_distance': 6.0}]},
            },
            str(out_dir),
        )
    with pytest.raises(ValueError, match='constraint'):
        nextflow.compile_nextflow_invocation(
            'antibody_denovo',
            'antibody_denovo_pipeline',
            {
                'target_pdb': str(target_pdb),
                'validation_predictor': 'opendde',
                'opendde_use_tfg_guidance': True,
            },
            str(out_dir),
        )


def test_cross_lane_manual_mutagenesis_supports_opendde_and_esmfold2(tmp_path, monkeypatch):
    from database import Design
    from routers.jobs import ManualMutagenesisConfig, _build_manual_mutagenesis_iteration_job

    pdb = tmp_path / 'd1.pdb'
    pdb.write_text(_make_pdb([('H', 'ACDEFGHIKL'), ('T', 'MNPQRSTVWY')]), encoding='utf-8')
    src_job = Job(
        id='src-ab-1',
        name='ab_parent',
        model_id='antibody_denovo',
        mode='antibody_denovo_pipeline',
        status='completed',
        params={'antibody_chains': 'H', 'antigen_chains': 'T', 'opendde_n_sample': 2},
    )
    design = Design(id='d1', job_id='src-ab-1', name='d1', pdb_path=str(pdb))
    monkeypatch.setattr('routers.jobs._resolve_design_structure_path', lambda p: Path(p))

    for pred, exp_mode, exp_method in [
        ('opendde', 'complex', 'opendde'),
        ('esmfold2', 'predict', 'esmfold2'),
    ]:
        cfg = ManualMutagenesisConfig(
            chain_id='H',
            mutation_sets=['A1G'],
            predictor=pred,
            msa_provider='neurosnap_api',
        )
        req, count, _note = _build_manual_mutagenesis_iteration_job(
            source_job=src_job,
            designs=[design],
            config=cfg,
            name_suffix=None,
            param_overrides={},
        )
        assert count == 1
        assert req.model_id == pred
        assert req.mode == exp_mode
        assert req.params['pred_method'] == exp_method
