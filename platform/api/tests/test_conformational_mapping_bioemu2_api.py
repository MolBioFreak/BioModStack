'''Comprehensive API, schema, persistence, Stats Toolkit MDS, portable inputs, and adapter tests for BioEmu2 CM.'''

from __future__ import annotations

import copy
import hashlib
import json
import math
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from component_runtime import SourceIdentity
from database import (
    AnalysisRun,
    Base,
    ConformationalMappingRecord,
    ConformationalMappingRequest,
    ConformationalMappingSource,
    Job,
)
import experiment_services
from routers import conformational_mapping as cm_router
from scripts.lib import portable_inputs
from scripts.lib.runtime_image_lifecycle import commit_release, object_path, transaction
from services import nextflow
from services.conformational_mapping import analysis as cm_analysis
from services.conformational_mapping import bioemu2_mds
from services.conformational_mapping import global_adapter
from services.conformational_mapping import persistence as cm_persistence
from services.conformational_mapping import submission as cm_submission
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_BACKEND_DIR,
    BIOEMU2_MODEL_ID,
    BIOEMU2_PAIRWISE_RMSD_FILENAME,
    BIOEMU2_UPSTREAM_COMMIT,
    BIOEMU2_UPSTREAM_TAG,
    default_cm_bioemu2_settings,
)
from services.conformational_mapping.confornets_mds import canonicalize_mds_2d
from services.conformational_mapping.contracts import (
    BioEmu2Coordinates,
    ContractValidationError,
    ResumeDescriptor,
    candidate_id,
    canonical_json_bytes,
    canonical_sha256,
    feature_policy_sha256,
    parse_backend_coordinates,
    request_sha256,
    validate_contract_bundle,
    validate_schema,
)
from services.conformational_mapping.frustratometer_adapter import build_cm_frustratometer_summary
from services.conformational_mapping.request_builder import (
    canonical_launch_params,
    canonical_msa_params,
    materialize_trusted_internal_request,
    validate_materialized_coordinate_plan,
)
from services.global_experiments.adapters import registry as adapter_registry
from services.protein_project_capabilities import (
    protein_capability_record,
    protein_parameter_schema,
)
from services.result_ingester import ingest_job_results
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    clear_workspace_cache,
)
from services.workflow_adapter_registry import WORKFLOW_ADAPTER_REGISTRY
from services.workflow_request_types import SubmitRequest as WorkflowSubmitRequest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_FIXTURES = Path(__file__).parent / 'fixtures' / 'conformational_mapping' / 'schemas'
NL = chr(10)


def _minimal_mmcif_bytes(label: str = 'be2') -> bytes:
    lines = [
        f'data_{label}',
        '_entry.id TEST',
        '_entity.id 1',
        '_entity.type polymer',
        '_struct_asym.id A',
        '_struct_asym.entity_id 1',
        '_entity_poly.entity_id 1',
        '_entity_poly.type polypeptide(L)',
        '_entity_poly.pdbx_seq_one_letter_code_can GA',
        'loop_',
        '_entity_poly_seq.entity_id',
        '_entity_poly_seq.num',
        '_entity_poly_seq.mon_id',
        '_entity_poly_seq.hetero',
        '1 1 GLY n',
        '1 2 ALA n',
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
        'ATOM 1 N N . GLY A 1 1 ? 0.000 0.000 0.000 1.00 20.00 10 GLY A N 1',
        'ATOM 2 C CA . GLY A 1 1 ? 1.450 0.000 0.000 1.00 20.00 10 GLY A CA 1',
        'ATOM 3 C C . GLY A 1 1 ? 2.000 1.400 0.000 1.00 20.00 10 GLY A C 1',
        'ATOM 4 O O . GLY A 1 1 ? 1.300 2.400 0.000 1.00 20.00 10 GLY A O 1',
        'ATOM 5 N N . ALA A 1 2 ? 3.300 1.400 0.000 1.00 20.00 11 ALA A N 1',
        'ATOM 6 C CA . ALA A 1 2 ? 4.000 2.600 0.000 1.00 20.00 11 ALA A CA 1',
        'ATOM 7 C C . ALA A 1 2 ? 5.500 2.500 0.000 1.00 20.00 11 ALA A C 1',
        'ATOM 8 O O . ALA A 1 2 ? 6.100 1.400 0.000 1.00 20.00 11 ALA A O 1',
        'ATOM 9 C CB . ALA A 1 2 ? 3.500 3.900 0.500 1.00 20.00 11 ALA A CB 1',
        '#',
    ]
    return (NL.join(lines) + NL).encode('utf-8')


def _analysis_policy() -> dict[str, Any]:
    return cm_submission._canonical_analysis_policy()


def _bioemu2_request_params(**overrides: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        'backend': BIOEMU2_BACKEND,
        'targets': [{'target_id': 'target-be2', 'target_order': 0}],
        'ordered_seeds': [42],
        'samples_per_seed': 3,
        'feature_policy': {
            'mode': 'features_disabled_control_v1',
            'protein_msa_enabled': False,
            'templates_enabled': False,
            'rna_msa_enabled': False,
        },
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _analysis_policy(),
        'bioemu2': default_cm_bioemu2_settings(),
        'frustratometer_requiredness': 'disabled',
    }
    params.update(overrides)
    return params


def _make_complex_snapshot(target_id: str = 'target-be2', candidate_ids: list[str] | None = None) -> dict[str, Any]:
    cids = candidate_ids or ['cand-0']
    raw = {
        'schema_name': 'cm_complex_snapshot',
        'schema_version': 1,
        'target_id': target_id,
        'target_order': 0,
        'original_source_path': 'registered/source.cif',
        'original_source_sha256': '1' * 64,
        'entities': [
            {
                'entity_type': 'protein',
                'source_entity_id': 'ent-A',
                'count': 1,
                'ordered_instance_ids': ['A'],
                'sequence': 'GA',
            }
        ],
        'bonds': [],
        'instance_mappings': [
            {
                'source_entity_id': 'ent-A',
                'source_instance_id': 'A',
                'runtime_target_id': target_id,
                'runtime_entity_id': '1',
                'runtime_instance_id': 'A',
                'runtime_order': 0,
                'candidate_id': cid,
                'output_entity_id': '1',
                'output_label_asym_id': 'A',
                'output_auth_asym_id': 'A',
                'output_entity_order': 0,
            }
            for cid in cids
        ],
        'admission': {
            'token_count': 2,
            'atom_count': 9,
            'token_limit': 10000,
            'conversion_omissions': [],
        },
        'unsupported_fields': [],
    }
    raw['normalized_source_sha256'] = canonical_sha256(raw)
    validate_schema('cm_complex_snapshot_v1', raw)
    return raw


