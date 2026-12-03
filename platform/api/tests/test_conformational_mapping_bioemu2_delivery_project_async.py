'''Regression tests for Lane 3: BioEmu2 Project Save/Start & Global Adapter x0,
remote one-copy weight bundling, clean Tools managed-store activation, and async submission offload.'''
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from jsonschema import Draft202012Validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import experiment_migrations
import experiment_services
import model_registry
import paths
from component_runtime import NativeInvocation, SelectedExecutionPlan, SourceIdentity
from database import (
    Base,
    ConformationalMappingRequest,
    ConformationalMappingSource,
    Job,
)
from experiment_database import create_experiment_engine, create_experiment_session_factory
from routers import conformational_mapping as cm_router
from scripts.lib.runtime_image_lifecycle import commit_release, load_state, object_path, transaction
from services import nextflow
from services.conformational_mapping import global_adapter, submission as cm_submission
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_CHECKPOINT_RELPATH,
    BIOEMU2_CONFIG_RELPATH,
    BIOEMU2_MODEL_ID,
    default_cm_bioemu2_settings,
)
from services.global_experiments import workflow_setups
from services.protein_project_capabilities import (
    protein_capability_record,
    protein_parameter_schema,
)
from services.remote_execution import bundle

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
import biomodstack_tools


FAKE_APPTAINER = '''#!/bin/bash
case "$1" in
  build)
    for a in "$@"; do case "$a" in *.sif) out="$a";; esac; done
    printf 'bioemu2-fake-sif-bytes' > "$out" ;;
  exec)
    exit 0 ;;
  *) exit 0 ;;
esac
'''


from services.conformational_mapping.contracts import canonical_sha256


def _minimal_snapshot(target_id: str = 'ubq') -> dict:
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
                'sequence': 'MQIFVKTLTG',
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
                'candidate_id': 'cand-0',
                'output_entity_id': '1',
                'output_label_asym_id': 'A',
                'output_auth_asym_id': 'A',
                'output_entity_order': 0,
            }
        ],
        'admission': {
            'token_count': 10,
            'atom_count': 75,
            'token_limit': 10000,
            'conversion_omissions': [],
        },
        'unsupported_fields': [],
    }
    raw['normalized_source_sha256'] = canonical_sha256(raw)
    return raw


def _minimal_analysis_policy() -> dict:
    return {
        'sign_zero_epsilon': 1e-6,
        'clash_detector_id': 'bms_clash',
        'clash_detector_version': '1',
        'outer_support_minimum': 0.8,
        'inner_support_minimum': 0.6,
        'sign_consistency_minimum': 0.8,
        'clash_free_minimum': 0.9,
        'rank_stability_minimum': 0.6,
        'minimum_common_ranked_universe_size': 3,
    }


def _seed_managed_bioemu2_runtime(tmp_path: Path, monkeypatch) -> tuple[Path, Path, str, str]:
    weights_root = tmp_path / 'weights'
    bioemu2_dir = weights_root / 'bioemu2' / BIOEMU2_MODEL_ID
    bioemu2_dir.mkdir(parents=True)
    ckpt_bytes = b'sealed-bioemu2-ckpt-payload-12345'
    cfg_bytes = b'model: bioemu2-preview' + chr(10).encode()
    ckpt = bioemu2_dir / 'checkpoint.ckpt'
    cfg = bioemu2_dir / 'config.yaml'
    ckpt.write_bytes(ckpt_bytes)
    cfg.write_bytes(cfg_bytes)
    ckpt_sha = hashlib.sha256(ckpt_bytes).hexdigest()
    cfg_sha = hashlib.sha256(cfg_bytes).hexdigest()
    store_root = tmp_path / 'image-store'
    src_sif = tmp_path / 'src-bioemu2.sif'
    sif_bytes = b'managed-bioemu2-sif-payload'
    src_sif.write_bytes(sif_bytes)
    sif_sha = hashlib.sha256(sif_bytes).hexdigest()
    with transaction(store_root) as root:
        obj = object_path(root, sif_sha)
        obj.parent.mkdir(parents=True, exist_ok=True)
        obj.write_bytes(sif_bytes)
        os.chmod(obj, 0o400)
        os.chmod(obj.parent, 0o500)
        commit_release(root, 'development', {
            'BMS_BIOEMU2_CONTAINER_PATH': {'sha256': sif_sha, 'path': str(obj)},
        })
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(store_root))
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_LANE', 'development')
    monkeypatch.setenv('BMS_BIOEMU2_CONTAINER_PATH', str(object_path(store_root, sif_sha)))
    monkeypatch.setattr(cm_submission, 'get_weights_root', lambda: weights_root)
    monkeypatch.setattr(paths, 'get_weights_root', lambda: weights_root)
    return weights_root, store_root, ckpt_sha, cfg_sha


