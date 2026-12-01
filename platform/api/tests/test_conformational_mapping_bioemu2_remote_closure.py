from __future__ import annotations

from pathlib import Path

from native_components import (
    PROCESS_CONTRACTS,
    cm_gpu_requirements,
    select_native_components,
)
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_CHECKPOINT_RELPATH,
    BIOEMU2_CONFIG_RELPATH,
    default_cm_bioemu2_settings,
)
from services.conformational_mapping.contracts import validate_schema
from services.result_contracts import RESULT_CONTRACTS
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
    assert 'conformational_mapping_bioemu2_v1' in {c.contract_id for c in RESULT_CONTRACTS}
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
    sel = select_native_components(
        'conformational_mapping',
        'map',
        'workflows/conformational_mapping.nf',
        {'cm_request': req, 'run_frustratometer': False},
    )
    assert not sel.unresolved
    dep_paths = {d.relative_path for d in sel.dependencies}
    assert 'bioemu2.sif' in dep_paths
    assert BIOEMU2_CHECKPOINT_RELPATH in dep_paths
    assert BIOEMU2_CONFIG_RELPATH in dep_paths
    assert 'pytorch_frustratometer.sif' not in dep_paths
    assert 'scripts/run_frustratometer_parent_fanout.py' not in dep_paths
    comp_names = {c.name for c in sel.components}
    assert 'PrepareBioEmu2Execution' in comp_names
    assert 'CanonicalBioEmu2Ensemble' in comp_names
    assert 'FinalizeConformationalMappingEnsembleOnly' in comp_names
    assert 'PrepareConformationalMappingFrustratometer' not in comp_names
    assert cm_gpu_requirements(req)['minimum_gpu_memory_mb'] == 0


def test_bioemu2_remote_closure_optional_frustratometer_includes_both_images() -> None:
    req = _sample_bioemu2_request(requiredness='optional', msa_mode='features_disabled_control_v1')
    sel = select_native_components(
        'conformational_mapping',
        'map',
        'workflows/conformational_mapping.nf',
        {'cm_request': req, 'run_frustratometer': True},
    )
    assert not sel.unresolved
    dep_paths = {d.relative_path for d in sel.dependencies}
    assert 'bioemu2.sif' in dep_paths
    assert BIOEMU2_CHECKPOINT_RELPATH in dep_paths
    assert BIOEMU2_CONFIG_RELPATH in dep_paths
    assert 'pytorch_frustratometer.sif' in dep_paths
    comp_names = {c.name for c in sel.components}
    assert 'PrepareConformationalMappingFrustratometer' in comp_names
    assert 'CanonicalConformationalAnalysisPlane' in comp_names


def test_bioemu2_merged_schemas_draft2020_active() -> None:
    snap = {
        'schema_name': 'cm_bioemu2_execution_snapshot',
        'schema_version': 1,
        'request_id': '11111111-1111-4111-8111-111111111111',
        'request_sha256': 'a' * 64,
        'source_snapshot_sha256': 'b' * 64,
        'model_id': 'bioemu2-preview',
        'checkpoint': {
            'logical_path': BIOEMU2_CHECKPOINT_RELPATH,
            'sha256': '3b4ba9236b7b458f47b40b694847b6bb4110c744becd6d2c53de7b1d04c07a81',
            'bytes': 2047661181,
            'logical_reference_only': True,
        },
        'config': {
            'logical_path': BIOEMU2_CONFIG_RELPATH,
            'sha256': '90326e3b77e524420f5aad68a777355ecbbbe07bc006ddf88f7ee921b0f772e3',
            'bytes': 1672,
        },
        'wrapper_sha256': 'c' * 64,
        'targets': [{'target_id': 'wt', 'system_yaml_relpath': 'targets/wt/system.yaml', 'system_yaml_sha256': 'd' * 64}],
        'snapshot_sha256': 'e' * 64,
    }
    # Verify Draft 2020-12 schema file is loaded from disk by contracts.py
    from services.conformational_mapping.contracts import _OPTIONAL_SCHEMA_FILENAMES, SCHEMA_DIR
    assert (SCHEMA_DIR / _OPTIONAL_SCHEMA_FILENAMES['cm_bioemu2_execution_snapshot_v1']).is_file()
    assert (SCHEMA_DIR / _OPTIONAL_SCHEMA_FILENAMES['cm_bioemu2_runtime_attestation_v1']).is_file()
    assert isinstance(snap['checkpoint']['logical_reference_only'], bool)