def _setup_bioemu2_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    store = tmp_path / 'image-store'
    sif_bytes = b'fake-bioemu2-sif-image-bytes'
    sif_sha = hashlib.sha256(sif_bytes).hexdigest()
    obj_path = object_path(store, sif_sha)
    obj_path.parent.mkdir(parents=True, exist_ok=True)
    obj_path.write_bytes(sif_bytes)
    obj_path.chmod(0o400)
    obj_path.parent.chmod(0o500)
    with transaction(store):
        commit_release(store, 'production', {'BMS_BIOEMU2_CONTAINER_PATH': {'path': str(obj_path), 'sha256': sif_sha}})

    weights_root = tmp_path / 'weights' / 'bioemu2'
    preview_dir = weights_root / BIOEMU2_MODEL_ID
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / 'checkpoint.ckpt').write_bytes(b'fake-bioemu2-checkpoint')
    (preview_dir / 'config.yaml').write_text('model: bioemu2-preview' + NL, encoding='utf-8')

    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(store))
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_LANE', 'production')
    monkeypatch.setenv('BMS_BIOEMU2_CONTAINER_PATH', str(obj_path))
    monkeypatch.setenv('BMS_BIOEMU2_WEIGHTS', str(weights_root))
    return obj_path, weights_root, sif_sha


def _mock_toolkit_client(handler) -> StatsToolkitClient:
    clear_workspace_cache()
    return StatsToolkitClient(
        base_url='http://stats-toolkit.test',
        transport=httpx.MockTransport(handler),
    )