# ---------------------------------------------------------------------------
# Defect 5 (Backend): Project CM schema offline validation, Plan, & Global Adapter x0
# ---------------------------------------------------------------------------

def test_bioemu2_project_capability_schema_validates_offline_with_placement() -> None:
    cap = protein_capability_record('protein.conformational_mapping.bioemu2')
    assert cap['plannable'] is True
    assert cap['workflow_family'] == 'conformational_mapping'
    schema = protein_parameter_schema('protein.conformational_mapping.bioemu2')
    assert 'https://biomodstack.org/schemas/' not in json.dumps(schema)
    validator = Draft202012Validator(schema)
    draft = {
        'backend': BIOEMU2_BACKEND,
        'request': {
            'name': 'BioEmu2 Project Run',
            'backend': BIOEMU2_BACKEND,
            'ordered_seeds': [42],
            'samples_per_seed': 2,
            'registered_snapshot_id': 'cm_src_snap_1',
            'registered_x0_artifact_ids': ['cm_src_x0_1'],
            'execution_target_id': 'remote-target-1',
            'execution_policy': {'remote_result_policy': 'automatic'},
            'feature_policy': {
                'mode': 'features_disabled_control_v1',
                'protein_msa_enabled': False,
            },
            'runtime_policy': {'use_default_params': True},
            'analysis_policy': _minimal_analysis_policy(),
            'frustratometer_requiredness': 'disabled',
            'bioemu2': {
                **default_cm_bioemu2_settings(),
                'sampling_kind': 'propagation',
                'propagation': {
                    'propagation_mode': 'endpoints',
                    'lag_time_ns': 10.0,
                    'rollout_steps': 1,
                },
            },
        },
    }
    validator.validate(draft)


