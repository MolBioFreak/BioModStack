from __future__ import annotations

from pathlib import Path

from model_registry import selected_execution_metadata
from native_components import PROCESS_CONTRACTS, cm_gpu_requirements
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_CHECKPOINT_RELPATH,
    BIOEMU2_CONFIG_RELPATH,
    default_cm_bioemu2_settings,
)
from services.conformational_mapping.contracts import _OPTIONAL_SCHEMA_FILENAMES
from services.result_contracts import get_result_contract_definitions
from services.workflow_adapter_registry import WORKFLOW_ADAPTER_REGISTRY


def _sample_bioemu2_request(*, requiredness: str = 'disabled', msa_mode: str = 'features_disabled_control_v1') -> dict:
    req = {
        'schema_name': 'cm_request',
        'schema_version': 1,
        'request_id': '11111111-1111-4111-8111-111111111111',
        'backend': BIOEMU2_BACKEND,
        'targets': [{'target_id': 'wt', 'target_order': 0}],
        'ordered_seeds': [42],
        'samples_per_seed': 4,
        'feature_policy': {'mode': msa_mode, 'protein_msa_enabled': msa_mode != 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': {
            'sign_zero_epsilon': 1e-6,
            'clash_detector_id': 'bms_clash',
            'clash_detector_version': '1',
            'outer_support_minimum': 0.8,
            'inner_support_minimum': 0.6,
            'sign_consistency_minimum': 0.8,
            'clash_free_minimum': 0.9,
            'rank_stability_minimum': 0.6,
            'minimum_common_ranked_universe_size': 3,
        },
        'frustratometer_requiredness': requiredness,
        'bioemu2': default_cm_bioemu2_settings(),
        'source': {'kind': 'complex_snapshot', 'sha256': 'a' * 64},
        'created_by': {'principal_id': 'test-user'},
        'request_sha256': 'b' * 64,
    }
    if requiredness != 'disabled':
        req['frustratometer_settings'] = {'modes': ['singleresidue'], 'singleresidue_scan': True}
    return req


def test_bioemu2_static_registrations_and_process_contracts() -> None:
    assert 'conformational_mapping_bioemu2_v1' in {c.contract_id for c in get_result_contract_definitions()}
    assert 'bms.cm.bioemu2.adapter.v1' in WORKFLOW_ADAPTER_REGISTRY['conformational_mapping']
    root = Path(__file__).resolve().parents[3]
    for proc in ('PrepareBioEmu2Execution', 'CanonicalBioEmu2Ensemble'):
        key = f'modules/conformational_mapping_bioemu2.nf:{proc}'
        assert key in PROCESS_CONTRACTS
        helpers = PROCESS_CONTRACTS[key][3]
        for rel in helpers:
            assert (root / rel).is_file(), f'Missing declared helper: {rel}'


def test_bioemu2_remote_closure_disabled_omits_frustratometer_and_stages_sealed_weights() -> None:
    req = _sample_bioemu2_request(requiredness='disabled', msa_mode='regenerate_mutated_protein_v1')
    meta = selected_execution_metadata(
        'conformational_mapping',
        'map',
        {'cm_request': req, 'run_frustratometer': False},
        'workflows/conformational_mapping.nf',
    )
    assert meta.dependency_closure_complete
    dep_paths = {d.relative_path for d in meta.dependencies}
    assert 'bioemu2.sif' in dep_paths
    assert BIOEMU2_CHECKPOINT_RELPATH in dep_paths
    assert BIOEMU2_CONFIG_RELPATH in dep_paths
    assert 'pytorch_frustratometer.sif' not in dep_paths
    assert 'scripts/run_frustratometer_parent_fanout.py' not in dep_paths
    comp_keys = {c.component_key for c in meta.static_components}
    assert 'PrepareBioEmu2Execution' in comp_keys
    assert 'CanonicalBioEmu2Ensemble' in comp_keys
    assert 'FinalizeConformationalMappingEnsembleOnly' in comp_keys
    assert 'PrepareConformationalMappingFrustratometer' not in comp_keys
    assert cm_gpu_requirements(req)['minimum_gpu_memory_mb'] == 0


def test_bioemu2_remote_closure_optional_frustratometer_includes_both_images() -> None:
    req = _sample_bioemu2_request(requiredness='optional', msa_mode='features_disabled_control_v1')
    meta = selected_execution_metadata(
        'conformational_mapping',
        'map',
        {'cm_request': req, 'run_frustratometer': True},
        'workflows/conformational_mapping.nf',
    )
    assert meta.dependency_closure_complete
    dep_paths = {d.relative_path for d in meta.dependencies}
    assert 'bioemu2.sif' in dep_paths
    assert BIOEMU2_CHECKPOINT_RELPATH in dep_paths
    assert BIOEMU2_CONFIG_RELPATH in dep_paths
    assert 'pytorch_frustratometer.sif' in dep_paths
    comp_keys = {c.component_key for c in meta.static_components}
    assert 'PrepareConformationalMappingFrustratometer' in comp_keys
    assert 'CanonicalConformationalAnalysisPlane' in comp_keys


def test_bioemu2_merged_schemas_draft2020_active() -> None:
    schema_dir = Path(__file__).resolve().parents[3] / 'schemas' / 'conformational_mapping'
    assert (schema_dir / _OPTIONAL_SCHEMA_FILENAMES['cm_bioemu2_execution_snapshot_v1']).is_file()
    assert (schema_dir / _OPTIONAL_SCHEMA_FILENAMES['cm_bioemu2_runtime_attestation_v1']).is_file()