def _build_bioemu2_result_tree(
    result_root: Path,
    *,
    request_doc: dict[str, Any],
    plan_doc: dict[str, Any],
    physicalities: list[dict[str, Any]],
    include_pairwise_rmsd: bool = True,
    distance_matrix: list[list[float]] | None = None,
    tamper_attestation_sha: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    result_root.mkdir(parents=True, exist_ok=True)
    (result_root / 'native' / 'conformers').mkdir(parents=True, exist_ok=True)
    (result_root / 'derived').mkdir(parents=True, exist_ok=True)

    coords = plan_doc['coordinates']
    cids = [candidate_id(c) for c in coords]
    snapshot = _make_complex_snapshot(target_id=request_doc['targets'][0]['target_id'], candidate_ids=cids)
    snapshot_sha = canonical_sha256(snapshot)

    exec_snapshot_doc = {
        'schema_name': 'cm_bioemu2_execution_snapshot',
        'schema_version': 1,
        'status': 'verified_before_execution',
        'model_id': BIOEMU2_MODEL_ID,
        'checkpoint': {
            'source_path': 'bioemu2-preview/checkpoint.ckpt',
            'snapshot_path': 'bioemu2-preview/checkpoint.ckpt',
            'expected_sha256': '3' * 64,
            'observed_source': {'device': 1, 'inode': 1001, 'mode': 0o444, 'size': 2047661181, 'mtime_ns': 1, 'sha256': '3' * 64, 'bytes': 2047661181},
            'verified_snapshot': {'sha256': '3' * 64, 'bytes': 2047661181, 'mode': 0o444, 'logical_reference_only': True},
        },
        'config': {
            'source_path': 'bioemu2-preview/config.yaml',
            'snapshot_path': 'bioemu2-preview/config.yaml',
            'expected_sha256': '6' * 64,
            'observed_source': {'device': 1, 'inode': 1002, 'mode': 0o444, 'size': 1672, 'mtime_ns': 1, 'sha256': '6' * 64, 'bytes': 1672},
            'verified_snapshot': {'sha256': '6' * 64, 'bytes': 1672, 'mode': 0o444, 'logical_reference_only': True},
        },
        'wrapper': {
            'source_path': 'scripts/run_bioemu2_conformational_mapping.py',
            'snapshot_path': 'bms-wrapper/run_bioemu2_conformational_mapping.py',
            'expected_sha256': '7' * 64,
            'observed_source': {'device': 1, 'inode': 1003, 'mode': 0o644, 'size': 1234, 'mtime_ns': 1, 'sha256': '7' * 64, 'bytes': 1234},
            'verified_snapshot': {'sha256': '7' * 64, 'bytes': 1234, 'mode': 0o644, 'logical_reference_only': False},
        },
    }
    snap_rel = 'native/cm_bioemu2_execution_snapshot_v1.json'
    snap_bytes = canonical_json_bytes(exec_snapshot_doc)
    (result_root / snap_rel).write_bytes(snap_bytes)
    snap_file_sha = hashlib.sha256(snap_bytes).hexdigest()

    attestation_doc = {
        'schema_name': 'cm_bioemu2_runtime_attestation',
        'schema_version': 1,
        'status': 'observed_and_verified',
        'runtime_image': {'sha256': '4' * 64, 'bytes': 1024, 'measurement': 'fixture'},
        'execution_snapshot': {'receipt': exec_snapshot_doc, 'sha256': snap_file_sha, 'bytes': len(snap_bytes)},
        'checkpoint': {'sha256': '3' * 64, 'bytes': 2047661181, 'relative_path': 'bioemu2-preview/checkpoint.ckpt', 'logical_reference_only': True},
        'config': {'sha256': '6' * 64, 'bytes': 1672, 'relative_path': 'bioemu2-preview/config.yaml', 'logical_reference_only': True},
        'backend_source': {
            'distribution': 'bioemu2',
            'distribution_version': '0.1.0rc0',
            'commit': BIOEMU2_UPSTREAM_COMMIT,
            'upstream_repo': 'https://github.com/microsoft/bioemu2',
            'upstream_tag': BIOEMU2_UPSTREAM_TAG,
            'hf_repo': 'microsoft/bioemu2',
            'hf_revision': 'dd4b0c1b69984b68edcb6200a544213be4d75242',
            'measurement': 'fixture',
        },
        'executed_wrapper': {'relative_path': 'bms-wrapper/run_bioemu2_conformational_mapping.py', 'sha256': '7' * 64, 'bytes': 1234},
        'backend_version': BIOEMU2_UPSTREAM_TAG,
        'backend_commit': BIOEMU2_UPSTREAM_COMMIT,
        'runtime_identity': 'bioemu2-fixture',
        'container_digest': 'sha256:' + '4' * 64,
        'checkpoint_sha256': '3' * 64,
        'config_sha256': '6' * 64,
        'model_id': BIOEMU2_MODEL_ID,
        'offline_enforcement': {'hf_hub_offline': True, 'transformers_offline': True, 'network_guard_active': True, 'blocked_network_attempts': []},
        'started_at': '2026-12-01T00:00:00Z',
        'completed_at': '2026-12-01T00:01:00Z',
        'command': ['python3', 'run_bioemu2_conformational_mapping.py'],
        'global_artifacts': [{'semantic_role': 'runtime_attestation', 'relative_path': 'native/cm_bioemu2_runtime_attestation_v1.json'}],
        'attestation_sha256': '5' * 64,
    }
    att_rel = 'native/cm_bioemu2_runtime_attestation_v1.json'
    att_bytes = canonical_json_bytes(attestation_doc)
    (result_root / att_rel).write_bytes(att_bytes)
    att_sha = hashlib.sha256(att_bytes).hexdigest()

    native_files: list[dict[str, Any]] = [
        {
            'relative_path': att_rel,
            'sha256': att_sha,
            'bytes': len(att_bytes),
            'media_type': 'application/json',
            'semantic_role': 'runtime_attestation',
            'candidate_id': None,
            'backend_coordinates': None,
            'provenance_sha256': request_doc['request_sha256'],
            'related_paths': [],
        },
        {
            'relative_path': snap_rel,
            'sha256': snap_file_sha,
            'bytes': len(snap_bytes),
            'media_type': 'application/json',
            'semantic_role': 'execution_snapshot_receipt',
            'candidate_id': None,
            'backend_coordinates': None,
            'provenance_sha256': request_doc['request_sha256'],
            'related_paths': [],
        },
    ]
    if include_pairwise_rmsd:
        dm = distance_matrix or [
            [0.0, 1.0, 1.0],
            [1.0, 0.0, 1.0],
            [1.0, 1.0, 0.0],
        ]
        rmsd_doc = {
            'schema_name': 'bioemu2_pairwise_rmsd',
            'schema_version': 1,
            'candidate_ids': cids,
            'atom_selection': 'CA',
            'units': 'angstrom',
            'distance_matrix': dm,
        }
        rmsd_rel = f'native/{BIOEMU2_PAIRWISE_RMSD_FILENAME}'
        rmsd_bytes = canonical_json_bytes(rmsd_doc)
        (result_root / rmsd_rel).write_bytes(rmsd_bytes)
        native_files.append({
            'relative_path': rmsd_rel,
            'sha256': hashlib.sha256(rmsd_bytes).hexdigest(),
            'bytes': len(rmsd_bytes),
            'media_type': 'application/json',
            'semantic_role': 'optional_analytics',
            'candidate_id': None,
            'backend_coordinates': None,
            'provenance_sha256': request_doc['request_sha256'],
            'related_paths': [],
        })

    candidates: list[dict[str, Any]] = []
    for idx, (coord, cid, phys) in enumerate(zip(coords, cids, physicalities, strict=True)):
        cif_bytes = _minimal_mmcif_bytes(f'be2_{idx}')
        cif_rel = f'native/conformers/{cid}.cif'
        (result_root / cif_rel).write_bytes(cif_bytes)
        cif_sha = hashlib.sha256(cif_bytes).hexdigest()
        candidates.append({
            'candidate_id': cid,
            'backend_coordinates': coord,
            'authoritative_structure_path': cif_rel,
            'authoritative_structure_sha256': cif_sha,
            'sidecar_paths': [],
            'physicality': phys,
        })
        native_files.append({
            'relative_path': cif_rel,
            'sha256': cif_sha,
            'bytes': len(cif_bytes),
            'media_type': 'chemical/x-cif',
            'semantic_role': 'authoritative_cif',
            'candidate_id': cid,
            'backend_coordinates': coord,
            'provenance_sha256': request_doc['request_sha256'],
            'related_paths': [],
        })

    native_doc = {
        'schema_name': 'cm_native_artifacts',
        'schema_version': 1,
        'request_id': request_doc['request_id'],
        'backend': BIOEMU2_BACKEND,
        'settings_sha256': canonical_sha256(request_doc['bioemu2']),
        'files': native_files,
    }
    (result_root / 'cm_native_artifacts_v1.json').write_bytes(canonical_json_bytes(native_doc))

    ensemble_doc = {
        'schema_name': 'cm_ensemble',
        'schema_version': 1,
        'request_id': request_doc['request_id'],
        'request_sha256': request_doc['request_sha256'],
        'source_snapshot_sha256': snapshot_sha,
        'backend': BIOEMU2_BACKEND,
        'runtime_identity': f'installed-{BIOEMU2_MODEL_ID}',
        'container_digest': 'sha256:' + '4' * 64,
        'checkpoint_sha256': '3' * 64,
        'runtime_attestation_sha256': ('f' * 64) if tamper_attestation_sha else att_sha,
        'feature_policy_sha256': feature_policy_sha256(request_doc['feature_policy']),
        'expected_cardinality': len(coords),
        'expected_coordinates': coords,
        'candidates': candidates,
        'native_manifest_path': 'cm_native_artifacts_v1.json',
        'native_manifest_sha256': canonical_sha256(native_doc),
        'warnings': [],
        'omissions': [],
        'terminal_status': 'complete',
        'started_at': '2026-12-01T12:00:00Z',
        'completed_at': '2026-12-01T12:01:00Z',
        'command': ['python', 'scripts/run_bioemu2_conformational_mapping.py'],
        'resume_key': '0' * 64,
        'resumable': False,
        'resume_descriptor': None,
    }
    (result_root / 'cm_ensemble_v1.json').write_bytes(canonical_json_bytes(ensemble_doc))

    frustra_summary = build_cm_frustratometer_summary(
        requiredness='disabled',
        all_candidate_ids=cids,
        selected_candidate_ids=[],
        scored_candidate_ids=[],
        selection=None,
    )
    summary_rel = 'derived/cm_frustratometer_summary_v1.json'
    summary_bytes = canonical_json_bytes(frustra_summary)
    (result_root / summary_rel).write_bytes(summary_bytes)

    derived_unsigned = {
        'schema_name': 'cm_derived_index',
        'schema_version': 1,
        'request_id': request_doc['request_id'],
        'source_ensemble_sha256': canonical_sha256(ensemble_doc),
        'records': [
            {
                'relative_path': summary_rel,
                'sha256': hashlib.sha256(summary_bytes).hexdigest(),
                'bytes': len(summary_bytes),
                'semantic_role': 'frustratometer_summary',
                'candidate_id': None,
            }
        ],
        'analysis': None,
        'lineage': {'request_id': request_doc['request_id'], 'backend': BIOEMU2_BACKEND},
        'support': None,
        'missingness': None,
        'resampling': None,
        'structure_maps': [],
        'landscapes': [],
        'frustratometer_summary': frustra_summary,
    }
    derived_doc = {**derived_unsigned, 'index_sha256': canonical_sha256(derived_unsigned)}
    (result_root / 'cm_derived_index_v1.json').write_bytes(canonical_json_bytes(derived_doc))
    return ensemble_doc, native_doc, frustra_summary, attestation_doc, exec_snapshot_doc


def test_bioemu2_schemas_positive_and_negative(tmp_path: Path) -> None:
    req_id = str(uuid.uuid4())
    params = _bioemu2_request_params(
        bioemu2={
            **default_cm_bioemu2_settings(),
            'mode': 'structure',
            'sampler_preset': 'physicality',
            'num_steps': 50,
            'batch_size': 2,
            'precision': '32-true',
            'matmul_precision': 'highest',
            'physicality_filter_mode': 'no_violations',
            'contacts': [
                {
                    'chain_a': 'A',
                    'residue_a': 5,
                    'chain_b': 'B',
                    'residue_b': 12,
                    'max_distance_angstrom': 8.0,
                }
            ],
            'compute_pairwise_rmsd': True,
        },
        frustratometer_requiredness='required',
        state_landscape_comparison={
            'mode': 'reference',
            'target_id': 'target-be2',
            'scope': 'all_other_within_target',
            'reference_backend_coordinates': {
                'backend': BIOEMU2_BACKEND,
                'target_id': 'target-be2',
                'ordered_seed': 42,
                'sample_index': 0,
            },
        },
    )
    materialized = materialize_trusted_internal_request(params, output_dir=tmp_path / 'req', request_id=req_id)
    req_doc = json.loads(materialized.request_path.read_text(encoding='utf-8'))
    plan_doc = json.loads(materialized.coordinate_plan_path.read_text(encoding='utf-8'))
    validate_schema('cm_request_v1', req_doc)
    validate_schema('cm_coordinate_plan_v1', plan_doc)
    validate_materialized_coordinate_plan(req_doc, plan_doc)

    missing_be2 = copy.deepcopy(req_doc)
    missing_be2.pop('bioemu2')
    missing_be2['request_sha256'] = request_sha256(missing_be2)
    with pytest.raises(ContractValidationError):
        validate_schema('cm_request_v1', missing_be2)

    legacy_ptx = copy.deepcopy(json.loads((SCHEMA_FIXTURES / 'positive' / 'all_schemas.json').read_text(encoding='utf-8'))['cm_request_v1'])
    validate_schema('cm_request_v1', legacy_ptx)
    bad_ptx = copy.deepcopy(legacy_ptx)
    bad_ptx['bioemu2'] = default_cm_bioemu2_settings()
    bad_ptx['request_sha256'] = request_sha256(bad_ptx)
    with pytest.raises(ContractValidationError):
        validate_schema('cm_request_v1', bad_ptx)

    bad_contact = copy.deepcopy(req_doc)
    bad_contact['bioemu2']['contacts'][0]['min_distance_angstrom'] = 9.0
    bad_contact['request_sha256'] = request_sha256(bad_contact)
    with pytest.raises(ContractValidationError):
        validate_schema('cm_request_v1', bad_contact)

    bad_key = copy.deepcopy(req_doc)
    bad_key['bioemu2']['unknown_flag'] = True
    bad_key['request_sha256'] = request_sha256(bad_key)
    with pytest.raises(ContractValidationError):
        validate_schema('cm_request_v1', bad_key)

    coord = plan_doc['coordinates'][0]
    parsed = parse_backend_coordinates(coord)
    assert isinstance(parsed, BioEmu2Coordinates)
    assert candidate_id(coord).startswith('cm_be2_target-be2_')
    assert cm_analysis._coordinate_axes(coord)[1] == '0'
    assert cm_analysis._pair_coordinate_axes(coord) == ('42', '0')

    descriptor = ResumeDescriptor(
        request_sha256=req_doc['request_sha256'],
        source_snapshot_sha256='1' * 64,
        complex_snapshot_sha256='2' * 64,
        backend=BIOEMU2_BACKEND,
        backend_version=BIOEMU2_UPSTREAM_TAG,
        backend_commit=BIOEMU2_UPSTREAM_COMMIT,
        runtime_identity=f'installed-{BIOEMU2_MODEL_ID}',
        container_digest='sha256:' + '3' * 64,
        model_id=BIOEMU2_MODEL_ID,
        checkpoint_sha256='4' * 64,
        feature_policy=req_doc['feature_policy'],
        feature_policy_sha256=feature_policy_sha256(req_doc['feature_policy']),
        ordered_seeds=req_doc['ordered_seeds'],
        samples_per_seed=req_doc['samples_per_seed'],
        coordinate_plan=plan_doc['coordinates'],
        expected_candidate_cardinality=len(plan_doc['coordinates']),
        expected_manifest_schema='cm_ensemble',
        expected_manifest_version=1,
        required_artifact_roles=['authoritative_cif'],
        expected_manifest_contract_sha256='5' * 64,
        settings_runtime_policy_sha256='6' * 64,
    )
    assert len(descriptor.resume_key) == 64

    ref_cid = candidate_id(plan_doc['coordinates'][0])
    other_cid = candidate_id(plan_doc['coordinates'][1])
    resolved_pairs = [{'pair_id': 'pair-0', 'candidate_a_id': ref_cid, 'candidate_b_id': other_cid}]
    comparison_obj = {
        'mode': 'reference',
        'comparison_target_id': 'target-be2',
        'comparison_scope': 'all_other_within_target',
        'reference_backend_coordinates': plan_doc['coordinates'][0],
        'reference_candidate_id': ref_cid,
        'resolved_pairs': resolved_pairs,
    }
    sla_doc = {
        'schema_name': 'cm_state_landscape_analysis',
        'schema_version': 1,
        'analysis_id': 'cm_state_landscape_analysis_' + 'a' * 32,
        'source_ensemble_sha256': '1' * 64,
        'source_landscape_sha256': '2' * 64,
        'source_structure_map_sha256': '3' * 64,
        'comparison_mode': 'reference',
        'comparison_target_id': 'target-be2',
        'comparison_scope': 'all_other_within_target',
        'reference_backend_coordinates': plan_doc['coordinates'][0],
        'reference_candidate_id': ref_cid,
        'resolved_pairs': resolved_pairs,
        'comparison_sha256': canonical_sha256(comparison_obj),
        'formula_version': 'cm_state_landscape_analysis_v1',
        'formula_sha256': '4' * 64,
        'policy_sha256': '5' * 64,
        'rows': [],
        'support_ledger': [
            {
                'pair_id': 'pair-0',
                'candidate_a_id': ref_cid,
                'candidate_b_id': other_cid,
                'eligible_row_count': 0,
                'excluded_row_count': 0,
            }
        ],
        'exclusion_ledger': [],
    }
    validate_schema('cm_state_landscape_analysis_v1', sla_doc)


def test_submit_request_and_request_builder_modes_and_legacy_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    req_disabled = cm_submission.SubmitRequest.model_validate({
        'name': 'BioEmu2 disabled frustra',
        'backend': BIOEMU2_BACKEND,
        'ordered_seeds': [42],
        'samples_per_seed': 4,
        'registered_snapshot_id': 'snap-1',
        'feature_policy': {'mode': 'features_disabled_control_v1', 'protein_msa_enabled': False},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _analysis_policy(),
        'frustratometer_requiredness': 'disabled',
    })
    assert req_disabled.bioemu2 == default_cm_bioemu2_settings()
    assert req_disabled.frustratometer_settings is None

    req_optional = cm_submission.SubmitRequest.model_validate({
        'name': 'BioEmu2 optional capped',
        'backend': BIOEMU2_BACKEND,
        'ordered_seeds': [42, 43],
        'samples_per_seed': 8,
        'registered_snapshot_id': 'snap-1',
        'feature_policy': {'mode': 'regenerate_mutated_protein_v1', 'protein_msa_enabled': True},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _analysis_policy(),
        'bioemu2': {'sampler_preset': 'physicality', 'num_steps': 100},
        'frustratometer_requiredness': 'optional',
        'frustratometer_selection': {
            'max_candidates': 4,
            'selection_mode': 'evenly_spaced',
            'exclude_physicality_rejected': True,
        },
    })
    assert req_optional.bioemu2['sampler_preset'] == 'physicality'
    assert req_optional.frustratometer_selection is not None
    assert req_optional.frustratometer_selection.exclude_physicality_rejected is True

    req_required = cm_submission.SubmitRequest.model_validate({
        'name': 'BioEmu2 required frustra',
        'backend': BIOEMU2_BACKEND,
        'ordered_seeds': [7],
        'samples_per_seed': 2,
        'registered_snapshot_id': 'snap-1',
        'feature_policy': {'mode': 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _analysis_policy(),
        'frustratometer_requiredness': 'required',
    })
    assert req_required.frustratometer_settings is not None

    with pytest.raises(ValidationError):
        cm_submission.SubmitRequest.model_validate({
            'name': 'bad ptx',
            'backend': 'protenix_v2_ensemble',
            'ordered_seeds': [1],
            'samples_per_seed': 1,
            'registered_snapshot_id': 'snap-1',
            'feature_policy': {
                'mode': 'features_disabled_control_v1',
                'protein_msa_enabled': False,
                'templates_enabled': False,
                'rna_msa_enabled': False,
            },
            'runtime_policy': {'use_default_params': True},
            'analysis_policy': _analysis_policy(),
            'bioemu2': {'num_steps': 10},
        })

    wf_req = WorkflowSubmitRequest.model_validate({
        'name': 'wf be2',
        'backend': BIOEMU2_BACKEND,
        'ordered_seeds': [42],
        'samples_per_seed': 2,
        'registered_snapshot_id': 'snap-1',
        'feature_policy': {'mode': 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _analysis_policy(),
        'frustratometer_requiredness': 'disabled',
    })
    assert wf_req.bioemu2 == default_cm_bioemu2_settings()

    legacy_fixture = json.loads((SCHEMA_FIXTURES / 'positive' / 'all_schemas.json').read_text(encoding='utf-8'))['cm_request_v1']
    assert 'bioemu2' not in legacy_fixture
    assert request_sha256(legacy_fixture) == legacy_fixture['request_sha256']
    ptx_params = {
        'backend': 'protenix_v2_ensemble',
        'targets': [{'target_id': 'target-a', 'target_order': 0}],
        'ordered_seeds': [101],
        'samples_per_seed': 2,
        'feature_policy': {
            'mode': 'features_disabled_control_v1',
            'protein_msa_enabled': False,
            'templates_enabled': False,
            'rna_msa_enabled': False,
        },
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _analysis_policy(),
        'protenix_snapshot_id': 'snap-legacy',
    }
    ptx_mat = materialize_trusted_internal_request(
        ptx_params,
        output_dir=tmp_path / 'ptx',
        request_id='11111111-1111-4111-8111-111111111111',
    )
    ptx_doc = json.loads(ptx_mat.request_path.read_text(encoding='utf-8'))
    assert 'bioemu2' not in ptx_doc
    assert canonical_launch_params(ptx_mat.request_path, request=ptx_doc)['run_frustratometer'] is True

    be2_mat = materialize_trusted_internal_request(
        _bioemu2_request_params(frustratometer_requiredness='disabled'),
        output_dir=tmp_path / 'be2',
        request_id='22222222-2222-4222-8222-222222222222',
    )
    be2_doc = json.loads(be2_mat.request_path.read_text(encoding='utf-8'))
    assert canonical_launch_params(be2_mat.request_path, request=be2_doc) == {
        'cm_request_path': str(be2_mat.request_path),
        'run_frustratometer': False,
    }
    assert canonical_msa_params(be2_doc) == {}
    be2_msa_doc = {
        **be2_doc,
        'feature_policy': {
            'mode': 'regenerate_mutated_protein_v1',
            'protein_msa_enabled': True,
            'msa_settings': {'msa_provider': 'neurosnap_api'},
        },
    }
    msa_out = canonical_msa_params(be2_msa_doc)
    assert msa_out['msa_provider'] == 'neurosnap_api'
    assert 'protenix_use_msa' not in msa_out

    _obj_path, weights_root, sif_sha = _setup_bioemu2_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv('BMS_CONTAINER_DIR', str(tmp_path / 'empty-containers'))
    reg = cm_submission.runtime_registry(BIOEMU2_BACKEND, run_frustratometer=False)
    assert reg['model_id'] == BIOEMU2_MODEL_ID
    assert reg['container_digest'] == f'sha256:{sif_sha}'
    assert reg['analysis_runtime'] is None
    assert reg['checkpoint_relative_path'] == f'{BIOEMU2_MODEL_ID}/checkpoint.ckpt'
    assert reg['config_relative_path'] == f'{BIOEMU2_MODEL_ID}/config.yaml'

    (weights_root / BIOEMU2_MODEL_ID / 'checkpoint.ckpt').unlink()
    with pytest.raises(HTTPException) as exc_info:
        cm_submission.runtime_registry(BIOEMU2_BACKEND, run_frustratometer=False)
    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_bioemu2_persistence_physicality_results_readback_and_controller_mds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('BMS_DATA', str(tmp_path / 'bms_data'))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path / 'bms_results'))
    monkeypatch.setenv('BMS_CM_AUTHORIZATION_ENABLED', '0')

    req_id = str(uuid.uuid4())
    req_root = tmp_path / 'bms_results' / f'conformational_mapping_{req_id}'
    materialized = materialize_trusted_internal_request(
        _bioemu2_request_params(samples_per_seed=3, frustratometer_requiredness='disabled'),
        output_dir=req_root,
        request_id=req_id,
    )
    req_doc = json.loads(materialized.request_path.read_text(encoding='utf-8'))
    plan_doc = json.loads(materialized.coordinate_plan_path.read_text(encoding='utf-8'))

    physicalities = [
        {'status': 'passed', 'reason': None, 'mode': 'high_quality', 'checked': True},
        {'status': 'rejected', 'reason': 'steric_clash', 'mode': 'high_quality', 'checked': True},
        {'status': 'not_checked', 'reason': None, 'mode': 'no_filter', 'checked': False},
    ]

    bad_root = tmp_path / 'bad_phys'
    ens_bad, _nat_bad, _, _, _ = _build_bioemu2_result_tree(
        bad_root, request_doc=req_doc, plan_doc=plan_doc, physicalities=physicalities,
    )
    ens_no_phys = copy.deepcopy(ens_bad)
    ens_no_phys['candidates'][0].pop('physicality')
    with pytest.raises(ContractValidationError, match='physicality'):
        validate_schema('cm_ensemble_v1', ens_no_phys)

    tampered_root = tmp_path / 'tampered_att'
    ens_t, nat_t, sum_t, att_t, snap_t = _build_bioemu2_result_tree(
        tampered_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        physicalities=physicalities,
        tamper_attestation_sha=True,
    )
    with pytest.raises(ContractValidationError, match='runtime attestation'):
        validate_contract_bundle({
            'cm_ensemble_v1': ens_t,
            'cm_native_artifacts_v1': nat_t,
            'cm_frustratometer_summary_v1': sum_t,
            'cm_bioemu2_runtime_attestation_v1': att_t,
            'cm_bioemu2_execution_snapshot_v1': snap_t,
        })

    output_dir = req_root
    canonical_root = output_dir / 'final' / 'conformational_mapping' / BIOEMU2_BACKEND_DIR / 'canonical_result'
    ens_ok, nat_ok, sum_ok, att_ok, snap_ok = _build_bioemu2_result_tree(
        canonical_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        physicalities=physicalities,
        include_pairwise_rmsd=True,
        distance_matrix=[[0.0, 1.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 0.0]],
    )
    validate_contract_bundle({
        'cm_ensemble_v1': ens_ok,
        'cm_native_artifacts_v1': nat_ok,
        'cm_frustratometer_summary_v1': sum_ok,
        'cm_bioemu2_runtime_attestation_v1': att_ok,
        'cm_bioemu2_execution_snapshot_v1': snap_ok,
    })

    sentinel_raw = [[0.0, 0.0], [11.5, 0.0], [0.0, 17.25]]
    expected_canonical = canonicalize_mds_2d([(0.0, 0.0), (11.5, 0.0), (0.0, 17.25)])
    toolkit_calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/v1/workspaces':
            return httpx.Response(200, json={'workspaces': [{'workspace_id': 'ws-be2', 'name': 'BioModStack analyses'}]})
        body = json.loads(request.content.decode('utf-8'))
        toolkit_calls.append(body)
        return httpx.Response(
            200,
            json={
                'run_id': 'run-be2-mds-sentinel',
                'workspace_id': 'ws-be2',
                'tool_id': 'multivariate.distance_clustering',
                'status': 'completed',
                'result': {
                    'mds_coordinates': sentinel_raw,
                    'labels': [1, 1, 2],
                    'n_clusters': 2,
                    'noise_count': 0,
                    'clusters': [
                        {'cluster_id': 1, 'size': 2, 'medoid_index': 0, 'mean_intra_distance': 1.0, 'member_indices': [0, 1]},
                        {'cluster_id': 2, 'size': 1, 'medoid_index': 2, 'mean_intra_distance': 0.0, 'member_indices': [2]},
                    ],
                    'silhouette_mean': 0.73,
                    'method_version': '1.0.0',
                },
            },
        )

    monkeypatch.setattr(bioemu2_mds, 'get_stats_toolkit_client', lambda: _mock_toolkit_client(handler))

    db_path = tmp_path / 'be2.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id,
                name='BioEmu2 e2e test',
                model_id='conformational_mapping',
                mode='map',
                status='running',
                params=materialized.launch_params,
                output_dir=str(output_dir),
                stage_family='conformational_mapping',
                stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session,
                job=job,
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc,
                coordinate_plan=plan_doc,
                resume_key='0' * 64,
                capability_sha256='c' * 64,
            )
            await session.commit()

            count = await ingest_job_results(req_id, output_dir, session)
            await session.commit()
            assert count == 3

            assert len(toolkit_calls) == 1
            assert toolkit_calls[0]['tool_id'] == 'multivariate.distance_clustering'
            assert toolkit_calls[0]['inputs']['method'] == 'hierarchical'
            assert toolkit_calls[0]['inputs']['mds_components'] == 2

            run_row = (
                await session.execute(
                    select(AnalysisRun).where(
                        AnalysisRun.subject_kind == 'job',
                        AnalysisRun.subject_id == req_id,
                        AnalysisRun.analysis_type == 'bioemu2_ensemble_mds',
                    )
                )
            ).scalar_one()
            assert run_row.status == 'completed'
            assert run_row.summary_json['stats_run']['run_id'] == 'run-be2-mds-sentinel'
            assert run_row.summary_json['cluster_labels'] == [1, 1, 2]
            assert run_row.summary_json['medoid_indices'] == [0, 2]
            assert run_row.summary_json['silhouette_score'] == pytest.approx(0.73)

            fake_http_req = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
            results = await cm_router.request_results(req_id, fake_http_req, session)
            assert results['result_contract_id'] == 'conformational_mapping_bioemu2_v1'
            by_type = {(r['type'], r['key']): r['payload'] for r in results['records']}

            ens_payload = by_type[('ensemble', 'primary')]
            assert [c['physicality'] for c in ens_payload['candidates']] == physicalities

            mds_rec = by_type[('bioemu2_mds', 'cm_bioemu2_mds_v1')]
            assert mds_rec['schema_name'] == 'cm_bioemu2_mds'
            assert mds_rec['schema_version'] == 1
            assert mds_rec['status'] == 'available'
            assert mds_rec['stats_backend'] == 'stats_toolkit'
            assert mds_rec['stats_tool_id'] == 'multivariate.distance_clustering'
            assert mds_rec['stats_run']['run_id'] == 'run-be2-mds-sentinel'
            assert by_type[('request', 'primary')]['request_id'] == req_id
            assert by_type[('request', 'primary')]['frustratometer_requiredness'] == 'disabled'
            assert mds_rec['cluster_labels'] == [1, 1, 2]
            assert mds_rec['medoid_indices'] == [0, 2]
            expected_medoid_cids = [ens_payload['candidates'][0]['candidate_id'], ens_payload['candidates'][2]['candidate_id']]
            assert mds_rec['medoid_candidate_ids'] == expected_medoid_cids
            assert mds_rec['silhouette_score'] == pytest.approx(0.73)
            cs = mds_rec['cluster_summary']
            assert cs['n_clusters'] == 2
            assert cs['cluster_count'] == 2
            assert cs['silhouette_score'] == pytest.approx(0.73)
            assert cs['silhouette_mean'] == pytest.approx(0.73)
            assert cs['medoid_indices'] == [0, 2]
            assert cs['medoid_candidate_ids'] == expected_medoid_cids
            assert cs['cluster_sizes'] == {'1': 2, '2': 1}
            coords_out = mds_rec['coordinates']
            assert len(coords_out) == 3
            for idx, (got, exp) in enumerate(zip(coords_out, expected_canonical, strict=True)):
                assert got['x'] == pytest.approx(exp['x'], abs=1e-5)
                assert got['y'] == pytest.approx(exp['y'], abs=1e-5)
                assert got['cluster_id'] == [1, 1, 2][idx]
            d01 = math.hypot(coords_out[0]['x'] - coords_out[1]['x'], coords_out[0]['y'] - coords_out[1]['y'])
            d02 = math.hypot(coords_out[0]['x'] - coords_out[2]['x'], coords_out[0]['y'] - coords_out[2]['y'])
            assert d01 == pytest.approx(11.5, abs=1e-4)
            assert d02 == pytest.approx(17.25, abs=1e-4)

            adapter = adapter_registry.get('bms.cm.bioemu2.adapter.v1')
            receipt = await adapter.verify(session, req_id)
            assert receipt['metadata']['backend'] == BIOEMU2_BACKEND
            assert receipt['metadata']['result_contract_id'] == 'conformational_mapping_bioemu2_v1'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bioemu2_mds_unavailable_persists_no_local_fallback_and_upgrades(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('BMS_DATA', str(tmp_path / 'bms_data'))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path / 'bms_results'))

    req_id = str(uuid.uuid4())
    req_root = tmp_path / 'req_root'
    materialized = materialize_trusted_internal_request(
        _bioemu2_request_params(samples_per_seed=3, frustratometer_requiredness='disabled'),
        output_dir=req_root,
        request_id=req_id,
    )
    req_doc = json.loads(materialized.request_path.read_text(encoding='utf-8'))
    plan_doc = json.loads(materialized.coordinate_plan_path.read_text(encoding='utf-8'))
    physicalities = [
        {'status': 'passed', 'reason': None, 'mode': 'high_quality', 'checked': True},
        {'status': 'passed', 'reason': None, 'mode': 'high_quality', 'checked': True},
        {'status': 'passed', 'reason': None, 'mode': 'high_quality', 'checked': True},
    ]
    result_root = tmp_path / 'canonical_bioemu2'
    _build_bioemu2_result_tree(
        result_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        physicalities=physicalities,
        include_pairwise_rmsd=True,
    )

    monkeypatch.setattr(bioemu2_mds, 'get_stats_toolkit_client', lambda: StatsToolkitClient(base_url='off'))

    db_path = tmp_path / 'be2_off.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id,
                name='BioEmu2 offline toolkit',
                model_id='conformational_mapping',
                mode='map',
                status='running',
                params=materialized.launch_params,
                output_dir=str(tmp_path),
                stage_family='conformational_mapping',
                stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session,
                job=job,
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc,
                coordinate_plan=plan_doc,
                resume_key='0' * 64,
                capability_sha256='d' * 64,
            )
            payload = await bioemu2_mds.ingest_bioemu2_mds_for_job(
                session, job, request_id=req_id, result_root=result_root,
            )
            await session.commit()
            assert payload is not None
            assert payload['status'] == 'unavailable'
            assert payload['reason'] == STATS_TOOLKIT_UNAVAILABLE_REASON
            assert payload['coordinates'] == []
            assert payload['stats_run'] is None

            fail_run = (
                await session.execute(
                    select(AnalysisRun).where(
                        AnalysisRun.subject_id == req_id,
                        AnalysisRun.analysis_type == 'bioemu2_ensemble_mds',
                    )
                )
            ).scalar_one()
            assert fail_run.status == 'failed'
            assert fail_run.error_message == STATS_TOOLKIT_UNAVAILABLE_REASON

            cm_rec = (
                await session.execute(
                    select(ConformationalMappingRecord).where(
                        ConformationalMappingRecord.request_id == req_id,
                        ConformationalMappingRecord.record_type == 'bioemu2_mds',
                        ConformationalMappingRecord.record_key == 'cm_bioemu2_mds_v1',
                    )
                )
            ).scalar_one()
            stored = cm_persistence.resolve_json_value(cm_rec.payload_json)
            assert stored['status'] == 'unavailable'
            assert stored['reason'] == STATS_TOOLKIT_UNAVAILABLE_REASON
            assert stored['coordinates'] == []

            def online_handler(request: httpx.Request) -> httpx.Response:
                if request.url.path == '/api/v1/workspaces':
                    return httpx.Response(200, json={'workspaces': [{'workspace_id': 'ws-be2', 'name': 'BioModStack analyses'}]})
                return httpx.Response(
                    200,
                    json={
                        'run_id': 'run-be2-mds-upgraded',
                        'workspace_id': 'ws-be2',
                        'tool_id': 'multivariate.distance_clustering',
                        'status': 'completed',
                        'result': {
                            'mds_coordinates': [[0.0, 0.0], [5.0, 0.0], [0.0, 9.0]],
                            'labels': [1, 1, 2],
                            'n_clusters': 2,
                            'noise_count': 0,
                            'clusters': [
                                {'cluster_id': 1, 'size': 2, 'medoid_index': 0, 'mean_intra_distance': 0.5, 'member_indices': [0, 1]},
                                {'cluster_id': 2, 'size': 1, 'medoid_index': 2, 'mean_intra_distance': 0.0, 'member_indices': [2]},
                            ],
                            'silhouette_mean': 0.81,
                            'method_version': '1.0.0',
                        },
                    },
                )

            monkeypatch.setattr(bioemu2_mds, 'get_stats_toolkit_client', lambda: _mock_toolkit_client(online_handler))
            upgraded = await bioemu2_mds.ingest_bioemu2_mds_for_job(
                session, job, request_id=req_id, result_root=result_root,
            )
            await session.commit()
            assert upgraded is not None
            assert upgraded['status'] == 'available'
            assert upgraded['stats_run']['run_id'] == 'run-be2-mds-upgraded'
            assert len(upgraded['coordinates']) == 3

            cm_rec_up = (
                await session.execute(
                    select(ConformationalMappingRecord).where(
                        ConformationalMappingRecord.request_id == req_id,
                        ConformationalMappingRecord.record_type == 'bioemu2_mds',
                        ConformationalMappingRecord.record_key == 'cm_bioemu2_mds_v1',
                    )
                )
            ).scalar_one()
            stored_up = cm_persistence.resolve_json_value(cm_rec_up.payload_json)
            assert stored_up['status'] == 'available'
            assert stored_up['stats_run']['run_id'] == 'run-be2-mds-upgraded'
            assert len(stored_up['coordinates']) == 3

            completed_run = (
                await session.execute(
                    select(AnalysisRun).where(
                        AnalysisRun.subject_id == req_id,
                        AnalysisRun.analysis_type == 'bioemu2_ensemble_mds',
                        AnalysisRun.status == 'completed',
                    )
                )
            ).scalar_one()
            assert completed_run.summary_json['stats_run']['run_id'] == 'run-be2-mds-upgraded'

            empty_root = tmp_path / 'no_rmsd'
            empty_root.mkdir()
            assert await bioemu2_mds.ingest_bioemu2_mds_for_job(session, job, request_id=req_id, result_root=empty_root) is None
    finally:
        await engine.dispose()