@pytest.mark.asyncio
async def test_bioemu2_project_save_plan_and_global_adapter_propagation_parity(
    tmp_path: Path, monkeypatch
) -> None:
    data_root = tmp_path / 'data'
    results_root = data_root / 'results'
    inputs_root = data_root / 'inputs'
    results_root.mkdir(parents=True)
    inputs_root.mkdir(parents=True)
    monkeypatch.setenv('BMS_DATA', str(data_root))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(results_root))
    monkeypatch.setattr(global_adapter, 'get_results_dir', lambda: results_root)
    monkeypatch.setattr(cm_submission, 'get_data_root', lambda: data_root)
    _seed_managed_bioemu2_runtime(tmp_path, monkeypatch)

    # Core SQLite DB
    core_db = tmp_path / 'core.db'
    core_engine = create_async_engine(f'sqlite+aiosqlite:///{core_db}')
    async with core_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    core_factory = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)

    # Experiment SQLite DB
    exp_db = tmp_path / 'exp.db'
    experiment_migrations.run_all(exp_db)
    exp_engine = create_experiment_engine(f'sqlite+aiosqlite:///{exp_db}')
    exp_factory = create_experiment_session_factory(exp_engine)

    # Register snapshot and x0 CIF in core DB
    snap_payload = json.dumps([_minimal_snapshot('ubq')], sort_keys=True, separators=(',', ':')).encode('utf-8')
    snap_file = inputs_root / 'snap.json'
    snap_file.write_bytes(snap_payload)
    snap_sha = hashlib.sha256(snap_payload).hexdigest()

    x0_bytes = b'data_ubq' + chr(10).encode() + b'_atom_site.id 1' + chr(10).encode()
    x0_file = inputs_root / 'start_x0.cif'
    x0_file.write_bytes(x0_bytes)
    x0_sha = hashlib.sha256(x0_bytes).hexdigest()

    principal = cm_submission._PERSONAL_WORKFLOW_PRINCIPAL
    snap_id = 'cm_src_snap_bioemu2_proj'
    x0_id = 'cm_src_x0_bioemu2_proj'
    async with core_factory() as core_session:
        core_session.add(ConformationalMappingSource(
            source_id=snap_id,
            principal_id=principal,
            source_kind='complex_snapshot',
            relative_path='snap.json',
            storage_root=str(inputs_root),
            content_sha256=snap_sha,
            size_bytes=len(snap_payload),
            metadata_json={'target_ids': ['ubq']},
            immutable=True,
            created_at=datetime.now(timezone.utc),
        ))
        core_session.add(ConformationalMappingSource(
            source_id=x0_id,
            principal_id=principal,
            source_kind='structure_upload',
            relative_path='start_x0.cif',
            storage_root=str(inputs_root),
            content_sha256=x0_sha,
            size_bytes=len(x0_bytes),
            metadata_json={'candidate_id': 'cm_be2_prior_cand_1', 'label': 'ubq_x0'},
            immutable=True,
            created_at=datetime.now(timezone.utc),
        ))
        await core_session.commit()

    cm_request_draft = {
        'name': 'Project BioEmu2 Propagation',
        'backend': BIOEMU2_BACKEND,
        'ordered_seeds': [42],
        'samples_per_seed': 2,
        'registered_snapshot_id': snap_id,
        'registered_x0_artifact_ids': [x0_id],
        'execution_target_id': None,
        'execution_policy': {'remote_result_policy': 'automatic'},
        'feature_policy': {
            'mode': 'features_disabled_control_v1',
            'protein_msa_enabled': False,
        },
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _minimal_analysis_policy(),
        'frustratometer_requiredness': 'disabled',
        'bioemu2': {
            **default_cm_bioemu2_settings(),
            'sampling_kind': 'propagation',
            'propagation': {
                'propagation_mode': 'rollout',
                'lag_time_ns': 10.0,
                'rollout_steps': 3,
            },
        },
    }

    try:
        async with exp_factory() as exp_session, core_factory() as core_session:
            project = await experiment_services.create_project(exp_session, {
                'schema': 'bms.project.v1',
                'name': 'BioEmu2 Proj',
                'description': 'BioEmu2 Project parity test',
                'research_objective': 'Propagation parity',
                'owner': 'operator',
                'contributors': [],
                'tags': ['protein'],
                'status': 'active',
                'start_date': None,
                'target_end_date': None,
                'external_references': [],
                'created_by': 'operator',
                'change_summary': 'created',
            })
            await exp_session.flush()
            setup = await workflow_setups.create_workflow_setup(
                exp_session,
                project_id=project.id,
                relationship_kind='primary',
                global_experiment_id=None,
                experiment_name='BioEmu2 Exp',
                experiment_objective='Propagation parity',
                domain_kind='protein_in_silico',
                capability_id='protein.conformational_mapping.bioemu2',
                idempotency_key='setup-bioemu2-prop-0001',
            )
            saved = await workflow_setups.save_workflow_setup_draft(
                exp_session,
                project_id=project.id,
                setup_context_id=setup['setup_context_id'],
                draft={'backend': BIOEMU2_BACKEND, 'request': cm_request_draft},
                expected_generation=0,
                idempotency_key='draft-bioemu2-prop-0001',
            )
            assert saved['validation_state'] == 'ready'
            prepared = await workflow_setups.prepare_workflow_setup_launch(
                exp_session,
                project_id=project.id,
                setup_context_id=setup['setup_context_id'],
                expected_generation=saved['generation'],
                idempotency_key='prep-bioemu2-prop-0001',
                core_session=core_session,
            )
            assert prepared['preparation_id']
            from experiment_models import ExperimentRevision, ExperimentWorkflowPreparation
            prep_row = await exp_session.get(ExperimentWorkflowPreparation, prepared['preparation_id'])
            assert prep_row is not None
            wf_rev = await exp_session.get(ExperimentRevision, prep_row.workflow_revision_id)
            wf_payload = json.loads(wf_rev.canonical_payload)
            assert wf_payload['source_receipt_ids'] == [snap_id, x0_id]
            assert wf_payload['scheduler']['params']['cm_source_receipt_ids'] == [snap_id, x0_id]
            assert wf_payload['scheduler']['execution_policy'] == {'remote_result_policy': 'automatic'}
            assert wf_payload['expected_cardinality'] == 8  # 1 x0 * 1 seed * 2 samples * (3 + 1) steps

            attempt_id = str(uuid.uuid4())
            receipt = await global_adapter.materialize_preallocated_cm_job(
                core_session,
                attempt_id=attempt_id,
                scheduler=wf_payload['scheduler'],
                run_group_id='rg-bioemu2-prop-1',
            )
            await core_session.commit()
            assert receipt['scheduler_job_id'] == attempt_id
            out_root = results_root / f'conformational_mapping_{attempt_id}'
            mat_req = json.loads((out_root / 'cm_request_v1.json').read_text(encoding='utf-8'))
            x0_bound = mat_req['bioemu2']['propagation']['x0_sources']
            assert len(x0_bound) == 1
            assert x0_bound[0]['source_id'] == x0_id
            assert x0_bound[0]['content_sha256'] == x0_sha
            assert x0_bound[0]['x0_candidate_id'] == 'cm_be2_prior_cand_1'
            assert (out_root / x0_bound[0]['staged_path']).read_bytes() == x0_bytes
            job_row = await core_session.get(Job, attempt_id)
            assert job_row is not None
            assert job_row.params['remote_result_policy'] == 'automatic'
    finally:
        await core_engine.dispose()
        await exp_engine.dispose()


