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
