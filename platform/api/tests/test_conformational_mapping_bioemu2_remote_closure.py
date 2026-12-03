from __future__ import annotations

from pathlib import Path

import pytest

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


def test_bioemu2_workflow_submit_request_shares_canonical_submission_dto() -> None:
    from pydantic import ValidationError
    import pytest
    from services.conformational_mapping import submission as cm_submission
    from services import workflow_request_types as wrt
    from services.remote_execution.contracts import WorkflowProvisionSelection

    assert wrt.SubmitRequest is cm_submission.SubmitRequest
    assert wrt.FrustratometerSelectionRequest is cm_submission.FrustratometerSelectionRequest

    base = {
        'name': 'BioEmu2 Provision Parity',
        'backend': BIOEMU2_BACKEND,
        'ordered_seeds': [42],
        'samples_per_seed': 2,
        'registered_snapshot_id': 'cm_src_snap_1',
        'feature_policy': {
            'mode': 'features_disabled_control_v1',
            'protein_msa_enabled': False,
            'templates_enabled': False,
            'rna_msa_enabled': False,
        },
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _sample_bioemu2_request()['analysis_policy'],
        'frustratometer_requiredness': 'optional',
        'frustratometer_selection': {'max_candidates': 4, 'selection_mode': 'evenly_spaced'},
    }

    eq_sel = WorkflowProvisionSelection.model_validate({
        'kind': 'workflow',
        'workflow_request': {'workflow_type': 'conformational_mapping', 'request': base},
    })
    assert eq_sel.workflow_request.request.registered_x0_artifact_ids == []
    assert eq_sel.workflow_request.request.frustratometer_selection is not None
    assert eq_sel.workflow_request.request.frustratometer_selection.model_dump(mode='json') == {
        'max_candidates': 4,
        'selection_mode': 'evenly_spaced',
        'exclude_physicality_rejected': False,
    }

    prop_body = {
        **base,
        'registered_x0_artifact_ids': ['cm_src_x0_1'],
        'bioemu2': {
            'sampling_kind': 'propagation',
            'num_steps': 20,
            'propagation': {'propagation_mode': 'rollout', 'lag_time_ns': 10.0, 'rollout_steps': 2},
        },
    }
    prop_sel = WorkflowProvisionSelection.model_validate({
        'kind': 'workflow',
        'workflow_request': {'workflow_type': 'conformational_mapping', 'request': prop_body},
    })
    assert prop_sel.workflow_request.request.registered_x0_artifact_ids == ['cm_src_x0_1']
    assert prop_sel.workflow_request.request.bioemu2['sampling_kind'] == 'propagation'

    with pytest.raises(ValidationError, match='registered_x0_artifact_ids is required'):
        WorkflowProvisionSelection.model_validate({
            'kind': 'workflow',
            'workflow_request': {
                'workflow_type': 'conformational_mapping',
                'request': {k: v for k, v in prop_body.items() if k != 'registered_x0_artifact_ids'},
            },
        })

    with pytest.raises(ValidationError, match='server-owned'):
        WorkflowProvisionSelection.model_validate({
            'kind': 'workflow',
            'workflow_request': {
                'workflow_type': 'conformational_mapping',
                'request': {
                    **prop_body,
                    'bioemu2': {
                        'sampling_kind': 'propagation',
                        'propagation': {
                            'propagation_mode': 'rollout',
                            'lag_time_ns': 10.0,
                            'rollout_steps': 2,
                            'x0_sources': [{'source_id': 'forged'}],
                        },
                    },
                },
            },
        })

    with pytest.raises(ValidationError, match='only valid for BioEmu2 propagation'):
        WorkflowProvisionSelection.model_validate({
            'kind': 'workflow',
            'workflow_request': {
                'workflow_type': 'conformational_mapping',
                'request': {**base, 'registered_x0_artifact_ids': ['cm_src_x0_1']},
            },
        })