# ---------------------------------------------------------------------------
# Defect 8: Remote one-copy BioEmu2 checkpoint selection (no per-attempt copy)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('requiredness', ['disabled', 'optional', 'required'])
def test_bioemu2_remote_bundle_one_copy_weights_not_duplicated_as_inputs(
    tmp_path: Path, monkeypatch, requiredness: str
) -> None:
    data_root = tmp_path / 'data'
    results_root = data_root / 'results'
    inputs_root = data_root / 'inputs'
    weights_root = tmp_path / 'weights'
    container_dir = tmp_path / 'containers'
    job_out = results_root / f'cm_job_{requiredness}'
    for d in (results_root, inputs_root, weights_root, container_dir, job_out):
        d.mkdir(parents=True, exist_ok=True)

    bioemu2_dir = weights_root / 'bioemu2' / BIOEMU2_MODEL_ID
    bioemu2_dir.mkdir(parents=True)
    (bioemu2_dir / 'checkpoint.ckpt').write_bytes(b'bioemu2-ckpt-2gb-standin')
    (bioemu2_dir / 'config.yaml').write_bytes(b'model: bioemu2' + chr(10).encode())
    # Extra unrelated file inside weights/bioemu2 that must NOT be selected as an input
    (weights_root / 'bioemu2' / 'README.txt').write_text('not selected', encoding='utf-8')

    bioemu2_sif = container_dir / 'bioemu2.sif'
    bioemu2_sif.write_bytes(b'bioemu2-sif')
    frustra_sif = container_dir / 'pytorch_frustratometer.sif'
    frustra_sif.write_bytes(b'frustra-sif')

    req = {
        'schema_name': 'cm_request',
        'schema_version': 1,
        'request_id': '11111111-1111-4111-8111-111111111111',
        'backend': BIOEMU2_BACKEND,
        'targets': [{'target_id': 'wt', 'target_order': 0}],
        'ordered_seeds': [42],
        'samples_per_seed': 2,
        'feature_policy': {'mode': 'features_disabled_control_v1', 'protein_msa_enabled': False},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _minimal_analysis_policy(),
        'frustratometer_requiredness': requiredness,
        'bioemu2': default_cm_bioemu2_settings(),
        'source': {'kind': 'complex_snapshot', 'sha256': 'a' * 64},
        'created_by': {'principal_id': 'test-user'},
        'request_sha256': 'b' * 64,
    }
    if requiredness != 'disabled':
        req['frustratometer_settings'] = {'modes': ['singleresidue'], 'singleresidue_scan': True}

    req_path = job_out / 'cm_request_v1.json'
    req_path.write_text(json.dumps(req, sort_keys=True), encoding='utf-8')
    (job_out / 'cm_complex_snapshots_v1.json').write_text(
        json.dumps([_minimal_snapshot('wt')]), encoding='utf-8'
    )
    (job_out / 'cm_coordinate_plan_v1.json').write_text(
        json.dumps({'schema_name': 'cm_coordinate_plan', 'schema_version': 1, 'coordinates': []}),
        encoding='utf-8',
    )
    (job_out / 'cm_runtime_registry_v1.json').write_text(
        json.dumps({
            'schema_name': 'cm_runtime_registry', 'schema_version': 1,
            'checkpoint_relative_path': f'{BIOEMU2_MODEL_ID}/checkpoint.ckpt',
            'config_relative_path': f'{BIOEMU2_MODEL_ID}/config.yaml',
        }),
        encoding='utf-8',
    )

    monkeypatch.setattr(bundle, 'get_data_root', lambda: data_root)
    monkeypatch.setattr(bundle, 'get_results_dir', lambda: results_root)
    monkeypatch.setattr(bundle, 'get_inputs_dir', lambda: inputs_root)
    monkeypatch.setattr(bundle, 'get_weights_root', lambda: weights_root)
    monkeypatch.setattr(bundle, 'get_container_dir', lambda: container_dir)
    monkeypatch.setattr(paths, 'get_weights_root', lambda: weights_root)
    monkeypatch.setattr(paths, 'get_container_dir', lambda: container_dir)

    run_fm = requiredness != 'disabled'
    params = {
        'cm_request': req,
        'cm_request_path': str(req_path),
        'run_frustratometer': run_fm,
        'bioemu2_container_path': str(bioemu2_sif),
        'bioemu2_weights': str(weights_root / 'bioemu2'),
        'pytorch_frustratometer_container_path': str(frustra_sif),
    }
    meta = model_registry.selected_execution_metadata(
        'conformational_mapping', 'map', params, 'workflows/conformational_mapping.nf'
    )
    weight_deps = [d for d in meta.dependencies if d.kind == 'weights']
    assert {d.relative_path for d in weight_deps} == {BIOEMU2_CHECKPOINT_RELPATH, BIOEMU2_CONFIG_RELPATH}
    assert all(d.selector == 'bioemu2_weights' and d.selector_subpath for d in weight_deps)

    src_id = SourceIdentity(revision='c' * 40, tree='d' * 40)
    cmd_tuple = (
        'nextflow', 'run', 'workflows/conformational_mapping.nf',
        '--cm_request', str(req_path),
        '--bioemu2_weights', str(weights_root / 'bioemu2'),
        '--bioemu2_container_path', str(bioemu2_sif),
    )
    plan = SelectedExecutionPlan(
        source_identity=src_id,
        workflow='conformational_mapping',
        model_id='conformational_mapping',
        mode='map',
        entrypoint='workflows/conformational_mapping.nf',
        requested_json=b'{}',
        effective_json=b'{}',
        native_parameters_json=b'{}',
        metadata=meta,
    )
    invocation = NativeInvocation(
        model_id='conformational_mapping',
        mode='map',
        command=cmd_tuple,
        requested_json=b'{}',
        effective_json=b'{}',
        native_parameters_json=b'{}',
        source_identity=src_id,
        entrypoint='workflows/conformational_mapping.nf',
        execution_plan=plan,
    )
    runtime_assets = bundle._runtime_assets(
        'conformational_mapping', 'map', params,
        include_support=False, native_invocation=invocation, publication={}, resolved={}
    )
    runtime_relpaths = [rel for _, rel in runtime_assets]
    assert f'weights/{BIOEMU2_CHECKPOINT_RELPATH}' in runtime_relpaths
    assert f'weights/{BIOEMU2_CONFIG_RELPATH}' in runtime_relpaths
    assert all('README.txt' not in rel for rel in runtime_relpaths)

    runtime_paths = {p.resolve() for p, _ in runtime_assets}
    cmd = [
        'nextflow', 'run', 'workflows/conformational_mapping.nf',
        '--cm_request', str(req_path),
        '--bioemu2_weights', str(weights_root / 'bioemu2'),
        '--bioemu2_container_path', str(bioemu2_sif),
    ]
    input_assets = bundle._input_assets(
        params,
        native_invocation=invocation,
        repo_root=REPO_ROOT,
        runtime_paths=runtime_paths,
        output_dir=job_out,
    )
    input_paths = [p.resolve() for p, _ in input_assets]
    bioemu2_root_resolved = (weights_root / 'bioemu2').resolve()
    assert all(
        p != bioemu2_root_resolved and not p.is_relative_to(bioemu2_root_resolved)
        for p in input_paths
    ), f'BioEmu2 weights leaked into per-attempt inputs: {input_paths}'