def test_bioemu2_nextflow_projection_and_portable_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inputs_dir = tmp_path / 'bms_inputs'
    inputs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('BMS_INPUTS', str(inputs_dir))
    sif_path, weights_root, _ = _setup_bioemu2_runtime(tmp_path, monkeypatch)

    req_id = str(uuid.uuid4())
    req_root = inputs_dir / f'cm_{req_id}'
    materialized = materialize_trusted_internal_request(
        _bioemu2_request_params(frustratometer_requiredness='disabled'),
        output_dir=req_root,
        request_id=req_id,
    )
    (req_root / 'cm_runtime_registry_v1.json').write_text(
        json.dumps({'schema_name': 'cm_runtime_registry', 'schema_version': 1}),
        encoding='utf-8',
    )
    (req_root / 'cm_complex_snapshots_v1.json').write_text(
        json.dumps([_make_complex_snapshot()]),
        encoding='utf-8',
    )

    discovered = portable_inputs.discover_native_input_references(
        'conformational_mapping',
        'map',
        materialized.launch_params,
        [],
        output_dir=tmp_path / 'out',
        allowed_roots=(inputs_dir,),
    )
    discovered_names = {Path(item['source_path']).name for item in discovered}
    assert 'cm_request_v1.json' in discovered_names
    assert 'cm_runtime_registry_v1.json' in discovered_names
    assert 'cm_coordinate_plan_v1.json' in discovered_names
    assert 'cm_complex_snapshots_v1.json' in discovered_names
    (req_root / 'cm_complex_snapshots_v1.json').unlink()
    with pytest.raises((FileNotFoundError, ValueError)):
        portable_inputs.discover_native_input_references(
            'conformational_mapping',
            'map',
            materialized.launch_params,
            [],
            output_dir=tmp_path / 'out',
            allowed_roots=(inputs_dir,),
        )

    monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: 'nextflow')
    invocation = nextflow.compile_nextflow_invocation(
        'conformational_mapping',
        'map',
        dict(materialized.launch_params, gpu_id=0),
        str(tmp_path / 'out'),
        req_id,
        source_identity=SourceIdentity('a' * 40, 'b' * 40),
    )
    assert invocation.native_parameters['bioemu2_container_path'] == str(sif_path)
    assert invocation.native_parameters['bioemu2_weights'] == str(weights_root.resolve())
    assert invocation.native_parameters['run_frustratometer'] is False
    assert '--bioemu2_container_path' in invocation.command
    assert '--bioemu2_weights' in invocation.command
    assert '--pytorch_frustratometer_container_path' not in invocation.command