@pytest.mark.asyncio
async def test_bioemu2_workflow_provision_preview_normalizes_equilibrium_and_propagation(
    tmp_path: Path, monkeypatch
) -> None:
    import hashlib
    import json
    from types import SimpleNamespace
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from database import Base, ConformationalMappingSource
    from services import nextflow
    from services.conformational_mapping import submission as cm_submission
    from services.remote_execution.contracts import WorkflowProvisionSelection

    data_root = tmp_path / 'data'
    inputs_root = data_root / 'conformational_mapping' / 'sources'
    inputs_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('BMS_DATA_ROOT', str(data_root))

    snap_doc = {
        'schema_name': 'cm_complex_snapshot',
        'schema_version': 1,
        'target_id': '1UBQ',
        'target_order': 0,
        'entities': [
            {
                'entity_type': 'protein',
                'source_entity_id': '1',
                'count': 1,
                'ordered_instance_ids': ['A'],
                'sequence': 'MQIFVKTLTG',
                'modifications': [],
            }
        ],
        'bonds': [],
        'admission': {'conversion_omissions': []},
        'unsupported_fields': [],
    }
    snap_bytes = json.dumps([snap_doc], sort_keys=True).encode('utf-8')
    snap_path = inputs_root / 'snap_1ubq.json'
    snap_path.write_bytes(snap_bytes)

    cif_bytes = b'data_x0\n_entry.id X0\n#\n'
    cif_path = inputs_root / 'x0_1ubq.cif'
    cif_path.write_bytes(cif_bytes)

    db_file = tmp_path / 'prov.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_file}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        async with factory() as session:
            session.add_all([
                ConformationalMappingSource(
                    source_id='cm_src_snap_1ubq',
                    principal_id='local-personal-workflow',
                    source_kind='complex_snapshot',
                    storage_root=str(data_root),
                    relative_path='conformational_mapping/sources/snap_1ubq.json',
                    content_sha256=hashlib.sha256(snap_bytes).hexdigest(),
                    size_bytes=len(snap_bytes),
                    metadata_json={'name': '1UBQ snapshot'},
                ),
                ConformationalMappingSource(
                    source_id='cm_src_x0_1ubq',
                    principal_id='local-personal-workflow',
                    source_kind='structure_artifact',
                    storage_root=str(data_root),
                    relative_path='conformational_mapping/sources/x0_1ubq.cif',
                    content_sha256=hashlib.sha256(cif_bytes).hexdigest(),
                    size_bytes=len(cif_bytes),
                    metadata_json={'name': '1UBQ x0 candidate', 'candidate_id': 'cand-0'},
                ),
            ])
            await session.commit()

        monkeypatch.setattr(cm_submission, '_mutation_principal', lambda _req: 'local-personal-workflow')
        from services.remote_execution import bundle as remote_bundle
        monkeypatch.setattr(remote_bundle, 'current_source_identity', lambda *_a, **_kw: ('a' * 40, 'b' * 40))
        monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: 'nextflow')
        fake_http_request = SimpleNamespace(headers={}, client=SimpleNamespace(host='127.0.0.1'))
        analysis_policy = cm_submission._bind_analysis_policy(_sample_bioemu2_request()['analysis_policy'])

        eq_sel = WorkflowProvisionSelection.model_validate({
            'kind': 'workflow',
            'workflow_request': {
                'workflow_type': 'conformational_mapping',
                'request': {
                    'name': 'BioEmu2 Eq Preview',
                    'backend': BIOEMU2_BACKEND,
                    'ordered_seeds': [42],
                    'samples_per_seed': 2,
                    'registered_snapshot_id': 'cm_src_snap_1ubq',
                    'feature_policy': {
                        'mode': 'features_disabled_control_v1',
                        'protein_msa_enabled': False,
                        'templates_enabled': False,
                        'rna_msa_enabled': False,
                    },
                    'runtime_policy': {'use_default_params': True},
                    'analysis_policy': analysis_policy,
                    'frustratometer_requiredness': 'disabled',
                    'frustratometer_selection': {'max_candidates': 4, 'selection_mode': 'evenly_spaced'},
                },
            },
        })
        async with factory() as session:
            eq_plan = await nextflow.compile_native_workflow_provision_request(
                eq_sel.workflow_request, fake_http_request, session
            )
        assert eq_plan.complete, eq_plan.blockers
        eq_deps = {d.relative_path for d in eq_plan.metadata.dependencies}
        assert 'bioemu2.sif' in eq_deps
        assert BIOEMU2_CHECKPOINT_RELPATH in eq_deps
        assert 'pytorch_frustratometer.sif' not in eq_deps

        prop_sel = WorkflowProvisionSelection.model_validate({
            'kind': 'workflow',
            'workflow_request': {
                'workflow_type': 'conformational_mapping',
                'request': {
                    'name': 'BioEmu2 Rollout Preview',
                    'backend': BIOEMU2_BACKEND,
                    'ordered_seeds': [42],
                    'samples_per_seed': 2,
                    'registered_snapshot_id': 'cm_src_snap_1ubq',
                    'registered_x0_artifact_ids': ['cm_src_x0_1ubq'],
                    'feature_policy': {
                        'mode': 'features_disabled_control_v1',
                        'protein_msa_enabled': False,
                        'templates_enabled': False,
                        'rna_msa_enabled': False,
                    },
                    'runtime_policy': {'use_default_params': True},
                    'analysis_policy': analysis_policy,
                    'bioemu2': {
                        'sampling_kind': 'propagation',
                        'num_steps': 20,
                        'propagation': {'propagation_mode': 'rollout', 'lag_time_ns': 10.0, 'rollout_steps': 2},
                    },
                    'frustratometer_requiredness': 'optional',
                    'frustratometer_selection': {'max_candidates': 4, 'selection_mode': 'evenly_spaced'},
                },
            },
        })
        async with factory() as session:
            prop_plan = await nextflow.compile_native_workflow_provision_request(
                prop_sel.workflow_request, fake_http_request, session
            )
        assert prop_plan.complete, prop_plan.blockers
        prop_deps = {d.relative_path for d in prop_plan.metadata.dependencies}
        assert 'bioemu2.sif' in prop_deps
        assert BIOEMU2_CHECKPOINT_RELPATH in prop_deps
        assert 'pytorch_frustratometer.sif' in prop_deps
        binding_ids = {b['source_ref']['id'] for b in json.loads(prop_plan.native_parameters_json)['input_bindings']}
        assert binding_ids == {'cm_src_snap_1ubq', 'cm_src_x0_1ubq'}
        eff_cm = json.loads(prop_plan.effective_json)['cm_request']
        assert eff_cm['bioemu2']['propagation']['x0_sources'][0]['source_id'] == 'cm_src_x0_1ubq'
    finally:
        await engine.dispose()