# ---------------------------------------------------------------------------
# Defect 9a: Clean Tools installer managed release activation & model_registry closure
# ---------------------------------------------------------------------------

def test_tools_build_and_verify_activates_bioemu2_managed_store_release(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / 'project'
    (project / 'tools' / 'recipes').mkdir(parents=True)
    (project / 'apptainer').mkdir()
    (project / 'scripts' / 'lib').mkdir(parents=True)
    for lib_name in ('runtime_image_lifecycle.py', 'shared_runtime_images.py'):
        shutil.copy2(REPO_ROOT / 'scripts' / 'lib' / lib_name, project / 'scripts' / 'lib' / lib_name)
    (project / 'apptainer' / 'bioemu2.def').write_text('Bootstrap: docker' + chr(10) + 'From: example' + chr(10))
    recipe = {
        'schema': 'bms.tool-recipe.v1',
        'id': 'bioemu2',
        'name': 'BioEmu2',
        'label': 'starting-point',
        'modules': ['structure_prediction'],
        'upstream': {'homepage': 'https://github.com/microsoft/bioemu2'},
        'license': {'id': 'MIT', 'url': 'https://example.org/license'},
        'images': [{
            'filename': 'bioemu2.sif',
            'def': 'apptainer/bioemu2.def',
            'approx_size_gb': 0,
            'smoke': [{'name': 'version', 'argv': ['python3', '-c', 'pass']}],
        }],
    }
    (project / 'tools' / 'recipes' / 'bioemu2.json').write_text(json.dumps(recipe))

    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    apptainer_bin = bin_dir / 'apptainer'
    apptainer_bin.write_text(FAKE_APPTAINER)
    apptainer_bin.chmod(apptainer_bin.stat().st_mode | stat.S_IEXEC)

    store_root = tmp_path / 'empty-image-store'
    container_dir = tmp_path / 'containers'
    weights_root = tmp_path / 'weights'
    bioemu2_dir = weights_root / 'bioemu2' / BIOEMU2_MODEL_ID
    bioemu2_dir.mkdir(parents=True)
    (bioemu2_dir / 'checkpoint.ckpt').write_bytes(b'ckpt-bytes')
    (bioemu2_dir / 'config.yaml').write_bytes(b'cfg-bytes')

    monkeypatch.setenv('PATH', f'{bin_dir}:/usr/bin:/bin')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(store_root))
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_LANE', 'development')
    monkeypatch.delenv('BMS_BIOEMU2_CONTAINER_PATH', raising=False)
    monkeypatch.setattr(cm_submission, 'get_weights_root', lambda: weights_root)

    # Before build, empty managed store refuses BioEmu2 with HTTP 503
    with pytest.raises(HTTPException) as exc_info:
        cm_submission.runtime_registry(BIOEMU2_BACKEND, run_frustratometer=False)
    assert exc_info.value.status_code == 503

    where = {
        'container_dir': container_dir,
        'weights_root': weights_root,
        'config_dir': tmp_path / 'config' / 'biomodstack',
        'state_dir': tmp_path / 'config' / 'biomodstack' / 'tools-v1',
    }
    loaded = biomodstack_tools.get_recipe('bioemu2', project_root=project)
    result = biomodstack_tools.build_tool(loaded, where, project_root=project, skip_weights=True)
    assert result['status'] == 'ready'

    # Managed store now has an active development release for BMS_BIOEMU2_CONTAINER_PATH
    state = load_state(store_root)
    current_id = state['current']['development']
    entry = state['releases'][current_id]['images']['BMS_BIOEMU2_CONTAINER_PATH']
    expected_sha = hashlib.sha256((container_dir / 'bioemu2.sif').read_bytes()).hexdigest()
    assert entry['sha256'] == expected_sha

    # Now runtime_registry resolves cleanly without 503!
    reg = cm_submission.runtime_registry(BIOEMU2_BACKEND, run_frustratometer=False)
    assert reg['container_digest'] == f'sha256:{expected_sha}'