def test_bioemu2_configs_global_adapters_and_project_capabilities() -> None:
    model_cfg = yaml.safe_load((REPO_ROOT / 'platform/api/config/models/conformational_mapping.yaml').read_text(encoding='utf-8'))
    backend_param = next(p for p in model_cfg['params'] if p['name'] == 'backend')
    assert BIOEMU2_BACKEND in backend_param['enum']
    assert 'bioemu2' in model_cfg['modes'][0]['params']

    tpl_cfg = yaml.safe_load((REPO_ROOT / 'platform/api/config/templates/conformational_mapping.yaml').read_text(encoding='utf-8'))
    tpl_backend = next(p for p in tpl_cfg['user_params'] if p['name'] == 'backend')
    assert BIOEMU2_BACKEND in tpl_backend['options']
    assert any(p['name'] == 'bioemu2' for p in tpl_cfg['user_params'])

    assert 'bms.cm.bioemu2.adapter.v1' in global_adapter.EXECUTABLE_CM_ADAPTERS
    assert 'bms.cm.bioemu2.adapter.v1' in WORKFLOW_ADAPTER_REGISTRY['conformational_mapping']
    assert any(a['adapter_id'] == 'bms.cm.bioemu2.adapter.v1' for a in adapter_registry.list())

    submission = {
        'backend': BIOEMU2_BACKEND,
        'registered_snapshot_id': 'snap-bioemu2-1',
    }
    assert experiment_services._cm_submission_source_ids(submission) == ['snap-bioemu2-1']
    experiment_services._validate_workflow_payload({
        'schema': 'bms.workflow.conformational_mapping.v1',
        'workflow_family': 'conformational_mapping',
        'contract_version': '1',
        'adapter_id': 'bms.cm.bioemu2.adapter.v1',
        'stage': 'bioemu2_sampling',
        'backend': BIOEMU2_BACKEND,
        'source_receipt_ids': ['snap-bioemu2-1'],
        'expected_cardinality': 4,
        'nodes': [{'id': 'generate', 'kind': 'generator'}],
        'edges': [],
        'scheduler': {
            'name': 'BioEmu2 CM',
            'model_id': 'conformational_mapping',
            'mode': 'map',
            'params': {
                'workflow_adapter': 'bms.cm.bioemu2.adapter.v1',
                'cm_submission': submission,
            },
        },
    })

    cap = protein_capability_record('protein.conformational_mapping.bioemu2')
    assert cap['project_setup_state'] == 'ready'
    assert cap['workflow_adapter_id'] == 'bms.cm.bioemu2.adapter.v1'
    assert cap['result_contracts'] == ['conformational_mapping_bioemu2_v1', 'conformational_mapping_analysis_v1']
    param_schema = protein_parameter_schema('protein.conformational_mapping.bioemu2')
    assert param_schema['properties']['backend']['const'] == BIOEMU2_BACKEND