@pytest.mark.parametrize('provider', ['colabfold_api', 'neurosnap_api'])
def test_bioemu2_remote_closure_msa_service_declaration_and_suppression(provider: str) -> None:
    from types import SimpleNamespace
    from services.model_msa_handoff import generated_msa_service_supported
    from services.nextflow import needs_component_runtime

    req_on = _sample_bioemu2_request(requiredness='disabled', msa_mode='regenerate_mutated_protein_v1')
    req_on['feature_policy']['msa_settings'] = {'msa_provider': provider}
    meta_on = selected_execution_metadata(
        'conformational_mapping',
        'map',
        {'cm_request': req_on, 'run_frustratometer': False},
        'workflows/conformational_mapping.nf',
    )
    assert meta_on.dependency_closure_complete
    msa_svcs = [s for s in meta_on.external_services if s.logical_id == 'protenix:generated_msa']
    assert len(msa_svcs) == 1
    svc = msa_svcs[0]
    assert svc.state == 'planned_from_generated_candidates'
    assert svc.provider == provider
    assert 'modules/conformational_mapping_bioemu2.nf:PrepareBioEmu2Execution' in svc.authority.split('; ')
    assert generated_msa_service_supported(svc)
    dep_paths = {d.relative_path for d in meta_on.dependencies}
    assert 'scripts/lib/component_adapter.py' in dep_paths
    assert needs_component_runtime(SimpleNamespace(execution_plan=SimpleNamespace(metadata=meta_on)))

    req_off = _sample_bioemu2_request(requiredness='disabled', msa_mode='features_disabled_control_v1')
    meta_off = selected_execution_metadata(
        'conformational_mapping',
        'map',
        {'cm_request': req_off, 'run_frustratometer': False},
        'workflows/conformational_mapping.nf',
    )
    assert meta_off.dependency_closure_complete
    assert not [s for s in meta_off.external_services if s.logical_id == 'protenix:generated_msa']