def test_model_registry_bioemu2_cm_closure_and_acquisition_preview() -> None:
    assert 'conformational_mapping' in model_registry.INDEPENDENT_RUNTIME_MODELS
    deps = model_registry.model_runtime_dependencies('conformational_mapping')
    relpaths = {d.relative_path for d in deps}
    assert 'bioemu2.sif' in relpaths
    assert BIOEMU2_CHECKPOINT_RELPATH in relpaths
    assert BIOEMU2_CONFIG_RELPATH in relpaths
    plan = model_registry.model_acquisition_plan('conformational_mapping')
    assert plan.get('reason') != 'runtime_closure_unavailable'
    assert plan.get('status') != 'runtime_closure_unavailable'


# ---------------------------------------------------------------------------
# Defect 10: Async submission event-loop responsiveness (threading gate + heartbeat)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_submit_request_offloads_runtime_hashing_off_event_loop_with_heartbeat(
    tmp_path: Path, monkeypatch
) -> None:
    data_root = tmp_path / 'data'
    results_root = data_root / 'results'
    inputs_root = data_root / 'inputs'
    results_root.mkdir(parents=True)
    inputs_root.mkdir(parents=True)
    monkeypatch.setenv('BMS_DATA', str(data_root))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(results_root))
    monkeypatch.setattr(cm_router, 'get_results_dir', lambda: results_root)
    monkeypatch.setattr(cm_submission, 'get_data_root', lambda: data_root)
    _seed_managed_bioemu2_runtime(tmp_path, monkeypatch)

    core_db = tmp_path / 'async_core.db'
    core_engine = create_async_engine(f'sqlite+aiosqlite:///{core_db}')
    async with core_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    core_factory = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)

    snap_payload = json.dumps([_minimal_snapshot('ubq')], sort_keys=True, separators=(',', ':')).encode('utf-8')
    snap_file = inputs_root / 'snap.json'
    snap_file.write_bytes(snap_payload)
    snap_sha = hashlib.sha256(snap_payload).hexdigest()
    snap_id = 'cm_src_snap_async_test'
    principal = 'local-personal-workflow'
    async with core_factory() as session:
        session.add(ConformationalMappingSource(
            source_id=snap_id,
            principal_id=principal,
            source_kind='complex_snapshot',
            relative_path='snap.json',
            storage_root=str(inputs_root),
            content_sha256=snap_sha,
            size_bytes=len(snap_payload),
            metadata_json={'target_ids': ['ubq']},
            immutable=True,
            created_at=datetime.now(timezone.utc),
        ))
        await session.commit()

    loop_thread = threading.current_thread()
    entered_gate = threading.Event()
    release_gate = threading.Event()
    seen_threads: list[threading.Thread] = []
    real_runtime_registry = cm_router._runtime_registry

    def gated_runtime_registry(backend: str, *, run_frustratometer: bool = True) -> dict:
        current = threading.current_thread()
        seen_threads.append(current)
        assert current is not loop_thread, 'runtime_registry ran synchronously on the asyncio event loop thread!'
        entered_gate.set()
        assert release_gate.wait(timeout=5.0), 'threading gate timed out'
        return real_runtime_registry(backend, run_frustratometer=run_frustratometer)

    monkeypatch.setattr(cm_router, '_runtime_registry', gated_runtime_registry)
    monkeypatch.setattr(cm_submission, '_mutation_principal', lambda request: principal)

    body = cm_submission.SubmitRequest.model_validate({
        'name': 'Async BioEmu2 Offload',
        'backend': BIOEMU2_BACKEND,
        'ordered_seeds': [42],
        'samples_per_seed': 2,
        'registered_snapshot_id': snap_id,
        'feature_policy': {'mode': 'features_disabled_control_v1', 'protein_msa_enabled': False},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _minimal_analysis_policy(),
        'frustratometer_requiredness': 'disabled',
        'bioemu2': default_cm_bioemu2_settings(),
    })
    fake_http_req = SimpleNamespace(headers={}, state=SimpleNamespace(), url=SimpleNamespace(scheme='http'))
    fake_http_resp = Response()

    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while not entered_gate.is_set():
            await asyncio.sleep(0.005)
        try:
            for _ in range(8):
                ticks += 1
                await asyncio.sleep(0.01)
        finally:
            release_gate.set()

    try:
        async with core_factory() as session:
            hb_task = asyncio.create_task(heartbeat())
            try:
                receipt = await cm_router.submit_request(
                    body, fake_http_req, fake_http_resp, session=session
                )
            finally:
                release_gate.set()
                await hb_task
            assert ticks >= 5, f'event loop stalled during submission hashing (ticks={ticks})'
            assert len(seen_threads) == 1 and seen_threads[0] is not loop_thread
            assert receipt['backend'] == BIOEMU2_BACKEND
            out_root = results_root / f'conformational_mapping_{receipt["request_id"]}'
            assert (out_root / 'cm_runtime_registry_v1.json').is_file()
            job = await session.get(Job, receipt['request_id'])
            req_row = await session.get(ConformationalMappingRequest, receipt['request_id'])
            assert job is not None and 'cm_request_path' in job.params
            assert req_row is not None and req_row.request_sha256 == receipt['request_sha256']

        # Error propagation parity: HTTP 503 inside worker thread propagates cleanly
        def failing_runtime_registry(backend: str, *, run_frustratometer: bool = True) -> dict:
            assert threading.current_thread() is not loop_thread
            raise HTTPException(status_code=503, detail='simulated missing managed bioemu2 image')

        monkeypatch.setattr(cm_router, '_runtime_registry', failing_runtime_registry)
        async with core_factory() as session:
            with pytest.raises(HTTPException) as exc_info:
                await cm_router.submit_request(
                    body, fake_http_req, fake_http_resp, session=session
                )
            assert exc_info.value.status_code == 503
    finally:
        await core_engine.dispose()