@pytest.mark.asyncio
async def test_bioemu2_submit_route_and_global_adapter_materialization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('BMS_DATA', str(tmp_path / 'bms_data'))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(tmp_path / 'bms_results'))
    monkeypatch.setenv('BMS_CM_AUTHORIZATION_ENABLED', '0')
    _setup_bioemu2_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv('BMS_CONTAINER_DIR', str(tmp_path / 'no-frustra'))

    storage_root = tmp_path / 'bms_data' / 'cm_sources'
    storage_root.mkdir(parents=True, exist_ok=True)
    snap_bytes = canonical_json_bytes([_make_complex_snapshot(target_id='t-live')])
    snap_rel = 'snap_live.json'
    (storage_root / snap_rel).write_bytes(snap_bytes)
    snap_sha = hashlib.sha256(snap_bytes).hexdigest()

    db_path = tmp_path / 'submit.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            source = ConformationalMappingSource(
                source_id='cm_src_be2_snap_1',
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                source_kind='complex_snapshot',
                storage_root=str(storage_root),
                relative_path=snap_rel,
                content_sha256=snap_sha,
                size_bytes=len(snap_bytes),
                metadata_json={'label': 'live-be2-snap'},
                immutable=True,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            session.add(source)
            await session.commit()

            fake_req = SimpleNamespace(cookies={}, headers={}, url=SimpleNamespace(scheme='http'))
            inspected = await cm_router.source_frustratometer_inspection('cm_src_be2_snap_1', fake_req, session)
            assert inspected['protein_entities']
            assert inspected['protein_sequence_spans']

            body = cm_submission.SubmitRequest.model_validate({
                'name': 'Live BioEmu2 submit',
                'backend': BIOEMU2_BACKEND,
                'ordered_seeds': [42],
                'samples_per_seed': 2,
                'registered_snapshot_id': 'cm_src_be2_snap_1',
                'feature_policy': {'mode': 'features_disabled_control_v1', 'protein_msa_enabled': False},
                'runtime_policy': {'use_default_params': True},
                'analysis_policy': _analysis_policy(),
                'bioemu2': {'num_steps': 25, 'batch_size': 2},
                'frustratometer_requiredness': 'disabled',
            })
            fake_resp = SimpleNamespace(set_cookie=lambda **kwargs: None)
            submitted = await cm_router.submit_request(body, fake_req, fake_resp, session)
            assert submitted['backend'] == BIOEMU2_BACKEND
            assert submitted['expected_cardinality'] == 2
            assert submitted['status'] == 'queued'

            attempt_id = str(uuid.uuid4())
            mat = await global_adapter.materialize_preallocated_cm_job(
                session,
                attempt_id=attempt_id,
                run_group_id='rg-be2-1',
                scheduler={
                    'name': 'Global BioEmu2',
                    'model_id': 'conformational_mapping',
                    'mode': 'map',
                    'params': {
                        'workflow_adapter': 'bms.cm.bioemu2.adapter.v1',
                        'cm_source_receipt_ids': ['cm_src_be2_snap_1'],
                        'cm_submission': {
                            'name': 'Global BioEmu2',
                            'backend': BIOEMU2_BACKEND,
                            'ordered_seeds': [42],
                            'samples_per_seed': 2,
                            'registered_snapshot_id': 'cm_src_be2_snap_1',
                            'feature_policy': {'mode': 'features_disabled_control_v1', 'protein_msa_enabled': False},
                            'runtime_policy': {'use_default_params': True},
                            'analysis_policy': _analysis_policy(),
                            'bioemu2': {'num_steps': 30, 'batch_size': 2},
                            'frustratometer_requiredness': 'disabled',
                        },
                    },
                },
            )
            assert mat['entity_id'] == attempt_id
            assert mat['expected_cardinality'] == 2
    finally:
        await engine.dispose()
