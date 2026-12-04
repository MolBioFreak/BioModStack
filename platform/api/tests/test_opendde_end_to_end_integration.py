"""End-to-end integration tests verifying all OpenDDE v2 slices (0-5) wired together."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
for _p in (str(API_ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from model_registry import ModelRegistry
from native_components import append_native_workflow_metadata
from routers.binder_continuation import SelectedOperationRequest
from services.binder_continuation import MODEL_OPERATIONS
from services.job_requests import _normalize_antibody_job_params
from services.job_submission import _validate_plr_validator_availability
from services.nextflow import (
    PLR_STRUCTURE_VALIDATORS,
    compile_nextflow_invocation,
    normalize_plr_structure_validators,
    resolve_nextflow_entrypoint,
)
from services.result_contracts import resolve_result_contract


def _run_native_meta(model_id: str, mode: str, entrypoint: str, params: dict):
    components, dynamic, deps, roles, services, unresolved = [], [], {}, [], [], []
    handled = append_native_workflow_metadata(
        model_id, mode, params, entrypoint,
        components, dynamic, deps, roles, services,
        lambda *a, **kw: unresolved.append((a, kw)),
    )
    return handled, components, deps, roles, services, unresolved


def test_opendde_all_modes_entrypoint_and_result_contract():
    assert resolve_nextflow_entrypoint(effective_profile='opendde', model_id='opendde', mode='predict', params={}) == 'workflows/structure_prediction.nf'
    assert resolve_nextflow_entrypoint(effective_profile='opendde', model_id='opendde', mode='complex', params={}) == 'workflows/complex_prediction.nf'
    assert resolve_nextflow_entrypoint(effective_profile='opendde', model_id='opendde', mode='design_backbone', params={}) == 'workflows/denovo_generation.nf'
    assert resolve_nextflow_entrypoint(effective_profile='opendde', model_id='protein_modification_experimental', mode='de_novo_design', params={'generator': 'opendde_co'}) == 'workflows/denovo_generation.nf'
    contract = resolve_result_contract(model_type='opendde')
    assert contract is not None and contract.analysis_contract_id == 'structure_prediction_v1'
    cm_contract = resolve_result_contract(result_set='cm_opendde_ensemble')
    assert cm_contract is not None and cm_contract.analysis_contract_id == 'conformational_mapping_opendde_v1'
    co_contract = resolve_result_contract(
        model_type='opendde',
        stage_mode='design_backbone',
        stage_family='protein_cad_experimental',
    )
    assert co_contract is not None and co_contract.analysis_contract_id == 'de_novo_generation_v1'
    assert resolve_result_contract(
        model_type='opendde',
        stage_mode='design_backbone',
        stage_family='unrelated_family',
    ).analysis_contract_id is None


def test_opendde_native_components_across_validators_and_backbone_design_and_cp_gpus():
    # 1. Backbone design with CP=4
    handled, comps, _, _, _, unresolved = _run_native_meta(
        'opendde', 'design_backbone', 'workflows/denovo_generation.nf',
        {'pcad_backend': 'opendde_co', 'opendde_checkpoint': 'opendde_v2_co', 'opendde_cp_size': 4, 'opendde_use_msa': False},
    )
    assert handled and not unresolved
    by_name = {c.component_key: c for c in comps}
    assert 'PrepOpenDDEDesignRequest' in by_name
    assert 'OpenDDEDesignBackbone' in by_name
    assert json.loads(by_name['OpenDDEDesignBackbone'].resources_json)['gpu']['count'] == 4

    # 2. Antibody child validator with OpenDDE v2 + CP=2
    handled, comps, _, _, services, unresolved = _run_native_meta(
        'antibody_child', 'validation_batch', 'workflows/antibody_child.nf',
        {'structure_validator': 'opendde', 'opendde_use_msa': True, 'opendde_cp_size': 2},
    )
    assert handled and not unresolved
    by_name = {c.component_key: c for c in comps}
    assert 'BatchOpenDDEValidation' in by_name
    assert json.loads(by_name['BatchOpenDDEValidation'].resources_json)['gpu']['count'] == 2
    assert any(s.logical_id == 'opendde:generated_msa' for s in services)

    # 3. Region redesign peer validator suite with opendde_v2 + protenix_v2
    handled, comps, _, _, services, unresolved = _run_native_meta(
        'protein_modification_experimental', 'region_redesign', 'workflows/region_redesign.nf',
        {
            'plr_structure_validators': ['protenix_v2', 'opendde_v2'],
            'plr_validator_suite_active': True,
            'opendde_use_msa': True,
            'opendde_cp_size': 2,
            'backbone_input_pdbs': '/tmp/in',
        },
    )
    assert handled and not unresolved
    by_name = {c.component_key: c for c in comps}
    assert 'OpenDDEFromComplex' in by_name
    assert 'ExportProteinLocalOpenDDEPredictions' in by_name
    assert json.loads(by_name['OpenDDEFromComplex'].resources_json)['gpu']['count'] == 2
    assert any(s.logical_id == 'opendde:generated_msa' for s in services)


def test_binder_continuation_and_job_requests_and_plr_availability_for_opendde():
    assert MODEL_OPERATIONS['predict_opendde'] == ('opendde', 'complex')
    req = SelectedOperationRequest(source_job_id='j1', design_ids=['d1'], operation='predict_opendde')
    assert req.operation == 'predict_opendde'

    norm = _normalize_antibody_job_params({'structure_validator': 'opendde_v2'})
    assert norm['structure_validator'] == 'opendde'
    with pytest.raises(HTTPException):
        _normalize_antibody_job_params({'structure_validator': 'opendde_v1'})

    assert 'opendde_v2' in PLR_STRUCTURE_VALIDATORS
    plr_norm = normalize_plr_structure_validators({'structure_validators': ['protenix_v2', 'opendde_v2', 'boltz2', 'esmfold2']})
    assert plr_norm['structure_validators'] == ['protenix_v2', 'opendde_v2', 'boltz2', 'esmfold2']
    reg = ModelRegistry()
    _validate_plr_validator_availability(reg, {'structure_validators': ['opendde_v2', 'protenix_v2']})


def test_opendde_design_backbone_with_complex_components_routes_to_denovo_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import paths as bms_paths

    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setattr(bms_paths, 'get_inputs_dir', lambda: tmp_path / 'inputs')
    inputs_dir = tmp_path / 'inputs'
    inputs_dir.mkdir(parents=True, exist_ok=True)
    sdf = inputs_dir / 'cofactor.sdf'
    sdf.write_text('cofactor\n  OpenDDE\n\n  0  0  0  0  0  0            999 V2000\nM  END\n$$$$\n', encoding='utf-8')

    components = [
        {'id': 'target_a', 'type': 'protein', 'sequence': 'NLYIQWLKDGGPSSGRPPPS', 'count': 1},
        {'id': 'lig_a', 'type': 'ligand', 'ligand_file': 'inputs/cofactor.sdf', 'count': 1},
    ]
    params_with_components = {
        'opendde_design_task': 'binder_design',
        'opendde_target_lengths': '60',
        'complex_components': components,
        'distance_constraint': {
            'site': [{'source': [{'entity': 3}], 'site': [{'entity': 1, 'positions': [1, 2]}], 'max_distance': 10.0}],
        },
        'constraint': {'movable_chains': ['C']},
        'pcad_opendde_co_settings_json': {'opendde_n_step': 50},
    }

    assert resolve_nextflow_entrypoint(
        effective_profile='opendde',
        model_id='opendde',
        mode='design_backbone',
        params=params_with_components,
    ) == 'workflows/denovo_generation.nf'
    assert resolve_nextflow_entrypoint(
        effective_profile='opendde',
        model_id='opendde',
        mode='design_backbone',
        params={'opendde_complex_components_file': str(tmp_path / 'c.json')},
    ) == 'workflows/denovo_generation.nf'
    assert resolve_nextflow_entrypoint(
        effective_profile='opendde',
        model_id='opendde',
        mode='complex',
        params={'complex_components': components},
    ) == 'workflows/complex_prediction.nf'

    out_dir = tmp_path / 'out_design'
    out_dir.mkdir()
    inv = compile_nextflow_invocation(
        model_id='opendde',
        mode='design_backbone',
        params=params_with_components,
        output_dir=str(out_dir),
        job_id='job-co-complex',
    )
    assert inv.entrypoint == 'workflows/denovo_generation.nf'
    assert inv.native_parameters['pcad_backend'] == 'opendde_co'
    assert inv.native_parameters['opendde_checkpoint'] == 'opendde_v2_co'
    assert '--complex_components' in inv.command
    assert '--complex_json_path' not in inv.command
    assert '--pcad_opendde_co_settings_json' in inv.command
    staged = inv.native_parameters['complex_components']
    assert staged[1]['ligand_file'].endswith('opendde_ligands/2.sdf')

    out_denovo = tmp_path / 'out_denovo_co'
    out_denovo.mkdir()
    inv_denovo = compile_nextflow_invocation(
        model_id='protein_modification_experimental',
        mode='de_novo_design',
        params={
            'generator': 'opendde_co',
            'design_task': 'unconditional',
            'num_designs': 3,
            'target_lengths': '80',
            'pcad_opendde_co_settings_json': {'opendde_n_step': 25},
        },
        output_dir=str(out_denovo),
        job_id='job-denovo-co',
    )
    assert inv_denovo.entrypoint == 'workflows/denovo_generation.nf'
    assert inv_denovo.native_parameters['pcad_backend'] == 'opendde_co'
    assert inv_denovo.native_parameters['opendde_checkpoint'] == 'opendde_v2_co'
    assert inv_denovo.native_parameters['pcad_task'] == 'unconditional'
    assert inv_denovo.native_parameters['pcad_target_lengths'] == '80'
    assert '--pcad_opendde_co_settings_json' in inv_denovo.command