@pytest.mark.asyncio
async def test_request_status_returns_admitted_bioemu2_propagation_request(tmp_path: Path) -> None:
    import routers.conformational_mapping as cm_router
    from database import Base, ConformationalMappingRequest, Job
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    db_path = tmp_path / 'cm_status_clone.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    req_id = '11111111-2222-3333-4444-555555555555'
    admitted = {
        'schema_name': 'cm_request',
        'schema_version': 1,
        'request_id': req_id,
        'backend': BIOEMU2_BACKEND,
        'ordered_seeds': [42],
        'samples_per_seed': 2,
        'frustratometer_requiredness': 'optional',
        'frustratometer_selection': {'max_candidates': 4, 'selection_mode': 'evenly_spaced'},
        'bioemu2': {
            'mode': 'equilibrium',
            'sampling_kind': 'propagation',
            'num_steps': 20,
            'propagation': {
                'propagation_mode': 'rollout',
                'lag_time_ns': 10.0,
                'rollout_steps': 2,
                'x0_sources': [{'source_id': 'cm_src_x0_test', 'x0_index': 0}],
            },
        },
        'run_record': {'name': 'BioEmu2 rollout', 'notes': 'clone check'},
    }
    try:
        async with factory() as session:
            session.add(Job(
                id=req_id, name='BioEmu2 rollout', model_id='conformational_mapping',
                mode='map', status='completed', params={'cm_request_path': '/tmp/r.json'},
            ))
            session.add(ConformationalMappingRequest(
                request_id=req_id, job_id=req_id, backend=BIOEMU2_BACKEND,
                status='completed', result_contract_id='conformational_mapping_bioemu2_v1',
                principal_id='local-personal-workflow',
                request_sha256='a' * 64, coordinate_plan_sha256='c' * 64, resume_key='b' * 64,
                request_json=admitted, coordinate_plan_json={}, progress_json={},
            ))
            await session.commit()

        fake_req = SimpleNamespace(headers={}, cookies={}, state=SimpleNamespace(authenticated_principal='local-personal-workflow'))
        async with factory() as session:
            payload = await cm_router.request_status(req_id, fake_req, session=session)
        assert payload['request'] == admitted
        assert payload['request']['bioemu2']['sampling_kind'] == 'propagation'
        assert payload['request']['bioemu2']['propagation']['propagation_mode'] == 'rollout'
        assert payload['request']['bioemu2']['propagation']['rollout_steps'] == 2
        assert payload['request']['bioemu2']['num_steps'] == 20
        assert payload['request']['samples_per_seed'] == 2
        assert payload['request']['frustratometer_selection']['max_candidates'] == 4
    finally:
        await engine.dispose()


def test_job_response_accepts_paused_status_for_md_child_jobs() -> None:
    from datetime import datetime, timezone
    from schemas import JobResponse, JobStatus

    assert JobStatus.PAUSED.value == 'paused'
    resp = JobResponse(
        id='component:paused-md-child',
        name='MD child paused',
        model_id='molecular_dynamics',
        mode='replica',
        status='paused',
        created_at=datetime.now(timezone.utc),
        params={},
    )
    assert resp.status == JobStatus.PAUSED