def test_bioemu2_nextflow_module_wires_generated_msa_service() -> None:
    root = Path(__file__).resolve().parents[3]
    module_text = (root / 'modules' / 'conformational_mapping_bioemu2.nf').read_text(encoding='utf-8')
    assert '--generated-service protenix:generated_msa' in module_text


def test_bioemu2_preflight_controller_generated_msa_end_to_end(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    import json
    import shutil
    import sys
    import threading
    import time
    from component_runtime import ComponentRuntime, SourceIdentity, canonical_bytes
    from services import msa_preparation
    from services.model_msa_handoff import accept_generated_msa, prepare_generated_msa

    root = Path(__file__).resolve().parents[3]
    if str(root / 'scripts') not in sys.path:
        sys.path.insert(0, str(root / 'scripts'))
    import prepare_bioemu2_conformational_mapping as prep_mod

    weights_root = tmp_path / 'weights'
    ckpt = weights_root / BIOEMU2_CHECKPOINT_RELPATH
    cfg_yaml = weights_root / BIOEMU2_CONFIG_RELPATH
    ckpt.parent.mkdir(parents=True, exist_ok=True)
    cfg_yaml.parent.mkdir(parents=True, exist_ok=True)
    ckpt_bytes = b'bioemu2-fake-ckpt'
    cfg_bytes = b'model: bioemu2\n'
    ckpt.write_bytes(ckpt_bytes)
    cfg_yaml.write_bytes(cfg_bytes)
    ckpt_sha = hashlib.sha256(ckpt_bytes).hexdigest()
    cfg_sha = hashlib.sha256(cfg_bytes).hexdigest()
    runner = tmp_path / 'fake_runner.py'
    runner.write_text('# runner\n', encoding='utf-8')
    empty_worker_cache = tmp_path / 'empty_remote_msa_cache'
    empty_worker_cache.mkdir()

    def _make_context(case_dir: Path, req_doc: dict) -> tuple[Path, ComponentRuntime]:
        meta = selected_execution_metadata(
            'conformational_mapping',
            'map',
            {'cm_request': req_doc, 'run_frustratometer': False},
            'workflows/conformational_mapping.nf',
        )
        plan_dict = {
            'metadata': {
                'external_services': [
                    {
                        'logical_id': s.logical_id,
                        'provider': s.provider,
                        'authority': s.authority,
                        'settings_json': json.loads(s.settings_json),
                        'input_role_ids': list(s.input_role_ids),
                        'output_role_ids': list(s.output_role_ids),
                        'state': s.state,
                    }
                    for s in meta.external_services
                ]
            }
        }
        plan_sha = hashlib.sha256(canonical_bytes(plan_dict)).hexdigest()
        ledger = case_dir / 'component-runtime.sqlite'
        art_root = case_dir / 'artifacts'
        art_root.mkdir(parents=True, exist_ok=True)
        src_id = {'revision': 'a' * 40, 'tree': 'b' * 40}
        ctx = {
            'ledger_path': str(ledger),
            'artifact_root': str(art_root),
            'attempt_id': f'att-{case_dir.name}',
            'root_job_id': f'job-{case_dir.name}',
            'target_id': 'remote-worker-1',
            'lease_id': 'lease-1',
            'source_identity': src_id,
            'plan_sha256': plan_sha,
            'execution_plan': plan_dict,
        }
        ctx_path = case_dir / 'context.json'
        ctx_path.write_text(json.dumps(ctx), encoding='utf-8')
        rt = ComponentRuntime(
            ledger,
            attempt_id=ctx['attempt_id'],
            root_job_id=ctx['root_job_id'],
            target_id=ctx['target_id'],
            lease_id=ctx['lease_id'],
            artifact_root=art_root,
            source_identity=src_id,
            plan_sha256=plan_sha,
            execution_plan=plan_dict,
        )
        return ctx_path, rt

    def _run_with_controller_responder(rt: ComponentRuntime, fn):
        stop = threading.Event()
        errors: list[BaseException] = []

        def _controller_loop():
            while not stop.is_set():
                pending = rt.pending_external_services()
                if pending:
                    req = pending[0]
                    rid = req['request_id']
                    stg = rt.artifact_root / 'external-services' / f'.stg-{rid}'
                    try:
                        shutil.rmtree(stg, ignore_errors=True)
                        stg.mkdir(parents=True, exist_ok=True)
                        sha = prepare_generated_msa(req, stg / 'prepared')
                        dst = rt.artifact_root / 'external-services' / rid / sha
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        if not dst.exists():
                            shutil.move(str(stg / 'prepared'), str(dst))
                        accept_generated_msa(rt, rid, sha)
                    except BaseException as exc:
                        errors.append(exc)
                        rt.fail_external_service(rid)
                    finally:
                        shutil.rmtree(stg, ignore_errors=True)
                time.sleep(0.05)

        t = threading.Thread(target=_controller_loop, daemon=True)
        t.start()
        try:
            res = fn()
        finally:
            stop.set()
            t.join(timeout=5)
        assert not errors, errors
        return res

    provider_calls: list[tuple[list[str], str]] = []
    a3m_dir = tmp_path / 'provider_a3ms'
    a3m_dir.mkdir()

    def fake_prepare_model_msa(*, sequences: list[str], params: dict) -> dict:
        provider = str(params.get('msa_provider') or 'colabfold_api')
        pairing = str(params.get('colabfold_pairing_mode') or 'unpaired')
        provider_calls.append((list(sequences), provider))
        artifacts = []
        tag = '_'.join(sequences)
        nl = chr(10)
        for idx, seq in enumerate(sequences):
            hit = seq[:-1] + ('A' if seq[-1] != 'A' else 'G')
            u_bytes = f'>query{nl}{seq}{nl}>hit_{idx}{nl}{hit}{nl}'.encode('utf-8')
            u_path = a3m_dir / f'{len(provider_calls)}_{idx}_unpaired.a3m'
            u_path.write_bytes(u_bytes)
            artifacts.append({
                'chain_index': idx,
                'role': 'unpaired',
                'path': str(u_path),
                'sha256': hashlib.sha256(u_bytes).hexdigest(),
            })
            if pairing == 'unpaired_paired':
                p_hit = ('V' if seq[0] != 'V' else 'I') + seq[1:]
                p_bytes = f'>query{nl}{seq}{nl}>pair_{tag}_{idx}{nl}{p_hit}{nl}'.encode('utf-8')
                p_path = a3m_dir / f'{len(provider_calls)}_{idx}_paired.a3m'
                p_path.write_bytes(p_bytes)
                artifacts.append({
                    'chain_index': idx,
                    'role': 'paired',
                    'path': str(p_path),
                    'sha256': hashlib.sha256(p_bytes).hexdigest(),
                })
        return {
            'provider': provider,
            'artifacts': artifacts,
            'request_digest': hashlib.sha256(tag.encode()).hexdigest(),
            'cache_hit': False,
            'provenance': {'source': 'unit-test-controller'},
        }

    monkeypatch.setattr(msa_preparation, 'prepare_model_msa', fake_prepare_model_msa)

    def _write_case(case_dir: Path, req_doc: dict, snaps: list[dict]) -> tuple[Path, Path]:
        req_root = case_dir / 'req_root'
        req_root.mkdir(parents=True, exist_ok=True)
        req_p = req_root / 'cm_request_v1.json'
        snap_p = req_root / 'cm_complex_snapshots_v1.json'
        req_p.write_text(json.dumps(req_doc), encoding='utf-8')
        snap_p.write_text(json.dumps(snaps), encoding='utf-8')
        return req_p, snap_p

    def _snap(target_id: str, entities: list[dict], target_order: int = 0) -> dict:
        return {
            'schema_name': 'cm_complex_snapshot',
            'schema_version': 1,
            'target_id': target_id,
            'target_order': target_order,
            'entities': entities,
            'bonds': [],
            'admission': {'conversion_omissions': []},
            'unsupported_fields': [],
        }

    case_a = tmp_path / 'case_monomer'
    req_a = _sample_bioemu2_request(requiredness='disabled', msa_mode='regenerate_mutated_protein_v1')
    req_a['targets'] = [{'target_id': '1UBQ', 'target_order': 0}]
    req_a['feature_policy']['msa_settings'] = {'msa_provider': 'neurosnap_api'}
    snap_a = [_snap('1UBQ', [{'entity_type': 'protein', 'source_entity_id': '1', 'count': 1, 'ordered_instance_ids': ['A'], 'sequence': 'MQIFVKTLTG', 'modifications': []}])]
    req_ap, snap_ap = _write_case(case_a, req_a, snap_a)
    ctx_ap, rt_a = _make_context(case_a, req_a)
    monkeypatch.setenv('BMS_COMPONENT_CONTEXT', str(ctx_ap))
    res_a = _run_with_controller_responder(
        rt_a,
        lambda: prep_mod.prepare_bioemu2_preflight(
            request_path=req_ap,
            snapshots_path=snap_ap,
            weights_root=weights_root,
            out_dir=case_a / 'preflight',
            runner_script=runner,
            msa_cache_dir=empty_worker_cache,
            generated_service='protenix:generated_msa',
            expected_checkpoint_sha256=ckpt_sha,
            expected_checkpoint_bytes=len(ckpt_bytes),
            expected_config_sha256=cfg_sha,
            expected_config_bytes=len(cfg_bytes),
        ),
    )
    assert res_a['msa_plan']['mode'] == 'precomputed_bms_a3m'
    assert res_a['msa_plan']['staged_count'] == 1
    ch_a = res_a['msa_plan']['targets']['1UBQ']['chains']['A']
    assert ch_a['source'] == 'bms_controller_generated_msa'
    assert ch_a['sequence_count'] == 2
    assert (case_a / 'preflight' / ch_a['a3m_relative_path']).is_file()
    assert provider_calls[-1] == (['MQIFVKTLTG'], 'neurosnap_api')

    case_b = tmp_path / 'case_homodimer'
    req_b = _sample_bioemu2_request(requiredness='disabled', msa_mode='regenerate_mutated_protein_v1')
    req_b['targets'] = [{'target_id': 'hom2', 'target_order': 0}]
    req_b['feature_policy']['msa_settings'] = {'msa_provider': 'neurosnap_api'}
    snap_b = [_snap('hom2', [{'entity_type': 'protein', 'source_entity_id': '1', 'count': 2, 'ordered_instance_ids': ['A', 'B'], 'sequence': 'ACDEFGHIKL', 'modifications': []}])]
    req_bp, snap_bp = _write_case(case_b, req_b, snap_b)
    ctx_bp, rt_b = _make_context(case_b, req_b)
    monkeypatch.setenv('BMS_COMPONENT_CONTEXT', str(ctx_bp))
    res_b = _run_with_controller_responder(
        rt_b,
        lambda: prep_mod.prepare_bioemu2_preflight(
            request_path=req_bp,
            snapshots_path=snap_bp,
            weights_root=weights_root,
            out_dir=case_b / 'preflight',
            runner_script=runner,
            msa_cache_dir=empty_worker_cache,
            generated_service='protenix:generated_msa',
            expected_checkpoint_sha256=ckpt_sha,
            expected_checkpoint_bytes=len(ckpt_bytes),
            expected_config_sha256=cfg_sha,
            expected_config_bytes=len(cfg_bytes),
        ),
    )
    assert res_b['msa_plan']['staged_count'] == 2
    assert provider_calls[-1] == (['ACDEFGHIKL'], 'neurosnap_api')
    assert res_b['msa_plan']['targets']['hom2']['chains']['A']['source'] == 'bms_controller_generated_msa'
    assert res_b['msa_plan']['targets']['hom2']['chains']['B']['source'] == 'bms_controller_generated_msa'

    case_c = tmp_path / 'case_multitarget_paired'
    req_c = _sample_bioemu2_request(requiredness='disabled', msa_mode='paired_regenerate_changed_protein_v1')
    req_c['targets'] = [
        {'target_id': 'case-A', 'target_order': 0},
        {'target_id': 'case_A', 'target_order': 1},
    ]
    req_c['feature_policy']['msa_settings'] = {
        'msa_provider': 'colabfold_api',
        'colabfold_pairing_mode': 'unpaired_paired',
    }
    snap_c = [
        _snap('case-A', [
            {'entity_type': 'protein', 'source_entity_id': '1', 'count': 1, 'ordered_instance_ids': ['A'], 'sequence': 'ACDEF', 'modifications': []},
            {'entity_type': 'protein', 'source_entity_id': '2', 'count': 1, 'ordered_instance_ids': ['B'], 'sequence': 'GHIKL', 'modifications': []},
        ], target_order=0),
        _snap('case_A', [
            {'entity_type': 'protein', 'source_entity_id': '1', 'count': 1, 'ordered_instance_ids': ['A'], 'sequence': 'ACDEF', 'modifications': []},
            {'entity_type': 'protein', 'source_entity_id': '2', 'count': 1, 'ordered_instance_ids': ['B'], 'sequence': 'MNPQR', 'modifications': []},
        ], target_order=1),
    ]
    req_cp, snap_cp = _write_case(case_c, req_c, snap_c)
    ctx_cp, rt_c = _make_context(case_c, req_c)
    monkeypatch.setenv('BMS_COMPONENT_CONTEXT', str(ctx_cp))
    res_c = _run_with_controller_responder(
        rt_c,
        lambda: prep_mod.prepare_bioemu2_preflight(
            request_path=req_cp,
            snapshots_path=snap_cp,
            weights_root=weights_root,
            out_dir=case_c / 'preflight',
            runner_script=runner,
            msa_cache_dir=empty_worker_cache,
            generated_service='protenix:generated_msa',
            expected_checkpoint_sha256=ckpt_sha,
            expected_checkpoint_bytes=len(ckpt_bytes),
            expected_config_sha256=cfg_sha,
            expected_config_bytes=len(cfg_bytes),
        ),
    )
    assert res_c['msa_plan']['staged_count'] == 4
    assert res_c['msa_plan']['paired_staged_count'] == 4
    p_dash = (case_c / 'preflight' / res_c['msa_plan']['targets']['case-A']['chains']['A']['paired_a3m_relative_path']).read_text()
    p_under = (case_c / 'preflight' / res_c['msa_plan']['targets']['case_A']['chains']['A']['paired_a3m_relative_path']).read_text()
    assert 'ACDEF_GHIKL' in p_dash and 'ACDEF_MNPQR' not in p_dash
    assert 'ACDEF_MNPQR' in p_under and 'ACDEF_GHIKL' not in p_under

    calls_before = len(provider_calls)
    case_d = tmp_path / 'case_msa_off'
    req_d = _sample_bioemu2_request(requiredness='disabled', msa_mode='features_disabled_control_v1')
    req_d['targets'] = [{'target_id': '1UBQ', 'target_order': 0}]
    req_dp, snap_dp = _write_case(case_d, req_d, snap_a)
    res_d = prep_mod.prepare_bioemu2_preflight(
        request_path=req_dp,
        snapshots_path=snap_dp,
        weights_root=weights_root,
        out_dir=case_d / 'preflight',
        runner_script=runner,
        msa_cache_dir=empty_worker_cache,
        generated_service='protenix:generated_msa',
        expected_checkpoint_sha256=ckpt_sha,
        expected_checkpoint_bytes=len(ckpt_bytes),
        expected_config_sha256=cfg_sha,
        expected_config_bytes=len(cfg_bytes),
    )
    assert res_d['msa_plan']['mode'] == 'msa_free'
    assert len(provider_calls) == calls_before
